import { NextResponse, type NextRequest } from "next/server";
import { createClient } from "@/lib/supabase/server";

// POST のみ受ける。GET でログアウトできると、外部サイトに埋め込まれた
// 画像URL等で意図せずログアウトさせられる(CSRF の一種)
export async function POST(request: NextRequest) {
  const supabase = await createClient();
  await supabase.auth.signOut();
  return NextResponse.redirect(new URL("/login", request.url), { status: 303 });
}
