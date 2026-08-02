"""
ニュースの履歴取得(GDELT 2.0 生ファイルアーカイブ。handoff-summary.md 4-12-a節)

【なぜAPIではなく生ファイルなのか】`src/ingest/gdelt.py` が使う DOC 2.0 API は
**3ヶ月しか遡れない**。4-8節のバックテストは156週(約3年)なので、144週ぶんの
`sentiment` 入力が空になる。一方 GDELT は同じデータを**15分刻みの生ファイルとして
2015-02-18 から全期間配布**しており、こちらには期間制限もレート制限もAPIキーも無い。

    http://data.gdeltproject.org/gdeltv2/masterfilelist-translation.txt
    → 20150218224500.translation.gkg.csv.zip 以降が全件列挙されている

【`translation.` が必要(2026-08-01に実測して判明)】GDELTは英語と非英語を
**別ストリームで配信している**。`20260730120000.gkg.csv.zip`(英語)を開いても
日本語記事は**1件も入っていない**。日本語は
`20260730120000.translation.gkg.csv.zip` の側にある。実測値:

| ファイル | サイズ | レコード数 | うち日本語 |
|---|---|---|---|
| `.gkg.csv.zip`(英語) | 6.5MB | 1,465 | **0** |
| `.translation.gkg.csv.zip` | 12.6MB | 3,297 | **15** |

【間引きと収量(2026-08-02、実測して2度直した)】日本語記事は1本あたり15件だが、
**そのうちセクターに該当するのは4〜8%しかない**(残りは芸能・地方・スポーツ)。
当初「3時間おきで週50件/セクター」と見積もったが実際は週6件で、
1時間おき(週約9件)に上げ、さらに15分おき(全件)へ上げた。

| 刻み | 本/日 | 転送量(156週) | 週あたり/セクター |
|---|---|---|---|
| 3時間 | 8 | 約28GB | 約2件 |
| 1時間 | 24 | 約218GB(実測) | 約9件 |
| **15分(全件)** | **96** | **約870GB** | **約35件** |

`--every-minutes` で変更する。15の倍数のみ(GDELTのファイルが15分境界にしか無い)。

【二時点スキーマ】`gdelt.py` と同じく **event_date = observed_at = 記事の日時**。
取得日時を入れてはならない(7-3節 欠落③と同型の事故になる)。

【セクター判定はタイトルの語で行う】DOC 2.0 は GDELT 側が全文検索してくれるが、
生ファイルにあるのはタイトルまでである(GKGのテーマ欄はGDELT独自の英語分類なので
`SECTOR_QUERIES` の日本語語彙とは噛み合わない)。したがって
**タイトルに検索語が現れるかだけで判定する**。DOC 2.0 経由より判定は狭くなるが、
`article_id` が同じURL由来で一致するため、両方を流し込めば
`merge_by_article` がタグを統合する。

【キャッシュ】ダウンロードしたzipは `data/raw/gdelt_gkg/` に残す(`.gitignore` で
除外済み)。セクターの検索語を直したときに再ダウンロードせず再解析できるため。
中断・再開は既存ファイルの有無で判断する(`edinet.py` と同じ流儀)。
"""

from __future__ import annotations

import argparse
import concurrent.futures
import datetime as dt
import html
import re
import zipfile
from pathlib import Path

import requests

from ..repository import insert_news_article
from .gdelt import UTC, SECTOR_QUERIES, make_article_id, merge_by_article

BASE_URL = "http://data.gdeltproject.org/gdeltv2"

# GDELT 2.0 の配信開始。これより前のファイルは存在しない
ARCHIVE_START = dt.datetime(2015, 2, 18, 22, 45, tzinfo=UTC)

CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "raw" / "gdelt_gkg"

# GKG 2.1 のTSV列位置(2026-08-01に実ファイルで確認)
_COL_DATE = 1            # YYYYMMDDHHMMSS
_COL_SOURCE = 3          # ドメイン名
_COL_URL = 4
_COL_TRANSLATION = 25    # "srclc:jpn;eng:Moses..." 英語記事では空
_COL_EXTRAS = 26         # <PAGE_TITLE>…</PAGE_TITLE> を含むXML断片
_MIN_COLUMNS = 27

_GKG_DATETIME = "%Y%m%d%H%M%S"
_TIMEOUT_SECONDS = 180.0
_USER_AGENT = "financial-forecast-project/0.1 (student research)"

_SRCLC = re.compile(r"srclc:(\w+)")
_PAGE_TITLE = re.compile(r"<PAGE_TITLE>(.*?)</PAGE_TITLE>", re.DOTALL)

# 生ファイルは15分刻み。`_SLOT_MINUTES` がその刻み幅で、これより細かくは取れない。
# 既定は3時間おき(= 12本に1本)。`--every-minutes 15` で全件になる
DEFAULT_EVERY_MINUTES = 180
_SLOT_MINUTES = 15

# 同時ダウンロード数。GDELTはGoogle Cloud Storage上の静的ファイルを
# バルク配布用に公開しているが、無用に多重化しない
DEFAULT_WORKERS = 4


def file_timestamps(
    start: dt.date, end: dt.date, *, every_minutes: int = DEFAULT_EVERY_MINUTES
) -> list[dt.datetime]:
    """start〜end を every_minutes おきに刻んだ UTC 時刻の列を返す。

    GDELT のファイル名は15分境界にしか存在しないため、15分の倍数にならない
    時刻は生成しない。`every_minutes` が15の倍数でない場合、生成される時刻の
    大半が境界から外れて捨てられ、**静かに件数が減る**ので明示的に弾く。
    配信開始前の時刻も返さない。
    """
    if every_minutes <= 0:
        raise ValueError("every_minutes は1以上であること")
    if every_minutes % _SLOT_MINUTES != 0:
        raise ValueError(
            f"every_minutes は{_SLOT_MINUTES}の倍数であること"
            f"(GDELTのファイルは{_SLOT_MINUTES}分境界にしか無い)。指定値: {every_minutes}"
        )

    cursor = dt.datetime.combine(start, dt.time.min, tzinfo=UTC)
    limit = dt.datetime.combine(end, dt.time.max, tzinfo=UTC)
    step = dt.timedelta(minutes=every_minutes)

    stamps = []
    while cursor <= limit:
        if cursor >= ARCHIVE_START:
            stamps.append(cursor)
        cursor += step
    return stamps


def file_url(stamp: dt.datetime) -> str:
    return f"{BASE_URL}/{stamp.strftime(_GKG_DATETIME)}.translation.gkg.csv.zip"


def download_file(stamp: dt.datetime) -> Path | None:
    """1本ダウンロードしてキャッシュに置き、そのパスを返す。既存なら再取得しない。

    404 は「その時刻のファイルが欠けている」ことを意味する。GDELTは稀に
    配信を落としており、そこで全体を止める理由は無いので None を返す。
    """
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / f"{stamp.strftime(_GKG_DATETIME)}.zip"
    if path.exists() and path.stat().st_size > 0:
        return path

    resp = requests.get(file_url(stamp), headers={"User-Agent": _USER_AGENT},
                        timeout=_TIMEOUT_SECONDS)
    if resp.status_code == 404:
        return None
    resp.raise_for_status()

    # 一時ファイル経由で置く。中断で切れたzipが「取得済み」に見えると、
    # 再開時に静かに壊れたファイルを読むことになる
    tmp = path.with_suffix(".part")
    tmp.write_bytes(resp.content)
    tmp.replace(path)
    return path


def parse_title(extras: str) -> str | None:
    """ExtrasXML から記事タイトルを取り出す。

    タイトルは HTML実体参照で符号化されている(例 `&#x682A;&#x58F2;` = 「株売」)。
    unescape しないと日本語として読めず、セクターの語とも一致しない。
    """
    m = _PAGE_TITLE.search(extras or "")
    if not m:
        return None
    return html.unescape(m.group(1)).strip() or None


# 照合の前にタイトルから取り除く語(2026-08-01、実データ40,293件を検査して確定)
#
# **なぜ検索語を短くする側で直さないのか。** 最初は `リース`→`リース会社`のように
# 検索語を長くして誤検出を潰したが、**誤検出25%に対し件数が47%減った** ——
# 「リース各社」「通信大手」「保険業界」のような**正しい見出しまで道連れ**にしていた。
# 誤検出の実体は特定の定型句(配信社名・社会保障の制度名)なので、
# **その句だけを先に消してから広い語で照合する**方が、精度と再現率を両立できる。
#
# 長い句から順に消す(`共同通信` を消してから `通信` を見る、という順序に意味がある)。
TITLE_NOISE: tuple[str, ...] = (
    # `リース`(金融)に当たっていたもの。プレスリリース配信の定型文と、
    # **スポーツ紙の紙名**(デイ**リース**ポーツ) —— 後者が最多だった
    "デイリースポーツ", "プレスリリース", "ニュースリリース", "リリース",
    "フリースタイル",
    # 配信社名。`通信`(情報通信)に当たっていた
    "共同通信PRワイヤー", "共同通信", "時事通信", "通信社",
    # 社会保障の制度名。`保険`(金融)に当たっていた
    "後期高齢者医療保険", "介護保険", "健康保険", "社会保険", "保険証",
    # `マンション`(不動産)に当たっていた
    "ホーンテッドマンション",
)

_NOISE_SORTED = tuple(sorted(TITLE_NOISE, key=len, reverse=True))


def strip_noise(title: str) -> str:
    """セクター照合の前にタイトルから定型句を取り除く。

    `共同通信によると通信大手が…` → `によると通信大手が…` のように、
    ノイズだけが消えて本文の語は残る。
    """
    for phrase in _NOISE_SORTED:
        title = title.replace(phrase, "")
    return title


def match_sectors(title: str) -> list[str]:
    """タイトルに現れる検索語から該当セクターを列挙する(0個以上)。

    定型句を取り除いてから照合する(`TITLE_NOISE` の説明を参照)。
    """
    cleaned = strip_noise(title)
    return [sector for sector, terms in SECTOR_QUERIES.items()
            if any(term in cleaned for term in terms)]


def parse_gkg(raw: bytes) -> list[dict]:
    """GKGのTSV本文から、日本語かつセクターに当たった記事の行を作る。

    壊れた行・列数が足りない行は捨てる(GDELTは無告知で列を増やしうるので、
    `len(fields) != 27` ではなく `< 27` で判定する)。
    """
    rows = []
    for line in raw.decode("utf-8", errors="replace").split("\n"):
        if not line.strip():
            continue
        fields = line.split("\t")
        if len(fields) < _MIN_COLUMNS:
            continue

        lang = _SRCLC.search(fields[_COL_TRANSLATION] or "")
        if not lang or lang.group(1) != "jpn":
            continue

        url = (fields[_COL_URL] or "").strip()
        if not url:
            continue

        try:
            seen = dt.datetime.strptime(
                fields[_COL_DATE].strip(), _GKG_DATETIME).replace(tzinfo=UTC)
        except ValueError:
            continue

        title = parse_title(fields[_COL_EXTRAS])
        if not title:
            continue
        sectors = match_sectors(title)
        if not sectors:
            continue

        rows.append({
            "article_id": make_article_id(url),
            "event_date": seen,
            "title": title,
            "url": url,
            "source": (fields[_COL_SOURCE] or "").strip() or None,
            "language": "Japanese",
            "sector_tags": sectors,
            # 生ファイルは本文の抜粋を持たない(DOC 2.0 と同じ)
            "body_excerpt": None,
            "observed_at": seen,   # 公開時 = 知りえた時。取得日時ではない
        })
    return rows


def read_cached_file(path: Path) -> list[dict]:
    """キャッシュ済みzipを読んで行に変換する。

    壊れたzipは削除して空を返す(次回の実行で取り直せるようにする。
    残したまま返すと、再開のたびに同じ壊れたファイルを読み続ける)。
    """
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            if not names:
                return []
            return parse_gkg(zf.read(names[0]))
    except (zipfile.BadZipFile, OSError):
        path.unlink(missing_ok=True)
        return []


def ingest_gdelt_archive(
    start: dt.date,
    end: dt.date,
    *,
    every_minutes: int = DEFAULT_EVERY_MINUTES,
    workers: int = DEFAULT_WORKERS,
    flush_every: int = 200,
) -> dict[str, int]:
    """start〜end の生ファイルを取得し、日本語記事を raw.news_article へ追記する。

    **`flush_every` 本ごとにDBへ書く。** 全部読み終えてから一括で入れると、
    数時間走った末に落ちたときに何も残らない。中断しても、そこまでに
    取得したzipはキャッシュに、記事はDBに残る(どちらも冪等)。

    ダウンロードだけを並列にし、解析とDB書き込みは単一スレッドで行う。
    `merge_by_article` が同一記事のセクタータグを統合する必要があり、
    その統合を並列にすると取りこぼす。
    """
    stamps = file_timestamps(start, end, every_minutes=every_minutes)
    stats = {"files_requested": len(stamps), "files_read": 0, "files_missing": 0,
             "articles_found": 0, "rows_inserted": 0}

    pending: list[list[dict]] = []

    def flush() -> None:
        if not pending:
            return
        merged = merge_by_article(pending)
        stats["rows_inserted"] += insert_news_article(merged)
        pending.clear()

    # **flush_every 本ずつのチャンクで回す。** stamps 全部を一度に
    # `pool.map` へ渡すと26,000件ぶんのダウンロードが即座にキューへ積まれ、
    # 解析が追いつかないまま先へ走る。チャンクにすると進捗が実態と一致し、
    # 中断位置も「そこまでは解析もDB書き込みも済んでいる」と言い切れる。
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        for i in range(0, len(stamps), flush_every):
            chunk = stamps[i:i + flush_every]
            for path in pool.map(download_file, chunk):
                if path is None:
                    stats["files_missing"] += 1
                    continue
                rows = read_cached_file(path)
                stats["files_read"] += 1
                stats["articles_found"] += len(rows)
                if rows:
                    pending.append(rows)
            flush()
            print(f"  {chunk[-1]:%Y-%m-%d %H:%M} まで完了 "
                  f"({i + len(chunk)}/{len(stamps)}本、"
                  f"記事 {stats['articles_found']}件、"
                  f"挿入 {stats['rows_inserted']}行)", flush=True)

    flush()
    return stats


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m src.ingest.gdelt_archive",
        description="GDELT 2.0 生ファイルから日本語ニュースの履歴を取得する(4-12-a節)",
    )
    parser.add_argument("--start", type=dt.date.fromisoformat, required=True,
                        help="開始日 YYYY-MM-DD")
    parser.add_argument("--end", type=dt.date.fromisoformat, default=None,
                        help="終了日 YYYY-MM-DD(既定: 今日)")
    parser.add_argument("--every-minutes", type=int, default=DEFAULT_EVERY_MINUTES,
                        help=f"何分おきに1本取るか。{_SLOT_MINUTES}の倍数のみ"
                             f"({_SLOT_MINUTES}で全件。既定: {DEFAULT_EVERY_MINUTES})")
    parser.add_argument("--workers", type=int, default=DEFAULT_WORKERS,
                        help=f"同時ダウンロード数(既定: {DEFAULT_WORKERS})")
    args = parser.parse_args()

    stats = ingest_gdelt_archive(
        args.start, args.end or dt.date.today(),
        every_minutes=args.every_minutes, workers=args.workers,
    )
    for key, n in stats.items():
        print(f"GDELT archive {key}: {n}")


if __name__ == "__main__":
    main()
