"""
パイプライン統括(handoff-summary.md 4-7節・4-8節・6-5節)

1週間分について、指示役 → ゲート → Tier2(API) → 集約・局面判定(決定論)
→ (ライブ運用時のみ)ナラティブ生成、までを通しで実行する。
月曜提出のパイプライン実演の入口。

【局面(phase)の扱い(重要な設計判断)】4-9節末の局面判定は**その週の
観測結果から事後的に導く**もの(aggregate.detect_phase)であり、
指示役がTier2に指示を出す時点ではまだ分からない。したがって指示役には
**前週までに分かっている局面**(`previous_phase`)を渡す。これは
ルックアヘッドではない — 前週の局面は当週の開始時点で既に確定済みの
事実だから。初回週など前週の局面が無い場合は `"不明(判定材料なし)"` を渡す
(4局面のいずれでもない値だが、`src/gate.py` は局面の値を検証しないので
指示文としては問題なく成立する。局面判定モジュール自体の入力ではない点に注意)。

【ライブ運用とバックテストの分離(6-5節末尾)】ナラティブ生成は
`generate_live_narrative=True` のときのみ呼ぶ。バックテストの156週を
回すときは常に False にすること(スピアマン順位相関はナラティブを
採点しないため、生成すると使われない出力に課金することになる)。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from . import tier2
from .aggregate import SectorScore, aggregate_week, detect_phase
from .narrative import generate_narrative
from .repository import get_judgments, get_weekly_prediction, insert_weekly_prediction

DEFAULT_PHASE_LABEL = "不明(判定材料なし)"

_MAX_RATIONALES_PER_SECTOR = 3


@dataclass
class WeekResult:
    week_start: dt.date
    tier2_stats: dict[str, int]
    sector_scores: list[SectorScore]
    detected_phase: str | None
    narrative_text: str | None


def _previous_phase(week_start: dt.date, *, as_of) -> str:
    """前週の macro_phase を返す。無ければ既定のプレースホルダ。"""
    prev = get_weekly_prediction(week_start - dt.timedelta(weeks=1), as_of=as_of)
    if prev and prev.get("macro_phase"):
        return prev["macro_phase"]
    return DEFAULT_PHASE_LABEL


def _collect_rationales(
    week_start: dt.date, sectors: list[str], *, as_of,
) -> dict[str, list[str]]:
    rationales: dict[str, list[str]] = {}
    for sector in sectors:
        judgments = [
            j for j in get_judgments(week_start, as_of=as_of, sector=sector)
            if j["status"] == "success" and j["rationale"]
        ]
        if judgments:
            rationales[sector] = [j["rationale"] for j in judgments[:_MAX_RATIONALES_PER_SECTOR]]
    return rationales


def run_week(
    week_start: dt.date,
    *,
    as_of,
    sectors: list[str] | None = None,
    perspectives: list[str] | None = None,
    generate_live_narrative: bool = False,
) -> WeekResult:
    """1週間分のパイプラインを通しで実行する。

    `sectors`/`perspectives` を絞れば実演用に一部だけ回せる。
    `train_weeks` は渡さない(=常にconfidenceフォールバック集約、
    `src/aggregate.py` の既知の簡略化を参照)。実績データが溜まった後は
    このパイプラインを直接呼ばず、`aggregate_week(..., train_weeks=...)`
    を使うバックテストハーネス側から呼ぶこと(未実装)。
    """
    phase_for_instructions = _previous_phase(week_start, as_of=as_of)

    tier2_stats = tier2.run_tier2_for_week(
        week_start, phase_for_instructions, as_of=as_of,
        sectors=sectors, perspectives=perspectives,
    )

    scores = aggregate_week(week_start, as_of=as_of)
    detected_phase = detect_phase(scores)

    narrative_text = None
    if generate_live_narrative:
        rationales = _collect_rationales(
            week_start, [s.sector for s in scores[:5]], as_of=as_of,
        )
        narrative_text = generate_narrative(week_start, scores, detected_phase, rationales)

    observed_date = as_of if isinstance(as_of, dt.date) and not isinstance(as_of, dt.datetime) \
        else as_of.date()
    insert_weekly_prediction([{
        "week_start": week_start,
        "sector_ranking": [
            {"sector": s.sector, "score": s.score, "num_judges": s.num_judges,
             "used_fallback": s.used_fallback}
            for s in scores
        ],
        "macro_phase": detected_phase,
        "narrative_text": narrative_text,
        "narrative_model": "claude-opus-5" if narrative_text else None,
        "observed_at": observed_date,
    }])

    return WeekResult(
        week_start=week_start, tier2_stats=tier2_stats,
        sector_scores=scores, detected_phase=detected_phase,
        narrative_text=narrative_text,
    )


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(
        prog="python -m src.pipeline",
        description="1週間分のパイプライン(指示役→ゲート→Tier2→集約→局面判定)を実行する",
    )
    parser.add_argument("--week-start", type=dt.date.fromisoformat, required=True)
    parser.add_argument("--as-of", type=dt.date.fromisoformat, default=None)
    parser.add_argument("--sectors", nargs="*", default=None,
                        help="絞り込むセクター(省略時は全17セクター)")
    parser.add_argument("--perspectives", nargs="*", default=None,
                        choices=["fundamental", "technical", "sentiment"])
    parser.add_argument("--live-narrative", action="store_true",
                        help="Claude Opus 5でナラティブも生成する(本番運用の週のみ推奨)")
    args = parser.parse_args()

    result = run_week(
        args.week_start, as_of=args.as_of or dt.date.today(),
        sectors=args.sectors, perspectives=args.perspectives,
        generate_live_narrative=args.live_narrative,
    )
    print(f"Tier2: {result.tier2_stats}")
    print(f"局面判定: {result.detected_phase}")
    print("セクターランキング:")
    for rank, s in enumerate(result.sector_scores, start=1):
        print(f"  {rank}. {s.sector}: {s.score:+.3f}"
              f"(判定者{s.num_judges}名{'・フォールバック' if s.used_fallback else ''})")
    if result.narrative_text:
        print(f"\nナラティブ:\n{result.narrative_text}")


if __name__ == "__main__":
    main()
