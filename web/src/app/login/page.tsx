"use client";

import { useActionState, useState } from "react";
import { login, signup, signInWithGoogle, type AuthState } from "./actions";

const initialState: AuthState = { error: null, notice: null };

export default function LoginPage() {
  const [mode, setMode] = useState<"login" | "signup">("login");
  const action = mode === "login" ? login : signup;
  const [state, formAction, pending] = useActionState(action, initialState);
  const [googleState, googleAction, googlePending] = useActionState(
    signInWithGoogle,
    initialState,
  );

  return (
    <main className="flex min-h-dvh items-center justify-center p-6">
      {/* Google のサインイン画面と同じ、枠だけのカード(影は使わない) */}
      <div className="w-full max-w-[420px] rounded-lg border border-line bg-surface p-8">
        <div className="flex flex-col items-center text-center">
          <svg viewBox="0 0 24 24" className="size-8" aria-hidden="true" fill="none">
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
          <h1 className="mt-4 text-2xl tracking-tight text-ink">
            日本株マクロ市況予測
          </h1>
          <p className="mt-1.5 text-sm text-ink-muted">
            閲覧にはログインと、管理者による承認が必要です。
          </p>
        </div>

        {/* Material のタブ。下線で選択位置を示す */}
        <div className="mt-7 flex border-b border-line">
          {(["login", "signup"] as const).map((m) => (
            <button
              key={m}
              type="button"
              onClick={() => setMode(m)}
              className={`relative flex-1 px-3 pb-3 pt-1 text-sm font-medium transition ${
                mode === m ? "text-brand" : "text-ink-muted hover:text-ink"
              }`}
            >
              {m === "login" ? "ログイン" : "新規登録"}
              {mode === m && (
                <span className="absolute inset-x-0 -bottom-px h-0.5 rounded-full bg-brand" />
              )}
            </button>
          ))}
        </div>

        <form action={googleAction} className="mt-6">
          <button
            type="submit"
            disabled={googlePending}
            className="flex w-full items-center justify-center gap-3 rounded-full border border-line bg-surface px-4 py-2.5 text-sm font-medium text-ink transition hover:bg-chip disabled:opacity-50"
          >
            <svg viewBox="0 0 24 24" className="size-[18px]" aria-hidden="true">
              <path fill="#4285F4" d="M23.5 12.3c0-.8-.1-1.6-.2-2.3H12v4.5h6.4a5.5 5.5 0 0 1-2.4 3.6v3h3.9c2.3-2.1 3.6-5.2 3.6-8.8Z" />
              <path fill="#34A853" d="M12 24c3.2 0 5.9-1.1 7.9-2.9l-3.9-3c-1.1.7-2.4 1.2-4 1.2-3.1 0-5.7-2.1-6.6-4.9H1.4v3.1A12 12 0 0 0 12 24Z" />
              <path fill="#FBBC05" d="M5.4 14.4a7.2 7.2 0 0 1 0-4.6V6.7H1.4a12 12 0 0 0 0 10.8l4-3.1Z" />
              <path fill="#EA4335" d="M12 4.8c1.8 0 3.3.6 4.6 1.8l3.4-3.4A12 12 0 0 0 1.4 6.7l4 3.1C6.3 6.9 8.9 4.8 12 4.8Z" />
            </svg>
            {/* 「ログイン」ではなく「続行」。Supabase の signInWithOAuth は
                未登録なら自動でアカウントを作るため、このボタンは登録も
                兼ねている。タブがログイン側か新規登録側かに関わらず挙動は
                同じで、分けることもできない。「ログイン」と書くと登録が
                起きることを隠すことになる */}
            {googlePending ? "移動中…" : "Google で続行"}
          </button>
        </form>
        {googleState.error && (
          <p role="alert" className="mt-2 text-xs text-bear">
            {googleState.error}
          </p>
        )}

        <div className="my-6 flex items-center gap-3 text-xs text-ink-muted">
          <span className="h-px flex-1 bg-line" />
          または
          <span className="h-px flex-1 bg-line" />
        </div>

        <form action={formAction} className="space-y-4">
          <div>
            <label htmlFor="email" className="block text-xs font-medium text-ink-muted">
              メールアドレス
            </label>
            <input
              id="email"
              name="email"
              type="email"
              autoComplete="email"
              required
              className="mt-1.5 w-full rounded border border-line bg-surface px-3 py-2.5 text-sm text-ink outline-none transition focus:border-brand focus:ring-1 focus:ring-brand"
            />
          </div>

          <div>
            <label htmlFor="password" className="block text-xs font-medium text-ink-muted">
              パスワード
            </label>
            <input
              id="password"
              name="password"
              type="password"
              autoComplete={
                mode === "login" ? "current-password" : "new-password"
              }
              required
              minLength={mode === "signup" ? 12 : undefined}
              className="mt-1.5 w-full rounded border border-line bg-surface px-3 py-2.5 text-sm text-ink outline-none transition focus:border-brand focus:ring-1 focus:ring-brand"
            />
            {mode === "signup" && (
              <p className="mt-1.5 text-xs text-ink-muted">12文字以上</p>
            )}
          </div>

          {/* 新規登録は確認メールを必要とするが、このプロジェクトは
              Supabaseの内蔵SMTP(1時間2通・配信保証なし)を使っている。
              届かないと登録が完了せず、本人には理由が分からない。
              先に伝えて、詰まる前に別の経路へ誘導する */}
          {mode === "signup" && (
            <div className="rounded-lg bg-chip p-3 text-xs leading-relaxed text-ink-muted">
              登録を完了するには確認メールのリンクを開く必要があります。
              このサイトはメール送信数に制限があるため、届かない場合があります。
              その場合は管理者にアカウントの作成を依頼してください。
            </div>
          )}

          {state.error && (
            <p role="alert" className="text-sm text-bear">
              {state.error}
            </p>
          )}
          {state.notice && (
            <p role="status" className="text-sm text-ink-muted">
              {state.notice}
            </p>
          )}

          <button
            type="submit"
            disabled={pending}
            className="w-full rounded-full bg-brand px-4 py-2.5 text-sm font-medium text-white transition hover:brightness-110 disabled:opacity-50 dark:text-[#202124]"
          >
            {pending
              ? "確認中…"
              : mode === "login"
                ? "ログイン"
                : "登録する"}
          </button>
        </form>

        <p className="mt-6 text-center text-xs leading-relaxed text-ink-muted">
          ログインすることで
          <a href="/terms" className="text-brand underline-offset-4 hover:underline">
            利用規約
          </a>
          と
          <a href="/privacy" className="text-brand underline-offset-4 hover:underline">
            プライバシーポリシー
          </a>
          に同意したものとみなされます。
        </p>
      </div>
    </main>
  );
}
