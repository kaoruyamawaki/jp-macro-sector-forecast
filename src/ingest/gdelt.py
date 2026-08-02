"""
ニュース取得(GDELT DOC 2.0 API。handoff-summary.md 4-12節「ニュース取得の実装」)

【なぜ DOC 2.0 が主力なのか】4-12節は当初 Context 2.0(文単位の抜粋を返す)を
主力に据えていたが、**Context 2.0 は72時間しか遡れない**ことが2026-08-01に
公式ドキュメントで判明した(4-12節の訂正ブロック)。156週のバックテストには
到底足りないため、**3ヶ月遡れる DOC 2.0 を主力**にする。
DOC 2.0 はタイトル・URL・日時・ドメイン・言語のみで抜粋を返さないので、
`body_excerpt` は NULL のままにする(Context 2.0 で直近分だけ後から埋める余地を残す)。

**それでも156週は埋まらない。** 記事が1件も無い過去週では `sentiment` 視点の
判定を生成しない(行を作らない)。4-5節の集約が「観測数不足はシュリンク」を
既に備えているため、判定者が欠けた週はそのまま縮退する。
6-7節の `status='failed'`(API呼び出しの失敗)とは別物なので混同しないこと。

【二時点スキーマ】
- event_date  = 記事の公開日時(GDELT の `seendate`)
- observed_at = **同じく `seendate`**

  記事は公開された瞬間に公になるので、「いつ起きたか」と「いつ知りえたか」が
  一致する。EDINETのように期末と提出日が離れる構造ではない。

  ⚠️ **`db/001_schema.sql` と `read.py` のコメントは observed_at を「取得日時」と
  書いているが、それは採らない。** 取得日時を入れると、25年分の日足で実際に起きた
  事故(7-3節 欠落③)と同じことがニュースでも起きる —— 全記事が同じ observed_at を
  持ち、`observed_at <= as_of` を通す読み取りが過去のどの週でも0件を返す。
  「取得が遅れた記事を過去週に混ぜない」という当初の意図はライブ運用の忠実性の
  話であり、バックテストでは市場が実際に見られた時点(=公開時)が正しい。

【レート制限】**5秒に1リクエスト**(2026-08-01、429応答の本文で実測)。
超えると 429 が返り、しばらく IP 単位でブロックされる(40秒待っても解除
されなかった)。`_MIN_INTERVAL_SECONDS` を縮めないこと。

【article_id】URL の SHA-256(先頭32文字)。GDELT は記事IDを持たないため
こちらで決定論的に作る。同じ記事を再取得しても同じIDになり、
`ON CONFLICT (article_id) DO NOTHING` で冪等になる。
"""

import datetime as dt
import hashlib
import time

import requests

from ..repository import insert_news_article
from ..sectors import SECTOR_DESCRIPTIONS

API_URL = "https://api.gdeltproject.org/api/v2/doc/doc"

# 公式が案内する下限。429 の本文に "one every 5 seconds" と明記されている
_MIN_INTERVAL_SECONDS = 5.0

# ArtList の上限(公式ドキュメント)。既定は75
MAX_RECORDS = 250

# DOC 2.0 が遡れる範囲。これより古い期間を渡しても結果は返らない
ARCHIVE_WINDOW_DAYS = 90

_TIMEOUT_SECONDS = 60.0
_USER_AGENT = "financial-forecast-project/0.1 (student research)"

# GDELT の日時書式(startdatetime / enddatetime / seendate 共通)
_GDELT_DATETIME = "%Y%m%d%H%M%S"

UTC = dt.timezone.utc

# セクターごとの検索語。`src/sectors.py` の記述は bge-m3 の**埋め込み用**で
# 長すぎるため、そのままクエリにはできない。ここでは
# 「見出しに実際に現れ、他セクターと取り違えにくい」語だけを数語ずつ選ぶ。
# キーは SECTOR_DESCRIPTIONS と完全一致していること(下記 _check_sector_keys)。
#
# ⚠️ **短い語は一般語の内側に埋もれて当たる(2026-08-01、実データ40,293件で発覚)。**
# `gdelt_archive.py` の `match_sectors` は見出しに対する**単純な部分文字列一致**である。
#
# | 語 | 埋もれる語 | 誤検出 |
# |---|---|---|
# | `リース` | プレス**リース** | 6,721件 |
# | `通信` | 共同**通信**(配信社名) | 3,039件 |
# | `保険` | **保険**証・健康**保険**・介護**保険** | 349件 |
#
# 合計25%が汚染されていた。**ただし対処は語を長くすることではない。**
# 一度 `リース`→`リース会社` のように長くしたところ、誤検出25%に対して
# **件数が47%減った** ——「リース各社」「通信大手」「保険業界」まで落ちていた。
# 誤検出の実体は特定の定型句なので、`gdelt_archive.TITLE_NOISE` で
# **その句だけを消してから広い語で照合する**方式に変更した。
# **語を足すときは、その語を内側に含む一般語が無いかを確かめ、
# 見つかったら語ではなく TITLE_NOISE 側に足すこと。**
#
# 【語を増やしても収量はほとんど増えない(2026-08-02、候補約100語を実測)】
# 日本語タイトル5,170件に当てたところ **62語が一致0件**(鋼材・宅配・メガバンク・
# ドラッグストア・専門商社・鉄鉱石…)。一致した語も多くが誤検出だった:
#
# | 候補語 | 件数 | 実際に拾ったもの |
# |---|---|---|
# | `ホテル` | 22 | 芸能人の自宅、事件現場 |
# | `旅行` | 14 | 新婚旅行、空港のイベント |
# | `トヨタ` | 11 | 芸能人の愛車、旧車コラム |
# | `家電` | 7 | 楽天・Amazonの商品リスト |
# | `太陽光` | 7 | 背任逮捕、保安林の無断伐採 |
# | `水産` | 4 | 農林**水産**被害(台風) |
#
# **制約は語彙ではなくコーパスの側にある。** GDELTの日本語収録は一般紙・地方紙・
# 芸能が中心で、経済記事そのものが薄い。語を足しても business 記事は増えない。
# 上のリストに残したのは、実例を目視して誤検出が無いと確認できた語だけである。
SECTOR_QUERIES: dict[str, tuple[str, ...]] = {
    "食品": ("食品", "飲料", "製菓", "ビール", "食品値上げ", "冷凍食品"),
    "エネルギー資源": ("石油元売", "原油", "LNG", "石油精製", "天然ガス", "ガソリン価格"),
    "建設・資材": ("建設", "ゼネコン", "セメント", "住宅着工"),
    "素材・化学": ("化学", "石化", "半導体材料", "樹脂", "塗料"),
    "医薬品": ("製薬", "医薬品", "新薬", "治験", "創薬"),
    # 「EV」は英字の見出し(REVIEW 等)の内側に当たるので使わない
    "自動車・輸送機": ("自動車", "電気自動車", "完成車", "自動車部品"),
    "鉄鋼・非鉄": ("鉄鋼", "高炉", "非鉄", "アルミ"),
    "機械": ("工作機械", "建設機械", "産業用ロボット", "機械受注", "設備投資"),
    "電機・精密": ("半導体", "電子部品", "半導体製造装置", "精密機器"),
    "情報通信・サービスその他": ("通信", "携帯電話", "ソフトウェア",
                                  "データセンター", "人材サービス",
                                  "クラウド", "生成AI", "SaaS"),
    "電力・ガス": ("電力", "都市ガス", "原発", "電気料金", "洋上風力", "電気代"),
    "運輸・物流": ("鉄道", "海運", "航空", "物流"),
    "商社・卸売": ("商社", "総合商社", "卸売", "資源権益"),
    "小売": ("小売", "百貨店", "コンビニ", "既存店売上", "家電量販"),
    "銀行": ("銀行", "地銀", "日銀", "貸出金利", "信用金庫", "金融政策"),
    "金融（除く銀行）": ("証券会社", "保険", "リース", "資産運用",
                         "投資信託", "取引所"),
    "不動産": ("不動産", "オフィス賃料", "マンション", "REIT", "地価", "再開発"),
}

_last_request_at = 0.0


def _throttle() -> None:
    """前回のリクエストから最低 _MIN_INTERVAL_SECONDS 空ける。"""
    global _last_request_at
    elapsed = time.monotonic() - _last_request_at
    if elapsed < _MIN_INTERVAL_SECONDS:
        time.sleep(_MIN_INTERVAL_SECONDS - elapsed)
    _last_request_at = time.monotonic()


def build_query(sector: str) -> str:
    """セクターの検索語を GDELT のクエリ文字列にする。

    語を OR で束ね、日本語ソースに限定する。`sourcelang:japanese` を付けないと
    同じ漢字を使う中国語記事が大量に混ざる。
    """
    terms = SECTOR_QUERIES[sector]
    joined = " OR ".join(f'"{t}"' for t in terms)
    return f"({joined}) sourcelang:japanese"


def parse_seendate(value: str) -> dt.datetime | None:
    """GDELT の `seendate`(例 "20260724T120000Z" または "20260724120000")を UTC datetime に。

    書式が揺れても落とさない。読めない値の記事は捨てる(日付が無いと
    週の割り当てができず、二時点スキーマに載せられないため)。
    """
    if not value:
        return None
    cleaned = value.strip().replace("T", "").replace("Z", "")
    try:
        return dt.datetime.strptime(cleaned, _GDELT_DATETIME).replace(tzinfo=UTC)
    except ValueError:
        return None


def make_article_id(url: str) -> str:
    """URL から決定論的な記事IDを作る(GDELT は記事IDを持たない)。"""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:32]


def parse_articles(payload: dict, sector: str) -> list[dict]:
    """DOC 2.0 の応答を raw.news_article の行形式に変換する。

    フィールド名が欠けていても落とさない(GDELT は無告知で項目を増減しうる)。
    URL と日時だけは必須で、無い記事は捨てる。
    """
    rows = []
    for item in payload.get("articles") or []:
        url = (item.get("url") or "").strip()
        seen = parse_seendate(item.get("seendate") or "")
        if not url or seen is None:
            continue
        rows.append({
            "article_id": make_article_id(url),
            "event_date": seen,
            "title": (item.get("title") or "").strip() or None,
            "url": url,
            "source": (item.get("domain") or "").strip() or None,
            "language": (item.get("language") or "").strip() or None,
            "sector_tags": [sector],
            # DOC 2.0 は抜粋を返さない。Context 2.0 が直近72時間ぶんを
            # 後から埋める余地として NULL にしておく(冒頭docstring)
            "body_excerpt": None,
            "observed_at": seen,   # 公開時 = 知りえた時。取得日時ではない
        })
    return rows


class GdeltThrottled(RuntimeError):
    """レート制限に当たった。時間をおいて再実行する以外にできることはない。"""


def _throttled(body: str) -> GdeltThrottled:
    return GdeltThrottled(
        "GDELTにレート制限された。5秒に1リクエストの制限があり、超えると"
        "IP単位で10分程度ブロックされる(2026-08-01実測)。時間をおいて再実行すること。"
        f" 応答の先頭: {body[:120]!r}"
    )


def fetch_sector_articles(
    sector: str, start: dt.datetime, end: dt.datetime, *, max_records: int = MAX_RECORDS
) -> list[dict]:
    """1セクター・1期間ぶんの記事を取得する。

    **スロットル判定を status_code だけで行わないこと(2026-08-01実測)。**
    GDELT は 429 を返すこともあるが、**HTTP 200 のままプレーンテキストの
    スロットル文言を返すことがある**(`content-type` も付かない)。
    status_code だけ見ていると、そのまま `resp.json()` に落ちて
    `JSONDecodeError: Expecting value: line 1 column 1` という
    原因の分からない例外になる。実際にそれで1回詰まった。
    """
    _throttle()
    params = {
        "query": build_query(sector),
        "mode": "ArtList",
        "format": "json",
        "maxrecords": str(max_records),
        "sort": "DateAsc",
        "startdatetime": start.astimezone(UTC).strftime(_GDELT_DATETIME),
        "enddatetime": end.astimezone(UTC).strftime(_GDELT_DATETIME),
    }
    resp = requests.get(API_URL, params=params,
                        headers={"User-Agent": _USER_AGENT}, timeout=_TIMEOUT_SECONDS)
    if resp.status_code == 429:
        raise _throttled(resp.text)
    resp.raise_for_status()

    body = resp.text.strip()
    if not body:
        # 0件のとき空文字を返すことがある。エラーではない
        return []
    try:
        payload = resp.json()
    except ValueError:
        raise _throttled(body) from None
    return parse_articles(payload, sector)


def merge_by_article(batches: list[list[dict]]) -> list[dict]:
    """同一記事が複数セクターの検索に当たった場合、sector_tags をまとめる。

    先に片方だけを挿入してしまうと、`ON CONFLICT (article_id) DO NOTHING` で
    後から来たセクターのタグが**永久に付かない**。DBに入れる前に統合する。
    """
    merged: dict[str, dict] = {}
    for rows in batches:
        for row in rows:
            existing = merged.get(row["article_id"])
            if existing is None:
                merged[row["article_id"]] = dict(row)
                continue
            for tag in row["sector_tags"]:
                if tag not in existing["sector_tags"]:
                    existing["sector_tags"].append(tag)
    return list(merged.values())


def ingest_gdelt(start: dt.date, end: dt.date) -> dict[str, int]:
    """start〜end の各セクターの記事を取得して raw.news_article へ追記する。

    17セクター × 5秒 = 1回のウィンドウにつき最低85秒かかる。
    DOC 2.0 の3ヶ月制限を超える期間を渡された場合は切り詰め、その日数を返す。
    """
    today = dt.date.today()
    oldest = today - dt.timedelta(days=ARCHIVE_WINDOW_DAYS)
    stats = {"sectors": 0, "fetched": 0, "merged": 0, "rows_inserted": 0,
             "truncated_days": 0}

    if start < oldest:
        # 黙って0件を返すより、切り詰めたことを数えて見せる
        stats["truncated_days"] = (oldest - start).days
        start = oldest

    start_dt = dt.datetime.combine(start, dt.time.min, tzinfo=UTC)
    end_dt = dt.datetime.combine(end, dt.time.max, tzinfo=UTC)

    batches = []
    for sector in SECTOR_QUERIES:
        rows = fetch_sector_articles(sector, start_dt, end_dt)
        stats["sectors"] += 1
        stats["fetched"] += len(rows)
        batches.append(rows)
        print(f"GDELT {sector}: {len(rows)} 件")

    merged = merge_by_article(batches)
    stats["merged"] = len(merged)
    stats["rows_inserted"] = insert_news_article(merged)
    return stats


def _check_sector_keys() -> None:
    """SECTOR_QUERIES のキーが17業種と完全一致していることを読み込み時に確かめる。

    ずれていても静かに検索が漏れるだけなので、import 時点で気づけるようにする
    (tests/test_gdelt.py でも固定している)。
    """
    described = set(SECTOR_DESCRIPTIONS)
    queried = set(SECTOR_QUERIES)
    if described != queried:
        raise RuntimeError(
            f"SECTOR_QUERIES が17業種と一致しません。"
            f"記述のみ: {sorted(described - queried)} / クエリのみ: {sorted(queried - described)}"
        )


_check_sector_keys()
