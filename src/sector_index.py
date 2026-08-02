"""
セクター指数の算出(handoff-summary.md 4-12節「セクター指数の作り方」)

週次の各セクターについて、構成銘柄の**浮動株時価総額**(発行済株式数 - 自己株式数、
× 終値)を合計したものをセクター指数の値とする。TOPIXそのものと同じ浮動株時価総額
加重であり、代用ではなく本来の定義(2026-07-31確定、4-12節末尾)。

weight_i(t) = market_cap_i(t) / Σ_{j∈sector} market_cap_j(t)
は4-14節のニュース重み付け・信用倍率集計と**同じ定義を共用する**(別々に計算しない)。
`sector_weights()` がその実体で、このモジュール内で完結させず他モジュールから
再利用できるよう独立した関数にしてある。

【ポイントインタイム】
- 終値: raw.price_daily の直近の event_date < week_start の行(as_of でフィルタ済み)。
  week_start**当日**の終値ではなく前週までの最終値を使う。週次サイクルは
  「その週の初めに、それまでのデータだけで判断する」設計だから(4-8節)
- 発行済株式数・自己株式数: raw.edinet_financial の issued_shares / treasury_shares。
  同一銘柄で複数の提出(四半期・半期・訂正)が観測されうるため、**fiscal_period では
  なく observed_at が最も新しい行**を採用する。これが「as_of時点で我々が最後に
  知った株数」であり、fiscal_period が古くても提出(observed_at)が新しければ
  そちらが正しい

【銘柄マスタだけは as_of を現在時刻で引く — 唯一の例外】
`raw.stock_master` の observed_at は取得を実行した日(2026-07-31の1種類のみ)で、
過去週の as_of で引くと**必ず0件**になる。これは不具合ではなく2節の
「現在のプライム全銘柄を固定母集団とする」設計の帰結であり、
`src/ingest/jpx.py` の冒頭にも明記されている。

したがって構成銘柄の取得だけ `universe_as_of`(既定=今日)を使う。
**これは意図的なルックアヘッドであり、2節が「サバイバーシップバイアス」
として明示的に受け入れたもの**(上場廃止・買収された銘柄が母集団に入らない)。
価格・株数の as_of は従来どおり週の時点を使うので、ここが緩むのは
「どの銘柄を見るか」だけで、「その銘柄について何を知っていたか」ではない。
暗黙にやると事故なので、引数として名前を付けて分離してある。

【浮動株近似の欠損】
自己株式数が取得できない銘柄は発行済株式数をそのまま使う(float_approx=True で
マーキングする)。値そのものを捨てずに近似で埋める判断は、EDINETの抽出率が
issued_shares 99.5%・net_sales 97.7%という実測(7-1節)を踏まえ、完全性より
悉皆性を優先したもの。
"""

import argparse
import datetime as dt
from decimal import Decimal

from .repository import (
    get_financials,
    get_prices,
    get_stock_master,
    insert_sector_index,
)

# 週末・祝日の連続を挟んでも直近の取引日を拾えるだけの余裕(2週間)
_PRICE_LOOKBACK_DAYS = 14

_ISSUED_SHARES_METRIC = "issued_shares"
_TREASURY_SHARES_METRIC = "treasury_shares"


def _latest_close_before(
    week_start: dt.date, symbols: list[str], *, as_of: dt.date | dt.datetime
) -> dict[str, Decimal]:
    """symbol ごとに、week_start より前で最も新しい終値を返す。"""
    start = week_start - dt.timedelta(days=_PRICE_LOOKBACK_DAYS)
    end = week_start - dt.timedelta(days=1)
    rows = get_prices(symbols, start, end, as_of=as_of)

    latest: dict[str, tuple[dt.date, Decimal]] = {}
    for row in rows:
        if row["close"] is None:
            continue
        prev = latest.get(row["symbol"])
        if prev is None or row["event_date"] > prev[0]:
            latest[row["symbol"]] = (row["event_date"], row["close"])
    return {sym: close for sym, (_, close) in latest.items()}


def _latest_shares(
    symbols: list[str], *, as_of: dt.date | dt.datetime
) -> dict[str, tuple[Decimal, Decimal | None]]:
    """symbol ごとに (発行済株式数, 自己株式数|None) を、最も新しい提出のもので返す。

    自己株式数が一度も報告されていない銘柄は None を返す(呼び出し側で
    発行済株式数のみへのフォールバックを判断する)。
    """
    rows = get_financials(symbols, as_of=as_of)

    issued: dict[str, tuple[dt.date | dt.datetime, Decimal]] = {}
    treasury: dict[str, tuple[dt.date | dt.datetime, Decimal]] = {}
    for row in rows:
        if row["value"] is None:
            continue
        if row["metric_key"] == _ISSUED_SHARES_METRIC:
            target = issued
        elif row["metric_key"] == _TREASURY_SHARES_METRIC:
            target = treasury
        else:
            continue
        prev = target.get(row["symbol"])
        if prev is None or row["observed_at"] > prev[0]:
            target[row["symbol"]] = (row["observed_at"], row["value"])

    result: dict[str, tuple[Decimal, Decimal | None]] = {}
    for sym, (_, issued_value) in issued.items():
        treasury_value = treasury[sym][1] if sym in treasury else None
        result[sym] = (issued_value, treasury_value)
    return result


def compute_market_caps(
    week_start: dt.date,
    *,
    as_of: dt.date | dt.datetime,
    universe_as_of: dt.date | dt.datetime | None = None,
) -> dict[str, dict]:
    """symbol -> {"sector", "close", "float_shares", "market_cap", "float_approx"}。

    価格または発行済株式数のどちらかが as_of 時点で欠けている銘柄は結果に
    含めない。呼び出し側は `raw.stock_master` の構成銘柄数との差分で欠損数を
    数える(compute_sector_index 参照)。

    `universe_as_of` は構成銘柄の取得にのみ使う(既定=今日)。冒頭の
    「銘柄マスタだけは as_of を現在時刻で引く」を参照。価格・株数は
    `as_of` のままで、こちらは緩めない。
    """
    master = {
        r["symbol"]: r["sector_topix17"]
        for r in get_stock_master(as_of=universe_as_of or dt.date.today())
    }
    symbols = list(master)

    closes = _latest_close_before(week_start, symbols, as_of=as_of)
    shares = _latest_shares(symbols, as_of=as_of)

    result: dict[str, dict] = {}
    for sym in symbols:
        close = closes.get(sym)
        share_pair = shares.get(sym)
        if close is None or share_pair is None:
            continue
        issued, treasury = share_pair

        # 自己株式数が発行済株式数以上(データ不整合)の場合も発行済株式数に
        # フォールバックする。負の浮動株数を作らないための安全弁
        if treasury is not None and treasury < issued:
            float_shares = issued - treasury
            float_approx = False
        else:
            float_shares = issued
            float_approx = True

        result[sym] = {
            "sector": master[sym],
            "close": close,
            "float_shares": float_shares,
            "market_cap": float_shares * close,
            "float_approx": float_approx,
        }
    return result


def sector_weights(market_caps: dict[str, dict]) -> dict[str, dict[str, Decimal]]:
    """セクター内の weight_i(t) = market_cap_i / Σ_sector market_cap を返す。

    戻り値は sector -> {symbol: weight} で、各セクター内の重みの合計は1になる
    (時価総額0の銘柄しかないセクターは結果から除く)。4-14節のニュース重み付け・
    信用倍率集計はこの関数をそのまま再利用すること(別々に計算しない)。
    """
    totals: dict[str, Decimal] = {}
    for info in market_caps.values():
        totals[info["sector"]] = totals.get(info["sector"], Decimal(0)) + info["market_cap"]

    weights: dict[str, dict[str, Decimal]] = {}
    for sym, info in market_caps.items():
        sector = info["sector"]
        total = totals[sector]
        if total == 0:
            continue
        weights.setdefault(sector, {})[sym] = info["market_cap"] / total
    return weights


def compute_sector_index(
    week_start: dt.date,
    *,
    as_of: dt.date | dt.datetime,
    universe_as_of: dt.date | dt.datetime | None = None,
) -> list[dict]:
    """17セクターそれぞれの指数値を返す。`insert_sector_index` にそのまま渡せる形。

    構成銘柄はいるが時価総額を計算できなかった(価格または株数が欠損)場合、
    そのセクターは num_missing > 0 になる。0行ではなく index_value=0 の行として
    残す(セクター自体が消えると「データが無い」と「セクターが存在しない」の
    区別がつかなくなるため)。
    """
    universe = universe_as_of or dt.date.today()
    master_rows = get_stock_master(as_of=universe)
    constituent_counts: dict[str, int] = {}
    for row in master_rows:
        sector = row["sector_topix17"]
        constituent_counts[sector] = constituent_counts.get(sector, 0) + 1

    market_caps = compute_market_caps(
        week_start, as_of=as_of, universe_as_of=universe
    )
    totals: dict[str, Decimal] = {}
    computed_counts: dict[str, int] = {}
    for info in market_caps.values():
        sector = info["sector"]
        totals[sector] = totals.get(sector, Decimal(0)) + info["market_cap"]
        computed_counts[sector] = computed_counts.get(sector, 0) + 1

    observed_at = as_of if isinstance(as_of, dt.date) and not isinstance(as_of, dt.datetime) \
        else as_of.date()

    return [
        {
            "week_start": week_start,
            "sector": sector,
            "index_value": totals.get(sector, Decimal(0)),
            "num_constituents": computed_counts.get(sector, 0),
            "num_missing": constituent_counts[sector] - computed_counts.get(sector, 0),
            "observed_at": observed_at,
        }
        for sector in sorted(constituent_counts)
    ]


# ------------------------------------------------------------------
# バックフィル(4-8節の週次サイクル分の指数系列を作る)
# ------------------------------------------------------------------

def week_starts_between(start: dt.date, end: dt.date) -> list[dt.date]:
    """start 以降 end 以前の月曜日を昇順で返す(4-8節の週次固定サイクルの週頭)。

    start 自身が月曜ならそれを含む。週の起点を月曜に固定するのは、
    「週の初めに、それまでのデータだけで判断する」という4-8節の設計に
    合わせるため(週末を挟んだ直近の取引日が前週金曜になる)。
    """
    first = start + dt.timedelta(days=(7 - start.weekday()) % 7)
    weeks = []
    cursor = first
    while cursor <= end:
        weeks.append(cursor)
        cursor += dt.timedelta(days=7)
    return weeks


def backfill_sector_index(start: dt.date, end: dt.date) -> dict[str, int]:
    """start〜end の各週について指数を計算し、追記する。

    **各週を as_of=その週の月曜 で計算する**のが要点。今日まとめて実行しても、
    週Wの行は「週Wの時点で観測済みだったデータだけ」から作られる
    (compute_* が observed_at <= as_of を通すため)。したがって
    observed_at = week_start となり、後からバックテストが
    get_sector_index(W, as_of=W) で読んでもルックアヘッドにならない。

    再実行は冪等(insert_sector_index が DO NOTHING)。
    """
    stats = {"weeks": 0, "rows_inserted": 0, "empty_weeks": 0}
    for week_start in week_starts_between(start, end):
        rows = compute_sector_index(week_start, as_of=week_start)
        stats["weeks"] += 1
        if not rows or all(r["index_value"] == 0 for r in rows):
            # 銘柄マスタがその時点で未取得、または価格が1件も無い週。
            # 止めずに数えて先へ進む(データ層の穴を可視化するため)
            stats["empty_weeks"] += 1
            continue
        stats["rows_inserted"] += insert_sector_index(rows)
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m src.sector_index",
        description="セクター指数を週次で計算し app_macro_forecast.sector_index へ追記する",
    )
    parser.add_argument("--start", type=dt.date.fromisoformat, required=True,
                        help="開始日 YYYY-MM-DD(この日以降の最初の月曜から)")
    parser.add_argument("--end", type=dt.date.fromisoformat, default=None,
                        help="終了日 YYYY-MM-DD(既定: 今日)")
    args = parser.parse_args()

    stats = backfill_sector_index(args.start, args.end or dt.date.today())
    for key, n in stats.items():
        print(f"sector_index {key}: {n}")


if __name__ == "__main__":
    main()
