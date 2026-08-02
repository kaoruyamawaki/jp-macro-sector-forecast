/** @type {import('next').NextConfig} */
const nextConfig = {
  // 表示層はDBを読むだけで書き込まない。React の厳格モードは開発時の
  // 二重レンダリングでデータ取得の副作用バグを炙り出すので有効のままにする
  reactStrictMode: true,
};

export default nextConfig;
