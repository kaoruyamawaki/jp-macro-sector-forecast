"""
立花証券e支店API ログイン(公開鍵認証。handoff-summary.md 7-3節)

現行API v4r9 の公式サンプル(e-shiten-jp/e_api_login_pubkey.py、2026-06-25更新)
に合わせた認証ID(sAuthId)+ RSA秘密鍵によるログイン。応答の仮想URL群は
RSAで暗号化されて返るため、秘密鍵(PKCS1_OAEP + SHA-256)で復号してから
.auth/ に保存する。復号後のファイル形式は従来と同じなので、読み手の
tachibana_prices.py に変更は不要。

【認証ファイルの置き場】.env の TACHIBANA_AUTH_DIR が指すディレクトリ
(リポジトリ外)。秘密鍵は発注権限を持つため、.gitignore(git add しか
防げない)や OneDrive 同期の及ぶ場所に置かない。この設計を変えないこと。

【電話認証について(推定・未検証)】公式ログインサンプルに電話認証の処理は
無く、電話認証は認証ID・秘密鍵の発行時(初回セットアップ)の手順と考えられる。
そのため従来コメントにあった「電話認証から1〜3分以内」の時間制約は日次ログイン
には掛からない見込みだが、起動は引き続き軽く保つ(DB・repository層を読み込ま
ない。取得本体は tachibana_prices.py に分離)。

成功するとログイン応答(復号済み仮想URL群)を .auth/ に保存し、p_no を1に
初期化する。仮想URLは認証情報と同等の秘密。認証ID・鍵・仮想URLは標準出力・
ログ・例外メッセージに一切出さない。セッションは「ログアウト / 同一IDでの
再ログイン / サーバ閉塞(03:30)」のいずれか早い方まで有効(公式FAQ)。

使い方(リポジトリ直下で):
    .venv/Scripts/python.exe -m src.ingest.tachibana_login          # 本番
    .venv/Scripts/python.exe -m src.ingest.tachibana_login --demo   # デモ環境

※本番とデモでは認証ID・鍵が別セット(公式README)。--demo を使う場合は
  TACHIBANA_AUTH_DIR にデモ用のファイル一式を置き換えて実行すること。
"""

import argparse
import base64
import json
import os
import sys
import urllib.parse
from pathlib import Path

# pycryptodomex(Cryptodome.*)。pycryptodome(Crypto.*)とは別パッケージ。
# 公式サンプルと同じ import 構成に合わせる
from Cryptodome.Cipher import PKCS1_OAEP
from Cryptodome.Hash import SHA256
from Cryptodome.PublicKey import RSA
from dotenv import load_dotenv

from .tachibana_session import (
    DEMO_BASE_URL,
    LOGIN_RESPONSE_PATH,
    PROD_BASE_URL,
    call_api,
    save_p_no,
    write_secret_file,
)

# リポジトリ直下の .env を明示パスで読む(src/repository/db.py と同じ流儀)
_ENV_PATH = Path(__file__).resolve().parents[2] / ".env"

# ログイン時の p_no は1固定で初期化する(公式サンプルの流儀)
_LOGIN_P_NO = 1

# 認証ファイル名(公式 e_api_encode_auth.py / セットアップマニュアルの命名)
_AUTH_ID_FILENAME = "e_api_authid.txt"

# 秘密鍵はDER優先: セットアップマニュアルがWindows環境ではDERを使うよう案内
# しているため(本機はWindows)。RSA.import_key() はPEM/DERの両方を受けるので、
# DERが無い環境(公式サンプル既定のPEM運用)でも動くようフォールバックする
_PRIVATE_KEY_FILENAMES = ("e_api_private_key.der", "e_api_private_key.pem")

# ログイン応答のうちRSAで暗号化されて返る仮想URL群。公式 e_api_login_pubkey.py
# の target_url_keys と同一(sUrlEventWebSocket を含む5つ)
_ENCRYPTED_URL_KEYS = (
    "sUrlRequest",
    "sUrlMaster",
    "sUrlPrice",
    "sUrlEvent",
    "sUrlEventWebSocket",
)


def resolve_auth_dir() -> Path:
    """.env の TACHIBANA_AUTH_DIR を返す。未設定ならキー名のみ示して失敗する。"""
    load_dotenv(_ENV_PATH)
    auth_dir = os.environ.get("TACHIBANA_AUTH_DIR")
    if not auth_dir:
        raise RuntimeError(
            ".envにTACHIBANA_AUTH_DIRが設定されていません。"
            "認証ファイル一式を置いたディレクトリの絶対パスを"
            ".envファイルに直接追記してください(チャットには貼らない)。"
        )
    return Path(auth_dir)


def load_auth_files(auth_dir: Path) -> tuple[str, RSA.RsaKey]:
    """認証IDとRSA秘密鍵を読み込む。

    欠損時はファイル名だけを挙げて失敗する(値・鍵の中身は例外にも出さない)。
    認証IDは公式 e_api_encode_auth.py と同じく utf-8-sig で読み BOM を排除する。
    """
    auth_id_path = auth_dir / _AUTH_ID_FILENAME
    if not auth_id_path.exists():
        raise RuntimeError(
            f"認証IDファイルがありません: {_AUTH_ID_FILENAME}"
            "(TACHIBANA_AUTH_DIR 直下に置いてください。"
            "取得手順は docs/TACHIBANA_RUNBOOK.md)"
        )
    auth_id = auth_id_path.read_text(encoding="utf-8-sig").strip()
    if not auth_id:
        raise RuntimeError(f"認証IDファイルが空です: {_AUTH_ID_FILENAME}")

    # 候補を順に「実際に読めるか」まで試す。存在確認だけで確定してはいけない。
    #
    # 【2026-07-31の実測】公式セットアップツールが書き出す e_api_private_key.der は
    # **DERではない**。先頭バイトが 0x4d('M')で、これは DER の SEQUENCE(0x30 0x82)を
    # base64 にしたときの先頭であり、中身は**PEMヘッダを外した素のbase64テキスト**。
    # RSA.import_key() は PEM(アーマー付き)と生DER(バイナリ)は受けるが、
    # アーマー無しのbase64は受けないため ValueError になる。
    # 同じディレクトリの .pem は正常に読める(2048bit・秘密鍵)ので、そちらを使う。
    #
    # 以前はここで最初に存在したファイル(=読めない .der)に確定してしまい、
    # 読める .pem があるのにログインできなかった。「フォールバックする」と
    # docstring に書いてあるのに、実際はしていなかった。
    tried: list[str] = []
    private_key = None
    for name in _PRIVATE_KEY_FILENAMES:
        path = auth_dir / name
        if not path.exists():
            continue
        try:
            private_key = RSA.import_key(path.read_bytes())
        except (ValueError, IndexError, TypeError):
            # ライブラリ例外に鍵データが混ざりうるので握りつぶす。
            # ファイル名だけ控えて次の候補へ進む
            tried.append(name)
            continue
        break

    if private_key is None:
        if tried:
            raise RuntimeError(
                f"秘密鍵ファイルを読み込めませんでした: {' / '.join(tried)}。"
                "PEM形式(-----BEGIN で始まる)か生DER(バイナリ)である必要があります。"
                "公式ツールの .der はアーマー無しbase64のことがあり、その場合は読めません"
                "(docs/TACHIBANA_RUNBOOK.md)。"
            ) from None
        raise RuntimeError(
            "秘密鍵ファイルがありません: "
            f"{' / '.join(_PRIVATE_KEY_FILENAMES)} のいずれかを"
            "TACHIBANA_AUTH_DIR 直下に置いてください。"
        )
    return auth_id, private_key


def build_login_params(auth_id: str) -> dict:
    """CLMAuthLoginRequest の要求項目(p_sd_date は call_api が送信直前に付ける)。

    公式サンプル func_login_auth() と同一構成。sUserId/sPassword は現行方式では
    使わない(認証は sAuthId + 応答復号に必要な秘密鍵の所持で成立する)。
    """
    return {
        "p_no": str(_LOGIN_P_NO),
        "sCLMID": "CLMAuthLoginRequest",
        "sAuthId": auth_id,
        "sJsonOfmt": "5",  # 公式サンプル既定。サポート問い合わせ時も'5'指定
    }


def decrypt_virtual_url(encoded: str, private_key: RSA.RsaKey) -> str:
    """暗号化されて返った仮想URLを秘密鍵で復号する。

    公式サンプル decrypt_sUrl() と同一手順:
    前後の引用符・空白を除去 → base64デコード → PKCS1_OAEP(SHA-256)で復号
    → utf-8-sig でデコード(BOM排除)して strip。
    """
    decryptor = PKCS1_OAEP.new(private_key, hashAlgo=SHA256)
    clean_b64data = encoded.strip().replace('"', "")
    try:
        decoded_b64data = base64.b64decode(clean_b64data)
        decrypted_bytes = decryptor.decrypt(decoded_b64data)
        return decrypted_bytes.decode("utf-8-sig").strip()
    except Exception:
        # 仮想URL(復号結果)・暗号文・鍵が例外メッセージへ漏れないよう、
        # ライブラリ例外は種別を問わず付け替える(from None)
        raise RuntimeError(
            "仮想URLの復号に失敗しました。認証IDと秘密鍵の組み合わせが"
            "正しいか(本番用とデモ用の取り違えが典型)確認してください。"
        ) from None


def decrypt_login_response(payload: dict, private_key: RSA.RsaKey) -> dict:
    """ログイン応答中の暗号化仮想URL群を復号した新しい辞書を返す。

    復号対象は _ENCRYPTED_URL_KEYS のみ(公式サンプルと同一)。それ以外の
    項目(口座区分等)は平文のためそのまま残す。応答に無いキーは読み飛ばす。
    """
    result = dict(payload)
    for key in _ENCRYPTED_URL_KEYS:
        if result.get(key):
            result[key] = decrypt_virtual_url(result[key], private_key)
    return result


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="python -m src.ingest.tachibana_login",
        description="立花証券e支店APIに公開鍵認証でログインし、セッションを .auth/ に保存する",
    )
    parser.add_argument("--demo", action="store_true",
                        help="デモ環境に接続する(デモ専用の認証ID・鍵一式が必要)")
    args = parser.parse_args()

    auth_id, private_key = load_auth_files(resolve_auth_dir())
    base = DEMO_BASE_URL if args.demo else PROD_BASE_URL
    login_url = urllib.parse.urljoin(base, "auth/")  # ログインのみ auth/ 配下

    payload = call_api(login_url, build_login_params(auth_id))

    # 判定は公式サンプルと同じ: p_errno と sResultCode がともに0で成功
    p_errno = int(payload.get("p_errno", -1))
    result_code = int(payload.get("sResultCode", -1))
    if p_errno != 0 or result_code != 0:
        # エラーコード類のみ表示する(応答全体には仮想URLが含まれうるため出さない)
        print("ログインに失敗しました。", file=sys.stderr)
        print(f"p_errno: {payload.get('p_errno')} ({payload.get('p_err')})",
              file=sys.stderr)
        print(f"sResultCode: {payload.get('sResultCode')} "
              f"({payload.get('sResultText')})", file=sys.stderr)
        sys.exit(1)

    if not payload.get("sUrlRequest"):
        # 金商法交付書面が未読だと仮想URLが発行されない(公式サンプルの分岐)
        print("契約締結前書面が未読のため仮想URLが発行されませんでした。"
              "標準Web画面にログインして書面を確認してください。", file=sys.stderr)
        sys.exit(1)

    # 暗号化仮想URL群を復号してから保存し、p_no を初期化する。
    # 保存形式は従来どおり(tachibana_prices.py がそのまま読める)。
    # 以後の出力に値は出さない
    decrypted = decrypt_login_response(payload, private_key)
    write_secret_file(LOGIN_RESPONSE_PATH,
                      json.dumps(decrypted, ensure_ascii=False, indent=4))
    save_p_no(_LOGIN_P_NO)
    print("ログイン成功。セッションは ログアウト / 同一IDでの再ログイン / "
          "サーバ閉塞(03:30) のいずれか早い方まで有効。")
    print("続けて日足取得: .venv/Scripts/python.exe -m src.ingest.tachibana_prices ...")


if __name__ == "__main__":
    main()
