// Copyright (c) Microsoft Corporation. All rights reserved.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, realpathSync, writeFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { NativeRuntime, type NativeSession } from "../runtime/controller.ts";
import { FACTORY_READER } from "../runtime/reader.ts";
import { Application } from "../core/application.ts";
import { runtimeFingerprint } from "../core/evidence.ts";
import { ExternalProvider } from "../providers/external.ts";
import type { Configuration, RepositoryTarget } from "../core/lifecycle-contracts.ts";
import { actor, fixture, requirements } from "./helpers.ts";

function gitSync(cwd: string, ...args: string[]): string {
    return execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }).trim();
}

function initRepo(dir: string, files: Record<string, string>, branch = "dev"): void {
    mkdirSync(dir, { recursive: true });
    gitSync(dir, "init", "--quiet", "-b", branch);
    gitSync(dir, "config", "user.name", "Fixture");
    gitSync(dir, "config", "user.email", "fixture@example.invalid");
    for (const [rel, body] of Object.entries(files)) {
        const full = path.join(dir, rel);
        mkdirSync(path.dirname(full), { recursive: true });
        writeFileSync(full, body);
    }
    gitSync(dir, "add", ".");
    gitSync(dir, "commit", "--quiet", "-m", "init");
}

function mockJoinedSession(sessionId: string): NativeSession {
    let runCounter = 0;
    const fingerprint = runtimeFingerprint();
    return {
        sessionId,
        workflow: {
            run: async () => ({ runId: `native-run-${++runCounter}`, status: "running" as const }),
            resume: async () => ({ runId: `native-run-${++runCounter}`, status: "running" as const }),
            pause: async (runId: string) => ({ runId, status: "paused" as const }),
            cancel: async (runId: string) => ({ runId, status: "cancelled" as const }),
            getRun: async (runId: string) => ({ runId, status: "running" as const }),
            getRunDetail: async (runId: string) => ({ runId, status: "running" as const } as never),
        },
        rpc: {
            extensions: {
                list: async () => ({
                    extensions: [{ id: "project:SoftwareFactory", name: "SoftwareFactory", source: "project", status: "running" as const }],
                } as never),
                reload: async () => ({} as never),
            },
            tools: {
                initializeAndValidate: async () => ({ toolNames: ["view", "glob", "grep", "software_factory_workflow_registration"] }),
                getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep", "software_factory_workflow_registration"].map((name) => ({ name, description: "mock" })) }),
                execute: async () => ({
                    resultType: "success" as const,
                    textResultForLlm: JSON.stringify({
                        ready: true,
                        sessionId,
                        workflowNames: ["software-factory-design", "software-factory-plan", "software-factory-implement", "software-factory-intake"],
                        runtimeFingerprint: fingerprint,
                        readerAgent: FACTORY_READER,
                    }),
                }),
            },
        },
    };
}

test("concurrent NativeRuntime.start launches on two features in the same workspace serialize bootstrap cleanly", async () => {
    const f = fixture();
    let app: Application | undefined;
    let runtime1: NativeRuntime | undefined;
    let runtime2: NativeRuntime | undefined;
    try {
        initRepo(f.workspace, { "README.md": "root\n", ".gitignore": "common/\n" });
        const upstreamCommon = path.join(f.directory, "upstream-common");
        initRepo(upstreamCommon, { "Common.kt": "class Common\n" });

        let inFlight = 0;
        let maxConcurrent = 0;
        let calls = 0;
        const provider = Object.assign(new ExternalProvider(), {
            ensureLocalRepository: async (repo: RepositoryTarget, workspace: string) => {
                calls++;
                inFlight++;
                maxConcurrent = Math.max(maxConcurrent, inFlight);
                try {
                    await new Promise((resolve) => setTimeout(resolve, 60));
                    const target = path.join(workspace, repo.localPath);
                    if (!existsSync(path.join(target, ".git"))) {
                        gitSync(workspace, "clone", "--quiet", "--branch", repo.baseBranch, upstreamCommon, target);
                    }
                    return realpathSync(target);
                } finally {
                    inFlight--;
                }
            },
        });
        app = new Application({ ...f.options, provider });
        const cfg: Configuration = {
            repositories: {
                common: {
                    provider: "github", hostname: "github.com", slug: "example/common",
                    baseBranch: "dev", localPath: "common", account: "fixture-user",
                },
            },
            boards: {
                organization: "example", project: "Engineering", workItemType: "Product Backlog Item",
                areaPath: "Engineering\\Client", iterationPath: "Engineering\\Current", assignee: "", parentId: null,
            },
        };
        app.lifecycle.configure(cfg, actor);

        const featureA = app.execute({ kind: "create_feature", requestId: "concurrent-a", input: { ...requirements(), title: "Feature A" } }, actor);
        app.execute({ kind: "approve_requirements", featureId: featureA.id, expectedRevision: featureA.current.id }, actor,
            { granted: true, revisionId: featureA.current.id, actor });
        const featureB = app.execute({ kind: "create_feature", requestId: "concurrent-b", input: { ...requirements(), title: "Feature B" } }, actor);
        app.execute({ kind: "approve_requirements", featureId: featureB.id, expectedRevision: featureB.current.id }, actor,
            { granted: true, revisionId: featureB.current.id, actor });

        // Use two separate NativeRuntime instances targeting the same workspace to verify process-wide per-workspace serialization.
        runtime1 = new NativeRuntime(app.lifecycle, mockJoinedSession("chat-session-1"));
        runtime2 = new NativeRuntime(app.lifecycle, mockJoinedSession("chat-session-2"));

        const [execA, execB] = await Promise.all([
            runtime1.start(featureA.id, "design", actor),
            runtime2.start(featureB.id, "design", actor),
        ]);

        const deadline = Date.now() + 10_000;
        while (Date.now() < deadline) {
            const curA = app.lifecycle.store.execution(featureA.id, execA.id);
            const curB = app.lifecycle.store.execution(featureB.id, execB.id);
            const doneA = Boolean(curA.runtimeId) || curA.status === "error";
            const doneB = Boolean(curB.runtimeId) || curB.status === "error";
            if (doneA && doneB) break;
            await new Promise((resolve) => setTimeout(resolve, 25));
        }

        const finalA = app.lifecycle.store.execution(featureA.id, execA.id);
        const finalB = app.lifecycle.store.execution(featureB.id, execB.id);
        assert.equal(calls, 2, "both launches should run workspace repository bootstrap");
        assert.equal(maxConcurrent, 1, "concurrent workspace bootstrap calls must serialize cleanly");
        assert.equal(finalA.status, "running", `Feature A failed: ${finalA.error}`);
        assert.equal(finalB.status, "running", `Feature B failed: ${finalB.error}`);
        const canonicalCommon = realpathSync(path.join(f.workspace, "common"));
        assert.ok(finalA.sourcePins[canonicalCommon], "Feature A must capture pinned common checkout");
        assert.ok(finalB.sourcePins[canonicalCommon], "Feature B must capture pinned common checkout");
    } finally {
        await runtime1?.close();
        await runtime2?.close();
        app?.close();
        f.cleanup();
    }
});
