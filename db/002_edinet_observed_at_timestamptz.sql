-- raw.edinet_financial.observed_at を DATE → TIMESTAMPTZ に変更(2026-07-31)
--
-- 【理由】原本と訂正報告書が同じ日に提出される事例が実在する(APIで実測):
--   2026-06-23 secCode 35710 : S100YGQR(有報) 10:05 → S100YIBK(訂正有報) 15:49
--   2026-06-24 secCode 336A0 : S100YITF(有報) 13:29 → S100YJGF(訂正有報) 17:01
-- どちらも同一期末なので fiscal_period も一致し、observed_at が DATE だと
-- 主キー (symbol, fiscal_period, metric_key, observed_at) が衝突する。
-- ON CONFLICT DO NOTHING の結果、**訂正前の誤った値の方が残る**。
--
-- submitDateTime は分まで持っている(10:05 と 15:49)ので、時刻を捨てなければ
--   ・両方の版が行として残る
--   ・読み取り側の DISTINCT ON ... ORDER BY observed_at DESC が自動的に訂正後を選ぶ
--     (doc_id を主キーに足す案だと、同日2行のどちらを採るかが不定になり
--      別途タイブレークが要る。時刻を持たせる方が素直)
--   ・news_article.observed_at が既に TIMESTAMPTZ なのでスキーマ内で一貫する
--
-- 【タイムゾーン】EDINET の submitDateTime は JST(日本時間)。
-- タイムゾーンを付けずに入れるとサーバのタイムゾーン(このDockerではUTC)と
-- 解釈され9時間ずれる。日付境界をまたぐと as_of 比較が1日ずれるため、
-- 取り込み側で明示的に +09:00 を付ける(src/ingest/edinet.py)。
--
-- 既存行は DATE なので、その日の JST 00:00 として変換する。取り込み時の
-- 時刻情報は失われているが、この移行時点の既存行は検証用データのみ。

ALTER TABLE raw.edinet_financial
    ALTER COLUMN observed_at TYPE TIMESTAMPTZ
    USING (observed_at::timestamp AT TIME ZONE 'Asia/Tokyo');

COMMENT ON COLUMN raw.edinet_financial.observed_at IS
    'EDINETの提出日時(submitDateTime、JST)。同日中の原本→訂正を区別するため時刻まで保持する';
