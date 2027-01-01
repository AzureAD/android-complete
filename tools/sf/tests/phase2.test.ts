// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import assert from "node:assert/strict";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";
import { loadConfig } from "../core/config.ts";
import { deriveFeatureState, type LinkedPrInfo } from "../core/feature-state.ts";
import type { AdoWorkItem } from "../core/providers.ts";
import { RunStore } from "../core/store.ts";
import {
    DESIGN_META_SCHEMA,
    PLAN_OUTPUT_SCHEMA,
    type PlanOutput,
    type WorkflowAgentOptions,
    type WorkflowCtx,
} from "../workflows/helpers.ts";
import { runSfDesign, type SfDesignArgs } from "../workflows/sf-design.ts";
import { runSfPlan, topoSortPbis, validatePlanGraph, type SfPlanArgs } from "../workflows/sf-plan.ts";

class PauseAbortError extends Error {
    constructor(key: string) {
        super(`Paused at ${key}`);
        this.name = "AbortError";
    }
}

function createReplayHarness<TArgs>(
    runId: string,
    args: TArgs,
    agentHandler: (label: string, prompt: string, opts?: WorkflowAgentOptions) => unknown | Promise<unknown>,
) {
    const stepJournal = new Map<string, unknown>();
    const agentJournal = new Map<string, unknown>();
    const resumedPauses = new Set<string>();
    const agentInvocations: string[] = [];

    function makeCtx(): WorkflowCtx<TArgs> {
        return {
            runId,
            args,
            async agent<T>(prompt: string, opts?: WorkflowAgentOptions): Promise<T | null> {
                const key = `${opts?.label ?? ""}:${opts?.agent ?? ""}`;
                if (agentJournal.has(key)) return agentJournal.get(key) as T;
                agentInvocations.push(opts?.label ?? "unnamed");
                const value = await agentHandler(opts?.label ?? "", prompt, opts);
                agentJournal.set(key, value);
                return value as T;
            },
            async step<T>(key: string, producer: () => T | Promise<T>, opts?: { volatile?: boolean }): Promise<T> {
                if (!opts?.volatile && stepJournal.has(key)) return stepJournal.get(key) as T;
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

    return { makeCtx, agentInvocations };
}

function assertNativeSchema(schema: Record<string, unknown>, loc = "$"): void {
    assert.equal(typeof schema.type, "string", `${loc} must have string type`);
    for (const forbidden of ["oneOf", "allOf", "const", "$ref"]) {
        assert.equal(forbidden in schema, false, `${loc} must not contain ${forbidden}`);
    }
    if (schema.type === "object") {
        assert.equal(schema.additionalProperties, false, `${loc} must set additionalProperties: false`);
        const props = schema.properties as Record<string, Record<string, unknown>>;
        const req = schema.required as string[];
        for (const k of Object.keys(props)) {
            assert.ok(req.includes(k), `${loc}.${k} must be in required`);
            assertNativeSchema(props[k], `${loc}.${k}`);
        }
    } else if (schema.type === "array") {
        const items = schema.items as Record<string, unknown>;
        assert.equal(items.type, "object", `${loc}.items must be object-shaped`);
        assertNativeSchema(items, `${loc}[]`);
    }
}

function makeWi(overrides: Partial<AdoWorkItem> & { id: number; title: string }): AdoWorkItem {
    return {
        type: "Product Backlog Item",
        state: "New",
        assignedTo: null,
        description: "",
        acceptanceCriteria: "",
        areaPath: "Engineering\\Auth Client\\Android Authenticator App",
        iterationPath: "Engineering\\Current",
        tags: [],
        parentId: null,
        childIds: [],
        predecessorIds: [],
        relations: [],
        ...overrides,
    };
}

describe("Phase 2 schemas", () => {
    it("DESIGN_META_SCHEMA and PLAN_OUTPUT_SCHEMA strictly match provider-native subset", () => {
        assertNativeSchema(DESIGN_META_SCHEMA as unknown as Record<string, unknown>);
        assertNativeSchema(PLAN_OUTPUT_SCHEMA as unknown as Record<string, unknown>);
    });
});

describe("deriveFeatureState (zero-lock teammate handoff)", () => {
    const feature = makeWi({ id: 3755243, type: "Feature", title: "Passkey 1st MFA", state: "Active" });

    it("derives all 6 lifecycle stages cleanly from external ADO + PR state alone", () => {
        // 1. needs-design
        const s1 = deriveFeatureState({ feature, designPrs: [], children: [] });
        assert.equal(s1.stage, "needs-design");
        assert.match(s1.nextCommand, /\/sf-design featureId:3755243/);

        // 2. design-in-review
        const openDesignPr: LinkedPrInfo = {
            url: "https://dev.azure.com/IdentityDivision/DevEx/_git/AuthLibrariesApiReview/pullrequest/30074",
            prNumber: 30074,
            repoSlug: "IdentityDivision/DevEx/AuthLibrariesApiReview",
            state: "active",
            isDraft: false,
            title: "[Design] Passkey 1st MFA",
        };
        const s2 = deriveFeatureState({ feature, designPrs: [openDesignPr], children: [] });
        assert.equal(s2.stage, "design-in-review");

        // 3. needs-plan
        const s3 = deriveFeatureState({
            feature,
            designPrs: [{ ...openDesignPr, state: "completed" }],
            children: [],
        });
        assert.equal(s3.stage, "needs-plan");
        assert.match(s3.nextCommand, /\/sf-plan featureId:3755243/);

        // 4. ready-to-code (respects predecessor dependencies!)
        const pbi1 = makeWi({ id: 101, title: "Flight 1 vertical slice", tags: ["repo:authenticator"] });
        const pbi2 = makeWi({ id: 102, title: "Flight 2 vertical slice", tags: ["repo:authenticator"], predecessorIds: [101] });
        const s4 = deriveFeatureState({
            feature,
            designPrs: [{ ...openDesignPr, state: "completed" }],
            children: [
                { workItem: pbi1, linkedPrs: [] },
                { workItem: pbi2, linkedPrs: [] },
            ],
        });
        assert.equal(s4.stage, "ready-to-code");
        assert.deepEqual(s4.readyPbis.map((p) => p.id), [101]);
        assert.equal(s4.nextCommand, "/sf-code pbiId:101 repository:authenticator");

        // 5. watching-prs
        const openCodePr: LinkedPrInfo = {
            url: "https://dev.azure.com/msazure/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18440151",
            prNumber: 18440151,
            repoSlug: "msazure/One/AD-MFA-phonefactor-phoneApp-android",
            state: "active",
            isDraft: false,
            title: "PBI-1",
        };
        const s5 = deriveFeatureState({
            feature,
            designPrs: [{ ...openDesignPr, state: "completed" }],
            children: [
                { workItem: pbi1, linkedPrs: [openCodePr] },
                { workItem: pbi2, linkedPrs: [] },
            ],
        });
        assert.equal(s5.stage, "watching-prs");
        assert.match(s5.nextCommand, /\/sf-watch prUrl:.*18440151/);

        // 6. complete
        const s6 = deriveFeatureState({
            feature,
            designPrs: [{ ...openDesignPr, state: "completed" }],
            children: [
                { workItem: { ...pbi1, state: "Done" }, linkedPrs: [] },
                { workItem: { ...pbi2, state: "Closed" }, linkedPrs: [] },
            ],
        });
        assert.equal(s6.stage, "complete");
    });

    it("fails closed when an external predecessor work item is missing/unreadable and unblocks when resolved done", () => {
        const feature = makeWi({ id: 3755243, type: "Feature", title: "Passkey 1st MFA" });
        const pbi = makeWi({ id: 3859763, title: "Depends on external item", predecessorIds: [999999] });

        // Unknown external predecessor -> MUST NOT be marked ready
        const blocked = deriveFeatureState({
            feature,
            designPrs: [],
            children: [{ workItem: pbi, linkedPrs: [] }],
        });
        assert.equal(blocked.readyPbis.length, 0);
        assert.equal(blocked.children[0].isReady, false);

        // External predecessor resolved as Done -> unblocks cleanly
        const unblocked = deriveFeatureState({
            feature,
            designPrs: [],
            children: [{ workItem: pbi, linkedPrs: [] }],
            externalPredecessorDoneById: new Map([[999999, true]]),
        });
        assert.equal(unblocked.readyPbis.length, 1);
        assert.equal(unblocked.children[0].isReady, true);

        // Unknown PR state stays in-flight (never allows duplicate implementation or premature completion)
        const unknownPrState = deriveFeatureState({
            feature,
            designPrs: [],
            children: [{
                workItem: makeWi({ id: 3859764, title: "Has unknown PR" }),
                linkedPrs: [
                    { url: "https://github.com/a/b/pull/1", prNumber: 1, repoSlug: "a/b", state: "completed", isDraft: false, title: "Old" },
                    { url: "https://github.com/a/b/pull/2", prNumber: 2, repoSlug: "a/b", state: "unknown", isDraft: false, title: "Unreadable" },
                ],
            }],
        });
        assert.equal(unknownPrState.children[0].isDone, false);
        assert.equal(unknownPrState.children[0].isReady, false);
        assert.equal(unknownPrState.stage, "watching-prs");
    });
});

describe("validatePlanGraph & topoSortPbis", () => {
    const config = loadConfig(process.cwd());

    it("accepts a valid vertical DAG and sorts prerequisites first", () => {
        const plan: PlanOutput = {
            summary: "2 vertical PBIs + pre-mortem",
            pbis: [
                {
                    localId: "PBI-3",
                    title: "Post-implementation pre-mortem",
                    repository: "authenticator",
                    dependsOn: [{ id: "PBI-1" }, { id: "PBI-2" }],
                    isPremortem: true,
                    summary: "Pre-mortem",
                    acceptanceCriteria: [{ criterion: "Draft and review" }],
                    files: [],
                    tests: [],
                },
                {
                    localId: "PBI-2",
                    title: "Flight #2 Passkey scopes + tests",
                    repository: "authenticator",
                    dependsOn: [{ id: "PBI-1" }],
                    isPremortem: false,
                    summary: "Vertical slice 2",
                    acceptanceCriteria: [{ criterion: "Passkey scope works" }],
                    files: [{ path: "Passkey.kt" }],
                    tests: [{ path: "PasskeyTest.kt" }],
                },
                {
                    localId: "PBI-1",
                    title: "Flight #1 Post-policy DR + telemetry + tests",
                    repository: "authenticator",
                    dependsOn: [],
                    isPremortem: false,
                    summary: "Vertical slice 1",
                    acceptanceCriteria: [{ criterion: "DR works" }],
                    files: [{ path: "Dr.kt" }],
                    tests: [{ path: "DrTest.kt" }],
                },
            ],
        };

        const res = validatePlanGraph(plan, config);
        assert.equal(res.valid, true);
        assert.deepEqual(res.errors, []);
        assert.deepEqual(topoSortPbis(plan.pbis).map((p) => p.localId), ["PBI-1", "PBI-2", "PBI-3"]);
    });

    it("rejects dependency cycles, unknown repos, and reverse pre-mortem deps", () => {
        const badPlan: PlanOutput = {
            summary: "Broken plan",
            pbis: [
                {
                    localId: "PBI-1",
                    title: "Flight declaration only",
                    repository: "design-docs",
                    dependsOn: [{ id: "PBI-2" }],
                    isPremortem: false,
                    summary: "x",
                    acceptanceCriteria: [],
                    files: [],
                    tests: [],
                },
                {
                    localId: "PBI-2",
                    title: "Pre-mortem",
                    repository: "authenticator",
                    dependsOn: [{ id: "PBI-1" }],
                    isPremortem: true,
                    summary: "y",
                    acceptanceCriteria: [],
                    files: [],
                    tests: [],
                },
            ],
        };
        const res = validatePlanGraph(badPlan, config);
        assert.equal(res.valid, false);
        assert.ok(res.errors.some((e) => /non-delivery repository/i.test(e)));
        assert.ok(res.errors.some((e) => /cycle/i.test(e)));
        assert.ok(res.errors.some((e) => /must not depend on pre-mortem/i.test(e)));
        assert.ok(res.warnings.some((w) => /standalone flight-declaration/i.test(w)));
    });
});

describe("sf-design workflow", () => {
    it("writes plain Markdown files, performs surgical revision, survives crash replay, and opens AuthLibrariesApiReview PR", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-design-test-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        const designWtDir = path.join(tmp, ".factory", "worktrees", "design-docs", "sf-design-3755243");
        mkdirSync(designWtDir, { recursive: true });

        let r2Attempts = 0;
        let notedFeature = false;

        try {
            const harness = createReplayHarness<SfDesignArgs>(
                "design-run-1",
                { featureId: 3755243, prompt: "Passkey 1st MFA scopes", repositories: ["authenticator"], publishMode: "draft" },
                (label) => {
                    const runDir = path.join(config.runsDir, "design-run-1");
                    if (label === "sf-design:research") {
                        return "# Evidence\nVerified `authenticator:PasskeyRegistrationUseCase.kt:1243`.";
                    }
                    if (label === "sf-design:author") {
                        writeFileSync(path.join(runDir, "design.md"), "# Engineering Design\n\n" + "Detailed verified architecture with \"quotes\" and ```json\n{\"a\":1}\n```.\n".repeat(4), "utf8");
                        writeFileSync(path.join(runDir, "review-brief.md"), "# Human Design Review Brief\n\nSummary for reviewers.\n", "utf8");
                        return {
                            title: "Passkey 1st MFA Registration Scopes",
                            summary: "Drops ngcMfa behind EcsFlight.",
                            targetRepos: [{ alias: "authenticator" }],
                            featureFlags: [{ name: "FirstMfaPasskeyRegistration", repo: "authenticator", framework: "EcsFlight", defaultOff: true }],
                            openDecisions: [],
                        };
                    }
                    if (label === "sf-design:review:1") {
                        return {
                            verdict: "REVISE",
                            summary: "One blocking finding on rotation.",
                            findings: [{ severity: "blocking", file: "design.md", issue: "Specify rotation token preservation", suggestedFix: "Bind token store to ViewModel" }],
                        };
                    }
                    if (label === "sf-design:revise:1") {
                        const cur = readFileSync(path.join(runDir, "design.md"), "utf8");
                        writeFileSync(path.join(runDir, "design.md"), cur + "\n## Rotation Safety\nToken store bound to ViewModel.\n", "utf8");
                        return {
                            title: "Passkey 1st MFA Registration Scopes",
                            summary: "Drops ngcMfa behind EcsFlight with rotation safety.",
                            targetRepos: [{ alias: "authenticator" }],
                            featureFlags: [{ name: "FirstMfaPasskeyRegistration", repo: "authenticator", framework: "EcsFlight", defaultOff: true }],
                            openDecisions: [],
                        };
                    }
                    if (label === "sf-design:review:2") {
                        r2Attempts++;
                        if (r2Attempts === 1) throw new Error("Simulated restart mid design review round 2");
                        return { verdict: "GO", summary: "All findings resolved.", findings: [] };
                    }
                    throw new Error(`Unexpected label: ${label}`);
                },
            );

            const deps = {
                config,
                store,
                fetchWorkItemFn: async () => makeWi({ id: 3755243, type: "Feature", title: "Passkey 1st MFA", description: "Allow Passkey as 1st MFA" }),
                ensureWorktreeFn: async () => ({
                    repoAlias: "design-docs",
                    repoRoot: path.join(tmp, "design-docs"),
                    worktreePath: designWtDir,
                    branch: "sf/design-3755243-passkey-1st-mfa",
                    baseRef: "origin/dev",
                    baseSha: "11111111",
                    reused: false,
                }),
                commitSnapshotFn: async () => ({ committed: true, sha: "22222222", changedFiles: ["[Android] Passkey 1st MFA/design.md"] }),
                publishPrFn: async () => ({
                    url: "https://dev.azure.com/IdentityDivision/DevEx/_git/AuthLibrariesApiReview/pullrequest/30100",
                    number: 30100,
                    branch: "sf/design-3755243-passkey-1st-mfa",
                    headSha: "22222222",
                    created: true,
                }),
                postFeatureStatusNoteFn: async () => {
                    notedFeature = true;
                },
            };

            // Attempt 1 crashes in round 2 review
            await assert.rejects(() => runSfDesign(harness.makeCtx(), deps), /Simulated restart/);

            // Attempt 2 replays cleanly without re-running research/author/revise!
            const res = await runSfDesign(harness.makeCtx(), deps);
            assert.equal(res.status, "published");
            assert.equal(res.reviewVerdict, "GO");
            assert.equal(res.reviewRounds, 2);
            assert.equal(res.pr?.number, 30100);
            assert.equal(notedFeature, true);
            assert.ok(existsSync(path.join(designWtDir, "[Android] Passkey 1st MFA", "design.md")));
            assert.ok(existsSync(path.join(designWtDir, "[Android] Passkey 1st MFA", "human-design-review-brief.md")));
            assert.equal(harness.agentInvocations.filter((l) => l === "sf-design:research").length, 1);
            assert.equal(harness.agentInvocations.filter((l) => l === "sf-design:author").length, 1);
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("revises an existing AuthLibrariesApiReview Design PR in-place without opening a duplicate PR", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-design-revise-pr-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        const prWtDir = path.join(tmp, ".factory", "worktrees", "design-docs", "pr-30074");
        const existingFolder = "[Android] Passkey 1st MFA Registration";
        mkdirSync(path.join(prWtDir, existingFolder), { recursive: true });
        writeFileSync(
            path.join(prWtDir, existingFolder, "detailed-design.md"),
            "# Original Detailed Design\n\nInitial Passkey-only flow.\n".repeat(4),
            "utf8",
        );
        writeFileSync(
            path.join(prWtDir, existingFolder, "human-design-review-brief.md"),
            "# Original Brief\n\nInitial brief.\n",
            "utf8",
        );

        let authorPromptCaptured = "";
        let publishPrCalled = false;
        let pushedRef = "";

        try {
            const harness = createReplayHarness<SfDesignArgs>(
                "design-revise-pr-1",
                {
                    featureId: 3755243,
                    designPrUrl: "https://dev.azure.com/IdentityDivision/DevEx/_git/AuthLibrariesApiReview/pullrequest/30074",
                    revisionNotes: "Switch to post-Policy DR -> Passkey -> Push -> PSI flow.",
                    publishMode: "draft",
                },
                (label, prompt) => {
                    const runDir = path.join(config.runsDir, "design-revise-pr-1");
                    if (label === "sf-design:research") {
                        assert.match(prompt, /353908/);
                        assert.match(prompt, /post-Policy DR/);
                        return "# Updated Evidence\nVerified `EntraAddAccountViewModel.kt`.";
                    }
                    if (label === "sf-design:author") {
                        authorPromptCaptured = prompt;
                        // Verify existing PR files were seeded into runDir before authoring!
                        const seeded = readFileSync(path.join(runDir, "design.md"), "utf8");
                        assert.match(seeded, /Original Detailed Design/);
                        writeFileSync(
                            path.join(runDir, "design.md"),
                            seeded + "\n## Revised Flow\nPolicy -> DR -> Passkey -> Push -> PSI.\n",
                            "utf8",
                        );
                        writeFileSync(
                            path.join(runDir, "review-brief.md"),
                            "# Revised Brief\n\nUpdated for Policy -> DR -> Passkey -> Push -> PSI.\n",
                            "utf8",
                        );
                        return {
                            title: "Passkey 1st MFA Registration",
                            summary: "Revised to post-Policy DR flow.",
                            targetRepos: [{ alias: "authenticator" }],
                            featureFlags: [],
                            openDecisions: [],
                        };
                    }
                    if (label === "sf-design:review:1") {
                        return { verdict: "GO", summary: "Revision clean.", findings: [] };
                    }
                    throw new Error(`Unexpected label: ${label}`);
                },
            );

            const res = await runSfDesign(harness.makeCtx(), {
                config,
                store,
                runner: async (cmd, args) => {
                    if (cmd === "git" && args[0] === "push") pushedRef = args[2] ?? "";
                    return { stdout: "", stderr: "", exitCode: 0, timedOut: false, durationMs: 10 };
                },
                fetchWorkItemFn: async () => makeWi({ id: 3755243, type: "Feature", title: "Passkey 1st MFA Registration" }),
                fetchPrSnapshotFn: async () => ({
                    parsed: {
                        provider: "ado",
                        hostname: "dev.azure.com",
                        slug: "IdentityDivision/DevEx/AuthLibrariesApiReview",
                        org: "IdentityDivision",
                        project: "DevEx",
                        repoName: "AuthLibrariesApiReview",
                        prNumber: 30074,
                        url: "https://dev.azure.com/IdentityDivision/DevEx/_git/AuthLibrariesApiReview/pullrequest/30074",
                    },
                    title: "[Design] Passkey 1st MFA Registration",
                    state: "active",
                    isDraft: false,
                    headBranch: "users/shjameel/design-3755243",
                    headSha: "aaa11111",
                    baseBranch: "dev",
                    mergeable: "succeeded",
                    checks: [],
                    unresolvedThreads: [
                        { id: "353908", filePath: `${existingFolder}/detailed-design.md`, line: 67, author: "Suresh", body: "Clarify blank UPN sovereign behavior.", isResolved: false },
                    ],
                    changedFiles: [],
                }),
                ensurePrWorktreeFn: async () => ({
                    repoAlias: "design-docs",
                    repoRoot: path.join(tmp, "design-docs"),
                    worktreePath: prWtDir,
                    branch: "users/shjameel/design-3755243",
                    baseRef: "origin/dev",
                    baseSha: "00000000",
                    reused: true,
                }),
                inspectDiffFn: async () => ({
                    baseSha: "00000000",
                    headSha: "aaa11111",
                    changedFiles: [
                        `${existingFolder}/detailed-design.md`,
                        `${existingFolder}/human-design-review-brief.md`,
                    ],
                    uncommittedFiles: [],
                    protectedViolations: [],
                    submoduleChanges: [],
                    diffStat: "",
                    diffPatch: "",
                    patchTruncated: false,
                }),
                commitSnapshotFn: async () => ({ committed: true, sha: "bbb22222", changedFiles: [`${existingFolder}/detailed-design.md`] }),
                publishPrFn: async () => {
                    publishPrCalled = true;
                    throw new Error("Should not create a duplicate PR when revising an existing designPrUrl");
                },
                postFeatureStatusNoteFn: async () => {},
            });

            assert.equal(res.status, "published");
            assert.equal(publishPrCalled, false);
            assert.equal(res.pr?.created, false);
            assert.equal(res.pr?.number, 30074);
            assert.equal(pushedRef, "HEAD:refs/heads/users/shjameel/design-3755243");
            assert.match(authorPromptCaptured, /surgical in-place updates/i);
            // Preserves original `detailed-design.md` filename in the existing PR folder!
            assert.match(
                readFileSync(path.join(prWtDir, existingFolder, "detailed-design.md"), "utf8"),
                /Policy -> DR -> Passkey -> Push -> PSI/,
            );
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });
});

describe("sf-plan workflow", () => {
    it("repairs invalid DAG without burning review rounds, pauses for approval, and creates ordered ADO PBIs on resume", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-plan-test-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        const designFile = path.join(tmp, "design.md");
        writeFileSync(designFile, "# Design\nImplement Flight #1 in authenticator.\n", "utf8");

        const createdTitles: string[] = [];
        const wiredDeps: Array<[number, number]> = [];
        let nextAdoId = 5000;

        try {
            const harness = createReplayHarness<SfPlanArgs>(
                "plan-run-1",
                { featureId: 3755243, designPath: designFile, backlogMode: "pause" },
                (label) => {
                    if (label === "sf-plan:author") {
                        // Deliberately returns cyclic DAG to prove free repair retry before review!
                        return {
                            summary: "Cyclic draft",
                            pbis: [
                                { localId: "PBI-1", title: "Slice 1", repository: "authenticator", dependsOn: [{ id: "PBI-2" }], isPremortem: false, summary: "s1", acceptanceCriteria: [], files: [], tests: [] },
                                { localId: "PBI-2", title: "Pre-mortem", repository: "authenticator", dependsOn: [{ id: "PBI-1" }], isPremortem: true, summary: "pm", acceptanceCriteria: [], files: [], tests: [] },
                            ],
                        };
                    }
                    if (label === "sf-plan:repair-dag") {
                        return {
                            summary: "Fixed acyclic vertical plan",
                            pbis: [
                                { localId: "PBI-2", title: "Post-implementation pre-mortem", repository: "authenticator", dependsOn: [{ id: "PBI-1" }], isPremortem: true, summary: "pm", acceptanceCriteria: [{ criterion: "Draft after code" }], files: [], tests: [] },
                                { localId: "PBI-1", title: "Flight #1 vertical implementation + tests", repository: "authenticator", dependsOn: [], isPremortem: false, summary: "s1", acceptanceCriteria: [{ criterion: "Works behind flight" }], files: [{ path: "A.kt" }], tests: [{ path: "ATest.kt" }] },
                            ],
                        };
                    }
                    if (label === "sf-plan:review:1") {
                        return { verdict: "GO", summary: "Clean vertical plan.", findings: [] };
                    }
                    throw new Error(`Unexpected label: ${label}`);
                },
            );

            const deps = {
                config,
                store,
                inspectFeatureLiveFn: async () => ({
                    featureId: 3755243,
                    title: "Passkey 1st MFA",
                    state: "Active",
                    description: "",
                    acceptanceCriteria: "",
                    adoUrl: "https://dev.azure.com/IdentityDivision/Engineering/_workitems/edit/3755243",
                    areaPath: "Engineering\\Auth Client\\Android Authenticator App",
                    iterationPath: "Engineering\\Current",
                    assignedTo: null,
                    tags: [],
                    stage: "needs-plan" as const,
                    designPrs: [],
                    children: [],
                    readyPbis: [],
                    openCodePrs: [],
                    nextCommand: "/sf-plan featureId:3755243",
                    summary: "Ready for plan",
                }),
                createChildPbiFn: async (_cfg: unknown, opts: { title: string }) => {
                    const id = ++nextAdoId;
                    createdTitles.push(opts.title);
                    return { id, title: opts.title, url: `https://dev.azure.com/IdentityDivision/Engineering/_workitems/edit/${id}` };
                },
                addWorkItemDependencyFn: async (_cfg: unknown, dependentId: number, prereqId: number) => {
                    wiredDeps.push([dependentId, prereqId]);
                },
                postFeatureStatusNoteFn: async () => {},
            };

            // First attempt pauses at approve-backlog before creating any ADO PBIs
            await assert.rejects(() => runSfPlan(harness.makeCtx(), deps), /Paused at approve-backlog/);
            assert.equal(createdTitles.length, 0);
            assert.equal(store.getRun("plan-run-1")?.status, "paused");

            // Resume creates PBI-1 first (5001), then PBI-2 (5002), and links 5002 -> predecessor 5001!
            const res = await runSfPlan(harness.makeCtx(), deps);
            assert.equal(res.status, "backlog-created");
            assert.equal(res.reviewRounds, 1);
            assert.deepEqual(createdTitles, [
                "Flight #1 vertical implementation + tests",
                "Post-implementation pre-mortem",
            ]);
            assert.deepEqual(wiredDeps, [[5002, 5001]]);
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });
});
