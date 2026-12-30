// Copyright (c) Microsoft Corporation. All rights reserved.

import { createHash, randomUUID } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync, existsSync } from "node:fs";
import path from "node:path";
import type { DatabaseSync } from "node:sqlite";
import { FactoryError, type Actor } from "./contracts.ts";
import { runImmediateTransaction, runWithSqliteRetry, type Registry } from "./registry.ts";
import { currentChatProgress, featureActivity } from "./progress.ts";
import {
    analysisConfiguration, jsonValue, parseConfiguration, sharedConfiguration, sourceRepositories, type Artifact, type Configuration, type ConfigRevision,
    type Execution, type ExecutionTraceEntry, type FactoryFeature, type FactoryState, type Json,
} from "./lifecycle-contracts.ts";

export const hash = (value: unknown) => createHash("sha256").update(JSON.stringify(value)).digest("hex");
export const now = () => new Date().toISOString();
export const blankState = (): FactoryState => ({
    version: 2, artifacts: [], decisions: [], feedback: [], operations: [], executions: [], events: [],
    completed: null, cancelled: false, schedule: null, controls: [], prBindings: [], waivers: [], progress: [],
});

export function lifecycleSchema(db: DatabaseSync): void {
    db.exec(`
        CREATE TABLE IF NOT EXISTS factory_state (
            feature_id TEXT PRIMARY KEY REFERENCES features(id), version INTEGER NOT NULL, content_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS factory_configuration (
            id TEXT NOT NULL, project_id TEXT NOT NULL REFERENCES projects(id),
            hash TEXT NOT NULL, content_json TEXT NOT NULL, actor_json TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY (project_id, id)
        );
        CREATE TABLE IF NOT EXISTS factory_resident_owner (
            session_id TEXT PRIMARY KEY, token TEXT NOT NULL, heartbeat INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS factory_local_configuration (
            project_id TEXT PRIMARY KEY, configuration_id TEXT NOT NULL, mappings_json TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS factory_local_repo_bindings (
            project_id TEXT NOT NULL, hostname TEXT NOT NULL, slug TEXT NOT NULL,
            alias TEXT NOT NULL DEFAULT '',
            local_path TEXT NOT NULL, account TEXT NOT NULL, updated_at TEXT NOT NULL,
            PRIMARY KEY (project_id, hostname, slug, alias)
        );
        CREATE TABLE IF NOT EXISTS factory_pending_reviews (
            id TEXT PRIMARY KEY, session_id TEXT NOT NULL, scope_hash TEXT NOT NULL, command_json TEXT NOT NULL, created_at TEXT NOT NULL
        );
    `);
    const bindingColumns = db.prepare("PRAGMA table_info(factory_local_repo_bindings)").all() as Array<{ name?: unknown }>;
    if (!bindingColumns.some((col) => col.name === "alias")) {
        db.exec(`
            ALTER TABLE factory_local_repo_bindings RENAME TO factory_local_repo_bindings_legacy;
            CREATE TABLE factory_local_repo_bindings (
                project_id TEXT NOT NULL, hostname TEXT NOT NULL, slug TEXT NOT NULL,
                alias TEXT NOT NULL DEFAULT '',
                local_path TEXT NOT NULL, account TEXT NOT NULL, updated_at TEXT NOT NULL,
                PRIMARY KEY (project_id, hostname, slug, alias)
            );
            INSERT OR IGNORE INTO factory_local_repo_bindings (project_id, hostname, slug, alias, local_path, account, updated_at)
                SELECT project_id, hostname, slug, '', local_path, account, updated_at FROM factory_local_repo_bindings_legacy;
            DROP TABLE factory_local_repo_bindings_legacy;
        `);
    }
    const configColumns = db.prepare("PRAGMA table_info(factory_configuration)").all() as Array<{ name?: unknown; pk?: unknown }>;
    const projectPk = configColumns.find((col) => col.name === "project_id")?.pk;
    if (typeof projectPk !== "number" || projectPk === 0) {
        db.exec(`
            DROP TRIGGER IF EXISTS factory_configuration_immutable_update;
            DROP TRIGGER IF EXISTS factory_configuration_immutable_delete;
            ALTER TABLE factory_configuration RENAME TO factory_configuration_legacy;
            CREATE TABLE factory_configuration (
                id TEXT NOT NULL, project_id TEXT NOT NULL REFERENCES projects(id),
                hash TEXT NOT NULL, content_json TEXT NOT NULL, actor_json TEXT NOT NULL, created_at TEXT NOT NULL,
                PRIMARY KEY (project_id, id)
            );
            INSERT OR IGNORE INTO factory_configuration (id, project_id, hash, content_json, actor_json, created_at)
                SELECT id, project_id, hash, content_json, actor_json, created_at FROM factory_configuration_legacy;
            INSERT OR IGNORE INTO factory_configuration (id, project_id, hash, content_json, actor_json, created_at)
                SELECT fc.id, lc.project_id, fc.hash, lc.mappings_json, fc.actor_json, fc.created_at
                FROM factory_local_configuration lc
                JOIN factory_configuration_legacy fc ON fc.id = lc.configuration_id
                JOIN projects p ON p.id = lc.project_id;
            DROP TABLE factory_configuration_legacy;
        `);
    }
    db.exec(`
        CREATE TRIGGER IF NOT EXISTS factory_configuration_immutable_update
            BEFORE UPDATE ON factory_configuration BEGIN SELECT RAISE(ABORT, 'Immutable configuration history'); END;
        CREATE TRIGGER IF NOT EXISTS factory_configuration_immutable_delete
            BEFORE DELETE ON factory_configuration BEGIN SELECT RAISE(ABORT, 'Immutable configuration history'); END;
    `);
}

export type LifecycleChangeEvent = { kind: string; featureId?: string };

export class LifecycleStore {
    readonly registry: Registry;
    private readonly listeners = new Set<(event: LifecycleChangeEvent) => void>();
    constructor(registry: Registry) { this.registry = registry; }

    onChange(listener: (event: LifecycleChangeEvent) => void): () => void {
        this.listeners.add(listener);
        return () => { this.listeners.delete(listener); };
    }

    private emit(event: LifecycleChangeEvent): void {
        for (const listener of this.listeners) {
            try { listener(event); } catch { /* Listener errors must never disrupt storage commits */ }
        }
    }

    heartbeat(sessionId: string, token: string): void {
        const result = runWithSqliteRetry(() => this.registry.connection.prepare(`INSERT INTO factory_resident_owner VALUES (?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET token=excluded.token, heartbeat=excluded.heartbeat
            WHERE token=excluded.token OR heartbeat < ?`).run(sessionId, token, Date.now(), Date.now() - 15_000));
        if (!result.changes) throw new FactoryError("session_owner_exists", "Another resident controller owns this chat session.", 409);
    }

    releaseOwner(sessionId: string, token: string): void {
        runWithSqliteRetry(() => {
            this.registry.connection.prepare("DELETE FROM factory_resident_owner WHERE session_id=? AND token=?").run(sessionId, token);
        });
    }

    ownerOnline(sessionId: string): boolean {
        return !!this.registry.connection.prepare("SELECT 1 FROM factory_resident_owner WHERE session_id=? AND heartbeat>=?")
            .get(sessionId, Date.now() - 15_000);
    }

    ownsSession(sessionId: string, token: string): boolean {
        return !!this.registry.connection.prepare("SELECT 1 FROM factory_resident_owner WHERE session_id=? AND token=? AND heartbeat>=?")
            .get(sessionId, token, Date.now() - 15_000);
    }

    saveReview(id: string, sessionId: string, scopeHash: string, command: Record<string, unknown>): void {
        runWithSqliteRetry(() => {
            this.registry.connection.prepare(
                "INSERT OR REPLACE INTO factory_pending_reviews (id, session_id, scope_hash, command_json, created_at) VALUES (?, ?, ?, ?, ?)",
            ).run(id, sessionId, scopeHash, JSON.stringify(command), now());
        });
    }

    consumeReview(id: string, sessionId: string): { command: Record<string, unknown>; scopeHash: string; sessionId: string } | null {
        const db = this.registry.connection;
        return runImmediateTransaction(db, () => {
            const row = db.prepare("SELECT session_id, scope_hash, command_json FROM factory_pending_reviews WHERE id = ?").get(id);
            if (!row || row.session_id !== sessionId || typeof row.scope_hash !== "string" || typeof row.command_json !== "string") {
                return null;
            }
            db.prepare("DELETE FROM factory_pending_reviews WHERE id = ? AND session_id = ?").run(id, sessionId);
            const parsed = JSON.parse(row.command_json);
            if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
            return { command: parsed as Record<string, unknown>, scopeHash: row.scope_hash, sessionId };
        });
    }

    state(featureId: string): FactoryState {
        this.registry.get(featureId);
        const row = this.registry.connection.prepare("SELECT content_json FROM factory_state WHERE feature_id = ?").get(featureId);
        if (!row) return blankState();
        if (typeof row.content_json !== "string") throw new FactoryError("storage_corrupt", "Invalid lifecycle record.", 500);
        const value: unknown = JSON.parse(row.content_json);
        if (!value || typeof value !== "object" || !("version" in value) || (value.version !== 1 && value.version !== 2) ||
            !["artifacts", "decisions", "feedback", "operations", "executions", "events"].every((key) => key in value && Array.isArray(Reflect.get(value, key)))) {
            throw new FactoryError("storage_corrupt", "Unsupported or corrupt lifecycle data; restore from a backup.", 500);
        }
        const state = value as FactoryState;
        state.version = 2;
        state.schedule ??= null;
        state.controls ??= [];
        state.prBindings ??= [];
        state.waivers ??= [];
        state.progress ??= [];
        return state;
    }

    change<T>(featureId: string, action: (state: FactoryState) => T, options: { localOnly?: boolean } = {}): T {
        const db = this.registry.connection;
        const result = runImmediateTransaction(db, () => {
            const state = this.state(featureId);
            const value = action(state);
            db.prepare(`INSERT INTO factory_state VALUES (?, 1, ?)
                ON CONFLICT(feature_id) DO UPDATE SET version = version + 1, content_json = excluded.content_json`)
                .run(featureId, JSON.stringify(state));
            if (!options.localOnly) db.prepare("UPDATE features SET updated_at = ? WHERE id = ?").run(now(), featureId);
            return value;
        });
        this.emit({ kind: options.localOnly ? "execution_updated" : "state_changed", featureId });
        return result;
    }

    saveLocalRepoBindings(config: Configuration, updatedAt = now(), options?: { overwrite?: boolean }): void {
        const db = this.registry.connection;
        const overwrite = options?.overwrite !== false;
        const statement = overwrite
            ? db.prepare(`
                INSERT INTO factory_local_repo_bindings (project_id, hostname, slug, alias, local_path, account, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id, hostname, slug, alias) DO UPDATE SET
                    local_path = excluded.local_path,
                    account = excluded.account,
                    updated_at = excluded.updated_at
            `)
            : db.prepare(`
                INSERT INTO factory_local_repo_bindings (project_id, hostname, slug, alias, local_path, account, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id, hostname, slug, alias) DO NOTHING
            `);
        runWithSqliteRetry(() => {
            for (const [alias, repo] of Object.entries(sourceRepositories(config))) {
                statement.run(
                    this.registry.project.id,
                    repo.hostname,
                    repo.slug,
                    alias,
                    repo.localPath,
                    repo.provider === "github" ? repo.account : "",
                    updatedAt,
                );
            }
        });
    }

    configuration(id?: string): ConfigRevision | null {
        const projectIds = this.registry.projectIds;
        const placeholders = projectIds.map(() => "?").join(", ");
        const mapping = this.registry.connection.prepare("SELECT configuration_id, mappings_json FROM factory_local_configuration WHERE project_id=?").get(this.registry.project.id)
            || (projectIds.length > 1
                ? this.registry.connection.prepare(`SELECT configuration_id, mappings_json FROM factory_local_configuration WHERE project_id IN (${placeholders}) ORDER BY rowid DESC LIMIT 1`).get(...projectIds)
                : undefined);
        id ||= typeof mapping?.configuration_id === "string" ? mapping.configuration_id : undefined;
        const row = id
            ? (this.registry.connection.prepare("SELECT * FROM factory_configuration WHERE project_id = ? AND id = ?").get(this.registry.project.id, id)
                || (projectIds.length > 1
                    ? this.registry.connection.prepare(`SELECT * FROM factory_configuration WHERE project_id IN (${placeholders}) AND id = ? ORDER BY rowid DESC LIMIT 1`).get(...projectIds, id)
                    : undefined))
            : (this.registry.connection.prepare("SELECT * FROM factory_configuration WHERE project_id = ? ORDER BY rowid DESC LIMIT 1").get(this.registry.project.id)
                || (projectIds.length > 1
                    ? this.registry.connection.prepare(`SELECT * FROM factory_configuration WHERE project_id IN (${placeholders}) ORDER BY rowid DESC LIMIT 1`).get(...projectIds)
                    : undefined));
        if (!row) return null;
        if (![row.id, row.hash, row.content_json, row.created_at].every((value) => typeof value === "string")) {
            throw new FactoryError("storage_corrupt", "Invalid configuration record.", 500);
        }
        const value = parseConfiguration(JSON.parse(String(row.content_json)));
        const bindingRows = this.registry.connection.prepare(
            `SELECT hostname, slug, alias, local_path, account FROM factory_local_repo_bindings
             WHERE project_id IN (${placeholders})
             ORDER BY CASE WHEN project_id = ? THEN 0 ELSE 1 END, updated_at DESC`,
        ).all(...projectIds, this.registry.project.id) as Array<{ hostname?: unknown; slug?: unknown; alias?: unknown; local_path?: unknown; account?: unknown }>;
        const bindingsByAlias = new Map<string, { localPath: string; account: string }>();
        const bindingsBySlug = new Map<string, { localPath: string; account: string }>();
        for (const item of bindingRows) {
            if (typeof item.hostname !== "string" || typeof item.slug !== "string" || typeof item.local_path !== "string" || typeof item.account !== "string") continue;
            const alias = typeof item.alias === "string" ? item.alias : "";
            const entry = { localPath: item.local_path, account: item.account };
            if (alias) {
                const aliasKey = `${item.hostname}\0${item.slug}\0${alias}`;
                if (!bindingsByAlias.has(aliasKey)) bindingsByAlias.set(aliasKey, entry);
            }
            const slugKey = `${item.hostname}\0${item.slug}`;
            if (!bindingsBySlug.has(slugKey)) bindingsBySlug.set(slugKey, entry);
        }
        const legacyByAlias = new Map<string, { localPath: string; account: string }>();
        const legacyBySlug = new Map<string, { localPath: string; account: string }>();
        if (typeof mapping?.mappings_json === "string") {
            const local = parseConfiguration(JSON.parse(mapping.mappings_json));
            for (const [alias, match] of Object.entries(sourceRepositories(local))) {
                const entry = { localPath: match.localPath, account: match.account };
                const aliasKey = `${match.hostname}\0${match.slug}\0${alias}`;
                if (!legacyByAlias.has(aliasKey)) legacyByAlias.set(aliasKey, entry);
                const slugKey = `${match.hostname}\0${match.slug}`;
                if (!legacyBySlug.has(slugKey)) legacyBySlug.set(slugKey, entry);
            }
        }
        for (const [alias, repo] of Object.entries(sourceRepositories(value))) {
            const aliasKey = `${repo.hostname}\0${repo.slug}\0${alias}`;
            const slugKey = `${repo.hostname}\0${repo.slug}`;
            const binding = bindingsByAlias.get(aliasKey) || bindingsBySlug.get(slugKey) || legacyByAlias.get(aliasKey) || legacyBySlug.get(slugKey);
            if (binding) {
                repo.localPath = binding.localPath;
                repo.account = repo.provider === "github" ? binding.account : "";
            }
        }
        return {
            id: String(row.id), hash: String(row.hash), createdAt: String(row.created_at),
            value,
        };
    }

    configure(value: Configuration, actor: Actor): ConfigRevision {
        const normalized = parseConfiguration(value);
        const db = this.registry.connection;
        const ownMapping = db.prepare("SELECT configuration_id, mappings_json FROM factory_local_configuration WHERE project_id = ?").get(this.registry.project.id);
        const ownConfig = typeof ownMapping?.configuration_id === "string"
            ? db.prepare("SELECT id FROM factory_configuration WHERE project_id = ? AND id = ?").get(this.registry.project.id, ownMapping.configuration_id)
            : undefined;
        const existing = ownMapping && ownConfig ? this.configuration() : null;
        if (existing && hash(existing.value) === hash(normalized)) return existing;
        const previousBindingsConfig: Configuration | null = existing?.value ?? (
            typeof ownMapping?.mappings_json === "string"
                ? (() => {
                    try { return parseConfiguration(JSON.parse(String(ownMapping.mappings_json))); }
                    catch { return null; }
                })()
                : null
        );
        const shared = sharedConfiguration(normalized);
        const sharedHash = hash(shared);
        const createdAt = now();
        const backfillAt = existing?.createdAt && existing.createdAt < createdAt
            ? existing.createdAt
            : new Date(Math.max(0, Date.parse(createdAt) - 1)).toISOString();
        const sharedSerialized = JSON.stringify(shared);
        const localSerialized = JSON.stringify(normalized);
        runImmediateTransaction(db, () => {
            db.prepare("INSERT OR IGNORE INTO factory_configuration (id, project_id, hash, content_json, actor_json, created_at) VALUES (?, ?, ?, ?, ?, ?)")
                .run(sharedHash, this.registry.project.id, sharedHash, sharedSerialized, JSON.stringify(actor), createdAt);
            if (previousBindingsConfig) {
                this.saveLocalRepoBindings(previousBindingsConfig, backfillAt, { overwrite: false });
            }
            this.saveLocalRepoBindings(normalized, createdAt);
            db.prepare("INSERT INTO factory_local_configuration (project_id, configuration_id, mappings_json) VALUES (?, ?, ?) ON CONFLICT(project_id) DO UPDATE SET configuration_id=excluded.configuration_id, mappings_json=excluded.mappings_json")
                .run(this.registry.project.id, sharedHash, localSerialized);
        });
        const saved = this.configuration(sharedHash);
        if (!saved) {
            throw new FactoryError("storage_corrupt", "Persisted configuration could not be reloaded for this project.", 500);
        }
        this.emit({ kind: "configuration_updated" });
        return saved;
    }

    generation(state: FactoryState, stage: "design" | "plan", revision: string): number {
        return state.feedback.filter((item) => item.stage === stage && item.revision === revision).length;
    }

    latest(featureId: string, kind: Artifact["kind"]): Artifact | null {
        const feature = this.registry.get(featureId);
        const state = this.state(featureId);
        const configurationId = this.configuration()?.id || null;
        const analysisHash = hash(analysisConfiguration(this.configuration()?.value || null));
        if (kind === "retirement") {
            // The newest saved note supersedes earlier ones even when an older note matches the current configuration.
            const newest = state.artifacts.filter((item) => item.kind === kind && item.requirementsRevision === feature.current.id).at(-1);
            return newest && newest.analysisHash === analysisHash ? newest : null;
        }
        const candidates = state.artifacts.filter((item) => item.kind === kind && item.requirementsRevision === feature.current.id &&
            (kind === "monitor" ? item.configurationId === configurationId : item.analysisHash === analysisHash));
        if (kind === "design" || kind === "plan") {
            const generation = this.generation(state, kind, feature.current.id);
            const parent = kind === "plan" ? this.latest(featureId, "design")?.id : null;
            return candidates.filter((item) => item.generation === generation && item.parentId === parent).at(-1) || null;
        }
        if (kind === "planning_attempt") {
            const parent = this.latest(featureId, "design")?.id;
            const latestAttempt = candidates.filter((item) => item.parentId === parent).at(-1) || null;
            if (!latestAttempt) return null;
            const latestSavedPlan = state.artifacts.filter((item) =>
                item.kind === "plan" && item.requirementsRevision === feature.current.id &&
                item.analysisHash === analysisHash && item.parentId === parent).at(-1) || null;
            if (!latestSavedPlan) return latestAttempt;
            const attemptIndex = state.artifacts.findLastIndex((item) => item.id === latestAttempt.id);
            const planIndex = state.artifacts.findLastIndex((item) => item.id === latestSavedPlan.id);
            return attemptIndex > planIndex ? latestAttempt : null;
        }
        if (kind === "monitor") {
            const parent = this.basis(featureId)?.id;
            return candidates.filter((item) => item.parentId === parent).at(-1) || null;
        }
        return candidates.at(-1) || null;
    }

    /** A feature is on the flight-retirement route once any retirement note exists for its current requirements. */
    onRetirementRoute(featureId: string): boolean {
        const revision = this.registry.get(featureId).current.id;
        return this.state(featureId).artifacts.some((item) => item.kind === "retirement" && item.requirementsRevision === revision);
    }

    /** The artifact that defines the approved work set: the retirement note on that route, otherwise the plan. */
    basis(featureId: string): Artifact | null {
        return this.onRetirementRoute(featureId) ? this.latest(featureId, "retirement") : this.latest(featureId, "plan");
    }

    artifact(featureId: string, kind: Artifact["kind"], revision: string, content: unknown, parentId: string | null = null, executionId?: string,
        precondition?: (state: FactoryState) => void): Artifact {
        const body = jsonValue(content);
        const artifact = this.change(featureId, (state) => {
            if (this.registry.get(featureId).current.id !== revision) throw new FactoryError("stale_revision", "Requirements changed during execution.", 409);
            precondition?.(state);
            const generation = kind === "design" || kind === "plan" ? this.generation(state, kind, revision) : 0;
            const configurationId = this.configuration()?.id || null;
            if (executionId) {
                const execution = state.executions.find((entry) => entry.id === executionId);
                if (!execution || ["cancelled", "superseded", "completed"].includes(execution.status) ||
                    execution.requirementsRevision !== revision || execution.configurationId !== configurationId ||
                    ((kind === "design" || kind === "plan") && execution.generation[kind] !== generation)) {
                    throw new FactoryError("artifact_authority_changed", "Execution authority changed before the artifact commit.", 409);
                }
            }
            const analysisHash = hash(analysisConfiguration(this.configuration()?.value || null));
            // Re-saving an earlier note must make it current again, so a retirement note is only reused while it is the latest.
            const matches = (item: Artifact | undefined) => !!item && item.kind === kind && item.requirementsRevision === revision &&
                item.configurationId === configurationId && item.parentId === parentId && item.generation === generation &&
                (kind !== "implementation_attempt" || item.executionId === (executionId || null)) && item.hash === hash(body);
            const existing = kind === "retirement"
                ? state.artifacts.filter((item) => item.kind === kind && item.requirementsRevision === revision).at(-1)
                : state.artifacts.find(matches);
            if (existing && matches(existing)) return existing;
            const item: Artifact = { id: randomUUID(), kind, requirementsRevision: revision, configurationId, analysisHash,
                executionId: executionId || null, parentId, generation, content: body, hash: hash(body), createdAt: now() };
            state.artifacts.push(item);
            this.event(state, `${kind}_artifact_saved`, item.id);
            return item;
        });
        this.exportArtifact(artifact);
        return artifact;
    }

    exportArtifact(artifact: Artifact): string {
        const directory = path.join(path.dirname(this.registry.databasePath), "artifacts");
        mkdirSync(directory, { recursive: true, mode: 0o700 });
        const file = path.join(directory, `${artifact.id}.json`);
        const content = JSON.stringify(artifact, null, 2);
        if (existsSync(file)) {
            if (readFileSync(file, "utf8") !== content) throw new FactoryError("artifact_conflict", "An immutable exported artifact was modified.", 409);
        } else writeFileSync(file, content, { flag: "wx", mode: 0o600 });
        return file;
    }

    event(state: FactoryState, kind: string, reference: string, details?: { actor?: Actor; message?: string }): void {
        state.events.push({ id: randomUUID(), kind, reference, createdAt: now(), ...details });
    }

    execution(featureId: string, id: string): Execution {
        const execution = this.state(featureId).executions.find((item) => item.id === id);
        if (!execution) throw new FactoryError("execution_not_found", "Execution not found in this feature.", 404);
        return execution;
    }

    updateExecution(featureId: string, id: string, update: Partial<Execution>): Execution {
        return this.change(featureId, (state) => {
            const execution = state.executions.find((item) => item.id === id);
            if (!execution) throw new FactoryError("execution_not_found", "Execution not found.", 404);
            if (["superseded", "cancelled", "completed"].includes(execution.status) && update.status && update.status !== execution.status) {
                throw new FactoryError("execution_authority_closed", "A terminal or revoked execution cannot be reactivated by a late callback.", 409);
            }
            if (execution.status === "error" && !execution.runtimeId && (update.status || update.phase)) {
                return execution;
            }
            const changed = (update.status && update.status !== execution.status) || (update.phase && update.phase !== execution.phase);
            Object.assign(execution, update, { updatedAt: now() });
            if (changed) this.event(state, "workflow_progress", id, {
                actor: execution.requestedBy,
                message: `${execution.kind}: ${execution.status} - ${execution.error || execution.phase}`,
            });
            return execution;
        }, { localOnly: true });
    }

    recordTrace(featureId: string, executionId: string, entry: ExecutionTraceEntry): void {
        try {
            this.change(featureId, (state) => {
                const execution = state.executions.find((item) => item.id === executionId);
                if (!execution || ["cancelled", "superseded", "completed"].includes(execution.status)) return;
                execution.trace ??= [];
                const idx = execution.trace.findIndex((item) => item.id === entry.id);
                if (idx >= 0) execution.trace[idx] = entry;
                else {
                    execution.trace.push(entry);
                    const toolCount = execution.trace.reduce((acc, item) => acc + (item.kind === "tool_call" ? 1 : 0), 0);
                    if (toolCount > 200) {
                        let toDrop = toolCount - 200;
                        execution.trace = execution.trace.filter((item) => {
                            if (item.kind === "tool_call" && toDrop > 0) {
                                toDrop--;
                                return false;
                            }
                            return true;
                        });
                    }
                }
            }, { localOnly: true });
        } catch {
            // Best-effort diagnostic trace recording; never block or fail the workflow.
        }
    }

    private latestSavedDisplay(featureId: string, kind: "design" | "plan", parentId: string | null = null): Artifact | null {
        const feature = this.registry.get(featureId);
        const state = this.state(featureId);
        const generation = this.generation(state, kind, feature.current.id);
        return state.artifacts.filter((item) =>
            item.kind === kind &&
            item.requirementsRevision === feature.current.id &&
            item.generation === generation &&
            item.parentId === parentId,
        ).at(-1) || null;
    }

    view(featureId: string): FactoryFeature {
        const feature = this.registry.get(featureId);
        const factory = this.state(featureId);
        const design = this.latest(featureId, "design");
        const plan = this.latest(featureId, "plan");
        // For read-only display status, resolve the saved artifact chain for the current revision & generation
        // even if local repository connections changed analysisHash; currentArtifacts stays strictly current-config.
        const displayDesign = design ?? this.latestSavedDisplay(featureId, "design", null);
        const displayPlan = plan ?? (displayDesign ? this.latestSavedDisplay(featureId, "plan", displayDesign.id) : null);
        const currentRetirement = this.onRetirementRoute(featureId) ? this.latest(featureId, "retirement") : null;
        const retirement = currentRetirement ?? (this.onRetirementRoute(featureId)
            ? factory.artifacts.filter((item) => item.kind === "retirement" && item.requirementsRevision === feature.current.id).at(-1) ?? null
            : null);
        const latestDecision = (stage: string, targetId: string) => factory.decisions.filter((item) => item.stage === stage && item.targetId === targetId).at(-1);
        let lifecycleStatus: string = feature.status;
        if (displayDesign) lifecycleStatus = latestDecision("design", displayDesign.id)?.approved ? "ready_for_planning" : "design_review";
        if (displayPlan) lifecycleStatus = "plan_review";
        if (retirement) lifecycleStatus = latestDecision("retirement", retirement.id)?.approved ? "ready_for_backlog" : "retirement_review";
        const basis = retirement ?? displayPlan;
        if (basis && factory.operations.some((item) => item.planId === basis.id && item.kind === "work_item" && item.status === "completed")) lifecycleStatus = "backlog_review";
        if (basis && factory.operations.some((item) => item.planId === basis.id && item.kind === "dispatch" && item.status === "completed")) lifecycleStatus = "monitoring";
        if (factory.executions.some((item) => ["starting", "running"].includes(item.status))) lifecycleStatus = "running";
        if (factory.completed?.revision === feature.current.id) lifecycleStatus = "completed";
        if (factory.cancelled) lifecycleStatus = "cancelled";
        const planningAttempt = this.latest(featureId, "planning_attempt");
        return { ...feature, factory, lifecycleStatus,
            ...this.sharedSummary(featureId),
            sessionOwnerOnline: factory.sessionBinding?.kind === "chat" ? this.ownerOnline(factory.sessionBinding.sessionId) : null,
            activity: featureActivity(feature, factory), currentProgress: currentChatProgress(feature, factory), currentArtifacts: {
            intake: this.latest(featureId, "intake")?.id || null, design: design?.id || null, plan: plan?.id || null, monitor: this.latest(featureId, "monitor")?.id || null,
            ...(currentRetirement ? { retirement: currentRetirement.id } : {}),
            ...(planningAttempt ? { planningAttempt: planningAttempt.id } : {}),
        } };
    }

    private sharedSummary(featureId: string): Partial<FactoryFeature> {
        const table = this.registry.connection.prepare("SELECT name FROM sqlite_master WHERE name='shared_features'").get();
        if (!table) return {};
        const row = this.registry.connection.prepare("SELECT record_json FROM shared_features WHERE feature_id=?").get(featureId);
        if (!row) return {};
        const record = JSON.parse(String(row.record_json));
        return { shared: { target: record.target, revision: record.revision, digest: record.digest, lock: record.snapshot.lock } };
    }

    outcome(value: unknown): Json { return jsonValue(value); }
}
