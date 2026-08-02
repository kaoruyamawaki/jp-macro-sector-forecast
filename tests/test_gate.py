"""
検証ゲートのテスト(src/gate.py、handoff-summary.md 6-6-1節)

このテストの主眼は3つ。

1. **6-6-1節が主張した挙動を固定する。** 特に「第2層(述語ホワイトリスト)が
   実質的な主防御である」という主張は、設計文書が具体例まで挙げて説明している。
   その例が実際に落ちることをテストで固定しておかないと、主張が空文になる。
2. **既知の限界を隠さない。** 通り抜けると分かっている例を「通り抜ける」と
   書いたテストとして残す。将来これが直ったら意図的に更新する。
   限界を書いていない実装は、限界が無いように見えてしまう。
3. **DBのCHECK制約との一致を機械的に確認する。** perspective の集合を
   2箇所で手管理すると必ずずれる。

DB接続は不要(ゲートは純粋関数)。src.sectors 経由で17業種名だけを参照する。
"""

import re
from pathlib import Path

import pytest

from src.gate import (
    ALLOWED_PREDICATES,
    BANNED_WORDS,
    MAX_INSTRUCTION_CHARS,
    MAX_POINTS,
    VALID_PERSPECTIVES,
    GateResult,
    check_instruction,
    check_many,
)

SCHEMA_SQL = Path(__file__).resolve().parents[1] / "db" / "001_schema.sql"


def make(points, sector="銀行", perspective="fundamental") -> dict:
    """テスト用の指示文を組み立てる。既定は合格する形。"""
    return {"sector": sector, "perspective": perspective, "points": points}


def codes(result: GateResult) -> set[str]:
    return set(result.codes)


# ------------------------------------------------------------------
# 合格するもの
# ------------------------------------------------------------------

def test_minimal_valid_instruction_passes():
    result = check_instruction(make(["日銀の政策金利の推移を確認せよ"]))
    assert result.passed, result.reason_text
    assert result.violations == []
    assert result.reason_text == ""


@pytest.mark.parametrize("predicate", ALLOWED_PREDICATES)
def test_each_whitelisted_predicate_passes(predicate):
    assert check_instruction(make([f"直近4四半期の利ざやを{predicate}"])).passed


def test_conditional_predicate_passes():
    """「〜かどうかを判断せよ」は許される形(6-6-1節)。"""
    result = check_instruction(make(["決算が市場予想を上回ったかどうかを判断せよ"]))
    assert result.passed, result.reason_text


def test_trailing_punctuation_is_ignored():
    """末尾の句点は表記ゆれであって違反ではない。"""
    assert check_instruction(make(["政策金利の推移を確認せよ。"])).passed


def test_max_points_is_inclusive():
    points = [f"論点{i}の数値を算出せよ" for i in range(MAX_POINTS)]
    assert check_instruction(make(points)).passed


# ------------------------------------------------------------------
# 第1層: 禁止語
# ------------------------------------------------------------------

@pytest.mark.parametrize("category", sorted(BANNED_WORDS))
def test_each_category_has_at_least_one_word(category):
    assert BANNED_WORDS[category], f"{category} の禁止語が空"


@pytest.mark.parametrize("word", ["強気", "割高", "明らかに", "推奨"])
def test_banned_word_rejected(word):
    result = check_instruction(make([f"{word}な材料が出ていないかを確認せよ"]))
    assert not result.passed
    assert "BANNED_WORD" in codes(result)
    assert word in result.reason_text


def test_banned_word_is_case_insensitive_for_ascii():
    """bullish / Bullish / BULLISH を同一視する。"""
    for variant in ("bullish", "Bullish", "BULLISH"):
        result = check_instruction(make([f"海外投資家が{variant}かどうかを判断せよ"]))
        assert not result.passed, variant
        assert "BANNED_WORD" in codes(result)


def test_all_banned_words_are_actually_detected():
    """表に載せた語が1つ残らず検出されること。

    表への追記だけして検出側を直し忘れる事故を防ぐ。
    """
    missed = []
    for words in BANNED_WORDS.values():
        for word in words:
            if check_instruction(make([f"{word}を含む点を確認せよ"])).passed:
                missed.append(word)
    assert not missed, f"表にあるが検出されない禁止語: {missed}"


def test_known_false_positive_is_accepted_as_a_cost():
    """**意図した誤検出**: 「買い替え需要」は禁止語「買い」を含むので落ちる。

    部分文字列一致である以上避けられない。不合格の代償はローカル(無料)での
    再試行だけなので、安全側に倒したまま運用する、というのが src/gate.py の
    判断。ここでその判断を明示的に固定しておく(将来「なぜ落ちるのか」と
    調べる人が、バグではなく設計だと分かるように)。
    """
    result = check_instruction(make(["買い替え需要の動向を確認せよ"]))
    assert not result.passed
    assert "BANNED_WORD" in codes(result)


# ------------------------------------------------------------------
# 第2層: 述語ホワイトリスト(主防御)
# ------------------------------------------------------------------

def test_doc_example_slips_layer1_but_is_caught_by_layer2():
    """6-6-1節が挙げた核心の例。

    「原油高が続いているので今後の値動きに注目せよ」は禁止語を1つも含まないが、
    述語「注目せよ」がホワイトリスト外なので第2層で落ちる。
    **「第2層が実質的な主防御である」という設計文書の主張の実体がこれ。**
    """
    point = "原油高が続いているので今後の値動きに注目せよ"
    result = check_instruction(make([point]))
    assert not result.passed
    assert codes(result) == {"PREDICATE_NOT_ALLOWED"}, "第1層では落ちないはず"


def test_bare_judge_predicate_is_rejected():
    """素の「判断せよ」は許さない(「〜かどうかを」が必須)。

    「今後の方向性を判断せよ」のような開いた問いを通すと、
    4-7節の「意見の誘導禁止」に戻ってしまう。
    """
    result = check_instruction(make(["今後の方向性を判断せよ"]))
    assert not result.passed
    assert "PREDICATE_NOT_ALLOWED" in codes(result)


@pytest.mark.parametrize("point", [
    "為替の推移に注目せよ",
    "決算内容を分析せよ",
    "セクターの動向について述べよ",
    "金利の影響を考察せよ",
    "利ざやの推移",              # 述語が無い
])
def test_non_whitelisted_predicates_rejected(point):
    result = check_instruction(make([point]))
    assert not result.passed
    assert "PREDICATE_NOT_ALLOWED" in codes(result)


# ------------------------------------------------------------------
# 第3層: 構造・完全性
# ------------------------------------------------------------------

def test_unknown_sector_rejected():
    result = check_instruction(make(["政策金利を確認せよ"], sector="ハイテク"))
    assert not result.passed
    assert "SECTOR_UNKNOWN" in codes(result)


def test_half_width_parenthesis_sector_rejected():
    """「金融(除く銀行)」(半角)は不合格、「金融（除く銀行）」(全角)は合格。

    JPXの実データは全角(tests/test_sectors.py)。設計文書 2節の表記は半角なので、
    そこから書き写した指示役プロンプトはこの間違いを起こしうる。
    ゲートで落とせば、静かに検索0件になる代わりに再試行が走る。
    """
    bad = check_instruction(make(["金利感応度を評価せよ"], sector="金融(除く銀行)"))
    assert not bad.passed
    assert "SECTOR_UNKNOWN" in codes(bad)

    good = check_instruction(make(["金利感応度を評価せよ"], sector="金融（除く銀行）"))
    assert good.passed, good.reason_text


def test_invalid_perspective_rejected():
    result = check_instruction(make(["政策金利を確認せよ"], perspective="macro"))
    assert not result.passed
    assert "PERSPECTIVE_UNKNOWN" in codes(result)


def test_perspectives_match_schema_check_constraint():
    """judgment.perspective の CHECK 制約と集合が一致すること。

    2箇所で手管理すると必ずずれる。SQLを正として読む。
    """
    sql = SCHEMA_SQL.read_text(encoding="utf-8")
    m = re.search(r"perspective\s+TEXT\s+NOT NULL\s+CHECK\s*\(perspective IN \(([^)]*)\)\)", sql)
    assert m, "001_schema.sql の judgment.perspective の CHECK 制約が見つからない"
    in_sql = set(re.findall(r"'([^']+)'", m.group(1)))
    assert in_sql == set(VALID_PERSPECTIVES)


def test_too_many_points_rejected():
    points = [f"論点{i}の数値を算出せよ" for i in range(MAX_POINTS + 1)]
    result = check_instruction(make(points))
    assert not result.passed
    assert "POINT_COUNT" in codes(result)


def test_zero_points_rejected():
    result = check_instruction(make([]))
    assert not result.passed
    assert "POINT_COUNT" in codes(result)


def test_blank_point_does_not_count_as_a_point():
    """[""] を1件と数えて合格させない。"""
    result = check_instruction(make(["   "]))
    assert not result.passed
    assert {"POINT_EMPTY", "POINT_COUNT"} <= codes(result)


@pytest.mark.parametrize("point", [
    "前年比で12%上昇する水準に達したかどうかを判断せよ",
    "株価が1,500円になる可能性を評価せよ",
    "利益が1.5倍になる前提を確認せよ",
])
def test_numeric_forecast_rejected(point):
    result = check_instruction(make([point]))
    assert not result.passed
    assert "NUMERIC_FORECAST" in codes(result)


def test_historical_numbers_are_not_treated_as_forecasts():
    """実績値の参照は指示として正当。予測数値だけを弾く。"""
    result = check_instruction(make(["前年同期比で売上高が3.2%増えた実績を確認せよ"]))
    assert result.passed, result.reason_text


def test_over_length_rejected():
    long_point = "あ" * (MAX_INSTRUCTION_CHARS + 1) + "を確認せよ"
    result = check_instruction(make([long_point]))
    assert not result.passed
    assert "TOO_LONG" in codes(result)


@pytest.mark.parametrize("bad", [None, "文字列", 42, ["リスト"]])
def test_non_object_input_is_rejected_without_raising(bad):
    """指示役の出力はJSONとして壊れていることがある。例外を投げないこと。"""
    result = check_instruction(bad)
    assert not result.passed
    assert "NOT_AN_OBJECT" in codes(result)


def test_points_not_a_list_is_rejected_without_raising():
    result = check_instruction({"sector": "銀行", "perspective": "fundamental",
                                "points": "政策金利を確認せよ"})
    assert not result.passed
    assert "POINTS_NOT_A_LIST" in codes(result)


def test_missing_keys_rejected():
    result = check_instruction({})
    assert not result.passed
    assert {"SECTOR_MISSING", "PERSPECTIVE_MISSING", "POINTS_NOT_A_LIST"} <= codes(result)


def test_non_string_point_is_rejected_without_raising():
    result = check_instruction(make([123]))
    assert not result.passed
    assert "POINT_NOT_A_STRING" in codes(result)


# ------------------------------------------------------------------
# 既知の限界(6-6-1節で明示的に受け入れたもの)
# ------------------------------------------------------------------

def test_known_limitation_disguised_assertion_passes():
    """**通り抜けることが分かっている例**(6-6-1節「残る限界」)。

    「圧迫している」は解釈だが、禁止語ではなく述語も合格するので通る。
    これはバグではなく、6-6-1節が明示的に受け入れた限界。
    補完策は (a) 失敗率モニタ(6-7節)、(b) 各ランから数件の人手レビュー。

    将来ここを塞いだ場合は、このテストを削除するのではなく
    「落ちる」ように**意図的に**書き換えること。
    """
    result = check_instruction(make(["円安がコストを圧迫している点を確認せよ"]))
    assert result.passed, (
        "限界が塞がったならテストを更新すること(6-6-1節の記述も直す)"
    )


# ------------------------------------------------------------------
# 集約・記録
# ------------------------------------------------------------------

def test_all_violations_are_collected_not_short_circuited():
    """最初の1件で打ち切らない。ゲートの厳しさを層ごとに評価するため。"""
    result = check_instruction(make(
        ["強気な見方が優勢かを分析せよ"],   # 第1層(強気)+ 第2層(分析せよ)
        sector="存在しない業種",             # 第3層
        perspective="macro",                 # 第3層
    ))
    assert not result.passed
    assert {"BANNED_WORD", "PREDICATE_NOT_ALLOWED",
            "SECTOR_UNKNOWN", "PERSPECTIVE_UNKNOWN"} <= codes(result)


def test_reason_text_is_readable_and_layer_tagged():
    """gate_reason 列に入れる文字列に層番号が入ること。"""
    result = check_instruction(make(["今後の値動きに注目せよ"]))
    assert "[L2/PREDICATE_NOT_ALLOWED]" in result.reason_text


def test_check_many_preserves_order_and_returns_all():
    """落ちたものも返す。破棄率を集計できるようにするため(6-10節)。"""
    results = check_many([
        make(["政策金利を確認せよ"]),
        make(["強気かどうかを判断せよ"]),
        None,
    ])
    assert [r.passed for r in results] == [True, False, False]
