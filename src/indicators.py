"""
決定論的なテクニカル指標(handoff-summary.md 4-12節「決定論的指標の定義」)

Tier2の technical 視点(4-11節の判定者#2, #5)が見る数値を固定する。
**すべて非LLMで計算し、SLMは書き換えられない**(設計原則1: データと解釈の分離)。

| 指標 | 定義(4-12節) |
|---|---|
| モメンタム | 1週 / 4週 / 13週 / 26週の各リターン |
| 相対力 | セクター指数リターン − 全17セクター平均リターン |
| ボラティリティ | 直近13週の週次リターンの標準偏差 |
| 出来高比 | 直近4週平均出来高 / 直近52週平均出来高 |
| 移動平均乖離 | 終値 / 13週移動平均 − 1 |

**信用倍率は v1 では出さない。** 4-12節が6つ目の指標として挙げているが、
信用残のデータ源(立花証券API「信用残情報」または TSE週次統計)をまだ
取得していない。無いものを0や欠測で埋めると、technical視点の入力に
「常に無情報な列」が1本混ざる。データ源を入れた時点で追加する。

【入力は保存済みのセクター指数系列】
過去週の指数は `app_macro_forecast.sector_index` から読む。その場で
再計算しない。理由: 保存済みの各行は **as_of=その週** で計算されており
(`backfill_sector_index` 参照)、週Wの行は週W時点の株数・価格だけを見ている。
今日の知識で過去週を計算し直すと、静かにルックアヘッドが入る。

【出来高だけは price_daily から直接計算する】
セクター指数テーブルは出来高を持たないため。**株数ではなく売買代金
(終値 × 出来高)で集計する**: 値がさ株と低位株の出来高を株数のまま
足すと、低位株の枚数がセクターの出来高を支配してしまい、
「注目度の変化」という指標の意図から外れる。4-12節は集計単位を
指定していないため、ここで確定させた。
なお `raw.price_daily.turnover` は NULL のままにするという4-12節の
方針とは矛盾しない。あちらは「一次データに派生値を置かない」話で、
こちらは派生層(app_macro_forecast)での算出だから。

【Decimal ではなく float で計算する】
リターン・標準偏差・zスコアは会計値ではなく統計量で、最終的な用途は
17セクターの相対順位付け(4-8節)。Decimal の厳密性は不要な一方、
標準偏差や平方根の計算が煩雑になる。DBから読んだ Decimal は
入口で float に変換する。
"""

import datetime as dt
import statistics

from .repository import get_prices, get_sector_index, get_stock_master

# 4-12節が定めるモメンタムの4つの窓(週)
MOMENTUM_WEEKS = (1, 4, 13, 26)

# 相対力の窓。4-12節は「セクター指数リターン」とだけ書いていて窓を
# 定めていないため、モメンタムの中間である4週を採る(下記の注記も参照)
RELATIVE_STRENGTH_WEEKS = 4

VOLATILITY_WEEKS = 13
MA_WEEKS = 13
VOLUME_SHORT_WEEKS = 4
VOLUME_LONG_WEEKS = 52

# 指数系列として遡る必要のある週数(モメンタム26週 + ボラティリティに要る1週分)
_INDEX_LOOKBACK_WEEKS = max(max(MOMENTUM_WEEKS), VOLATILITY_WEEKS + 1, MA_WEEKS)

# zスコアを出す対象の指標名(信用倍率は上記のとおり v1 では出さない)
Z_SCORED_KEYS = (
    *(f"momentum_{w}w" for w in MOMENTUM_WEEKS),
    "relative_strength",
    "volatility_13w",
    "volume_ratio",
    "ma_deviation_13w",
)


def _weeks_back(week_start: dt.date, n: int) -> list[dt.date]:
    """week_start を含めて n+1 個ぶん、古い順に週頭を返す。"""
    return [week_start - dt.timedelta(weeks=i) for i in range(n, -1, -1)]


def load_index_series(
    week_start: dt.date, *, as_of: dt.date | dt.datetime, weeks: int
) -> dict[str, dict[dt.date, float]]:
    """sector -> {week_start: index_value} を保存済みテーブルから読む。

    欠けている週はキーごと落とす(0で埋めない)。0を入れるとリターンが
    ±100%として計算され、実在しない急変動を作ってしまう。
    """
    series: dict[str, dict[dt.date, float]] = {}
    for week in _weeks_back(week_start, weeks):
        for row in get_sector_index(week, as_of=as_of):
            if row["index_value"] is None or row["index_value"] == 0:
                continue
            series.setdefault(row["sector"], {})[week] = float(row["index_value"])
    return series


def load_weekly_turnover(
    week_start: dt.date,
    *,
    as_of: dt.date | dt.datetime,
    weeks: int,
    universe_as_of: dt.date | dt.datetime | None = None,
) -> dict[str, dict[dt.date, float]]:
    """sector -> {week_start: 売買代金} を price_daily から直接集計する。

    週Wの売買代金は [W-7日, W-1日] の各取引日の Σ(終値 × 出来高)。
    指数と同じく「週の初めに、それまでのデータだけを見る」窓に揃える。

    銘柄マスタだけは `universe_as_of`(既定=今日)で引く。過去週の as_of で
    引くと0件になるため(2節の固定母集団。src/sector_index.py 冒頭と
    src/ingest/jpx.py に理由がある)。価格側の as_of は緩めない。
    """
    master = {
        r["symbol"]: r["sector_topix17"]
        for r in get_stock_master(as_of=universe_as_of or dt.date.today())
    }
    weeks_list = _weeks_back(week_start, weeks)
    span_start = weeks_list[0] - dt.timedelta(days=7)
    span_end = week_start - dt.timedelta(days=1)

    rows = get_prices(list(master), span_start, span_end, as_of=as_of)

    turnover: dict[str, dict[dt.date, float]] = {}
    for row in rows:
        if row["close"] is None or row["volume"] is None:
            continue
        sector = master.get(row["symbol"])
        if sector is None:
            continue
        # その取引日を含む「週W」= 直後の月曜。[W-7, W-1] の窓に対応する
        # (月曜自身は翌週の窓ではなく、その週=次の月曜の窓に入る)
        event = row["event_date"]
        days_ahead = (7 - event.weekday()) % 7
        bucket = event + dt.timedelta(days=days_ahead or 7)
        value = float(row["close"]) * float(row["volume"])
        turnover.setdefault(sector, {})
        turnover[sector][bucket] = turnover[sector].get(bucket, 0.0) + value
    return turnover


def _pct_change(series: dict[dt.date, float], now: dt.date, weeks: int) -> float | None:
    past = now - dt.timedelta(weeks=weeks)
    if now not in series or past not in series or series[past] == 0:
        return None
    return series[now] / series[past] - 1.0


def _weekly_returns(series: dict[dt.date, float], now: dt.date, weeks: int) -> list[float]:
    """直近 weeks 本の週次リターン。欠けた週があればその分だけ本数が減る。"""
    returns = []
    for i in range(weeks):
        r = _pct_change(series, now - dt.timedelta(weeks=i), 1)
        if r is not None:
            returns.append(r)
    return returns


def _zscore(values: dict[str, float | None]) -> dict[str, float | None]:
    """17セクター横断のzスコア(4-12節末尾「すべてzスコアに正規化」)。

    値が2つ未満、または全セクターが同値(標準偏差0)の場合は全て0を返す。
    None(算出不能)はそのまま None で残し、平均・標準偏差の計算からも外す。
    """
    present = {k: v for k, v in values.items() if v is not None}
    if len(present) < 2:
        return {k: (0.0 if v is not None else None) for k, v in values.items()}
    mean = statistics.fmean(present.values())
    sd = statistics.pstdev(present.values())
    if sd == 0:
        return {k: (0.0 if v is not None else None) for k, v in values.items()}
    return {k: ((v - mean) / sd if v is not None else None) for k, v in values.items()}


def compute_indicators(
    week_start: dt.date,
    *,
    as_of: dt.date | dt.datetime,
    universe_as_of: dt.date | dt.datetime | None = None,
) -> list[dict]:
    """week_start 時点の各セクターのテクニカル指標を返す。

    戻り値は sector ごとに1件。生の値と、17セクター横断のzスコア(`*_z`)の
    両方を持つ。Tier2に渡すのはzスコア側だが(スケールフリーで
    セクター間比較がそのまま可能)、生の値も残して人間が検算できるようにする。

    算出できない指標は None。履歴が足りない週(バックフィルの先頭付近)や
    指数が欠けた週で起こる。0で埋めない — 0は「変化なし」という
    別の意味を持ってしまうため。
    """
    series = load_index_series(week_start, as_of=as_of, weeks=_INDEX_LOOKBACK_WEEKS)
    turnover = load_weekly_turnover(
        week_start, as_of=as_of, weeks=VOLUME_LONG_WEEKS,
        universe_as_of=universe_as_of,
    )
    sectors = sorted(set(series) | set(turnover))

    raw: dict[str, dict[str, float | None]] = {}
    for sector in sectors:
        s = series.get(sector, {})
        t = turnover.get(sector, {})

        values: dict[str, float | None] = {}
        for w in MOMENTUM_WEEKS:
            values[f"momentum_{w}w"] = _pct_change(s, week_start, w)

        rets = _weekly_returns(s, week_start, VOLATILITY_WEEKS)
        values["volatility_13w"] = statistics.pstdev(rets) if len(rets) >= 2 else None

        recent = [s[w] for w in _weeks_back(week_start, MA_WEEKS - 1) if w in s]
        if week_start in s and len(recent) == MA_WEEKS and statistics.fmean(recent) != 0:
            values["ma_deviation_13w"] = s[week_start] / statistics.fmean(recent) - 1.0
        else:
            values["ma_deviation_13w"] = None

        short = [t[w] for w in _weeks_back(week_start, VOLUME_SHORT_WEEKS - 1) if w in t]
        long_ = [t[w] for w in _weeks_back(week_start, VOLUME_LONG_WEEKS - 1) if w in t]
        if len(short) == VOLUME_SHORT_WEEKS and long_ and statistics.fmean(long_) != 0:
            values["volume_ratio"] = statistics.fmean(short) / statistics.fmean(long_)
        else:
            values["volume_ratio"] = None

        raw[sector] = values

    # 相対力 = 自セクターのリターン − 全17セクターの平均リターン(4-12節)。
    #
    # ⚠️ 設計上の注記: この定義はzスコアの分子(平均を引く操作)と同一である。
    # したがって relative_strength_z は momentum_4w_z と定数倍を除いて一致し、
    # 情報としては重複する。4-12節が両方を列挙しているため両方を出すが、
    # 特徴量として独立ではないことを承知の上で扱うこと。
    momentum_key = f"momentum_{RELATIVE_STRENGTH_WEEKS}w"
    base = {sec: raw[sec][momentum_key] for sec in sectors}
    present = [v for v in base.values() if v is not None]
    market_mean = statistics.fmean(present) if present else None
    for sector in sectors:
        v = base[sector]
        raw[sector]["relative_strength"] = (
            v - market_mean if v is not None and market_mean is not None else None
        )

    zscores = {
        key: _zscore({sec: raw[sec][key] for sec in sectors})
        for key in Z_SCORED_KEYS
    }

    return [
        {
            "week_start": week_start,
            "sector": sector,
            **raw[sector],
            **{f"{key}_z": zscores[key][sector] for key in Z_SCORED_KEYS},
        }
        for sector in sectors
    ]
