"""
Tier2判定の集約とマクロ局面判定(src/aggregate.py、handoff-summary.md 4-5節・4-9節末)のテスト

実DB(ffp-postgres)に対して実行する。test_indicators.py と同じ流儀で
テスト専用キーを使い、フィクスチャで前後に削除する。

検証の核心:
1. 対数オッズ集約が定義どおりに計算されること(p_i既知の場合)
2. p_iのシュリンクとクリップ(4-5節の必須処理)
3. neutralが棄権として扱われること
4. 実績不足時にconfidenceフォールバックへ切り替わること(2026-08-02の簡略化)
5. マクロ局面判定がコサイン類似度で正しい局面を選ぶこと
"""

import datetime as dt
from decimal import Decimal

import pytest

from src.aggregate import (
    MIN_OBSERVATIONS,
    PHASE_STRONG_SECTORS,
    SectorScore,
    _log_odds_weight,
    aggregate_week,
    detect_phase,
    estimate_p_i,
)
from src.repository import get_connection, insert_judgment, insert_sector_index
from src.sectors import SECTOR_DESCRIPTIONS

# aggregate_week は実17セクターのみを走査する設計(判定0件のセクターも
# 0点行として残すため)。合成セクター名では拾えないので、実backfill範囲
# (2023-08〜2026-08)の外にある隔離週で実セクター名を使う
# (test_indicators.py が z スコアで同じ理由により実データを避けたのと同型)。
SECTOR_A = "食品"
WEEK = dt.date(2020, 6, 1)
AS_OF = WEEK + dt.timedelta(days=1)
MODEL_A = "test-model-a-2026-08-01"
MODEL_B = "test-model-b-2026-08-01"


def _delete_test_rows():
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM app_macro_forecast.judgment WHERE model LIKE 'test-model-%'"
        )
        conn.execute(
            "DELETE FROM app_macro_forecast.sector_index"
            " WHERE sector = %(sector)s AND week_start BETWEEN %(start)s AND %(end)s",
            {"sector": SECTOR_A, "start": WEEK - dt.timedelta(weeks=8),
             "end": WEEK + dt.timedelta(weeks=8)},
        )


@pytest.fixture(autouse=True)
def clean_test_rows():
    _delete_test_rows()
    yield
    _delete_test_rows()


def _judgment(week, sector, perspective, model, direction, confidence=0.7,
              prompt_hash=None, status="success"):
    return {
        "week_start": week, "sector": sector, "perspective": perspective,
        "model": model, "direction": direction,
        "confidence": Decimal(str(confidence)) if confidence is not None else None,
        "rationale": "test", "prompt_hash": prompt_hash or f"{sector}-{perspective}-{model}-{week}",
        "status": status, "observed_at": week,
    }


def _seed_index(sector, week, value):
    insert_sector_index([{
        "week_start": week, "sector": sector, "index_value": Decimal(str(value)),
        "num_constituents": 1, "num_missing": 0, "observed_at": week,
    }])


# ------------------------------------------------------------
# 1. 対数オッズ集約(p_i既知の場合)
# ------------------------------------------------------------

def test_log_odds_weight_matches_hand_calculation():
    import math
    assert _log_odds_weight(0.75) == pytest.approx(math.log(3.0))


def test_log_odds_weight_is_clipped_to_zero_below_half():
    """p_i < 0.5 の重みは0(4-5節: 符号反転はノイズの方が疑わしい)。"""
    assert _log_odds_weight(0.3) == 0.0


def test_estimate_p_i_matches_hand_calculation():
    """4週中3勝1敗、シュリンク(疑似観測2)込みで手計算と一致すること。

    train_weeks は WEEK-4〜WEEK-1 の4週(連続)。各週の翌週との指数比較で
    リターンの符号が決まるため、5点(WEEK-4〜WEEK)の指数値を**重複せず**
    1回ずつ仕込む(週をまたいで2回ずつ書き込むと ON CONFLICT DO NOTHING で
    先勝ちの値が残り、意図した符号と食い違う)。
    """
    train_weeks = sorted(WEEK - dt.timedelta(weeks=n) for n in range(1, 5))
    # WEEK-4→WEEK-3→WEEK-2→WEEK-1→WEEK の5点。3回上昇・1回下降(3勝1敗)
    index_values = [100, 101, 102, 103, 102]
    for offset, value in zip(range(-4, 1), index_values):
        _seed_index(SECTOR_A, WEEK + dt.timedelta(weeks=offset), value)

    for week in train_weeks:
        insert_judgment([_judgment(week, SECTOR_A, "technical", MODEL_A, "bullish")])

    p = estimate_p_i(MODEL_A, "technical", SECTOR_A, train_weeks=train_weeks, as_of=AS_OF)
    # correct=3, total=4, シュリンク疑似観測2 → (3 + 1) / (4 + 2) = 4/6
    assert p == pytest.approx(4 / 6)


def test_estimate_p_i_is_none_below_minimum_observations():
    train_weeks = [WEEK - dt.timedelta(weeks=1)]
    _seed_index(SECTOR_A, train_weeks[0], 100)
    _seed_index(SECTOR_A, train_weeks[0] + dt.timedelta(weeks=1), 101)
    insert_judgment([_judgment(train_weeks[0], SECTOR_A, "technical", MODEL_A, "bullish")])

    assert len(train_weeks) < MIN_OBSERVATIONS
    assert estimate_p_i(MODEL_A, "technical", SECTOR_A,
                         train_weeks=train_weeks, as_of=AS_OF) is None


def test_neutral_direction_is_excluded_from_p_i_denominator():
    """neutral(棄権)は的中率の分母に入らない(4-5節: 陪審定理は二値前提)。"""
    train_weeks = [WEEK - dt.timedelta(weeks=n) for n in range(1, 5)]
    for week in train_weeks:
        _seed_index(SECTOR_A, week, 100)
        _seed_index(SECTOR_A, week + dt.timedelta(weeks=1), 101)
        insert_judgment([_judgment(week, SECTOR_A, "technical", MODEL_A, "neutral", confidence=None)])

    assert estimate_p_i(MODEL_A, "technical", SECTOR_A,
                         train_weeks=train_weeks, as_of=AS_OF) is None


# ------------------------------------------------------------
# 2. 集約フォールバック(2026-08-02、実績不足時)
# ------------------------------------------------------------

def test_aggregate_uses_confidence_fallback_without_training_history():
    """train_weeksを渡さなければ常にconfidenceフォールバック。"""
    insert_judgment([
        _judgment(WEEK, SECTOR_A, "technical", MODEL_A, "bullish", confidence=0.8),
        _judgment(WEEK, SECTOR_A, "fundamental", MODEL_B, "bearish", confidence=0.6),
    ])
    scores = aggregate_week(WEEK, as_of=AS_OF)
    row = next(s for s in scores if s.sector == SECTOR_A)
    assert row.used_fallback is True
    assert row.score == pytest.approx(0.8 - 0.6)
    assert row.num_judges == 2


def test_aggregate_ignores_failed_and_neutral_judgments():
    insert_judgment([
        _judgment(WEEK, SECTOR_A, "technical", MODEL_A, "bullish", confidence=0.9),
        _judgment(WEEK, SECTOR_A, "fundamental", MODEL_A, None, status="failed",
                   prompt_hash="failed-1"),
        _judgment(WEEK, SECTOR_A, "sentiment", MODEL_A, "neutral", confidence=None,
                   prompt_hash="neutral-1"),
    ])
    scores = aggregate_week(WEEK, as_of=AS_OF)
    row = next(s for s in scores if s.sector == SECTOR_A)
    assert row.num_judges == 1
    assert row.score == pytest.approx(0.9)


def test_aggregate_covers_all_seventeen_sectors():
    """判定が1件も無いセクターも0点の行として残る(消えない)。"""
    scores = aggregate_week(WEEK, as_of=AS_OF)
    assert {s.sector for s in scores} == set(SECTOR_DESCRIPTIONS)
    assert len(scores) == len(SECTOR_DESCRIPTIONS)


# ------------------------------------------------------------
# 3. マクロ局面判定
# ------------------------------------------------------------

def test_detect_phase_picks_the_closest_profile():
    """3節の表通り、銀行・不動産が強ければリフレ局面と判定すること。"""
    by_sector = {
        s: SectorScore(sector=s, score=0.0, num_judges=0, used_fallback=True)
        for s in SECTOR_DESCRIPTIONS
    }
    by_sector["銀行"] = SectorScore("銀行", 1.0, 1, True)
    by_sector["金融（除く銀行）"] = SectorScore("金融（除く銀行）", 1.0, 1, True)
    by_sector["不動産"] = SectorScore("不動産", 1.0, 1, True)

    assert detect_phase(list(by_sector.values())) == "リフレ(回復初期)"


def test_detect_phase_returns_none_when_all_scores_are_zero():
    scores = [
        SectorScore(sector=s, score=0.0, num_judges=0, used_fallback=True)
        for s in SECTOR_DESCRIPTIONS
    ]
    assert detect_phase(scores) is None


def test_every_phase_profile_sector_is_a_valid_sector():
    """PHASE_STRONG_SECTORS のセクター名がSECTOR_DESCRIPTIONSと完全一致すること。"""
    for phase, sectors in PHASE_STRONG_SECTORS.items():
        for sector in sectors:
            assert sector in SECTOR_DESCRIPTIONS, f"{phase}の{sector}が17業種に無い"
