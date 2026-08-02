"""
EDINET(金融庁)企業財務の取得(handoff-summary.md 7-1節)

【最重要】observed_at の決め方(HANDOFF.md ④の二時点スキーマ)
- observed_at = submitDateTime(EDINETの提出**日時**。JST、分まで保持)。公式に
  付くため GDP/CPI のような改訂問題の工夫が不要(7-1節 理由②)。日付に丸めない
  理由は下記の罠5。
- event_date  = 会計期間末。書類一覧の periodEnd ではなく、type=5 ZIP内の
  CSVファイル名に埋め込まれた期末日を使う(下記の実測理由による)。
- 訂正報告書は上書きせず新しい observed_at の行として追加され、読み取り側の
  DISTINCT ON ... ORDER BY observed_at DESC が as_of 時点の最新版を選ぶ。

【実測で判明した仕様上の罠(2026-07-30)】
1. 四半期報告書(140)は2023年金商法改正で廃止され、2024-04以降は提出されない。
   現行の主軸は有価証券報告書(120)と半期報告書(160)。バックテスト窓の
   2024-03以前には140が存在するため両方に対応する(7-1節の「四半期」前提は
   実態と異なる。設計文書は書き換えず report で報告)。
2. 半期報告書(160)の書類一覧 periodEnd は「半期末」ではなく「事業年度末」
   (実測: 2025-10-01..2026-09-30 の通期を 2026-05-15 に提出)。そのまま
   event_date にすると未来の期末が入り observed_at < event_date が発生する。
3. 訂正報告書(130/150/170)は periodStart/periodEnd が null。
4. 1〜3 すべてで、type=5 ZIP内のCSVファイル名
   jpcrp{様式}-{種別}-001_{EDINETコード}-000_{会計期間末}_{報告}_{提出日}.csv
   の第3要素が正しい会計期間末だった(120/140/160/130 の4種で実測確認)。
   よって event_date は一律この期末日から取る。
5. 原本と訂正報告書が**同じ日に**提出される事例が実在する(APIで実測):
   2026-06-23 secCode 35710 は S100YGQR(有報)10:05 → S100YIBK(訂正有報)15:49。
   期末が同じなので fiscal_period も一致し、observed_at を日付に丸めると主キーが
   衝突して DO NOTHING により**訂正前の誤った値の方が残る**。よって observed_at は
   TIMESTAMPTZ で時刻まで持つ(db/002_edinet_observed_at_timestamptz.sql)。
6. 同一 docID が書類一覧に二重掲載され、しかも新旧で periodEnd が矛盾する例が
   ある(2026-05-15 S100Y3V3)。docID で重複排除する。event_date はCSVファイル名
   由来なのでこの矛盾の影響を受けない。

【CSVの中身(実測)】UTF-16・タブ区切り・全フィールドがダブルクォート囲み。
「当期」の値はコンテキストIDで選ぶ:
  年次: CurrentYearDuration / CurrentYearInstant
  四半期: CurrentYTDDuration(期首からの累計) / CurrentQuarterInstant
  半期: InterimDuration / InterimInstant
サフィックス無しが連結、_NonConsolidatedMember 付きが個別。それ以外の
Member 付き(セグメント・株主資本内訳等)は合計値ではないので除外する。
「連結・個別」列は経営指標等サマリーや IFRS 行で「その他」になるため
判定には使えない(実測)。連結を優先し、無い会社のみ個別を採る。

【株数項目の追加(2026-07-31、7-3節の時価総額加重)】
発行済株式数(issued_shares)・自己株式数(treasury_shares)を追加。
発行済株式数のコンテキストは FilingDateInstant(提出日現在)で、上記の
「当期」ホワイトリストに**含まれない**ため、metric ごとに許容コンテキストを
持つ(METRIC_CONTEXTS)。株数は「単位」列が空(通貨ではない)ため
「株」を補う。「連結・個別」列は株数行で「その他」になる(実測)が、
これも上記のとおり元々判定に使っていないので影響しない。
"""

import datetime as dt
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from decimal import Decimal, InvalidOperation
from pathlib import Path

from dotenv import load_dotenv

from ..repository import insert_edinet_financial

# リポジトリ直下の .env を明示パスで読む(src/repository/db.py と同じ流儀)
_ENV_PATH = Path(__file__).resolve().parents[2] / ".env"
load_dotenv(_ENV_PATH)

_LIST_ENDPOINT = "https://api.edinet-fsa.go.jp/api/v2/documents.json"
_DOC_ENDPOINT = "https://api.edinet-fsa.go.jp/api/v2/documents/"

# ダウンロードしたZIPのキャッシュ。中断・再開のため既存ファイルは再取得しない
# (.gitignore の /data/raw/ で除外済み)
CACHE_DIR = Path(__file__).resolve().parents[2] / "data" / "raw" / "edinet"

# 取得対象の書類種別 → fiscal_period の接頭辞。訂正(130/150/170)は原本と
# 同じ接頭辞にし、同一期末なら同一 fiscal_period になるようにする(これで
# 読み取り側が observed_at の新しい訂正版を選べる)
DOC_TYPE_PREFIX: dict[str, str] = {
    "120": "FY", "130": "FY",  # 有価証券報告書 / 訂正
    "140": "Q", "150": "Q",    # 四半期報告書 / 訂正(2024-03以前のみ存在)
    "160": "H", "170": "H",    # 半期報告書 / 訂正
}

# 抽出項目の候補要素ID(優先順)。実データで確認済みのものを主軸に置く
# (根拠となる実測書類は sprint report 参照)。会計基準で名前空間が変わる:
#   jppfs_cor = 日本基準の財務諸表本表、jpigp_cor = IFRSの本表、
#   jpcrp_cor:...SummaryOfBusinessResults = 主要な経営指標等(最後の受け皿)
METRIC_CANDIDATES: dict[str, list[str]] = {
    "net_sales": [
        "jppfs_cor:NetSales",                       # 日本基準(実測)
        "jpigp_cor:NetSalesIFRS",                   # IFRS(実測: ソニー)
        "jpigp_cor:RevenueIFRS",                    # IFRS売上収益(タクソノミ標準)
        "jppfs_cor:OperatingRevenue1",              # 営業収益の本表(実測: 中部電力)
        "jpcrp_cor:NetSalesSummaryOfBusinessResults",           # サマリー(実測)
        "jpcrp_cor:OperatingRevenue1SummaryOfBusinessResults",  # 営業収益サマリー(実測: 中部電力)
    ],
    "operating_income": [
        "jppfs_cor:OperatingIncome",                # 日本基準(実測)
        "jpigp_cor:OperatingProfitLossIFRS",        # IFRS(実測: ソニー)
        # サマリーに営業利益は無い(経常利益のみ。実測)ため候補もここまで
    ],
    "net_income": [
        "jppfs_cor:ProfitLossAttributableToOwnersOfParent",       # 親会社株主帰属(実測)
        "jpigp_cor:ProfitLossAttributableToOwnersOfParentIFRS",   # IFRS(実測: ソニー)
        "jppfs_cor:ProfitLoss",                                   # 連結が無い会社の個別等(実測)
        "jpigp_cor:ProfitLossIFRS",
        "jpcrp_cor:ProfitLossAttributableToOwnersOfParentSummaryOfBusinessResults",
        "jpcrp_cor:NetIncomeLossSummaryOfBusinessResults",        # 個別サマリー(実測)
    ],
    "equity": [
        # v1の equity は「純資産(非支配持分含む)」で統一する。日本基準の
        # 自己資本(親会社帰属)は単一要素が存在しないため
        "jppfs_cor:NetAssets",                      # 日本基準(実測)
        "jpigp_cor:EquityIFRS",                     # IFRS資本合計(実測: ソニー)
        "jpcrp_cor:NetAssetsSummaryOfBusinessResults",             # サマリー(実測)
        "jpigp_cor:EquityAttributableToOwnersOfParentIFRS",        # 最後の受け皿(親会社帰属)
    ],
    # 発行済株式数・自己株式数(7-3節: 時価総額加重 weight_i(t) の分子)。
    # TOPIXが浮動株時価総額加重なので、終値×発行済株式数は代用品ではなく本来の定義
    "issued_shares": [
        # 「提出日現在」を優先する。observed_at = submitDateTime(提出日時)なので
        # 「その時点で知りえた株数」と値の基準時点が意味的に揃う。
        # 「期末現在」は代替(実測12件では両者同値だったが、提出までの間に
        # 新株発行等があれば AsOfFilingDate の方が observed_at と整合する)
        "jpcrp_cor:NumberOfIssuedSharesAsOfFilingDateIssuedSharesTotalNumberOfSharesEtc",
        "jpcrp_cor:NumberOfIssuedSharesAsOfFiscalYearEndIssuedSharesTotalNumberOfSharesEtc",
    ],
    "treasury_shares": [
        # 素の行が合計(実測: _Row1Member=1,083,700 + _Row2Member=28,700 →
        # 素の行=1,112,400)。内訳の Member 付き行は既存方針どおり除外される
        "jpcrp_cor:TotalNumberOfSharesHeldTreasurySharesEtc",
    ],
}

# 「当期」を指す基底コンテキストID(冒頭コメント参照)。これ以外の
# Prior* / CurrentQuarterDuration(単四半期) は採らない
_CURRENT_CONTEXTS = frozenset({
    "CurrentYearDuration", "CurrentYearInstant",      # 年次
    "CurrentYTDDuration", "CurrentQuarterInstant",    # 四半期(フローは累計)
    "InterimDuration", "InterimInstant",              # 半期
})

# 発行済株式数の「提出日現在」コンテキスト(実測: S100SUTC / S100XL3D 等)。
# _CURRENT_CONTEXTS には**含まれない**ため、要素IDを候補に足すだけでは
# エラーにならず静かに0件になる(実測で確認した罠)。metric_key ごとに
# 許容コンテキストを持たせて回避する(下の METRIC_CONTEXTS)
_FILING_DATE_CONTEXTS = frozenset({"FilingDateInstant"})

# metric_key → 許容する基底コンテキスト。載っていない metric は従来どおり
# _CURRENT_CONTEXTS(既存4項目の挙動を変えないための既定)
METRIC_CONTEXTS: dict[str, frozenset[str]] = {
    "issued_shares": _FILING_DATE_CONTEXTS,
    # treasury_shares は書類種別で CurrentQuarterInstant / InterimInstant /
    # CurrentYearInstant と変わる(実測)ので既定の _CURRENT_CONTEXTS でよい
}

# パース時の一次フィルタ用(全 metric の許容コンテキストの和集合)
_ALL_BASE_CONTEXTS = _CURRENT_CONTEXTS | _FILING_DATE_CONTEXTS

# 株数項目は CSV の「単位」列が空になる(通貨ではないため。実測)。空文字は
# 入れない約束なので、要素IDの定義から自明な単位「株」を補う。NULL(単位不明)
# ではなく「株」を選ぶ理由: 単位は不明なのではなく株と確定しており、既存の
# 「円」の行と同様に読み取り側が unit だけで通貨系/株数系を判別できる方がよい
_METRIC_FIXED_UNIT: dict[str, str] = {
    "issued_shares": "株",
    "treasury_shares": "株",
}

_NONCONS_SUFFIX = "_NonConsolidatedMember"

_SLEEP_SECONDS = 1.0  # 公式のレート制限値が未確認のため控えめに空ける

# 既定は狭く直近30日(第5節)。全期間 backfill は --start/--end で明示指定する
DEFAULT_LOOKBACK_DAYS = 30


def _api_key() -> str:
    """EDINET_API_KEY を返す。値はログ・例外に一切出さない(db.py と同じ流儀)。"""
    key = os.environ.get("EDINET_API_KEY")
    if not key:
        raise RuntimeError(
            ".envにEDINET_API_KEYが設定されていません。"
            "チャットには貼らず、.envファイルに直接追記してください。"
        )
    return key


def fetch_document_list(date: dt.date) -> list[dict]:
    """書類一覧API(1日分)を呼ぶ。例外メッセージにURL(=APIキー)を含めない。"""
    url = _LIST_ENDPOINT + "?" + urllib.parse.urlencode({
        "date": date.isoformat(), "type": "2", "Subscription-Key": _api_key(),
    })
    try:
        with urllib.request.urlopen(url, timeout=60) as resp:
            payload = json.load(resp)
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"EDINET 一覧APIエラー HTTP {e.code} (date={date})") from None
    time.sleep(_SLEEP_SECONDS)
    return payload.get("results", [])


def select_documents(results: list[dict]) -> list[dict]:
    """一覧から取得対象を絞る。

    - secCode が None(非上場・投資信託等)はスキップ
    - 対象種別(DOC_TYPE_PREFIX)以外はスキップ
    - csvFlag != '1'(type=5 のCSVが無い)・取下げ済みはスキップ
    - 同一 docID の二重掲載は最初の1件のみ採る(書類情報の訂正時に新旧の
      エントリが両方一覧に残ることがある。2026-05-15 の S100Y3V3 で実測)

    注意(第4節の調査結果): 原本と訂正報告書が同日に提出される例は実在する
    (2026-06-23 S100YGQR/S100YIBK 等)。observed_at が同一になるため、主キーに
    doc_id が無い現行スキーマでは訂正側の行が DO NOTHING で落ちる。スキーマ
    変更の判断は人間に委ねる(write.py の docstring 参照)。
    """
    docs = []
    seen = set()
    for r in results:
        if r.get("docTypeCode") not in DOC_TYPE_PREFIX:
            continue
        if not r.get("secCode"):
            continue
        if r.get("csvFlag") != "1" or r.get("withdrawalStatus") == "1":
            continue
        if r["docID"] in seen:
            continue
        seen.add(r["docID"])
        docs.append(r)
    return docs


def to_symbol(sec_code: str) -> str:
    """5桁 secCode('75120')→ 東証コード('7512')。

    末尾の0を落とすのではなく先頭4文字を取る(130A のような英数字コード対応)。
    """
    return sec_code[:4]


def download_document(doc_id: str) -> Path:
    """type=5(XBRLのCSV変換済みZIP)を取得しキャッシュする。既存なら再取得しない。"""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = CACHE_DIR / f"{doc_id}.zip"
    if path.exists():
        return path
    url = _DOC_ENDPOINT + doc_id + "?" + urllib.parse.urlencode({
        "type": "5", "Subscription-Key": _api_key(),
    })
    try:
        with urllib.request.urlopen(url, timeout=120) as resp:
            data = resp.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"EDINET 書類APIエラー HTTP {e.code} (docID={doc_id})") from None
    path.write_bytes(data)
    time.sleep(_SLEEP_SECONDS)
    return path


def read_financial_csv(zip_path: Path) -> tuple[str, str] | None:
    """ZIPから財務本体CSV(jpcrp*)を選び (ファイル名, デコード済み本文) を返す。

    jpaud* は監査報告書なので使わない(実測)。jpcrp* が複数ある場合は最大の
    ものを採る。無ければ None(呼び出し側で欠損として集計)。
    """
    with zipfile.ZipFile(zip_path) as zf:
        candidates = [
            info for info in zf.infolist()
            if Path(info.filename).name.startswith("jpcrp")
            and info.filename.endswith(".csv")
        ]
        if not candidates:
            return None
        target = max(candidates, key=lambda info: info.file_size)
        # 実測エンコーディングは UTF-16(BOM付き)
        return Path(target.filename).name, zf.read(target).decode("utf-16")


def period_end_from_csv_name(csv_name: str) -> dt.date:
    """CSVファイル名から会計期間末を取る(冒頭コメントの罠2・3の回避策)。

    例: jpcrp030000-asr-001_E03268-000_2026-02-28_01_2026-05-15.csv → 2026-02-28
    """
    return dt.date.fromisoformat(csv_name.split("_")[2])


def parse_metrics(text: str) -> dict[str, tuple[Decimal, str]]:
    """CSV本文から対象項目の値を選ぶ。metric_key → (値, 単位)。

    連結(基底コンテキスト)を全候補で先に探し、無ければ個別
    (_NonConsolidatedMember)にフォールバックする(候補順より連結優先が先。
    個別の日本基準値が連結のIFRS値に勝ってしまわないようにするため)。
    コンテキストは metric ごとの許容セット(METRIC_CONTEXTS)で選ぶ。既存
    4項目は従来どおり「当期」のみ、発行済株式数は FilingDateInstant のみを採る
    (前者に FilingDateInstant の値が混入することはない)。
    値が空・"－"・数値化できない行はスキップ。取れた項目だけ返す。
    """
    # (要素ID, コンテキストID) → (値, 単位)。同一キー重複は先勝ち(実測では同値)
    table: dict[tuple[str, str], tuple[Decimal, str]] = {}
    for line in text.splitlines():
        cells = [c.strip('"') for c in line.split("\t")]
        if len(cells) < 9:
            continue
        element, context, unit, value = cells[0], cells[2], cells[7], cells[8]
        base = context.removesuffix(_NONCONS_SUFFIX)
        if base not in _ALL_BASE_CONTEXTS:
            # _OrdinaryShareMember / _Row1Member 等の Member 付きはここで落ちる
            # (removesuffix は _NonConsolidatedMember しか剥がさないため)。
            # 株数の内訳・重複行の除外もこの既存方針に乗っている
            continue
        if not value or value in ("－", "-"):
            continue
        try:
            decimal_value = Decimal(value)
        except InvalidOperation:
            continue
        table.setdefault((element, context), (decimal_value, unit))

    metrics = {}
    for metric_key, candidates in METRIC_CANDIDATES.items():
        contexts = METRIC_CONTEXTS.get(metric_key, _CURRENT_CONTEXTS)
        for suffix in ("", _NONCONS_SUFFIX):  # 連結 → 個別の順
            found = None
            for element in candidates:
                for base in contexts:
                    found = table.get((element, base + suffix))
                    if found:
                        break
                if found:
                    break
            if found:
                value, unit = found
                # 株数項目は「単位」列が空(通貨ではない)。空文字は入れず
                # 「株」で確定させる(_METRIC_FIXED_UNIT のコメント参照)
                metrics[metric_key] = (value, _METRIC_FIXED_UNIT.get(metric_key, unit))
                break
    return metrics


def fiscal_period_label(doc_type_code: str, period_end: dt.date) -> str:
    """fiscal_period を組み立てる(例: FY2026-02 / Q2023-12 / H2026-03)。

    種別接頭辞+期末年月。訂正報告書は原本と同じラベルになる(DOC_TYPE_PREFIX)。
    """
    return f"{DOC_TYPE_PREFIX[doc_type_code]}{period_end:%Y-%m}"


JST = dt.timezone(dt.timedelta(hours=9))


def parse_submit_datetime(submit_date_time: str) -> dt.datetime:
    """EDINETの submitDateTime('2026-06-23 15:49')を JST 付きの datetime にする。

    タイムゾーンを明示するのが要点。付けないと DB のタイムゾーン(このDockerでは
    UTC)として解釈されて9時間ずれ、日付境界をまたぐ提出で as_of 比較が1日ずれる。
    秒が付く形式('...:49:00')も一応許容する。
    """
    s = submit_date_time.strip()
    fmt = "%Y-%m-%d %H:%M:%S" if s.count(":") == 2 else "%Y-%m-%d %H:%M"
    return dt.datetime.strptime(s, fmt).replace(tzinfo=JST)


def build_rows(doc: dict, period_end: dt.date,
               metrics: dict[str, tuple[Decimal, str]]) -> list[dict]:
    """1書類分を raw.edinet_financial の行形式に変換する。

    - observed_at = submitDateTime(EDINETの提出**日時**。JST)
    - event_date  = 会計期間末(CSVファイル名由来)

    日付だけに丸めてはいけない。原本と訂正報告書が同じ日に提出される事例が
    実在し(2026-06-23 S100YGQR 10:05 → S100YIBK 15:49)、丸めると主キーが
    衝突して DO NOTHING により**訂正前の値の方が残る**(db/002 参照)。
    時刻まで持てば DISTINCT ON ... ORDER BY observed_at DESC が訂正後を選ぶ。
    """
    observed_at = parse_submit_datetime(doc["submitDateTime"])
    fiscal_period = fiscal_period_label(doc["docTypeCode"], period_end)
    return [
        {
            "symbol": to_symbol(doc["secCode"]),
            "doc_id": doc["docID"],
            "fiscal_period": fiscal_period,
            "metric_key": metric_key,
            "value": value,
            "unit": unit,
            "event_date": period_end,
            "observed_at": observed_at,
        }
        for metric_key, (value, unit) in metrics.items()
    ]


def ingest_edinet(
    start: dt.date,
    end: dt.date | None = None,
    *,
    limit: int | None = None,
) -> dict[str, int]:
    """期間内の対象書類を取得して raw.edinet_financial へ追記する。

    一覧APIは1日分ずつしか取れないため日でループする。limit は処理書類数の
    上限(動作確認用)。戻り値は集計(処理書類数・投入行数・項目別件数など)。
    """
    end = end or dt.date.today()
    stats = {
        "docs": 0, "rows_inserted": 0, "no_csv": 0, "bad_zip": 0,
        **{f"metric_{k}": 0 for k in METRIC_CANDIDATES},
    }
    done = False
    day = start
    while day <= end and not done:
        for doc in select_documents(fetch_document_list(day)):
            if limit is not None and stats["docs"] >= limit:
                done = True
                break
            stats["docs"] += 1
            zip_path = download_document(doc["docID"])
            try:
                found = read_financial_csv(zip_path)
            except zipfile.BadZipFile:
                # 中断等での壊れたキャッシュは消して次回再取得に回す
                zip_path.unlink()
                stats["bad_zip"] += 1
                continue
            if found is None:
                stats["no_csv"] += 1
                continue
            csv_name, text = found
            metrics = parse_metrics(text)
            for metric_key in metrics:
                stats[f"metric_{metric_key}"] += 1
            rows = build_rows(doc, period_end_from_csv_name(csv_name), metrics)
            stats["rows_inserted"] += insert_edinet_financial(rows)
        day += dt.timedelta(days=1)
    return stats
