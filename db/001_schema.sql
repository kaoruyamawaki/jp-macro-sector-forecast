-- 日本株マクロ予測AI: データベーススキーマ
-- 設計根拠: handoff-summary.md 4-12節
--
-- 【最重要】二時点スキーマ(HANDOFF.md ④)
--   event_date  : その事象がいつ起きたか / どの期間を指すか
--   observed_at : 我々がそれを最初に知りえたのはいつか
--   照会は必ず WHERE observed_at <= 対象週の基準日 を通す。これを忘れると
--   静かにルックアヘッドが入り、バックテストのスコアが丸ごと信用できなくなる。
--
-- 【スキーマ分割】(4-12節、2026-07-30)
--   raw                : プロジェクト非依存の一次データ。他プロジェクトはここだけ読めばよい
--   app_macro_forecast : 本プロジェクト固有の派生・成果物
--   raw に本プロジェクト固有の集計(セクター指数など)を持ち込まないこと。
--   raw は追記のみ。訂正時も上書きせず、新しい observed_at で行を追加する。

CREATE SCHEMA IF NOT EXISTS raw;
CREATE SCHEMA IF NOT EXISTS app_macro_forecast;

COMMENT ON SCHEMA raw IS 'プロジェクト非依存の一次データ。追記のみ。他プロジェクトから再利用する前提';
COMMENT ON SCHEMA app_macro_forecast IS '日本株マクロ予測AI固有の派生データ・成果物';


-- ============================================================
-- raw: 一次データ
-- ============================================================

-- 銘柄マスタ(2節)。データ源はJPX公開の data_j.xls(東証上場銘柄一覧)
-- 「現在のプライム全銘柄」を固定母集団とする設計上、event_date による
-- 分類変更履歴の追跡は行わない。observed_at はこの対応表を取得した日。
CREATE TABLE IF NOT EXISTS raw.stock_master (
    symbol          TEXT        NOT NULL,
    name            TEXT        NOT NULL,
    sector_topix17  TEXT        NOT NULL,
    market_segment  TEXT        NOT NULL,
    observed_at     DATE        NOT NULL,
    PRIMARY KEY (symbol, observed_at)
);
COMMENT ON COLUMN raw.stock_master.sector_topix17 IS 'TOPIX-17の17業種区分(2節)。data_j.xls の「17業種区分」列';

-- 日足(立花証券e支店API CLMMfdsGetMarketPriceHistory、20年分)
CREATE TABLE IF NOT EXISTS raw.price_daily (
    symbol       TEXT           NOT NULL,
    event_date   DATE           NOT NULL,  -- 立会日
    open         NUMERIC(14,2),
    high         NUMERIC(14,2),
    low          NUMERIC(14,2),
    close        NUMERIC(14,2),
    volume       BIGINT,
    -- 売買代金。立花証券APIは返さないため v1 では常に NULL(7-3節、2026-07-31)。
    -- weight_i(t) は売買代金ではなく時価総額加重(終値 × EDINETの発行済株式数)に
    -- 変更した。TOPIXが浮動株時価総額加重なので、これは代用ではなく本来の定義。
    -- close × volume で埋めないこと(派生値を raw に入れない。4-12節)
    turnover     NUMERIC(20,2),
    observed_at  DATE           NOT NULL,
    PRIMARY KEY (symbol, event_date, observed_at)
);
CREATE INDEX IF NOT EXISTS idx_price_daily_asof ON raw.price_daily (event_date, observed_at);

-- マクロ時系列(FRED / 日銀)。因果グラフの根ノード(4-1節)
CREATE TABLE IF NOT EXISTS raw.macro_series (
    series_id    TEXT           NOT NULL,
    event_date   DATE           NOT NULL,
    value        NUMERIC(20,6),
    observed_at  DATE           NOT NULL,
    PRIMARY KEY (series_id, event_date, observed_at)
);
CREATE INDEX IF NOT EXISTS idx_macro_series_asof ON raw.macro_series (series_id, observed_at);

-- 企業財務(EDINET API v2、7-1節)
-- observed_at には EDINET の「提出日」を入れる。これが公式に付くため、
-- GDP/CPI のような改訂問題を回避する工夫が不要になる。
-- v1 では metric_key を4項目程度に絞る(net_sales/operating_income/net_income/equity)。
CREATE TABLE IF NOT EXISTS raw.edinet_financial (
    symbol         TEXT         NOT NULL,
    doc_id         TEXT         NOT NULL,  -- EDINETの書類管理番号
    fiscal_period  TEXT         NOT NULL,  -- 例: FY2025Q3
    metric_key     TEXT         NOT NULL,
    value          NUMERIC(24,2),
    unit           TEXT,
    event_date     DATE         NOT NULL,  -- 会計期間末
    observed_at    DATE         NOT NULL,  -- EDINETの提出日
    PRIMARY KEY (symbol, fiscal_period, metric_key, observed_at)
);
CREATE INDEX IF NOT EXISTS idx_edinet_asof ON raw.edinet_financial (symbol, observed_at);

-- ニュース記事(GDELT Context 2.0 API / RSS)
CREATE TABLE IF NOT EXISTS raw.news_article (
    article_id   TEXT         PRIMARY KEY,
    event_date   TIMESTAMPTZ  NOT NULL,   -- 公開日時
    title        TEXT,
    url          TEXT,
    source       TEXT,
    language     TEXT,
    sector_tags  TEXT[],
    body_excerpt TEXT,                    -- Context 2.0 が返す文単位の抜粋(4-12節)
    observed_at  TIMESTAMPTZ  NOT NULL    -- 取得日時
);
CREATE INDEX IF NOT EXISTS idx_news_asof ON raw.news_article (observed_at);


-- ============================================================
-- app_macro_forecast: 本プロジェクト固有
-- ============================================================

-- Tier1の構造化出力(要約ではなく整形。4節)
CREATE TABLE IF NOT EXISTS app_macro_forecast.tier1_summary (
    week_start          DATE   NOT NULL,
    sector              TEXT   NOT NULL,
    summary_text        TEXT,
    source_article_ids  TEXT[],
    observed_at         DATE   NOT NULL,
    PRIMARY KEY (week_start, sector, observed_at)
);

-- Tier2の判定(4-9節のStage 1キャッシュの実体)
-- model はエイリアス(latest等)ではなく日付付きスナップショット文字列を必須とする(6-9節)
-- status は API失敗と neutral棄権を混同しないための分離(6-7節)
CREATE TABLE IF NOT EXISTS app_macro_forecast.judgment (
    week_start   DATE    NOT NULL,
    sector       TEXT    NOT NULL,
    perspective  TEXT    NOT NULL CHECK (perspective IN ('fundamental','technical','sentiment')),
    model        TEXT    NOT NULL,
    direction    TEXT             CHECK (direction IN ('bullish','bearish','neutral')),
    confidence   NUMERIC(5,4)     CHECK (confidence BETWEEN 0 AND 1),
    rationale    TEXT,
    prompt_hash  TEXT    NOT NULL,
    status       TEXT    NOT NULL CHECK (status IN ('success','failed')),
    observed_at  DATE    NOT NULL,
    PRIMARY KEY (week_start, sector, perspective, model, prompt_hash),
    -- status='success' なら direction が必須。失敗を中立と取り違えると p_i にバイアスが乗る(6-7節)
    CONSTRAINT judgment_direction_required_on_success
        CHECK (status <> 'success' OR direction IS NOT NULL)
);

-- Verifierの最終出力(6-5節)。ナラティブはライブ運用時のみ生成し、
-- バックテストの156週では生成しない(採点はスピアマン順位相関のみのため)
CREATE TABLE IF NOT EXISTS app_macro_forecast.weekly_prediction (
    week_start      DATE   NOT NULL,
    sector_ranking  JSONB  NOT NULL,
    macro_phase     TEXT,
    narrative_text  TEXT,
    narrative_model TEXT,              -- スナップショットバージョン固定(6-9節)
    observed_at     DATE   NOT NULL,
    PRIMARY KEY (week_start, observed_at)
);

-- ゲノム最適化の試行記録(4-6節、22パラメータ)
CREATE TABLE IF NOT EXISTS app_macro_forecast.optimization_run (
    run_id       TEXT        PRIMARY KEY,
    genome_json  JSONB       NOT NULL,
    score        NUMERIC(10,6),
    observed_at  TIMESTAMPTZ NOT NULL
);

-- 指示役のLoRA蒸留学習データ(6-10節)
-- split 列が「検証期間52週を学習に混ぜない」保証の実体。
-- ゲートで落ちたサンプルも gate_reason 付きで残し、ゲートの厳しさを後から評価できるようにする。
CREATE TABLE IF NOT EXISTS app_macro_forecast.director_training_sample (
    sample_id         BIGSERIAL PRIMARY KEY,
    week_start        DATE   NOT NULL,
    sector            TEXT   NOT NULL,
    perspective       TEXT   NOT NULL,
    input_context     TEXT   NOT NULL,
    instruction_text  TEXT   NOT NULL,
    teacher_model     TEXT   NOT NULL,   -- スナップショットバージョン固定(6-9節と同じ要件)
    gate_status       TEXT   NOT NULL CHECK (gate_status IN ('passed','rejected')),
    gate_reason       TEXT,
    split             TEXT   NOT NULL CHECK (split IN ('train','holdout')),
    event_date        DATE   NOT NULL,
    observed_at       DATE   NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_training_split
    ON app_macro_forecast.director_training_sample (split, gate_status);
