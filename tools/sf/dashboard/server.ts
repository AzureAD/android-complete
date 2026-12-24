// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { existsSync, readdirSync, readFileSync, statSync } from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { listTaggedFeatureIdsRest, type FetchLike } from "../core/ado-rest.ts";
import { loadConfig, type SfConfig } from "../core/config.ts";
import { runCommand, type ExecRunner } from "../core/exec.ts";
import { inspectFeatureLive, type FeatureLiveState } from "../core/feature-state.ts";
import { RunStore, type RunStatus, type WorkflowKind } from "../core/store.ts";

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
    fetchFn?: FetchLike;
    inspectFeatureLiveFn?: typeof inspectFeatureLive;
    listTaggedFeatureIdsFn?: typeof listTaggedFeatureIdsRest;
}

export interface DashboardServerHandle {
    server: http.Server;
    port: number;
    url: string;
    close: () => Promise<void>;
}

const MAX_ARTIFACT_BYTES = 512 * 1024;
const FEATURE_CACHE_TTL_MS = 60_000;

function readUiHtml(): string {
    const dir = path.dirname(fileURLToPath(import.meta.url));
    return readFileSync(path.join(dir, "ui.html"), "utf8");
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

function sendText(res: http.ServerResponse, status: number, text: string, contentType = "text/plain; charset=utf-8"): void {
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
    const results: ManagedWorktreeSummary[] = [];
    const repoDirs = readdirSync(config.worktreesDir, { withFileTypes: true }).filter((d) => d.isDirectory());

    for (const repoDir of repoDirs) {
        const fullRepoDir = path.join(config.worktreesDir, repoDir.name);
        const wtDirs = readdirSync(fullRepoDir, { withFileTypes: true }).filter((d) => d.isDirectory());
        for (const wt of wtDirs) {
            const wtPath = path.join(fullRepoDir, wt.name);
            const [branchRes, statusRes] = await Promise.all([
                runner("git", ["rev-parse", "--abbrev-ref", "HEAD"], { cwd: wtPath, timeoutMs: 8000 }),
                runner("git", ["status", "--porcelain=v1"], { cwd: wtPath, timeoutMs: 8000 }),
            ]);
            const dirtyCount = statusRes.exitCode === 0
                ? statusRes.stdout.split(/\r?\n/).filter((l) => l.trim().length > 0).length
                : 0;
            results.push({
                repo: repoDir.name,
                name: wt.name,
                path: wtPath,
                branch: branchRes.exitCode === 0 ? branchRes.stdout.trim() : "unknown",
                dirtyCount,
            });
        }
    }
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

    const uiHtml = readUiHtml();
    const sseClients = new Set<http.ServerResponse>();
    const pinnedFeatureIds = new Set<number>();

    let featureCache: { fetchedAt: number; features: FeatureLiveState[]; error: string | null } | null = null;

    async function loadTeamFeatures(forceRefresh: boolean, extraIds: number[] = []): Promise<{ features: FeatureLiveState[]; error: string | null; cached: boolean }> {
        for (const id of extraIds) {
            if (Number.isSafeInteger(id) && id > 0) pinnedFeatureIds.add(id);
        }
        const now = Date.now();
        if (!forceRefresh && featureCache && now - featureCache.fetchedAt < FEATURE_CACHE_TTL_MS && extraIds.length === 0) {
            return { ...featureCache, cached: true };
        }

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
            discoverError = err instanceof Error ? err.message : String(err);
        }

        const settled = await Promise.allSettled(
            [...ids].slice(0, 25).map((id) =>
                inspectFeatureLiveFn(config, id, { runner, fetchFn: deps.fetchFn }),
            ),
        );

        const features: FeatureLiveState[] = [];
        for (const item of settled) {
            if (item.status === "fulfilled") features.push(item.value);
        }
        features.sort((a, b) => b.featureId - a.featureId);

        featureCache = { fetchedAt: now, features, error: discoverError };
        return { features, error: discoverError, cached: false };
    }

    // SSE change detector: watches SQLite run-index every 2 seconds and broadcasts diffs.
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

    const server = http.createServer(async (req, res) => {
        try {
            const method = req.method ?? "GET";
            const parsedUrl = new URL(req.url ?? "/", "http://127.0.0.1");
            const pathname = parsedUrl.pathname;

            if (method !== "GET") {
                sendJson(res, 405, { error: "Method not allowed. Dashboard is read-only; launch workflows from Copilot Chat." });
                return;
            }

            if (pathname === "/" || pathname === "/index.html") {
                sendText(res, 200, uiHtml, "text/html; charset=utf-8");
                return;
            }

            if (pathname === "/api/health") {
                sendJson(res, 200, {
                    ok: true,
                    version: "2.0.0",
                    workspaceRoot: config.workspaceRoot,
                    dbPath: config.dbPath,
                    adoOrgUrl: config.adoOrgUrl,
                    adoProject: config.adoProject,
                    workflows: ["sf-design", "sf-plan", "sf-code", "sf-watch"],
                });
                return;
            }

            if (pathname === "/api/snapshot") {
                sendJson(res, 200, {
                    schemaVersion: 1,
                    generatedAt: new Date().toISOString(),
                    runs: store.listRuns({ limit: 100 }),
                });
                return;
            }

            if (pathname === "/api/runs") {
                const workflow = (parsedUrl.searchParams.get("workflow") || undefined) as WorkflowKind | undefined;
                const status = (parsedUrl.searchParams.get("status") || undefined) as RunStatus | undefined;
                const featureId = parsedUrl.searchParams.get("featureId") || undefined;
                const limit = Number(parsedUrl.searchParams.get("limit") || "50") || 50;
                const runs = store.listRuns({ workflow, status, featureId, limit });
                sendJson(res, 200, { runs });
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
                sendJson(res, 200, { run, events, artifacts });
                return;
            }

            if (pathname === "/api/features") {
                const refresh = parsedUrl.searchParams.get("refresh") === "1";
                const rawIds = parsedUrl.searchParams.get("ids") || "";
                const extraIds = rawIds
                    .split(",")
                    .map((s) => Number(s.trim()))
                    .filter((n) => Number.isSafeInteger(n) && n > 0);
                const result = await loadTeamFeatures(refresh, extraIds);
                sendJson(res, 200, result);
                return;
            }

            const featureMatch = pathname.match(/^\/api\/features\/(\d+)$/);
            if (featureMatch) {
                const featureId = Number(featureMatch[1]);
                pinnedFeatureIds.add(featureId);
                const state = await inspectFeatureLiveFn(config, featureId, { runner, fetchFn: deps.fetchFn });
                // Refresh cache entry cleanly
                if (featureCache) {
                    featureCache.features = [
                        state,
                        ...featureCache.features.filter((f) => f.featureId !== featureId),
                    ].sort((a, b) => b.featureId - a.featureId);
                }
                sendJson(res, 200, { feature: state });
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
            const message = error instanceof Error ? error.message : String(error);
            if (!res.headersSent) {
                sendJson(res, 500, { error: message });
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
            clearInterval(pollTimer);
            clearInterval(heartbeatTimer);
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
