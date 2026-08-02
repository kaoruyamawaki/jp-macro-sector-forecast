"""
書き込み関数群 — raw スキーマへの追記(handoff-summary.md 4-12節)

raw は追記のみ(append-only)。訂正は既存行の上書きではなく、新しい
observed_at の行として追加する(4-12節の3原則③)。したがってここでの
ON CONFLICT は「同じ observed_at(=同じ版)を再投入したときの冪等化」の
ためにある。取り込みジョブの再実行で重複エラーにならないようにする。

**全テーブルで ON CONFLICT DO NOTHING に統一(2026-07-30、Kaoruさんの決定)。**
関数名も全て insert_* とし、upsert_* は置かない。名前が実挙動と食い違わないようにする。

理由: 既に記録済みの版の値を書き換えるのは、「その時点で我々が何を知っていたか」を
後から書き換えることであり、追記のみの原則に正面から反する。取り込みの再実行で値が
変わったなら、それは源の不整合であって、黙って上書きするより既存行を残して
気づける方がよい。

**代償(承知の上で選んでいる)**: 取得スクリプトのバグで誤った値を入れた場合、
修正して再実行しても直らない。明示的に DELETE してから入れ直す必要がある。
これは意図的で、「再実行すれば直る」は履歴を黙って書き換える経路そのものだから、
修正は事故ではなく意識的な操作であるべきという判断。

news_article だけ主キーが article_id 単独である点は他と異なるが、DO NOTHING で
ある理由は同じ(再取得で observed_at =「最初に知りえた時点」を後ろにずらさないため)。

各関数は rows: list[dict] を受け取り、投入した行数(psycopg の rowcount)を返す。
as_of は書き込みには不要(読み取り側の概念)。
"""

from .db import get_connection


def _executemany(sql: str, rows: list[dict]) -> int:
    """共通処理: 空なら何もせず、まとめて実行して rowcount を返す。"""
    if not rows:
        return 0
    with get_connection() as conn:
        with conn.cursor() as cur:
            cur.executemany(sql, rows)
            return cur.rowcount


def insert_stock_master(rows: list[dict]) -> int:
    """銘柄マスタを追記する。rows のキー:
    symbol, name, sector_topix17, market_segment, observed_at
    """
    sql = """
        INSERT INTO raw.stock_master
            (symbol, name, sector_topix17, market_segment, observed_at)
        VALUES
            (%(symbol)s, %(name)s, %(sector_topix17)s, %(market_segment)s, %(observed_at)s)
        ON CONFLICT (symbol, observed_at) DO NOTHING
    """
    return _executemany(sql, rows)


def insert_price_daily(rows: list[dict]) -> int:
    """日足を追記する。rows のキー:
    symbol, event_date, open, high, low, close, volume, turnover, observed_at
    """
    sql = """
        INSERT INTO raw.price_daily
            (symbol, event_date, open, high, low, close, volume, turnover, observed_at)
        VALUES
            (%(symbol)s, %(event_date)s, %(open)s, %(high)s, %(low)s, %(close)s,
             %(volume)s, %(turnover)s, %(observed_at)s)
        ON CONFLICT (symbol, event_date, observed_at) DO NOTHING
    """
    return _executemany(sql, rows)


def insert_macro_series(rows: list[dict]) -> int:
    """マクロ時系列を追記する。rows のキー:
    series_id, event_date, value, observed_at

    ON CONFLICT DO NOTHING: 取り込みの再実行で同じ版が来ても既存行に一切
    触らない。observed_at は「最初に知りえた時点」の記録なので、同じ版でも
    値の書き換えを許すと追記のみの原則(4-12節の3原則③)が緩む。
    戻り値は実際に新規追加された行数(冪等性の確認に使える)。
    """
    sql = """
        INSERT INTO raw.macro_series
            (series_id, event_date, value, observed_at)
        VALUES
            (%(series_id)s, %(event_date)s, %(value)s, %(observed_at)s)
        ON CONFLICT (series_id, event_date, observed_at) DO NOTHING
    """
    return _executemany(sql, rows)


def insert_edinet_financial(rows: list[dict]) -> int:
    """企業財務を追記する。rows のキー:
    symbol, doc_id, fiscal_period, metric_key, value, unit, event_date, observed_at

    注意: doc_id は主キーに含まれない。原本と訂正報告書が**同じ日に**提出された
    場合、observed_at が同一になるため片方しか残らない。EDINETで実際にそれが
    起きるかは未確認(7-1節の実装時に確認すること)。起きるなら doc_id を
    主キーに加える必要がある。
    """
    sql = """
        INSERT INTO raw.edinet_financial
            (symbol, doc_id, fiscal_period, metric_key, value, unit, event_date, observed_at)
        VALUES
            (%(symbol)s, %(doc_id)s, %(fiscal_period)s, %(metric_key)s, %(value)s,
             %(unit)s, %(event_date)s, %(observed_at)s)
        ON CONFLICT (symbol, fiscal_period, metric_key, observed_at) DO NOTHING
    """
    return _executemany(sql, rows)


def insert_sector_index(rows: list[dict]) -> int:
    """セクター指数を追記する(app_macro_forecast.sector_index、4-12節)。rows のキー:
    week_start, sector, index_value, num_constituents, num_missing, observed_at

    raw ではなく app_macro_forecast だが、追記のみ・DO NOTHING の扱いは
    raw の各関数と同じ(冒頭コメント参照。再計算は上書きせず新しい
    observed_at の行として追加する)。
    """
    sql = """
        INSERT INTO app_macro_forecast.sector_index
            (week_start, sector, index_value, num_constituents, num_missing, observed_at)
        VALUES
            (%(week_start)s, %(sector)s, %(index_value)s, %(num_constituents)s,
             %(num_missing)s, %(observed_at)s)
        ON CONFLICT (week_start, sector, observed_at) DO NOTHING
    """
    return _executemany(sql, rows)


def insert_judgment(rows: list[dict]) -> int:
    """Tier2の判定を追記する(app_macro_forecast.judgment、4-9節のStage 1キャッシュ)。rows のキー:
    week_start, sector, perspective, model, direction, confidence, rationale,
    prompt_hash, status, observed_at

    ON CONFLICT は (week_start, sector, perspective, model, prompt_hash) の
    主キーで DO NOTHING。同じ指示文(prompt_hash が同一)に対する再実行は
    キャッシュそのものであり、上書きせず既存の判定を残す(4-9節の
    「二段階最適化」がこのキャッシュの再利用性に依存する)。
    """
    sql = """
        INSERT INTO app_macro_forecast.judgment
            (week_start, sector, perspective, model, direction, confidence,
             rationale, prompt_hash, status, observed_at)
        VALUES
            (%(week_start)s, %(sector)s, %(perspective)s, %(model)s, %(direction)s,
             %(confidence)s, %(rationale)s, %(prompt_hash)s, %(status)s, %(observed_at)s)
        ON CONFLICT (week_start, sector, perspective, model, prompt_hash) DO NOTHING
    """
    return _executemany(sql, rows)


def insert_weekly_prediction(rows: list[dict]) -> int:
    """Verifierの最終出力を追記する(app_macro_forecast.weekly_prediction、6-5節)。rows のキー:
    week_start, sector_ranking(dict または JSON文字列), macro_phase, narrative_text,
    narrative_model, observed_at

    バックテスト実行時は narrative_text / narrative_model を None のままにする
    (ナラティブはライブ運用時のみ生成、6-5節末尾)。
    """
    import json

    sql = """
        INSERT INTO app_macro_forecast.weekly_prediction
            (week_start, sector_ranking, macro_phase, narrative_text,
             narrative_model, observed_at)
        VALUES
            (%(week_start)s, %(sector_ranking)s, %(macro_phase)s, %(narrative_text)s,
             %(narrative_model)s, %(observed_at)s)
        ON CONFLICT (week_start, observed_at) DO NOTHING
    """
    prepared = [
        {**r, "sector_ranking": json.dumps(r["sector_ranking"], ensure_ascii=False)
               if not isinstance(r["sector_ranking"], str) else r["sector_ranking"]}
        for r in rows
    ]
    return _executemany(sql, prepared)


def insert_news_article(rows: list[dict]) -> int:
    """ニュース記事を追記する。rows のキー:
    article_id, event_date, title, url, source, language, sector_tags,
    body_excerpt, observed_at

    既存の article_id は DO NOTHING(冒頭コメント参照。observed_at =
    「最初に知りえた時点」を再取得で上書きしない)。
    """
    sql = """
        INSERT INTO raw.news_article
            (article_id, event_date, title, url, source, language, sector_tags,
             body_excerpt, observed_at)
        VALUES
            (%(article_id)s, %(event_date)s, %(title)s, %(url)s, %(source)s,
             %(language)s, %(sector_tags)s, %(body_excerpt)s, %(observed_at)s)
        ON CONFLICT (article_id) DO NOTHING
    """
    return _executemany(sql, rows)
