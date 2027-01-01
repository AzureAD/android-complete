// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { Check, LayoutList, Loader2, X } from "lucide-react";
import type { EnrichedRunSummary, FeatureLiveState, WorkflowKind } from "../types";
import { formatDuration, RETIRE_STAGE_META, STAGE_ORDER } from "../utils/format";

export type FeatureStageTab = "overview" | WorkflowKind;

interface PipelineRailProps {
    showOverview: boolean;
    activeTab: FeatureStageTab;
    onSelect: (tab: FeatureStageTab) => void;
    stages: Record<WorkflowKind, EnrichedRunSummary[]>;
    ado: FeatureLiveState | null;
}

function stageDoneFromAdo(wf: WorkflowKind, ado: FeatureLiveState | null): "done" | "active" | "idle" {
    if (!ado) return "idle";
    if (wf === "sf-design") {
        if (ado.stage === "needs-design") return "idle";
        if (ado.stage === "design-in-review") return "active";
        return "done";
    }
    if (wf === "sf-plan") {
        if (ado.children.length > 0) return "done";
        return "idle";
    }
    if (wf === "sf-code") {
        if (ado.stage === "complete") return "done";
        if (ado.openCodePrs.length > 0 || ado.children.some((c) => c.isDone)) return "active";
        return "idle";
    }
    if (wf === "sf-watch") {
        if (ado.stage === "complete") return "done";
        if (ado.openCodePrs.length > 0) return "active";
        return "idle";
    }
    return "idle";
}

/**
 * Slim single-row connected pipeline stepper (~48px tall) replacing 4 tall stacked boxes.
 * Reclaims substantial vertical space so Designs, Diffs, Plan DAGs, and Transcripts stay front and center.
 */
export function PipelineRail({ showOverview, activeTab, onSelect, stages, ado }: PipelineRailProps) {
    const isRetirementFlow =
        (stages["sf-retire"]?.length ?? 0) > 0 ||
        Boolean(ado?.nextCommand?.startsWith("/sf-retire"));
    const visibleStages = isRetirementFlow
        ? [
              RETIRE_STAGE_META,
              { ...STAGE_ORDER[3], num: 2 },
          ]
        : STAGE_ORDER;

    return (
        <div className="sf-card-subtle flex flex-wrap items-center gap-1.5 rounded-xl px-2.5 py-2">
            {showOverview && (
                <>
                    <button
                        type="button"
                        onClick={() => onSelect("overview")}
                        className={`inline-flex items-center gap-2 rounded-lg px-3 py-1.5 text-[13px] font-medium transition cursor-pointer ${
                            activeTab === "overview"
                                ? "bg-indigo-500/18 text-indigo-100 border border-indigo-400/40"
                                : "text-slate-300 hover:bg-white/[0.05] hover:text-white border border-transparent"
                        }`}
                    >
                        <LayoutList className="h-4 w-4" />
                        <span>Overview</span>
                    </button>
                    <span className="mx-1 h-5 w-px bg-white/10" />
                </>
            )}

            <div className="flex flex-1 flex-wrap items-center gap-1">
                {visibleStages.map((s, idx) => {
                    const localList = stages[s.wf] || [];
                    const latest = localList[0];
                    const adoState = stageDoneFromAdo(s.wf, ado);
                    const selected = activeTab === s.wf;

                    const state: "done" | "running" | "failed" | "paused" | "active" | "idle" = latest
                        ? latest.status === "completed"
                            ? "done"
                            : latest.status === "running"
                              ? "running"
                              : latest.status === "failed"
                                ? "failed"
                                : latest.status === "paused"
                                  ? "paused"
                                  : "idle"
                        : adoState;

                    const totalMs = localList.reduce((acc, r) => acc + (r.durationMs || 0), 0);
                    const subMeta = latest
                        ? totalMs > 0
                            ? formatDuration(totalMs)
                            : latest.status
                        : adoState === "done"
                          ? "ADO"
                          : adoState === "active"
                            ? "active"
                            : "";

                    const circleCls =
                        state === "done"
                            ? "bg-emerald-500/20 text-emerald-300 border-emerald-400/45"
                            : state === "running" || state === "active"
                              ? "bg-sky-500/20 text-sky-300 border-sky-400/45"
                              : state === "failed"
                                ? "bg-rose-500/20 text-rose-300 border-rose-400/45"
                                : state === "paused"
                                  ? "bg-amber-500/20 text-amber-300 border-amber-400/45"
                                  : "bg-white/[0.04] text-slate-400 border-white/12";

                    return (
                        <div key={s.wf} className="flex items-center gap-1">
                            <button
                                type="button"
                                onClick={() => onSelect(s.wf)}
                                className={`inline-flex items-center gap-2 rounded-lg border px-3 py-1.5 text-[13px] font-medium transition cursor-pointer ${
                                    selected
                                        ? "border-indigo-400/45 bg-indigo-500/18 text-white"
                                        : state !== "idle"
                                          ? "border-transparent text-slate-200 hover:bg-white/[0.05] hover:text-white"
                                          : "border-transparent text-slate-400 hover:bg-white/[0.04] hover:text-slate-200"
                                }`}
                            >
                                <span
                                    className={`flex h-5 w-5 shrink-0 items-center justify-center rounded-full border text-[11px] font-semibold tabular-nums ${circleCls}`}
                                >
                                    {state === "done" ? (
                                        <Check className="h-3 w-3" />
                                    ) : state === "running" ? (
                                        <Loader2 className="h-3 w-3 animate-spin" />
                                    ) : state === "failed" ? (
                                        <X className="h-3 w-3" />
                                    ) : (
                                        s.num
                                    )}
                                </span>
                                <span>{s.short}</span>
                                {localList.length > 1 && (
                                    <span className="rounded bg-white/[0.09] px-1.5 py-px font-mono text-[11px] text-slate-200">
                                        ×{localList.length}
                                    </span>
                                )}
                                {subMeta && (
                                    <span className="hidden sm:inline font-mono text-[11.5px] text-slate-400 tabular-nums">
                                        {subMeta}
                                    </span>
                                )}
                            </button>

                            {idx < visibleStages.length - 1 && (
                                <span
                                    className={`hidden md:block h-[1.5px] w-5 rounded-full ${
                                        state === "done" ? "bg-emerald-400/40" : "bg-white/10"
                                    }`}
                                />
                            )}
                        </div>
                    );
                })}
            </div>
        </div>
    );
}
