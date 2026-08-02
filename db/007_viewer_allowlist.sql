-- 閲覧許可リスト(2026-08-02、Kaoruさんの「アプリ側でアカウント作成できないか /
-- Googleアカウントにしたら安全か」への回答として追加)
--
-- 【なぜ必要か】005 のポリシーは `TO authenticated USING (true)` だった。
-- これは「ログインできた人は全員、全データを見てよい」という意味である。
-- この状態では:
--   - アプリにサインアップ画面を付ける  → 誰でも登録して全データを読める
--   - Googleログインにする              → Gmailを持つ全人類がログインできる
-- どちらも「認証(誰であるか)」を強くするだけで、「認可(見てよいか)」は
-- 素通しのままになる。**Googleログインは認可の穴を塞がない。**
--
-- そこで認可を明示的な許可リストに分離する。これを入れた後なら、
-- サインアップを誰にでも開放しても安全である —— 登録はできるが、
-- 許可リストに無い限り0行しか返らない。
--
-- 【メールで持つ理由】`auth.users.id` ではなくメールを鍵にする。
-- **アカウントが存在する前に許可を登録できる**ため。採点者を先に許可して
-- おき、相手が好きな方法(メール登録でもGoogleでも)でログインすれば
-- そのまま見られる、という運用ができる。

CREATE TABLE IF NOT EXISTS app_macro_forecast.allowed_viewer (
    email       TEXT        PRIMARY KEY,
    note        TEXT,
    granted_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- この表自体は誰にも読ませない(RLS有効・ポリシー無し = 所有者以外は全拒否)。
-- 「誰が許可されているか」の一覧は、それ自体が漏らす価値のある情報である
ALTER TABLE app_macro_forecast.allowed_viewer ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE app_macro_forecast.allowed_viewer IS
    '閲覧を許可するメールアドレス。11-9-6節。ここに無いユーザーは
     ログインできてもデータは0行になる';

-- 初期メンバー。追加は Supabase ダッシュボードの SQL Editor か
-- psql から: INSERT INTO app_macro_forecast.allowed_viewer(email, note)
--            VALUES ('someone@example.com', '採点者');
INSERT INTO app_macro_forecast.allowed_viewer (email, note)
VALUES ('kaoru921@outlook.jp', '本人')
ON CONFLICT (email) DO NOTHING;


-- ------------------------------------------------------------
-- 判定関数
-- ------------------------------------------------------------
-- SECURITY DEFINER にする理由: これが無いと、判定のために
-- authenticated へ allowed_viewer の SELECT 権限を与えることになり、
-- **ログインした誰もが許可リストを列挙できてしまう**。
-- 所有者権限で実行し、返すのは真偽値だけにする。
--
-- search_path を固定するのは SECURITY DEFINER 関数の定石。固定しないと
-- 呼び出し側が search_path を差し替えて、別スキーマの同名テーブルを
-- 参照させられる余地が残る。
--
-- email_verified を要求するのは、確認されていないメールを名乗るだけで
-- 許可リストを通過されないようにするため(6-7節と同じで、
-- 「本人だと確認できたか」と「本人だと主張しているか」は別物)。
CREATE OR REPLACE FUNCTION app_macro_forecast.is_allowed_viewer()
RETURNS boolean
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = app_macro_forecast, public, pg_temp
AS $$
    SELECT EXISTS (
        SELECT 1
        FROM app_macro_forecast.allowed_viewer v
        WHERE lower(v.email) = lower(auth.jwt() ->> 'email')
          AND COALESCE((auth.jwt() -> 'user_metadata' ->> 'email_verified')::boolean,
                       (auth.jwt() ->> 'email_verified')::boolean,
                       false)
    );
$$;

REVOKE ALL ON FUNCTION app_macro_forecast.is_allowed_viewer() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_macro_forecast.is_allowed_viewer() TO authenticated;


-- ------------------------------------------------------------
-- 005 のポリシーを許可リスト方式へ差し替える
-- ------------------------------------------------------------
DROP POLICY IF EXISTS authenticated_read ON app_macro_forecast.weekly_prediction;
CREATE POLICY allowed_viewer_read ON app_macro_forecast.weekly_prediction
    FOR SELECT TO authenticated
    USING (app_macro_forecast.is_allowed_viewer());

DROP POLICY IF EXISTS authenticated_read ON app_macro_forecast.judgment;
CREATE POLICY allowed_viewer_read ON app_macro_forecast.judgment
    FOR SELECT TO authenticated
    USING (app_macro_forecast.is_allowed_viewer());

DROP POLICY IF EXISTS authenticated_read ON app_macro_forecast.sector_index;
CREATE POLICY allowed_viewer_read ON app_macro_forecast.sector_index
    FOR SELECT TO authenticated
    USING (app_macro_forecast.is_allowed_viewer());


-- ------------------------------------------------------------
-- 表示層が「0行」と「未承認」を区別するための窓口
-- ------------------------------------------------------------
-- これが無いと、未承認ユーザーには「まだ予測がありません」と出てしまい、
-- 承認待ちなのかデータが無いのか本人にも分からない。
-- 返すのは自分が承認済みかどうかの真偽値だけで、他人の情報は出ない
CREATE OR REPLACE VIEW public.v_my_access
WITH (security_invoker = true) AS
SELECT app_macro_forecast.is_allowed_viewer() AS allowed;

REVOKE ALL ON public.v_my_access FROM anon;
GRANT SELECT ON public.v_my_access TO authenticated;

COMMENT ON VIEW public.v_my_access IS
    '呼び出したユーザー自身が閲覧許可されているか。11-9-6節';
