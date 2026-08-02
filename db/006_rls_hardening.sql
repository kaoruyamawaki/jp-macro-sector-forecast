-- RLS の全テーブル有効化(2026-08-02 セキュリティチェックで追加)
--
-- 【現状は到達不能、しかし有効化する理由】raw.* と下記3テーブルは
-- PostgREST の公開スキーマ(public のみ)に載っておらず、anon /
-- authenticated への GRANT も無いため、今はAPIから読めない。
-- それでも RLS を有効化しておくのは、**守りを「設定の組み合わせ」に
-- 依存させない**ため。将来 Exposed schemas に追加した瞬間、あるいは
-- うっかり GRANT した瞬間に、RLS が無ければ全行が露出する。
-- RLS有効・ポリシー無しは「非所有者は全員拒否」なので、その事故を
-- 1枚で止められる。
--
-- 【パイプラインへの影響は無い】書き込み・読み取りとも DATABASE_URL の
-- postgres ロール(所有者、BYPASSRLS)で行うため、この変更で挙動は
-- 変わらない(db/005 と同じ理屈)。ローカルDBも接続ユーザーが所有者
-- なので同様に影響しない。

ALTER TABLE raw.stock_master        ENABLE ROW LEVEL SECURITY;
ALTER TABLE raw.price_daily         ENABLE ROW LEVEL SECURITY;
ALTER TABLE raw.macro_series        ENABLE ROW LEVEL SECURITY;
ALTER TABLE raw.news_article        ENABLE ROW LEVEL SECURITY;
ALTER TABLE raw.edinet_financial    ENABLE ROW LEVEL SECURITY;

-- 表示層が読まない3テーブル(005 の対象外だったもの)。
-- 特に director_training_sample は学習データ、optimization_run は
-- ゲノム(研究の中身)なので、表示用より一段厳しく「誰にも読ませない」
ALTER TABLE app_macro_forecast.tier1_summary            ENABLE ROW LEVEL SECURITY;
ALTER TABLE app_macro_forecast.optimization_run         ENABLE ROW LEVEL SECURITY;
ALTER TABLE app_macro_forecast.director_training_sample ENABLE ROW LEVEL SECURITY;
