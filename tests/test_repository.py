"""
リポジトリ層のポイントインタイム性テスト(HANDOFF.md ④、handoff-summary.md 4-12節)

実DB(Dockerコンテナ ffp-postgres、適用済みスキーマ db/001_schema.sql)に対して
実行する。検証の核心は次の2点:

1. observed_at が as_of より後の行は結果に決して混ざらない(ルックアヘッド防止)
2. as_of を渡し忘れた呼び出しは TypeError で即座に落ちる(9節①の構造的保証)

テスト行は現実に存在しないキー(TEST-PIT- プレフィックス等)で挿入し、
フィクスチャで前後に必ず削除する。本番テーブルにテスト行を残さない。
"""

import datetime as dt
from decimal import Decimal

import pytest

from src.repository import (
    get_connection,
    get_financials,
    get_macro_series,
    get_news,
    get_prices,
    get_stock_master,
    insert_macro_series,
    insert_edinet_financial,
    insert_news_article,
    insert_price_daily,
    insert_stock_master,
)

# 現実の銘柄コード・系列ID・記事IDと衝突しないテスト専用キー
SYM = "TEST-PIT-9999"
SERIES = "TEST-PIT-SERIES"
ARTICLE_PREFIX = "test-pit-article-"

# 二時点。D_EVENT に事象が起き、D_OBS1 に初回観測、D_OBS2 に訂正観測
D_EVENT = dt.date(2020, 1, 6)
D_OBS1 = dt.date(2020, 1, 7)
D_OBS2 = dt.date(2020, 1, 20)
D_BETWEEN = dt.date(2020, 1, 10)  # D_OBS1 と D_OBS2 の間
D_BEFORE = dt.date(2020, 1, 6)    # どの観測よりも前


def _delete_test_rows():
    """テスト専用キーの行を全テーブルから削除する(前後両方で呼ぶ)。"""
    with get_connection() as conn:
        conn.execute("DELETE FROM raw.stock_master WHERE symbol = %s", (SYM,))
        conn.execute("DELETE FROM raw.price_daily WHERE symbol = %s", (SYM,))
        conn.execute("DELETE FROM raw.macro_series WHERE series_id = %s", (SERIES,))
        conn.execute("DELETE FROM raw.edinet_financial WHERE symbol = %s", (SYM,))
        conn.execute(
            "DELETE FROM raw.news_article WHERE article_id LIKE %s",
            (ARTICLE_PREFIX + "%",),
        )


@pytest.fixture(autouse=True)
def clean_test_rows():
    """各テストの前後でテスト行を確実に掃除する。"""
    _delete_test_rows()
    yield
    _delete_test_rows()


# ------------------------------------------------------------
# 1. ポイントインタイム性: observed_at > as_of の行が混ざらないこと
# ------------------------------------------------------------

def test_price_daily_point_in_time():
    """同一 (symbol, event_date) の訂正シナリオ。

    D_OBS1 に close=100 で観測、D_OBS2 に close=101 へ訂正(新しい行を追加)。
    - as_of=D_BETWEEN では訂正前の 100 だけが見える(101 は未来の知識)
    - as_of=D_OBS2 では訂正後の 101 が1行だけ返る(重複しない)
    - as_of=D_BEFORE では何も見えない
    """
    insert_price_daily([
        {"symbol": SYM, "event_date": D_EVENT, "open": 99, "high": 105, "low": 98,
         "close": 100, "volume": 1000, "turnover": 100000, "observed_at": D_OBS1},
        {"symbol": SYM, "event_date": D_EVENT, "open": 99, "high": 105, "low": 98,
         "close": 101, "volume": 1000, "turnover": 100000, "observed_at": D_OBS2},
    ])

    rows = get_prices([SYM], D_EVENT, D_EVENT, as_of=D_BETWEEN)
    assert len(rows) == 1
    assert rows[0]["close"] == Decimal("100")
    assert rows[0]["observed_at"] <= D_BETWEEN  # 未来の行が混ざっていない

    rows = get_prices([SYM], D_EVENT, D_EVENT, as_of=D_OBS2)
    assert len(rows) == 1  # DISTINCT ON で最新版の1行に絞られる
    assert rows[0]["close"] == Decimal("101")

    assert get_prices([SYM], D_EVENT, D_EVENT, as_of=D_BEFORE) == []


def test_stock_master_point_in_time():
    """セクター分類が更新された場合、as_of 時点の分類が返ること。"""
    insert_stock_master([
        {"symbol": SYM, "name": "テスト銘柄", "sector_topix17": "銀行",
         "market_segment": "プライム(内国株式)", "observed_at": D_OBS1},
        {"symbol": SYM, "name": "テスト銘柄", "sector_topix17": "金融(除く銀行)",
         "market_segment": "プライム(内国株式)", "observed_at": D_OBS2},
    ])

    old = [r for r in get_stock_master(as_of=D_BETWEEN) if r["symbol"] == SYM]
    assert len(old) == 1
    assert old[0]["sector_topix17"] == "銀行"

    new = [r for r in get_stock_master(as_of=D_OBS2) if r["symbol"] == SYM]
    assert len(new) == 1
    assert new[0]["sector_topix17"] == "金融(除く銀行)"

    assert [r for r in get_stock_master(as_of=D_BEFORE) if r["symbol"] == SYM] == []


def test_macro_series_point_in_time():
    """同一 (series_id, event_date) の改訂値が as_of で正しく切り替わること。"""
    insert_macro_series([
        {"series_id": SERIES, "event_date": D_EVENT, "value": Decimal("1.5"),
         "observed_at": D_OBS1},
        {"series_id": SERIES, "event_date": D_EVENT, "value": Decimal("1.7"),
         "observed_at": D_OBS2},
    ])

    rows = get_macro_series([SERIES], D_EVENT, D_EVENT, as_of=D_BETWEEN)
    assert len(rows) == 1
    assert rows[0]["value"] == Decimal("1.5")

    rows = get_macro_series([SERIES], D_EVENT, D_EVENT, as_of=D_OBS2)
    assert len(rows) == 1
    assert rows[0]["value"] == Decimal("1.7")

    assert get_macro_series([SERIES], D_EVENT, D_EVENT, as_of=D_BEFORE) == []


def test_financials_point_in_time():
    """訂正報告書(同一 fiscal_period/metric_key の再提出)のシナリオ。

    observed_at は EDINET の提出日(7-1節)。as_of より後に提出された
    訂正値は見えず、as_of 以前の提出分だけが返る。
    """
    insert_edinet_financial([
        {"symbol": SYM, "doc_id": "TESTDOC001", "fiscal_period": "FY2019Q3",
         "metric_key": "net_sales", "value": Decimal("500000000"), "unit": "JPY",
         "event_date": dt.date(2019, 12, 31), "observed_at": D_OBS1},
        {"symbol": SYM, "doc_id": "TESTDOC002", "fiscal_period": "FY2019Q3",
         "metric_key": "net_sales", "value": Decimal("510000000"), "unit": "JPY",
         "event_date": dt.date(2019, 12, 31), "observed_at": D_OBS2},
    ])

    rows = get_financials([SYM], as_of=D_BETWEEN)
    assert len(rows) == 1
    assert rows[0]["value"] == Decimal("500000000")
    assert rows[0]["doc_id"] == "TESTDOC001"

    rows = get_financials([SYM], as_of=D_OBS2)
    assert len(rows) == 1
    assert rows[0]["value"] == Decimal("510000000")
    assert rows[0]["doc_id"] == "TESTDOC002"

    assert get_financials([SYM], as_of=D_BEFORE) == []


def test_news_point_in_time():
    """取得(observed_at)が as_of より後の記事は、公開日が週内でも見えないこと。

    news_article の observed_at は TIMESTAMPTZ なので as_of は datetime で渡す。
    """
    week_start = dt.date(2020, 1, 6)
    tz = dt.timezone.utc
    published = dt.datetime(2020, 1, 7, 9, 0, tzinfo=tz)     # 週内に公開
    fetched_early = dt.datetime(2020, 1, 7, 12, 0, tzinfo=tz)
    fetched_late = dt.datetime(2020, 1, 21, 12, 0, tzinfo=tz)

    insert_news_article([
        {"article_id": ARTICLE_PREFIX + "1", "event_date": published,
         "title": "早く取得された記事", "url": "https://example.com/1",
         "source": "test", "language": "ja", "sector_tags": ["銀行"],
         "body_excerpt": "テスト", "observed_at": fetched_early},
        {"article_id": ARTICLE_PREFIX + "2", "event_date": published,
         "title": "遅く取得された記事", "url": "https://example.com/2",
         "source": "test", "language": "ja", "sector_tags": ["銀行"],
         "body_excerpt": "テスト", "observed_at": fetched_late},
        # 週の範囲外(前週)の記事。observed_at が古くても返ってはいけない
        {"article_id": ARTICLE_PREFIX + "3",
         "event_date": dt.datetime(2020, 1, 3, 9, 0, tzinfo=tz),
         "title": "前週の記事", "url": "https://example.com/3",
         "source": "test", "language": "ja", "sector_tags": ["銀行"],
         "body_excerpt": "テスト", "observed_at": fetched_early},
    ])

    as_of_mid = dt.datetime(2020, 1, 10, 0, 0, tzinfo=tz)
    ids = {r["article_id"] for r in get_news(week_start, as_of=as_of_mid)
           if r["article_id"].startswith(ARTICLE_PREFIX)}
    assert ids == {ARTICLE_PREFIX + "1"}  # 遅く取得された記事と週外の記事は見えない

    as_of_late = dt.datetime(2020, 1, 22, 0, 0, tzinfo=tz)
    ids = {r["article_id"] for r in get_news(week_start, as_of=as_of_late)
           if r["article_id"].startswith(ARTICLE_PREFIX)}
    assert ids == {ARTICLE_PREFIX + "1", ARTICLE_PREFIX + "2"}


# ------------------------------------------------------------
# 2. as_of 渡し忘れは TypeError(キーワード専用・デフォルト無しの構造的保証)
# ------------------------------------------------------------

def test_as_of_is_required_keyword_only():
    """as_of を省略した呼び出しが全関数で TypeError になること。"""
    with pytest.raises(TypeError):
        get_stock_master()
    with pytest.raises(TypeError):
        get_prices([SYM], D_EVENT, D_EVENT)
    with pytest.raises(TypeError):
        get_macro_series([SERIES], D_EVENT, D_EVENT)
    with pytest.raises(TypeError):
        get_financials([SYM])
    with pytest.raises(TypeError):
        get_news(D_EVENT)


def test_as_of_cannot_be_passed_positionally():
    """as_of はキーワード専用。位置引数として紛れ込ませても TypeError になること。"""
    with pytest.raises(TypeError):
        get_prices([SYM], D_EVENT, D_EVENT, D_BETWEEN)
    with pytest.raises(TypeError):
        get_financials([SYM], D_BETWEEN)


# ------------------------------------------------------------
# 3. 追記の冪等性(取り込みジョブの再実行で落ちず、既存行も書き換えないこと)
# ------------------------------------------------------------

def test_insert_is_idempotent_and_never_overwrites():
    """同じ版(同じ observed_at)の再投入は、エラーにならず既存行に触らないこと。

    2回目に close を変えて投入しても 100 のまま残るのが要点。DO NOTHING により
    「その時点で何を知っていたか」は後から書き換えられない(write.py 冒頭)。
    """
    row = {"symbol": SYM, "event_date": D_EVENT, "open": 99, "high": 105, "low": 98,
           "close": 100, "volume": 1000, "turnover": 100000, "observed_at": D_OBS1}
    assert insert_price_daily([row]) == 1
    # 同じ版で値だけ違う行を投入 → 0行追加、既存値は不変
    assert insert_price_daily([{**row, "close": 999}]) == 0

    rows = get_prices([SYM], D_EVENT, D_EVENT, as_of=D_OBS1)
    assert len(rows) == 1
    assert rows[0]["close"] == Decimal("100")  # 999 で上書きされていない
