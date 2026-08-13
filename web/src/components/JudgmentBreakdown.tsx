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

/** 方向を Google Finance の騰落チップとして描く。
 *  中立とAPI失敗には色を持たせない —— 色は「相場観がある」ことの印なので、
 *  意見のない行に付けると読み手が意味を誤って拾う。 */
function DirectionChip({ j }: { j: Judgment }) {
  if (j.status === "failed") {
    return (
      <span className="rounded-full bg-chip px-2 py-0.5 text-xs text-ink-muted">
        API失敗
      </span>
    );
  }
  const label = DIRECTION_LABEL[j.direction ?? ""] ?? "—";
  if (j.direction === "bullish") {
    return (
      <span className="rounded-full bg-bull-soft px-2 py-0.5 text-xs font-medium text-bull">
        ▲ {label}
      </span>
    );
  }
  if (j.direction === "bearish") {
    return (
      <span className="rounded-full bg-bear-soft px-2 py-0.5 text-xs font-medium text-bear">
        ▼ {label}
      </span>
    );
  }
  return (
    <span className="rounded-full bg-chip px-2 py-0.5 text-xs text-ink-muted">
      {label}
    </span>
  );
}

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
      <div className="flex flex-wrap items-center gap-3">
        <label className="inline-flex items-center gap-2 rounded-full border border-line bg-surface py-1.5 pl-4 pr-3 text-sm">
          <span className="text-ink-muted">セクター</span>
          <select
            value={sector}
            onChange={(e) => setSector(e.target.value)}
            className="cursor-pointer bg-transparent font-medium text-ink outline-none"
          >
            <option value="">すべて</option>
            {sectors.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>

        <div className="flex flex-wrap items-center gap-1.5 text-xs tabular-nums">
          <span className="rounded-full bg-bull-soft px-2 py-0.5 font-medium text-bull">
            強気 {counts.bullish}
          </span>
          <span className="rounded-full bg-bear-soft px-2 py-0.5 font-medium text-bear">
            弱気 {counts.bearish}
          </span>
          <span className="rounded-full bg-chip px-2 py-0.5 text-ink-muted">
            中立 {counts.neutral}
          </span>
          {counts.failed > 0 && (
            <span className="rounded-full bg-chip px-2 py-0.5 text-ink-muted">
              API失敗 {counts.failed}
            </span>
          )}
        </div>
      </div>

      <div className="mt-4 overflow-x-auto">
        <table className="w-full min-w-[760px] text-left text-sm">
          <thead>
            <tr className="border-b border-line text-xs text-ink-muted">
              <th className="py-2.5 pr-3 font-medium">セクター</th>
              <th className="py-2.5 pr-3 font-medium">視点</th>
              <th className="py-2.5 pr-3 font-medium">モデル</th>
              <th className="py-2.5 pr-3 font-medium">方向</th>
              <th className="py-2.5 pr-3 text-right font-medium">確信度</th>
              <th className="py-2.5 font-medium">根拠</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((j, i) => (
              <tr
                key={`${j.sector}-${j.perspective}-${j.model}-${i}`}
                className="border-b border-line align-top transition hover:bg-chip"
              >
                <td className="py-3 pr-3 whitespace-nowrap font-medium text-ink">
                  {j.sector}
                </td>
                <td className="py-3 pr-3 whitespace-nowrap text-ink-muted">
                  {PERSPECTIVE_LABEL[j.perspective] ?? j.perspective}
                </td>
                <td className="py-3 pr-3 whitespace-nowrap text-xs text-ink-muted">
                  {j.model}
                </td>
                <td className="py-3 pr-3 whitespace-nowrap">
                  <DirectionChip j={j} />
                </td>
                <td className="py-3 pr-3 text-right tabular-nums text-ink">
                  {j.confidence == null ? "—" : Number(j.confidence).toFixed(2)}
                </td>
                <td className="py-3 text-xs leading-relaxed text-ink-muted">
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
