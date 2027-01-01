// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";
import { loadConfig } from "../core/config.ts";
import { deriveFeatureState, type FeatureLiveState } from "../core/feature-state.ts";
import { evaluateFeaturePulse } from "../core/pr-lifecycle.ts";
import {
    computeTransitiveImmediateParents,
    executeRestackPr,
    executeSubmoduleSync,
    planFeatureStack,
} from "../core/pr-stack.ts";
import {
    formatPrBody,
    parsePrUrl,
    retargetPr,
    type AdoWorkItem,
    type PrSnapshot,
} from "../core/providers.ts";
import { RunStore } from "../core/store.ts";
import {
    commitSnapshot,
    pinSubmoduleCommit,
    readSubmodulePointer,
    rebaseStackedPrBranch,
} from "../core/worktree.ts";
import type { WorkflowCtx } from "../workflows/helpers.ts";
import { runSfCode, type SfCodeArgs } from "../workflows/sf-code.ts";

function makeWi(overrides: Partial<AdoWorkItem> & { id: number; title: string }): AdoWorkItem {
    return {
        type: "Product Backlog Item",
        state: "New",
        description: "",
        acceptanceCriteria: "",
        assignedTo: "Shahzaib",
        areaPath: "Engineering\\Auth Client",
        iterationPath: "Engineering\\Sprint 1",
        tags: ["software-factory", "repo:authenticator"],
        parentId: 3774178,
        childIds: [],
        predecessorIds: [],
        relations: [],
        ...overrides,
    };
}

function makePrSnap(overrides: Partial<PrSnapshot> = {}): PrSnapshot {
    return {
        parsed: {
            provider: "ado",
            hostname: "dev.azure.com",
            slug: "msazure/One/AD-MFA-phonefactor-phoneApp-android",
            org: "msazure",
            project: "One",
            repoName: "AD-MFA-phonefactor-phoneApp-android",
            prNumber: 18494411,
            url: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18494411",
        },
        title: "FRX Restore Screen",
        state: "active",
        isDraft: true,
        headBranch: "sf/pbi-3859999",
        headSha: "11111111",
        baseBranch: "working",
        mergeable: "succeeded",
        checks: [{ name: "AndroidBuild-PR-Checks", status: "approved", conclusion: "approved" }],
        unresolvedThreads: [],
        changedFiles: ["Foo.kt"],
        approval: { decision: "review-required", approvedBy: [], changesRequestedBy: [], requiredApprovalsMet: false },
        ...overrides,
    };
}

describe("Stacked PRs: DAG planning, squash-merge rebase, retargeting, and Autopilot", () => {
    it("reduces transitive edges, stacks same-repo chains (including pre-mortem Draft), and blocks cross-repo/diamonds", () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-stack-plan-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });

        try {
            // AB#3774178 shape: 3859999 -> 3860000 -> 3860001 (where 3860001 lists BOTH 3859999 and 3860000!)
            const reduced = computeTransitiveImmediateParents([
                { id: 3859999, predecessorIds: [] },
                { id: 3860000, predecessorIds: [3859999] },
                { id: 3860001, predecessorIds: [3859999, 3860000] },
            ]);
            assert.deepEqual(reduced.get(3859999), []);
            assert.deepEqual(reduced.get(3860000), [3859999]);
            assert.deepEqual(reduced.get(3860001), [3860000]);

            const feature = deriveFeatureState({
                feature: makeWi({ id: 3774178, type: "Feature", title: "Backup & Restore", parentId: null }),
                designPrs: [],
                children: [
                    {
                        workItem: makeWi({ id: 3859999, title: "SCREEN-3 FRX Restore", state: "Active" }),
                        linkedPrs: [{
                            url: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18494411",
                            prNumber: 18494411,
                            repoSlug: "msazure/One/AD-MFA-phonefactor-phoneApp-android",
                            state: "active",
                            isDraft: false,
                            title: "SCREEN-3",
                            headBranch: "sf/pbi-3859999",
                            baseBranch: "working",
                        }],
                    },
                    {
                        workItem: makeWi({ id: 3860000, title: "SCREEN-6 Home Banner", predecessorIds: [3859999] }),
                        linkedPrs: [{
                            url: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18495000",
                            prNumber: 18495000,
                            repoSlug: "msazure/One/AD-MFA-phonefactor-phoneApp-android",
                            state: "active",
                            isDraft: true,
                            title: "SCREEN-6",
                            headBranch: "sf/pbi-3860000",
                            baseBranch: "sf/pbi-3859999",
                        }],
                    },
                    {
                        // Pre-mortem depends on both 3859999 & 3860000 -> reduces to 3860000 and stacks as 3/3!
                        workItem: makeWi({ id: 3860001, title: "Author and review pre-mortem", predecessorIds: [3859999, 3860000] }),
                        linkedPrs: [],
                    },
                    {
                        // Cross-repo PBI depending on authenticator 3859999 -> must wait for merge (not stacked!)
                        workItem: makeWi({ id: 3860002, title: "Mirror metric in broker", tags: ["repo:broker"], predecessorIds: [3859999] }),
                        linkedPrs: [],
                    },
                ],
            });

            const plan = planFeatureStack(feature, config);
            assert.equal(plan.stackReadyPbis.length, 1);
            assert.equal(plan.stackReadyPbis[0].pbiId, 3860001);
            assert.equal(plan.stackReadyPbis[0].isPremortem, true);
            assert.equal(plan.stackReadyPbis[0].baseBranch, "sf/pbi-3860000");
            assert.equal(plan.stackReadyPbis[0].stackedOnPbiId, 3860000);
            assert.equal(plan.stackReadyPbis[0].stackPosition, 3);
            assert.equal(plan.stackReadyPbis[0].stackTotal, 3);

            assert.equal(plan.blockedPbis.length, 1);
            assert.equal(plan.blockedPbis[0].pbiId, 3860002);
            assert.match(plan.blockedPbis[0].reason, /Cross-repo dependency/i);

            assert.equal(plan.restackCandidates.length, 1);
            assert.equal(plan.restackCandidates[0].kind, "sync-with-open-parent");
            assert.equal(plan.restackCandidates[0].prNumber, 18495000);

            // Safety checks:
            // (a) PR targeting an unrelated release branch or abandoned parent MUST NOT trigger needs-restack-to-default!
            // (b) PBI depending on an unfinished external predecessor in another Feature MUST stay blocked (never root!).
            const guardedFeature = deriveFeatureState({
                feature: makeWi({ id: 3774179, type: "Feature", title: "Release Guard", parentId: null }),
                designPrs: [],
                children: [
                    {
                        workItem: makeWi({ id: 3860100, title: "Abandoned parent", state: "Active" }),
                        linkedPrs: [{
                            url: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18496001",
                            prNumber: 18496001,
                            repoSlug: "msazure/One/AD-MFA-phonefactor-phoneApp-android",
                            state: "abandoned",
                            isDraft: false,
                            title: "Abandoned",
                            headBranch: "sf/pbi-3860100",
                            baseBranch: "working",
                        }],
                    },
                    {
                        workItem: makeWi({ id: 3860101, title: "Child on abandoned parent", predecessorIds: [3860100] }),
                        linkedPrs: [{
                            url: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18496002",
                            prNumber: 18496002,
                            repoSlug: "msazure/One/AD-MFA-phonefactor-phoneApp-android",
                            state: "active",
                            isDraft: true,
                            title: "Child",
                            headBranch: "sf/pbi-3860101",
                            baseBranch: "sf/pbi-3860100",
                        }],
                    },
                    {
                        workItem: makeWi({ id: 3860102, title: "Hotfix on release branch" }),
                        linkedPrs: [{
                            url: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18496003",
                            prNumber: 18496003,
                            repoSlug: "msazure/One/AD-MFA-phonefactor-phoneApp-android",
                            state: "active",
                            isDraft: false,
                            title: "Release Hotfix",
                            headBranch: "sf/hotfix",
                            baseBranch: "releases/2026-12",
                        }],
                    },
                    {
                        workItem: makeWi({ id: 3860103, title: "Blocked on external feature item", predecessorIds: [888888] }),
                        linkedPrs: [],
                    },
                ],
            });
            const guardedPlan = planFeatureStack(guardedFeature, config);
            assert.equal(guardedPlan.restackCandidates.filter((c) => c.kind === "needs-restack-to-default").length, 0);
            assert.equal(guardedPlan.stackReadyPbis.some((p) => p.pbiId === 3860103), false);
            assert.ok(guardedPlan.blockedPbis.some((b) => b.pbiId === 3860103 && /External predecessor/i.test(b.reason)));
        } finally {
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("performs squash-merge-safe rebaseStackedPrBranch in real git without duplicating parent commits, and aborts cleanly on conflict", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-rebase-git-"));
        const bareOrigin = path.join(tmp, "origin.git");
        const repoRoot = path.join(tmp, "authenticator");
        const worktreesDir = path.join(tmp, "worktrees");
        mkdirSync(bareOrigin, { recursive: true });
        mkdirSync(worktreesDir, { recursive: true });

        try {
            execFileSync("git", ["init", "--bare", "-b", "working"], { cwd: bareOrigin, stdio: "pipe" });
            execFileSync("git", ["clone", bareOrigin, repoRoot], { cwd: tmp, stdio: "pipe" });
            execFileSync("git", ["config", "user.email", "sf@example.com"], { cwd: repoRoot, stdio: "pipe" });
            execFileSync("git", ["config", "user.name", "SF Test"], { cwd: repoRoot, stdio: "pipe" });

            writeFileSync(path.join(repoRoot, "Base.kt"), "class Base\n", "utf8");
            execFileSync("git", ["add", "Base.kt"], { cwd: repoRoot, stdio: "pipe" });
            execFileSync("git", ["commit", "-m", "Initial working"], { cwd: repoRoot, stdio: "pipe" });
            execFileSync("git", ["push", "-u", "origin", "working"], { cwd: repoRoot, stdio: "pipe" });

            // PR-1 (2 commits on sf/pbi-1)
            execFileSync("git", ["checkout", "-b", "sf/pbi-1"], { cwd: repoRoot, stdio: "pipe" });
            writeFileSync(path.join(repoRoot, "Pbi1.kt"), "class Pbi1 { val v = 1 }\n", "utf8");
            execFileSync("git", ["add", "Pbi1.kt"], { cwd: repoRoot, stdio: "pipe" });
            execFileSync("git", ["commit", "-m", "PBI-1 commit 1"], { cwd: repoRoot, stdio: "pipe" });
            writeFileSync(path.join(repoRoot, "Pbi1.kt"), "class Pbi1 { val v = 2 }\n", "utf8");
            execFileSync("git", ["add", "Pbi1.kt"], { cwd: repoRoot, stdio: "pipe" });
            execFileSync("git", ["commit", "-m", "PBI-1 review fix"], { cwd: repoRoot, stdio: "pipe" });
            const oldParentSha = execFileSync("git", ["rev-parse", "HEAD"], { cwd: repoRoot, encoding: "utf8" }).trim();
            execFileSync("git", ["push", "-u", "origin", "sf/pbi-1"], { cwd: repoRoot, stdio: "pipe" });

            // PR-2 stacked directly on sf/pbi-1 (1 commit)
            execFileSync("git", ["checkout", "-b", "sf/pbi-2"], { cwd: repoRoot, stdio: "pipe" });
            writeFileSync(path.join(repoRoot, "Pbi2.kt"), "class Pbi2(val p1: Pbi1)\n", "utf8");
            execFileSync("git", ["add", "Pbi2.kt"], { cwd: repoRoot, stdio: "pipe" });
            execFileSync("git", ["commit", "-m", "PBI-2 stacked feature"], { cwd: repoRoot, stdio: "pipe" });
            execFileSync("git", ["push", "-u", "origin", "sf/pbi-2"], { cwd: repoRoot, stdio: "pipe" });

            // Simulate ADO squash-merge of PR-1 into `working` AND deletion of remote `sf/pbi-1`!
            execFileSync("git", ["checkout", "working"], { cwd: repoRoot, stdio: "pipe" });
            execFileSync("git", ["merge", "--squash", "sf/pbi-1"], { cwd: repoRoot, stdio: "pipe" });
            execFileSync("git", ["commit", "-m", "Merged PR 18494411 (squashed)"], { cwd: repoRoot, stdio: "pipe" });
            execFileSync("git", ["push", "origin", "working"], { cwd: repoRoot, stdio: "pipe" });
            execFileSync("git", ["push", "origin", "--delete", "sf/pbi-1"], { cwd: repoRoot, stdio: "pipe" });
            execFileSync("git", ["branch", "-D", "sf/pbi-1", "sf/pbi-2"], { cwd: repoRoot, stdio: "pipe" });

            const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
            const rebased = await rebaseStackedPrBranch({
                repo: config.repositories.authenticator,
                repoRoot,
                worktreesDir,
                headBranch: "sf/pbi-2",
                oldBaseBranch: "sf/pbi-1",
                newBaseBranch: "working",
                oldBaseSha: oldParentSha,
                prNumber: 18495000,
            });

            assert.equal(rebased.status, "rebased");
            assert.deepEqual(rebased.conflictFiles, []);
            assert.equal(existsSync(path.join(rebased.worktreePath, "Pbi1.kt")), true);
            assert.equal(existsSync(path.join(rebased.worktreePath, "Pbi2.kt")), true);
            // Strictly 1 commit above origin/working — zero duplicated PR-1 commits!
            const commitCount = execFileSync("git", ["rev-list", "--count", "origin/working..HEAD"], {
                cwd: rebased.worktreePath,
                encoding: "utf8",
            }).trim();
            assert.equal(commitCount, "1");

            // Conflict case: advance working touching Pbi2.kt incompatibly -> aborts cleanly
            writeFileSync(path.join(repoRoot, "Pbi2.kt"), "class Pbi2(val conflict: String)\n", "utf8");
            execFileSync("git", ["add", "Pbi2.kt"], { cwd: repoRoot, stdio: "pipe" });
            execFileSync("git", ["commit", "-m", "Conflicting upstream Pbi2"], { cwd: repoRoot, stdio: "pipe" });
            execFileSync("git", ["push", "origin", "working"], { cwd: repoRoot, stdio: "pipe" });

            const conflicted = await rebaseStackedPrBranch({
                repo: config.repositories.authenticator,
                repoRoot,
                worktreesDir,
                headBranch: "sf/pbi-2",
                oldBaseBranch: "sf/pbi-1",
                newBaseBranch: "working",
                oldBaseSha: oldParentSha,
                prNumber: 18495000,
            });
            assert.equal(conflicted.status, "conflict");
            assert.ok(conflicted.conflictFiles.includes("Pbi2.kt"));
            // Verify rebase was cleanly aborted (not stuck in rebase-merge)
            assert.equal(existsSync(path.join(conflicted.worktreePath, ".git", "rebase-merge")), false);
        } finally {
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("retargets PRs and marks Ready on ADO REST and GitHub, and formats Stack Banner below WiClose/Fixes", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-retarget-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });

        try {
            const body = formatPrBody({
                summary: "Home Attention Banner",
                workItemId: 3860000,
                verificationSummary: "Passed.",
                reviewSummary: "GO",
                repo: config.repositories.authenticator,
                stackContext: {
                    parentPrUrl: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18494411",
                    parentPbiId: 3859999,
                    parentBranch: "sf/pbi-3859999",
                    repoDefaultBase: "working",
                    position: 2,
                    total: 3,
                },
            });
            assert.ok(body.startsWith("WiClose: https://identitydivision.visualstudio.com/Engineering/_workitems/edit/3860000"));
            assert.match(body, /\*\*Stacked PR \(2\/3\)\*\*.*18494411.*AB#3859999/);

            // ADO REST retarget + undraft
            let adoPatchBody: Record<string, unknown> | null = null;
            const adoOk = await retargetPr(
                config,
                parsePrUrl("https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18495000"),
                { targetBranch: "working", markReady: true },
                async () => ({ stdout: "eyJ-tok\n", stderr: "", exitCode: 0, timedOut: false, durationMs: 5 }),
                async (_url, init) => {
                    assert.equal(init?.method, "PATCH");
                    adoPatchBody = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
                    return new Response("{}", { status: 200 });
                },
            );
            assert.equal(adoOk, true);
            assert.deepEqual(adoPatchBody, { targetRefName: "refs/heads/working", isDraft: false });

            // GitHub retarget + gh pr ready
            const ghCalls: string[][] = [];
            const ghOk = await retargetPr(
                config,
                parsePrUrl("https://github.com/AzureAD/microsoft-authentication-library-common-for-android/pull/3400"),
                { targetBranch: "dev", markReady: true },
                async (_cmd, args) => {
                    ghCalls.push([...args]);
                    return { stdout: "", stderr: "", exitCode: 0, timedOut: false, durationMs: 5 };
                },
            );
            assert.equal(ghOk, true);
            assert.ok(ghCalls.some((a) => a[0] === "pr" && a[1] === "edit" && a.includes("--base") && a.includes("dev")));
            assert.ok(ghCalls.some((a) => a[0] === "pr" && a[1] === "ready"));

            // Failed `gh pr ready` must propagate false instead of reporting markedReady=true!
            const ghReadyFail = await retargetPr(
                config,
                parsePrUrl("https://github.com/AzureAD/microsoft-authentication-library-common-for-android/pull/3400"),
                { targetBranch: "dev", markReady: true },
                async (_cmd, args) => ({
                    stdout: "",
                    stderr: args[1] === "ready" ? "permission denied" : "",
                    exitCode: args[1] === "ready" ? 1 : 0,
                    timedOut: false,
                    durationMs: 5,
                }),
            );
            assert.equal(ghReadyFail, false);
        } finally {
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("threads baseBranch + stackContext through sf-code and drives stackMode + post-merge restack-pr in Autopilot", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-stack-e2e-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");

        try {
            // 1. Verify sf-code passes baseBranch to worktree & targetBranch to publishPr + emits Stack Banner
            let wtBaseBranch: string | undefined;
            let prTargetBranch: string | undefined;
            let prDraft: boolean | undefined;
            let prBodyCaptured = "";

            const stepMap = new Map<string, unknown>();
            const ctx: WorkflowCtx<SfCodeArgs> = {
                runId: "code-stack-2",
                args: {
                    featureId: 3774178,
                    pbiId: 3860000,
                    repository: "authenticator",
                    baseBranch: "sf/pbi-3859999",
                    stackedOnPrUrl: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18494411",
                    stackedOnPbiId: 3859999,
                    stackPosition: 2,
                    stackTotal: 3,
                    skipLocalVerify: true,
                    publishMode: "draft",
                },
                phase() {},
                log() {},
                async step(key, fn) {
                    if (stepMap.has(key)) return stepMap.get(key) as never;
                    const val = await fn();
                    stepMap.set(key, val);
                    return val;
                },
                async agent(_prompt, opts) {
                    if (opts?.label?.includes("review")) {
                        return { verdict: "GO", summary: "Clean stacked diff.", findings: [] } as never;
                    }
                    return { status: "completed", summary: "Implemented SCREEN-6 banner", blocker: "", testsAdded: [], verificationNote: "" } as never;
                },
                async pause() {},
            };

            const codeRes = await runSfCode(ctx, {
                config,
                store,
                fetchWorkItemFn: async () => makeWi({ id: 3860000, title: "SCREEN-6 Home Banner", description: "Implement Home Attention Banner." }),
                findExistingPrsFn: async () => [],
                ensureWorktreeFn: async (opts) => {
                    wtBaseBranch = opts.baseBranch;
                    return {
                        repoAlias: "authenticator",
                        repoRoot: tmp,
                        worktreePath: tmp,
                        branch: opts.branch,
                        baseRef: `origin/${opts.baseBranch ?? "working"}`,
                        baseSha: "11111111",
                        reused: false,
                    };
                },
                inspectDiffFn: async () => ({
                    baseSha: "11111111",
                    headSha: "22222222",
                    changedFiles: ["Banner.kt"],
                    uncommittedFiles: [],
                    protectedViolations: [],
                    submoduleChanges: [],
                    diffStat: "1 file",
                    diffPatch: "+class Banner",
                    patchTruncated: false,
                }),
                commitSnapshotFn: async () => ({ committed: true, sha: "22222222", changedFiles: ["Banner.kt"] }),
                publishPrFn: async (_cfg, _repo, opts) => {
                    prTargetBranch = opts.targetBranch;
                    prDraft = opts.draft;
                    prBodyCaptured = opts.body;
                    return {
                        url: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18495000",
                        number: 18495000,
                        branch: opts.branch,
                        headSha: "22222222",
                        created: true,
                    };
                },
            });
            assert.equal(codeRes.status, "published");
            assert.equal(wtBaseBranch, "sf/pbi-3859999");
            assert.equal(prTargetBranch, "sf/pbi-3859999");
            assert.equal(prDraft, true);
            assert.match(prBodyCaptured, /\*\*Stacked PR \(2\/3\)\*\*/);

            // 2. Verify evaluateFeaturePulse in stackMode:
            //    (a) When PR-1 is open, immediately launches PBI-2 stacked on sf/pbi-3859999!
            //    (b) When PR-1 merges while PR-2 targets sf/pbi-3859999, recommends `restack-pr` with `markReady: true`!
            const pr1Url = "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18494411";
            const pr2Url = "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18495000";
            let pr1State = "active";
            let pr2Open = false;

            const buildFeat = (): FeatureLiveState =>
                deriveFeatureState({
                    feature: makeWi({ id: 3774178, type: "Feature", title: "Backup & Restore", parentId: null }),
                    designPrs: [],
                    children: [
                        {
                            workItem: makeWi({ id: 3859999, title: "SCREEN-3", state: "Active" }),
                            linkedPrs: [{
                                url: pr1Url,
                                prNumber: 18494411,
                                repoSlug: "msazure/One/AD-MFA-phonefactor-phoneApp-android",
                                state: pr1State,
                                isDraft: false,
                                title: "SCREEN-3",
                                headBranch: "sf/pbi-3859999",
                                baseBranch: "working",
                            }],
                        },
                        {
                            workItem: makeWi({ id: 3860000, title: "SCREEN-6", predecessorIds: [3859999] }),
                            linkedPrs: pr2Open
                                ? [{
                                    url: pr2Url,
                                    prNumber: 18495000,
                                    repoSlug: "msazure/One/AD-MFA-phonefactor-phoneApp-android",
                                    state: "active",
                                    isDraft: true,
                                    title: "SCREEN-6",
                                    headBranch: "sf/pbi-3860000",
                                    baseBranch: "sf/pbi-3859999",
                                }]
                                : [],
                        },
                    ],
                });

            const pulseDeps = {
                inspectFeatureLiveFn: async () => buildFeat(),
                fetchPrSnapshotFn: async (_cfg: typeof config, url: string) =>
                    url === pr1Url
                        ? makePrSnap({ state: pr1State, isDraft: false, headBranch: "sf/pbi-3859999", baseBranch: "working" })
                        : makePrSnap({
                            parsed: parsePrUrl(pr2Url),
                            state: "active",
                            isDraft: true,
                            headBranch: "sf/pbi-3860000",
                            baseBranch: "sf/pbi-3859999",
                        }),
            };

            const p1 = await evaluateFeaturePulse(config, store, 3774178, { ...pulseDeps, stackMode: true });
            assert.equal(p1.stackMode, true);
            assert.equal(store.getFeatureStackMode(3774178), true);
            assert.equal(p1.recommendedAction.kind, "start-next-pbi");
            assert.equal(p1.recommendedAction.pbiId, 3860000);
            assert.equal(p1.recommendedAction.baseBranch, "sf/pbi-3859999");
            assert.equal(p1.recommendedAction.stackedOnPrUrl, pr1Url);

            // PR-2 opens stacked on PR-1, then PR-1 merges -> pulse automatically recommends `restack-pr` + `markReady: true`!
            pr2Open = true;
            pr1State = "completed";
            const p2 = await evaluateFeaturePulse(config, store, 3774178, pulseDeps);
            assert.equal(p2.recommendedAction.kind, "restack-pr");
            assert.equal(p2.recommendedAction.prUrl, pr2Url);
            assert.equal(p2.recommendedAction.oldBaseBranch, "sf/pbi-3859999");
            assert.equal(p2.recommendedAction.newBaseBranch, "working");
            assert.equal(p2.recommendedAction.markReady, true);

            // 3. Verify executeRestackPr pushes --force-with-lease, retargets to `working`, and marks Ready!
            let pushedForce = false;
            let retargetCalledWith: { targetBranch: string; markReady?: boolean } | null = null;
            const restackRes = await executeRestackPr(
                { prUrl: pr2Url, newBaseBranch: "working", markReady: true, skipLocalVerify: true },
                {
                    config,
                    runner: async (cmd, args) => {
                        if (cmd === "git" && args[0] === "push" && args.includes("--force-with-lease")) {
                            pushedForce = true;
                        }
                        return { stdout: "", stderr: "", exitCode: 0, timedOut: false, durationMs: 5 };
                    },
                    fetchPrSnapshotFn: pulseDeps.fetchPrSnapshotFn,
                    rebaseStackedPrBranchFn: async () => ({
                        status: "rebased",
                        worktreePath: tmp,
                        branch: "sf/pbi-3860000",
                        headSha: "33333333",
                        newBaseSha: "44444444",
                        oldBaseSha: "11111111",
                        conflictFiles: [],
                        diagnostics: "",
                    }),
                    retargetPrFn: async (_cfg, _parsed, opts) => {
                        retargetCalledWith = opts;
                        return true;
                    },
                },
            );
            assert.equal(restackRes.status, "restacked");
            assert.equal(pushedForce, true);
            assert.deepEqual(retargetCalledWith, { targetBranch: "working", markReady: true });
            assert.equal(restackRes.markedReady, true);
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("pins real git common submodule to unmerged PR commit, respects allowSubmodulePaths, and bumps to dev after merge", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-submod-git-"));
        const commonBare = path.join(tmp, "common.git");
        const commonWork = path.join(tmp, "common-work");
        const brokerBare = path.join(tmp, "broker.git");
        const brokerWork = path.join(tmp, "broker");
        mkdirSync(commonBare, { recursive: true });
        mkdirSync(brokerBare, { recursive: true });

        const gitEnv = { ...process.env, GIT_CONFIG_COUNT: "1", GIT_CONFIG_KEY_0: "protocol.file.allow", GIT_CONFIG_VALUE_0: "always" };
        const runGit = (cwd: string, args: string[]) =>
            execFileSync("git", args, { cwd, env: gitEnv, encoding: "utf8", stdio: "pipe" }).trim();

        try {
            // Setup bare common repo with initial dev commit
            runGit(commonBare, ["init", "--bare", "-b", "dev"]);
            runGit(tmp, ["clone", commonBare, commonWork]);
            runGit(commonWork, ["config", "user.email", "sf@example.com"]);
            runGit(commonWork, ["config", "user.name", "SF Test"]);
            writeFileSync(path.join(commonWork, "Api.kt"), "object Api { fun v1() = 1 }\n", "utf8");
            runGit(commonWork, ["add", "Api.kt"]);
            runGit(commonWork, ["commit", "-m", "common initial"]);
            const baseCommonSha = runGit(commonWork, ["rev-parse", "HEAD"]);
            runGit(commonWork, ["push", "-u", "origin", "dev"]);

            // Setup bare broker repo with `common` submodule pointing at baseCommonSha
            runGit(brokerBare, ["init", "--bare", "-b", "dev"]);
            runGit(tmp, ["clone", brokerBare, brokerWork]);
            runGit(brokerWork, ["config", "user.email", "sf@example.com"]);
            runGit(brokerWork, ["config", "user.name", "SF Test"]);
            runGit(brokerWork, ["submodule", "add", commonBare, "common"]);
            writeFileSync(path.join(brokerWork, "Broker.kt"), "class Broker\n", "utf8");
            runGit(brokerWork, ["add", "-A"]);
            runGit(brokerWork, ["commit", "-m", "broker initial with common submodule"]);
            runGit(brokerWork, ["push", "-u", "origin", "dev"]);

            // Create unmerged PR branch in common
            runGit(commonWork, ["checkout", "-b", "sf/pbi-common"]);
            writeFileSync(path.join(commonWork, "Api.kt"), "object Api { fun v1() = 1; fun v2() = 2 }\n", "utf8");
            runGit(commonWork, ["add", "Api.kt"]);
            runGit(commonWork, ["commit", "-m", "Add Api.v2"]);
            const prCommonSha = runGit(commonWork, ["rev-parse", "HEAD"]);
            runGit(commonWork, ["push", "-u", "origin", "sf/pbi-common"]);

            // Create an isolated worktree of broker on a new PR branch
            const wtPath = path.join(tmp, "wt-broker");
            runGit(brokerWork, ["worktree", "add", "-b", "sf/pbi-broker", wtPath, "origin/dev"]);

            const runnerWithFileAllow = async (cmd: string, args: readonly string[], opts: { cwd?: string; env?: NodeJS.ProcessEnv }) => {
                const { runCommand } = await import("../core/exec.ts");
                return runCommand(cmd, args, { ...opts, env: { ...(opts.env ?? process.env), ...gitEnv } });
            };

            // Pin common submodule in broker worktree to unmerged PR commit `prCommonSha`
            const pin1 = await pinSubmoduleCommit({
                repoRoot: brokerWork,
                worktreePath: wtPath,
                submodulePath: "common",
                commitSha: prCommonSha,
                branch: "sf/pbi-common",
                runner: runnerWithFileAllow,
            });
            assert.equal(pin1.previousSha, baseCommonSha);
            assert.equal(pin1.pinnedSha, prCommonSha);
            assert.equal(pin1.changed, true);

            // Without allowSubmodulePaths, commitSnapshot must NOT commit the submodule bump
            const blockedCommit = await commitSnapshot(wtPath, "Should skip submodule", { runner: runnerWithFileAllow });
            assert.equal(blockedCommit.committed, false);

            // With allowSubmodulePaths: ["common"], commitSnapshot commits the exact 160000 gitlink!
            const allowedCommit = await commitSnapshot(wtPath, "Pin common to PR commit", {
                allowSubmodulePaths: ["common"],
                runner: runnerWithFileAllow,
            });
            assert.equal(allowedCommit.committed, true);
            assert.deepEqual(allowedCommit.changedFiles, ["common"]);
            assert.equal(await readSubmodulePointer(wtPath, "common", runnerWithFileAllow), prCommonSha);

            // Now merge common PR into common/dev (squash commit!) and bump broker's common submodule to origin/dev
            runGit(commonWork, ["checkout", "dev"]);
            runGit(commonWork, ["merge", "--squash", "sf/pbi-common"]);
            runGit(commonWork, ["commit", "-m", "Merged common PR"]);
            const mergedDevSha = runGit(commonWork, ["rev-parse", "HEAD"]);
            runGit(commonWork, ["push", "origin", "dev"]);

            const pin2 = await pinSubmoduleCommit({
                repoRoot: brokerWork,
                worktreePath: wtPath,
                submodulePath: "common",
                targetBranch: "dev",
                runner: runnerWithFileAllow,
            });
            assert.equal(pin2.previousSha, prCommonSha);
            assert.equal(pin2.pinnedSha, mergedDevSha);
            assert.equal(pin2.changed, true);

            const bumpCommit = await commitSnapshot(wtPath, "Update common submodule to dev", {
                allowSubmodulePaths: ["common"],
                runner: runnerWithFileAllow,
            });
            assert.equal(bumpCommit.committed, true);
            assert.equal(await readSubmodulePointer(wtPath, "common", runnerWithFileAllow), mergedDevSha);
        } finally {
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("drives cross-repo common -> broker submodule stacking, blocks premature broker merge, and auto-bumps to dev on common merge", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-xrepo-sub-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");

        const commonPrUrl = "https://github.com/AzureAD/microsoft-authentication-library-common-for-android/pull/3410";
        const brokerPrUrl = "https://msft.ghe.com/security/ad-accounts-for-android/pull/430";
        let commonPrState = "OPEN";
        let brokerPrOpen = false;
        let brokerPrDraft = true;
        let brokerApproved = false;

        const buildFeat = (): FeatureLiveState =>
            deriveFeatureState({
                feature: makeWi({ id: 3900001, type: "Feature", title: "IPC Retry Telemetry", parentId: null }),
                designPrs: [],
                children: [
                    {
                        workItem: makeWi({ id: 3900010, title: "Emit IPC retry count in common", tags: ["repo:common"], state: "Active" }),
                        linkedPrs: [{
                            url: commonPrUrl,
                            prNumber: 3410,
                            repoSlug: "AzureAD/microsoft-authentication-library-common-for-android",
                            state: commonPrState,
                            isDraft: false,
                            title: "Emit IPC retry count",
                            headBranch: "sf/pbi-3900010",
                            baseBranch: "dev",
                            headSha: "aaaa1111aaaa1111aaaa1111aaaa1111aaaa1111",
                        }],
                    },
                    {
                        workItem: makeWi({ id: 3900011, title: "Allowlist attribute in broker4j", tags: ["repo:broker"], predecessorIds: [3900010] }),
                        linkedPrs: brokerPrOpen
                            ? [{
                                url: brokerPrUrl,
                                prNumber: 430,
                                repoSlug: "security/ad-accounts-for-android",
                                state: "OPEN",
                                isDraft: brokerPrDraft,
                                title: "Allowlist attribute in broker4j",
                                headBranch: "sf/pbi-3900011",
                                baseBranch: "dev",
                                headSha: "bbbb2222",
                            }]
                            : [],
                    },
                ],
            });

        const pulseDeps = {
            inspectFeatureLiveFn: async () => buildFeat(),
            fetchPrSnapshotFn: async (_cfg: typeof config, url: string) =>
                url === commonPrUrl
                    ? makePrSnap({
                        parsed: parsePrUrl(commonPrUrl),
                        state: commonPrState,
                        isDraft: false,
                        headBranch: "sf/pbi-3900010",
                        baseBranch: "dev",
                        headSha: "aaaa1111aaaa1111aaaa1111aaaa1111aaaa1111",
                    })
                    : makePrSnap({
                        parsed: parsePrUrl(brokerPrUrl),
                        state: "OPEN",
                        isDraft: brokerPrDraft,
                        headBranch: "sf/pbi-3900011",
                        baseBranch: "dev",
                        headSha: "bbbb2222",
                        approval: {
                            decision: brokerApproved ? "approved" : "review-required",
                            approvedBy: brokerApproved ? ["Fadi"] : [],
                            changesRequestedBy: [],
                            requiredApprovalsMet: brokerApproved,
                        },
                    }),
        };

        try {
            // 1. Common PR is open -> stackMode immediately unblocks Broker PBI with submodulePin!
            const p1 = await evaluateFeaturePulse(config, store, 3900001, { ...pulseDeps, stackMode: true });
            assert.equal(p1.recommendedAction.kind, "start-next-pbi");
            assert.equal(p1.recommendedAction.pbiId, 3900011);
            assert.equal(p1.recommendedAction.repository, "broker");
            assert.equal(p1.recommendedAction.submodulePinPath, "common");
            assert.equal(p1.recommendedAction.submodulePinSha, "aaaa1111aaaa1111aaaa1111aaaa1111aaaa1111");
            assert.equal(p1.recommendedAction.submoduleUpstreamRepo, "common");

            // 2. Verify DO NOT MERGE BEFORE UPSTREAM banner in formatPrBody
            const bannerBody = formatPrBody({
                summary: "Allowlist attribute.",
                workItemId: 3900011,
                verificationSummary: "Passed.",
                reviewSummary: "GO",
                repo: config.repositories.broker,
                stackContext: {
                    parentPrUrl: commonPrUrl,
                    parentPbiId: 3900010,
                    parentBranch: "dev",
                    repoDefaultBase: "dev",
                    submodulePin: {
                        path: "common",
                        commitSha: "aaaa1111aaaa1111aaaa1111aaaa1111aaaa1111",
                        upstreamRepo: "common",
                        upstreamDefaultBase: "dev",
                        upstreamBranch: "sf/pbi-3900010",
                    },
                },
            });
            assert.match(bannerBody, /Cross-Repo Stacked PR \(DO NOT MERGE BEFORE UPSTREAM\)/);
            assert.match(bannerBody, /aaaa1111aa/);

            // 3. Merge-order safety: even if Broker PR is non-draft & approved while Common PR is still OPEN,
            //    Autopilot MUST NOT emit notify-ready-to-merge for Broker!
            brokerPrOpen = true;
            brokerPrDraft = false;
            brokerApproved = true;
            const p2 = await evaluateFeaturePulse(config, store, 3900001, pulseDeps);
            assert.equal(p2.recommendedAction.kind, "noop");

            // 4. Common PR merges -> Autopilot immediately emits `sync-submodule` with `markReady: true`!
            brokerPrDraft = true;
            brokerApproved = false;
            commonPrState = "MERGED";
            const p3 = await evaluateFeaturePulse(config, store, 3900001, pulseDeps);
            assert.equal(p3.recommendedAction.kind, "sync-submodule");
            assert.equal(p3.recommendedAction.prUrl, brokerPrUrl);
            assert.equal(p3.recommendedAction.submodulePath, "common");
            assert.equal(p3.recommendedAction.upstreamDefaultBase, "dev");
            assert.equal(p3.recommendedAction.markReady, true);

            // 5. executeSubmoduleSync on API drift -> returns verify-failed without pushing (so Autopilot triggers sf-watch!)
            let pushedOnDrift = false;
            const driftRes = await executeSubmoduleSync(
                { prUrl: brokerPrUrl, repository: "broker", submodulePath: "common", upstreamTargetBranch: "dev" },
                {
                    config,
                    runner: async (cmd, args) => {
                        if (cmd === "git" && args[0] === "push") pushedOnDrift = true;
                        return { stdout: "", stderr: "", exitCode: 0, timedOut: false, durationMs: 5 };
                    },
                    fetchPrSnapshotFn: pulseDeps.fetchPrSnapshotFn,
                    ensurePrWorktreeFn: async () => ({
                        repoAlias: "broker", repoRoot: tmp, worktreePath: tmp,
                        branch: "sf/pbi-3900011", baseRef: "origin/dev", baseSha: "0000", reused: true,
                    }),
                    pinSubmoduleCommitFn: async () => ({
                        submodulePath: "common", previousSha: "aaaa1111", pinnedSha: "cccc3333", changed: true,
                    }),
                    inspectDiffFn: async () => ({
                        baseSha: "0000", headSha: "bbbb2222", changedFiles: ["common"], uncommittedFiles: [],
                        protectedViolations: [], submoduleChanges: ["common"], diffStat: "", diffPatch: "", patchTruncated: false,
                    }),
                    runLocalVerificationFn: async () => ({
                        outcome: "code-error", command: "gradlew", tasks: [":broker4j:test"],
                        exitCode: 1, durationMs: 100, summary: "Compile failed",
                        diagnostics: "Unresolved reference: oldMethodName",
                    }),
                },
            );
            assert.equal(driftRes.status, "verify-failed");
            assert.equal(pushedOnDrift, false);
            assert.match(driftRes.diagnostics, /oldMethodName/);

            // 6. executeSubmoduleSync on green verify -> commits, pushes forward (NO force push!), and calls markPrReady!
            let pushArgs: string[] = [];
            let markedReadyCalled = false;
            const okRes = await executeSubmoduleSync(
                { prUrl: brokerPrUrl, repository: "broker", submodulePath: "common", upstreamTargetBranch: "dev", markReady: true },
                {
                    config,
                    runner: async (cmd, args) => {
                        if (cmd === "git" && args[0] === "push") pushArgs = [...args];
                        return { stdout: "", stderr: "", exitCode: 0, timedOut: false, durationMs: 5 };
                    },
                    fetchPrSnapshotFn: pulseDeps.fetchPrSnapshotFn,
                    ensurePrWorktreeFn: async () => ({
                        repoAlias: "broker", repoRoot: tmp, worktreePath: tmp,
                        branch: "sf/pbi-3900011", baseRef: "origin/dev", baseSha: "0000", reused: true,
                    }),
                    pinSubmoduleCommitFn: async () => ({
                        submodulePath: "common", previousSha: "aaaa1111", pinnedSha: "cccc3333", changed: true,
                    }),
                    inspectDiffFn: async () => ({
                        baseSha: "0000", headSha: "bbbb2222", changedFiles: ["common"], uncommittedFiles: [],
                        protectedViolations: [], submoduleChanges: ["common"], diffStat: "", diffPatch: "", patchTruncated: false,
                    }),
                    runLocalVerificationFn: async () => ({
                        outcome: "passed", command: "gradlew", tasks: [":broker4j:test"],
                        exitCode: 0, durationMs: 100, summary: "Passed", diagnostics: "",
                    }),
                    commitSnapshotFn: async (_wt, _msg, opts) => {
                        assert.deepEqual(opts?.allowSubmodulePaths, ["common"]);
                        return { committed: true, sha: "dddd4444", changedFiles: ["common"] };
                    },
                    markPrReadyFn: async () => {
                        markedReadyCalled = true;
                        return true;
                    },
                },
            );
            assert.equal(okRes.status, "synced");
            assert.equal(okRes.markedReady, true);
            assert.equal(markedReadyCalled, true);
            assert.equal(pushArgs.includes("--force-with-lease"), false);
            assert.ok(pushArgs.includes("HEAD:refs/heads/sf/pbi-3900011"));

            // Once marked synced in store, next pulse will NOT loop on sync-submodule!
            store.markPrSubmoduleSynced(brokerPrUrl, okRes.pinnedSubmoduleSha);
            const p4 = await evaluateFeaturePulse(config, store, 3900001, pulseDeps);
            assert.notEqual(p4.recommendedAction.kind, "sync-submodule");
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });
});
