"""
読み取り関数群 — ポイントインタイム照会(HANDOFF.md ④、handoff-summary.md 4-12節)

【最重要】全関数が as_of をキーワード専用引数として必須で受け取り、
内部で必ず WHERE observed_at <= as_of を通す。as_of にデフォルト値を
与えてはならない。呼び出し側が as_of を書き忘れたら実行時 TypeError で
落とす構造にすることが目的(9節①。後付けすると呼び出し漏れが静かに
ルックアヘッドを生む)。

同一キーで observed_at 違いの行が複数ある場合(訂正・改訂。raw は
追記のみで上書きしないため起こりうる)、as_of 時点で最新の1行を
DISTINCT ON + ORDER BY observed_at DESC で選ぶ。

戻り値はいずれも list[dict](psycopg の dict_row。デバッグしやすさ優先)。
"""

import datetime as dt

from .db import get_connection

# 型の別名。date でも datetime でも受け付ける(news_article の observed_at は
# TIMESTAMPTZ なので、日中の細かい時点まで指定したい場合は datetime を渡す。
# date を渡した場合はその日の 00:00 として比較される点に注意)
AsOf = dt.date | dt.datetime


def get_stock_master(*, as_of: AsOf) -> list[dict]:
    """銘柄マスタを as_of 時点の姿で返す(raw.stock_master、2節)。

    symbol ごとに、as_of 以前で最新の observed_at の1行を返す。
    """
    sql = """
        SELECT DISTINCT ON (symbol)
               symbol, name, sector_topix17, market_segment, observed_at
        FROM raw.stock_master
        WHERE observed_at <= %(as_of)s
        ORDER BY symbol, observed_at DESC
    """
    with get_connection() as conn:
        return conn.execute(sql, {"as_of": as_of}).fetchall()


def get_prices(
    symbols: list[str],
    start: dt.date,
    end: dt.date,
    *,
    as_of: AsOf,
) -> list[dict]:
    """日足を返す(raw.price_daily)。event_date は start〜end(両端含む)。

    同一 (symbol, event_date) に訂正が入っている場合は、as_of 時点で
    最新の observed_at の行を採用する(4-12節: raw は追記のみ)。
    """
    sql = """
        SELECT DISTINCT ON (symbol, event_date)
               symbol, event_date, open, high, low, close, volume, turnover, observed_at
        FROM raw.price_daily
        WHERE symbol = ANY(%(symbols)s)
          AND event_date BETWEEN %(start)s AND %(end)s
          AND observed_at <= %(as_of)s
        ORDER BY symbol, event_date, observed_at DESC
    """
    params = {"symbols": symbols, "start": start, "end": end, "as_of": as_of}
    with get_connection() as conn:
        return conn.execute(sql, params).fetchall()


def get_macro_series(
    series_ids: list[str],
    start: dt.date,
    end: dt.date,
    *,
    as_of: AsOf,
) -> list[dict]:
    """マクロ時系列を返す(raw.macro_series、4-1節の因果グラフの根ノード)。

    同一 (series_id, event_date) に複数の observed_at がある場合は
    as_of 時点で最新の1行を採用する。
    """
    sql = """
        SELECT DISTINCT ON (series_id, event_date)
               series_id, event_date, value, observed_at
        FROM raw.macro_series
        WHERE series_id = ANY(%(series_ids)s)
          AND event_date BETWEEN %(start)s AND %(end)s
          AND observed_at <= %(as_of)s
        ORDER BY series_id, event_date, observed_at DESC
    """
    params = {"series_ids": series_ids, "start": start, "end": end, "as_of": as_of}
    with get_connection() as conn:
        return conn.execute(sql, params).fetchall()


def get_financials(symbols: list[str], *, as_of: AsOf) -> list[dict]:
    """企業財務を返す(raw.edinet_financial、7-1節)。

    observed_at は EDINET の提出日時(TIMESTAMPTZ、JST)。as_of 以前に提出済みの
    ものだけが見える。同一 (symbol, fiscal_period, metric_key) が訂正報告書等で
    再提出されている場合は、as_of 時点で最新の提出の1行を採用する。

    原本と訂正が同日提出されることがあるため日付ではなく時刻まで持っている
    (db/002 参照)。as_of に date を渡すとその日の 00:00 として比較されるので、
    当日の提出は見えない。日中の時点まで見たい場合は datetime を渡すこと。
    """
    sql = """
        SELECT DISTINCT ON (symbol, fiscal_period, metric_key)
               symbol, doc_id, fiscal_period, metric_key, value, unit,
               event_date, observed_at
        FROM raw.edinet_financial
        WHERE symbol = ANY(%(symbols)s)
          AND observed_at <= %(as_of)s
        ORDER BY symbol, fiscal_period, metric_key, observed_at DESC
    """
    params = {"symbols": symbols, "as_of": as_of}
    with get_connection() as conn:
        return conn.execute(sql, params).fetchall()


def get_sector_index(week_start: dt.date, *, as_of: AsOf) -> list[dict]:
    """セクター指数を as_of 時点の姿で返す(app_macro_forecast.sector_index、4-12節)。

    sector ごとに、as_of 以前で最新の observed_at の1行を返す
    (再計算で新しい行が追加されている場合、最新の計算結果を採用する)。
    """
    sql = """
        SELECT DISTINCT ON (sector)
               week_start, sector, index_value, num_constituents, num_missing, observed_at
        FROM app_macro_forecast.sector_index
        WHERE week_start = %(week_start)s
          AND observed_at <= %(as_of)s
        ORDER BY sector, observed_at DESC
    """
    params = {"week_start": week_start, "as_of": as_of}
    with get_connection() as conn:
        return conn.execute(sql, params).fetchall()


def get_judgments(
    week_start: dt.date, *, as_of: AsOf, sector: str | None = None,
) -> list[dict]:
    """Tier2の判定を返す(app_macro_forecast.judgment、4-9節のStage 1キャッシュ)。

    週次バックテストは主キー(week_start, sector, perspective, model, prompt_hash)の
    全件をそのまま使う設計なので、DISTINCT ON は挟まない
    (同一の指示文に対する判定は1件しか存在しないため、訂正・再計算の概念が無い)。
    `sector` を渡すと絞り込む(p_i算出でセクター単位に回すときに使う)。
    """
    sql = """
        SELECT week_start, sector, perspective, model, direction, confidence,
               rationale, prompt_hash, status, observed_at
        FROM app_macro_forecast.judgment
        WHERE week_start = %(week_start)s
          AND observed_at <= %(as_of)s
          AND (%(sector)s::text IS NULL OR sector = %(sector)s::text)
    """
    params = {"week_start": week_start, "as_of": as_of, "sector": sector}
    with get_connection() as conn:
        return conn.execute(sql, params).fetchall()


def get_weekly_prediction(week_start: dt.date, *, as_of: AsOf) -> dict | None:
    """Verifierの最終出力を返す(app_macro_forecast.weekly_prediction、6-5節)。

    同一 week_start に複数の observed_at がある場合(再計算)、
    as_of 時点で最新の1件を返す。無ければ None。
    """
    sql = """
        SELECT week_start, sector_ranking, macro_phase, narrative_text,
               narrative_model, observed_at
        FROM app_macro_forecast.weekly_prediction
        WHERE week_start = %(week_start)s
          AND observed_at <= %(as_of)s
        ORDER BY observed_at DESC
        LIMIT 1
    """
    params = {"week_start": week_start, "as_of": as_of}
    with get_connection() as conn:
        rows = conn.execute(sql, params).fetchall()
    return rows[0] if rows else None


def get_news(week_start: dt.date, *, as_of: AsOf) -> list[dict]:
    """week_start から始まる1週間(7日間)に公開されたニュースを返す(raw.news_article)。

    event_date(公開日時)が [week_start, week_start + 7日) の記事のうち、
    observed_at(取得日時)が as_of 以前のものだけを返す。
    article_id が主キーで同一キーの版違いは無いが、observed_at <= as_of の
    フィルタは他と同様に必須(取得が遅れた記事を過去週の判定に混ぜない)。
    """
    sql = """
        SELECT article_id, event_date, title, url, source, language,
               sector_tags, body_excerpt, observed_at
        FROM raw.news_article
        WHERE event_date >= %(week_start)s
          AND event_date < %(week_start)s + INTERVAL '7 days'
          AND observed_at <= %(as_of)s
        ORDER BY event_date
    """
    params = {"week_start": week_start, "as_of": as_of}
    with get_connection() as conn:
        return conn.execute(sql, params).fetchall()
