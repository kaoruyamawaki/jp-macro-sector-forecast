"""
GDELT DOC 2.0 取得(src/ingest/gdelt.py、handoff-summary.md 4-12節)のテスト

ネットワークにもDBにも触らない。GDELTは5秒に1リクエストの制限があり、
テストから叩くと即座にIP単位でブロックされる(2026-08-01に実際に食らった)。

検証の核心:
1. `observed_at` が取得日時ではなく**公開日時**であること
   —— 7-3節 欠落③(取得日を入れて過去週が読めなくなった事故)の再発防止
2. セクターのキーが17業種と完全一致していること(全角括弧を含む)
3. 同じ記事が複数セクターに当たったとき、タグが統合されてから挿入されること
"""

import datetime as dt

import pytest

from src.ingest.gdelt import (
    SECTOR_QUERIES,
    UTC,
    build_query,
    make_article_id,
    merge_by_article,
    parse_articles,
    parse_seendate,
)
from src.sectors import SECTOR_DESCRIPTIONS


def _payload(*articles) -> dict:
    return {"articles": list(articles)}


def _article(url="https://example.jp/a", seendate="20260724T120000Z",
             title="日銀が政策金利を据え置き", domain="example.jp", language="Japanese"):
    return {"url": url, "seendate": seendate, "title": title,
            "domain": domain, "language": language}


# ------------------------------------------------------------
# 1. 二時点スキーマ(この実装で最も間違えやすい箇所)
# ------------------------------------------------------------

def test_observed_at_is_publication_time_not_fetch_time():
    """observed_at は公開日時。取得日時を入れてはいけない。

    取得日時を入れると全記事が同じ observed_at を持ち、`observed_at <= as_of`
    を通す読み取りが過去のどの週でも0件を返す。**price_daily で実際に起きた
    事故と同型**(7-3節 欠落③)。
    """
    rows = parse_articles(_payload(_article()), "銀行")
    assert len(rows) == 1
    published = dt.datetime(2026, 7, 24, 12, 0, 0, tzinfo=UTC)
    assert rows[0]["event_date"] == published
    assert rows[0]["observed_at"] == published


def test_distinct_articles_get_distinct_observed_at():
    """公開時刻が違えば observed_at も違うこと(全件同一だと過去週から読めない)。"""
    rows = parse_articles(_payload(
        _article(url="https://example.jp/a", seendate="20260720T090000Z"),
        _article(url="https://example.jp/b", seendate="20260722T150000Z"),
    ), "銀行")
    assert len({r["observed_at"] for r in rows}) == 2


@pytest.mark.parametrize("value,expected", [
    ("20260724T120000Z", dt.datetime(2026, 7, 24, 12, 0, 0, tzinfo=UTC)),
    ("20260724120000", dt.datetime(2026, 7, 24, 12, 0, 0, tzinfo=UTC)),
    ("", None),
    ("not-a-date", None),
])
def test_parse_seendate_handles_both_formats_and_junk(value, expected):
    assert parse_seendate(value) == expected


# ------------------------------------------------------------
# 2. パース
# ------------------------------------------------------------

def test_parse_maps_fields_to_schema_columns():
    rows = parse_articles(_payload(_article()), "銀行")
    row = rows[0]
    assert row["url"] == "https://example.jp/a"
    assert row["title"] == "日銀が政策金利を据え置き"
    assert row["source"] == "example.jp"       # domain → source
    assert row["language"] == "Japanese"
    assert row["sector_tags"] == ["銀行"]
    # DOC 2.0 は抜粋を返さない。Context 2.0 が後から埋める余地として NULL
    assert row["body_excerpt"] is None


@pytest.mark.parametrize("broken", [
    {"seendate": "20260724T120000Z"},                       # url が無い
    {"url": "https://example.jp/a"},                        # seendate が無い
    {"url": "", "seendate": "20260724T120000Z"},            # url が空
    {"url": "https://example.jp/a", "seendate": "xxx"},     # seendate が壊れている
])
def test_articles_without_url_or_date_are_dropped(broken):
    """日付が無い記事は週に割り当てられないので捨てる(0埋めしない)。"""
    assert parse_articles(_payload(broken), "銀行") == []


def test_empty_payload_is_not_an_error():
    assert parse_articles({}, "銀行") == []
    assert parse_articles({"articles": None}, "銀行") == []


def test_article_id_is_deterministic_and_url_specific():
    """再取得しても同じIDになること(ON CONFLICT で冪等にするため)。"""
    assert make_article_id("https://example.jp/a") == make_article_id("https://example.jp/a")
    assert make_article_id("https://example.jp/a") != make_article_id("https://example.jp/b")


# ------------------------------------------------------------
# 3. セクター統合
# ------------------------------------------------------------

def test_merge_combines_sector_tags_for_the_same_article():
    """同一記事が複数セクターに当たったらタグをまとめてから挿入する。

    まとめずに順に挿入すると、`ON CONFLICT (article_id) DO NOTHING` で
    2つ目以降のセクタータグが**永久に付かない**。
    """
    a = parse_articles(_payload(_article()), "銀行")
    b = parse_articles(_payload(_article()), "金融（除く銀行）")
    merged = merge_by_article([a, b])
    assert len(merged) == 1
    assert sorted(merged[0]["sector_tags"]) == sorted(["銀行", "金融（除く銀行）"])


def test_merge_keeps_distinct_articles_separate():
    a = parse_articles(_payload(_article(url="https://example.jp/a")), "銀行")
    b = parse_articles(_payload(_article(url="https://example.jp/b")), "小売")
    assert len(merge_by_article([a, b])) == 2


def test_merge_does_not_duplicate_the_same_tag():
    a = parse_articles(_payload(_article()), "銀行")
    assert merge_by_article([a, a])[0]["sector_tags"] == ["銀行"]


# ------------------------------------------------------------
# 4. セクターのキーとクエリ
# ------------------------------------------------------------

def test_sector_queries_match_the_seventeen_sectors_exactly():
    """キーが src/sectors.py と完全一致すること。

    ずれても例外は出ず、そのセクターの記事が静かに0件になるだけ。
    `金融（除く銀行）` の全角括弧が典型(tests/test_sectors.py と同じ罠)。
    """
    assert set(SECTOR_QUERIES) == set(SECTOR_DESCRIPTIONS)


def test_full_width_parenthesis_key_is_used():
    assert "金融（除く銀行）" in SECTOR_QUERIES
    assert "金融(除く銀行)" not in SECTOR_QUERIES


@pytest.mark.parametrize("sector", sorted(SECTOR_QUERIES))
def test_every_sector_has_search_terms(sector):
    assert SECTOR_QUERIES[sector], f"{sector} の検索語が空"


@pytest.mark.parametrize("headline", [
    # `リース`(金融)に埋もれていたもの。実データで最多だったのは
    # プレスリリースではなく**スポーツ紙の紙名**だった
    "快投の山本由伸　試合後ゴミを片付ける姿に米ファン反響/大リーグ/デイリースポーツ online",
    "レスリング全日本選手権 男子フリースタイル65キロ級 乙黒敗退 | NHK",
    "【矢野経済研究所プレスリリース】リネンサプライ市場に関する調査を実施",
    # `通信`(情報通信)に埋もれていた配信社名
    "ORANGE RANGE結成25周年ライブ！ライブレポート｜共同通信PRワイヤー",
    "京アニ放火事件、検察が求刑へ　３６人犠牲、厳刑主張か | 共同通信　ニュース",
    # `保険`(金融)に埋もれていた社会保障の制度名
    "期限柔軟化し混乱回避　保険証代用「資格確認書」―マイナンバー",
    "介護保険料の値上げを検討　厚労省",
    # `マンション`(不動産)に埋もれていた固有名詞
    "ディズニー40周年　ホーンテッドマンションのモーメンツゴーラウンド",
])
def test_boilerplate_and_proper_nouns_match_no_sector(headline):
    """**部分文字列一致で埋もれる語は TITLE_NOISE で消す**(2026-08-01、実データで発生)。

    `リース`⊂デイ**リース**ポーツ/プレス**リース**、`通信`⊂共同**通信**、
    `保険`⊂**保険**証、`マンション`⊂ホーンテッド**マンション** で、
    40,293件中25%が誤分類されていた。

    **対処として検索語を長くしてはいけない。** 一度 `リース`→`リース会社` と
    したところ、誤検出25%に対し件数が47%減り「リース各社」「通信大手」
    「保険業界」まで落ちた。定型句だけを消して広い語のまま照合する。
    """
    from src.ingest.gdelt_archive import match_sectors

    assert match_sectors(headline) == []


@pytest.mark.parametrize("headline,expected", [
    ("機械受注6月は前月比2.7％増、判断「足踏みがみられる」で維持", "機械"),
    ("日銀の植田総裁、今月利上げ判断 米関税「不確実性低下」と指摘", "銀行"),
    ("【ランキング】おすすめの新NISA証券会社は？　新ランキング発表", "金融（除く銀行）"),
    ("鉄道の面影が消えてゆく　廃線一夜明けを巡る、ＪＲ根室本線", "運輸・物流"),
    ("柏崎刈羽原発 規制委が現地調査「かなりの改善見られる」 | NHK", "電力・ガス"),
    # ノイズ語を含みながら本体は正しい見出し。消しすぎていないことの確認
    ("リース各社が金利上昇分を転嫁　プレスリリースで公表", "金融（除く銀行）"),
    ("共同通信によると通信大手3社が料金を改定", "情報通信・サービスその他"),
])
def test_real_headlines_still_match_the_right_sector(headline, expected):
    """誤検出を潰した結果、正しい見出しまで拾えなくなっていないこと。

    最後の2件が要点: ノイズ語を含んでいても、**本体の語が残っていれば拾う**。
    """
    from src.ingest.gdelt_archive import match_sectors

    assert expected in match_sectors(headline)


def test_noise_is_stripped_without_destroying_the_rest():
    from src.ingest.gdelt_archive import strip_noise

    assert strip_noise("共同通信によると通信大手が") == "によると通信大手が"
    assert "リース" not in strip_noise("デイリースポーツ online")


def test_query_is_or_joined_and_restricted_to_japanese():
    """日本語ソースに限定しないと、同じ漢字の中国語記事が大量に混ざる。"""
    q = build_query("銀行")
    assert "sourcelang:japanese" in q
    assert " OR " in q
    assert '"日銀"' in q


# ------------------------------------------------------------
# 5. スロットル判定(status_code だけでは足りない)
# ------------------------------------------------------------

class _FakeResponse:
    """requests.Response の必要な部分だけを模したもの。"""

    def __init__(self, status_code, text):
        self.status_code = status_code
        self.text = text

    def raise_for_status(self):
        if self.status_code >= 400:
            raise AssertionError("テストではここに来ない想定")

    def json(self):
        import json
        return json.loads(self.text)


_THROTTLE_BODY = ("Please limit requests to one every 5 seconds or contact "
                  "kalev.leetaru5@gmail.com for larger queries.")


@pytest.mark.parametrize("status", [429, 200])
def test_throttle_is_detected_even_when_status_is_200(monkeypatch, status):
    """**GDELTは HTTP 200 のままスロットル文言を返すことがある**(2026-08-01実測)。

    status_code だけを見ていると `resp.json()` に落ちて
    `JSONDecodeError: Expecting value: line 1 column 1` になり、
    原因が分からない。プレーンテキストが返った時点でスロットルと判断する。
    """
    from src.ingest import gdelt

    monkeypatch.setattr(gdelt, "_throttle", lambda: None)
    monkeypatch.setattr(gdelt.requests, "get",
                        lambda *a, **k: _FakeResponse(status, _THROTTLE_BODY))

    with pytest.raises(gdelt.GdeltThrottled):
        gdelt.fetch_sector_articles(
            "銀行", dt.datetime(2026, 7, 20, tzinfo=UTC), dt.datetime(2026, 7, 25, tzinfo=UTC)
        )


def test_empty_body_is_zero_results_not_an_error(monkeypatch):
    """0件のとき空応答が返ることがある。これはエラーではない。"""
    from src.ingest import gdelt

    monkeypatch.setattr(gdelt, "_throttle", lambda: None)
    monkeypatch.setattr(gdelt.requests, "get", lambda *a, **k: _FakeResponse(200, "   "))

    assert gdelt.fetch_sector_articles(
        "銀行", dt.datetime(2026, 7, 20, tzinfo=UTC), dt.datetime(2026, 7, 25, tzinfo=UTC)
    ) == []
