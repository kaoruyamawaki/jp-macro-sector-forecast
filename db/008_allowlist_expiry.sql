-- 閲覧許可の有効期限(2026-08-02、Kaoruさんの「教師が採点のために
-- 一時的に1か月くらいログインできるようにしたい」への対応)
--
-- 【なぜ期限が要るか】007 の許可リストには期限が無く、一度追加した
-- 相手は永久に見られる。採点が終わったら消す、という運用は**消し忘れが
-- 起きた時に誰も気づかない**(誰も困らないので発覚しない)。
-- 期限を持たせて、放置した場合の既定を「閉じる」側に倒す。
--
-- 【なぜセッションの有効期限では不十分か】このプロジェクトは
-- `sessions_timebox: 0`(セッションは自動失効しない)で、
-- リフレッシュトークンがある限りログインは続く。仮にtimeboxを設定しても、
-- それは「ログインし直しが必要になる時刻」であって「見られなくなる時刻」
-- ではない。**RLSはクエリのたびに評価される**ので、ここに期限を置けば
-- 既にログイン中のセッションに対しても即座に効く。
--
-- 【NULL の意味】expires_at IS NULL = 無期限(本人用)。
-- 期限付きが例外ではなく、無期限のほうを明示的に選ぶ形にしている。

ALTER TABLE app_macro_forecast.allowed_viewer
    ADD COLUMN IF NOT EXISTS expires_at TIMESTAMPTZ;

COMMENT ON COLUMN app_macro_forecast.allowed_viewer.expires_at IS
    '閲覧許可の期限。NULL は無期限。この時刻を過ぎるとRLSが0行を返す
     (ログイン自体は成功するが、データは見えなくなる)';


-- ------------------------------------------------------------
-- 判定の単一の出どころ
-- ------------------------------------------------------------
-- 007 では判定が is_allowed_viewer() の1箇所だったが、UI に
-- 「いつまで見られるか」を出すため期限も返す必要が出た。
-- **判定ロジックを2箇所に書くと必ず片方だけ直して食い違う**ので、
-- ここを唯一の実装にして is_allowed_viewer() は薄い包みにする。
CREATE OR REPLACE FUNCTION app_macro_forecast.my_access()
RETURNS TABLE (allowed boolean, expires_at timestamptz)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = app_macro_forecast, public, pg_temp
AS $$
DECLARE
    v_email    text := lower(auth.jwt() ->> 'email');
    v_verified boolean := COALESCE(
        (auth.jwt() -> 'user_metadata' ->> 'email_verified')::boolean,
        (auth.jwt() ->> 'email_verified')::boolean,
        false);
    v_row      app_macro_forecast.allowed_viewer%ROWTYPE;
BEGIN
    SELECT * INTO v_row
    FROM app_macro_forecast.allowed_viewer v
    WHERE lower(v.email) = v_email;

    allowed := v_verified
               AND v_row.email IS NOT NULL
               AND (v_row.expires_at IS NULL OR v_row.expires_at > now());
    expires_at := v_row.expires_at;
    RETURN NEXT;
END;
$$;

CREATE OR REPLACE FUNCTION app_macro_forecast.is_allowed_viewer()
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = app_macro_forecast, public, pg_temp
AS $$
    SELECT a.allowed FROM app_macro_forecast.my_access() a;
$$;

REVOKE ALL ON FUNCTION app_macro_forecast.my_access() FROM PUBLIC;
REVOKE ALL ON FUNCTION app_macro_forecast.is_allowed_viewer() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_macro_forecast.my_access() TO authenticated;
GRANT EXECUTE ON FUNCTION app_macro_forecast.is_allowed_viewer() TO authenticated;

-- 007 のポリシーは is_allowed_viewer() を参照しているので、
-- 関数を差し替えた時点で期限判定が効く(ポリシーの再作成は不要)


-- ------------------------------------------------------------
-- 期限を UI に出すための窓口(007 の v_my_access を2列に拡張)
-- ------------------------------------------------------------
DROP VIEW IF EXISTS public.v_my_access;
CREATE VIEW public.v_my_access
WITH (security_invoker = true) AS
SELECT a.allowed, a.expires_at FROM app_macro_forecast.my_access() a;

REVOKE ALL ON public.v_my_access FROM anon;
GRANT SELECT ON public.v_my_access TO authenticated;

COMMENT ON VIEW public.v_my_access IS
    '呼び出したユーザー自身の閲覧可否と期限。11-9-7節';


-- ------------------------------------------------------------
-- 付与用のヘルパー(所有者だけが使う)
-- ------------------------------------------------------------
-- 手書きの INSERT だと expires_at の付け忘れが起きる。既定30日にして、
-- **何も考えずに実行しても期限が付く**ようにしておく。
--
-- **authenticated には渡さない。** 渡すと、ログインした誰もが自分自身を
-- 許可リストに追加できてしまい、許可リストの意味が消える。
CREATE OR REPLACE FUNCTION app_macro_forecast.grant_viewer(
    p_email text,
    p_days  integer DEFAULT 30,
    p_note  text    DEFAULT NULL
)
RETURNS timestamptz
LANGUAGE plpgsql
AS $$
DECLARE
    v_expires timestamptz := now() + make_interval(days => p_days);
BEGIN
    INSERT INTO app_macro_forecast.allowed_viewer (email, note, expires_at)
    VALUES (lower(p_email), p_note, v_expires)
    ON CONFLICT (email) DO UPDATE
        SET expires_at = EXCLUDED.expires_at,
            note       = COALESCE(EXCLUDED.note, allowed_viewer.note);
    RETURN v_expires;
END;
$$;

REVOKE ALL ON FUNCTION app_macro_forecast.grant_viewer(text, integer, text)
    FROM PUBLIC;

COMMENT ON FUNCTION app_macro_forecast.grant_viewer(text, integer, text) IS
    '閲覧許可を期限付きで付与する。既定30日。所有者のみ実行可。
     例: SELECT app_macro_forecast.grant_viewer(''teacher@univ.ac.jp'', 30, ''採点者'');';
