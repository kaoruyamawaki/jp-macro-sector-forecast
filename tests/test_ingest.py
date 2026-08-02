"""
取得スクリプト(src/ingest)のテスト

パース処理はネットワーク非依存で検証する(実APIはCIで不安定になり
FREDのキーも要るため、実測レスポンス・CSVの断片をフィクスチャに埋め込む)。
核心は observed_at の正しさ(HANDOFF.md ④):
FRED は realtime_start、MOF は翌営業日の導出を取り違えていないこと。

insert_macro_series の冪等性テストのみ実DB(ffp-postgres)を使う
(tests/test_repository.py と同じ流儀)。
"""

import argparse
import datetime as dt
import zipfile
from decimal import Decimal

import pytest

from src.ingest.edinet import (
    JST,
    build_rows,
    parse_submit_datetime,
    fiscal_period_label,
    parse_metrics,
    period_end_from_csv_name,
    read_financial_csv,
    select_documents,
    to_symbol,
)
from src.ingest.fred import build_chunks, parse_observations
from src.ingest.jgb import next_business_day, parse_jgb_csv, parse_wareki
from src.ingest.jpx import normalize_code, parse_stock_master, write_symbols_file
from src.ingest.tachibana_prices import _resolve_symbols
from src.repository import (
    get_connection,
    get_macro_series,
    get_stock_master,
    insert_macro_series,
    insert_stock_master,
)

# ------------------------------------------------------------
# FRED: observed_at = realtime_start の対応付け
# ------------------------------------------------------------

# 実測レスポンスの断片(DGS10、realtime窓指定あり)。
# 金曜分(07-24)の初公表が月曜(07-27)になっている点が本物の挙動
FRED_OBSERVATIONS = [
    {"realtime_start": "2026-07-21", "realtime_end": "2026-07-30",
     "date": "2026-07-20", "value": "4.60"},
    {"realtime_start": "2026-07-22", "realtime_end": "2026-07-30",
     "date": "2026-07-21", "value": "4.63"},
    {"realtime_start": "2026-07-27", "realtime_end": "2026-07-30",
     "date": "2026-07-24", "value": "4.69"},
    {"realtime_start": "2026-07-30", "realtime_end": "2026-07-30",
     "date": "2026-07-23", "value": "."},  # 祝日等の欠測
]


def test_fred_parse_maps_realtime_start_to_observed_at():
    """realtime_start → observed_at、date → event_date の対応を取り違えていないこと。"""
    rows = parse_observations("DGS10", FRED_OBSERVATIONS)
    first = rows[0]
    assert first["series_id"] == "DGS10"
    assert first["event_date"] == dt.date(2026, 7, 20)
    assert first["observed_at"] == dt.date(2026, 7, 21)  # 初公表日。dateではない
    assert first["value"] == Decimal("4.60")
    # 金曜観測の初公表は月曜
    friday = [r for r in rows if r["event_date"] == dt.date(2026, 7, 24)][0]
    assert friday["observed_at"] == dt.date(2026, 7, 27)
    # 全行で公表は観測より後
    assert all(r["observed_at"] > r["event_date"] for r in rows)


def test_fred_parse_skips_missing_values():
    """欠測値 "." の行が投入対象にならないこと。"""
    rows = parse_observations("DGS10", FRED_OBSERVATIONS)
    assert len(rows) == 3
    assert dt.date(2026, 7, 23) not in {r["event_date"] for r in rows}


def test_fred_chunks_within_vintage_limit():
    """チャンクの realtime 窓が2000ヴィンテージ(営業日)制限に収まること。

    日次系列は営業日ごとにヴィンテージが増えるため、窓内の営業日数の
    上界(暦日×5/7+端数)が2000未満であることを確認する。
    """
    today = dt.date(2026, 7, 30)
    chunks = build_chunks(dt.date(2020, 1, 1), today, today=today)
    assert len(chunks) >= 3  # 6.5年分が複数チャンクに割れている
    prev_end = None
    for obs_start, obs_end, rt_start, rt_end in chunks:
        # realtime窓の営業日数の上界が制限内
        span_days = (rt_end - rt_start).days + 1
        business_days_upper = span_days * 5 / 7 + 5
        assert business_days_upper < 2000
        # 罠(D)対策: rt_start が観測窓開始と一致(切り詰めによる嘘のobserved_at防止)
        assert rt_start == obs_start
        # 観測窓が隙間なく連続していること
        if prev_end is not None:
            assert obs_start == prev_end + dt.timedelta(days=1)
        prev_end = obs_end
    assert chunks[0][0] == dt.date(2020, 1, 1)
    assert chunks[-1][1] == today


# ------------------------------------------------------------
# MOF: 和暦変換・欠測スキップ・翌営業日導出
# ------------------------------------------------------------

# 実CSVの構造を再現した断片(1行目タイトル、2行目ヘッダ、和暦日付、"-"欠測)
MOF_CSV_FIXTURE = "\n".join([
    "国債金利情報,,,,,,,,,,,,,,,",
    "基準日,1年,2年,3年,4年,5年,6年,7年,8年,9年,10年,15年,20年,25年,30年,40年",
    # 30年が "-"(当時は発行されていない)
    "R2.1.6,-0.131,-0.128,-0.125,-0.115,-0.106,-0.088,-0.061,-0.038,-0.016,0.007,0.211,0.300,0.410,-,-",
    # 金曜日(2026-06-26)。observed_at が月曜になることの検証に使う
    "R8.6.26,1.160,1.375,1.520,1.750,1.930,2.070,2.225,2.390,2.545,2.68,3.265,3.620,3.700,3.760,3.800",
    "R8.6.30,1.165,1.382,1.531,1.755,1.937,2.075,2.231,2.398,2.553,2.69,3.271,3.625,3.705,3.765,3.805",
])


def test_wareki_conversion_all_eras():
    """S/H/R 三元号の変換。改元の境界年(S64/H1、H31/R1)を含めて確認する。"""
    assert parse_wareki("S49.9.24") == dt.date(1974, 9, 24)   # 昭和 = +1925
    assert parse_wareki("S64.1.5") == dt.date(1989, 1, 5)     # 昭和最終年
    assert parse_wareki("H1.1.9") == dt.date(1989, 1, 9)      # 平成元年 = +1988
    assert parse_wareki("H31.4.26") == dt.date(2019, 4, 26)   # 平成最終年
    assert parse_wareki("R1.5.7") == dt.date(2019, 5, 7)      # 令和元年 = +2018
    assert parse_wareki("R8.6.30") == dt.date(2026, 6, 30)    # 令和 = +2018


def test_mof_hyphen_tenor_skipped():
    """値が "-" の年限は行を作らないこと(R2.1.6 の30年)。"""
    rows = parse_jgb_csv(MOF_CSV_FIXTURE, dt.date(2020, 1, 1), dt.date(2026, 12, 31))
    jan6 = [r for r in rows if r["event_date"] == dt.date(2020, 1, 6)]
    assert {r["series_id"] for r in jan6} == {"JGB2Y", "JGB10Y"}  # JGB30Y は欠測


def test_mof_parses_target_tenors_only():
    """取り込むのは 2年・10年・30年 の3本のみで、値の対応が正しいこと。"""
    rows = parse_jgb_csv(MOF_CSV_FIXTURE, dt.date(2020, 1, 1), dt.date(2026, 12, 31))
    by_key = {(r["series_id"], r["event_date"]): r["value"] for r in rows}
    assert by_key[("JGB2Y", dt.date(2026, 6, 30))] == Decimal("1.382")
    assert by_key[("JGB10Y", dt.date(2026, 6, 30))] == Decimal("2.69")
    assert by_key[("JGB30Y", dt.date(2026, 6, 30))] == Decimal("3.765")
    assert {r["series_id"] for r in rows} == {"JGB2Y", "JGB10Y", "JGB30Y"}


def test_mof_observed_at_is_next_business_day():
    """observed_at = event_date の翌営業日。特に金曜観測が月曜公表になること。"""
    rows = parse_jgb_csv(MOF_CSV_FIXTURE, dt.date(2020, 1, 1), dt.date(2026, 12, 31))
    # 月曜(2020-01-06)の観測 → 火曜(2020-01-07)
    mon = [r for r in rows if r["event_date"] == dt.date(2020, 1, 6)][0]
    assert mon["observed_at"] == dt.date(2020, 1, 7)
    # 金曜(2026-06-26)の観測 → 土日を跨いで月曜(2026-06-29)
    assert dt.date(2026, 6, 26).weekday() == 4  # フィクスチャが本当に金曜であること
    fri = [r for r in rows if r["event_date"] == dt.date(2026, 6, 26)][0]
    assert fri["observed_at"] == dt.date(2026, 6, 29)
    assert fri["observed_at"].weekday() == 0


def test_next_business_day_skips_weekend():
    assert next_business_day(dt.date(2026, 6, 25)) == dt.date(2026, 6, 26)  # 木→金
    assert next_business_day(dt.date(2026, 6, 26)) == dt.date(2026, 6, 29)  # 金→月
    assert next_business_day(dt.date(2026, 6, 27)) == dt.date(2026, 6, 29)  # 土→月


# ------------------------------------------------------------
# EDINET: CSVパース・当期/連結の選択・二時点の対応付け
# ------------------------------------------------------------

_EDINET_HEADER = (
    '"要素ID"\t"項目名"\t"コンテキストID"\t"相対年度"\t"連結・個別"\t'
    '"期間・時点"\t"ユニットID"\t"単位"\t"値"'
)


def _edinet_csv(rows: list[tuple[str, ...]]) -> str:
    """実測フォーマット(タブ区切り・全フィールドクォート)のCSV本文を組む。

    行は5要素(単位は既定の「円」)か、6要素目で単位を指定する。
    株数の行は実CSVで「単位」列が空(通貨ではない)なので "" を渡す。
    """
    lines = [_EDINET_HEADER]
    for row in rows:
        elem, ctx, rel, cons, value = row[:5]
        unit = row[5] if len(row) > 5 else "円"
        lines.append(
            f'"{elem}"\t"項目名"\t"{ctx}"\t"{rel}"\t"{cons}"\t"期間"\t"JPY"\t"{unit}"\t"{value}"'
        )
    return "\n".join(lines)


# 実書類(倉敷紡績 S100SUTC 四半期報告書)の値を再現した断片。
# 前期(Prior1YTDDuration)とセグメント内訳(...Member)が混入している状態
EDINET_CSV_FIXTURE = _edinet_csv([
    ("jppfs_cor:NetSales", "Prior1YTDDuration", "前年度同四半期累計期間", "連結", "113876000000"),
    ("jppfs_cor:NetSales", "CurrentYTDDuration", "当四半期累計期間", "連結", "112974000000"),
    ("jppfs_cor:NetSales", "CurrentYTDDuration_ReportableSegmentsMember", "当四半期累計期間", "連結", "114566000000"),
    ("jppfs_cor:NetSales", "CurrentYTDDuration_NonConsolidatedMember", "当四半期累計期間", "個別", "99999000000"),
    ("jppfs_cor:OperatingIncome", "CurrentYTDDuration", "当四半期累計期間", "連結", "6308000000"),
    ("jppfs_cor:ProfitLossAttributableToOwnersOfParent", "CurrentYTDDuration", "当四半期累計期間", "連結", "4697000000"),
    ("jppfs_cor:NetAssets", "CurrentQuarterInstant", "当四半期会計期間末", "連結", "111589000000"),
    ("jppfs_cor:NetAssets", "Prior1YearInstant", "前期末", "連結", "102907000000"),
])


def test_edinet_parse_selects_current_period():
    """当期(CurrentYTD/CurrentQuarter)が選ばれ、前期の値が混入しないこと(1年ずれ検出)。"""
    metrics = parse_metrics(EDINET_CSV_FIXTURE)
    assert metrics["net_sales"] == (Decimal("112974000000"), "円")       # 前期 113876000000 ではない
    assert metrics["operating_income"] == (Decimal("6308000000"), "円")
    assert metrics["net_income"] == (Decimal("4697000000"), "円")
    assert metrics["equity"] == (Decimal("111589000000"), "円")          # 前期末 102907000000 ではない


def test_edinet_parse_prefers_consolidated():
    """連結(サフィックス無し)が個別(_NonConsolidatedMember)より優先されること。
    セグメント内訳等の他の Member 付きコンテキストは合計値でないため無視すること。"""
    metrics = parse_metrics(EDINET_CSV_FIXTURE)
    assert metrics["net_sales"][0] == Decimal("112974000000")  # 個別 99999000000 でもセグメント計 114566000000 でもない
    # 連結が無い会社(実測: イオン北海道)は個別にフォールバックする
    solo = _edinet_csv([
        ("jppfs_cor:NetSales", "CurrentYearDuration_NonConsolidatedMember", "当期", "個別", "380063000000"),
    ])
    assert parse_metrics(solo)["net_sales"][0] == Decimal("380063000000")


def test_edinet_parse_skips_blank_and_dash_values():
    """値が空・"－"(全角)・"-" の行は投入対象にならないこと。"""
    text = _edinet_csv([
        ("jppfs_cor:NetSales", "CurrentYearDuration", "当期", "連結", "－"),
        ("jppfs_cor:OperatingIncome", "CurrentYearDuration", "当期", "連結", "-"),
        ("jppfs_cor:NetAssets", "CurrentYearInstant", "当期末", "連結", ""),
        ("jppfs_cor:ProfitLoss", "CurrentYearDuration", "当期", "連結", "3732000000"),
    ])
    metrics = parse_metrics(text)
    assert set(metrics) == {"net_income"}  # 取れた項目だけ返す(全部揃わなくても捨てない)
    assert metrics["net_income"][0] == Decimal("3732000000")


# 実書類(S100SUTC / S100XL3D)の値を再現した株数の断片(7-3節)。
# - 発行済株式数は FilingDateInstant(既存の「当期」ホワイトリスト外。
#   コンテキストを metric ごとに許容しないと静かに0件になる罠)
# - _OrdinaryShareMember 付きは素の行と同値の重複
# - 自己株式は _Row1Member/_Row2Member が内訳で、素の行が合計
# - 株数の行は「単位」列が空、「連結・個別」列は「その他」(実測)
EDINET_SHARES_FIXTURE_ROWS = [
    ("jpcrp_cor:NumberOfIssuedSharesAsOfFilingDateIssuedSharesTotalNumberOfSharesEtc",
     "FilingDateInstant", "提出日時点", "その他", "19000000", ""),
    ("jpcrp_cor:NumberOfIssuedSharesAsOfFilingDateIssuedSharesTotalNumberOfSharesEtc",
     "FilingDateInstant_OrdinaryShareMember", "提出日時点", "その他", "19000000", ""),
    ("jpcrp_cor:TotalNumberOfSharesHeldTreasurySharesEtc",
     "CurrentQuarterInstant", "当四半期会計期間末", "その他", "1112400", ""),
    ("jpcrp_cor:TotalNumberOfSharesHeldTreasurySharesEtc",
     "CurrentQuarterInstant_Row1Member", "当四半期会計期間末", "その他", "1083700", ""),
    ("jpcrp_cor:TotalNumberOfSharesHeldTreasurySharesEtc",
     "CurrentQuarterInstant_Row2Member", "当四半期会計期間末", "その他", "28700", ""),
]


def test_edinet_issued_shares_uses_filing_date_context():
    """FilingDateInstant の行が採用されること。

    このコンテキストは既存4項目の「当期」ホワイトリストに無いため、
    要素IDを候補に足すだけの実装だとエラーにならず静かに0件になる
    (この罠を捕まえるためのテスト)。
    """
    metrics = parse_metrics(_edinet_csv(EDINET_SHARES_FIXTURE_ROWS))
    assert "issued_shares" in metrics
    assert metrics["issued_shares"][0] == Decimal("19000000")


def test_edinet_issued_shares_prefers_filing_date_over_fiscal_year_end():
    """AsOfFilingDate(提出日現在)が AsOfFiscalYearEnd(期末現在)より優先され、
    AsOfFilingDate が無い書類では AsOfFiscalYearEnd にフォールバックすること。
    優先の理由: observed_at = 提出日時と値の基準時点が意味的に揃う。"""
    both = _edinet_csv(EDINET_SHARES_FIXTURE_ROWS + [
        ("jpcrp_cor:NumberOfIssuedSharesAsOfFiscalYearEndIssuedSharesTotalNumberOfSharesEtc",
         "FilingDateInstant", "提出日時点", "その他", "18900000", ""),
    ])
    assert parse_metrics(both)["issued_shares"][0] == Decimal("19000000")
    only_fye = _edinet_csv([
        ("jpcrp_cor:NumberOfIssuedSharesAsOfFiscalYearEndIssuedSharesTotalNumberOfSharesEtc",
         "FilingDateInstant", "提出日時点", "その他", "229755057", ""),  # 実測: S100XL3D と同オーダー
    ])
    assert parse_metrics(only_fye)["issued_shares"][0] == Decimal("229755057")


def test_edinet_issued_shares_member_suffix_rows_excluded():
    """_OrdinaryShareMember 等のサフィックス付き重複行は採用されず、
    素の行が1つだけ採られること(既存の Member 除外方針に乗る)。"""
    # Member 行だけしか無ければ採らない(素の行の値が Member 行から来ていない証明)
    member_only = _edinet_csv([
        ("jpcrp_cor:NumberOfIssuedSharesAsOfFilingDateIssuedSharesTotalNumberOfSharesEtc",
         "FilingDateInstant_OrdinaryShareMember", "提出日時点", "その他", "77777", ""),
    ])
    assert "issued_shares" not in parse_metrics(member_only)
    # 素の行と Member 行が両方あれば素の行の値になる
    metrics = parse_metrics(_edinet_csv(EDINET_SHARES_FIXTURE_ROWS))
    assert metrics["issued_shares"][0] == Decimal("19000000")


def test_edinet_treasury_shares_takes_total_not_breakdown():
    """自己株式は _Row1Member/_Row2Member の内訳ではなく素の合計行が採られること
    (実測: 1,083,700 + 28,700 = 1,112,400 が素の行)。"""
    metrics = parse_metrics(_edinet_csv(EDINET_SHARES_FIXTURE_ROWS))
    assert metrics["treasury_shares"][0] == Decimal("1112400")
    assert metrics["treasury_shares"][0] not in (Decimal("1083700"), Decimal("28700"))


def test_edinet_share_unit_is_kabu_not_empty():
    """株数項目の unit が「株」になること(CSVの「単位」列は空。空文字を
    DBに入れない約束のため、要素IDから自明な「株」で確定させる)。"""
    metrics = parse_metrics(_edinet_csv(EDINET_SHARES_FIXTURE_ROWS))
    assert metrics["issued_shares"][1] == "株"
    assert metrics["treasury_shares"][1] == "株"


def test_edinet_existing_metrics_unchanged_by_share_contexts():
    """既存4項目のコンテキスト選択が変わっていないこと。

    - 株数の行が混ざっても既存4項目の値は従来どおり(前期 Prior1YTDDuration が
      混入しないことを含む)
    - 既存4項目が FilingDateInstant の値を拾わないこと(許容コンテキストの
      拡張が metric 単位に閉じている証明)
    """
    combined = _edinet_csv(EDINET_SHARES_FIXTURE_ROWS) + "\n" + "\n".join(
        EDINET_CSV_FIXTURE.splitlines()[1:])  # ヘッダ重複を除いて結合
    metrics = parse_metrics(combined)
    assert metrics["net_sales"] == (Decimal("112974000000"), "円")   # 前期値でない
    assert metrics["equity"] == (Decimal("111589000000"), "円")      # 前期末でない
    assert metrics["issued_shares"][0] == Decimal("19000000")
    assert metrics["treasury_shares"][0] == Decimal("1112400")
    # 既存項目の要素が FilingDateInstant で現れても採らない
    leaked = _edinet_csv([
        ("jppfs_cor:NetSales", "FilingDateInstant", "提出日時点", "その他", "12345"),
        ("jppfs_cor:NetSales", "Prior1YTDDuration", "前年度同四半期累計期間", "連結", "113876000000"),
    ])
    assert "net_sales" not in parse_metrics(leaked)


def test_edinet_select_documents_skips_no_sec_code():
    """secCode が None(非上場)や対象外種別・CSV無し・同一docIDの二重掲載を
    スキップすること。"""
    base = {"docID": "S100A", "docTypeCode": "120", "secCode": "75120",
            "csvFlag": "1", "withdrawalStatus": "0"}
    results = [
        base,
        {**base, "docID": "S100B", "secCode": None},       # 投資信託等
        {**base, "docID": "S100C", "docTypeCode": "030"},  # 有価証券届出書(対象外)
        {**base, "docID": "S100D", "csvFlag": "0"},        # type=5 のCSVが無い
        {**base, "docID": "S100E", "docTypeCode": "160"},
        base,                                              # 二重掲載(実測: S100Y3V3)
    ]
    selected = select_documents(results)
    assert [d["docID"] for d in selected] == ["S100A", "S100E"]
    assert all(d.get("secCode") for d in selected)


def test_edinet_symbol_is_first_four_chars():
    """symbol は secCode の先頭4文字(末尾0を落とすのではない。130A 等の英数字対応)。"""
    assert to_symbol("75120") == "7512"
    assert to_symbol("130A0") == "130A"


def test_edinet_two_point_schema_mapping():
    """observed_at = submitDateTime の日付、event_date = CSVファイル名の期末日。
    取り違えると全バックテストが静かに壊れる(HANDOFF.md ④)。"""
    # 実書類(イオン北海道 S100Y36L)のファイル名。第3要素が会計期間末
    csv_name = "jpcrp030000-asr-001_E03268-000_2026-02-28_01_2026-05-15.csv"
    period_end = period_end_from_csv_name(csv_name)
    assert period_end == dt.date(2026, 2, 28)

    doc = {"docID": "S100Y36L", "docTypeCode": "120", "secCode": "75120",
           "submitDateTime": "2026-05-15 09:10"}
    rows = build_rows(doc, period_end, {"net_sales": (Decimal("380063000000"), "円")})
    assert len(rows) == 1
    row = rows[0]
    # 提出「日時」。日付に丸めない(同日訂正を区別するため。db/002)
    assert row["observed_at"] == dt.datetime(2026, 5, 15, 9, 10, tzinfo=JST)
    assert row["event_date"] == dt.date(2026, 2, 28)    # 会計期間末
    assert row["observed_at"].date() > row["event_date"]  # 提出は期末より後
    assert row["symbol"] == "7512"
    assert row["doc_id"] == "S100Y36L"
    assert row["fiscal_period"] == "FY2026-02"


def test_edinet_submit_datetime_is_jst_not_naive():
    """submitDateTime に JST が付くこと。

    付け忘れるとDBのタイムゾーン(UTC)と解釈されて9時間ずれ、日付境界をまたぐ
    提出で as_of 比較が1日ずれる。UTCに直したときの時差9時間で検証する。
    """
    d = parse_submit_datetime("2026-06-23 15:49")
    assert d.utcoffset() == dt.timedelta(hours=9)
    assert d.astimezone(dt.timezone.utc).hour == 6   # 15:49 JST = 06:49 UTC


def test_edinet_same_day_correction_keeps_both_versions():
    """同日提出の原本と訂正が、主キー衝突せず別の行になること。

    実例: 2026-06-23 secCode 35710 は S100YGQR(有報)10:05 のあと
    S100YIBK(訂正有報)15:49。期末が同じなので fiscal_period も一致し、
    observed_at を日付に丸めると主キーが衝突して DO NOTHING により
    **訂正前の値の方が残る**。時刻まで持てば両方残り、読み取り側の
    ORDER BY observed_at DESC が訂正後を選ぶ(db/002)。
    """
    period_end = dt.date(2026, 3, 31)
    metrics = {"net_sales": (Decimal("10715238000"), "円")}
    original = build_rows(
        {"docID": "S100YGQR", "docTypeCode": "120", "secCode": "35710",
         "submitDateTime": "2026-06-23 10:05"}, period_end, metrics)[0]
    correction = build_rows(
        {"docID": "S100YIBK", "docTypeCode": "130", "secCode": "35710",
         "submitDateTime": "2026-06-23 15:49"}, period_end, metrics)[0]

    # 主キーの4要素のうち3つは一致する。observed_at だけが両者を分ける
    for k in ("symbol", "fiscal_period", "metric_key"):
        assert original[k] == correction[k]
    assert original["observed_at"] != correction["observed_at"]
    assert correction["observed_at"] > original["observed_at"]  # 訂正が後


def test_edinet_fiscal_period_same_for_correction():
    """訂正報告書(130/150/170)は原本(120/140/160)と同じ fiscal_period になること
    (同一ラベルでないと読み取り側が訂正版を最新として選べない)。"""
    end = dt.date(2021, 3, 31)
    assert fiscal_period_label("120", end) == fiscal_period_label("130", end) == "FY2021-03"
    assert fiscal_period_label("140", end) == fiscal_period_label("150", end) == "Q2021-03"
    assert fiscal_period_label("160", end) == fiscal_period_label("170", end) == "H2021-03"


def test_edinet_reads_utf16_tab_csv_from_zip(tmp_path):
    """UTF-16・タブ区切りのCSVをZIPから正しく読むこと。
    jpaud(監査報告書)ではなく jpcrp(本体)を選ぶこと(実測の取り違え事例)。"""
    csv_name = "jpcrp030000-asr-001_E00000-000_2026-02-28_01_2026-05-15.csv"
    body = _edinet_csv([
        ("jppfs_cor:NetSales", "CurrentYearDuration", "当期", "連結", "380063000000"),
    ])
    zip_path = tmp_path / "S100TEST.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("XBRL_TO_CSV/jpaud-aai-cn-001_E00000-000_2026-02-28_01_2026-05-15.csv",
                    "監査報告書".encode("utf-16"))
        zf.writestr(f"XBRL_TO_CSV/{csv_name}", body.encode("utf-16"))
    name, text = read_financial_csv(zip_path)
    assert name == csv_name
    assert parse_metrics(text)["net_sales"][0] == Decimal("380063000000")


# ------------------------------------------------------------
# JPX: コード正規化・プライム絞り込み・17業種の取り違え検出
# ------------------------------------------------------------

_JPX_OBS = dt.date(2026, 7, 31)  # 取得日(observed_at)。ファイル基準日ではない

_JPX_HEADER = ["日付", "コード", "銘柄名", "市場・商品区分", "33業種コード",
               "33業種区分", "17業種コード", "17業種区分", "規模コード", "規模区分"]

# 実ファイルの構造を再現した断片。xlrd は数値セルを float で返す(日付・コード)
# 一方、130A のような英数字コードは文字列セルで返る。括弧は全角(実ファイル準拠)
JPX_ROWS_FIXTURE = [
    _JPX_HEADER,
    [20260630.0, 1301.0, "極洋", "プライム（内国株式）",
     50.0, "水産・農林業", 1.0, "食品", 6.0, "TOPIX Small 1"],
    [20260630.0, "130A", "テスト英数字銘柄", "プライム（内国株式）",
     5250.0, "情報・通信業", 10.0, "情報通信・サービスその他", 7.0, "TOPIX Small 2"],
    [20260630.0, 1401.0, "エムビーエス", "スタンダード（内国株式）",
     2050.0, "建設業", 3.0, "建設・資材", 7.0, "-"],
    [20260630.0, 4478.0, "フリー", "グロース（内国株式）",
     5250.0, "情報・通信業", 10.0, "情報通信・サービスその他", 7.0, "TOPIX Small 2"],
    # ETF・REIT は業種欄が "-"(絞り込みが先に効いて例外にならないこと)
    [20260630.0, 1305.0, "iFreeETF TOPIX", "ETF・ETN",
     "-", "-", "-", "-", "-", "-"],
    [20260630.0, 8951.0, "日本ビルファンド投資法人",
     "REIT・ベンチャーファンド・カントリーファンド・インフラファンド",
     "-", "-", "-", "-", "-", "-"],
]


def test_jpx_normalize_code_float_and_alnum():
    """float のコードが "1301"("1301.0" ではない)になり、英数字コードが壊れないこと。"""
    assert normalize_code(1301.0) == "1301"
    assert normalize_code(1301.0) != "1301.0"
    assert normalize_code("130A") == "130A"


def test_jpx_filters_prime_domestic_only():
    """プライム(内国株式)以外(スタンダード・グロース・ETF・REIT)が除外されること。"""
    rows = parse_stock_master(JPX_ROWS_FIXTURE, _JPX_OBS)
    assert sorted(r["symbol"] for r in rows) == ["1301", "130A"]
    assert {r["market_segment"] for r in rows} == {"プライム（内国株式）"}


def test_jpx_sector_is_topix17_not_33():
    """sector_topix17 に17業種区分が入り、33業種区分(idx=5)が入っていないこと。"""
    by_symbol = {r["symbol"]: r for r in parse_stock_master(JPX_ROWS_FIXTURE, _JPX_OBS)}
    assert by_symbol["1301"]["sector_topix17"] == "食品"  # 33業種の「水産・農林業」ではない
    assert by_symbol["1301"]["sector_topix17"] != "水産・農林業"
    assert by_symbol["130A"]["sector_topix17"] == "情報通信・サービスその他"


def test_jpx_observed_at_is_fetch_date_not_file_date():
    """observed_at が取得日で、ファイル先頭列の基準日(2026-06-30)でないこと。"""
    rows = parse_stock_master(JPX_ROWS_FIXTURE, _JPX_OBS)
    assert all(r["observed_at"] == _JPX_OBS for r in rows)
    assert all(r["observed_at"] != dt.date(2026, 6, 30) for r in rows)


def test_jpx_dash_sector_on_prime_raises():
    """プライム行の17業種区分が "-" だったら(起きないはずの源の変化)例外で止まること。"""
    rows = [_JPX_HEADER,
            [20260630.0, 9999.0, "架空", "プライム（内国株式）",
             "-", "-", "-", "-", "-", "-"]]
    with pytest.raises(ValueError):
        parse_stock_master(rows, _JPX_OBS)


def test_jpx_symbols_file_readable_by_tachibana_parser(tmp_path):
    """write_symbols_file の出力を tachibana_prices の --symbols-file パーサに
    実際に通して読めること(コメント行が銘柄扱いされないこと)。"""
    path = tmp_path / "symbols.txt"
    symbols = [r["symbol"] for r in parse_stock_master(JPX_ROWS_FIXTURE, _JPX_OBS)]
    assert write_symbols_file(symbols, _JPX_OBS, path) == 2
    ns = argparse.Namespace(symbols=None, symbols_file=str(path), from_master=False)
    parsed = _resolve_symbols(ns, argparse.ArgumentParser())
    assert parsed == ["1301", "130A"]  # ソート済み・コメント行なし


# ------------------------------------------------------------
# insert_stock_master: 追記のみ・冪等(実DB使用。test_repository.py と同じ流儀)
# ------------------------------------------------------------

_JPX_TEST_SYMBOL = "TEST-JPX"


@pytest.fixture
def clean_stock_master_rows():
    """テスト専用キーの行を前後で確実に掃除する。"""
    def _delete():
        with get_connection() as conn:
            conn.execute("DELETE FROM raw.stock_master WHERE symbol = %s",
                         (_JPX_TEST_SYMBOL,))
    _delete()
    yield
    _delete()


def test_insert_stock_master_is_append_only_and_idempotent(clean_stock_master_rows):
    """再実行で行が増えず(DO NOTHING)、既存行の値も書き換わらないこと。"""
    row = {"symbol": _JPX_TEST_SYMBOL, "name": "テスト銘柄", "sector_topix17": "食品",
           "market_segment": "プライム（内国株式）", "observed_at": _JPX_OBS}
    assert insert_stock_master([row]) == 1
    # 同じ版を値だけ変えて再投入しても、既存行は上書きされない(追記のみの原則)
    assert insert_stock_master([{**row, "name": "改名後"}]) == 0
    mine = [r for r in get_stock_master(as_of=_JPX_OBS)
            if r["symbol"] == _JPX_TEST_SYMBOL]
    assert len(mine) == 1
    assert mine[0]["name"] == "テスト銘柄"


# ------------------------------------------------------------
# insert_macro_series: 追記のみ・冪等(実DB使用。test_repository.py と同じ流儀)
# ------------------------------------------------------------

SERIES = "TEST-INGEST-SERIES"
D_EVENT = dt.date(2020, 1, 6)
D_OBS = dt.date(2020, 1, 7)


@pytest.fixture
def clean_macro_series_rows():
    """テスト専用キーの行を前後で確実に掃除する。

    autouse にしないこと。このモジュールのテストは大半がネットワーク非依存・
    DB非依存のパース検証で、autouse にすると**全テストがDB接続を要求する**。
    DBが落ちているときにパーステストまで巻き添えで止まる(2026-07-31に実際に
    止まった)。DBを使うテストだけが明示的にこのフィクスチャを受け取る。
    """
    def _delete():
        with get_connection() as conn:
            conn.execute("DELETE FROM raw.macro_series WHERE series_id = %s", (SERIES,))
    _delete()
    yield
    _delete()


def test_insert_macro_series_is_append_only_and_idempotent(clean_macro_series_rows):
    """再実行で行が増えず(DO NOTHING)、既存行の値も書き換わらないこと。"""
    row = {"series_id": SERIES, "event_date": D_EVENT,
           "value": Decimal("1.5"), "observed_at": D_OBS}
    assert insert_macro_series([row]) == 1
    # 同じ版を値だけ変えて再投入しても、既存行は上書きされない(追記のみの原則)
    assert insert_macro_series([{**row, "value": Decimal("9.9")}]) == 0

    rows = get_macro_series([SERIES], D_EVENT, D_EVENT, as_of=D_OBS)
    assert len(rows) == 1
    assert rows[0]["value"] == Decimal("1.5")
