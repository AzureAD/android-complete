// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { mkdirSync, renameSync, writeFileSync } from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";

export type WorkflowKind = "sf-design" | "sf-plan" | "sf-code" | "sf-watch";

export type RunStatus = "running" | "paused" | "completed" | "failed" | "cancelled";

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
    summary: string | null;
    error: string | null;
    startedAt: string;
    updatedAt: string;
    finishedAt: string | null;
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
    summary?: string | null;
    error?: string | null;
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
    summary: string | null;
    error: string | null;
    started_at: string;
    updated_at: string;
    finished_at: string | null;
}

interface RawEventRow {
    id: number;
    run_id: string;
    ts: string;
    phase: string;
    message: string;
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
        summary: row.summary,
        error: row.error,
        startedAt: row.started_at,
        updatedAt: row.updated_at,
        finishedAt: row.finished_at,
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
                summary TEXT,
                error TEXT,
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
        `);
    }

    upsertRun(input: RunUpsertInput): RunRecord {
        const now = new Date().toISOString();
        const existing = this.getRun(input.id);
        const status: RunStatus = input.status ?? existing?.status ?? "running";
        const finishedAt = isTerminal(status) ? (existing?.finishedAt ?? now) : null;

        if (!existing) {
            this.db.prepare(`
                INSERT INTO runs (
                    id, workflow, status, phase, feature_id, pbi_id, repo,
                    branch, worktree_path, pr_url, artifact_dir, summary, error,
                    started_at, updated_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                input.summary ?? null,
                input.error ?? null,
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
                    summary = ?,
                    error = ?,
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
                input.summary !== undefined ? input.summary : existing.summary,
                input.error !== undefined ? input.error : existing.error,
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

    close(): void {
        this.db.close();
    }
}
