"""
TOPIX-17セクター記述のテスト(src/sectors.py、必須条件④)

このテストの主眼は文面の良し悪しではなく、**キーがDBの実値と一致すること**。
`sector_topix17` は JPX の `data_j.xls` 由来で、実測すると
「金融（除く銀行）」だけ**全角括弧**を使っている(handoff-summary.md 2節の
表記は半角)。半角で書いてもPythonは何も言わず、`bge-m3` の検索が
そのセクターだけ常に空になる。エラーが出ない種類の壊れ方なので、
テストで固定する。
"""

import pytest

from src.repository import get_connection
from src.sectors import SECTOR_DESCRIPTIONS

# TOPIX-17 なので17個。増減したら分類自体が変わったということ
EXPECTED_SECTOR_COUNT = 17

# 「厚く書く」の下限。痩せた記述は検索性能を落とすだけでなく、
# 将来のA/Bの対照条件を弱めて誤った結論を出す(9節④)
MIN_DESCRIPTION_CHARS = 150


def test_has_seventeen_sectors():
    assert len(SECTOR_DESCRIPTIONS) == EXPECTED_SECTOR_COUNT


def test_keys_match_stock_master_exactly():
    """キーが raw.stock_master.sector_topix17 の実値と完全一致すること。

    実DBを使う。集合として一致していること(片側でも欠けたら失敗)を見る。
    """
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT DISTINCT sector_topix17 FROM raw.stock_master"
        ).fetchall()
    db_sectors = {r["sector_topix17"] for r in rows}
    if not db_sectors:
        pytest.skip("raw.stock_master が空(python -m src.ingest --source jpx で投入する)")

    described = set(SECTOR_DESCRIPTIONS)
    assert described - db_sectors == set(), "DBに存在しないセクター名が記述にある"
    assert db_sectors - described == set(), "記述が無いセクターがDBにある"


def test_full_width_parenthesis_key_is_used():
    """「金融（除く銀行）」が全角括弧であること。

    半角にすると結合が静かに外れる。設計文書(handoff-summary.md 2節)は
    半角で書かれているので、そこから書き写すと必ず間違える。
    """
    assert "金融（除く銀行）" in SECTOR_DESCRIPTIONS
    assert "金融(除く銀行)" not in SECTOR_DESCRIPTIONS


def test_descriptions_are_thick_enough():
    """どのセクターの記述も痩せていないこと(条件④の主旨)。"""
    thin = {k: len(v) for k, v in SECTOR_DESCRIPTIONS.items()
            if len(v) < MIN_DESCRIPTION_CHARS}
    assert not thin, f"記述が薄いセクター(文字数): {thin}"


def test_descriptions_are_not_duplicated():
    """記述が他セクターの使い回しでないこと(コピペ事故の検出)。"""
    texts = list(SECTOR_DESCRIPTIONS.values())
    assert len(set(texts)) == len(texts), "同一の記述が複数のセクターに使われている"


@pytest.mark.parametrize("sector", sorted(SECTOR_DESCRIPTIONS))
def test_no_placeholder_left(sector):
    """TODO 等の書きかけが残っていないこと。"""
    text = SECTOR_DESCRIPTIONS[sector]
    for marker in ("TODO", "FIXME", "未記入", "後で"):
        assert marker not in text, f"{sector} に {marker} が残っている"
