# 日本株マクロ市況予測AI (jp-macro-sector-forecast)

複数のLLM(SLMハーネス)を使い、日本株のマクロ市況・TOPIX-17セクターローテーションを
週次で予測する個人開発システムです。大学の最終課題として開発しました。

**本番稼働中**: https://momechimp.com (閲覧にはログインが必要です)

- 個別銘柄の売買判断は出力しません。投資助言ではなく、分析支援ツールです
- 実売買は行いません。バックテスト上の理論収益(ペーパー収益)のみを扱います

---

## これは何をするシステムか

毎週月曜、以下を自動生成します。

1. **マクロ局面判定** — 景気サイクル(インベストメントクロック)のどのフェーズにいるか
2. **17セクター横断ランキング** — TOPIX-17(東証公式業種分類)の相対的な強弱
3. **総合市況観(ナラティブ)** — 上記の背景を要約した短い解説文

判定は「17セクター × 3つの視点(ファンダメンタル・テクニカル・センチメント) × 2系統のLLM
= 102件の独立判定」を多数決的に集約する方式で行い、単一モデル・単一意見への依存を避けています
(コンドルセ陪審定理・対数オッズ重み付け集約)。

## アーキテクチャ

```
[ブラウザ] → [Vercel: Next.js 15] → Supabase Auth(認証)
                                   ↓
                         [Supabase: PostgreSQL 17]
                    (Row Level Securityで閲覧範囲を制御)
                                   ↑
                  [GitHub Actions: 週次cron]
                  python -m src.pipeline
                  データ取得 → Tier1(非LLM要約) → Tier2(102判定)
                  → 集約 → マクロ局面判定 → ナラティブ生成 → DB書き込み
```

**認証と認可を分離**しています。ログインできることと、データが見えることは別で、
閲覧可否は期限付きの許可リスト + Row Level Securityで判定します(誰でもアカウントは
作れますが、許可されていないと0行しか読めません)。

## 使用サービス・技術

| 分類 | 内容 |
|---|---|
| フロントエンド | Next.js 15 / React 19 / TypeScript / Tailwind CSS v4 / Recharts |
| バックエンド | Python(データパイプライン)、PostgreSQL 17 |
| ホスティング | Vercel(アプリ)、Supabase(DB・Auth)、Cloudflare(DNS) |
| 自動実行 | GitHub Actions(週次cron) |
| LLM(判定・生成) | OpenAI GPT-5.4 Mini、Google Gemini 3.5 Flash-Lite(Tier2判定)、Anthropic Claude Opus 5(ナラティブ生成) |
| データソース | 立花証券 e支店API(株価)、FRED(米マクロ指標)、EDINET API v2(財務諸表)、GDELT Context 2.0(ニュース)、JPX(銘柄・業種マスタ) |

## ディレクトリ構成

```
src/            データパイプライン本体(取得・判定・集約・ナラティブ生成)
  ingest/       各データソースの取得スクリプト
  repository/   DBの読み書き層(as_of引数による時点指定を必須化)
web/            Next.jsアプリ(ダッシュボード・認証)
db/             PostgreSQLのマイグレーションSQL(実行順に採番)
scripts/        クラウドDBへの同期・週次エクスポート等の運用スクリプト
tests/          pytestテスト
preflight/      LLM APIの応答品質・コスト・レート制限の事前検証スクリプト
.github/workflows/  週次自動実行(GitHub Actions)
```

## 設計上のポイント

- **ポイントインタイム制約**: 全レコードが`event_date`(いつ起きたか)と`observed_at`
  (いつ知りえたか)を持ち、`repository`層の全関数が`as_of`を必須引数に取ります。
  バックテストで未来の情報が混入する(ルックアヘッド)ことを構造的に防ぎます
- **判定者の独立性**: 集約前の個別判定同士は情報を共有しません。事実(データ)だけを
  共有し、意見(判定結果)は伝播させません
- **データと解釈の分離**: 数値計算(集約・指数化)は非LLMで行い、改ざん不可能にしています

## ローカルで動かす

```bash
git clone https://github.com/kaoruyamawaki/jp-macro-sector-forecast.git
cd jp-macro-sector-forecast

# Python側(データパイプライン)
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt
cp .env.example .env   # 各APIキーを記入
pytest

# Web側(ダッシュボード)
cd web
npm install
cp .env.local.example .env.local   # Supabaseの接続情報を記入
npm run dev
```

外部APIキー(OpenAI/Gemini/Anthropic/FRED/EDINET/立花証券)がすべて必要なわけではありません。
`tests/`は多くがモック済みで、キーなしでも大部分が実行できます。

## ライセンス

[MIT License](LICENSE)
