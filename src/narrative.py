"""
Verifierのナラティブ生成(handoff-summary.md 6-5節)

Verifierの仕事のうち①対数オッズ集約 ②ランキング生成 ③局面判定は
決定論的コード(`src/aggregate.py`)で完結する。④総合市況観のナラティブ生成
だけがLLMを要する仕事で、このモジュールが担う。

【単一モデル・API】4-10節で「Tier2は複数モデルの多様化が要る」と確定した理由
(判定者間の独立性)はナラティブ生成には適用されない — ここは複数の意見を
統合する側であり、独立な判定者集団ではないため。よって多様性の制約が無く、
CLAUDE.mdの既定(最新・最高性能のClaudeモデル)がそのまま使える。
2026-07-29、Kaoruさん承認: `claude-opus-5`。

【ライブ運用時のみ実行(6-5節末尾)】バックテストの156週分すべてでは
呼ばない。スピアマン順位相関はナラティブを採点しないため、生成すると
「使われない出力に課金する」問題(6-6節で潰したはずのもの)を
Verifier側で再現してしまう。呼び出し元(`src/pipeline.py`)が
本番運用の週(バックテストの対象外)でのみこの関数を呼ぶこと。

【設計原則1(データと解釈の分離)】ナラティブ生成はセクター横断ランキング・
局面判定・各SLMのrationaleを**材料として受け取るだけ**で、それらを
書き換える権限を持たない。集約スコアそのものを生成し直すことは無い。
"""

from __future__ import annotations

from .aggregate import SectorScore

MODEL = "claude-opus-5"

_MAX_RATIONALES_PER_SECTOR = 2


def build_prompt(
    week_start, sector_scores: list[SectorScore], phase: str | None,
    rationales: dict[str, list[str]],
) -> str:
    """ランキング・局面・各SLMのrationaleから、ナラティブ生成用プロンプトを組む。

    `rationales` は sector -> [rationale, ...](Tier2各ペルソナの根拠、
    表示用に上位数件のみ)。
    """
    lines = [
        f"{week_start.isoformat()} 週の日本株セクター横断分析結果です。",
        f"マクロ局面判定: {phase or '判定不能(判定材料が不足)'}",
        "",
        "セクター横断スコア(降順、対数オッズ集約または暫定的なconfidence加重):",
    ]
    for rank, s in enumerate(sector_scores, start=1):
        tag = "(実績ベース)" if not s.used_fallback else "(暫定: confidence加重)"
        lines.append(f"{rank}. {s.sector}: {s.score:+.3f} {tag}(判定者{s.num_judges}名)")

    lines.append("")
    lines.append("各セクターの主な根拠(上位アナリストの発言):")
    for sector, texts in rationales.items():
        for text in texts[:_MAX_RATIONALES_PER_SECTOR]:
            lines.append(f"- [{sector}] {text}")

    lines.append("")
    lines.append(
        "以上のデータのみを根拠に、日本株市場全体の総合市況観を300字程度で"
        "日本語で書いてください。個別銘柄の売買判断や新しい予測数値を加えず、"
        "上記のランキング・局面判定・根拠の要約に徹してください。"
    )
    return "\n".join(lines)


def generate_narrative(
    week_start, sector_scores: list[SectorScore], phase: str | None,
    rationales: dict[str, list[str]],
) -> str:
    """Claude Opus 5を1回呼び、総合市況観のナラティブ文字列を返す。

    呼び出し失敗時は例外をそのまま伝播させる(ナラティブはライブ運用の
    週1回のみで、失敗を握りつぶして「生成できたことにする」のは
    6-7節の status 分離の精神に反する)。
    """
    from anthropic import Anthropic

    client = Anthropic()
    prompt = build_prompt(week_start, sector_scores, phase, rationales)
    response = client.messages.create(
        model=MODEL,
        max_tokens=1024,
        messages=[{"role": "user", "content": prompt}],
    )
    return "".join(
        block.text for block in response.content if block.type == "text"
    )
