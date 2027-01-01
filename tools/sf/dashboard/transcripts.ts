// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { closeSync, existsSync, openSync, readdirSync, readSync, statSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";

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

export interface RunUsageSummary {
    sessionId: string | null;
    subagentCount: number;
    totalCredits: number;
    totalActiveMs: number;
    models: string[];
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

interface AgentEventBucket {
    items: TranscriptItem[];
    toolIndexByCallId: Map<string, number>;
    usageByInteractionId: Map<string, TranscriptTokenInfo>;
    pendingMsgIdxByInteraction: Map<string, number[]>;
    messageCount: number;
    thoughtCount: number;
    toolCallCount: number;
    totalTokens: number;
    model: string | null;
    reasoningEffort: string | null;
}

interface SessionEventsIndex {
    eventsPath: string;
    byteOffset: number;
    partialLine: string;
    byAgentId: Map<string, AgentEventBucket>;
    lastAccessedMs: number;
}

const MAX_CACHED_SESSIONS = 4;
const MAX_PROMPT_CHARS = 10_000;
const MAX_THOUGHT_CHARS = 16_000;
const MAX_ASSISTANT_CHARS = 24_000;
const MAX_TOOL_OUTPUT_CHARS = 4_000;

const sessionEventsCache = new Map<string, SessionEventsIndex>();
const runToSessionCache = new Map<string, string | null>();

function sessionStateRoot(overrideRoot?: string): string {
    return overrideRoot || process.env.SF_SESSION_STATE_ROOT || path.join(os.homedir(), ".copilot", "session-state");
}

function isRecord(v: unknown): v is Record<string, unknown> {
    return v !== null && typeof v === "object" && !Array.isArray(v);
}

function nanoAiuToCredits(nanoAiu: number): number {
    if (!Number.isFinite(nanoAiu) || nanoAiu <= 0) return 0;
    return Math.round((nanoAiu / 1_000_000_000) * 100) / 100;
}

function formatToolTarget(toolName: string, args: unknown): string {
    if (!isRecord(args)) return toolName;
    const rawPath = typeof args.path === "string" ? args.path : "";
    const range = Array.isArray(args.view_range) && args.view_range.length === 2
        ? `:${String(args.view_range[0])}-${String(args.view_range[1])}`
        : "";
    const pattern = typeof args.pattern === "string" ? ` "${args.pattern}"` : "";
    const glob = typeof args.glob === "string" ? ` (${args.glob})` : "";
    const cmd = typeof args.command === "string" ? args.command.slice(0, 120) : "";
    const summary = `${rawPath}${range}${pattern}${glob}${cmd ? ` ${cmd}` : ""}`.trim();
    if (summary) return summary;
    return Object.entries(args)
        .slice(0, 3)
        .map(([k, v]) => `${k}=${typeof v === "string" ? v.slice(0, 50) : JSON.stringify(v)?.slice(0, 50)}`)
        .join(", ") || toolName;
}

function getBucket(idx: SessionEventsIndex, agentId: string): AgentEventBucket {
    let b = idx.byAgentId.get(agentId);
    if (!b) {
        b = {
            items: [],
            toolIndexByCallId: new Map(),
            usageByInteractionId: new Map(),
            pendingMsgIdxByInteraction: new Map(),
            messageCount: 0,
            thoughtCount: 0,
            toolCallCount: 0,
            totalTokens: 0,
            model: null,
            reasoningEffort: null,
        };
        idx.byAgentId.set(agentId, b);
    }
    return b;
}

function ingestEventLine(idx: SessionEventsIndex, line: string): void {
    if (!line || line.includes('"hook.start"') || line.includes('"hook.end"')) return;
    let ev: unknown;
    try { ev = JSON.parse(line); } catch { return; }
    if (!isRecord(ev) || typeof ev.type !== "string") return;
    const agentId = typeof ev.agentId === "string" && ev.agentId ? ev.agentId : "";
    if (!agentId) return;

    const bucket = getBucket(idx, agentId);
    const timestamp = typeof ev.timestamp === "string" ? ev.timestamp : new Date().toISOString();
    const id = typeof ev.id === "string" ? ev.id : `${agentId}:${bucket.items.length}`;
    const data = isRecord(ev.data) ? ev.data : {};

    if (ev.type === "subagent.configured") {
        if (typeof data.model === "string") bucket.model = data.model;
        if (typeof data.reasoningEffort === "string") bucket.reasoningEffort = data.reasoningEffort;
        return;
    }

    if (ev.type === "user.message") {
        const raw = typeof data.content === "string" ? data.content.trim() : "";
        if (!raw) return;
        const cut = raw.length > 3000 ? raw.indexOf("\n## ", 1200) : -1;
        bucket.items.push({
            id,
            kind: "prompt",
            timestamp,
            title: bucket.items.length === 0 ? "Specialist Task Prompt" : "Follow-Up Instruction",
            content: (cut > 0 ? raw.slice(0, cut) : raw).slice(0, MAX_PROMPT_CHARS),
            ...(cut > 0 ? { attachedDataPreview: raw.slice(cut).trim().slice(0, 4000) } : {}),
        });
        return;
    }

    if (ev.type === "session.usage_record" && isRecord(data.usage)) {
        const u = data.usage;
        const input = typeof u.inputTokens === "number" ? u.inputTokens : 0;
        const reasoning = typeof u.reasoningTokens === "number" ? u.reasoningTokens : 0;
        const output = typeof u.outputTokens === "number" ? u.outputTokens : 0;
        const durationMs = typeof u.duration === "number" ? u.duration : undefined;
        bucket.totalTokens += input + reasoning + output;
        const interactionId = typeof data.interactionId === "string"
            ? data.interactionId
            : (typeof u.interactionId === "string" ? u.interactionId : "");
        const info: TranscriptTokenInfo = { input, reasoning, output, ...(durationMs !== undefined ? { durationMs } : {}) };
        if (interactionId) {
            bucket.usageByInteractionId.set(interactionId, info);
            const pending = bucket.pendingMsgIdxByInteraction.get(interactionId);
            if (pending?.length && bucket.items[pending[0]]) {
                bucket.items[pending[0]] = { ...bucket.items[pending[0]], tokens: info };
            }
        }
        return;
    }

    if (ev.type === "assistant.message") {
        const thought = typeof data.reasoningText === "string" ? data.reasoningText.trim() : "";
        const content = typeof data.content === "string" ? data.content.trim() : "";
        const turnId = typeof data.turnId === "string" ? data.turnId : undefined;
        const interactionId = typeof data.interactionId === "string" ? data.interactionId : "";
        const tokens = interactionId ? bucket.usageByInteractionId.get(interactionId) : undefined;
        const hasTools = Array.isArray(data.toolRequests) && data.toolRequests.length > 0;

        if (thought) {
            bucket.thoughtCount++;
            const pos = bucket.items.length;
            bucket.items.push({
                id: `${id}:thought`,
                kind: "thought",
                timestamp,
                ...(turnId ? { turnId } : {}),
                title: turnId !== undefined ? `Reasoning · Turn ${Number(turnId) + 1}` : "Agent Reasoning",
                content: thought.slice(0, MAX_THOUGHT_CHARS),
                ...(tokens ? { tokens } : {}),
            });
            if (interactionId && !tokens) {
                const arr = bucket.pendingMsgIdxByInteraction.get(interactionId) || [];
                arr.push(pos);
                bucket.pendingMsgIdxByInteraction.set(interactionId, arr);
            }
        }
        if (content) {
            bucket.messageCount++;
            const pos = bucket.items.length;
            bucket.items.push({
                id: `${id}:msg`,
                kind: "assistant",
                timestamp,
                ...(turnId ? { turnId } : {}),
                title: hasTools ? "Agent Commentary" : "Specialist Deliverable",
                content: content.slice(0, MAX_ASSISTANT_CHARS),
                ...(!thought && tokens ? { tokens } : {}),
            });
            if (interactionId && !tokens && !thought) {
                const arr = bucket.pendingMsgIdxByInteraction.get(interactionId) || [];
                arr.push(pos);
                bucket.pendingMsgIdxByInteraction.set(interactionId, arr);
            }
        }
        return;
    }

    if (ev.type === "tool.execution_start") {
        const toolCallId = typeof data.toolCallId === "string" ? data.toolCallId : id;
        const toolName = typeof data.toolName === "string" ? data.toolName : "tool";
        const target = formatToolTarget(toolName, data.arguments);
        bucket.toolCallCount++;
        const pos = bucket.items.length;
        bucket.items.push({
            id: `tool:${toolCallId}`,
            kind: "tool_call",
            timestamp,
            ...(typeof data.turnId === "string" ? { turnId: data.turnId } : {}),
            title: toolName,
            content: target,
            toolName,
            toolTarget: target,
            toolStatus: "running",
        });
        bucket.toolIndexByCallId.set(toolCallId, pos);
        return;
    }

    if (ev.type === "tool.execution_complete") {
        const toolCallId = typeof data.toolCallId === "string" ? data.toolCallId : "";
        const pos = toolCallId ? bucket.toolIndexByCallId.get(toolCallId) : undefined;
        const ok = data.success !== false;
        let out = "";
        if (isRecord(data.result) && typeof data.result.content === "string") out = data.result.content.trim();
        else if (typeof data.error === "string") out = data.error;
        const bounded = out.length > MAX_TOOL_OUTPUT_CHARS ? `${out.slice(0, MAX_TOOL_OUTPUT_CHARS)}\n… [truncated]` : out;
        if (pos !== undefined && bucket.items[pos]) {
            bucket.items[pos] = {
                ...bucket.items[pos],
                toolStatus: ok ? "completed" : "failed",
                ...(bounded ? { toolOutput: bounded } : {}),
            };
        }
        return;
    }

    if (ev.type === "subagent.completed") {
        const calls = typeof data.totalToolCalls === "number" ? data.totalToolCalls : bucket.toolCallCount;
        const toks = typeof data.totalTokens === "number" ? data.totalTokens : bucket.totalTokens;
        if (toks > bucket.totalTokens) bucket.totalTokens = toks;
        const sec = typeof data.durationMs === "number" ? `${(data.durationMs / 1000).toFixed(1)}s` : "";
        bucket.items.push({
            id,
            kind: "lifecycle",
            timestamp,
            title: "Subagent Completed",
            content: `Finished${sec ? ` in ${sec}` : ""} · ${calls} tool call${calls === 1 ? "" : "s"} · ${toks.toLocaleString()} tokens`,
        });
    }
}

function updateSessionEventsIndex(sessionId: string, rootDir?: string): SessionEventsIndex | null {
    if (!/^[a-zA-Z0-9_-]+$/.test(sessionId)) return null;
    const eventsPath = path.join(sessionStateRoot(rootDir), sessionId, "events.jsonl");
    if (!existsSync(eventsPath)) return null;

    const stat = statSync(eventsPath);
    let cached = sessionEventsCache.get(eventsPath);
    if (!cached || stat.size < cached.byteOffset) {
        if (sessionEventsCache.size >= MAX_CACHED_SESSIONS) {
            const oldest = [...sessionEventsCache.entries()].sort((a, b) => a[1].lastAccessedMs - b[1].lastAccessedMs)[0];
            if (oldest) sessionEventsCache.delete(oldest[0]);
        }
        cached = {
            eventsPath,
            byteOffset: 0,
            partialLine: "",
            byAgentId: new Map(),
            lastAccessedMs: Date.now(),
        };
        sessionEventsCache.set(eventsPath, cached);
    }
    cached.lastAccessedMs = Date.now();

    const delta = stat.size - cached.byteOffset;
    if (delta <= 0) return cached;

    const fd = openSync(eventsPath, "r");
    try {
        const CHUNK = 4 * 1024 * 1024;
        let offset = cached.byteOffset;
        let carry = cached.partialLine;
        const buf = Buffer.allocUnsafe(Math.min(delta, CHUNK));
        while (offset < stat.size) {
            const n = readSync(fd, buf, 0, Math.min(buf.length, stat.size - offset), offset);
            if (n <= 0) break;
            offset += n;
            const lines = (carry + buf.toString("utf8", 0, n)).split(/\r?\n/);
            carry = lines.pop() ?? "";
            for (const line of lines) if (line) ingestEventLine(cached, line);
        }
        cached.byteOffset = offset;
        cached.partialLine = carry;
    } finally {
        closeSync(fd);
    }
    return cached;
}

/**
 * Locate the Copilot CLI session folder owning `runId` by checking newest session.db files.
 * Cached per runId so repeat reads are O(1).
 */
export function resolveSessionIdForRun(
    runId: string,
    knownSessionId?: string | null,
    rootDir?: string,
    options: { allowDiskScan?: boolean; minMtimeMs?: number } = {},
): string | null {
    if (knownSessionId && /^[a-zA-Z0-9_-]+$/.test(knownSessionId)) {
        const directDb = path.join(sessionStateRoot(rootDir), knownSessionId, "session.db");
        if (existsSync(directDb)) return knownSessionId;
    }
    if (options.allowDiskScan === false) {
        return null;
    }
    const cacheKey = `${rootDir || ""}:${runId}`;
    if (runToSessionCache.has(cacheKey)) {
        return runToSessionCache.get(cacheKey) ?? null;
    }
    const root = sessionStateRoot(rootDir);
    if (!existsSync(root)) return null;

    const minMtimeMs = options.minMtimeMs ?? 0;

    // Sort newest session folders first (most recent 40 covers recent & active runs fast)
    const candidates = readdirSync(root, { withFileTypes: true })
        .filter((d) => d.isDirectory() && /^[a-zA-Z0-9_-]+$/.test(d.name))
        .map((d) => {
            const dbFile = path.join(root, d.name, "session.db");
            try {
                if (!existsSync(dbFile)) return null;
                const mtime = statSync(dbFile).mtimeMs;
                if (minMtimeMs > 0 && mtime < minMtimeMs) return null;
                return { id: d.name, dbFile, mtime };
            } catch {
                return null;
            }
        })
        .filter((x): x is { id: string; dbFile: string; mtime: number } => x !== null)
        .sort((a, b) => b.mtime - a.mtime)
        .slice(0, 40);

    for (const cand of candidates) {
        let db: DatabaseSync | null = null;
        try {
            db = new DatabaseSync(cand.dbFile, { readOnly: true });
            db.exec("PRAGMA busy_timeout = 50;");
            const hasTable = db.prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_runs'").get();
            if (!hasTable) continue;
            const hit = db.prepare("SELECT 1 FROM workflow_runs WHERE run_id = ? OR root_run_id = ? LIMIT 1").get(runId, runId);
            if (hit) {
                runToSessionCache.set(cacheKey, cand.id);
                return cand.id;
            }
        } catch {
            // Skip unreadable or locked session DBs
        } finally {
            try { db?.close(); } catch { /* ignore */ }
        }
    }
    runToSessionCache.set(cacheKey, null);
    return null;
}

interface RawAgentRow {
    agent_id: string;
    label: string;
    agent_type: string;
    status: string;
    requested_model: string | null;
    resolved_model: string | null;
    started_at_ms: number | null;
    completed_at_ms: number | null;
    active_ms: number;
    resolved_reasoning_effort: string | null;
    agent_nano_aiu: number;
}

function queryWorkflowAgents(dbPath: string, runId: string): { agents: RawAgentRow[]; runNanoAiu: number } {
    const db = new DatabaseSync(dbPath, { readOnly: true });
    try {
        db.exec("PRAGMA busy_timeout = 50;");
        const tables = new Set(
            (db.prepare("SELECT name FROM sqlite_master WHERE type='table'").all() as Array<{ name: string }>).map((r) => r.name),
        );
        if (!tables.has("workflow_agents") || !tables.has("workflow_runs")) {
            return { agents: [], runNanoAiu: 0 };
        }
        const hasObs = tables.has("workflow_agent_observability");
        const hasAttr = tables.has("workflow_credit_charge_attribution") && tables.has("workflow_credit_charges");
        const agents = db.prepare(`
            SELECT wa.agent_id, wa.label, wa.agent_type, wa.status, wa.requested_model, wa.resolved_model,
                   wa.started_at_ms, wa.completed_at_ms, wa.active_ms,
                   ${hasObs ? "wao.resolved_reasoning_effort" : "NULL AS resolved_reasoning_effort"},
                   ${hasAttr ? "COALESCE(SUM(wcc.nano_aiu), 0)" : "0"} AS agent_nano_aiu
            FROM workflow_agents wa
            JOIN workflow_runs wr ON wr.run_id = wa.run_id
            ${hasObs ? "LEFT JOIN workflow_agent_observability wao ON wao.run_id = wa.run_id AND wao.agent_id = wa.agent_id" : ""}
            ${hasAttr ? "LEFT JOIN workflow_credit_charge_attribution wcca ON wcca.run_id = wa.run_id AND wcca.agent_id = wa.agent_id LEFT JOIN workflow_credit_charges wcc ON wcc.run_id = wcca.run_id AND wcc.charge_id = wcca.charge_id" : ""}
            WHERE wr.root_run_id = ? OR wr.run_id = ?
            GROUP BY wa.run_id, wa.agent_id
            ORDER BY COALESCE(wa.started_at_ms, 0) ASC, wa.rowid ASC
        `).all(runId, runId) as unknown as RawAgentRow[];

        let runNanoAiu = 0;
        if (tables.has("workflow_credit_charges")) {
            const sumRow = db.prepare(`
                SELECT COALESCE(SUM(wcc.nano_aiu), 0) AS total
                FROM workflow_credit_charges wcc
                JOIN workflow_runs wr ON wr.run_id = wcc.run_id
                WHERE wr.root_run_id = ? OR wr.run_id = ?
            `).get(runId, runId) as { total?: number } | undefined;
            runNanoAiu = Number(sumRow?.total ?? 0);
        }
        return { agents, runNanoAiu };
    } finally {
        db.close();
    }
}

export function readRunUsageSummary(
    runId: string,
    knownSessionId?: string | null,
    rootDir?: string,
    options: { allowDiskScan?: boolean } = {},
): RunUsageSummary {
    const allowScan = options.allowDiskScan ?? false;
    const sessionId = resolveSessionIdForRun(runId, knownSessionId, rootDir, { allowDiskScan: allowScan });
    if (!sessionId) {
        return { sessionId: null, subagentCount: 0, totalCredits: 0, totalActiveMs: 0, models: [] };
    }
    const dbPath = path.join(sessionStateRoot(rootDir), sessionId, "session.db");
    try {
        const { agents, runNanoAiu } = queryWorkflowAgents(dbPath, runId);
        const agentSumNano = agents.reduce((s, a) => s + Number(a.agent_nano_aiu || 0), 0);
        const totalCredits = nanoAiuToCredits(Math.max(runNanoAiu, agentSumNano));
        const totalActiveMs = agents.reduce((s, a) => s + Number(a.active_ms || 0), 0);
        const models = [...new Set(agents.map((a) => a.resolved_model || a.requested_model).filter((m): m is string => Boolean(m)))];
        return { sessionId, subagentCount: agents.length, totalCredits, totalActiveMs, models };
    } catch {
        return { sessionId, subagentCount: 0, totalCredits: 0, totalActiveMs: 0, models: [] };
    }
}

export function readRunTranscript(
    runId: string,
    options: { sessionId?: string | null; agentId?: string; sessionStateRoot?: string } = {},
): RunTranscriptResponse {
    const sessionId = resolveSessionIdForRun(runId, options.sessionId, options.sessionStateRoot);
    if (!sessionId) {
        return { runId, sessionId: null, available: false, agents: [], selectedAgentId: null, transcript: [], totalCredits: 0 };
    }
    const dbPath = path.join(sessionStateRoot(options.sessionStateRoot), sessionId, "session.db");
    if (!existsSync(dbPath)) {
        return { runId, sessionId, available: false, agents: [], selectedAgentId: null, transcript: [], totalCredits: 0 };
    }

    try {
        const { agents: rawAgents, runNanoAiu } = queryWorkflowAgents(dbPath, runId);
        if (rawAgents.length === 0) {
            return { runId, sessionId, available: false, agents: [], selectedAgentId: null, transcript: [], totalCredits: 0 };
        }
        const eventsIdx = updateSessionEventsIndex(sessionId, options.sessionStateRoot);
        const agents: TranscriptAgentSummary[] = rawAgents.map((row) => {
            const bucket = eventsIdx?.byAgentId.get(row.agent_id);
            return {
                agentId: row.agent_id,
                label: row.label,
                agentType: row.agent_type,
                status: row.status,
                model: row.resolved_model || row.requested_model || bucket?.model || null,
                reasoningEffort: row.resolved_reasoning_effort || bucket?.reasoningEffort || null,
                startedAtMs: row.started_at_ms,
                completedAtMs: row.completed_at_ms,
                activeMs: Number(row.active_ms || 0),
                credits: nanoAiuToCredits(Number(row.agent_nano_aiu || 0)),
                messageCount: bucket?.messageCount ?? 0,
                thoughtCount: bucket?.thoughtCount ?? 0,
                toolCallCount: bucket?.toolCallCount ?? 0,
                totalTokens: bucket?.totalTokens ?? 0,
            };
        });

        const selectedAgentId =
            agents.find((a) => a.agentId === options.agentId)?.agentId ??
            agents.find((a) => a.status === "running")?.agentId ??
            agents[0]?.agentId ??
            null;
        const transcript = selectedAgentId ? (eventsIdx?.byAgentId.get(selectedAgentId)?.items ?? []) : [];
        const agentSumCredits = agents.reduce((s, a) => s + a.credits, 0);
        const totalCredits = Math.max(nanoAiuToCredits(runNanoAiu), Math.round(agentSumCredits * 100) / 100);

        return {
            runId,
            sessionId,
            available: true,
            agents,
            selectedAgentId,
            transcript,
            totalCredits,
        };
    } catch {
        return { runId, sessionId, available: false, agents: [], selectedAgentId: null, transcript: [], totalCredits: 0 };
    }
}

export interface WorkflowRunTerminalState {
    status: "completed" | "failed" | "cancelled" | "paused";
    error: string | null;
    completedAtIso: string | null;
}

/**
 * Inspect Copilot's `session.db` `workflow_runs` table for an authoritative terminal/paused status.
 * Used to self-heal stale `"running"` rows in `sf.sqlite` after host timeouts or crashes.
 */
export function readWorkflowRunTerminalState(
    runId: string,
    knownSessionId?: string | null,
    rootDir?: string,
): WorkflowRunTerminalState | null {
    const sessionId = resolveSessionIdForRun(runId, knownSessionId, rootDir, { allowDiskScan: false });
    if (!sessionId) return null;
    const dbPath = path.join(sessionStateRoot(rootDir), sessionId, "session.db");
    if (!existsSync(dbPath)) return null;

    let db: DatabaseSync | null = null;
    try {
        db = new DatabaseSync(dbPath, { readOnly: true });
        db.exec("PRAGMA busy_timeout = 50;");
        const hasTable = db
            .prepare("SELECT 1 FROM sqlite_master WHERE type='table' AND name='workflow_runs'")
            .get();
        if (!hasTable) return null;
        const row = db
            .prepare("SELECT status, error, completed_at_ms FROM workflow_runs WHERE run_id = ?")
            .get(runId) as { status?: string; error?: string | null; completed_at_ms?: number | null } | undefined;
        if (!row?.status) return null;
        const raw = row.status.toLowerCase();
        const completedAtIso = typeof row.completed_at_ms === "number" && row.completed_at_ms > 0
            ? new Date(row.completed_at_ms).toISOString()
            : null;
        if (raw === "error" || raw === "failed" || raw === "timed_out" || raw === "timeout") {
            return { status: "failed", error: row.error ?? `Workflow terminated (${row.status}).`, completedAtIso };
        }
        if (raw === "cancelled" || raw === "canceled" || raw === "aborted") {
            return { status: "cancelled", error: row.error ?? "Workflow cancelled.", completedAtIso };
        }
        if (raw === "completed") {
            return { status: "completed", error: null, completedAtIso };
        }
        if (raw === "paused") {
            return { status: "paused", error: null, completedAtIso: null };
        }
        return null;
    } catch {
        return null;
    } finally {
        try { db?.close(); } catch { /* ignore */ }
    }
}
