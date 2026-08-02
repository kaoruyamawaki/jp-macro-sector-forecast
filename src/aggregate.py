"""
Tier2判定の集約とマクロ局面判定(handoff-summary.md 4-5節・4-9節末)

【設計原則1(データと解釈の分離)】ここは全て決定論的な算術で、LLMを呼ばない。
6-5節が言う「Verifierの仕事のほとんどはLLM不要」の①②③がこのモジュール:
①対数オッズ集約 ②セクター横断ランキング生成(ソート) ③マクロ局面の逆引き。
④のナラティブ生成だけが別モジュール(未実装、Claude Opus 5を呼ぶ)。

【集約式(4-5節)】
    weight_i = log( p_i / (1 - p_i) )
    最終スコア = Σ weight_i × direction_i

`p_i` は各Tier2ペルソナ(model × perspective、セクターごと)の過去実績正答率。
`direction`は bullish=+1 / bearish=-1 / neutral=棄権(重み0)にエンコードする。

【p_iの推定(4-5節・4-8節)】
- 過去の判定と、その翌週の実現リターン(sector_indexの前週比)を突き合わせて
  的中率を測る。bullish×リターン>0、bearish×リターン<0 を的中とする
- p̂_iは0.5方向へシュリンクする(ラプラス平滑化。`_SHRINK_PSEUDO_COUNT`)。
  シュリンクしないと訓練期間が短いとき p̂_i=1.0 が普通に起こり、対数オッズが
  発散して「たまたま連勝したペルソナ」が全体を支配する(4-5節)
- p_i < 0.5 の重みは0にクリップする(符号反転はノイズの方が疑わしいため、
  そのペルソナをその週は無視する。4-5節)

【⚠️ 2026-08-02、簡易実演版での既知の簡略化】
上のp_i推定には「判定 → 翌週の実現リターン」の対応が複数週分要る。
月曜提出に向けたパイプライン実演(1〜2週間)では学習用の実績が無いため、
p_iが求まらない(`estimate_p_i` が None を返す)。この場合は
**対数オッズ重みではなく、自己申告confidenceをそのまま重みとして使う
フォールバックに切り替える**(`aggregate_week` の `used_fallback` で明示)。
これは4-5節が定めた本来の集約則ではなく、実績が無い期間をブリッジするための
簡略化であり、10節の既知の限界に明記すること。実績が
`MIN_OBSERVATIONS`週ぶん溜まれば自動的に本来の対数オッズ集約に切り替わる。
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass

from .repository import get_judgments, get_sector_index
from .sectors import SECTOR_DESCRIPTIONS

DIRECTION_SIGN: dict[str, int] = {"bullish": 1, "bearish": -1}

# ラプラス平滑化の疑似観測数。p̂_i = (correct + alpha*0.5) / (total + alpha)
_SHRINK_PSEUDO_COUNT = 2.0

# これ未満の実観測数では p_i を「求まらない」扱いにする(フォールバックへ)
MIN_OBSERVATIONS = 4

# 対数オッズが発散しないよう、シュリンク後も両端をわずかに離す
_EPSILON = 1e-6


@dataclass(frozen=True)
class SectorScore:
    sector: str
    score: float
    num_judges: int
    used_fallback: bool


def _realized_direction(sector: str, week_start: dt.date, *, as_of) -> int | None:
    """week_start の翌週にセクター指数が上がったか下がったかを返す(+1/-1/None)。

    週次サイクル(4-8節)に合わせ、week_start と week_start+7日 の
    sector_index を比べる。どちらか欠けていれば None(的中率の計算対象外)。
    """
    this_week = get_sector_index(week_start, as_of=as_of)
    next_week = get_sector_index(week_start + dt.timedelta(weeks=1), as_of=as_of)
    this_val = next((r["index_value"] for r in this_week if r["sector"] == sector), None)
    next_val = next((r["index_value"] for r in next_week if r["sector"] == sector), None)
    if this_val is None or next_val is None or this_val == 0:
        return None
    diff = float(next_val) - float(this_val)
    if diff == 0:
        return None
    return 1 if diff > 0 else -1


def estimate_p_i(
    model: str,
    perspective: str,
    sector: str,
    *,
    train_weeks: list[dt.date],
    as_of,
) -> float | None:
    """指定ペルソナ(model × perspective、セクター固定)の過去実績正答率を返す。

    train_weeks の各週について、その週の判定と翌週の実現リターンの符号一致を数える。
    neutral(棄権)は的中率の分母に入れない(4-5節: 陪審定理は二値前提)。
    観測数が `MIN_OBSERVATIONS` 未満なら None(呼び出し側がフォールバックする)。
    """
    correct = 0
    total = 0
    for week in train_weeks:
        judgments = get_judgments(week, as_of=as_of, sector=sector)
        match = next(
            (j for j in judgments
             if j["model"] == model and j["perspective"] == perspective
             and j["status"] == "success" and j["direction"] in DIRECTION_SIGN),
            None,
        )
        if match is None:
            continue
        realized = _realized_direction(sector, week, as_of=as_of)
        if realized is None:
            continue
        total += 1
        if DIRECTION_SIGN[match["direction"]] == realized:
            correct += 1

    if total < MIN_OBSERVATIONS:
        return None
    return (correct + _SHRINK_PSEUDO_COUNT * 0.5) / (total + _SHRINK_PSEUDO_COUNT)


def _log_odds_weight(p: float) -> float:
    """weight_i = log(p / (1-p))。p<0.5 は0にクリップする(4-5節)。"""
    if p < 0.5:
        return 0.0
    p = min(max(p, _EPSILON), 1 - _EPSILON)
    return math.log(p / (1 - p))


def aggregate_week(
    week_start: dt.date, *, as_of, train_weeks: list[dt.date] | None = None,
) -> list[SectorScore]:
    """1週間分の判定を集約し、セクター横断スコアの降順リストを返す。

    `train_weeks` を渡すと本来の対数オッズ集約(p_iベース)を試み、
    ペルソナごとに実績が無ければ(`estimate_p_i` がNone)confidenceそのものを
    重みとするフォールバックに個別に切り替える(冒頭docstring参照)。
    `train_weeks=None`(既定)は常にフォールバック — 学習期間の概念が
    まだ無いバックテスト以前の実演用途。
    """
    scores: list[SectorScore] = []
    for sector in sorted(SECTOR_DESCRIPTIONS):
        judgments = [
            j for j in get_judgments(week_start, as_of=as_of, sector=sector)
            if j["status"] == "success" and j["direction"] in DIRECTION_SIGN
        ]
        total = 0.0
        used_fallback = False
        for j in judgments:
            sign = DIRECTION_SIGN[j["direction"]]
            confidence = float(j["confidence"]) if j["confidence"] is not None else 0.5

            p_i = None
            if train_weeks:
                p_i = estimate_p_i(
                    j["model"], j["perspective"], sector,
                    train_weeks=train_weeks, as_of=as_of,
                )
            if p_i is None:
                used_fallback = True
                weight = confidence
            else:
                weight = _log_odds_weight(p_i) * confidence

            total += weight * sign

        scores.append(SectorScore(
            sector=sector, score=total, num_judges=len(judgments),
            used_fallback=used_fallback,
        ))

    return sorted(scores, key=lambda s: s.score, reverse=True)


# ------------------------------------------------------------------
# マクロ局面判定(4-9節末、3節のインベストメントクロック表の逆引き)
# ------------------------------------------------------------------

# 3節の表そのもの。「局面 → 典型的に強いセクター」の対応
PHASE_STRONG_SECTORS: dict[str, tuple[str, ...]] = {
    "リフレ(回復初期)": ("銀行", "金融（除く銀行）", "不動産"),
    "回復(拡張)": ("電機・精密", "自動車・輸送機"),
    "過熱": ("エネルギー資源", "素材・化学"),
    "スタグフレーション(後退)": ("医薬品", "小売"),
}


def _cosine_similarity(a: dict[str, float], b: dict[str, float], keys: list[str]) -> float:
    va = [a.get(k, 0.0) for k in keys]
    vb = [b.get(k, 0.0) for k in keys]
    dot = sum(x * y for x, y in zip(va, vb))
    na = math.sqrt(sum(x * x for x in va))
    nb = math.sqrt(sum(x * x for x in vb))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def detect_phase(sector_scores: list[SectorScore]) -> str | None:
    """観測されたセクター横断スコアと4局面の典型プロファイルの類似度を比較し、
    最も近い局面名を返す(4-9節末: 非LLMの決定論的処理)。

    典型プロファイルは `PHASE_STRONG_SECTORS` に挙がるセクターを1.0、
    それ以外を0.0とした17次元ベクトル。観測側はセクタースコアそのもの
    (符号付き)を使う。全セクターのスコアが0(判定が1件も無い週)なら
    コサイン類似度が定義できないため None を返す。
    """
    observed = {s.sector: s.score for s in sector_scores}
    keys = sorted(SECTOR_DESCRIPTIONS)

    best_phase, best_sim = None, -2.0
    for phase, strong in PHASE_STRONG_SECTORS.items():
        profile = {sec: (1.0 if sec in strong else 0.0) for sec in keys}
        sim = _cosine_similarity(observed, profile, keys)
        if sim > best_sim:
            best_phase, best_sim = phase, sim

    if best_sim <= 0.0:
        return None
    return best_phase
