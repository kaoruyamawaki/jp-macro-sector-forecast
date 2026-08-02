-- 表示層(Vercel)向けの公開ビューと行レベルセキュリティ
-- handoff-summary.md 11-9節、2026-08-02
--
-- 【なぜRLSか】認証をフロントエンドの `if (loggedIn)` だけで実装すると、
-- ブラウザから直接 PostgREST を叩けば迂回できる。anon キーは公開鍵で
-- あり秘密ではないので、「鍵を知らないから読めない」は成立しない。
-- そこで**DB側で拒否する**。未ログイン(anonロール)は0行しか返らない。
--
-- 【なぜ public のビュー越しか】supabase-js が触れるのは
-- 「Exposed schemas」に登録されたスキーマだけで、既定は `public` のみ。
-- `app_macro_forecast` を丸ごと公開すると、表示に不要な
-- `director_training_sample`(学習データ)や `optimization_run` まで
-- APIの表面積に載る。**表示に必要な列だけのビューを public に置く**ほうが
-- 露出が小さい。
--
-- 【security_invoker】既定のビューは所有者権限で実行されるため、
-- 元テーブルのRLSを**素通りしてしまう**。`security_invoker = true` を
-- 付けて呼び出し元のロールで評価させ、下のポリシーを効かせる
-- (PostgreSQL 15以降。Supabaseは17.6)。
--
-- 【書き込みは影響を受けない】パイプラインは DATABASE_URL の
-- `postgres` ロールで繋ぐ。このロールは BYPASSRLS を持つため、
-- `src/repository/write.py` の追記はこれまでどおり通る。

-- ------------------------------------------------------------
-- 1. 元テーブルのRLSを有効化し、認証済みユーザーにのみ読ませる
-- ------------------------------------------------------------
-- ENABLE してポリシーが無い状態は「全員拒否」。先にENABLEしてから
-- ポリシーを足す順序でも、DDLは1トランザクションなので隙間はできない。

ALTER TABLE app_macro_forecast.weekly_prediction ENABLE ROW LEVEL SECURITY;
ALTER TABLE app_macro_forecast.judgment          ENABLE ROW LEVEL SECURITY;
ALTER TABLE app_macro_forecast.sector_index      ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS authenticated_read ON app_macro_forecast.weekly_prediction;
CREATE POLICY authenticated_read ON app_macro_forecast.weekly_prediction
    FOR SELECT TO authenticated USING (true);

DROP POLICY IF EXISTS authenticated_read ON app_macro_forecast.judgment;
CREATE POLICY authenticated_read ON app_macro_forecast.judgment
    FOR SELECT TO authenticated USING (true);

DROP POLICY IF EXISTS authenticated_read ON app_macro_forecast.sector_index;
CREATE POLICY authenticated_read ON app_macro_forecast.sector_index
    FOR SELECT TO authenticated USING (true);

-- ポリシーが評価される前に、そもそもテーブルへ到達できる必要がある
GRANT USAGE ON SCHEMA app_macro_forecast TO authenticated;
GRANT SELECT ON app_macro_forecast.weekly_prediction,
                app_macro_forecast.judgment,
                app_macro_forecast.sector_index
    TO authenticated;

-- ------------------------------------------------------------
-- 2. public に表示用ビューを置く
-- ------------------------------------------------------------

-- 同一 week_start に複数の observed_at がある場合(再計算)は最新の1件だけ見せる。
-- 表示は「今の我々の最善の見立て」を出すので as_of で絞らない
-- (バックテストの読み取りとは目的が違う。scripts/export_json.py と同じ判断)
CREATE OR REPLACE VIEW public.v_weekly_prediction
WITH (security_invoker = true) AS
SELECT DISTINCT ON (week_start)
       week_start, macro_phase, sector_ranking,
       narrative_text, narrative_model, observed_at
FROM app_macro_forecast.weekly_prediction
ORDER BY week_start DESC, observed_at DESC;

-- 判定の内訳。透明性のために出すので rationale も含めるが、
-- prompt_hash は内部キャッシュキーなので出さない
CREATE OR REPLACE VIEW public.v_judgment
WITH (security_invoker = true) AS
SELECT week_start, sector, perspective, model,
       direction, confidence, rationale, status, observed_at
FROM app_macro_forecast.judgment;

-- セクター指数の推移(チャート用)。週×セクターごとに最新の observed_at
CREATE OR REPLACE VIEW public.v_sector_index
WITH (security_invoker = true) AS
SELECT DISTINCT ON (week_start, sector)
       week_start, sector, index_value, num_constituents, num_missing, observed_at
FROM app_macro_forecast.sector_index
ORDER BY week_start, sector, observed_at DESC;

-- ------------------------------------------------------------
-- 3. 権限: authenticated だけに読ませ、anon からは明示的に剥がす
-- ------------------------------------------------------------
-- Supabase は public スキーマの新規オブジェクトに対して anon / authenticated へ
-- 自動で権限を与える既定権限(ALTER DEFAULT PRIVILEGES)を持つ。
-- **黙って anon に読める状態になりうるので、明示的にREVOKEする。**
-- ビュー自体が security_invoker なので anon が読んでも元テーブルのRLSで
-- 0行になるが、二重に塞いでおく(認証の砦を1枚に頼らない)。

REVOKE ALL ON public.v_weekly_prediction, public.v_judgment, public.v_sector_index
    FROM anon;
GRANT SELECT ON public.v_weekly_prediction, public.v_judgment, public.v_sector_index
    TO authenticated;

COMMENT ON VIEW public.v_weekly_prediction IS
    '表示層向け。認証済みユーザーのみ読める(RLS + security_invoker)。11-9節';
COMMENT ON VIEW public.v_judgment IS
    '表示層向け。判定の内訳。認証済みユーザーのみ読める。11-9節';
COMMENT ON VIEW public.v_sector_index IS
    '表示層向け。セクター指数の推移。認証済みユーザーのみ読める。11-9節';
