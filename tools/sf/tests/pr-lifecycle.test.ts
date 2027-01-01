// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";
import { loadConfig } from "../core/config.ts";
import { deriveFeatureState, type FeatureLiveState } from "../core/feature-state.ts";
import { derivePrLifecycle, evaluateFeaturePulse } from "../core/pr-lifecycle.ts";
import type { AdoWorkItem, PrSnapshot } from "../core/providers.ts";
import { RunStore } from "../core/store.ts";
import { startDashboardServer } from "../dashboard/server.ts";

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
        title: "FRX Restore Screen (SCREEN-3)",
        state: "active",
        isDraft: false,
        headBranch: "sf/pbi-3859999",
        headSha: "3eb0f05832",
        baseBranch: "working",
        mergeable: "succeeded",
        checks: [
            { name: "AndroidBuild-PR-Checks", status: "approved", conclusion: "approved" },
            { name: "AI PR Review", status: "approved", conclusion: "approved" },
        ],
        unresolvedThreads: [],
        changedFiles: ["PhoneFactor/app/src/main/java/Foo.kt"],
        approval: {
            decision: "review-required",
            approvedBy: [],
            changesRequestedBy: [],
            requiredApprovalsMet: false,
        },
        ...overrides,
    };
}

function makeWi(overrides: Partial<AdoWorkItem> & { id: number; title: string }): AdoWorkItem {
    return {
        type: "Product Backlog Item",
        state: "Active",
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

describe("PR lifecycle state machine & Feature Autopilot pulse", () => {
    it("derives exact lifecycle phases, detects follow-up reply fingerprint changes, and distinguishes infra flakes", () => {
        const humanSnap = makePrSnap({
            unresolvedThreads: [
                {
                    id: "278584129",
                    filePath: "AppLockManager.kt",
                    line: 42,
                    author: "Siddhi Jain",
                    isBot: false,
                    lastUpdatedAt: "2026-12-31T16:00:00Z",
                    body: "Handle overlapping suppression scopes.",
                    isResolved: false,
                },
            ],
        });
        const lcHuman1 = derivePrLifecycle(humanSnap);
        assert.equal(lcHuman1.phase, "human-comments");
        assert.equal(lcHuman1.humanThreadCount, 1);
        assert.deepEqual(lcHuman1.humanAuthors, ["Siddhi Jain"]);
        assert.equal(lcHuman1.readyToMerge, false);

        // New follow-up reply on the same thread changes the fingerprint!
        const lcHuman2 = derivePrLifecycle(
            makePrSnap({
                unresolvedThreads: [
                    { ...humanSnap.unresolvedThreads[0], lastUpdatedAt: "2026-12-31T18:30:00Z" },
                ],
            }),
        );
        assert.notEqual(lcHuman1.fingerprint, lcHuman2.fingerprint);

        // Non-PR CI infra flake (Base branch coverage report) -> ci-infra-flake, not ci-failed
        const lcFlake = derivePrLifecycle(
            makePrSnap({
                checks: [
                    {
                        name: "AndroidBuild-PR-Checks",
                        status: "rejected",
                        conclusion: "rejected",
                        buildResult: "partiallySucceeded",
                        failedJobs: ["Base branch coverage report (failed)"],
                        diagnosticExcerpt: "GetTestRunSummaryAsync: Run summary is not available",
                    },
                ],
            }),
        );
        assert.equal(lcFlake.phase, "ci-infra-flake");

        // Approved + green CI + 0 open threads (non-draft) -> approved-ready-to-merge
        const lcApproved = derivePrLifecycle(
            makePrSnap({
                approval: {
                    decision: "approved",
                    approvedBy: ["Siddhi Jain"],
                    changesRequestedBy: [],
                    requiredApprovalsMet: true,
                },
            }),
        );
        assert.equal(lcApproved.phase, "approved-ready-to-merge");
        assert.equal(lcApproved.readyToMerge, true);

        // GitHub action_required & startup_failure conclusions MUST block merge readiness!
        for (const blockingConc of ["action_required", "startup_failure"]) {
            const lcBlocking = derivePrLifecycle(
                makePrSnap({
                    checks: [{ name: "Security Gate", status: "COMPLETED", conclusion: blockingConc }],
                    approval: {
                        decision: "approved",
                        approvedBy: ["Siddhi Jain"],
                        changesRequestedBy: [],
                        requiredApprovalsMet: true,
                    },
                }),
            );
            assert.equal(lcBlocking.phase, "ci-failed", `Expected ci-failed for ${blockingConc}`);
            assert.equal(lcBlocking.readyToMerge, false);
        }

        // Draft PR with approval still waits (not ready to merge while draft)
        const lcDraftApproved = derivePrLifecycle(
            makePrSnap({
                isDraft: true,
                approval: {
                    decision: "approved",
                    approvedBy: ["Siddhi Jain"],
                    changesRequestedBy: [],
                    requiredApprovalsMet: true,
                },
            }),
        );
        assert.equal(lcDraftApproved.phase, "awaiting-approval");
        assert.equal(lcDraftApproved.readyToMerge, false);
    });

    it("drives the full multi-tick PR-to-next-PBI lifecycle without looping or spamming", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-pulse-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        const pr1Url = "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18494411";
        const pr2Url = "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18499999";

        const featureWi = makeWi({ id: 3774178, type: "Feature", title: "Backup & Restore UX", parentId: null });
        const pbi1Wi = makeWi({ id: 3859999, title: "FRX Restore Screen (SCREEN-3)", state: "Active" });
        const pbi2Wi = makeWi({ id: 3860000, title: "Home Attention Banner (SCREEN-6)", state: "New", predecessorIds: [3859999] });

        let pr1State = "active";
        let pr2State: string | null = null;
        let currentPr1Snap = makePrSnap({
            unresolvedThreads: [
                {
                    id: "278584129",
                    filePath: "AppLockManager.kt",
                    line: 42,
                    author: "Siddhi Jain",
                    isBot: false,
                    lastUpdatedAt: "2026-12-31T16:00:00Z",
                    body: "Please handle overlapping scopes.",
                    isResolved: false,
                },
            ],
        });

        const buildFeatureState = (): FeatureLiveState =>
            deriveFeatureState({
                feature: featureWi,
                designPrs: [],
                children: [
                    {
                        workItem: pbi1Wi,
                        linkedPrs: [
                            {
                                url: pr1Url,
                                prNumber: 18494411,
                                repoSlug: "msazure/One/AD-MFA-phonefactor-phoneApp-android",
                                state: pr1State,
                                isDraft: false,
                                title: "FRX Restore Screen",
                            },
                        ],
                    },
                    {
                        workItem: pbi2Wi,
                        linkedPrs: pr2State
                            ? [
                                {
                                    url: pr2Url,
                                    prNumber: 18499999,
                                    repoSlug: "msazure/One/AD-MFA-phonefactor-phoneApp-android",
                                    state: pr2State,
                                    isDraft: false,
                                    title: "Home Attention Banner",
                                },
                            ]
                            : [],
                    },
                ],
            });

        const deps = {
            inspectFeatureLiveFn: async () => buildFeatureState(),
            fetchPrSnapshotFn: async (_cfg: typeof config, url: string) => {
                if (url === pr1Url) return currentPr1Snap;
                return makePrSnap({
                    parsed: { ...currentPr1Snap.parsed, prNumber: 18499999, url: pr2Url },
                    state: pr2State ?? "completed",
                });
            },
        };

        try {
            // Tick 1: Late human comment from Siddhi arrives -> triggers run-watch
            const p1 = await evaluateFeaturePulse(config, store, 3774178, deps);
            assert.equal(p1.recommendedAction.kind, "run-watch");
            assert.equal(p1.recommendedAction.hasHumanComments, true);
            assert.equal(p1.recommendedAction.humanPolicy, "auto-tactical-escalate-design");

            // Tick 2: Once handled/escalated with no new reply -> noop (anti-loop!)
            store.markPrLifecycleHandled(pr1Url, p1.recommendedAction.fingerprint);
            const p2 = await evaluateFeaturePulse(config, store, 3774178, deps);
            assert.equal(p2.recommendedAction.kind, "noop");

            // Tick 3: Fix pushed, Siddhi approves -> notify-ready-to-merge!
            currentPr1Snap = makePrSnap({
                headSha: "70d409eee7",
                unresolvedThreads: [],
                approval: {
                    decision: "approved",
                    approvedBy: ["Siddhi Jain"],
                    changesRequestedBy: [],
                    requiredApprovalsMet: true,
                },
            });
            const p3 = await evaluateFeaturePulse(config, store, 3774178, deps);
            assert.equal(p3.recommendedAction.kind, "notify-ready-to-merge");
            assert.deepEqual(p3.recommendedAction.approvedBy, ["Siddhi Jain"]);

            // Tick 4: Still awaiting human merge on same head SHA -> noop (no notification spam!)
            const p4 = await evaluateFeaturePulse(config, store, 3774178, deps);
            assert.equal(p4.recommendedAction.kind, "noop");

            // Tick 5: User merges PR-1 (even while cross-org PBI-1 ADO state is still "Active"!)
            // -> automatically detects merge & advances to PBI-2 (AB#3860000) as Draft PR!
            pr1State = "completed";
            currentPr1Snap = makePrSnap({ headSha: "70d409eee7", state: "completed" });
            const p5 = await evaluateFeaturePulse(config, store, 3774178, deps);
            assert.deepEqual(p5.newlyMergedPrUrls, [pr1Url]);
            assert.equal(p5.recommendedAction.kind, "start-next-pbi");
            assert.equal(p5.recommendedAction.pbiId, 3860000);
            assert.equal(p5.recommendedAction.repository, "authenticator");
            assert.equal(p5.recommendedAction.publishMode, "draft");

            // Tick 6: After PBI-2 PR also merges -> feature-complete + clearAutomation!
            pr2State = "completed";
            const p6 = await evaluateFeaturePulse(config, store, 3774178, deps);
            assert.equal(p6.recommendedAction.kind, "feature-complete");
            assert.equal(p6.recommendedAction.clearAutomation, true);
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("serves GET /api/lifecycle?refresh=1 and tracks 0-credit PR transitions in the dashboard", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-dash-lc-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        const prUrl = "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18494411";

        store.upsertPrLifecycle({
            prUrl,
            featureId: "3774178",
            pbiId: "3859999",
            repo: "authenticator",
            phase: "awaiting-approval",
            fingerprint: "old-fp",
            headSha: "3eb0f05832",
            summary: "Waiting on approval",
            payload: {},
        });

        const handle = await startDashboardServer(
            { port: 0, host: "127.0.0.1" },
            {
                config,
                store,
                fetchPrSnapshotFn: async () =>
                    makePrSnap({
                        approval: {
                            decision: "approved",
                            approvedBy: ["Siddhi Jain"],
                            changesRequestedBy: [],
                            requiredApprovalsMet: true,
                        },
                    }),
            },
        );
        try {
            const res = (await (await fetch(`${handle.url}/api/lifecycle?refresh=1`)).json()) as {
                lifecycles: Array<{ prUrl: string; phase: string }>;
                transitions: Array<{ prUrl: string; phase: string; previousPhase: string | null }>;
            };
            assert.equal(res.lifecycles.length, 1);
            assert.equal(res.lifecycles[0].phase, "approved-ready-to-merge");
            assert.equal(res.transitions.length, 1);
            assert.equal(res.transitions[0].previousPhase, "awaiting-approval");
            assert.equal(res.transitions[0].phase, "approved-ready-to-merge");
        } finally {
            await handle.close();
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });
});
