"""
Tier2アナリスト呼び出し(handoff-summary.md 4-9節・6-4節)

指示役(`src/director.py`)の指示を検証ゲート(`src/gate.py`)に通し、合格したものだけを
系統A(GPT-5.4 Mini)・系統B(Gemini 3.5 Flash-Lite)へ送る。各視点(fundamental/
technical/sentiment)は別々の一次データをコンテキストとして添える(4-9節の3視点は
同じ論点構造を異なる一次データに向けたもの)。

【出力契約(4-5節)】
    {"sector", "perspective", "direction": "bullish"|"bearish"|"neutral",
     "confidence": 0.0-1.0, "rationale": "..."}

【モデルのバージョン固定(6-9節)】`judgment.model` はエイリアスではなく
日付付きスナップショット文字列を入れる。OpenAIは応答の `response.model` を
そのまま使う(APIが実際のスナップショットを返すため)。Geminiは
`google-genai` のレスポンスにスナップショット文字列が乗らないため、
呼び出し時に固定した文字列(`GEMINI_MODEL`)を使う
(6-8節プリフライトと同じ制約)。

【失敗の扱い(6-7節)】API呼び出しが例外を投げた場合は
`status="failed", direction=None` として記録する。中立(棄権)と取り違えると
p_iにバイアスが乗るため、明確に区別する。
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json

from pydantic import BaseModel

from . import gate
from .director import generate_instruction
from .indicators import compute_indicators
from .repository import get_financials, get_news, get_stock_master, insert_judgment

OPENAI_MODEL = "gpt-5.4-mini"
# Gemini はレスポンスにスナップショット文字列を返さないため、ここで固定する
# (6-9節: エイリアスではなくスナップショットバージョンを judgment.model に入れる)
GEMINI_MODEL = "gemini-3.5-flash-lite"

_FUNDAMENTAL_METRICS = (
    "net_sales", "operating_income", "net_income", "equity",
    "issued_shares", "treasury_shares",
)

_MAX_NEWS_TITLES = 8


class Tier2Judgment(BaseModel):
    sector: str
    perspective: str
    direction: str  # "bullish" | "bearish" | "neutral"
    confidence: float
    rationale: str


def prompt_hash(instruction: dict) -> str:
    """指示文からキャッシュキーを作る(4-9節のStage 1キャッシュの実体)。

    同じ指示文には同じハッシュを与え、系統A・系統Bで共有する
    (judgment の主キーに model が別途入るので、二社の判定が衝突することはない)。
    """
    canonical = json.dumps(
        {"sector": instruction["sector"], "perspective": instruction["perspective"],
         "points": instruction["points"]},
        ensure_ascii=False, sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


# ------------------------------------------------------------------
# 視点ごとのコンテキスト構築(4-9節: 3視点は別々の一次データを向く)
# ------------------------------------------------------------------

def _sector_symbols(sector: str, *, as_of) -> list[str]:
    return [r["symbol"] for r in get_stock_master(as_of=as_of)
            if r["sector_topix17"] == sector]


def _one_year_earlier(fiscal_period: str) -> str | None:
    """`Q2024-03` → `Q2023-03` のように、同じ月の1年前の期を返す。

    EDINETの `fiscal_period` は接頭辞が `Q`(四半期)と `Y`(通期)の2種類あり、
    形式が想定と違えば None を返す(例外を投げて取り込み全体を止めない)。
    月を揃えるのは季節性のため —— 3月期と12月期を比べても意味が無い。
    """
    if len(fiscal_period) < 3 or fiscal_period[0] not in ("Q", "Y"):
        return None
    prefix, rest = fiscal_period[0], fiscal_period[1:]
    year, sep, month = rest.partition("-")
    if not sep or not year.isdigit():
        return None
    return f"{prefix}{int(year) - 1}-{month}"


def build_fundamental_context(sector: str, *, as_of) -> str:
    """raw.edinet_financial から、セクター構成銘柄の**前年同期比**を集計する。

    **合計値だけを渡してはいけない**(2026-08-02、実API初回ランで判明)。
    「売上高123兆円」という水準値には方向感が無く、Tier2は判断材料が無いと
    見て34件すべてneutralを返した。fundamental視点が信号を出すには
    **時系列の変化**が要る。

    そこで銘柄ごとに `fiscal_period`(`Q2024-03` 形式)を新しい順に並べ、
    **直近期と1年前の同じ月の期**を突き合わせて前年同期比を出し、
    セクター内で集計する(増収・減収の銘柄数と、合計値ベースの伸び率)。

    厳密な連結・単体の区別や決算期変更の処理はしていない簡易版
    (正式なTier1構造化層は未実装)。
    """
    symbols = _sector_symbols(sector, as_of=as_of)
    if not symbols:
        return f"{sector}セクターの構成銘柄が見つからない。"

    rows = get_financials(symbols, as_of=as_of)

    # (symbol, metric) -> {fiscal_period: value}
    by_symbol: dict[tuple[str, str], dict[str, float]] = {}
    for r in rows:
        if r["metric_key"] not in _FUNDAMENTAL_METRICS or r["value"] is None:
            continue
        by_symbol.setdefault((r["symbol"], r["metric_key"]), {})[
            r["fiscal_period"]] = float(r["value"])

    lines = [f"{sector}セクター({len(symbols)}銘柄)の直近開示と前年同期比:"]
    for metric in _FUNDAMENTAL_METRICS:
        total_sum = 0.0
        # ⚠️ 伸び率の分子と分母は**同じ銘柄集合**から作ること。
        # 全銘柄の直近合計 ÷ 一部銘柄の前年合計 を計算すると +55543% のような
        # 無意味な値になる(2026-08-02、実データで実際に出した)
        paired_latest = paired_prior = 0.0
        up = down = 0
        disclosed = 0

        for (symbol, m), periods in by_symbol.items():
            if m != metric or not periods:
                continue
            disclosed += 1
            latest_period = max(periods)
            total_sum += periods[latest_period]

            prior_period = _one_year_earlier(latest_period)
            if prior_period is None or prior_period not in periods:
                continue
            paired_latest += periods[latest_period]
            paired_prior += periods[prior_period]
            if periods[latest_period] > periods[prior_period]:
                up += 1
            elif periods[latest_period] < periods[prior_period]:
                down += 1

        if disclosed == 0:
            lines.append(f"- {metric}: データなし")
            continue

        if paired_prior != 0 and (up + down) > 0:
            growth = paired_latest / paired_prior - 1.0
            lines.append(
                f"- {metric}: 合計 {total_sum:,.0f}、前年同期比 {growth:+.1%}"
                f"(比較可能な{up + down}社中 増加{up}社 / 減少{down}社、"
                f"{disclosed}/{len(symbols)}銘柄で開示あり)"
            )
        else:
            lines.append(
                f"- {metric}: 合計 {total_sum:,.0f}"
                f"(前年同期の対応データが無く比較不能、{disclosed}/{len(symbols)}銘柄で開示あり)"
            )
    return "\n".join(lines)


def build_technical_context(sector: str, week_start: dt.date, *, as_of) -> str:
    """src/indicators.py のzスコアをそのままコンテキストにする。"""
    rows = compute_indicators(week_start, as_of=as_of)
    row = next((r for r in rows if r["sector"] == sector), None)
    if row is None:
        return f"{sector}セクターの指標が算出できない(履歴不足)。"

    keys = ["momentum_1w_z", "momentum_4w_z", "momentum_13w_z", "momentum_26w_z",
            "relative_strength_z", "volatility_13w_z", "volume_ratio_z", "ma_deviation_13w_z"]
    lines = [f"{sector}セクターの週次テクニカル指標(17セクター横断のzスコア):"]
    for k in keys:
        v = row.get(k)
        lines.append(f"- {k}: {'欠測' if v is None else f'{v:+.2f}'}")
    return "\n".join(lines)


def build_sentiment_context(sector: str, week_start: dt.date, *, as_of) -> str:
    """raw.news_article から該当セクターの記事見出しを列挙する。"""
    rows = [r for r in get_news(week_start, as_of=as_of)
            if sector in (r["sector_tags"] or [])]
    if not rows:
        return f"{sector}セクターに関連する報道が今週は0件。"

    lines = [f"{sector}セクター関連の報道 {len(rows)}件(直近{_MAX_NEWS_TITLES}件の見出し):"]
    for r in rows[:_MAX_NEWS_TITLES]:
        lines.append(f"- {r['title']}")
    return "\n".join(lines)


# as_of はどのビルダーでもキーワード専用。位置引数で渡すと TypeError になる
# (2026-08-02、初回の実API試行で実際に踏んだ。テストが build_context 自体を
# モックしていたため、モックでは露見しなかった)
_CONTEXT_BUILDERS = {
    "fundamental": lambda sector, week_start, as_of: build_fundamental_context(
        sector, as_of=as_of),
    "technical": lambda sector, week_start, as_of: build_technical_context(
        sector, week_start, as_of=as_of),
    "sentiment": lambda sector, week_start, as_of: build_sentiment_context(
        sector, week_start, as_of=as_of),
}


def build_context(sector: str, perspective: str, week_start: dt.date, *, as_of) -> str:
    return _CONTEXT_BUILDERS[perspective](sector, week_start, as_of)


def build_prompt(instruction: dict, context: str) -> str:
    points = "\n".join(f"- {p}" for p in instruction["points"])
    return (
        f"あなたは日本株「{instruction['sector']}」セクターの"
        f"{instruction['perspective']}分析を担当するアナリストです。\n\n"
        f"確認すべき論点:\n{points}\n\n"
        f"参照データ:\n{context}\n\n"
        "上記のデータのみを根拠に、方向感(bullish/bearish/neutral)、"
        "確信度(0.0〜1.0)、根拠(1〜2文)を返してください。"
        "データが乏しく判断できない場合は neutral とし、確信度は低めにしてください。"
    )


# ------------------------------------------------------------------
# API呼び出し(preflight/tier2_api_preflight.py と同じパターン)
# ------------------------------------------------------------------

def _openai_strict_schema() -> dict:
    """OpenAIのstrictな構造化出力が要求する形にpydanticのスキーマを整える。

    **`additionalProperties: false` を自分で足す必要がある。** pydantic の
    `model_json_schema()` はこれを出力しないため、そのまま渡すと
    400 `'additionalProperties' is required to be supplied and to be false`
    で弾かれる(2026-08-02、初回の実API呼び出しで判明)。
    """
    schema = Tier2Judgment.model_json_schema()
    schema["additionalProperties"] = False
    return schema


def call_openai(prompt: str) -> tuple[Tier2Judgment, str]:
    """系統A(GPT-5.4 Mini)を呼ぶ。戻り値は (判定, 実際のモデルスナップショット文字列)。"""
    from openai import OpenAI

    client = OpenAI()
    response = client.chat.completions.create(
        model=OPENAI_MODEL,
        messages=[{"role": "user", "content": prompt}],
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "tier2_judgment",
                "schema": _openai_strict_schema(),
                "strict": True,
            },
        },
    )
    parsed = Tier2Judgment.model_validate_json(response.choices[0].message.content)
    return parsed, response.model


def call_gemini(prompt: str) -> tuple[Tier2Judgment, str]:
    """系統B(Gemini 3.5 Flash-Lite)を呼ぶ。"""
    from google import genai
    from google.genai import types

    client = genai.Client()
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=Tier2Judgment,
        ),
    )
    parsed = Tier2Judgment.model_validate_json(response.text)
    return parsed, GEMINI_MODEL


def run_tier2_for_instruction(
    instruction: dict, week_start: dt.date, *, as_of,
) -> list[dict]:
    """1つの(セクター,視点)指示について、2系統ぶんの判定行を作りDBへ追記する。

    ゲート不合格の指示は呼ばない(6-6節: 安い側で品質を担保してから高い側に渡す)。
    失敗したAPI呼び出しは status="failed" として記録する(6-7節)。
    """
    result = gate.check_instruction(instruction)
    if not result.passed:
        raise ValueError(f"指示がゲートを通らない: {result.reason_text}")

    context = build_context(
        instruction["sector"], instruction["perspective"], week_start, as_of=as_of,
    )
    prompt = build_prompt(instruction, context)
    p_hash = prompt_hash(instruction)

    # モジュール属性を実行時に引く(テストの monkeypatch がここに効くようにする。
    # 定義時に辞書へ束縛すると、後から call_openai/call_gemini を差し替えても
    # 反映されない)
    callers = {"openai": call_openai, "gemini": call_gemini}

    rows = []
    for vendor, call_fn in callers.items():
        try:
            judgment, model = call_fn(prompt)
            rows.append({
                "week_start": week_start, "sector": instruction["sector"],
                "perspective": instruction["perspective"], "model": model,
                "direction": judgment.direction, "confidence": judgment.confidence,
                "rationale": judgment.rationale, "prompt_hash": p_hash,
                "status": "success", "observed_at": week_start,
            })
        except Exception as e:
            fallback_model = OPENAI_MODEL if vendor == "openai" else GEMINI_MODEL
            rows.append({
                "week_start": week_start, "sector": instruction["sector"],
                "perspective": instruction["perspective"], "model": fallback_model,
                "direction": None, "confidence": None,
                "rationale": f"API呼び出し失敗({vendor}): {type(e).__name__}",
                "prompt_hash": p_hash, "status": "failed", "observed_at": week_start,
            })

    insert_judgment(rows)
    return rows


def run_tier2_for_week(
    week_start: dt.date, phase: str, *, as_of, sectors=None, perspectives=None,
) -> dict[str, int]:
    """1週間分、指定セクター×視点の全組についてTier2を回す。

    `sectors`/`perspectives` を絞れば実演用に一部だけ回せる
    (月曜提出は全17セクターを回すが、動作確認は少数からで良い)。
    """
    from .director import VALID_PERSPECTIVES
    from .sectors import SECTOR_DESCRIPTIONS

    sectors = sectors or sorted(SECTOR_DESCRIPTIONS)
    perspectives = perspectives or VALID_PERSPECTIVES

    stats = {"instructions": 0, "gate_rejected": 0, "success": 0, "failed": 0}
    for sector in sectors:
        for perspective in perspectives:
            instruction = generate_instruction(sector, perspective, phase)
            stats["instructions"] += 1
            result = gate.check_instruction(instruction)
            if not result.passed:
                stats["gate_rejected"] += 1
                continue
            rows = run_tier2_for_instruction(instruction, week_start, as_of=as_of)
            stats["success"] += sum(1 for r in rows if r["status"] == "success")
            stats["failed"] += sum(1 for r in rows if r["status"] == "failed")
    return stats
