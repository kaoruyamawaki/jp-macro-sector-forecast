"""
テンプレート版指示役(handoff-summary.md 6-2-5節 ①、2026-08-01実装)

【これは何か】指示役(Thinker)の出力をLLM/ファインチューニングなしで、
決定論的なテンプレートのスロット埋めで生成する。6-2-5節が導いた結論:

    17セクター × 3視点 × 4局面(インベストメントクロック、3節) = 204通り

が指示役の入力空間の全てであり、同じ組の指示文は数値が違うだけで構造は同じに
なる。したがって「閉じた語彙・閉じた構造・創造性の禁止」というLLM抜きの
テンプレートで書ける仕様である。

【この生成器の2つの役割】(6-2-5節の表)
  ① 対照条件そのもの: LoRA学習した指示役と比較する実験の対照群。
     「学習の効果があった」と主張するには比較対象が要る。
  ② 学習が本当に必要かを実測で判定する材料: この生成器が
     `src/gate.py` を高い合格率で通るなら、指示役のファインチューニングは
     過剰である可能性が高い(6-2-5節末尾)。$24〜40払う前にここで確かめる。

【なぜLLMを使わないか】gate.py と同じ理由。生成器自体が有料呼び出しになると
「学習が不要かもしれない」を無料で検証するという目的と矛盾する。

【局面(phase)の扱い】3節の表の局面名をそのままキーにする(短縮しない)。
局面ごとにセクターの強弱が変わるわけではなく、局面判定自体は4-9節末の
決定論的処理(コサイン類似度)が別途行う。ここでの局面の役割は「今どの局面かを
踏まえて確認せよ」という1論点を足すことだけであり、同一(セクター,視点)の
指示文が局面間で構造ごと変わるわけではない(6-2-5節が言う「数値が違うだけ」
の"数値"に相当するのがこの局面名)。

【視点ごとに参照するデータ源】4-9節の3視点は同じ論点構造を異なる一次データに
向けたものである。テンプレートもそれぞれ別の一次データ(実装済みモジュール)に
対応させてある:
  fundamental -> raw.edinet_financial(売上高・営業利益・自己資本・株式数)
  technical   -> app_macro_forecast.sector_index 由来の src/indicators.py
                 (モメンタム・移動平均乖離・ボラティリティ・出来高比・相対力)
  sentiment   -> raw.news_article(4-12節のGDELT由来、4-14節の検索・順序付け層)

【意見を書かない、の担保】各論点は src/gate.py の第2層ホワイトリスト述語
(確認せよ/評価せよ/比較せよ/参照せよ/算出せよ/〜かどうかを判断せよ)のいずれかで
終わる。禁止語(BANNED_WORDS)を含む語をテンプレートに使わないことは、
このファイル自体のレビューで担保する(生成後にgateへ通す運用でも二重に守る)。
"""

from __future__ import annotations

from .sectors import SECTOR_DESCRIPTIONS

# 3節の表の局面名をそのまま使う(短縮すると4-9節末で予定されている
# 局面判定モジュールとの突き合わせでズレる余地ができるため)。
INVESTMENT_CLOCK_PHASES: tuple[str, ...] = (
    "リフレ(回復初期)",
    "回復(拡張)",
    "過熱",
    "スタグフレーション(後退)",
)

VALID_PERSPECTIVES: tuple[str, ...] = ("fundamental", "technical", "sentiment")

# セクターごとの主要マクロ感応要因。src/sectors.py の SECTOR_DESCRIPTIONS が
# 既に散文で書いている「マクロ感応度」を、テンプレートに差し込める短い名詞句に
# したもの(二重管理を避けるため、内容は sectors.py の記述から抜き出したもので
# 独自の判断は加えていない)。gate.py の禁止語(BANNED_WORDS)を含まないことを
# 手で確認済み。
SECTOR_MACRO_DRIVER: dict[str, str] = {
    "食品": "為替(輸入原材料コスト)",
    "エネルギー資源": "原油価格",
    "建設・資材": "資材価格・金利",
    "素材・化学": "原油価格・中国需要",
    "医薬品": "薬価改定",
    "自動車・輸送機": "為替",
    "鉄鋼・非鉄": "資源価格・中国需要",
    "機械": "設備投資動向",
    "電機・精密": "半導体サイクル・為替",
    "情報通信・サービスその他": "生成AI・クラウド投資動向",
    "電力・ガス": "燃料価格・金利",
    "運輸・物流": "燃料価格・海運市況",
    "商社・卸売": "資源価格・為替",
    "小売": "個人消費・実質賃金",
    "銀行": "政策金利",
    "金融（除く銀行）": "株式市況・金利",
    "不動産": "長期金利",
}

assert set(SECTOR_MACRO_DRIVER) == set(SECTOR_DESCRIPTIONS), (
    "SECTOR_MACRO_DRIVER が SECTOR_DESCRIPTIONS の17セクターと一致しない"
    "(tests/test_sectors.py・src/gate.py と同じ罠に注意)"
)


def _fundamental_points(sector: str, driver: str, phase: str) -> list[str]:
    return [
        f"{sector}の直近の開示における売上高と営業利益の前年同期比を確認せよ",
        f"{driver}が{sector}の業績に与える影響を評価せよ",
        "自己資本と発行済株式数(自己株式控除後)の推移を確認せよ",
        f"現在の局面が{phase}であることを踏まえ、{sector}における{driver}の動向を確認せよ",
    ]


def _technical_points(sector: str, driver: str, phase: str) -> list[str]:
    return [
        f"{sector}指数の直近1週・4週・13週・26週のモメンタムを確認せよ",
        "13週移動平均からの乖離とボラティリティを算出せよ",
        "他セクターとの相対力を比較せよ",
        "直近4週の売買代金と過去52週平均の比率を確認せよ",
        f"現在の局面が{phase}であることを踏まえ、{sector}における{driver}の動向を確認せよ",
    ]


def _sentiment_points(sector: str, driver: str, phase: str) -> list[str]:
    return [
        f"{sector}に関連する直近1週間の報道件数と主要な話題を確認せよ",
        f"{driver}に関する報道内容を参照せよ",
        f"現在の局面が{phase}であることを踏まえ、{sector}における{driver}の動向を確認せよ",
    ]


_PERSPECTIVE_BUILDERS = {
    "fundamental": _fundamental_points,
    "technical": _technical_points,
    "sentiment": _sentiment_points,
}


def generate_instruction(sector: str, perspective: str, phase: str) -> dict:
    """1つの(セクター, 視点, 局面)組から指示役の出力1件を生成する。

    戻り値は src/gate.py の check_instruction がそのまま受け取れる形
    ({"sector", "perspective", "points"})。

    引数の妥当性チェックはしない(=不正な組を渡せば不正な dict がそのまま
    返る)。呼び出し側が gate.check_instruction に通す前提であり、この関数
    自体をゲート代わりにはしない(6-6-1節: ゲートは1箇所に一本化する)。
    """
    driver = SECTOR_MACRO_DRIVER.get(sector, "")
    builder = _PERSPECTIVE_BUILDERS.get(perspective)
    if builder is None:
        return {"sector": sector, "perspective": perspective, "points": []}
    return {
        "sector": sector,
        "perspective": perspective,
        "points": builder(sector, driver, phase),
    }


def generate_all_instructions(phase: str) -> list[dict]:
    """指定した局面について、17セクター×3視点=51件の指示をまとめて返す。

    週次サイクル(4-8節)の1週間分、指示役がTier2に配る指示の全体に相当する
    (Tier2側のモデル系統2つは同じ指示を共有するので、指示自体は51件で足りる)。
    """
    return [
        generate_instruction(sector, perspective, phase)
        for sector in sorted(SECTOR_DESCRIPTIONS)
        for perspective in VALID_PERSPECTIVES
    ]


def generate_all_combinations() -> list[dict]:
    """204通り(17×3×4)全ての指示を返す。

    6-2-5節の対照条件そのものを一括で見るための入口。
    `python -m src.director` が合否率を測るときにこれを使う。
    """
    return [
        generate_instruction(sector, perspective, phase)
        for phase in INVESTMENT_CLOCK_PHASES
        for sector in sorted(SECTOR_DESCRIPTIONS)
        for perspective in VALID_PERSPECTIVES
    ]


def main() -> None:
    """204通り全件を src/gate.py に通し、合格率を報告する。

    6-2-5節「①テンプレート生成器を書く: gate.py で合格率を今日測れる」の実行部。
    合格率が高ければ高いほど、指示役のファインチューニング($24〜40)への
    支出根拠が薄くなる。
    """
    from . import gate

    instructions = generate_all_combinations()
    results = gate.check_many(instructions)
    passed = sum(1 for r in results if r.passed)
    total = len(results)
    print(f"生成件数: {total}")
    print(f"合格: {passed} ({passed / total:.1%})")

    if passed < total:
        print("\n--- 不合格の内訳 ---")
        for instr, result in zip(instructions, results):
            if not result.passed:
                print(f"{instr['sector']} / {instr['perspective']}: {result.reason_text}")


if __name__ == "__main__":
    main()
