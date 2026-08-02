"""クラウドDBの保持窓超過分を削除する(週次ワークフロー専用)。

`.github/workflows/weekly.yml` の「保持窓より古い株価を削除する」ステップから
`python -m scripts.prune_cloud_ci` として呼ぶ。

【なぜ独立したファイルにしたか】以前は `run: python -c "..."` に複数行を
直接書いていたが、2つの理由で2026-08-02の初回実行時に落ちた。

1. `run:` が plain scalar(`|` 無し)だったため、YAMLが複数行を1行に
   折り畳む際に行頭へ空白が1つ紛れ込み、Pythonが `IndentationError` で
   落ちた。
2. 応急処置として `python - <<'PY'`(ヒアドキュメント)に変えたところ、
   今度は `load_dotenv()` が `AssertionError` で落ちた。python-dotenv の
   `find_dotenv()` はコールスタックを遡る実装で、`python -c` / `python -`
   経由の実行では呼び出し元フレームが浅く `frame.f_back` が None になる
   ため。

実ファイルとして `python -m` 経由で実行すれば、通常の呼び出し元フレームを
持つので (2) は起きない。そして (1) は最初から的外れな心配だった ——
`_cloud_connection()` は `os.environ["DATABASE_URL"]` を直接読むので、
CIの `env:` で注入済みの値がそのまま使え、そもそも `load_dotenv()` を
呼ぶ必要が無い。
"""

from scripts.sync_to_cloud import _cloud_connection, prune_cloud


def main() -> None:
    with _cloud_connection() as conn:
        n = prune_cloud(conn, 60)
        print(f"{n:,} 行を削除")


if __name__ == "__main__":
    main()
