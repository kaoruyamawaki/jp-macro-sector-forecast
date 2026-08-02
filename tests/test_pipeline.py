"""
パイプライン統括(src/pipeline.py)の統合テスト

Tier2のAPI呼び出しとナラティブ生成のAPI呼び出しはmonkeypatchでモックし、
実際のAPIキー・ネットワークには一切触れない。集約・局面判定・DB読み書きは
実物のコードパスを通す(モックするのはネットワーク境界だけ)。

検証の核心:
1. run_week が Tier2→集約→局面判定→weekly_prediction 書き込みまで通しで動くこと
2. generate_live_narrative=False のときナラティブAPIを1回も呼ばないこと(6-5節末尾)
3. 前週の局面が今週の指示役への入力になること(ルックアヘッドではない、の実装確認)
4. sectors/perspectives を絞ったときはその範囲だけ回ること
"""

import datetime as dt

import pytest

from src.pipeline import DEFAULT_PHASE_LABEL, run_week
from src.repository import get_connection
from src.tier2 import Tier2Judgment

WEEK = dt.date(2020, 6, 1)
AS_OF = WEEK


def _delete_test_rows():
    with get_connection() as conn:
        conn.execute("DELETE FROM app_macro_forecast.judgment WHERE model LIKE 'test-%'")
        conn.execute(
            "DELETE FROM app_macro_forecast.weekly_prediction"
            " WHERE week_start BETWEEN %(a)s AND %(b)s",
            {"a": WEEK - dt.timedelta(weeks=2), "b": WEEK + dt.timedelta(weeks=2)},
        )


@pytest.fixture(autouse=True)
def clean_test_rows():
    _delete_test_rows()
    yield
    _delete_test_rows()


def _stub_tier2(monkeypatch, direction="bullish", confidence=0.7):
    def fake_context(sector, perspective, week_start, as_of):
        return "テストコンテキスト"

    def fake_openai(prompt):
        return (Tier2Judgment(sector="銀行", perspective="technical",
                               direction=direction, confidence=confidence,
                               rationale="テスト根拠"), "test-gpt-model")

    def fake_gemini(prompt):
        return (Tier2Judgment(sector="銀行", perspective="technical",
                               direction=direction, confidence=confidence,
                               rationale="テスト根拠"), "test-gemini-model")

    monkeypatch.setattr("src.tier2.build_context", fake_context)
    monkeypatch.setattr("src.tier2.call_openai", fake_openai)
    monkeypatch.setattr("src.tier2.call_gemini", fake_gemini)


def test_run_week_end_to_end_without_narrative(monkeypatch):
    _stub_tier2(monkeypatch)
    called_narrative = []
    monkeypatch.setattr(
        "src.pipeline.generate_narrative",
        lambda *a, **k: called_narrative.append(1) or "呼ばれてはいけない",
    )

    result = run_week(
        WEEK, as_of=AS_OF, sectors=["銀行"], perspectives=["technical"],
        generate_live_narrative=False,
    )

    assert result.tier2_stats["success"] == 2  # openai + gemini
    assert result.tier2_stats["failed"] == 0
    assert called_narrative == []  # 6-5節末尾: バックテスト相当では呼ばない
    assert result.narrative_text is None
    row = next(s for s in result.sector_scores if s.sector == "銀行")
    assert row.num_judges == 2


def test_run_week_calls_narrative_only_when_requested(monkeypatch):
    _stub_tier2(monkeypatch)
    monkeypatch.setattr(
        "src.pipeline.generate_narrative",
        lambda *a, **k: "生成されたナラティブ",
    )

    result = run_week(
        WEEK, as_of=AS_OF, sectors=["銀行"], perspectives=["technical"],
        generate_live_narrative=True,
    )
    assert result.narrative_text == "生成されたナラティブ"


def test_first_week_uses_the_default_phase_placeholder(monkeypatch):
    """前週のweekly_predictionが無ければプレースホルダを使う(ルックアヘッド防止)。"""
    _stub_tier2(monkeypatch)
    seen_phases = []
    from src import tier2 as tier2_module
    original = tier2_module.run_tier2_for_week

    def spy(week_start, phase, **kwargs):
        seen_phases.append(phase)
        return original(week_start, phase, **kwargs)

    monkeypatch.setattr("src.pipeline.tier2.run_tier2_for_week", spy)

    run_week(WEEK, as_of=AS_OF, sectors=["銀行"], perspectives=["technical"])
    assert seen_phases == [DEFAULT_PHASE_LABEL]


def test_narrow_scope_only_touches_requested_sector(monkeypatch):
    """sectors/perspectivesを絞ったら、その組み合わせぶんしかAPIを呼ばない。"""
    calls = []

    def fake_context(sector, perspective, week_start, as_of):
        calls.append((sector, perspective))
        return "テストコンテキスト"

    monkeypatch.setattr("src.tier2.build_context", fake_context)
    monkeypatch.setattr(
        "src.tier2.call_openai",
        lambda p: (Tier2Judgment(sector="銀行", perspective="technical",
                                  direction="neutral", confidence=0.3,
                                  rationale="t"), "test-gpt-model"),
    )
    monkeypatch.setattr(
        "src.tier2.call_gemini",
        lambda p: (Tier2Judgment(sector="銀行", perspective="technical",
                                  direction="neutral", confidence=0.3,
                                  rationale="t"), "test-gemini-model"),
    )

    run_week(WEEK, as_of=AS_OF, sectors=["銀行", "小売"], perspectives=["technical"])
    assert set(calls) == {("銀行", "technical"), ("小売", "technical")}
