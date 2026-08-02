"use server";

import { headers } from "next/headers";
import { revalidatePath } from "next/cache";
import { redirect } from "next/navigation";
import { createClient } from "@/lib/supabase/server";

export type AuthState = { error: string | null; notice: string | null };

/** リクエスト元のオリジン。OAuth の戻り先に使う。
 *  ハードコードすると本番とプレビューで戻り先がずれるため実際の値を見る。 */
async function currentOrigin(): Promise<string> {
  const h = await headers();
  const origin = h.get("origin");
  if (origin) return origin;
  const host = h.get("x-forwarded-host") ?? h.get("host") ?? "localhost:3000";
  const proto = h.get("x-forwarded-proto") ?? "http";
  return `${proto}://${host}`;
}

export async function login(
  _prev: AuthState,
  formData: FormData,
): Promise<AuthState> {
  const email = String(formData.get("email") ?? "");
  const password = String(formData.get("password") ?? "");
  if (!email || !password) {
    return { error: "メールアドレスとパスワードを入力してください。", notice: null };
  }

  const supabase = await createClient();
  const { error } = await supabase.auth.signInWithPassword({ email, password });
  if (error) {
    // 「メールが存在しない」と「パスワードが違う」を区別して返さない。
    // 区別するとアカウントの存在有無を総当たりで調べられる
    return { error: "メールアドレスまたはパスワードが正しくありません。", notice: null };
  }

  revalidatePath("/", "layout");
  redirect("/dashboard");
}

/** 新規登録。
 *
 *  **登録できることと、データが見えることは別。** 閲覧できるのは
 *  `app_macro_forecast.allowed_viewer` に載っているメールだけで、
 *  判定はDB側のRLS(db/007)が行う。したがってこの画面を誰にでも
 *  開放しても、許可されていない人には0行しか返らない。 */
export async function signup(
  _prev: AuthState,
  formData: FormData,
): Promise<AuthState> {
  const email = String(formData.get("email") ?? "");
  const password = String(formData.get("password") ?? "");

  if (!email || !password) {
    return { error: "メールアドレスとパスワードを入力してください。", notice: null };
  }
  // Supabase 側の既定は6文字。ここで先に弾いて、弱いパスワードを作らせない
  if (password.length < 12) {
    return { error: "パスワードは12文字以上にしてください。", notice: null };
  }

  const supabase = await createClient();
  const { error } = await supabase.auth.signUp({
    email,
    password,
    options: { emailRedirectTo: `${await currentOrigin()}/auth/callback` },
  });

  if (error) {
    return { error: "登録できませんでした。時間をおいて試してください。", notice: null };
  }

  // 成功時も「登録済みかどうか」を漏らさない文面にする。
  // 「既に登録されています」と返すとアカウントの存在を調べられる
  return {
    error: null,
    notice:
      "確認メールを送りました。メール内のリンクを開くと登録が完了します。" +
      "閲覧には管理者による承認が別途必要です。",
  };
}

/** Google で続行(ログインと新規登録を兼ねる)。
 *
 *  **ログインと登録は分けられない。** `signInWithOAuth` は、そのGoogle
 *  アカウントが未登録なら自動でアカウントを作ってログインする。Supabase の
 *  OAuth にはこれを「ログインのみ」に制限する設定が無いので、画面側の
 *  タブがログインか新規登録かに関わらず挙動は同じになる。ボタンの表記を
 *  「続行」にしているのはそのため。
 *
 *  **これは「認証」を強くするだけで「認可」は変えない。** Gmailを持つ
 *  誰でもログインできてしまうので、閲覧可否は許可リスト(db/007)で
 *  別に判定する。未許可のアカウントは作成こそされるが0行しか読めず、
 *  ダッシュボードには「承認待ち」だけが表示される。 */
export async function signInWithGoogle(): Promise<AuthState> {
  const supabase = await createClient();
  const { data, error } = await supabase.auth.signInWithOAuth({
    provider: "google",
    options: { redirectTo: `${await currentOrigin()}/auth/callback` },
  });

  if (error || !data?.url) {
    return {
      error:
        "Google での認証は現在利用できません(未設定の可能性があります)。" +
        "メールアドレスでログインしてください。",
      notice: null,
    };
  }
  redirect(data.url);
}
