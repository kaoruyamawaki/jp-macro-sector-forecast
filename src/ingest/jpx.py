"""
JPX 東証上場銘柄一覧の取得(handoff-summary.md 2節: 銘柄マスタ)

data_j.xls(毎月末更新)から市場・商品区分が「プライム（内国株式）」の行だけを
raw.stock_master へ投入する。あわせて data/symbols.txt(1行1銘柄コード)を
出力し、tachibana_prices.py の --symbols-file から読める形にする。
ファイルは BIFF 形式の本物の .xls なので xlrd で読む(openpyxl では読めない)。

【observed_at について】このファイルには公表日情報がないため、
observed_at = 取得を実行した日(こちらで付ける導出値。jgb.py と同類)。
先頭列の基準日(例: 20260630)は使わない: ファイルの公開は基準日より後
(実測では翌月初旬)なので、基準日を observed_at にすると公開前に
知っていたことになる。

【固定母集団の帰結(2節)】「現在のプライム全銘柄」を固定母集団とする設計上、
初回取得日より前の as_of では get_stock_master が0件を返す。したがって
銘柄マスタだけは as_of を現在時刻で引くこと(バックテストの過去週に
「当時の姿」を見せることは最初から放棄している。生存バイアス承知の設計判断)。
"""

import datetime as dt
import urllib.request
from pathlib import Path

import xlrd

from ..repository import insert_stock_master

DATA_J_URL = ("https://www.jpx.co.jp/markets/statistics-equities/misc/"
              "tvdivq0000001vg2-att/data_j.xls")

# キャッシュ置き場(.gitignore の /data/raw/ で除外済み)
CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "raw" / "jpx"

# tachibana_prices.py の --symbols-file が読む銘柄リストの既定パス
SYMBOLS_PATH = Path(__file__).resolve().parents[2] / "data" / "symbols.txt"

# 対象の市場・商品区分。括弧は全角(実ファイルの表記そのまま。半角では一致しない)
TARGET_MARKET = "プライム（内国株式）"

# data_j.xls の列位置(0始まり)。ヘッダ: 日付, コード, 銘柄名, 市場・商品区分,
# 33業種コード, 33業種区分, 17業種コード, 17業種区分, 規模コード, 規模区分
_COL_CODE = 1
_COL_NAME = 2
_COL_MARKET = 3
_COL_SECTOR17 = 7   # 33業種区分(idx=5)ではない。取り違え注意


def normalize_code(value: float | str) -> str:
    """銘柄コードのセル値を文字列に正規化する。

    xlrd は数値セルを float で返す(1301 → 1301.0)一方、130A のような
    英数字コードは文字列セルで返る。str() で済ませると "1301.0" になるため
    両方を明示的に扱う。
    """
    if isinstance(value, float):
        if value != int(value):
            raise ValueError(f"銘柄コードが整数ではありません: {value!r}")
        return str(int(value))
    return str(value).strip()


def parse_stock_master(rows: list[list], observed_at: dt.date) -> list[dict]:
    """シートの全行(1行目ヘッダ)を raw.stock_master の行形式に変換する。

    TARGET_MARKET の行だけを対象にする(2節の固定母集団)。対象行の
    17業種区分が "-"(ETF・REIT等の表記)になることはないはずなので、
    現れたら源の形式変化に気づけるよう例外で止める。
    """
    result = []
    for row in rows[1:]:
        if row[_COL_MARKET] != TARGET_MARKET:
            continue
        symbol = normalize_code(row[_COL_CODE])
        sector17 = str(row[_COL_SECTOR17]).strip()
        if sector17 in ("", "-"):
            raise ValueError(
                f"プライム銘柄 {symbol} の17業種区分が {sector17!r} です"
                "(源の形式変化の可能性。調査してください)"
            )
        result.append({
            "symbol": symbol,
            "name": str(row[_COL_NAME]).strip(),
            "sector_topix17": sector17,
            "market_segment": row[_COL_MARKET],
            "observed_at": observed_at,
        })
    return result


def fetch_data_j(observed_at: dt.date) -> Path:
    """data_j.xls を取得してキャッシュし、ファイルパスを返す。

    ファイル自体に版の識別子がないため、キャッシュは取得日単位。
    同日の再実行は再ダウンロードせず同じ内容を読む(冪等になる)。
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / f"data_j_{observed_at.isoformat()}.xls"
    if path.exists():
        return path
    req = urllib.request.Request(
        DATA_J_URL,
        headers={"User-Agent": "Mozilla/5.0 (compatible; ffp-ingest/1.0)"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        path.write_bytes(resp.read())
    return path


def write_symbols_file(symbols: list[str], observed_at: dt.date,
                       path: Path = SYMBOLS_PATH) -> int:
    """銘柄コード一覧を書き出す(1行1銘柄・#コメント。--symbols-file の形式)。"""
    lines = [
        "# 東証プライム(内国株式)の銘柄コード一覧。python -m src.ingest --source jpx が生成",
        f"# 取得日: {observed_at.isoformat()}、{len(symbols)}銘柄",
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines + sorted(symbols)) + "\n", encoding="utf-8")
    return len(symbols)


def ingest_jpx() -> dict[str, int]:
    """銘柄マスタを取得して raw.stock_master へ追記し、symbols.txt を出力する。"""
    observed_at = dt.date.today()
    sheet = xlrd.open_workbook(fetch_data_j(observed_at)).sheet_by_index(0)
    rows = parse_stock_master(
        [sheet.row_values(i) for i in range(sheet.nrows)], observed_at)
    inserted = insert_stock_master(rows)
    written = write_symbols_file([r["symbol"] for r in rows], observed_at)
    return {"parsed": len(rows), "rows_inserted": inserted,
            "symbols_written": written}
