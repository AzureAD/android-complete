// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
    askQa,
    getAnalytics,
    getFeatures,
    getHealth,
    getPrLifecycles,
    getQaEntries,
    getRunArtifact,
    getRunDetail,
    getRuns,
    getRunTranscript,
    getWorktrees,
    notifyDesktop,
    pinFeature,
    resetQa,
    syncNativeTheme,
} from "./api";
import { CommandPalette } from "./components/CommandPalette";
import type { FeatureStageTab } from "./components/PipelineRail";
import { QaDrawer } from "./components/QaDrawer";
import { Sidebar } from "./components/Sidebar";
import { SplitHandle } from "./components/SplitHandle";
import { Titlebar } from "./components/Titlebar";
import { Toast } from "./components/Toast";
import type {
    CurrentUserIdentity,
    EnrichedRunSummary,
    FeatureFilter,
    FeatureGroupSummary,
    FeatureLiveState,
    ManagedWorktreeSummary,
    NavSection,
    PrLifecycleItem,
    QaMessageEntry,
    QaPinnedContext,
    RunDetailResponse,
    RunStatus,
    RunTranscriptResponse,
    ThemeMode,
    WorkflowKind,
    WorkspaceAnalytics,
} from "./types";
import { buildUnifiedFeatures } from "./utils/unified";
import { AnalyticsView } from "./views/AnalyticsView";
import { HomeView } from "./views/HomeView";
import { defaultStageTab, UnifiedFeatureView } from "./views/UnifiedFeatureView";
import { WorktreesView } from "./views/WorktreesView";

const INTERESTING_ARTIFACT_RE =
    /^(retirement-note\.md|review-brief\.md|design\.md|evidence\.md|plan\.md|pr-preview(?:-[a-z0-9-]+)?\.md|task\.md|diff-(?:[a-z0-9-]+-)?r\d+\.patch|watch-\d+\.md)$/i;

function readSavedNumber(key: string, fallback: number, min: number, max: number): number {
    try {
        const raw = Number(localStorage.getItem(key));
        if (Number.isFinite(raw)) return Math.max(min, Math.min(max, Math.round(raw)));
    } catch {
        // ignore storage errors
    }
    return fallback;
}

function readSavedTheme(): ThemeMode {
    try {
        return localStorage.getItem("sf:theme") === "light" ? "light" : "dark";
    } catch {
        return "dark";
    }
}

export function App() {
    const [nav, setNav] = useState<NavSection>("home");
    const [sseConnected, setSseConnected] = useState(false);

    // Desktop layout & theme preferences
    const [theme, setTheme] = useState<ThemeMode>(readSavedTheme);
    const [sidebarOpen, setSidebarOpen] = useState(true);
    const [sidebarWidth, setSidebarWidth] = useState(() => readSavedNumber("sf:sidebar-width", 316, 240, 460));
    const [qaWidth, setQaWidth] = useState(() => readSavedNumber("sf:qa-width", 430, 340, 640));
    const [featureFilter, setFeatureFilter] = useState<FeatureFilter>("mine");
    const [currentUser, setCurrentUser] = useState<CurrentUserIdentity | null>(null);
    const [pinnedIds, setPinnedIds] = useState<number[]>([]);

    // Team Features & Local Runs
    const [features, setFeatures] = useState<FeatureLiveState[]>([]);
    const [featuresRefreshing, setFeaturesRefreshing] = useState(false);
    const [featureError, setFeatureError] = useState<string | null>(null);
    const [pinningFeature, setPinningFeature] = useState(false);

    const [runs, setRuns] = useState<EnrichedRunSummary[]>([]);
    const [featureGroups, setFeatureGroups] = useState<FeatureGroupSummary[]>([]);

    // Unified selection state
    const [selectedFeatureKey, setSelectedFeatureKey] = useState<string | null>(null);
    const [selectedStageTab, setSelectedStageTab] = useState<FeatureStageTab>("overview");
    const [selectedRunId, setSelectedRunId] = useState<string | null>(null);

    // Run details, artifacts, transcripts caches
    const [runDetails, setRunDetails] = useState<Record<string, RunDetailResponse>>({});
    const [artifactsByRun, setArtifactsByRun] = useState<Record<string, Record<string, string>>>({});
    const [loadingRunId, setLoadingRunId] = useState<string | null>(null);
    const [transcriptByRun, setTranscriptByRun] = useState<Record<string, RunTranscriptResponse>>({});
    const [transcriptLoadingRunId, setTranscriptLoadingRunId] = useState<string | null>(null);

    // Analytics, Worktrees & PR Lifecycle states
    const [analytics, setAnalytics] = useState<WorkspaceAnalytics | null>(null);
    const [worktreesDir, setWorktreesDir] = useState("");
    const [worktrees, setWorktrees] = useState<ManagedWorktreeSummary[]>([]);
    const [prLifecycles, setPrLifecycles] = useState<Record<string, PrLifecycleItem>>({});

    // Command Palette, Q&A Drawer, Toast
    const [paletteOpen, setPaletteOpen] = useState(false);
    const [toastMsg, setToastMsg] = useState<string | null>(null);
    const toastTimerRef = useRef<number | null>(null);
    const prevRunStatusRef = useRef<Map<string, RunStatus>>(new Map());
    const transcriptReqSeqRef = useRef(0);
    const inFlightRunDetailRef = useRef<Set<string>>(new Set());

    const [qaOpen, setQaOpen] = useState(false);
    const [qaExplicitRunId, setQaExplicitRunId] = useState<string | undefined>(undefined);
    const [qaPinned, setQaPinned] = useState<QaPinnedContext | null>(null);
    const [qaEntries, setQaEntries] = useState<QaMessageEntry[]>([]);
    const [qaLoading, setQaLoading] = useState(false);
    const [qaError, setQaError] = useState("");

    // Unified features (ADO + local merged by AB# with automatic Mine detection)
    const pinnedIdSet = useMemo(() => new Set<number>(pinnedIds), [pinnedIds]);
    const unifiedFeatures = useMemo(
        () => buildUnifiedFeatures(features, featureGroups, runs, currentUser, pinnedIdSet),
        [features, featureGroups, runs, currentUser, pinnedIdSet],
    );

    const activeUnified = useMemo(
        () => unifiedFeatures.find((f) => f.id === selectedFeatureKey) || unifiedFeatures[0] || null,
        [unifiedFeatures, selectedFeatureKey],
    );

    // Apply Dark / Soft-Light theme to document + Electron native titlebar overlay
    useEffect(() => {
        const root = document.documentElement;
        root.classList.toggle("light", theme === "light");
        root.classList.toggle("dark", theme === "dark");
        try {
            localStorage.setItem("sf:theme", theme);
        } catch {
            // ignore
        }
        syncNativeTheme(theme);
    }, [theme]);

    // Persist split widths cleanly
    useEffect(() => {
        try {
            localStorage.setItem("sf:sidebar-width", String(sidebarWidth));
        } catch {
            // ignore
        }
    }, [sidebarWidth]);

    useEffect(() => {
        try {
            localStorage.setItem("sf:qa-width", String(qaWidth));
        } catch {
            // ignore
        }
    }, [qaWidth]);

    const showToast = useCallback((msg: string) => {
        setToastMsg(msg);
        if (toastTimerRef.current) window.clearTimeout(toastTimerRef.current);
        toastTimerRef.current = window.setTimeout(() => setToastMsg(null), 2200);
    }, []);

    const ensureRunLoaded = useCallback(async (runId: string) => {
        if (inFlightRunDetailRef.current.has(runId)) return;
        inFlightRunDetailRef.current.add(runId);
        setLoadingRunId(runId);
        try {
            const detail = await getRunDetail(runId);
            setRunDetails((prev) => ({ ...prev, [runId]: detail }));
            const wanted = detail.artifacts
                .map((a) => a.name)
                .filter((name) => INTERESTING_ARTIFACT_RE.test(name));
            if (wanted.length > 0) {
                const fetched = await Promise.all(
                    wanted.map(async (name) => {
                        try {
                            const art = await getRunArtifact(runId, name);
                            return [name, art.content] as const;
                        } catch {
                            return null;
                        }
                    }),
                );
                setArtifactsByRun((prev) => {
                    const nextMap = { ...(prev[runId] || {}) };
                    for (const pair of fetched) {
                        if (pair) nextMap[pair[0]] = pair[1];
                    }
                    return { ...prev, [runId]: nextMap };
                });
            }
        } finally {
            inFlightRunDetailRef.current.delete(runId);
            setLoadingRunId((cur) => (cur === runId ? null : cur));
        }
    }, []);

    const ensureTranscriptLoaded = useCallback(async (runId: string, agentId?: string | null) => {
        const seq = ++transcriptReqSeqRef.current;
        setTranscriptLoadingRunId(runId);
        try {
            const data = await getRunTranscript(runId, agentId);
            if (seq === transcriptReqSeqRef.current) {
                setTranscriptByRun((prev) => ({ ...prev, [runId]: data }));
            }
        } catch {
            // keep existing
        } finally {
            if (seq === transcriptReqSeqRef.current) {
                setTranscriptLoadingRunId((cur) => (cur === runId ? null : cur));
            }
        }
    }, []);

    const openUnifiedFeature = useCallback(
        (id: string, explicitStage?: WorkflowKind, explicitRunId?: string) => {
            setQaExplicitRunId(undefined);
            setSelectedFeatureKey(id);
            const target = unifiedFeatures.find((f) => f.id === id) || null;
            const nextStage: FeatureStageTab = explicitStage ?? (target ? defaultStageTab(target) : "overview");
            setSelectedStageTab(nextStage);
            if (nextStage !== "overview") {
                const rid = explicitRunId ?? target?.stages[nextStage]?.[0]?.id ?? null;
                setSelectedRunId(rid);
                if (rid) void ensureRunLoaded(rid);
            } else {
                setSelectedRunId(null);
            }
            setNav("features");
        },
        [unifiedFeatures, ensureRunLoaded],
    );

    const loadLocalWorkspace = useCallback(async () => {
        const [runsRes, anaRes, wtRes, lcRes] = await Promise.allSettled([
            getRuns(100),
            getAnalytics(),
            getWorktrees(),
            getPrLifecycles(),
        ]);
        if (lcRes.status === "fulfilled") {
            const byUrl: Record<string, PrLifecycleItem> = {};
            for (const item of lcRes.value.lifecycles) byUrl[item.prUrl] = item;
            setPrLifecycles(byUrl);
        }
        if (runsRes.status === "fulfilled") {
            const { runs: nextRuns, featureGroups: nextGroups } = runsRes.value;
            // Fire native OS notifications when a running workflow reaches completed, paused, or failed!
            const prevMap = prevRunStatusRef.current;
            if (prevMap.size > 0) {
                for (const r of nextRuns) {
                    const prev = prevMap.get(r.id);
                    if (prev === "running" && (r.status === "completed" || r.status === "paused" || r.status === "failed")) {
                        const verb =
                            r.status === "completed"
                                ? "completed"
                                : r.status === "paused"
                                  ? "paused for approval"
                                  : "failed";
                        notifyDesktop({
                            title: `Software Factory · ${r.workflow} ${verb}`,
                            body: r.displayTitle,
                            runId: r.id,
                        });
                    }
                }
            }
            prevRunStatusRef.current = new Map(nextRuns.map((r) => [r.id, r.status]));
            setRuns(nextRuns);
            setFeatureGroups(nextGroups);
        }
        if (anaRes.status === "fulfilled") {
            setAnalytics(anaRes.value);
        }
        if (wtRes.status === "fulfilled") {
            setWorktreesDir(wtRes.value.worktreesDir);
            setWorktrees(wtRes.value.worktrees);
        }
    }, []);

    const loadTeamFeatures = useCallback(async (opts: { fast?: boolean; refresh?: boolean } = {}) => {
        setFeaturesRefreshing(true);
        try {
            const res = await getFeatures(opts);
            setFeatures(res.features);
            setFeatureError(res.error);
            setFeaturesRefreshing(Boolean(res.refreshing));
            if (res.currentUser && (res.currentUser.name || res.currentUser.email)) {
                setCurrentUser(res.currentUser);
            }
            if (Array.isArray(res.pinnedIds)) {
                setPinnedIds(res.pinnedIds);
            }
        } catch (err) {
            setFeatureError(err instanceof Error ? err.message : String(err));
            setFeaturesRefreshing(false);
        }
    }, []);

    // Initial parallel paint burst
    useEffect(() => {
        void getHealth()
            .then((h) => {
                if (h.currentUser && (h.currentUser.name || h.currentUser.email)) {
                    setCurrentUser(h.currentUser);
                }
            })
            .catch(() => {});
        void loadLocalWorkspace();
        void loadTeamFeatures({ fast: true });
    }, [loadLocalWorkspace, loadTeamFeatures]);

    // Handle click on native Electron OS Notification -> jump directly to that run
    useEffect(() => {
        if (!window.sfDesktop?.onNavigateRun) return;
        return window.sfDesktop.onNavigateRun((runId) => {
            const run = runs.find((r) => r.id === runId);
            if (!run) return;
            const uf = unifiedFeatures.find((f) => f.runs.some((x) => x.id === runId));
            if (uf) {
                openUnifiedFeature(uf.id, run.workflow, run.id);
            }
        });
    }, [runs, unifiedFeatures, openUnifiedFeature]);

    // Keep selectedFeatureKey valid once features hydrate
    useEffect(() => {
        if (!selectedFeatureKey && unifiedFeatures.length > 0) {
            const first = unifiedFeatures[0];
            setSelectedFeatureKey(first.id);
            setSelectedStageTab(defaultStageTab(first));
        }
    }, [selectedFeatureKey, unifiedFeatures]);

    // Active Q&A scope derivation
    const qaScope = useMemo(() => {
        if (qaExplicitRunId) {
            const r = runs.find((x) => x.id === qaExplicitRunId);
            return {
                scopeKey: `run:${qaExplicitRunId}`,
                scopeLabel: r ? `${r.workflow} · ${r.id.slice(0, 8)}` : `Run ${qaExplicitRunId.slice(0, 8)}`,
                runId: qaExplicitRunId,
                featureId: r?.featureId ? Number(r.featureId) : undefined,
                contextHint: "run" as const,
            };
        }
        if (nav === "features" && activeUnified) {
            if (selectedStageTab !== "overview") {
                const list = activeUnified.stages[selectedStageTab] || [];
                const r = list.find((x) => x.id === selectedRunId) || list[0];
                if (r) {
                    return {
                        scopeKey: `run:${r.id}`,
                        scopeLabel: `${r.workflow} · ${r.id.slice(0, 8)}`,
                        runId: r.id,
                        featureId: r.featureId ? Number(r.featureId) : activeUnified.featureId ?? undefined,
                        contextHint: "run" as const,
                    };
                }
            }
            if (activeUnified.featureId) {
                return {
                    scopeKey: `feature:${activeUnified.featureId}`,
                    scopeLabel: `Feature AB#${activeUnified.featureId}`,
                    runId: undefined,
                    featureId: activeUnified.featureId,
                    contextHint: "feature" as const,
                };
            }
            const fallbackRun = activeUnified.runs[0];
            if (fallbackRun) {
                return {
                    scopeKey: `run:${fallbackRun.id}`,
                    scopeLabel: `${fallbackRun.workflow} · ${fallbackRun.id.slice(0, 8)}`,
                    runId: fallbackRun.id,
                    featureId: undefined,
                    contextHint: "run" as const,
                };
            }
        }
        return {
            scopeKey: "workspace",
            scopeLabel: "Workspace",
            runId: undefined,
            featureId: undefined,
            contextHint: "general" as const,
        };
    }, [qaExplicitRunId, nav, activeUnified, selectedStageTab, selectedRunId, runs]);

    const refreshQaThread = useCallback(async (scopeKey: string) => {
        setQaLoading(true);
        setQaError("");
        try {
            const res = await getQaEntries(scopeKey);
            setQaEntries(res.entries);
        } catch (err) {
            setQaError(err instanceof Error ? err.message : String(err));
        } finally {
            setQaLoading(false);
        }
    }, []);

    useEffect(() => {
        if (qaOpen) {
            void refreshQaThread(qaScope.scopeKey);
        }
    }, [qaOpen, qaScope.scopeKey, refreshQaThread]);

    // Live SSE subscription
    useEffect(() => {
        const es = new EventSource("/api/events");
        es.addEventListener("connected", () => setSseConnected(true));
        es.addEventListener("runs", () => {
            void loadLocalWorkspace();
            if (selectedRunId) void ensureRunLoaded(selectedRunId);
        });
        es.addEventListener("features", () => {
            void loadTeamFeatures();
        });
        es.addEventListener("pr-lifecycle", (ev) => {
            void getPrLifecycles()
                .then((res) => {
                    const byUrl: Record<string, PrLifecycleItem> = {};
                    for (const item of res.lifecycles) byUrl[item.prUrl] = item;
                    setPrLifecycles(byUrl);
                })
                .catch(() => {});
            try {
                const payload = JSON.parse((ev as MessageEvent).data) as {
                    phase?: string;
                    summary?: string;
                    prNumber?: number;
                };
                if (payload.phase && payload.summary) {
                    const heading =
                        payload.phase === "approved-ready-to-merge"
                            ? `PR !${payload.prNumber ?? ""} approved and ready to merge`
                            : payload.phase === "human-comments"
                              ? `New human review comment on PR !${payload.prNumber ?? ""}`
                              : payload.phase === "merged"
                                ? `PR !${payload.prNumber ?? ""} merged`
                                : `PR !${payload.prNumber ?? ""} update (${payload.phase})`;
                    notifyDesktop({ title: heading.trim(), body: payload.summary });
                }
            } catch {
                // ignore
            }
        });
        es.addEventListener("qa", (ev) => {
            try {
                const payload = JSON.parse((ev as MessageEvent).data) as { scopeKey?: string };
                if (payload.scopeKey === qaScope.scopeKey) {
                    void refreshQaThread(qaScope.scopeKey);
                }
            } catch {
                // ignore
            }
        });
        es.onerror = () => setSseConnected(false);
        return () => es.close();
    }, [loadLocalWorkspace, loadTeamFeatures, ensureRunLoaded, selectedRunId, qaScope.scopeKey, refreshQaThread]);

    // Global keyboard shortcuts: Ctrl+K palette, [ Focus Reader sidebar toggle
    useEffect(() => {
        const onKeyDown = (e: KeyboardEvent) => {
            const target = e.target as HTMLElement | null;
            const inInput = Boolean(
                target && (target.tagName === "INPUT" || target.tagName === "TEXTAREA" || target.isContentEditable),
            );
            if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
                e.preventDefault();
                setPaletteOpen((v) => !v);
            } else if (e.key === "Escape" && paletteOpen) {
                setPaletteOpen(false);
            } else if (!inInput && !e.ctrlKey && !e.metaKey && !e.altKey && e.key === "[") {
                e.preventDefault();
                setSidebarOpen((v) => !v);
            }
        };
        window.addEventListener("keydown", onKeyDown);
        return () => window.removeEventListener("keydown", onKeyDown);
    }, [paletteOpen]);

    const handleRefreshAll = useCallback(() => {
        void loadLocalWorkspace();
        void loadTeamFeatures({ refresh: true });
        if (selectedRunId) {
            void ensureRunLoaded(selectedRunId);
            void ensureTranscriptLoaded(selectedRunId, transcriptByRun[selectedRunId]?.selectedAgentId);
        }
        showToast("Refreshing live ADO & workspace state");
    }, [loadLocalWorkspace, loadTeamFeatures, selectedRunId, ensureRunLoaded, ensureTranscriptLoaded, transcriptByRun, showToast]);

    const handlePinFeature = useCallback(
        async (featureId: number) => {
            setPinningFeature(true);
            try {
                const { feature } = await pinFeature(featureId);
                setFeatures((prev) =>
                    [feature, ...prev.filter((f) => f.featureId !== feature.featureId)].sort(
                        (a, b) => b.featureId - a.featureId,
                    ),
                );
                setPinnedIds((prev) => (prev.includes(feature.featureId) ? prev : [...prev, feature.featureId]));
                if (feature.stage === "complete") {
                    setFeatureFilter("done");
                }
                setSelectedFeatureKey(`ado:${feature.featureId}`);
                setSelectedStageTab("overview");
                setNav("features");
                showToast(`Pinned Feature AB#${feature.featureId}`);
            } catch (err) {
                showToast(err instanceof Error ? err.message : "Failed to load feature");
            } finally {
                setPinningFeature(false);
            }
        },
        [showToast],
    );

    const handleOpenQa = useCallback((pinned: QaPinnedContext | null, explicitRunId?: string) => {
        setQaPinned(pinned);
        setQaExplicitRunId(explicitRunId);
        setQaOpen(true);
    }, []);

    const handleAskQa = useCallback(
        async (question: string): Promise<boolean> => {
            setQaError("");
            try {
                const res = await askQa({
                    scopeKey: qaScope.scopeKey,
                    question,
                    runId: qaScope.runId,
                    featureId: qaScope.featureId,
                    pinnedContext: qaPinned,
                });
                setQaEntries(res.entries);
                setQaPinned(null);
                return true;
            } catch (err) {
                setQaError(err instanceof Error ? err.message : String(err));
                return false;
            }
        },
        [qaScope, qaPinned],
    );

    const handleResetQa = useCallback(async () => {
        try {
            await resetQa(qaScope.scopeKey);
            setQaEntries([]);
            showToast("Cleared Q&A thread");
        } catch (err) {
            setQaError(err instanceof Error ? err.message : String(err));
        }
    }, [qaScope.scopeKey, showToast]);

    return (
        <div className="sf-frame flex h-screen w-screen flex-col overflow-hidden">
            <Titlebar
                sseConnected={sseConnected}
                featuresRefreshing={featuresRefreshing}
                sidebarOpen={sidebarOpen}
                theme={theme}
                qaOpen={qaOpen}
                qaCount={qaEntries.length}
                onToggleSidebar={() => setSidebarOpen((v) => !v)}
                onToggleTheme={() => setTheme((t) => (t === "dark" ? "light" : "dark"))}
                onOpenPalette={() => setPaletteOpen(true)}
                onRefresh={handleRefreshAll}
                onToggleQa={() => {
                    setQaExplicitRunId(undefined);
                    setQaOpen((v) => !v);
                }}
            />

            <div className="flex min-h-0 flex-1 overflow-hidden">
                {sidebarOpen && (
                    <>
                        <Sidebar
                            width={sidebarWidth}
                            nav={nav}
                            onSelectNav={(n) => {
                                setQaExplicitRunId(undefined);
                                setNav(n);
                            }}
                            unifiedFeatures={unifiedFeatures}
                            featureFilter={featureFilter}
                            onSelectFilter={setFeatureFilter}
                            featuresRefreshing={featuresRefreshing}
                            totalRuns={runs.length}
                            worktreesCount={worktrees.length}
                            selectedFeatureKey={activeUnified?.id ?? null}
                            onSelectUnifiedFeature={(id) => openUnifiedFeature(id)}
                            onPinFeature={handlePinFeature}
                            pinningFeature={pinningFeature}
                        />
                        <SplitHandle
                            side="left"
                            onDrag={(dx) => setSidebarWidth((w) => Math.max(240, Math.min(460, w + dx)))}
                        />
                    </>
                )}

                <main className="sf-canvas-bg min-w-0 flex-1 overflow-y-auto">
                    {featureError && (nav === "features" || nav === "home") && (
                        <div className="mx-auto max-w-[1260px] px-6 pt-4">
                            <div className="rounded-xl border border-amber-400/30 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-200">
                                ADO live discovery notice: {featureError}
                            </div>
                        </div>
                    )}

                    {nav === "home" && (
                        <HomeView
                            unifiedFeatures={unifiedFeatures}
                            runs={runs}
                            analytics={analytics}
                            worktrees={worktrees}
                            onOpenFeature={openUnifiedFeature}
                            onSelectNav={(n) => setNav(n)}
                            onToast={showToast}
                        />
                    )}

                    {nav === "features" && (
                        <UnifiedFeatureView
                            feature={activeUnified}
                            stageTab={selectedStageTab}
                            selectedRunId={selectedRunId}
                            onSelectStageTab={setSelectedStageTab}
                            onSelectRunId={setSelectedRunId}
                            runDetails={runDetails}
                            artifactsByRun={artifactsByRun}
                            loadingRunId={loadingRunId}
                            transcriptByRun={transcriptByRun}
                            transcriptLoadingRunId={transcriptLoadingRunId}
                            worktrees={worktrees}
                            prLifecycles={prLifecycles}
                            onEnsureRun={ensureRunLoaded}
                            onEnsureTranscript={ensureTranscriptLoaded}
                            onAsk={handleOpenQa}
                            onToast={showToast}
                        />
                    )}

                    {nav === "analytics" && <AnalyticsView analytics={analytics} />}

                    {nav === "worktrees" && (
                        <WorktreesView worktreesDir={worktreesDir} worktrees={worktrees} onToast={showToast} />
                    )}
                </main>

                {qaOpen && (
                    <SplitHandle
                        side="right"
                        onDrag={(dx) => setQaWidth((w) => Math.max(340, Math.min(640, w + dx)))}
                    />
                )}
                <QaDrawer
                    open={qaOpen}
                    width={qaWidth}
                    scopeLabel={qaScope.scopeLabel}
                    contextHint={qaScope.contextHint}
                    pinned={qaPinned}
                    entries={qaEntries}
                    loading={qaLoading}
                    error={qaError}
                    onClose={() => setQaOpen(false)}
                    onClearPinned={() => setQaPinned(null)}
                    onAsk={handleAskQa}
                    onReset={handleResetQa}
                    onToast={showToast}
                />
            </div>

            <CommandPalette
                open={paletteOpen}
                unifiedFeatures={unifiedFeatures}
                onClose={() => setPaletteOpen(false)}
                onSelectNav={(n) => {
                    setQaExplicitRunId(undefined);
                    setNav(n);
                }}
                onSelectFeature={(id) => openUnifiedFeature(id)}
                onRefresh={handleRefreshAll}
                onOpenQa={() => handleOpenQa(null)}
            />

            <Toast message={toastMsg} />
        </div>
    );
}
