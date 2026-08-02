"""
財務省(MOF)国債金利の取得(handoff-summary.md 4-1節、7節)

jgbcm_all.csv(Shift-JIS、和暦、1974年〜)から 2年・10年・30年の3本を
raw.macro_series へ投入する。series_id は JGB2Y / JGB10Y / JGB30Y
(FRED の系列IDと衝突しない命名)。

【observed_at について】MOF の CSV には公表日情報がない。JGB 金利は当日
引け後に公表されるため、observed_at = event_date の翌営業日として「導出」
する。FRED の realtime_start が「源が持つ事実」なのに対し、こちらは
こちらで決めた保守的な近似値である点が本質的に違う。翌営業日判定は
土日スキップのみ(祝日は1日保守的に遅れるだけで、ルックアヘッド方向には
転ばないため v1 では祝日カレンダーを持たない)。
"""

import datetime as dt
import urllib.request
from decimal import Decimal

from ..repository import insert_macro_series

MOF_CSV_URL = "https://www.mof.go.jp/jgbs/reference/interest_rate/data/jgbcm_all.csv"

# 取り込む年限(v1のスコープは3本のみ)。キーはCSVヘッダの列名
TENOR_SERIES: dict[str, str] = {
    "2年": "JGB2Y",    # 日本2年国債
    "10年": "JGB10Y",  # 日本10年国債
    "30年": "JGB30Y",  # 日本30年国債
}

DEFAULT_START = dt.date(2020, 1, 1)  # fred.py と同じ既定開始日

# 和暦の元号 → 西暦オフセット(元年 = オフセット + 1)
_ERA_OFFSETS = {"S": 1925, "H": 1988, "R": 2018}


def parse_wareki(text: str) -> dt.date:
    """和暦表記(例: R8.6.30)を date に変換する。S/H/R の三元号に対応。"""
    era, rest = text[0], text[1:]
    if era not in _ERA_OFFSETS:
        raise ValueError(f"未対応の元号です: {text}")
    year, month, day = (int(p) for p in rest.split("."))
    return dt.date(_ERA_OFFSETS[era] + year, month, day)


def next_business_day(d: dt.date) -> dt.date:
    """翌営業日(土日のみスキップ。冒頭コメント参照)。"""
    nxt = d + dt.timedelta(days=1)
    while nxt.weekday() >= 5:  # 5=土, 6=日
        nxt += dt.timedelta(days=1)
    return nxt


def parse_jgb_csv(text: str, start: dt.date, end: dt.date) -> list[dict]:
    """CSV本文(デコード済み文字列)を raw.macro_series の行形式に変換する。

    1行目はタイトル、2行目がヘッダ、3行目以降がデータ。
    値が "-" の年限(その日に取引・公表がない)はスキップする。
    """
    lines = text.splitlines()
    header = lines[1].split(",")
    # ヘッダから対象年限の列位置を引く(列順のハードコードを避ける)
    tenor_cols = {name: header.index(name) for name in TENOR_SERIES}

    rows = []
    for line in lines[2:]:
        if not line.strip():
            continue
        cells = line.split(",")
        event_date = parse_wareki(cells[0])
        if not (start <= event_date <= end):
            continue
        observed_at = next_business_day(event_date)
        for tenor, col in tenor_cols.items():
            value = cells[col].strip()
            if value == "-" or value == "":
                continue
            rows.append({
                "series_id": TENOR_SERIES[tenor],
                "event_date": event_date,
                "value": Decimal(value),
                "observed_at": observed_at,
            })
    return rows


def fetch_jgb_csv() -> str:
    """MOFからCSVを取得してデコードする。User-Agent必須(無いと弾かれることがある)。"""
    req = urllib.request.Request(
        MOF_CSV_URL,
        headers={"User-Agent": "Mozilla/5.0 (compatible; ffp-ingest/1.0)"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        # 公称 Shift-JIS。cp932 はその上位互換(Windows拡張文字も通る)
        return resp.read().decode("cp932")


def ingest_jgb(start: dt.date, end: dt.date | None = None) -> dict[str, int]:
    """JGB 3系列を取得して raw.macro_series へ追記する。系列ごとの投入行数を返す。"""
    end = end or dt.date.today()
    rows = parse_jgb_csv(fetch_jgb_csv(), start, end)
    inserted = {}
    for series_id in TENOR_SERIES.values():
        series_rows = [r for r in rows if r["series_id"] == series_id]
        inserted[series_id] = insert_macro_series(series_rows)
    return inserted
