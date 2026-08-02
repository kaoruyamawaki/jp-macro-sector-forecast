-- price_daily.observed_at の訂正(handoff-summary.md 7-3節「欠落③」、2026-08-01)
--
-- 【何が壊れていたか】src/ingest/tachibana_prices.py が observed_at に
-- **取得を実行した日**を入れていた。結果、8,095,044行の observed_at が
-- 2026-07-31 / 2026-08-01 の2種類しか無く、event_date は25年分に広がっていた。
-- 読み取りは全て observed_at <= as_of を通すため、**過去のどの週からも
-- 株価が1行も見えない**。4-8節の156週バックテスト全体が動かない状態だった。
--
-- 【なぜ event_date + 1 か】終値は当日15時に公開されるので厳密には
-- event_date 当日から知りうるが、observed_at は DATE 粒度で「15時以降」を
-- 表現できない。翌日にしておけば当日中の値を覗くことが原理的に起きない。
-- src/ingest/jgb.py が同じ理由で「翌営業日」を採っており、流儀を揃える。
-- 週次サイクルには影響しない(金曜の終値 → observed_at は土曜 → 月曜の
-- as_of から見える)。
--
-- 【なぜ UPDATE ではないか】raw は追記のみで、既存行の書き換えは
-- 「その時点で我々が何を知っていたか」を後から改変する行為にあたる
-- (src/repository/write.py の冒頭)。取得スクリプトのバグを直す場合は
-- 明示的に DELETE してから入れ直す、というのがそこで定めた手順。
-- 値そのものは正しく observed_at 列だけが誤っているため、APIの再取得は不要。
--
-- 【DELETE のガードが必須】event_date + 1 が取得日と一致する行が 1,559 行ある
-- (全銘柄の最終取引日 2026-07-31 → observed_at 2026-08-01)。これらは
-- INSERT 側が ON CONFLICT DO NOTHING で弾くため既存行のまま残るが、
-- DELETE の条件を observed_at IN (...) だけにすると**その正しい行まで消える**。
-- observed_at <> event_date + 1 を必ず付けること。

BEGIN;

-- 正しい observed_at を持つ行を追加する。既に正しい 1,559 行は衝突して何もしない
INSERT INTO raw.price_daily
    (symbol, event_date, open, high, low, close, volume, turnover, observed_at)
SELECT symbol, event_date, open, high, low, close, volume, turnover, event_date + 1
FROM raw.price_daily
WHERE observed_at IN (DATE '2026-07-31', DATE '2026-08-01')
ON CONFLICT (symbol, event_date, observed_at) DO NOTHING;

-- 取得日が入った誤った行だけを消す(上記のガードに注意)
DELETE FROM raw.price_daily
WHERE observed_at IN (DATE '2026-07-31', DATE '2026-08-01')
  AND observed_at <> event_date + 1;

COMMIT;
