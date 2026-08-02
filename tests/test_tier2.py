"""
Tier2アナリスト呼び出し(src/tier2.py、handoff-summary.md 4-9節・6-4節)のテスト

`call_openai` / `call_gemini` / `build_context` は monkeypatch でモックし、
実際のAPIキー・ネットワークには一切触らない(APIキー未設定の環境でも
このテストは通ること)。judgment テーブルへの書き込みは実DBを使う
(既存テストと同じ流儀で `model LIKE 'test-%'` を目印にする)。

検証の核心:
1. prompt_hash が (sector, perspective, points) から決定論的に決まること
2. ゲート不合格の指示ではAPIを1回も呼ばないこと(6-6節: 安い側で品質を担保)
3. API失敗を status="failed" として記録し、neutral(棄権)と混同しないこと(6-7節)
4. 系統A・系統Bの2行が同じ prompt_hash を共有すること(4-9節のキャッシュ設計)
"""

import datetime as dt

import pytest

from src.repository import get_connection
from src.tier2 import (
    Tier2Judgment,
    build_prompt,
    prompt_hash,
    run_tier2_for_instruction,
)

WEEK = dt.date(2020, 6, 1)
AS_OF = WEEK


def _delete_test_rows():
    with get_connection() as conn:
        conn.execute(
            "DELETE FROM app_macro_forecast.judgment WHERE model LIKE 'test-%'"
        )


@pytest.fixture(autouse=True)
def clean_test_rows():
    _delete_test_rows()
    yield
    _delete_test_rows()


def _instruction(sector="銀行", perspective="technical", points=None):
    return {
        "sector": sector, "perspective": perspective,
        "points": points or ["政策金利の動向を確認せよ"],
    }


# ------------------------------------------------------------
# 1. prompt_hash
# ------------------------------------------------------------

def test_prompt_hash_is_deterministic():
    assert prompt_hash(_instruction()) == prompt_hash(_instruction())


@pytest.mark.parametrize("other", [
    _instruction(sector="小売"),
    _instruction(perspective="fundamental"),
    _instruction(points=["別の論点を確認せよ"]),
])
def test_prompt_hash_differs_when_instruction_differs(other):
    assert prompt_hash(_instruction()) != prompt_hash(other)


def test_build_prompt_includes_points_and_context():
    prompt = build_prompt(_instruction(), "テストデータ")
    assert "政策金利の動向を確認せよ" in prompt
    assert "テストデータ" in prompt
    assert "銀行" in prompt


# ------------------------------------------------------------
# 2. ゲートとAPI呼び出しの順序
# ------------------------------------------------------------

def test_gate_rejected_instruction_never_calls_the_api(monkeypatch):
    """述語がホワイトリスト外 → ゲート不合格 → APIは1回も呼ばれない。"""
    called = []
    monkeypatch.setattr("src.tier2.call_openai", lambda p: called.append("openai"))
    monkeypatch.setattr("src.tier2.call_gemini", lambda p: called.append("gemini"))

    bad = _instruction(points=["今後の値動きに注目せよ"])  # ホワイトリスト外の述語
    with pytest.raises(ValueError, match="ゲート"):
        run_tier2_for_instruction(bad, WEEK, as_of=AS_OF)
    assert called == []


# ------------------------------------------------------------
# 3. 成功・失敗の記録
# ------------------------------------------------------------

def _fake_context(sector, perspective, week_start, as_of):
    return "モックされたコンテキスト"


def test_successful_calls_are_recorded_with_status_success(monkeypatch):
    monkeypatch.setattr("src.tier2.build_context", _fake_context)
    monkeypatch.setattr(
        "src.tier2.call_openai",
        lambda p: (Tier2Judgment(sector="銀行", perspective="technical",
                                  direction="bullish", confidence=0.8,
                                  rationale="test"), "test-gpt-model"),
    )
    monkeypatch.setattr(
        "src.tier2.call_gemini",
        lambda p: (Tier2Judgment(sector="銀行", perspective="technical",
                                  direction="bearish", confidence=0.6,
                                  rationale="test"), "test-gemini-model"),
    )

    rows = run_tier2_for_instruction(_instruction(), WEEK, as_of=AS_OF)
    assert len(rows) == 2
    assert all(r["status"] == "success" for r in rows)
    models = {r["model"]: r["direction"] for r in rows}
    assert models == {"test-gpt-model": "bullish", "test-gemini-model": "bearish"}


def test_both_rows_share_the_same_prompt_hash(monkeypatch):
    """4-9節のキャッシュ設計: 同じ指示文には同じハッシュを共有する。"""
    monkeypatch.setattr("src.tier2.build_context", _fake_context)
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
    rows = run_tier2_for_instruction(_instruction(), WEEK, as_of=AS_OF)
    assert rows[0]["prompt_hash"] == rows[1]["prompt_hash"]


def test_api_failure_is_recorded_as_failed_not_neutral(monkeypatch):
    """**API失敗とneutral(棄権)を混同しないこと**(6-7節)。

    失敗した呼び出しを neutral として記録すると、estimate_p_i の分母から
    正しく除外されなくなる(neutralは意図的な棄権、failedは入力の欠落で
    意味が異なる)。
    """
    monkeypatch.setattr("src.tier2.build_context", _fake_context)

    def _raise(prompt):
        raise RuntimeError("接続エラー")

    monkeypatch.setattr("src.tier2.call_openai", _raise)
    monkeypatch.setattr(
        "src.tier2.call_gemini",
        lambda p: (Tier2Judgment(sector="銀行", perspective="technical",
                                  direction="bullish", confidence=0.7,
                                  rationale="t"), "test-gemini-model"),
    )

    rows = run_tier2_for_instruction(_instruction(), WEEK, as_of=AS_OF)
    failed = next(r for r in rows if r["model"] != "test-gemini-model")
    assert failed["status"] == "failed"
    assert failed["direction"] is None
    assert failed["confidence"] is None
