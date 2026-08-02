"""
マクロ時系列・企業財務取得のCLIエントリポイント(7節)

使い方:
    python -m src.ingest                                  # fred+mof、2020-01-01〜今日
    python -m src.ingest --source fred --start 2026-06-01 --end 2026-07-25
    python -m src.ingest --source mof
    python -m src.ingest --source edinet --start 2026-05-15 --end 2026-05-15 --limit 10
    python -m src.ingest --source jpx     # 銘柄マスタ+data/symbols.txt 出力
    python -m src.ingest --source gdelt-archive --start 2023-08-05 --every-minutes 15

edinet は既定で直近30日のみ(第5節: いきなり全期間を取らない)。全期間の
backfill は --start / --end を明示して行う。約9,600書類のダウンロードに
なるため `all` には含めない(明示指定のみ)。
jpx も `all` には含めない(毎月末更新の銘柄マスタで、--start / --end を
持たず常に取得時点の一覧を丸ごと読むため)。

gdelt と gdelt-archive は別物である(4-12-a節):
- `gdelt`         … DOC 2.0 API。3ヶ月しか遡れない。5秒に1リクエスト
- `gdelt-archive` … 生ファイル。2015-02-18まで遡れる。レート制限なし。
                    ただし転送量が大きい(156週分で、1時間おき約218GB /
                    15分おき=全件 約870GB。いずれも実測ベース)
"""

import argparse
import datetime as dt

from .edinet import DEFAULT_LOOKBACK_DAYS, ingest_edinet
from .fred import DEFAULT_START, ingest_fred
from .gdelt import ARCHIVE_WINDOW_DAYS, ingest_gdelt
from .gdelt_archive import DEFAULT_EVERY_MINUTES, DEFAULT_WORKERS, ingest_gdelt_archive
from .jgb import ingest_jgb
from .jpx import ingest_jpx


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m src.ingest",
        description="FRED / 財務省 / EDINET からデータを取得し raw スキーマへ追記する",
    )
    parser.add_argument(
        "--source",
        choices=["fred", "mof", "edinet", "jpx", "gdelt", "gdelt-archive", "all"],
        default="all",
        help="取得元(既定: all = fred+mof。edinet / jpx / gdelt / gdelt-archive は明示指定のみ)",
    )
    parser.add_argument(
        "--start", type=dt.date.fromisoformat, default=None,
        help="取得開始日 YYYY-MM-DD(既定: fred/mof は 2020-01-01、edinet は30日前)",
    )
    parser.add_argument(
        "--end", type=dt.date.fromisoformat, default=None,
        help="取得終了日 YYYY-MM-DD(既定: 今日)",
    )
    parser.add_argument(
        "--limit", type=int, default=None,
        help="edinet の処理書類数の上限(動作確認用)",
    )
    parser.add_argument(
        "--every-minutes", type=int, default=DEFAULT_EVERY_MINUTES,
        help=f"gdelt-archive: 何分おきに1本取るか。15の倍数のみ"
             f"(15で全件。既定: {DEFAULT_EVERY_MINUTES})",
    )
    parser.add_argument(
        "--workers", type=int, default=DEFAULT_WORKERS,
        help=f"gdelt-archive: 同時ダウンロード数(既定: {DEFAULT_WORKERS})",
    )
    args = parser.parse_args()
    end = args.end or dt.date.today()

    if args.source in ("fred", "all"):
        start = args.start or DEFAULT_START
        for series_id, n in ingest_fred(start, end).items():
            print(f"FRED {series_id}: {n} 行追加")
    if args.source in ("mof", "all"):
        start = args.start or DEFAULT_START
        for series_id, n in ingest_jgb(start, end).items():
            print(f"MOF {series_id}: {n} 行追加")
    if args.source == "edinet":
        start = args.start or end - dt.timedelta(days=DEFAULT_LOOKBACK_DAYS)
        stats = ingest_edinet(start, end, limit=args.limit)
        for key, n in stats.items():
            print(f"EDINET {key}: {n}")
    if args.source == "jpx":
        for key, n in ingest_jpx().items():
            print(f"JPX {key}: {n}")
    if args.source == "gdelt":
        # DOC 2.0 は3ヶ月しか遡れない(4-12節の訂正)。既定でその全幅を取る
        start = args.start or end - dt.timedelta(days=ARCHIVE_WINDOW_DAYS)
        stats = ingest_gdelt(start, end)
        for key, n in stats.items():
            print(f"GDELT {key}: {n}")
    if args.source == "gdelt-archive":
        # 生ファイルは2015-02-18まで遡れる(4-12-a節)。DOC 2.0 の3ヶ月制限は無い。
        # 既定を持たせず --start を必須にするのは、うっかり10年分
        # (約1万時間ぶん)を要求させないため
        if args.start is None:
            parser.error("--source gdelt-archive には --start が必須です"
                         "(生ファイルは2015-02-18まで遡れるため既定値を置かない)")
        stats = ingest_gdelt_archive(
            args.start, end,
            every_minutes=args.every_minutes, workers=args.workers,
        )
        for key, n in stats.items():
            print(f"GDELT archive {key}: {n}")


if __name__ == "__main__":
    main()
