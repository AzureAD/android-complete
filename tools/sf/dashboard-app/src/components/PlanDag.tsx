// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { useMemo } from "react";
import type { PlanPbiItem } from "../types";

export function groupPbisIntoWaves(pbis: PlanPbiItem[]): Array<[number, PlanPbiItem[]]> {
    const byId = new Map(pbis.map((p) => [p.localId, p]));
    const depth = new Map<string, number>();

    const getDepth = (id: string, seen = new Set<string>()): number => {
        if (depth.has(id)) return depth.get(id)!;
        if (seen.has(id)) return 0;
        seen.add(id);
        const item = byId.get(id);
        if (!item || !Array.isArray(item.dependsOn) || item.dependsOn.length === 0) {
            depth.set(id, 0);
            return 0;
        }
        const d = 1 + Math.max(...item.dependsOn.map((dep) => getDepth(typeof dep === "string" ? dep : dep.id, seen)));
        depth.set(id, d);
        return d;
    };

    const waves = new Map<number, PlanPbiItem[]>();
    for (const p of pbis) {
        const w = p.isPremortem ? 999 : getDepth(p.localId);
        const arr = waves.get(w) ?? [];
        arr.push(p);
        waves.set(w, arr);
    }
    return [...waves.entries()].sort((a, b) => a[0] - b[0]);
}

export function PlanDag({
    waves,
    onSelectPbi,
}: {
    waves: Array<[number, PlanPbiItem[]]>;
    onSelectPbi: (localId: string) => void;
}) {
    const layout = useMemo(() => {
        const colW = 276;
        const colGap = 80;
        const nodeH = 84;
        const rowGap = 22;
        const padX = 24;
        const padY = 28;

        const maxRows = Math.max(...waves.map(([, items]) => items.length), 1);
        const width = padX * 2 + waves.length * colW + Math.max(0, waves.length - 1) * colGap;
        const height = padY * 2 + maxRows * nodeH + Math.max(0, maxRows - 1) * rowGap + 22;

        const pos = new Map<string, { x: number; y: number; cy: number }>();
        const colHeaders: Array<{ x: number; y: number; label: string }> = [];
        const nodes: Array<{ pbi: PlanPbiItem; x: number; y: number; dotColor: string; shortTitle: string }> = [];

        waves.forEach(([wNum, items], colIdx) => {
            const x = padX + colIdx * (colW + colGap);
            const totalColH = items.length * nodeH + Math.max(0, items.length - 1) * rowGap;
            const startY = padY + 22 + (height - padY * 2 - 22 - totalColH) / 2;
            colHeaders.push({
                x,
                y: padY + 6,
                label: wNum === 999 ? "FINAL GATE" : `WAVE ${colIdx + 1}`,
            });
            items.forEach((p, rowIdx) => {
                const y = startY + rowIdx * (nodeH + rowGap);
                pos.set(p.localId, { x, y, cy: y + nodeH / 2 });
                const dotColor = p.isPremortem
                    ? "#c084fc"
                    : p.repository === "broker"
                      ? "#38bdf8"
                      : p.repository === "authenticator"
                        ? "#fbbf24"
                        : "#34d399";
                const shortTitle = p.title.length > 32 ? `${p.title.slice(0, 31)}…` : p.title;
                nodes.push({ pbi: p, x, y, dotColor, shortTitle });
            });
        });

        const edges: Array<{ key: string; d: string }> = [];
        for (const [, items] of waves) {
            for (const p of items) {
                const to = pos.get(p.localId);
                if (!to) continue;
                for (const dep of p.dependsOn || []) {
                    const depId = typeof dep === "string" ? dep : dep.id;
                    const from = pos.get(depId);
                    if (!from) continue;
                    const x1 = from.x + colW;
                    const y1 = from.cy;
                    const x2 = to.x;
                    const y2 = to.cy;
                    const mid = (x1 + x2) / 2;
                    edges.push({
                        key: `${depId}->${p.localId}`,
                        d: `M ${x1} ${y1} C ${mid} ${y1}, ${mid} ${y2}, ${x2 - 5} ${y2}`,
                    });
                }
            }
        }
        return { width, height, colW, nodeH, colHeaders, nodes, edges };
    }, [waves]);

    if (waves.length === 0) return null;

    return (
        <div className="sf-card overflow-hidden rounded-xl p-4">
            <div className="mb-3 flex items-center justify-between gap-2">
                <span className="text-[10.5px] font-semibold uppercase tracking-[0.09em] text-slate-400">
                    Execution Dependency Graph
                </span>
                <span className="text-[11.5px] text-slate-500">Click any node to jump to its PBI card</span>
            </div>
            <div className="overflow-x-auto">
                <svg
                    className="block h-auto w-full min-w-[540px]"
                    viewBox={`0 0 ${layout.width} ${layout.height}`}
                    xmlns="http://www.w3.org/2000/svg"
                >
                    <defs>
                        <linearGradient id="sfDagGrad" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2={layout.width} y2="0">
                            <stop offset="0%" stopColor="#818cf8" />
                            <stop offset="100%" stopColor="#38bdf8" />
                        </linearGradient>
                        <marker
                            id="sfDagArrow"
                            viewBox="0 0 10 10"
                            refX="8"
                            refY="5"
                            markerWidth="6"
                            markerHeight="6"
                            orient="auto-start-reverse"
                        >
                            <path d="M 0 1 L 10 5 L 0 9 z" fill="#38bdf8" />
                        </marker>
                    </defs>

                    {layout.edges.map((e) => (
                        <path
                            key={e.key}
                            d={e.d}
                            fill="none"
                            stroke="url(#sfDagGrad)"
                            strokeWidth="2"
                            strokeOpacity="0.85"
                            markerEnd="url(#sfDagArrow)"
                        />
                    ))}

                    {layout.colHeaders.map((h) => (
                        <text
                            key={`${h.x}-${h.label}`}
                            x={h.x}
                            y={h.y}
                            fill="#64748b"
                            fontSize="10"
                            fontWeight="700"
                            letterSpacing="1.1"
                        >
                            {h.label}
                        </text>
                    ))}

                    {layout.nodes.map(({ pbi, x, y, dotColor, shortTitle }) => (
                        <g
                            key={pbi.localId}
                            onClick={() => onSelectPbi(pbi.localId)}
                            className="group cursor-pointer"
                        >
                            <rect
                                x={x}
                                y={y}
                                width={layout.colW}
                                height={layout.nodeH}
                                rx="10"
                                fill="var(--sf-card-subtle)"
                                stroke="var(--sf-border-strong)"
                                strokeWidth="1.2"
                                className="transition-all group-hover:stroke-indigo-400"
                            />
                            <circle cx={x + 18} cy={y + 27} r="5" fill={dotColor} />
                            <text x={x + 32} y={y + 32} fill="var(--sf-ink)" fontSize="13.5" fontWeight="650">
                                {pbi.localId} · {pbi.repository}
                            </text>
                            <text x={x + 16} y={y + 58} fill="var(--sf-ink-2)" fontSize="12.5">
                                {shortTitle}
                            </text>
                        </g>
                    ))}
                </svg>
            </div>
        </div>
    );
}
