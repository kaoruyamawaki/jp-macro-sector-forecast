import { createServerClient } from "@supabase/ssr";
import { cookies } from "next/headers";

/** サーバー側(Server Component / Route Handler / Server Action)の
 *  Supabase クライアント。
 *
 *  **ログイン中のユーザーのセッションで接続する**(service_role ではない)。
 *  そのため RLS がそのまま効き、アプリ側のチェックを1つ書き忘れても
 *  DBが拒否する。service_role キーを使うとこの防壁が消えるので使わない。 */
export async function createClient() {
  const cookieStore = await cookies();

  return createServerClient(
    process.env.NEXT_PUBLIC_SUPABASE_URL!,
    process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY!,
    {
      cookies: {
        getAll() {
          return cookieStore.getAll();
        },
        setAll(cookiesToSet) {
          try {
            cookiesToSet.forEach(({ name, value, options }) =>
              cookieStore.set(name, value, options),
            );
          } catch {
            // Server Component からは Cookie を書けない。
            // セッションの更新は middleware が行うので、ここは無視してよい
          }
        },
      },
    },
  );
}
