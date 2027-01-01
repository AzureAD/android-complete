// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import assert from "node:assert/strict";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";
import { loadConfig } from "../core/config.ts";
import { deriveFeatureState, isFlightRetirementFeature } from "../core/feature-state.ts";
import type { AdoWorkItem } from "../core/providers.ts";
import { RunStore } from "../core/store.ts";
import {
    RETIREMENT_NOTE_SCHEMA,
    type BuildSummaryOutput,
    type RetirementNoteOutput,
    type ReviewVerdictOutput,
    type WorkflowAgentOptions,
    type WorkflowCtx,
} from "../workflows/helpers.ts";
import {
    evaluateRetirementExceptions,
    inferFlightTargetFromText,
    runSfRetire,
    type SfRetireArgs,
} from "../workflows/sf-retire.ts";

class PausedError extends Error {
    readonly key: string;
    constructor(key: string) {
        super(`PAUSED:${key}`);
        this.key = key;
    }
}

class ReplayHarness<TArgs> {
    readonly stepMemo = new Map<string, unknown>();
    readonly agentMemo = new Map<string, unknown>();
    readonly approvedPauses = new Set<string>();
    readonly agentCalls: string[] = [];

    createCtx(runId: string, args: TArgs, onAgent: (label: string, prompt: string) => unknown): WorkflowCtx<TArgs> {
        const idx = new Map<string, number>();
        return {
            runId,
            args,
            phase: () => {},
            log: () => {},
            step: async <T>(key: string, producer: () => T | Promise<T>): Promise<T> => {
                if (this.stepMemo.has(key)) return this.stepMemo.get(key) as T;
                const val = await producer();
                this.stepMemo.set(key, val);
                return val;
            },
            agent: async <T = string>(prompt: string, options?: WorkflowAgentOptions): Promise<T | null> => {
                const label = options?.label ?? "agent";
                const n = idx.get(label) ?? 0;
                idx.set(label, n + 1);
                const key = `${label}#${n}`;
                if (this.agentMemo.has(key)) return this.agentMemo.get(key) as T;
                this.agentCalls.push(label);
                const val = onAgent(label, prompt) as T;
                this.agentMemo.set(key, val);
                return val;
            },
            pause: async (key: string): Promise<void> => {
                if (!this.approvedPauses.has(key)) throw new PausedError(key);
            },
        };
    }
}

function assertProviderNativeSchema(schema: Record<string, unknown>, loc = "$"): void {
    assert.equal(schema.oneOf, undefined, `${loc}: oneOf forbidden`);
    assert.equal(schema.allOf, undefined, `${loc}: allOf forbidden`);
    assert.equal(schema.const, undefined, `${loc}: const forbidden`);
    assert.equal(schema.$ref, undefined, `${loc}: $ref forbidden`);
    if (schema.type === "object") {
        assert.equal(schema.additionalProperties, false, `${loc}: additionalProperties must be false`);
        const props = (schema.properties ?? {}) as Record<string, Record<string, unknown>>;
        const required = (schema.required ?? []) as string[];
        for (const k of Object.keys(props)) {
            assert.ok(required.includes(k), `${loc}.${k} must be in required`);
            assertProviderNativeSchema(props[k], `${loc}.${k}`);
        }
    } else if (schema.type === "array") {
        const items = schema.items as Record<string, unknown>;
        assert.equal(items.type, "object", `${loc}[]: array items must be object-shaped`);
        assertProviderNativeSchema(items, `${loc}[]`);
    }
}

function baseNote(overrides: Partial<RetirementNoteOutput> = {}): RetirementNoteOutput {
    return {
        flights: [{ name: "EnableRestoreMsaAccountsWithTransferTokens" }],
        definitionRepository: "broker",
        callSites: [],
        permanentBehavior: "MSA account restore with transfer tokens remains unconditionally enabled.",
        deletionBoundaries: [{ detail: "Remove BrokerFlight.ENABLE_RESTORE_MSA_ACCOUNTS_WITH_TRANSFER_TOKENS and OFF branch." }],
        retainedFallbacks: [{ detail: "Keep error fallback when transfer token fetch throws network error." }],
        exposureUncertainty: "Older binaries retain ECS config cleanly.",
        rollbackConfiguration: "Keep ECS config until older Broker versions age out.",
        proposedReviewer: "shjameel",
        files: [{ path: "AADAuthenticator/src/main/java/BrokerFlight.kt" }],
        focusedTests: [{ path: "AADAuthenticator/src/test/java/MsaRestoreTest.kt" }],
        historicalEnableNote: "Enabled 100% for >90 days per ADO description.",
        authorshipNote: "Original PR authored by team member.",
        exceptions: {
            apiIpcContractChange: false,
            behaviorChangeBeyondSwitch: false,
            addsReplacementSwitch: false,
            removesIndependentFallback: false,
            unresolvedDecisions: [],
        },
        ...overrides,
    };
}

describe("sf-retire mechanical flight-retirement fast-path", () => {
    it("RETIREMENT_NOTE_SCHEMA strictly satisfies provider-native structured output subset", () => {
        assertProviderNativeSchema(RETIREMENT_NOTE_SCHEMA as unknown as Record<string, unknown>, "RETIREMENT_NOTE_SCHEMA");
    });

    it("infers flight name, repository, and fast-path nextCommand for ADO retirement Features", () => {
        const inferred = inferFlightTargetFromText(
            "Retire EnableRestoreMsaAccountsWithTransferTokens\nRetire the Broker flight EnableRestoreMsaAccountsWithTransferTokens.",
            "Engineering\\Auth Client\\Broker\\Android",
        );
        assert.deepEqual(inferred.flights, ["EnableRestoreMsaAccountsWithTransferTokens"]);
        assert.equal(inferred.repository, "broker");

        assert.equal(isFlightRetirementFeature("Retire EnableRestoreMsaAccountsWithTransferTokens"), true);
        assert.equal(isFlightRetirementFeature("Remove stale flight: ExposeCcsRequestSequenceInTokenResponse"), true);
        assert.equal(isFlightRetirementFeature("Passkey 1st MFA"), false);

        const retireFeat: AdoWorkItem = {
            id: 3855548,
            title: "Retire EnableRestoreMsaAccountsWithTransferTokens",
            type: "Feature",
            state: "New",
            assignedTo: null,
            description: "Retire the Broker flight EnableRestoreMsaAccountsWithTransferTokens.",
            acceptanceCriteria: "",
            areaPath: "Engineering\\Auth Client\\Broker\\Android",
            iterationPath: "",
            tags: ["software-factory"],
            parentId: null,
            childIds: [],
            predecessorIds: [],
            relations: [],
        };
        const state = deriveFeatureState({ feature: retireFeat, designPrs: [], children: [] });
        assert.equal(state.stage, "needs-design");
        assert.equal(state.nextCommand, "/sf-retire featureId:3855548");

        const standardFeat: AdoWorkItem = { ...retireFeat, id: 3900001, title: "Passkey 1st MFA", description: "Support passkey MFA." };
        const standardState = deriveFeatureState({ feature: standardFeat, designPrs: [], children: [] });
        assert.equal(standardState.nextCommand, "/sf-design featureId:3900001");
    });

    it("fails closed with full-design-required on any mechanical exception without touching worktrees or PRs", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-retire-guard-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        const harness = new ReplayHarness<SfRetireArgs>();
        let worktreeCalled = false;
        let publishCalled = false;

        try {
            const badNote = baseNote({
                exceptions: {
                    apiIpcContractChange: true,
                    behaviorChangeBeyondSwitch: false,
                    addsReplacementSwitch: true,
                    removesIndependentFallback: false,
                    unresolvedDecisions: [{ decision: "Confirm whether legacy fallback error code stays." }],
                },
            });
            assert.equal(evaluateRetirementExceptions(badNote).length, 3);

            const ctx = harness.createCtx("retire-guard-1", {
                flight: "EnableRestoreMsaAccountsWithTransferTokens",
                repository: "broker",
                featureId: 3855548,
            }, () => badNote);

            const res = await runSfRetire(ctx, {
                config,
                store,
                fetchWorkItemFn: async (_c, id) => ({
                    id,
                    title: "Retire EnableRestoreMsaAccountsWithTransferTokens",
                    type: "Feature",
                    state: "Active",
                    assignedTo: null,
                    description: "Retire flight.",
                    acceptanceCriteria: "",
                    areaPath: "Engineering\\Auth Client\\Broker\\Android",
                    iterationPath: "",
                    tags: ["software-factory"],
                    parentId: null,
                    childIds: [],
                    predecessorIds: [],
                    relations: [],
                }),
                ensureWorktreeFn: async () => { worktreeCalled = true; throw new Error("should not run"); },
                publishPrFn: async () => { publishCalled = true; throw new Error("should not run"); },
            });

            assert.equal(res.status, "full-design-required");
            assert.equal(res.exceptions.length, 3);
            assert.equal(res.followUpCommand, "/sf-design featureId:3855548");
            assert.equal(worktreeCalled, false);
            assert.equal(publishCalled, false);
            assert.equal(existsSync(res.notePath), true);
            assert.match(readFileSync(res.notePath, "utf8"), /Mechanical Guard Rejected This Retirement/);
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("pauses for retirement-note approval, replays cleanly without re-authoring, and publishes PR + ADO note", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-retire-ok-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        const harness = new ReplayHarness<SfRetireArgs>();
        const publishedBodies: string[] = [];
        const adoNotes: string[] = [];

        const runOnce = () => {
            const ctx = harness.createCtx("retire-ok-1", {
                featureId: 3855548,
                pbiId: 3855999,
                publishMode: "draft",
            }, (label) => {
                if (label === "sf-retire:note") return baseNote();
                if (label.includes(":build")) {
                    const out: BuildSummaryOutput = {
                        status: "completed",
                        summary: "Removed flight switch and OFF-only dead code.",
                        blocker: "",
                        testsAdded: [{ file: "MsaRestoreTest.kt", coverage: "Verifies permanent ON path" }],
                        verificationNote: "Unit tests passed.",
                    };
                    return out;
                }
                const rev: ReviewVerdictOutput = { verdict: "GO", summary: "Clean mechanical removal.", findings: [] };
                return rev;
            });

            return runSfRetire(ctx, {
                config,
                store,
                fetchWorkItemFn: async (_c, id) => ({
                    id,
                    title: "Retire EnableRestoreMsaAccountsWithTransferTokens",
                    type: id === 3855999 ? "Product Backlog Item" : "Feature",
                    state: "Active",
                    assignedTo: "shjameel",
                    description: "Retire the Broker flight EnableRestoreMsaAccountsWithTransferTokens.",
                    acceptanceCriteria: "",
                    areaPath: "Engineering\\Auth Client\\Broker\\Android",
                    iterationPath: "",
                    tags: ["software-factory"],
                    parentId: id === 3855999 ? 3855548 : null,
                    childIds: [],
                    predecessorIds: [],
                    relations: [],
                }),
                findExistingPrsFn: async () => [],
                ensureWorktreeFn: async ({ branch }) => ({
                    repoAlias: "broker",
                    repoRoot: path.join(tmp, "broker"),
                    worktreePath: path.join(tmp, "wt-broker"),
                    branch,
                    baseRef: "origin/dev",
                    baseSha: "1111111111111111111111111111111111111111",
                    reused: false,
                }),
                inspectDiffFn: async () => ({
                    baseSha: "1111111111111111111111111111111111111111",
                    headSha: "2222222222222222222222222222222222222222",
                    changedFiles: ["AADAuthenticator/src/main/java/BrokerFlight.kt"],
                    uncommittedFiles: [],
                    protectedViolations: [],
                    submoduleChanges: [],
                    diffPatch: "diff --git a/BrokerFlight.kt b/BrokerFlight.kt\n-ENABLE_RESTORE_MSA\n",
                    diffStat: "1 file changed",
                    patchTruncated: false,
                }),
                runLocalVerificationFn: async () => ({
                    outcome: "passed",
                    command: "gradlew",
                    tasks: [":broker4j:test"],
                    durationMs: 1200,
                    summary: "Local verification passed.",
                    diagnostics: "",
                }),
                commitSnapshotFn: async () => ({
                    committed: true,
                    sha: "2222222222222222222222222222222222222222",
                    changedFiles: ["AADAuthenticator/src/main/java/BrokerFlight.kt"],
                }),
                publishPrFn: async (_c, _repo, p) => {
                    publishedBodies.push(p.body);
                    return {
                        url: "https://msft.ghe.com/security/ad-accounts-for-android/pull/999",
                        number: 999,
                        branch: p.branch,
                        headSha: "2222222222222222222222222222222222222222",
                        created: true,
                    };
                },
                postFeatureStatusNoteFn: async (_c, _id, note) => {
                    adoNotes.push(note.comment ?? "");
                },
            });
        };

        try {
            // Attempt 1: pauses cleanly at human approval gate
            await assert.rejects(() => runOnce(), /PAUSED:approve-retirement-note/);
            assert.equal(store.getRun("retire-ok-1")?.status, "paused");
            assert.deepEqual(harness.agentCalls, ["sf-retire:note"]);

            // Attempt 2: approve & resume -> replays note from journal without calling note author again
            harness.approvedPauses.add("approve-retirement-note");
            const res = await runOnce();
            assert.equal(res.status, "published");
            assert.equal(res.outcomes.length, 1);
            assert.equal(res.outcomes[0].pr?.number, 999);
            assert.equal(harness.agentCalls.filter((c) => c === "sf-retire:note").length, 1);
            assert.match(publishedBodies[0], /^Fixes AB#3855999$/m);
            assert.equal(adoNotes.length, 1);
            assert.equal(store.getRun("retire-ok-1")?.status, "completed");
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("retires cross-repo call sites BEFORE definition repo and defers definition removal safely", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-retire-xrepo-"));
        const config = loadConfig(tmp, { ...process.env, SF_HOME: tmp });
        const store = new RunStore(":memory:");
        const harness = new ReplayHarness<SfRetireArgs>();
        const touchedRepos: string[] = [];
        const publishedBodies: string[] = [];

        try {
            const xrepoNote = baseNote({
                flights: [{ name: "ENABLE_SHARED_CACHE_V2" }],
                definitionRepository: "common",
                callSites: [{
                    repository: "broker",
                    deletionBoundaries: [{ detail: "Remove Broker read of CommonFlight.ENABLE_SHARED_CACHE_V2." }],
                    files: [{ path: "AADAuthenticator/src/main/java/CacheController.kt" }],
                    focusedTests: [{ path: "AADAuthenticator/src/test/java/CacheControllerTest.kt" }],
                }],
            });

            const ctx = harness.createCtx("retire-xrepo-1", {
                flight: "ENABLE_SHARED_CACHE_V2",
                repository: "common",
                featureId: 3855777,
                requireNoteApproval: false,
                publishMode: "draft",
            }, (label) => {
                if (label === "sf-retire:note") return xrepoNote;
                if (label.includes(":build")) {
                    return { status: "completed", summary: "Removed call site.", blocker: "", testsAdded: [], verificationNote: "ok" } satisfies BuildSummaryOutput;
                }
                return { verdict: "GO", summary: "Clean call-site removal.", findings: [] } satisfies ReviewVerdictOutput;
            });

            const res = await runSfRetire(ctx, {
                config,
                store,
                fetchWorkItemFn: async (_c, id) => ({
                    id,
                    title: "Retire ENABLE_SHARED_CACHE_V2",
                    type: "Feature",
                    state: "Active",
                    assignedTo: null,
                    description: "Retire common flight.",
                    acceptanceCriteria: "",
                    areaPath: "Engineering\\Auth Client\\Broker\\Android",
                    iterationPath: "",
                    tags: ["software-factory"],
                    parentId: null,
                    childIds: [],
                    predecessorIds: [],
                    relations: [],
                }),
                findExistingPrsFn: async () => [],
                ensureWorktreeFn: async ({ repo, branch }) => {
                    touchedRepos.push(repo.alias);
                    return {
                        repoAlias: repo.alias,
                        repoRoot: path.join(tmp, repo.alias),
                        worktreePath: path.join(tmp, `wt-${repo.alias}`),
                        branch,
                        baseRef: "origin/dev",
                        baseSha: "aaaa",
                        reused: false,
                    };
                },
                inspectDiffFn: async () => ({
                    baseSha: "aaaa",
                    headSha: "bbbb",
                    changedFiles: ["AADAuthenticator/src/main/java/CacheController.kt"],
                    uncommittedFiles: [],
                    protectedViolations: [],
                    submoduleChanges: [],
                    diffPatch: "diff --git a/CacheController.kt b/CacheController.kt\n-if (ENABLE_SHARED_CACHE_V2)\n",
                    diffStat: "1 file changed",
                    patchTruncated: false,
                }),
                runLocalVerificationFn: async () => ({
                    outcome: "passed",
                    command: "gradlew",
                    tasks: [],
                    durationMs: 500,
                    summary: "Passed.",
                    diagnostics: "",
                }),
                commitSnapshotFn: async () => ({
                    committed: true,
                    sha: "bbbb",
                    changedFiles: ["AADAuthenticator/src/main/java/CacheController.kt"],
                }),
                publishPrFn: async (_c, _repo, p) => {
                    publishedBodies.push(p.body);
                    return {
                        url: "https://msft.ghe.com/security/ad-accounts-for-android/pull/1001",
                        number: 1001,
                        branch: p.branch,
                        headSha: "bbbb",
                        created: true,
                    };
                },
                postFeatureStatusNoteFn: async () => {},
            });

            assert.equal(res.status, "published");
            assert.deepEqual(touchedRepos, ["broker"]);
            assert.equal(res.deferredDefinitionRepo, "common");
            assert.match(res.followUpCommand ?? "", /\/sf-retire flight:ENABLE_SHARED_CACHE_V2 repository:common featureId:3855777/);
            // Call-site PR must NOT prematurely auto-close the parent Feature!
            assert.doesNotMatch(publishedBodies[0], /Fixes AB#3855777/);
            assert.match(publishedBodies[0], /Relates to AB#3855777/);
        } finally {
            store.close();
            rmSync(tmp, { recursive: true, force: true });
        }
    });
});
