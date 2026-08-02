"""
マクロ時系列・企業財務の取得スクリプト群(handoff-summary.md 4-1節、7節、7-1節)

raw.macro_series / raw.edinet_financial への投入を担う。observed_at の
決め方が全て(HANDOFF.md ④の二時点スキーマ)。詳細は fred.py / jgb.py /
edinet.py の冒頭を参照。CLI からは `python -m src.ingest` で実行する。
"""

from .edinet import ingest_edinet
from .fred import FRED_SERIES, ingest_fred
from .jgb import TENOR_SERIES, ingest_jgb
from .jpx import ingest_jpx

__all__ = [
    "FRED_SERIES",
    "TENOR_SERIES",
    "ingest_edinet",
    "ingest_fred",
    "ingest_jgb",
    "ingest_jpx",
]
