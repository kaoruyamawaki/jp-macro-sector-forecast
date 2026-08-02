"""
PostgreSQL接続ヘルパー(handoff-summary.md 4-12節)

接続情報は .env から python-dotenv で読む。キーの「値」はログ・例外メッセージに
一切出さない(不足時はキー名だけを示す)。**接続文字列にはパスワードが含まれるので、
例外に URL を載せないこと**(7-3節 立花証券APIで実際に起こした事故と同じ型)。

【2つの接続方法(2026-08-02、クラウド移行に伴い追加)】
1. `POSTGRES_*` の個別キー — ローカルの Docker(ffp-postgres)用。従来どおり
2. `DATABASE_URL` — Supabase / Neon 等のマネージド PostgreSQL が発行する
   接続文字列。GitHub Actions の secret にもこの形で入れる

**優先されるのは `POSTGRES_*` のほう**(5つ全てが揃っている場合)。
理由は 11-3節の「一度きり/定期実行」の境界そのもので、クラウドには
`price_daily` が直近60週しか無いためである。`DATABASE_URL` を優先すると、
.env にそれを置いた瞬間から**ローカルでの156週バックテストが、エラーを
出さずに空に近い結果を返す**ようになる。「どちらのDBを使うべきか」は
実行している機械が決まれば決まる —— Kaoruさんのマシンには `POSTGRES_*`
があり、GitHub Actions には無い。その差をそのまま判定に使う
(`scripts/sync_to_cloud.py` が両側を区別しているのと同じ考え方)。

ローカルから意図的にクラウドを見たいとき(同期結果の確認など)は
`DB_TARGET=cloud` を指定する。**黙って切り替わることは無い。**

**クラウド接続では TLS が必須。** `DATABASE_URL` に `sslmode` が
含まれていない場合は `require` を補う。psycopg の既定は `prefer` で、
これは平文にフォールバックしうるため明示的に上書きする。
"""

import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

# リポジトリ直下の .env を明示パスで読む(カレントディレクトリに依存させない)
_ENV_PATH = Path(__file__).resolve().parents[2] / ".env"
load_dotenv(_ENV_PATH)

_REQUIRED_KEYS = (
    "POSTGRES_HOST",
    "POSTGRES_PORT",
    "POSTGRES_DB",
    "POSTGRES_USER",
    "POSTGRES_PASSWORD",
)


def _with_sslmode(url: str) -> str:
    """接続文字列に sslmode が無ければ require を足す。

    マネージドPostgreSQLはTLSを要求する。psycopg の既定は `prefer` なので
    平文にフォールバックしうる —— 明示的に require にする。
    """
    if "sslmode=" in url:
        return url
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}sslmode=require"


def _cloud_connection(url: str) -> psycopg.Connection:
    try:
        return psycopg.connect(_with_sslmode(url), row_factory=dict_row)
    except psycopg.Error as e:
        # 接続文字列にはパスワードが入っている。例外にURLを載せない
        raise RuntimeError(
            f"DATABASE_URL での接続に失敗しました({type(e).__name__})。"
            "接続文字列は秘密を含むため表示しません。"
        ) from None


def get_connection() -> psycopg.Connection:
    """PostgreSQL への新規接続を返す(POSTGRES_* 優先、無ければ DATABASE_URL)。

    優先順位の理由はモジュール冒頭を参照。`DB_TARGET=cloud` を指定した
    ときだけ、`POSTGRES_*` が揃っていてもクラウド側へ繋ぐ。

    結果行は dict で受け取る(個人開発でのデバッグしやすさ優先)。
    呼び出し側で `with get_connection() as conn:` として使うと、
    ブロック終了時に commit / 異常時 rollback される(psycopg3 の仕様)。
    """
    url = os.environ.get("DATABASE_URL", "").strip()
    target = os.environ.get("DB_TARGET", "").strip().lower()

    if target == "cloud":
        if not url:
            raise RuntimeError(
                "DB_TARGET=cloud が指定されていますが .env に DATABASE_URL が"
                "ありません。チャットには貼らず、.envファイルに直接追記してください。"
            )
        return _cloud_connection(url)

    missing = [k for k in _REQUIRED_KEYS if not os.environ.get(k)]
    if not missing:
        return psycopg.connect(
            host=os.environ["POSTGRES_HOST"],
            port=os.environ["POSTGRES_PORT"],
            dbname=os.environ["POSTGRES_DB"],
            user=os.environ["POSTGRES_USER"],
            password=os.environ["POSTGRES_PASSWORD"],
            row_factory=dict_row,
        )

    # ローカルの接続情報が揃っていない = GitHub Actions 等のクラウド実行
    if url:
        return _cloud_connection(url)

    raise RuntimeError(
        f".envに{', '.join(missing)}(または DATABASE_URL)が"
        "設定されていません。チャットには貼らず、.envファイルに直接追記してください。"
    )
