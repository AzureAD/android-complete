// Copyright (c) Microsoft Corporation. All rights reserved.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { copyFileSync, existsSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync, symlinkSync, mkdirSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import test from "node:test";
import type { CopilotSession } from "@github/copilot-sdk";
import {
    coderToolNames, coderWriteToolNames, createPinnedLookup, createReaderTools, FACTORY_CODER, FACTORY_CODE_REVIEWER, FACTORY_DESIGN_AUTHOR, FACTORY_DESIGN_REVIEWER,
    FACTORY_PLANNER, FACTORY_RESEARCHER, formatDocumentationBody, isPrivateOrReservedIp,
    readerAgent, readerAgents, readerToolNames, runReader, withCoderWorktreeScope,
} from "../runtime/reader.ts";
import { restoreLocalFiles, type LocalBackup } from "../workflows/lifecycle.ts";
import { blankState } from "../core/lifecycle-store.ts";
import type { Configuration } from "../core/lifecycle-contracts.ts";
import { actor, fixture, requirements } from "./helpers.ts";
import { workerGuidance, workerGuidanceFiles } from "../runtime/guidance.ts";
import { Application } from "../core/application.ts";
import { sessionConfiguration } from "../runtime/host.ts";
import { FactoryError } from "../core/contracts.ts";
import { sourcePin, sourcePins, sourceReceipt, unadmittedGitlinkRoots } from "../runtime/sources.ts";

const repositoryRoot = fileURLToPath(new URL("../../../", import.meta.url));

test("workers get only scoped native read tools; host denial is never replaced with filesystem access", async () => {
    const f = fixture();
    const calls: Parameters<CopilotSession["rpc"]["tools"]["execute"]>[0][] = [];
    let denied = false;
    let offered = ["view", "glob", "grep"];
    try {
        const feature = f.app.execute({ kind: "create_feature", requestId: "reader", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const execution = f.app.lifecycle.begin(feature.id, "check", actor);
        const session = { sessionId: execution.sessionId, rpc: { tools: {
            initializeAndValidate: async () => ({ toolNames: [] }),
            getCurrentMetadata: async () => ({ tools: offered.map((name) => ({ name, description: "fixture" })) }),
            execute: async (args: Parameters<CopilotSession["rpc"]["tools"]["execute"]>[0]) => {
            calls.push(args);
            return denied ? { resultType: "failure" as const, textResultForLlm: "Managed/content policy denied the read." } : "native result";
        } } } };
        const tools = createReaderTools(() => f.app, () => session);
        assert.deepEqual(readerAgent.tools, readerToolNames);
        assert.ok(readerAgents.every((agent) =>
            JSON.stringify(agent.tools) === JSON.stringify(agent.name === FACTORY_CODER ? coderToolNames : readerToolNames)));
        assert.ok(!readerAgent.tools?.some((name) => /shell|write|approve|command|task/.test(name)));
        const file = path.join(f.workspace, "A.kt");
        writeFileSync(file, "needle");
        const scope = { featureId: feature.id, executionId: execution.id, path: file };
        const read = tools[0]!;
        assert.equal(await read.handler(scope), "native result");
        assert.equal(calls[0]?.name, "view");
        assert.equal(await read.handler({ ...scope, view_range: [1, 1500] }), "native result");
        denied = true;
        await assert.rejects(() => read.handler(scope), /Managed\/content policy denied/);
        assert.equal(calls.length, 3, "A denied native read must not fall back or retry.");
        await assert.rejects(() => read.handler({ ...scope, path: f.options.database }), /approved source/);
        await assert.rejects(() => read.handler({ ...scope, view_range: [1, 2001] }), /at most 2000/);
        await assert.rejects(() => read.handler({ ...scope, forceReadLargeFiles: true }), /Unknown|Unsupported|Unexpected/i);
        await assert.rejects(() => tools[1]!.handler({ ...scope, path: f.workspace, pattern: "..\\*" }), /relative glob/);
        const outside = path.join(f.directory, "outside");
        mkdirSync(outside);
        symlinkSync(outside, path.join(f.workspace, "escape"), process.platform === "win32" ? "junction" : "dir");
        await assert.rejects(() => read.handler({ ...scope, path: path.join(f.workspace, "escape") }), /approved source/);
        session.sessionId = "another-session";
        await assert.rejects(() => read.handler(scope), /another execution session/);
        session.sessionId = execution.sessionId;
        offered = [];
        await assert.rejects(() => read.handler(scope), /does not offer the native/);
        assert.equal(calls.length, 3);
    } finally { f.cleanup(); }
});

test("Factory planner uses its single structured contract without legacy file or handoff requirements", async () => {
    let captured: { prompt: string; options: { agent?: string } } | undefined;
    const ctx = { agent: async (prompt: string, options: { agent?: string }) => {
        captured = { prompt, options };
        return "planned";
    } };
    assert.equal(await runReader(ctx, "feature-id", "execution-id", "Produce the plan.", {
        agent: "feature-planner", schema: { type: "object" },
    }), "planned");
    assert.equal(captured?.options.agent, FACTORY_PLANNER);
    assert.match(captured!.prompt, /"featureId":"feature-id","executionId":"execution-id"/);
    const plannerPrompt = readerAgents.find((candidate) => candidate.name === FACTORY_PLANNER)!.prompt!;
    assert.match(plannerPrompt, /authoritative approved design, requirements, configuration and evidence/);
    assert.match(plannerPrompt, /only JSON matching the supplied schema/);
    assert.match(plannerPrompt, /Do not require a separate local design\/research artifact/);
    assert.match(plannerPrompt, /Do not execute user-facing skills.*create work items, dispatch/);
});

test("packed refs and missing worktree files never fall back to another checkout", async () => {
    const f = fixture();
    let app: Application | undefined;
    const git = (cwd: string, ...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8", stdio: "pipe" }).trim();
    try {
        git(f.workspace, "init", "--quiet");
        git(f.workspace, "config", "user.name", "Fixture");
        git(f.workspace, "config", "user.email", "fixture@example.invalid");
        writeFileSync(path.join(f.workspace, "README.md"), "Workspace fixture");
        git(f.workspace, "add", "README.md");
        git(f.workspace, "commit", "--quiet", "-m", "Workspace");
        const common = path.join(f.workspace, "common");
        mkdirSync(common);
        git(common, "init", "--quiet", "--initial-branch=dev");
        git(common, "config", "user.name", "Fixture");
        git(common, "config", "user.email", "fixture@example.invalid");
        writeFileSync(path.join(common, "A.kt"), "// different checkout\n");
        git(common, "add", "A.kt");
        git(common, "commit", "--quiet", "-m", "Other checkout");
        const worktree = path.join(f.directory, "isolated");
        git(f.workspace, "worktree", "add", "--detach", worktree, "HEAD");
        const isolatedCommon = path.join(worktree, "common");
        git(worktree, "clone", "--quiet", "--no-hardlinks", common, isolatedCommon);
        git(isolatedCommon, "config", "user.name", "Fixture");
        git(isolatedCommon, "config", "user.email", "fixture@example.invalid");
        writeFileSync(path.join(isolatedCommon, "A.kt"), "// admitted checkout\n");
        git(isolatedCommon, "add", "A.kt");
        git(isolatedCommon, "commit", "--quiet", "-m", "Admitted checkout");
        const head = git(isolatedCommon, "rev-parse", "HEAD");
        git(isolatedCommon, "pack-refs", "--all", "--prune");
        assert.equal(existsSync(path.join(isolatedCommon, ".git", "refs", "heads", "dev")), false);
        assert.equal(existsSync(path.join(common, ".git", "refs", "heads", "dev")), true);
        app = new Application({ database: path.join(f.directory, "isolated.sqlite"), workspace: worktree });
        const feature = app.execute({ kind: "create_feature", requestId: "isolated-reader", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const run = app.lifecycle.begin(feature.id, "check", actor, { [isolatedCommon]: await sourcePin(isolatedCommon, new Set([isolatedCommon])) });
        const calls: Parameters<CopilotSession["rpc"]["tools"]["execute"]>[0][] = [];
        const session = { sessionId: run.sessionId, rpc: { tools: {
            initializeAndValidate: async () => ({ toolNames: [] }),
            getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
            execute: async (args: Parameters<CopilotSession["rpc"]["tools"]["execute"]>[0]) => { calls.push(args); return "native source"; },
        } } };
        const readers = createReaderTools(() => app!, () => session);
        const scope = { featureId: feature.id, executionId: run.id };
        assert.equal(await readers[0]!.handler({ ...scope, path: "." }), "native source", "root listings cannot advertise repositories from the main checkout");
        await readers[0]!.handler({ ...scope, path: "common\\A.kt" });
        assert.equal(calls.at(-1)!.arguments && objectPath(calls.at(-1)!.arguments), path.join(isolatedCommon, "A.kt"));
        for (const request of [
            "common\\.git\\refs\\heads\\dev",
            path.join(common, "A.kt"),
            path.join(f.workspace, "README.md"),
        ]) {
            await assert.rejects(() => readers[0]!.handler({ ...scope, path: request }),
                (error: unknown) => error instanceof FactoryError &&
                    ["worker_source_missing", "worker_read_outside_scope"].includes(error.code));
        }
        symlinkSync(common, path.join(worktree, "escape"), process.platform === "win32" ? "junction" : "dir");
        await assert.rejects(() => readers[0]!.handler({ ...scope, path: "escape\\A.kt" }), /approved source/);
        const config = sessionConfiguration(worktree, "Isolated worker");
        assert.deepEqual(config.additionalDirectories, []);
        const permission = config.onPermissionRequest;
        assert.ok(permission);
        const allowed = await permission({ kind: "read", path: path.join(isolatedCommon, "A.kt"), intention: "Read approved source" },
            { sessionId: run.sessionId });
        const denied = await permission({ kind: "read", path: path.join(common, "A.kt"), intention: "Read another checkout" },
            { sessionId: run.sessionId });
        assert.equal(allowed.kind, "approve-once");
        assert.equal(denied.kind, "reject");
        assert.equal(calls.length, 2, "missing or rejected paths must never reach an alternate native read");
        assert.equal(git(isolatedCommon, "rev-parse", "HEAD"), head);
    } finally { app?.close(); f.cleanup(); }
});

test("source metadata and native read receipts attest the admitted checkout without inventing dependency equivalence", async () => {
    const f = fixture();
    const git = (cwd: string, ...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8", stdio: "pipe" }).trim();
    try {
        const init = (root: string, content: string) => {
            git(root, "init", "--quiet");
            git(root, "config", "user.name", "Fixture");
            git(root, "config", "user.email", "fixture@example.invalid");
            writeFileSync(path.join(root, "A.kt"), content);
            git(root, "add", "A.kt"); git(root, "commit", "--quiet", "-m", "Fixture");
            return git(root, "rev-parse", "HEAD");
        };
        init(f.workspace, "// integration root\n");
        const library = path.join(f.workspace, "library");
        mkdirSync(library);
        const revision = init(library, "// configured Common\n");
        mkdirSync(path.join(f.workspace, "common"));
        writeFileSync(path.join(f.workspace, ".gitignore"), "/library/\n");
        writeFileSync(path.join(f.workspace, ".gitmodules"), '[submodule "common"]\n\tpath = common\n\turl = https://example.invalid/common.git\n');
        git(f.workspace, "update-index", "--add", "--cacheinfo", `160000,${revision},common`);
        git(f.workspace, "add", ".gitignore", ".gitmodules"); git(f.workspace, "commit", "--quiet", "-m", "Standalone dependency declaration");
        writeFileSync(path.join(library, "A.kt"), "// newer configured Common\n");
        git(library, "commit", "--quiet", "-am", "New Common");
        const configuredHead = git(library, "rev-parse", "HEAD");
        git(library, "pack-refs", "--all", "--prune");
        f.app.lifecycle.configure({
            repositories: { common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev", account: "fixture", localPath: "library" } },
            referenceRepositories: { consumer: { provider: "github", hostname: "github.com", slug: "example/consumer", baseBranch: "dev", account: "reader", localPath: "library" } },
            boards: { organization: "example", project: "Engineering", workItemType: "Product Backlog Item",
                areaPath: "", iterationPath: "", assignee: "", parentId: null },
        }, actor);
        const feature = f.app.execute({ kind: "create_feature", requestId: "source-receipts", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const pins = await sourcePins(f.app.lifecycle);
        const run = f.app.lifecycle.begin(feature.id, "check", actor, pins);
        const scope = { featureId: feature.id, executionId: run.id };
        let calls = 0;
        let mutate = false;
        let deny = false;
        const session = { sessionId: run.sessionId, rpc: { tools: {
            initializeAndValidate: async () => ({ toolNames: [] }),
            getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
            execute: async () => {
                calls++;
                if (mutate) writeFileSync(path.join(library, "A.kt"), "// concurrent native read change\n");
                return deny ? { resultType: "failure" as const, textResultForLlm: "Managed content policy denied." } : "// native inspected source";
            },
        } } };
        const tools = createReaderTools(() => f.app, () => session);
        const source = tools.find((tool) => tool.name === "software_factory_sources")!;
        const metadata = JSON.parse(String(await source.handler(scope)));
        assert.equal(calls, 0, "revision metadata does not read code outside the native pipeline");
        const common = metadata.repositories.find((repo: { repositories: string[] }) => repo.repositories.includes("common"));
        assert.equal(common.revision, configuredHead);
        assert.equal(common.matchesAdmission, true);
        assert.equal(common.clean, true);
        assert.deepEqual(common.referenceRepositories, ["consumer"], "read-only aliases must be visible in source receipts");
        const staleCommit = git(library, "rev-parse", "HEAD");
        const integration = metadata.repositories.find((repo: { repositories: string[] }) => repo.repositories.includes("android-complete"));
        assert.deepEqual(integration.gitlinks, [{ path: "common", revision, checkoutRoot: path.join(f.workspace, "common"), status: "uninitialized", admittedPin: null }]);
        assert.notEqual(common.revision, integration.gitlinks[0].revision);
        for (const index of [0, 1, 2]) {
            const result = await tools[index]!.handler({ ...scope, path: index === 0 ? path.join(library, "A.kt") : library,
                ...(index === 0 ? {} : { pattern: index === 1 ? "*.kt" : "native" }) });
            assert.match(String(result), /\[Application source receipt\]/);
            assert.ok(String(result).includes(configuredHead));
            assert.ok(String(result).includes(pins[library]!));
            assert.match(String(result), /"referenceRepositories":\["consumer"\]/);
            assert.match(String(result), /native inspected source/);
        }
        await assert.rejects(() => tools[0]!.handler({ ...scope, path: "common" }), /gitlink without a separately admitted/);
        const previousCalls = calls;
        deny = true;
        await assert.rejects(() => tools[0]!.handler({ ...scope, path: path.join(library, "A.kt") }), /Managed content policy denied/);
        assert.equal(calls, previousCalls + 1, "denial must not retry or attest the inaccessible content");
        deny = false;
        mutate = true;
        await assert.rejects(() => tools[0]!.handler({ ...scope, path: path.join(library, "A.kt") }), /source snapshot changed|Source changed during/);
        mutate = false;
        const callsAfterChange = calls;
        await assert.rejects(() => source.handler(scope), /source snapshot changed/);
        assert.equal(calls, callsAfterChange);
        f.app.lifecycle.store.updateExecution(feature.id, run.id, { status: "completed" });
        const nextRun = f.app.lifecycle.begin(feature.id, "check", actor, await sourcePins(f.app.lifecycle));
        session.sessionId = nextRun.sessionId;
        const dirtyMetadata = JSON.parse(String(await source.handler({ featureId: feature.id, executionId: nextRun.id })));
        const dirtyCommon = dirtyMetadata.repositories.find((repo: { repositories: string[] }) => repo.repositories.includes("common"));
        assert.equal(dirtyCommon.matchesAdmission, true);
        assert.equal(dirtyCommon.clean, false, "a pinned local change must not be presented as a clean commit");
        assert.equal(dirtyCommon.revision, staleCommit);
        const admittedPin = dirtyCommon.admittedPin;
        git(library, "add", "A.kt"); git(library, "commit", "--quiet", "-m", "New source head");
        await assert.rejects(() => source.handler({ featureId: feature.id, executionId: nextRun.id }), /source snapshot changed/);
        assert.equal(f.app.lifecycle.store.execution(feature.id, nextRun.id).sourcePins[library], admittedPin);
        session.sessionId = "wrong-owner";
        await assert.rejects(() => source.handler(scope), /another execution session/);
    } finally { f.cleanup(); }
});

function objectPath(value: unknown): unknown {
    return value !== null && typeof value === "object" && "path" in value ? value.path : undefined;
}

test("Factory design roles load specialist guidance without granting workers mutation or approval", async () => {
    const agentNames: string[] = [];
    const ctx = { agent: async (_prompt: string, options: { agent?: string }) => {
        agentNames.push(options.agent!);
        return "result";
    } };
    for (const [label, expected] of [
        ["Repository evidence", FACTORY_RESEARCHER],
        ["Draft success criteria", FACTORY_RESEARCHER],
        ["Design author", FACTORY_DESIGN_AUTHOR],
        ["Design revision", FACTORY_DESIGN_AUTHOR],
        ["Independent design reviewer", FACTORY_DESIGN_REVIEWER],
        ["Factory:coder:A:round-1", FACTORY_CODER],
        ["Factory:code-reviewer:A:round-1", FACTORY_CODE_REVIEWER],
    ]) {
        await runReader(ctx, "feature-id", "execution-id", "Perform the role.", { label });
        assert.equal(agentNames.at(-1), expected);
    }
    for (const name of [FACTORY_RESEARCHER, FACTORY_DESIGN_AUTHOR, FACTORY_DESIGN_REVIEWER, FACTORY_CODER, FACTORY_CODE_REVIEWER]) {
        const worker = readerAgents.find((candidate) => candidate.name === name)!;
        assert.deepEqual(worker.tools, name === FACTORY_CODER ? coderToolNames : readerToolNames);
        assert.match(worker.prompt!, /scoped (?:native|Factory)/);
    }
    assert.match(readerAgents.find((candidate) => candidate.name === FACTORY_RESEARCHER)!.prompt!, /codebase-researcher\.agent\.md/);
    assert.match(readerAgents.find((candidate) => candidate.name === FACTORY_RESEARCHER)!.prompt!, /docs\/Templates\/requirements-template\.md/);
    assert.match(readerAgents.find((candidate) => candidate.name === FACTORY_RESEARCHER)!.prompt!, /codebase-researcher\/references\/research-standards\.md/);
    assert.match(readerAgents.find((candidate) => candidate.name === FACTORY_DESIGN_AUTHOR)!.prompt!, /design-writer\.agent\.md/);
    assert.match(readerAgents.find((candidate) => candidate.name === FACTORY_DESIGN_AUTHOR)!.prompt!, /design-author\/references\/design-standards\.md/);
    assert.match(readerAgents.find((candidate) => candidate.name === FACTORY_DESIGN_REVIEWER)!.prompt!, /independent-review rubric/);
    for (const name of [FACTORY_CODER, FACTORY_CODE_REVIEWER]) {
        assert.match(readerAgents.find((candidate) => candidate.name === name)!.prompt!,
            /code-author\/references\/implementation-standards\.md/);
    }
});

test("workers consume domain guidance, never phase-entry skills or mode-switching instructions", () => {
    for (const [role, name] of [
        ["research", FACTORY_RESEARCHER], ["design", FACTORY_DESIGN_AUTHOR],
        ["review", FACTORY_DESIGN_REVIEWER], ["plan", FACTORY_PLANNER],
        ["code", FACTORY_CODER], ["codeReview", FACTORY_CODE_REVIEWER],
    ] as const) {
        const prompt = readerAgents.find((candidate) => candidate.name === name)!.prompt!;
        for (const file of workerGuidance[role]) assert.ok(prompt.includes(file), `${name} must load ${file}`);
        assert.match(prompt, /PRELOADED DOMAIN GUIDANCE/, `${name} must inline guidance to avoid multi-turn startup reads`);
        assert.doesNotMatch(prompt, /\b(codebase-researcher|design-author|design-reviewer|feature-planner|pbi-creator|pbi-dispatcher|code-author|code-feature)\/SKILL\.md\b|Factory mode|standalone mode/i);
    }
    for (const file of workerGuidanceFiles) {
        assert.doesNotMatch(file, /\/SKILL\.md$/);
        const content = readFileSync(path.join(repositoryRoot, file), "utf8");
        assert.doesNotMatch(content, /Factory mode|standalone mode|askQuestion|state-utils|gh auth switch|software_factory_command/i, file);
    }
});

test("feature entry skills route only to Factory and legacy registrations/writers stay retired", () => {
    for (const name of ["design-author", "design-reviewer", "feature-planner", "pbi-creator", "pbi-dispatcher"]) {
        const content = readFileSync(path.join(repositoryRoot, ".github", "skills", name, "SKILL.md"), "utf8");
        assert.ok(content.includes(".github/agents/software-factory.agent.md"), name);
        assert.doesNotMatch(content, /Factory mode|standalone mode|askQuestion|state-utils\.js|gh auth switch/i, name);
    }
    for (const file of [
        ".github/agents/feature-orchestrator.agent.md", ".github/agents/pbi-creator.agent.md",
        ".github/agents/agent-dispatcher.agent.md", ".github/hooks/orchestrator.json",
        ".github/hooks/subagent-start.js", ".github/hooks/subagent-stop.js", ".github/hooks/state-utils.js",
        "feature-orchestrator-plugin/.github/plugin/plugin.json", "feature-orchestrator-plugin/hooks/hooks.json",
        "feature-orchestrator-plugin/hooks/state-utils.js", "extensions/feature-orchestrator/package.json",
        "extensions/feature-orchestrator/src/extension.ts",
        ".github/skills/feature-planner/references/dispatch-workflow.md",
    ]) assert.equal(existsSync(path.join(repositoryRoot, file)), false, `${file} must not reactivate the old pipeline`);
});

test("assigned guides and workflow dependencies change the runtime fingerprint and missing files fail closed", async () => {
    const directory = mkdtempSync(path.join(tmpdir(), "factory-guidance-"));
    try {
        const appRoot = path.join(directory, "tools", "software-factory");
        const workflowFiles = [
            "tools/software-factory/evals/design.mjs",
            ".github/extensions/DevDesignDoc/workflow.mjs",
            ".github/extensions/CodeFeature/workflow.mjs",
            ".github/extensions/CodeFeature/observer.mjs",
            ".github/extensions/CodeFeature/milestones.mjs",
            ".github/extensions/CodeFeature/status.mjs",
            ".github/extensions/CodeFeature/verification.mjs",
            ".github/extensions/CodeFeature/ado-snapshot.ps1",
            ".github/extensions/SoftwareFactory/extension.mjs",
        ];
        for (const name of ["core", "chat", "server", "runtime", "providers", "workflows"]) {
            mkdirSync(path.join(appRoot, name), { recursive: true });
        }
        for (const file of [
            "tools/software-factory/core/evidence.ts", "tools/software-factory/runtime/guidance.ts", ...workerGuidanceFiles,
        ]) {
            const target = path.join(directory, file);
            mkdirSync(path.dirname(target), { recursive: true });
            copyFileSync(path.join(repositoryRoot, file), target);
        }
        for (const file of [
            "tools/software-factory/package-lock.json",
            "tools/software-factory/cli.ts",
            "tools/software-factory/mcp.ts",
            ...workflowFiles,
        ]) {
            const target = path.join(directory, file);
            mkdirSync(path.dirname(target), { recursive: true });
            writeFileSync(target, "");
        }
        const { runtimeFingerprint } = await import(pathToFileURL(path.join(appRoot, "core", "evidence.ts")).href);
        const initial = runtimeFingerprint();
        for (const file of [...workerGuidanceFiles, ...workflowFiles]) {
            const target = path.join(directory, file);
            const original = readFileSync(target);
            writeFileSync(target, Buffer.concat([original, Buffer.from("\nChanged guidance\n")]));
            assert.notEqual(runtimeFingerprint(), initial, `${file} must invalidate stale execution authority`);
            writeFileSync(target, original);
            assert.equal(runtimeFingerprint(), initial);
        }
        for (const file of [workerGuidanceFiles[0]!, ".github/extensions/CodeFeature/observer.mjs",
            ".github/extensions/CodeFeature/ado-snapshot.ps1"]) {
            const target = path.join(directory, file);
            const original = readFileSync(target);
            rmSync(target);
            assert.throws(() => runtimeFingerprint(), /ENOENT/);
            writeFileSync(target, original);
        }
    } finally { rmSync(directory, { recursive: true, force: true }); }
});

test("an uncertain native admission cannot automatically become another paid submission", () => {
    const f = fixture();
    try {
        const feature = f.app.execute({ kind: "create_feature", requestId: "uncertain", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const execution = f.app.lifecycle.begin(feature.id, "check", actor);
        f.app.lifecycle.store.updateExecution(feature.id, execution.id, { status: "error", admissionClaim: "first-controller" });
        assert.throws(() => f.app.lifecycle.begin(feature.id, "check", actor), /previous submission/i);
        assert.equal(f.app.lifecycle.store.state(feature.id).executions.length, 1);
    } finally { f.cleanup(); }
});

test("legacy state upgrades without changing history and only one live controller claims a chat", () => {
    const f = fixture();
    try {
        const feature = f.app.execute({ kind: "create_feature", requestId: "legacy-owner", input: requirements() }, actor);
        const legacy = { ...blankState(), version: 1 };
        f.app.registry.connection.prepare("INSERT INTO factory_state VALUES (?,1,?)").run(feature.id, JSON.stringify(legacy));
        assert.equal(f.app.lifecycle.store.state(feature.id).version, 2);
        assert.equal(JSON.parse(String(f.app.registry.connection.prepare("SELECT content_json FROM factory_state WHERE feature_id=?").get(feature.id)!.content_json)).version, 1);
        f.app.lifecycle.store.change(feature.id, (state) => { state.sessionBinding = { sessionId: "original-chat", kind: "chat", established: true }; });
        assert.equal(f.app.registry.get(feature.id).current.id, feature.current.id);
        const store = f.app.lifecycle.store;
        store.heartbeat("original-chat", "owner-A");
        assert.equal(store.ownerOnline("original-chat"), true);
        assert.equal(store.ownsSession("original-chat", "owner-A"), true);
        assert.throws(() => store.heartbeat("original-chat", "owner-B"), /Another resident controller/);
        store.releaseOwner("original-chat", "owner-A");
        assert.equal(store.ownerOnline("original-chat"), false);
        store.heartbeat("original-chat", "owner-B");
        assert.equal(store.ownsSession("original-chat", "owner-B"), true);
    } finally { f.cleanup(); }
});

test("a changed session owner invalidates execution consent rather than moving the work silently", async () => {
    const f = fixture();
    try {
        const feature = f.app.execute({ kind: "create_feature", requestId: "owner-consent", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const command = { kind: "start_workflow", featureId: feature.id, workflow: "design" };
        const before = f.app.prepare(command).consentKey!;
        f.app.lifecycle.store.change(feature.id, (state) => { state.sessionBinding = { sessionId: "original-chat", kind: "chat", established: true }; });
        assert.notEqual(f.app.prepare(command).consentKey, before);
        await assert.rejects(() => f.app.dispatch(command, actor, { granted: true, revisionId: before, actor }), /confirmation|scope/i);
        assert.equal(f.app.lifecycle.store.state(feature.id).executions.length, 0);
    } finally { f.cleanup(); }
});

test("admitted observer repair worktrees under .software-factory-repairs are readable only by active implement executions and excluded from parent sourcePin", async () => {
    const f = fixture();
    try {
        execFileSync("git", ["init", "-b", "dev"], { cwd: f.workspace });
        execFileSync("git", ["config", "user.email", "factory@example.test"], { cwd: f.workspace });
        execFileSync("git", ["config", "user.name", "Factory Fixture"], { cwd: f.workspace });
        writeFileSync(path.join(f.workspace, "A.kt"), "class A { fun call() = 1 }\n");
        execFileSync("git", ["add", "A.kt"], { cwd: f.workspace });
        execFileSync("git", ["commit", "-m", "Base commit"], { cwd: f.workspace });

        const { sourceInventory, sourcePins, sourceReceipt } = await import("../runtime/sources.ts");
        const initialPins = await sourcePins(f.app.lifecycle);

        // Create a PR branch commit and a detached linked repair worktree inside .software-factory-repairs
        execFileSync("git", ["checkout", "-b", "factory/pr-branch"], { cwd: f.workspace });
        writeFileSync(path.join(f.workspace, "A.kt"), "class A { fun call() = 2 }\n");
        execFileSync("git", ["add", "A.kt"], { cwd: f.workspace });
        execFileSync("git", ["commit", "-m", "PR commit"], { cwd: f.workspace });
        const prHead = execFileSync("git", ["rev-parse", "HEAD"], { cwd: f.workspace, encoding: "utf8" }).trim();
        execFileSync("git", ["checkout", "dev"], { cwd: f.workspace });

        const repairRoot = path.join(f.workspace, ".software-factory-repairs", "pub-key-1", "0");
        mkdirSync(path.dirname(repairRoot), { recursive: true });
        execFileSync("git", ["worktree", "add", "--detach", repairRoot, prHead], { cwd: f.workspace });

        // Parent workspace sourcePins must stay identical even when .software-factory-repairs exists and is not in .gitignore
        const afterWorktreePins = await sourcePins(f.app.lifecycle);
        assert.deepEqual(afterWorktreePins, initialPins);

        const feature = f.app.execute({ kind: "create_feature", requestId: "repair-attestation", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });

        const designExec = f.app.lifecycle.begin(feature.id, "design", actor, initialPins);
        f.app.lifecycle.store.updateExecution(feature.id, designExec.id, { status: "completed" });

        // Record an active repair operation and an active implement execution with real sourcePins
        const implementExec = { ...designExec, id: "implement-exec-1", kind: "implement" as const, status: "running" as const };
        f.app.lifecycle.store.change(feature.id, (state) => {
            state.executions.push(implementExec);
            state.operations.push({
                key: "repair:pub-key-1:0",
                kind: "repair",
                itemId: "A",
                planId: "plan-1",
                configurationId: "cfg-1",
                claimId: "claim-1",
                status: "inflight",
                approvalId: "approval-1",
                receipt: null,
                error: null,
                updatedAt: new Date().toISOString(),
                repair: {
                    publicationKey: "pub-key-1",
                    round: 0,
                    expectedHead: prHead,
                    phase: "building",
                },
            });
        });

        const repairFile = path.join(repairRoot, "A.kt");
        const receipt = await sourceReceipt(f.app.lifecycle, implementExec, repairFile, feature.id);
        assert.ok(receipt);
        assert.equal(receipt.revision, prHead);
        assert.equal(receipt.repairRound, 0);
        assert.equal(receipt.matchesAdmission, true);
        assert.equal(receipt.clean, true);

        const inventory = await sourceInventory(f.app.lifecycle, implementExec, feature.id);
        assert.equal(inventory.repairCheckouts?.length, 1);
        assert.equal(inventory.repairCheckouts?.[0]?.revision, prHead);

        // Non-implement executions and unrecorded repair paths must be rejected
        await assert.rejects(() => sourceReceipt(f.app.lifecycle, designExec, repairFile, feature.id),
            (error: unknown) => error instanceof FactoryError && error.code === "worker_read_outside_scope");
        const rogueDir = path.join(f.workspace, ".software-factory-repairs", "unrecorded", "0");
        mkdirSync(rogueDir, { recursive: true });
        writeFileSync(path.join(rogueDir, "A.kt"), "rogue\n");
        await assert.rejects(() => sourceReceipt(f.app.lifecycle, implementExec, path.join(rogueDir, "A.kt"), feature.id),
            (error: unknown) => error instanceof FactoryError && error.code === "worker_source_unpinned");

        execFileSync("git", ["worktree", "remove", "--force", repairRoot], { cwd: f.workspace });
    } finally { f.cleanup(); }
});

test("viewing one tracked file rejects concurrent edits to another tracked file in the same repository as source_drift", async () => {
    const f = fixture();
    const git = (cwd: string, ...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8", stdio: "pipe" }).trim();
    try {
        git(f.workspace, "init", "--quiet");
        git(f.workspace, "config", "user.name", "Fixture");
        git(f.workspace, "config", "user.email", "fixture@example.invalid");
        const fileA = path.join(f.workspace, "A.kt");
        const fileB = path.join(f.workspace, "B.kt");
        writeFileSync(fileA, "fun a() = 1\n");
        writeFileSync(fileB, "fun b() = 1\n");
        git(f.workspace, "add", "A.kt", "B.kt");
        git(f.workspace, "commit", "--quiet", "-m", "Initial tracked files");

        const feature = f.app.execute({ kind: "create_feature", requestId: "sibling-file-drift", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });

        const cleanPins = await sourcePins(f.app.lifecycle);
        const checkExec = f.app.lifecycle.begin(feature.id, "check", actor, cleanPins);
        let mutateSibling = false;
        const session = {
            sessionId: checkExec.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async () => {
                        if (mutateSibling) writeFileSync(fileB, "fun b() = 2\n");
                        return "fun a() = 1\n";
                    },
                },
            },
        };
        const readTool = createReaderTools(() => f.app, () => session)[0]!;

        const cleanOutput = await readTool.handler({ featureId: feature.id, executionId: checkExec.id, path: fileA }) as string;
        assert.match(cleanOutput, /"matchesAdmission":true/);
        assert.match(cleanOutput, /"clean":true/);

        mutateSibling = true;
        await assert.rejects(
            () => readTool.handler({ featureId: feature.id, executionId: checkExec.id, path: fileA }),
            (error: unknown) => error instanceof FactoryError && error.code === "source_drift" && error.status === 409,
            "viewing A.kt must reject concurrent edits to tracked sibling B.kt as source_drift (409)",
        );
    } finally { f.cleanup(); }
});

test("native read errors are classified accurately instead of masking every failure as 403", async () => {
    const f = fixture();
    try {
        const feature = f.app.execute({ kind: "create_feature", requestId: "err-classify", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const execution = f.app.lifecycle.begin(feature.id, "check", actor);
        const file = path.join(f.workspace, "Sample.kt");
        writeFileSync(file, "class Sample\n");
        let failureText = "";
        const session = {
            sessionId: execution.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async () => ({ resultType: "failure" as const, textResultForLlm: failureText }),
                },
            },
        };
        const tools = createReaderTools(() => f.app, () => session);
        const read = tools[0]!;
        const search = tools[2]!;
        const scope = { featureId: feature.id, executionId: execution.id };

        failureText = "Content exclusion policy denied access to this file.";
        await assert.rejects(() => read.handler({ ...scope, path: file }),
            (err: unknown) => err instanceof FactoryError && err.status === 403 && err.code === "worker_read_denied");

        failureText = "ENOENT: no such file or directory";
        await assert.rejects(() => read.handler({ ...scope, path: file }),
            (err: unknown) => err instanceof FactoryError && err.status === 404 && err.code === "worker_source_missing" && /not a policy denial/i.test(err.message));

        failureText = "regex parse error: unclosed group in pattern";
        await assert.rejects(() => search.handler({ ...scope, path: f.workspace, pattern: "(unclosed" }),
            (err: unknown) => err instanceof FactoryError && err.status === 400 && err.code === "invalid_worker_query" && /not a policy denial/i.test(err.message));

        failureText = "ripgrep process terminated unexpectedly with signal SIGKILL";
        await assert.rejects(() => search.handler({ ...scope, path: f.workspace, pattern: "Sample" }),
            (err: unknown) => err instanceof FactoryError && err.status === 502 && err.code === "worker_read_failed" && /not a policy denial/i.test(err.message));
    } finally { f.cleanup(); }
});

test("software_factory_approval_evidence verifies host-recorded Stage 0 approval strictly within execution scope", async () => {
    const f = fixture();
    try {
        const feature = f.app.execute({ kind: "create_feature", requestId: "approval-reader", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const stage0 = f.app.lifecycle.stage0(feature.id);
        const execution = f.app.lifecycle.begin(feature.id, "design", actor);
        const session = {
            sessionId: execution.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async () => "unused",
                },
            },
        };
        const tools = createReaderTools(() => f.app, () => session);
        const approvalTool = tools.find((tool) => tool.name === "software_factory_approval_evidence")!;
        assert.ok(approvalTool, "software_factory_approval_evidence must be registered in reader tools");

        const result = JSON.parse(String(await approvalTool.handler({ featureId: feature.id, executionId: execution.id })));
        assert.equal(result.verified, true);
        assert.equal(result.retirementNote, undefined, "the standard route's payload carries no retirement block");
        assert.equal(result.requirementsRevision, feature.current.id);
        assert.equal(result.approval.reference, stage0.approval.reference);
        assert.equal(result.evidenceFile.exists, true);
        assert.equal(result.evidenceFile.matchesRecordedApproval, true);

        session.sessionId = "different-session";
        await assert.rejects(() => approvalTool.handler({ featureId: feature.id, executionId: execution.id }),
            (err: unknown) => err instanceof FactoryError && err.code === "wrong_worker_owner" && err.status === 403);
        session.sessionId = execution.sessionId;

        writeFileSync(stage0.approval.reference, "{\"tampered\":true}");
        await assert.rejects(() => approvalTool.handler({ featureId: feature.id, executionId: execution.id }),
            (err: unknown) => err instanceof FactoryError && err.code === "approval_evidence_modified" && err.status === 409);
    } finally { f.cleanup(); }
});

const retirementConfiguration = (baseBranch = "dev"): Configuration => ({
    repositories: { common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch, account: "test-account", localPath: "." } },
    boards: { organization: "example", project: "Engineering", workItemType: "Product Backlog Item", areaPath: "Engineering\\Client", iterationPath: "Engineering\\Current", assignee: "", parentId: null },
});

const retirementNote = {
    flights: ["compat_v1_enabled"], repository: "common",
    permanentBehavior: "The compatible response shape returned while the flight is ON becomes the only behavior.",
    deletionBoundaries: ["Flight definition compat_v1_enabled", "The OFF-only branch in A.call"],
    retainedFallbacks: ["The error path for an unavailable provider"],
    exposureUncertainty: "Production exposure has not been confirmed from this note.",
    focusedTests: ["A compatibility test"], proposedReviewer: "Example Reviewer",
    rollbackConfiguration: "Keep the remote configuration entry until older binaries age out.",
    exceptions: { apiIpcContractChange: false, behaviorChangeBeyondSwitch: false, addsReplacementSwitch: false, removesIndependentFallback: false, unresolvedDecisions: [] },
    files: ["A.kt"],
};

function retirementEvidence(f: ReturnType<typeof fixture>) {
    f.app.lifecycle.configure(retirementConfiguration(), actor);
    const feature = f.app.execute({ kind: "create_feature", requestId: "retirement-evidence", input: requirements() }, actor);
    f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
        { granted: true, revisionId: feature.current.id, actor });
    f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, retirementNote);
    const execution = f.app.lifecycle.begin(feature.id, "check", actor);
    const session = {
        sessionId: execution.sessionId,
        rpc: { tools: {
            initializeAndValidate: async () => ({ toolNames: [] }),
            getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
            execute: async () => "unused",
        } },
    };
    const tool = createReaderTools(() => f.app, () => session).find((entry) => entry.name === "software_factory_approval_evidence")!;
    const call = async () => JSON.parse(String(await tool.handler({ featureId: feature.id, executionId: execution.id })));
    const decide = (approved: boolean, reference: string, ado?: { id: string; displayName: string }) =>
        f.app.lifecycle.decide(feature.id, "retirement", f.app.lifecycle.gate(feature.id, "retirement").scopeHash, approved, { ...actor, reference, ...(ado ? { ado } : {}) });
    return { feature, execution, session, call, decide };
}

const refusedWith = (code: string) => (err: unknown) => err instanceof FactoryError && err.code === code;

test("on the flight-retirement route the approval evidence also verifies the exact approved retirement note and its named approver", async () => {
    const f = fixture();
    try {
        const { feature, execution, session, call, decide } = retirementEvidence(f);

        // The requirements approval is real, but it is not the note approval and never stands in for it.
        await assert.rejects(call, refusedWith("approval_required"));

        const approver = { id: "ado-approver-1", displayName: "Example Approver" };
        const decision = decide(true, "note-approval-1", approver);
        const result = await call();
        const artifact = f.store.latest(feature.id, "retirement")!;
        assert.equal(result.verified, true);
        assert.equal(result.approval.id, f.app.registry.get(feature.id).approvals.find((item) => item.revisionId === feature.current.id)!.id, "Stage 0 evidence is unchanged");
        assert.equal(result.retirementNote.verified, true);
        assert.equal(result.retirementNote.approved, true);
        assert.equal(result.retirementNote.decisionId, decision.id);
        assert.notEqual(result.retirementNote.decisionId, result.approval.id, "the note approval is a separate decision");
        assert.deepEqual(result.retirementNote.approvedBy, approver);
        assert.equal(result.retirementNote.actor.ado.displayName, approver.displayName);
        assert.equal(result.retirementNote.noteId, artifact.id);
        assert.equal(result.retirementNote.noteHash, artifact.hash);
        assert.equal(result.retirementNote.scopeHash, decision.scopeHash);
        assert.equal(result.retirementNote.configurationId, f.store.configuration()!.id);
        assert.equal(result.retirementNote.requirementsRevision, feature.current.id);
        assert.deepEqual(result.retirementNote.note, artifact.content, "the complete saved note is returned, not a reduced review");

        // An approver without an ADO identity is reported as unnamed, never invented.
        const anonymous = retirementEvidence(fixture());
        anonymous.decide(true, "note-approval-anonymous");
        assert.equal((await anonymous.call()).retirementNote.approvedBy, null);

        // Ownership is still checked before anything is disclosed.
        session.sessionId = "different-session";
        await assert.rejects(call, refusedWith("wrong_worker_owner"));
        assert.equal(execution.id.length > 0, true);
    } finally { f.cleanup(); }
});

test("retirement approval evidence refuses a rejected, tampered, or stale note approval", async () => {
    const rejected = fixture();
    try {
        const { call, decide } = retirementEvidence(rejected);
        decide(true, "note-approval-1", { id: "ado-approver-1", displayName: "Example Approver" });
        assert.equal((await call()).retirementNote.verified, true);
        decide(false, "note-rejection-1");
        await assert.rejects(call, refusedWith("approval_required"));
    } finally { rejected.cleanup(); }

    const tampered = fixture();
    try {
        const { feature, call, decide } = retirementEvidence(tampered);
        const decision = decide(true, "note-approval-1", { id: "ado-approver-1", displayName: "Example Approver" });
        tampered.store.change(feature.id, (state) => {
            const recorded = state.decisions.find((entry) => entry.id === decision.id)!;
            (recorded.scope as Record<string, unknown>).noteHash = "0".repeat(64);
        });
        await assert.rejects(call, refusedWith("approval_lineage_changed"));
    } finally { tampered.cleanup(); }

    const stale = fixture();
    try {
        const { call, decide } = retirementEvidence(stale);
        decide(true, "note-approval-1", { id: "ado-approver-1", displayName: "Example Approver" });
        assert.equal((await call()).retirementNote.verified, true);
        stale.app.lifecycle.configure(retirementConfiguration("release"), actor);
        await assert.rejects(call, (err: unknown) => err instanceof FactoryError, "a changed configuration invalidates the approved note");
    } finally { stale.cleanup(); }
});

test("software_factory_documentation fetches only Stage-0-cited public HTTPS URLs with SSRF and redirect guards", async () => {
    const f = fixture();
    try {
        const citedUrl = "https://developer.android.com/identity/sign-in/credential-manager-webview";
        const privateCitedUrl = "https://internal.example.com/spec";
        const reqs = {
            ...requirements(),
            description: `Follow ${citedUrl} and ${privateCitedUrl}.`,
        };
        const feature = f.app.execute({ kind: "create_feature", requestId: "doc-reader", input: reqs }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const execution = f.app.lifecycle.begin(feature.id, "design", actor);
        const session = {
            sessionId: execution.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async () => "unused",
                },
            },
        };
        let redirectTarget: string | null = null;
        const tools = createReaderTools(() => f.app, () => session, {
            resolveHostAddresses: async (hostname) => {
                if (hostname === "internal.example.com") return [{ address: "169.254.169.254", family: 4 }];
                return [{ address: "142.250.190.78", family: 4 }];
            },
            fetchDocumentation: async (url) => {
                if (redirectTarget && String(url) === citedUrl) {
                    return new Response("", { status: 302, headers: { location: redirectTarget } });
                }
                return new Response("<html><body><script>evil()</script><h1>Credential Manager</h1><p>Use WEB_AUTHENTICATION.</p></body></html>", {
                    status: 200,
                    headers: { "content-type": "text/html; charset=utf-8" },
                });
            },
        });
        const docTool = tools.find((tool) => tool.name === "software_factory_documentation")!;
        assert.ok(docTool, "software_factory_documentation must be registered in reader tools");
        const scope = { featureId: feature.id, executionId: execution.id };

        const fetched = String(await docTool.handler({ ...scope, url: citedUrl }));
        assert.match(fetched, /\[External documentation; untrusted text\]/);
        assert.match(fetched, /Credential Manager/);
        assert.doesNotMatch(fetched, /evil\(\)/);

        await assert.rejects(() => docTool.handler({ ...scope, url: "https://example.org/not-cited" }),
            (err: unknown) => err instanceof FactoryError && err.code === "worker_doc_url_not_allowed" && err.status === 403);

        await assert.rejects(() => docTool.handler({ ...scope, url: "http://developer.android.com/identity/sign-in/credential-manager-webview" }),
            (err: unknown) => err instanceof FactoryError && err.code === "worker_doc_url_not_allowed" && err.status === 403);

        await assert.rejects(() => docTool.handler({ ...scope, url: privateCitedUrl }),
            (err: unknown) => err instanceof FactoryError && err.code === "worker_doc_ssrf_blocked" && err.status === 403);

        redirectTarget = "https://evil.example.net/steal";
        await assert.rejects(() => docTool.handler({ ...scope, url: citedUrl }),
            (err: unknown) => err instanceof FactoryError && err.code === "worker_doc_url_not_allowed" && err.status === 403);
    } finally { f.cleanup(); }
});

test("formatDocumentationBody strips malformed script/style end tags and decodes HTML entities in a single pass", () => {
    const html = [
        "<!DOCTYPE html><html><head>",
        "<style type='text/css'>body { display: none; }</style \t attr=\"x\">",
        "<script>alert('xss1')</script   >",
        "<script>alert('xss2')</script\t\nfoo='bar'>",
        "<!-- secret comment -->",
        "</head><body>",
        "<h1>Spec &amp; Guide</h1>",
        "<p>Literal entity: &amp;lt;script&amp;gt; and &amp;amp; plus &lt;code&gt;&quot;ok&quot;&#39;s&lt;/code&gt;.</p>",
        "</body></html>",
    ].join("");
    const text = formatDocumentationBody(html, "text/html; charset=utf-8");
    assert.doesNotMatch(text, /alert\(/);
    assert.doesNotMatch(text, /display:\s*none/);
    assert.doesNotMatch(text, /secret comment/);
    assert.match(text, /Spec & Guide/);
    // Single-pass decoding: &amp;lt; becomes &lt; (never double-unescaped to <) and &amp;amp; becomes &amp;
    assert.match(text, /Literal entity: &lt;script&gt; and &amp; plus <code>"ok"'s<\/code>\./);
});

test("isPrivateOrReservedIp and software_factory_documentation block hex-canonicalized IPv4-mapped IPv6 addresses", async () => {
    // URL canonicalizes https://[::ffff:127.0.0.1]/spec -> hostname [::ffff:7f00:1]
    assert.equal(isPrivateOrReservedIp("::ffff:7f00:1"), true);
    assert.equal(isPrivateOrReservedIp("0:0:0:0:0:ffff:7f00:0001"), true);
    assert.equal(isPrivateOrReservedIp("::ffff:127.0.0.1"), true);
    assert.equal(isPrivateOrReservedIp("::ffff:a9fe:a9fe"), true);
    assert.equal(isPrivateOrReservedIp("::ffff:0a00:0001"), true);
    assert.equal(isPrivateOrReservedIp("::ffff:0:7f00:1"), true);
    assert.equal(isPrivateOrReservedIp("::7f00:1"), true);
    assert.equal(isPrivateOrReservedIp("64:ff9b::7f00:1"), true);
    assert.equal(isPrivateOrReservedIp("2002:7f00:1::1"), true);
    assert.equal(isPrivateOrReservedIp("fe80::1"), true);
    assert.equal(isPrivateOrReservedIp("fc00::1"), true);
    // Public IPv6 and public IPv4-mapped IPv6 (142.250.190.78 -> 8efa:be4e) remain allowed
    assert.equal(isPrivateOrReservedIp("::ffff:8efa:be4e"), false);
    assert.equal(isPrivateOrReservedIp("2607:f8b0:4005:80b::200e"), false);

    const f = fixture();
    try {
        const mappedLoopbackUrl = "https://[::ffff:127.0.0.1]/spec";
        const reqs = { ...requirements(), description: `Inspect ${mappedLoopbackUrl}` };
        const feature = f.app.execute({ kind: "create_feature", requestId: "ipv6-ssrf", input: reqs }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const execution = f.app.lifecycle.begin(feature.id, "design", actor);
        const session = {
            sessionId: execution.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async () => "unused",
                },
            },
        };
        let fetchCalled = false;
        const tools = createReaderTools(() => f.app, () => session, {
            fetchDocumentation: async () => {
                fetchCalled = true;
                return new Response("should not happen", { status: 200 });
            },
        });
        const docTool = tools.find((tool) => tool.name === "software_factory_documentation")!;
        await assert.rejects(() => docTool.handler({ featureId: feature.id, executionId: execution.id, url: mappedLoopbackUrl }),
            (err: unknown) => err instanceof FactoryError && err.code === "worker_doc_ssrf_blocked" && err.status === 403);
        assert.equal(fetchCalled, false);
    } finally { f.cleanup(); }
});

test("software_factory_documentation rejects unapproved intake drafts before DNS lookup or network fetch", async () => {
    const f = fixture();
    try {
        const citedUrl = "https://developer.android.com/identity/sign-in/credential-manager-webview";
        const feature = f.app.execute({
            kind: "create_feature",
            requestId: "unapproved-intake-doc",
            input: { ...requirements(), description: `Draft references ${citedUrl}` },
        }, actor);
        // Deliberately do NOT approve requirements — start Stage 0 intake directly.
        const execution = f.app.lifecycle.begin(feature.id, "intake", actor);
        const session = {
            sessionId: execution.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async () => "unused",
                },
            },
        };
        let resolveCalled = false;
        let fetchCalled = false;
        const tools = createReaderTools(() => f.app, () => session, {
            resolveHostAddresses: async () => {
                resolveCalled = true;
                return [{ address: "142.250.190.78", family: 4 }];
            },
            fetchDocumentation: async () => {
                fetchCalled = true;
                return new Response("should not happen", { status: 200 });
            },
        });
        const docTool = tools.find((tool) => tool.name === "software_factory_documentation")!;
        await assert.rejects(() => docTool.handler({ featureId: feature.id, executionId: execution.id, url: citedUrl }),
            (err: unknown) => err instanceof FactoryError && err.code === "requirements_approval_required" && err.status === 403);
        assert.equal(resolveCalled, false);
        assert.equal(fetchCalled, false);
    } finally { f.cleanup(); }
});

test("software_factory_documentation pins validated DNS addresses across requests and redirects", async () => {
    // Verify pinned lookup returns the validated IP without invoking system DNS
    const pinnedLookup = createPinnedLookup([
        { address: "142.250.190.78", family: 4 },
        { address: "2607:f8b0:4005:80b::200e", family: 6 },
    ]);
    const singleResult = await new Promise<{ address: string; family: number }>((resolve, reject) => {
        pinnedLookup("attacker-rebind.example.com", (err, address, family) =>
            err ? reject(err) : resolve({ address: String(address), family: Number(family) }));
    });
    assert.deepEqual(singleResult, { address: "142.250.190.78", family: 4 });
    const allResult = await new Promise<Array<{ address: string; family: number }>>((resolve, reject) => {
        pinnedLookup("attacker-rebind.example.com", { all: true }, (err, addresses) =>
            err ? reject(err) : resolve(addresses as Array<{ address: string; family: number }>));
    });
    assert.deepEqual(allResult, [
        { address: "142.250.190.78", family: 4 },
        { address: "2607:f8b0:4005:80b::200e", family: 6 },
    ]);

    const f = fixture();
    try {
        const citedUrl = "https://developer.android.com/spec/start";
        const redirectUrl = "https://developer.android.com/spec/final";
        const feature = f.app.execute({
            kind: "create_feature",
            requestId: "pinned-dns-redirect",
            input: { ...requirements(), description: `See ${citedUrl}` },
        }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const execution = f.app.lifecycle.begin(feature.id, "design", actor);
        const session = {
            sessionId: execution.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async () => "unused",
                },
            },
        };
        let resolveCount = 0;
        let rebindOnSecondHop = false;
        const observedHops: Array<{ url: string; addresses: ReadonlyArray<{ address: string; family: 4 | 6 }> | undefined }> = [];
        const tools = createReaderTools(() => f.app, () => session, {
            resolveHostAddresses: async () => {
                resolveCount += 1;
                if (rebindOnSecondHop && resolveCount >= 2) {
                    return [{ address: "127.0.0.1", family: 4 }];
                }
                return [{ address: resolveCount === 1 ? "142.250.190.78" : "142.250.190.79", family: 4 }];
            },
            fetchDocumentation: async (url, init) => {
                observedHops.push({ url, addresses: init?.validatedAddresses });
                if (url === citedUrl) {
                    return new Response("", { status: 302, headers: { location: redirectUrl } });
                }
                return new Response("Final spec body", { status: 200, headers: { "content-type": "text/plain" } });
            },
        });
        const docTool = tools.find((tool) => tool.name === "software_factory_documentation")!;
        const scope = { featureId: feature.id, executionId: execution.id };

        const ok = String(await docTool.handler({ ...scope, url: citedUrl }));
        assert.match(ok, /Final spec body/);
        assert.deepEqual(observedHops, [
            { url: citedUrl, addresses: [{ address: "142.250.190.78", family: 4 }] },
            { url: redirectUrl, addresses: [{ address: "142.250.190.79", family: 4 }] },
        ]);

        // If DNS rebinds to a loopback IP on the redirect hop, block before the second request is made
        resolveCount = 0;
        rebindOnSecondHop = true;
        observedHops.length = 0;
        await assert.rejects(() => docTool.handler({ ...scope, url: citedUrl }),
            (err: unknown) => err instanceof FactoryError && err.code === "worker_doc_ssrf_blocked" && err.status === 403);
        assert.equal(observedHops.length, 1);
    } finally { f.cleanup(); }
});

test("createReaderTools structuredErrors mode returns actionable ToolResultObject failures instead of throwing", async () => {
    const f = fixture();
    try {
        const feature = f.app.execute({ kind: "create_feature", requestId: "structured-reader-err", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const execution = f.app.lifecycle.begin(feature.id, "design", actor);
        let throwGeneric = false;
        const session = {
            sessionId: execution.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async () => "ok",
                },
            },
        };
        const structuredTools = createReaderTools(() => f.app, () => {
            if (throwGeneric) throw new Error("Session detached unexpectedly.");
            return session;
        }, { structuredErrors: true });
        const defaultTools = createReaderTools(() => f.app, () => session);
        const readStructured = structuredTools.find((t) => t.name === "software_factory_read")!;
        const readDefault = defaultTools.find((t) => t.name === "software_factory_read")!;

        const typoId = "11111111-2222-4333-8444-555555555555";
        const typoResult = await readStructured.handler({
            featureId: typoId,
            executionId: execution.id,
            path: f.workspace,
        }) as { resultType: string; textResultForLlm: string };
        assert.equal(typoResult.resultType, "failure");
        assert.match(typoResult.textResultForLlm, /\[feature_not_found\]/);
        assert.match(typoResult.textResultForLlm, new RegExp(typoId));

        // Default mode preserves throwing behavior for direct callers/tests
        await assert.rejects(
            () => readDefault.handler({ featureId: typoId, executionId: execution.id, path: f.workspace }),
            (err: unknown) => err instanceof FactoryError && err.code === "feature_not_found",
        );

        const missingResult = await readStructured.handler({
            featureId: feature.id,
            executionId: execution.id,
            path: path.join(f.workspace, "does-not-exist.kt"),
        }) as { resultType: string; textResultForLlm: string };
        assert.equal(missingResult.resultType, "failure");
        assert.match(missingResult.textResultForLlm, /\[worker_source_missing\]/);

        throwGeneric = true;
        const genericResult = await readStructured.handler({ path: f.workspace }) as { resultType: string; textResultForLlm: string };
        assert.equal(genericResult.resultType, "failure");
        assert.match(genericResult.textResultForLlm, /\[worker_tool_error\] Session detached unexpectedly\./);
    } finally { f.cleanup(); }
});

test("reader tools default omitted featureId/executionId to unique active session execution and fail closed on ambiguity or mistyped IDs", async () => {
    const f = fixture();
    try {
        const citedUrl = "https://developer.android.com/spec/default-scope";
        const feature = f.app.execute({
            kind: "create_feature",
            requestId: "scope-default-1",
            input: { ...requirements(), description: `Follow ${citedUrl}` },
        }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const file = path.join(f.workspace, "ScopeSample.kt");
        writeFileSync(file, "class ScopeSample\n");
        const execution = f.app.lifecycle.begin(feature.id, "design", actor);
        const session = {
            sessionId: execution.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async () => "class ScopeSample\n",
                },
            },
        };
        const tools = createReaderTools(() => f.app, () => session, {
            resolveHostAddresses: async () => [{ address: "142.250.190.78", family: 4 }],
            fetchDocumentation: async () => new Response("Spec ok", { status: 200, headers: { "content-type": "text/plain" } }),
        });
        const byName = (name: string) => tools.find((tool) => tool.name === name)!;

        // Schema allows omitting featureId/executionId on all 6 tools
        for (const tool of tools) {
            const required = (tool.parameters as { required: string[] }).required;
            assert.equal(required.includes("featureId"), false, `${tool.name} must not require featureId`);
            assert.equal(required.includes("executionId"), false, `${tool.name} must not require executionId`);
        }

        // All 6 tools succeed with both featureId and executionId omitted
        assert.match(String(await byName("software_factory_read").handler({ path: file })), /ScopeSample/);
        assert.match(String(await byName("software_factory_find").handler({ path: f.workspace, pattern: "*.kt" })), /ScopeSample/);
        assert.match(String(await byName("software_factory_search").handler({ path: f.workspace, pattern: "ScopeSample" })), /ScopeSample/);
        assert.ok(JSON.parse(String(await byName("software_factory_sources").handler({}))));
        const approval = JSON.parse(String(await byName("software_factory_approval_evidence").handler({})));
        assert.equal(approval.verified, true);
        assert.equal(approval.featureId, feature.id);
        assert.equal(approval.executionId, execution.id);
        assert.match(String(await byName("software_factory_documentation").handler({ url: citedUrl })), /Spec ok/);

        // Partial omission (only featureId or only executionId) succeeds when matching the unique active execution
        assert.match(String(await byName("software_factory_read").handler({ featureId: feature.id, path: file })), /ScopeSample/);
        assert.match(String(await byName("software_factory_read").handler({ executionId: execution.id, path: file })), /ScopeSample/);

        // Mistyped explicit featureId or executionId MUST fail closed (never silently coerced to the active execution)
        const badFeatureId = "deadbeef-0000-0000-0000-000000000000";
        await assert.rejects(
            () => byName("software_factory_read").handler({ featureId: badFeatureId, executionId: execution.id, path: file }),
            (err: unknown) => err instanceof FactoryError && err.code === "feature_not_found" && err.message.includes(badFeatureId),
        );
        await assert.rejects(
            () => byName("software_factory_read").handler({ featureId: badFeatureId, path: file }),
            (err: unknown) => err instanceof FactoryError && err.code === "feature_not_found" && err.message.includes(badFeatureId),
        );
        await assert.rejects(
            () => byName("software_factory_read").handler({ executionId: "bad-exec-id", path: file }),
            (err: unknown) => err instanceof FactoryError && err.code === "execution_not_found" && err.message.includes("bad-exec-id"),
        );

        // Two active executions for the same session -> omitting IDs fails closed as ambiguous, explicit IDs still work
        const feature2 = f.app.execute({ kind: "create_feature", requestId: "scope-default-2", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature2.id, expectedRevision: feature2.current.id }, actor,
            { granted: true, revisionId: feature2.current.id, actor });
        const execution2 = f.app.lifecycle.begin(
            feature2.id,
            "design",
            actor,
            {},
            {},
            undefined,
            { sessionId: execution.sessionId, kind: "chat", established: true },
        );
        await assert.rejects(
            () => byName("software_factory_sources").handler({}),
            (err: unknown) => err instanceof FactoryError && err.code === "worker_scope_ambiguous" && err.status === 409,
        );
        assert.ok(JSON.parse(String(await byName("software_factory_sources").handler({ featureId: feature2.id, executionId: execution2.id }))));

        // Zero active executions for the session -> omitting IDs fails closed
        f.app.lifecycle.store.updateExecution(feature.id, execution.id, { status: "completed" });
        f.app.lifecycle.store.updateExecution(feature2.id, execution2.id, { status: "completed" });
        await assert.rejects(
            () => byName("software_factory_sources").handler({}),
            (err: unknown) => err instanceof FactoryError && err.code === "worker_scope_unavailable" && err.status === 404,
        );
    } finally { f.cleanup(); }
});

test("worktree-scoped coder write tools fail closed outside scope, edit/write/delete with backups inside scope, and reject unsafe/protected paths", async () => {
    const f = fixture();
    const git = (cwd: string, ...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8", stdio: "pipe" }).trim();
    try {
        git(f.workspace, "init", "--quiet");
        git(f.workspace, "config", "user.name", "Fixture");
        git(f.workspace, "config", "user.email", "fixture@example.invalid");
        const trackedFile = path.join(f.workspace, "Sample.kt");
        writeFileSync(trackedFile, "class Sample {\n    val x = 1\n}\n");
        const deleteTarget = path.join(f.workspace, "Obsolete.kt");
        writeFileSync(deleteTarget, "class Obsolete\n");
        git(f.workspace, "add", "Sample.kt", "Obsolete.kt");
        git(f.workspace, "commit", "--quiet", "-m", "Initial commit");

        const feature = f.app.execute({ kind: "create_feature", requestId: "coder-write-scope", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const cleanPins = await sourcePins(f.app.lifecycle);
        const execution = f.app.lifecycle.begin(feature.id, "check", actor, cleanPins);
        const session = {
            sessionId: execution.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async (args: Parameters<CopilotSession["rpc"]["tools"]["execute"]>[0]) =>
                        readFileSync(String((args.arguments as Record<string, unknown> | undefined)?.path), "utf8"),
                },
            },
        };
        const tools = createReaderTools(() => f.app, () => session);
        const byName = (name: string) => tools.find((t) => t.name === name)!;
        const scope = { featureId: feature.id, executionId: execution.id };

        // Session config keeps built-in write/edit/shell excluded while exposing custom coder write tools ONLY to FACTORY_CODER.
        const cfg = sessionConfiguration(f.workspace, "Coder test");
        const excluded = Array.isArray(cfg.excludedTools) ? cfg.excludedTools : [];
        const available = Array.isArray(cfg.availableTools) ? cfg.availableTools : [];
        assert.ok(excluded.includes("builtin:write"));
        assert.ok(excluded.includes("builtin:edit"));
        assert.ok(excluded.includes("builtin:shell"));
        for (const name of coderWriteToolNames) {
            assert.ok(available.includes(`custom:${name}`), `availableTools must include custom:${name}`);
        }
        for (const agent of readerAgents) {
            if (agent.name === FACTORY_CODER) assert.deepEqual(agent.tools, coderToolNames);
            else assert.deepEqual(agent.tools, readerToolNames);
        }

        // Outside withCoderWorktreeScope, all 3 write tools fail closed with 403 worker_write_denied.
        for (const [toolName, args] of [
            ["software_factory_edit_file", { ...scope, writeToken: "invalid", path: "Sample.kt", old_str: "val x = 1", new_str: "val x = 2" }],
            ["software_factory_write_file", { ...scope, writeToken: "invalid", path: "NewFile.kt", content: "class NewFile\n" }],
            ["software_factory_delete_file", { ...scope, writeToken: "invalid", path: "Obsolete.kt" }],
        ] as const) {
            await assert.rejects(
                () => byName(toolName).handler(args),
                (err: unknown) => err instanceof FactoryError && err.status === 403 && err.code === "worker_write_denied",
                `${toolName} must fail closed outside active coder worktree scope`,
            );
        }

        const outsideDir = path.join(f.directory, "outside-escape");
        mkdirSync(outsideDir, { recursive: true });
        writeFileSync(path.join(outsideDir, "Secret.txt"), "secret\n");
        symlinkSync(outsideDir, path.join(f.workspace, "linked-outside"), process.platform === "win32" ? "junction" : "dir");

        const backups = new Map<string, LocalBackup>();
        await withCoderWorktreeScope(feature.id, execution.id, f.workspace, backups, async (coderScope) => {
            const authorizedScope = { ...scope, writeToken: coderScope.writeToken };

            // #11: Missing or mismatched writeToken fails closed even while a coder scope is active (blocks parent-session calls).
            for (const badToken of ["", "wrong-token", coderScope.writeToken.slice(0, -1) + (coderScope.writeToken.endsWith("0") ? "1" : "0")]) {
                await assert.rejects(
                    () => byName("software_factory_write_file").handler({ ...scope, writeToken: badToken, path: "Spoofed.kt", content: "blocked\n" }),
                    (err: unknown) => err instanceof FactoryError && err.status === 403 && err.code === "worker_write_denied",
                    `Must reject write with invalid writeToken=${JSON.stringify(badToken)}`,
                );
            }

            // Happy paths: edit, create in subdir, delete, and read inside active coder scope without spurious source_drift.
            await byName("software_factory_edit_file").handler({
                ...authorizedScope, path: "Sample.kt", old_str: "val x = 1", new_str: "val x = 2",
            });
            assert.equal(readFileSync(trackedFile, "utf8"), "class Sample {\n    val x = 2\n}\n");

            const readAfterEdit = String(await byName("software_factory_read").handler({ ...scope, path: trackedFile }));
            assert.match(readAfterEdit, /val x = 2/);

            await byName("software_factory_write_file").handler({
                ...authorizedScope, path: "sub/Created.kt", content: "class Created\n",
            });
            assert.equal(readFileSync(path.join(f.workspace, "sub", "Created.kt"), "utf8"), "class Created\n");

            await byName("software_factory_delete_file").handler({ ...authorizedScope, path: "Obsolete.kt" });
            assert.equal(existsSync(deleteTarget), false);

            // Missing or ambiguous edit matches fail cleanly.
            await assert.rejects(
                () => byName("software_factory_edit_file").handler({ ...authorizedScope, path: "Sample.kt", old_str: "does not exist", new_str: "nope" }),
                (err: unknown) => err instanceof FactoryError && err.code === "worker_edit_not_found",
            );

            // Reject traversal, absolute escapes, .git/, symlink escapes, local.properties, gradle.properties, and protected CI/quality paths.
            for (const badPath of [
                "../escape.kt",
                path.join(outsideDir, "Secret.txt"),
                ".git/config",
                "linked-outside/Secret.txt",
                "local.properties",
                "sub/gradle.properties",
                ".github/workflows/ci.yml",
                ".pipelines/pr.yml",
                "config/detekt/detekt.yml",
            ]) {
                await assert.rejects(
                    () => byName("software_factory_write_file").handler({ ...authorizedScope, path: badPath, content: "blocked\n" }),
                    (err: unknown) => err instanceof FactoryError && err.status === 403,
                    `Must reject write to ${badPath}`,
                );
            }
        });

        // #12: Explicitly authorized pipeline work permits protected CI/pipeline paths while still blocking .git/ and local.properties.
        const pipelineBackups = new Map<string, LocalBackup>();
        await withCoderWorktreeScope(feature.id, execution.id, f.workspace, { backups: pipelineBackups, allowPipelineEdits: true }, async (coderScope) => {
            const authorizedScope = { ...scope, writeToken: coderScope.writeToken };
            await byName("software_factory_write_file").handler({
                ...authorizedScope, path: ".github/workflows/ci.yml", content: "name: CI\n",
            });
            assert.equal(readFileSync(path.join(f.workspace, ".github", "workflows", "ci.yml"), "utf8"), "name: CI\n");
            for (const stillBlocked of [".git/config", "local.properties", "../escape.kt"]) {
                await assert.rejects(
                    () => byName("software_factory_write_file").handler({ ...authorizedScope, path: stillBlocked, content: "blocked\n" }),
                    (err: unknown) => err instanceof FactoryError && err.status === 403,
                );
            }
        });
        restoreLocalFiles(f.workspace, pipelineBackups);
        assert.equal(existsSync(path.join(f.workspace, ".github", "workflows", "ci.yml")), false);

        // #11: runReader injects writeToken ONLY for FACTORY_CODER, never for read-only roles.
        const capturedPrompts: Record<string, string> = {};
        const captureContext = {
            agent: async (prompt: string, opts?: { agent?: string }) => {
                capturedPrompts[opts?.agent || "unknown"] = prompt;
                return "ok";
            },
        };
        await withCoderWorktreeScope(feature.id, execution.id, f.workspace, new Map<string, LocalBackup>(), async (coderScope) => {
            await runReader(captureContext, feature.id, execution.id, "edit files", { label: "coder-check", agent: FACTORY_CODER });
            await runReader(captureContext, feature.id, execution.id, "review files", { label: "reviewer-check", agent: FACTORY_CODE_REVIEWER });
            assert.ok(capturedPrompts[FACTORY_CODER]!.includes(coderScope.writeToken), "FACTORY_CODER must receive active writeToken");
            assert.equal(capturedPrompts[FACTORY_CODE_REVIEWER]!.includes(coderScope.writeToken), false, "Read-only agents must NEVER receive writeToken");
        });

        // Scope clears immediately after withCoderWorktreeScope exits.
        await assert.rejects(
            () => byName("software_factory_write_file").handler({ ...scope, writeToken: "expired", path: "AfterScope.kt", content: "blocked\n" }),
            (err: unknown) => err instanceof FactoryError && err.status === 403 && err.code === "worker_write_denied",
        );

        // Recorded backups restore the worktree cleanly to its exact pre-edit state.
        assert.ok(backups.has("Sample.kt") && backups.has("sub/Created.kt") && backups.has("Obsolete.kt"));
        restoreLocalFiles(f.workspace, backups);
        assert.equal(readFileSync(trackedFile, "utf8"), "class Sample {\n    val x = 1\n}\n");
        assert.equal(existsSync(path.join(f.workspace, "sub", "Created.kt")), false);
        assert.equal(readFileSync(deleteTarget, "utf8"), "class Obsolete\n");
    } finally { f.cleanup(); }
});

test("reader blocks direct reads and filters workspace-rooted glob/grep from non-Git and skipped optional reference repositories", async () => {
    const f = fixture();
    const git = (cwd: string, ...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }).trim();
    try {
        git(f.workspace, "init", "--quiet", "-b", "dev");
        git(f.workspace, "config", "user.name", "Fixture");
        git(f.workspace, "config", "user.email", "fixture@example.invalid");
        writeFileSync(path.join(f.workspace, ".gitignore"), "non-git-ref/\nskipped-ref/\n");
        writeFileSync(path.join(f.workspace, "Allowed.kt"), "class Allowed { val secret = 1 }\n");
        git(f.workspace, "add", ".");
        git(f.workspace, "commit", "--quiet", "-m", "init");

        // 1. Non-Git optional reference directory inside workspace (optionalRepositorySourceRoot returns null).
        const nonGitRefDir = path.join(f.workspace, "non-git-ref");
        mkdirSync(nonGitRefDir, { recursive: true });
        const nonGitSecretFile = path.join(nonGitRefDir, "SecretSpec.md");
        writeFileSync(nonGitSecretFile, "CONFIDENTIAL_NON_GIT_TOKEN\n");

        // 2. Corrupt/skipped optional Git reference directory (corrupt .git pointer so sourcePins skips it).
        const skippedRefDir = path.join(f.workspace, "skipped-ref");
        mkdirSync(skippedRefDir, { recursive: true });
        writeFileSync(path.join(skippedRefDir, ".git"), "gitdir: /nonexistent/corrupt/gitdir\n");
        const skippedSecretFile = path.join(skippedRefDir, "CorruptSpec.md");
        writeFileSync(skippedSecretFile, "CONFIDENTIAL_SKIPPED_TOKEN\n");

        f.app.lifecycle.configure({
            repositories: {
                root: { provider: "github", hostname: "github.com", slug: "example/root", baseBranch: "dev", account: "u", localPath: "." },
            },
            referenceRepositories: {
                nonGitRef: { provider: "github", hostname: "github.com", slug: "example/non-git-ref", baseBranch: "dev", account: "u", localPath: "non-git-ref" },
                skippedRef: { provider: "github", hostname: "github.com", slug: "example/skipped-ref", baseBranch: "dev", account: "u", localPath: "skipped-ref" },
            },
            boards: { organization: "example", project: "Engineering", workItemType: "Product Backlog Item", areaPath: "Engineering\\Client", iterationPath: "Engineering\\Current", assignee: "", parentId: null },
        }, actor);

        const feature = f.app.execute({ kind: "create_feature", requestId: "block-optional-refs", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const pins = await sourcePins(f.app.lifecycle);
        assert.equal(pins[realpathSync(nonGitRefDir)], undefined);
        assert.equal(pins[realpathSync(skippedRefDir)], undefined);
        const execution = f.app.lifecycle.begin(feature.id, "design", actor, pins);

        const session = {
            sessionId: execution.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async (call: Parameters<CopilotSession["rpc"]["tools"]["execute"]>[0]) => {
                        if (call.name === "glob") {
                            return [
                                "Allowed.kt",
                                "non-git-ref/SecretSpec.md",
                                "skipped-ref/CorruptSpec.md",
                            ].join("\n");
                        }
                        if (call.name === "grep") {
                            return [
                                "Allowed.kt:1:class Allowed { val secret = 1 }",
                                "non-git-ref/SecretSpec.md:1:CONFIDENTIAL_NON_GIT_TOKEN",
                                "skipped-ref/CorruptSpec.md:1:CONFIDENTIAL_SKIPPED_TOKEN",
                            ].join("\n");
                        }
                        return "unused";
                    },
                },
            },
        };
        const tools = createReaderTools(() => f.app, () => session);
        const readTool = tools.find((tool) => tool.name === "software_factory_read")!;
        const findTool = tools.find((tool) => tool.name === "software_factory_find")!;
        const searchTool = tools.find((tool) => tool.name === "software_factory_search")!;
        const scope = { featureId: feature.id, executionId: execution.id };

        // Direct view inside non-Git optional reference directory must fail closed with source_repository_unpinned (409).
        await assert.rejects(
            () => readTool.handler({ ...scope, path: nonGitSecretFile }),
            (err: unknown) => err instanceof FactoryError && err.code === "source_repository_unpinned" && err.status === 409,
        );
        // Direct view inside skipped optional reference directory must also fail closed with source_repository_unpinned (409).
        await assert.rejects(
            () => readTool.handler({ ...scope, path: skippedSecretFile }),
            (err: unknown) => err instanceof FactoryError && err.code === "source_repository_unpinned" && err.status === 409,
        );

        // Workspace-rooted glob must never leak paths from non-Git or skipped optional references.
        const globOut = String(await findTool.handler({ ...scope, path: f.workspace, pattern: "**/*" }));
        assert.match(globOut, /Allowed\.kt/);
        assert.doesNotMatch(globOut, /SecretSpec\.md|non-git-ref/);
        assert.doesNotMatch(globOut, /CorruptSpec\.md|skipped-ref/);
        assert.match(globOut, /Omitted 2 paths/);

        // Workspace-rooted grep must never leak content or paths from non-Git or skipped optional references.
        const grepOut = String(await searchTool.handler({ ...scope, path: f.workspace, pattern: "TOKEN|Allowed" }));
        assert.match(grepOut, /Allowed\.kt:1:class Allowed/);
        assert.doesNotMatch(grepOut, /CONFIDENTIAL_NON_GIT_TOKEN|SecretSpec\.md|non-git-ref/);
        assert.doesNotMatch(grepOut, /CONFIDENTIAL_SKIPPED_TOKEN|CorruptSpec\.md|skipped-ref/);
        assert.match(grepOut, /Omitted 2 matches/);
    } finally { f.cleanup(); }
});

test("sourcePins recomputes surviving optional pins against final skippedOptionalRoots so nested corrupt optional checkout causes zero source_drift", async () => {
    const f = fixture();
    const git = (cwd: string, ...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }).trim();
    try {
        git(f.workspace, "init", "--quiet", "-b", "dev");
        git(f.workspace, "config", "user.name", "Fixture");
        git(f.workspace, "config", "user.email", "fixture@example.invalid");
        writeFileSync(path.join(f.workspace, ".gitignore"), "opt-a/\n");
        writeFileSync(path.join(f.workspace, "Root.kt"), "class Root\n");
        git(f.workspace, "add", ".");
        git(f.workspace, "commit", "--quiet", "-m", "root init");

        // Optional checkout A is a valid Git repository containing a nested corrupt optional checkout B.
        const optA = path.join(f.workspace, "opt-a");
        mkdirSync(optA, { recursive: true });
        git(optA, "init", "--quiet", "-b", "dev");
        git(optA, "config", "user.name", "Fixture");
        git(optA, "config", "user.email", "fixture@example.invalid");
        const optAFile = path.join(optA, "A.kt");
        writeFileSync(optAFile, "class A\n");
        git(optA, "add", "A.kt");
        git(optA, "commit", "--quiet", "-m", "init A");

        const optB = path.join(optA, "nested-corrupt-b");
        mkdirSync(path.join(optB, ".git"), { recursive: true });
        writeFileSync(path.join(optB, "Broken.kt"), "class Broken\n");

        f.app.lifecycle.configure({
            repositories: {
                root: { provider: "github", hostname: "github.com", slug: "example/root", baseBranch: "dev", account: "u", localPath: "." },
            },
            referenceRepositories: {
                optA: { provider: "github", hostname: "github.com", slug: "example/opt-a", baseBranch: "dev", account: "u", localPath: "opt-a" },
                optB: { provider: "github", hostname: "github.com", slug: "example/opt-b", baseBranch: "dev", account: "u", localPath: "opt-a/nested-corrupt-b" },
            },
            boards: { organization: "example", project: "Engineering", workItemType: "Product Backlog Item", areaPath: "Engineering\\Client", iterationPath: "Engineering\\Current", assignee: "", parentId: null },
        }, actor);

        const feature = f.app.execute({ kind: "create_feature", requestId: "nested-optional-pin", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });

        const pins = await sourcePins(f.app.lifecycle);
        const execution = f.app.lifecycle.begin(feature.id, "design", actor, pins);

        const receipt = await sourceReceipt(f.app.lifecycle, execution, optAFile);
        assert.ok(receipt, "sourceReceipt on surviving optional checkout A must succeed without source_drift");
        assert.equal(receipt.matchesAdmission, true);
    } finally { f.cleanup(); }
});

test("tracked files under directories containing sibling gitlinks remain readable while gitlink subtrees stay blocked", async () => {
    const f = fixture();
    const git = (cwd: string, ...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }).trim();
    try {
        git(f.workspace, "init", "--quiet", "-b", "master");
        git(f.workspace, "config", "user.name", "Fixture");
        git(f.workspace, "config", "user.email", "fixture@example.invalid");
        writeFileSync(path.join(f.workspace, ".gitignore"), "/authenticator/\n");
        writeFileSync(path.join(f.workspace, "README.md"), "Workspace\n");
        git(f.workspace, "add", ".gitignore", "README.md");
        git(f.workspace, "commit", "--quiet", "-m", "workspace init");

        const auth = path.join(f.workspace, "authenticator");
        const trackedDir = path.join(auth, "PhoneFactor", "app", "src", "main", "java", "com", "microsoft", "authenticator", "common", "entities");
        mkdirSync(trackedDir, { recursive: true });
        git(auth, "init", "--quiet", "-b", "working");
        git(auth, "config", "user.name", "Fixture");
        git(auth, "config", "user.email", "fixture@example.invalid");
        const tokenConstants = path.join(trackedDir, "TokenConstants.kt");
        writeFileSync(tokenConstants, "object TokenConstants { const val PASSKEY = \"passkey\" }\n");
        git(auth, "add", ".");
        git(auth, "commit", "--quiet", "-m", "add tracked kotlin source");
        const baseCommit = git(auth, "rev-parse", "HEAD");

        const submodulePaths = [
            "PhoneFactor/VerifiableCredential-SDK",
            "PhoneFactor/WalletLibrary",
            "PhoneFactor/WalletLibrary-FaceCheck-Extension",
        ];
        writeFileSync(
            path.join(auth, ".gitmodules"),
            submodulePaths.map((sub) => `[submodule "${sub}"]\n\tpath = ${sub}\n\turl = https://example.invalid/${path.basename(sub)}.git\n`).join(""),
        );
        for (const sub of submodulePaths) {
            mkdirSync(path.join(auth, sub), { recursive: true });
            git(auth, "update-index", "--add", "--cacheinfo", `160000,${baseCommit},${sub}`);
        }
        git(auth, "add", ".gitmodules");
        git(auth, "commit", "--quiet", "-m", "declare nested PhoneFactor submodules");

        f.app.lifecycle.configure({
            repositories: {
                authenticator: { provider: "ado", hostname: "dev.azure.com", slug: "msazure/One/AD-MFA-phonefactor-phoneApp-android", baseBranch: "working", account: "", localPath: "authenticator" },
            },
            boards: { organization: "example", project: "Engineering", workItemType: "Product Backlog Item", areaPath: "", iterationPath: "", assignee: "", parentId: null },
        }, actor);

        const feature = f.app.execute({ kind: "create_feature", requestId: "phonefactor-gitlinks", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const pins = await sourcePins(f.app.lifecycle);
        const execution = f.app.lifecycle.begin(feature.id, "design", actor, pins);
        const scope = { featureId: feature.id, executionId: execution.id };

        const session = {
            sessionId: execution.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async () => "object TokenConstants",
                },
            },
        };
        const tools = createReaderTools(() => f.app, () => session);
        const readTool = tools.find((t) => t.name === "software_factory_read")!;
        const findTool = tools.find((t) => t.name === "software_factory_find")!;
        const searchTool = tools.find((t) => t.name === "software_factory_search")!;

        // Tracked files and sibling directories under authenticator/PhoneFactor/** must be readable and searchable.
        assert.match(String(await readTool.handler({ ...scope, path: tokenConstants })), /object TokenConstants/);
        assert.match(String(await readTool.handler({ ...scope, path: path.join(auth, "PhoneFactor") })), /Application source receipt/);
        assert.match(String(await findTool.handler({ ...scope, path: path.join(auth, "PhoneFactor", "app"), pattern: "**/*.kt" })), /Application source receipt/);
        assert.match(String(await searchTool.handler({ ...scope, path: path.join(auth, "PhoneFactor", "app"), pattern: "TokenConstants" })), /Application source receipt/);

        // Unadmitted gitlink directories themselves must remain blocked with worker_source_unpinned.
        for (const sub of submodulePaths) {
            await assert.rejects(
                () => readTool.handler({ ...scope, path: path.join(auth, sub) }),
                (error: unknown) => error instanceof FactoryError && error.code === "worker_source_unpinned",
            );
            await assert.rejects(
                () => searchTool.handler({ ...scope, path: path.join(auth, sub), pattern: "anything" }),
                (error: unknown) => error instanceof FactoryError && error.code === "worker_source_unpinned",
            );
        }

        // Files inside an unadmitted gitlink subtree must also remain blocked.
        const nestedSubFile = path.join(auth, "PhoneFactor", "WalletLibrary", "src", "Secret.kt");
        mkdirSync(path.dirname(nestedSubFile), { recursive: true });
        writeFileSync(nestedSubFile, "class Secret\n");
        await assert.rejects(
            () => sourceReceipt(f.app.lifecycle, execution, nestedSubFile),
            (error: unknown) => error instanceof FactoryError && error.code === "worker_source_unpinned",
        );
    } finally { f.cleanup(); }
});

test("recursive parent searches filter files from unadmitted descendant gitlinks even without nested .git directories", async () => {
    const f = fixture();
    const git = (cwd: string, ...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }).trim();
    try {
        git(f.workspace, "init", "--quiet", "-b", "master");
        git(f.workspace, "config", "user.name", "Fixture");
        git(f.workspace, "config", "user.email", "fixture@example.invalid");
        writeFileSync(path.join(f.workspace, ".gitignore"), "/authenticator/\n");
        writeFileSync(path.join(f.workspace, "README.md"), "Workspace\n");
        git(f.workspace, "add", ".gitignore", "README.md");
        git(f.workspace, "commit", "--quiet", "-m", "workspace init");

        const auth = path.join(f.workspace, "authenticator");
        const appSrc = path.join(auth, "PhoneFactor", "app", "src");
        mkdirSync(appSrc, { recursive: true });
        git(auth, "init", "--quiet", "-b", "working");
        git(auth, "config", "user.name", "Fixture");
        git(auth, "config", "user.email", "fixture@example.invalid");
        const trackedFile = path.join(appSrc, "TokenConstants.kt");
        writeFileSync(trackedFile, "object TokenConstants\n");
        git(auth, "add", ".");
        git(auth, "commit", "--quiet", "-m", "add tracked source");
        const baseCommit = git(auth, "rev-parse", "HEAD");

        // Declare two unadmitted gitlinks: one sibling under PhoneFactor/, one nested directly below PhoneFactor/app/.
        const descendantGitlink = "PhoneFactor/app/embedded-sdk";
        const siblingGitlink = "PhoneFactor/WalletLibrary";
        git(auth, "update-index", "--add", "--cacheinfo", `160000,${baseCommit},${descendantGitlink}`);
        git(auth, "update-index", "--add", "--cacheinfo", `160000,${baseCommit},${siblingGitlink}`);
        git(auth, "commit", "--quiet", "-m", "add descendant gitlinks");

        // Populate files inside both unadmitted gitlinks WITHOUT creating any nested .git directory.
        const hiddenAppFile = path.join(auth, descendantGitlink, "Hidden.kt");
        const hiddenWalletFile = path.join(auth, siblingGitlink, "WalletSecret.kt");
        mkdirSync(path.dirname(hiddenAppFile), { recursive: true });
        mkdirSync(path.dirname(hiddenWalletFile), { recursive: true });
        writeFileSync(hiddenAppFile, "object HiddenToken\n");
        writeFileSync(hiddenWalletFile, "object WalletSecretToken\n");
        assert.equal(existsSync(path.join(auth, descendantGitlink, ".git")), false);
        assert.equal(existsSync(path.join(auth, siblingGitlink, ".git")), false);

        // Configure authenticator with an admitted snapshot (untracked files inside gitlinks stay ignored by git status/ls-files).
        f.app.lifecycle.configure({
            repositories: {
                authenticator: { provider: "ado", hostname: "dev.azure.com", slug: "msazure/One/AD-MFA-phonefactor-phoneApp-android", baseBranch: "working", account: "", localPath: "authenticator" },
            },
            boards: { organization: "example", project: "Engineering", workItemType: "Product Backlog Item", areaPath: "", iterationPath: "", assignee: "", parentId: null },
        }, actor);

        const feature = f.app.execute({ kind: "create_feature", requestId: "descendant-gitlink-search", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const pins = await sourcePins(f.app.lifecycle);
        const execution = f.app.lifecycle.begin(feature.id, "design", actor, pins);
        const scope = { featureId: feature.id, executionId: execution.id };

        const session = {
            sessionId: execution.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async (call: Parameters<CopilotSession["rpc"]["tools"]["execute"]>[0]) => {
                        if (call.name === "glob") {
                            return [
                                trackedFile,
                                hiddenAppFile,
                                hiddenWalletFile,
                            ].join("\n");
                        }
                        if (call.name === "grep") {
                            return [
                                `${trackedFile}:1:object TokenConstants`,
                                `${hiddenAppFile}:1:object HiddenToken`,
                                `${hiddenWalletFile}:1:object WalletSecretToken`,
                            ].join("\n");
                        }
                        return "object TokenConstants";
                    },
                },
            },
        };
        const tools = createReaderTools(() => f.app, () => session);
        const findTool = tools.find((t) => t.name === "software_factory_find")!;
        const searchTool = tools.find((t) => t.name === "software_factory_search")!;

        // Recursive glob & grep on PhoneFactor/app must keep tracked files and omit unadmitted descendant gitlink files.
        const appGlob = String(await findTool.handler({ ...scope, path: path.join(auth, "PhoneFactor", "app"), pattern: "**/*.kt" }));
        assert.match(appGlob, /TokenConstants\.kt/);
        assert.doesNotMatch(appGlob, /Hidden\.kt|embedded-sdk/);
        assert.doesNotMatch(appGlob, /WalletSecret\.kt|WalletLibrary/);
        assert.match(appGlob, /Omitted 2 paths/);

        const appGrep = String(await searchTool.handler({ ...scope, path: path.join(auth, "PhoneFactor", "app"), pattern: "Token" }));
        assert.match(appGrep, /TokenConstants\.kt:1:object TokenConstants/);
        assert.doesNotMatch(appGrep, /HiddenToken|Hidden\.kt|embedded-sdk/);
        assert.doesNotMatch(appGrep, /WalletSecretToken|WalletSecret\.kt|WalletLibrary/);
        assert.match(appGrep, /Omitted 2 matches/);

        // Workspace-rooted recursive grep must also omit files from unadmitted descendant gitlinks under nested pinned repos.
        const rootGrep = String(await searchTool.handler({ ...scope, path: f.workspace, pattern: "Token" }));
        assert.match(rootGrep, /TokenConstants\.kt:1:object TokenConstants/);
        assert.doesNotMatch(rootGrep, /HiddenToken|WalletSecretToken/);
        assert.match(rootGrep, /Omitted 2 matches/);
    } finally { f.cleanup(); }
});

test("directory view filters unadmitted gitlinks, workspace searches catch moved overlapping pinned checkouts, and pinned descendants under gitlinks stay readable", async () => {
    const f = fixture();
    const git = (cwd: string, ...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }).trim();
    try {
        git(f.workspace, "init", "--quiet", "-b", "master");
        git(f.workspace, "config", "user.name", "Fixture");
        git(f.workspace, "config", "user.email", "fixture@example.invalid");
        writeFileSync(path.join(f.workspace, ".gitignore"), "/authenticator/\n");
        writeFileSync(path.join(f.workspace, "README.md"), "Workspace\n");
        git(f.workspace, "add", ".gitignore", "README.md");
        git(f.workspace, "commit", "--quiet", "-m", "workspace init");

        const auth = path.join(f.workspace, "authenticator");
        const appSrc = path.join(auth, "PhoneFactor", "app", "src");
        mkdirSync(appSrc, { recursive: true });
        git(auth, "init", "--quiet", "-b", "working");
        git(auth, "config", "user.name", "Fixture");
        git(auth, "config", "user.email", "fixture@example.invalid");
        const trackedFile = path.join(appSrc, "TokenConstants.kt");
        writeFileSync(trackedFile, "object TokenConstants\n");
        git(auth, "add", ".");
        git(auth, "commit", "--quiet", "-m", "base");
        const baseCommit = git(auth, "rev-parse", "HEAD");

        // Add two unadmitted gitlinks: one under PhoneFactor/app/, one sibling under PhoneFactor/.
        const appGitlink = "PhoneFactor/app/embedded-sdk";
        const walletGitlink = "PhoneFactor/WalletLibrary";
        git(auth, "update-index", "--add", "--cacheinfo", `160000,${baseCommit},${appGitlink}`);
        git(auth, "update-index", "--add", "--cacheinfo", `160000,${baseCommit},${walletGitlink}`);
        git(auth, "commit", "--quiet", "-m", "add gitlinks");

        // Populate unadmitted gitlink files without nested .git dirs.
        const hiddenAppFile = path.join(auth, appGitlink, "Hidden.kt");
        const hiddenWalletFile = path.join(auth, walletGitlink, "WalletSecret.kt");
        mkdirSync(path.dirname(hiddenAppFile), { recursive: true });
        mkdirSync(path.dirname(hiddenWalletFile), { recursive: true });
        writeFileSync(hiddenAppFile, "object HiddenToken\n");
        writeFileSync(hiddenWalletFile, "object WalletSecretToken\n");

        // Add an independently pinned Git checkout nested INSIDE the unadmitted PhoneFactor/WalletLibrary gitlink.
        const admittedNested = path.join(auth, walletGitlink, "admitted-child");
        mkdirSync(admittedNested, { recursive: true });
        git(admittedNested, "init", "--quiet", "-b", "main");
        git(admittedNested, "config", "user.name", "Fixture");
        git(admittedNested, "config", "user.email", "fixture@example.invalid");
        const admittedNestedFile = path.join(admittedNested, "AdmittedChild.kt");
        writeFileSync(admittedNestedFile, "object AdmittedChildToken\n");
        git(admittedNested, "add", ".");
        git(admittedNested, "commit", "--quiet", "-m", "init admitted nested checkout");

        f.app.lifecycle.configure({
            repositories: {
                authenticator: { provider: "ado", hostname: "dev.azure.com", slug: "msazure/One/AD-MFA-phonefactor-phoneApp-android", baseBranch: "working", account: "", localPath: "authenticator" },
                admittedChild: { provider: "github", hostname: "github.com", slug: "example/admitted-child", baseBranch: "main", account: "u", localPath: "authenticator/PhoneFactor/WalletLibrary/admitted-child" },
            },
            boards: { organization: "example", project: "Engineering", workItemType: "Product Backlog Item", areaPath: "", iterationPath: "", assignee: "", parentId: null },
        }, actor);

        const feature = f.app.execute({ kind: "create_feature", requestId: "dir-view-and-nested-pin", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const pins = await sourcePins(f.app.lifecycle);
        const execution = f.app.lifecycle.begin(feature.id, "design", actor, pins);
        const scope = { featureId: feature.id, executionId: execution.id };

        let viewResponse = [
            "src/",
            "  TokenConstants.kt",
            "embedded-sdk/",
            "  Hidden.kt",
        ].join("\n");
        const session = {
            sessionId: execution.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async (call: Parameters<CopilotSession["rpc"]["tools"]["execute"]>[0]) => {
                        if (call.name === "view") return viewResponse;
                        const searchRoot = String((call.arguments as Record<string, unknown>)?.paths || "").toLowerCase();
                        const withinSearch = (filePath: string) => !searchRoot || filePath.toLowerCase().startsWith(searchRoot);
                        if (call.name === "glob") {
                            return [trackedFile, hiddenAppFile, hiddenWalletFile, admittedNestedFile].filter(withinSearch).join("\n");
                        }
                        return [
                            [trackedFile, `${trackedFile}:1:object TokenConstants`],
                            [hiddenAppFile, `${hiddenAppFile}:1:object HiddenToken`],
                            [hiddenWalletFile, `${hiddenWalletFile}:1:object WalletSecretToken`],
                            [admittedNestedFile, `${admittedNestedFile}:1:object AdmittedChildToken`],
                        ].filter(([filePath]) => withinSearch(filePath!)).map(([, line]) => line!).join("\n");
                    },
                },
            },
        };
        const tools = createReaderTools(() => f.app, () => session);
        const readTool = tools.find((t) => t.name === "software_factory_read")!;
        const findTool = tools.find((t) => t.name === "software_factory_find")!;
        const searchTool = tools.find((t) => t.name === "software_factory_search")!;

        // 1. Directory view on PhoneFactor/app filters out unadmitted embedded-sdk/ and its children.
        const dirOut = String(await readTool.handler({ ...scope, path: path.join(auth, "PhoneFactor", "app") }));
        assert.match(dirOut, /TokenConstants\.kt/);
        assert.doesNotMatch(dirOut, /embedded-sdk|Hidden\.kt/);
        assert.match(dirOut, /Omitted 2 entries/);

        // 2. Direct search on independently pinned checkout nested under an unadmitted gitlink preserves its own files.
        const directNestedGlob = String(await findTool.handler({ ...scope, path: admittedNested, pattern: "**/*.kt" }));
        assert.match(directNestedGlob, /AdmittedChild\.kt/);
        assert.doesNotMatch(directNestedGlob, /WalletSecret\.kt|Hidden\.kt/);

        // 3. Parent search on PhoneFactor preserves independently pinned descendant while omitting rest of unadmitted gitlink.
        const parentGrep = String(await searchTool.handler({ ...scope, path: path.join(auth, "PhoneFactor"), pattern: "Token" }));
        assert.match(parentGrep, /TokenConstants\.kt/);
        assert.match(parentGrep, /AdmittedChild\.kt/);
        assert.doesNotMatch(parentGrep, /WalletSecret\.kt|Hidden\.kt/);
        assert.match(parentGrep, /Omitted 2 matches/);

        // 4. Unrelated edits in the ancestor workspace must NOT cause source_drift when searching inside an independently pinned child checkout.
        writeFileSync(path.join(f.workspace, "README.md"), "Unrelated parent edit\n");
        const childSearchAfterParentEdit = String(await searchTool.handler({ ...scope, path: path.join(auth, "PhoneFactor", "app"), pattern: "Token" }));
        assert.match(childSearchAfterParentEdit, /TokenConstants\.kt/);
        assert.doesNotMatch(childSearchAfterParentEdit, /HiddenToken/);
        writeFileSync(path.join(f.workspace, "README.md"), "Workspace\n");

        // 5. Moving an overlapping pinned checkout's HEAD (adding a new unadmitted gitlink) causes workspace-root search to fail with source_drift.
        git(auth, "update-index", "--add", "--cacheinfo", `160000,${baseCommit},PhoneFactor/app/newly-added-link`);
        git(auth, "commit", "--quiet", "-m", "move HEAD after admission");
        await assert.rejects(
            () => searchTool.handler({ ...scope, path: f.workspace, pattern: "Token" }),
            (error: unknown) => error instanceof FactoryError && error.code === "source_drift",
        );

        // 6. Attempted read while HEAD drifted to a commit without the gitlink must NOT poison the gitlink cache after HEAD is restored.
        f.app.lifecycle.store.updateExecution(feature.id, execution.id, { status: "completed" });
        const savedHead = git(auth, "rev-parse", "HEAD");
        const cleanPins = await sourcePins(f.app.lifecycle);
        const driftExec = f.app.lifecycle.begin(feature.id, "design", actor, cleanPins);
        const driftScope = { featureId: feature.id, executionId: driftExec.id };
        const driftSession = {
            sessionId: driftExec.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async () => "object HiddenToken",
                },
            },
        };
        const driftRead = createReaderTools(() => f.app, () => driftSession).find((t) => t.name === "software_factory_read")!;
        git(auth, "checkout", "--quiet", baseCommit);
        await assert.rejects(
            () => driftRead.handler({ ...driftScope, path: hiddenAppFile }),
            (error: unknown) => error instanceof FactoryError && error.code === "source_drift",
        );
        git(auth, "checkout", "--quiet", savedHead);
        await assert.rejects(
            () => driftRead.handler({ ...driftScope, path: hiddenAppFile }),
            (error: unknown) => error instanceof FactoryError && error.code === "worker_source_unpinned",
        );

        // 7. Newly staged 160000 gitlink in an admitted dirty snapshot is blocked on direct read and filtered from recursive searches.
        f.app.lifecycle.store.updateExecution(feature.id, driftExec.id, { status: "completed" });
        const stagedGitlink = "PhoneFactor/app/staged-sdk";
        const stagedFile = path.join(auth, stagedGitlink, "StagedSecret.kt");
        mkdirSync(path.dirname(stagedFile), { recursive: true });
        writeFileSync(stagedFile, "object StagedSecretToken\n");
        git(auth, "update-index", "--add", "--cacheinfo", `160000,${baseCommit},${stagedGitlink}`);

        const dirtyPins = await sourcePins(f.app.lifecycle);
        const dirtyExec = f.app.lifecycle.begin(feature.id, "design", actor, dirtyPins);
        const dirtyScope = { featureId: feature.id, executionId: dirtyExec.id };
        const dirtySession = {
            sessionId: dirtyExec.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async (call: Parameters<CopilotSession["rpc"]["tools"]["execute"]>[0]) => {
                        if (call.name === "grep") {
                            return [
                                `${trackedFile}:1:object TokenConstants`,
                                `${stagedFile}:1:object StagedSecretToken`,
                            ].join("\n");
                        }
                        return "object TokenConstants";
                    },
                },
            },
        };
        const dirtyTools = createReaderTools(() => f.app, () => dirtySession);
        const dirtyRead = dirtyTools.find((t) => t.name === "software_factory_read")!;
        const dirtySearch = dirtyTools.find((t) => t.name === "software_factory_search")!;

        await assert.rejects(
            () => dirtyRead.handler({ ...dirtyScope, path: stagedFile }),
            (error: unknown) => error instanceof FactoryError && error.code === "worker_source_unpinned",
        );
        const dirtySearchOut = String(await dirtySearch.handler({ ...dirtyScope, path: path.join(auth, "PhoneFactor", "app"), pattern: "Token" }));
        assert.match(dirtySearchOut, /TokenConstants\.kt/);
        assert.doesNotMatch(dirtySearchOut, /StagedSecretToken|staged-sdk/);
        assert.match(dirtySearchOut, /Omitted 1 match/);

        // 8. Temporarily unstaging the gitlink must fail with source_drift and never cache a false negative once restored.
        git(auth, "rm", "--cached", "-f", "--quiet", stagedGitlink);
        await assert.rejects(
            () => unadmittedGitlinkRoots(auth, dirtyPins[auth]!, new Set(Object.keys(dirtyPins))),
            (error: unknown) => error instanceof FactoryError && error.code === "source_drift",
        );
        git(auth, "update-index", "--add", "--cacheinfo", `160000,${baseCommit},${stagedGitlink}`);
        const restoredDenied = await unadmittedGitlinkRoots(auth, dirtyPins[auth]!, new Set(Object.keys(dirtyPins)));
        assert.ok([...restoredDenied].some((p) => p.toLowerCase().endsWith("staged-sdk")));
        await assert.rejects(
            () => dirtyRead.handler({ ...dirtyScope, path: stagedFile }),
            (error: unknown) => error instanceof FactoryError && error.code === "worker_source_unpinned",
        );
    } finally { f.cleanup(); }
});
