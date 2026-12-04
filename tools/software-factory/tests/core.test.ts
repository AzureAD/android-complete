// Copyright (c) Microsoft Corporation. All rights reserved.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { existsSync, lstatSync, mkdirSync, readFileSync, rmdirSync, symlinkSync, unlinkSync, writeFileSync } from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import test from "node:test";
import { Application } from "../core/application.ts";
import { createBackup, inspectBackup, restoreClone } from "../core/backups.ts";
import { FactoryError, MAX_COMMAND_BYTES, parseRequirements, validateActor } from "../core/contracts.ts";
import { parseConfiguration, type Operation } from "../core/lifecycle-contracts.ts";
import { LifecycleStore, now } from "../core/lifecycle-store.ts";
import { isSqliteBusyError, Registry, runImmediateTransaction, runWithSqliteRetry } from "../core/registry.ts";
import { currentPublicationBinding } from "../core/repairs.ts";
import { ensureSubrepoWorktree, projectSdkRoot, resolveRepositoryRoot } from "../core/runtime-health.ts";
import { systemRunner } from "../providers/cli.ts";
import { actor, fixture, makeExecution, requirements } from "./helpers.ts";
import { TeamProvider, teamConfig } from "./team-provider.ts";

function errorCode(action: () => unknown, code: string) {
    assert.throws(action, (error: unknown) => error instanceof FactoryError && error.code === code);
}

test("creation is durable and same request ID is idempotent, not title-based", () => {
    const f = fixture();
    try {
        const created = f.registry.create("request-1", requirements(), actor);
        assert.equal(f.registry.create("request-1", requirements(), actor).id, created.id);
        assert.notEqual(f.registry.create("request-2", requirements(), actor).id, created.id);
        assert.equal(f.registry.list().length, 2);
        const reopened = new Registry(f.database, f.workspace);
        try {
            assert.deepEqual(reopened.get(created.id), created);
            assert.equal(reopened.project.id, f.registry.project.id);
        } finally {
            reopened.close();
        }
        errorCode(() => f.registry.create("request-1", { ...requirements(), title: "Different" }, actor), "request_conflict");
    } finally {
        f.cleanup();
    }
});

test("project boundaries isolate features even when sharing the registry", () => {
    const f = fixture();
    const otherWorkspace = path.join(f.directory, "other");
    mkdirSync(otherWorkspace);
    const other = new Registry(f.database, otherWorkspace);
    try {
        const feature = f.registry.create("request-1", requirements(), actor);
        errorCode(() => other.get(feature.id), "feature_not_found");
        assert.equal(other.list().length, 0);
        assert.notEqual(other.create("request-1", requirements(), actor).projectId, feature.projectId);
    } finally {
        other.close();
        f.cleanup();
    }
});

test("linked git worktrees share the parent repository project identity, SDK fallback, and subrepo worktree guards", async () => {
    const f = fixture();
    const mainRepo = path.join(f.directory, "main-repo");
    const mainGit = path.join(mainRepo, ".git");
    const worktreeGit = path.join(mainGit, "worktrees", "feature-wt");
    const worktree = path.join(f.directory, "worktrees", "feature-wt");
    const mainSdk = path.join(mainRepo, "tools", "software-factory", "node_modules", "@github", "copilot-sdk");
    mkdirSync(worktreeGit, { recursive: true });
    mkdirSync(worktree, { recursive: true });
    mkdirSync(mainSdk, { recursive: true });
    writeFileSync(path.join(worktreeGit, "commondir"), "../..\n");
    writeFileSync(path.join(worktree, ".git"), `gitdir: ${worktreeGit}\n`);
    writeFileSync(path.join(mainSdk, "package.json"), JSON.stringify({ name: "@github/copilot-sdk", version: "1.0.26" }));
    const mainReg = new Registry(f.database, mainRepo);
    const wtReg = new Registry(f.database, worktree);
    try {
        assert.equal(resolveRepositoryRoot(worktree), resolveRepositoryRoot(mainRepo));
        assert.equal(wtReg.project.id, mainReg.project.id);
        const created = mainReg.create("shared-across-worktrees", requirements(), actor);
        assert.equal(wtReg.list().length, 1);
        assert.equal(wtReg.get(created.id).id, created.id);
        assert.equal(projectSdkRoot(worktree), mainSdk + path.sep);

        const msalRepo = path.join(mainRepo, "msal");
        const brokerRepo = path.join(mainRepo, "broker");
        mkdirSync(path.join(msalRepo, ".git"), { recursive: true });
        writeFileSync(path.join(msalRepo, "MsalClient.kt"), "class MsalClient\n");
        execFileSync("git", ["init", "--quiet", "-b", "dev", brokerRepo]);
        execFileSync("git", ["-C", brokerRepo, "config", "user.email", "test@example.com"]);
        execFileSync("git", ["-C", brokerRepo, "config", "user.name", "Test"]);
        writeFileSync(path.join(brokerRepo, "Broker.kt"), "class Broker // dev baseline\n");
        execFileSync("git", ["-C", brokerRepo, "add", "Broker.kt"]);
        execFileSync("git", ["-C", brokerRepo, "commit", "--quiet", "-m", "dev baseline"]);
        execFileSync("git", ["-C", brokerRepo, "checkout", "--quiet", "-b", "unrelated-user-branch"]);
        writeFileSync(path.join(brokerRepo, "Broker.kt"), "class Broker // dirty user branch\n");
        execFileSync("git", ["-C", brokerRepo, "commit", "--quiet", "-am", "user branch work"]);

        const brokerTarget = path.join(worktree, "broker");
        mkdirSync(brokerTarget);
        await assert.rejects(() => ensureSubrepoWorktree(worktree, "broker", "dev", systemRunner), /not an independent Git repository/);
        assert.equal(existsSync(brokerTarget), true, "an existing directory must never be replaced");
        rmdirSync(brokerTarget);
        symlinkSync(msalRepo, path.join(worktree, "msal"), process.platform === "win32" ? "junction" : "dir");
        await assert.rejects(() => ensureSubrepoWorktree(worktree, "msal", "dev", systemRunner), /outside the workspace/);
        assert.equal(lstatSync(path.join(worktree, "msal")).isSymbolicLink(), true, "an existing junction must remain untouched");

        execFileSync("git", ["-C", brokerRepo, "worktree", "add", "--quiet", "--detach", brokerTarget, "dev"]);
        const materializedBroker = await ensureSubrepoWorktree(worktree, "broker", "dev", systemRunner);
        assert.equal(materializedBroker, path.join(worktree, "broker"));
        assert.equal(lstatSync(path.join(worktree, "broker")).isSymbolicLink(), false);
        assert.equal(existsSync(path.join(worktree, "broker", ".git")), true);
        assert.match(readFileSync(path.join(worktree, "broker", "Broker.kt"), "utf8"), /dev baseline/);
        const mainBranch = execFileSync("git", ["-C", brokerRepo, "branch", "--show-current"], { encoding: "utf8" }).trim();
        assert.equal(mainBranch, "unrelated-user-branch", "main checkout branch of broker must remain untouched");
    } finally {
        try { unlinkSync(path.join(worktree, "msal")); } catch { /* ignore */ }
        try { execFileSync("git", ["-C", path.join(mainRepo, "broker"), "worktree", "remove", "--force", path.join(worktree, "broker")]); } catch { /* ignore */ }
        wtReg.close();
        mainReg.close();
        f.cleanup();
    }
});

test("revisions, approvals, and input validation enforce exact revision binding and non-empty criteria", () => {
    const f = fixture();
    try {
        for (const input of [
            { ...requirements(), title: " " },
            { ...requirements(), requirements: [requirements().requirements[0], requirements().requirements[0]] },
            { ...requirements(), blockingUnknowns: null },
            { ...requirements(), inventedField: true },
        ]) {
            errorCode(() => parseRequirements(input), "invalid_input");
        }
        errorCode(() => validateActor({ channel: "chat", reference: "forged" }), "invalid_input");

        const draftOnly = f.registry.create("draft-only", parseRequirements({ title: "Draft brief", description: "Plain brief." }), actor);
        errorCode(() => f.registry.approve(draftOnly.id, draftOnly.current.id, actor), "success_criteria_required");

        const blocked = f.registry.create("blocked", parseRequirements({
            ...requirements(),
            blockingUnknowns: ["Which repository owns this API?"],
        }), actor);
        errorCode(() => f.registry.approve(blocked.id, blocked.current.id, actor), "blocking_unknowns");

        const feature = f.registry.create("request-1", requirements(), actor);
        assert.deepEqual(f.registry.revise(feature.id, feature.current.id, requirements(), actor), feature);
        const approved = f.registry.approve(feature.id, feature.current.id, actor);
        assert.equal(approved.status, "ready_for_design");
        assert.equal(approved.approvals.length, 1);
        assert.equal(f.registry.approve(feature.id, feature.current.id, actor).approvals.length, 1);

        const edited = f.registry.revise(feature.id, feature.current.id, { ...requirements(), title: "Revised scope" }, actor);
        assert.equal(edited.status, "requirements_review");
        assert.equal(edited.history.length, 2);
        errorCode(() => f.registry.approve(feature.id, feature.current.id, actor), "stale_revision");

        const restored = f.registry.revise(feature.id, edited.current.id, requirements(), actor);
        assert.equal(restored.current.hash, feature.current.hash);
        assert.notEqual(restored.current.id, feature.current.id);
        assert.equal(restored.status, "requirements_review");
    } finally {
        f.cleanup();
    }
});

test("stored history is immutable, workspace storage is rejected, and backups restore safely into isolated clones", async () => {
    const f = fixture();
    const raw = new DatabaseSync(f.database);
    try {
        errorCode(() => new Registry(path.join(f.workspace, "data", "registry.sqlite"), f.workspace), "storage_in_workspace");

        const feature = f.registry.create("request-1", requirements(), actor);
        const runId = randomUUID();
        f.store.change(feature.id, (state) => {
            state.executions.push(makeExecution(runId, feature.current.id, { status: "running", phase: "drafting" }));
        });

        const snap = await createBackup(f.registry);
        const inspected = await inspectBackup(snap.path);
        assert.equal(inspected.hash, snap.hash);
        const clone = await restoreClone(f.registry, snap.path, snap.hash);
        assert.equal(clone.liveRegistryReplaced, false);
        assert.equal(clone.schedulesDisabled, true);
        const restoredReg = new Registry(clone.registryPath, f.workspace);
        const restoredStore = new LifecycleStore(restoredReg);
        try {
            const restoredExec = restoredStore.execution(feature.id, runId);
            assert.equal(restoredExec.status, "error");
            assert.match(restoredExec.error || "", /Restored snapshot/);
        } finally {
            restoredReg.close();
        }

        assert.throws(() => raw.exec("UPDATE revisions SET input_json = '{}'"), /Immutable history/);
        assert.throws(() => raw.exec("DELETE FROM audit"), /Immutable history/);
        raw.exec("PRAGMA user_version = 99");
        errorCode(() => new Registry(f.database, f.workspace), "storage_version");
        assert.equal(raw.prepare("PRAGMA user_version").get()?.user_version, 99);
    } finally {
        raw.close();
        f.cleanup();
    }
});

test("LifecycleStore validates configuration, artifact authority, and repair publication chains", () => {
    const f = fixture();
    try {
        const config = parseConfiguration({
            boards: {
                organization: "IdentityDivision",
                project: "Engineering",
                workItemType: "Product Backlog Item",
                areaPath: "Engineering\\Android",
                iterationPath: "Engineering",
                assignee: "",
                parentId: null,
            },
            repositories: {
                common: {
                    provider: "github",
                    hostname: "github.com",
                    slug: "AzureAD/microsoft-authentication-library-common-for-android",
                    baseBranch: "dev",
                    localPath: "common",
                    account: "shahzaibj",
                },
            },
        });
        const savedConfig = f.store.configure(config, actor);
        assert.equal(f.store.configuration()?.id, savedConfig.id);

        const feature = f.registry.create("artifact-check", requirements(), actor);
        const design = f.store.artifact(feature.id, "design", feature.current.id, { markdown: "# Design" });
        assert.equal(f.store.latest(feature.id, "design")?.id, design.id);

        const state = f.store.state(feature.id);
        state.decisions.push({
            id: "grant-1",
            stage: "dispatch",
            approved: true,
            targetId: "plan-1",
            scopeHash: "scope-1",
            scope: { observer: { engine: "pr-observer", maxRepairs: 1 } },
            actor,
            createdAt: now(),
        });
        const pub: Operation = {
            key: "pub-1",
            kind: "dispatch",
            status: "completed",
            planId: "plan-1",
            configurationId: savedConfig.id,
            claimId: "claim-1",
            itemId: "item-1",
            approvalId: "grant-1",
            error: null,
            updatedAt: now(),
            receipt: {
                provider: "github",
                mode: "local",
                marker: "sf-1",
                branch: "sf/branch",
                prNumber: 12,
                url: "https://example.test/pr/12",
                headSha: "a".repeat(40),
            },
            publicationBinding: {
                branch: "sf/branch",
                headSha: "a".repeat(40),
                source: { head: "0".repeat(40), indexTree: "1".repeat(40), base: "0".repeat(40), tree: "2".repeat(40) },
                target: {
                    provider: "github",
                    hostname: "github.com",
                    slug: "AzureAD/microsoft-authentication-library-common-for-android",
                    baseBranch: "dev",
                    publisherId: "pub-id-1",
                    publisherAccount: "shahzaibj",
                },
            },
        };
        state.operations.push(pub);
        assert.equal(currentPublicationBinding(state, pub).headSha, "a".repeat(40));
    } finally {
        f.cleanup();
    }
});

test("isolated projects sharing a registry can persist identical portable configurations with project-local mappings", () => {
    const f = fixture();
    const otherWorkspace = path.join(f.directory, "other-project");
    mkdirSync(otherWorkspace);
    execFileSync("git", ["init", "--quiet", "-b", "main", f.workspace]);
    execFileSync("git", ["-C", f.workspace, "remote", "add", "origin", "https://example.test/org/project-a.git"]);
    execFileSync("git", ["init", "--quiet", "-b", "main", otherWorkspace]);
    execFileSync("git", ["-C", otherWorkspace, "remote", "add", "origin", "https://example.test/org/project-b.git"]);

    const regA = new Registry(f.database, f.workspace);
    const regB = new Registry(f.database, otherWorkspace);
    const storeA = new LifecycleStore(regA);
    const storeB = new LifecycleStore(regB);
    try {
        assert.notEqual(regA.project.id, regB.project.id);
        assert.deepEqual(regA.projectIds, [regA.project.id]);
        assert.deepEqual(regB.projectIds, [regB.project.id]);

        const makeConfig = (localPath: string, account: string) => parseConfiguration({
            boards: {
                organization: "IdentityDivision",
                project: "Engineering",
                workItemType: "Product Backlog Item",
                areaPath: "Engineering\\Android",
                iterationPath: "Engineering",
                assignee: "",
                parentId: null,
            },
            repositories: {
                common: {
                    provider: "github",
                    hostname: "github.com",
                    slug: "AzureAD/microsoft-authentication-library-common-for-android",
                    baseBranch: "dev",
                    localPath,
                    account,
                },
            },
        });

        const savedA = storeA.configure(makeConfig("common-a", "account-a"), actor);
        const savedB = storeB.configure(makeConfig("common-b", "account-b"), actor);
        assert.equal(savedA.id, savedB.id, "shared portable configuration hash must match");

        const loadedA = storeA.configuration();
        const loadedB = storeB.configuration();
        assert.ok(loadedA, "first project configuration must load");
        assert.ok(loadedB, "second isolated project configuration must not return null");
        assert.equal(loadedA.id, savedA.id);
        assert.equal(loadedB.id, savedB.id);
        assert.equal(loadedA.value.repositories.common?.localPath, "common-a");
        assert.equal(loadedA.value.repositories.common?.account, "account-a");
        assert.equal(loadedB.value.repositories.common?.localPath, "common-b");
        assert.equal(loadedB.value.repositories.common?.account, "account-b");
        assert.equal(storeB.configuration(savedB.id)?.value.repositories.common?.localPath, "common-b");

        // Also verify identical localPath/account across two isolated projects
        const thirdWorkspace = path.join(f.directory, "third-project");
        mkdirSync(thirdWorkspace);
        execFileSync("git", ["init", "--quiet", "-b", "main", thirdWorkspace]);
        execFileSync("git", ["-C", thirdWorkspace, "remote", "add", "origin", "https://example.test/org/project-c.git"]);
        const regC = new Registry(f.database, thirdWorkspace);
        const storeC = new LifecycleStore(regC);
        try {
            const savedC = storeC.configure(makeConfig("common-a", "account-a"), actor);
            assert.equal(savedC.id, savedA.id);
            assert.equal(storeC.configuration()?.id, savedC.id);
            assert.equal(storeC.configuration(savedC.id)?.value.repositories.common?.account, "account-a");
        } finally {
            regC.close();
        }
    } finally {
        regB.close();
        regA.close();
        f.cleanup();
    }
});

test("lifecycleSchema migrates legacy single-PK factory_configuration tables and repairs orphaned local mappings", () => {
    const f = fixture();
    const legacyDbPath = path.join(f.directory, "legacy.sqlite");
    const workspaceA = path.join(f.directory, "legacy-a");
    const workspaceB = path.join(f.directory, "legacy-b");
    mkdirSync(workspaceA);
    mkdirSync(workspaceB);

    const configA = parseConfiguration({
        boards: {
            organization: "IdentityDivision",
            project: "Engineering",
            workItemType: "Product Backlog Item",
            areaPath: "Engineering\\Android",
            iterationPath: "Engineering",
            assignee: "",
            parentId: null,
        },
        repositories: {
            common: {
                provider: "github",
                hostname: "github.com",
                slug: "AzureAD/microsoft-authentication-library-common-for-android",
                baseBranch: "dev",
                localPath: "common-a",
                account: "account-a",
            },
        },
    });
    const configB = parseConfiguration({
        ...configA,
        repositories: {
            common: {
                ...configA.repositories.common!,
                localPath: "common-b",
                account: "account-b",
            },
        },
    });

    try {
        // Seed a v2 database using the legacy single-column PK where project B's factory_configuration row was dropped by INSERT OR IGNORE.
        const seedRegA = new Registry(legacyDbPath, workspaceA);
        const seedRegB = new Registry(legacyDbPath, workspaceB);
        const projectAId = seedRegA.project.id;
        const projectBId = seedRegB.project.id;
        seedRegB.close();
        seedRegA.close();

        const raw = new DatabaseSync(legacyDbPath);
        try {
            raw.exec(`
                DROP TRIGGER IF EXISTS factory_configuration_immutable_update;
                DROP TRIGGER IF EXISTS factory_configuration_immutable_delete;
                DROP TABLE factory_configuration;
                CREATE TABLE factory_configuration (
                    id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id),
                    hash TEXT NOT NULL, content_json TEXT NOT NULL, actor_json TEXT NOT NULL, created_at TEXT NOT NULL
                );
                CREATE TRIGGER factory_configuration_immutable_update
                    BEFORE UPDATE ON factory_configuration BEGIN SELECT RAISE(ABORT, 'Immutable configuration history'); END;
                CREATE TRIGGER factory_configuration_immutable_delete
                    BEFORE DELETE ON factory_configuration BEGIN SELECT RAISE(ABORT, 'Immutable configuration history'); END;
            `);
            const cfgId = "legacy-shared-config-id";
            const createdAt = now();
            raw.prepare("INSERT INTO factory_configuration VALUES (?, ?, ?, ?, ?, ?)")
                .run(cfgId, projectAId, cfgId, JSON.stringify(configA), JSON.stringify(actor), createdAt);
            raw.prepare("INSERT INTO factory_local_configuration VALUES (?, ?, ?)")
                .run(projectAId, cfgId, JSON.stringify(configA));
            raw.prepare("INSERT INTO factory_local_configuration VALUES (?, ?, ?)")
                .run(projectBId, cfgId, JSON.stringify(configB));
        } finally {
            raw.close();
        }

        const migratedRegA = new Registry(legacyDbPath, workspaceA);
        const migratedRegB = new Registry(legacyDbPath, workspaceB);
        const migratedStoreA = new LifecycleStore(migratedRegA);
        const migratedStoreB = new LifecycleStore(migratedRegB);
        try {
            assert.equal(migratedStoreA.configuration()?.value.repositories.common?.localPath, "common-a");
            assert.equal(migratedStoreB.configuration()?.value.repositories.common?.localPath, "common-b");
            assert.equal(migratedStoreB.configuration()?.value.repositories.common?.account, "account-b");
            assert.throws(
                () => migratedRegB.connection.prepare("DELETE FROM factory_configuration WHERE project_id = ?").run(projectBId),
                /Immutable configuration history/,
            );
        } finally {
            migratedRegB.close();
            migratedRegA.close();
        }
    } finally {
        f.cleanup();
    }
});

test("Application.execute enforces trusted consent, command bounds, and revision superseding", () => {
    const f = fixture();
    try {
        errorCode(() => f.app.execute({ kind: "dispatch" }, actor), "unsupported_command");
        errorCode(
            () => f.app.execute({ kind: "create_feature", requestId: "large", input: { ...requirements(), title: "x".repeat(MAX_COMMAND_BYTES) } }, actor),
            "command_too_large",
        );
        errorCode(
            () => f.app.execute({ kind: "create_feature", requestId: "no-session", input: requirements() }, { channel: "chat", reference: "forged" }),
            "invalid_input",
        );

        const feature = f.app.execute({ kind: "create_feature", requestId: "app-exec-1", input: requirements() }, actor);
        const approveCmd = { kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id };
        errorCode(() => f.app.execute(approveCmd, actor), "consent_required");
        errorCode(() => f.app.execute({ ...approveCmd, approved: true }, actor), "invalid_input");

        const approved = f.app.execute(approveCmd, actor, { granted: true, revisionId: feature.current.id, actor });
        assert.equal(approved.status, "ready_for_design");

        const run = f.app.lifecycle.begin(feature.id, "design", actor);
        f.app.lifecycle.store.updateExecution(feature.id, run.id, { status: "running", phase: "drafting" });
        f.app.lifecycle.store.change(feature.id, (state) => {
            state.schedule = { minutes: 5, nextAt: now(), actor, scopeHash: "sched-1" };
        });

        const edited = f.app.execute({
            kind: "revise_requirements",
            featureId: feature.id,
            expectedRevision: feature.current.id,
            input: { ...requirements(), title: "Revised scope" },
        }, actor);
        assert.equal(edited.status, "requirements_review");
        assert.equal(f.app.lifecycle.store.execution(feature.id, run.id).status, "superseded");
        assert.equal(f.app.lifecycle.store.state(feature.id).schedule, null);
        errorCode(() => f.app.execute(approveCmd, actor, { granted: true, revisionId: feature.current.id, actor }), "stale_revision");
    } finally {
        f.cleanup();
    }
});

test("shared authority enforces publish-before-approval and syncs exact revisions across team instances", async () => {
    const aliceFixture = fixture();
    const bobFixture = fixture();
    const sharedProvider = new TeamProvider();
    const aliceApp = new Application({ ...aliceFixture.options, sharedProvider });
    const bobApp = new Application({ ...bobFixture.options, sharedProvider });
    try {
        const bobActor = { channel: "chat" as const, reference: "bob-call-1", sessionId: "bob-session" };
        aliceApp.lifecycle.store.configure(teamConfig(), actor);
        bobApp.lifecycle.store.configure(teamConfig(".", "bob"), bobActor);
        const draft = aliceApp.execute({ kind: "create_feature", requestId: "team-req-1", input: requirements() }, actor);

        await assert.rejects(
            () => aliceApp.preview({ kind: "approve_requirements", featureId: draft.id, expectedRevision: draft.current.id }),
            (error: unknown) => error instanceof FactoryError && error.code === "publish_required",
        );

        const publishCmd = { kind: "publish_feature", featureId: draft.id, target: { create: true }, approve: true };
        const prepared = await aliceApp.preview(publishCmd);
        assert.ok(prepared.consentKey);
        await assert.rejects(
            () => aliceApp.submit(publishCmd, actor),
            (error: unknown) => error instanceof FactoryError && error.code === "consent_required",
        );
        await aliceApp.submit(publishCmd, actor, { granted: true, revisionId: prepared.consentKey!, actor });

        const targets = await sharedProvider.list();
        assert.equal(targets.length, 1);

        sharedProvider.user = { id: "bob", displayName: "Bob" };
        const openCmd = { kind: "open_shared_feature", target: targets[0]! };
        const openPrepared = await bobApp.preview(openCmd);
        await bobApp.submit(openCmd, bobActor, openPrepared.consentKey ? { granted: true, revisionId: openPrepared.consentKey, actor: bobActor } : undefined);

        const aliceFeatures = await aliceApp.features();
        assert.equal(aliceFeatures.length, 1);

        const bobFeatures = await bobApp.features();
        assert.equal(bobFeatures.length, 1);
        const synced = bobFeatures[0]!;
        assert.equal(synced.current.id, aliceFeatures[0]!.current.id);
        assert.equal(synced.current.title, draft.current.title);
        assert.deepEqual(synced.current.requirements, draft.current.requirements);
        assert.equal(synced.approvals.length, 1);
        assert.equal(synced.approvals[0]!.revisionId, synced.current.id);
    } finally {
        aliceApp.close();
        bobApp.close();
        aliceFixture.cleanup();
        bobFixture.cleanup();
    }
});

test("runImmediateTransaction retries transient SQLITE_BUSY errors and Registry uses 15s busy_timeout", () => {
    const f = fixture();
    try {
        const timeoutRow = f.registry.connection.prepare("PRAGMA busy_timeout").get() as { timeout?: number } | undefined;
        assert.equal(Number(timeoutRow?.timeout), 15000);

        let beginAttempts = 0;
        let committed = false;
        const fakeDb = {
            exec(sql: string) {
                if (sql === "BEGIN IMMEDIATE") {
                    beginAttempts += 1;
                    if (beginAttempts < 3) {
                        const err = Object.assign(new Error("database is locked"), { errcode: 5, errstr: "database is locked" });
                        throw err;
                    }
                    return;
                }
                if (sql === "COMMIT") committed = true;
            },
        };

        assert.equal(isSqliteBusyError(Object.assign(new Error("database is locked"), { errcode: 5 })), true);
        assert.equal(isSqliteBusyError(new Error("constraint failed")), false);

        const value = runImmediateTransaction(fakeDb, () => "ok", { maxAttempts: 4, baseDelayMs: 1 });
        assert.equal(value, "ok");
        assert.equal(beginAttempts, 3);
        assert.equal(committed, true);

        let nonBusyAttempts = 0;
        assert.throws(() => runImmediateTransaction({
            exec(sql: string) {
                if (sql === "BEGIN IMMEDIATE") {
                    nonBusyAttempts += 1;
                    throw new Error("disk I/O error");
                }
            },
        }, () => "never", { maxAttempts: 4, baseDelayMs: 1 }), /disk I\/O error/);
        assert.equal(nonBusyAttempts, 1);
    } finally {
        f.cleanup();
    }
});

test("factory_configuration stores pure shared config while factory_local_repo_bindings preserves repo paths across settings switches", () => {
    const f = fixture();
    try {
        const boards = {
            organization: "example-org",
            project: "ExampleProject",
            workItemType: "Product Backlog Item",
            areaPath: "ExampleProject\\Android",
            iterationPath: "ExampleProject",
            assignee: "",
            parentId: null,
        };
        const events: string[] = [];
        f.store.onChange((event) => events.push(event.kind));

        const configA = f.store.configure(parseConfiguration({
            boards,
            repositories: {
                common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev", localPath: "worktrees/a/common", account: "acct-common" },
                broker: { provider: "github", hostname: "ghe.example.com", slug: "example/broker", baseBranch: "dev", localPath: "worktrees/a/broker", account: "acct-broker" },
                msal: { provider: "github", hostname: "github.com", slug: "example/msal", baseBranch: "dev", localPath: "worktrees/a/msal", account: "acct-msal" },
            },
        }), actor);

        // Verify factory_configuration.content_json contains zero machine-local paths or accounts.
        const rawRow = f.registry.connection.prepare("SELECT content_json FROM factory_configuration WHERE project_id = ? AND id = ?").get(f.registry.project.id, configA.id) as { content_json: string };
        const persistedShared = JSON.parse(rawRow.content_json);
        assert.equal(persistedShared.repositories.common.localPath, ".");
        assert.equal(persistedShared.repositories.common.account, "local-account-required");
        assert.equal(persistedShared.repositories.msal.localPath, ".");
        assert.equal(persistedShared.repositories.msal.account, "local-account-required");

        // Local-only path/account update must not create a new factory_configuration row, while updating bindings and emitting configuration_updated.
        const countBefore = Number((f.registry.connection.prepare("SELECT COUNT(*) AS n FROM factory_configuration WHERE project_id = ?").get(f.registry.project.id) as { n: number }).n);
        const configARemapped = f.store.configure(parseConfiguration({
            boards,
            repositories: {
                common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev", localPath: "worktrees/a-moved/common", account: "acct-common-2" },
                broker: { provider: "github", hostname: "ghe.example.com", slug: "example/broker", baseBranch: "dev", localPath: "worktrees/a/broker", account: "acct-broker" },
                msal: { provider: "github", hostname: "github.com", slug: "example/msal", baseBranch: "dev", localPath: "worktrees/a/msal", account: "acct-msal" },
            },
        }), actor);
        const countAfter = Number((f.registry.connection.prepare("SELECT COUNT(*) AS n FROM factory_configuration WHERE project_id = ?").get(f.registry.project.id) as { n: number }).n);
        assert.equal(configARemapped.id, configA.id);
        assert.equal(countAfter, countBefore);
        assert.equal(events.filter((kind) => kind === "configuration_updated").length, 2);

        // Switch Settings to Repo Set B (common, broker, authenticator — dropping msal from active set).
        const configB = f.store.configure(parseConfiguration({
            boards,
            repositories: {
                common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev", localPath: "worktrees/b/common", account: "acct-common-b" },
                broker: { provider: "github", hostname: "ghe.example.com", slug: "example/broker", baseBranch: "dev", localPath: "worktrees/b/broker", account: "acct-broker-b" },
                authenticator: { provider: "ado", hostname: "dev.azure.com", slug: "org/proj/authenticator", baseBranch: "main", localPath: "worktrees/b/authenticator", account: "" },
            },
        }), actor);
        assert.notEqual(configB.id, configA.id);

        // Loading historical Config A must still resolve msal's preserved localPath & account from factory_local_repo_bindings,
        // and use the latest local bindings for common & broker.
        const historicalA = f.store.configuration(configA.id);
        assert.ok(historicalA);
        assert.equal(historicalA.value.repositories.msal?.localPath, "worktrees/a/msal");
        assert.equal(historicalA.value.repositories.msal?.account, "acct-msal");
        assert.equal(historicalA.value.repositories.common?.localPath, "worktrees/b/common");
        assert.equal(historicalA.value.repositories.common?.account, "acct-common-b");
        assert.equal(historicalA.value.repositories.broker?.localPath, "worktrees/b/broker");
        assert.equal(historicalA.value.repositories.broker?.account, "acct-broker-b");
    } finally {
        f.cleanup();
    }
});

test("upgrading from legacy mappings_json backfills remapped bindings into factory_local_repo_bindings before switching repo sets", () => {
    const f = fixture();
    try {
        const boards = {
            organization: "example-org",
            project: "ExampleProject",
            workItemType: "Product Backlog Item",
            areaPath: "ExampleProject\\Android",
            iterationPath: "ExampleProject",
            assignee: "",
            parentId: null,
        };
        const legacyImmutableConfig = parseConfiguration({
            boards,
            repositories: {
                common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev", localPath: "stale/common", account: "stale-common" },
                msal: { provider: "github", hostname: "github.com", slug: "example/msal", baseBranch: "dev", localPath: "stale/msal", account: "stale-msal" },
            },
        });
        const remappedMappings = parseConfiguration({
            boards,
            repositories: {
                common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev", localPath: "remapped/common", account: "remapped-common" },
                msal: { provider: "github", hostname: "github.com", slug: "example/msal", baseBranch: "dev", localPath: "remapped/msal", account: "remapped-msal" },
            },
        });
        const legacyId = "legacy-upgraded-config-a";
        const db = f.registry.connection;
        // Simulate an upgraded DB: immutable row has stale paths, mappings_json holds the remapped paths, and factory_local_repo_bindings is empty.
        db.prepare("INSERT INTO factory_configuration (id, project_id, hash, content_json, actor_json, created_at) VALUES (?, ?, ?, ?, ?, ?)")
            .run(legacyId, f.registry.project.id, legacyId, JSON.stringify(legacyImmutableConfig), JSON.stringify(actor), "2026-01-01T00:00:00.000Z");
        db.prepare("INSERT INTO factory_local_configuration (project_id, configuration_id, mappings_json) VALUES (?, ?, ?)")
            .run(f.registry.project.id, legacyId, JSON.stringify(remappedMappings));
        assert.equal(
            Number((db.prepare("SELECT COUNT(*) AS n FROM factory_local_repo_bindings").get() as { n: number }).n),
            0,
        );

        // Immediately switch to a replacement repo set that drops msal.
        const replacement = f.store.configure(parseConfiguration({
            boards,
            repositories: {
                common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev", localPath: "new/common", account: "new-common" },
                authenticator: { provider: "ado", hostname: "dev.azure.com", slug: "org/proj/authenticator", baseBranch: "main", localPath: "new/authenticator", account: "" },
            },
        }), actor);
        assert.notEqual(replacement.id, legacyId);

        // Historical read of legacyId must recover the remapped msal binding (backfilled before mappings_json was overwritten), NOT stale/msal.
        const historical = f.store.configuration(legacyId);
        assert.ok(historical);
        assert.equal(historical.value.repositories.msal?.localPath, "remapped/msal");
        assert.equal(historical.value.repositories.msal?.account, "remapped-msal");
        assert.equal(historical.value.repositories.common?.localPath, "new/common");
        assert.equal(historical.value.repositories.common?.account, "new-common");
    } finally {
        f.cleanup();
    }
});

test("Registry enables wal_autocheckpoint and runWithSqliteRetry retries transient SQLITE_BUSY writes", () => {
    const f = fixture();
    try {
        const walRow = f.registry.connection.prepare("PRAGMA wal_autocheckpoint").get() as { wal_autocheckpoint?: number };
        assert.equal(Number(walRow?.wal_autocheckpoint), 1000);

        let attempts = 0;
        const value = runWithSqliteRetry(() => {
            attempts += 1;
            if (attempts < 3) {
                const err = new Error("database is locked") as Error & { errstr?: string };
                err.errstr = "SQLITE_BUSY";
                throw err;
            }
            return "recovered";
        }, { maxAttempts: 4, baseDelayMs: 5 });
        assert.equal(value, "recovered");
        assert.equal(attempts, 3);

        let nonBusyAttempts = 0;
        assert.throws(() => {
            runWithSqliteRetry(() => {
                nonBusyAttempts += 1;
                throw new Error("constraint failed");
            }, { maxAttempts: 4, baseDelayMs: 5 });
        }, /constraint failed/);
        assert.equal(nonBusyAttempts, 1);

        // Nested runImmediateTransaction calls use SAVEPOINT so outer transactions stay atomic.
        const db = f.registry.connection;
        db.exec("CREATE TABLE IF NOT EXISTS nested_tx_test (id INTEGER PRIMARY KEY, val TEXT)");
        runImmediateTransaction(db, () => {
            db.prepare("INSERT INTO nested_tx_test (id, val) VALUES (?, ?)").run(1, "outer");
            runImmediateTransaction(db, () => {
                db.prepare("INSERT INTO nested_tx_test (id, val) VALUES (?, ?)").run(2, "inner-ok");
            });
            assert.throws(() => {
                runImmediateTransaction(db, () => {
                    db.prepare("INSERT INTO nested_tx_test (id, val) VALUES (?, ?)").run(3, "inner-rollback");
                    throw new Error("inner failure");
                });
            }, /inner failure/);
        });
        const rows = db.prepare("SELECT id, val FROM nested_tx_test ORDER BY id").all() as Array<{ id: number; val: string }>;
        assert.deepEqual(rows.map((r) => ({ id: r.id, val: r.val })), [
            { id: 1, val: "outer" },
            { id: 2, val: "inner-ok" },
        ]);
    } finally {
        f.cleanup();
    }
});