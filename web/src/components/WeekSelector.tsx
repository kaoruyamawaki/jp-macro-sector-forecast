"use client";

import { useRouter } from "next/navigation";

/** 対象週の切り替え。Google Finance の期間チップに合わせた丸型の枠。 */
export function WeekSelector({
  weeks,
  current,
}: {
  weeks: string[];
  current: string;
}) {
  const router = useRouter();

  return (
    <label className="inline-flex items-center gap-2 rounded-full border border-line bg-surface py-1.5 pl-4 pr-3 text-sm">
      <span className="text-ink-muted">対象週</span>
      <select
        value={current}
        onChange={(e) => router.push(`/dashboard?week=${e.target.value}`)}
        className="cursor-pointer bg-transparent font-medium text-ink outline-none"
      >
        {weeks.map((w) => (
          <option key={w} value={w}>
            {w}
          </option>
        ))}
      </select>
    </label>
  );
}
