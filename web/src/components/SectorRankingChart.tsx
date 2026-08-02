"use client";

import {
  Bar,
  BarChart,
  Cell,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { SectorScore } from "@/lib/types";

/** セクター横断ランキング(4節の集約スコア)。
 *  正負で色を変え、0 に基準線を引く —— 順位そのものより
 *  「強気か弱気か」の境目が読めることを優先している。 */
export function SectorRankingChart({ data }: { data: SectorScore[] }) {
  const sorted = [...data].sort((a, b) => b.score - a.score);

  return (
    <ResponsiveContainer width="100%" height={Math.max(320, sorted.length * 30)}>
      <BarChart
        data={sorted}
        layout="vertical"
        margin={{ top: 8, right: 24, bottom: 8, left: 8 }}
      >
        <XAxis type="number" tick={{ fontSize: 11 }} stroke="currentColor" />
        <YAxis
          type="category"
          dataKey="sector"
          width={140}
          tick={{ fontSize: 11 }}
          stroke="currentColor"
        />
        <ReferenceLine x={0} stroke="currentColor" strokeOpacity={0.4} />
        <Tooltip
          cursor={{ fillOpacity: 0.06 }}
          content={({ active, payload }) => {
            if (!active || !payload?.length) return null;
            const d = payload[0].payload as SectorScore;
            return (
              <div className="rounded-md border border-neutral-300 bg-white px-3 py-2 text-xs shadow-lg dark:border-neutral-700 dark:bg-neutral-900">
                <div className="font-medium">{d.sector}</div>
                <div className="mt-1 tabular-nums">
                  スコア: {d.score.toFixed(3)}
                </div>
                <div className="tabular-nums">判定者: {d.num_judges}体</div>
                {d.used_fallback && (
                  <div className="mt-1 text-neutral-500">
                    ※ 対数オッズ重みではなく確信度加重(実績不足)
                  </div>
                )}
              </div>
            );
          }}
        />
        <Bar dataKey="score" radius={[0, 3, 3, 0]} isAnimationActive={false}>
          {sorted.map((d) => (
            <Cell
              key={d.sector}
              fill={d.score >= 0 ? "var(--color-bull)" : "var(--color-bear)"}
            />
          ))}
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}
