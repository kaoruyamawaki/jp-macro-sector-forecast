-- セクター指数(handoff-summary.md 4-12節「セクター指数の作り方」)
--
-- 2026-07-31に売買代金加重→時価総額加重(発行済株式数×終値)へ変更済み
-- (立花証券APIがturnoverを返さないため。4-12節末尾「判明した設計上の欠落」参照)。
-- TOPIXそのものと同じ浮動株時価総額加重であり、代用ではなく本来の定義。
--
-- app_macro_forecast に置く(raw ではない): これは本プロジェクト固有の集計であり、
-- raw はプロジェクト非依存の一次データのみを置く場所という4-12節の分割ルールに従う。
--
-- week_start / observed_at は他の app_macro_forecast テーブル(tier1_summary・
-- judgment・weekly_prediction)と同じ形。week_start = このセクター指数が対象と
-- する週。observed_at = この値をいつ計算したか。raw と同じく追記のみとし、
-- 再計算しても上書きせず新しい observed_at の行を追加する。
CREATE TABLE IF NOT EXISTS app_macro_forecast.sector_index (
    week_start        DATE           NOT NULL,
    sector            TEXT           NOT NULL,
    index_value       NUMERIC(24,2)  NOT NULL,  -- Σ 時価総額(円)
    num_constituents  INTEGER        NOT NULL,  -- 時価総額を計算できた構成銘柄数
    num_missing       INTEGER        NOT NULL,  -- 価格または発行済株式数が欠けていた銘柄数
    observed_at       DATE           NOT NULL,
    PRIMARY KEY (week_start, sector, observed_at)
);
CREATE INDEX IF NOT EXISTS idx_sector_index_asof
    ON app_macro_forecast.sector_index (week_start, observed_at);

COMMENT ON TABLE app_macro_forecast.sector_index IS
    'セクター指数(浮動株時価総額加重)。4-12節。raw ではなく本プロジェクト固有の集計';
COMMENT ON COLUMN app_macro_forecast.sector_index.num_missing IS
    '価格(raw.price_daily)または発行済株式数(raw.edinet_financial)が
     as_of時点で欠けていたため時価総額を計算できなかった構成銘柄数。
     0でなくても異常ではない(新規上場・未提出等)が、多い場合は指数の
     信頼性を疑う診断値として使う';
