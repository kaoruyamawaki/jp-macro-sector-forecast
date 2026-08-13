import type { Metadata } from "next";
import { Roboto } from "next/font/google";
import "./globals.css";

/** Google Finance と同じ Roboto。日本語グリフは持たないので、
 *  globals.css のスタックでOS標準のゴシックに落ちる(Google 自身の
 *  日本語ページも同じ構成)。 */
const roboto = Roboto({
  subsets: ["latin"],
  weight: ["400", "500", "700"],
  variable: "--font-roboto",
  display: "swap",
});

export const metadata: Metadata = {
  title: "日本株マクロ市況予測",
  description: "複数SLMハーネスによるセクター横断ランキングとマクロ局面判定",
};

export default function RootLayout({
  children,
}: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="ja" className={roboto.variable}>
      <body>{children}</body>
    </html>
  );
}
