"""
立花証券e支店API 取得スクリプト(src/ingest/tachibana_*)のテスト

実APIは電話認証が必要で呼べないため、公式サンプル
(e-shiten-jp/e_api_get_histrical_price_daily.py)のドキュメントに載っている
応答電文の例をフィクスチャに埋め込み、電文組み立てとパースを検証する。
核心は (1) p_sd_date の書式とJST(取り違えると30秒制約に即違反)、
(2) xK系=分割調整済みの採用(取り違えると分割で偽の暴落が入る)、
(3) event_date=sDate と observed_at の対応付け(HANDOFF.md ④)。
"""

import base64
import datetime as dt
import json
import re
import urllib.parse
from decimal import Decimal

from Cryptodome.Cipher import PKCS1_OAEP
from Cryptodome.Hash import SHA256
from Cryptodome.PublicKey import RSA

from src.ingest import tachibana_login
from src.ingest.tachibana_login import (
    build_login_params,
    decrypt_login_response,
    decrypt_virtual_url,
    load_auth_files,
    resolve_auth_dir,
)
from src.ingest.tachibana_prices import (
    check_api_error,
    parse_price_history,
    parse_sdate,
    SessionExpired,
)
from src.ingest.tachibana_session import (
    JST,
    build_request_url,
    format_p_sd_date,
    next_p_no,
    read_p_no,
    save_p_no,
)

import pytest

# ------------------------------------------------------------
# p_sd_date: 書式(ミリ秒3桁)とJST
# ------------------------------------------------------------


def test_p_sd_date_format_and_millisecond_padding():
    """書式が YYYY.MM.DD-hh:mm:ss.sss で、ミリ秒が必ず3桁になること。

    microsecond=7000 は素朴に文字列化すると '7' や '7000' になりがち。
    6桁ゼロ埋めの先頭3桁('007')が正しい(公式サンプルと同じ切り出し)。
    """
    now = dt.datetime(2026, 7, 30, 9, 5, 3, 7000, tzinfo=JST)
    assert format_p_sd_date(now) == "2026.07.30-09:05:03.007"
    # 現在時刻(引数なし)でも書式が規定どおりであること
    assert re.fullmatch(r"\d{4}\.\d{2}\.\d{2}-\d{2}:\d{2}:\d{2}\.\d{3}",
                        format_p_sd_date())


def test_p_sd_date_converts_to_jst():
    """UTCの時刻を渡してもJSTへ変換されること。

    UTCのまま整形すると9時間ずれ、サーバ時刻との30秒制約に即座に違反する。
    """
    utc = dt.datetime(2026, 7, 30, 15, 30, 0, 123000, tzinfo=dt.timezone.utc)
    assert format_p_sd_date(utc) == "2026.07.31-00:30:00.123"  # 日付もまたぐ


# ------------------------------------------------------------
# p_no: リクエストごとの増加とファイル永続化
# ------------------------------------------------------------


def test_p_no_increments_and_persists(tmp_path):
    """p_no が1ずつ増え、ファイルへ永続化・復元できること。"""
    path = tmp_path / "p_no.json"
    save_p_no(1, path)              # ログイン時の初期化に相当
    assert read_p_no(path) == 1
    assert next_p_no(path) == 2     # リクエスト1回目
    assert next_p_no(path) == 3     # リクエスト2回目
    # ファイルから復元できる(プロセスを跨いでも連番が続く)
    assert read_p_no(path) == 3
    # 公式サンプルと同じ {"p_no":"N"}(文字列)形式であること
    assert json.loads(path.read_text(encoding="utf-8-sig")) == {"p_no": "3"}


# ------------------------------------------------------------
# URL組み立て: JSONをURLエンコードして付ける独自方式
# ------------------------------------------------------------


def test_request_url_is_raw_json_not_percent_encoded():
    """クエリ部が素のJSONであること(パーセントエンコードしない)。

    公式サンプルの func_make_url_request_from_dic は
        json.dumps(work_dic_req, indent=4, ensure_ascii=False)
    をエンコードせずに ? の後ろへ連結している。両サンプルとも
    func_replace_urlencode を定義しているが呼んでいない(2026-07-31確認)。
    このAPIはクエリ文字列をJSONとして解釈する独自方式なので、
    エンコードするとサーバ側で読めなくなる恐れがある。
    """
    params = {"p_no": "2", "sCLMID": "CLMMfdsGetMarketPriceHistory",
              "sIssueCode": "7203", "sSizyouC": "00", "sJsonOfmt": "5",
              "p_sd_date": "2026.07.30-09:05:03.007"}
    url = build_request_url("https://virtual.example/e_api/", params)
    base, query = url.split("?", 1)
    assert base == "https://virtual.example/e_api/"
    assert "%3A" not in query and "%22" not in query  # エスケープしていない
    assert query.lstrip().startswith("{")             # 素のJSON
    assert json.loads(query) == params                # そのままJSONとして読める


def test_request_url_auth_flag_inserts_auth_path():
    """auth=True でログイン用の 'auth/' が挿入されること(公式と同じ)。"""
    params = {"sCLMID": "CLMAuthLoginRequest"}
    assert build_request_url("https://kabuka.example/e_api_v4r9/", params,
                             auth=True).startswith(
        "https://kabuka.example/e_api_v4r9/auth/?")
    assert build_request_url("https://kabuka.example/e_api_v4r9/", params).startswith(
        "https://kabuka.example/e_api_v4r9/?")


# ------------------------------------------------------------
# 日足応答のパース: 公式ドキュメントの応答例をフィクスチャにする
# ------------------------------------------------------------

# 公式サンプル(e_api_get_histrical_price_daily_pubkey.py)記載の応答電文例。
# 2019-10-09 の行は無調整値(4260等)と分割調整値(532.5等)が食い違っており、
# どちらを採ったかを判別できる。2022-09-29 の行は分割日のみ付く
# pSPUO/pSPUC/pSPUK を含む。
PRICE_HISTORY_RESPONSE = {
    "p_sd_date": "2022.11.22-14:36:41.439",
    "p_no": "2",
    "p_rv_date": "2022.11.22-14:36:41.332",
    "p_errno": "0",
    "p_err": "",
    "sCLMID": "CLMMfdsGetMarketPriceHistory",
    "sIssueCode": "7071",
    "sSizyouC": "00",
    "aCLMMfdsMarketPriceHistory": [
        {"sDate": "20191009",
         "pDOP": "4260", "pDHP": "4450", "pDLP": "4000", "pDPP": "4170",
         "pDV": "1863400",
         "pDOPxK": "532.5", "pDHPxK": "556.25", "pDLPxK": "500",
         "pDPPxK": "521.25", "pDVxK": "14907200"},
        {"sDate": "20220929",
         "pDOP": "2418", "pDHP": "2502", "pDLP": "2380", "pDPP": "2380",
         "pDV": "187300",
         "pDOPxK": "2418", "pDHPxK": "2502", "pDLPxK": "2380",
         "pDPPxK": "2380", "pDVxK": "187300",
         "pSPUK": "0.5", "pSPUO": "1", "pSPUC": "2"},
    ],
}

OBSERVED_AT = dt.date(2026, 7, 31)  # 取得を実行した日(導出値)の想定


def test_price_parse_adopts_split_adjusted_xk_values():
    """無調整値と調整値の両方が入った応答で xK 系が選ばれること。

    取り違えると株式分割のたびに偽の暴落がリターン系列に入る(7-3節)。
    """
    rows = parse_price_history(PRICE_HISTORY_RESPONSE, "7071", OBSERVED_AT)
    first = rows[0]
    assert first["open"] == Decimal("532.5")      # 無調整の 4260 ではない
    assert first["high"] == Decimal("556.25")     # 無調整の 4450 ではない
    assert first["low"] == Decimal("500")         # 無調整の 4000 ではない
    assert first["close"] == Decimal("521.25")    # 無調整の 4170 ではない
    assert first["volume"] == 14907200            # 無調整の 1863400 ではない


def test_price_parse_two_point_schema_mapping():
    """event_date = sDate(立会日)、observed_at = **立会日の翌日**。

    ⚠️ このテストは2026-08-01に反転させた。以前は
    `observed_at == 取得実行日` を要求しており、**壊れた挙動をテストが
    固定してしまっていた**(7-3節 欠落③)。取得実行日を入れると25年分の
    日足が同じ observed_at を持ち、`observed_at <= as_of` を通す読み取りが
    過去のどの週でも0件を返す。156週バックテストが丸ごと動かなくなる。

    立会日ごとに導出するので、取得実行日(OBSERVED_AT)を引数で渡しても
    それは使われない — その点もここで固定しておく。
    """
    rows = parse_price_history(PRICE_HISTORY_RESPONSE, "7071", OBSERVED_AT)
    first = rows[0]
    assert first["symbol"] == "7071"
    assert first["event_date"] == dt.date(2019, 10, 9)
    assert first["observed_at"] == dt.date(2019, 10, 10)
    assert first["event_date"] != first["observed_at"]
    # 全行で observed_at = event_date + 1日(取得実行日は使わない)
    assert all(r["observed_at"] == r["event_date"] + dt.timedelta(days=1) for r in rows)
    assert all(r["observed_at"] != OBSERVED_AT for r in rows)
    # 立会日ごとに異なる observed_at になっていること(全行同じだと
    # 過去の as_of から読めなくなる、というのがこの訂正の要点)
    assert len({r["observed_at"] for r in rows}) == len(rows)


def test_price_parse_turnover_is_always_none():
    """turnover が None であること(このAPIは売買代金を返さない。close×volume で
    埋めない: raw は一次データで派生値の置き場ではない。4-12節)。"""
    rows = parse_price_history(PRICE_HISTORY_RESPONSE, "7071", OBSERVED_AT)
    assert all(r["turnover"] is None for r in rows)


def test_price_parse_split_day_row():
    """分割日のみ付く pSPUO/pSPUC/pSPUK があってもパースできること
    (保存対象はOHLCVのみ)。"""
    rows = parse_price_history(PRICE_HISTORY_RESPONSE, "7071", OBSERVED_AT)
    split_day = rows[1]
    assert split_day["event_date"] == dt.date(2022, 9, 29)
    assert split_day["close"] == Decimal("2380")
    assert set(split_day) == {"symbol", "event_date", "open", "high", "low",
                              "close", "volume", "turnover", "observed_at"}


def test_price_parse_fractional_volume_rounds_to_int():
    """調整後出来高が端数のとき四捨五入でBIGINTに収まること。"""
    payload = {"aCLMMfdsMarketPriceHistory": [
        {"sDate": "20200106", "pDOPxK": "100", "pDHPxK": "110",
         "pDLPxK": "90", "pDPPxK": "105", "pDVxK": "100.5"},
    ]}
    rows = parse_price_history(payload, "9999", OBSERVED_AT)
    assert rows[0]["volume"] == 101  # ROUND_HALF_UP


def test_price_parse_empty_values_become_none():
    """値が空の項目(価格が付かなかった日等)は None になること。"""
    payload = {"aCLMMfdsMarketPriceHistory": [
        {"sDate": "20200106", "pDOPxK": "", "pDHPxK": "",
         "pDLPxK": "", "pDPPxK": "", "pDVxK": ""},
    ]}
    rows = parse_price_history(payload, "9999", OBSERVED_AT)
    assert rows[0]["open"] is None
    assert rows[0]["volume"] is None
    assert rows[0]["event_date"] == dt.date(2020, 1, 6)  # 日付は必須で残る


def test_parse_sdate():
    """sDate('YYYYMMDD')→ datetime.date の変換。"""
    assert parse_sdate("20191009") == dt.date(2019, 10, 9)
    assert parse_sdate("20260101") == dt.date(2026, 1, 1)


# ------------------------------------------------------------
# エラー分類: セッション切れ・時刻ずれで停止すること
# ------------------------------------------------------------


def test_session_invalid_errno_raises_session_expired():
    """p_errno=2(仮想URL無効)で SessionExpired になること。
    無人での再ログイン(電話認証が必要)を試させないための停止経路。"""
    with pytest.raises(SessionExpired):
        check_api_error({"p_errno": "2", "p_err": "仮想URLが有効ではありません"})


def test_time_skew_errno_raises():
    """p_errno=8(サーバ時刻と30秒以上ずれ)で停止し、メッセージが時刻同期を
    案内すること。"""
    with pytest.raises(RuntimeError, match="時刻"):
        check_api_error({"p_errno": "8", "p_err": ""})


def test_normal_errno_passes():
    """p_errno=0 は素通りすること。"""
    check_api_error({"p_errno": "0", "p_err": ""})


# ------------------------------------------------------------
# ログイン電文: 要求項目の組み立て(公開鍵認証。v4r9)
# ------------------------------------------------------------


def test_login_params_structure():
    """CLMAuthLoginRequest の要求項目(公式 e_api_login_pubkey.py と同一構成)。
    p_no は1固定で初期化、p_sd_date は含まない(call_api が送信直前に付ける。
    30秒制約)。旧方式の sUserId/sPassword が紛れ込んでいないこと。"""
    params = build_login_params("AUTH-ID-FOR-TEST")
    assert params["sCLMID"] == "CLMAuthLoginRequest"
    assert params["p_no"] == "1"
    assert params["sAuthId"] == "AUTH-ID-FOR-TEST"
    assert params["sJsonOfmt"] == "5"
    assert "sUserId" not in params
    assert "sPassword" not in params
    assert "p_sd_date" not in params


# ------------------------------------------------------------
# 公開鍵認証: 仮想URLのRSA復号(APIを呼ばずに検証できる核心部)
# 本物の鍵ファイルは絶対に読まない。使い捨て鍵と tmp_path のみ使う。
# ------------------------------------------------------------


@pytest.fixture(scope="module")
def rsa_key():
    """テスト専用の使い捨てRSA鍵(生成が重いのでモジュールで1回だけ)。"""
    return RSA.generate(2048)


@pytest.fixture(scope="module")
def other_rsa_key():
    """鍵不一致・DER優先の検証に使う2本目の使い捨て鍵。"""
    return RSA.generate(2048)


def _encrypt_like_server(plaintext: str, key: RSA.RsaKey) -> str:
    """サーバ側の暗号化を模す: 公開鍵で PKCS1_OAEP(SHA-256) 暗号化 → base64。

    この組み合わせで暗号化したものが実装の復号関数で元に戻れば、
    パディング・ハッシュ・base64 の解釈が公式サンプルと一致している。
    """
    cipher = PKCS1_OAEP.new(key.publickey(), hashAlgo=SHA256)
    return base64.b64encode(cipher.encrypt(plaintext.encode("utf-8"))).decode("ascii")


def test_decrypt_virtual_url_roundtrip(rsa_key):
    """復号のラウンドトリップ: PKCS1_OAEP + SHA-256 + base64 で暗号化した
    偽の仮想URLが元の文字列に戻ること。"""
    url = "https://virtual.example/e_api_v4r9/abCD1234efGH/price/"
    assert decrypt_virtual_url(_encrypt_like_server(url, rsa_key), rsa_key) == url


def test_decrypt_virtual_url_strips_quotes_whitespace_and_bom(rsa_key):
    """公式 decrypt_sUrl() と同じ後始末: base64前後の引用符・空白の除去と、
    復号結果の utf-8-sig デコード(BOM排除)・strip が行われること。"""
    url = "https://virtual.example/e_api_v4r9/request/"
    encoded = _encrypt_like_server("\ufeff" + url + "\n", rsa_key)
    assert decrypt_virtual_url(f'  "{encoded}"  ', rsa_key) == url


def test_decrypt_error_hides_input_on_bad_base64(rsa_key):
    """不正なbase64のとき、例外メッセージに入力(暗号文相当)が含まれないこと。"""
    bad_input = "!!!not-base64@@@"
    with pytest.raises(RuntimeError) as excinfo:
        decrypt_virtual_url(bad_input, rsa_key)
    assert bad_input not in str(excinfo.value)


def test_decrypt_error_hides_secrets_on_wrong_key(rsa_key, other_rsa_key):
    """鍵不一致のとき、例外メッセージに暗号文・平文・鍵素材が含まれないこと。"""
    secret_url = "https://secret.example/e_api_v4r9/leak-canary/"
    encoded = _encrypt_like_server(secret_url, other_rsa_key)  # 別の鍵で暗号化
    with pytest.raises(RuntimeError) as excinfo:
        decrypt_virtual_url(encoded, rsa_key)
    message = str(excinfo.value)
    assert encoded not in message
    assert "leak-canary" not in message
    assert str(rsa_key.n) not in message


def test_decrypt_login_response_decrypts_all_url_keys(rsa_key):
    """公式サンプルと同じ5キー(sUrlEventWebSocket含む)が復号され、
    平文の項目はそのまま残ること。応答に無いキーは読み飛ばすこと。"""
    urls = {
        "sUrlRequest": "https://v.example/req/",
        "sUrlMaster": "https://v.example/master/",
        "sUrlPrice": "https://v.example/price/",
        "sUrlEvent": "https://v.example/event/",
        "sUrlEventWebSocket": "wss://v.example/event-ws/",
    }
    payload = {k: _encrypt_like_server(v, rsa_key) for k, v in urls.items()}
    payload.update({"p_errno": "0", "sResultCode": "0", "sLastLoginDate": "x"})
    del payload["sUrlEventWebSocket"]  # 無いキーが混ざる応答も許容すること

    decrypted = decrypt_login_response(payload, rsa_key)
    for key in ("sUrlRequest", "sUrlMaster", "sUrlPrice", "sUrlEvent"):
        assert decrypted[key] == urls[key]
    assert "sUrlEventWebSocket" not in decrypted
    assert decrypted["p_errno"] == "0"          # 平文項目は無変換
    assert decrypted["sLastLoginDate"] == "x"
    # 元の辞書は書き換えない(暗号化のまま)こと
    assert payload["sUrlPrice"] != urls["sUrlPrice"]


# ------------------------------------------------------------
# 公開鍵認証: 認証ファイルの読み込み(PEM/DER・欠損時のエラー)
# ------------------------------------------------------------


def test_load_auth_files_reads_pem_and_der(tmp_path, rsa_key):
    """テスト内で生成した鍵をPEM・DER両形式で書き出し、どちらも読めること。
    認証IDはBOM付き(utf-8-sig)でも正しく読めること。"""
    for fmt, filename in (("PEM", "e_api_private_key.pem"),
                          ("DER", "e_api_private_key.der")):
        auth_dir = tmp_path / fmt.lower()
        auth_dir.mkdir()
        (auth_dir / "e_api_authid.txt").write_text(
            "TEST-AUTH-ID\n", encoding="utf-8-sig")
        (auth_dir / filename).write_bytes(rsa_key.export_key(format=fmt))
        auth_id, key = load_auth_files(auth_dir)
        assert auth_id == "TEST-AUTH-ID"
        assert key.n == rsa_key.n  # 同じ鍵として読めている


def test_load_auth_files_prefers_der(tmp_path, rsa_key, other_rsa_key):
    """PEMとDERが両方あるときDERが選ばれること(Windows案内に合わせた優先順)。"""
    (tmp_path / "e_api_authid.txt").write_text("TEST-AUTH-ID", encoding="utf-8")
    (tmp_path / "e_api_private_key.der").write_bytes(
        rsa_key.export_key(format="DER"))
    (tmp_path / "e_api_private_key.pem").write_bytes(
        other_rsa_key.export_key(format="PEM"))
    _, key = load_auth_files(tmp_path)
    assert key.n == rsa_key.n       # DER側の鍵
    assert key.n != other_rsa_key.n


def test_resolve_auth_dir_missing_env_names_key_only(monkeypatch, tmp_path):
    """TACHIBANA_AUTH_DIR 未設定のとき、キー名を含む案内で失敗すること。
    (実在の .env を読まないよう _ENV_PATH も差し替える)"""
    monkeypatch.setattr(tachibana_login, "_ENV_PATH", tmp_path / "no.env")
    monkeypatch.delenv("TACHIBANA_AUTH_DIR", raising=False)
    with pytest.raises(RuntimeError, match="TACHIBANA_AUTH_DIR"):
        resolve_auth_dir()


def test_load_auth_files_missing_files_name_files_only(tmp_path):
    """認証ID・秘密鍵の欠損時に、ファイル名だけを挙げて失敗すること。"""
    with pytest.raises(RuntimeError, match="e_api_authid.txt"):
        load_auth_files(tmp_path)  # 空ディレクトリ
    (tmp_path / "e_api_authid.txt").write_text("TEST-AUTH-ID", encoding="utf-8")
    with pytest.raises(RuntimeError, match="e_api_private_key"):
        load_auth_files(tmp_path)  # 鍵だけ無い


def test_load_auth_files_broken_key_hides_content(tmp_path):
    """壊れた鍵ファイルのとき、例外メッセージにファイル内容が含まれないこと。"""
    (tmp_path / "e_api_authid.txt").write_text("TEST-AUTH-ID", encoding="utf-8")
    (tmp_path / "e_api_private_key.der").write_bytes(b"BROKEN-KEY-CONTENT")
    with pytest.raises(RuntimeError) as excinfo:
        load_auth_files(tmp_path)
    assert "BROKEN-KEY-CONTENT" not in str(excinfo.value)
    assert "e_api_private_key.der" in str(excinfo.value)  # 名前は案内する
