// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import type {
    EnrichedRunSummary,
    FeatureGroupSummary,
    FeatureLiveState,
    FeaturesResponse,
    HealthResponse,
    ManagedWorktreeSummary,
    PrLifecycleItem,
    QaMessageEntry,
    QaPinnedContext,
    RunDetailResponse,
    RunTranscriptResponse,
    WorkspaceAnalytics,
} from "./types";

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
    const res = await fetch(url, init);
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
        const msg = (data as { error?: string })?.error || `HTTP ${res.status}`;
        throw new Error(msg);
    }
    return data as T;
}

export function getHealth(): Promise<HealthResponse> {
    return fetchJson("/api/health");
}

export function getRuns(limit = 100): Promise<{ runs: EnrichedRunSummary[]; featureGroups: FeatureGroupSummary[] }> {
    return fetchJson(`/api/runs?limit=${limit}`);
}

export function getRunDetail(runId: string): Promise<RunDetailResponse> {
    return fetchJson(`/api/runs/${encodeURIComponent(runId)}`);
}

export function getRunArtifact(runId: string, fileName: string): Promise<{ name: string; content: string; truncated: boolean }> {
    return fetchJson(`/api/runs/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(fileName)}`);
}

export function getRunTranscript(runId: string, agentId?: string | null): Promise<RunTranscriptResponse> {
    const qs = agentId ? `?agentId=${encodeURIComponent(agentId)}` : "";
    return fetchJson(`/api/runs/${encodeURIComponent(runId)}/transcript${qs}`);
}

export function getFeatures(opts: { fast?: boolean; refresh?: boolean } = {}): Promise<FeaturesResponse> {
    const params = new URLSearchParams();
    if (opts.fast) params.set("fast", "1");
    if (opts.refresh) params.set("refresh", "1");
    const qs = params.toString();
    return fetchJson(`/api/features${qs ? `?${qs}` : ""}`);
}

export function pinFeature(featureId: number): Promise<{ feature: FeatureLiveState }> {
    return fetchJson(`/api/features/${featureId}`);
}

export function getAnalytics(): Promise<WorkspaceAnalytics> {
    return fetchJson("/api/analytics");
}

export function getWorktrees(): Promise<{ worktreesDir: string; worktrees: ManagedWorktreeSummary[] }> {
    return fetchJson("/api/worktrees");
}

export function getPrLifecycles(opts: { featureId?: number; refresh?: boolean } = {}): Promise<{
    lifecycles: PrLifecycleItem[];
}> {
    const params = new URLSearchParams();
    if (opts.featureId) params.set("featureId", String(opts.featureId));
    if (opts.refresh) params.set("refresh", "1");
    const qs = params.toString();
    return fetchJson(`/api/lifecycle${qs ? `?${qs}` : ""}`);
}

export function getQaEntries(scopeKey: string): Promise<{ scopeKey: string; entries: QaMessageEntry[] }> {
    return fetchJson(`/api/qa?scope=${encodeURIComponent(scopeKey)}`);
}

export function askQa(payload: {
    scopeKey: string;
    question: string;
    runId?: string;
    featureId?: number;
    pinnedContext?: QaPinnedContext | null;
}): Promise<{ entry: QaMessageEntry; entries: QaMessageEntry[] }> {
    return fetchJson("/api/qa/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
    });
}

export function resetQa(scopeKey: string): Promise<{ ok: boolean; entries: QaMessageEntry[] }> {
    return fetchJson("/api/qa/reset", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ scopeKey }),
    });
}

export function openExternalUrl(url: string): void {
    if (!url) return;
    if (window.sfDesktop?.openExternal) {
        void window.sfDesktop.openExternal(url);
    } else {
        window.open(url, "_blank", "noopener,noreferrer");
    }
}

export async function revealLocalPath(targetPath: string): Promise<boolean> {
    if (!targetPath || !window.sfDesktop?.revealPath) return false;
    return window.sfDesktop.revealPath(targetPath);
}

export async function openPathInVsCode(targetPath: string): Promise<boolean> {
    if (!targetPath || !window.sfDesktop?.openInVsCode) return false;
    return window.sfDesktop.openInVsCode(targetPath);
}

export function syncNativeTheme(theme: "dark" | "light"): void {
    if (window.sfDesktop?.setTheme) {
        void window.sfDesktop.setTheme(theme);
    }
}

export function notifyDesktop(payload: { title: string; body: string; runId?: string }): void {
    if (window.sfDesktop?.notify) {
        void window.sfDesktop.notify(payload);
    }
}
