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
      <div className="w-full max-w-sm">
        <h1 className="text-xl font-semibold tracking-tight">
          日本株マクロ市況予測
        </h1>
        <p className="mt-1 text-sm text-neutral-500">
          閲覧にはログインと、管理者による承認が必要です。
        </p>

        <div className="mt-6 flex gap-1 rounded-lg bg-neutral-200/60 p-1 text-sm dark:bg-neutral-800/60">
          {(["login", "signup"] as const).map((m) => (
            <button
              key={m}
              type="button"
              onClick={() => setMode(m)}
              className={`flex-1 rounded-md px-3 py-1.5 transition ${
                mode === m
                  ? "bg-white shadow-sm dark:bg-neutral-950"
                  : "text-neutral-500"
              }`}
            >
              {m === "login" ? "ログイン" : "新規登録"}
            </button>
          ))}
        </div>

        <form action={googleAction} className="mt-5">
          <button
            type="submit"
            disabled={googlePending}
            className="flex w-full items-center justify-center gap-2 rounded-md border border-neutral-300 bg-white px-3 py-2 text-sm font-medium text-neutral-900 disabled:opacity-50 dark:border-neutral-700 dark:bg-neutral-900 dark:text-neutral-100"
          >
            <svg viewBox="0 0 24 24" className="size-4" aria-hidden="true">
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
          <p role="alert" className="mt-2 text-xs text-red-600">
            {googleState.error}
          </p>
        )}

        <div className="my-5 flex items-center gap-3 text-xs text-neutral-400">
          <span className="h-px flex-1 bg-neutral-300 dark:bg-neutral-700" />
          または
          <span className="h-px flex-1 bg-neutral-300 dark:bg-neutral-700" />
        </div>

        <form action={formAction} className="space-y-4">
          <div>
            <label htmlFor="email" className="block text-sm font-medium">
              メールアドレス
            </label>
            <input
              id="email"
              name="email"
              type="email"
              autoComplete="email"
              required
              className="mt-1 w-full rounded-md border border-neutral-300 bg-white px-3 py-2 text-sm outline-none focus:border-neutral-900 dark:border-neutral-700 dark:bg-neutral-900 dark:focus:border-neutral-100"
            />
          </div>

          <div>
            <label htmlFor="password" className="block text-sm font-medium">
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
              className="mt-1 w-full rounded-md border border-neutral-300 bg-white px-3 py-2 text-sm outline-none focus:border-neutral-900 dark:border-neutral-700 dark:bg-neutral-900 dark:focus:border-neutral-100"
            />
            {mode === "signup" && (
              <p className="mt-1 text-xs text-neutral-500">12文字以上</p>
            )}
          </div>

          {/* 新規登録は確認メールを必要とするが、このプロジェクトは
              Supabaseの内蔵SMTP(1時間2通・配信保証なし)を使っている。
              届かないと登録が完了せず、本人には理由が分からない。
              先に伝えて、詰まる前に別の経路へ誘導する */}
          {mode === "signup" && (
            <div className="rounded-md border border-amber-300 bg-amber-50 p-3 text-xs leading-relaxed dark:border-amber-900 dark:bg-amber-950/40">
              登録を完了するには確認メールのリンクを開く必要があります。
              このサイトはメール送信数に制限があるため、届かない場合があります。
              その場合は管理者にアカウントの作成を依頼してください。
            </div>
          )}

          {state.error && (
            <p role="alert" className="text-sm text-red-600">
              {state.error}
            </p>
          )}
          {state.notice && (
            <p role="status" className="text-sm text-neutral-600 dark:text-neutral-400">
              {state.notice}
            </p>
          )}

          <button
            type="submit"
            disabled={pending}
            className="w-full rounded-md bg-neutral-900 px-3 py-2 text-sm font-medium text-white disabled:opacity-50 dark:bg-neutral-100 dark:text-neutral-900"
          >
            {pending
              ? "確認中…"
              : mode === "login"
                ? "ログイン"
                : "登録する"}
          </button>
        </form>

        <p className="mt-6 text-center text-xs text-neutral-500">
          ログインすることで
          <a href="/terms" className="underline underline-offset-4">利用規約</a>
          と
          <a href="/privacy" className="underline underline-offset-4">プライバシーポリシー</a>
          に同意したものとみなされます。
        </p>
      </div>
    </main>
  );
}
