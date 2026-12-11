import { cn } from "cn";
import { useMemo, useRef, useState, type PointerEvent } from "react";
import type { ExportViz, ExportVizPoint } from "../api";
import { tr } from "../language";

const ROLE_COLORS = [
  "#3b82f6",
  "#f97316",
  "#10b981",
  "#a855f7",
  "#ec4899",
  "#14b8a6",
  "#eab308",
  "#ef4444",
];

function roleColor(index: number): string {
  if (index < 0) return "#94a3b8";
  return ROLE_COLORS[index % ROLE_COLORS.length];
}

function fmtCutoff(p: number): string {
  if (p >= 0.99) return `${(p * 100).toFixed(1)}%`;
  return `${Math.round(p * 100)}%`;
}

function fmtMin(seconds: number): string {
  return `${(seconds / 60).toFixed(1)} ${tr("分钟", "min")}`;
}

/* Piece-wise confidence edges: zooms into the 90%–100% high-confidence tail so 97%, 99%, and
   99.5% are clearly separated and easy to drag. */
const CONF_EDGES = [0.6, 0.7, 0.8, 0.85, 0.9, 0.93, 0.95, 0.97, 0.98, 0.99, 0.995, 1.0001];
const CONF_TICKS: [number, string][] = [
  [0.6, "60%"],
  [0.8, "80%"],
  [0.9, "90%"],
  [0.95, "95%"],
  [0.97, "97%"],
  [0.99, "99%"],
  [0.995, "99.5%"],
  [1.0, "100%"],
];

function probToNormX(p: number): number {
  const bins = CONF_EDGES.length - 1;
  if (p <= CONF_EDGES[0]) return 0;
  if (p >= 1.0) return 1;
  for (let i = 0; i < bins; i++) {
    const lo = CONF_EDGES[i];
    const hi = Math.min(1.0, CONF_EDGES[i + 1]);
    if (p <= hi || i === bins - 1) {
      const frac = hi > lo ? Math.max(0, Math.min(1, (p - lo) / (hi - lo))) : 0;
      return (i + frac) / bins;
    }
  }
  return 1;
}

function normXToProb(nx: number, minProb = 0.6): number {
  const bins = CONF_EDGES.length - 1;
  const clamped = Math.max(0, Math.min(1, nx));
  const scaled = clamped * bins;
  const idx = Math.min(bins - 1, Math.floor(scaled));
  const frac = scaled - idx;
  const lo = CONF_EDGES[idx];
  const hi = Math.min(1.0, CONF_EDGES[idx + 1]);
  const raw = lo + frac * (hi - lo);
  // Snap cleanly to 0.001 above 0.99, and 0.005 below 0.99 for pleasant dragging.
  const step = raw >= 0.99 ? 0.001 : 0.005;
  const floor = Math.max(0.6, Math.min(0.999, minProb));
  return Math.max(floor, Math.min(0.999, Math.round(raw / step) * step));
}

interface ConfidenceChartProps {
  viz: ExportViz;
  cutoff: number;
  onCutoffChange: (next: number) => void;
  onCutoffCommit: (next: number) => void;
}

export function ConfidenceChart({
  viz,
  cutoff,
  onCutoffChange,
  onCutoffCommit,
}: ConfidenceChartProps) {
  const svgRef = useRef<SVGSVGElement | null>(null);
  const dragging = useRef(false);
  const lastValue = useRef(cutoff);
  const [hoveredBin, setHoveredBin] = useState<number | null>(null);

  const width = 640;
  const height = 168;
  const padL = 34;
  const padR = 16;
  const padT = 26;
  const padB = 26;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;
  const binCount = CONF_EDGES.length - 1;
  const binW = plotW / binCount;

  const bins = useMemo(() => {
    const out = Array.from({ length: binCount }, (_, i) => ({
      lo: CONF_EDGES[i],
      hi: Math.min(1.0, CONF_EDGES[i + 1]),
      count: 0,
      seconds: 0,
    }));
    for (const c of viz.candidates) {
      for (let i = 0; i < binCount; i++) {
        if (c.p >= CONF_EDGES[i] && (c.p < CONF_EDGES[i + 1] || i === binCount - 1)) {
          out[i].count += 1;
          out[i].seconds += c.d;
          break;
        }
      }
    }
    return out;
  }, [viz.candidates, binCount]);

  const maxCount = Math.max(1, ...bins.map((b) => b.count));
  const cutX = padL + probToNormX(cutoff) * plotW;

  const probFromPointer = (clientX: number) => {
    const rect = svgRef.current?.getBoundingClientRect();
    if (!rect || rect.width <= 0) return cutoff;
    const svgX = ((clientX - rect.left) / rect.width) * width;
    const nx = (svgX - padL) / plotW;
    return normXToProb(nx, viz.auto_confidence);
  };

  const onPointerDown = (e: PointerEvent<SVGSVGElement>) => {
    dragging.current = true;
    e.currentTarget.setPointerCapture(e.pointerId);
    const next = probFromPointer(e.clientX);
    lastValue.current = next;
    onCutoffChange(next);
  };

  const onPointerMove = (e: PointerEvent<SVGSVGElement>) => {
    if (!dragging.current) return;
    const next = probFromPointer(e.clientX);
    lastValue.current = next;
    onCutoffChange(next);
  };

  const onPointerUp = (e: PointerEvent<SVGSVGElement>) => {
    if (!dragging.current) return;
    dragging.current = false;
    try {
      e.currentTarget.releasePointerCapture(e.pointerId);
    } catch {
      // Ignore if capture was already released.
    }
    onCutoffCommit(lastValue.current);
  };

  const activeBin = hoveredBin !== null ? bins[hoveredBin] : null;

  return (
    <div className="rounded-lg border bg-card p-3">
      <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-xs">
        <span className="font-medium text-foreground">
          {tr(
            "模型预测置信度分布（拖动竖线调整门槛）",
            "Predicted confidence (drag line to adjust cutoff)",
          )}
        </span>
        <span className="text-muted-foreground tabular-nums">
          {activeBin
            ? `${fmtCutoff(activeBin.lo)}–${fmtCutoff(activeBin.hi)}: ${activeBin.count} ${tr("句", "lines")} · ${fmtMin(activeBin.seconds)}`
            : tr(
                `共 ${viz.candidates.length} 条高置信候选`,
                `${viz.candidates.length} confident candidates`,
              )}
        </span>
      </div>
      <svg
        ref={svgRef}
        viewBox={`0 0 ${width} ${height}`}
        className="w-full cursor-ew-resize touch-none select-none"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        onPointerLeave={() => setHoveredBin(null)}
      >
        {/* Horizontal gridlines */}
        {[0, 0.5, 1].map((frac) => {
          const y = padT + plotH * (1 - frac);
          const val = Math.round(maxCount * frac);
          return (
            <g key={frac}>
              <line
                x1={padL}
                x2={width - padR}
                y1={y}
                y2={y}
                stroke="currentColor"
                strokeOpacity={0.1}
              />
              <text
                x={padL - 5}
                y={y + 3}
                textAnchor="end"
                className="fill-muted-foreground text-[10px] tabular-nums"
              >
                {val}
              </text>
            </g>
          );
        })}

        {/* Histogram bars */}
        {bins.map((b, i) => {
          const x = padL + i * binW + 2;
          const w = Math.max(4, binW - 4);
          const h = (b.count / maxCount) * plotH;
          const y = padT + plotH - h;
          const included = b.hi > cutoff;
          const partial = b.lo < cutoff && b.hi > cutoff;
          const splitX = partial ? Math.max(x, Math.min(x + w, cutX)) : x;
          return (
            <g key={b.lo} onPointerEnter={() => setHoveredBin(i)}>
              <rect x={padL + i * binW} y={padT} width={binW} height={plotH} fill="transparent" />
              {partial ? (
                <>
                  <rect
                    x={x}
                    y={y}
                    width={Math.max(0, splitX - x)}
                    height={h}
                    rx={2}
                    className="fill-muted-foreground/25"
                  />
                  <rect
                    x={splitX}
                    y={y}
                    width={Math.max(0, x + w - splitX)}
                    height={h}
                    rx={2}
                    className="fill-primary/80"
                  />
                </>
              ) : (
                <rect
                  x={x}
                  y={y}
                  width={w}
                  height={h}
                  rx={2}
                  className={cn(
                    included ? "fill-primary/80" : "fill-muted-foreground/25",
                    hoveredBin === i && (included ? "fill-primary" : "fill-muted-foreground/45"),
                  )}
                />
              )}
            </g>
          );
        })}

        {/* X-axis ticks */}
        {CONF_TICKS.map(([val, label]) => {
          const tx = padL + probToNormX(val) * plotW;
          return (
            <g key={label}>
              <line
                x1={tx}
                x2={tx}
                y1={padT + plotH}
                y2={padT + plotH + 4}
                stroke="currentColor"
                strokeOpacity={0.25}
              />
              <text
                x={tx}
                y={padT + plotH + 16}
                textAnchor={val === 1.0 ? "end" : val === 0.6 ? "start" : "middle"}
                className="fill-muted-foreground text-[10px] tabular-nums"
              >
                {label}
              </text>
            </g>
          );
        })}

        {/* Draggable cutoff divider line + handle */}
        <g>
          <line
            x1={cutX}
            x2={cutX}
            y1={padT - 6}
            y2={padT + plotH}
            stroke="var(--primary)"
            strokeWidth={2}
            strokeDasharray="4 2"
          />
          <rect
            x={Math.max(padL, Math.min(width - padR - 64, cutX - 32))}
            y={3}
            width={64}
            height={18}
            rx={9}
            fill="var(--primary)"
          />
          <text
            x={Math.max(padL + 32, Math.min(width - padR - 32, cutX))}
            y={15}
            textAnchor="middle"
            className="fill-primary-foreground text-[10px] font-medium tabular-nums"
          >
            ≥ {fmtCutoff(cutoff)}
          </text>
        </g>
      </svg>
    </div>
  );
}

interface ExportVisualsProps {
  viz: ExportViz;
  includeAuto: boolean;
  cutoff: number;
}

const DUR_BUCKETS: [number, number, string][] = [
  [0, 1.5, "<1.5s"],
  [1.5, 3, "1.5–3s"],
  [3, 5, "3–5s"],
  [5, 8, "5–8s"],
  [8, 12, "8–12s"],
  [12, 999, ">12s"],
];

export function ExportVisuals({ viz, includeAuto, cutoff }: ExportVisualsProps) {
  const [hovered, setHovered] = useState<ExportVizPoint | null>(null);
  const [showOther, setShowOther] = useState(true);
  const [showExcluded, setShowExcluded] = useState(true);

  const hasOther = useMemo(() => viz.scatter.some((p) => p.r < 0), [viz.scatter]);

  const roleStats = useMemo(() => {
    const stats = viz.roles.map((r, i) => ({
      name: r.name,
      color: roleColor(i),
      confirmed: r.confirmed,
      confirmedSec: r.confirmed_seconds,
      auto: 0,
      autoSec: 0,
    }));
    if (includeAuto) {
      for (const c of viz.candidates) {
        if (c.p >= cutoff && stats[c.r]) {
          stats[c.r].auto += 1;
          stats[c.r].autoSec += c.d;
        }
      }
    }
    return stats;
  }, [viz, includeAuto, cutoff]);

  const durBins = useMemo(() => {
    const counts = DUR_BUCKETS.map(() => 0);
    const add = (d: number) => {
      for (let i = 0; i < DUR_BUCKETS.length; i++) {
        if (d >= DUR_BUCKETS[i][0] && d < DUR_BUCKETS[i][1]) {
          counts[i] += 1;
          break;
        }
      }
    };
    for (const d of viz.confirmed_durations) add(d);
    if (includeAuto) {
      for (const c of viz.candidates) {
        if (c.p >= cutoff) add(c.d);
      }
    }
    return counts;
  }, [viz, includeAuto, cutoff]);

  const maxDurCount = Math.max(1, ...durBins);
  const maxRoleSec = Math.max(1, ...roleStats.map((s) => s.confirmedSec + s.autoSec));

  const scatterW = 420;
  const scatterH = 260;
  const sPad = 24;
  const mapX = (x: number) => sPad + ((x + 1.25) / 2.5) * (scatterW - 2 * sPad);
  const mapY = (y: number) => scatterH - sPad - ((y + 1.25) / 2.5) * (scatterH - 2 * sPad);

  return (
    <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
      {/* 2D Speaker Cluster Scatter Plot */}
      <div className="flex flex-col rounded-lg border bg-card p-3">
        <div className="mb-1.5 flex flex-wrap items-center justify-between gap-1.5 text-xs">
          <span className="font-medium text-foreground">
            {tr("角色声纹 2D 簇分布", "Speaker voiceprint 2D clusters")}
          </span>
          <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
            {hasOther && (
              <label className="flex cursor-pointer items-center gap-1">
                <input
                  type="checkbox"
                  checked={showOther}
                  onChange={(e) => setShowOther(e.target.checked)}
                  className="size-3 accent-primary"
                />
                {tr("其他说话人", "Other")}
              </label>
            )}
            {includeAuto && (
              <label className="flex cursor-pointer items-center gap-1">
                <input
                  type="checkbox"
                  checked={showExcluded}
                  onChange={(e) => setShowExcluded(e.target.checked)}
                  className="size-3 accent-primary"
                />
                {tr("低于门槛", "Below cutoff")}
              </label>
            )}
          </div>
        </div>

        {viz.scatter.length < 3 ? (
          <div className="flex flex-1 items-center justify-center py-12 text-xs text-muted-foreground">
            {tr("片段数较少，暂无法生成 2D 簇分布图", "Not enough clips to plot 2D clusters")}
          </div>
        ) : (
          <svg
            viewBox={`0 0 ${scatterW} ${scatterH}`}
            className="w-full rounded-md bg-muted/30"
            onPointerLeave={() => setHovered(null)}
          >
            {/* Subtle crosshair */}
            <line
              x1={sPad}
              x2={scatterW - sPad}
              y1={scatterH / 2}
              y2={scatterH / 2}
              stroke="currentColor"
              strokeOpacity={0.08}
            />
            <line
              x1={scatterW / 2}
              x2={scatterW / 2}
              y1={sPad}
              y2={scatterH - sPad}
              stroke="currentColor"
              strokeOpacity={0.08}
            />

            {/* Layer 1: Other / background points */}
            {showOther &&
              viz.scatter
                .filter((pt) => pt.r < 0)
                .map((pt, i) => (
                  <circle
                    key={`o-${i}`}
                    cx={mapX(pt.x)}
                    cy={mapY(pt.y)}
                    r={2.2}
                    fill="#94a3b8"
                    fillOpacity={0.28}
                    onPointerEnter={() => setHovered(pt)}
                  />
                ))}

            {/* Layer 2: Auto-predicted points */}
            {viz.scatter
              .filter((pt) => pt.r >= 0 && !pt.c)
              .map((pt, i) => {
                const included = includeAuto && pt.p >= cutoff;
                if (!included && !showExcluded) return null;
                return (
                  <circle
                    key={`a-${i}`}
                    cx={mapX(pt.x)}
                    cy={mapY(pt.y)}
                    r={included ? 2.8 : 2.1}
                    fill={included ? roleColor(pt.r) : "#94a3b8"}
                    fillOpacity={included ? 0.35 : 0.18}
                    stroke={included ? roleColor(pt.r) : "none"}
                    strokeOpacity={0.7}
                    strokeWidth={0.8}
                    onPointerEnter={() => setHovered(pt)}
                  />
                );
              })}

            {/* Layer 3: Human-confirmed points */}
            {viz.scatter
              .filter((pt) => pt.r >= 0 && pt.c)
              .map((pt, i) => (
                <circle
                  key={`c-${i}`}
                  cx={mapX(pt.x)}
                  cy={mapY(pt.y)}
                  r={3.2}
                  fill={roleColor(pt.r)}
                  fillOpacity={0.9}
                  stroke="var(--card)"
                  strokeWidth={0.6}
                  onPointerEnter={() => setHovered(pt)}
                />
              ))}

            {/* Centroid labels */}
            {viz.centroids.map((c) => {
              const cx = mapX(c.x);
              const cy = mapY(c.y);
              const labelW = Math.max(36, Math.min(96, c.name.length * 7.5 + 14));
              return (
                <g key={c.name} className="pointer-events-none">
                  <rect
                    x={cx - labelW / 2}
                    y={cy - 10}
                    width={labelW}
                    height={18}
                    rx={9}
                    fill="var(--card)"
                    fillOpacity={0.9}
                    stroke={roleColor(c.r)}
                    strokeWidth={1.2}
                  />
                  <text
                    x={cx}
                    y={cy + 2.5}
                    textAnchor="middle"
                    className="fill-foreground text-[10px] font-semibold"
                  >
                    {c.name.length > 12 ? `${c.name.slice(0, 11)}…` : c.name}
                  </text>
                </g>
              );
            })}
          </svg>
        )}

        {/* Legend & hover detail */}
        <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-muted-foreground">
          {viz.roles.map((r, i) => (
            <span key={r.name} className="inline-flex items-center gap-1">
              <span
                className="inline-block size-2 rounded-full"
                style={{ backgroundColor: roleColor(i) }}
              />
              {r.name}
            </span>
          ))}
          <span className="ml-auto text-[10px]">
            {tr("实心=已确认 · 空心=模型预测", "Solid=confirmed · Ring=predicted")}
          </span>
        </div>
        <div className="mt-1 min-h-4 truncate text-[11px] text-muted-foreground tabular-nums">
          {hovered ? (
            <>
              <span className="font-medium text-foreground">
                {hovered.r >= 0 ? viz.roles[hovered.r]?.name : tr("不是目标", "Other")}
              </span>
              {" · "}
              {hovered.c
                ? tr("已确认", "Confirmed")
                : `${tr("预测", "Predicted")} ${fmtCutoff(hovered.p)}`}
              {` · ${hovered.ep} · ${hovered.d.toFixed(1)}s`}
              {hovered.t ? ` · ${hovered.t}` : ""}
            </>
          ) : (
            tr(
              "悬停任意圆点查看台词详情与置信度（按角色质心主方向投影）",
              "Hover any dot for line details (projected onto speaker-centroid axes)",
            )
          )}
        </div>
      </div>

      {/* Right column: Duration histogram + per-role stacked bar */}
      <div className="flex flex-col gap-3 rounded-lg border bg-card p-3">
        <div>
          <div className="mb-1.5 flex items-center justify-between text-xs">
            <span className="font-medium text-foreground">
              {tr("导出片段时长分布", "Exported clip duration")}
            </span>
            <span className="text-[11px] text-muted-foreground tabular-nums">
              {durBins.reduce((a, b) => a + b, 0)} {tr("句", "lines")}
            </span>
          </div>
          <svg viewBox="0 0 360 110" className="w-full">
            {durBins.map((count, i) => {
              const colW = 340 / DUR_BUCKETS.length;
              const x = 10 + i * colW + 4;
              const w = colW - 8;
              const h = (count / maxDurCount) * 70;
              const y = 84 - h;
              return (
                <g key={DUR_BUCKETS[i][2]}>
                  <rect x={x} y={y} width={w} height={h} rx={2} className="fill-primary/75" />
                  {count > 0 && (
                    <text
                      x={x + w / 2}
                      y={y - 3}
                      textAnchor="middle"
                      className="fill-muted-foreground text-[9px] tabular-nums"
                    >
                      {count}
                    </text>
                  )}
                  <text
                    x={x + w / 2}
                    y={100}
                    textAnchor="middle"
                    className="fill-muted-foreground text-[10px]"
                  >
                    {DUR_BUCKETS[i][2]}
                  </text>
                </g>
              );
            })}
          </svg>
        </div>

        <div className="border-t pt-2.5">
          <div className="mb-2 flex items-center justify-between text-xs">
            <span className="font-medium text-foreground">
              {tr("各角色导出量（已确认 + 预测）", "Per-character volume (confirmed + predicted)")}
            </span>
          </div>
          <div className="space-y-2">
            {roleStats.map((s) => {
              const totalSec = s.confirmedSec + s.autoSec;
              const confPct = (s.confirmedSec / maxRoleSec) * 100;
              const autoPct = (s.autoSec / maxRoleSec) * 100;
              return (
                <div key={s.name} className="space-y-0.5 text-xs">
                  <div className="flex items-center justify-between gap-2 tabular-nums">
                    <span className="truncate font-medium text-foreground">{s.name}</span>
                    <span className="shrink-0 text-[11px] text-muted-foreground">
                      {s.confirmed}
                      {includeAuto && s.auto > 0 ? ` + ${s.auto}` : ""} {tr("句", "lines")} ·{" "}
                      {fmtMin(totalSec)}
                    </span>
                  </div>
                  <div className="flex h-2 w-full overflow-hidden rounded-full bg-muted">
                    <div
                      className="h-full transition-all"
                      style={{ width: `${confPct}%`, backgroundColor: s.color }}
                    />
                    {autoPct > 0 && (
                      <div
                        className="h-full opacity-45 transition-all"
                        style={{ width: `${autoPct}%`, backgroundColor: s.color }}
                      />
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      </div>
    </div>
  );
}
