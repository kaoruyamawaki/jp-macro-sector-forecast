// 利用規約とプライバシーポリシーの共通レイアウト。
// この2ページは Google OAuth 同意画面の要件で**一般公開**する必要がある
// (middleware.ts の isPublic で認証を免除している)。
// 金融データ本体には一切触れない静的な文章のみを置くこと。
export function LegalShell({
  title,
  updated,
  children,
}: {
  title: string;
  updated: string;
  children: React.ReactNode;
}) {
  return (
    <main className="mx-auto max-w-2xl p-6">
      <header className="border-b border-neutral-200 pb-4 dark:border-neutral-800">
        <p className="text-sm text-neutral-500">日本株マクロ市況予測</p>
        <h1 className="mt-1 text-xl font-semibold tracking-tight">{title}</h1>
        <p className="mt-2 text-xs text-neutral-500">制定日: {updated}</p>
      </header>
      <div className="prose-sm mt-6 space-y-6 text-sm leading-relaxed [&_h2]:text-base [&_h2]:font-semibold [&_h2]:tracking-tight [&_ul]:list-disc [&_ul]:pl-5 [&_ul]:space-y-1">
        {children}
      </div>
      <footer className="mt-10 border-t border-neutral-200 pt-4 text-xs text-neutral-500 dark:border-neutral-800">
        <a href="/login" className="underline underline-offset-4">ログイン画面へ戻る</a>
        {" ・ "}
        <a href="/terms" className="underline underline-offset-4">利用規約</a>
        {" ・ "}
        <a href="/privacy" className="underline underline-offset-4">プライバシーポリシー</a>
      </footer>
    </main>
  );
}
