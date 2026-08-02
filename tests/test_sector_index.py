"""
セクター指数(src/sector_index.py、handoff-summary.md 4-12節)のテスト

実DB(ffp-postgres)に対して実行する。test_repository.py と同じ流儀:
現実に存在しないテスト専用の銘柄コード・セクター名で行を挿入し、
フィクスチャで前後に必ず削除する。

検証の核心は3点:
1. 時価総額 = (発行済株式数 - 自己株式数) × 直近の終値、という定義どおりの計算
2. observed_at が最も新しい提出(fiscal_period ではない)が採用されること
3. 二時点性: week_start より後の株数・価格が混ざらないこと
"""

import datetime as dt
from decimal import Decimal

import pytest

from src.repository import (
    get_connection,
    get_sector_index,
    insert_edinet_financial,
    insert_price_daily,
    insert_sector_index,
    insert_stock_master,
)
from src.sector_index import compute_market_caps, compute_sector_index, sector_weights

# 現実の銘柄コード・セクター名と衝突しないテスト専用キー
SECTOR = "TEST-PIT-SECTOR"
SYM_A = "TEST-PIT-A001"
SYM_B = "TEST-PIT-A002"
SYM_NO_TREASURY = "TEST-PIT-A003"

MASTER_OBS = dt.date(2020, 1, 1)
WEEK_START = dt.date(2020, 2, 3)  # 月曜日想定
AS_OF = WEEK_START


def _delete_test_rows():
    with get_connection() as conn:
        conn.execute("DELETE FROM raw.stock_master WHERE symbol LIKE 'TEST-PIT-A%'")
        conn.execute("DELETE FROM raw.price_daily WHERE symbol LIKE 'TEST-PIT-A%'")
        conn.execute("DELETE FROM raw.edinet_financial WHERE symbol LIKE 'TEST-PIT-A%'")
        conn.execute(
            "DELETE FROM app_macro_forecast.sector_index WHERE sector = %s", (SECTOR,)
        )


@pytest.fixture(autouse=True)
def clean_test_rows():
    _delete_test_rows()
    yield
    _delete_test_rows()


def _seed_stock_master(symbols):
    insert_stock_master([
        {"symbol": sym, "name": f"テスト{sym}", "sector_topix17": SECTOR,
         "market_segment": "プライム（内国株式）", "observed_at": MASTER_OBS}
        for sym in symbols
    ])


def _seed_price(symbol, event_date, close, observed_at=None):
    insert_price_daily([{
        "symbol": symbol, "event_date": event_date,
        "open": close, "high": close, "low": close, "close": close,
        "volume": 1000, "turnover": None, "observed_at": observed_at or event_date,
    }])


def _seed_shares(symbol, fiscal_period, issued, treasury, observed_at):
    rows = [{
        "symbol": symbol, "doc_id": f"DOC-{symbol}-{fiscal_period}",
        "fiscal_period": fiscal_period, "metric_key": "issued_shares",
        "value": issued, "unit": "株", "event_date": observed_at, "observed_at": observed_at,
    }]
    if treasury is not None:
        rows.append({
            "symbol": symbol, "doc_id": f"DOC-{symbol}-{fiscal_period}",
            "fiscal_period": fiscal_period, "metric_key": "treasury_shares",
            "value": treasury, "unit": "株", "event_date": observed_at, "observed_at": observed_at,
        })
    insert_edinet_financial(rows)


# ------------------------------------------------------------
# 1. 基本計算: (発行済株式数 - 自己株式数) × 直近終値
# ------------------------------------------------------------

def test_market_cap_uses_float_shares_times_latest_close():
    _seed_stock_master([SYM_A])
    _seed_price(SYM_A, dt.date(2020, 1, 31), Decimal("1000"))
    _seed_shares(SYM_A, "FY2019Q3", issued=Decimal("1000000"),
                 treasury=Decimal("100000"), observed_at=dt.date(2020, 1, 15))

    caps = compute_market_caps(WEEK_START, as_of=AS_OF)
    assert caps[SYM_A]["float_shares"] == Decimal("900000")
    assert caps[SYM_A]["market_cap"] == Decimal("900000") * Decimal("1000")
    assert caps[SYM_A]["float_approx"] is False


def test_missing_treasury_shares_falls_back_to_issued_with_flag():
    """自己株式数が一度も報告されていない銘柄は発行済株式数で代用し、フラグを立てる。"""
    _seed_stock_master([SYM_NO_TREASURY])
    _seed_price(SYM_NO_TREASURY, dt.date(2020, 1, 31), Decimal("500"))
    _seed_shares(SYM_NO_TREASURY, "FY2019Q3", issued=Decimal("200000"),
                 treasury=None, observed_at=dt.date(2020, 1, 15))

    caps = compute_market_caps(WEEK_START, as_of=AS_OF)
    assert caps[SYM_NO_TREASURY]["float_shares"] == Decimal("200000")
    assert caps[SYM_NO_TREASURY]["float_approx"] is True


def test_symbol_missing_price_or_shares_is_excluded():
    """価格または株数のどちらかが無い銘柄は compute_market_caps の結果から除かれる。"""
    _seed_stock_master([SYM_A])
    _seed_price(SYM_A, dt.date(2020, 1, 31), Decimal("1000"))
    # 株数を投入しない

    caps = compute_market_caps(WEEK_START, as_of=AS_OF)
    assert SYM_A not in caps


# ------------------------------------------------------------
# 2. observed_at が最も新しい提出を採用する(fiscal_period ではない)
# ------------------------------------------------------------

def test_latest_submission_wins_over_latest_fiscal_period():
    """古いfiscal_periodでも提出(observed_at)が新しければそちらを採用する。

    実務上、訂正報告書は古い会計期間について新しい日付で提出されうる
    (7-1節)。fiscal_period基準で選ぶと誤った(古い)株数を使ってしまう。
    """
    _seed_stock_master([SYM_A])
    _seed_price(SYM_A, dt.date(2020, 1, 31), Decimal("1000"))
    # 新しいfiscal_periodだが提出は古い
    _seed_shares(SYM_A, "FY2019Q4", issued=Decimal("1000000"),
                 treasury=Decimal("0"), observed_at=dt.date(2020, 1, 5))
    # 古いfiscal_periodだが提出(訂正)は新しい
    _seed_shares(SYM_A, "FY2019Q3", issued=Decimal("2000000"),
                 treasury=Decimal("0"), observed_at=dt.date(2020, 1, 20))

    caps = compute_market_caps(WEEK_START, as_of=AS_OF)
    assert caps[SYM_A]["float_shares"] == Decimal("2000000")  # 新しい提出の値


# ------------------------------------------------------------
# 3. 二時点性: week_start・as_of より後の情報が混ざらない
# ------------------------------------------------------------

def test_price_after_week_start_is_not_used():
    """week_start当日以降の終値は使わない(前週までの最終値のみ)。"""
    _seed_stock_master([SYM_A])
    _seed_price(SYM_A, dt.date(2020, 1, 31), Decimal("1000"))  # 週の前
    _seed_price(SYM_A, WEEK_START, Decimal("9999"))            # 週の当日(使わないはず)
    _seed_shares(SYM_A, "FY2019Q3", issued=Decimal("1000000"),
                 treasury=Decimal("0"), observed_at=dt.date(2020, 1, 15))

    caps = compute_market_caps(WEEK_START, as_of=AS_OF)
    assert caps[SYM_A]["close"] == Decimal("1000")


def test_shares_filed_after_as_of_are_not_used():
    """as_ofより後に提出された株数はルックアヘッドになるので使わない。"""
    _seed_stock_master([SYM_A])
    _seed_price(SYM_A, dt.date(2020, 1, 31), Decimal("1000"))
    _seed_shares(SYM_A, "FY2019Q3", issued=Decimal("1000000"),
                 treasury=Decimal("0"), observed_at=dt.date(2020, 1, 15))
    # as_of より後の提出(未来の知識)
    _seed_shares(SYM_A, "FY2019Q4", issued=Decimal("5000000"),
                 treasury=Decimal("0"), observed_at=dt.date(2020, 3, 1))

    caps = compute_market_caps(WEEK_START, as_of=AS_OF)
    assert caps[SYM_A]["float_shares"] == Decimal("1000000")  # 未来の値は混ざらない


# ------------------------------------------------------------
# 4. セクター集計・重み
# ------------------------------------------------------------

def test_sector_weights_sum_to_one():
    _seed_stock_master([SYM_A, SYM_B])
    _seed_price(SYM_A, dt.date(2020, 1, 31), Decimal("1000"))
    _seed_price(SYM_B, dt.date(2020, 1, 31), Decimal("2000"))
    _seed_shares(SYM_A, "FY2019Q3", issued=Decimal("100"), treasury=Decimal("0"),
                 observed_at=dt.date(2020, 1, 15))
    _seed_shares(SYM_B, "FY2019Q3", issued=Decimal("300"), treasury=Decimal("0"),
                 observed_at=dt.date(2020, 1, 15))

    caps = compute_market_caps(WEEK_START, as_of=AS_OF)
    weights = sector_weights(caps)
    total = sum(weights[SECTOR].values())
    assert total == Decimal("1")
    # A: 100*1000=100,000 / B: 300*2000=600,000 → A比率 = 1/7
    assert weights[SECTOR][SYM_A] == Decimal("100000") / Decimal("700000")


def test_compute_sector_index_reports_missing_constituents():
    """構成銘柄はいるが株数が無い銘柄は num_missing に反映される。"""
    _seed_stock_master([SYM_A, SYM_B])
    _seed_price(SYM_A, dt.date(2020, 1, 31), Decimal("1000"))
    _seed_shares(SYM_A, "FY2019Q3", issued=Decimal("100"), treasury=Decimal("0"),
                 observed_at=dt.date(2020, 1, 15))
    # SYM_B は価格も株数も投入しない → 欠損として数えられるはず

    rows = compute_sector_index(WEEK_START, as_of=AS_OF)
    row = next(r for r in rows if r["sector"] == SECTOR)
    assert row["num_constituents"] == 1
    assert row["num_missing"] == 1
    assert row["index_value"] == Decimal("100") * Decimal("1000")


def test_universe_is_read_with_current_as_of_not_the_historical_week():
    """銘柄マスタだけは過去週の as_of で引かないこと(2節の固定母集団)。

    `raw.stock_master` の observed_at は取得日1種類しか無いため、過去週の
    as_of で引くと0件になり、**全週の指数が静かに空になる**。
    2026-08-01 に実際にこれで43週ぶんが空になった。
    src/ingest/jpx.py の冒頭が最初から警告していた挙動。

    ここではマスタの observed_at を week_start より**後**に置き、
    それでも指数が計算できることを確認する。
    """
    master_observed_after_week = WEEK_START + dt.timedelta(days=30)
    insert_stock_master([{
        "symbol": SYM_A, "name": "テストA", "sector_topix17": SECTOR,
        "market_segment": "プライム（内国株式）",
        "observed_at": master_observed_after_week,
    }])
    _seed_price(SYM_A, dt.date(2020, 1, 31), Decimal("1000"))
    _seed_shares(SYM_A, "FY2019Q3", issued=Decimal("100"), treasury=Decimal("0"),
                 observed_at=dt.date(2020, 1, 15))

    rows = compute_sector_index(
        WEEK_START, as_of=AS_OF, universe_as_of=master_observed_after_week
    )
    row = next(r for r in rows if r["sector"] == SECTOR)
    assert row["num_constituents"] == 1
    assert row["index_value"] == Decimal("100") * Decimal("1000")


# ------------------------------------------------------------
# 5. DB往復(insert_sector_index / get_sector_index)
# ------------------------------------------------------------

def test_insert_and_get_sector_index_round_trip():
    rows = [{
        "week_start": WEEK_START, "sector": SECTOR, "index_value": Decimal("123456.78"),
        "num_constituents": 2, "num_missing": 0, "observed_at": AS_OF,
    }]
    inserted = insert_sector_index(rows)
    assert inserted == 1

    result = get_sector_index(WEEK_START, as_of=AS_OF)
    matching = [r for r in result if r["sector"] == SECTOR]
    assert len(matching) == 1
    assert matching[0]["index_value"] == Decimal("123456.78")


def test_recomputed_index_does_not_overwrite_earlier_observed_at():
    """再計算(新しいobserved_at)は既存行を上書きせず、追記される(4-12節)。"""
    insert_sector_index([{
        "week_start": WEEK_START, "sector": SECTOR, "index_value": Decimal("100"),
        "num_constituents": 1, "num_missing": 0, "observed_at": WEEK_START,
    }])
    insert_sector_index([{
        "week_start": WEEK_START, "sector": SECTOR, "index_value": Decimal("200"),
        "num_constituents": 2, "num_missing": 0,
        "observed_at": WEEK_START + dt.timedelta(days=1),
    }])

    # 古いas_ofでは古い値が見える
    old = [r for r in get_sector_index(WEEK_START, as_of=WEEK_START) if r["sector"] == SECTOR]
    assert old[0]["index_value"] == Decimal("100")

    # 新しいas_ofでは新しい値が見える(1行のみ、重複しない)
    new = [r for r in get_sector_index(WEEK_START, as_of=WEEK_START + dt.timedelta(days=1))
           if r["sector"] == SECTOR]
    assert len(new) == 1
    assert new[0]["index_value"] == Decimal("200")
