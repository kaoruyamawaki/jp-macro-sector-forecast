import type { Metadata } from "next";
import { LegalShell } from "../legal-shared";

export const metadata: Metadata = { title: "プライバシーポリシー | 日本株マクロ市況予測" };

export default function PrivacyPage() {
  return (
    <LegalShell title="プライバシーポリシー" updated="2026年8月2日">
      <section>
        <h2>1. 基本方針</h2>
        <p>
          本サービス「日本株マクロ市況予測」は、個人が研究目的で運営するウェブサイトです。
          利用者の個人情報を、本ポリシーに従って適切に取り扱います。
        </p>
      </section>
      <section>
        <h2>2. 取得する情報</h2>
        <ul>
          <li><strong>メールアドレス</strong>: ログインおよび閲覧権限の管理に使用します</li>
          <li><strong>パスワード</strong>: メールアドレスで登録した場合のみ。ハッシュ化して保存され、運営者を含め誰も平文を参照できません</li>
          <li><strong>Googleアカウント情報</strong>: Googleでログインした場合、Googleからメールアドレスと基本プロフィール(氏名・アイコン)の提供を受けます。パスワードは受け取りません</li>
          <li><strong>Cookie</strong>: ログイン状態の維持(セッション管理)のためにのみ使用します</li>
        </ul>
      </section>
      <section>
        <h2>3. 利用目的</h2>
        <ul>
          <li>本人確認およびログイン状態の維持</li>
          <li>閲覧権限の管理(許可リストとの照合、有効期限の判定)</li>
          <li>不正アクセスの防止</li>
        </ul>
        <p>上記以外の目的(広告配信、行動追跡、分析等)には使用しません。</p>
      </section>
      <section>
        <h2>4. 第三者提供</h2>
        <p>
          法令に基づく場合を除き、取得した個人情報を第三者に提供・販売することはありません。
        </p>
      </section>
      <section>
        <h2>5. 外部サービスの利用</h2>
        <p>本サービスは、運用のため次の外部サービスに情報の処理を委託しています。</p>
        <ul>
          <li><strong>Supabase Inc.</strong> — 認証情報およびデータの保管</li>
          <li><strong>Vercel Inc.</strong> — ウェブサイトのホスティング</li>
          <li><strong>Google LLC</strong> — Googleログインを選択した場合の認証連携</li>
        </ul>
        <p>各社のプライバシーポリシーは各社のサイトをご確認ください。</p>
      </section>
      <section>
        <h2>6. 保管期間</h2>
        <ul>
          <li>アカウント情報は、アカウントが削除されるまで保管します</li>
          <li>閲覧許可の記録は、権限管理のため許可の失効後も一定期間保持することがあります</li>
        </ul>
      </section>
      <section>
        <h2>7. 開示・訂正・削除の請求</h2>
        <p>
          自己の個人情報の開示・訂正・削除を希望する場合は、下記の連絡先まで
          ご請求ください。本人確認のうえ、合理的な期間内に対応します。
        </p>
        <p>連絡先: kaoru921@outlook.jp</p>
      </section>
      <section>
        <h2>8. 改定</h2>
        <p>
          本ポリシーは必要に応じて改定されます。重要な変更がある場合は、
          本ページで告知します。
        </p>
      </section>
    </LegalShell>
  );
}
