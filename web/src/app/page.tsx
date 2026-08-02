import { redirect } from "next/navigation";

// 入口。middleware が未ログインを /login に振るので、ここは常に /dashboard へ
export default function Home() {
  redirect("/dashboard");
}
