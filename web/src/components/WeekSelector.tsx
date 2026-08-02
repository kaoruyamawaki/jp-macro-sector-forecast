"use client";

import { useRouter } from "next/navigation";

export function WeekSelector({
  weeks,
  current,
}: {
  weeks: string[];
  current: string;
}) {
  const router = useRouter();

  return (
    <label className="text-sm">
      対象週:{" "}
      <select
        value={current}
        onChange={(e) => router.push(`/dashboard?week=${e.target.value}`)}
        className="rounded-md border border-neutral-300 bg-white px-2 py-1 text-sm dark:border-neutral-700 dark:bg-neutral-900"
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
