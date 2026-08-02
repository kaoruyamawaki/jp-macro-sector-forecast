-- grant_viewer の search_path を固定する(2026-08-03 セキュリティチェックで対応)
--
-- Supabase のセキュリティアドバイザリが「Function Search Path Mutable」を
-- 警告した。008 で作った3関数のうち my_access / is_allowed_viewer は
-- SECURITY DEFINER の定石として固定済みだったが、grant_viewer だけ
-- 未固定だった。
--
-- 【実害は小さいが直す理由】grant_viewer は PUBLIC から REVOKE 済みで
-- 所有者しか実行できないため、search_path を差し替えられる相手も所有者
-- 自身しかいない。それでも固定するのは、(1) 対応が1行で済む、
-- (2) 「この関数だけ例外」という状態は後から読む人に理由の説明を強いる、
-- (3) アドバイザリの警告を消しておけば、将来本物の警告が出たときに
-- 埋もれない、の3点による。

ALTER FUNCTION app_macro_forecast.grant_viewer(text, integer, text)
    SET search_path = app_macro_forecast, public, pg_temp;
