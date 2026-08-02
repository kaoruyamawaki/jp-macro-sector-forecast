"""
ローカルDB → クラウドDB への同期(handoff-summary.md 4-12節、2026-08-02)

【なぜ全部を送らないのか】ローカルのDBは2.3GBあり、その97.6%(2,245MB)が
`raw.price_daily` の25年分である。Supabase / Neon の無料枠は500MBなので入らない。

**しかし25年分が要るのは「156週のセクター指数をバックフィルする」という
一度きりの計算のためだけ**である。週次のライブ運用に必要な履歴は:

| テーブル | 必要な範囲 | 理由 |
|---|---|---|
| `price_daily` | **直近60週** | `indicators.py` の出来高比が52週平均を見る。余裕を持たせて60週 |
| `edinet_financial` | 全件(35MB) | 前年同期比のため2年分は要る。全件でも小さい |
| `news_article` | 全件 | `sentiment` 視点の入力 |
| `sector_index` | 全件(544kB) | 26週モメンタムの入力。小さいので全部送る |
| `stock_master` | 全件 | 母集団 |
| `macro_series` | 全件 | 因果グラフの根ノード |
| `judgment` / `weekly_prediction` | 全件 | 出力。表示層が読む |

これで約210MBに収まり、無料枠の中で**週次運用はクラウドだけで完結する**。
25年分の株価と156週バックテストはローカルに残す(研究用の一度きりの計算であり、
定期実行の対象ではない)。

【冪等】全テーブル `ON CONFLICT DO NOTHING`。再実行しても重複しない
(`src/repository/write.py` の追記のみ方針と同じ)。

使い方:
    # .env に DATABASE_URL(クラウド側)と POSTGRES_*(ローカル側)の両方を置く
    python -m scripts.sync_to_cloud --schema      # スキーマだけ作る(初回)
    python -m scripts.sync_to_cloud               # データを同期
    python -m scripts.sync_to_cloud --price-weeks 104
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(_ROOT / ".env")

# (テーブル名, ON CONFLICT の列, 追加のWHERE句)。依存順に並べること
_TABLES: tuple[tuple[str, str, str], ...] = (
    ("raw.stock_master", "symbol, observed_at", ""),
    ("raw.macro_series", "series_id, event_date, observed_at", ""),
    ("raw.edinet_financial", "symbol, fiscal_period, metric_key, observed_at", ""),
    ("raw.news_article", "article_id", ""),
    ("raw.price_daily", "symbol, event_date, observed_at",
     "WHERE event_date >= CURRENT_DATE - INTERVAL '{price_weeks} weeks'"),
    ("app_macro_forecast.sector_index", "week_start, sector, observed_at", ""),
    ("app_macro_forecast.judgment",
     "week_start, sector, perspective, model, prompt_hash", ""),
    ("app_macro_forecast.weekly_prediction", "week_start, observed_at", ""),
)

_BATCH = 5000


def _adapt(value, is_jsonb: bool):
    """JSONB列の値を再びJSONBとして書き戻せる形に包む。

    psycopg3 は JSONB を読むとき Python の dict / list に**展開して**返す。
    そのまま INSERT に渡すと `cannot adapt type 'dict'` で落ちる
    (psycopg は「この dict を JSONB にしたいのか複合型にしたいのか」を
    推測しない方針のため)。対象は `weekly_prediction.sector_ranking` と
    `optimization_run.genome_json`。

    **Python の型で判定してはいけない。** `news_article.sector_tags` は
    `TEXT[]` で、これも list として返るため、list を一律に包むと
    `column "sector_tags" is of type text[] but expression is of type jsonb`
    で落ちる。判定はスキーマ側の `data_type` に依らせる。
    """
    return Jsonb(value) if is_jsonb and value is not None else value


def _local_connection() -> psycopg.Connection:
    """ローカルDBへの接続。DATABASE_URL を無視して POSTGRES_* を使う。

    `src.repository.db.get_connection` は DATABASE_URL を優先するため、
    このスクリプトでは使えない(両側に同時に繋ぐ必要がある)。
    """
    return psycopg.connect(
        host=os.environ["POSTGRES_HOST"], port=os.environ["POSTGRES_PORT"],
        dbname=os.environ["POSTGRES_DB"], user=os.environ["POSTGRES_USER"],
        password=os.environ["POSTGRES_PASSWORD"], row_factory=dict_row,
    )


def _cloud_connection() -> psycopg.Connection:
    from src.repository.db import _with_sslmode

    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError(
            ".env に DATABASE_URL が設定されていません"
            "(Supabase / Neon の接続文字列。チャットには貼らないこと)"
        )
    return psycopg.connect(_with_sslmode(url), row_factory=dict_row)


def create_schema(cloud: psycopg.Connection) -> None:
    """db/*.sql を順に流してクラウド側にスキーマを作る。

    全て `CREATE TABLE IF NOT EXISTS` なので再実行しても安全。
    ただし `db/004_price_daily_observed_at_fix.sql` は
    **ローカルのデータを直す一度きりの修正**なので流さない
    (クラウドには修正後の値だけが同期されるため不要。流すと
    存在しない前提の DELETE が走る)。
    """
    skip = {"004_price_daily_observed_at_fix.sql"}
    for path in sorted((_ROOT / "db").glob("*.sql")):
        if path.name in skip:
            print(f"  skip {path.name}(ローカル専用の一度きりの修正)")
            continue
        print(f"  apply {path.name}")
        cloud.execute(path.read_text(encoding="utf-8"))
    cloud.commit()


def sync_table(
    local: psycopg.Connection, cloud: psycopg.Connection,
    table: str, conflict_cols: str, where: str,
) -> int:
    """1テーブルを丸ごと(またはWHEREで絞って)コピーする。

    列名はローカル側の実際の列順から取る。スキーマが両側で一致している前提
    (`create_schema` が同じ db/*.sql から作っているため成り立つ)。
    """
    schema, name = table.split(".")
    columns = [
        r for r in local.execute(
            "SELECT column_name, data_type FROM information_schema.columns"
            " WHERE table_schema=%s AND table_name=%s ORDER BY ordinal_position",
            (schema, name),
        ).fetchall()
        # BIGSERIAL の代理キーは送らない(両側で採番が食い違うため)
        if r["column_name"] != "sample_id"
    ]
    cols = [r["column_name"] for r in columns]
    # JSONB列は書き戻す際に包み直す必要がある(`_adapt` のコメント参照)
    jsonb_cols = {r["column_name"] for r in columns if r["data_type"] == "jsonb"}
    col_list = ", ".join(f'"{c}"' for c in cols)
    placeholders = ", ".join(["%s"] * len(cols))
    insert_sql = (
        f"INSERT INTO {table} ({col_list}) VALUES ({placeholders})"
        f" ON CONFLICT ({conflict_cols}) DO NOTHING"
    )

    total = 0
    with local.cursor(name=f"sync_{name}") as src:  # サーバサイドカーソル
        src.itersize = _BATCH
        src.execute(f"SELECT {col_list} FROM {table} {where}")
        with cloud.cursor() as dst:
            while True:
                rows = src.fetchmany(_BATCH)
                if not rows:
                    break
                dst.executemany(
                    insert_sql,
                    [tuple(_adapt(r[c], c in jsonb_cols) for c in cols)
                     for r in rows],
                )
                cloud.commit()
                total += len(rows)
                print(f"    {table}: {total:,} 行", end="\r", flush=True)
    print(f"    {table}: {total:,} 行 完了" + " " * 20)
    return total


def prune_cloud(cloud: psycopg.Connection, price_weeks: int) -> int:
    """クラウド側の `price_daily` から保持窓より古い行を消す。

    **これが無いとクラウドDBは永久に増え続ける。** 同期は追記のみ
    (`ON CONFLICT DO NOTHING`)なので、毎週new分が積み増されるだけで
    古い行は消えない。週あたり約8,400行(約2.3MB)increaseし、
    1年で無料枠500MBに達する。

    消してよい理由は、`price_daily` の古い行がクラウド側では
    **どこからも読まれない**から。`indicators.py` の出来高比が見るのは
    52週で、保持窓(既定60週)はそれを覆っている。25年分の原本は
    ローカルに残っており、156週バックテストはそちらで回す。

    **ローカルDBには一切触れない。** 消すのはクラウド側のコピーだけ。
    """
    with cloud.cursor() as cur:
        cur.execute(
            "DELETE FROM raw.price_daily"
            " WHERE event_date < CURRENT_DATE - make_interval(weeks => %s)",
            (price_weeks,),
        )
        deleted = cur.rowcount
    cloud.commit()
    return deleted


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.sync_to_cloud",
        description="ローカルDBのライブ運用サブセットをクラウドDBへ同期する",
    )
    parser.add_argument("--schema", action="store_true",
                        help="データ同期の前にスキーマを作る(初回のみ)")
    parser.add_argument("--price-weeks", type=int, default=60,
                        help="price_daily を何週分送るか(既定: 60。"
                             "indicators.py の52週窓に余裕を持たせた値)")
    parser.add_argument("--prune", action="store_true",
                        help="同期後、クラウド側の保持窓より古い price_daily を削除する"
                             "(無料枠内で永続運用するために必要)")
    args = parser.parse_args()

    totals = {}
    pruned = None
    with _local_connection() as local, _cloud_connection() as cloud:
        if args.schema:
            print("スキーマを作成:")
            create_schema(cloud)

        print("データを同期:")
        for table, conflict_cols, where in _TABLES:
            totals[table] = sync_table(
                local, cloud, table, conflict_cols,
                where.format(price_weeks=args.price_weeks),
            )

        if args.prune:
            print("保持窓より古い price_daily を削除:")
            pruned = prune_cloud(cloud, args.price_weeks)
            print(f"    {pruned:,} 行を削除")

    print("\n同期完了:")
    for table, n in totals.items():
        print(f"  {table}: {n:,} 行")
    if pruned is not None:
        print(f"  (price_daily から {pruned:,} 行を削除して保持窓{args.price_weeks}週に維持)")


if __name__ == "__main__":
    main()
