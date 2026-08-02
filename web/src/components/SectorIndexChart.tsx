"use client";

import { useMemo, useState } from "react";
import {
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { SectorIndexPoint } from "@/lib/types";

/** セクター指数(時価総額加重)の推移。
 *  セクターごとに水準が3桁以上違うため、そのまま重ねると読めない。
 *  **初週=100 に正規化して相対的な動きを比べる**。 */
export function SectorIndexChart({ data }: { data: SectorIndexPoint[] }) {
  const sectors = useMemo(
    () => [...new Set(data.map((d) => d.sector))].sort(),
    [data],
  );
  const [selected, setSelected] = useState<string>(sectors[0] ?? "");

  const series = useMemo(() => {
    const rows = data
      .filter((d) => d.sector === selected)
      .sort((a, b) => a.week_start.localeCompare(b.week_start));
    const base = rows[0]?.index_value;
    if (!base) return [];
    return rows.map((r) => ({
      week_start: r.week_start,
      normalized: (r.index_value / base) * 100,
      index_value: r.index_value,
      num_missing: r.num_missing,
      num_constituents: r.num_constituents,
    }));
  }, [data, selected]);

  if (!sectors.length) {
    return <p className="text-sm text-neutral-500">セクター指数がまだありません。</p>;
  }

  return (
    <div>
      <label className="text-sm">
        セクター:{" "}
        <select
          value={selected}
          onChange={(e) => setSelected(e.target.value)}
          className="rounded-md border border-neutral-300 bg-white px-2 py-1 text-sm dark:border-neutral-700 dark:bg-neutral-900"
        >
          {sectors.map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
      </label>

      <ResponsiveContainer width="100%" height={280} className="mt-3">
        <LineChart data={series} margin={{ top: 8, right: 16, bottom: 8, left: 0 }}>
          <CartesianGrid strokeOpacity={0.15} />
          <XAxis
            dataKey="week_start"
            tick={{ fontSize: 11 }}
            stroke="currentColor"
            minTickGap={40}
          />
          <YAxis
            tick={{ fontSize: 11 }}
            stroke="currentColor"
            domain={["auto", "auto"]}
            width={48}
          />
          <Tooltip
            content={({ active, payload, label }) => {
              if (!active || !payload?.length) return null;
              const d = payload[0].payload as (typeof series)[number];
              return (
                <div className="rounded-md border border-neutral-300 bg-white px-3 py-2 text-xs shadow-lg dark:border-neutral-700 dark:bg-neutral-900">
                  <div className="font-medium">{label}</div>
                  <div className="mt-1 tabular-nums">
                    初週比: {d.normalized.toFixed(2)}
                  </div>
                  <div className="tabular-nums">
                    時価総額: {(d.index_value / 1e12).toFixed(2)} 兆円
                  </div>
                  <div className="tabular-nums text-neutral-500">
                    構成 {d.num_constituents}銘柄 / 欠損 {d.num_missing}
                  </div>
                </div>
              );
            }}
          />
          <Line
            type="monotone"
            dataKey="normalized"
            stroke="currentColor"
            strokeWidth={1.6}
            dot={false}
            isAnimationActive={false}
          />
        </LineChart>
      </ResponsiveContainer>
      <p className="mt-2 text-xs text-neutral-500">
        初週を100として正規化。欠損銘柄数が多い週は指数の信頼性が下がる。
      </p>
    </div>
  );
}
