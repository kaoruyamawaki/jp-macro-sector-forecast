import { createBrowserClient } from "@supabase/ssr";

/** ブラウザ側の Supabase クライアント(ログインフォームなどで使う)。
 *  ここに渡すのは anon キー = 公開鍵で、秘密ではない。
 *  アクセス制御は db/005_web_views_rls.sql の RLS がDB側で行う。 */
export function createClient() {
  return createBrowserClient(
    process.env.NEXT_PUBLIC_SUPABASE_URL!,
    process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY!,
  );
}
