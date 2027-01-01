// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

export type WorkflowKind = "sf-design" | "sf-plan" | "sf-code" | "sf-watch" | "sf-retire";
export type RunStatus = "running" | "paused" | "completed" | "failed" | "cancelled";
export type NavSection = "home" | "features" | "analytics" | "worktrees";
export type FeatureFilter = "mine" | "team" | "local" | "done";
export type ThemeMode = "dark" | "light";

export interface CurrentUserIdentity {
    name: string | null;
    email: string | null;
}

export interface RunUsageSummary {
    sessionId: string | null;
    subagentCount: number;
    totalCredits: number;
    totalActiveMs: number;
    models: string[];
}

export interface RunMetrics {
    reviewRounds?: number;
    verdict?: string;
    verifyOutcome?: string;
    changedFilesCount?: number;
    pbiCount?: number;
    repairsApplied?: number;
    durationMs?: number;
    lineageRunIds?: string[];
    [key: string]: unknown;
}

export interface EnrichedRunSummary {
    id: string;
    workflow: WorkflowKind;
    status: RunStatus;
    phase: string;
    featureId: string | null;
    pbiId: string | null;
    repo: string | null;
    branch: string | null;
    prUrl: string | null;
    artifactDir: string | null;
    summary: string | null;
    sessionId: string | null;
    metrics: RunMetrics | null;
    startedAt: string;
    updatedAt: string;
    finishedAt: string | null;
    durationMs: number;
    displayTitle: string;
    usage: RunUsageSummary;
    inferredMetrics: RunMetrics;
    lineageRunIds: string[];
}

export interface FeatureGroupSummary {
    key: string;
    title: string;
    featureId: string | null;
    repos: string[];
    status: RunStatus;
    latestWorkflow: WorkflowKind;
    runCount: number;
    totalDurationMs: number;
    totalCredits: number;
    totalSubagents: number;
    startedAt: string;
    updatedAt: string;
    runIds: string[];
    stages: Record<WorkflowKind, EnrichedRunSummary[]>;
}

export interface RunEventRecord {
    id: number;
    runId: string;
    ts: string;
    phase: string;
    message: string;
}

export interface ArtifactInfo {
    name: string;
    size: number;
    updatedAt: string;
}

export interface PlanPbiItem {
    localId: string;
    title: string;
    repository: string;
    summary: string;
    isPremortem?: boolean;
    dependsOn?: Array<string | { id: string }>;
    files?: Array<string | { path: string }>;
    tests?: Array<string | { path: string }>;
    acceptanceCriteria?: Array<string | { criterion: string }>;
}

export interface DesignMeta {
    title?: string;
    summary?: string;
    featureFlags?: Array<{ name: string; defaultOff?: boolean; scope?: string }>;
    openDecisions?: Array<{ question: string; recommendation: string }>;
}

export interface RunDetailResponse {
    run: EnrichedRunSummary;
    events: RunEventRecord[];
    artifacts: ArtifactInfo[];
    durationMs: number;
    displayTitle: string;
    usage: RunUsageSummary;
    designMeta?: DesignMeta;
    planData?: { pbis?: PlanPbiItem[] };
    reviewRounds?: Array<{ name: string; content: string }>;
    inferredMetrics: RunMetrics;
}

export interface LinkedPrInfo {
    url: string;
    prNumber: number;
    repoSlug: string;
    state: string;
    isDraft: boolean;
    title: string;
    headBranch?: string;
    baseBranch?: string;
    createdBy?: string | null;
    createdByEmail?: string | null;
}

export interface ChildPbiLiveState {
    id: number;
    title: string;
    state: string;
    adoUrl?: string;
    repository: string | null;
    assignedTo: string | null;
    assignedToEmail?: string | null;
    predecessorIds: number[];
    linkedPrs: LinkedPrInfo[];
    isDone: boolean;
    isReady: boolean;
}

export interface FeatureLiveState {
    featureId: number;
    title: string;
    state: string;
    description: string;
    acceptanceCriteria: string;
    adoUrl: string;
    areaPath: string;
    iterationPath: string;
    changedDate?: string;
    assignedTo: string | null;
    assignedToEmail?: string | null;
    tags: string[];
    stage: "needs-design" | "design-in-review" | "needs-plan" | "ready-to-code" | "watching-prs" | "complete";
    designPrs: LinkedPrInfo[];
    children: ChildPbiLiveState[];
    readyPbis: number[];
    openCodePrs: LinkedPrInfo[];
    nextCommand: string;
    summary: string;
}

export interface FeaturesResponse {
    features: FeatureLiveState[];
    error: string | null;
    cached: boolean;
    refreshing?: boolean;
    currentUser?: CurrentUserIdentity;
    pinnedIds?: number[];
}

export type PrLifecyclePhase =
    | "ci-running"
    | "ci-failed"
    | "ci-infra-flake"
    | "human-comments"
    | "bot-comments"
    | "merge-conflict"
    | "awaiting-approval"
    | "approved-ready-to-merge"
    | "merged"
    | "closed";

export interface PrLifecycleItem {
    prUrl: string;
    featureId: string | null;
    pbiId: string | null;
    repo: string | null;
    phase: PrLifecyclePhase;
    fingerprint: string;
    headSha: string | null;
    summary: string | null;
    payload: {
        prNumber?: number;
        readyToMerge?: boolean;
        humanThreadCount?: number;
        botThreadCount?: number;
        humanAuthors?: string[];
        approvedBy?: string[];
        failedPrChecks?: string[];
    };
    updatedAt: string;
}

export interface StageAnalytics {
    workflow: WorkflowKind;
    runs: number;
    completed: number;
    failed: number;
    totalDurationMs: number;
    totalCredits: number;
    subagentCount: number;
    avgDurationMs: number;
    firstPassRatePct: number | null;
    timeSharePct: number;
    creditSharePct: number;
}

export interface WorkspaceAnalytics {
    totalRuns: number;
    activeRuns: number;
    pausedRuns: number;
    completedRuns: number;
    failedRuns: number;
    totalDurationMs: number;
    totalCredits: number;
    totalSubagents: number;
    stages: StageAnalytics[];
}

export interface ManagedWorktreeSummary {
    repo: string;
    name: string;
    path: string;
    branch: string;
    dirtyCount: number;
}

export interface TranscriptTokenInfo {
    input: number;
    reasoning: number;
    output: number;
    durationMs?: number;
}

export interface TranscriptItem {
    id: string;
    kind: "prompt" | "thought" | "tool_call" | "assistant" | "lifecycle";
    timestamp: string;
    turnId?: string;
    title: string;
    content: string;
    attachedDataPreview?: string;
    toolName?: string;
    toolTarget?: string;
    toolStatus?: "running" | "completed" | "failed";
    toolOutput?: string;
    tokens?: TranscriptTokenInfo;
}

export interface TranscriptAgentSummary {
    agentId: string;
    label: string;
    agentType: string;
    status: string;
    model: string | null;
    reasoningEffort: string | null;
    startedAtMs: number | null;
    completedAtMs: number | null;
    activeMs: number;
    credits: number;
    messageCount: number;
    thoughtCount: number;
    toolCallCount: number;
    totalTokens: number;
}

export interface RunTranscriptResponse {
    runId: string;
    sessionId: string | null;
    available: boolean;
    agents: TranscriptAgentSummary[];
    selectedAgentId: string | null;
    transcript: TranscriptItem[];
    totalCredits: number;
}

export interface QaPinnedContext {
    kind: string;
    title: string;
    subtitle?: string;
    excerpt?: string;
    runId?: string;
}

export interface QaMessageEntry {
    id: string;
    scopeKey: string;
    contextKind?: string | null;
    contextTitle?: string | null;
    question: string;
    answer: string | null;
    status: "running" | "completed" | "failed";
    error: string | null;
    elapsedMs: number | null;
    createdAt: string;
    completedAt: string | null;
}

export interface HealthResponse {
    ok: boolean;
    version: string;
    workspaceRoot: string;
    dbPath: string;
    adoOrgUrl: string;
    adoProject: string;
    currentUser?: CurrentUserIdentity;
    workflows: WorkflowKind[];
    qaEnabled: boolean;
    uiMode?: string;
}

declare global {
    interface Window {
        sfDesktop?: {
            isElectron: boolean;
            platform: string;
            openExternal: (url: string) => Promise<void>;
            revealPath: (targetPath: string) => Promise<boolean>;
            openInVsCode: (targetPath: string) => Promise<boolean>;
            setTheme: (theme: ThemeMode) => Promise<void>;
            notify: (payload: { title: string; body: string; runId?: string }) => Promise<boolean>;
            onNavigateRun: (cb: (runId: string) => void) => () => void;
        };
    }
}
