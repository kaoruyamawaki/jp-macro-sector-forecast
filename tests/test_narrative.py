"""
Verifierのナラティブ生成(src/narrative.py、handoff-summary.md 6-5節)のテスト

`anthropic.Anthropic` は monkeypatch でモックし、実APIには一切触れない。

検証の核心:
1. プロンプトにランキング・局面・根拠が過不足なく含まれること
2. フォールバック集約(confidence加重)と実績ベースの表記が区別されること
3. API失敗時は例外をそのまま伝播させること(6-7節: 失敗を握りつぶさない)
"""

import datetime as dt

import pytest

from src.aggregate import SectorScore
from src.narrative import build_prompt, generate_narrative

WEEK = dt.date(2026, 8, 3)


def _scores():
    return [
        SectorScore(sector="銀行", score=1.2, num_judges=6, used_fallback=False),
        SectorScore(sector="小売", score=-0.5, num_judges=3, used_fallback=True),
    ]


def test_prompt_includes_ranking_phase_and_rationales():
    prompt = build_prompt(
        WEEK, _scores(), "リフレ(回復初期)",
        {"銀行": ["日銀の利上げ観測が強まっている"]},
    )
    assert "銀行" in prompt
    assert "リフレ(回復初期)" in prompt
    assert "日銀の利上げ観測が強まっている" in prompt
    assert "1.200" in prompt


def test_prompt_distinguishes_fallback_from_real_weights():
    prompt = build_prompt(WEEK, _scores(), None, {})
    assert "実績ベース" in prompt
    assert "暫定: confidence加重" in prompt


def test_prompt_shows_unknown_phase_when_none():
    prompt = build_prompt(WEEK, _scores(), None, {})
    assert "判定不能" in prompt


def test_generate_narrative_returns_the_text_blocks(monkeypatch):
    class FakeBlock:
        type = "text"
        text = "総合市況観のテスト文字列"

    class FakeResponse:
        content = [FakeBlock()]

    class FakeMessages:
        def create(self, **kwargs):
            assert kwargs["model"] == "claude-opus-5"
            return FakeResponse()

    class FakeAnthropic:
        def __init__(self):
            self.messages = FakeMessages()

    monkeypatch.setattr("anthropic.Anthropic", FakeAnthropic)

    text = generate_narrative(WEEK, _scores(), "過熱", {})
    assert text == "総合市況観のテスト文字列"


def test_generate_narrative_propagates_api_errors(monkeypatch):
    """失敗を握りつぶさない(6-7節: statusの意味をここでも壊さない)。"""
    class FakeMessages:
        def create(self, **kwargs):
            raise RuntimeError("API error")

    class FakeAnthropic:
        def __init__(self):
            self.messages = FakeMessages()

    monkeypatch.setattr("anthropic.Anthropic", FakeAnthropic)

    with pytest.raises(RuntimeError, match="API error"):
        generate_narrative(WEEK, _scores(), "過熱", {})
