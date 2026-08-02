"use client";

import { useState } from "react";
import type { Judgment } from "@/lib/types";

const DIRECTION_LABEL: Record<string, string> = {
  bullish: "強気",
  bearish: "弱気",
  neutral: "中立",
};

const PERSPECTIVE_LABEL: Record<string, string> = {
  fundamental: "ファンダメンタル",
  technical: "テクニカル",
  sentiment: "センチメント",
};

/** 判定の内訳。**API失敗(status='failed')は中立と別扱いで表示する** ——
 *  6-7節のとおり両者は意味が違い、混同すると集約が歪むため。 */
export function JudgmentBreakdown({ judgments }: { judgments: Judgment[] }) {
  const [sector, setSector] = useState<string>("");
  const sectors = [...new Set(judgments.map((j) => j.sector))].sort();
  const shown = sector ? judgments.filter((j) => j.sector === sector) : judgments;

  const counts = shown.reduce(
    (acc, j) => {
      if (j.status === "failed") acc.failed += 1;
      else if (j.direction) acc[j.direction] += 1;
      return acc;
    },
    { bullish: 0, bearish: 0, neutral: 0, failed: 0 },
  );

  return (
    <div>
      <div className="flex flex-wrap items-center gap-3 text-sm">
        <label>
          セクター:{" "}
          <select
            value={sector}
            onChange={(e) => setSector(e.target.value)}
            className="rounded-md border border-neutral-300 bg-white px-2 py-1 text-sm dark:border-neutral-700 dark:bg-neutral-900"
          >
            <option value="">すべて</option>
            {sectors.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>
        <span className="tabular-nums text-neutral-500">
          強気 {counts.bullish} / 弱気 {counts.bearish} / 中立 {counts.neutral}
          {counts.failed > 0 && ` / API失敗 ${counts.failed}`}
        </span>
      </div>

      <div className="mt-3 overflow-x-auto">
        <table className="w-full min-w-[720px] text-left text-sm">
          <thead className="border-b border-neutral-300 text-xs uppercase text-neutral-500 dark:border-neutral-700">
            <tr>
              <th className="py-2 pr-3">セクター</th>
              <th className="py-2 pr-3">視点</th>
              <th className="py-2 pr-3">モデル</th>
              <th className="py-2 pr-3">方向</th>
              <th className="py-2 pr-3 text-right">確信度</th>
              <th className="py-2">根拠</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((j, i) => (
              <tr
                key={`${j.sector}-${j.perspective}-${j.model}-${i}`}
                className="border-b border-neutral-200 align-top dark:border-neutral-800"
              >
                <td className="py-2 pr-3 whitespace-nowrap">{j.sector}</td>
                <td className="py-2 pr-3 whitespace-nowrap">
                  {PERSPECTIVE_LABEL[j.perspective] ?? j.perspective}
                </td>
                <td className="py-2 pr-3 whitespace-nowrap text-xs text-neutral-500">
                  {j.model}
                </td>
                <td className="py-2 pr-3 whitespace-nowrap">
                  {j.status === "failed" ? (
                    <span className="text-neutral-400">API失敗</span>
                  ) : (
                    <span
                      className={
                        j.direction === "bullish"
                          ? "text-[var(--color-bull)]"
                          : j.direction === "bearish"
                            ? "text-[var(--color-bear)]"
                            : ""
                      }
                    >
                      {DIRECTION_LABEL[j.direction ?? ""] ?? "—"}
                    </span>
                  )}
                </td>
                <td className="py-2 pr-3 text-right tabular-nums">
                  {j.confidence == null ? "—" : Number(j.confidence).toFixed(2)}
                </td>
                <td className="py-2 text-xs text-neutral-600 dark:text-neutral-400">
                  {j.rationale}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
