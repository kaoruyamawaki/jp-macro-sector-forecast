"use client";

import {
  Bar,
  BarChart,
  Cell,
  LabelList,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { SectorScore } from "@/lib/types";

/** セクター横断ランキング(4節の集約スコア)。
 *  正負で色を変え、0 に基準線を引く —— 順位そのものより
 *  「強気か弱気か」の境目が読めることを優先している。
 *
 *  Google Finance の騰落表示に合わせ、軸線と目盛は落とす。読ませたいのは
 *  絶対値ではなく並びと符号なので、装飾を減らすほど速く読める。 */
export function SectorRankingChart({ data }: { data: SectorScore[] }) {
  const sorted = [...data].sort((a, b) => b.score - a.score);

  return (
    <ResponsiveContainer width="100%" height={Math.max(320, sorted.length * 32)}>
      <BarChart
        data={sorted}
        layout="vertical"
        margin={{ top: 4, right: 48, bottom: 4, left: 4 }}
      >
        <XAxis type="number" hide />
        <YAxis
          type="category"
          dataKey="sector"
          width={150}
          tickLine={false}
          axisLine={false}
          tick={{ fontSize: 13, fill: "var(--color-ink)" }}
        />
        <ReferenceLine x={0} stroke="var(--color-line)" />
        <Tooltip
          cursor={{ fill: "var(--color-chip)", fillOpacity: 0.7 }}
          content={({ active, payload }) => {
            if (!active || !payload?.length) return null;
            const d = payload[0].payload as SectorScore;
            return (
              <div className="rounded-lg border border-line bg-surface px-3 py-2 text-xs text-ink shadow-md">
                <div className="font-medium">{d.sector}</div>
                <div className="mt-1 tabular-nums">
                  スコア: {d.score.toFixed(3)}
                </div>
                <div className="tabular-nums">判定者: {d.num_judges}体</div>
                {d.used_fallback && (
                  <div className="mt-1 text-ink-muted">
                    ※ 対数オッズ重みではなく確信度加重(実績不足)
                  </div>
                )}
              </div>
            );
          }}
        />
        <Bar dataKey="score" radius={2} barSize={16} isAnimationActive={false}>
          {sorted.map((d) => (
            <Cell
              key={d.sector}
              fill={d.score >= 0 ? "var(--color-bull)" : "var(--color-bear)"}
            />
          ))}
          <LabelList
            dataKey="score"
            position="right"
            fill="var(--color-ink-muted)"
            fontSize={12}
            formatter={(v: number) => v.toFixed(2)}
          />
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}
