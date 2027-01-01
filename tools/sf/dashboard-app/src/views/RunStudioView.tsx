// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import {
    AlertTriangle,
    Check,
    ChevronDown,
    Clock,
    Code2,
    Cpu,
    ExternalLink,
    Flag,
    FolderOpen,
    GitBranch,
    Loader2,
    Sparkles,
} from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { openExternalUrl, openPathInVsCode, revealLocalPath } from "../api";
import { Badge, CopyButton, EmptyState, StatusBadge, VerdictBadge } from "../components/Badges";
import { DiffViewer } from "../components/DiffViewer";
import { MarkdownView } from "../components/MarkdownView";
import { groupPbisIntoWaves, PlanDag } from "../components/PlanDag";
import { TranscriptStudio } from "../components/TranscriptStudio";
import type {
    EnrichedRunSummary,
    FeatureGroupSummary,
    ManagedWorktreeSummary,
    QaPinnedContext,
    RunDetailResponse,
    RunEventRecord,
    RunTranscriptResponse,
    WorkflowKind,
} from "../types";
import { formatCredits, formatDuration, formatRelativeTime, plural, STAGE_ORDER } from "../utils/format";

function PhaseTimeline({ events }: { events: RunEventRecord[] }) {
    if (!events || events.length === 0) {
        return <EmptyState icon={<Clock className="h-7 w-7" />} title="No phase events recorded for this run" />;
    }
    return (
        <div className="sf-card divide-y divide-white/[0.06] overflow-hidden rounded-xl">
            {events.map((ev, idx) => {
                const cur = Date.parse(ev.ts);
                const prev = idx > 0 ? Date.parse(events[idx - 1].ts) : cur;
                const delta = Number.isFinite(cur) && Number.isFinite(prev) ? Math.max(0, cur - prev) : 0;
                return (
                    <div
                        key={ev.id}
                        className="grid grid-cols-[72px_160px_minmax(0,1fr)_68px] items-center gap-3 px-4 py-2.5 text-xs hover:bg-white/[0.02]"
                    >
                        <span className="font-mono text-[11px] text-slate-500 tabular-nums">{ev.ts.slice(11, 19)}</span>
                        <span className="truncate font-semibold text-slate-200">{ev.phase}</span>
                        <span className="truncate text-slate-400">{ev.message}</span>
                        <span className="text-right font-mono text-[11px] text-indigo-300/80 tabular-nums">
                            {idx === 0 ? "start" : `+${formatDuration(delta)}`}
                        </span>
                    </div>
                );
            })}
        </div>
    );
}

function ReviewRoundsPanel({
    rounds,
    runId,
    onAsk,
}: {
    rounds: Array<{ name: string; content: string }>;
    runId: string;
    onAsk: (pinned: QaPinnedContext, runId: string) => void;
}) {
    if (!rounds || rounds.length === 0) {
        return <EmptyState title="No independent review rounds recorded yet" />;
    }
    return (
        <div className="space-y-4">
            {rounds.map((r, i) => {
                const isGo = /\*\*Verdict:\*\*\s*`GO`/i.test(r.content);
                return (
                    <div
                        key={r.name}
                        className={`sf-card rounded-xl p-5 border-l-2 ${
                            isGo ? "border-l-emerald-400/70" : "border-l-amber-400/75"
                        }`}
                    >
                        <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                            <div className="flex items-center gap-2">
                                <span className="text-sm font-semibold text-slate-100">Round {i + 1}</span>
                                <VerdictBadge verdict={isGo ? "GO" : "REVISE"} />
                                <code className="rounded bg-white/[0.05] px-1.5 py-0.5 text-[11px] text-slate-400">
                                    {r.name}
                                </code>
                            </div>
                            <button
                                type="button"
                                onClick={() =>
                                    onAsk(
                                        {
                                            kind: "review-finding",
                                            title: `Review Round ${i + 1} (${r.name})`,
                                            excerpt: r.content.slice(0, 3500),
                                            runId,
                                        },
                                        runId,
                                    )
                                }
                                className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-400/35 bg-indigo-500/12 px-2.5 py-1 text-xs font-medium text-indigo-200 transition hover:bg-indigo-500/22 cursor-pointer"
                            >
                                <Sparkles className="h-3.5 w-3.5" />
                                <span>Ask Copilot</span>
                            </button>
                        </div>
                        <MarkdownView markdown={r.content} />
                    </div>
                );
            })}
        </div>
    );
}

export function RunExplorer({
    run,
    detail,
    artifacts,
    loadingDetail,
    transcript,
    transcriptLoading,
    worktrees = [],
    onEnsureTranscript,
    onAsk,
    onToast,
}: {
    run: EnrichedRunSummary;
    detail: RunDetailResponse | null;
    artifacts: Record<string, string>;
    loadingDetail: boolean;
    transcript: RunTranscriptResponse | null;
    transcriptLoading: boolean;
    worktrees?: ManagedWorktreeSummary[];
    onEnsureTranscript: (runId: string, agentId?: string | null) => void;
    onAsk: (pinned: QaPinnedContext | null, runId?: string) => void;
    onToast: (msg: string) => void;
}) {
    const defaultTab =
        run.workflow === "sf-design"
            ? "brief"
            : run.workflow === "sf-plan"
              ? "waves"
              : run.workflow === "sf-code"
                ? "diff"
                : run.workflow === "sf-retire"
                  ? "retire-note"
                  : "iterations";

    const [subTab, setSubTab] = useState<string>(defaultTab);
    const [highlightPbi, setHighlightPbi] = useState<string | null>(null);

    useEffect(() => {
        setSubTab(defaultTab);
    }, [run.id, defaultTab]);

    const selectedAgentIdRef = useRef<string | null>(null);
    selectedAgentIdRef.current = transcript && transcript.runId === run.id ? transcript.selectedAgentId : null;

    // Fetch transcript when opening the tab AND whenever run updates arrive (SSE/refresh),
    // preserving the selected specialist without triggering infinite effect loops.
    useEffect(() => {
        if (subTab !== "transcripts") return;
        onEnsureTranscript(run.id, selectedAgentIdRef.current);
    }, [subTab, run.id, run.updatedAt, run.status, onEnsureTranscript]);

    // While viewing an actively running workflow's transcripts, poll every 4s for live specialist output.
    useEffect(() => {
        if (subTab !== "transcripts" || run.status !== "running") return;
        const timer = window.setInterval(() => {
            onEnsureTranscript(run.id, selectedAgentIdRef.current);
        }, 4000);
        return () => window.clearInterval(timer);
    }, [subTab, run.id, run.status, onEnsureTranscript]);

    if (loadingDetail && !detail) {
        return (
            <div className="sf-card-subtle flex items-center justify-center gap-2.5 rounded-xl py-16 text-xs text-slate-400">
                <Loader2 className="h-4 w-4 animate-spin text-indigo-400" />
                <span>Loading run artifacts and metrics...</span>
            </div>
        );
    }

    const m = detail?.inferredMetrics || run.inferredMetrics || run.metrics || {};
    const usage = detail?.usage || run.usage;
    const duration = detail?.durationMs ?? run.durationMs;
    const rounds = m.reviewRounds || detail?.reviewRounds?.length || 0;
    const verdict = m.verdict || (run.status === "completed" ? "GO" : run.status);
    const subagents = usage?.subagentCount || 0;
    const credits = usage?.totalCredits || 0;
    const modelTag = usage?.models?.[0] || run.workflow;

    const tabs: Array<{ id: string; label: string; count?: number }> =
        run.workflow === "sf-design"
            ? [
                  { id: "brief", label: "Review Brief" },
                  { id: "design", label: "Full Design" },
                  { id: "evidence", label: "Codebase Evidence" },
                  { id: "reviews", label: "Review Rounds", count: detail?.reviewRounds?.length || 0 },
                  { id: "transcripts", label: "Agent Transcripts", count: subagents || undefined },
                  { id: "timeline", label: "Phase Events" },
              ]
            : run.workflow === "sf-plan"
              ? [
                    { id: "waves", label: "Dependency DAG & Waves", count: detail?.planData?.pbis?.length || 0 },
                    { id: "narrative", label: "Plan Narrative" },
                    { id: "reviews", label: "Review Rounds", count: detail?.reviewRounds?.length || 0 },
                    { id: "transcripts", label: "Agent Transcripts", count: subagents || undefined },
                    { id: "timeline", label: "Phase Events" },
                ]
              : run.workflow === "sf-code"
                ? [
                      { id: "diff", label: "Code Diff" },
                      { id: "transcripts", label: "Agent Transcripts", count: subagents || undefined },
                      { id: "reviews", label: "Independent Review", count: detail?.reviewRounds?.length || 0 },
                      { id: "preview", label: "PR Preview" },
                      { id: "task", label: "Task Spec" },
                      { id: "timeline", label: "Phase Events" },
                  ]
                : run.workflow === "sf-retire"
                  ? [
                        { id: "retire-note", label: "Retirement Note" },
                        { id: "diff", label: "Code Diff" },
                        { id: "reviews", label: "Independent Review", count: detail?.reviewRounds?.length || 0 },
                        { id: "transcripts", label: "Agent Transcripts", count: subagents || undefined },
                        { id: "preview", label: "PR Preview" },
                        { id: "timeline", label: "Phase Events" },
                    ]
                  : [
                      {
                          id: "iterations",
                          label: "Watch Iterations",
                          count: (detail?.artifacts || []).filter((a) => /^watch-\d+\.md$/i.test(a.name)).length,
                      },
                      { id: "transcripts", label: "Agent Transcripts", count: subagents || undefined },
                      { id: "timeline", label: "Phase Events" },
                  ];

    const jumpToPbi = (localId: string) => {
        setHighlightPbi(localId);
        document.getElementById(`pbi-card-${localId}`)?.scrollIntoView({ behavior: "smooth", block: "center" });
        setTimeout(() => setHighlightPbi((prev) => (prev === localId ? null : prev)), 1800);
    };

    const latestDiffName = (detail?.artifacts || [])
        .map((a) => a.name)
        .filter((n) => /^diff-(?:[a-z0-9-]+-)?r\d+\.patch$/i.test(n))
        .sort()
        .reverse()[0];
    const latestDiff = latestDiffName ? artifacts[latestDiffName] || "" : "";

    const latestPreviewName = (detail?.artifacts || [])
        .map((a) => a.name)
        .filter((n) => /^pr-preview(?:-[a-z0-9-]+)?\.md$/i.test(n))
        .sort()[0];
    const latestPreview = latestPreviewName ? artifacts[latestPreviewName] || "" : "";

    const watchFiles = (detail?.artifacts || [])
        .map((a) => a.name)
        .filter((n) => /^watch-\d+\.md$/i.test(n))
        .sort();

    const designFlags = Array.isArray(detail?.designMeta?.featureFlags) ? detail.designMeta.featureFlags : [];
    const openDecisions = Array.isArray(detail?.designMeta?.openDecisions) ? detail.designMeta.openDecisions : [];
    const planPbis = Array.isArray(detail?.planData?.pbis) ? detail.planData.pbis : [];
    const isDesktop = Boolean(window.sfDesktop?.isElectron);
    const matchingWorktree = run.branch ? worktrees.find((w) => w.branch === run.branch) : undefined;
    const stageExtra =
        run.workflow === "sf-code"
            ? `Verify: ${String(m.verifyOutcome || "ci-deferred")}`
            : run.workflow === "sf-plan"
              ? plural(Number(m.pbiCount ?? planPbis.length), "PBI")
              : run.repo || "";

    return (
        <div className="space-y-3.5">
            {/* Compact Single-Line Telemetry Ribbon (reclaims ~150px of vertical height!) */}
            <div className="sf-card flex flex-wrap items-center justify-between gap-2.5 rounded-xl px-4 py-2.5">
                <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5 text-[13px] text-slate-300 tabular-nums">
                    <Badge tone="indigo" className="font-mono">
                        {run.workflow}
                    </Badge>
                    <StatusBadge status={run.status} />
                    <VerdictBadge verdict={typeof m.verdict === "string" ? m.verdict : verdict === "GO" ? "GO" : null} />
                    {credits > 0 && (
                        <span className="font-mono font-semibold text-indigo-300" title={`Model: ${modelTag}`}>
                            {formatCredits(credits)}
                        </span>
                    )}
                    {subagents > 0 && <span>· {plural(subagents, "specialist")}</span>}
                    {duration > 0 && <span>· {formatDuration(duration)}</span>}
                    {rounds > 0 && <span>· {plural(rounds, "review round")}</span>}
                    {stageExtra && <span className="text-slate-400">· {stageExtra}</span>}
                    {run.branch && (
                        <span className="inline-flex items-center gap-1 rounded border border-white/[0.08] bg-white/[0.03] px-1.5 py-0.5 font-mono text-xs text-slate-300">
                            <GitBranch className="h-3.5 w-3.5 text-slate-400" />
                            {run.branch}
                        </span>
                    )}
                    <span className="font-mono text-xs text-slate-400">
                        {run.id.slice(0, 8)} · {formatRelativeTime(run.updatedAt)}
                    </span>
                </div>

                <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                    {isDesktop && matchingWorktree && (
                        <button
                            type="button"
                            onClick={() => {
                                void openPathInVsCode(matchingWorktree.path).then((ok) =>
                                    onToast(ok ? "Opened worktree in VS Code" : "VS Code CLI (`code`) not found"),
                                );
                            }}
                            title={`Open worktree ${matchingWorktree.path} in VS Code`}
                            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-white/12 bg-white/[0.04] px-2.5 text-xs font-medium text-slate-200 hover:bg-white/[0.09] cursor-pointer"
                        >
                            <Code2 className="h-3.5 w-3.5 text-indigo-300" />
                            <span>VS Code</span>
                        </button>
                    )}
                    {isDesktop && run.artifactDir && (
                        <button
                            type="button"
                            onClick={() => void revealLocalPath(run.artifactDir!)}
                            title="Reveal run artifacts folder in File Explorer"
                            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-white/12 bg-white/[0.04] px-2.5 text-xs font-medium text-slate-200 hover:bg-white/[0.09] cursor-pointer"
                        >
                            <FolderOpen className="h-3.5 w-3.5 text-slate-400" />
                            <span>Artifacts</span>
                        </button>
                    )}
                    {run.prUrl && (
                        <button
                            type="button"
                            onClick={() => openExternalUrl(run.prUrl!)}
                            className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-sky-400/35 bg-sky-500/12 px-2.5 text-xs font-medium text-sky-200 hover:bg-sky-500/22 cursor-pointer"
                        >
                            <ExternalLink className="h-3.5 w-3.5" />
                            <span>Open PR</span>
                        </button>
                    )}
                    <button
                        type="button"
                        onClick={() => onAsk(null, run.id)}
                        className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-indigo-400/35 bg-indigo-500/12 px-2.5 text-xs font-medium text-indigo-200 hover:bg-indigo-500/22 cursor-pointer"
                    >
                        <Sparkles className="h-3.5 w-3.5" />
                        <span>Ask</span>
                    </button>
                </div>
            </div>

            {/* Pause Banner if Paused */}
            {run.status === "paused" && (
                <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-400/35 bg-amber-500/10 px-4 py-3">
                    <div>
                        <div className="text-[10.5px] font-semibold uppercase tracking-[0.08em] text-amber-300">
                            Paused · Human Approval Gate
                        </div>
                        <div className="mt-0.5 font-mono text-xs text-slate-100">
                            Resume workflow run {run.id}
                        </div>
                    </div>
                    <CopyButton
                        text={`Resume workflow run ${run.id}`}
                        label="Copy Resume Prompt"
                        onCopied={onToast}
                    />
                </div>
            )}

            {/* Design Flights & Open Decisions */}
            {run.workflow === "sf-design" && designFlags.length > 0 && (
                <div className="flex flex-wrap items-center gap-2">
                    {designFlags.map((f) => (
                        <Badge key={f.name} tone="violet">
                            <Flag className="h-3 w-3" />
                            <span>
                                Flight: {f.name} ({f.defaultOff ? "default off" : "check"})
                            </span>
                        </Badge>
                    ))}
                </div>
            )}
            {run.workflow === "sf-design" && openDecisions.length > 0 && (
                <div className="rounded-xl border border-amber-400/25 bg-amber-500/[0.08] p-4 text-xs">
                    <div className="flex items-center gap-1.5 font-semibold text-amber-200">
                        <AlertTriangle className="h-4 w-4" />
                        <span>Open Decisions ({openDecisions.length})</span>
                    </div>
                    <ul className="mt-2 list-disc space-y-1 pl-5 text-slate-300">
                        {openDecisions.map((d, i) => (
                            <li key={i}>
                                <strong className="text-slate-100">{d.question}</strong> · Recommendation:{" "}
                                {d.recommendation}
                            </li>
                        ))}
                    </ul>
                </div>
            )}

            {/* Underline Sub-Tabs */}
            <div className="flex flex-wrap items-center gap-1.5 border-b border-white/[0.08]">
                {tabs.map((t) => {
                    const active = subTab === t.id;
                    return (
                        <button
                            key={t.id}
                            type="button"
                            onClick={() => setSubTab(t.id)}
                            className={`relative inline-flex items-center gap-2 px-3.5 py-3 text-[13.5px] font-medium transition cursor-pointer ${
                                active ? "text-white" : "text-slate-300 hover:text-white"
                            }`}
                        >
                            <span>{t.label}</span>
                            {t.count !== undefined && (
                                <span
                                    className={`rounded-full px-2 py-0.5 font-mono text-xs tabular-nums ${
                                        active
                                            ? "bg-indigo-500/30 text-indigo-100"
                                            : "bg-white/[0.07] text-slate-300"
                                    }`}
                                >
                                    {t.count}
                                </span>
                            )}
                            {active && (
                                <span className="absolute right-2 bottom-0 left-2 h-[2.5px] rounded-full bg-gradient-to-r from-indigo-400 to-sky-400" />
                            )}
                        </button>
                    );
                })}
            </div>

            {/* Active Tab Body */}
            <div className="sf-fade-in">
                {subTab === "transcripts" ? (
                    <TranscriptStudio
                        data={transcript}
                        loading={transcriptLoading}
                        onSelectAgent={(agentId) => onEnsureTranscript(run.id, agentId)}
                    />
                ) : subTab === "timeline" ? (
                    <PhaseTimeline events={detail?.events || []} />
                ) : subTab === "reviews" ? (
                    <ReviewRoundsPanel
                        rounds={detail?.reviewRounds || []}
                        runId={run.id}
                        onAsk={(pinned, rid) => onAsk(pinned, rid)}
                    />
                ) : subTab === "retire-note" ? (
                    <div className="sf-card rounded-xl p-6">
                        <MarkdownView markdown={artifacts["retirement-note.md"] || "_No retirement-note.md saved._"} />
                    </div>
                ) : subTab === "brief" ? (
                    <div className="sf-card rounded-xl p-6">
                        <MarkdownView markdown={artifacts["review-brief.md"] || "_No review-brief.md saved._"} />
                    </div>
                ) : subTab === "design" ? (
                    <MarkdownView markdown={artifacts["design.md"] || "_No design.md saved._"} withToc />
                ) : subTab === "evidence" ? (
                    <div className="sf-card rounded-xl p-6">
                        <MarkdownView markdown={artifacts["evidence.md"] || "_No evidence.md saved._"} />
                    </div>
                ) : subTab === "waves" ? (
                    planPbis.length === 0 ? (
                        <EmptyState title="No structured PBIs found in pbis.json" />
                    ) : (
                        <div className="space-y-5">
                            {(() => {
                                const waves = groupPbisIntoWaves(planPbis);
                                return (
                                    <>
                                        <PlanDag waves={waves} onSelectPbi={jumpToPbi} />
                                        {waves.map(([waveNum, items]) => (
                                            <section key={waveNum} className="space-y-3">
                                                <div className="flex items-center gap-3">
                                                    <span className="text-[11px] font-semibold uppercase tracking-[0.08em] text-slate-400">
                                                        {waveNum === 999
                                                            ? "Final Gate · Post-Implementation Pre-Mortem"
                                                            : `Wave ${waveNum + 1}`}
                                                    </span>
                                                    <span className="h-px flex-1 bg-white/[0.07]" />
                                                </div>
                                                <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2">
                                                    {items.map((p) => {
                                                        const deps = (p.dependsOn || []).map((d) =>
                                                            typeof d === "string" ? d : d.id,
                                                        );
                                                        const files = (p.files || []).map((f) =>
                                                            typeof f === "string" ? f : f.path,
                                                        );
                                                        const tests = (p.tests || []).map((t) =>
                                                            typeof t === "string" ? t : t.path,
                                                        );
                                                        const acs = (p.acceptanceCriteria || []).map((c) =>
                                                            typeof c === "string" ? c : c.criterion,
                                                        );
                                                        return (
                                                            <div
                                                                key={p.localId}
                                                                id={`pbi-card-${p.localId}`}
                                                                className={`sf-card flex flex-col gap-2.5 rounded-xl p-4 transition ${
                                                                    highlightPbi === p.localId
                                                                        ? "ring-2 ring-indigo-400/80"
                                                                        : ""
                                                                }`}
                                                            >
                                                                <div className="flex items-start justify-between gap-2">
                                                                    <div className="space-y-1.5">
                                                                        <div className="flex flex-wrap items-center gap-1.5">
                                                                            <Badge tone="emerald">{p.localId}</Badge>
                                                                            <Badge tone="cyan">{p.repository}</Badge>
                                                                            {p.isPremortem && (
                                                                                <Badge tone="violet">Pre-mortem</Badge>
                                                                            )}
                                                                        </div>
                                                                        <h4 className="text-[15px] font-semibold text-white">
                                                                            {p.title}
                                                                        </h4>
                                                                    </div>
                                                                    <button
                                                                        type="button"
                                                                        onClick={() =>
                                                                            onAsk(
                                                                                {
                                                                                    kind: "pbi",
                                                                                    title: `${p.localId}: ${p.title}`,
                                                                                    subtitle: `Repo: ${p.repository}`,
                                                                                    excerpt: JSON.stringify(p, null, 2).slice(
                                                                                        0,
                                                                                        3500,
                                                                                    ),
                                                                                    runId: run.id,
                                                                                },
                                                                                run.id,
                                                                            )
                                                                        }
                                                                        className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-indigo-400/35 bg-indigo-500/15 px-2.5 py-1.5 text-xs font-medium text-indigo-100 hover:bg-indigo-500/25 cursor-pointer"
                                                                    >
                                                                        <Sparkles className="h-3.5 w-3.5" />
                                                                        <span>Ask</span>
                                                                    </button>
                                                                </div>
                                                                <p className="text-[13.5px] leading-relaxed text-slate-300">
                                                                    {p.summary}
                                                                </p>
                                                                {deps.length > 0 && (
                                                                    <div className="text-[11.5px] text-slate-400">
                                                                        Depends on:{" "}
                                                                        {deps.map((d) => (
                                                                            <code
                                                                                key={d}
                                                                                className="mr-1 rounded bg-white/[0.06] px-1.5 py-0.5 text-[11px] text-indigo-300"
                                                                            >
                                                                                {d}
                                                                            </code>
                                                                        ))}
                                                                    </div>
                                                                )}
                                                                {acs.length > 0 && (
                                                                    <details className="rounded-lg border border-white/[0.06] bg-black/20 px-3 py-2 text-xs">
                                                                        <summary className="flex cursor-pointer list-none items-center justify-between font-medium text-slate-300">
                                                                            <span>Acceptance criteria ({acs.length})</span>
                                                                            <ChevronDown className="h-3.5 w-3.5 text-slate-500" />
                                                                        </summary>
                                                                        <ul className="mt-2 list-disc space-y-1 pl-4 text-slate-400">
                                                                            {acs.map((c, idx) => (
                                                                                <li key={idx}>{c}</li>
                                                                            ))}
                                                                        </ul>
                                                                    </details>
                                                                )}
                                                                {(files.length > 0 || tests.length > 0) && (
                                                                    <details className="rounded-lg border border-white/[0.06] bg-black/20 px-3 py-2 text-xs">
                                                                        <summary className="flex cursor-pointer list-none items-center justify-between font-medium text-slate-300">
                                                                            <span>
                                                                                Files ({files.length}) & Tests ({tests.length})
                                                                            </span>
                                                                            <ChevronDown className="h-3.5 w-3.5 text-slate-500" />
                                                                        </summary>
                                                                        <div className="mt-2 flex flex-col gap-1 font-mono text-[11px]">
                                                                            {files.map((f) => (
                                                                                <span key={f} className="text-slate-300 break-all">
                                                                                    {f}
                                                                                </span>
                                                                            ))}
                                                                            {tests.map((t) => (
                                                                                <span key={t} className="text-emerald-300 break-all">
                                                                                    {t}
                                                                                </span>
                                                                            ))}
                                                                        </div>
                                                                    </details>
                                                                )}
                                                            </div>
                                                        );
                                                    })}
                                                </div>
                                            </section>
                                        ))}
                                    </>
                                );
                            })()}
                        </div>
                    )
                ) : subTab === "narrative" ? (
                    <div className="sf-card rounded-xl p-6">
                        <MarkdownView markdown={artifacts["plan.md"] || "_No plan.md saved._"} />
                    </div>
                ) : subTab === "diff" ? (
                    <DiffViewer patch={latestDiff} />
                ) : subTab === "preview" ? (
                    <div className="sf-card rounded-xl p-6">
                        <MarkdownView markdown={latestPreview || "_No pr-preview.md saved._"} />
                    </div>
                ) : subTab === "task" ? (
                    <div className="sf-card rounded-xl p-6">
                        <MarkdownView markdown={artifacts["task.md"] || "_No task.md saved._"} />
                    </div>
                ) : subTab === "iterations" ? (
                    watchFiles.length === 0 ? (
                        <EmptyState title="No PR watch iteration logs recorded yet" />
                    ) : (
                        <div className="space-y-4">
                            {watchFiles.map((name) => (
                                <div key={name} className="sf-card rounded-xl p-5">
                                    <div className="mb-2 font-mono text-xs font-semibold text-indigo-300">{name}</div>
                                    <MarkdownView markdown={artifacts[name] || ""} />
                                </div>
                            ))}
                        </div>
                    )
                ) : null}
            </div>
        </div>
    );
}

export function RunStudioView({
    group,
    selectedStage,
    selectedRunId,
    onSelectStage,
    onSelectRun,
    runDetails,
    artifactsByRun,
    loadingRunId,
    transcriptByRun,
    transcriptLoadingRunId,
    onEnsureTranscript,
    onAsk,
    onToast,
}: {
    group: FeatureGroupSummary | null;
    selectedStage: WorkflowKind;
    selectedRunId: string | null;
    onSelectStage: (wf: WorkflowKind) => void;
    onSelectRun: (runId: string) => void;
    runDetails: Record<string, RunDetailResponse>;
    artifactsByRun: Record<string, Record<string, string>>;
    loadingRunId: string | null;
    transcriptByRun: Record<string, RunTranscriptResponse>;
    transcriptLoadingRunId: string | null;
    onEnsureTranscript: (runId: string, agentId?: string | null) => void;
    onAsk: (pinned: QaPinnedContext | null, runId?: string) => void;
    onToast: (msg: string) => void;
}) {
    if (!group) {
        return (
            <div className="mx-auto max-w-[1160px] p-6">
                <EmptyState
                    icon={<Cpu className="h-9 w-9" />}
                    title="No local Software Factory runs yet"
                    description="Launch /sf-design, /sf-plan, /sf-code, or /sf-watch from Copilot Chat. Every run will appear here grouped by feature with live transcripts, diffs, and credit attribution."
                />
            </div>
        );
    }

    const stageRuns = group.stages[selectedStage] || [];
    const activeRun = stageRuns.find((r) => r.id === selectedRunId) || stageRuns[0] || null;

    return (
        <div className="sf-fade-in mx-auto max-w-[1220px] space-y-6 p-6">
            {/* Unified Local Feature Header */}
            <div className="space-y-2.5">
                <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[11px] font-semibold uppercase tracking-[0.09em] text-indigo-300">
                        Local Feature Pipeline
                    </span>
                    {group.featureId && <Badge tone="indigo">AB#{group.featureId}</Badge>}
                    <StatusBadge status={group.status} />
                    {group.repos.map((r) => (
                        <Badge key={r} tone="cyan">
                            {r}
                        </Badge>
                    ))}
                </div>

                <h1 className="text-[26px] font-semibold leading-tight tracking-[-0.02em] text-white">{group.title}</h1>

                <div className="flex flex-wrap items-center gap-3 text-[13.5px] text-slate-300 tabular-nums">
                    <span>{plural(group.runCount, "workflow run")}</span>
                    <span>·</span>
                    <span>{plural(group.totalSubagents, "specialist")}</span>
                    <span>·</span>
                    <span>Total time: {formatDuration(group.totalDurationMs)}</span>
                    {group.totalCredits > 0 && (
                        <>
                            <span>·</span>
                            <span className="font-mono font-medium text-indigo-300">
                                {formatCredits(group.totalCredits)}
                            </span>
                        </>
                    )}
                </div>
            </div>

            {/* 4-Stage Pipeline Stepper */}
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
                {STAGE_ORDER.map((s) => {
                    const list = group.stages[s.wf] || [];
                    const latest = list[0];
                    const selected = selectedStage === s.wf;
                    const done = latest?.status === "completed";
                    const running = latest?.status === "running";
                    const failed = latest?.status === "failed";
                    const totalStageMs = list.reduce((acc, r) => acc + (r.durationMs || 0), 0);

                    return (
                        <button
                            key={s.wf}
                            type="button"
                            onClick={() => onSelectStage(s.wf)}
                            className={`group flex items-center gap-3.5 rounded-xl border p-3.5 text-left transition cursor-pointer ${
                                selected
                                    ? "border-indigo-400/60 bg-indigo-500/[0.16] shadow-[0_0_24px_rgba(99,102,241,0.18)]"
                                    : latest
                                      ? "border-white/[0.09] bg-white/[0.03] hover:border-white/20 hover:bg-white/[0.06]"
                                      : "border-dashed border-white/[0.09] bg-transparent opacity-75 hover:opacity-100"
                            }`}
                        >
                            <span
                                className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full border text-sm font-semibold tabular-nums ${
                                    done
                                        ? "border-emerald-400/45 bg-emerald-500/20 text-emerald-300"
                                        : running
                                          ? "border-sky-400/50 bg-sky-500/20 text-sky-300 animate-pulse"
                                          : failed
                                            ? "border-rose-400/50 bg-rose-500/20 text-rose-300"
                                            : "border-white/15 bg-white/[0.05] text-slate-300"
                                }`}
                            >
                                {done ? <Check className="h-4 w-4" /> : s.num}
                            </span>
                            <div className="min-w-0 flex-1">
                                <div className="flex items-center justify-between gap-1">
                                    <span className="truncate text-[14.5px] font-semibold text-white">
                                        {s.short}
                                    </span>
                                    {list.length > 1 && (
                                        <span className="rounded bg-white/[0.1] px-1.5 py-0.5 font-mono text-[11px] text-slate-200">
                                            ×{list.length}
                                        </span>
                                    )}
                                </div>
                                <div className="truncate text-xs text-slate-300 tabular-nums">
                                    {!latest
                                        ? "Not run yet"
                                        : `${latest.status}${totalStageMs ? ` · ${formatDuration(totalStageMs)}` : ""}`}
                                </div>
                            </div>
                        </button>
                    );
                })}
            </div>

            {/* Multi-Run Selector within Stage */}
            {stageRuns.length > 1 && (
                <div className="flex flex-wrap items-center gap-1.5 rounded-xl border border-white/[0.07] bg-white/[0.02] p-2">
                    <span className="px-2 text-[11px] font-medium text-slate-400">Runs in this stage:</span>
                    {stageRuns.map((r) => {
                        const active = activeRun?.id === r.id;
                        return (
                            <button
                                key={r.id}
                                type="button"
                                onClick={() => onSelectRun(r.id)}
                                className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs transition cursor-pointer ${
                                    active
                                        ? "border-indigo-400/50 bg-indigo-500/20 text-indigo-100"
                                        : "border-white/[0.06] bg-white/[0.02] text-slate-400 hover:text-slate-200"
                                }`}
                            >
                                <span className="font-mono text-[11px]">{r.pbiId ? `AB#${r.pbiId}` : r.id.slice(0, 8)}</span>
                                {r.repo && <span className="text-slate-400">· {r.repo}</span>}
                            </button>
                        );
                    })}
                </div>
            )}

            {/* Stage Content */}
            {activeRun ? (
                <RunExplorer
                    run={activeRun}
                    detail={runDetails[activeRun.id] || null}
                    artifacts={artifactsByRun[activeRun.id] || {}}
                    loadingDetail={loadingRunId === activeRun.id}
                    transcript={transcriptByRun[activeRun.id] || null}
                    transcriptLoading={transcriptLoadingRunId === activeRun.id}
                    onEnsureTranscript={onEnsureTranscript}
                    onAsk={onAsk}
                    onToast={onToast}
                />
            ) : (
                <div className="sf-card-subtle flex flex-wrap items-center justify-between gap-4 rounded-xl p-6">
                    <div>
                        <div className="text-sm font-semibold text-slate-100">
                            No {STAGE_ORDER.find((s) => s.wf === selectedStage)?.short} run recorded for this feature
                        </div>
                        <p className="mt-1 text-xs text-slate-400">
                            Kick off this stage directly from Copilot Chat:
                        </p>
                    </div>
                    <CopyButton
                        text={`${STAGE_ORDER.find((s) => s.wf === selectedStage)?.cmd || "/sf"}${
                            group.featureId ? ` featureId:${group.featureId}` : ""
                        }`}
                        label="Copy Command"
                        onCopied={onToast}
                    />
                </div>
            )}
        </div>
    );
}
