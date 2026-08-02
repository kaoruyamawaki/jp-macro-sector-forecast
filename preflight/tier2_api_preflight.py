"""
Tier2 APIプリフライト検証スクリプト(handoff-summary.md 6-8節)

目的: 本番のStage 1フルラン(102判定 x 156週 = 15,912回)に入る前に、
系統A(OpenAI GPT-5.4 Mini)・系統B(Google Gemini 3.5 Flash-Lite)それぞれで
少数サンプルのドライラン(応答品質・実コスト)とバーストテスト(持続レート制限)を行う。

前提:
- .env に OPENAI_API_KEY と GEMINI_API_KEY を設定しておくこと(このスクリプトはキーを扱わない)
- pip install openai google-genai python-dotenv pydantic

実行例:
    python preflight/tier2_api_preflight.py sample   # 各系統10件、応答品質とコストを確認
    python preflight/tier2_api_preflight.py burst    # 短時間に連続送信し、レート制限に達する回数を確認

どちらのモードも、実際にAPIを叩く前にコスト見込みを表示し、y/n の確認を挟む。
"""

import argparse
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv
from pydantic import BaseModel

load_dotenv()

RESULTS_DIR = Path(__file__).parent / "results"

# 2026-07-29時点でKaoruさんが承認した価格(handoff-summary.md 6-4節)。
# 実際の請求と食い違っていないか、プリフライト実行時に各社の公式料金ページで再確認すること。
PRICING_PER_1M_TOKENS = {
    "gpt-5.4-mini": {"input": 0.75, "output": 4.50},
    "gemini-3.5-flash-lite": {"input": 0.30, "output": 2.50},
}

# 4-9節のTier2出力契約: {sector, perspective, direction, confidence, rationale}
SAMPLE_PROMPTS = [
    {"sector": "自動車・輸送機", "perspective": "fundamental"},
    {"sector": "銀行", "perspective": "technical"},
    {"sector": "情報通信・サービスその他", "perspective": "sentiment"},
    {"sector": "エネルギー資源", "perspective": "fundamental"},
    {"sector": "小売", "perspective": "technical"},
]


class Tier2Judgment(BaseModel):
    sector: str
    perspective: str
    direction: str  # "bullish" | "bearish" | "neutral"
    confidence: float  # 0.0-1.0
    rationale: str


def build_prompt(sector: str, perspective: str) -> str:
    return (
        f"あなたは{perspective}分析の専門アナリストです。"
        f"日本株の「{sector}」セクターについて、直近の状況を踏まえた方向感(bullish/bearish/neutral)、"
        f"確信度(0.0〜1.0)、根拠を1〜2文で述べてください。"
        "これはプリフライト検証用のダミー実行であり、実データは付与していません。"
        "実データが無い旨を前提に、フォーマット確認のためのサンプル回答を返してください。"
    )


def estimate_cost(model_key: str, n_calls: int, est_input_tokens=250, est_output_tokens=150) -> float:
    p = PRICING_PER_1M_TOKENS[model_key]
    per_call = (est_input_tokens * p["input"] + est_output_tokens * p["output"]) / 1_000_000
    return per_call * n_calls


def confirm(message: str) -> bool:
    resp = input(f"{message} [y/N]: ").strip().lower()
    return resp == "y"


def call_openai(sector: str, perspective: str) -> dict:
    from openai import OpenAI

    client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
    t0 = time.monotonic()
    response = client.chat.completions.create(
        model="gpt-5.4-mini",
        messages=[{"role": "user", "content": build_prompt(sector, perspective)}],
        response_format={
            "type": "json_schema",
            "json_schema": {
                "name": "tier2_judgment",
                "schema": Tier2Judgment.model_json_schema(),
                "strict": True,
            },
        },
    )
    latency = time.monotonic() - t0
    content = response.choices[0].message.content
    parsed = Tier2Judgment.model_validate_json(content)
    usage = response.usage
    return {
        "vendor": "openai",
        "model": response.model,
        "latency_sec": latency,
        "input_tokens": usage.prompt_tokens,
        "output_tokens": usage.completion_tokens,
        "parsed_ok": True,
        "judgment": parsed.model_dump(),
    }


def call_gemini(sector: str, perspective: str) -> dict:
    from google import genai
    from google.genai import types

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    t0 = time.monotonic()
    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=build_prompt(sector, perspective),
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=Tier2Judgment,
        ),
    )
    latency = time.monotonic() - t0
    parsed = Tier2Judgment.model_validate_json(response.text)
    usage = response.usage_metadata
    return {
        "vendor": "gemini",
        "model": "gemini-3.5-flash-lite",
        "latency_sec": latency,
        "input_tokens": usage.prompt_token_count,
        "output_tokens": usage.candidates_token_count,
        "parsed_ok": True,
        "judgment": parsed.model_dump(),
    }


def run_sample():
    n = len(SAMPLE_PROMPTS)
    est = estimate_cost("gpt-5.4-mini", n) + estimate_cost("gemini-3.5-flash-lite", n)
    print(f"サンプル実行: 各系統{n}件、合計{n * 2}回のAPI呼び出し。")
    print(f"想定コスト(概算、トークン数は仮定値): 約${est:.4f}")
    if not confirm("実行しますか?"):
        print("中止しました。")
        return

    results = []
    for p in SAMPLE_PROMPTS:
        try:
            results.append(call_openai(**p))
        except Exception as e:
            results.append({"vendor": "openai", "error": str(e), **p})
        try:
            results.append(call_gemini(**p))
        except Exception as e:
            results.append({"vendor": "gemini", "error": str(e), **p})

    _save_results("sample", results)
    _print_summary(results)


def run_burst(max_calls=60, interval_sec=1.0):
    est = estimate_cost("gpt-5.4-mini", max_calls) + estimate_cost("gemini-3.5-flash-lite", max_calls)
    print(f"バーストテスト: 各系統最大{max_calls}回、{interval_sec}秒間隔で送信。")
    print(f"想定コスト上限(概算): 約${est:.4f}(429エラーで早期終了した場合はこれより少ない)")
    if not confirm("実行しますか?"):
        print("中止しました。")
        return

    for vendor, call_fn in [("openai", call_openai), ("gemini", call_gemini)]:
        results = []
        prompt = SAMPLE_PROMPTS[0]
        for i in range(max_calls):
            try:
                results.append(call_fn(**prompt))
            except Exception as e:
                results.append({"vendor": vendor, "call_index": i, "error": str(e)})
                print(f"[{vendor}] {i+1}回目でエラー: {e}")
                break
            time.sleep(interval_sec)
        print(f"[{vendor}] {len(results)}回中エラー無しで完了した回数を確認してください。")
        _save_results(f"burst_{vendor}", results)


def _save_results(tag: str, results: list[dict]):
    RESULTS_DIR.mkdir(exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = RESULTS_DIR / f"{tag}_{ts}.json"
    path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"結果を保存しました: {path}")


def _print_summary(results: list[dict]):
    for r in results:
        if "error" in r:
            print(f"  [{r['vendor']}] ERROR: {r['error']}")
            continue
        cost = (
            r["input_tokens"] * PRICING_PER_1M_TOKENS[
                "gpt-5.4-mini" if r["vendor"] == "openai" else "gemini-3.5-flash-lite"
            ]["input"]
            + r["output_tokens"] * PRICING_PER_1M_TOKENS[
                "gpt-5.4-mini" if r["vendor"] == "openai" else "gemini-3.5-flash-lite"
            ]["output"]
        ) / 1_000_000
        print(
            f"  [{r['vendor']}] {r['latency_sec']:.2f}s, "
            f"in={r['input_tokens']} out={r['output_tokens']} tokens, "
            f"実コスト=${cost:.6f}, JSON parse OK"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["sample", "burst"])
    args = parser.parse_args()

    missing = [k for k in ("OPENAI_API_KEY", "GEMINI_API_KEY") if not os.environ.get(k)]
    if missing:
        raise SystemExit(
            f".envに{', '.join(missing)}が設定されていません。"
            "チャットには貼らず、.envファイルに直接追記してください。"
        )

    if args.mode == "sample":
        run_sample()
    else:
        run_burst()
