"""
テクニカル指標(src/indicators.py、handoff-summary.md 4-12節)のテスト

実DB(ffp-postgres)に対して実行する。test_sector_index.py と同じ流儀で
テスト専用キーを使い、フィクスチャで前後に削除する。

検証の核心:
1. 各指標が定義どおりに計算されること(手計算できる値を仕込んで突き合わせる)
2. 履歴が足りないときに 0 ではなく None を返すこと
3. zスコアが17セクター横断で正しく正規化されること
4. 二時点性: as_of より後に計算された指数行が混ざらないこと
"""

import datetime as dt
from decimal import Decimal

import pytest

from src.indicators import (
    MA_WEEKS,
    VOLUME_LONG_WEEKS,
    VOLUME_SHORT_WEEKS,
    _zscore,
    compute_indicators,
    load_index_series,
    load_weekly_turnover,
)
from src.repository import (
    get_connection,
    insert_price_daily,
    insert_sector_index,
    insert_stock_master,
)

SECTOR_A = "TEST-IND-SECTOR-A"
SECTOR_B = "TEST-IND-SECTOR-B"
SYM_A = "TEST-IND-0001"

# 月曜日。以降 WEEK - n週 で過去週を作る。
#
# **実データの入っている期間を避けること。** zスコアと相対力は17セクター横断の
# 平均を取るため、同じ週に実セクターの指数があるとテスト専用セクターだけの
# 期待値が成り立たなくなる(2026-08-01、sector_index を 2025-10〜2026-07 で
# バックフィルした直後にこの2件が落ちた)。
# 2020年なら sector_index に実データが無く、実セクターはモメンタムが None に
# なって平均計算から外れる。
WEEK = dt.date(2020, 6, 1)
AS_OF = WEEK


def _delete_test_rows():
    with get_connection() as conn:
        conn.execute("DELETE FROM raw.stock_master WHERE symbol LIKE 'TEST-IND-%'")
        conn.execute("DELETE FROM raw.price_daily WHERE symbol LIKE 'TEST-IND-%'")
        conn.execute(
            "DELETE FROM app_macro_forecast.sector_index WHERE sector LIKE 'TEST-IND-%'"
        )


@pytest.fixture(autouse=True)
def clean_test_rows():
    _delete_test_rows()
    yield
    _delete_test_rows()


def _seed_index(sector, week, value, observed_at=None):
    insert_sector_index([{
        "week_start": week, "sector": sector, "index_value": Decimal(str(value)),
        "num_constituents": 1, "num_missing": 0,
        "observed_at": observed_at or week,
    }])


def _seed_index_series(sector, values_by_weeks_ago):
    """{n週前: 指数値} をまとめて投入する。"""
    for weeks_ago, value in values_by_weeks_ago.items():
        _seed_index(sector, WEEK - dt.timedelta(weeks=weeks_ago), value)


def _flat_series(sector, weeks, value=100):
    """weeks 週ぶん同じ値を入れる(履歴を満たすための下敷き)。"""
    _seed_index_series(sector, {n: value for n in range(weeks + 1)})


def _row(rows, sector):
    return next(r for r in rows if r["sector"] == sector)


# ------------------------------------------------------------
# 1. モメンタム
# ------------------------------------------------------------

def test_momentum_matches_hand_calculation():
    """4週前100 → 今週110 なら momentum_4w = 0.10。"""
    _seed_index_series(SECTOR_A, {0: 110, 1: 100, 4: 100, 13: 100, 26: 100})

    rows = compute_indicators(WEEK, as_of=AS_OF)
    row = _row(rows, SECTOR_A)
    assert row["momentum_4w"] == pytest.approx(0.10)
    assert row["momentum_1w"] == pytest.approx(0.10)
    assert row["momentum_26w"] == pytest.approx(0.10)


def test_momentum_is_none_when_history_missing():
    """26週前のデータが無ければ momentum_26w は None(0ではない)。"""
    _seed_index_series(SECTOR_A, {0: 110, 1: 100})

    row = _row(compute_indicators(WEEK, as_of=AS_OF), SECTOR_A)
    assert row["momentum_1w"] == pytest.approx(0.10)
    assert row["momentum_26w"] is None


# ------------------------------------------------------------
# 2. 移動平均乖離・ボラティリティ
# ------------------------------------------------------------

def test_ma_deviation_matches_hand_calculation():
    """直近13週の平均に対する今週の乖離。

    13週移動平均の窓は「今週を含む直近13週」。今週だけ110に動かすと
    平均もわずかに動くため、平均を手計算して突き合わせる。
    """
    _seed_index_series(SECTOR_A, {n: 100 for n in range(1, 27)})
    _seed_index(SECTOR_A, WEEK, 110)

    row = _row(compute_indicators(WEEK, as_of=AS_OF), SECTOR_A)
    expected_ma = (110 + 100 * (MA_WEEKS - 1)) / MA_WEEKS
    assert row["ma_deviation_13w"] == pytest.approx(110 / expected_ma - 1)


def test_volatility_is_zero_for_flat_series():
    """完全に横ばいなら週次リターンは全て0 → 標準偏差0。"""
    _flat_series(SECTOR_A, 26)

    row = _row(compute_indicators(WEEK, as_of=AS_OF), SECTOR_A)
    assert row["volatility_13w"] == pytest.approx(0.0)


def test_volatility_is_positive_when_series_moves():
    _seed_index_series(SECTOR_A, {n: (100 if n % 2 == 0 else 110) for n in range(27)})

    row = _row(compute_indicators(WEEK, as_of=AS_OF), SECTOR_A)
    assert row["volatility_13w"] > 0


# ------------------------------------------------------------
# 3. 出来高比(売買代金ベース)
# ------------------------------------------------------------

def test_volume_ratio_uses_yen_turnover_not_share_count():
    """出来高比は Σ(終値 × 出来高)。株数のままではなく金額で集計する。

    直近4週だけ売買代金を2倍にし、比が1より大きくなることを見る。
    """
    insert_stock_master([{
        "symbol": SYM_A, "name": "テストA", "sector_topix17": SECTOR_A,
        "market_segment": "プライム（内国株式）", "observed_at": WEEK - dt.timedelta(weeks=60),
    }])
    _flat_series(SECTOR_A, 26)

    rows = []
    for weeks_ago in range(VOLUME_LONG_WEEKS):
        # 週W のバケットは [W-7, W-1] の取引日を集めたもの。つまり weeks_ago=0 は
        # 「直前に終わった取引週」であり、これも「直近4週」に含まれる
        day = WEEK - dt.timedelta(weeks=weeks_ago) - dt.timedelta(days=4)
        volume = 2000 if weeks_ago < VOLUME_SHORT_WEEKS else 1000
        rows.append({
            "symbol": SYM_A, "event_date": day, "open": 100, "high": 100,
            "low": 100, "close": 100, "volume": volume, "turnover": None,
            "observed_at": day,
        })
    insert_price_daily(rows)

    row = _row(compute_indicators(WEEK, as_of=AS_OF), SECTOR_A)
    assert row["volume_ratio"] is not None
    assert row["volume_ratio"] > 1.0


def test_volume_ratio_is_none_without_enough_recent_weeks():
    """直近4週が揃っていなければ None。"""
    _flat_series(SECTOR_A, 26)

    row = _row(compute_indicators(WEEK, as_of=AS_OF), SECTOR_A)
    assert row["volume_ratio"] is None


# ------------------------------------------------------------
# 4. 相対力とzスコア
# ------------------------------------------------------------

def test_relative_strength_is_return_minus_market_mean():
    """A が +10%、B が 0% なら平均は +5%、A の相対力は +5%。"""
    _seed_index_series(SECTOR_A, {0: 110, 4: 100})
    _seed_index_series(SECTOR_B, {0: 100, 4: 100})

    rows = compute_indicators(WEEK, as_of=AS_OF)
    assert _row(rows, SECTOR_A)["relative_strength"] == pytest.approx(0.05)
    assert _row(rows, SECTOR_B)["relative_strength"] == pytest.approx(-0.05)


def test_zscore_normalizes_across_sectors():
    """2セクターなら zスコアは ±1 になる(母標準偏差を使うため)。"""
    _seed_index_series(SECTOR_A, {0: 110, 4: 100})
    _seed_index_series(SECTOR_B, {0: 100, 4: 100})

    rows = compute_indicators(WEEK, as_of=AS_OF)
    assert _row(rows, SECTOR_A)["momentum_4w_z"] == pytest.approx(1.0)
    assert _row(rows, SECTOR_B)["momentum_4w_z"] == pytest.approx(-1.0)


def test_zscore_returns_zero_when_all_sectors_identical():
    """全セクター同値(標準偏差0)ならゼロ除算せず0を返す。"""
    values = {"X": 0.05, "Y": 0.05, "Z": 0.05}
    assert _zscore(values) == {"X": 0.0, "Y": 0.0, "Z": 0.0}


def test_zscore_keeps_none_out_of_the_statistics():
    """None は平均・標準偏差の計算から外れ、結果も None のまま。"""
    result = _zscore({"X": 1.0, "Y": 3.0, "Z": None})
    assert result["Z"] is None
    assert result["X"] == pytest.approx(-1.0)
    assert result["Y"] == pytest.approx(1.0)


# ------------------------------------------------------------
# 5. 二時点性
# ------------------------------------------------------------

def test_index_rows_observed_after_as_of_are_not_used():
    """as_of より後に計算された指数行は読まない(ルックアヘッド防止)。"""
    _seed_index(SECTOR_A, WEEK - dt.timedelta(weeks=4), 100)
    # 今週の指数は as_of より後に計算されたもの(未来の知識)
    _seed_index(SECTOR_A, WEEK, 110, observed_at=WEEK + dt.timedelta(days=3))

    series = load_index_series(WEEK, as_of=AS_OF, weeks=26)
    assert WEEK not in series.get(SECTOR_A, {})

    row = _row(compute_indicators(WEEK, as_of=AS_OF), SECTOR_A)
    assert row["momentum_4w"] is None  # 今週の値が見えないので算出できない


def test_prices_after_week_start_are_not_in_turnover():
    """week_start 当日以降の出来高は集計窓に入らない。"""
    insert_stock_master([{
        "symbol": SYM_A, "name": "テストA", "sector_topix17": SECTOR_A,
        "market_segment": "プライム（内国株式）", "observed_at": WEEK - dt.timedelta(weeks=60),
    }])
    insert_price_daily([{
        "symbol": SYM_A, "event_date": WEEK, "open": 100, "high": 100, "low": 100,
        "close": 100, "volume": 999999, "turnover": None, "observed_at": WEEK,
    }])

    turnover = load_weekly_turnover(WEEK, as_of=AS_OF, weeks=VOLUME_LONG_WEEKS)
    # week_start 当日の行は [W-7, W-1] の窓の外なので、週Wのバケットに入らない。
    #
    # テスト専用セクターだけを見ること。db/004 で price_daily が過去の as_of から
    # 読めるようになったため、実銘柄のセクターには当然データが入る
    # (2026-08-01、全セクターを対象にしていたためこのテストが落ちた)。
    assert WEEK not in turnover.get(SECTOR_A, {})
