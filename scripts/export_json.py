"""
予測結果のJSON書き出し(2026-08-02)

`app_macro_forecast.weekly_prediction` を読み、そのまま配れるJSONにする。

出力:
    <out>/latest.json             … 最新週の全内容
    <out>/weeks/<YYYY-MM-DD>.json … 各週
    <out>/index.json              … 週の一覧(新しい順)

【⚠️ web/public/ には書かない(2026-08-02変更)】当初はVercelが静的配信する
`web/public/data/` へ書き出していたが、**表示層に認証を入れた時点で
この置き場は成立しなくなった**。`web/public/` 配下はURLを知っていれば
誰でも取得でき、ログイン画面を迂回して金融データが読めてしまう。
表示層は Supabase の認証付きビュー(`db/005_web_views_rls.sql`)を
直接読む方式に変えたので、こちらの出力は**提出用アーカイブ・
オフラインでの再現確認**のための成果物という位置づけになった。

使い方:
    python -m scripts.export_json                  # exports/ に書く
    python -m scripts.export_json --weeks 52
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

from src.repository import get_connection

DEFAULT_OUT = Path("exports")


def _to_jsonable(value):
    """date / Decimal など JSON にできない型を落とし込む。"""
    if isinstance(value, (dt.date, dt.datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _to_jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_jsonable(v) for v in value]
    if hasattr(value, "__float__") and not isinstance(value, (int, float, bool)):
        return float(value)
    return value


def load_weeks(limit: int) -> list[dict]:
    """weekly_prediction を新しい順に読む。

    同一 week_start に複数の observed_at がある場合(再計算)は最新の1件。
    表示は「今の我々の最善の見立て」を出すので、ここは as_of で絞らない
    (バックテストの読み取りとは目的が違う)。
    """
    sql = """
        SELECT DISTINCT ON (week_start)
               week_start, sector_ranking, macro_phase,
               narrative_text, narrative_model, observed_at
        FROM app_macro_forecast.weekly_prediction
        ORDER BY week_start DESC, observed_at DESC
        LIMIT %(limit)s
    """
    with get_connection() as conn:
        return conn.execute(sql, {"limit": limit}).fetchall()


def load_judgment_counts(week_start: dt.date) -> dict:
    """その週の判定の内訳(モデル別・方向別)。透明性のために添える。"""
    sql = """
        SELECT model, direction, status, count(*) AS n
        FROM app_macro_forecast.judgment
        WHERE week_start = %(week_start)s
        GROUP BY 1, 2, 3
    """
    with get_connection() as conn:
        rows = conn.execute(sql, {"week_start": week_start}).fetchall()
    return {
        "total": sum(r["n"] for r in rows),
        "by_model": [
            {"model": r["model"], "direction": r["direction"],
             "status": r["status"], "count": r["n"]}
            for r in rows
        ],
    }


def build_week_payload(row: dict) -> dict:
    ranking = row["sector_ranking"]
    if isinstance(ranking, str):
        ranking = json.loads(ranking)
    return _to_jsonable({
        "week_start": row["week_start"],
        "macro_phase": row["macro_phase"],
        "sector_ranking": ranking,
        "narrative_text": row["narrative_text"],
        "narrative_model": row["narrative_model"],
        "observed_at": row["observed_at"],
        "judgments": load_judgment_counts(row["week_start"]),
    })


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.export_json",
        description="weekly_prediction を提出用アーカイブのJSONに書き出す",
    )
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--weeks", type=int, default=52,
                        help="書き出す週数(新しい順。既定: 52)")
    args = parser.parse_args()

    rows = load_weeks(args.weeks)
    if not rows:
        print("weekly_prediction が空です。先に python -m src.pipeline を実行してください。")
        return

    weeks_dir = args.out / "weeks"
    weeks_dir.mkdir(parents=True, exist_ok=True)

    payloads = [build_week_payload(r) for r in rows]
    for payload in payloads:
        (weeks_dir / f"{payload['week_start']}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    (args.out / "latest.json").write_text(
        json.dumps(payloads[0], ensure_ascii=False, indent=2), encoding="utf-8")

    (args.out / "index.json").write_text(json.dumps({
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "weeks": [
            {"week_start": p["week_start"], "macro_phase": p["macro_phase"]}
            for p in payloads
        ],
    }, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"{len(payloads)}週分を {args.out} に書き出しました(最新: {payloads[0]['week_start']})")


if __name__ == "__main__":
    main()
