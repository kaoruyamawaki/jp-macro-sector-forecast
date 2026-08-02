import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "日本株マクロ市況予測",
  description: "複数SLMハーネスによるセクター横断ランキングとマクロ局面判定",
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="ja">
      <body>{children}</body>
    </html>
  );
}
