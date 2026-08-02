"""
テンプレート版指示役(src/director.py、handoff-summary.md 6-2-5節 ①)のテスト

検証の核心:
1. 204通り(17セクター×3視点×4局面)**全てが src/gate.py を通ること**
   —— これが「対照条件」として成立するための最低条件であり、
   6-2-5節が主張する「学習が不要かもしれない」という仮説の実測根拠になる
2. SECTOR_MACRO_DRIVER のキーが src/sectors.py と完全一致していること
   (tests/test_sectors.py・src/gate.py と同じ罠 = 全角括弧のズレ)
3. 局面名が3節の表と一致していること(4-9節末の局面判定モジュールが
   将来これと突き合わせるので、ここが唯一の正になる)
"""

import pytest

from src.director import (
    INVESTMENT_CLOCK_PHASES,
    SECTOR_MACRO_DRIVER,
    VALID_PERSPECTIVES,
    generate_all_combinations,
    generate_all_instructions,
    generate_instruction,
)
from src.gate import check_instruction
from src.sectors import SECTOR_DESCRIPTIONS


def test_sector_macro_driver_matches_the_seventeen_sectors_exactly():
    assert set(SECTOR_MACRO_DRIVER) == set(SECTOR_DESCRIPTIONS)


def test_full_width_parenthesis_key_is_used():
    assert "金融（除く銀行）" in SECTOR_MACRO_DRIVER
    assert "金融(除く銀行)" not in SECTOR_MACRO_DRIVER


def test_investment_clock_phases_match_section_3_table():
    assert INVESTMENT_CLOCK_PHASES == (
        "リフレ(回復初期)",
        "回復(拡張)",
        "過熱",
        "スタグフレーション(後退)",
    )


@pytest.mark.parametrize("sector", sorted(SECTOR_DESCRIPTIONS))
@pytest.mark.parametrize("perspective", VALID_PERSPECTIVES)
@pytest.mark.parametrize("phase", INVESTMENT_CLOCK_PHASES)
def test_every_combination_passes_the_gate(sector, perspective, phase):
    """204通り全件が src/gate.py に合格すること(6-2-5節の対照条件の核心)。"""
    instruction = generate_instruction(sector, perspective, phase)
    result = check_instruction(instruction)
    assert result.passed, result.reason_text


def test_generate_all_combinations_covers_all_204():
    instructions = generate_all_combinations()
    assert len(instructions) == 17 * 3 * 4

    combos = {(i["sector"], i["perspective"]) for i in instructions}
    # 局面をキーに含めていないのは意図的: 同じ(セクター,視点)は4局面分
    # 重複して現れるはずなので、combosの一意な組は17*3=51件になる
    assert len(combos) == 17 * 3


def test_generate_all_instructions_covers_one_week():
    """1局面ぶん(週次サイクル1回分)は17セクター×3視点=51件。"""
    instructions = generate_all_instructions("過熱")
    assert len(instructions) == 17 * 3
    assert all(i["perspective"] in VALID_PERSPECTIVES for i in instructions)


def test_points_are_non_empty_strings_within_the_count_limit():
    """個々のテンプレート文字列が空でなく、論点数が1〜5件に収まること。

    generate_instruction 自体はゲートを呼ばない設計(ゲートは1箇所に一本化、
    docstring参照)なので、テンプレートの形はここで直接検証する。
    """
    for phase in INVESTMENT_CLOCK_PHASES:
        for sector in SECTOR_DESCRIPTIONS:
            for perspective in VALID_PERSPECTIVES:
                instr = generate_instruction(sector, perspective, phase)
                assert 1 <= len(instr["points"]) <= 5
                for point in instr["points"]:
                    assert isinstance(point, str) and point.strip()


def test_unknown_perspective_yields_empty_points_not_a_crash():
    """未知の視点を渡してもクラッシュしない(呼び出し側がgateで弾く前提)。"""
    instr = generate_instruction("銀行", "unknown", "過熱")
    assert instr["points"] == []
    assert not check_instruction(instr).passed
