// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { mkdirSync, renameSync, writeFileSync } from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";

export type WorkflowKind = "sf-design" | "sf-plan" | "sf-code" | "sf-watch" | "sf-retire";

export type RunStatus = "running" | "paused" | "completed" | "failed" | "cancelled";

export interface RunMetrics {
    durationMs?: number;
    reviewRounds?: number;
    verdict?: string;
    verifyOutcome?: string;
    changedFilesCount?: number;
    pbiCount?: number;
    repairsApplied?: number;
    lineageRunIds?: string[];
}

export interface RunRecord {
    id: string;
    workflow: WorkflowKind;
    status: RunStatus;
    phase: string;
    featureId: string | null;
    pbiId: string | null;
    repo: string | null;
    branch: string | null;
    worktreePath: string | null;
    prUrl: string | null;
    artifactDir: string | null;
    sessionId: string | null;
    summary: string | null;
    error: string | null;
    metrics: RunMetrics | null;
    startedAt: string;
    updatedAt: string;
    finishedAt: string | null;
}

export interface QaMessage {
    id: string;
    scopeKey: string;
    contextKind: string | null;
    contextTitle: string | null;
    question: string;
    answer: string | null;
    status: "running" | "completed" | "failed";
    error: string | null;
    elapsedMs: number | null;
    createdAt: string;
    completedAt: string | null;
}

export interface RunEvent {
    id: number;
    runId: string;
    ts: string;
    phase: string;
    message: string;
}

export interface RunUpsertInput {
    id: string;
    workflow: WorkflowKind;
    status?: RunStatus;
    phase?: string;
    featureId?: string | null;
    pbiId?: string | null;
    repo?: string | null;
    branch?: string | null;
    worktreePath?: string | null;
    prUrl?: string | null;
    artifactDir?: string | null;
    sessionId?: string | null;
    summary?: string | null;
    error?: string | null;
    metrics?: RunMetrics | null;
}

export interface SnapshotExport {
    schemaVersion: 1;
    generatedAt: string;
    runs: RunRecord[];
}

interface RawRunRow {
    id: string;
    workflow: WorkflowKind;
    status: RunStatus;
    phase: string;
    feature_id: string | null;
    pbi_id: string | null;
    repo: string | null;
    branch: string | null;
    worktree_path: string | null;
    pr_url: string | null;
    artifact_dir: string | null;
    session_id: string | null;
    summary: string | null;
    error: string | null;
    metrics_json: string | null;
    started_at: string;
    updated_at: string;
    finished_at: string | null;
}

interface RawQaRow {
    id: string;
    scope_key: string;
    context_kind: string | null;
    context_title: string | null;
    question: string;
    answer: string | null;
    status: "running" | "completed" | "failed";
    error: string | null;
    elapsed_ms: number | null;
    created_at: string;
    completed_at: string | null;
}

export interface PrLifecycleRecord {
    prUrl: string;
    featureId: string | null;
    pbiId: string | null;
    repo: string | null;
    phase: string;
    fingerprint: string;
    lastHandledFingerprint: string | null;
    lastNotifiedPhase: string | null;
    lastNotifiedHeadSha: string | null;
    submoduleSyncedSha: string | null;
    headSha: string | null;
    summary: string | null;
    payload: Record<string, unknown>;
    updatedAt: string;
}

interface RawPrLifecycleRow {
    pr_url: string;
    feature_id: string | null;
    pbi_id: string | null;
    repo: string | null;
    phase: string;
    fingerprint: string;
    last_handled_fingerprint: string | null;
    last_notified_phase: string | null;
    last_notified_head_sha: string | null;
    submodule_synced_sha?: string | null;
    head_sha: string | null;
    summary: string | null;
    payload_json: string;
    updated_at: string;
}

function toPrLifecycleRecord(row: RawPrLifecycleRow): PrLifecycleRecord {
    let payload: Record<string, unknown> = {};
    try {
        const parsed = JSON.parse(row.payload_json) as unknown;
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
            payload = parsed as Record<string, unknown>;
        }
    } catch {
        // keep empty
    }
    return {
        prUrl: row.pr_url,
        featureId: row.feature_id,
        pbiId: row.pbi_id,
        repo: row.repo,
        phase: row.phase,
        fingerprint: row.fingerprint,
        lastHandledFingerprint: row.last_handled_fingerprint,
        lastNotifiedPhase: row.last_notified_phase,
        lastNotifiedHeadSha: row.last_notified_head_sha,
        submoduleSyncedSha: row.submodule_synced_sha ?? null,
        headSha: row.head_sha,
        summary: row.summary,
        payload,
        updatedAt: row.updated_at,
    };
}

interface RawEventRow {
    id: number;
    run_id: string;
    ts: string;
    phase: string;
    message: string;
}

function parseMetrics(raw: string | null | undefined): RunMetrics | null {
    if (!raw) return null;
    try {
        const parsed = JSON.parse(raw) as unknown;
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
            return parsed as RunMetrics;
        }
    } catch {
        // ignore
    }
    return null;
}

function toRunRecord(row: RawRunRow): RunRecord {
    return {
        id: row.id,
        workflow: row.workflow,
        status: row.status,
        phase: row.phase,
        featureId: row.feature_id,
        pbiId: row.pbi_id,
        repo: row.repo,
        branch: row.branch,
        worktreePath: row.worktree_path,
        prUrl: row.pr_url,
        artifactDir: row.artifact_dir,
        sessionId: row.session_id ?? null,
        summary: row.summary,
        error: row.error,
        metrics: parseMetrics(row.metrics_json),
        startedAt: row.started_at,
        updatedAt: row.updated_at,
        finishedAt: row.finished_at,
    };
}

function toQaMessage(row: RawQaRow): QaMessage {
    return {
        id: row.id,
        scopeKey: row.scope_key,
        contextKind: row.context_kind,
        contextTitle: row.context_title,
        question: row.question,
        answer: row.answer,
        status: row.status,
        error: row.error,
        elapsedMs: row.elapsed_ms,
        createdAt: row.created_at,
        completedAt: row.completed_at,
    };
}

function isTerminal(status: RunStatus): boolean {
    return status === "completed" || status === "failed" || status === "cancelled";
}

/**
 * Single local SQLite run-index for Software Factory v2.
 * External systems (ADO, Git, GitHub/GHE) remain the source of truth;
 * this database tracks local workflow runs, phases, links, and events for
 * the CLI and Team Dashboard.
 */
export class RunStore {
    readonly dbPath: string;
    private readonly db: DatabaseSync;

    constructor(dbPath: string) {
        this.dbPath = dbPath;
        if (dbPath !== ":memory:") {
            mkdirSync(path.dirname(dbPath), { recursive: true });
        }
        this.db = new DatabaseSync(dbPath);
        this.db.exec("PRAGMA journal_mode = WAL;");
        this.db.exec("PRAGMA busy_timeout = 5000;");
        this.db.exec(`
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY,
                workflow TEXT NOT NULL,
                status TEXT NOT NULL,
                phase TEXT NOT NULL DEFAULT '',
                feature_id TEXT,
                pbi_id TEXT,
                repo TEXT,
                branch TEXT,
                worktree_path TEXT,
                pr_url TEXT,
                artifact_dir TEXT,
                session_id TEXT,
                summary TEXT,
                error TEXT,
                metrics_json TEXT,
                started_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                finished_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_runs_updated ON runs(updated_at DESC);
            CREATE INDEX IF NOT EXISTS idx_runs_feature ON runs(feature_id);
            CREATE INDEX IF NOT EXISTS idx_runs_pbi ON runs(pbi_id);

            CREATE TABLE IF NOT EXISTS run_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                ts TEXT NOT NULL,
                phase TEXT NOT NULL,
                message TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_run_events_run ON run_events(run_id, id);

            CREATE TABLE IF NOT EXISTS qa_messages (
                id TEXT PRIMARY KEY,
                scope_key TEXT NOT NULL,
                context_kind TEXT,
                context_title TEXT,
                question TEXT NOT NULL,
                answer TEXT,
                status TEXT NOT NULL,
                error TEXT,
                elapsed_ms INTEGER,
                created_at TEXT NOT NULL,
                completed_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_qa_scope ON qa_messages(scope_key, created_at ASC);

            CREATE TABLE IF NOT EXISTS feature_cache (
                feature_id INTEGER PRIMARY KEY,
                pinned INTEGER NOT NULL DEFAULT 0,
                payload_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pr_lifecycle (
                pr_url TEXT PRIMARY KEY,
                feature_id TEXT,
                pbi_id TEXT,
                repo TEXT,
                phase TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                last_handled_fingerprint TEXT,
                last_notified_phase TEXT,
                last_notified_head_sha TEXT,
                head_sha TEXT,
                summary TEXT,
                payload_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_pr_lifecycle_feature ON pr_lifecycle(feature_id, updated_at DESC);

            CREATE TABLE IF NOT EXISTS feature_prefs (
                feature_id TEXT PRIMARY KEY,
                stack_mode INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );
        `);

        // Migrate existing sf.sqlite databases cleanly.
        const cols = this.db.prepare("PRAGMA table_info(runs)").all() as Array<{ name: string }>;
        if (!cols.some((c) => c.name === "metrics_json")) {
            this.db.exec("ALTER TABLE runs ADD COLUMN metrics_json TEXT;");
        }
        if (!cols.some((c) => c.name === "session_id")) {
            this.db.exec("ALTER TABLE runs ADD COLUMN session_id TEXT;");
        }
        const lcCols = this.db.prepare("PRAGMA table_info(pr_lifecycle)").all() as Array<{ name: string }>;
        if (!lcCols.some((c) => c.name === "submodule_synced_sha")) {
            this.db.exec("ALTER TABLE pr_lifecycle ADD COLUMN submodule_synced_sha TEXT;");
        }
    }

    upsertRun(input: RunUpsertInput): RunRecord {
        const now = new Date().toISOString();
        const existing = this.getRun(input.id);
        const status: RunStatus = input.status ?? existing?.status ?? "running";
        const finishedAt = isTerminal(status) ? (existing?.finishedAt ?? now) : null;
        const mergedMetrics: RunMetrics | null = input.metrics !== undefined
            ? (input.metrics ? { ...(existing?.metrics ?? {}), ...input.metrics } : null)
            : (existing?.metrics ?? null);
        const metricsJson = mergedMetrics ? JSON.stringify(mergedMetrics) : null;

        if (!existing) {
            this.db.prepare(`
                INSERT INTO runs (
                    id, workflow, status, phase, feature_id, pbi_id, repo,
                    branch, worktree_path, pr_url, artifact_dir, session_id, summary, error, metrics_json,
                    started_at, updated_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            `).run(
                input.id,
                input.workflow,
                status,
                input.phase ?? "Starting",
                input.featureId ?? null,
                input.pbiId ?? null,
                input.repo ?? null,
                input.branch ?? null,
                input.worktreePath ?? null,
                input.prUrl ?? null,
                input.artifactDir ?? null,
                input.sessionId ?? null,
                input.summary ?? null,
                input.error ?? null,
                metricsJson,
                now,
                now,
                finishedAt,
            );
        } else {
            this.db.prepare(`
                UPDATE runs SET
                    status = ?,
                    phase = ?,
                    feature_id = ?,
                    pbi_id = ?,
                    repo = ?,
                    branch = ?,
                    worktree_path = ?,
                    pr_url = ?,
                    artifact_dir = ?,
                    session_id = ?,
                    summary = ?,
                    error = ?,
                    metrics_json = ?,
                    updated_at = ?,
                    finished_at = ?
                WHERE id = ?
            `).run(
                status,
                input.phase ?? existing.phase,
                input.featureId !== undefined ? input.featureId : existing.featureId,
                input.pbiId !== undefined ? input.pbiId : existing.pbiId,
                input.repo !== undefined ? input.repo : existing.repo,
                input.branch !== undefined ? input.branch : existing.branch,
                input.worktreePath !== undefined ? input.worktreePath : existing.worktreePath,
                input.prUrl !== undefined ? input.prUrl : existing.prUrl,
                input.artifactDir !== undefined ? input.artifactDir : existing.artifactDir,
                input.sessionId !== undefined ? input.sessionId : existing.sessionId,
                input.summary !== undefined ? input.summary : existing.summary,
                input.error !== undefined ? input.error : existing.error,
                metricsJson,
                now,
                finishedAt,
                input.id,
            );
        }
        return this.getRun(input.id)!;
    }

    appendEvent(runId: string, phase: string, message: string): void {
        const now = new Date().toISOString();
        this.db.prepare(
            "INSERT INTO run_events (run_id, ts, phase, message) VALUES (?, ?, ?, ?)",
        ).run(runId, now, phase, message);
        this.db.prepare("UPDATE runs SET phase = ?, updated_at = ? WHERE id = ?").run(phase, now, runId);
    }

    getRun(id: string): RunRecord | null {
        const row = this.db.prepare("SELECT * FROM runs WHERE id = ?").get(id) as RawRunRow | undefined;
        return row ? toRunRecord(row) : null;
    }

    listRuns(options: { limit?: number; workflow?: WorkflowKind; status?: RunStatus; featureId?: string } = {}): RunRecord[] {
        const clauses: string[] = [];
        const params: (string | number)[] = [];
        if (options.workflow) {
            clauses.push("workflow = ?");
            params.push(options.workflow);
        }
        if (options.status) {
            clauses.push("status = ?");
            params.push(options.status);
        }
        if (options.featureId) {
            clauses.push("feature_id = ?");
            params.push(options.featureId);
        }
        const where = clauses.length > 0 ? `WHERE ${clauses.join(" AND ")}` : "";
        const limit = Math.max(1, Math.min(options.limit ?? 50, 500));
        params.push(limit);
        const rows = this.db.prepare(
            `SELECT * FROM runs ${where} ORDER BY updated_at DESC LIMIT ?`,
        ).all(...params) as unknown as RawRunRow[];
        return rows.map(toRunRecord);
    }

    listEvents(runId: string, limit = 100): RunEvent[] {
        const bounded = Math.max(1, Math.min(limit, 1000));
        const rows = this.db.prepare(
            "SELECT id, run_id, ts, phase, message FROM run_events WHERE run_id = ? ORDER BY id ASC LIMIT ?",
        ).all(runId, bounded) as unknown as RawEventRow[];
        return rows.map((row) => ({
            id: row.id,
            runId: row.run_id,
            ts: row.ts,
            phase: row.phase,
            message: row.message,
        }));
    }

    /** Export a compact, versioned JSON snapshot atomically (for Team Dashboard / CLI / external readers). */
    exportSnapshot(targetPath: string, limit = 100): SnapshotExport {
        const payload: SnapshotExport = {
            schemaVersion: 1,
            generatedAt: new Date().toISOString(),
            runs: this.listRuns({ limit }),
        };
        mkdirSync(path.dirname(targetPath), { recursive: true });
        const tmpPath = `${targetPath}.${process.pid}.tmp`;
        writeFileSync(tmpPath, JSON.stringify(payload, null, 2) + "\n", "utf8");
        renameSync(tmpPath, targetPath);
        return payload;
    }

    createQaMessage(input: {
        id: string;
        scopeKey: string;
        contextKind?: string | null;
        contextTitle?: string | null;
        question: string;
    }): QaMessage {
        const now = new Date().toISOString();
        this.db.prepare(`
            INSERT INTO qa_messages (
                id, scope_key, context_kind, context_title, question,
                answer, status, error, elapsed_ms, created_at, completed_at
            ) VALUES (?, ?, ?, ?, ?, NULL, 'running', NULL, NULL, ?, NULL)
        `).run(
            input.id,
            input.scopeKey,
            input.contextKind ?? null,
            input.contextTitle ?? null,
            input.question,
            now,
        );
        return this.getQaMessage(input.id)!;
    }

    completeQaMessage(
        id: string,
        outcome: { status: "completed" | "failed"; answer?: string | null; error?: string | null; elapsedMs?: number | null },
    ): QaMessage | null {
        const now = new Date().toISOString();
        this.db.prepare(`
            UPDATE qa_messages
            SET status = ?, answer = ?, error = ?, elapsed_ms = ?, completed_at = ?
            WHERE id = ?
        `).run(
            outcome.status,
            outcome.answer ?? null,
            outcome.error ?? null,
            outcome.elapsedMs ?? null,
            now,
            id,
        );
        return this.getQaMessage(id);
    }

    getQaMessage(id: string): QaMessage | null {
        const row = this.db.prepare("SELECT * FROM qa_messages WHERE id = ?").get(id) as RawQaRow | undefined;
        return row ? toQaMessage(row) : null;
    }

    listQaMessages(scopeKey: string, limit = 50): QaMessage[] {
        const bounded = Math.max(1, Math.min(limit, 200));
        // Select the newest bounded window, then return it in chronological order.
        const rows = this.db.prepare(`
            SELECT * FROM (
                SELECT rowid AS _rid, * FROM qa_messages
                WHERE scope_key = ?
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
            )
            ORDER BY created_at ASC, _rid ASC
        `).all(scopeKey, bounded) as unknown as RawQaRow[];
        return rows.map(toQaMessage);
    }

    clearQaMessages(scopeKey: string): void {
        this.db.prepare("DELETE FROM qa_messages WHERE scope_key = ?").run(scopeKey);
    }

    saveCachedFeatures(features: readonly { featureId: number }[], pinnedIds: ReadonlySet<number> = new Set()): void {
        const now = new Date().toISOString();
        const stmt = this.db.prepare(`
            INSERT INTO feature_cache (feature_id, pinned, payload_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(feature_id) DO UPDATE SET
                pinned = MAX(feature_cache.pinned, excluded.pinned),
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
        `);
        for (const f of features) {
            stmt.run(f.featureId, pinnedIds.has(f.featureId) ? 1 : 0, JSON.stringify(f), now);
        }
    }

    saveCachedFeature(feature: { featureId: number }, pinned = false): void {
        const now = new Date().toISOString();
        this.db.prepare(`
            INSERT INTO feature_cache (feature_id, pinned, payload_json, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(feature_id) DO UPDATE SET
                pinned = MAX(feature_cache.pinned, excluded.pinned),
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
        `).run(feature.featureId, pinned ? 1 : 0, JSON.stringify(feature), now);
    }

    listCachedFeatures<T = unknown>(limit = 30): { features: T[]; newestUpdatedAt: string | null } {
        const bounded = Math.max(1, Math.min(limit, 100));
        const rows = this.db.prepare(
            "SELECT payload_json, updated_at FROM feature_cache ORDER BY feature_id DESC LIMIT ?",
        ).all(bounded) as Array<{ payload_json: string; updated_at: string }>;
        const features: T[] = [];
        let newestUpdatedAt: string | null = null;
        for (const row of rows) {
            if (!newestUpdatedAt || row.updated_at > newestUpdatedAt) newestUpdatedAt = row.updated_at;
            try {
                features.push(JSON.parse(row.payload_json) as T);
            } catch {
                // Skip malformed cache entry
            }
        }
        return { features, newestUpdatedAt };
    }

    listPinnedFeatureIds(): number[] {
        const rows = this.db.prepare("SELECT feature_id FROM feature_cache WHERE pinned = 1").all() as Array<{ feature_id: number }>;
        return rows.map((r) => r.feature_id);
    }

    getPrLifecycle(prUrl: string): PrLifecycleRecord | null {
        const row = this.db.prepare("SELECT * FROM pr_lifecycle WHERE pr_url = ?").get(prUrl) as RawPrLifecycleRow | undefined;
        return row ? toPrLifecycleRecord(row) : null;
    }

    listPrLifecycles(featureId?: string | number | null, limit = 100): PrLifecycleRecord[] {
        const bounded = Math.max(1, Math.min(limit, 250));
        if (featureId !== undefined && featureId !== null && String(featureId).trim()) {
            const rows = this.db.prepare(
                "SELECT * FROM pr_lifecycle WHERE feature_id = ? ORDER BY updated_at DESC LIMIT ?",
            ).all(String(featureId).trim(), bounded) as unknown as RawPrLifecycleRow[];
            return rows.map(toPrLifecycleRecord);
        }
        const rows = this.db.prepare(
            "SELECT * FROM pr_lifecycle ORDER BY updated_at DESC LIMIT ?",
        ).all(bounded) as unknown as RawPrLifecycleRow[];
        return rows.map(toPrLifecycleRecord);
    }

    upsertPrLifecycle(input: {
        prUrl: string;
        featureId?: string | null;
        pbiId?: string | null;
        repo?: string | null;
        phase: string;
        fingerprint: string;
        headSha?: string | null;
        summary?: string | null;
        payload: Record<string, unknown>;
    }): PrLifecycleRecord {
        const now = new Date().toISOString();
        const existing = this.getPrLifecycle(input.prUrl);
        this.db.prepare(`
            INSERT INTO pr_lifecycle (
                pr_url, feature_id, pbi_id, repo, phase, fingerprint,
                last_handled_fingerprint, last_notified_phase, last_notified_head_sha,
                head_sha, summary, payload_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(pr_url) DO UPDATE SET
                feature_id = COALESCE(excluded.feature_id, pr_lifecycle.feature_id),
                pbi_id = COALESCE(excluded.pbi_id, pr_lifecycle.pbi_id),
                repo = COALESCE(excluded.repo, pr_lifecycle.repo),
                phase = excluded.phase,
                fingerprint = excluded.fingerprint,
                head_sha = excluded.head_sha,
                summary = excluded.summary,
                payload_json = excluded.payload_json,
                updated_at = excluded.updated_at
        `).run(
            input.prUrl,
            input.featureId ?? existing?.featureId ?? null,
            input.pbiId ?? existing?.pbiId ?? null,
            input.repo ?? existing?.repo ?? null,
            input.phase,
            input.fingerprint,
            existing?.lastHandledFingerprint ?? null,
            existing?.lastNotifiedPhase ?? null,
            existing?.lastNotifiedHeadSha ?? null,
            input.headSha ?? null,
            input.summary ?? null,
            JSON.stringify(input.payload),
            now,
        );
        return this.getPrLifecycle(input.prUrl)!;
    }

    markPrLifecycleHandled(prUrl: string, fingerprint?: string): void {
        const existing = this.getPrLifecycle(prUrl);
        if (!existing) return;
        const fp = fingerprint || existing.fingerprint;
        this.db.prepare(
            "UPDATE pr_lifecycle SET last_handled_fingerprint = ?, updated_at = ? WHERE pr_url = ?",
        ).run(fp, new Date().toISOString(), prUrl);
    }

    markPrLifecycleNotified(prUrl: string, phase: string, headSha?: string | null): void {
        this.db.prepare(
            "UPDATE pr_lifecycle SET last_notified_phase = ?, last_notified_head_sha = ?, updated_at = ? WHERE pr_url = ?",
        ).run(phase, headSha ?? null, new Date().toISOString(), prUrl);
    }

    markPrSubmoduleSynced(prUrl: string, syncedSha: string): void {
        const now = new Date().toISOString();
        const existing = this.getPrLifecycle(prUrl);
        if (existing) {
            this.db.prepare(
                "UPDATE pr_lifecycle SET submodule_synced_sha = ?, updated_at = ? WHERE pr_url = ?",
            ).run(syncedSha, now, prUrl);
        } else {
            this.db.prepare(`
                INSERT INTO pr_lifecycle (pr_url, phase, fingerprint, submodule_synced_sha, payload_json, updated_at)
                VALUES (?, 'awaiting-approval', ?, ?, '{}', ?)
            `).run(prUrl, syncedSha.slice(0, 16), syncedSha, now);
        }
    }

    getFeatureStackMode(featureId: string | number): boolean {
        const row = this.db
            .prepare("SELECT stack_mode FROM feature_prefs WHERE feature_id = ?")
            .get(String(featureId).trim()) as { stack_mode?: number } | undefined;
        return Boolean(row?.stack_mode);
    }

    setFeatureStackMode(featureId: string | number, enabled: boolean): void {
        const now = new Date().toISOString();
        this.db.prepare(`
            INSERT INTO feature_prefs (feature_id, stack_mode, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(feature_id) DO UPDATE SET
                stack_mode = excluded.stack_mode,
                updated_at = excluded.updated_at
        `).run(String(featureId).trim(), enabled ? 1 : 0, now);
    }

    close(): void {
        this.db.close();
    }
}
