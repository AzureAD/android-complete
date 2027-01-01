// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { getCachedAdoUser, listTaggedFeatureIdsRest, type AdoUserIdentity, type FetchLike } from "../core/ado-rest.ts";
import { loadConfig, type SfConfig } from "../core/config.ts";
import { runCommand, type ExecRunner } from "../core/exec.ts";
import { inspectFeatureLive, inspectFeaturesBatchLive, type FeatureLiveState } from "../core/feature-state.ts";
import { derivePrLifecycle } from "../core/pr-lifecycle.ts";
import { fetchPrSnapshot } from "../core/providers.ts";
import { RunStore, type PrLifecycleRecord, type RunRecord, type RunStatus, type WorkflowKind } from "../core/store.ts";
import { extractLineageRunIds } from "../workflows/helpers.ts";
import { DashboardQaService, type QaPinnedContext } from "./qa.ts";
import {
    readRunTranscript,
    readRunUsageSummary,
    readWorkflowRunTerminalState,
    resolveSessionIdForRun,
    type RunUsageSummary,
} from "./transcripts.ts";

export interface EnrichedRunSummary extends RunRecord {
    durationMs: number;
    displayTitle: string;
    usage: RunUsageSummary;
    inferredMetrics: Record<string, unknown>;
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

export interface ManagedWorktreeSummary {
    repo: string;
    name: string;
    path: string;
    branch: string;
    dirtyCount: number;
}

export interface DashboardServerDeps {
    config?: SfConfig;
    store?: RunStore;
    runner?: ExecRunner;
    qaRunner?: ExecRunner;
    fetchFn?: FetchLike;
    inspectFeatureLiveFn?: typeof inspectFeatureLive;
    listTaggedFeatureIdsFn?: typeof listTaggedFeatureIdsRest;
    fetchPrSnapshotFn?: typeof fetchPrSnapshot;
    prPollIntervalMs?: number;
    sessionStateRoot?: string;
}

export interface DashboardServerHandle {
    server: http.Server;
    port: number;
    url: string;
    close: () => Promise<void>;
}

const MAX_ARTIFACT_BYTES = 512 * 1024;
const MAX_JSON_BODY_BYTES = 64 * 1024;
const FEATURE_CACHE_TTL_MS = 60_000;

const PUBLIC_MIME: Record<string, string> = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json; charset=utf-8",
    ".woff2": "font/woff2",
};

const DASHBOARD_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)));
const REACT_DIST_DIR = path.resolve(DASHBOARD_DIR, "..", "dashboard-app", "dist");
const FALLBACK_PUBLIC_DIR = path.resolve(DASHBOARD_DIR, "public");

function hasReactDist(): boolean {
    return existsSync(path.join(REACT_DIST_DIR, "index.html"));
}

function readFromDir(baseDir: string, relPath: string): { content: Buffer; contentType: string } | null {
    const clean = relPath.replace(/^\/+/, "");
    if (!clean || clean.includes("..") || clean.includes("\\")) return null;
    const target = path.resolve(baseDir, clean);
    if (!target.startsWith(baseDir + path.sep) || !existsSync(target) || !statSync(target).isFile()) {
        return null;
    }
    const ext = path.extname(target).toLowerCase();
    return {
        content: readFileSync(target),
        contentType: PUBLIC_MIME[ext] ?? "application/octet-stream",
    };
}

function readUiAsset(relPath: string): { content: Buffer; contentType: string } | null {
    if (hasReactDist()) {
        const reactHit = readFromDir(REACT_DIST_DIR, relPath);
        if (reactHit) return reactHit;
    }
    return readFromDir(FALLBACK_PUBLIC_DIR, relPath);
}

function readPublicAsset(relPath: string): { content: Buffer; contentType: string } | null {
    if (hasReactDist()) {
        const fromDistAssets = readFromDir(path.join(REACT_DIST_DIR, "assets"), relPath);
        if (fromDistAssets) return fromDistAssets;
    }
    return readFromDir(FALLBACK_PUBLIC_DIR, relPath);
}

function isAllowedLoopbackHost(req: http.IncomingMessage): boolean {
    const rawHost = req.headers.host;
    if (!rawHost) return false;
    return /^(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?$/i.test(rawHost.trim());
}

function isAllowedLoopbackOrigin(req: http.IncomingMessage): boolean {
    const origin = req.headers.origin;
    if (!origin) return true; // Same-origin/CLI/curl requests omit Origin
    return /^https?:\/\/(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?$/i.test(origin);
}

async function readJsonBody(req: http.IncomingMessage): Promise<Record<string, unknown>> {
    const chunks: Buffer[] = [];
    let total = 0;
    for await (const chunk of req) {
        const buf = Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk);
        total += buf.length;
        if (total > MAX_JSON_BODY_BYTES) {
            throw new Error("Request body exceeds 64KB limit.");
        }
        chunks.push(buf);
    }
    const raw = Buffer.concat(chunks).toString("utf8").trim();
    if (!raw) return {};
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
        throw new Error("Request body must be a JSON object.");
    }
    return parsed as Record<string, unknown>;
}

function computeRunDurationMs(run: RunRecord): number {
    if (run.metrics?.durationMs && run.metrics.durationMs > 0) return run.metrics.durationMs;
    const start = Date.parse(run.startedAt);
    const end = Date.parse(run.finishedAt || run.updatedAt);
    if (!Number.isFinite(start) || !Number.isFinite(end)) return 0;
    return Math.max(0, end - start);
}

function extractHeadingFromText(text: string): string {
    for (const raw of text.split(/\r?\n/).slice(0, 40)) {
        const m = raw.trim().match(/^#\s+(.+?)\s*#*$/);
        if (m) {
            const clean = m[1]
                .replace(/`/g, "")
                .replace(/^(?:Engineering\s+Design|Design(?:\s+Document)?|Implementation\s+Plan|Requirements|Specification)\s*:\s*/i, "")
                .trim();
            if (clean && !/^(design|plan|spec|task|readme)$/i.test(clean)) {
                return clean.slice(0, 110);
            }
        }
    }
    return "";
}

function deriveRunDisplayTitle(run: RunRecord, artifacts: Array<{ name: string }>): string {
    const readText = (name: string) =>
        artifacts.some((a) => a.name === name) ? (readSafeRunArtifact(run.artifactDir, name)?.content ?? "") : "";

    if (artifacts.some((a) => a.name === "design-meta.json")) {
        try {
            const meta = JSON.parse(readText("design-meta.json")) as { title?: string };
            if (meta.title?.trim()) return meta.title.trim();
        } catch { /* ignore */ }
    }
    for (const candidate of ["retirement-note.md", "design.md", "plan.md", "task.md", "requirements.md", "pr-preview.md"]) {
        const h1 = extractHeadingFromText(readText(candidate));
        if (h1) return h1;
    }
    if (run.pbiId) return `PBI AB#${run.pbiId}${run.repo ? ` (${run.repo})` : ""}`;
    if (run.featureId) return `Feature AB#${run.featureId} · ${run.workflow}`;
    if (run.prUrl) return `PR Watch · ${run.prUrl.split("/").slice(-1)[0]}`;
    return `${run.workflow}${run.repo ? ` · ${run.repo}` : ""}`;
}

function extractArtifactLineageIds(run: RunRecord, artifacts: Array<{ name: string }>): string[] {
    const sources: Array<string | null | undefined> = [];
    for (const candidate of ["task.md", "plan.md", "requirements.md", "design.md"]) {
        if (!artifacts.some((a) => a.name === candidate)) continue;
        const art = readSafeRunArtifact(run.artifactDir, candidate);
        if (art) sources.push(art.content.slice(0, 16_384));
    }
    const merged = new Set<string>(run.metrics?.lineageRunIds ?? []);
    for (const id of extractLineageRunIds(sources, run.id)) {
        merged.add(id);
    }
    merged.delete(run.id);
    return [...merged];
}

function inferLightweightMetrics(
    run: RunRecord,
    artifacts: Array<{ name: string }>,
    reviewRoundsData?: Array<{ name: string; content: string }>,
    planData?: unknown,
): Record<string, unknown> {
    const inferred: Record<string, unknown> = { ...(run.metrics ?? {}) };
    const reviewFiles = artifacts
        .filter((a) => /^(plan-)?review-r\d+\.md$/i.test(a.name))
        .sort((a, b) => a.name.localeCompare(b.name));
    if (!inferred.reviewRounds && reviewFiles.length > 0) inferred.reviewRounds = reviewFiles.length;
    if (!inferred.verdict && reviewFiles.length > 0) {
        const lastContent = reviewRoundsData
            ? (reviewRoundsData.at(-1)?.content ?? "")
            : (readSafeRunArtifact(run.artifactDir, reviewFiles.at(-1)!.name)?.content ?? "");
        if (/\*\*Verdict:\*\*\s*`GO`/i.test(lastContent)) inferred.verdict = "GO";
        else if (/\*\*Verdict:\*\*\s*`REVISE`/i.test(lastContent)) inferred.verdict = "REVISE";
    }
    if (!inferred.pbiCount) {
        let pd = planData;
        if (pd === undefined && artifacts.some((a) => a.name === "pbis.json")) {
            const art = readSafeRunArtifact(run.artifactDir, "pbis.json");
            if (art) {
                try { pd = JSON.parse(art.content); } catch { /* ignore */ }
            }
        }
        if (pd && typeof pd === "object" && Array.isArray((pd as { pbis?: unknown[] }).pbis)) {
            inferred.pbiCount = (pd as { pbis: unknown[] }).pbis.length;
        }
    }
    if (!inferred.changedFilesCount) {
        const diffFiles = artifacts
            .filter((a) => /^diff-r\d+\.patch$/i.test(a.name))
            .sort((a, b) => a.name.localeCompare(b.name));
        if (diffFiles.length > 0) {
            const patch = readSafeRunArtifact(run.artifactDir, diffFiles.at(-1)!.name)?.content ?? "";
            const matches = patch.match(/^diff --git /gm);
            if (matches && matches.length > 0) inferred.changedFilesCount = matches.length;
        }
    }
    if (!inferred.verifyOutcome && artifacts.some((a) => a.name === "pr-preview.md")) {
        const preview = readSafeRunArtifact(run.artifactDir, "pr-preview.md")?.content ?? "";
        if (/Local verification passed/i.test(preview)) inferred.verifyOutcome = "passed";
        else if (/deferred to remote CI/i.test(preview)) inferred.verifyOutcome = "ci-deferred";
        else if (/skipped/i.test(preview)) inferred.verifyOutcome = "skipped";
    }
    return inferred;
}

/**
 * Normalize a feature/run display title for fallback grouping of local-only runs
 * that lack an ADO Feature ID (strips leading action verbs and trailing repo qualifiers).
 */
export function normalizeFeatureTitle(title: string): string {
    let s = title.toLowerCase().replace(/`/g, "").trim();
    for (let i = 0; i < 2; i++) {
        s = s.replace(/^(?:pbi[-\s]*\d+\s*[:\-]?\s*|add|implement|create|build|fix|update|design|plan|refactor|flighted)\s+/i, "").trim();
    }
    s = s
        .replace(/\s+(?:in|for)\s+(?:common4j|common|msal|broker4j|broker|adal|authenticator|android-complete)\s*$/i, "")
        .replace(/\s*\((?:common4j|common|msal|broker4j|broker|adal|authenticator)\)\s*$/i, "")
        .replace(/[^a-z0-9]+/g, " ")
        .trim();
    return s;
}

/**
 * Deterministically group individual workflow runs (`sf-design`, `sf-plan`, `sf-code`, `sf-watch`)
 * into unified Feature groups using:
 * 1. Exact ADO `featureId`
 * 2. Explicit `.factory/runs/<runId>` lineage links (recorded in `metrics.lineageRunIds` or artifacts)
 * 3. Normalized title fallback for unlinked local-only runs (>= 3 meaningful tokens)
 */
export function groupRunsIntoFeatures(runs: readonly EnrichedRunSummary[]): FeatureGroupSummary[] {
    if (runs.length === 0) return [];

    const n = runs.length;
    const parent = Array.from({ length: n }, (_, i) => i);
    const compFeatureId: Array<string | null> = runs.map((r) => (r.featureId?.trim() ? r.featureId.trim() : null));

    const find = (x: number): number => {
        while (parent[x] !== x) {
            parent[x] = parent[parent[x]];
            x = parent[x];
        }
        return x;
    };

    const union = (a: number, b: number): boolean => {
        const ra = find(a);
        const rb = find(b);
        if (ra === rb) return true;
        const fa = compFeatureId[ra];
        const fb = compFeatureId[rb];
        if (fa && fb && fa !== fb) return false;
        parent[rb] = ra;
        compFeatureId[ra] = fa || fb;
        return true;
    };

    const idxById = new Map<string, number>();
    runs.forEach((r, i) => idxById.set(r.id, i));

    // Pass 1: exact ADO featureId
    const byFeatureId = new Map<string, number>();
    runs.forEach((r, i) => {
        const fid = r.featureId?.trim();
        if (!fid) return;
        const prev = byFeatureId.get(fid);
        if (prev !== undefined) union(prev, i);
        else byFeatureId.set(fid, i);
    });

    // Pass 2: explicit lineage references (.factory/runs/<runId>)
    runs.forEach((r, i) => {
        for (const refId of r.lineageRunIds ?? []) {
            const target = idxById.get(refId);
            if (target !== undefined) union(i, target);
        }
    });

    // Pass 2b: shared PR URL, PBI ID (explicit or sf/pbi-<id> branch), or non-default repo+branch
    // (automatically attaches standalone sf-watch runs to their parent sf-code / ADO Feature group!)
    const normalizePrKey = (u: string | null | undefined): string =>
        (u ?? "").trim().replace(/\/+$/, "").toLowerCase();
    const extractBranchPbiId = (branch: string | null | undefined): string | null => {
        const m = (branch ?? "").trim().match(/(?:^|\/)pbi-(\d+)\b/i);
        return m ? m[1] : null;
    };
    const isDefaultBranch = (b: string): boolean => /^(?:dev|working|main|master)$/i.test(b);

    const byPrUrl = new Map<string, number>();
    const byPbiId = new Map<string, number>();
    const byRepoBranch = new Map<string, number>();

    runs.forEach((r, i) => {
        const prKey = normalizePrKey(r.prUrl);
        if (prKey) {
            const prev = byPrUrl.get(prKey);
            if (prev !== undefined) union(prev, i);
            else byPrUrl.set(prKey, i);
        }

        const pbiKey = r.pbiId?.trim() || extractBranchPbiId(r.branch);
        if (pbiKey) {
            const prev = byPbiId.get(pbiKey);
            if (prev !== undefined) union(prev, i);
            else byPbiId.set(pbiKey, i);
        }

        const branch = r.branch?.trim();
        if (branch && !isDefaultBranch(branch)) {
            const rbKey = `${(r.repo ?? "").trim().toLowerCase()}::${branch.toLowerCase()}`;
            const prev = byRepoBranch.get(rbKey);
            if (prev !== undefined) union(prev, i);
            else byRepoBranch.set(rbKey, i);
        }
    });

    // Pass 3: normalized title fallback for local-only runs with >= 3 meaningful tokens
    const byNormTitle = new Map<string, number>();
    runs.forEach((r, i) => {
        const norm = normalizeFeatureTitle(r.displayTitle || "");
        const tokens = norm.split(" ").filter((t) => t.length >= 2);
        if (tokens.length < 3) return;
        const prev = byNormTitle.get(norm);
        if (prev !== undefined) {
            const ra = find(prev);
            const rb = find(i);
            if (!compFeatureId[ra] && !compFeatureId[rb]) {
                union(ra, rb);
            }
        } else {
            byNormTitle.set(norm, i);
        }
    });

    const buckets = new Map<number, EnrichedRunSummary[]>();
    runs.forEach((r, i) => {
        const root = find(i);
        const list = buckets.get(root);
        if (list) list.push(r);
        else buckets.set(root, [r]);
    });

    const workflowPriority: WorkflowKind[] = ["sf-watch", "sf-code", "sf-retire", "sf-plan", "sf-design"];
    const groups: FeatureGroupSummary[] = [];

    for (const [root, items] of buckets.entries()) {
        const stages: Record<WorkflowKind, EnrichedRunSummary[]> = {
            "sf-design": [],
            "sf-plan": [],
            "sf-code": [],
            "sf-watch": [],
            "sf-retire": [],
        };
        for (const item of items) {
            stages[item.workflow].push(item);
        }
        for (const wf of workflowPriority) {
            stages[wf].sort((a, b) => b.startedAt.localeCompare(a.startedAt));
        }

        const featureId = compFeatureId[root] || null;
        const canonicalRun =
            stages["sf-design"][0] ||
            stages["sf-retire"][0] ||
            stages["sf-plan"][0] ||
            stages["sf-code"][0] ||
            stages["sf-watch"][0] ||
            items[0];

        const earliestBy = (list: EnrichedRunSummary[]) =>
            list.length > 0 ? list[list.length - 1] : null;
        const anchorRun =
            earliestBy(stages["sf-design"]) ||
            earliestBy(stages["sf-plan"]) ||
            [...items].sort((a, b) => a.startedAt.localeCompare(b.startedAt))[0];

        const repoSet = new Set<string>();
        for (const r of items) {
            if (!r.repo) continue;
            for (const tok of r.repo.split(",")) {
                const clean = tok.trim();
                if (clean) repoSet.add(clean);
            }
        }

        const runningRun = items.find((r) => r.status === "running");
        const latestPerStage = workflowPriority.map((wf) => stages[wf][0]).filter(Boolean);
        let status: RunStatus = "completed";
        if (runningRun) status = "running";
        else if (latestPerStage.some((r) => r.status === "failed")) status = "failed";
        else if (latestPerStage.some((r) => r.status === "paused")) status = "paused";
        else if (latestPerStage.every((r) => r.status === "cancelled")) status = "cancelled";

        const latestWorkflow: WorkflowKind =
            runningRun?.workflow ||
            workflowPriority.find((wf) => stages[wf].length > 0) ||
            "sf-design";

        const totalDurationMs = items.reduce((sum, r) => sum + (r.durationMs || 0), 0);
        const totalCredits = Math.round(items.reduce((sum, r) => sum + (r.usage?.totalCredits || 0), 0) * 100) / 100;
        const totalSubagents = items.reduce((sum, r) => sum + (r.usage?.subagentCount || 0), 0);
        const startedAt = items.reduce((min, r) => (r.startedAt < min ? r.startedAt : min), items[0].startedAt);
        const updatedAt = items.reduce((max, r) => (r.updatedAt > max ? r.updatedAt : max), items[0].updatedAt);

        groups.push({
            key: featureId ? `ado:${featureId}` : `local:${anchorRun.id}`,
            title: canonicalRun.displayTitle,
            featureId,
            repos: [...repoSet].sort(),
            status,
            latestWorkflow,
            runCount: items.length,
            totalDurationMs,
            totalCredits,
            totalSubagents,
            startedAt,
            updatedAt,
            runIds: items.map((r) => r.id),
            stages,
        });
    }

    return groups.sort((a, b) => b.updatedAt.localeCompare(a.updatedAt));
}

function enrichRunDetailExtras(run: RunRecord, artifacts: Array<{ name: string; size: number; updatedAt: string }>) {
    const extras: Record<string, unknown> = {
        durationMs: computeRunDurationMs(run),
        displayTitle: deriveRunDisplayTitle(run, artifacts),
    };
    const readJson = (name: string): unknown => {
        if (!artifacts.some((a) => a.name === name)) return null;
        const art = readSafeRunArtifact(run.artifactDir, name);
        if (!art) return null;
        try { return JSON.parse(art.content); } catch { return null; }
    };
    const designMeta = readJson("design-meta.json");
    if (designMeta) extras.designMeta = designMeta;
    const planData = readJson("pbis.json");
    if (planData) extras.planData = planData;

    const reviewFiles = artifacts
        .filter((a) => /^(plan-)?review-r\d+\.md$/i.test(a.name))
        .sort((a, b) => a.name.localeCompare(b.name));
    if (reviewFiles.length > 0) {
        extras.reviewRounds = reviewFiles.map((f) => ({
            name: f.name,
            content: readSafeRunArtifact(run.artifactDir, f.name)?.content ?? "",
        }));
    }

    extras.inferredMetrics = inferLightweightMetrics(
        run,
        artifacts,
        extras.reviewRounds as Array<{ name: string; content: string }> | undefined,
        planData ?? null,
    );
    return extras;
}

export function computeWorkspaceAnalytics(runs: readonly RunRecord[], sessionStateRoot?: string) {
    const workflows: WorkflowKind[] = ["sf-design", "sf-plan", "sf-code", "sf-watch", "sf-retire"];
    const usageByRunId = new Map(runs.map((r) => [r.id, readRunUsageSummary(r.id, r.sessionId, sessionStateRoot)]));

    const byStage = workflows.map((wf) => {
        const subset = runs.filter((r) => r.workflow === wf);
        const totalDurationMs = subset.reduce((sum, r) => sum + computeRunDurationMs(r), 0);
        const totalCredits = Math.round(subset.reduce((sum, r) => sum + (usageByRunId.get(r.id)?.totalCredits ?? 0), 0) * 100) / 100;
        const subagentCount = subset.reduce((sum, r) => sum + (usageByRunId.get(r.id)?.subagentCount ?? 0), 0);
        const completed = subset.filter((r) => r.status === "completed").length;
        const failed = subset.filter((r) => r.status === "failed").length;
        const reviewedRuns = subset.filter((r) => typeof r.metrics?.reviewRounds === "number" && r.metrics.reviewRounds > 0);
        const firstPass = reviewedRuns.filter(
            (r) => r.metrics?.reviewRounds === 1 && String(r.metrics?.verdict ?? "").toUpperCase() === "GO",
        ).length;
        return {
            workflow: wf,
            runs: subset.length,
            completed,
            failed,
            totalDurationMs,
            totalCredits,
            subagentCount,
            avgDurationMs: subset.length > 0 ? Math.round(totalDurationMs / subset.length) : 0,
            firstPassRatePct: reviewedRuns.length > 0 ? Math.round((firstPass / reviewedRuns.length) * 100) : null,
        };
    });

    const totalDurationMs = byStage.reduce((s, b) => s + b.totalDurationMs, 0);
    const totalCredits = Math.round(byStage.reduce((s, b) => s + b.totalCredits, 0) * 100) / 100;
    const totalSubagents = byStage.reduce((s, b) => s + b.subagentCount, 0);
    const stages = byStage.map((b) => ({
        ...b,
        timeSharePct: totalDurationMs > 0 ? Math.round((b.totalDurationMs / totalDurationMs) * 100) : 0,
        creditSharePct: totalCredits > 0 ? Math.round((b.totalCredits / totalCredits) * 100) : 0,
    }));

    return {
        totalRuns: runs.length,
        activeRuns: runs.filter((r) => r.status === "running").length,
        pausedRuns: runs.filter((r) => r.status === "paused").length,
        completedRuns: runs.filter((r) => r.status === "completed").length,
        failedRuns: runs.filter((r) => r.status === "failed").length,
        totalDurationMs,
        totalCredits,
        totalSubagents,
        stages,
    };
}

function sendJson(res: http.ServerResponse, status: number, payload: unknown): void {
    const body = JSON.stringify(payload);
    res.writeHead(status, {
        "Content-Type": "application/json; charset=utf-8",
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    });
    res.end(body);
}

function sendText(res: http.ServerResponse, status: number, text: string | Buffer, contentType = "text/plain; charset=utf-8"): void {
    res.writeHead(status, {
        "Content-Type": contentType,
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    });
    res.end(text);
}

export function listRunArtifacts(artifactDir: string | null): Array<{ name: string; size: number; updatedAt: string }> {
    if (!artifactDir || !existsSync(artifactDir)) return [];
    const entries = readdirSync(artifactDir, { withFileTypes: true });
    const files: Array<{ name: string; size: number; updatedAt: string }> = [];
    for (const entry of entries) {
        if (!entry.isFile()) continue;
        const full = path.join(artifactDir, entry.name);
        const st = statSync(full);
        files.push({
            name: entry.name,
            size: st.size,
            updatedAt: st.mtime.toISOString(),
        });
    }
    return files.sort((a, b) => a.name.localeCompare(b.name));
}

export function readSafeRunArtifact(artifactDir: string | null, fileName: string): { content: string; truncated: boolean } | null {
    if (!artifactDir || !fileName || fileName.includes("/") || fileName.includes("\\") || fileName.includes("..")) {
        return null;
    }
    const base = path.resolve(artifactDir);
    const resolved = path.resolve(base, fileName);
    if (!resolved.startsWith(base + path.sep)) {
        return null;
    }
    if (!existsSync(resolved) || !statSync(resolved).isFile()) {
        return null;
    }
    const raw = readFileSync(resolved, "utf8");
    const truncated = raw.length > MAX_ARTIFACT_BYTES;
    return {
        content: truncated ? raw.slice(0, MAX_ARTIFACT_BYTES) + "\n\n... [truncated]" : raw,
        truncated,
    };
}

export async function listManagedWorktrees(
    config: SfConfig,
    runner: ExecRunner = runCommand,
): Promise<ManagedWorktreeSummary[]> {
    if (!existsSync(config.worktreesDir)) return [];
    const repoDirs = readdirSync(config.worktreesDir, { withFileTypes: true }).filter((d) => d.isDirectory());
    const entries: Array<{ repo: string; name: string; path: string }> = [];

    for (const repoDir of repoDirs) {
        const fullRepoDir = path.join(config.worktreesDir, repoDir.name);
        const wtDirs = readdirSync(fullRepoDir, { withFileTypes: true }).filter((d) => d.isDirectory());
        for (const wt of wtDirs) {
            entries.push({ repo: repoDir.name, name: wt.name, path: path.join(fullRepoDir, wt.name) });
        }
    }

    const results = await Promise.all(
        entries.map(async (entry) => {
            const [branchRes, statusRes] = await Promise.all([
                runner("git", ["rev-parse", "--abbrev-ref", "HEAD"], { cwd: entry.path, timeoutMs: 8000 }),
                runner("git", ["status", "--porcelain=v1"], { cwd: entry.path, timeoutMs: 8000 }),
            ]);
            const dirtyCount = statusRes.exitCode === 0
                ? statusRes.stdout.split(/\r?\n/).filter((l) => l.trim().length > 0).length
                : 0;
            return {
                repo: entry.repo,
                name: entry.name,
                path: entry.path,
                branch: branchRes.exitCode === 0 ? branchRes.stdout.trim() : "unknown",
                dirtyCount,
            };
        }),
    );
    return results.sort((a, b) => `${a.repo}/${a.name}`.localeCompare(`${b.repo}/${b.name}`));
}

/**
 * Lightweight, loopback-only Team Software Factory Dashboard server.
 * Zero third-party npm dependencies; reads live ADO/PR state + local SQLite run-index + plain `.md` artifacts.
 */
export async function startDashboardServer(
    options: { port?: number; host?: string } = {},
    deps: DashboardServerDeps = {},
): Promise<DashboardServerHandle> {
    const config = deps.config ?? loadConfig();
    const ownsStore = !deps.store;
    const store = deps.store ?? new RunStore(config.dbPath);
    const runner = deps.runner ?? runCommand;
    const inspectFeatureLiveFn = deps.inspectFeatureLiveFn ?? inspectFeatureLive;
    const listTaggedFeatureIdsFn = deps.listTaggedFeatureIdsFn ?? listTaggedFeatureIdsRest;
    const fetchPrSnapshotFn = deps.fetchPrSnapshotFn ?? fetchPrSnapshot;

    const sseClients = new Set<http.ServerResponse>();
    const pinnedFeatureIds = new Set<number>(store.listPinnedFeatureIds());

    // Resolve signed-in user identity (Entra JWT when warm, plus fast zero-spawn ~/.gitconfig fallback)
    const fallbackGitUser: AdoUserIdentity = (() => {
        try {
            const gitconfigPath = path.join(os.homedir(), ".gitconfig");
            if (!existsSync(gitconfigPath)) return { name: null, email: null };
            const raw = readFileSync(gitconfigPath, "utf8");
            const userSec = raw.match(/\[user\]([\s\S]*?)(?:\r?\n\[|$)/i)?.[1] ?? "";
            const name = userSec.match(/^\s*name\s*=\s*(.+?)\s*$/im)?.[1]?.replace(/^["']|["']$/g, "").trim() || null;
            const email = userSec.match(/^\s*email\s*=\s*(.+?)\s*$/im)?.[1]?.replace(/^["']|["']$/g, "").trim() || null;
            return { name, email };
        } catch {
            return { name: null, email: null };
        }
    })();

    const resolveCurrentUser = (): AdoUserIdentity => {
        const adoUser = getCachedAdoUser();
        return {
            name: adoUser.name || fallbackGitUser.name,
            email: adoUser.email || fallbackGitUser.email,
        };
    };

    const broadcastSse = (event: string, data: Record<string, unknown>) => {
        const payload = `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
        for (const client of sseClients) {
            try {
                client.write(payload);
            } catch {
                sseClients.delete(client);
            }
        }
    };

    const qaService = new DashboardQaService({
        config,
        store,
        runner: deps.qaRunner ?? runner,
        onChanged: (scopeKey) => broadcastSse("qa", { scopeKey, ts: new Date().toISOString() }),
    });

    // Hydrate persisted feature cache from sf.sqlite so dashboard restarts paint in <50ms!
    const persistedCache = store.listCachedFeatures<FeatureLiveState>(30);
    let featureCache: { fetchedAt: number; features: FeatureLiveState[]; error: string | null } | null =
        persistedCache.features.length > 0
            ? { fetchedAt: 0, features: persistedCache.features, error: null }
            : null;
    let inFlightFeaturesRefresh: Promise<{ features: FeatureLiveState[]; error: string | null; cached: boolean }> | null = null;

    async function loadTeamFeatures(
        forceRefresh: boolean,
        extraIds: number[] = [],
        fastMode = false,
    ): Promise<{ features: FeatureLiveState[]; error: string | null; cached: boolean; refreshing?: boolean }> {
        for (const id of extraIds) {
            if (Number.isSafeInteger(id) && id > 0) pinnedFeatureIds.add(id);
        }
        const now = Date.now();
        const cacheFresh = Boolean(featureCache && featureCache.fetchedAt > 0 && now - featureCache.fetchedAt < FEATURE_CACHE_TTL_MS);

        if (!forceRefresh && cacheFresh && extraIds.length === 0) {
            return { ...featureCache!, cached: true, refreshing: false };
        }

        // Fast stale-while-revalidate path for initial UI paint: return cached (or empty) in <10ms
        // and stream fresh ADO data via SSE `features` event as soon as the 2-call batch finishes.
        if (fastMode && !forceRefresh && extraIds.length === 0) {
            if (!inFlightFeaturesRefresh) {
                const bgRefresh = fetchAndPersistFeatures()
                    .then((res) => {
                        if (!closed) {
                            broadcastSse("features", {
                                count: res.features.length,
                                error: res.error,
                                ts: new Date().toISOString(),
                            });
                        }
                        return res;
                    })
                    .catch((err) => {
                        const errMsg = err instanceof Error ? err.message : String(err);
                        console.error("[sf-dashboard] Background feature refresh failed:", errMsg);
                        const stale = {
                            features: featureCache?.features ?? [],
                            error: errMsg,
                            cached: Boolean(featureCache && featureCache.features.length > 0),
                            refreshing: false,
                        };
                        if (featureCache) {
                            featureCache = { ...featureCache, error: errMsg };
                        }
                        if (!closed) {
                            broadcastSse("features", {
                                count: stale.features.length,
                                error: errMsg,
                                ts: new Date().toISOString(),
                            });
                        }
                        return stale;
                    })
                    .finally(() => {
                        if (inFlightFeaturesRefresh === bgRefresh) {
                            inFlightFeaturesRefresh = null;
                        }
                    });
                inFlightFeaturesRefresh = bgRefresh;
            }
            return {
                features: featureCache?.features ?? [],
                error: featureCache?.error ?? null,
                cached: Boolean(featureCache && featureCache.features.length > 0),
                refreshing: true,
            };
        }

        if (inFlightFeaturesRefresh && !forceRefresh && extraIds.length === 0) {
            return inFlightFeaturesRefresh;
        }

        const pending = fetchAndPersistFeatures();
        inFlightFeaturesRefresh = pending;
        try {
            return await pending;
        } finally {
            if (inFlightFeaturesRefresh === pending) inFlightFeaturesRefresh = null;
        }
    }

    async function fetchAndPersistFeatures(): Promise<{ features: FeatureLiveState[]; error: string | null; cached: boolean; refreshing: boolean }> {
        const now = Date.now();
        const ids = new Set<number>(pinnedFeatureIds);
        for (const r of store.listRuns({ limit: 100 })) {
            const parsed = r.featureId ? Number(r.featureId) : NaN;
            if (Number.isSafeInteger(parsed) && parsed > 0) ids.add(parsed);
        }

        let discoverError: string | null = null;
        try {
            const tagged = await listTaggedFeatureIdsFn(config, { limit: 20, runner, fetchFn: deps.fetchFn });
            for (const id of tagged) ids.add(id);
        } catch (err) {
            console.error("[sf-dashboard] ADO feature discovery error:", err instanceof Error ? err.message : "unknown");
            discoverError = "Unable to refresh Azure DevOps features. Check 'az login' and network access.";
        }

        const targetIds = [...ids].slice(0, 25);
        let features: FeatureLiveState[];

        if (deps.inspectFeatureLiveFn) {
            const settled = await Promise.allSettled(
                targetIds.map((id) => inspectFeatureLiveFn(config, id, { runner, fetchFn: deps.fetchFn })),
            );
            features = settled
                .filter((item): item is PromiseFulfilledResult<FeatureLiveState> => item.status === "fulfilled")
                .map((item) => item.value)
                .sort((a, b) => b.featureId - a.featureId);
        } else {
            features = await inspectFeaturesBatchLive(config, targetIds, { runner, fetchFn: deps.fetchFn });
        }

        featureCache = { fetchedAt: now, features, error: discoverError };
        if (features.length > 0) {
            try { store.saveCachedFeatures(features, pinnedFeatureIds); } catch { /* ignore */ }
        }
        return { features, error: discoverError, cached: false, refreshing: false };
    }

    // Lazily backfill missing sessionId for older pre-v2.1 runs in the background (persisted once to sf.sqlite)
    // so GET /api/runs never stalls scanning ~/.copilot/session-state/.
    let sessionBackfillStarted = false;
    let sessionBackfillTimer: ReturnType<typeof setTimeout> | null = null;
    let closed = false;
    function triggerSessionBackfillIfNeeded(runs: readonly RunRecord[]): void {
        if (sessionBackfillStarted || closed) return;
        const missing = runs.filter((r) => !r.sessionId).slice(0, 10);
        if (missing.length === 0) return;
        sessionBackfillStarted = true;
        let idx = 0;
        let updated = false;
        const step = () => {
            sessionBackfillTimer = null;
            if (closed || idx >= missing.length) {
                if (updated && !closed) broadcastSse("runs", { ts: new Date().toISOString() });
                return;
            }
            const r = missing[idx++];
            try {
                const startedMs = Date.parse(r.startedAt);
                const minMtimeMs = Number.isFinite(startedMs) ? Math.max(0, startedMs - 60_000) : 0;
                const found = resolveSessionIdForRun(r.id, null, deps.sessionStateRoot, { minMtimeMs });
                if (found && !closed) {
                    store.upsertRun({ id: r.id, workflow: r.workflow, sessionId: found });
                    updated = true;
                }
            } catch {
                // ignore if store closed
            }
            if (!closed) {
                sessionBackfillTimer = setTimeout(step, 10);
                sessionBackfillTimer.unref();
            }
        };
        sessionBackfillTimer = setTimeout(step, 500);
        sessionBackfillTimer.unref();
    }
    let lastRunsFingerprint = "";
    const computeFingerprint = () => {
        try {
            const latest = store.listRuns({ limit: 50 });
            return latest.map((r) => `${r.id}:${r.status}:${r.phase}:${r.updatedAt}`).join("|");
        } catch {
            return "";
        }
    };
    lastRunsFingerprint = computeFingerprint();

    const pollTimer = setInterval(() => {
        if (sseClients.size === 0) return;
        const next = computeFingerprint();
        if (next !== lastRunsFingerprint) {
            lastRunsFingerprint = next;
            const payload = `event: runs\ndata: ${JSON.stringify({ ts: new Date().toISOString() })}\n\n`;
            for (const client of sseClients) {
                try {
                    client.write(payload);
                } catch {
                    sseClients.delete(client);
                }
            }
        }
    }, 2000);
    pollTimer.unref();

    const heartbeatTimer = setInterval(() => {
        for (const client of sseClients) {
            try {
                client.write(": ping\n\n");
            } catch {
                sseClients.delete(client);
            }
        }
    }, 25_000);
    heartbeatTimer.unref();

    // Zero-credit background PR lifecycle poller: detects new human comments, CI failures,
    // reviewer approvals ready for merge, and merged PRs without spending any AI credits.
    const NOTIFY_PHASES = new Set([
        "human-comments",
        "ci-failed",
        "merge-conflict",
        "approved-ready-to-merge",
        "merged",
    ]);
    let inFlightPrPoll: Promise<Array<{ prUrl: string; featureId: string | null; phase: string; previousPhase: string | null; summary: string }>> | null = null;

    async function pollPrLifecyclesNow(
        filterFeatureId?: string,
    ): Promise<Array<{ prUrl: string; featureId: string | null; phase: string; previousPhase: string | null; summary: string }>> {
        if (closed) return [];
        if (inFlightPrPoll && !filterFeatureId) return inFlightPrPoll;

        const runPoll = async () => {
            const targets = new Map<string, { featureId: string | null; pbiId: string | null; repo: string | null }>();
            const cachedFeatures = featureCache?.features ?? [];
            for (const f of cachedFeatures) {
                const fid = String(f.featureId);
                if (filterFeatureId && fid !== filterFeatureId) continue;
                for (const child of f.children) {
                    for (const pr of child.linkedPrs) {
                        const st = (pr.state || "").toLowerCase();
                        if (st === "open" || st === "active") {
                            targets.set(pr.url, { featureId: fid, pbiId: String(child.id), repo: child.repository });
                        }
                    }
                }
            }
            for (const row of store.listPrLifecycles(filterFeatureId, 50)) {
                if (row.phase !== "merged" && row.phase !== "closed" && !targets.has(row.prUrl)) {
                    targets.set(row.prUrl, { featureId: row.featureId, pbiId: row.pbiId, repo: row.repo });
                }
            }

            const entries = [...targets.entries()].slice(0, 15);
            const transitions: Array<{ prUrl: string; featureId: string | null; phase: string; previousPhase: string | null; summary: string }> = [];

            await Promise.all(
                entries.map(async ([prUrl, meta]) => {
                    if (closed) return;
                    try {
                        const prev = store.getPrLifecycle(prUrl);
                        const snap = await fetchPrSnapshotFn(config, prUrl, runner);
                        if (closed) return;
                        const lc = derivePrLifecycle(snap);
                        store.upsertPrLifecycle({
                            prUrl,
                            featureId: meta.featureId,
                            pbiId: meta.pbiId,
                            repo: meta.repo,
                            phase: lc.phase,
                            fingerprint: lc.fingerprint,
                            headSha: lc.headSha,
                            summary: lc.summary,
                            payload: lc as unknown as Record<string, unknown>,
                        });
                        const changed = !prev || prev.fingerprint !== lc.fingerprint;
                        if (changed && NOTIFY_PHASES.has(lc.phase)) {
                            const transition = {
                                prUrl,
                                featureId: meta.featureId,
                                pbiId: meta.pbiId,
                                repo: meta.repo,
                                phase: lc.phase,
                                previousPhase: prev?.phase ?? null,
                                summary: lc.summary,
                                prNumber: lc.prNumber,
                                title: lc.title,
                                approvedBy: lc.approvedBy,
                                humanAuthors: lc.humanAuthors,
                            };
                            transitions.push(transition);
                            broadcastSse("pr-lifecycle", transition);
                        }
                    } catch {
                        // Best-effort per PR; keep polling other PRs.
                    }
                }),
            );
            return transitions;
        };

        const p = runPoll();
        if (!filterFeatureId) {
            inFlightPrPoll = p;
            p.finally(() => {
                if (inFlightPrPoll === p) inFlightPrPoll = null;
            });
        }
        return p;
    }

    const envPollMs = Number(process.env.SF_PR_POLL_INTERVAL_MS);
    const prPollIntervalMs = deps.prPollIntervalMs !== undefined
        ? deps.prPollIntervalMs
        : ownsStore
            ? (Number.isFinite(envPollMs) && envPollMs >= 0 ? envPollMs : 5 * 60_000)
            : 0;
    let prLifecycleTimer: ReturnType<typeof setInterval> | null = null;
    if (prPollIntervalMs > 0) {
        prLifecycleTimer = setInterval(() => {
            if (!closed) void pollPrLifecyclesNow();
        }, Math.max(5_000, prPollIntervalMs));
        prLifecycleTimer.unref();
    }

    const server = http.createServer(async (req, res) => {
        try {
            if (!isAllowedLoopbackHost(req) || !isAllowedLoopbackOrigin(req)) {
                sendJson(res, 403, { error: "Forbidden host or cross-origin request." });
                return;
            }
            const method = req.method ?? "GET";
            const parsedUrl = new URL(req.url ?? "/", "http://127.0.0.1");
            const pathname = parsedUrl.pathname;

            // Read-only Ask Copilot QA POST endpoints (loopback origin-checked; never mutates repo/ADO/GitHub).
            if (method === "POST" && (pathname === "/api/qa/ask" || pathname === "/api/qa/reset")) {
                if (!isAllowedLoopbackOrigin(req)) {
                    sendJson(res, 403, { error: "Forbidden cross-origin request." });
                    return;
                }
                const body = await readJsonBody(req);
                if (pathname === "/api/qa/reset") {
                    const scopeKey = String(body.scopeKey ?? "").trim();
                    if (!scopeKey) {
                        sendJson(res, 400, { error: "scopeKey is required." });
                        return;
                    }
                    qaService.reset(scopeKey);
                    sendJson(res, 200, { ok: true, scopeKey, entries: [] });
                    return;
                }
                const scopeKey = String(body.scopeKey ?? "").trim();
                const question = String(body.question ?? "").trim();
                if (!scopeKey || !question) {
                    sendJson(res, 400, { error: "scopeKey and question are required." });
                    return;
                }
                const runId = typeof body.runId === "string" && body.runId.trim() ? body.runId.trim() : undefined;
                const featureId = typeof body.featureId === "number" && Number.isSafeInteger(body.featureId)
                    ? body.featureId
                    : undefined;
                const pinnedContext = body.pinnedContext && typeof body.pinnedContext === "object"
                    ? (body.pinnedContext as QaPinnedContext)
                    : null;
                try {
                    const entry = qaService.ask({ scopeKey, question, runId, featureId, pinnedContext });
                    sendJson(res, 202, { entry, entries: qaService.list(scopeKey) });
                } catch (err) {
                    console.error("[sf-dashboard] Q&A request rejected:", err instanceof Error ? err.message : "unknown");
                    sendJson(res, 409, { error: "A Q&A request is already running for this scope." });
                }
                return;
            }

            if (method !== "GET") {
                sendJson(res, 405, { error: "Method not allowed. Dashboard is read-only; launch workflows from Copilot Chat." });
                return;
            }

            if (pathname === "/" || pathname === "/index.html") {
                const asset = readUiAsset("index.html");
                if (!asset) { sendJson(res, 500, { error: "Dashboard UI missing" }); return; }
                sendText(res, 200, asset.content, asset.contentType);
                return;
            }

            if (pathname === "/icon.svg" || pathname === "/favicon.ico") {
                const asset = readUiAsset(pathname.slice(1));
                if (!asset) { sendJson(res, 404, { error: "Asset not found" }); return; }
                sendText(res, 200, asset.content, asset.contentType);
                return;
            }

            if (pathname.startsWith("/assets/")) {
                const asset = readPublicAsset(pathname.slice("/assets/".length));
                if (!asset) { sendJson(res, 404, { error: "Asset not found" }); return; }
                sendText(res, 200, asset.content, asset.contentType);
                return;
            }

            if (pathname === "/api/health") {
                sendJson(res, 200, {
                    ok: true,
                    version: "2.2.0",
                    uiMode: hasReactDist() ? "react-dist" : "vanilla-fallback",
                    workspaceRoot: config.workspaceRoot,
                    dbPath: config.dbPath,
                    adoOrgUrl: config.adoOrgUrl,
                    adoProject: config.adoProject,
                    adoAreaPath: config.adoAreaPath,
                    currentUser: resolveCurrentUser(),
                    workflows: ["sf-design", "sf-plan", "sf-code", "sf-watch", "sf-retire"],
                    qaEnabled: true,
                });
                return;
            }

            const reconcileStaleRunningRuns = (runs: RunRecord[]): RunRecord[] => {
                return runs.map((r) => {
                    if (r.status !== "running") return r;
                    const terminal = readWorkflowRunTerminalState(r.id, r.sessionId, deps.sessionStateRoot);
                    if (!terminal) return r;
                    try {
                        return store.upsertRun({
                            id: r.id,
                            workflow: r.workflow,
                            status: terminal.status,
                            ...(terminal.error ? { error: terminal.error } : {}),
                        });
                    } catch {
                        return {
                            ...r,
                            status: terminal.status,
                            error: terminal.error ?? r.error,
                            finishedAt: terminal.completedAtIso ?? r.finishedAt,
                        };
                    }
                });
            };

            if (pathname === "/api/analytics") {
                const runs = reconcileStaleRunningRuns(store.listRuns({ limit: 500 }));
                sendJson(res, 200, computeWorkspaceAnalytics(runs, deps.sessionStateRoot));
                return;
            }

            if (pathname === "/api/qa") {
                const scopeKey = (parsedUrl.searchParams.get("scope") || "").trim();
                if (!scopeKey) {
                    sendJson(res, 400, { error: "Missing scope query parameter." });
                    return;
                }
                sendJson(res, 200, { scopeKey, entries: qaService.list(scopeKey) });
                return;
            }

            if (pathname === "/api/snapshot") {
                sendJson(res, 200, {
                    schemaVersion: 1,
                    generatedAt: new Date().toISOString(),
                    runs: reconcileStaleRunningRuns(store.listRuns({ limit: 100 })),
                });
                return;
            }

            const enrichRunSummary = (r: RunRecord): EnrichedRunSummary => {
                const artifacts = listRunArtifacts(r.artifactDir);
                return {
                    ...r,
                    durationMs: computeRunDurationMs(r),
                    displayTitle: deriveRunDisplayTitle(r, artifacts),
                    usage: readRunUsageSummary(r.id, r.sessionId, deps.sessionStateRoot),
                    inferredMetrics: inferLightweightMetrics(r, artifacts),
                    lineageRunIds: extractArtifactLineageIds(r, artifacts),
                };
            };

            if (pathname === "/api/local-features") {
                const limit = Number(parsedUrl.searchParams.get("limit") || "200") || 200;
                const runs = reconcileStaleRunningRuns(store.listRuns({ limit })).map(enrichRunSummary);
                sendJson(res, 200, { featureGroups: groupRunsIntoFeatures(runs) });
                return;
            }

            if (pathname === "/api/runs") {
                const workflow = (parsedUrl.searchParams.get("workflow") || undefined) as WorkflowKind | undefined;
                const status = (parsedUrl.searchParams.get("status") || undefined) as RunStatus | undefined;
                const featureId = parsedUrl.searchParams.get("featureId") || undefined;
                const limit = Number(parsedUrl.searchParams.get("limit") || "50") || 50;
                const rawRuns = reconcileStaleRunningRuns(store.listRuns({ workflow, status, featureId, limit }));
                triggerSessionBackfillIfNeeded(rawRuns);
                const runs = rawRuns.map(enrichRunSummary);
                const featureGroups = groupRunsIntoFeatures(runs);
                sendJson(res, 200, { runs, featureGroups });
                return;
            }

            const runTranscriptMatch = pathname.match(/^\/api\/runs\/([^/]+)\/transcript$/);
            if (runTranscriptMatch) {
                const runId = decodeURIComponent(runTranscriptMatch[1]);
                const run = store.getRun(runId);
                if (!run) {
                    sendJson(res, 404, { error: "Run not found" });
                    return;
                }
                const agentId = parsedUrl.searchParams.get("agentId") || undefined;
                const transcript = readRunTranscript(run.id, {
                    sessionId: run.sessionId,
                    agentId,
                    sessionStateRoot: deps.sessionStateRoot,
                });
                if (!run.sessionId && transcript.sessionId) {
                    try { store.upsertRun({ id: run.id, workflow: run.workflow, sessionId: transcript.sessionId }); } catch { /* ignore */ }
                }
                sendJson(res, 200, transcript);
                return;
            }

            const runArtifactMatch = pathname.match(/^\/api\/runs\/([^/]+)\/artifacts\/([^/]+)$/);
            if (runArtifactMatch) {
                const runId = decodeURIComponent(runArtifactMatch[1]);
                const fileName = decodeURIComponent(runArtifactMatch[2]);
                const run = store.getRun(runId);
                if (!run) {
                    sendJson(res, 404, { error: "Run not found" });
                    return;
                }
                const art = readSafeRunArtifact(run.artifactDir, fileName);
                if (!art) {
                    sendJson(res, 404, { error: "Artifact not found or invalid path" });
                    return;
                }
                sendJson(res, 200, { name: fileName, ...art });
                return;
            }

            const runMatch = pathname.match(/^\/api\/runs\/([^/]+)$/);
            if (runMatch) {
                const runId = decodeURIComponent(runMatch[1]);
                const run = store.getRun(runId);
                if (!run) {
                    sendJson(res, 404, { error: "Run not found" });
                    return;
                }
                const events = store.listEvents(run.id, 200);
                const artifacts = listRunArtifacts(run.artifactDir);
                const extras = enrichRunDetailExtras(run, artifacts);
                const usage = readRunUsageSummary(run.id, run.sessionId, deps.sessionStateRoot);
                sendJson(res, 200, { run, events, artifacts, usage, ...extras });
                return;
            }

            if (pathname === "/api/features") {
                const refresh = parsedUrl.searchParams.get("refresh") === "1";
                const fastMode = parsedUrl.searchParams.get("fast") === "1";
                const rawIds = parsedUrl.searchParams.get("ids") || "";
                const extraIds = rawIds
                    .split(",")
                    .map((s) => Number(s.trim()))
                    .filter((n) => Number.isSafeInteger(n) && n > 0);
                const result = await loadTeamFeatures(refresh, extraIds, fastMode);
                sendJson(res, 200, {
                    ...result,
                    currentUser: resolveCurrentUser(),
                    pinnedIds: [...pinnedFeatureIds],
                });
                return;
            }

            const featureMatch = pathname.match(/^\/api\/features\/(\d+)$/);
            if (featureMatch) {
                const featureId = Number(featureMatch[1]);
                pinnedFeatureIds.add(featureId);
                const state = await inspectFeatureLiveFn(config, featureId, { runner, fetchFn: deps.fetchFn });
                try { store.saveCachedFeature(state, true); } catch { /* ignore */ }
                // Refresh cache entry cleanly
                if (featureCache) {
                    featureCache.features = [
                        state,
                        ...featureCache.features.filter((f) => f.featureId !== featureId),
                    ].sort((a, b) => b.featureId - a.featureId);
                } else {
                    featureCache = { fetchedAt: Date.now(), features: [state], error: null };
                }
                sendJson(res, 200, { feature: state });
                return;
            }

            if (pathname === "/api/lifecycle") {
                const featureId = parsedUrl.searchParams.get("featureId") || undefined;
                const refresh = parsedUrl.searchParams.get("refresh") === "1";
                const transitions = refresh ? await pollPrLifecyclesNow(featureId) : [];
                const lifecycles: PrLifecycleRecord[] = store.listPrLifecycles(featureId, 100);
                sendJson(res, 200, { lifecycles, transitions });
                return;
            }

            if (pathname === "/api/worktrees") {
                const worktrees = await listManagedWorktrees(config, runner);
                sendJson(res, 200, { worktreesDir: config.worktreesDir, worktrees });
                return;
            }

            if (pathname === "/api/events") {
                res.writeHead(200, {
                    "Content-Type": "text/event-stream; charset=utf-8",
                    "Cache-Control": "no-cache",
                    Connection: "keep-alive",
                });
                res.write(`event: connected\ndata: ${JSON.stringify({ ok: true })}\n\n`);
                sseClients.add(res);
                req.on("close", () => {
                    sseClients.delete(res);
                });
                return;
            }

            sendJson(res, 404, { error: "Not found" });
        } catch (error) {
            console.error("[sf-dashboard] Unhandled request error:", error);
            if (!res.headersSent) {
                sendJson(res, 500, { error: "Internal server error." });
            }
        }
    });

    const host = options.host ?? "127.0.0.1";
    const port = options.port ?? 4318;

    await new Promise<void>((resolve, reject) => {
        server.once("error", reject);
        server.listen(port, host, () => {
            server.off("error", reject);
            resolve();
        });
    });

    const addr = server.address();
    const actualPort = typeof addr === "object" && addr ? addr.port : port;
    const url = `http://${host}:${actualPort}`;

    return {
        server,
        port: actualPort,
        url,
        close: async () => {
            closed = true;
            if (sessionBackfillTimer) {
                clearTimeout(sessionBackfillTimer);
                sessionBackfillTimer = null;
            }
            clearInterval(pollTimer);
            clearInterval(heartbeatTimer);
            if (prLifecycleTimer) {
                clearInterval(prLifecycleTimer);
                prLifecycleTimer = null;
            }
            for (const client of sseClients) {
                try {
                    client.end();
                } catch {
                    // ignore
                }
            }
            sseClients.clear();
            await new Promise<void>((resolve) => server.close(() => resolve()));
            if (ownsStore) store.close();
        },
    };
}
