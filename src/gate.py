"""
指示役 → Tier2 の検証ゲート(handoff-summary.md 6-6節・6-6-1節)

【何のためのコードか】指示役はローカル(無料)、Tier2はAPI(有料)である。
指示文が悪いと**悪い入力に金を払う**ことになる。安い側で品質を担保してから
高い側に渡す、という順序を構造として作るのがこのゲート。
不合格ならローカル側で再試行し、合格して初めてTier2のAPIを呼ぶ。

【LLMを使わない】ゲート自身が有料呼び出しになると
「無料で品質を担保する」という存在意義と矛盾する(6-6-1節末尾)。
したがって純粋なルールベースで書く。

【2用途で使い回す】(6-6-1節)
  1. 実運用時の指示役出力の検証
  2. 6-10節のLoRA学習データ(教師=Claude Opus 5 の生成物)のフィルタ
同一コードを両方に使うことで、「学習データの品質基準」と
「実運用の合格基準」が定義上ずれない。**片方だけ直さないこと。**

【3層構成】
  第1層: 禁止語ブラックリスト  … 意見・結論を示唆する語の混入を弾く
  第2層: 述語ホワイトリスト    … **実質的な主防御**(下記)
  第3層: 構造・完全性チェック  … スキーマとしての妥当性

**なぜ第2層が主防御なのか**: 意見を示す表現の集合は無限で、
ブラックリストでは原理的に列挙しきれない。一方、許す文法形を
閉じた集合に限定すれば、表現の自由度そのものを縛れる。
「原油高が続いているので今後の値動きに注目せよ」は第1層をすり抜けるが、
述語が「注目せよ」でホワイトリスト外なので第2層で落ちる。

【既知の限界(6-6-1節、正直に認識しておく)】
「事実の記述に見せた断定」は通り抜ける。例:
「円安がコストを圧迫している点を確認せよ」— 「圧迫している」は解釈であり、
禁止語でもなく、述語は「確認せよ」で合格する。**完全な機械的保証は諦める。**
補完策は (a) 6-7節の失敗率モニタ、(b) 各ランから数件を人手抽出してレビュー。
これは「無いよりはマシ」という水準の一次防御であり、過剰設計はしない。

【違反は全件集める(短絡しない)】最初の違反で return しない。理由は2つ:
  - 指示役への差し戻しが1件ずつになると再試行回数が増える
  - `director_training_sample.gate_reason`(001_schema.sql)に理由を残して
    「ゲートの厳しさ」を後から評価する設計になっている。1件だけ記録すると
    どの層が効いているのか分からなくなる
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.sectors import SECTOR_DESCRIPTIONS

# ------------------------------------------------------------------
# 第1層: 禁止語ブラックリスト(6-6-1節の表をそのまま写したもの)
# ------------------------------------------------------------------
# 1語でも含めば不合格。分類はエラーメッセージに出すためだけのもので、
# 判定上の意味は無い(どの分類でも等しく不合格)。
BANNED_WORDS: dict[str, tuple[str, ...]] = {
    "方向": (
        "強気", "弱気", "上昇する", "下落する", "上向き", "下向き",
        "買い", "売り", "ロング", "ショート", "bullish", "bearish",
    ),
    "評価・優劣": (
        "有望", "割安", "割高", "好調", "不調", "堅調", "軟調",
        "優位", "劣位", "魅力的", "期待できる", "懸念される",
        "追い風", "逆風", "アウトパフォーム", "アンダーパフォーム",
    ),
    "断定・確信": (
        "明らかに", "間違いなく", "確実に", "当然", "圧倒的に", "疑いなく",
    ),
    "推奨": (
        "推奨", "おすすめ", "妙味", "狙い目", "注目すべき銘柄",
    ),
}

# 「bullish」「Bullish」を同一視するため、英語の禁止語だけ小文字化して比較する。
# 日本語には大文字小文字が無いので全体を lower() しても実害は無いが、
# 何をしているかを明示するために英字を含む語だけを別扱いにしている。
_BANNED_ASCII = {w.lower() for words in BANNED_WORDS.values()
                 for w in words if w.isascii()}

# ------------------------------------------------------------------
# 第2層: 述語ホワイトリスト(6-6-1節)
# ------------------------------------------------------------------
# 各論点はこのいずれかで終わらなければならない。
ALLOWED_PREDICATES: tuple[str, ...] = (
    "確認せよ", "評価せよ", "比較せよ", "参照せよ", "算出せよ",
)

# 「〜かどうかを判断せよ」だけは前置きが必須なので別枠。
# 素の「判断せよ」を許すと「今後の方向性を判断せよ」のような
# 開いた問いが通ってしまい、意見の誘導に戻る。
CONDITIONAL_PREDICATE = "かどうかを判断せよ"

# 論点末尾の句点・空白は表記ゆれなので、判定前に落とす。
_TRAILING = "。．.、 \t　"

# ------------------------------------------------------------------
# 第3層: 構造・完全性チェック(6-6-1節)
# ------------------------------------------------------------------
# 4-9節の契約、および 001_schema.sql の judgment.perspective の CHECK 制約と一致させる。
VALID_PERSPECTIVES: frozenset[str] = frozenset({"fundamental", "technical", "sentiment"})

MIN_POINTS = 1
MAX_POINTS = 5
MAX_INSTRUCTION_CHARS = 800

# 予測数値の検出。指示役が予測値を書いた時点で、それは指示ではなく結論である。
# 完全な検出は不可能なので、6-6-1節が例示した2形(「〜%上昇」「〜円になる」)を
# 中心に、素直な言い換えまでを拾う範囲に留める。
_NUMERIC_FORECAST_PATTERNS: tuple[re.Pattern[str], ...] = (
    # 12%上昇 / 3.5 ％ 下落 / 10%増加
    re.compile(r"\d+(?:\.\d+)?\s*[%％]\s*(?:上昇|下落|上振れ|下振れ|増加|減少|伸び)"),
    # 1500円になる / 2,000 円まで上昇 / 800円に達する
    re.compile(r"[\d,]+(?:\.\d+)?\s*円\s*(?:に|まで|へ)?\s*(?:なる|達する|到達|回復|下落|上昇)"),
    # 1.5倍になる
    re.compile(r"\d+(?:\.\d+)?\s*倍\s*(?:に|まで)?\s*(?:なる|達する)"),
)


@dataclass(frozen=True)
class GateViolation:
    """不合格理由1件。

    `code` は集計用の安定した識別子。`director_training_sample.gate_reason` に
    残してゲートの厳しさを層ごとに評価するため、文面ではなくコードで数える。
    文面(`detail`)は指示役への差し戻しメッセージとして人間・LLMが読む。
    """

    layer: int
    code: str
    detail: str

    def __str__(self) -> str:
        return f"[L{self.layer}/{self.code}] {self.detail}"


@dataclass(frozen=True)
class GateResult:
    passed: bool
    violations: list[GateViolation] = field(default_factory=list)

    @property
    def reason_text(self) -> str:
        """`director_training_sample.gate_reason` に入れる文字列。

        合格時は空文字(NULL相当)。DB側は NULL 可なので、
        書き込み側で空文字を None に変換してもよい。
        """
        return "\n".join(str(v) for v in self.violations)

    @property
    def codes(self) -> list[str]:
        """層ごとの発生数を数えるための識別子リスト。"""
        return [v.code for v in self.violations]


def check_instruction(instruction: object) -> GateResult:
    """指示役の出力1件を検証する。

    引数は指示役(ローカルLLM)または教師モデルの生成物なので、
    **dict である保証すら無い。** 例外を投げずに不合格として返す
    (呼び出し側がゲートのために try/except を書かなくて済むようにする)。

    期待する形(4-9節の契約に合わせたフィールド名):
        {"sector": "銀行", "perspective": "fundamental",
         "points": ["...確認せよ", "...評価せよ"]}

    Note:
        `points` というキー名は設計文書が定めていないため、ここで確定させた。
        指示役のプロンプト側と必ず揃えること。
    """
    violations: list[GateViolation] = []

    if not isinstance(instruction, dict):
        return GateResult(False, [GateViolation(
            3, "NOT_AN_OBJECT",
            f"JSONオブジェクトではない(型: {type(instruction).__name__})",
        )])

    sector = instruction.get("sector")
    perspective = instruction.get("perspective")
    points = instruction.get("points")

    # --- 第3層の一部を先に見る ---------------------------------
    # 第1層・第2層は「points が文字列のリストである」ことを前提に書かれている。
    # 前提が崩れたまま走らせると TypeError で落ちるので、先に形を確かめる。
    violations.extend(_check_structure(sector, perspective, points))

    valid_points = [p for p in points if isinstance(p, str) and p.strip()] \
        if isinstance(points, list) else []

    # --- 第1層: 禁止語 -----------------------------------------
    for idx, point in enumerate(valid_points, start=1):
        violations.extend(_check_banned_words(point, idx))

    # --- 第2層: 述語ホワイトリスト -----------------------------
    for idx, point in enumerate(valid_points, start=1):
        violations.extend(_check_predicate(point, idx))

    # --- 第3層の残り: 予測数値・文字数 -------------------------
    for idx, point in enumerate(valid_points, start=1):
        violations.extend(_check_numeric_forecast(point, idx))

    violations.extend(_check_length(sector, perspective, valid_points))

    return GateResult(not violations, violations)


def check_many(instructions: list[object]) -> list[GateResult]:
    """複数件をまとめて検証する(6-10節のLoRA学習データのフィルタ用)。

    合否で分けずに入力と同じ順序で全件返す。破棄した件数と理由を
    集計できるようにするため、落ちたものも呼び出し側に見せる。
    """
    return [check_instruction(x) for x in instructions]


# ------------------------------------------------------------------
# 各層の実装
# ------------------------------------------------------------------

def _check_banned_words(point: str, idx: int) -> list[GateViolation]:
    """第1層。含まれている禁止語をすべて挙げる。

    **既知の誤検出**: 「買い替え需要を確認せよ」は「買い」を含むため落ちる。
    部分文字列一致なので原理的に避けられない。不合格の代償は
    ローカル(無料)での再試行だけなので、安全側に倒したまま運用する。
    誤検出が多すぎて再試行が回らない場合は、その語を外すのではなく
    **指示役のプロンプト側で言い換えさせる**こと(ゲートを緩めない)。
    """
    lowered = point.lower()
    found: list[GateViolation] = []
    for category, words in BANNED_WORDS.items():
        for word in words:
            hit = word.lower() in lowered if word.lower() in _BANNED_ASCII else word in point
            if hit:
                found.append(GateViolation(
                    1, "BANNED_WORD",
                    f"論点{idx}に禁止語「{word}」({category})が含まれる",
                ))
    return found


def _check_predicate(point: str, idx: int) -> list[GateViolation]:
    """第2層。許された述語で終わっていなければ不合格。"""
    body = point.rstrip(_TRAILING)
    if body.endswith(CONDITIONAL_PREDICATE):
        return []
    if any(body.endswith(p) for p in ALLOWED_PREDICATES):
        return []

    allowed = "/".join((*ALLOWED_PREDICATES, f"〜{CONDITIONAL_PREDICATE}"))
    tail = body[-12:] if len(body) > 12 else body
    return [GateViolation(
        2, "PREDICATE_NOT_ALLOWED",
        f"論点{idx}の述語がホワイトリスト外(末尾: 「…{tail}」)。"
        f"許される述語: {allowed}",
    )]


def _check_numeric_forecast(point: str, idx: int) -> list[GateViolation]:
    """第3層。予測数値を含んでいれば不合格。"""
    for pattern in _NUMERIC_FORECAST_PATTERNS:
        m = pattern.search(point)
        if m:
            return [GateViolation(
                3, "NUMERIC_FORECAST",
                f"論点{idx}に予測数値とみられる表現「{m.group()}」が含まれる",
            )]
    return []


def _check_structure(sector: object, perspective: object, points: object) -> list[GateViolation]:
    """第3層。スキーマとしての妥当性。"""
    violations: list[GateViolation] = []

    # セクター名は src/sectors.py のキー(= raw.stock_master.sector_topix17 の実値)と
    # 完全一致であること。ここで別のリストを持つと二重管理になり、
    # 「金融（除く銀行）」の全角括弧のようなズレが再発する(tests/test_sectors.py)。
    if not isinstance(sector, str) or not sector:
        violations.append(GateViolation(3, "SECTOR_MISSING", "sector が空または文字列でない"))
    elif sector not in SECTOR_DESCRIPTIONS:
        violations.append(GateViolation(
            3, "SECTOR_UNKNOWN",
            f"sector「{sector}」がTOPIX-17の17業種に一致しない(全角/半角の差にも注意)",
        ))

    if not isinstance(perspective, str) or not perspective:
        violations.append(GateViolation(3, "PERSPECTIVE_MISSING", "perspective が空または文字列でない"))
    elif perspective not in VALID_PERSPECTIVES:
        violations.append(GateViolation(
            3, "PERSPECTIVE_UNKNOWN",
            f"perspective「{perspective}」が {sorted(VALID_PERSPECTIVES)} のいずれでもない",
        ))

    if not isinstance(points, list):
        violations.append(GateViolation(
            3, "POINTS_NOT_A_LIST",
            f"points がリストでない(型: {type(points).__name__})",
        ))
        return violations

    # 空文字・空白のみ・文字列でない要素は「論点が無い」と同じ扱いにする。
    # 数を数えるより先に弾かないと、[""] が1件として合格してしまう。
    for i, p in enumerate(points, start=1):
        if not isinstance(p, str):
            violations.append(GateViolation(
                3, "POINT_NOT_A_STRING",
                f"論点{i}が文字列でない(型: {type(p).__name__})",
            ))
        elif not p.strip():
            violations.append(GateViolation(3, "POINT_EMPTY", f"論点{i}が空"))

    valid_count = sum(1 for p in points if isinstance(p, str) and p.strip())
    if not (MIN_POINTS <= valid_count <= MAX_POINTS):
        violations.append(GateViolation(
            3, "POINT_COUNT",
            f"論点の個数が {valid_count} 件({MIN_POINTS}〜{MAX_POINTS}件であること)",
        ))

    return violations


def _check_length(sector: object, perspective: object, points: list[str]) -> list[GateViolation]:
    """第3層。指示文全体の文字数上限。

    「指示文全体」は sector・perspective・全論点を連結したものと定義する
    (6-6-1節は上限値のみを定めていて、数え方は決めていないため、ここで確定させた)。
    """
    parts = [x for x in (sector, perspective) if isinstance(x, str)] + points
    total = sum(len(p) for p in parts)
    if total > MAX_INSTRUCTION_CHARS:
        return [GateViolation(
            3, "TOO_LONG",
            f"指示文全体が {total} 字で上限 {MAX_INSTRUCTION_CHARS} 字を超える",
        )]
    return []
