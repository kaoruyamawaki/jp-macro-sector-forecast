"""
リポジトリ層(handoff-summary.md 4-12節、HANDOFF.md ④)

PostgreSQL(ffp-postgres)の raw スキーマへの読み書きを一手に引き受ける。
読み取りは全関数 as_of 必須(ポイントインタイム照会)、書き込みは
append-only 前提の冪等 upsert。詳細は read.py / write.py の冒頭を参照。
"""

from .db import get_connection
from .read import (
    get_financials,
    get_judgments,
    get_macro_series,
    get_news,
    get_prices,
    get_sector_index,
    get_stock_master,
    get_weekly_prediction,
)
from .write import (
    insert_edinet_financial,
    insert_judgment,
    insert_macro_series,
    insert_news_article,
    insert_price_daily,
    insert_sector_index,
    insert_stock_master,
    insert_weekly_prediction,
)

__all__ = [
    "get_connection",
    "get_stock_master",
    "get_prices",
    "get_macro_series",
    "get_financials",
    "get_news",
    "get_sector_index",
    "get_judgments",
    "get_weekly_prediction",
    "insert_stock_master",
    "insert_price_daily",
    "insert_macro_series",
    "insert_edinet_financial",
    "insert_news_article",
    "insert_sector_index",
    "insert_judgment",
    "insert_weekly_prediction",
]
