"""
立花証券e支店API 日足株価の取得(handoff-summary.md 7-3節)

tachibana_login.py が保存したセッション(仮想URL)を読み、
CLMMfdsGetMarketPriceHistory(1要求1銘柄・約20年分)で日足を取得して
raw.price_daily へ追記する。ログインとは意図的に別スクリプト:
ログインは電話認証から1〜3分以内の時間制約があり、1,559銘柄の取得は
長時間かかるため、同居させると認証を無駄にする。

【二時点スキーマの対応付け(HANDOFF.md ④)】
- event_date  = sDate(立会日)
- observed_at = **event_date + 1日**。このAPIは公表日を持たないため
  こちらで付ける導出値であり、EDINETの提出日のような「源が持つ事実」では
  ない(fred.py の realtime_start とも性質が違う。jgb.py の導出と同類)。

  ⚠️ **2026-08-01訂正。ここに「取得を実行した日」を入れていたのは誤りだった**
  (7-3節 欠落③)。取得日を入れると25年分の日足すべてが同じ observed_at を
  持つことになり、読み取りが通す observed_at <= as_of により
  **過去のどの週からも株価が1行も見えなくなる**。実際に156週バックテストが
  丸ごと動かない状態になっていた(既存データは db/004 で訂正済み)。

  終値は当日15時に公開されるので厳密には event_date 当日から知りうるが、
  observed_at は DATE 粒度で「15時以降」を表現できない。翌日にしておけば
  当日中の値を覗くことが原理的に起きず、週次サイクルにも影響しない
  (金曜の終値 → observed_at は土曜 → 月曜の as_of から見える)。
  jgb.py が「翌営業日」を採っているのと同じ理由。

  **導出で observed_at を埋めるときは「いつ取得したか」ではなく
  「その事実がいつ公になったか」を入れること。**

【OHLCVは分割調整済みの xK 系(pDOPxK 等)を保存する】
無調整値(pDOP 等)をそのまま入れると株式分割のたびに偽の暴落がリターン
系列に入る。xK は「取得時点の累積分割係数」による調整なのでポイントイン
タイム不変ではないが、再取得すれば新しい observed_at の版として追記され、
as_of 照会が当時見えていた調整値を再現する。二時点スキーマがこの性質を
吸収する(7-3節)。

【turnover は常に NULL】
このAPIは売買代金を返さない(OHLCVと分割調整値のみ。7-3節)。close×volume
で埋めないこと: raw はプロジェクト非依存の一次データで、派生値を置く場所
ではない(4-12節のスキーマ分割)。

【中断・再開】投入済み銘柄を data/raw/tachibana/done_<observed_at>.txt に
追記していき、再実行時は読み飛ばす(observed_at 単位。日が変われば新しい
版として取り直す)。セッション切れ(エラーコード2)を検出したら、電話認証が
必要かもしれない再ログインを無人で試さず、案内を出して停止する。

使い方(リポジトリ直下で):
    python -m src.ingest.tachibana_prices --symbols 7203 6758
    python -m src.ingest.tachibana_prices --symbols-file data/symbols.txt --limit 5
    python -m src.ingest.tachibana_prices --from-master
"""

import argparse
import datetime as dt
import sys
import time
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from ..repository import get_stock_master, insert_price_daily
from .tachibana_session import JST, call_api, load_login_response, next_p_no

# 中断・再開用の投入済み銘柄リストの置き場(.gitignore の /data/raw/ で除外済み)
DONE_DIR = Path(__file__).resolve().parents[2] / "data" / "raw" / "tachibana"

# 公式に明記されたレート制限値は見つかっていないため控えめに空ける
_SLEEP_SECONDS = 1.0

# p_errno の意味(公式サンプル・FAQで確認したもののみ扱う)
_ERRNO_SESSION_INVALID = "2"  # 仮想URL無効(03:30閉塞・再ログイン・ログアウト)
_ERRNO_TIME_SKEW = "8"        # p_sd_date がサーバ時刻から30秒以上ずれ


class SessionExpired(RuntimeError):
    """セッション切れ。再ログインには電話認証が要るため無人で再試行しない。"""


def parse_sdate(s: str) -> dt.date:
    """sDate('YYYYMMDD')を date に変換する。"""
    return dt.date(int(s[0:4]), int(s[4:6]), int(s[6:8]))


def _decimal_or_none(value: str | None) -> Decimal | None:
    """空・欠損は None(価格が付かなかった日等)。"""
    if value in (None, "", "-"):
        return None
    return Decimal(value)


def _volume_or_none(value: str | None) -> int | None:
    """調整後出来高は分割係数次第で端数になりうるため四捨五入でBIGINTに丸める。"""
    d = _decimal_or_none(value)
    if d is None:
        return None
    return int(d.to_integral_value(rounding=ROUND_HALF_UP))


def parse_price_history(payload: dict, symbol: str,
                        observed_at: dt.date | None = None) -> list[dict]:
    """応答の aCLMMfdsMarketPriceHistory を raw.price_daily の行形式に変換する。

    - OHLCVは xK 系(分割調整済み)を採用し、無調整値(pDOP等)は使わない
    - turnover は常に None(いずれも理由は冒頭docstring)
    - 分割日のみ付く pSPUO/pSPUC/pSPUK は保存対象外
    """
    rows = []
    for item in payload.get("aCLMMfdsMarketPriceHistory") or []:
        event_date = parse_sdate(item["sDate"])   # 立会日
        rows.append({
            "symbol": symbol,
            "event_date": event_date,
            "open": _decimal_or_none(item.get("pDOPxK")),
            "high": _decimal_or_none(item.get("pDHPxK")),
            "low": _decimal_or_none(item.get("pDLPxK")),
            "close": _decimal_or_none(item.get("pDPPxK")),
            "volume": _volume_or_none(item.get("pDVxK")),
            "turnover": None,          # 源が持たない値。派生で埋めない
            # 立会日の翌日。取得実行日を入れてはいけない(冒頭の訂正を参照)。
            # observed_at 引数は後方互換のために残してあるが、渡されても
            # 立会日ごとの導出を優先する
            "observed_at": event_date + dt.timedelta(days=1),
        })
    return rows


def check_api_error(payload: dict) -> None:
    """致命的な p_errno を検出して停止させる(それ以外は呼び出し側で判断)。"""
    errno = str(payload.get("p_errno", ""))
    if errno == _ERRNO_SESSION_INVALID:
        raise SessionExpired(
            "仮想URLが無効です(サーバ閉塞03:30・再ログイン・ログアウトの"
            "いずれか)。再ログインには電話認証が必要なため自動では行いません。"
        )
    if errno == _ERRNO_TIME_SKEW:
        raise RuntimeError(
            "p_sd_date がサーバ時刻と30秒以上ずれています(エラーコード8)。"
            "PCの時刻同期(NTP)を確認して再実行してください。"
        )


def _done_path(observed_at: dt.date) -> Path:
    return DONE_DIR / f"done_{observed_at.isoformat()}.txt"


def load_done(observed_at: dt.date) -> set[str]:
    """この observed_at で投入済みの銘柄集合を返す(中断・再開用)。"""
    path = _done_path(observed_at)
    if not path.exists():
        return set()
    return {line.strip() for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()}


def mark_done(observed_at: dt.date, symbol: str) -> None:
    """投入完了した銘柄を追記する(1行1銘柄)。"""
    DONE_DIR.mkdir(parents=True, exist_ok=True)
    with _done_path(observed_at).open("a", encoding="utf-8") as f:
        f.write(symbol + "\n")


def ingest_tachibana_prices(symbols: list[str], *,
                            limit: int | None = None) -> dict[str, int]:
    """銘柄ごとに日足を取得して raw.price_daily へ追記する。集計を返す。"""
    price_url = load_login_response().get("sUrlPrice")  # 仮想URL。出力しない
    if not price_url:
        raise RuntimeError(
            "ログイン応答に sUrlPrice がありません。再ログインしてください。"
        )
    observed_at = dt.datetime.now(JST).date()
    done = load_done(observed_at)
    if limit is not None:
        symbols = symbols[:limit]

    stats = {"symbols": 0, "skipped": 0, "no_data": 0, "rows_inserted": 0}
    total = len(symbols)
    for i, symbol in enumerate(symbols, start=1):
        if symbol in done:
            stats["skipped"] += 1
            continue
        params = {
            "p_no": str(next_p_no()),
            "sCLMID": "CLMMfdsGetMarketPriceHistory",
            "sIssueCode": symbol,   # 1要求1銘柄(通常4桁、優先株等は5桁)
            "sSizyouC": "00",       # 東証(現在は東証のみ)
            "sJsonOfmt": "5",
        }
        payload = call_api(price_url, params)
        check_api_error(payload)  # セッション切れ・時刻ずれはここで停止
        stats["symbols"] += 1
        rows = parse_price_history(payload, symbol, observed_at)
        if not rows:
            # 銘柄コード誤り等。止めずに記録して先へ進む(再実行でも飛ばす)
            print(f"[{i}/{total}] {symbol}: 日足なし(銘柄コード確認)")
            stats["no_data"] += 1
            mark_done(observed_at, symbol)
            continue
        inserted = insert_price_daily(rows)
        stats["rows_inserted"] += inserted
        mark_done(observed_at, symbol)
        print(f"[{i}/{total}] {symbol}: {inserted} 行追加")
        time.sleep(_SLEEP_SECONDS)
    return stats


def _resolve_symbols(args: argparse.Namespace,
                     parser: argparse.ArgumentParser) -> list[str]:
    """対象銘柄を CLI引数 / ファイル / raw.stock_master のいずれかから決める。"""
    if args.symbols:
        return args.symbols
    if args.symbols_file:
        lines = Path(args.symbols_file).read_text(encoding="utf-8-sig").splitlines()
        return [s.strip() for s in lines
                if s.strip() and not s.strip().startswith("#")]
    if args.from_master:
        rows = get_stock_master(as_of=dt.date.today())
        if not rows:
            sys.exit("raw.stock_master が0行です。--symbols か --symbols-file で"
                     "銘柄コードを渡してください。")
        return [r["symbol"] for r in rows]
    parser.error("--symbols / --symbols-file / --from-master のいずれかを指定してください")


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m src.ingest.tachibana_prices",
        description="立花証券e支店APIから日足を取得し raw.price_daily へ追記する",
    )
    parser.add_argument("--symbols", nargs="+", default=None,
                        help="銘柄コードを直接指定(例: --symbols 7203 6758)")
    parser.add_argument("--symbols-file", default=None,
                        help="銘柄コード一覧ファイル(1行1銘柄、#でコメント)")
    parser.add_argument("--from-master", action="store_true",
                        help="raw.stock_master の全銘柄を対象にする")
    parser.add_argument("--limit", type=int, default=None,
                        help="銘柄数の上限(動作確認用)")
    args = parser.parse_args()

    symbols = _resolve_symbols(args, parser)
    try:
        stats = ingest_tachibana_prices(symbols, limit=args.limit)
    except SessionExpired as e:
        print(f"\n{e}", file=sys.stderr)
        print("docs/TACHIBANA_RUNBOOK.md の手順で再ログイン後、同じコマンドを"
              "再実行してください(投入済み銘柄はスキップされます)。",
              file=sys.stderr)
        sys.exit(2)
    for key, n in stats.items():
        print(f"tachibana {key}: {n}")


if __name__ == "__main__":
    main()
