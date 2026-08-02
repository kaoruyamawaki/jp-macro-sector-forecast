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
        <div className="rounded-lg border border-amber-300 bg-amber-50 p-5 dark:border-amber-900 dark:bg-amber-950/40">
          <h2 className="text-base font-semibold">
            {expired ? "閲覧期限が切れています" : "承認待ちです"}
          </h2>
          <p className="mt-2 text-sm leading-relaxed">
            {expired
              ? `このアカウントの閲覧期限(${formatDate(access!.expires_at!)})が過ぎました。継続して閲覧するには管理者に延長を依頼してください。`
              : "ログインは完了していますが、このアカウントにはまだ閲覧が許可されていません。管理者が許可リストに追加すると表示されます。"}
          </p>
          {auth?.user?.email && (
            <p className="mt-3 text-xs text-neutral-600 dark:text-neutral-400">
              対象のアドレス: <code>{auth.user.email}</code>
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
        <p className="text-sm text-red-600">
          データを取得できませんでした: {error.message}
        </p>
      </Shell>
    );
  }

  if (!predictions?.length) {
    return (
      <Shell>
        <p className="text-sm text-neutral-500">
          まだ予測がありません。<code>python -m src.pipeline</code> を実行してください。
        </p>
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

  return (
    <Shell>
      {access.expires_at && (
        <p className="mb-5 rounded-md border border-neutral-200 bg-white px-3 py-2 text-xs text-neutral-600 dark:border-neutral-800 dark:bg-neutral-900 dark:text-neutral-400">
          このアカウントの閲覧期限: {formatDate(access.expires_at)}
          (残り {daysLeft(access.expires_at)} 日)
        </p>
      )}

      <div className="flex flex-wrap items-baseline justify-between gap-4">
        <div>
          <h2 className="text-lg font-semibold tracking-tight">
            {current.week_start} 週のマクロ市況観
          </h2>
          <p className="mt-1 text-sm text-neutral-500">
            局面判定:{" "}
            <span className="font-medium text-neutral-900 dark:text-neutral-100">
              {current.macro_phase ?? "判定材料なし"}
            </span>
          </p>
        </div>
        <WeekSelector weeks={weeks} current={current.week_start} />
      </div>

      {current.narrative_text && (
        <section className="mt-6 rounded-lg border border-neutral-200 bg-white p-4 dark:border-neutral-800 dark:bg-neutral-900">
          <h3 className="text-sm font-medium">総合市況観</h3>
          <p className="mt-2 whitespace-pre-wrap text-sm leading-relaxed">
            {current.narrative_text}
          </p>
          {current.narrative_model && (
            <p className="mt-3 text-xs text-neutral-500">
              生成: {current.narrative_model}
            </p>
          )}
        </section>
      )}

      <section className="mt-6 rounded-lg border border-neutral-200 bg-white p-4 dark:border-neutral-800 dark:bg-neutral-900">
        <h3 className="text-sm font-medium">セクター横断ランキング</h3>
        <p className="mt-1 text-xs text-neutral-500">
          対数オッズ重み付き集約スコア(4節)。バーにカーソルを合わせると内訳が出ます。
        </p>
        <div className="mt-4">
          <SectorRankingChart data={current.sector_ranking} />
        </div>
      </section>

      <section className="mt-6 rounded-lg border border-neutral-200 bg-white p-4 dark:border-neutral-800 dark:bg-neutral-900">
        <h3 className="text-sm font-medium">セクター指数の推移</h3>
        <p className="mt-1 text-xs text-neutral-500">
          時価総額加重(4-12節)。折れ線上にカーソルを合わせると値が出ます。
        </p>
        <div className="mt-4">
          <SectorIndexChart data={sectorIndex ?? []} />
        </div>
      </section>

      <section className="mt-6 rounded-lg border border-neutral-200 bg-white p-4 dark:border-neutral-800 dark:bg-neutral-900">
        <h3 className="text-sm font-medium">判定の内訳</h3>
        <p className="mt-1 text-xs text-neutral-500">
          Tier2の各判定者(モデル×視点)の出力。集約前の生の見解です。
        </p>
        <div className="mt-4">
          <JudgmentBreakdown judgments={judgments ?? []} />
        </div>
      </section>

      <p className="mt-8 text-xs text-neutral-500">
        個別銘柄の売買判断は出力しません(3-3節)。本サイトは学生プロジェクトの
        研究成果であり、投資助言ではありません。
      </p>
    </Shell>
  );
}

function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString("ja-JP", {
    year: "numeric", month: "long", day: "numeric",
  });
}

function daysLeft(iso: string): number {
  const ms = new Date(iso).getTime() - Date.now();
  return Math.max(0, Math.ceil(ms / 86_400_000));
}

function Shell({ children }: { children: React.ReactNode }) {
  return (
    <main className="mx-auto max-w-5xl p-6">
      <header className="flex items-center justify-between border-b border-neutral-200 pb-4 dark:border-neutral-800">
        <h1 className="text-base font-semibold tracking-tight">
          日本株マクロ市況予測
        </h1>
        <form action="/auth/signout" method="post">
          <button
            type="submit"
            className="text-sm text-neutral-500 underline-offset-4 hover:underline"
          >
            ログアウト
          </button>
        </form>
      </header>
      <div className="pt-6">{children}</div>
    </main>
  );
}
