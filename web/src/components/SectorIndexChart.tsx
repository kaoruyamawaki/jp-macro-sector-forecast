"use client";

import { useMemo, useState } from "react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { SectorIndexPoint } from "@/lib/types";

/** セクター指数(時価総額加重)の推移。
 *  セクターごとに水準が3桁以上違うため、そのまま重ねると読めない。
 *  **初週=100 に正規化して相対的な動きを比べる**。
 *
 *  Google Finance の値動きチャートに合わせ、期間全体が上げなら緑・下げなら赤で
 *  塗り分け、面をグラデーションで落とす。基準(初週=100)には破線を引く。 */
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
    return <p className="text-sm text-ink-muted">セクター指数がまだありません。</p>;
  }

  const last = series[series.length - 1]?.normalized;
  const change = last == null ? null : last - 100;
  const up = (change ?? 0) >= 0;
  const tone = up ? "var(--color-bull)" : "var(--color-bear)";

  return (
    <div>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <label className="inline-flex items-center gap-2 rounded-full border border-line bg-surface py-1.5 pl-4 pr-3 text-sm">
          <span className="text-ink-muted">セクター</span>
          <select
            value={selected}
            onChange={(e) => setSelected(e.target.value)}
            className="cursor-pointer bg-transparent font-medium text-ink outline-none"
          >
            {sectors.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>

        {change != null && (
          <div className="flex items-baseline gap-2">
            <span className="text-2xl tabular-nums text-ink">
              {last!.toFixed(2)}
            </span>
            <span
              className={`rounded-full px-2 py-0.5 text-sm font-medium tabular-nums ${
                up ? "bg-bull-soft text-bull" : "bg-bear-soft text-bear"
              }`}
            >
              {up ? "▲" : "▼"} {Math.abs(change).toFixed(2)}%
            </span>
          </div>
        )}
      </div>

      <ResponsiveContainer width="100%" height={280} className="mt-4">
        <AreaChart data={series} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
          <defs>
            <linearGradient id="sectorIndexFill" x1="0" y1="0" x2="0" y2="1">
              <stop offset="0%" stopColor={tone} stopOpacity={0.22} />
              <stop offset="100%" stopColor={tone} stopOpacity={0} />
            </linearGradient>
          </defs>
          <CartesianGrid
            stroke="var(--color-line)"
            strokeOpacity={0.6}
            vertical={false}
          />
          <XAxis
            dataKey="week_start"
            tickLine={false}
            axisLine={false}
            tick={{ fontSize: 11, fill: "var(--color-ink-muted)" }}
            minTickGap={48}
          />
          <YAxis
            tickLine={false}
            axisLine={false}
            tick={{ fontSize: 11, fill: "var(--color-ink-muted)" }}
            domain={["auto", "auto"]}
            width={44}
          />
          {/* 初週=100 の基準。Google Finance の前日終値の破線と同じ役割 */}
          <ReferenceLine
            y={100}
            stroke="var(--color-ink-muted)"
            strokeDasharray="3 3"
            strokeOpacity={0.6}
          />
          <Tooltip
            cursor={{ stroke: "var(--color-ink-muted)", strokeOpacity: 0.4 }}
            content={({ active, payload, label }) => {
              if (!active || !payload?.length) return null;
              const d = payload[0].payload as (typeof series)[number];
              return (
                <div className="rounded-lg border border-line bg-surface px-3 py-2 text-xs text-ink shadow-md">
                  <div className="font-medium">{label}</div>
                  <div className="mt-1 tabular-nums">
                    初週比: {d.normalized.toFixed(2)}
                  </div>
                  <div className="tabular-nums">
                    時価総額: {(d.index_value / 1e12).toFixed(2)} 兆円
                  </div>
                  <div className="tabular-nums text-ink-muted">
                    構成 {d.num_constituents}銘柄 / 欠損 {d.num_missing}
                  </div>
                </div>
              );
            }}
          />
          <Area
            type="monotone"
            dataKey="normalized"
            stroke={tone}
            strokeWidth={2}
            fill="url(#sectorIndexFill)"
            dot={false}
            isAnimationActive={false}
          />
        </AreaChart>
      </ResponsiveContainer>
      <p className="mt-2 text-xs text-ink-muted">
        初週を100として正規化。欠損銘柄数が多い週は指数の信頼性が下がる。
      </p>
    </div>
  );
}
