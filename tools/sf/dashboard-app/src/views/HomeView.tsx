// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import {
    AlertCircle,
    ArrowRight,
    CheckCircle2,
    Clock,
    Cpu,
    ExternalLink,
    GitPullRequest,
    Layers,
    PauseCircle,
    PlayCircle,
    Sparkles,
} from "lucide-react";
import { openExternalUrl } from "../api";
import { Badge, CopyButton, StatusBadge, StatusDot } from "../components/Badges";
import type { EnrichedRunSummary, FeatureLiveState, ManagedWorktreeSummary, WorkspaceAnalytics } from "../types";
import { formatCredits, formatDuration, formatRelativeTime, plural } from "../utils/format";
import type { UnifiedFeature } from "../utils/unified";

interface HomeViewProps {
    unifiedFeatures: UnifiedFeature[];
    runs: EnrichedRunSummary[];
    analytics: WorkspaceAnalytics | null;
    worktrees: ManagedWorktreeSummary[];
    onOpenFeature: (unifiedId: string, stage?: EnrichedRunSummary["workflow"], runId?: string) => void;
    onSelectNav: (nav: "features" | "analytics" | "worktrees") => void;
    onToast: (msg: string) => void;
}

export function HomeView({
    unifiedFeatures,
    runs,
    analytics,
    worktrees,
    onOpenFeature,
    onSelectNav,
    onToast,
}: HomeViewProps) {
    const attentionRuns = runs.filter(
        (r) => r.status === "running" || r.status === "paused" || r.status === "failed",
    );

    const readyPbis: Array<{ feature: FeatureLiveState; pbi: FeatureLiveState["children"][number] }> = [];
    const openPrs: Array<{ feature: FeatureLiveState; pr: FeatureLiveState["openCodePrs"][number]; isDesign: boolean }> = [];

    for (const uf of unifiedFeatures) {
        if (!uf.ado || uf.ado.stage === "complete") continue;
        for (const child of uf.ado.children) {
            if (child.isReady && !child.isDone) {
                readyPbis.push({ feature: uf.ado, pbi: child });
            }
        }
        for (const pr of uf.ado.designPrs) {
            if (pr.state !== "completed" && pr.state !== "MERGED" && pr.state !== "CLOSED" && pr.state !== "abandoned") {
                openPrs.push({ feature: uf.ado, pr, isDesign: true });
            }
        }
        for (const pr of uf.ado.openCodePrs) {
            openPrs.push({ feature: uf.ado, pr, isDesign: false });
        }
    }

    const recentRuns = runs.slice(0, 6);
    const activeFeatureCount = unifiedFeatures.filter((f) => !f.isComplete).length;

    const findUnifiedIdForRun = (run: EnrichedRunSummary): string => {
        const hit = unifiedFeatures.find((uf) => uf.runs.some((r) => r.id === run.id));
        return hit?.id ?? (run.featureId ? `ado:${run.featureId}` : `local:${run.id}`);
    };

    return (
        <div className="sf-fade-in mx-auto max-w-[1220px] space-y-6 p-6">
            {/* Calm Mission-Control Header */}
            <div className="flex flex-wrap items-end justify-between gap-4">
                <div>
                    <div className="text-xs font-semibold uppercase tracking-[0.08em] text-indigo-300">
                        Workspace Overview
                    </div>
                    <h1 className="mt-1 text-[26px] font-semibold tracking-[-0.02em] text-white">
                        Software Factory Home
                    </h1>
                    <p className="mt-1 text-[14px] text-slate-300">
                        Track active runs, ready-to-code PBIs, and open PRs across your Android Auth workspace.
                    </p>
                </div>
                <button
                    type="button"
                    onClick={() => onSelectNav("features")}
                    className="inline-flex h-9 items-center gap-2 rounded-lg border border-white/12 bg-white/[0.04] px-3.5 text-[13px] font-medium text-slate-200 transition hover:bg-white/[0.09] hover:text-white cursor-pointer"
                >
                    <Layers className="h-4 w-4 text-indigo-300" />
                    <span>Browse all features</span>
                    <ArrowRight className="h-3.5 w-3.5" />
                </button>
            </div>

            {/* Clean KPI Row */}
            <div className="grid grid-cols-2 gap-3.5 lg:grid-cols-4">
                <button
                    type="button"
                    onClick={() => onSelectNav("features")}
                    className="sf-card flex flex-col rounded-xl p-4 text-left transition hover:border-indigo-400/35 cursor-pointer"
                >
                    <div className="flex items-center justify-between text-xs font-semibold uppercase tracking-wider text-slate-400">
                        <span>Active Features</span>
                        <Layers className="h-4 w-4 text-indigo-400" />
                    </div>
                    <div className="mt-2 text-[28px] font-semibold text-white tabular-nums">{activeFeatureCount}</div>
                    <div className="mt-1 text-xs text-slate-400 tabular-nums">
                        {unifiedFeatures.length} total · {readyPbis.length} PBIs ready
                    </div>
                </button>

                <div className="sf-card flex flex-col rounded-xl p-4">
                    <div className="flex items-center justify-between text-xs font-semibold uppercase tracking-wider text-slate-400">
                        <span>Open PRs</span>
                        <GitPullRequest className="h-4 w-4 text-sky-400" />
                    </div>
                    <div className="mt-2 text-[28px] font-semibold text-white tabular-nums">{openPrs.length}</div>
                    <div className="mt-1 text-xs text-slate-400 tabular-nums">
                        {attentionRuns.length > 0 ? `${attentionRuns.length} run(s) need attention` : "All local runs healthy"}
                    </div>
                </div>

                <button
                    type="button"
                    onClick={() => onSelectNav("analytics")}
                    className="sf-card flex flex-col rounded-xl p-4 text-left transition hover:border-indigo-400/35 cursor-pointer"
                >
                    <div className="flex items-center justify-between text-xs font-semibold uppercase tracking-wider text-slate-400">
                        <span>Local AI Credits</span>
                        <Sparkles className="h-4 w-4 text-violet-400" />
                    </div>
                    <div className="mt-2 text-[28px] font-semibold text-white tabular-nums">
                        {formatCredits(analytics?.totalCredits ?? 0, "0 cr")}
                    </div>
                    <div className="mt-1 text-xs text-slate-400 tabular-nums">
                        {plural(analytics?.totalRuns ?? runs.length, "run")} · {plural(analytics?.totalSubagents ?? 0, "specialist")}
                    </div>
                </button>

                <button
                    type="button"
                    onClick={() => onSelectNav("worktrees")}
                    className="sf-card flex flex-col rounded-xl p-4 text-left transition hover:border-indigo-400/35 cursor-pointer"
                >
                    <div className="flex items-center justify-between text-xs font-semibold uppercase tracking-wider text-slate-400">
                        <span>Isolated Worktrees</span>
                        <Cpu className="h-4 w-4 text-emerald-400" />
                    </div>
                    <div className="mt-2 text-[28px] font-semibold text-white tabular-nums">{worktrees.length}</div>
                    <div className="mt-1 text-xs text-slate-400 tabular-nums">
                        {worktrees.filter((w) => w.dirtyCount > 0).length} with uncommitted edits
                    </div>
                </button>
            </div>

            {/* Needs Attention (Running / Paused / Failed) */}
            {attentionRuns.length > 0 && (
                <section className="space-y-2.5">
                    <h2 className="flex items-center gap-2 text-xs font-semibold uppercase tracking-[0.08em] text-amber-300">
                        <AlertCircle className="h-4 w-4" />
                        <span>Needs Attention ({attentionRuns.length})</span>
                    </h2>
                    <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                        {attentionRuns.map((run) => (
                            <div
                                key={run.id}
                                className="sf-card flex items-center justify-between gap-3 rounded-xl border-amber-400/30 p-4"
                            >
                                <div className="min-w-0 space-y-1">
                                    <div className="flex items-center gap-2">
                                        {run.status === "paused" ? (
                                            <PauseCircle className="h-4 w-4 shrink-0 text-amber-400" />
                                        ) : run.status === "failed" ? (
                                            <AlertCircle className="h-4 w-4 shrink-0 text-rose-400" />
                                        ) : (
                                            <PlayCircle className="h-4 w-4 shrink-0 text-sky-400" />
                                        )}
                                        <span className="truncate text-[14px] font-semibold text-white">
                                            {run.displayTitle}
                                        </span>
                                    </div>
                                    <div className="flex items-center gap-2 text-xs text-slate-400">
                                        <Badge tone="indigo" className="font-mono">{run.workflow}</Badge>
                                        <StatusBadge status={run.status} />
                                        <span>{run.phase}</span>
                                    </div>
                                </div>
                                <button
                                    type="button"
                                    onClick={() => onOpenFeature(findUnifiedIdForRun(run), run.workflow, run.id)}
                                    className="inline-flex h-9 shrink-0 items-center gap-1.5 rounded-lg border border-indigo-400/40 bg-indigo-500/18 px-3 text-xs font-medium text-indigo-100 hover:bg-indigo-500/28 cursor-pointer"
                                >
                                    <span>Inspect</span>
                                    <ArrowRight className="h-3.5 w-3.5" />
                                </button>
                            </div>
                        ))}
                    </div>
                </section>
            )}

            {/* Two-Column Action Grid: Ready to Code PBIs + Recent Local Runs */}
            <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
                {/* Ready to Code PBIs */}
                <section className="sf-card flex flex-col overflow-hidden rounded-xl">
                    <div className="flex items-center justify-between border-b border-white/[0.07] px-5 py-3.5">
                        <div className="flex items-center gap-2">
                            <CheckCircle2 className="h-4 w-4 text-emerald-400" />
                            <h2 className="text-[14px] font-semibold text-white">Ready to Code</h2>
                            <span className="rounded-full bg-emerald-500/15 px-2 py-0.5 font-mono text-xs text-emerald-300 tabular-nums">
                                {readyPbis.length}
                            </span>
                        </div>
                        <span className="text-xs text-slate-400">Unblocked PBIs</span>
                    </div>

                    {readyPbis.length === 0 ? (
                        <div className="px-5 py-10 text-center text-[13.5px] text-slate-400">
                            No unblocked PBIs waiting right now. Select a feature to run <code className="text-indigo-300">/sf-design</code> or{" "}
                            <code className="text-indigo-300">/sf-plan</code>.
                        </div>
                    ) : (
                        <div className="divide-y divide-white/[0.06]">
                            {readyPbis.slice(0, 6).map(({ feature, pbi }) => {
                                const pbiAdoUrl =
                                    pbi.adoUrl ||
                                    `${feature.adoUrl.replace(/\/_workitems\/edit\/\d+$/, "")}/_workitems/edit/${pbi.id}`;
                                return (
                                    <div key={pbi.id} className="flex items-center justify-between gap-3 px-5 py-3.5 hover:bg-white/[0.025]">
                                        <div className="min-w-0 flex-1">
                                            <div className="flex flex-wrap items-center gap-1.5">
                                                <button
                                                    type="button"
                                                    onClick={() => openExternalUrl(pbiAdoUrl)}
                                                    title={`Open PBI AB#${pbi.id} in Azure DevOps`}
                                                    className="inline-flex items-center gap-1 rounded border border-indigo-400/25 bg-indigo-500/12 px-1.5 py-0.5 font-mono text-xs font-medium text-indigo-300 transition hover:border-indigo-400/50 hover:bg-indigo-500/22 cursor-pointer"
                                                >
                                                    <span>AB#{pbi.id}</span>
                                                    <ExternalLink className="h-3 w-3 opacity-80" />
                                                </button>
                                                {pbi.repository && <Badge tone="cyan">{pbi.repository}</Badge>}
                                            </div>
                                            <button
                                                type="button"
                                                onClick={() => onOpenFeature(`ado:${feature.featureId}`)}
                                                className="mt-1 block w-full text-left cursor-pointer"
                                            >
                                                <div className="truncate text-[13.5px] font-medium text-slate-100 hover:text-indigo-200">
                                                    {pbi.title}
                                                </div>
                                                <div className="mt-0.5 truncate text-xs text-slate-400">
                                                    Feature AB#{feature.featureId} · {feature.title}
                                                </div>
                                            </button>
                                        </div>
                                        <CopyButton
                                            text={`/sf-code pbiId:${pbi.id}`}
                                            label="/sf-code"
                                            onCopied={onToast}
                                            className="shrink-0 py-1.5 px-2.5 text-xs"
                                        />
                                    </div>
                                );
                            })}
                        </div>
                    )}
                </section>

                {/* Recent Local Runs */}
                <section className="sf-card flex flex-col overflow-hidden rounded-xl">
                    <div className="flex items-center justify-between border-b border-white/[0.07] px-5 py-3.5">
                        <div className="flex items-center gap-2">
                            <Clock className="h-4 w-4 text-indigo-400" />
                            <h2 className="text-[14px] font-semibold text-white">Recent Local Runs</h2>
                            <span className="rounded-full bg-indigo-500/15 px-2 py-0.5 font-mono text-xs text-indigo-300 tabular-nums">
                                {runs.length}
                            </span>
                        </div>
                        <span className="text-xs text-slate-400">Click to inspect</span>
                    </div>

                    {recentRuns.length === 0 ? (
                        <div className="px-5 py-10 text-center text-[13.5px] text-slate-400">
                            No local runs yet. Start any workflow from Copilot Chat (<code className="text-indigo-300">/sf-design</code>,{" "}
                            <code className="text-indigo-300">/sf-plan</code>, <code className="text-indigo-300">/sf-code</code>).
                        </div>
                    ) : (
                        <div className="divide-y divide-white/[0.06]">
                            {recentRuns.map((run) => (
                                <button
                                    key={run.id}
                                    type="button"
                                    onClick={() => onOpenFeature(findUnifiedIdForRun(run), run.workflow, run.id)}
                                    className="flex w-full items-center justify-between gap-3 px-5 py-3.5 text-left transition hover:bg-white/[0.03] cursor-pointer"
                                >
                                    <div className="min-w-0 flex-1">
                                        <div className="flex items-center gap-2">
                                            <StatusDot
                                                tone={
                                                    run.status === "completed"
                                                        ? "emerald"
                                                        : run.status === "running"
                                                          ? "cyan"
                                                          : run.status === "failed"
                                                            ? "rose"
                                                            : "amber"
                                                }
                                                pulse={run.status === "running"}
                                            />
                                            <span className="truncate text-[13.5px] font-medium text-slate-100">
                                                {run.displayTitle}
                                            </span>
                                        </div>
                                        <div className="mt-1 flex flex-wrap items-center gap-2 pl-4 text-xs text-slate-400 tabular-nums">
                                            <span className="font-mono text-indigo-300">{run.workflow}</span>
                                            {run.repo && <span>· {run.repo}</span>}
                                            <span>· {formatDuration(run.durationMs)}</span>
                                            {run.usage.totalCredits > 0 && (
                                                <span className="font-mono text-indigo-300/90">
                                                    · {formatCredits(run.usage.totalCredits)}
                                                </span>
                                            )}
                                            <span>· {formatRelativeTime(run.updatedAt)}</span>
                                        </div>
                                    </div>
                                    <ArrowRight className="h-4 w-4 shrink-0 text-slate-500" />
                                </button>
                            ))}
                        </div>
                    )}
                </section>
            </div>

            {/* Active Pull Requests */}
            {openPrs.length > 0 && (
                <section className="sf-card overflow-hidden rounded-xl">
                    <div className="flex items-center justify-between border-b border-white/[0.07] px-5 py-3.5">
                        <div className="flex items-center gap-2">
                            <GitPullRequest className="h-4 w-4 text-sky-400" />
                            <h2 className="text-[14px] font-semibold text-white">Active Pull Requests</h2>
                            <span className="rounded-full bg-sky-500/15 px-2 py-0.5 font-mono text-xs text-sky-300 tabular-nums">
                                {openPrs.length}
                            </span>
                        </div>
                    </div>
                    <div className="divide-y divide-white/[0.06]">
                        {openPrs.slice(0, 6).map(({ feature, pr, isDesign }) => (
                            <div key={pr.url} className="flex flex-wrap items-center justify-between gap-3 px-5 py-3">
                                <div className="min-w-0 flex-1">
                                    <div className="flex flex-wrap items-center gap-2">
                                        <Badge tone={isDesign ? "violet" : "cyan"}>
                                            {isDesign ? "Design PR" : "Code PR"}
                                        </Badge>
                                        <span className="font-mono text-xs text-slate-300">
                                            {pr.repoSlug}#{pr.prNumber}
                                        </span>
                                        <span className="truncate text-[13.5px] font-medium text-slate-100">
                                            {pr.title || feature.title}
                                        </span>
                                    </div>
                                    <div className="mt-0.5 text-xs text-slate-400">
                                        AB#{feature.featureId} · {feature.title}
                                    </div>
                                </div>
                                <div className="flex items-center gap-2">
                                    <CopyButton
                                        text={`/sf-watch prUrl:${pr.url}`}
                                        label="/sf-watch"
                                        onCopied={onToast}
                                        className="py-1.5 px-2.5 text-xs"
                                    />
                                    <button
                                        type="button"
                                        onClick={() => openExternalUrl(pr.url)}
                                        className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-sky-400/35 bg-sky-500/12 px-2.5 text-xs font-medium text-sky-200 hover:bg-sky-500/22 cursor-pointer"
                                    >
                                        <ExternalLink className="h-3.5 w-3.5" />
                                        <span>Open</span>
                                    </button>
                                </div>
                            </div>
                        ))}
                    </div>
                </section>
            )}
        </div>
    );
}
