"""
立花証券e支店API 共通ヘルパー(handoff-summary.md 7-3節)

ログイン(tachibana_login.py)と日足取得(tachibana_prices.py)で共有する
電文組み立て・p_no管理・セッションファイル入出力。構成は公式サンプル
(e-shiten-jp/e_api_login_pubkey.py 等、v4r9)の流儀に合わせている。

【このAPIの独自方式】リクエストはJSON文字列をクエリとしてURLに付ける。応答は
Shift-JIS で返るため decode("shift-jis") する(公式サンプルと同じ)。

**⚠️ エンコードについて(2026-07-31に実測で決着)**: 公式サンプルの
func_make_url_request_from_dic は `json.dumps(..., indent=4)` を素で連結し、
自前の func_replace_urlencode を一度も呼ばない。ここから当初
「エンコードしてはいけない」と結論したが、**それはソースの見た目の話**だった。
公式は組み立てたURLを requests に渡しており、**requests が requote_uri() で
パーセントエンコードしてから送っている**。つまり電文はエンコード済みである。

urllib.request にはこの自動エンコードが無く、`indent=4` の改行がそのまま残るため
http.client が InvalidURL(control characters)で送信前に落ちる。したがって
**call_api は requests を使う**。build_request_url が生JSONを返すのは公式ソースと
同じ形を保つためで、エンコードはHTTP層の仕事、という分担にしている。

**⚠️ 例外にURLを載せない防御は自前の例外にしか効かない(2026-07-31に実害)**:
当初 call_api は自分が投げる RuntimeError からURLを外していたが、
**送信前に http.client が投げた InvalidURL が例外文字列にURL全体を載せ、
sAuthId がトレースバックに出た**。ライブラリ側の例外は素通しでは危険なので、
call_api は URL を扱う処理全体を包み、**どの層の例外も型名だけに潰して**
投げ直す。`from None` で連鎖も切る(__cause__ 経由で原文が出るため)。

【p_no】リクエストごとに増やす連番。ログインで1に初期化し、以後ファイルに
永続化して1以上ずつ増やす(公式サンプルの file_info_p_no.txt と同じ形式)。

【p_sd_date】送信時刻。JSTの "YYYY.MM.DD-hh:mm:ss.sss"(ミリ秒3桁)。
サーバ時刻から30秒以上ずれるとエラーコード8で拒否される(公式FAQ)ため、
call_api が送信直前に生成し、リトライ時も毎回作り直す。

【セッションの実体】ログイン応答の仮想URL(sUrlPrice等)。認証情報と同等の
秘密なので、ログ・標準出力・例外メッセージに一切出さないこと。有効期限は
「ログアウト / 同一IDでの再ログイン / サーバ閉塞(03:30)」のいずれか早い方
(公式FAQ answer14)。
"""

import datetime as dt
import json
import os
import time
import urllib.parse
from pathlib import Path

import requests

# 接続先(公式サンプル v4r9 に合わせる)。ログインはこの直下の auth/ に送る
PROD_BASE_URL = "https://kabuka.e-shiten.jp/e_api_v4r9/"
DEMO_BASE_URL = "https://demo-kabuka.e-shiten.jp/e_api_v4r9/"

# セッションファイルの置き場(公式サンプルの .auth/ の流儀。.gitignore 済み)
AUTH_DIR = Path(__file__).resolve().parents[2] / ".auth"
LOGIN_RESPONSE_PATH = AUTH_DIR / "tachibana_login_response.json"
P_NO_PATH = AUTH_DIR / "tachibana_p_no.json"

# 公式サンプルは ZoneInfo("Asia/Tokyo")。JSTは夏時間が無いので固定+9で等価
# (edinet.py と同じ流儀。Windows で tzdata に依存しない)
JST = dt.timezone(dt.timedelta(hours=9))

# 通信設定(公式サンプルの値: タイムアウト15秒・3回・5秒間隔)
API_TIMEOUT_SECONDS = 15.0
MAX_RETRY_COUNT = 3
RETRY_INTERVAL_SECONDS = 5


def format_p_sd_date(now: dt.datetime | None = None) -> str:
    """p_sd_date の書式 "YYYY.MM.DD-hh:mm:ss.sss"(JST・ミリ秒3桁)を返す。

    aware な datetime を渡された場合もJSTへ変換してから整形する
    (UTCのまま整形すると9時間ずれて30秒制約に即座に違反するため)。
    """
    if now is None:
        now = dt.datetime.now(JST)
    elif now.tzinfo is not None:
        now = now.astimezone(JST)
    # マイクロ秒(6桁ゼロ埋め)の先頭3桁がミリ秒(公式サンプルと同じ切り出し)
    return f"{now:%Y.%m.%d-%H:%M:%S}.{now.microsecond:06d}"[:23]


def build_request_url(base_url: str, params: dict, *, auth: bool = False) -> str:
    """JSON文字列をそのままURLに付ける(このAPIの独自方式)。

    【URLエンコードしない理由】公式サンプル(e_api_login_pubkey.py /
    e_api_get_histrical_price_daily_pubkey.py)の func_make_url_request_from_dic は

        json_param = json.dumps(work_dic_req, indent=4, ensure_ascii=False)
        return f"{str_url}?{json_param}"

    と、**エンコードせずに素で連結している**。両サンプルとも
    func_replace_urlencode を定義しているが**一度も呼んでいない**(2026-07-31確認)。
    このAPIはクエリ文字列をJSONとしてそのまま解釈する独自方式なので、
    パーセントエンコードするとサーバ側でJSONとして読めない可能性がある。
    実際に動いている公式の挙動に合わせる。

    indent=4 も公式に合わせている(サポートへの問い合わせ時に電文を
    読みやすくするため、と公式コメントにある)。

    auth=True のときは接続先に 'auth/' を挿入する(ログイン時のみ)。
    """
    str_url = urllib.parse.urljoin(base_url, "auth/") if auth else base_url
    json_param = json.dumps(params, indent=4, ensure_ascii=False)
    return f"{str_url}?{json_param}"


def write_secret_file(path: Path, text: str) -> None:
    """親ディレクトリ700・ファイル600で書く(公式サンプルの流儀)。

    Windows の chmod は読み取り専用ビットの制御のみで効果が限定的だが、
    POSIX環境へ持ち出した場合の保険として付けておく。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    path.write_text(text, encoding="utf-8")
    os.chmod(path, 0o600)


def save_p_no(p_no: int, path: Path = P_NO_PATH) -> None:
    """p_no を保存する(公式サンプルと同じ {"p_no":"N"} 形式)。"""
    write_secret_file(path, json.dumps({"p_no": str(p_no)}, indent=4))


def read_p_no(path: Path = P_NO_PATH) -> int:
    return int(json.loads(path.read_text(encoding="utf-8-sig"))["p_no"])


def next_p_no(path: Path = P_NO_PATH) -> int:
    """p_no を1進めて永続化し、その値を返す(リクエストごとに呼ぶ)。"""
    p_no = read_p_no(path) + 1
    save_p_no(p_no, path)
    return p_no


def load_login_response() -> dict:
    """ログイン応答(仮想URL群)を .auth/ から読む。

    無ければ手順を案内して失敗する。呼び出し側もこの中身(仮想URL)を
    出力・ログしないこと。
    """
    if not LOGIN_RESPONSE_PATH.exists():
        raise RuntimeError(
            "ログイン応答ファイルがありません(.auth/)。"
            "tachibana_login を先に実行してください(docs/TACHIBANA_RUNBOOK.md)。"
        )
    return json.loads(LOGIN_RESPONSE_PATH.read_text(encoding="utf-8-sig"))


def call_api(base_url: str, params: dict) -> dict:
    """APIを1回呼び、Shift-JIS応答をパースして辞書で返す。

    - p_sd_date は試行のたびに送信直前で生成する(30秒制約。事前に作らない)
    - 通信エラーは公式サンプルと同じく3回・5秒間隔でリトライする
    - **どの層の例外もURLを持ち出さない**(URLに sAuthId と仮想URLが載るため)
    """
    last_error = ""
    for attempt in range(1, MAX_RETRY_COUNT + 1):
        if attempt > 1:
            time.sleep(RETRY_INTERVAL_SECONDS)
        # URLを触る処理は丸ごとこの try の中に置く。組み立て・送信のどちらで
        # 落ちても例外文字列にURLが載りうるので、外に素通しさせない
        try:
            url = build_request_url(
                base_url, {**params, "p_sd_date": format_p_sd_date()}
            )
            # requests に渡すことで requote_uri() のパーセントエンコードが掛かる
            # (公式サンプルと同じ経路。上のモジュールdocstring参照)
            resp = requests.get(url, timeout=API_TIMEOUT_SECONDS)
        except requests.Timeout:
            last_error = "Timeout"
            continue
        except requests.RequestException as e:
            # 接続系は再試行する。型名だけ残す(str(e) にURLが載る)
            last_error = type(e).__name__
            continue
        except Exception as e:
            # URL組み立て・エンコード段の失敗(InvalidURL 等)。再試行しても
            # 同じ結果になるので即座に止める。**メッセージは型名のみ**
            raise RuntimeError(
                f"立花証券APIのリクエスト組み立てに失敗しました({type(e).__name__})。"
                "電文の内容は秘密を含むため表示しません。"
            ) from None

        if resp.status_code != 200:
            # サーバが応答した失敗はリトライしない(URLは出さない)
            raise RuntimeError(f"立花証券APIエラー HTTP {resp.status_code}") from None
        return json.loads(resp.content.decode("shift-jis", errors="ignore"))

    raise RuntimeError(
        f"立花証券APIへの接続に{MAX_RETRY_COUNT}回失敗しました({last_error})。"
        "ネットワークとサーバ稼働時間(03:30閉塞)を確認してください。"
    )
