// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";
import { loadConfig } from "../core/config.ts";
import type { PrSnapshot } from "../core/providers.ts";
import { RunStore } from "../core/store.ts";
import type { VerificationResult } from "../core/verify.ts";
import type { DiffReport, WorktreeInfo } from "../core/worktree.ts";
import { RunTracker, type WorkflowAgentOptions, type WorkflowCtx } from "../workflows/helpers.ts";
import { runSfCode, type SfCodeArgs } from "../workflows/sf-code.ts";
import { hasInProgressBuildCheck, runSfWatch, type SfWatchArgs } from "../workflows/sf-watch.ts";

class PauseAbortError extends Error {
    constructor(key: string) {
        super(`Paused at ${key}`);
        this.name = "AbortError";
    }
}

/**
 * Deterministic journaled Dynamic Workflow context harness.
 * Simulates real `ctx.step`, `ctx.agent` memoization, `ctx.pause`, and mid-run host restarts!
 */
function createReplayHarness<TArgs>(
    runId: string,
    args: TArgs,
    agentHandler: (label: string, prompt: string, opts?: WorkflowAgentOptions) => unknown | Promise<unknown>,
) {
    const stepJournal = new Map<string, unknown>();
    const agentJournal = new Map<string, unknown>();
    const resumedPauses = new Set<string>();
    const agentInvocations: string[] = [];
    const stepInvocations: string[] = [];

    function makeCtx(): WorkflowCtx<TArgs> {
        return {
            runId,
            args,
            async agent<T>(prompt: string, opts?: WorkflowAgentOptions): Promise<T | null> {
                const key = `${opts?.label ?? ""}:${opts?.agent ?? ""}`;
                if (agentJournal.has(key)) {
                    return agentJournal.get(key) as T;
                }
                agentInvocations.push(opts?.label ?? "unnamed");
                const value = await agentHandler(opts?.label ?? "", prompt, opts);
                agentJournal.set(key, value);
                return value as T;
            },
            async step<T>(key: string, producer: () => T | Promise<T>, opts?: { volatile?: boolean }): Promise<T> {
                if (!opts?.volatile && stepJournal.has(key)) {
                    return stepJournal.get(key) as T;
                }
                stepInvocations.push(key);
                const value = await producer();
                if (!opts?.volatile) stepJournal.set(key, value);
                return value;
            },
            async pause(key: string): Promise<void> {
                if (resumedPauses.has(key)) return;
                resumedPauses.add(key);
                throw new PauseAbortError(key);
            },
            phase() {},
            log() {},
        };
    }

    return { makeCtx, agentInvocations, stepInvocations };
}

function fakeWorktree(tmp: string): WorktreeInfo {
    return {
        repoAlias: "authenticator",
        repoRoot: path.join(tmp, "authenticator"),
        worktreePath: path.join(tmp, ".factory", "worktrees", "authenticator", "sf-pbi-3859763"),
        branch: "sf/pbi-3859763",
        baseRef: "origin/working",
        baseSha: "aaaaaaaa11111111111111111111111111111111",
        reused: false,
    };
}

function fakeDiff(protectedViolations: string[] = []): DiffReport {
    return {
        baseSha: "aaaaaaaa11111111111111111111111111111111",
        headSha: "bbbbbbbb22222222222222222222222222222222",
        changedFiles: ["PhoneFactor/app/src/main/java/Foo.kt", ...protectedViolations],
        uncommittedFiles: [],
        protectedViolations,
        submoduleChanges: [],
        diffStat: "1 file changed, 10 insertions(+)",
        diffPatch: "+class Foo",
        patchTruncated: false,
    };
}

const passedVerify: VerificationResult = {
    outcome: "passed",
    command: "gradlew.bat :app:detektCheck",
    tasks: [":app:detektCheck"],
    durationMs: 1200,
    summary: "Local verification passed in 1.2s.",
    diagnostics: "",
};

describe("sf-code workflow", () => {
    it("survives an abrupt mid-review host restart and replays cleanly without re-running code-builder", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-code-replay-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        let reviewAttempts = 0;

        try {
            const harness = createReplayHarness<SfCodeArgs>(
                "run-replay-1",
                { repository: "authenticator", prompt: "Fix PSI push ordering", publishMode: "draft" },
                (label) => {
                    if (label === "sf-code:build") {
                        return {
                            status: "completed",
                            summary: "Implemented Push-before-PSI ordering behind EcsFlight.",
                            blocker: "",
                            testsAdded: [{ file: "PsiTest.kt", coverage: "flight ON and OFF" }],
                            verificationNote: "Local verify green.",
                        };
                    }
                    if (label === "sf-code:review:1") {
                        reviewAttempts++;
                        if (reviewAttempts === 1) {
                            throw new Error("Simulated extension host restart at 55m");
                        }
                        return { verdict: "GO", summary: "Clean implementation.", findings: [] };
                    }
                    throw new Error(`Unexpected agent label: ${label}`);
                },
            );

            const deps = {
                config,
                store,
                findExistingPrsFn: async () => [],
                ensureWorktreeFn: async () => fakeWorktree(tmp),
                inspectDiffFn: async () => fakeDiff(),
                runLocalVerificationFn: async () => passedVerify,
                commitSnapshotFn: async () => ({
                    committed: true,
                    sha: "bbbbbbbb22222222222222222222222222222222",
                    changedFiles: ["PhoneFactor/app/src/main/java/Foo.kt"],
                }),
                publishPrFn: async () => ({
                    url: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/999",
                    number: 999,
                    branch: "sf/pbi-3859763",
                    headSha: "bbbbbbbb22222222222222222222222222222222",
                    created: true,
                }),
            };

            // Attempt 1 crashes mid-review
            await assert.rejects(() => runSfCode(harness.makeCtx(), deps), /Simulated extension host restart/);
            assert.equal(harness.agentInvocations.filter((l) => l === "sf-code:build").length, 1);

            // Attempt 2 replays from journal: builder is NOT re-run, review completes GO, PR publishes!
            const result = await runSfCode(harness.makeCtx(), deps);
            assert.equal(result.status, "published");
            assert.equal(result.pr?.number, 999);
            assert.equal(harness.agentInvocations.filter((l) => l === "sf-code:build").length, 1);
            assert.equal(store.getRun("run-replay-1")?.status, "completed");
            assert.equal(store.getRun("run-replay-1")?.prUrl, result.pr?.url);
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("feeds deterministic local compile errors back to builder before review", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-code-verify-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        let verifyCalls = 0;

        try {
            const harness = createReplayHarness<SfCodeArgs>(
                "run-verify-loop",
                { repository: "common", prompt: "Add latency attribute", publishMode: "local-only" },
                (label, prompt) => {
                    if (label === "sf-code:build") {
                        return { status: "completed", summary: "Initial edit", blocker: "", testsAdded: [], verificationNote: "" };
                    }
                    if (label === "sf-code:fix-verify:1") {
                        assert.match(prompt, /Unresolved reference: foo/);
                        return { status: "completed", summary: "Fixed missing import", blocker: "", testsAdded: [], verificationNote: "" };
                    }
                    if (label === "sf-code:review:1") {
                        return { verdict: "GO", summary: "Looks good", findings: [] };
                    }
                    throw new Error(`Unexpected label ${label}`);
                },
            );

            const res = await runSfCode(harness.makeCtx(), {
                config,
                store,
                findExistingPrsFn: async () => [],
                ensureWorktreeFn: async () => fakeWorktree(tmp),
                inspectDiffFn: async () => fakeDiff(),
                runLocalVerificationFn: async () => {
                    verifyCalls++;
                    if (verifyCalls === 1) {
                        return {
                            outcome: "code-error",
                            command: "gradlew.bat :common4j:test",
                            tasks: [":common4j:test"],
                            durationMs: 3000,
                            summary: "Compile failed",
                            diagnostics: "e: Foo.kt:10 Unresolved reference: foo",
                        };
                    }
                    return passedVerify;
                },
                commitSnapshotFn: async () => ({ committed: true, sha: "cccc", changedFiles: ["Foo.kt"] }),
            });

            assert.equal(res.status, "local-ready");
            assert.equal(verifyCalls, 2);
            assert.deepEqual(harness.agentInvocations, ["sf-code:build", "sf-code:fix-verify:1", "sf-code:review:1"]);
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("supports publishMode=pause with clean resume", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-code-pause-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        let publishCalled = 0;

        try {
            const harness = createReplayHarness<SfCodeArgs>(
                "run-pause-1",
                { repository: "common", prompt: "Tiny tweak", publishMode: "pause", skipLocalVerify: true },
                (label) => {
                    if (label === "sf-code:build") {
                        return { status: "completed", summary: "Done", blocker: "", testsAdded: [], verificationNote: "" };
                    }
                    return { verdict: "GO", summary: "Pass", findings: [] };
                },
            );

            const deps = {
                config,
                store,
                findExistingPrsFn: async () => [],
                ensureWorktreeFn: async () => fakeWorktree(tmp),
                inspectDiffFn: async () => fakeDiff(),
                commitSnapshotFn: async () => ({ committed: true, sha: "dddd", changedFiles: ["Foo.kt"] }),
                publishPrFn: async () => {
                    publishCalled++;
                    return { url: "https://github.com/AzureAD/test/pull/7", number: 7, branch: "sf/tweak", headSha: "dddd", created: true };
                },
            };

            await assert.rejects(() => runSfCode(harness.makeCtx(), deps), /Paused at approve-publish/);
            assert.equal(publishCalled, 0);
            assert.equal(store.getRun("run-pause-1")?.status, "paused");

            const resumed = await runSfCode(harness.makeCtx(), deps);
            assert.equal(resumed.status, "published");
            assert.equal(publishCalled, 1);
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("refuses to publish a PR when local verification still fails with code-error even if AI review returns GO", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-code-block-ver-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        let publishCalled = false;

        try {
            const harness = createReplayHarness<SfCodeArgs>(
                "run-block-ver",
                { repository: "common", prompt: "Fix bug", publishMode: "draft" },
                (label) => {
                    if (label.startsWith("sf-code:review:")) {
                        return { verdict: "GO", summary: "Looks fine statically.", findings: [] };
                    }
                    return { status: "completed", summary: "Edited code", blocker: "", testsAdded: [], verificationNote: "" };
                },
            );

            const res = await runSfCode(harness.makeCtx(), {
                config,
                store,
                findExistingPrsFn: async () => [],
                ensureWorktreeFn: async () => fakeWorktree(tmp),
                inspectDiffFn: async () => fakeDiff(),
                runLocalVerificationFn: async () => ({
                    outcome: "code-error",
                    command: "gradlew test",
                    tasks: [":common4j:test"],
                    exitCode: 1,
                    durationMs: 200,
                    summary: "Unit test failed",
                    diagnostics: "AssertionError at FooTest.kt:42",
                }),
                commitSnapshotFn: async () => ({ committed: true, sha: "eeee", changedFiles: ["Foo.kt"] }),
                publishPrFn: async () => {
                    publishCalled = true;
                    throw new Error("Must not publish PR while verification is code-error");
                },
            });

            assert.equal(res.status, "blocked");
            assert.equal(publishCalled, false);
            assert.equal(res.pr, null);
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });
});

describe("sf-watch workflow", () => {
    function makeSnapshot(headSha: string): PrSnapshot {
        return {
            parsed: {
                provider: "ado",
                hostname: "dev.azure.com",
                slug: "msazure/One/AD-MFA-phonefactor-phoneApp-android",
                org: "msazure",
                project: "One",
                repoName: "AD-MFA-phonefactor-phoneApp-android",
                prNumber: 18440151,
                url: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18440151",
            },
            title: "Manual PR 18440151",
            state: "active",
            isDraft: false,
            headBranch: "users/shjameel/pbi-1",
            headSha,
            baseBranch: "working",
            mergeable: "succeeded",
            checks: [{ name: "Build", status: "failed", conclusion: "failed" }],
            unresolvedThreads: [],
            changedFiles: ["PhoneFactor/app/src/main/java/Foo.kt"],
        };
    }

    it("repairs any manual PR in an isolated worktree and halts cleanly when ready", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-watch-ok-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        let snapCount = 0;

        try {
            const harness = createReplayHarness<SfWatchArgs>(
                "watch-1",
                { prUrl: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18440151" },
                (label) => {
                    if (label.startsWith("sf-watch:classify:1:")) {
                        return {
                            verdict: "repair",
                            repairKind: "review-comment",
                            summary: "Fix unused import flagged by reviewer.",
                            findings: [{ source: "copilot", file: "Foo.kt", issue: "Unused import", action: "Remove import" }],
                        };
                    }
                    if (label.startsWith("sf-watch:repair:1:")) {
                        return { status: "completed", summary: "Removed unused import", blocker: "", testsAdded: [], verificationNote: "" };
                    }
                    if (label.startsWith("sf-watch:classify:2:")) {
                        return { verdict: "ready", repairKind: "none", summary: "All checks green and threads resolved.", findings: [] };
                    }
                    throw new Error(`Unexpected label: ${label}`);
                },
            );

            const res = await runSfWatch(harness.makeCtx(), {
                config,
                store,
                runner: async () => ({ stdout: "", stderr: "", exitCode: 0, timedOut: false, durationMs: 10 }),
                fetchPrSnapshotFn: async () => {
                    snapCount++;
                    return makeSnapshot(snapCount === 1 ? "sha11111111" : "sha22222222");
                },
                ensurePrWorktreeFn: async () => fakeWorktree(tmp),
                inspectDiffFn: async () => fakeDiff(),
                runLocalVerificationFn: async () => passedVerify,
                commitSnapshotFn: async () => ({ committed: true, sha: "sha22222222", changedFiles: ["Foo.kt"] }),
            });

            assert.equal(res.verdict, "ready");
            assert.equal(res.repairsApplied, 1);
            assert.equal(res.iterations, 2);

            // Verify sf-watch auto-inherits featureId & pbiId from prior sf-code run on matching sf/pbi-<id> branch!
            store.upsertRun({
                id: "prior-code-3859999",
                workflow: "sf-code",
                status: "completed",
                featureId: "3774178",
                pbiId: "3859999",
                repo: "authenticator",
                branch: "sf/pbi-3859999-backup-restore",
            });
            const hInherit = createReplayHarness<SfWatchArgs>(
                "watch-inherit-1",
                { prUrl: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18494411", waitForCi: false },
                () => ({ verdict: "ready", repairKind: "none", summary: "Green", findings: [] }),
            );
            await runSfWatch(hInherit.makeCtx(), {
                config,
                store,
                fetchPrSnapshotFn: async () => ({
                    ...makeSnapshot("sha99999999"),
                    headBranch: "sf/pbi-3859999-backup-restore",
                }),
            });
            const savedWatch = store.getRun("watch-inherit-1");
            assert.equal(savedWatch?.featureId, "3774178");
            assert.equal(savedWatch?.pbiId, "3859999");
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("halts with RunawayGuard when PR head SHA fails to advance after repair", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-watch-guard-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");

        try {
            const harness = createReplayHarness<SfWatchArgs>(
                "watch-guard",
                { prUrl: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18440151", maxIterations: 3 },
                (label) => {
                    if (label.startsWith("sf-watch:classify:")) {
                        return { verdict: "repair", repairKind: "ci-failure", summary: "Still failing", findings: [] };
                    }
                    return { status: "completed", summary: "Tried fix", blocker: "", testsAdded: [], verificationNote: "" };
                },
            );

            const res = await runSfWatch(harness.makeCtx(), {
                config,
                store,
                runner: async () => ({ stdout: "", stderr: "", exitCode: 0, timedOut: false, durationMs: 10 }),
                // Head SHA stays stuck on same commit
                fetchPrSnapshotFn: async () => makeSnapshot("stucksha1111"),
                ensurePrWorktreeFn: async () => fakeWorktree(tmp),
                inspectDiffFn: async () => fakeDiff(),
                runLocalVerificationFn: async () => passedVerify,
                commitSnapshotFn: async () => ({ committed: true, sha: "newlocalsha", changedFiles: ["Foo.kt"] }),
            });

            assert.equal(res.verdict, "needs-owner-decision");
            assert.match(res.summary, /RunawayGuard/);
            assert.equal(res.repairsApplied, 1);
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("blocks repair push when builder modifies protected CI/lint config files", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-watch-prot-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");

        try {
            const harness = createReplayHarness<SfWatchArgs>(
                "watch-prot",
                { prUrl: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18440151" },
                (label) => {
                    if (label.startsWith("sf-watch:classify:")) {
                        return { verdict: "repair", repairKind: "ci-failure", summary: "Detekt failed", findings: [] };
                    }
                    return { status: "completed", summary: "Edited detekt.yml", blocker: "", testsAdded: [], verificationNote: "" };
                },
            );

            const res = await runSfWatch(harness.makeCtx(), {
                config,
                store,
                fetchPrSnapshotFn: async () => makeSnapshot("sha11111111"),
                ensurePrWorktreeFn: async () => fakeWorktree(tmp),
                inspectDiffFn: async () => fakeDiff(["PhoneFactor/detekt-config.yml"]),
                runLocalVerificationFn: async () => passedVerify,
            });

            assert.equal(res.verdict, "needs-owner-decision");
            assert.match(res.summary, /protected CI\/lint config/i);
            assert.equal(res.repairsApplied, 0);
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("polls in-progress CI deterministically (0 AI credits) without burning repair iterations, then repairs and resolves addressed threads", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-watch-wait-ci-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        let snapCount = 0;
        let sleepCalls = 0;
        const resolvedThreads: Array<{ threadId: string; reply: string }> = [];

        try {
            const runningSnap: PrSnapshot = {
                ...makeSnapshot("sha11111111"),
                checks: [
                    { name: "AndroidBuild-PR-Checks", status: "running", conclusion: "running" },
                    { name: "AI PR Review", status: "running", conclusion: "running" },
                ],
                unresolvedThreads: [
                    { id: "278704871", filePath: "Foo.kt", line: 12, author: "AI Reviewer", body: "Move off Main", isResolved: false },
                ],
            };
            const failedSnap: PrSnapshot = {
                ...makeSnapshot("sha11111111"),
                checks: [
                    { name: "AndroidBuild-PR-Checks", status: "completed", conclusion: "failed" },
                    { name: "AI PR Review", status: "completed", conclusion: "approved" },
                ],
                unresolvedThreads: [
                    { id: "278704871", filePath: "Foo.kt", line: 12, author: "AI Reviewer", body: "Move off Main", isResolved: false },
                ],
            };
            assert.equal(hasInProgressBuildCheck(runningSnap), true);
            assert.equal(hasInProgressBuildCheck(failedSnap), false);

            const harness = createReplayHarness<SfWatchArgs>(
                "watch-wait-ci",
                {
                    prUrl: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18440151",
                    maxIterations: 2,
                    pollIntervalSeconds: 60,
                    maxCiWaitMinutes: 10,
                },
                (label) => {
                    // Notice: the 2 running CI polls NEVER invoked pr-observer, so classify:1 runs on failedSnap!
                    if (label.startsWith("sf-watch:classify:1:")) {
                        return {
                            verdict: "repair",
                            repairKind: "mixed",
                            summary: "CI lint failed and AI reviewer commented; fix both together.",
                            findings: [
                                { source: "ci", file: "drawable/bg.xml", issue: "MissingDefaultResource", action: "Move to res/drawable", threadId: "" },
                                { source: "AI Reviewer", file: "Foo.kt", issue: "DB lookup on Main", action: "Move to IO", threadId: "278704871" },
                                { source: "AI Reviewer", file: "Foo.kt", issue: "Hallucinated ID", action: "Ignore", threadId: "999999999" },
                            ],
                        };
                    }
                    if (label.startsWith("sf-watch:repair:1:")) {
                        return { status: "completed", summary: "Fixed both review comment and lint error", blocker: "", testsAdded: [], verificationNote: "" };
                    }
                    if (label.startsWith("sf-watch:classify:2:")) {
                        return { verdict: "ready", repairKind: "none", summary: "All checks green.", findings: [] };
                    }
                    throw new Error(`Unexpected label: ${label}`);
                },
            );

            const res = await runSfWatch(harness.makeCtx(), {
                config,
                store,
                runner: async () => ({ stdout: "", stderr: "", exitCode: 0, timedOut: false, durationMs: 10 }),
                sleepFn: async () => { sleepCalls++; },
                resolvePrReviewThreadFn: async (_cfg, _parsed, threadId, reply) => {
                    resolvedThreads.push({ threadId, reply });
                    return true;
                },
                fetchPrSnapshotFn: async () => {
                    snapCount++;
                    if (snapCount <= 2) return runningSnap;
                    if (snapCount === 3) return failedSnap;
                    return { ...makeSnapshot("sha22222222"), checks: [{ name: "AndroidBuild-PR-Checks", status: "completed", conclusion: "succeeded" }] };
                },
                ensurePrWorktreeFn: async () => fakeWorktree(tmp),
                inspectDiffFn: async () => fakeDiff(),
                runLocalVerificationFn: async () => passedVerify,
                commitSnapshotFn: async () => ({ committed: true, sha: "sha22222222", changedFiles: ["Foo.kt"] }),
            });

            assert.equal(res.verdict, "ready");
            assert.equal(sleepCalls, 2);
            assert.equal(res.repairsApplied, 1);
            assert.equal(res.threadsResolved, 1);
            assert.equal(resolvedThreads.length, 1);
            assert.equal(resolvedThreads[0].threadId, "278704871");
            assert.match(resolvedThreads[0].reply, /sha2222222/);
            // Only 2 classify calls (1 failed + 1 ready), 0 during the 2 CI-wait polls!
            assert.equal(harness.agentInvocations.filter((l) => l.startsWith("sf-watch:classify:")).length, 2);
            assert.equal(harness.agentInvocations.filter((l) => l.startsWith("sf-watch:repair:")).length, 1);
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("marks sf-watch run cancelled in RunStore on AbortError instead of leaving it stuck running", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-watch-abort-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");

        try {
            const harness = createReplayHarness<SfWatchArgs>(
                "watch-abort-1",
                { prUrl: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18440151" },
                () => {
                    const err = new Error("Workflow limit timeoutSeconds=7200.0 was reached");
                    err.name = "AbortError";
                    throw err;
                },
            );

            await assert.rejects(
                () =>
                    runSfWatch(harness.makeCtx(), {
                        config,
                        store,
                        fetchPrSnapshotFn: async () => makeSnapshot("sha11111111"),
                    }),
                /timeoutSeconds=7200/,
            );

            const rec = store.getRun("watch-abort-1");
            assert.equal(rec?.status, "cancelled");
            assert.match(rec?.error ?? "", /timeoutSeconds=7200/);
            assert.ok(rec?.finishedAt);
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("retries repair when local verification hits code-error and persists diagnostics on repeated failure", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-watch-vfix-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        const repairPrompts: string[] = [];
        let verifyAttempt = 0;

        try {
            // Case 1: Detekt fails on attempt 0, succeeds on attempt 1 after feeding diagnostics back
            const harness1 = createReplayHarness<SfWatchArgs>(
                "watch-vfix-ok",
                { prUrl: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18440151", waitForCi: false },
                (label, prompt) => {
                    if (label.startsWith("sf-watch:classify:1:")) {
                        return { verdict: "repair", repairKind: "ci-failure", summary: "Fix test", findings: [] };
                    }
                    if (label.startsWith("sf-watch:repair:") || label.startsWith("sf-watch:repair-fix:")) {
                        repairPrompts.push(prompt);
                        return { status: "completed", summary: "Applied fix", blocker: "", testsAdded: [], verificationNote: "" };
                    }
                    return { verdict: "ready", repairKind: "none", summary: "Green", findings: [] };
                },
            );

            let snaps1 = 0;
            const res1 = await runSfWatch(harness1.makeCtx(), {
                config,
                store,
                runner: async () => ({ stdout: "", stderr: "", exitCode: 0, timedOut: false, durationMs: 10 }),
                fetchPrSnapshotFn: async () => makeSnapshot(++snaps1 === 1 ? "sha11111111" : "sha22222222"),
                ensurePrWorktreeFn: async () => fakeWorktree(tmp),
                inspectDiffFn: async () => fakeDiff(),
                runLocalVerificationFn: async () => {
                    verifyAttempt++;
                    if (verifyAttempt === 1) {
                        return {
                            outcome: "code-error",
                            command: "gradlew detekt",
                            tasks: [":app:detekt"],
                            exitCode: 1,
                            durationMs: 200,
                            summary: "Detekt failed",
                            diagnostics: "LongMethod - 62/60 - [renderAccountList] at Foo.kt:120",
                        };
                    }
                    return passedVerify;
                },
                commitSnapshotFn: async () => ({ committed: true, sha: "sha22222222", changedFiles: ["Foo.kt"] }),
            });

            assert.equal(res1.verdict, "ready");
            assert.equal(res1.repairsApplied, 1);
            assert.equal(repairPrompts.length, 2);
            assert.match(repairPrompts[1], /LongMethod - 62\/60/);

            // Case 2: Both verify attempts fail -> persists verify-repair-1.log & watch-1.md diagnostics
            const harness2 = createReplayHarness<SfWatchArgs>(
                "watch-vfix-fail",
                { prUrl: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18440151", waitForCi: false },
                (label) => {
                    if (label.startsWith("sf-watch:classify:")) {
                        return { verdict: "repair", repairKind: "ci-failure", summary: "Fix test", findings: [] };
                    }
                    return { status: "completed", summary: "Tried fix", blocker: "", testsAdded: [], verificationNote: "" };
                },
            );
            const res2 = await runSfWatch(harness2.makeCtx(), {
                config,
                store,
                fetchPrSnapshotFn: async () => makeSnapshot("sha11111111"),
                ensurePrWorktreeFn: async () => fakeWorktree(tmp),
                inspectDiffFn: async () => fakeDiff(),
                runLocalVerificationFn: async () => ({
                    outcome: "code-error",
                    command: "gradlew detekt",
                    tasks: [":app:detekt"],
                    exitCode: 1,
                    durationMs: 200,
                    summary: "Detekt still failing",
                    diagnostics: "CyclomaticComplexMethod at Foo.kt:200",
                }),
            });

            assert.equal(res2.verdict, "needs-owner-decision");
            assert.match(res2.summary, /verify-repair-1\.log/);
            const logFile = path.join(res2.artifactDir, "verify-repair-1.log");
            assert.equal(existsSync(logFile), true);
            assert.match(readFileSync(logFile, "utf8"), /CyclomaticComplexMethod/);
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("RunTracker deduplicates identical replay events when reopened on the same runId", () => {
        const store = new RunStore(":memory:");
        const harness = createReplayHarness("run-dedup", {}, () => ({}));
        try {
            const t1 = new RunTracker(harness.makeCtx(), "sf-code", store, os.tmpdir());
            t1.phase("worktree", "Preparing worktree...");
            t1.log("Snapshot committed");
            // Simulate workflow replay constructing a fresh RunTracker for the same runId
            const t2 = new RunTracker(harness.makeCtx(), "sf-code", store, os.tmpdir());
            t2.phase("worktree", "Preparing worktree...");
            t2.log("Snapshot committed");
            t2.phase("pr", "Opening PR...");

            const events = store.listEvents("run-dedup");
            assert.equal(events.length, 3);
            assert.deepEqual(events.map((e) => e.message), [
                "Preparing worktree...",
                "Snapshot committed",
                "Opening PR...",
            ]);
        } finally {
            store.close();
        }
    });
});
