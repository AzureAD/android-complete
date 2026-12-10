// Copyright (c) Microsoft Corporation. All rights reserved.

import { execFileSync } from "node:child_process";
import { createHash, randomBytes, randomUUID, timingSafeEqual } from "node:crypto";
import { existsSync, mkdirSync, readdirSync, readFileSync, realpathSync, renameSync, statSync, unlinkSync, writeFileSync } from "node:fs";
import http from "node:http";
import type { IncomingMessage, ServerResponse } from "node:http";
import os from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import { fileURLToPath } from "node:url";
import { computeWorkspaceAnalytics } from "../core/analytics.ts";
import { Application } from "../core/application.ts";
import { FactoryError, MAX_COMMAND_BYTES, type Actor } from "../core/contracts.ts";
import { runtimeReport } from "../core/doctor.ts";
import type { ExecutionTraceEntry, FactoryFeature, Json } from "../core/lifecycle-contracts.ts";
import { StudioQaService, type QaResponder } from "./qa.ts";
import { readExecutionTranscript } from "./transcripts.ts";

export const DEFAULT_STUDIO_PORT = 49629;

export interface StudioInstanceIdentity {
    databasePath: string;
    projectId: string;
    workspace: string;
}

export interface StudioInstanceRecord {
    pid: number;
    port: number;
    url: string;
    projectId: string;
    workspace: string;
    workspaceHash: string;
    databasePath: string;
    databaseHash: string;
    startedAt: string;
}

interface StudioStartupClaimFile {
    pid: number;
    token: string;
    createdAt: string;
}

interface StudioStartupClaim {
    claimPath: string;
    token: string;
    release: () => void;
}

function normalizedPathHash(targetPath: string): string {
    const resolved = existsSync(targetPath) ? realpathSync(targetPath) : path.resolve(targetPath);
    const normalized = process.platform === "win32" ? resolved.toLowerCase() : resolved;
    return createHash("sha256").update(normalized).digest("hex");
}

export function databasePathHash(databasePath: string): string {
    return normalizedPathHash(databasePath);
}

export function workspacePathHash(workspace: string): string {
    return normalizedPathHash(workspace);
}

export function studioInstanceScopeHash(identity: StudioInstanceIdentity): string {
    const dbHash = databasePathHash(identity.databasePath);
    const wsHash = workspacePathHash(identity.workspace);
    return createHash("sha256").update(`${dbHash}\0${identity.projectId}\0${wsHash}`).digest("hex").slice(0, 16);
}

export function studioInstanceLockPath(identity: StudioInstanceIdentity): string {
    return path.join(path.dirname(identity.databasePath), `studio-instance-${studioInstanceScopeHash(identity)}.json`);
}

export function studioStartupClaimPath(identity: StudioInstanceIdentity): string {
    return `${studioInstanceLockPath(identity)}.lock`;
}

function isProcessAlive(pid: number): boolean {
    if (!Number.isInteger(pid) || pid <= 0) return false;
    if (pid === process.pid) return true;
    try {
        process.kill(pid, 0);
        return true;
    } catch (error: unknown) {
        return (error as NodeJS.ErrnoException)?.code === "EPERM";
    }
}

function readStudioStartupClaim(claimPath: string): StudioStartupClaimFile | null {
    if (!existsSync(claimPath)) return null;
    try {
        const parsed = JSON.parse(readFileSync(claimPath, "utf8")) as Record<string, unknown>;
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
        if (typeof parsed.pid !== "number" || !Number.isInteger(parsed.pid) || parsed.pid <= 0) return null;
        if (typeof parsed.token !== "string" || !parsed.token) return null;
        if (typeof parsed.createdAt !== "string" || !parsed.createdAt) return null;
        return { pid: parsed.pid, token: parsed.token, createdAt: parsed.createdAt };
    } catch {
        return null;
    }
}

function releaseStudioStartupClaim(claimPath: string, token: string): void {
    const current = readStudioStartupClaim(claimPath);
    if (!current || current.token !== token) return;
    try { unlinkSync(claimPath); } catch { /* ignore already removed */ }
}

function readStudioInstanceLock(lockPath: string): StudioInstanceRecord | null {
    if (!existsSync(lockPath)) return null;
    try {
        const parsed = JSON.parse(readFileSync(lockPath, "utf8")) as Record<string, unknown>;
        if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
        const pid = parsed.pid;
        const port = parsed.port;
        const url = parsed.url;
        const projectId = parsed.projectId;
        const workspace = parsed.workspace;
        const databasePath = parsed.databasePath;
        const startedAt = parsed.startedAt;
        if (typeof pid !== "number" || !Number.isInteger(pid) || pid <= 0) return null;
        if (typeof port !== "number" || !Number.isInteger(port) || port < 1 || port > 65535) return null;
        if (typeof url !== "string" || url !== `http://127.0.0.1:${port}`) return null;
        if (typeof projectId !== "string" || !projectId) return null;
        if (typeof workspace !== "string" || typeof databasePath !== "string" || typeof startedAt !== "string") return null;
        const databaseHash = typeof parsed.databaseHash === "string" && parsed.databaseHash
            ? parsed.databaseHash
            : databasePathHash(databasePath);
        const wsHash = typeof parsed.workspaceHash === "string" && parsed.workspaceHash
            ? parsed.workspaceHash
            : workspacePathHash(workspace);
        return { pid, port, url, projectId, workspace, workspaceHash: wsHash, databasePath, databaseHash, startedAt };
    } catch {
        return null;
    }
}

function writeStudioInstanceLock(lockPath: string, record: StudioInstanceRecord): void {
    mkdirSync(path.dirname(lockPath), { recursive: true });
    const tmpPath = `${lockPath}.${process.pid}.${randomUUID()}.tmp`;
    try {
        writeFileSync(tmpPath, `${JSON.stringify(record, null, 2)}\n`, "utf8");
        renameSync(tmpPath, lockPath);
    } catch (error) {
        try { unlinkSync(tmpPath); } catch { /* ignore temp cleanup failure */ }
        throw error;
    }
}

function removeStudioInstanceLock(lockPath: string, pid: number, url: string, startedAt: string): void {
    const current = readStudioInstanceLock(lockPath);
    if (!current || current.pid !== pid || current.url !== url || current.startedAt !== startedAt) return;
    try { unlinkSync(lockPath); } catch { /* ignore already removed */ }
}

export async function findRunningStudioInstance(identity: StudioInstanceIdentity, timeoutMs = 1500): Promise<StudioInstanceRecord | null> {
    const expectedDbHash = databasePathHash(identity.databasePath);
    const expectedWsHash = workspacePathHash(identity.workspace);
    const record = readStudioInstanceLock(studioInstanceLockPath(identity));
    if (!record || record.databaseHash !== expectedDbHash || record.projectId !== identity.projectId || record.workspaceHash !== expectedWsHash) {
        return null;
    }
    try {
        const response = await fetch(`${record.url}/api/health`, {
            method: "GET",
            signal: AbortSignal.timeout(timeoutMs),
        });
        if (!response.ok) return null;
        const payload = await response.json() as Record<string, unknown>;
        if (
            payload?.ok !== true ||
            payload.databaseHash !== expectedDbHash ||
            payload.projectId !== identity.projectId ||
            payload.workspaceHash !== expectedWsHash
        ) {
            return null;
        }
        return record;
    } catch {
        return null;
    }
}

async function acquireStudioStartupClaim(
    identity: StudioInstanceIdentity,
    options?: { timeoutMs?: number; pollMs?: number; staleClaimMs?: number },
): Promise<{ status: "existing"; instance: StudioInstanceRecord } | { status: "acquired"; claim: StudioStartupClaim }> {
    const claimPath = studioStartupClaimPath(identity);
    const timeoutMs = Math.max(100, options?.timeoutMs ?? 15_000);
    const pollMs = Math.max(10, options?.pollMs ?? 40);
    const staleClaimMs = Math.max(1_000, options?.staleClaimMs ?? 30_000);
    const deadline = Date.now() + timeoutMs;
    mkdirSync(path.dirname(claimPath), { recursive: true });

    while (true) {
        const remaining = Math.max(150, deadline - Date.now());
        const existing = await findRunningStudioInstance(identity, Math.min(1500, remaining));
        if (existing) return { status: "existing", instance: existing };

        const token = randomUUID();
        const payload: StudioStartupClaimFile = { pid: process.pid, token, createdAt: new Date().toISOString() };
        try {
            writeFileSync(claimPath, `${JSON.stringify(payload)}\n`, { flag: "wx", mode: 0o600 });
            const raced = await findRunningStudioInstance(identity, Math.min(1000, remaining));
            if (raced) {
                releaseStudioStartupClaim(claimPath, token);
                return { status: "existing", instance: raced };
            }
            return {
                status: "acquired",
                claim: {
                    claimPath,
                    token,
                    release: () => releaseStudioStartupClaim(claimPath, token),
                },
            };
        } catch (error: unknown) {
            const errCode = (error as NodeJS.ErrnoException)?.code;
            if (errCode !== "EEXIST") throw error;
        }

        const currentClaim = readStudioStartupClaim(claimPath);
        let stale = false;
        if (currentClaim) {
            const createdMs = Date.parse(currentClaim.createdAt);
            const expired = !Number.isFinite(createdMs) || (Date.now() - createdMs > staleClaimMs);
            if (!isProcessAlive(currentClaim.pid) || expired) stale = true;
        } else {
            try {
                const stat = statSync(claimPath);
                if (Date.now() - stat.mtimeMs > 2_000) stale = true;
            } catch {
                // Claim file was already removed by its owner; retry immediately.
                continue;
            }
        }
        if (stale) {
            try { unlinkSync(claimPath); } catch { /* ignore concurrent removal */ }
            continue;
        }
        if (Date.now() >= deadline) {
            const lastCheck = await findRunningStudioInstance(identity, 1000);
            if (lastCheck) return { status: "existing", instance: lastCheck };
            throw new FactoryError("studio_startup_locked", "Another Software Factory Studio process is still starting for this workspace.", 409);
        }
        await new Promise((resolve) => setTimeout(resolve, pollMs));
    }
}

function hydrateStudioFeature(feature: FactoryFeature): FactoryFeature {
    const targetExecs = feature.factory.executions.filter(
        (e) => (e.kind === "design" || e.kind === "plan" || e.kind === "implement") && e.runtimeId && e.sessionId,
    );
    if (!targetExecs.length) return feature;
    const cloned = structuredClone(feature);
    for (const exec of cloned.factory.executions) {
        if ((exec.kind !== "design" && exec.kind !== "plan" && exec.kind !== "implement") || !exec.runtimeId || !exec.sessionId) continue;
        if (!/^[a-zA-Z0-9_-]+$/.test(exec.sessionId)) continue;
        const sessionDbPath = path.join(os.homedir(), ".copilot", "session-state", exec.sessionId, "session.db");
        if (!existsSync(sessionDbPath)) continue;
        try {
            const db = new DatabaseSync(sessionDbPath, { readOnly: true });
            let rows: { journal_key: string; result_json: string }[] = [];
            try {
                rows = db.prepare("SELECT journal_key, result_json FROM workflow_journal WHERE root_run_id = ? ORDER BY rowid")
                    .all(exec.runtimeId) as { journal_key: string; result_json: string }[];
            } finally {
                db.close();
            }
            if (!rows.length) continue;
            const deduped: string[] = [];
            for (const row of rows) {
                if (typeof row.result_json === "string" && deduped.at(-1) !== row.result_json) {
                    deduped.push(row.result_json);
                }
            }
            if (exec.kind === "design") {
                const designs: Record<string, Json>[] = [];
                const syntheticDesignTurns: ExecutionTraceEntry[] = [];
                let dIdx = 0;
                let drIdx = 0;
                for (const rawJson of deduped) {
                    const parsed = JSON.parse(rawJson) as Record<string, Json>;
                    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) continue;
                    if ((typeof parsed.markdown === "string" || typeof parsed.designMarkdown === "string") ||
                        (parsed.sections && typeof parsed.sections === "object" && !Array.isArray(parsed.sections) && Array.isArray(parsed.changes))) {
                        designs.push(parsed);
                        syntheticDesignTurns.push({
                            id: `${exec.id}:journal:design-author:${dIdx}`,
                            kind: "agent_turn",
                            timestamp: exec.updatedAt,
                            role: "software-factory-design-author",
                            label: `Factory:design-author:${dIdx}`,
                            target: "software-factory-design-author",
                            status: "completed",
                            outputPreview: rawJson.slice(0, 30_000),
                        });
                        dIdx++;
                    } else if ((typeof parsed.verdict === "string" && Array.isArray(parsed.findings)) ||
                        (typeof parsed.designDigest === "string" && Array.isArray(parsed.findings))) {
                        syntheticDesignTurns.push({
                            id: `${exec.id}:journal:design-review:${drIdx}`,
                            kind: "agent_turn",
                            timestamp: exec.updatedAt,
                            role: "software-factory-design-reviewer",
                            label: `Factory:design-review:${drIdx}`,
                            target: "software-factory-design-reviewer",
                            status: "completed",
                            outputPreview: rawJson.slice(0, 30_000),
                        });
                        drIdx++;
                    }
                }
                const traceEntries: ExecutionTraceEntry[] = exec.trace ?? (exec.trace = []);
                const roleOrdinal = new Map<string, number>();
                for (const turn of syntheticDesignTurns) {
                    const ord = roleOrdinal.get(turn.role || "") ?? 0;
                    roleOrdinal.set(turn.role || "", ord + 1);
                    const matchingCompletedIndices: number[] = [];
                    for (let i = 0; i < traceEntries.length; i++) {
                        const t = traceEntries[i]!;
                        if (t.kind === "agent_turn" && t.status === "completed" && (t.label === turn.label || t.role === turn.role)) {
                            matchingCompletedIndices.push(i);
                        }
                    }
                    const existingIdx = matchingCompletedIndices[ord] ?? -1;
                    if (existingIdx >= 0) {
                        if (!traceEntries[existingIdx]!.outputPreview) {
                            traceEntries[existingIdx] = { ...traceEntries[existingIdx]!, outputPreview: turn.outputPreview };
                        }
                    } else {
                        traceEntries.push(turn);
                    }
                }
                for (const art of cloned.factory.artifacts) {
                    if (art.kind === "design" && art.executionId === exec.id &&
                        art.content && typeof art.content === "object" && !Array.isArray(art.content)) {
                        const contentObj = art.content as Record<string, Json>;
                        if (Array.isArray(contentObj.reviews)) {
                            contentObj.reviews = contentObj.reviews.map((entry, idx) => {
                                if (entry && typeof entry === "object" && !Array.isArray(entry) && !("candidate" in entry) && designs[idx]) {
                                    return { ...(entry as Record<string, Json>), candidate: designs[idx]! };
                                }
                                return entry;
                            });
                        }
                    }
                }
                continue;
            }
            if (exec.kind === "implement") {
                const syntheticImplTurns: ExecutionTraceEntry[] = [];
                const roundState = new Map<number, {
                    targetId: string;
                    summaries: string[];
                    filesByPath: Map<string, { path: string; action: string; summary: string }>;
                    tests: Set<string>;
                }>();
                let cIdx = 0;
                let crIdx = 0;
                let lastFilesSig = "";
                for (const rawJson of deduped) {
                    const parsed = JSON.parse(rawJson) as Record<string, Json>;
                    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) continue;
                    if (Array.isArray(parsed.targets) && parsed.targets.length > 0) {
                        const t0 = parsed.targets[0];
                        const targetObj = t0 && typeof t0 === "object" && !Array.isArray(t0) ? t0 as Record<string, Json> : null;
                        if (!targetObj || !Array.isArray(targetObj.files)) continue;
                        const filesSig = JSON.stringify(targetObj.files);
                        if (filesSig === lastFilesSig) continue;
                        lastFilesSig = filesSig;
                        const itemTag = typeof targetObj.targetId === "string" && targetObj.targetId
                            ? targetObj.targetId
                            : typeof targetObj.id === "string" && targetObj.id ? targetObj.id : "PBI-1";
                        const compactFiles = targetObj.files
                            .filter((f): f is Record<string, Json> => Boolean(f) && typeof f === "object" && !Array.isArray(f))
                            .map((f) => ({
                                path: typeof f.path === "string" ? f.path : "",
                                action: typeof f.action === "string" ? f.action : "modify",
                                summary: typeof f.summary === "string" ? f.summary : "",
                            }))
                            .filter((f) => Boolean(f.path));
                        const batchSummary = typeof targetObj.summary === "string" && targetObj.summary.trim()
                            ? targetObj.summary.trim()
                            : typeof parsed.summary === "string" && parsed.summary.trim() ? parsed.summary.trim() : "";
                        const batchTests = [
                            ...(Array.isArray(targetObj.testsAddedOrUpdated) ? targetObj.testsAddedOrUpdated : []),
                            ...(Array.isArray(parsed.testsAddedOrUpdated) ? parsed.testsAddedOrUpdated : []),
                        ].filter((t): t is string => typeof t === "string" && Boolean(t.trim()));

                        if (syntheticImplTurns.length > 0 && crIdx < cIdx) {
                            const roundIdx = cIdx - 1;
                            const state = roundState.get(roundIdx)!;
                            if (batchSummary && !state.summaries.includes(batchSummary)) state.summaries.push(batchSummary);
                            for (const f of compactFiles) state.filesByPath.set(f.path, f);
                            for (const t of batchTests) state.tests.add(t);
                            for (const f of compactFiles) {
                                if (/(Test|Tests|Spec)\.(java|kt)$/.test(f.path)) state.tests.add(f.path);
                            }
                            syntheticImplTurns[syntheticImplTurns.length - 1] = {
                                ...syntheticImplTurns[syntheticImplTurns.length - 1]!,
                                timestamp: exec.updatedAt,
                                outputPreview: JSON.stringify({
                                    targetId: state.targetId,
                                    summary: state.summaries.join(" · "),
                                    files: [...state.filesByPath.values()],
                                    testsAddedOrUpdated: [...state.tests],
                                }),
                            };
                        } else {
                            const roundIdx = cIdx;
                            const filesByPath = new Map<string, { path: string; action: string; summary: string }>();
                            const tests = new Set<string>(batchTests);
                            for (const f of compactFiles) {
                                filesByPath.set(f.path, f);
                                if (/(Test|Tests|Spec)\.(java|kt)$/.test(f.path)) tests.add(f.path);
                            }
                            const summaries = batchSummary ? [batchSummary] : [];
                            roundState.set(roundIdx, { targetId: itemTag, summaries, filesByPath, tests });
                            syntheticImplTurns.push({
                                id: `${exec.id}:journal:coder:${itemTag}:${cIdx}`,
                                kind: "agent_turn",
                                timestamp: exec.updatedAt,
                                role: "software-factory-coder",
                                label: `Factory:coder:${itemTag}:${cIdx}`,
                                target: "software-factory-coder",
                                status: "completed",
                                outputPreview: JSON.stringify({
                                    targetId: itemTag,
                                    summary: summaries.join(" · "),
                                    files: [...filesByPath.values()],
                                    testsAddedOrUpdated: [...tests],
                                }),
                            });
                            cIdx++;
                        }
                    } else if (
                        (typeof parsed.pass === "boolean" && Array.isArray(parsed.criteria) && Array.isArray(parsed.findings)) ||
                        (Array.isArray(parsed.acceptanceCriteria) && Array.isArray(parsed.criteria) && Array.isArray(parsed.findings))
                    ) {
                        const firstAc = Array.isArray(parsed.acceptanceCriteria) && parsed.acceptanceCriteria[0] && typeof parsed.acceptanceCriteria[0] === "object" && !Array.isArray(parsed.acceptanceCriteria[0])
                            ? parsed.acceptanceCriteria[0] as Record<string, Json>
                            : null;
                        const itemTag = typeof firstAc?.targetId === "string" && firstAc.targetId ? firstAc.targetId : "PBI-1";
                        let normalizedReview: Record<string, Json> = parsed;
                        if (typeof parsed.pass !== "boolean" && Array.isArray(parsed.acceptanceCriteria)) {
                            const mappedCriteria = parsed.acceptanceCriteria
                                .filter((ac): ac is Record<string, Json> => Boolean(ac) && typeof ac === "object" && !Array.isArray(ac))
                                .map((ac) => ({
                                    criterion: typeof ac.criterion === "string" ? ac.criterion : "",
                                    status: ac.passed === true ? "addressed" : "partial",
                                    evidence: typeof ac.evidence === "string" ? ac.evidence : "",
                                }));
                            const mappedFindings = parsed.findings
                                .filter((fn): fn is Record<string, Json> => Boolean(fn) && typeof fn === "object" && !Array.isArray(fn))
                                .map((fn) => ({
                                    ...fn,
                                    category: typeof fn.category === "string" ? fn.category : typeof fn.rubricId === "string" ? fn.rubricId : "correctness",
                                }));
                            const allRubricPass = parsed.criteria
                                .filter((c): c is Record<string, Json> => Boolean(c) && typeof c === "object" && !Array.isArray(c))
                                .every((c) => c.pass === true);
                            const allAcPass = mappedCriteria.every((c) => c.status === "addressed");
                            const pass = allRubricPass && allAcPass && mappedFindings.length === 0;
                            normalizedReview = {
                                pass,
                                summary: pass
                                    ? `Independent code review passed (${mappedCriteria.length}/${mappedCriteria.length} acceptance criteria verified, 0 findings).`
                                    : `Independent code review requested ${mappedFindings.length} fix(es) (${mappedCriteria.filter((c) => c.status === "addressed").length}/${mappedCriteria.length} acceptance criteria verified).`,
                                criteria: mappedCriteria,
                                findings: mappedFindings,
                            };
                        }
                        syntheticImplTurns.push({
                            id: `${exec.id}:journal:code-review:${itemTag}:${crIdx}`,
                            kind: "agent_turn",
                            timestamp: exec.updatedAt,
                            role: "software-factory-code-reviewer",
                            label: `Factory:code-review:${itemTag}:${crIdx}`,
                            target: "software-factory-code-reviewer",
                            status: "completed",
                            outputPreview: JSON.stringify(normalizedReview),
                        });
                        crIdx++;
                    }
                }
                exec.trace ??= [];
                for (const turn of syntheticImplTurns) {
                    if (!exec.trace.some((t) => t.kind === "agent_turn" && t.label === turn.label)) {
                        exec.trace.push(turn);
                    }
                }
                continue;
            }
            const plans: Record<string, Json>[] = [];
            const reviews: Record<string, Json>[] = [];
            const syntheticTurns: ExecutionTraceEntry[] = [];
            let pIdx = 0;
            let rIdx = 0;
            for (const rawJson of deduped) {
                const parsed = JSON.parse(rawJson) as Record<string, Json>;
                if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) continue;
                if (Array.isArray(parsed.items)) {
                    const label = `Factory:planner:${pIdx}`;
                    plans.push(parsed);
                    syntheticTurns.push({
                        id: `${exec.id}:journal:planner:${pIdx}`,
                        kind: "agent_turn",
                        timestamp: exec.updatedAt,
                        role: "software-factory-planner",
                        label,
                        target: "software-factory-planner",
                        status: "completed",
                        outputPreview: rawJson.slice(0, 30_000),
                    });
                    pIdx++;
                } else if (typeof parsed.pass === "boolean") {
                    const label = `Factory:plan-review:${rIdx}`;
                    reviews.push(parsed);
                    syntheticTurns.push({
                        id: `${exec.id}:journal:plan-review:${rIdx}`,
                        kind: "agent_turn",
                        timestamp: exec.updatedAt,
                        role: "software-factory-reader",
                        label,
                        target: "software-factory-reader",
                        status: "completed",
                        outputPreview: rawJson.slice(0, 30_000),
                    });
                    rIdx++;
                }
            }
            exec.trace ??= [];
            for (const turn of syntheticTurns) {
                const existingIdx = exec.trace.findIndex((t) => t.kind === "agent_turn" && t.label === turn.label && t.status === "completed");
                if (existingIdx >= 0) {
                    if (!exec.trace[existingIdx]!.outputPreview || exec.trace[existingIdx]!.outputPreview!.length < (turn.outputPreview?.length || 0)) {
                        exec.trace[existingIdx] = { ...exec.trace[existingIdx]!, outputPreview: turn.outputPreview };
                    }
                } else {
                    exec.trace.unshift(turn);
                }
            }
            for (const art of cloned.factory.artifacts) {
                if ((art.kind === "plan" || art.kind === "planning_attempt") && art.executionId === exec.id &&
                    art.content && typeof art.content === "object" && !Array.isArray(art.content)) {
                    const contentObj = art.content as Record<string, Json>;
                    if (Array.isArray(contentObj.reviewHistory)) {
                        contentObj.reviewHistory = contentObj.reviewHistory.map((entry, idx) => {
                            if (entry && typeof entry === "object" && !Array.isArray(entry) && !("candidate" in entry) && plans[idx]) {
                                return { ...(entry as Record<string, Json>), candidate: plans[idx]! };
                            }
                            return entry;
                        });
                    }
                }
            }
        } catch {
            // Best-effort read-only journal hydration for live UI inspection.
        }
    }
    return cloned;
}

function matches(actual: string | undefined, expected: string): boolean {
    if (typeof actual !== "string") return false;
    const bytes = Buffer.from(actual);
    const expectedBytes = Buffer.from(expected);
    return bytes.length === expectedBytes.length && timingSafeEqual(bytes, expectedBytes);
}

function json(response: ServerResponse, status: number, value: unknown): void {
    if (response.writableEnded || response.destroyed) return;
    response.writeHead(status, { "Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store" });
    response.end(JSON.stringify(value));
}

function isDatabaseClosedError(error: unknown): boolean {
    if (!error || typeof error !== "object") return false;
    const message = String((error as { message?: unknown }).message ?? "");
    return /database is not open/i.test(message);
}

function readBody(request: IncomingMessage): Promise<unknown> {
    return new Promise((resolve, reject) => {
        let length = 0;
        const chunks: Buffer[] = [];
        request.on("data", (chunk: Buffer) => {
            length += chunk.length;
            if (length > MAX_COMMAND_BYTES) {
                reject(new FactoryError("command_too_large", `Commands may not exceed ${MAX_COMMAND_BYTES} bytes.`, 413));
                return;
            }
            chunks.push(chunk);
        });
        request.on("error", reject);
        request.on("end", () => {
            if (length > MAX_COMMAND_BYTES) return;
            try { resolve(JSON.parse(Buffer.concat(chunks).toString("utf8"))); }
            catch { reject(new FactoryError("invalid_json", "Request body must be valid JSON.")); }
        });
    });
}

function newestMtime(directory: string): number {
    if (!existsSync(directory)) return 0;
    let latest = 0;
    for (const entry of readdirSync(directory, { withFileTypes: true })) {
        const target = path.join(directory, entry.name);
        latest = Math.max(latest, entry.isDirectory() ? newestMtime(target) : statSync(target).mtimeMs);
    }
    return latest;
}

function ensureStudioBuild(assetDirectory: string): void {
    const webRoot = fileURLToPath(new URL("../web/", import.meta.url));
    const viteCli = path.join(webRoot, "node_modules", "vite", "bin", "vite.js");
    if (!existsSync(viteCli)) return;
    const distIndex = path.join(assetDirectory, "index.html");
    const distTime = existsSync(distIndex) ? statSync(distIndex).mtimeMs : 0;
    const sourceTime = Math.max(
        existsSync(path.join(webRoot, "index.html")) ? statSync(path.join(webRoot, "index.html")).mtimeMs : 0,
        newestMtime(path.join(webRoot, "src")),
        newestMtime(fileURLToPath(new URL("../core/", import.meta.url))),
    );
    if (distTime < sourceTime) {
        console.log("[Software Factory] Rebuilding Feature Studio UI bundle...");
        execFileSync(process.execPath, [viteCli, "build"], { cwd: webRoot, stdio: "inherit" });
    }
}

export async function startServer(options: {
    application: Application;
    port?: number;
    fallbackOnBusy?: boolean;
    assets?: string;
    qaResponder?: QaResponder;
    instanceLock?: boolean;
    instanceLockTimeoutMs?: number;
    drainTimeoutMs?: number;
}) {
    const identity: StudioInstanceIdentity = {
        databasePath: options.application.registry.databasePath,
        projectId: options.application.registry.project.id,
        workspace: options.application.registry.project.workspace,
    };
    const dbHash = databasePathHash(identity.databasePath);
    const wsHash = workspacePathHash(identity.workspace);
    const lockPath = options.instanceLock ? studioInstanceLockPath(identity) : null;
    let startupClaim: StudioStartupClaim | null = null;
    if (options.instanceLock) {
        const claimResult = await acquireStudioStartupClaim(identity, { timeoutMs: options.instanceLockTimeoutMs });
        if (claimResult.status === "existing") {
            return {
                url: claimResult.instance.url,
                port: claimResult.instance.port,
                fallbackFrom: null as number | null,
                reused: true,
                close: async () => {},
            };
        }
        startupClaim = claimResult.claim;
    }

    try {
    const assetDirectory = options.assets || fileURLToPath(new URL("../web/dist/", import.meta.url));
    if (!options.assets) ensureStudioBuild(assetDirectory);
    if (!existsSync(path.join(assetDirectory, "index.html"))) {
        throw new FactoryError("ui_not_built", "Build the optional web UI before starting its server: npm --prefix web run build.", 500);
    }
    const assets = realpathSync(assetDirectory);
    const qaService = new StudioQaService({ application: options.application, responder: options.qaResponder });
    const sessionToken = randomBytes(32).toString("hex");
    const csrf = randomBytes(32).toString("hex");
    const startedAt = new Date().toISOString();
    let origin = "";
    let cookieName = "";
    let boundPort = 0;
    let closing = false;
    let inFlightRequests = 0;
    const drainResolvers = new Set<() => void>();
    const notifyDrained = () => {
        if (inFlightRequests > 0) return;
        for (const resolve of drainResolvers) resolve();
        drainResolvers.clear();
    };

    const sseClients = new Set<ServerResponse>();
    const broadcastSse = (eventName: string, payload: unknown) => {
        if (closing || sseClients.size === 0) return;
        const frame = `event: ${eventName}\ndata: ${JSON.stringify(payload)}\n\n`;
        for (const client of sseClients) {
            if (client.destroyed || client.writableEnded) {
                sseClients.delete(client);
                continue;
            }
            try {
                client.write(frame);
            } catch {
                sseClients.delete(client);
            }
        }
    };

    let stateDebounceTimer: ReturnType<typeof setTimeout> | null = null;
    let pendingReason = "state";
    let pendingFeatureId: string | undefined;
    const scheduleStateBroadcast = (reason: string, featureId?: string) => {
        if (closing) return;
        pendingReason = reason;
        if (featureId) pendingFeatureId = featureId;
        if (stateDebounceTimer) return;
        stateDebounceTimer = setTimeout(() => {
            stateDebounceTimer = null;
            if (closing) return;
            const nextFeatureId = pendingFeatureId;
            pendingFeatureId = undefined;
            broadcastSse("state-changed", {
                reason: pendingReason,
                ...(nextFeatureId ? { featureId: nextFeatureId } : {}),
                timestamp: new Date().toISOString(),
            });
        }, 40);
        stateDebounceTimer.unref?.();
    };

    const offRegistry = options.application.registry.onChange((event) => {
        scheduleStateBroadcast(`registry:${event.kind}`, event.featureId);
    });
    const offLifecycle = options.application.lifecycle.store.onChange((event) => {
        scheduleStateBroadcast(`lifecycle:${event.kind}`, event.featureId);
    });
    const offQa = qaService.subscribe((qaEvent) => {
        broadcastSse(qaEvent.type, qaEvent);
    });
    const readDataVersion = (): number => {
        if (closing) return 0;
        try {
            const row = options.application.registry.connection.prepare("PRAGMA data_version").get() as { data_version?: number } | undefined;
            return Number(row?.data_version ?? 0);
        } catch {
            return 0;
        }
    };
    let lastDataVersion = readDataVersion();
    const externalWatchTimer = setInterval(() => {
        if (closing || sseClients.size === 0) return;
        const current = readDataVersion();
        if (current !== lastDataVersion) {
            lastDataVersion = current;
            scheduleStateBroadcast("external:sqlite");
        }
    }, 1000);
    externalWatchTimer.unref?.();

    const heartbeatTimer = setInterval(() => {
        if (closing) return;
        for (const client of sseClients) {
            if (client.destroyed || client.writableEnded) {
                sseClients.delete(client);
                continue;
            }
            try { client.write(": heartbeat\n\n"); } catch { sseClients.delete(client); }
        }
    }, 15_000);
    heartbeatTimer.unref?.();

    async function handle(request: IncomingMessage, response: ServerResponse): Promise<void> {
        if (closing) {
            throw new FactoryError("server_closing", "The local Software Factory server is shutting down.", 503);
        }
        inFlightRequests += 1;
        let trackedAsInFlight = true;
        const releaseInFlight = () => {
            if (!trackedAsInFlight) return;
            trackedAsInFlight = false;
            inFlightRequests = Math.max(0, inFlightRequests - 1);
            notifyDrained();
        };
        try {
            response.setHeader("X-Content-Type-Options", "nosniff");
            response.setHeader("Referrer-Policy", "no-referrer");
            response.setHeader("Content-Security-Policy",
                "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'");
            if (request.headers.host !== new URL(origin).host ||
                (request.headers.origin !== undefined && request.headers.origin !== origin) ||
                request.headers["sec-fetch-site"] === "cross-site") {
                throw new FactoryError("origin_forbidden", "Only the local Software Factory origin is allowed.", 403);
            }
            const url = new URL(request.url || "/", origin);
            if (url.pathname === "/api/health" && request.method === "GET") {
                json(response, 200, {
                    ok: true,
                    status: "ok",
                    pid: process.pid,
                    port: boundPort,
                    projectId: identity.projectId,
                    workspaceHash: wsHash,
                    databaseHash: dbHash,
                    startedAt,
                });
                return;
            }
            if (url.pathname === "/api/session" && request.method === "GET") {
                response.setHeader("Set-Cookie", `${cookieName}=${sessionToken}; HttpOnly; SameSite=Strict; Path=/`);
                json(response, 200, {
                    csrf,
                    project: options.application.registry.project,
                    worktree: options.application.registry.worktreeInfo,
                });
                return;
            }
            if (url.pathname.startsWith("/api/")) {
                const cookie = request.headers.cookie?.split(";").map((value) => value.trim())
                    .find((value) => value.startsWith(`${cookieName}=`))?.slice(cookieName.length + 1);
                if (!matches(cookie, sessionToken)) throw new FactoryError("session_required", "Reload the local application to establish a session.", 401);
                if (request.method === "GET" && url.pathname === "/api/events") {
                    request.setTimeout(0);
                    response.setTimeout(0);
                    request.socket?.setKeepAlive?.(true);
                    response.writeHead(200, {
                        "Content-Type": "text/event-stream; charset=utf-8",
                        "Cache-Control": "no-cache, no-store, must-revalidate",
                        "Connection": "keep-alive",
                        "X-Accel-Buffering": "no",
                    });
                    response.flushHeaders();
                    sseClients.add(response);
                    releaseInFlight();
                    response.write(`event: connected\ndata: ${JSON.stringify({ timestamp: new Date().toISOString(), port: boundPort })}\n\n`);
                    const cleanup = () => { sseClients.delete(response); };
                    request.on("close", cleanup);
                    response.on("close", cleanup);
                } else if (request.method === "GET" && url.pathname === "/api/features") {
                const rawFeatures = url.searchParams.get("cached") === "1"
                    ? options.application.cachedFeatures()
                    : await options.application.features();
                json(response, 200, {
                    project: options.application.registry.project,
                    worktree: options.application.registry.worktreeInfo,
                    provenance: options.application.registry.allProvenance(),
                    features: rawFeatures.map(hydrateStudioFeature),
                    cached: url.searchParams.get("cached") === "1",
                });
            } else if (request.method === "GET" && url.pathname === "/api/analytics") {
                const hydrated = options.application.cachedFeatures().map(hydrateStudioFeature);
                json(response, 200, {
                    worktree: options.application.registry.worktreeInfo,
                    analytics: computeWorkspaceAnalytics(hydrated, {
                        publishedOnly: url.searchParams.get("published") === "1",
                    }),
                });
            } else if (request.method === "GET" && url.pathname === "/api/doctor") {
                json(response, 200, runtimeReport());
            } else if (request.method === "GET" && url.pathname === "/api/configuration") {
                json(response, 200, { configuration: options.application.lifecycle.store.configuration() });
            } else if (request.method === "GET" && url.pathname.startsWith("/api/executions/") && url.pathname.endsWith("/transcript")) {
                const parts = url.pathname.slice("/api/executions/".length, -"/transcript".length).split("/").filter(Boolean);
                if (parts.length !== 2) throw new FactoryError("route_not_found", "Expected /api/executions/:featureId/:executionId/transcript.", 404);
                const [featureId, executionId] = parts;
                const feature = hydrateStudioFeature(options.application.cachedFeature(featureId!));
                const execution = feature.factory.executions.find((entry) => entry.id === executionId);
                if (!execution) throw new FactoryError("execution_not_found", "The requested workflow execution does not exist on this feature.", 404);
                const requestedAgentId = url.searchParams.get("agentId") || undefined;
                json(response, 200, readExecutionTranscript(execution, requestedAgentId));
            } else if (/^\/api\/features\/([^/]+)\/qa$/.test(url.pathname)) {
                const match = /^\/api\/features\/([^/]+)\/qa$/.exec(url.pathname);
                let featureId = "";
                try { featureId = decodeURIComponent(match?.[1] ?? ""); }
                catch { throw new FactoryError("invalid_path", "Invalid feature identifier.", 400); }
                if (!featureId) throw new FactoryError("route_not_found", "Expected /api/features/:featureId/qa.", 404);
                if (request.method === "GET") {
                    json(response, 200, qaService.getFeatureQa(featureId));
                } else if (request.method === "POST") {
                    if (request.headers.origin !== origin || !matches(request.headers["x-software-factory-csrf"]?.toString(), csrf)) {
                        throw new FactoryError("confirmation_forbidden", "A same-origin application session and anti-forgery token are required.", 403);
                    }
                    if (request.headers["content-type"]?.split(";")[0]?.trim().toLowerCase() !== "application/json") {
                        throw new FactoryError("invalid_content_type", "Q&A requests must use application/json.", 415);
                    }
                    const body = await readBody(request);
                    const result = qaService.handleRequest(featureId, body);
                    json(response, result.statusCode, result.payload);
                } else {
                    throw new FactoryError("method_not_allowed", "Expected GET or POST on /api/features/:featureId/qa.", 405);
                }
            } else if (request.method === "GET" && url.pathname.startsWith("/api/gates/")) {
                const featureId = url.pathname.slice("/api/gates/".length);
                const feature = await options.application.feature(featureId);
                json(response, 200, { gates: ["design", "plan", "backlog", "dispatch", "complete"].map((stage) => {
                    if (feature.configurationMismatch) return { available: false, stage, reason: feature.configurationMismatch.message, code: feature.configurationMismatch.code };
                    try { return { available: true, ...options.application.lifecycle.gate(featureId, stage as "design" | "plan" | "backlog" | "dispatch" | "complete") }; }
                    catch (error) {
                        if (!(error instanceof FactoryError)) throw error;
                        return { available: false, stage, reason: error.message, code: error.code };
                    }
                }) });
            } else if (request.method === "POST" && ["/api/commands", "/api/commands/preview"].includes(url.pathname)) {
                if (request.headers.origin !== origin || !matches(request.headers["x-software-factory-csrf"]?.toString(), csrf)) {
                    throw new FactoryError("confirmation_forbidden", "A same-origin application session and anti-forgery token are required.", 403);
                }
                if (request.headers["content-type"]?.split(";")[0]?.trim().toLowerCase() !== "application/json") {
                    throw new FactoryError("invalid_content_type", "Commands must use application/json.", 415);
                }
                const command = await readBody(request);
                const preview = await options.application.preview(command);
                if (url.pathname === "/api/commands/preview") { json(response, 200, preview); return; }
                if (preview.consentKey && request.headers["x-software-factory-scope"] !== preview.consentKey) {
                    throw new FactoryError("scope_confirmation_required", "Confirm the current exact command preview before submitting it.", 409);
                }
                const actor: Actor = { channel: "web", reference: randomUUID() };
                const consent = preview.consentKey
                    ? { granted: true as const, revisionId: preview.consentKey, actor }
                    : undefined;
                json(response, 200, await options.application.submit(command, actor, consent));
            } else {
                throw new FactoryError("route_not_found", "API route or method not found.", 404);
            }
            return;
        }
        if (request.method !== "GET") throw new FactoryError("method_not_allowed", "This route is read-only.", 405);
        let pathname: string;
        try { pathname = decodeURIComponent(url.pathname); }
        catch { throw new FactoryError("invalid_path", "Invalid asset path."); }
        if (pathname.includes("\0")) throw new FactoryError("invalid_path", "Invalid asset path.");
        const candidate = path.resolve(assets, pathname === "/" ? "index.html" : pathname.slice(1));
        if (!candidate.startsWith(assets + path.sep) || !existsSync(candidate) || !statSync(candidate).isFile()) {
            throw new FactoryError("asset_not_found", "Asset not found.", 404);
        }
        const resolved = realpathSync(candidate);
        if (!resolved.startsWith(assets + path.sep)) throw new FactoryError("asset_forbidden", "Asset is outside the UI build.", 403);
        const mime: Record<string, string> = { ".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml" };
        response.writeHead(200, {
            "Content-Type": `${mime[path.extname(resolved)] || "application/octet-stream"}; charset=utf-8`,
            "Cache-Control": "no-store",
        });
        response.end(readFileSync(resolved));
        } finally {
            releaseInFlight();
        }
    }

    const server = http.createServer((request, response) => {
        void handle(request, response).catch((error: unknown) => {
            if (response.writableEnded || response.destroyed) return;
            if (error instanceof FactoryError) {
                json(response, error.status, { error: { code: error.code, message: error.message } });
            } else if (closing || isDatabaseClosedError(error)) {
                json(response, 503, { error: { code: "server_closing", message: "The local Software Factory server is shutting down." } });
            } else {
                console.error("[Software Factory] Request failed:", error);
                json(response, 500, { error: { code: "internal_error", message: "The operation failed. See the local server error; no success was recorded." } });
            }
        });
    });
    server.requestTimeout = 10_000;
    const listenOnPort = (targetPort: number) => new Promise<void>((resolve, reject) => {
        const onError = (err: Error) => {
            server.removeListener("listening", onListening);
            reject(err);
        };
        const onListening = () => {
            server.removeListener("error", onError);
            resolve();
        };
        server.once("error", onError);
        server.once("listening", onListening);
        server.listen(targetPort, "127.0.0.1");
    });

    const requestedPort = options.port ?? 0;
    let fallbackFrom: number | null = null;
    try {
        await listenOnPort(requestedPort);
    } catch (error: unknown) {
        const errCode = error && typeof error === "object" && "code" in error ? (error as { code?: string }).code : undefined;
        if (requestedPort > 0 && options.fallbackOnBusy && errCode === "EADDRINUSE") {
            fallbackFrom = requestedPort;
            await listenOnPort(0);
        } else {
            clearInterval(externalWatchTimer);
            clearInterval(heartbeatTimer);
            if (stateDebounceTimer) clearTimeout(stateDebounceTimer);
            offRegistry();
            offLifecycle();
            offQa();
            await qaService.close();
            throw error;
        }
    }

    const address = server.address();
    if (!address || typeof address === "string") throw new Error("The loopback server did not acquire a port.");
    boundPort = address.port;
    origin = `http://127.0.0.1:${address.port}`;
    cookieName = `software_factory_${address.port}`;
    if (lockPath) {
        writeStudioInstanceLock(lockPath, {
            pid: process.pid,
            port: address.port,
            url: origin,
            projectId: identity.projectId,
            workspace: identity.workspace,
            workspaceHash: wsHash,
            databasePath: identity.databasePath,
            databaseHash: dbHash,
            startedAt,
        });
    }
    const drainTimeoutMs = Math.max(0, options.drainTimeoutMs ?? 5_000);
    let closePromise: Promise<void> | null = null;
    return {
        url: origin,
        port: address.port,
        fallbackFrom,
        reused: false,
        close: () => {
            if (closePromise) return closePromise;
            closePromise = (async () => {
                closing = true;
                clearInterval(externalWatchTimer);
                clearInterval(heartbeatTimer);
                if (stateDebounceTimer) {
                    clearTimeout(stateDebounceTimer);
                    stateDebounceTimer = null;
                }
                offRegistry();
                offLifecycle();
                offQa();
                for (const client of sseClients) {
                    try { client.end(); } catch { /* ignore */ }
                }
                sseClients.clear();
                if (inFlightRequests > 0 && drainTimeoutMs > 0) {
                    await new Promise<void>((resolve) => {
                        let settled = false;
                        const done = () => {
                            if (settled) return;
                            settled = true;
                            clearTimeout(timer);
                            drainResolvers.delete(done);
                            resolve();
                        };
                        const timer = setTimeout(done, drainTimeoutMs);
                        timer.unref?.();
                        drainResolvers.add(done);
                        if (inFlightRequests === 0) done();
                    });
                }
                await new Promise<void>((resolve, reject) => {
                    if (!server.listening) { resolve(); return; }
                    server.close((error) => error ? reject(error) : resolve());
                    server.closeAllConnections();
                });
                await qaService.close();
                if (lockPath) removeStudioInstanceLock(lockPath, process.pid, origin, startedAt);
            })();
            return closePromise;
        },
    };
    } finally {
        startupClaim?.release();
    }
}
