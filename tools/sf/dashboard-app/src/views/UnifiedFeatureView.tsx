// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import {
    CheckCircle2,
    Circle,
    Clock,
    ExternalLink,
    GitPullRequest,
    Layers,
    PlayCircle,
    Sparkles,
    User,
} from "lucide-react";
import { useEffect, useState } from "react";
import { openExternalUrl } from "../api";
import { Badge, CopyButton, EmptyState } from "../components/Badges";
import { MarkdownView } from "../components/MarkdownView";
import { PipelineRail, type FeatureStageTab } from "../components/PipelineRail";
import type {
    ManagedWorktreeSummary,
    QaPinnedContext,
    RunDetailResponse,
    RunTranscriptResponse,
    WorkflowKind,
} from "../types";
import { formatCredits, formatDuration, plural, RETIRE_STAGE_META, STAGE_ORDER } from "../utils/format";
import type { UnifiedFeature } from "../utils/unified";
import { RunExplorer } from "./RunStudioView";

type OverviewSubTab = "pbis" | "spec" | "design-prs";

function defaultOverviewTab(feature: UnifiedFeature): OverviewSubTab {
    if (!feature.ado) return "spec";
    // Smart default: if no PBIs and no Design PRs exist yet, open Spec & AC directly instead of an empty PBI void!
    if (feature.ado.children.length === 0 && feature.ado.designPrs.length === 0) {
        return "spec";
    }
    if (feature.ado.children.length === 0 && feature.ado.designPrs.length > 0) {
        return "design-prs";
    }
    return "pbis";
}

function defaultStageTab(feature: UnifiedFeature): FeatureStageTab {
    // If purely local, jump straight to its latest local workflow stage;
    // If ADO or hybrid, open Overview (or latest active run if running/paused/failed)
    if (!feature.ado && feature.localGroup) {
        return feature.localGroup.latestWorkflow;
    }
    if (
        feature.localGroup &&
        (feature.localGroup.status === "running" ||
            feature.localGroup.status === "paused" ||
            feature.localGroup.status === "failed")
    ) {
        return feature.localGroup.latestWorkflow;
    }
    return "overview";
}

export function UnifiedFeatureView({
    feature,
    stageTab,
    selectedRunId,
    onSelectStageTab,
    onSelectRunId,
    runDetails,
    artifactsByRun,
    loadingRunId,
    transcriptByRun,
    transcriptLoadingRunId,
    worktrees,
    onEnsureRun,
    onEnsureTranscript,
    onAsk,
    onToast,
}: {
    feature: UnifiedFeature | null;
    stageTab: FeatureStageTab;
    selectedRunId: string | null;
    onSelectStageTab: (tab: FeatureStageTab) => void;
    onSelectRunId: (runId: string) => void;
    runDetails: Record<string, RunDetailResponse>;
    artifactsByRun: Record<string, Record<string, string>>;
    loadingRunId: string | null;
    transcriptByRun: Record<string, RunTranscriptResponse>;
    transcriptLoadingRunId: string | null;
    worktrees: ManagedWorktreeSummary[];
    onEnsureRun: (runId: string) => void;
    onEnsureTranscript: (runId: string, agentId?: string | null) => void;
    onAsk: (pinned: QaPinnedContext | null, runId?: string) => void;
    onToast: (msg: string) => void;
}) {
    const [overviewTab, setOverviewTab] = useState<OverviewSubTab>("pbis");

    useEffect(() => {
        if (!feature) return;
        setOverviewTab(defaultOverviewTab(feature));
    }, [feature?.id]);

    const ado = feature?.ado ?? null;
    const isStageMode = stageTab !== "overview";
    const stageRuns = feature && isStageMode ? feature.stages[stageTab as WorkflowKind] || [] : [];
    const activeRun = stageRuns.find((r) => r.id === selectedRunId) || stageRuns[0] || null;
    const activeRunId = activeRun?.id ?? null;
    const hasActiveRunDetail = Boolean(activeRunId && runDetails[activeRunId]);

    useEffect(() => {
        if (activeRunId && !hasActiveRunDetail) {
            onEnsureRun(activeRunId);
        }
    }, [activeRunId, hasActiveRunDetail, onEnsureRun]);

    if (!feature) {
        return (
            <div className="mx-auto max-w-[1160px] p-6">
                <EmptyState
                    icon={<Layers className="h-9 w-9" />}
                    title="Select a feature from the sidebar"
                    description="Every ADO-tracked and local Software Factory feature appears in one unified list. Pin any ADO Feature ID to inspect its live status."
                />
            </div>
        );
    }

    const donePbis = ado ? ado.children.filter((c) => c.isDone).length : 0;
    const isZeroAdo = Boolean(ado && ado.children.length === 0 && ado.designPrs.length === 0 && ado.openCodePrs.length === 0);

    const overviewTabs: Array<{ id: OverviewSubTab; label: string; count?: number }> = [
        { id: "pbis", label: "Child PBIs & PRs", count: ado?.children.length ?? 0 },
        { id: "design-prs", label: "Design PRs", count: ado?.designPrs.length ?? 0 },
        { id: "spec", label: "Description & AC" },
    ];

    return (
        <div className="sf-fade-in mx-auto max-w-[1260px] space-y-4 px-6 py-5">
            {/* Compact, Calm Feature Header */}
            <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0 flex-1 space-y-1.5">
                    <div className="flex flex-wrap items-center gap-2">
                        {feature.featureId ? (
                            <Badge tone="indigo" className="font-mono">
                                AB#{feature.featureId}
                            </Badge>
                        ) : (
                            <Badge tone="violet">Local Feature</Badge>
                        )}
                        <Badge tone={feature.statusTone}>{feature.statusLabel}</Badge>
                        {ado && <Badge tone="slate">{ado.state}</Badge>}
                        {feature.repos.map((r) => (
                            <Badge key={r} tone="cyan">
                                {r}
                            </Badge>
                        ))}
                        {ado?.assignedTo && (
                            <span className="inline-flex items-center gap-1 text-xs text-slate-400">
                                <User className="h-3.5 w-3.5" />
                                {ado.assignedTo}
                            </span>
                        )}
                    </div>

                    <h1 className="text-[24px] font-semibold leading-snug tracking-[-0.02em] text-white">
                        {feature.title}
                    </h1>

                    <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400 tabular-nums">
                        {ado?.areaPath && <span>{ado.areaPath}</span>}
                        {feature.hasLocal && (
                            <>
                                {ado?.areaPath && <span>·</span>}
                                <span>{plural(feature.runs.length, "local run")}</span>
                                <span>·</span>
                                <span>{plural(feature.totalSubagents, "specialist")}</span>
                                {feature.totalDurationMs > 0 && (
                                    <>
                                        <span>·</span>
                                        <span>{formatDuration(feature.totalDurationMs)}</span>
                                    </>
                                )}
                                {feature.totalCredits > 0 && (
                                    <>
                                        <span>·</span>
                                        <span className="font-mono font-medium text-indigo-300">
                                            {formatCredits(feature.totalCredits)}
                                        </span>
                                    </>
                                )}
                            </>
                        )}
                    </div>
                </div>

                <div className="flex shrink-0 items-center gap-2">
                    {ado && (
                        <button
                            type="button"
                            onClick={() => openExternalUrl(ado.adoUrl)}
                            className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-white/12 bg-white/[0.04] px-3 text-[13px] font-medium text-slate-200 transition hover:border-white/25 hover:bg-white/[0.09] hover:text-white cursor-pointer"
                        >
                            <ExternalLink className="h-4 w-4 text-slate-400" />
                            <span>Open in ADO</span>
                        </button>
                    )}
                    <button
                        type="button"
                        onClick={() => onAsk(null, activeRun?.id)}
                        className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-indigo-400/35 bg-indigo-500/15 px-3 text-[13px] font-medium text-indigo-100 transition hover:bg-indigo-500/25 cursor-pointer"
                    >
                        <Sparkles className="h-4 w-4" />
                        <span>Ask Copilot</span>
                    </button>
                </div>
            </div>

            {/* Slim Connected Pipeline Rail (reclaims ~220px vs old bulky boxes) */}
            <PipelineRail
                showOverview={Boolean(ado)}
                activeTab={stageTab}
                onSelect={(next) => {
                    onSelectStageTab(next);
                    if (next !== "overview") {
                        const first = feature.stages[next]?.[0];
                        if (first) {
                            onSelectRunId(first.id);
                            onEnsureRun(first.id);
                        }
                    }
                }}
                stages={feature.stages}
                ado={ado}
            />

            {/* OVERVIEW MODE (ADO Feature Summary + Smart Tabs) */}
            {!isStageMode && ado && (
                <div className="space-y-4">
                    {/* Calm Sentence-Case Next Step CTA */}
                    <div className="sf-card flex flex-wrap items-center justify-between gap-3 rounded-xl px-4 py-3.5">
                        <div className="min-w-0 flex-1 space-y-1">
                            <div className="flex items-center gap-2 text-[13.5px] font-medium text-slate-100">
                                <PlayCircle className="h-4 w-4 shrink-0 text-indigo-400" />
                                <span>{ado.summary}</span>
                            </div>
                            <div className="truncate pl-6 font-mono text-xs text-slate-400">{ado.nextCommand}</div>
                        </div>
                        <CopyButton
                            text={ado.nextCommand}
                            label="Copy Chat Command"
                            onCopied={onToast}
                            className="border-indigo-400/40 bg-indigo-500/20 text-white hover:bg-indigo-500/30"
                        />
                    </div>

                    {/* Visual Lifecycle Checklist when feature has no PRs/PBIs yet — no empty 0/0/0/0 boxes! */}
                    {isZeroAdo ? (
                        ado.nextCommand.startsWith("/sf-retire") ? (
                            <div className="sf-card-subtle flex flex-wrap items-center gap-x-6 gap-y-2 rounded-xl px-4 py-3 text-[13px]">
                                <span className="inline-flex items-center gap-2 font-medium text-emerald-300">
                                    <CheckCircle2 className="h-4 w-4" />
                                    ADO Feature created
                                </span>
                                <span className="inline-flex items-center gap-2 font-medium text-amber-300">
                                    <Circle className="h-4 w-4" />
                                    Author & approve retirement note (/sf-retire)
                                </span>
                                <span className="inline-flex items-center gap-2 text-slate-400">
                                    <Circle className="h-4 w-4" />
                                    Remove switch, verify & open PR
                                </span>
                                <span className="inline-flex items-center gap-2 text-slate-400">
                                    <Circle className="h-4 w-4" />
                                    Watch CI & review (/sf-watch)
                                </span>
                            </div>
                        ) : (
                            <div className="sf-card-subtle flex flex-wrap items-center gap-x-6 gap-y-2 rounded-xl px-4 py-3 text-[13px]">
                                <span className="inline-flex items-center gap-2 font-medium text-emerald-300">
                                    <CheckCircle2 className="h-4 w-4" />
                                    ADO Feature created
                                </span>
                                <span className="inline-flex items-center gap-2 font-medium text-amber-300">
                                    <Circle className="h-4 w-4" />
                                    Draft engineering design (/sf-design)
                                </span>
                                <span className="inline-flex items-center gap-2 text-slate-400">
                                    <Circle className="h-4 w-4" />
                                    Break into PBIs (/sf-plan)
                                </span>
                                <span className="inline-flex items-center gap-2 text-slate-400">
                                    <Circle className="h-4 w-4" />
                                    Implement & watch PRs (/sf-code)
                                </span>
                            </div>
                        )
                    ) : (
                        /* Compact single-line summary bar when feature has live items */
                        <div className="sf-card-subtle flex flex-wrap items-center gap-x-6 gap-y-2 rounded-xl px-4 py-2.5 text-[13px] tabular-nums">
                            <span className="text-slate-300">
                                <strong className="text-white">{ado.designPrs.length}</strong> Design{" "}
                                {ado.designPrs.length === 1 ? "PR" : "PRs"}
                            </span>
                            <span className="text-slate-300">
                                <strong className="text-white">
                                    {donePbis}/{ado.children.length}
                                </strong>{" "}
                                PBIs done
                            </span>
                            <span className="text-emerald-300">
                                <strong>{ado.readyPbis.length}</strong> Ready to code
                            </span>
                            <span className="text-sky-300">
                                <strong>{ado.openCodePrs.length}</strong> Open code{" "}
                                {ado.openCodePrs.length === 1 ? "PR" : "PRs"}
                            </span>
                        </div>
                    )}

                    {/* Overview Underline Tabs */}
                    <div className="flex flex-wrap items-center gap-1.5 border-b border-white/[0.08]">
                        {overviewTabs.map((t) => {
                            const active = overviewTab === t.id;
                            return (
                                <button
                                    key={t.id}
                                    type="button"
                                    onClick={() => setOverviewTab(t.id)}
                                    className={`relative inline-flex items-center gap-2 px-3.5 py-2.5 text-[13.5px] font-medium transition cursor-pointer ${
                                        active ? "text-white" : "text-slate-300 hover:text-white"
                                    }`}
                                >
                                    <span>{t.label}</span>
                                    {t.count !== undefined && (
                                        <span
                                            className={`rounded-full px-2 py-0.5 font-mono text-xs tabular-nums ${
                                                active
                                                    ? "bg-indigo-500/25 text-indigo-100"
                                                    : "bg-white/[0.07] text-slate-300"
                                            }`}
                                        >
                                            {t.count}
                                        </span>
                                    )}
                                    {active && (
                                        <span className="absolute right-2 bottom-0 left-2 h-[2px] rounded-full bg-indigo-400" />
                                    )}
                                </button>
                            );
                        })}
                    </div>

                    {overviewTab === "spec" && (
                        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                            <div className="sf-card rounded-xl p-5">
                                <div className="mb-2.5 text-xs font-semibold uppercase tracking-[0.07em] text-slate-400">
                                    Description
                                </div>
                                <MarkdownView markdown={ado.description || "_No description provided in ADO._"} />
                            </div>
                            <div className="sf-card rounded-xl p-5">
                                <div className="mb-2.5 text-xs font-semibold uppercase tracking-[0.07em] text-slate-400">
                                    Acceptance Criteria
                                </div>
                                <MarkdownView
                                    markdown={ado.acceptanceCriteria || "_No acceptance criteria provided in ADO._"}
                                />
                            </div>
                        </div>
                    )}

                    {overviewTab === "pbis" &&
                        (ado.children.length === 0 ? (
                            <EmptyState
                                title="No child PBIs created yet"
                                description={`Once the design is ready, run /sf-plan featureId:${ado.featureId} in Copilot Chat to generate ordered repo-scoped PBIs.`}
                            />
                        ) : (
                            <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2">
                                {ado.children.map((child) => (
                                    <div key={child.id} className="sf-card flex flex-col justify-between gap-3 rounded-xl p-4">
                                        <div className="space-y-2">
                                            <div className="flex flex-wrap items-center justify-between gap-2">
                                                <div className="flex flex-wrap items-center gap-1.5">
                                                    <Badge tone="indigo" className="font-mono">
                                                        AB#{child.id}
                                                    </Badge>
                                                    {child.repository && <Badge tone="cyan">{child.repository}</Badge>}
                                                    {child.isDone ? (
                                                        <Badge tone="emerald">
                                                            <CheckCircle2 className="h-3.5 w-3.5" />
                                                            Done
                                                        </Badge>
                                                    ) : child.isReady ? (
                                                        <Badge tone="emerald">Ready</Badge>
                                                    ) : (
                                                        <Badge tone="amber">
                                                            <Clock className="h-3.5 w-3.5" />
                                                            {child.linkedPrs.length > 0 ? "In PR" : "Waiting"}
                                                        </Badge>
                                                    )}
                                                </div>
                                                <span className="text-xs text-slate-400">{child.state}</span>
                                            </div>

                                            <div className="text-[15px] font-semibold leading-snug text-white">
                                                {child.title}
                                            </div>

                                            {child.predecessorIds.length > 0 && (
                                                <div className="text-xs text-slate-400">
                                                    Depends on:{" "}
                                                    {child.predecessorIds.map((pid) => (
                                                        <code
                                                            key={pid}
                                                            className="mr-1 rounded bg-white/[0.07] px-1.5 py-0.5 text-xs text-indigo-300"
                                                        >
                                                            AB#{pid}
                                                        </code>
                                                    ))}
                                                </div>
                                            )}

                                            {child.linkedPrs.length > 0 && (
                                                <div className="space-y-1.5 pt-1">
                                                    {child.linkedPrs.map((pr) => (
                                                        <button
                                                            key={pr.url}
                                                            type="button"
                                                            onClick={() => openExternalUrl(pr.url)}
                                                            className="flex w-full items-center justify-between gap-2 rounded-lg border border-white/[0.08] bg-black/20 px-3 py-2 text-left text-xs text-sky-300 transition hover:border-sky-400/40 hover:bg-sky-500/10 cursor-pointer"
                                                        >
                                                            <span className="flex min-w-0 items-center gap-2 truncate">
                                                                <GitPullRequest className="h-4 w-4 shrink-0" />
                                                                <span className="truncate font-mono text-xs">
                                                                    {pr.repoSlug}#{pr.prNumber}
                                                                </span>
                                                            </span>
                                                            <Badge tone={pr.state === "completed" || pr.state === "MERGED" ? "emerald" : "cyan"}>
                                                                {pr.isDraft ? "Draft" : pr.state}
                                                            </Badge>
                                                        </button>
                                                    ))}
                                                </div>
                                            )}
                                        </div>

                                        {!child.isDone && (
                                            <div className="flex items-center justify-between gap-2 border-t border-white/[0.07] pt-3">
                                                <CopyButton
                                                    text={`/sf-code pbiId:${child.id}`}
                                                    label="Copy /sf-code"
                                                    onCopied={onToast}
                                                />
                                                <button
                                                    type="button"
                                                    onClick={() =>
                                                        onAsk({
                                                            kind: "pbi",
                                                            title: `AB#${child.id}: ${child.title}`,
                                                            subtitle: `State: ${child.state}${child.repository ? ` · ${child.repository}` : ""}`,
                                                            excerpt: JSON.stringify(child, null, 2),
                                                        })
                                                    }
                                                    className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-indigo-400/35 bg-indigo-500/12 px-3 text-xs font-medium text-indigo-100 hover:bg-indigo-500/22 cursor-pointer"
                                                >
                                                    <Sparkles className="h-3.5 w-3.5" />
                                                    <span>Ask</span>
                                                </button>
                                            </div>
                                        )}
                                    </div>
                                ))}
                            </div>
                        ))}

                    {overviewTab === "design-prs" &&
                        (ado.designPrs.length === 0 ? (
                            <EmptyState
                                icon={<GitPullRequest className="h-8 w-8" />}
                                title="No Design PRs linked yet"
                                description={`Run /sf-design featureId:${ado.featureId} to research the codebase, draft the spec, and open an AuthLibrariesApiReview PR.`}
                            />
                        ) : (
                            <div className="space-y-3">
                                {ado.designPrs.map((pr) => (
                                    <div
                                        key={pr.url}
                                        className="sf-card flex flex-wrap items-center justify-between gap-3 rounded-xl p-4"
                                    >
                                        <div className="min-w-0 space-y-1">
                                            <div className="flex items-center gap-2">
                                                <Badge tone="violet">Design PR</Badge>
                                                <Badge tone={pr.state === "completed" || pr.state === "MERGED" ? "emerald" : "cyan"}>
                                                    {pr.isDraft ? "Draft" : pr.state}
                                                </Badge>
                                                <span className="font-mono text-xs text-slate-400">
                                                    {pr.repoSlug}#{pr.prNumber}
                                                </span>
                                            </div>
                                            <div className="text-[14.5px] font-medium text-white">
                                                {pr.title || pr.url}
                                            </div>
                                        </div>
                                        <button
                                            type="button"
                                            onClick={() => openExternalUrl(pr.url)}
                                            className="inline-flex h-9 items-center gap-1.5 rounded-lg border border-sky-400/35 bg-sky-500/12 px-3.5 text-xs font-medium text-sky-200 hover:bg-sky-500/22 cursor-pointer"
                                        >
                                            <ExternalLink className="h-4 w-4" />
                                            <span>Open PR</span>
                                        </button>
                                    </div>
                                ))}
                            </div>
                        ))}
                </div>
            )}

            {/* STAGE MODE (Design / Plan / Code / Watch) */}
            {isStageMode && (
                <div className="space-y-3.5">
                    {stageRuns.length > 1 && (
                        <div className="sf-card-subtle flex flex-wrap items-center gap-1.5 rounded-xl p-2">
                            <span className="px-2 text-xs font-medium text-slate-400">Runs in this stage:</span>
                            {stageRuns.map((r) => {
                                const active = activeRun?.id === r.id;
                                return (
                                    <button
                                        key={r.id}
                                        type="button"
                                        onClick={() => {
                                            onSelectRunId(r.id);
                                            onEnsureRun(r.id);
                                        }}
                                        className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs transition cursor-pointer ${
                                            active
                                                ? "border-indigo-400/50 bg-indigo-500/20 text-white"
                                                : "border-white/[0.07] bg-white/[0.03] text-slate-300 hover:text-white"
                                        }`}
                                    >
                                        <span className="font-mono">{r.pbiId ? `AB#${r.pbiId}` : r.id.slice(0, 8)}</span>
                                        {r.repo && <span className="text-slate-400">· {r.repo}</span>}
                                    </button>
                                );
                            })}
                        </div>
                    )}

                    {activeRun ? (
                        <RunExplorer
                            run={activeRun}
                            detail={runDetails[activeRun.id] || null}
                            artifacts={artifactsByRun[activeRun.id] || {}}
                            loadingDetail={loadingRunId === activeRun.id}
                            transcript={transcriptByRun[activeRun.id] || null}
                            transcriptLoading={transcriptLoadingRunId === activeRun.id}
                            worktrees={worktrees}
                            onEnsureTranscript={onEnsureTranscript}
                            onAsk={onAsk}
                            onToast={onToast}
                        />
                    ) : (
                        (() => {
                            const stageMeta =
                                stageTab === "sf-retire"
                                    ? RETIRE_STAGE_META
                                    : STAGE_ORDER.find((s) => s.wf === stageTab);
                            const cmd = stageMeta?.cmd || "/sf";
                            return (
                                <div className="sf-card flex flex-wrap items-center justify-between gap-4 rounded-xl p-6">
                                    <div>
                                        <div className="text-[15px] font-semibold text-white">
                                            No local {stageMeta?.short} run on this machine yet
                                        </div>
                                        <p className="mt-1 text-[13.5px] text-slate-400">
                                            Run this stage in Copilot Chat to generate local artifacts, diffs, and specialist transcripts:
                                        </p>
                                    </div>
                                    <CopyButton
                                        text={`${cmd}${feature.featureId ? ` featureId:${feature.featureId}` : ""}`}
                                        label={`Copy ${cmd}`}
                                        onCopied={onToast}
                                        className="border-indigo-400/40 bg-indigo-500/20 text-white"
                                    />
                                </div>
                            );
                        })()
                    )}
                </div>
            )}
        </div>
    );
}

export { defaultStageTab };
