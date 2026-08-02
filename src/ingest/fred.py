"""
FRED マクロ時系列の取得(handoff-summary.md 4-1節: 因果グラフの根ノード)

【最重要】observed_at の決め方(HANDOFF.md ④の二時点スキーマ)

FRED は realtime パラメータを指定しないと、全観測に realtime_start=今日を
付けて返す。それをそのまま observed_at にすると全履歴が「今日初めて
知りえた」ことになり、WHERE observed_at <= as_of の照会が全バックテスト週で
0件になる。逆に event_date を observed_at に流用するとルックアヘッドになる。

そこで観測窓を2年ごとのチャンクに区切り、各チャンクで
  realtime_start = チャンク開始日(公表は観測より必ず後なので、
                   realtime_start への切り詰めが起きず、本当の初公表日が返る)
  realtime_end   = min(チャンク終了 + 90日, 今日)
を指定し、各 observation の realtime_start を observed_at とする。
realtime 窓は約2.25年(≈590営業日)となり、FRED の 2000 ヴィンテージ上限に
収まる。上限は外部由来で 400 として返るため、400 時は観測窓を半分にして
再試行するフォールバックを持つ。

【実測の注意】NIKKEI225 / VIXCLS / T10Y2Y / T10YIE は FRED が当日中に
公開するため observed_at = event_date の行が正常に発生する(公表が観測より
「後」でなく「同日」)。さらに VIXCLS は米市場休場日の値を前日の
realtime_start で返すことがある(2026-06-19, 2026-07-03 で実測)。いずれも
源(FRED)が持つ事実をそのまま記録している。

【制約】realtime_end をチャンク終了+90日で打ち切るため、観測から90日より
後に入った改訂は取得できない。v1 の11系列はいずれも改訂されない市場
クオートなので許容する。ただし GDP・CPI のような改訂される系列を将来
追加する場合、この方式では改訂版の observed_at を拾えず破綻するので、
その時点で取得方式を再設計すること。
"""

import datetime as dt
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv

from ..repository import insert_macro_series

# リポジトリ直下の .env を明示パスで読む(src/repository/db.py と同じ流儀)
_ENV_PATH = Path(__file__).resolve().parents[2] / ".env"
load_dotenv(_ENV_PATH)

_ENDPOINT = "https://api.stlouisfed.org/fred/series/observations"

# 取得する11系列(4-1節)。キーが FRED の series_id、値は用途
FRED_SERIES: dict[str, str] = {
    "DCOILWTICO": "原油WTI",
    "DCOILBRENTEU": "原油Brent",
    "DEXJPUS": "為替 円/ドル",
    "DTWEXBGS": "ドル指数(広義)",
    "DGS10": "米10年国債",
    "DGS2": "米2年国債",
    "DFF": "FF金利(実効)",
    "T10Y2Y": "米10年-2年スプレッド",
    "T10YIE": "米10年期待インフレ",
    "VIXCLS": "VIX",
    "NIKKEI225": "日経225",
}

# 既定の取得開始日。バックテスト156週(≈2023-08〜)に対する指標ウォームアップ込み
DEFAULT_START = dt.date(2020, 1, 1)

_CHUNK_DAYS = 730           # 観測窓チャンク幅(2年)
_REVISION_GRACE_DAYS = 90   # realtime_end に与える公表遅延の余裕
_SLEEP_SECONDS = 0.5        # レート制限120req/分に対する保守的な間隔


class FredBadRequest(RuntimeError):
    """FRED の HTTP 400(ヴィンテージ上限超過など)。窓の半減再試行の契機。"""


def _api_key() -> str:
    """FRED_API_KEY を返す。値はログ・例外に一切出さない(db.py と同じ流儀)。"""
    key = os.environ.get("FRED_API_KEY")
    if not key:
        raise RuntimeError(
            ".envにFRED_API_KEYが設定されていません。"
            "チャットには貼らず、.envファイルに直接追記してください。"
        )
    return key


def build_chunks(
    start: dt.date,
    end: dt.date,
    *,
    today: dt.date | None = None,
) -> list[tuple[dt.date, dt.date, dt.date, dt.date]]:
    """観測窓を2年ごとに区切り、(obs_start, obs_end, rt_start, rt_end) の列を返す。

    rt_start = obs_start とするのは、realtime_start より前に公表された値が
    realtime_start に切り詰められて返る(=嘘の observed_at になる)ため。
    公表は観測より必ず後なので、obs_start まで下げておけば切り詰めは起きない。
    """
    today = today or dt.date.today()
    end = min(end, today)  # 未来の観測は存在しない
    chunks = []
    obs_start = start
    while obs_start <= end:
        obs_end = min(obs_start + dt.timedelta(days=_CHUNK_DAYS - 1), end)
        rt_end = min(obs_end + dt.timedelta(days=_REVISION_GRACE_DAYS), today)
        chunks.append((obs_start, obs_end, obs_start, rt_end))
        obs_start = obs_end + dt.timedelta(days=1)
    return chunks


def parse_observations(series_id: str, observations: list[dict]) -> list[dict]:
    """FRED の observations 配列を raw.macro_series の行形式に変換する。

    - event_date  = date(その値がどの日の観測か)
    - observed_at = realtime_start(その値を最初に知りえた日=初公表日)
    - value が "."(祝日等で観測なし)の行は投入しない
    """
    rows = []
    for obs in observations:
        if obs["value"] == ".":
            continue
        rows.append({
            "series_id": series_id,
            "event_date": dt.date.fromisoformat(obs["date"]),
            "value": Decimal(obs["value"]),
            "observed_at": dt.date.fromisoformat(obs["realtime_start"]),
        })
    return rows


def _request(params: dict) -> dict:
    """FRED API を1回呼ぶ。例外メッセージに URL(=APIキー)を含めない。"""
    url = _ENDPOINT + "?" + urllib.parse.urlencode({**params, "api_key": _api_key()})
    try:
        with urllib.request.urlopen(url, timeout=60) as resp:
            payload = json.load(resp)
    except urllib.error.HTTPError as e:
        series = params.get("series_id", "?")
        if e.code == 400:
            raise FredBadRequest(f"FRED 400 Bad Request (series={series})") from None
        raise RuntimeError(f"FRED APIエラー HTTP {e.code} (series={series})") from None
    time.sleep(_SLEEP_SECONDS)
    return payload


def _fetch_window(
    series_id: str,
    obs_start: dt.date,
    obs_end: dt.date,
    rt_end: dt.date,
) -> list[dict]:
    """1チャンク分を取得する。400なら観測窓を半分にして再帰(冒頭コメント参照)。"""
    params = {
        "series_id": series_id,
        "file_type": "json",
        "observation_start": obs_start.isoformat(),
        "observation_end": obs_end.isoformat(),
        "realtime_start": obs_start.isoformat(),
        "realtime_end": rt_end.isoformat(),
        "limit": 100000,
    }
    try:
        payload = _request(params)
    except FredBadRequest:
        if obs_end <= obs_start:
            raise  # 1日まで縮めても400なら窓幅以外の原因
        mid = obs_start + (obs_end - obs_start) // 2
        return (
            _fetch_window(series_id, obs_start, mid, rt_end)
            + _fetch_window(series_id, mid + dt.timedelta(days=1), obs_end, rt_end)
        )
    return parse_observations(series_id, payload.get("observations", []))


def fetch_series(
    series_id: str,
    start: dt.date,
    end: dt.date,
    *,
    today: dt.date | None = None,
) -> list[dict]:
    """1系列を全チャンク分取得して行のリストを返す(投入はしない)。"""
    rows = []
    for obs_start, obs_end, _rt_start, rt_end in build_chunks(start, end, today=today):
        rows.extend(_fetch_window(series_id, obs_start, obs_end, rt_end))
    return rows


def ingest_fred(start: dt.date, end: dt.date | None = None) -> dict[str, int]:
    """11系列を取得して raw.macro_series へ追記する。系列ごとの投入行数を返す。"""
    end = end or dt.date.today()
    inserted = {}
    for series_id in FRED_SERIES:
        rows = fetch_series(series_id, start, end)
        inserted[series_id] = insert_macro_series(rows)
    return inserted
