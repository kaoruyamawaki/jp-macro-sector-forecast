import { createClient } from "@/lib/supabase/server";
import { SectorRankingChart } from "@/components/SectorRankingChart";
import { SectorIndexChart } from "@/components/SectorIndexChart";
import { JudgmentBreakdown } from "@/components/JudgmentBreakdown";
import { WeekSelector } from "@/components/WeekSelector";
import type { Judgment, SectorIndexPoint, WeeklyPrediction } from "@/lib/types";

// 週次でしか更新されないが、ログイン状態に依存するのでキャッシュしない。
// 「静的配信」ではなくリクエストごとにDBを読む(認証をかけた以上、
// ビルド時に焼き込むと未ログインでも見える成果物ができてしまう)
export const dynamic = "force-dynamic";

export default async function DashboardPage({
  searchParams,
}: {
  searchParams: Promise<{ week?: string }>;
}) {
  const { week } = await searchParams;
  const supabase = await createClient();

  // 【承認済みかを先に見る】これが無いと、未承認ユーザーには
  // 「まだ予測がありません」と出てしまい、承認待ちなのかデータが
  // 無いのか本人にも分からない。RLSは拒否ではなく0行を返すため、
  // 空の結果だけでは両者を区別できない(db/007 の v_my_access)
  const [{ data: access }, { data: auth }] = await Promise.all([
    supabase.from("v_my_access").select("allowed, expires_at").maybeSingle(),
    supabase.auth.getUser(),
  ]);

  if (!access?.allowed) {
    // 「まだ承認されていない」と「期限が切れた」は本人にとって意味が違う。
    // 前者は待てばよく、後者は延長を頼む必要がある(db/008)
    const expired =
      access?.expires_at != null && new Date(access.expires_at) <= new Date();
    return (
      <Shell>
        <div className="rounded-lg border border-line bg-surface p-6">
          <h2 className="text-lg font-medium text-ink">
            {expired ? "閲覧期限が切れています" : "承認待ちです"}
          </h2>
          <p className="mt-2 text-sm leading-relaxed text-ink-muted">
            {expired
              ? `このアカウントの閲覧期限(${formatDate(access!.expires_at!)})が過ぎました。継続して閲覧するには管理者に延長を依頼してください。`
              : "ログインは完了していますが、このアカウントにはまだ閲覧が許可されていません。管理者が許可リストに追加すると表示されます。"}
          </p>
          {auth?.user?.email && (
            <p className="mt-4 text-xs text-ink-muted">
              対象のアドレス:{" "}
              <code className="rounded bg-chip px-1.5 py-0.5">
                {auth.user.email}
              </code>
            </p>
          )}
        </div>
      </Shell>
    );
  }

  const { data: predictions, error } = await supabase
    .from("v_weekly_prediction")
    .select("*")
    .order("week_start", { ascending: false })
    .returns<WeeklyPrediction[]>();

  if (error) {
    return (
      <Shell>
        <div className="rounded-lg border border-line bg-surface p-6">
          <p className="text-sm text-bear">
            データを取得できませんでした: {error.message}
          </p>
        </div>
      </Shell>
    );
  }

  if (!predictions?.length) {
    return (
      <Shell>
        <div className="rounded-lg border border-line bg-surface p-6">
          <p className="text-sm text-ink-muted">
            まだ予測がありません。
            <code className="mx-1 rounded bg-chip px-1.5 py-0.5">
              python -m src.pipeline
            </code>
            を実行してください。
          </p>
        </div>
      </Shell>
    );
  }

  const weeks = predictions.map((p) => p.week_start);
  const current =
    predictions.find((p) => p.week_start === week) ?? predictions[0];

  const [{ data: judgments }, { data: sectorIndex }] = await Promise.all([
    supabase
      .from("v_judgment")
      .select("*")
      .eq("week_start", current.week_start)
      .order("sector")
      .returns<Judgment[]>(),
    supabase
      .from("v_sector_index")
      .select("*")
      .order("week_start")
      .returns<SectorIndexPoint[]>(),
  ]);

  // 見出し直下のサマリ。集約済みのランキングから引くだけで、新しい問い合わせはしない
  const ranked = [...current.sector_ranking].sort((a, b) => b.score - a.score);
  const top = ranked[0];
  const bottom = ranked[ranked.length - 1];

  return (
    <Shell>
      {access.expires_at && (
        <p className="mb-6 rounded-lg bg-chip px-4 py-2.5 text-xs text-ink-muted">
          このアカウントの閲覧期限: {formatDate(access.expires_at)}
          (残り {daysLeft(access.expires_at)} 日)
        </p>
      )}

      {/* Google Finance の銘柄ページ相当。まず結論(局面)を大きく置く */}
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-sm text-ink-muted">{current.week_start} 週</p>
          <h2 className="mt-1 text-[32px] leading-tight tracking-tight text-ink">
            {current.macro_phase ?? "判定材料なし"}
          </h2>
          <p className="mt-1 text-xs text-ink-muted">
            マクロ局面(セクターランキングからの逆引き)
          </p>
        </div>
        <WeekSelector weeks={weeks} current={current.week_start} />
      </div>

      {top && bottom && (
        <div className="mt-6 grid gap-3 sm:grid-cols-3">
          <StatCard label="最も強気" sector={top.sector} score={top.score} />
          <StatCard label="最も弱気" sector={bottom.sector} score={bottom.score} />
          <div className="rounded-lg border border-line bg-surface px-4 py-3">
            <p className="text-xs text-ink-muted">判定数</p>
            <p className="mt-1 text-lg tabular-nums text-ink">
              {judgments?.length ?? 0}
              <span className="ml-1 text-sm text-ink-muted">件</span>
            </p>
            <p className="mt-0.5 text-xs text-ink-muted">
              {ranked.length} セクター
            </p>
          </div>
        </div>
      )}

      <Card
        className="mt-6"
        title="セクター指数の推移"
        hint="時価総額加重(4-12節)。折れ線上にカーソルを合わせると値が出ます。"
      >
        <SectorIndexChart data={sectorIndex ?? []} />
      </Card>

      <Card
        className="mt-6"
        title="セクター横断ランキング"
        hint="対数オッズ重み付き集約スコア(4節)。バーにカーソルを合わせると内訳が出ます。"
      >
        <SectorRankingChart data={current.sector_ranking} />
      </Card>

      {current.narrative_text && (
        <Card className="mt-6" title="総合市況観">
          <p className="whitespace-pre-wrap text-sm leading-relaxed text-ink">
            {current.narrative_text}
          </p>
          {current.narrative_model && (
            <p className="mt-4 text-xs text-ink-muted">
              生成: {current.narrative_model}
            </p>
          )}
        </Card>
      )}

      <Card
        className="mt-6"
        title="判定の内訳"
        hint="Tier2の各判定者(モデル×視点)の出力。集約前の生の見解です。"
      >
        <JudgmentBreakdown judgments={judgments ?? []} />
      </Card>

      <p className="mt-8 text-xs leading-relaxed text-ink-muted">
        個別銘柄の売買判断は出力しません(3-3節)。本サイトは学生プロジェクトの
        研究成果であり、投資助言ではありません。
      </p>
    </Shell>
  );
}

function StatCard({
  label,
  sector,
  score,
}: {
  label: string;
  sector: string;
  score: number;
}) {
  const up = score >= 0;
  return (
    <div className="rounded-lg border border-line bg-surface px-4 py-3">
      <p className="text-xs text-ink-muted">{label}</p>
      <p className="mt-1 truncate text-lg text-ink">{sector}</p>
      <p
        className={`mt-0.5 text-xs font-medium tabular-nums ${
          up ? "text-bull" : "text-bear"
        }`}
      >
        {up ? "▲" : "▼"} {Math.abs(score).toFixed(3)}
      </p>
    </div>
  );
}

function Card({
  title,
  hint,
  className = "",
  children,
}: {
  title?: string;
  hint?: string;
  className?: string;
  children: React.ReactNode;
}) {
  return (
    <section className={`rounded-lg border border-line bg-surface p-5 ${className}`}>
      {title && <h3 className="text-base font-medium text-ink">{title}</h3>}
      {hint && <p className="mt-1 text-xs text-ink-muted">{hint}</p>}
      <div className="mt-4">{children}</div>
    </section>
  );
}

function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString("ja-JP", {
    year: "numeric",
    month: "long",
    day: "numeric",
  });
}

function daysLeft(iso: string): number {
  const ms = new Date(iso).getTime() - Date.now();
  return Math.max(0, Math.ceil(ms / 86_400_000));
}

/** Google Finance のアプリバー。高さ64px、境界は細い罫線1本だけ。 */
function Shell({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-dvh">
      <header className="sticky top-0 z-20 border-b border-line bg-canvas">
        <div className="mx-auto flex h-16 max-w-6xl items-center gap-4 px-4">
          <a href="/dashboard" className="flex items-center gap-2.5">
            <TrendMark />
            <span className="text-[22px] leading-none tracking-tight">
              <span className="text-ink">マクロ市況</span>
              <span className="ml-1.5 text-ink-muted">予測</span>
            </span>
          </a>
          <form action="/auth/signout" method="post" className="ml-auto">
            <button
              type="submit"
              className="rounded-full px-4 py-2 text-sm font-medium text-brand transition hover:bg-chip"
            >
              ログアウト
            </button>
          </form>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-4 pb-16 pt-6">{children}</main>
    </div>
  );
}

function TrendMark() {
  return (
    <svg viewBox="0 0 24 24" className="size-6" aria-hidden="true" fill="none">
      <path
        d="M3 17.5 9 11l4 4 8-8"
        stroke="var(--color-brand)"
        strokeWidth="2.2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path
        d="M16 7h5v5"
        stroke="var(--color-brand)"
        strokeWidth="2.2"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  );
}
