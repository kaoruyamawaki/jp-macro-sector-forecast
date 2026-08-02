"""
GDELT 生ファイルアーカイブ取得(src/ingest/gdelt_archive.py、handoff-summary.md 4-12-a節)のテスト

ネットワークにもDBにも触らない。GKGのTSV行は合成する。

検証の核心:
1. `observed_at` が取得日時ではなく**記事の日時**であること
   —— 7-3節 欠落③(取得日を入れて過去週が読めなくなった事故)の再発防止
2. **`translation.` ストリームを見ていること** —— 英語ストリームには
   日本語記事が1件も入っていない(2026-08-01実測)。URLを間違えると
   例外は出ず、静かに0件になり続ける
3. タイトルのHTML実体参照が復号されること —— 復号しないと日本語として
   読めず、セクターの語とも一致しないので全件が捨てられる
4. 日本語以外の記事が混ざらないこと
"""

import datetime as dt
import zipfile

import pytest

from src.ingest.gdelt_archive import (
    ARCHIVE_START,
    DEFAULT_EVERY_MINUTES,
    UTC,
    file_timestamps,
    file_url,
    match_sectors,
    parse_gkg,
    parse_title,
    read_cached_file,
)

# 実ファイルで確認した列位置(gdelt_archive.py の _COL_* と対応)
_COLUMNS = 27
_TITLE_BANK = "&#x9280;&#x884C;"          # 「銀行」
_TITLE_MIXED = "&#x65E5;&#x9280;&#x304C;&#x5229;&#x4E0A;&#x3052;"   # 「日銀が利上げ」


def _row(date="20260730120000", source="nikkei.com",
         url="https://www.nikkei.com/article/A/", srclc="jpn",
         title=_TITLE_BANK, columns=_COLUMNS):
    """GKG 2.1 の1行を合成する(必要な列だけ埋め、残りは空)。"""
    fields = [""] * columns
    fields[1] = date
    fields[3] = source
    fields[4] = url
    fields[25] = f"srclc:{srclc};eng:Moses 2.1.1" if srclc else ""
    fields[26] = f"<PAGE_LINKS>x</PAGE_LINKS><PAGE_TITLE>{title}</PAGE_TITLE>"
    return "\t".join(fields)


def _gkg(*rows) -> bytes:
    return "\n".join(rows).encode("utf-8")


# ------------------------------------------------------------
# 1. 二時点スキーマ(この実装で最も間違えやすい箇所)
# ------------------------------------------------------------

def test_observed_at_is_article_time_not_fetch_time():
    """observed_at は記事の日時。取得日時を入れてはいけない。

    取得日時を入れると全記事が同じ observed_at を持ち、`observed_at <= as_of`
    を通す読み取りが過去のどの週でも0件を返す。**price_daily で実際に起きた
    事故と同型**(7-3節 欠落③)。この取得は156週ぶんを一度に走らせるので、
    間違えると3年分すべてが読めなくなる。
    """
    rows = parse_gkg(_gkg(_row(date="20240115093000")))
    assert len(rows) == 1
    published = dt.datetime(2024, 1, 15, 9, 30, tzinfo=UTC)
    assert rows[0]["event_date"] == published
    assert rows[0]["observed_at"] == published


def test_distinct_articles_get_distinct_observed_at():
    rows = parse_gkg(_gkg(
        _row(date="20240115093000", url="https://a.jp/1"),
        _row(date="20250620150000", url="https://a.jp/2"),
    ))
    assert len({r["observed_at"] for r in rows}) == 2


# ------------------------------------------------------------
# 2. translation ストリームを見ていること
# ------------------------------------------------------------

def test_url_points_at_the_translation_stream():
    """**英語ストリームには日本語記事が1件も無い**(2026-08-01実測)。

    `.gkg.csv.zip` を見に行っても例外は出ず、日本語0件が延々と続くだけで
    原因が分からない。URLに `translation.` が入っていることを固定する。
    """
    url = file_url(dt.datetime(2026, 7, 30, 12, 0, tzinfo=UTC))
    assert url.endswith("/20260730120000.translation.gkg.csv.zip")
    assert ".translation.gkg" in url


# ------------------------------------------------------------
# 3. タイトルの復号
# ------------------------------------------------------------

def test_title_html_entities_are_decoded():
    """HTML実体参照を復号しないと日本語にならず、セクターにも当たらない。"""
    assert parse_title(f"<PAGE_TITLE>{_TITLE_BANK}</PAGE_TITLE>") == "銀行"


def test_title_missing_or_empty_is_none():
    assert parse_title("") is None
    assert parse_title("<PAGE_LINKS>x</PAGE_LINKS>") is None
    assert parse_title("<PAGE_TITLE>   </PAGE_TITLE>") is None


def test_undecoded_title_would_match_nothing():
    """復号漏れを見逃さないための対照。生の実体参照はどのセクターにも当たらない。"""
    assert match_sectors(_TITLE_BANK) == []
    assert match_sectors("銀行") == ["銀行"]


# ------------------------------------------------------------
# 4. 言語のフィルタ
# ------------------------------------------------------------

@pytest.mark.parametrize("srclc", ["zho", "kor", "eng", ""])
def test_non_japanese_articles_are_dropped(srclc):
    """日本語以外は捨てる。中国語は同じ漢字を使うので特に混ざりやすい。"""
    assert parse_gkg(_gkg(_row(srclc=srclc))) == []


def test_japanese_articles_are_kept_and_labelled():
    rows = parse_gkg(_gkg(_row(srclc="jpn")))
    assert len(rows) == 1
    assert rows[0]["language"] == "Japanese"
    assert rows[0]["source"] == "nikkei.com"


# ------------------------------------------------------------
# 5. セクター判定
# ------------------------------------------------------------

def test_article_matching_no_sector_is_dropped():
    """どのセクターにも当たらない記事は入れない(実測で該当率は約8%)。"""
    # 「花火大会」はどのセクターの検索語にも含まれない
    assert parse_gkg(_gkg(_row(title="&#x82B1;&#x706B;&#x5927;&#x4F1A;"))) == []


def test_article_can_carry_multiple_sector_tags():
    """1つのタイトルが複数セクターに当たったらタグを両方付ける。"""
    tags = match_sectors("銀行と不動産の決算")
    assert "銀行" in tags and "不動産" in tags


def test_sector_tags_land_on_the_row():
    rows = parse_gkg(_gkg(_row(title=_TITLE_MIXED)))
    assert rows[0]["title"] == "日銀が利上げ"
    assert rows[0]["sector_tags"] == ["銀行"]


# ------------------------------------------------------------
# 6. 壊れた入力
# ------------------------------------------------------------

@pytest.mark.parametrize("broken", [
    _row(url=""),                       # URLが無い
    _row(date="not-a-date"),            # 日付が壊れている
    _row(title=""),                     # タイトルが無い
    "\t".join([""] * 10),               # 列数が足りない
    "",                                 # 空行
])
def test_broken_rows_are_dropped_without_raising(broken):
    assert parse_gkg(_gkg(broken)) == []


def test_extra_columns_do_not_break_parsing():
    """GDELTは無告知で列を増やしうる。多い分には落とさない。"""
    rows = parse_gkg(_gkg(_row(columns=_COLUMNS + 5)))
    assert len(rows) == 1


# ------------------------------------------------------------
# 7. ファイル時刻の生成
# ------------------------------------------------------------

def test_timestamps_are_on_fifteen_minute_boundaries():
    """GDELTのファイルは15分境界にしか無い。ずれた時刻を生成しないこと。"""
    stamps = file_timestamps(dt.date(2026, 7, 30), dt.date(2026, 7, 30), every_minutes=60)
    assert len(stamps) == 24
    assert all(s.minute % 15 == 0 for s in stamps)
    assert all(s.tzinfo is UTC for s in stamps)


def test_fifteen_minute_cadence_gives_every_file():
    """全件取得(96本/日)。156週ぶんで約870GBになる密度。"""
    stamps = file_timestamps(dt.date(2026, 7, 30), dt.date(2026, 7, 30), every_minutes=15)
    assert len(stamps) == 96


def test_default_cadence_gives_eight_files_a_day():
    stamps = file_timestamps(dt.date(2026, 7, 30), dt.date(2026, 7, 30))
    assert len(stamps) == 24 * 60 // DEFAULT_EVERY_MINUTES


def test_timestamps_before_the_archive_start_are_excluded():
    """2015-02-18 より前のファイルは存在しない。要求しても404が増えるだけ。"""
    stamps = file_timestamps(dt.date(2015, 2, 17), dt.date(2015, 2, 19), every_minutes=60)
    assert stamps
    assert min(stamps) >= ARCHIVE_START


def test_zero_or_negative_cadence_is_rejected():
    with pytest.raises(ValueError):
        file_timestamps(dt.date(2026, 7, 30), dt.date(2026, 7, 30), every_minutes=0)


@pytest.mark.parametrize("bad", [1, 10, 20, 46, 100])
def test_cadence_that_is_not_a_multiple_of_fifteen_is_rejected(bad):
    """**黙って件数が減るのを防ぐ。**

    15の倍数でない刻みだと、生成した時刻の大半が15分境界から外れる。
    以前は境界外を捨てる実装だったので、`every_minutes=20` は
    1日72本のつもりが24本しか取れず、しかもエラーにならなかった。
    """
    with pytest.raises(ValueError, match="15の倍数"):
        file_timestamps(dt.date(2026, 7, 30), dt.date(2026, 7, 30), every_minutes=bad)


# ------------------------------------------------------------
# 8. キャッシュの読み出し
# ------------------------------------------------------------

def test_reading_a_valid_cached_zip(tmp_path):
    path = tmp_path / "20260730120000.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("20260730120000.translation.gkg.csv", _gkg(_row()))
    assert len(read_cached_file(path)) == 1


def test_a_corrupt_zip_is_deleted_so_the_next_run_refetches(tmp_path):
    """壊れたzipを残すと、再開のたびに同じファイルを読み続けて永久に直らない。"""
    path = tmp_path / "20260730120000.zip"
    path.write_bytes(b"this is not a zip file")

    assert read_cached_file(path) == []
    assert not path.exists()
