-- メール確認の判定を「トークンの申告」から「サーバー側の事実」へ移す
-- (2026-08-02。閲覧用アカウントを配る運用を検討した際に発見)
--
-- 【何が問題だったか】008 の my_access() は
-- `auth.jwt() -> 'user_metadata' ->> 'email_verified'` を見ていた。
-- これはメール+パスワードで**自分で登録した**ユーザーには入るが、
-- **Supabaseダッシュボードの「Add user」で作ったアカウントでは
-- user_metadata が空になることがある**。その場合 email_verified が
-- 読めず、`email_confirmed_at` が入っていても allowed=false になり、
-- **正しく作ったアカウントが何も見られない**。
--
-- 採点者向けに閲覧用アカウントを1つ作って配る運用では、まさに
-- ダッシュボードでアカウントを作ることになるため、この経路を踏む。
--
-- 【なぜ auth.users を見るほうが正しいか】user_metadata はトークンに
-- 載って運ばれてくる**申告**である。対して auth.users.email_confirmed_at は
-- サーバーが持っている**事実**で、プロバイダ(メール/Google/その他)や
-- 作成経路(自己登録/ダッシュボード/Admin API)に依存しない。
-- 6-7節の「主張していること」と「確認できたこと」を混同しない、と同じ話。
--
-- auth.uid() は JWT の sub を読むが、この署名は GoTrue が検証済みなので
-- 「誰であるか」の入口としては信頼してよい。信頼しないのは
-- **その先に付いてくる自己申告の属性**のほうである。

CREATE OR REPLACE FUNCTION app_macro_forecast.my_access()
RETURNS TABLE (allowed boolean, expires_at timestamptz)
LANGUAGE plpgsql
STABLE
SECURITY DEFINER
SET search_path = app_macro_forecast, public, pg_temp
AS $$
DECLARE
    v_uid      uuid := auth.uid();
    v_email    text;
    v_verified boolean := false;
    v_row      app_macro_forecast.allowed_viewer%ROWTYPE;
BEGIN
    -- 未ログイン(anon)はここで終わり
    IF v_uid IS NULL THEN
        allowed := false;
        expires_at := NULL;
        RETURN NEXT;
        RETURN;
    END IF;

    SELECT lower(u.email), u.email_confirmed_at IS NOT NULL
      INTO v_email, v_verified
      FROM auth.users u
     WHERE u.id = v_uid;

    IF v_email IS NULL THEN
        allowed := false;
        expires_at := NULL;
        RETURN NEXT;
        RETURN;
    END IF;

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

-- 権限は 008 のまま(所有者以外は authenticated の EXECUTE のみ)。
-- CREATE OR REPLACE は既存の権限を保持するので付け直しは不要だが、
-- 明示しておく
REVOKE ALL ON FUNCTION app_macro_forecast.my_access() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION app_macro_forecast.my_access() TO authenticated;

COMMENT ON FUNCTION app_macro_forecast.my_access() IS
    '呼び出したユーザー自身の閲覧可否と期限。メール確認の判定は
     auth.users.email_confirmed_at(サーバー側の事実)を見る。11-9-8節';
