// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { Activity, Clock, Cpu, Sparkles } from "lucide-react";
import { useState } from "react";
import type { WorkspaceAnalytics, WorkflowKind } from "../types";
import { formatCredits, formatDuration, plural } from "../utils/format";
import { EmptyState } from "../components/Badges";

const STAGE_COLORS: Record<WorkflowKind, { stroke: string; dot: string; label: string }> = {
    "sf-design": { stroke: "#a78bfa", dot: "bg-violet-400", label: "Design" },
    "sf-plan": { stroke: "#38bdf8", dot: "bg-sky-400", label: "Plan" },
    "sf-code": { stroke: "#34d399", dot: "bg-emerald-400", label: "Code" },
    "sf-watch": { stroke: "#fbbf24", dot: "bg-amber-400", label: "Watch" },
    "sf-retire": { stroke: "#f472b6", dot: "bg-pink-400", label: "Retire" },
};

export function AnalyticsView({ analytics }: { analytics: WorkspaceAnalytics | null }) {
    const [mode, setMode] = useState<"credits" | "time">("credits");
    const [hovered, setHovered] = useState<WorkflowKind | null>(null);

    if (!analytics) {
        return <EmptyState title="Loading analytics..." />;
    }

    const useCredits = mode === "credits" && analytics.totalCredits > 0;
    const radius = 64;
    const circumference = 2 * Math.PI * radius;

    let offset = 0;
    const segments = analytics.stages.map((st) => {
        const pct = useCredits ? st.creditSharePct : st.timeSharePct;
        const len = (pct / 100) * circumference;
        const seg = { ...st, pct, len, offset, color: STAGE_COLORS[st.workflow] };
        offset += len;
        return seg;
    });

    const hoveredSeg = hovered ? segments.find((s) => s.workflow === hovered) : null;

    return (
        <div className="sf-fade-in mx-auto max-w-[1160px] space-y-6 p-6">
            <div>
                <div className="text-xs font-semibold uppercase tracking-[0.08em] text-indigo-300">
                    Workspace Telemetry
                </div>
                <h1 className="mt-1 text-[26px] font-semibold tracking-[-0.02em] text-white">
                    Software Factory Analytics
                </h1>
                <p className="mt-1 text-[13.5px] text-slate-300">
                    AI credit attribution, specialist activity, cycle times, and independent review first-pass rates across local runs.
                </p>
            </div>

            {/* KPI Row */}
            <div className="grid grid-cols-2 gap-3.5 lg:grid-cols-4">
                <div className="sf-card rounded-xl p-4">
                    <div className="flex items-center justify-between text-xs font-semibold uppercase tracking-wider text-slate-400">
                        <span>Total AI Credits</span>
                        <Sparkles className="h-[18px] w-[18px] text-indigo-400" />
                    </div>
                    <div className="mt-2 text-[28px] font-semibold text-white tabular-nums">
                        {formatCredits(analytics.totalCredits, "0 cr")}
                    </div>
                    <div className="mt-1 text-[13px] text-slate-300 tabular-nums">
                        {plural(analytics.totalSubagents, "specialist subagent")}
                    </div>
                </div>

                <div className="sf-card rounded-xl p-4">
                    <div className="flex items-center justify-between text-xs font-semibold uppercase tracking-wider text-slate-400">
                        <span>Total Runs</span>
                        <Activity className="h-[18px] w-[18px] text-emerald-400" />
                    </div>
                    <div className="mt-2 text-[28px] font-semibold text-white tabular-nums">
                        {analytics.totalRuns}
                    </div>
                    <div className="mt-1 text-[13px] text-slate-300 tabular-nums">
                        {analytics.completedRuns} passed · {analytics.failedRuns} failed · {analytics.activeRuns} active
                    </div>
                </div>

                <div className="sf-card rounded-xl p-4">
                    <div className="flex items-center justify-between text-xs font-semibold uppercase tracking-wider text-slate-400">
                        <span>Cumulative Duration</span>
                        <Clock className="h-[18px] w-[18px] text-sky-400" />
                    </div>
                    <div className="mt-2 text-[28px] font-semibold text-white tabular-nums">
                        {formatDuration(analytics.totalDurationMs)}
                    </div>
                    <div className="mt-1 text-[13px] text-slate-300 tabular-nums">
                        Avg {formatDuration(analytics.totalRuns ? analytics.totalDurationMs / analytics.totalRuns : 0)} / run
                    </div>
                </div>

                <div className="sf-card rounded-xl p-4">
                    <div className="flex items-center justify-between text-xs font-semibold uppercase tracking-wider text-slate-400">
                        <span>Avg Credits / Run</span>
                        <Cpu className="h-[18px] w-[18px] text-violet-400" />
                    </div>
                    <div className="mt-2 text-[28px] font-semibold text-white tabular-nums">
                        {formatCredits(analytics.totalRuns ? analytics.totalCredits / analytics.totalRuns : 0)}
                    </div>
                    <div className="mt-1 text-[13px] text-slate-300 tabular-nums">
                        {analytics.pausedRuns} paused awaiting human gate
                    </div>
                </div>
            </div>

            {/* Donut + Stage Breakdown */}
            <div className="grid grid-cols-1 gap-5 lg:grid-cols-[340px_minmax(0,1fr)]">
                <div className="sf-card flex flex-col items-center rounded-xl p-5">
                    <div className="mb-4 flex w-full items-center justify-between">
                        <span className="text-xs font-semibold text-slate-200">Distribution by Stage</span>
                        <div className="inline-flex rounded-lg border border-white/[0.08] bg-black/30 p-0.5 text-[11px]">
                            <button
                                type="button"
                                onClick={() => setMode("credits")}
                                className={`rounded-md px-2 py-0.5 font-medium transition cursor-pointer ${
                                    mode === "credits" ? "bg-indigo-500/25 text-indigo-200" : "text-slate-400 hover:text-slate-200"
                                }`}
                            >
                                Credits
                            </button>
                            <button
                                type="button"
                                onClick={() => setMode("time")}
                                className={`rounded-md px-2 py-0.5 font-medium transition cursor-pointer ${
                                    mode === "time" ? "bg-indigo-500/25 text-indigo-200" : "text-slate-400 hover:text-slate-200"
                                }`}
                            >
                                Time
                            </button>
                        </div>
                    </div>

                    <div className="relative flex h-44 w-44 items-center justify-center">
                        <svg viewBox="0 0 160 160" className="h-44 w-44 -rotate-90">
                            <circle
                                cx="80"
                                cy="80"
                                r={radius}
                                fill="none"
                                stroke="rgba(255,255,255,0.06)"
                                strokeWidth="16"
                            />
                            {segments.map((seg) =>
                                seg.len > 0 ? (
                                    <circle
                                        key={seg.workflow}
                                        cx="80"
                                        cy="80"
                                        r={radius}
                                        fill="none"
                                        stroke={seg.color.stroke}
                                        strokeWidth={hovered === seg.workflow ? 19 : 16}
                                        strokeDasharray={`${seg.len} ${circumference}`}
                                        strokeDashoffset={-seg.offset}
                                        strokeLinecap="butt"
                                        onMouseEnter={() => setHovered(seg.workflow)}
                                        onMouseLeave={() => setHovered(null)}
                                        className="transition-all duration-150 cursor-pointer"
                                    />
                                ) : null,
                            )}
                        </svg>
                        <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center text-center">
                            <div className="text-lg font-semibold text-slate-50 tabular-nums">
                                {hoveredSeg
                                    ? useCredits
                                        ? formatCredits(hoveredSeg.totalCredits)
                                        : formatDuration(hoveredSeg.totalDurationMs)
                                    : useCredits
                                      ? formatCredits(analytics.totalCredits, "0 cr")
                                      : formatDuration(analytics.totalDurationMs)}
                            </div>
                            <div className="text-[11px] text-slate-400">
                                {hoveredSeg ? `${hoveredSeg.color.label} · ${hoveredSeg.pct}%` : useCredits ? "Total credits" : "Total time"}
                            </div>
                        </div>
                    </div>

                    <div className="mt-4 w-full space-y-2">
                        {segments.map((seg) => (
                            <div
                                key={seg.workflow}
                                onMouseEnter={() => setHovered(seg.workflow)}
                                onMouseLeave={() => setHovered(null)}
                                className={`flex items-center justify-between rounded-lg px-2.5 py-1.5 text-xs transition ${
                                    hovered === seg.workflow ? "bg-white/[0.06]" : ""
                                }`}
                            >
                                <span className="flex items-center gap-2 text-slate-200">
                                    <span className={`h-2.5 w-2.5 rounded-full ${seg.color.dot}`} />
                                    <span className="font-medium">{seg.color.label}</span>
                                </span>
                                <span className="font-mono text-[11.5px] text-slate-400 tabular-nums">
                                    {useCredits ? formatCredits(seg.totalCredits) : formatDuration(seg.totalDurationMs)} ({seg.pct}%)
                                </span>
                            </div>
                        ))}
                    </div>
                </div>

                {/* Per-Stage Matrix */}
                <div className="sf-card overflow-hidden rounded-xl">
                    <div className="border-b border-white/[0.08] px-5 py-4 text-sm font-semibold text-slate-100">
                        Per-Stage Performance Breakdown
                    </div>
                    <div className="overflow-x-auto">
                        <table className="w-full text-left text-[13.5px]">
                            <thead>
                                <tr className="border-b border-white/[0.08] bg-white/[0.025] text-xs uppercase tracking-wider text-slate-300">
                                    <th className="px-4 py-3.5 font-semibold">Workflow</th>
                                    <th className="px-4 py-3.5 font-semibold">Runs</th>
                                    <th className="px-4 py-3.5 font-semibold">Specialists</th>
                                    <th className="px-4 py-3.5 font-semibold">AI Credits</th>
                                    <th className="px-4 py-3.5 font-semibold">Avg Duration</th>
                                    <th className="px-4 py-3.5 font-semibold">1st-Pass GO</th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-white/[0.06] tabular-nums">
                                {analytics.stages.map((st) => (
                                    <tr key={st.workflow} className="hover:bg-white/[0.03]">
                                        <td className="px-4 py-3.5 font-medium text-white whitespace-nowrap">
                                            <span className="inline-flex items-center gap-2">
                                                <span className={`h-2.5 w-2.5 rounded-full ${STAGE_COLORS[st.workflow].dot}`} />
                                                <code className="text-[13px]">{st.workflow}</code>
                                            </span>
                                        </td>
                                        <td className="px-4 py-3.5 text-slate-200 whitespace-nowrap">
                                            {st.runs}{" "}
                                            <span className="text-slate-400">
                                                ({st.completed} ok{st.failed ? `, ${st.failed} fail` : ""})
                                            </span>
                                        </td>
                                        <td className="px-4 py-3.5 text-slate-200">{st.subagentCount}</td>
                                        <td className="px-4 py-3.5 font-mono text-indigo-300 whitespace-nowrap">
                                            {formatCredits(st.totalCredits)}
                                        </td>
                                        <td className="px-4 py-3.5 text-slate-200 whitespace-nowrap">{formatDuration(st.avgDurationMs)}</td>
                                        <td className="px-4 py-3.5">
                                            {st.firstPassRatePct !== null ? (
                                                <span className="font-mono text-emerald-300">{st.firstPassRatePct}%</span>
                                            ) : (
                                                <span className="text-slate-400">—</span>
                                            )}
                                        </td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                </div>
            </div>
        </div>
    );
}
