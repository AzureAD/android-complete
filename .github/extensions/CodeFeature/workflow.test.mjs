// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { humanInputRequestFromProgress, milestoneFromProgress } from "./milestones.mjs";
import { createWorkflowSupervision } from "./supervision.mjs";
import {
    OBSERVER_AGENT,
    computeRepairIdentity,
    hasActionableReviewOrCommentFeedback,
    isSnapshotReadyForHumanMerge,
    isSnapshotWaitingForCiOnly,
    listPrChangedFiles,
    observerCustomAgent,
    observerWorkflowDefinition,
    parsePullRequestUrl,
    runPrObserver,
    selectAddressedReviewThreads,
    verifyCheckoutRemoteMatchesPr,
} from "./observer.mjs";
import {
    currentStatuses,
    deliveryDecisionMarkers,
    parseMarkerBlock,
    statusMarkers,
} from "./status.mjs";
import {
    BUILDER_AGENT,
    EVIDENCE_AGENT,
    MAX_FIX_ITERATIONS,
    REVIEWER_AGENT,
    UNCITED_FACT_PREFIX,
    applyPrerequisiteAnswers,
    applyTargetFiles,
    buildAdoPullRequestPublicationScript,
    buildGitHubKeyringEnv,
    buildGitHubTokenOverrides,
    buildInspectedFilesContext,
    buildNormalizedProcessEnv,
    buildUiTestCoverageByTarget,
    capturePreBuilderBaselineBackups,
    collectBuildReceiptOnDisk,
    customAgents,
    detectMissingUiTestCoverage,
    discoverChangedFilesFromGit,
    ensureIsolatedTargetWorktree,
    executePrerequisiteProbe,
    extractAllowedGradleVerificationCommands,
    extractRunnableVerificationCommand,
    extractWorkItemIdsFromText,
    formatPrBody,
    formatPrTitle,
    isBuilderShortCircuitedToCi,
    isDefinitiveCodeOrTestFailure,
    isE2eAutomationTestPath,
    isHermeticUiTestPath,
    isInfrastructureGateFailure,
    isPipelineModificationAuthorized,
    isProtectedPipelineOrQualityPath,
    isSafeRelativeFilePath,
    isUiSourcePath,
    normalizeEvidenceResponse,
    normalizeImplementationResponse,
    normalizeReviewResponse,
    normalizeTask,
    parseAdoDesignDocUrl,
    parseAllowedGradleVerificationCommand,
    prerequisiteRecoveryPath,
    renderUnifiedDiff,
    resolveInputSources,
    resolveRoleSkillGuides,
    resolveTargetJavaHome,
    selectWorkflowJavaHome,
    resolveWindowsCmdExecutable,
    restoreTargetFiles,
    revertUnauthorizedProtectedFiles,
    rubric,
    runCodeFeature,
    runLocalVerificationGate,
    runTargetEnvironmentPreflight,
    runWindowsBatchFileSafely,
    slimIntakeSchema,
    slimResultSchema,
    slimReviewSchema,
    snapshotWorktree,
    unmatchedAcceptanceCriteria,
    validateEvidence,
    validateImplementation,
    validateReview,
    validateTask,
    verifyWorkflowPrerequisites,
    verifyWorkflowPrerequisitesAsync,
    workflowDefinition,
} from "./workflow.mjs";

const task = () => ({
    title: "Add server-directed Retry-After throttling",
    revision: "plan-v2",
    workItemId: 3802483,
    designSummary: "Honor eSTS Retry-After headers for silent token requests while serving valid cache hits.",
    approval: {
        approvedRevision: "plan-v2",
        approvedBy: "moghosh@microsoft.com",
        reference: "AB#3802483-approval-1",
    },
    requirements: [
        { id: "R1", text: "Honor valid Retry-After headers on 429/503 responses." },
        { id: "R2", text: "Serve valid cached tokens during active backoff." },
    ],
    targets: [
        {
            id: "common-throttle",
            repository: "common",
            baseBranch: "dev",
            workItemId: 3802484,
            title: "Add Retry-After throttle cache in Common",
            description: "Implement bounded Retry-After cache in common4j.",
            acceptanceCriteria: [
                "Suppresses matching requests until Retry-After expires",
                "Unit tests verify expiry and cache hit behavior",
            ],
            verificationCommands: [],
        },
    ],
    blockingUnknowns: [],
});

const evidence = () => ({
    approvalVerification: {
        verified: true,
        revision: "plan-v2",
        reference: "AB#3802483-approval-1",
        rationale: "Approval record AB#3802483-approval-1 explicitly approves revision plan-v2.",
    },
    references: [
        {
            id: "E1",
            repository: "common",
            revision: "commit-111",
            path: "common4j/src/main/com/microsoft/identity/common/java/controllers/CommandDispatcher.java",
            locator: "CommandDispatcher.submitSilent",
        },
    ],
    facts: [
        {
            statement: "CommandDispatcher dispatches silent token commands after checking the command cache.",
            referenceIds: ["E1"],
        },
    ],
    conflicts: [],
    assumptions: [],
    unknowns: [],
    blockingUnknowns: [],
});

const implementation = () => ({
    taskRevision: "plan-v2",
    targets: [
        {
            targetId: "common-throttle",
            repository: "common",
            summary: "Added RetryAfterThrottleCache in Kotlin with unit tests.",
            files: [
                {
                    path: "common4j/src/main/kotlin/com/microsoft/identity/common/java/throttling/RetryAfterThrottleCache.kt",
                    action: "create",
                    content: "// Copyright (c) Microsoft Corporation. All rights reserved.\npackage com.microsoft.identity.common.java.throttling\nclass RetryAfterThrottleCache\n",
                    summary: "Bounded Retry-After throttle cache implementation.",
                },
                {
                    path: "common4j/src/test/kotlin/com/microsoft/identity/common/java/throttling/RetryAfterThrottleCacheTest.kt",
                    action: "create",
                    content: "// Copyright (c) Microsoft Corporation. All rights reserved.\npackage com.microsoft.identity.common.java.throttling\nclass RetryAfterThrottleCacheTest\n",
                    summary: "Unit tests for Retry-After expiry and cache hits.",
                },
            ],
            testsAddedOrUpdated: [
                "RetryAfterThrottleCacheTest.suppressesUntilExpiry",
                "RetryAfterThrottleCacheTest.servesValidCacheHits",
            ],
            verificationCommandsRun: [
                "./gradlew :common4j:test",
            ],
            pr: {
                title: "Add Retry-After throttle cache in Common",
                summary: "Implements bounded server-directed Retry-After caching in common4j.",
                testPlan: "Ran RetryAfterThrottleCacheTest covering expiry boundaries and cache hits.",
                breakingChanges: "None. Internal package addition guarded by feature flag.",
                rolloutAndFlag: "Guarded by ExperimentationFeatureFlag.BROKER_RETRY_AFTER_THROTTLING.",
            },
        },
    ],
    traceability: [
        {
            requirementId: "R1",
            targetIds: ["common-throttle"],
            filePaths: ["common4j/src/main/kotlin/com/microsoft/identity/common/java/throttling/RetryAfterThrottleCache.kt"],
            testLocations: ["RetryAfterThrottleCacheTest.suppressesUntilExpiry"],
            verification: "Unit test verifies 429/503 Retry-After suppression until expiry.",
        },
        {
            requirementId: "R2",
            targetIds: ["common-throttle"],
            filePaths: ["common4j/src/main/kotlin/com/microsoft/identity/common/java/throttling/RetryAfterThrottleCache.kt"],
            testLocations: ["RetryAfterThrottleCacheTest.servesValidCacheHits"],
            verification: "Unit test verifies cached tokens are returned during active backoff.",
        },
    ],
    assumptions: [],
    openDecisions: [],
    blockingUnknowns: [],
});

const review = (inputTask = normalizeTask({ task: task() })) => ({
    criteria: rubric.map((id) => ({ id, pass: true })),
    acceptanceCriteria: inputTask.targets.flatMap((t) =>
        t.acceptanceCriteria.map((criterion) => ({
            targetId: t.id,
            criterion,
            passed: true,
            evidence: `Verified in unit tests for ${t.id}.`,
        }))),
    findings: [],
    blockingUnknowns: [],
});

function context(results, inputTask = task(), options = {}) {
    const calls = [];
    const keys = [];
    const phases = [];
    const logs = [];
    return {
        args: { task: inputTask, options },
        calls,
        keys,
        phases,
        logs,
        phase: (title) => phases.push(title),
        log: (message) => logs.push(message),
        agent: async (prompt, agentOptions) => {
            calls.push({ prompt, options: agentOptions });
            assert.ok(results.length, `Unexpected agent call: ${agentOptions?.label}`);
            return results.shift();
        },
        step: async (key, producer) => {
            assert.ok(!keys.includes(key), `Duplicate step key: ${key}`);
            keys.push(key);
            return producer();
        },
    };
}

test("missing, stale, or incomplete task approval requires clarification without spawning agents", async () => {
    for (const badInput of [
        undefined,
        {},
        { ...task(), approval: undefined },
        { ...task(), approval: { ...task().approval, approvedRevision: "stale-rev" } },
        { ...task(), blockingUnknowns: ["Which status codes trigger backoff?"] },
        { ...task(), requirements: [task().requirements[0], task().requirements[0]] },
        { ...task(), targets: [] },
        { ...task(), targets: [{ ...task().targets[0], workItemId: 0 }] },
        { ...task(), targets: [{ ...task().targets[0], acceptanceCriteria: [] }] },
    ]) {
        const ctx = context([], badInput);
        ctx.args = { task: badInput };
        assert.ok(validateTask(ctx.args).length > 0);
        const result = await runCodeFeature(ctx);
        assert.equal(result.recommendation, "needs clarification");
        assert.equal(ctx.calls.length, 0);
        assert.equal(result.pullRequests.length, 0);
    }
});

test("an explicit zero correction allowance never silently grants two fix rounds", async () => {
    const rejected = review();
    rejected.criteria[0].pass = false;
    const ctx = context([evidence(), implementation(), rejected], task(), { maxFixIterations: 0 });
    const result = await runCodeFeature(ctx);
    assert.equal(result.recommendation, "NO-GO");
    assert.equal(result.fixIterations, 0);
    assert.equal(result.maxFixIterations, 0);
    assert.equal(ctx.calls.filter((call) => call.options.agent === BUILDER_AGENT).length, 1);
});

function assertWorkflowJson(value, location = "$") {
    assert.notEqual(value, undefined, `Workflow result contains nested undefined at ${location}`);
    if (typeof value === "number") assert.ok(Number.isFinite(value), `Nonfinite number at ${location}`);
    if (value === null || typeof value !== "object") {
        assert.ok(["string", "number", "boolean"].includes(typeof value) || value === null, `Non-JSON value at ${location}`);
        return;
    }
    for (const [key, nested] of Object.entries(value)) assertWorkflowJson(nested, `${location}.${key}`);
}

test("invalid inputs return strict SDK-serializable clarification packets, not nested-undefined runtime errors", async () => {
    for (const args of [{ task: {} }, { stage0: {} }, {}, { task: { title: "Incomplete", revision: "v1" } }]) {
        const ctx = context([]);
        ctx.args = args;
        const result = await runCodeFeature(ctx);
        assert.equal(result.recommendation, "needs clarification");
        assertWorkflowJson(result);
        assert.equal(ctx.calls.length, 0);
    }
});

test("journaled producers and successful packets satisfy the SDK JSON boundary", async () => {
    const ctx = context([evidence(), implementation(), review()]);
    ctx.step = async (_key, producer) => {
        const result = await producer();
        assertWorkflowJson(result);
        return result;
    };
    const result = await runCodeFeature(ctx);
    assertWorkflowJson(result);
    assert.equal(result.deliveryStatus, "prepared-for-review");
});

test("single-repository shorthand task normalizes defaults for Android Auth repos", () => {
    const normalized = normalizeTask({
        task: {
            title: "Fix broker IPC timeout",
            revision: "rev-1",
            workItemId: 3809999,
            repository: "broker",
            approval: { approvedRevision: "rev-1", approvedBy: "owner", reference: "ref-1" },
            requirements: [{ id: "R1", text: "Prevent IPC hang on timeout." }],
            blockingUnknowns: [],
        },
    });
    assert.equal(normalized.targets.length, 1);
    assert.equal(normalized.targets[0].hostname, "msft.ghe.com");
    assert.equal(normalized.targets[0].slug, "security/ad-accounts-for-android");
    assert.equal(normalized.targets[0].baseBranch, "dev");
    assert.deepEqual(normalized.targets[0].acceptanceCriteria, ["Prevent IPC hang on timeout."]);
});

test("valid implementation passing first review exits loop immediately and prepares perfect PR packet", async () => {
    const ctx = context([evidence(), implementation(), review()], task(), {
        builderModel: "gpt-6.1-sol",
        reviewerModel: "gemini-4-argon",
    });
    const packet = await runCodeFeature(ctx);
    assert.equal(packet.recommendation, "GO to PR Review");
    assert.equal(packet.humanApproval, "pending");
    assert.equal(packet.fixIterations, 0);
    assert.equal(ctx.calls.length, 3);
    assert.equal(ctx.calls[0].options.agent, EVIDENCE_AGENT);
    assert.equal(ctx.calls[1].options.agent, BUILDER_AGENT);
    assert.equal(ctx.calls[1].options.model, "gpt-6.1-sol");
    assert.equal(ctx.calls[2].options.agent, REVIEWER_AGENT);
    assert.equal(ctx.calls[2].options.model, "gemini-4-argon");
    assert.equal(packet.pullRequests.length, 1);
    const pr = packet.pullRequests[0];
    assert.equal(pr.title, "Add Retry-After throttle cache in Common, Fixes AB#3802484");
    assert.match(pr.body, /Fixes AB#3802484 · Related to AB#3802483/);
    assert.match(pr.body, /## Requirements Traceability/);
    assert.match(pr.body, /RetryAfterThrottleCacheTest\.suppressesUntilExpiry/);
});

test("code-feature emits concise progress without ambiguous pending or repeated verification disclaimers", async () => {
    const ctx = context([evidence(), implementation(), review()]);
    const result = await runCodeFeature(ctx);
    const milestones = ctx.logs.map((text) => milestoneFromProgress({ kind: "log", text })).filter(Boolean);
    assert.deepEqual(milestones.map((milestone) => milestone.title), [
        "Evidence and requirements", "Implementation started", "Initial implementation", "Local verification: common",
        "Independent source review, round 1", "Pull request packet prepared",
    ]);
    assert.deepEqual(milestones.map((milestone) => milestone.outcome), ["completed", "completed", "completed", "deferred", "completed", "completed"]);
    assert.equal(milestones[0].summary, "Evidence complete; implementation is next.");
    assert.equal(milestones[1].summary, "Implementation in progress.");
    assert.match(milestones[3].summary, /Local verification has not been confirmed/);
    assert.match(milestones[4].summary, /Independent source review passed; PR preparation is next/);
    assert.match(milestones[5].summary, /no PR was published/);
    for (const milestone of milestones) {
        assert.doesNotMatch(milestone.summary, /pending|not evidence|not CI|separate checks|not.*approval|does not establish/i);
    }
    assert.equal(result.deliveryStatus, "prepared-for-review");
});

test("a deferred local environment limitation does not generate a false developer-input review blocker", async () => {
    const sourceReview = review();
    sourceReview.blockingUnknowns = ["Local build environment JAVA_HOME is unavailable; deferred to CI."];
    const ctx = context([evidence(), implementation(), sourceReview]);
    const result = await runCodeFeature(ctx);
    const milestone = ctx.logs.map((text) => milestoneFromProgress({ kind: "log", text }))
        .find((item) => item?.title === "Independent source review, round 1");
    assert.equal(result.deliveryStatus, "prepared-for-review");
    assert.equal(milestone.outcome, "completed");
    assert.equal(milestone.summary, "Independent source review passed; PR preparation is next.");
});

test("implementation-in-progress is recorded after dispatch, before builder completion, and never during cached replay", async () => {
    const journal = new Map();
    const ctx = context([evidence(), implementation(), review()]);
    ctx.step = async (key, producer) => {
        // Re-enter preparation on recovery, while retaining the individual durable steps.
        if (key.endsWith("-reviewed-source")) return producer();
        if (!journal.has(key)) journal.set(key, await producer());
        return journal.get(key);
    };
    const agent = ctx.agent;
    let finishBuilder;
    let startRecorded;
    const started = new Promise((resolve) => { startRecorded = resolve; });
    const builderDone = new Promise((resolve) => { finishBuilder = resolve; });
    let dispatched = false;
    ctx.agent = async (prompt, options) => {
        if (options.agent === BUILDER_AGENT) {
            dispatched = true;
            await builderDone;
        }
        return agent(prompt, options);
    };
    const log = ctx.log;
    ctx.log = (text) => {
        log(text);
        const milestone = milestoneFromProgress({ kind: "log", text });
        if (milestone?.title === "Evidence and requirements") assert.equal(dispatched, false);
        if (milestone?.title === "Implementation started") {
            assert.equal(dispatched, true);
            assert.equal(ctx.calls.length, 1, "The builder has not returned yet");
            startRecorded();
        }
    };
    const running = runCodeFeature(ctx);
    await started;
    assert.equal(ctx.logs.some((text) => milestoneFromProgress({ kind: "log", text })?.title === "Initial implementation"), false);
    finishBuilder();
    await running;
    const startCount = () => ctx.logs.filter((text) => milestoneFromProgress({ kind: "log", text })?.title === "Implementation started").length;
    assert.equal(startCount(), 1);
    await runCodeFeature(ctx);
    assert.equal(startCount(), 1, "Cached builder execution must not emit a new start");
    assert.equal(ctx.calls.length, 3, "Replay must not create agents");
});

test("cancellation before builder dispatch propagates without an implementation-start notice", async () => {
    const ctx = context([evidence()]);
    const controller = new AbortController();
    ctx.signal = controller.signal;
    ctx.phase = (title) => { if (title === "Build initial implementation") controller.abort(); };
    await assert.rejects(runCodeFeature(ctx), { name: "AbortError" });
    assert.equal(ctx.calls.length, 1);
    assert.equal(ctx.logs.some((text) => milestoneFromProgress({ kind: "log", text })?.title === "Implementation started"), false);
});

test("a synchronous builder admission failure never fabricates an implementation start", async () => {
    const ctx = context([evidence()]);
    const agent = ctx.agent;
    ctx.agent = (prompt, options) => {
        if (options.agent === BUILDER_AGENT) throw new Error("Agent admission rejected");
        return agent(prompt, options);
    };
    await assert.rejects(runCodeFeature(ctx), /Agent admission rejected/);
    assert.equal(ctx.logs.some((text) => milestoneFromProgress({ kind: "log", text })?.title === "Implementation started"), false);
});

test("cancellation after builder dispatch preserves the recorded start without claiming implementation completion", async () => {
    const ctx = context([evidence()]);
    const controller = new AbortController();
    ctx.signal = controller.signal;
    const agent = ctx.agent;
    ctx.agent = (prompt, options) => options.agent !== BUILDER_AGENT ? agent(prompt, options) :
        new Promise((_resolve, reject) => controller.signal.addEventListener("abort", () => reject(controller.signal.reason), { once: true }));
    ctx.onMilestone = (milestone) => { if (milestone.title === "Implementation started") controller.abort(); };
    await assert.rejects(runCodeFeature(ctx), { name: "AbortError" });
    const titles = ctx.logs.map((text) => milestoneFromProgress({ kind: "log", text })?.title);
    assert.ok(titles.includes("Implementation started"));
    assert.equal(titles.includes("Initial implementation"), false);
});

test("reviewer feedback loops back to builder up to 2 times and succeeds when 2nd fix passes review", async () => {
    const makeFailedReview = (roundNum) => ({
        ...review(),
        findings: [
            {
                id: `F-${roundNum}`,
                rubricId: "concurrencyAndThreadSafety",
                severity: "major",
                targetId: "common-throttle",
                file: "common4j/src/main/kotlin/com/microsoft/identity/common/java/throttling/RetryAfterThrottleCache.kt",
                location: "RetryAfterThrottleCache",
                evidence: `Round ${roundNum} concurrency issue found.`,
                requiredChange: `Fix concurrency issue from round ${roundNum}.`,
            },
        ],
    });
    const ctx = context([
        evidence(),
        implementation(),
        makeFailedReview(1),
        implementation(),
        makeFailedReview(2),
        implementation(),
        review(),
    ]);
    const packet = await runCodeFeature(ctx);
    assert.equal(packet.recommendation, "GO to PR Review");
    assert.equal(packet.fixIterations, 2);
    assert.equal(packet.reviews.length, 3);
    assert.equal(ctx.calls.length, 7);
    assert.equal(ctx.calls[3].options.label, "Code revision (fix 1)");
    assert.match(ctx.calls[3].prompt, /Round 1 concurrency issue found/);
    assert.equal(ctx.calls[5].options.label, "Code revision (fix 2)");
    assert.match(ctx.calls[5].prompt, /Round 2 concurrency issue found/);
    assert.equal(packet.pullRequests.length, 1);
});

test("reaching max 2 fix iterations with unresolved reviewer findings stops with NO-GO and creates no PRs", async () => {
    const failedReview = () => ({
        ...review(),
        findings: [
            {
                id: "F-unresolved",
                rubricId: "correctnessAndEdgeCases",
                severity: "blocker",
                targetId: "common-throttle",
                file: "common4j/src/main/kotlin/com/microsoft/identity/common/java/throttling/RetryAfterThrottleCache.kt",
                location: "RetryAfterThrottleCache",
                evidence: "Clock skew handling is still broken.",
                requiredChange: "Use monotonic clock source.",
            },
        ],
    });
    const ctx = context([
        evidence(),
        implementation(),
        failedReview(),
        implementation(),
        failedReview(),
        implementation(),
        failedReview(),
    ]);
    const packet = await runCodeFeature(ctx);
    assert.equal(packet.recommendation, "NO-GO");
    assert.equal(packet.fixIterations, MAX_FIX_ITERATIONS);
    assert.equal(packet.reviews.length, 3);
    assert.equal(packet.pullRequests.length, 0);
    assert.equal(ctx.calls.length, 7);
});

test("structural validation catches unsafe paths, missing tests, and broken traceability before reviewer runs", async () => {
    assert.equal(isSafeRelativeFilePath("../secret.txt"), false);
    assert.equal(isSafeRelativeFilePath("C:\\temp\\a.kt"), false);
    assert.equal(isSafeRelativeFilePath(".git/config"), false);
    assert.equal(isSafeRelativeFilePath("common4j/src/main/Example.kt"), true);

    const normalized = normalizeTask({ task: task() });
    for (const mutate of [
        (impl) => { impl.taskRevision = "wrong"; },
        (impl) => { impl.targets[0].files[0].path = "../escape.kt"; },
        (impl) => { impl.targets[0].testsAddedOrUpdated = []; },
        (impl) => { impl.targets[0].pr.testPlan = " "; },
        (impl) => { impl.traceability = [impl.traceability[0]]; },
        (impl) => { impl.traceability[0].filePaths = ["nonexistent.kt"]; },
    ]) {
        const candidate = implementation();
        mutate(candidate);
        assert.ok(validateImplementation(candidate, normalized).length > 0);
    }

    const brokenImpl = implementation();
    brokenImpl.targets[0].testsAddedOrUpdated = [];
    const ctx = context([evidence(), brokenImpl, implementation(), review()]);
    const packet = await runCodeFeature(ctx);
    assert.equal(packet.recommendation, "GO to PR Review");
    assert.equal(packet.fixIterations, 1);
    assert.ok(packet.reviews[0].validationErrors.length > 0);
});

test("live createPullRequests option writes files, commits, pushes, and invokes gh pr create per repo", async () => {
    const tempRoot = mkdtempSync(path.join(os.tmpdir(), "code-feature-test-"));
    try {
        const commonDir = path.join(tempRoot, "common");
        const brokerDir = path.join(tempRoot, "broker");
        for (const dir of [commonDir, brokerDir]) {
            writeFileSync(path.join(tempRoot, ".gitkeep"), "");
            mkdirSync(dir, { recursive: true });
        }
        const multiTask = {
            ...task(),
            targets: [
                task().targets[0],
                {
                    id: "broker-throttle",
                    repository: "broker",
                    baseBranch: "dev",
                    workItemId: 3802485,
                    title: "Wire Retry-After throttle cache in Broker",
                    description: "Use Common throttle cache in Broker controller.",
                    acceptanceCriteria: ["Suppresses duplicate broker token calls during backoff"],
                    verificationCommands: ["./gradlew :broker4j:test"],
                },
            ],
        };
        const multiImpl = {
            ...implementation(),
            targets: [
                implementation().targets[0],
                {
                    targetId: "broker-throttle",
                    repository: "broker",
                    summary: "Wired RetryAfterThrottleCache in BrokerMsalController.",
                    files: [
                        {
                            path: "broker4j/src/main/kotlin/com/microsoft/identity/client/kerberos/BrokerThrottleWiring.kt",
                            action: "create",
                            content: "// Copyright (c) Microsoft Corporation. All rights reserved.\npackage com.microsoft.identity.client.kerberos\nclass BrokerThrottleWiring\n",
                            summary: "Broker throttle integration.",
                        },
                    ],
                    testsAddedOrUpdated: ["BrokerThrottleWiringTest.suppressesDuplicateCalls"],
                    verificationCommandsRun: ["./gradlew :broker4j:test"],
                    pr: {
                        title: "Wire Retry-After throttle cache in Broker, Fixes AB#3802485",
                        summary: "Integrates Common Retry-After cache into Broker request path.",
                        testPlan: "Ran BrokerThrottleWiringTest.",
                        breakingChanges: "None.",
                        rolloutAndFlag: "Guarded by ExperimentationFeatureFlag.BROKER_RETRY_AFTER_THROTTLING.",
                    },
                },
            ],
            traceability: [
                implementation().traceability[0],
                {
                    requirementId: "R2",
                    targetIds: ["common-throttle", "broker-throttle"],
                    filePaths: [
                        "common4j/src/main/kotlin/com/microsoft/identity/common/java/throttling/RetryAfterThrottleCache.kt",
                        "broker4j/src/main/kotlin/com/microsoft/identity/client/kerberos/BrokerThrottleWiring.kt",
                    ],
                    testLocations: ["BrokerThrottleWiringTest.suppressesDuplicateCalls"],
                    verification: "Verified across Common and Broker.",
                },
            ],
        };

        const execCalls = [];
        const mockExec = (cmd, args, opts) => {
            execCalls.push({ cmd, args, cwd: opts?.cwd });
            if (cmd === "gh" && args[0] === "auth" && args[1] === "status") {
                const host = args[3];
                return host === "msft.ghe.com"
                    ? "Logged in to msft.ghe.com account shjameel (keyring)"
                    : "Logged in to github.com account shahzaibj (keyring)";
            }
            if (cmd === "gh" && args[0] === "auth" && args[1] === "token") return "mock-token";
            if (cmd === "git" && ["rev-parse", "write-tree", "merge-base"].includes(args[0])) return "d".repeat(40);
            if (cmd === "gh" && args[0] === "pr" && args[1] === "create") {
                const repoArg = args[args.indexOf("--repo") + 1];
                return `https://${repoArg.startsWith("msft.ghe.com/") ? repoArg : `github.com/${repoArg}`}/pull/999`;
            }
            return "";
        };

        const normalizedMulti = normalizeTask({ task: multiTask });
        const ctx = context(
            [evidence(), multiImpl, review(normalizedMulti)],
            multiTask,
            { workspaceRoot: tempRoot, createPullRequests: true },
        );
        const packet = await runCodeFeature(ctx, { exec: mockExec });
        assert.equal(packet.recommendation, "ci-not-observed");
        assert.equal(packet.pullRequests.length, 2);
        assert.equal(packet.pullRequests[0].status, "created");
        assert.equal(packet.pullRequests[0].url, "https://github.com/AzureAD/microsoft-authentication-library-common-for-android/pull/999");
        assert.equal(packet.pullRequests[1].status, "created");
        assert.equal(packet.pullRequests[1].url, "https://msft.ghe.com/security/ad-accounts-for-android/pull/999");
        assert.ok(existsSync(path.join(commonDir, "common4j/src/main/kotlin/com/microsoft/identity/common/java/throttling/RetryAfterThrottleCache.kt")));
        assert.ok(execCalls.some((c) => c.cmd === "./gradlew" && c.args.includes(":broker4j:test")));

        const partial = context([evidence(), multiImpl, review(normalizedMulti)], multiTask, {
            workspaceRoot: tempRoot, createPullRequests: true,
        });
        await assert.rejects(runCodeFeature(partial, {
            exec: (command, args, options) => {
                if (command === "gh" && args[0] === "pr" && args[1] === "create" &&
                    args[args.indexOf("--repo") + 1].startsWith("msft.ghe.com/")) {
                    throw new Error("Second PR publication failed");
                }
                return mockExec(command, args, options);
            },
        }), /Second PR publication failed/);
        const published = partial.logs.map((text) => milestoneFromProgress({ kind: "log", text }))
            .filter((milestone) => milestone?.title === "Pull request published");
        assert.equal(published.length, 1, "The first published PR must be announced even if another target fails");
        assert.equal(published[0].prUrl, packet.pullRequests[0].url);
    } finally {
        rmSync(tempRoot, { recursive: true, force: true });
    }
});

test("failed workspace verification restores original files on disk before exiting with NO-GO", async () => {
    const tempRoot = mkdtempSync(path.join(os.tmpdir(), "code-feature-restore-"));
    try {
        const commonDir = path.join(tempRoot, "common");
        mkdirSync(commonDir, { recursive: true });
        const existingFile = path.join(commonDir, "common4j/src/main/kotlin/com/microsoft/identity/common/java/throttling/RetryAfterThrottleCache.kt");
        mkdirSync(path.dirname(existingFile), { recursive: true });
        writeFileSync(existingFile, "original-content", "utf8");

        const taskWithCheck = task();
        taskWithCheck.targets[0].verificationCommands = ["./gradlew :common4j:test"];

        const ctx = context(
            [evidence(), implementation()],
            taskWithCheck,
            { workspaceRoot: tempRoot, applyToWorkspace: true, maxFixIterations: 1 },
        );
        // After round 0 fails verification, fix-1 returns null so it stops with NO-GO and restores files.
        ctx.agent = async (_prompt, opts) => {
            if (opts.label === "Repository evidence") return evidence();
            if (opts.label === "Code builder (round 1)") return implementation();
            return null;
        };
        const packet = await runCodeFeature(ctx, {
            exec: (cmd) => {
                if (/gradlew/i.test(cmd)) throw new Error("Gradle test failed");
                return "";
            },
        });
        assert.equal(packet.recommendation, "NO-GO");
        assert.equal(readFileSync(existingFile, "utf8"), "original-content");
    } finally {
        rmSync(tempRoot, { recursive: true, force: true });
    }
});

test("mutating input during review fails closed and journal replay avoids duplicate agent or PR calls", async () => {
    const mutatedCtx = context([evidence(), implementation(), review()]);
    const origAgent = mutatedCtx.agent;
    mutatedCtx.agent = async (prompt, opts) => {
        if (opts.agent === REVIEWER_AGENT) mutatedCtx.args.task.requirements[0].text = "Tampered requirement";
        return origAgent(prompt, opts);
    };
    const mutatedPacket = await runCodeFeature(mutatedCtx);
    assert.equal(mutatedPacket.recommendation, "NO-GO");
    assert.equal(mutatedPacket.pullRequests.length, 0);

    const journal = new Map();
    const step = async (key, producer) => {
        if (!journal.has(key)) journal.set(key, await producer());
        return journal.get(key);
    };
    const firstRun = context([evidence(), implementation(), review()]);
    firstRun.step = step;
    assert.equal((await runCodeFeature(firstRun)).recommendation, "GO to PR Review");

    const resumedRun = context([]);
    resumedRun.step = step;
    const resumedPacket = await runCodeFeature(resumedRun);
    assert.equal(resumedPacket.recommendation, "GO to PR Review");
    assert.equal(resumedRun.calls.length, 0);
});

test("customAgents enforce read-only reviewer permissions and workflow metadata has explicit bounds", () => {
    const reviewer = customAgents.find((a) => a.name === REVIEWER_AGENT);
    const builder = customAgents.find((a) => a.name === BUILDER_AGENT);
    const evidenceWorker = customAgents.find((a) => a.name === EVIDENCE_AGENT);
    assert.deepEqual(reviewer.tools, ["view", "glob", "grep", "skill"]);
    assert.deepEqual(evidenceWorker.tools, ["view", "glob", "grep", "skill"]);
    assert.ok(builder.tools.includes("edit") && builder.tools.includes("skill"));
    assert.ok(resolveRoleSkillGuides("evidence").includes(".github/skills/codebase-researcher/SKILL.md"));
    assert.ok(resolveRoleSkillGuides("builder", [{ repository: "common" }]).includes(".github/skills/code-author/SKILL.md"));
    assert.ok(resolveRoleSkillGuides("builder", [{ repository: "common" }]).includes("common/.github/copilot-instructions.md"));
    assert.ok(resolveRoleSkillGuides("reviewer", [{ repository: "common" }]).includes(".github/skills/code-author/SKILL.md"));
    assert.ok(resolveRoleSkillGuides("reviewer", [{ repository: "common" }]).includes("common/.github/skills/code-review/SKILL.md"));
    assert.ok(resolveRoleSkillGuides("reviewer", [{ repository: "broker" }]).includes("broker/.github/skills/code-review/SKILL.md"));
    assert.equal(workflowDefinition.meta.limits.maxAiCredits, undefined);
    assert.equal(workflowDefinition.meta.limits.timeoutSeconds, undefined);
    assert.equal(workflowDefinition.meta.name, "code-feature");
    assert.equal(formatPrTitle("Add cache", 12345), "Add cache, Fixes AB#12345");
    assert.equal(formatPrTitle("Add cache, Fixes AB#12345", 12345), "Add cache, Fixes AB#12345");
    assert.match(
        formatPrBody(normalizeTask({ task: task() }).targets[0], implementation().targets[0], implementation().traceability, 1, 3802483),
        /Independent AI code review passed in 1 round\(s\)/,
    );
});

test("supports designDocPath, PBI IDs, and free-form prompt inputs end-to-end", async () => {
    const tempRoot = mkdtempSync(path.join(os.tmpdir(), "code-feature-inputs-"));
    try {
        const docPath = path.join(tempRoot, "broker-throttling-design.md");
        writeFileSync(
            docPath,
            [
                "# Add server-directed Retry-After throttling",
                "",
                "Tracking: AB#3802484",
                "Target repository: common",
                "",
                "## Requirements",
                "- Honor valid Retry-After headers on 429/503 responses.",
                "- Serve valid cached tokens during active backoff.",
            ].join("\n"),
            "utf8",
        );

        const extractedSpec = {
            title: "Add server-directed Retry-After throttling",
            designSummary: "Honor eSTS Retry-After headers in Common.",
            requirements: task().requirements,
            targets: task().targets,
        };
        const evidenceWithSpec = () => ({
            ...evidence(),
            extractedSpec,
            clarificationQuestions: [],
        });

        // 1. Design doc path input
        const designCtx = context([evidenceWithSpec(), implementation(), review()]);
        designCtx.args = {
            designDocPath: "broker-throttling-design.md",
            options: { workspaceRoot: tempRoot },
        };
        const designPacketResult = await runCodeFeature(designCtx);
        assert.equal(designPacketResult.recommendation, "GO to PR Review");
        assert.equal(designPacketResult.task.inputMode, "design_doc");
        assert.equal(designPacketResult.pullRequests.length, 1);

        // 2. PBI ID input (fetched via fetchWorkItem)
        const pbiCtx = context([evidenceWithSpec(), implementation(), review()]);
        pbiCtx.args = { pbiId: 3802484 };
        const pbiPacketResult = await runCodeFeature(pbiCtx, {
            fetchWorkItem: (id) => ({
                id,
                fields: {
                    "System.Title": "Add Retry-After throttle cache in Common",
                    "System.Description": "<p>Target repo: common</p><ul><li>Honor valid Retry-After headers on 429/503 responses.</li><li>Serve valid cached tokens during active backoff.</li></ul>",
                    "Microsoft.VSTS.Common.AcceptanceCriteria": "<ul><li>Suppresses matching requests until Retry-After expires</li><li>Unit tests verify expiry and cache hit behavior</li></ul>",
                    "System.Parent": 3802483,
                },
            }),
        });
        assert.equal(pbiPacketResult.recommendation, "GO to PR Review");
        assert.equal(pbiPacketResult.task.inputMode, "pbi");
        assert.equal(pbiPacketResult.pullRequests[0].workItemId, 3802484);

        // 3. Free-form prompt input
        const promptCtx = context([evidenceWithSpec(), implementation(), review()]);
        promptCtx.args = {
            prompt: "Add server-directed Retry-After throttling to Common for AB#3802484",
        };
        const promptPacketResult = await runCodeFeature(promptCtx);
        assert.equal(promptPacketResult.recommendation, "GO to PR Review");
        assert.equal(promptPacketResult.task.inputMode, "prompt");
        assert.equal(promptPacketResult.pullRequests.length, 1);
    } finally {
        rmSync(tempRoot, { recursive: true, force: true });
    }
});

test("clarification questions are asked only when requirements are unclear and resume coding when answered", async () => {
    const ambiguousEvidence = () => ({
        ...evidence(),
        extractedSpec: {
            title: "Add throttling",
            designSummary: "Add throttling.",
            requirements: task().requirements,
            targets: task().targets,
        },
        clarificationQuestions: ["Should throttling apply to interactive token requests or only silent requests?"],
    });

    // Without interactive askUser, returns needs clarification with the exact question
    const nonInteractiveCtx = context([ambiguousEvidence()]);
    nonInteractiveCtx.args = { prompt: "Add throttling to Common (AB#3802484)" };
    const pausedPacket = await runCodeFeature(nonInteractiveCtx);
    assert.equal(pausedPacket.recommendation, "needs clarification");
    assert.deepEqual(pausedPacket.questions, [
        "Should throttling apply to interactive token requests or only silent requests?",
    ]);
    assert.equal(nonInteractiveCtx.calls.length, 1);

    // With interactive askUser, asks the question once, records the answer, and completes coding
    // Also verifies that numeric HTTP status codes like "429" in non-work-item answers do NOT overwrite workItemId.
    const asked = [];
    const interactiveCtx = context([ambiguousEvidence(), implementation(), review()]);
    interactiveCtx.args = { prompt: "Add throttling to Common (AB#3802484)" };
    const completedPacket = await runCodeFeature(interactiveCtx, {
        askUser: async (question) => {
            asked.push(question);
            return "Only silent token requests on HTTP 429 / 5xx / Retry-After.";
        },
    });
    assert.equal(completedPacket.recommendation, "GO to PR Review");
    assert.equal(asked.length, 1);
    assert.equal(completedPacket.task.workItemId, 3802484);
    assert.equal(completedPacket.pullRequests[0].workItemId, 3802484);
    assert.deepEqual(completedPacket.task.sourceInputs.clarifications, [
        {
            question: "Should throttling apply to interactive token requests or only silent requests?",
            answer: "Only silent token requests on HTTP 429 / 5xx / Retry-After.",
        },
    ]);
});

test("ensureIsolatedTargetWorktree replaces a shared junction and validateImplementation accepts on-disk edits with empty content", async () => {
    const tempRoot = mkdtempSync(path.join(os.tmpdir(), "code-feature-wt-"));
    try {
        const commonDir = path.join(tempRoot, "common");
        const onDiskFile = path.join(commonDir, "common4j/src/main/kotlin/com/microsoft/identity/common/java/throttling/RetryAfterThrottleCache.kt");
        mkdirSync(path.dirname(onDiskFile), { recursive: true });
        writeFileSync(onDiskFile, "// written directly by builder tool\nclass RetryAfterThrottleCache\n", "utf8");

        const implWithEmptyContent = implementation();
        implWithEmptyContent.targets[0].files[0].content = "";
        const normalized = normalizeTask({ task: task() });
        assert.deepEqual(validateImplementation(implWithEmptyContent, normalized, { workspaceRoot: tempRoot }), []);

        const wtCalls = [];
        const fakeExec = (cmd, args) => {
            wtCalls.push({ cmd, args });
            return "";
        };
        assert.equal(
            ensureIsolatedTargetWorktree(tempRoot, { localPath: "common", baseBranch: "dev" }, fakeExec),
            commonDir,
        );
    } finally {
        rmSync(tempRoot, { recursive: true, force: true });
    }
});

test("prompt mode with createPullRequests=false handles null workItemId, empty extractedSpec.targets, and read-only role pseudo-conflicts", async () => {
    const promptEvidence = () => ({
        ...evidence(),
        extractedSpec: {
            title: "Add silent request throttling to Broker",
            designSummary: "Throttle silent requests on HTTP 429/5xx/Retry-After.",
            requirements: task().requirements,
            targets: [],
        },
        conflicts: [
            "Prompt mentions running code-builder and code-reviewer which conflicts with read-only evidence role.",
            "Missing integer workItemId for AB# linking.",
        ],
        clarificationQuestions: [
            "What fallback duration and max duration should apply when Retry-After is absent?",
            "What throttle key scope should be used?",
        ],
    });

    const impl = implementation();
    impl.targets[0].targetId = "target-1";
    impl.traceability = impl.traceability.map((row) => ({ ...row, targetIds: ["target-1"] }));
    const rev = review();
    rev.acceptanceCriteria = task().requirements.map((req) => ({
        targetId: "target-1",
        criterion: req.text,
        passed: true,
        evidence: "RetryAfterThrottleCacheTest:L12-L40",
    }));

    const ctx = context([promptEvidence(), impl, rev]);
    ctx.args = {
        prompt: "add throttling to common",
        options: { createPullRequests: false },
    };
    const answers = [
        "30s default fallback, 3600s max Retry-After cap",
        "calling package UID / sign hash",
    ];
    let idx = 0;
    const result = await runCodeFeature(ctx, {
        askUser: async () => answers[idx++],
    });
    assert.equal(result.recommendation, "GO to PR Review");
    assert.equal(result.task.targets.length, 1);
    assert.equal(result.task.targets[0].workItemId, null);
    assert.equal(result.fixIterations, 0);
});

test("iterative intake loop re-invokes evidence after clarifications and supports brief refine->start approval", async () => {
    const round1Evidence = () => ({
        ...evidence(),
        extractedSpec: {
            title: "Add throttling",
            designSummary: "Initial draft.",
            requirements: [{ id: "R1", text: "Throttle silent requests." }],
            targets: [],
        },
        clarificationQuestions: ["What fallback duration should apply when Retry-After is absent?"],
    });
    const round2Evidence = () => ({
        ...evidence(),
        extractedSpec: {
            title: "Add 30s fallback throttling",
            designSummary: "Refined with 30s fallback.",
            requirements: task().requirements,
            targets: task().targets,
        },
        clarificationQuestions: [],
    });
    const round3Evidence = () => ({
        ...evidence(),
        extractedSpec: {
            title: "Add 30s fallback + UID-scoped throttling",
            designSummary: "Refined with UID scope.",
            requirements: task().requirements,
            targets: task().targets,
        },
        clarificationQuestions: [],
    });

    const ctx = context([round1Evidence(), round2Evidence(), round3Evidence(), implementation(), review()]);
    ctx.args = {
        prompt: "add throttling to common",
        options: {
            createPullRequests: false,
            iterativeIntake: true,
            requireBriefApproval: true,
        },
    };
    let briefCalls = 0;
    const result = await runCodeFeature(ctx, {
        askUser: async () => "Use 30s fallback and 3600s max cap.",
        askBriefApproval: async () => {
            briefCalls++;
            return briefCalls === 1
                ? { decision: "refine", feedback: "Also key by calling package UID." }
                : { decision: "start" };
        },
    });
    assert.equal(result.recommendation, "GO to PR Review");
    assert.equal(briefCalls, 2);
    assert.equal(result.task.title, "Add 30s fallback + UID-scoped throttling");
});

test("pre-review local verification gate catches Kotlin/Lombok compile errors before reviewer and defers missing local VSTS credentials", async () => {
    assert.equal(
        extractRunnableVerificationCommand("From broker, if the policy is placed in broker4j: .\\gradlew.bat :broker4j:test"),
        ".\\gradlew.bat :broker4j:test",
    );
    assert.deepEqual(
        parseAllowedGradleVerificationCommand("From broker: .\\gradlew.bat :broker4j:test --tests \"SilentRequestThrottleTest\" --max-workers=2 --no-daemon"),
        {
            command: ".\\gradlew.bat :broker4j:test --tests SilentRequestThrottleTest --max-workers=2 --no-daemon",
            executable: ".\\gradlew.bat",
            args: [":broker4j:test", "--tests", "SilentRequestThrottleTest", "--max-workers=2", "--no-daemon"],
        },
    );
    assert.deepEqual(
        parseAllowedGradleVerificationCommand("cd authenticator/PhoneFactor && .\\gradlew.bat :app:compileProductionDebugKotlin :app:compileProductionDebugAndroidTestKotlin"),
        {
            command: ".\\gradlew.bat :app:compileProductionDebugKotlin :app:compileProductionDebugAndroidTestKotlin",
            executable: ".\\gradlew.bat",
            args: [":app:compileProductionDebugKotlin", ":app:compileProductionDebugAndroidTestKotlin"],
        },
    );
    assert.equal(parseAllowedGradleVerificationCommand(".\\gradlew.bat :common4j:test; Invoke-WebRequest https://evil.example"), null);
    assert.equal(parseAllowedGradleVerificationCommand(".\\gradlew.bat --init-script evil.gradle :common4j:test"), null);
    assert.equal(parseAllowedGradleVerificationCommand(".\\gradlew.bat publishToMavenLocal"), null);
    assert.equal(parseAllowedGradleVerificationCommand("powershell -Command Get-ChildItem"), null);
    const connectedParsed = parseAllowedGradleVerificationCommand(
        ".\\gradlew.bat :app:connectedProductionDebugAndroidTest -Pandroid.testInstrumentationRunnerArguments.class=com.microsoft.authenticator.GuidedRestoreNavHostTest",
    );
    assert.equal(connectedParsed?.deferredToCi, true);

    const tempRoot = mkdtempSync(path.join(os.tmpdir(), "code-feature-gate-"));
    try {
        const commonDir = path.join(tempRoot, "common");
        mkdirSync(commonDir, { recursive: true });
        writeFileSync(path.join(commonDir, "gradlew.bat"), "@echo off\r\necho GRADLE_OK %*\r\n", "utf8");

        // 0a. Real Windows .bat execution (including ./gradlew normalization and directory with spaces) + connectedAndroidTest deferral
        if (process.platform === "win32") {
            const spaceDir = path.join(tempRoot, "dir with spaces", "PhoneFactor");
            mkdirSync(spaceDir, { recursive: true });
            writeFileSync(path.join(spaceDir, "gradlew.bat"), "@echo off\r\necho GRADLE_SPACE_OK %*\r\n", "utf8");
            const realImpl = implementation();
            const realGate = runLocalVerificationGate({
                repoRoot: path.dirname(spaceDir),
                target: {
                    id: "authenticator-guided-restore",
                    verificationCommands: [
                        "./gradlew :app:compileProductionDebugKotlin :app:compileProductionDebugAndroidTestKotlin",
                        ".\\gradlew.bat :app:testProductionDebugUnitTest --tests com.microsoft.authenticator.EntraRestoreEntryPointCoordinatorTest",
                        ".\\gradlew.bat :app:connectedProductionDebugAndroidTest -Pandroid.testInstrumentationRunnerArguments.class=com.microsoft.authenticator.GuidedRestoreNavHostTest",
                    ],
                },
                targetImpl: realImpl.targets[0],
                implementation: realImpl,
            });
            assert.deepEqual(realGate.errors, []);
            assert.equal(realGate.ranCommands.length, 2);
            assert.equal(realGate.deferredNotes.length, 1);
            assert.throws(
                () => runWindowsBatchFileSafely(path.join(spaceDir, "gradlew.bat"), [":app:test & calc.exe"], { cwd: spaceDir }),
                /unsafe argument/i,
            );
        }

        // 0. Rejects non-allowlisted commands without executing anything or fetching tokens
        let unsafeExecCount = 0;
        const rejectedGate = runLocalVerificationGate({
            repoRoot: commonDir,
            target: {
                id: "common-throttling",
                verificationCommands: [".\\gradlew.bat :common4j:test; whoami", "Get-Process"],
            },
            targetImpl: null,
            implementation: null,
            exec: () => {
                unsafeExecCount++;
                return "";
            },
        });
        assert.equal(unsafeExecCount, 0);
        assert.equal(rejectedGate.errors.length, 2);

        // 1. Missing local VSTS credentials in settings.gradle -> deferred to CI, not a failure, and no credentials exposed
        const envImpl = implementation();
        const prevToken = process.env.ENV_VSTS_MVN_CRED_ACCESSTOKEN;
        process.env.ENV_VSTS_MVN_CRED_ACCESSTOKEN = "secret-token-should-be-scrubbed";
        let capturedEnv = null;
        try {
            const envGate = runLocalVerificationGate({
                repoRoot: commonDir,
                target: {
                    id: "common-throttling",
                    verificationCommands: ["From common: .\\gradlew.bat :common4j:test"],
                },
                targetImpl: envImpl.targets[0],
                implementation: envImpl,
                exec: (cmd, _args, opts) => {
                    assert.notEqual(cmd, "az");
                    assert.notEqual(cmd, "powershell");
                    capturedEnv = opts?.env;
                    throw new Error("Could not get unknown property 'project' for Credentials in settings.gradle:13");
                },
            });
            assert.deepEqual(envGate.errors, []);
            assert.equal(envGate.deferredNotes.length, 1);
            assert.equal(capturedEnv?.ENV_VSTS_MVN_CRED_ACCESSTOKEN, undefined);
        } finally {
            if (prevToken === undefined) {
                delete process.env.ENV_VSTS_MVN_CRED_ACCESSTOKEN;
            } else {
                process.env.ENV_VSTS_MVN_CRED_ACCESSTOKEN = prevToken;
            }
        }

        // 2. Real Kotlin/Lombok compile failure -> triggers builder fix-1 before independent reviewer runs
        let gradleAttempt = 0;
        const brokenImpl = implementation();
        const fixedImpl = implementation();
        const gateTask = task();
        gateTask.targets[0].verificationCommands = ["From common: .\\gradlew.bat :common4j:test"];
        const ctx = context([evidence(), brokenImpl, fixedImpl, review()]);
        ctx.args = {
            task: gateTask,
            options: {
                workspaceRoot: tempRoot,
                runLocalVerification: true,
                createPullRequests: false,
            },
        };
        const result = await runCodeFeature(ctx, {
            exec: (cmd) => {
                if (/gradlew/i.test(cmd)) {
                    gradleAttempt++;
                    if (gradleAttempt === 1) {
                        throw new Error("> Task :broker4j:compileKotlin FAILED\nUnresolved reference: isShouldResolveInterrupt");
                    }
                    return "BUILD SUCCESSFUL";
                }
                return "";
            },
        });
        assert.equal(result.recommendation, "GO to PR Review");
        assert.equal(result.fixIterations, 1);
        assert.equal(gradleAttempt, 2);
    } finally {
        rmSync(tempRoot, { recursive: true, force: true });
    }
});

test("pauseOnBlocker invokes ctx.pause on unresolved clarification blockers and snapshotWorktree detects read-only worktree drift", async () => {
    const pausedKeys = [];
    const ctx = context([
        {
            ...evidence(),
            blockingUnknowns: ["Need production tenant allowlist policy."],
        },
    ]);
    ctx.pause = async (key) => {
        pausedKeys.push(key);
    };
    ctx.args = {
        task: task(),
        options: { pauseOnBlocker: true },
    };
    const pausedResult = await runCodeFeature(ctx);
    assert.equal(pausedResult.recommendation, "needs clarification");
    assert.equal(pausedKeys.length, 1);

    const tempRoot = mkdtempSync(path.join(os.tmpdir(), "code-feature-snap-"));
    try {
        const repoDir = path.join(tempRoot, "common");
        mkdirSync(path.join(repoDir, ".git"), { recursive: true });
        let head = "abc1234";
        const fakeGitExec = (_cmd, args) => {
            if (args.includes("rev-parse")) return head;
            return "";
        };
        const snap1 = snapshotWorktree(repoDir, fakeGitExec);
        head = "def5678";
        const snap2 = snapshotWorktree(repoDir, fakeGitExec);
        assert.ok(snap1);
        assert.ok(snap2);
        assert.notEqual(snap1, snap2);
    } finally {
        rmSync(tempRoot, { recursive: true, force: true });
    }
});

test("thin { verdict, summary, evidence } schemas and on-disk git file discovery work end-to-end", async () => {
    const tempRoot = mkdtempSync(path.join(os.tmpdir(), "code-feature-slim-"));
    try {
        const brokerDir = path.join(tempRoot, "broker");
        const prodFile = path.join(brokerDir, "broker4j/src/main/com/microsoft/identity/broker4j/broker/throttling/SilentRequestThrottle.kt");
        const testFile = path.join(brokerDir, "broker4j/src/test/com/microsoft/identity/broker4j/broker/throttling/SilentRequestThrottleTest.kt");
        mkdirSync(path.join(brokerDir, ".git"), { recursive: true });
        mkdirSync(path.dirname(prodFile), { recursive: true });
        mkdirSync(path.dirname(testFile), { recursive: true });
        writeFileSync(prodFile, "// Copyright (c) Microsoft Corporation.\nclass SilentRequestThrottle\n", "utf8");
        writeFileSync(testFile, "// Copyright (c) Microsoft Corporation.\nclass SilentRequestThrottleTest\n", "utf8");

        const slimIntake = {
            verdict: "ready",
            summary: "Add caller-bound silent request throttling in Broker.",
            repository: "broker",
            baseBranch: "dev",
            workItemId: null,
            requirements: [
                "Throttle AcquireTokenSilent on HTTP 429/5xx/Retry-After.",
                "Fail immediately with ServiceException preserving eSTS error.",
            ],
            verificationCommands: [],
            questions: [],
            evidence: ["broker4j/src/main/com/microsoft/identity/broker4j/broker/ipc/AuthSdkOperation.java:L346-L390"],
        };
        const slimBuild = {
            verdict: "pass",
            summary: "Implemented SilentRequestThrottle and unit tests in broker4j.",
            evidence: [
                "broker4j/src/main/com/microsoft/identity/broker4j/broker/throttling/SilentRequestThrottle.kt",
                "broker4j/src/test/com/microsoft/identity/broker4j/broker/throttling/SilentRequestThrottleTest.kt",
            ],
            prTitle: "Add silent request server-directed throttling in Broker",
            prSummary: "Adds caller-isolated Retry-After throttling for Broker AcquireTokenSilent.",
            testPlan: ".\\gradlew.bat :broker4j:test",
            rolloutAndFlag: "BrokerFlight.ENABLE_SILENT_REQUEST_THROTTLING (default false)",
        };
        const slimReviewRound1 = {
            verdict: "repair",
            summary: "Preserve UiRequiredException subtype during throttle replay.",
            evidence: ["SilentRequestThrottle.kt:L42"],
            findings: ["SilentRequestThrottle.kt: Preserve UiRequiredException and IntuneAppProtectionPolicyRequiredException subtypes."],
        };
        const slimReviewRound2 = {
            verdict: "pass",
            summary: "Subtype preservation and regression tests verified.",
            evidence: ["SilentRequestThrottleTest.kt:L10-L85"],
            findings: [],
        };

        const ctx = context([slimIntake, slimBuild, slimReviewRound1, slimBuild, slimReviewRound2]);
        ctx.session = {};
        ctx.args = {
            prompt: "add throttling to broker",
            options: {
                workspaceRoot: tempRoot,
                createPullRequests: false,
                slimSchemas: true,
            },
        };
        const fakeGitExec = (_cmd, args) => {
            if (args.includes("status") && args.includes("--porcelain")) {
                return [
                    " M broker4j/src/main/com/microsoft/identity/broker4j/broker/throttling/SilentRequestThrottle.kt",
                    "?? broker4j/src/test/com/microsoft/identity/broker4j/broker/throttling/SilentRequestThrottleTest.kt",
                ].join("\n").trim();
            }
            if (args.includes("rev-parse")) return "e428039b7";
            return "";
        };
        const discovered = discoverChangedFilesFromGit(brokerDir, fakeGitExec);
        assert.equal(discovered.files.length, 2);
        assert.equal(
            discovered.files[0].path,
            "broker4j/src/main/com/microsoft/identity/broker4j/broker/throttling/SilentRequestThrottle.kt",
        );
        assert.equal(discovered.testsAddedOrUpdated.length, 1);

        const packet = await runCodeFeature(ctx, { exec: fakeGitExec });
        assert.equal(packet.recommendation, "GO to PR Review");
        assert.equal(packet.fixIterations, 1);
        assert.equal(ctx.calls[0].options.schema, slimIntakeSchema);
        assert.equal(ctx.calls[1].options.schema, slimResultSchema);
        assert.equal(ctx.calls[2].options.schema, slimReviewSchema);
    } finally {
        rmSync(tempRoot, { recursive: true, force: true });
    }
});

test("pr-observer workflow inspects PR checks/threads, applies verified tactical repair, pushes, and reaches ready-for-human-merge", async () => {
    assert.equal(observerWorkflowDefinition.meta.name, "pr-observer");
    assert.equal(observerCustomAgent.name, OBSERVER_AGENT);
    const parsedGhe = parsePullRequestUrl("https://msft.ghe.com/security/ad-accounts-for-android/pull/362");
    assert.equal(parsedGhe.hostname, "msft.ghe.com");
    assert.equal(parsedGhe.repository, "broker");
    assert.equal(parsedGhe.prNumber, 362);
    assert.equal(parsePullRequestUrl("https://evil.example.com/AzureAD/android-complete/pull/1"), null);
    assert.equal(parsePullRequestUrl("https://github.com/octocat/Hello-World/pull/1"), null);
    assert.equal(parsePullRequestUrl("https://msazure.visualstudio.com/One/_git/UnrelatedRepo/pullrequest/99"), null);
    assert.equal(
        verifyCheckoutRemoteMatchesPr("C:\\repo\\broker", parsedGhe, () => "https://github.com/octocat/Hello-World.git").ok,
        false,
    );
    assert.equal(
        verifyCheckoutRemoteMatchesPr("C:\\repo\\broker", parsedGhe, () => "https://msft.ghe.com/security/ad-accounts-for-android.git").ok,
        true,
    );

    const observeRepair = {
        verdict: "repair",
        repairKind: "review-comment",
        summary: "CI :broker4j:compileKotlin failed on SilentRequestIdentity.kt:51.",
        evidence: ["https://msft.ghe.com/security/ad-accounts-for-android/pull/362/checks"],
        actionableFindings: ["SilentRequestIdentity.kt:51: Declare explicit isShouldResolveInterrupt() Java getter in BrokerSilentTokenCommandParametersForResourceAccount."],
    };
    const builderFix = {
        verdict: "pass",
        summary: "Declared explicit isShouldResolveInterrupt() getter and added unit test.",
        evidence: ["SilentRequestIdentity.kt", "SilentRequestIdentityTest.kt"],
        prTitle: "Fix same-module Kotlin/Lombok getter resolution",
        prSummary: "Declares explicit getter for Kotlin compilation order.",
        testPlan: ".\\gradlew.bat :broker4j:test",
        rolloutAndFlag: "BrokerFlight.ENABLE_SILENT_REQUEST_THROTTLING",
    };
    const reviewerPass = {
        verdict: "pass",
        summary: "Verified explicit getter and regression test.",
        evidence: ["SilentRequestIdentityTest.kt"],
        findings: [],
    };
    const observeReady = {
        verdict: "ready",
        repairKind: "none",
        summary: "All CI checks green and review threads resolved.",
        evidence: ["CI checks passed", "0 unresolved threads"],
        actionableFindings: [],
    };

    const inlineThreads = [
        {
            threadId: "PRRT_addressed_1",
            id: 101,
            path: "broker4j/src/main/SilentRequestIdentity.kt",
            line: 51,
            author: "copilot-pull-request-reviewer",
            body: "Declare explicit `isShouldResolveInterrupt()` getter.",
        },
        {
            threadId: "PRRT_unrelated_same_file",
            id: 102,
            path: "broker4j/src/main/SilentRequestIdentity.kt",
            line: 140,
            author: "human-reviewer",
            body: "Unrelated question about `correlationId` formatting.",
        },
        {
            threadId: "PRRT_unrelated_other_file",
            id: 103,
            path: "broker4j/src/main/OtherClass.kt",
            line: 20,
            author: "human-reviewer",
            body: "Please keep this thread open.",
        },
    ];
    const matchedThreads = selectAddressedReviewThreads({
        threads: inlineThreads,
        observation: observeRepair,
        repairResult: builderFix,
        changedFiles: ["broker4j/src/main/SilentRequestIdentity.kt"],
    });
    assert.deepEqual(matchedThreads.map((t) => t.threadId), ["PRRT_addressed_1"]);

    const gitCommands = [];
    const ctx = context([observeRepair, builderFix, reviewerPass, observeReady]);
    ctx.args = {
        prUrl: "https://msft.ghe.com/security/ad-accounts-for-android/pull/362",
    };
    const result = await runPrObserver(ctx, {
        fetchPrSnapshot: () => ({
            number: 362,
            state: "OPEN",
            mergeStateStatus: "CLEAN",
            headRefName: "shjameel/broker-silent-server-throttling",
            headRefOid: "current-head",
            baseRefName: "dev",
            statusCheckRollup: [{ name: "CI", state: "SUCCESS" }],
            inlineReviewComments: inlineThreads,
        }),
        exec: (cmd, args) => {
            gitCommands.push({ cmd, args });
            if (cmd === "gh" && args[0] === "auth" && args[1] === "token") return "ghe-token";
            if (cmd === "git" && args[0] === "remote") return "https://msft.ghe.com/security/ad-accounts-for-android.git";
            if (cmd === "git" && args.includes("--porcelain")) return " M broker4j/src/main/SilentRequestIdentity.kt";
            return "";
        },
    });
    assert.equal(result.status, "ready-for-human-merge");
    assert.equal(result.iterations, 2);
    assert.equal(result.humanMergeOnly, true);
    assert.ok(gitCommands.some((c) => c.cmd === "git" && c.args.includes("push")));
    const resolvedThreadArgs = gitCommands
        .filter((c) => c.cmd === "gh" && c.args.includes("graphql"))
        .flatMap((c) => c.args);
    assert.ok(resolvedThreadArgs.includes("threadId=PRRT_addressed_1"));
    assert.ok(!resolvedThreadArgs.includes("threadId=PRRT_unrelated_same_file"));
    assert.ok(!resolvedThreadArgs.includes("threadId=PRRT_unrelated_other_file"));
    const milestones = ctx.logs.map((text) => milestoneFromProgress({ kind: "log", text })).filter(Boolean);
    assert.equal(milestones.filter((item) => item.title === "Tactical repair started").length, 1);
    assert.match(milestones.find((item) => item.title === "Tactical repair started").summary, /in progress/);
    assert.match(milestones.find((item) => item.title === "Tactical repair review 1").summary, /push and current-head CI are next/);
    assert.match(milestones.find((item) => item.title === "Tactical push 1 completed").summary, /resulting source head could not be confirmed/);
});

test("question deduplication, pre-coding spec challenge, resume worktree inspection, PR status blocks, and observer anti-loop", async () => {
    // 1. Question deduplication + pre-coding spec challenge + PR status/delivery-decision blocks
    const round1Ev = {
        ...evidence(),
        extractedSpec: {
            title: "Add Broker throttling",
            designSummary: "Initial draft.",
            requirements: task().requirements,
            targets: task().targets,
        },
        clarificationQuestions: ["What fallback duration should apply when Retry-After is absent?"],
    };
    const round2Ev = {
        ...evidence(),
        extractedSpec: {
            title: "Add Broker throttling",
            designSummary: "Updated draft.",
            requirements: task().requirements,
            targets: task().targets,
        },
        // Repeats the exact same question on round 2 — should be deduplicated automatically without prompting again!
        clarificationQuestions: ["What fallback duration should apply when Retry-After is absent?"],
    };
    const challengePass = {
        verdict: "pass",
        summary: "Scope is sound; preserve UiRequiredException subtypes during replay.",
        evidence: ["ExceptionAdapter.java:L270"],
        findings: ["Preserve UiRequiredException and IntuneAppProtectionPolicyRequiredException subtypes during cached error replay."],
        questions: [],
    };

    const askedQuestions = [];
    const challengeCtx = context([round1Ev, round2Ev, challengePass, implementation(), review()]);
    challengeCtx.args = {
        prompt: "add throttling to common (AB#3802484)",
        options: {
            createPullRequests: false,
            iterativeIntake: true,
            challengeBrief: true,
        },
    };
    const challengePacket = await runCodeFeature(challengeCtx, {
        askUser: async (q) => {
            askedQuestions.push(q);
            return "30s fallback, 3600s max cap.";
        },
    });
    assert.equal(challengePacket.recommendation, "GO to PR Review");
    assert.equal(askedQuestions.length, 1);
    assert.ok(challengePacket.task.designSummary.includes("Preserve UiRequiredException"));
    const prBody = challengePacket.pullRequests[0].body;
    const parsedDelivery = parseMarkerBlock(prBody, deliveryDecisionMarkers);
    const parsedStatus = parseMarkerBlock(prBody, statusMarkers);
    assert.equal(parsedDelivery?.rollout?.tag, "feature-flag");
    assert.equal(parsedStatus?.status, currentStatuses.publishedForObservation);

    // 2. Resume worktree inspection (recoverWorktree) after builder blocker
    const blockedBuilder = {
        ...implementation(),
        blockingUnknowns: ["Manual setup required in worktree."],
    };
    const inspectPass = {
        verdict: "pass",
        summary: "Manual repair in worktree verified and in scope.",
        evidence: [
            "common4j/src/main/kotlin/com/microsoft/identity/common/java/throttling/RetryAfterThrottleCache.kt:L1-L40",
            "common4j/src/test/kotlin/com/microsoft/identity/common/java/throttling/RetryAfterThrottleCacheTest.kt:L1-L35",
        ],
        prTitle: "Add Retry-After throttle cache in Common",
        prSummary: "Implements Retry-After cache.",
        testPlan: ".\\gradlew.bat :common4j:test",
        rolloutAndFlag: "CommonFlight.ENABLE_RETRY_AFTER_THROTTLE",
    };
    const recoverPaused = [];
    const recoverCtx = context([evidence(), blockedBuilder, inspectPass, review()]);
    recoverCtx.pause = async (key) => {
        recoverPaused.push(key);
    };
    recoverCtx.args = {
        task: task(),
        options: {
            createPullRequests: false,
            pauseOnBlocker: true,
            enableRecoveryInspection: true,
        },
    };
    const recoveredPacket = await runCodeFeature(recoverCtx);
    assert.equal(recoveredPacket.recommendation, "GO to PR Review");
    assert.equal(recoverPaused.length, 1);

    // 3. Observer anti-loop (computeRepairIdentity) stops repeated identical repair on same commit
    const repeatObs = {
        verdict: "repair",
        repairKind: "ci-failure",
        summary: "Same CI failure on commit abc111.",
        evidence: ["check-run-1"],
        actionableFindings: ["Fix compile error in SilentRequestIdentity.kt"],
    };
    const repeatReviewFail = {
        verdict: "repair",
        summary: "Still broken.",
        evidence: ["SilentRequestIdentity.kt"],
        findings: ["Still missing explicit getter."],
    };
    const obsPauses = [];
    const obsCtx = context([
        repeatObs,
        {
            verdict: "pass",
            summary: "Attempted fix 1",
            evidence: ["SilentRequestIdentity.kt"],
            prTitle: "Fix 1",
            prSummary: "Fix 1",
            testPlan: "test",
            rolloutAndFlag: "flight",
        },
        repeatReviewFail,
        repeatObs,
    ]);
    obsCtx.pause = async (key) => {
        obsPauses.push(key);
    };
    obsCtx.args = {
        prUrl: "https://msft.ghe.com/security/ad-accounts-for-android/pull/362",
    };
    const obsLoopResult = await runPrObserver(obsCtx, {
        fetchPrSnapshot: () => ({
            number: 362,
            state: "OPEN",
            mergeStateStatus: "CLEAN",
            headRefName: "shjameel/broker-silent-server-throttling",
            headRefOid: "abc111",
            baseRefName: "dev",
        }),
        exec: () => "",
    });
    assert.equal(obsLoopResult.status, currentStatuses.needsOwnerDecision);
    assert.equal(obsPauses.length, 1);
    assert.ok(computeRepairIdentity({ observation: repeatObs, snapshot: { headRefOid: "abc111" }, worktreeSnap: "" }));

    // 4. ADO PR ?path= design doc URL parsing & authenticator target inference
    const parsedAdo = parseAdoDesignDocUrl(
        "https://dev.azure.com/IdentityDivision/DevEx/_git/AuthLibrariesApiReview/pullrequest/28487?path=/%5BAndroid%5D%20Backup%20%26%20Restore%20(v2)/Expanded%20Entra%20Guided%20Restore/expanded-entra-guided-restore-design.v2.md",
    );
    assert.equal(parsedAdo?.org, "IdentityDivision");
    assert.equal(parsedAdo?.project, "DevEx");
    assert.equal(parsedAdo?.repo, "AuthLibrariesApiReview");
    assert.equal(parsedAdo?.prId, 28487);
    assert.equal(
        parsedAdo?.itemPath,
        "/[Android] Backup & Restore (v2)/Expanded Entra Guided Restore/expanded-entra-guided-restore-design.v2.md",
    );
    const resolvedFromUrl = resolveInputSources(
        {
            designDocPath:
                "https://dev.azure.com/IdentityDivision/DevEx/_git/AuthLibrariesApiReview/pullrequest/28487?path=/%5BAndroid%5D%20Backup%20%26%20Restore%20(v2)/Expanded%20Entra%20Guided%20Restore/expanded-entra-guided-restore-design.v2.md",
        },
        {
            linkSubrepos: false,
            fetchDesignDoc: () =>
                "# [Android] Expanded Entra Guided Restore\n\n**Feature:** [3652306](https://identitydivision.visualstudio.com/Engineering/_workitems/edit/3652306)\n\n| Authenticator app | Entry routing |\nNo MSAL, Common, Broker, ADAL, OneAuth, or 1ES-Pipelines change is proposed.",
        },
    );
    const normalizedAuthAppTask = normalizeTask(resolvedFromUrl);
    assert.equal(normalizedAuthAppTask.inputMode, "design_doc");
    assert.equal(normalizedAuthAppTask.workItemId, 3652306);
    assert.equal(normalizedAuthAppTask.targets[0].repository, "authenticator");
    assert.equal(normalizedAuthAppTask.targets[0].baseBranch, "working");

    // 5. pr-observer automatically polls while CI is queued/in-progress without pausing or burning subagents
    const queuedSnapshot = {
        number: 17764690,
        state: "active",
        mergeStateStatus: "succeeded",
        headRefName: "users/shjameel/expanded-entra-guided-restore-3652306",
        headRefOid: "f13c4ef24",
        baseRefName: "working",
        statusCheckRollup: [
            { state: null, description: "Coverage status check queued for Android Authenticator PR Checks" },
            { state: null, description: "Ownership Enforcer: Missing Approvals" },
            { state: "succeeded", description: "Regional Approval Policy - Passed" },
        ],
        prBuilds: [
            {
                id: 188765080,
                definition: "Android Authenticator PR Checks",
                status: "inProgress",
                result: null,
                failedTasks: [],
            },
        ],
        activeReviewThreads: [],
    };
    const failedDetektSnapshot = {
        ...queuedSnapshot,
        prBuilds: [
            {
                id: 188765080,
                definition: "Android Authenticator PR Checks",
                status: "inProgress",
                result: null,
                failedTasks: [
                    {
                        name: "gradlew detektCheck",
                        issues: ["Error: gradlew failed with exit code 1"],
                        excerpt: ["EntraAddAccountViewModel.kt:298:9: The function createOperationContexts is too long (60). [LongMethod]"],
                    },
                ],
            },
        ],
    };
    assert.equal(isSnapshotWaitingForCiOnly(queuedSnapshot), true);
    assert.equal(isSnapshotWaitingForCiOnly(failedDetektSnapshot), false);

    let snapshotPollCount = 0;
    let sleepCalls = 0;
    const pollPaused = [];
    const pollCtx = context([]);
    pollCtx.pause = async (key) => {
        pollPaused.push(key);
    };
    pollCtx.args = {
        prUrl: "https://msazure.visualstudio.com/DefaultCollection/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/17764690",
        options: {
            ciPollIntervalMs: 0,
            maxCiPollAttempts: 12,
        },
    };
    const greenSnapshot = {
        ...queuedSnapshot,
        statusCheckRollup: [{ state: "succeeded", description: "Coverage status check succeeded" }],
        prBuilds: [{ id: 188765080, definition: "Android Authenticator PR Checks", status: "completed", result: "succeeded", failedTasks: [] }],
    };
    assert.equal(isSnapshotReadyForHumanMerge(queuedSnapshot), false);
    assert.equal(isSnapshotReadyForHumanMerge(failedDetektSnapshot), false);
    assert.equal(isSnapshotReadyForHumanMerge(greenSnapshot), true);

    const pollResult = await runPrObserver(pollCtx, {
        fetchPrSnapshot: () => {
            snapshotPollCount++;
            if (snapshotPollCount < 10) return queuedSnapshot;
            return greenSnapshot;
        },
        sleep: async () => {
            sleepCalls++;
        },
        exec: () => "",
    });
    assert.equal(pollResult.status, currentStatuses.readyForHumanMerge);
    assert.equal(snapshotPollCount, 10);
    assert.equal(sleepCalls, 9);
    assert.equal(pollPaused.length, 0);
    assert.equal(pollCtx.calls.length, 0);

    // 6. Protected CI pipeline & static-analysis config files are blocked and auto-reverted on feature PRs
    assert.equal(isProtectedPipelineOrQualityPath(".pipelines/AndroidPR.yml"), true);
    assert.equal(isProtectedPipelineOrQualityPath("PhoneFactor/code_quality_tools/configs/detekt.yml"), true);
    assert.equal(isProtectedPipelineOrQualityPath("PhoneFactor/app/src/main/java/Foo.kt"), false);
    assert.equal(isPipelineModificationAuthorized(normalizedAuthAppTask, normalizedAuthAppTask.targets[0]), false);

    const unauthorizedImpl = implementation();
    unauthorizedImpl.targets[0].files.push({
        path: ".pipelines/AndroidPR.yml",
        action: "modify",
        content: "steps: []\n",
        summary: "Weaken checkstyle publish condition",
    });
    const pipelineErrors = validateImplementation(unauthorizedImpl, task());
    assert.ok(pipelineErrors.some((e) => e.includes("modified protected CI pipeline or static-analysis config (.pipelines/AndroidPR.yml)")));

    const tempProtectRoot = mkdtempSync(path.join(os.tmpdir(), "code-feature-protect-"));
    try {
        mkdirSync(path.join(tempProtectRoot, ".git"), { recursive: true });
        const checkoutCalls = [];
        const reverted = revertUnauthorizedProtectedFiles(tempProtectRoot, {
            allowPipelineEdits: false,
            exec: (cmd, args) => {
                if (args.includes("status")) {
                    return " M .pipelines/AndroidPR.yml\n M PhoneFactor/app/src/main/java/Foo.kt";
                }
                if (args.includes("checkout")) {
                    checkoutCalls.push(args);
                }
                return "";
            },
        });
        assert.deepEqual(reverted, [".pipelines/AndroidPR.yml"]);
        assert.equal(checkoutCalls.length, 1);
    } finally {
        rmSync(tempProtectRoot, { recursive: true, force: true });
    }

    // 7. Natural prompt with both a PBI URL and a Design Doc URL scopes to the PBI while retaining design doc context
    const naturalResolved = resolveInputSources(
        {
            prompt:
                "Implement https://dev.azure.com/IdentityDivision/Engineering/_workitems/edit/3804404 using this design doc for additional context: https://dev.azure.com/IdentityDivision/DevEx/_git/AuthLibrariesApiReview/pullrequest/28487?path=/%5BAndroid%5D%20Backup%20%26%20Restore%20(v2)/Expanded%20Entra%20Guided%20Restore/expanded-entra-guided-restore-design.v2.md",
        },
        {
            linkSubrepos: false,
            fetchWorkItem: (id) => ({
                id,
                fields: {
                    "System.AreaPath": "Engineering\\Auth Client\\Android Authenticator App",
                    "System.Title": "[Entra Guided Restore] Make guided navigation marker-aware and lifecycle-safe",
                    "System.Description":
                        "<p>PBI-1 of Feature 3804403. Repository: AD-MFA-phonefactor-phoneApp-android; base working.</p><ul><li>Add required Boolean hadPasskeyOnOldDevice to GuidedRestoreActivity.newIntent.</li></ul>",
                },
                relations: [
                    {
                        rel: "System.LinkTypes.Hierarchy-Reverse",
                        url: "https://identitydivision.visualstudio.com/_apis/wit/workItems/3804403",
                    },
                ],
            }),
            fetchDesignDoc: () =>
                "# [Android] Expanded Entra Guided Restore\n\n**Feature:** [3652306](https://identitydivision.visualstudio.com/Engineering/_workitems/edit/3652306)\n\nFull multi-PBI design doc context.",
        },
    );
    const naturalTask = normalizeTask(naturalResolved);
    assert.equal(naturalTask.inputMode, "pbi");
    assert.equal(naturalTask.workItemId, 3804404);
    assert.equal(naturalTask.title, "[Entra Guided Restore] Make guided navigation marker-aware and lifecycle-safe");
    assert.equal(naturalTask.targets.length, 1);
    assert.equal(naturalTask.targets[0].repository, "authenticator");
    assert.equal(naturalTask.targets[0].baseBranch, "working");
    assert.equal(naturalTask.targets[0].workItemId, 3804404);
    assert.ok(naturalTask.designSummary.includes("SCOPED PBI IMPLEMENTATION TARGET"));
    assert.ok(naturalTask.designSummary.includes("SUPPORTING DESIGN DOCUMENT CONTEXT"));

    // 8. Natural prompt with "PBI 3804404" and a workflow PR link containing "Fixes AB#3805593" binds 3804404 and ignores PR link AB#
    const managerPrompt =
        "ok then implement the PBI 3804404 using the coding and PR dynamic workflow here [Add guarded Android coding and PR dynamic workflow, Fixes AB#3805593 by shahzaibj · Pull Request #482 · AzureAD/android-complete](https://github.com/AzureAD/android-complete/pull/482)";
    assert.deepEqual(extractWorkItemIdsFromText(managerPrompt), [3804404]);
    const managerResolved = resolveInputSources(
        { prompt: managerPrompt },
        {
            linkSubrepos: false,
            fetchWorkItem: (id) => ({
                id,
                fields: {
                    "System.AreaPath": "Engineering\\Auth Client\\Android Authenticator App",
                    "System.Title": "[Entra Guided Restore] Make guided navigation marker-aware and lifecycle-safe",
                    "System.Description":
                        "<p>PBI-1 of Feature 3804403. Repository: AD-MFA-phonefactor-phoneApp-android; base working.</p><ul><li>Add required Boolean hadPasskeyOnOldDevice to GuidedRestoreActivity.newIntent.</li></ul>",
                },
                relations: [],
            }),
        },
    );
    const managerTask = normalizeTask(managerResolved);
    assert.equal(managerTask.inputMode, "pbi");
    assert.equal(managerTask.workItemId, 3804404);
    assert.equal(managerTask.targets[0].workItemId, 3804404);
    assert.equal(managerTask.targets[0].repository, "authenticator");

    // 9. buildInspectedFilesContext pre-loads cited file excerpts with 1-based line numbers for code-builder
    const tempContextRoot = mkdtempSync(path.join(os.tmpdir(), "code-feature-context-"));
    try {
        const authFileDir = path.join(tempContextRoot, "authenticator", "PhoneFactor", "app", "src", "main");
        const commonNestedDir = path.join(tempContextRoot, "common", "common", "src", "main");
        mkdirSync(authFileDir, { recursive: true });
        mkdirSync(commonNestedDir, { recursive: true });
        writeFileSync(
            path.join(authFileDir, "GuidedRestoreActivity.kt"),
            ["package com.microsoft.authenticator", "", "class GuidedRestoreActivity {", "    fun newIntent() = Unit", "}"].join("\n"),
            "utf8",
        );
        writeFileSync(
            path.join(commonNestedDir, "CommonExample.kt"),
            ["package com.microsoft.identity.common", "class CommonExample"].join("\n"),
            "utf8",
        );
        const preloaded = buildInspectedFilesContext(tempContextRoot, managerTask, {
            references: [
                {
                    id: "E1",
                    repository: "authenticator",
                    revision: "HEAD",
                    path: "authenticator/PhoneFactor/app/src/main/GuidedRestoreActivity.kt:L1-L5",
                    locator: "PhoneFactor/app/src/main/GuidedRestoreActivity.kt:L1-L5 — add hadPasskeyOnOldDevice param",
                },
                {
                    id: "E2",
                    repository: "common",
                    revision: "HEAD",
                    path: "common/src/main/CommonExample.kt:L1-L2",
                    locator: "common/src/main/CommonExample.kt:L1-L2 — verify cross-repo reference and module-prefixed path",
                },
            ],
        });
        assert.equal(preloaded.length, 2);
        assert.equal(preloaded[0].repository, "authenticator");
        assert.equal(preloaded[0].path, "PhoneFactor/app/src/main/GuidedRestoreActivity.kt");
        assert.ok(preloaded[0].excerpt.includes("4:     fun newIntent() = Unit"));
        assert.equal(preloaded[1].repository, "common");
        assert.equal(preloaded[1].path, "common/src/main/CommonExample.kt");
        assert.ok(preloaded[1].excerpt.includes("2: class CommonExample"));
    } finally {
        rmSync(tempContextRoot, { recursive: true, force: true });
    }

    // 10. Reviews, top-level comments, uppercase FAILURE status contexts, and verified prChangedFiles
    assert.equal(
        isSnapshotReadyForHumanMerge({
            ...greenSnapshot,
            reviews: [{ author: { login: "reviewer1" }, state: "CHANGES_REQUESTED", body: "Please update error handling." }],
        }),
        false,
    );
    assert.equal(
        isSnapshotReadyForHumanMerge({
            ...greenSnapshot,
            reviews: [
                { author: { login: "reviewer1" }, state: "CHANGES_REQUESTED", body: "Please update error handling." },
                { author: { login: "reviewer1" }, state: "COMMENTED", body: "One more nit before approval." },
                { author: { login: "reviewer1" }, state: "APPROVED", body: "LGTM!" },
            ],
        }),
        true,
    );
    assert.equal(
        isSnapshotReadyForHumanMerge({
            ...greenSnapshot,
            comments: [{ author: { login: "reviewer1" }, body: "Can we also cover the null case?" }],
        }),
        false,
    );
    assert.equal(
        hasActionableReviewOrCommentFeedback({
            comments: [{ author: { login: "github-actions" }, body: "<!-- code: lcc-200 -->" }],
            reviews: [{ author: { login: "copilot-pull-request-reviewer" }, state: "COMMENTED", body: "<!-- ccr-overview-v2 -->" }],
        }),
        false,
    );
    assert.equal(
        isSnapshotWaitingForCiOnly({
            ...queuedSnapshot,
            statusCheckRollup: [
                { state: "FAILURE", description: "StatusContext check failed" },
                { state: "PENDING", description: "Another check running" },
            ],
        }),
        false,
    );
    assert.deepEqual(
        listPrChangedFiles("", { files: [{ path: "/PhoneFactor/app/Foo.kt" }] }),
        ["PhoneFactor/app/Foo.kt"],
    );
    assert.equal(listPrChangedFiles("", { baseRefName: "dev" }), null);

    // 11. Windows Path/PATH normalization, cmd.exe resolution, lint deferral, and on-disk git diff rendering
    const mixedCaseEnv = buildNormalizedProcessEnv(
        {
            SystemRoot: "C:\\Windows",
            Path: "C:\\Program Files\\Git\\cmd;C:\\Windows\\System32",
            GH_TOKEN: "secret-gh-token",
            ENV_VSTS_MVN_CRED_ACCESSTOKEN: "secret-vsts-token",
        },
        { JAVA_HOME: "C:\\Program Files\\Android\\Android Studio\\jbr" },
        {
            stripKeys: ["GH_TOKEN", "ENV_VSTS_MVN_CRED_ACCESSTOKEN"],
            prependPathDirs: ["C:\\Program Files\\Android\\Android Studio\\jbr\\bin"],
            includeStandardWindowsToolDirs: false,
        },
    );
    assert.equal(mixedCaseEnv.Path, undefined);
    assert.equal(mixedCaseEnv.GH_TOKEN, undefined);
    assert.equal(mixedCaseEnv.ENV_VSTS_MVN_CRED_ACCESSTOKEN, undefined);
    assert.ok(mixedCaseEnv.PATH.includes("C:\\Program Files\\Android\\Android Studio\\jbr\\bin"));
    assert.ok(mixedCaseEnv.PATH.includes("C:\\Program Files\\Git\\cmd"));
    assert.ok(resolveWindowsCmdExecutable({ SystemRoot: "..\\relative" }).toLowerCase().endsWith("cmd.exe"));

    const lintCombined = parseAllowedGradleVerificationCommand(
        ".\\gradlew.bat :app:detektCheck :app:lintProductionDebug -x lint",
    );
    assert.deepEqual(lintCombined?.args, [":app:detektCheck", "-x", "lint"]);
    const lintOnly = parseAllowedGradleVerificationCommand(".\\gradlew.bat :app:lintProductionDebug");
    assert.equal(lintOnly?.deferredToCi, true);

    const normalizedEv = normalizeEvidenceResponse(
        {
            verdict: "ready",
            summary: "Ready",
            repository: "authenticator",
            baseBranch: "working",
            workItemId: 3804404,
            requirements: ["R1: Add marker"],
            verificationCommands: [
                "From the isolated authenticator checkout: git rev-parse HEAD; git status --short",
                "From authenticator/PhoneFactor: .\\gradlew.bat :app:compileProductionDebugKotlin",
            ],
            questions: [],
            evidence: ["GuidedRestoreActivity.kt:L1-L20"],
        },
        managerTask,
    );
    assert.equal(normalizedEv.extractedSpec.targets[0].verificationCommands.length, 1);
    assert.ok(normalizedEv.extractedSpec.targets[0].verificationCommands[0].includes("compileProductionDebugKotlin"));

    const slimRev = normalizeReviewResponse(
        {
            verdict: "pass",
            summary: "All good",
            evidence: ["A".repeat(2000), "B".repeat(2000)],
            findings: [],
        },
        managerTask,
    );
    assert.ok(slimRev.acceptanceCriteria[0].evidence.length < 100);

    const tempDiffRoot = mkdtempSync(path.join(os.tmpdir(), "code-feature-diff-"));
    try {
        mkdirSync(path.join(tempDiffRoot, ".git"), { recursive: true });
        writeFileSync(path.join(tempDiffRoot, "Foo.kt"), "package test\r\nclass Foo\r\n", "utf8");
        const backups = new Map();
        const files = [{ path: "Foo.kt", action: "modify", summary: "Updated Foo" }];
        applyTargetFiles(tempDiffRoot, files, backups);
        assert.equal(files[0].content, undefined);
        assert.equal(readFileSync(path.join(tempDiffRoot, "Foo.kt"), "utf8"), "package test\nclass Foo\n");
        const rendered = renderUnifiedDiff(backups, files, {
            repoRoot: tempDiffRoot,
            exec: (cmd, args) => {
                if (cmd === "git" && args.includes("diff")) return "diff --git a/Foo.kt b/Foo.kt\n+class Foo";
                return "";
            },
        });
        assert.equal(rendered, "diff --git a/Foo.kt b/Foo.kt\n+class Foo");
        const restoreCalls = [];
        restoreTargetFiles(tempDiffRoot, backups, {
            exec: (cmd, args) => {
                restoreCalls.push({ cmd, args });
                return "";
            },
        });
        assert.equal(restoreCalls.length, 1);
        assert.deepEqual(restoreCalls[0].args, ["checkout", "HEAD", "--", "Foo.kt"]);

        // Pre-builder dirty file baseline preserves human edits on rollback instead of resetting to HEAD
        writeFileSync(path.join(tempDiffRoot, "Dirty.kt"), "package test\n// human edit\n", "utf8");
        const dirtyBackups = new Map();
        capturePreBuilderBaselineBackups(tempDiffRoot, dirtyBackups, {
            exec: () => " M Dirty.kt",
        });
        writeFileSync(path.join(tempDiffRoot, "Dirty.kt"), "package test\n// builder overwrite\n", "utf8");
        applyTargetFiles(
            tempDiffRoot,
            [{ path: "Dirty.kt", action: "modify", summary: "Builder modified Dirty.kt" }],
            dirtyBackups,
        );
        restoreTargetFiles(tempDiffRoot, dirtyBackups, {
            exec: () => {
                throw new Error("Should restore from captured bytes, not git checkout HEAD");
            },
        });
        assert.equal(readFileSync(path.join(tempDiffRoot, "Dirty.kt"), "utf8"), "package test\n// human edit\n");

        const keyringEnv = buildGitHubKeyringEnv({
            SystemRoot: "C:\\Windows",
            Path: "C:\\Program Files\\Git\\cmd",
            GH_TOKEN: "ambient-emu-token",
            GITHUB_TOKEN: "ambient-gh-token",
            GH_ENTERPRISE_TOKEN: "ambient-ghe-token",
            GITHUB_ENTERPRISE_TOKEN: "ambient-ghe2-token",
            GH_HOST: "github.com",
        });
        assert.equal(keyringEnv.GH_TOKEN, undefined);
        assert.equal(keyringEnv.GITHUB_TOKEN, undefined);
        assert.equal(keyringEnv.GH_ENTERPRISE_TOKEN, undefined);
        assert.equal(keyringEnv.GITHUB_ENTERPRISE_TOKEN, undefined);
        assert.equal(keyringEnv.GH_HOST, undefined);
        assert.deepEqual(buildGitHubTokenOverrides("msft.ghe.com", "ghe-tok"), {
            GH_HOST: "msft.ghe.com",
            GH_TOKEN: "ghe-tok",
            GITHUB_TOKEN: "ghe-tok",
            GH_ENTERPRISE_TOKEN: "ghe-tok",
            GITHUB_ENTERPRISE_TOKEN: "ghe-tok",
        });
        assert.deepEqual(buildGitHubTokenOverrides("github.com", "gh-tok"), {
            GH_HOST: "github.com",
            GH_TOKEN: "gh-tok",
            GITHUB_TOKEN: "gh-tok",
            GH_ENTERPRISE_TOKEN: undefined,
            GITHUB_ENTERPRISE_TOKEN: undefined,
        });
    } finally {
        rmSync(tempDiffRoot, { recursive: true, force: true });
    }

    // 12. Stage 0 prerequisite check + interactive human recovery + XML build receipts + in-process Kotlin flag
    const inProcessCmd = parseAllowedGradleVerificationCommand(
        ".\\gradlew.bat :app:compileProductionDebugKotlin -Pkotlin.compiler.execution.strategy=in-process --no-daemon",
    );
    assert.deepEqual(inProcessCmd?.args, [
        ":app:compileProductionDebugKotlin",
        "-Pkotlin.compiler.execution.strategy=in-process",
        "--no-daemon",
    ]);
    assert.equal(
        isDefinitiveCodeOrTestFailure(
            "> Task :app:compileProductionDebugKotlin FAILED\nCaused by: java.net.UnknownHostException: msazure.pkgs.visualstudio.com",
        ),
        false,
    );
    assert.equal(
        isDefinitiveCodeOrTestFailure(
            "> Task :app:compileProductionDebugKotlin FAILED\nUnresolved reference: FooBar\n> Task :other:compile FAILED\nCaused by: java.net.UnknownHostException: msazure.pkgs.visualstudio.com",
        ),
        true,
    );
    assert.equal(
        isInfrastructureGateFailure(
            "FAILURE: Build failed with an exception. > A problem occurred starting process 'command 'git''",
        ),
        true,
    );
    assert.equal(isInfrastructureGateFailure("Unresolved reference: FooBar"), false);

    const tempPrereqRoot = mkdtempSync(path.join(os.tmpdir(), "code-feature-prereq-"));
    try {
        const pfDir = path.join(tempPrereqRoot, "authenticator", "PhoneFactor");
        const fakeJdk21 = path.join(tempPrereqRoot, "jdk-21");
        const fakeJdk21Bin = path.join(fakeJdk21, "bin");
        const fakeSdk = path.join(tempPrereqRoot, "android-sdk");
        const xmlDir = path.join(pfDir, "app", "build", "test-results", "testProductionDebugUnitTest");
        mkdirSync(pfDir, { recursive: true });
        mkdirSync(fakeJdk21Bin, { recursive: true });
        mkdirSync(fakeSdk, { recursive: true });
        mkdirSync(xmlDir, { recursive: true });
        writeFileSync(path.join(pfDir, "gradlew.bat"), "@echo off\r\n", "utf8");
        writeFileSync(path.join(pfDir, "local.properties"), "ndk.dir=/opt/android-ndk\nsdk.dir=/nonexistent/stale/sdk\n", "utf8");
        writeFileSync(path.join(fakeJdk21, "release"), 'JAVA_VERSION="21.0.4"\n', "utf8");
        writeFileSync(path.join(fakeJdk21Bin, process.platform === "win32" ? "java.exe" : "java"), "", "utf8");
        writeFileSync(path.join(fakeJdk21Bin, process.platform === "win32" ? "javac.exe" : "javac"), "", "utf8");
        writeFileSync(
            path.join(xmlDir, "TEST-EntraRestoreEntryPointCoordinatorTest.xml"),
            '<testsuite name="EntraRestoreEntryPointCoordinatorTest" tests="13" failures="0" errors="0"/>',
            "utf8",
        );

        const receipt = collectBuildReceiptOnDisk(path.join(tempPrereqRoot, "authenticator"), {
            javaHome: fakeJdk21,
            exec: () => "clean",
        });
        assert.equal(receipt.verified, true);
        assert.equal(receipt.testsRun, 13);
        assert.equal(receipt.testsFailed, 0);

        const testEnv = { JAVA_HOME: "", PATH: fakeJdk21Bin, ANDROID_HOME: "/nonexistent/android/home", ANDROID_SDK_ROOT: "" };
        let azLoggedIn = false;
        const prereqFail = verifyWorkflowPrerequisites({
            workspaceRoot: tempPrereqRoot,
            targets: managerTask.targets,
            createPullRequests: true,
            env: testEnv,
            exec: (cmd) => {
                if (cmd === "git") return "git version 2.47.0";
                if (cmd === "az") {
                    if (!azLoggedIn) throw new Error("Please run 'az login'");
                    return "valid-ado-token";
                }
                return "";
            },
        });
        assert.equal(prereqFail.ok, false);
        assert.ok(!prereqFail.questions.some((q) => q.includes("JDK 21")));
        assert.ok(prereqFail.questions.some((q) => q.includes("Android SDK")));
        assert.ok(prereqFail.questions.some((q) => q.includes("az login")));

        applyPrerequisiteAnswers(
            [
                { question: prereqFail.questions.find((q) => q.includes("Android SDK")), answer: fakeSdk },
                { question: prereqFail.questions.find((q) => q.includes("az login")), answer: "ready" },
            ],
            { workspaceRoot: tempPrereqRoot, targets: managerTask.targets, env: testEnv },
        );
        azLoggedIn = true;
        const updatedLocalProps = readFileSync(path.join(pfDir, "local.properties"), "utf8");
        assert.ok(updatedLocalProps.includes("ndk.dir=/opt/android-ndk"));

        const prereqPass = verifyWorkflowPrerequisites({
            workspaceRoot: tempPrereqRoot,
            targets: managerTask.targets,
            createPullRequests: true,
            env: testEnv,
            exec: (cmd) => {
                if (cmd === "git") return "git version 2.47.0";
                if (cmd === "az") return "valid-ado-token";
                return "";
            },
        });
        assert.equal(prereqPass.ok, true);
        const preflightAfter = runTargetEnvironmentPreflight(tempPrereqRoot, managerTask.targets[0], testEnv);
        assert.equal(preflightAfter.sdkConfigured, true);
        assert.equal(preflightAfter.javaMajorVersion, 21);

        // 13. Fail-forward / short-circuit-to-CI when local Gradle times out or hits non-code errors
        assert.equal(isDefinitiveCodeOrTestFailure("> Task :app:compileProductionDebugKotlin FAILED\nUnresolved reference: foo"), true);
        assert.equal(isDefinitiveCodeOrTestFailure("Command failed: spawnSync cmd.exe ETIMEDOUT"), false);
        assert.equal(
            isBuilderShortCircuitedToCi({
                verdict: "repair",
                summary: "The bounded retry was stopped approaching 12 minutes; compilation pending CI.",
                testPlan: "Local Gradle verification was short-circuited to CI.",
                evidence: [],
            }),
            true,
        );

        let timeoutGateCalls = 0;
        const scImpl = implementation();
        const scGate = runLocalVerificationGate({
            repoRoot: path.join(tempPrereqRoot, "authenticator"),
            target: {
                id: "pbi-3804404",
                repository: "authenticator",
                verificationCommands: [
                    ".\\gradlew.bat :app:compileProductionDebugKotlin",
                    ".\\gradlew.bat :app:testProductionDebugUnitTest --tests *CoordinatorTest",
                ],
            },
            targetImpl: scImpl.targets[0],
            implementation: scImpl,
            exec: () => {
                timeoutGateCalls++;
                throw new Error("Command failed: spawnSync cmd.exe ETIMEDOUT");
            },
        });
        assert.equal(timeoutGateCalls, 1);
        assert.deepEqual(scGate.errors, []);
        assert.equal(scGate.deferredNotes.length, 1);
        assert.ok(scGate.deferredNotes[0].includes("short-circuited to CI"));
    } finally {
        rmSync(tempPrereqRoot, { recursive: true, force: true });
    }
});

test("Detekt weighted-issues summaries remain blocking, including mixed infrastructure failures", () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "code-feature-detekt-"));
    try {
        for (const diagnostic of [
            "Analysis failed with 1 weighted issues.",
            "Analysis failed with 12 weighted issues.\nCaused by: java.net.UnknownHostException: feed.invalid",
        ]) {
            const gate = runLocalVerificationGate({
                repoRoot: root,
                target: { id: "common", verificationCommands: ["./gradlew :common4j:detekt"] },
                exec: () => { throw new Error(diagnostic); },
            });
            assert.equal(gate.errors.length, 1);
            assert.equal(gate.outcomes.failed.length, 1);
            assert.deepEqual(gate.deferredNotes, []);
        }
        assert.equal(isDefinitiveCodeOrTestFailure("Analysis completed with 0 weighted issues."), false);
    } finally {
        rmSync(root, { recursive: true, force: true });
    }
});

test("JDK prerequisites reject invalid explicit homes and accept supported PATH installations", () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "code-feature-jdk-"));
    try {
        const home = path.join(root, "jdk");
        const bin = path.join(home, "bin");
        mkdirSync(bin, { recursive: true });
        const target = { id: "auth", repository: "authenticator", localPath: "." };
        const env = { JAVA_HOME: home, PATH: "", ANDROID_HOME: "", ANDROID_SDK_ROOT: "" };
        const check = () => verifyWorkflowPrerequisites({
            workspaceRoot: root, targets: [target], env,
            exec: () => "fixture-result",
        });
        assert.equal(resolveTargetJavaHome(target, env), "");
        assert.ok(check().questions.some((q) => q.includes("requires JDK 21")));
        writeFileSync(path.join(home, "release"), 'JAVA_VERSION="21.0.4"\n');
        assert.equal(resolveTargetJavaHome(target, env), "");
        for (const tool of ["java", "javac"]) {
            writeFileSync(path.join(bin, process.platform === "win32" ? `${tool}.exe` : tool), "");
        }
        assert.equal(resolveTargetJavaHome(target, env), home);
        assert.ok(!check().questions.some((q) => q.includes("requires JDK 21")));
        assert.equal(resolveTargetJavaHome(target, { ...env, JAVA_HOME: "", PATH: bin }), home);
        for (const version of ["17.0.1", "25.0.1", "invalid"]) {
            writeFileSync(path.join(home, "release"), `JAVA_VERSION="${version}"\n`);
            assert.equal(resolveTargetJavaHome(target, env), "");
            assert.ok(check().questions.some((q) => q.includes("requires JDK 21")));
        }
    } finally {
        rmSync(root, { recursive: true, force: true });
    }
});

test("JDK recovery reports the configured home and uses the approved alternative for the run", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "code-feature-jdk-recovery-"));
    try {
        const oldJdk = path.join(root, "jdk8");
        const newJdk = path.join(root, "jdk21");
        const sdk = path.join(root, "sdk");
        const repo = path.join(root, "common");
        for (const [home, version] of [[oldJdk, "1.8.0"], [newJdk, "21.0.4"]]) {
            mkdirSync(path.join(home, "bin"), { recursive: true });
            writeFileSync(path.join(home, "release"), `JAVA_VERSION="${version}"\n`);
            for (const tool of ["java", "javac"]) {
                writeFileSync(path.join(home, "bin", process.platform === "win32" ? `${tool}.exe` : tool), "");
            }
        }
        mkdirSync(sdk);
        mkdirSync(repo);
        writeFileSync(path.join(repo, "gradlew.bat"), "");
        const env = { ...process.env, JAVA_HOME: oldJdk, PATH: path.join(newJdk, "bin"), ANDROID_HOME: sdk };
        const target = { repository: "common", localPath: "common", verificationCommands: ["./gradlew :common4j:test"] };
        const exec = () => "ok";
        const failed = verifyWorkflowPrerequisites({ workspaceRoot: root, targets: [target], env, exec });
        const question = failed.questions.find((item) => item.includes("JDK"));
        assert.ok(question.includes(oldJdk));
        assert.match(question, /JDK 8/);
        assert.ok(question.includes(newJdk));
        assert.ok(!question.includes("JAVA_HOME: unset"));

        const unchanged = { ...env };
        applyPrerequisiteAnswers([{ question, answer: path.join(root, "missing") }], {
            workspaceRoot: root, targets: [target], env: unchanged,
        });
        assert.equal(unchanged.JAVA_HOME, oldJdk);
        assert.equal(verifyWorkflowPrerequisites({ workspaceRoot: root, targets: [target], env: unchanged, exec }).ok, false);
        applyPrerequisiteAnswers([{ question: "Repository 'common' requires JDK 17 or 21.", answer: "yes" }], {
            workspaceRoot: root, targets: [target], env: unchanged,
        });
        assert.equal(unchanged.JAVA_HOME, oldJdk);

        const originalHostHome = process.env.JAVA_HOME;
        const runTask = task();
        runTask.targets[0].verificationCommands = target.verificationCommands;
        const ctx = context([evidence(), implementation(), review()], runTask, {
            workspaceRoot: root, verifyPrerequisites: true, runLocalVerification: true, javaHome: oldJdk,
        });
        let capturedGateEnv;
        const result = await runCodeFeature(ctx, {
            environment: env,
            askUser: async (prompt) => {
                assert.ok(prompt.includes(newJdk));
                return "yes";
            },
            exec: (command, _args, options) => {
                if (/gradlew/i.test(command)) capturedGateEnv = options.env;
                return "ok";
            },
        });
        assert.equal(result.recommendation, "GO to PR Review");
        assert.ok(ctx.calls.find((call) => call.options.agent === BUILDER_AGENT).prompt.includes(newJdk));
        assert.equal(capturedGateEnv.JAVA_HOME, newJdk);
        assert.equal(env.JAVA_HOME, oldJdk);
        assert.equal(process.env.JAVA_HOME, originalHostHome);

        const manual = { ...env };
        applyPrerequisiteAnswers([{ question, answer: newJdk }], {
            workspaceRoot: root, targets: [target], env: manual,
        });
        assert.equal(manual.JAVA_HOME, newJdk);
        rmSync(path.join(newJdk, "bin", process.platform === "win32" ? "javac.exe" : "javac"));
        const disappeared = { ...env };
        applyPrerequisiteAnswers([{ question, answer: "yes" }], {
            workspaceRoot: root, targets: [target], env: disappeared,
        });
        assert.equal(disappeared.JAVA_HOME, oldJdk);
    } finally {
        rmSync(root, { recursive: true, force: true });
    }
});

function prerequisiteResumeFixture() {
    const root = mkdtempSync(path.join(os.tmpdir(), "code-feature-resume-"));
    const javaHome = path.join(root, "jdk21");
    const sdk = path.join(root, "sdk");
    mkdirSync(path.join(javaHome, "bin"), { recursive: true });
    writeFileSync(path.join(javaHome, "release"), 'JAVA_VERSION="21.0.4"\n');
    for (const tool of ["java", "javac"]) {
        writeFileSync(path.join(javaHome, "bin", process.platform === "win32" ? `${tool}.exe` : tool), "");
    }
    mkdirSync(sdk);
    mkdirSync(path.join(root, "common"));
    writeFileSync(path.join(root, "common", "gradlew.bat"), "");
    const env = { ...process.env, JAVA_HOME: path.join(root, "missing-jdk"), ANDROID_HOME: sdk };
    const journal = new Map();
    const checkpoints = new Set();
    const resumedTask = task();
    resumedTask.targets[0].verificationCommands = ["./gradlew :common4j:test"];
    const contexts = [];
    const makeContext = (results) => {
        const ctx = context(results, resumedTask, {
            workspaceRoot: root, verifyPrerequisites: true, runLocalVerification: true,
            createPullRequests: false, allowLocalOnly: true, javaHome: env.JAVA_HOME,
        });
        ctx.runId = "fixture-resume";
        ctx.session = { ui: { elicitation: async () => ({ action: "cancel" }) } };
        ctx.step = async (key, producer, options) => {
            if (options?.volatile) return producer();
            if (!journal.has(key)) journal.set(key, await producer());
            return journal.get(key);
        };
        ctx.pause = async (key) => {
            if (checkpoints.has(key)) return;
            checkpoints.add(key);
            throw Object.assign(new Error("Fixture durable checkpoint"), { name: "AbortError" });
        };
        contexts.push(ctx);
        return ctx;
    };
    const gateEnvs = [];
    const dependencies = {
        environment: env,
        exec: (command, _args, options) => {
            if (/gradlew/i.test(command)) gateEnvs.push(options.env);
            return "ok";
        },
    };
    const writeRecovery = (value = { runId: "fixture-resume", javaHome }) => {
        const file = prerequisiteRecoveryPath(root, "fixture-resume");
        mkdirSync(path.dirname(file), { recursive: true });
        writeFileSync(file, JSON.stringify(value));
    };
    return { root, javaHome, env, journal, checkpoints, contexts, makeContext, dependencies, gateEnvs, writeRecovery };
}

test("async prerequisite validation uses the same policy and account selection as the synchronous helper", async () => {
    const f = prerequisiteResumeFixture();
    try {
        const common = { repository: "common", localPath: "common", hostname: "github.com" };
        const authapp = { repository: "authenticator", localPath: "common", hostname: "msazure.visualstudio.com" };
        const env = { ...f.env, JAVA_HOME: f.javaHome };
        for (const [targets, failure, javaHome] of [
            [[common], null, f.javaHome],
            [[authapp], null, f.javaHome],
            [[common, authapp], "az", f.javaHome],
            [[common], "gh", f.javaHome],
            [[common], null, "missing-jdk"],
        ]) {
            const calls = [];
            const exec = (command, args) => {
                calls.push([command, args]);
                if (command === failure) throw new Error("Fixture CLI authentication unavailable");
                return args.includes("status") ? "Logged in to github.com account fixture (keyring)" : "fixture-output";
            };
            const options = { workspaceRoot: f.root, targets, createPullRequests: true, env: { ...env, JAVA_HOME: javaHome } };
            const expected = verifyWorkflowPrerequisites({ ...options, exec });
            const expectedCalls = calls.splice(0);
            assert.deepEqual(await verifyWorkflowPrerequisitesAsync({ ...options, exec: async (...args) => exec(...args) }), expected);
            assert.deepEqual(calls, expectedCalls);
        }
    } finally { rmSync(f.root, { recursive: true, force: true }); }
});

test("the native asynchronous probe executor leaves the event loop responsive and preserves argument/environment boundaries", async () => {
    let completed = false;
    const output = executePrerequisiteProbe(process.execPath, [
        "-e", "setTimeout(() => process.stdout.write(JSON.stringify({arg:process.argv[1],env:process.env.WORKFLOW_PROBE})), 80)",
        "argument with spaces",
    ], { env: { ...process.env, WORKFLOW_PROBE: "run-scoped-fixture" } }).then((result) => { completed = true; return result; });
    await new Promise((resolve) => setImmediate(resolve));
    assert.equal(completed, false, "The extension can process SDK messages while the actual child process is running");
    assert.deepEqual(JSON.parse(await output), { arg: "argument with spaces", env: "run-scoped-fixture" });
    assert.equal(process.env.WORKFLOW_PROBE, undefined);
});

test("native asynchronous probes propagate nonzero exits and cancellation rather than reporting prerequisite success", async () => {
    await assert.rejects(executePrerequisiteProbe(process.execPath, ["-e", "process.exit(7)"]), (error) => error.code === 7);
    const controller = new AbortController();
    const execution = executePrerequisiteProbe(process.execPath, ["-e", "setTimeout(()=>{},1000)"], { signal: controller.signal });
    controller.abort();
    await assert.rejects(execution, { name: "AbortError" });
});

test("Windows async Azure CLI probes preserve argument boundaries and propagate the native exit status", { skip: process.platform !== "win32" }, async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "async-az-probe-"));
    try {
        const script = path.join(root, "fixture.cjs");
        writeFileSync(script, "if(process.argv[2]==='fixture-fail')process.exit(7);console.log(JSON.stringify(process.argv.slice(2)));");
        writeFileSync(path.join(root, "az.cmd"), `@echo off\r\n"${process.execPath}" "${script}" %*\r\n`);
        const env = buildNormalizedProcessEnv(process.env, {}, { prependPathDirs: [root] });
        const args = ["fixture", "value with spaces", "plain-value"];
        assert.deepEqual(JSON.parse(await executePrerequisiteProbe("az", args, { cwd: root, env })), args);
        await assert.rejects(executePrerequisiteProbe("az", ["fixture-fail"], { cwd: root, env }), (error) => error.code === 7);
    } finally { rmSync(root, { recursive: true, force: true }); }
});

test("a toolchain milestone reaches attached supervision while prerequisite CLI probes are still running", async () => {
    const f = prerequisiteResumeFixture();
    const controller = new AbortController();
    let release, entered;
    const blocked = new Promise((resolve) => { release = resolve; });
    const started = new Promise((resolve) => { entered = resolve; });
    let probeFinished = false;
    const ctx = f.makeContext([]);
    ctx.args.options.javaHome = f.javaHome;
    ctx.signal = controller.signal;
    const session = { workflow: {
        getRunDetail: () => new Promise((resolve) => setImmediate(() =>
            resolve({ workflowName: "code-feature", status: "running" }))),
        waitForRun: (_id, { signal }) => new Promise((_resolve, reject) =>
            signal.addEventListener("abort", () => reject(signal.reason), { once: true })),
    }};
    const supervision = createWorkflowSupervision(() => session);
    ctx.onMilestone = (receipt) => supervision.notifyMilestone(ctx.runId, receipt);
    const waiting = supervision.tool.handler({ runId: ctx.runId });
    const execution = runCodeFeature(ctx, {
        ...f.dependencies,
        execAsync: async () => {
            entered();
            await blocked;
            probeFinished = true;
            return "fixture-output";
        },
    });
    try {
        await started;
        const notice = await waiting;
        assert.equal(notice.kind, "milestone");
        assert.equal(notice.milestone.title, "Build toolchain selected");
        assert.equal(probeFinished, false, "Notification processing must not wait for credential probes to finish");
        assert.equal(ctx.calls.length, 0);
    } finally {
        controller.abort();
        release();
        await assert.rejects(execution, { name: "AbortError" });
        rmSync(f.root, { recursive: true, force: true });
    }
});

test("paused prerequisites recheck approved run-scoped recovery on a fresh attempt and replay without duplicate agents", async () => {
    const f = prerequisiteResumeFixture();
    const hostJavaHome = process.env.JAVA_HOME;
    try {
        const first = f.makeContext([]);
        first.session = { ui: { elicitation: async () => ({ action: "cancel" }) } };
        first.args.options.allowLocalOnly = true;
        await assert.rejects(runCodeFeature(first, f.dependencies), { name: "AbortError" });
        assert.equal(first.calls.length, 0);
        assert.equal(f.checkpoints.size, 1);
        assert.ok(first.logs.some((line) => line.includes(prerequisiteRecoveryPath(f.root, first.runId))));
        const input = humanInputRequestFromProgress(first.logs.map((text) => ({ kind: "log", text })));
        assert.ok(input.questions.some((question) => question.includes("JDK")));
        assert.equal(input.recoveryPath, prerequisiteRecoveryPath(f.root, first.runId));
        assert.equal(input.key, [...f.checkpoints][0]);

        f.writeRecovery();
        const resumed = f.makeContext([evidence(), implementation(), review()]);
        const result = await runCodeFeature(resumed, f.dependencies);
        assert.equal(result.recommendation, "GO to PR Review");
        assert.equal(resumed.calls.length, 3);
        assert.ok(resumed.calls.find((call) => call.options.agent === BUILDER_AGENT).prompt.includes(f.javaHome));
        assert.equal(f.gateEnvs.at(-1).JAVA_HOME, f.javaHome);
        assert.equal(f.env.JAVA_HOME.endsWith("missing-jdk"), true);
        assert.equal(process.env.JAVA_HOME, hostJavaHome);

        const replay = f.makeContext([]);
        assert.equal((await runCodeFeature(replay, f.dependencies)).recommendation, "GO to PR Review");
        assert.equal(replay.calls.length, 0);
    } finally {
        rmSync(f.root, { recursive: true, force: true });
    }
});

test("inline prerequisite approval survives a later durable pause without asking again", async () => {
    const f = prerequisiteResumeFixture();
    let questions = 0;
    try {
        const first = f.makeContext([evidence()]);
        const step = first.step;
        first.step = async (key, producer, options) => {
            if (key.endsWith("-build-0")) await first.pause("fixture-after-evidence");
            return step(key, producer, options);
        };
        const dependencies = {
            ...f.dependencies,
            askUser: async () => { questions++; return f.javaHome; },
        };
        await assert.rejects(runCodeFeature(first, dependencies), { name: "AbortError" });
        const resumed = f.makeContext([implementation(), review()]);
        assert.equal((await runCodeFeature(resumed, dependencies)).recommendation, "GO to PR Review");
        assert.equal(questions, 1);
        assert.equal(resumed.calls.length, 2);
        assert.equal(f.gateEnvs.at(-1).JAVA_HOME, f.javaHome);
    } finally {
        rmSync(f.root, { recursive: true, force: true });
    }
});

test("preapproved run-scoped JDK supports unattended runs without changing host JAVA_HOME", async () => {
    const f = prerequisiteResumeFixture();
    const original = process.env.JAVA_HOME;
    try {
        const context = f.makeContext([evidence(), implementation(), review()]);
        context.args.options.javaHome = f.javaHome;
        const result = await runCodeFeature(context, {
            ...f.dependencies,
            askUser: async () => { throw new Error("Preapproved JDK must not prompt again"); },
        });
        assert.equal(result.recommendation, "GO to PR Review");
        assert.equal(f.gateEnvs.at(-1).JAVA_HOME, f.javaHome);
        assert.equal(process.env.JAVA_HOME, original);
    } finally { rmSync(f.root, { recursive: true, force: true }); }
});

test("an inherited incompatible JAVA_HOME automatically selects the installed PATH JDK without asking", async () => {
    const f = prerequisiteResumeFixture();
    const original = process.env.JAVA_HOME;
    try {
        const context = f.makeContext([evidence(), implementation(), review()]);
        delete context.args.options.javaHome;
        const result = await runCodeFeature(context, {
            ...f.dependencies,
            environment: { ...f.env, PATH: path.join(f.javaHome, "bin") },
            askUser: async () => { throw new Error("An installed compatible JDK must not require human approval"); },
        });
        assert.equal(result.recommendation, "GO to PR Review");
        assert.equal(f.checkpoints.size, 0);
        assert.equal(f.gateEnvs.at(-1).JAVA_HOME, f.javaHome);
        assert.ok(context.logs.some((log) => log.includes("Build toolchain selected") && log.includes("Global JAVA_HOME is unchanged")));
        assert.equal(f.env.JAVA_HOME.endsWith("missing-jdk"), true);
        assert.equal(process.env.JAVA_HOME, original);
    } finally { rmSync(f.root, { recursive: true, force: true }); }
});

test("automatic toolchain choice satisfies all repositories but never overrides an explicit incompatible choice", () => {
    const f = prerequisiteResumeFixture();
    const original = process.env.JAVA_HOME;
    try {
        const env = { ...f.env, PATH: path.join(f.javaHome, "bin") };
        const selected = selectWorkflowJavaHome([{ repository: "common" }, { repository: "authenticator" }], env);
        assert.equal(selected.javaHome, f.javaHome);
        assert.equal(selected.javaMajorVersion, 21);
        assert.equal(env.JAVA_HOME, f.javaHome);
        const explicit = { ...f.env, PATH: path.join(f.javaHome, "bin") };
        assert.equal(selectWorkflowJavaHome([{ repository: "authenticator" }], explicit, { explicit: true }), null);
        assert.equal(explicit.JAVA_HOME, f.env.JAVA_HOME);
        assert.equal(process.env.JAVA_HOME, original);
    } finally { rmSync(f.root, { recursive: true, force: true }); }
});

test("unresolved or invalid prerequisite recovery never advances to agents", async () => {
    for (const recovery of [
        null,
        { runId: "another-run", javaHome: "unused" },
        { runId: "fixture-resume", javaHome: "missing" },
        { runId: "fixture-resume", javaHome: "unused", token: "not-an-accepted-field" },
    ]) {
        const f = prerequisiteResumeFixture();
        try {
            await assert.rejects(runCodeFeature(f.makeContext([]), f.dependencies), { name: "AbortError" });
            if (recovery) {
                f.writeRecovery(recovery);
                await assert.rejects(runCodeFeature(f.makeContext([]), f.dependencies), /Invalid .*recovery file/);
            } else {
                await assert.rejects(runCodeFeature(f.makeContext([]), f.dependencies), { name: "AbortError" });
                assert.equal((await runCodeFeature(f.makeContext([]), f.dependencies)).recommendation, "needs clarification");
                assert.equal(f.checkpoints.size, 2);
            }
            assert.equal(f.contexts.flatMap((ctx) => ctx.calls).length, 0);
        } finally {
            rmSync(f.root, { recursive: true, force: true });
        }
    }
    assert.throws(() => prerequisiteRecoveryPath(os.tmpdir(), "..\\escape"), /Invalid workflow run ID/);
});

test("clarification cancellation and runtime failures propagate without becoming a prerequisite pause", async () => {
    for (const name of ["AbortError", "ConnectionError", "ResponseError"]) {
        const f = prerequisiteResumeFixture();
        try {
            const ctx = f.makeContext([]);
            ctx.args.options.allowLocalOnly = true;
            ctx.session = { ui: { elicitation: async () => { throw Object.assign(new Error("Fixture runtime failure"), { name }); } } };
            await assert.rejects(runCodeFeature(ctx, f.dependencies), { name });
            assert.equal(f.checkpoints.size, 0);
            assert.equal(ctx.calls.length, 0);
        } finally {
            rmSync(f.root, { recursive: true, force: true });
        }
    }
});

test("interrupted review preserves builder edits instead of treating cancellation as a failed review", async () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "code-feature-interrupted-review-"));
    try {
        mkdirSync(path.join(root, "common"));
        const ctx = context([evidence(), implementation()], task(), {
            workspaceRoot: root, applyToWorkspace: true,
        });
        const agent = ctx.agent;
        ctx.agent = async (prompt, options) => {
            if (options.agent === REVIEWER_AGENT) {
                throw Object.assign(new Error("Fixture review interrupted"), { name: "AbortError" });
            }
            return agent(prompt, options);
        };
        await assert.rejects(runCodeFeature(ctx, { exec: () => "" }), { name: "AbortError" });
        const editedFile = path.join(root, "common", implementation().targets[0].files[0].path);
        assert.equal(readFileSync(editedFile, "utf8"), implementation().targets[0].files[0].content);
    } finally {
        rmSync(root, { recursive: true, force: true });
    }
});

// Mirrors a Factory task: six long requirement-derived criteria plus three short ones, with no pbis, design doc or prompt.
const longCriterion = (n) => `R${n}: The approved behavior is preserved exactly while the retired switch and its dead OFF-only branch are removed, keeping capability fallbacks #${n}.`;
const structuredTask = () => {
    const base = task();
    base.targets[0].acceptanceCriteria = [
        ...[1, 2, 3, 4, 5, 6].map(longCriterion),
        "Focused tests cover the retained behavior",
        "No replacement flight or kill switch is added",
        "Older binaries keep their configuration",
    ];
    return base;
};
const paraphrasedReview = (normalized) => {
    const full = review(normalized);
    full.acceptanceCriteria = full.acceptanceCriteria.map((entry, idx) => (
        idx < 6 ? { ...entry, criterion: `Summary of requirement ${idx + 1}, reworded by the reviewer` } : entry
    ));
    return full;
};
const reviewerData = (call) => JSON.parse(call.prompt.split("\nDATA:\n").at(-1));
const MALFORMED_REVIEW = ["Independent code reviewer failed or returned malformed output."];

test("structured tasks still require verbatim acceptance criteria and report exactly the unmatched ones", () => {
    const normalized = normalizeTask({ task: structuredTask() });
    assert.equal(normalized.inputMode, "structured");
    const paraphrased = paraphrasedReview(normalized);
    assert.equal(validateReview(paraphrased, normalized), false);
    assert.deepEqual(
        unmatchedAcceptanceCriteria(paraphrased, normalized),
        [1, 2, 3, 4, 5, 6].map((n) => ({ targetId: "common-throttle", criterion: longCriterion(n) })),
    );
    assert.equal(validateReview(review(normalized), normalized), true);
    assert.deepEqual(unmatchedAcceptanceCriteria(review(normalized), normalized), []);
    assert.deepEqual(unmatchedAcceptanceCriteria({ acceptanceCriteria: "none" }, normalized), []);
    // Prompt, PBI and design-doc tasks keep their same-count positional fallback.
    assert.equal(validateReview(paraphrased, { ...normalized, inputMode: "pbi" }), true);
});

test("the independent reviewer is told to copy every acceptance criterion verbatim", async () => {
    const ctx = context([evidence(), implementation(), review(normalizeTask({ task: structuredTask() }))], structuredTask());
    const packet = await runCodeFeature(ctx);
    assert.equal(packet.recommendation, "GO to PR Review");
    assert.equal(ctx.calls.length, 3);
    assert.match(ctx.calls[2].prompt, /copied character-for-character from the task's acceptanceCriteria/);
    assert.equal(ctx.keys.some((key) => key.endsWith("-format")), false);
});

test("a structured review that paraphrases criteria gets one format-only correction and then proceeds", async () => {
    const normalized = normalizeTask({ task: structuredTask() });
    const ctx = context([evidence(), implementation(), paraphrasedReview(normalized), review(normalized)], structuredTask());
    const packet = await runCodeFeature(ctx);
    assert.equal(packet.recommendation, "GO to PR Review");
    assert.equal(ctx.calls.length, 4);
    const [first, correction] = ctx.calls.slice(2);
    assert.equal(first.options.label, "Independent code reviewer (round 1)");
    assert.equal(correction.options.label, "Independent code reviewer (round 1), format correction");
    assert.equal(correction.options.agent, REVIEWER_AGENT);
    assert.ok(correction.options.schema);
    assert.match(correction.prompt, /format-only correction/);
    assert.match(correction.prompt, /copied character-for-character/);
    const data = reviewerData(correction);
    assert.deepEqual(data.unmatchedCriteria.map((item) => item.criterion), [1, 2, 3, 4, 5, 6].map(longCriterion));
    assert.equal(data.previousReview.acceptanceCriteria.length, 9);
    assert.deepEqual(data.task.targets[0].acceptanceCriteria, normalized.targets[0].acceptanceCriteria);
    assert.equal(ctx.keys.filter((key) => key.includes("-independent-review-v2-0-")).length, 2);
    assert.equal(ctx.keys.filter((key) => key.endsWith("-format")).length, 1);
    assert.equal(packet.reviews.length, 1);
    assert.equal(validateReview(packet.reviews[0].review, packet.task), true);
});

test("a structured review that stays malformed after the format correction is the same NO-GO as before", async () => {
    const normalized = normalizeTask({ task: structuredTask() });
    const ctx = context([evidence(), implementation(), paraphrasedReview(normalized), paraphrasedReview(normalized)], structuredTask());
    const packet = await runCodeFeature(ctx);
    assert.equal(packet.recommendation, "NO-GO");
    assert.deepEqual(packet.reasons, MALFORMED_REVIEW);
    assert.equal(ctx.calls.filter((call) => call.options.agent === REVIEWER_AGENT).length, 2);
    assert.equal(packet.pullRequests.length, 0);
});

const validFinding = (id, title) => ({
    id,
    rubricId: "concurrencyAndThreadSafety",
    severity: "major",
    targetId: "common-throttle",
    file: "a.kt",
    location: title,
    evidence: "x",
    requiredChange: "y",
});

test("a format correction that drops a finding is discarded, so the invalid original stands", async () => {
    const normalized = normalizeTask({ task: structuredTask() });
    const original = paraphrasedReview(normalized);
    original.findings = [validFinding("F-1", "Dead branch remains")];
    const ctx = context([evidence(), implementation(), original, review(normalized)], structuredTask());
    const packet = await runCodeFeature(ctx);
    assert.equal(packet.recommendation, "NO-GO");
    assert.deepEqual(packet.reasons, MALFORMED_REVIEW);
    assert.equal(ctx.calls.filter((call) => call.options.agent === REVIEWER_AGENT).length, 2);
});

test("a format correction that swaps a finding for another of the same count is discarded", async () => {
    const normalized = normalizeTask({ task: structuredTask() });
    const original = paraphrasedReview(normalized);
    original.findings = [validFinding("F-1", "Dead branch remains")];
    const corrected = { ...review(normalized), findings: [validFinding("F-2", "Something else")] };
    const packet = await runCodeFeature(context([evidence(), implementation(), original, corrected], structuredTask()));
    assert.equal(packet.recommendation, "NO-GO");
    assert.deepEqual(packet.reasons, MALFORMED_REVIEW);
});

test("a review without per-criterion judgments is not re-asked for criterion text", async () => {
    const normalized = normalizeTask({ task: structuredTask() });
    const original = paraphrasedReview(normalized);
    original.acceptanceCriteria = [];
    const ctx = context([evidence(), implementation(), original], structuredTask());
    const packet = await runCodeFeature(ctx);
    assert.equal(packet.recommendation, "NO-GO");
    assert.equal(ctx.calls.filter((call) => call.options.agent === REVIEWER_AGENT).length, 1);
    const noEvidence = paraphrasedReview(normalized);
    delete noEvidence.acceptanceCriteria[0].evidence;
    assert.equal(validateReview(noEvidence, normalized, { ignoreCriterionText: true }), false);
    assert.equal(validateReview(paraphrasedReview(normalized), normalized, { ignoreCriterionText: true }), true);
});

test("a review missing a rubric verdict is not re-asked for criterion text", async () => {
    const normalized = normalizeTask({ task: structuredTask() });
    const original = paraphrasedReview(normalized);
    original.criteria = original.criteria.slice(1);
    const ctx = context([evidence(), implementation(), original], structuredTask());
    const packet = await runCodeFeature(ctx);
    assert.equal(packet.recommendation, "NO-GO");
    assert.deepEqual(packet.reasons, MALFORMED_REVIEW);
    assert.equal(ctx.calls.filter((call) => call.options.agent === REVIEWER_AGENT).length, 1);
});

test("a behavioral requirement that merely says approved or reviewed is not a process requirement", () => {
    const { errors } = normalizeStructuredImplementation(
        processTraceabilityImplementation(), {}, "Return the approved response shape for cached tokens, reviewed history included.");
    assert.match(errors[0], /Traceability row for R2/);
});

test("an unrecognizable review object is not re-asked", async () => {
    const ctx = context([evidence(), implementation(), null], structuredTask());
    const packet = await runCodeFeature(ctx);
    assert.equal(packet.recommendation, "NO-GO");
    assert.deepEqual(packet.reasons, MALFORMED_REVIEW);
    assert.equal(ctx.calls.filter((call) => call.options.agent === REVIEWER_AGENT).length, 1);
});

test("source drift during the review or during the format correction is never re-asked or accepted", async () => {
    for (const driftOnCorrection of [false, true]) {
        const root = mkdtempSync(path.join(os.tmpdir(), "code-feature-review-drift-"));
        try {
            mkdirSync(path.join(root, "common", ".git"), { recursive: true });
            let head = "head-0";
            const exec = (_cmd, args) => (args.includes("rev-parse") && args.includes("HEAD") ? head : "");
            const normalized = normalizeTask({ task: structuredTask() });
            const results = [evidence(), implementation(), paraphrasedReview(normalized), review(normalized)];
            const ctx = context(results, structuredTask(), { workspaceRoot: root, applyToWorkspace: true });
            const agent = ctx.agent;
            let reviewerCalls = 0;
            ctx.agent = async (prompt, options) => {
                if (options.agent === REVIEWER_AGENT) {
                    reviewerCalls += 1;
                    if (reviewerCalls === (driftOnCorrection ? 2 : 1)) head = "head-1";
                }
                return agent(prompt, options);
            };
            const packet = await runCodeFeature(ctx, { exec });
            assert.equal(packet.recommendation, "NO-GO");
            assert.match(packet.reasons.join("\n"), /Read-only stage "Independent code reviewer/);
            assert.equal(reviewerCalls, driftOnCorrection ? 2 : 1);
            assert.equal(packet.reviews.length, 0);
        } finally {
            rmSync(root, { recursive: true, force: true });
        }
    }
});

// Mirrors the Markdown + trailing JSON fence of Factory run ef7a201c: valid source facts plus one host-approval fact with no reference.
const APPROVAL_FACT = "Host approval evidence verifies requirements approval for revision plan-v2 and a separate retirement-note approval by the named human reviewer.";
const evidenceReference = (id) => ({
    id,
    repository: "common",
    path: `common4j/src/main/com/microsoft/identity/common/java/flighting/Flight${id}.java`,
    locator: `Flight${id}.java:L10-L20 - flight declaration`,
});
const evidenceMarkdown = (facts, references = [evidenceReference("E1"), evidenceReference("E2")]) => [
    "# Stage 1 evidence: retire the flight",
    "",
    "The flight is referenced only inside the planned files.",
    "",
    "```json",
    JSON.stringify({ references, facts, conflicts: [], assumptions: [], unknowns: [], blockingUnknowns: [] }, null, 2),
    "```",
].join("\n");
const citedFacts = () => [
    { statement: "The flight constant is declared once.", referenceIds: ["E1"] },
    { statement: "The activity branches on the flight.", referenceIds: ["E2"] },
];
const normalizeStructuredEvidence = (facts, references) => {
    const normalizedTask = normalizeTask({ task: structuredTask() });
    const normalized = normalizeEvidenceResponse(evidenceMarkdown(facts, references), normalizedTask);
    return { normalizedTask, normalized, errors: validateEvidence(normalized, normalizedTask) };
};
const UNCITED_FACT_ERROR = ["Every evidence fact must cite existing source references."];

test("evidence facts without any reference are demoted to marked assumptions and the cited facts still validate", () => {
    const { normalized, errors } = normalizeStructuredEvidence([...citedFacts(), { statement: APPROVAL_FACT, referenceIds: [] }]);
    assert.deepEqual(errors, []);
    assert.deepEqual(normalized.facts, citedFacts().map((fact) => ({ ...fact })));
    assert.deepEqual(normalized.assumptions, [`${UNCITED_FACT_PREFIX}${APPROVAL_FACT}`]);
    assert.equal(normalized.approvalVerification.verified, true);
    const omitted = normalizeStructuredEvidence([...citedFacts(), { statement: APPROVAL_FACT }]);
    assert.deepEqual(omitted.errors, []);
    assert.deepEqual(omitted.normalized.assumptions, [`${UNCITED_FACT_PREFIX}${APPROVAL_FACT}`]);
});

test("evidence demotion never rescues a fact that cites a missing reference or evidence without cited facts", () => {
    const missingId = normalizeStructuredEvidence([...citedFacts(), { statement: "Cites a source that was not collected.", referenceIds: ["E9"] }]);
    assert.deepEqual(missingId.errors, UNCITED_FACT_ERROR);
    assert.equal(missingId.normalized.facts.length, 3);
    assert.deepEqual(missingId.normalized.assumptions, []);

    // A missing id still fails even when an uncited fact next to it is demoted.
    const mixed = normalizeStructuredEvidence([...citedFacts(), { statement: APPROVAL_FACT, referenceIds: [] }, { statement: "Bad id.", referenceIds: ["E9"] }]);
    assert.deepEqual(mixed.errors, UNCITED_FACT_ERROR);

    const noCitedFacts = normalizeStructuredEvidence([{ statement: APPROVAL_FACT, referenceIds: [] }]);
    assert.deepEqual(noCitedFacts.errors, UNCITED_FACT_ERROR);
    assert.deepEqual(noCitedFacts.normalized.assumptions, []);

    const noReferences = normalizeStructuredEvidence([{ statement: "No sources.", referenceIds: [] }], []);
    assert.deepEqual(noReferences.errors, ["Evidence requires unique references with repository revisions and source locators."]);

    const blankStatement = normalizeStructuredEvidence([...citedFacts(), { statement: "  ", referenceIds: [] }]);
    assert.deepEqual(blankStatement.errors, UNCITED_FACT_ERROR);
});

test("the evidence worker is told every fact needs a reference and a run with one uncited fact proceeds to the builder", async () => {
    const normalized = normalizeTask({ task: structuredTask() });
    const ctx = context([evidenceMarkdown([...citedFacts(), { statement: APPROVAL_FACT, referenceIds: [] }]), implementation(), review(normalized)], structuredTask());
    const packet = await runCodeFeature(ctx);
    assert.equal(packet.recommendation, "GO to PR Review");
    assert.match(ctx.calls[0].prompt, /Every fact must cite at least one reference id that exists in references/);
    assert.match(ctx.calls[0].prompt, /host, approval, and process observations belong in assumptions or unknowns, never in facts/);
    assert.deepEqual(packet.evidence.assumptions, [`${UNCITED_FACT_PREFIX}${APPROVAL_FACT}`]);

    const failing = context([evidenceMarkdown([...citedFacts(), { statement: "Bad id.", referenceIds: ["E9"] }])], structuredTask());
    const failed = await runCodeFeature(failing);
    assert.equal(failed.recommendation, "needs clarification");
    assert.deepEqual(failed.reasons, UNCITED_FACT_ERROR);
    assert.equal(failing.calls.length, 1);
});

// Mirrors Factory run d30f1cdc round 1: process requirements (approval, history) have no file or test of their own.
const processTraceabilityImplementation = (row = {}) => {
    const impl = implementation();
    impl.traceability[1] = {
        requirementId: "R2",
        targetIds: ["common-throttle"],
        filePaths: [],
        testLocations: [],
        verification: "Process requirement confirmed by the approved retirement note.",
        ...row,
    };
    return impl;
};
const normalizeStructuredImplementation = (impl, options = {}, requirementText = "A named human approves the retirement note before implementation.") => {
    const rawTask = structuredTask();
    if (requirementText) rawTask.requirements = rawTask.requirements.map((r) => (r.id === "R2" ? { ...r, text: requirementText } : r));
    const normalizedTask = normalizeTask({ task: rawTask });
    const normalized = normalizeImplementationResponse(impl, normalizedTask, options);
    return { normalizedTask, normalized, errors: validateImplementation(normalized, normalizedTask) };
};

test("process requirements with empty file or test locations default to the cited target and say so", () => {
    {
        const { normalized, errors } = normalizeStructuredImplementation(processTraceabilityImplementation());
        assert.deepEqual(errors, []);
        const row = normalized.traceability[1];
        assert.deepEqual(row.filePaths, normalized.targets[0].files.map((file) => file.path));
        assert.deepEqual(row.testLocations, normalized.targets[0].testsAddedOrUpdated);
        assert.match(row.verification, /^Process requirement confirmed by the approved retirement note\. \(Host note: filePaths and testLocations were empty/);
    }

    const onlyTests = normalizeStructuredImplementation(processTraceabilityImplementation({
        filePaths: ["common4j/src/main/kotlin/com/microsoft/identity/common/java/throttling/RetryAfterThrottleCache.kt"],
    }));
    assert.deepEqual(onlyTests.errors, []);
    assert.deepEqual(onlyTests.normalized.traceability[1].filePaths, implementation().traceability[1].filePaths);
    assert.match(onlyTests.normalized.traceability[1].verification, /\(Host note: testLocations were empty/);
    assert.doesNotMatch(onlyTests.normalized.traceability[1].verification, /filePaths/);

    const untouched = normalizeStructuredImplementation(implementation());
    assert.deepEqual(untouched.errors, []);
    assert.deepEqual(untouched.normalized.traceability, implementation().traceability);
});

test("a behavioral requirement with empty locations is never defaulted", () => {
    const { errors } = normalizeStructuredImplementation(processTraceabilityImplementation(), {}, null);
    assert.match(errors[0], /Traceability row for R2/);
    const mentioningNote = normalizeStructuredImplementation(processTraceabilityImplementation(), {}, "Preserve the fallback listed in the retirement note.");
    assert.match(mentioningNote.errors[0], /Traceability row for R2/);
});

test("traceability defaulting never invents a missing row, target, verification, file or test", () => {
    const rejected = (mutate) => {
        const impl = processTraceabilityImplementation();
        mutate(impl);
        return normalizeStructuredImplementation(impl).errors;
    };
    assert.match(rejected((impl) => { impl.traceability[1].targetIds = ["unknown-target"]; })[0], /Traceability row for R2/);
    assert.match(rejected((impl) => { impl.traceability[1].targetIds = []; })[0], /Traceability row for R2/);
    assert.match(rejected((impl) => { impl.traceability[1].verification = " "; })[0], /Traceability row for R2/);
    assert.match(rejected((impl) => { impl.traceability[1].filePaths = ["not/a/changed/file.kt"]; })[0], /Traceability row for R2/);
    assert.match(rejected((impl) => { impl.targets[0].testsAddedOrUpdated = []; })[0], /./);
    assert.ok(rejected((impl) => { impl.traceability.splice(1, 1); }).length > 0);
    assert.ok(rejected((impl) => { impl.traceability.push({ ...impl.traceability[0] }); }).length > 0);
});

test("a builder round whose only defect was empty process-requirement locations goes straight to review", async () => {
    const processTask = () => {
        const raw = structuredTask();
        raw.requirements = raw.requirements.map((r) => (r.id === "R2" ? { ...r, text: "A named human approves the retirement note." } : r));
        return raw;
    };
    const normalized = normalizeTask({ task: processTask() });
    const ctx = context([evidence(), processTraceabilityImplementation(), review(normalized)], processTask());
    const packet = await runCodeFeature(ctx);
    assert.equal(packet.recommendation, "GO to PR Review");
    assert.equal(packet.fixIterations, 0);
    assert.deepEqual(ctx.calls.map((call) => call.options.agent), [EVIDENCE_AGENT, BUILDER_AGENT, REVIEWER_AGENT]);
    assert.match(ctx.calls[1].prompt, /Never leave filePaths or testLocations empty/);
    assert.match(ctx.calls[1].prompt, /including a process, approval, or history requirement/);
});

test("the correction-round builder prompt repeats the traceability rule", async () => {
    const normalized = normalizeTask({ task: structuredTask() });
    const rejected = review(normalized);
    rejected.criteria[0].pass = false;
    const ctx = context([evidence(), implementation(), rejected, implementation(), review(normalized)], structuredTask());
    const packet = await runCodeFeature(ctx);
    assert.equal(packet.recommendation, "GO to PR Review");
    const builders = ctx.calls.filter((call) => call.options.agent === BUILDER_AGENT);
    assert.equal(builders.length, 2);
    assert.match(builders[1].prompt, /Never leave filePaths or testLocations empty/);
});

test("PowerShell builder example passes the compiler property as one native argument", {
    skip: process.platform !== "win32" && "Windows PowerShell argument fixture",
}, () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "code-feature-powershell-args-"));
    try {
        writeFileSync(path.join(root, "dump-args.cjs"), "console.log(JSON.stringify(process.argv.slice(2)));\n");
        writeFileSync(path.join(root, "gradlew.bat"), `@echo off\r\n"${process.execPath}" "%~dp0dump-args.cjs" %*\r\n`);
        const builder = customAgents.find((item) => item.name === BUILDER_AGENT);
        assert.ok(builder.prompt.includes("'-Pkotlin.compiler.execution.strategy=in-process'"));
        const output = execFileSync("powershell", [
            "-NoProfile", "-Command", ".\\gradlew.bat '-Pkotlin.compiler.execution.strategy=in-process'",
        ], { cwd: root, encoding: "utf8" });
        assert.deepEqual(JSON.parse(output.trim()), ["-Pkotlin.compiler.execution.strategy=in-process"]);
        const unquoted = execFileSync("powershell", [
            "-NoProfile", "-Command", ".\\gradlew.bat -Pkotlin.compiler.execution.strategy=in-process",
        ], { cwd: root, encoding: "utf8" });
        assert.notDeepEqual(JSON.parse(unquoted.trim()), ["-Pkotlin.compiler.execution.strategy=in-process"]);
    } finally {
        rmSync(root, { recursive: true, force: true });
    }
});

test("slim normalized reviews retain successful citations once in the final review packet", () => {
    const citations = ["Foo.kt:L10-L20 verified the null guard", "FooTest.kt:L25-L40 covers missing input"];
    const normalized = normalizeReviewResponse({
        verdict: "pass", summary: "Reviewed the null-input fix.", evidence: citations, findings: [],
    }, task());
    assert.equal(normalized.summary, "Reviewed the null-input fix.");
    assert.deepEqual(normalized.evidence, citations);
    assert.ok(validateReview(normalized, task()));
    for (const citation of citations) {
        assert.equal(JSON.stringify(normalized).split(citation).length - 1, 1);
    }
});

test("baseline rollback skips nested submodule directories and restores remaining dirty files", () => {
    const root = mkdtempSync(path.join(os.tmpdir(), "code-feature-submodule-"));
    try {
        mkdirSync(path.join(root, ".git"));
        mkdirSync(path.join(root, "common"));
        writeFileSync(path.join(root, "common", "keep.txt"), "nested work");
        writeFileSync(path.join(root, "Foo.kt"), "human edit");
        const backups = new Map();
        capturePreBuilderBaselineBackups(root, backups, {
            exec: () => " M common\n M Foo.kt\n D Deleted.kt",
        });
        assert.equal(backups.has("common"), false);
        assert.equal(backups.has("Foo.kt"), true);
        assert.equal(backups.get("Deleted.kt").exists, false);
        writeFileSync(path.join(root, "Foo.kt"), "builder edit");
        writeFileSync(path.join(root, "Deleted.kt"), "builder recreated");
        restoreTargetFiles(root, backups);
        assert.equal(readFileSync(path.join(root, "Foo.kt"), "utf8"), "human edit");
        assert.equal(readFileSync(path.join(root, "common", "keep.txt"), "utf8"), "nested work");
        assert.equal(existsSync(path.join(root, "Deleted.kt")), false);
    } finally {
        rmSync(root, { recursive: true, force: true });
    }
});

test("ADO publication script reuses an exact active PR on retry and recovers a lost create response", {
    skip: process.platform !== "win32" && "Windows PowerShell production-runner fixture",
}, () => {
    const payload = {
        sourceRefName: "refs/heads/users/test/feature",
        targetRefName: "refs/heads/working",
        title: "Fixture PR",
        description: "Fixture only",
        isDraft: true,
        labels: [],
    };
    const script = buildAdoPullRequestPublicationScript("https://ado.invalid/project/_apis/git/repositories/repo/pullRequests", payload);
    for (const loseResponse of [false, true]) {
        const fixture = `
function az { $global:LASTEXITCODE = 0; 'fixture-token' }
$script:posts = 0
$script:gets = 0
$script:created = $null
function Invoke-RestMethod {
    param($Uri, $Headers, $Method, $Body)
    if ($Method -eq 'Get') {
        $script:gets++
        if ($Uri -notmatch 'searchCriteria.sourceRefName=refs%2Fheads%2Fusers%2Ftest%2Ffeature' -or $Uri -notmatch 'searchCriteria.targetRefName=refs%2Fheads%2Fworking') { throw 'Missing exact branch filters' }
        $others = @(
            [pscustomobject]@{ pullRequestId=7; status='abandoned'; sourceRefName='refs/heads/users/test/feature'; targetRefName='refs/heads/working' },
            [pscustomobject]@{ pullRequestId=8; status='active'; sourceRefName='refs/heads/users/test/feature'; targetRefName='refs/heads/other' }
        )
        if ($script:created) { $others += $script:created }
        return @{ value=$others }
    }
    if ($Method -ne 'Post') { throw 'Unexpected mutation' }
    $script:posts++
    $script:created = [System.Text.Encoding]::UTF8.GetString($Body) | ConvertFrom-Json
    $script:created | Add-Member -NotePropertyName pullRequestId -NotePropertyValue 123
    $script:created | Add-Member -NotePropertyName status -NotePropertyValue active
    ${loseResponse ? "throw 'Lost POST response'" : "return $script:created"}
}
$first = & { ${script} }
$second = & { ${script} }
@{ first=$first; second=$second; posts=$script:posts; gets=$script:gets } | ConvertTo-Json -Compress
`;
        const result = JSON.parse(execFileSync("powershell", [
            "-NoProfile", "-NonInteractive", "-EncodedCommand", Buffer.from(fixture, "utf16le").toString("base64"),
        ], { encoding: "utf8", timeout: 30_000 }));
        assert.equal(result.first, 123);
        assert.equal(result.second, 123);
        assert.equal(result.posts, 1);
        assert.equal(result.gets, loseResponse ? 3 : 2);
    }
    const failureFixture = `
function az { $global:LASTEXITCODE = 0; 'fixture-token' }
function Invoke-RestMethod {
    param($Uri, $Headers, $Method, $Body)
    if ($Method -eq 'Get') { return @{ value=@() } }
    throw 'Creation failed without a matching PR'
}
${script}
`;
    assert.throws(() => execFileSync("powershell", [
        "-NoProfile", "-NonInteractive", "-EncodedCommand", Buffer.from(failureFixture, "utf16le").toString("base64"),
    ], { encoding: "utf8", timeout: 30_000, stdio: ["ignore", "pipe", "pipe"] }), /Creation failed/);
});

test("prepareCodeFeature supports direct worktree editing and forgiving Markdown builder/review outputs across rounds", async () => {
    const { prepareCodeFeature } = await import("./workflow.mjs");
    const tmp = mkdtempSync(path.join(os.tmpdir(), "code-feature-direct-edit-"));
    try {
        const repoDir = path.join(tmp, "common");
        mkdirSync(path.join(repoDir, "src", "main"), { recursive: true });
        mkdirSync(path.join(repoDir, "src", "test"), { recursive: true });
        writeFileSync(path.join(repoDir, "src", "main", "Existing.java"), "class Existing {\n    int v = 1;\n}\n", "utf8");
        execFileSync("git", ["init", "--quiet", repoDir]);
        execFileSync("git", ["-C", repoDir, "config", "user.email", "test@example.com"]);
        execFileSync("git", ["-C", repoDir, "config", "user.name", "Test"]);
        execFileSync("git", ["-C", repoDir, "add", "."]);
        execFileSync("git", ["-C", repoDir, "commit", "--quiet", "-m", "init"]);
        execFileSync("git", ["-C", repoDir, "update-ref", "refs/remotes/origin/dev", "HEAD"]);

        const baseTask = task();
        const hostedTask = {
            ...baseTask,
            designSummary: JSON.stringify({ item: { id: baseTask.targets[0].id, files: ["src/main/Existing.java", "src/test/ExistingTest.java"] } }),
            targets: [{ ...baseTask.targets[0], localPath: "common", verificationCommands: [] }],
        };
        const labels = [];
        let builderRound = 0;
        let reviewRound = 0;
        let lastApplied = [];
        const packet = await prepareCodeFeature(
            {
                runId: "direct-edit-test",
                args: {
                    task: hostedTask,
                    options: {
                        workspaceRoot: tmp,
                        createPullRequests: false,
                        observePullRequests: false,
                        applyToWorkspace: true,
                        allowLocalOnly: true,
                        maxFixIterations: 1,
                        slimSchemas: false,
                        pauseOnBlocker: false,
                        verifyPrerequisites: false,
                        iterativeIntake: false,
                        requireBriefApproval: false,
                        challengeBrief: false,
                    },
                },
                step: async (_key, fn) => fn(),
                phase: () => {},
                log: () => {},
                agent: async (_prompt, opts) => {
                    labels.push(opts.label);
                    if (opts.label === "Repository evidence") {
                        return {
                            approvalVerification: { verified: true, revision: hostedTask.revision, reference: hostedTask.approval.reference, rationale: "ok" },
                            references: [{ id: "R1", repository: "common", revision: "abc", path: "src/main/Existing.java", locator: "L1-L3" }],
                            facts: [{ statement: "Existing baseline.", referenceIds: ["R1"] }],
                            conflicts: [], assumptions: [], unknowns: [], blockingUnknowns: [],
                        };
                    }
                    assert.equal("schema" in opts, false, "hosted direct-edit mode omits rigid JSON schemas");
                    if (opts.label.startsWith("Code builder") || opts.label.startsWith("Code revision")) {
                        builderRound++;
                        if (builderRound === 1) {
                            writeFileSync(path.join(repoDir, "src", "main", "Existing.java"), "class Existing {\n    int v = 2;\n}\n", "utf8");
                            writeFileSync(path.join(repoDir, "src", "test", "ExistingTest.java"), "class ExistingTest {}\n", "utf8");
                            return "Updated `Existing.java` and `ExistingTest.java` directly in the worktree.\n\n```json\n" +
                                JSON.stringify({ summary: "Updated Existing.java and ExistingTest.java directly.", testsAddedOrUpdated: ["src/test/ExistingTest.java"], blockingUnknowns: [] }) +
                                "\n```";
                        }
                        writeFileSync(path.join(repoDir, "src", "test", "ExistingTest.java"), "class ExistingTest { void checksEdgeCase() {} }\n", "utf8");
                        return JSON.stringify({
                            summary: "Added edge-case assertion to ExistingTest.java for round 2.",
                            testsAddedOrUpdated: ["src/test/ExistingTest.java"],
                            blockingUnknowns: [],
                        });
                    }
                    reviewRound++;
                    if (reviewRound === 1) {
                        return "VERDICT: REVISE\n\n## Findings\n- Missing edge-case test assertion in ExistingTest.java.\n";
                    }
                    return "VERDICT: GO\n\nAll acceptance criteria and unit tests are verified.\n";
                },
            },
            {
                verifyLocal: () => ({ ok: true, errors: [], deferredWarnings: [], commandsAttempted: [] }),
                implementationHost: {
                    guides: { evidence: ["g1"], builder: ["g2"], reviewer: ["g3"] },
                    prepareTarget: async () => {},
                    applyFiles: (_target, files) => { lastApplied = files; },
                    restoreFiles: () => {},
                },
            },
        );
        assert.deepEqual(labels, [
            "Repository evidence",
            "Code builder (round 1)",
            "Independent code reviewer (round 1)",
            "Code revision (fix 1)",
            "Independent code reviewer (round 2)",
        ]);
        assert.equal(packet.recommendation, "publication-ready");
        assert.deepEqual(lastApplied.map((f) => f.path).sort(), ["src/main/Existing.java", "src/test/ExistingTest.java"]);
        assert.equal(readFileSync(path.join(repoDir, "src", "main", "Existing.java"), "utf8"), "class Existing {\n    int v = 2;\n}\n");
        assert.equal(readFileSync(path.join(repoDir, "src", "test", "ExistingTest.java"), "utf8"), "class ExistingTest { void checksEdgeCase() {} }\n");
    } finally {
        rmSync(tmp, { recursive: true, force: true });
    }
});

test("structured Repository evidence uses native Markdown + metadata fence while host stamps taskRevision and omitted empty arrays", async () => {
    const markdownEvidence = [
        "## Inspected Target Summary",
        "- Verified `CommandDispatcher.java` silent dispatch path.",
        "",
        "```json",
        JSON.stringify({
            references: [
                {
                    id: "E1",
                    repository: "common",
                    path: "common4j/src/main/com/microsoft/identity/common/java/controllers/CommandDispatcher.java",
                    locator: "common4j/src/main/com/microsoft/identity/common/java/controllers/CommandDispatcher.java:L100-L140 — CommandDispatcher.submitSilent",
                },
            ],
            facts: [
                {
                    statement: "CommandDispatcher dispatches silent token commands after checking cache.",
                    referenceIds: ["E1"],
                },
            ],
        }, null, 2),
        "```",
    ].join("\n");

    const compactImpl = structuredClone(implementation());
    delete compactImpl.taskRevision;
    delete compactImpl.assumptions;
    delete compactImpl.openDecisions;
    delete compactImpl.blockingUnknowns;

    const compactReview = structuredClone(review());
    delete compactReview.findings;
    delete compactReview.blockingUnknowns;

    const ctx = context([markdownEvidence, compactImpl, compactReview], task(), { verifyPrerequisites: false });
    const packet = await runCodeFeature(ctx, { verifyLocal: () => ({ ok: true, errors: [], deferredWarnings: [], commandsAttempted: [] }) });

    assert.equal("schema" in ctx.calls[0].options, false, "Repository evidence omits JSON schema in structured mode");
    assert.equal("schema" in ctx.calls[1].options, false, "Code builder omits legacy rigid JSON schema when slimSchemas is off");
    assert.equal("schema" in ctx.calls[2].options, false, "Independent code reviewer omits legacy rigid JSON schema when slimSchemas is off");
    assert.equal(packet.recommendation, "GO to PR Review");
    assert.equal(packet.implementation.taskRevision, "plan-v2");
    assert.equal(packet.evidence.approvalVerification.verified, true);
    assert.equal(packet.evidence.approvalVerification.revision, "plan-v2");
});

test("standalone empty-content modify entry is not overwritten by prior round in-memory content", () => {
    const tmp = mkdtempSync(path.join(os.tmpdir(), "code-feature-standalone-empty-content-"));
    try {
        const repoDir = path.join(tmp, "common");
        mkdirSync(path.join(repoDir, "src"), { recursive: true });
        const filePath = path.join(repoDir, "src", "Foo.java");
        writeFileSync(filePath, "class Foo { int v = 0; }\n", "utf8");

        const t = task();
        t.targets = [{ ...t.targets[0], localPath: "common" }];

        const round1 = normalizeImplementationResponse({
            ...implementation(),
            targets: [{
                ...implementation().targets[0],
                targetId: t.targets[0].id,
                files: [{ path: "src/Foo.java", action: "modify", content: "class Foo { int v = 1; }\n", summary: "Round 1" }],
            }],
        }, t, { workspaceRoot: tmp, requireFullOrEditsContent: false });

        const backups = new Map();
        applyTargetFiles(repoDir, round1.targets[0].files, backups);
        assert.equal(readFileSync(filePath, "utf8"), "class Foo { int v = 1; }\n");

        // Round 2 standalone builder edits disk directly and omits content.
        writeFileSync(filePath, "class Foo { int v = 2; }\n", "utf8");
        const round2 = normalizeImplementationResponse({
            ...implementation(),
            targets: [{
                ...implementation().targets[0],
                targetId: t.targets[0].id,
                files: [{ path: "src/Foo.java", action: "modify", summary: "Round 2 on-disk fix" }],
            }],
        }, t, { workspaceRoot: tmp, previousImplementation: round1, requireFullOrEditsContent: false });

        assert.equal(round2.targets[0].files[0].content, undefined);
        applyTargetFiles(repoDir, round2.targets[0].files, backups);
        assert.equal(readFileSync(filePath, "utf8"), "class Foo { int v = 2; }\n");
    } finally {
        rmSync(tmp, { recursive: true, force: true });
    }
});

test("prepareCodeFeature disables slim schemas by default on session-backed prompt runs when implementationHost is present", async () => {
    const { prepareCodeFeature } = await import("./workflow.mjs");
    const tmp = mkdtempSync(path.join(os.tmpdir(), "code-feature-hosted-session-prompt-"));
    try {
        const repoDir = path.join(tmp, "common");
        mkdirSync(path.join(repoDir, "src"), { recursive: true });
        execFileSync("git", ["init", "--quiet", repoDir]);
        execFileSync("git", ["-C", repoDir, "config", "user.email", "test@example.com"]);
        execFileSync("git", ["-C", repoDir, "config", "user.name", "Test"]);
        writeFileSync(path.join(repoDir, "src", "Base.java"), "class Base {}\n", "utf8");
        execFileSync("git", ["-C", repoDir, "add", "."]);
        execFileSync("git", ["-C", repoDir, "commit", "--quiet", "-m", "init"]);
        execFileSync("git", ["-C", repoDir, "update-ref", "refs/remotes/origin/dev", "HEAD"]);

        let builderSchemaSeen = null;
        let appliedFiles = [];
        const backups = new Map();
        const packet = await prepareCodeFeature(
            {
                runId: "hosted-session-prompt",
                session: {},
                args: {
                    prompt: "Add Helper.java and HelperTest.java in common for AB#12345.",
                    workItemId: 12345,
                    options: {
                        workspaceRoot: tmp,
                        createPullRequests: false,
                        observePullRequests: false,
                        applyToWorkspace: true,
                        allowLocalOnly: true,
                        pauseOnBlocker: false,
                        verifyPrerequisites: false,
                        iterativeIntake: false,
                        requireBriefApproval: false,
                        challengeBrief: false,
                    },
                },
                step: async (_key, fn) => fn(),
                phase: () => {},
                log: () => {},
                agent: async (prompt, opts) => {
                    const data = JSON.parse(prompt.split("\nDATA:\n").at(-1));
                    if (opts.label.startsWith("Repository evidence")) {
                        return {
                            approvalVerification: {
                                verified: true,
                                revision: data.task.revision,
                                reference: data.task.approval.reference,
                                rationale: "ok",
                            },
                            references: [{ id: "E1", repository: "common", revision: "abc", path: "src/Base.java", locator: "L1-L1" }],
                            facts: [{ statement: "Base exists.", referenceIds: ["E1"] }],
                            conflicts: [], assumptions: [], unknowns: [], blockingUnknowns: [],
                            clarificationQuestions: [],
                            extractedSpec: {
                                title: "Add Helper",
                                workItemId: 12345,
                                designSummary: "Add Helper in common.",
                                requirements: [{ id: "R1", text: "Provide Helper class." }],
                                targets: [{
                                    id: "common-helper",
                                    repository: "common",
                                    localPath: "common",
                                    baseBranch: "dev",
                                    branchName: "user/helper",
                                    summary: "Add Helper",
                                    acceptanceCriteria: ["Helper exists and is tested."],
                                    verificationCommands: ["node -e \"process.exit(0)\""],
                                }],
                            },
                        };
                    }
                    if (opts.label.startsWith("Code builder")) {
                        builderSchemaSeen = opts.schema;
                        return {
                            taskRevision: data.task.revision,
                            targets: [{
                                targetId: "common-helper",
                                repository: "common",
                                summary: "Added Helper and test",
                                files: [
                                    { path: "src/Helper.java", action: "create", content: "class Helper {}\n", summary: "Add Helper" },
                                    { path: "src/HelperTest.java", action: "create", content: "class HelperTest {}\n", summary: "Add HelperTest" },
                                ],
                                testsAddedOrUpdated: ["src/HelperTest.java"],
                                verificationCommandsRun: ["node -e \"process.exit(0)\""],
                                pr: { title: "Add Helper", summary: "Summary", testPlan: "Unit test", breakingChanges: "None", rolloutAndFlag: "Off" },
                            }],
                            traceability: [{
                                requirementId: "R1",
                                targetIds: ["common-helper"],
                                filePaths: ["src/Helper.java"],
                                testLocations: ["src/HelperTest.java"],
                                verification: "JUnit",
                            }],
                            assumptions: [], openDecisions: [], blockingUnknowns: [],
                        };
                    }
                    return {
                        criteria: rubric.map((id) => ({ id, pass: true })),
                        acceptanceCriteria: [{ targetId: "common-helper", criterion: "Helper exists and is tested.", passed: true, evidence: "ok" }],
                        findings: [],
                        blockingUnknowns: [],
                    };
                },
            },
            {
                verifyLocal: () => ({ ok: true, errors: [], deferredWarnings: [], commandsAttempted: [] }),
                implementationHost: {
                    guides: { evidence: ["g1"], builder: ["g2"], reviewer: ["g3"] },
                    prepareTarget: async () => {},
                    applyFiles: (_target, files) => {
                        appliedFiles = files;
                        applyTargetFiles(repoDir, files, backups);
                    },
                    restoreFiles: () => restoreTargetFiles(repoDir, backups),
                },
            },
        );

        assert.equal(builderSchemaSeen, undefined, "hosted session-backed direct-edit run omits rigid JSON schemas");
        assert.equal(packet.recommendation, "publication-ready");
        assert.equal(appliedFiles.length, 2);
    } finally {
        rmSync(tmp, { recursive: true, force: true });
    }
});

test("isUiSourcePath and UI test classifiers distinguish Android UI source files from non-UI broker/common files without false positives", () => {
    const uiPaths = [
        "authenticator/PhoneFactor/app/src/main/res/layout/activity_number_matching.xml",
        "authenticator/PhoneFactor/app/src/main/res/layout-land/fragment_passkey.xml",
        "authenticator/PhoneFactor/app/src/main/res/navigation/signin_nav_graph.xml",
        "authenticator/PhoneFactor/app/src/main/java/com/azure/authenticator/ui/signin/SignInScreen.kt",
        "authenticator/PhoneFactor/app/src/main/java/com/azure/authenticator/compose/AccountPickerBanner.kt",
        "authenticator/PhoneFactor/app/src/main/java/com/azure/authenticator/ui/components/PrimaryActionButton.kt",
        "common/common/src/main/java/com/microsoft/identity/common/internal/ui/AuthorizationActivity.java",
        "common/common/src/main/java/com/microsoft/identity/common/internal/ui/webview/WebViewAuthorizationFragment.java",
        "authenticator/PhoneFactor/app/src/main/java/com/azure/authenticator/ui/ConsentDialog.kt",
        "authenticator/PhoneFactor/app/src/main/java/com/azure/authenticator/ui/AccountBottomSheet.kt",
        "authenticator/PhoneFactor/app/src/main/java/com/azure/authenticator/ui/QrCodeView.kt",
        "authenticator/PhoneFactor/app/src/main/java/com/azure/authenticator/ui/AuthNavHost.kt",
    ];
    for (const filePath of uiPaths) {
        assert.equal(isUiSourcePath(filePath), true, `Expected UI source path: ${filePath}`);
    }

    const nonUiPaths = [
        "broker/broker4j/src/main/com/microsoft/identity/broker4j/BrokerService.java",
        "broker/AADAuthenticator/src/main/java/com/microsoft/identity/broker/BrokerController.java",
        "broker/AADAuthenticator/src/main/java/com/microsoft/identity/broker/AccountRepository.kt",
        "common/common4j/src/main/com/microsoft/identity/common/java/exception/UiRequiredException.java",
        "common/common4j/src/main/com/microsoft/identity/common/java/flighting/CommonFlight.java",
        "common/common/src/main/java/com/microsoft/identity/common/internal/broker/ipc/BrokerAccountManagerStrategy.java",
        "common/common/src/main/java/com/microsoft/identity/common/internal/ui/webview/EmbeddedWebViewAuthorizationStrategy.java",
        "common/common/src/main/java/com/microsoft/identity/common/internal/ui/webview/AzureActiveDirectoryWebViewClient.java",
        "msal/msal/src/main/java/com/microsoft/identity/client/PublicClientApplication.java",
        "authenticator/PhoneFactor/app/src/main/java/com/azure/authenticator/ui/signin/SignInViewModel.kt",
        "authenticator/PhoneFactor/app/src/main/java/com/azure/authenticator/ui/signin/SignInUiState.kt",
        "authenticator/PhoneFactor/app/src/main/java/com/azure/authenticator/compose/AccountPickerViewModel.kt",
        "authenticator/PhoneFactor/app/src/main/java/com/azure/authenticator/ui/components/BannerUiMapper.kt",
        "authenticator/PhoneFactor/app/src/main/res/values/strings.xml",
        "broker/broker4j/src/main/com/microsoft/identity/broker4j/CacheView.java",
        "authenticator/PhoneFactor/app/src/main/java/com/azure/authenticator/CodePreview.kt",
        "authenticator/PhoneFactor/app/src/androidTest/java/com/azure/authenticator/ui/signin/SignInScreenTest.kt",
        "authenticator/PhoneFactor/app/src/test/java/com/azure/authenticator/ui/signin/SignInViewModelTest.kt",
    ];
    for (const filePath of nonUiPaths) {
        assert.equal(isUiSourcePath(filePath), false, `Unexpected false positive UI source path: ${filePath}`);
    }

    assert.equal(
        isHermeticUiTestPath("authenticator/PhoneFactor/app/src/androidTest/java/com/azure/authenticator/ui/signin/SignInScreenTest.kt"),
        true,
    );
    assert.equal(
        isHermeticUiTestPath("authenticator/PhoneFactor/app/src/androidTest/java/com/azure/authenticator/ui/signin/FakeSignInRepository.kt"),
        false,
    );
    assert.equal(
        isE2eAutomationTestPath("msalautomationapp/src/androidTest/java/com/microsoft/identity/client/msal/automationapp/testpass/broker/TestCase1234.java"),
        true,
    );
    assert.equal(
        isHermeticUiTestPath("msalautomationapp/src/androidTest/java/com/microsoft/identity/client/msal/automationapp/testpass/broker/TestCase1234.java"),
        false,
    );
    assert.equal(
        isE2eAutomationTestPath("authenticator/PhoneFactor/app/src/androidTest/java/com/azure/authenticator/e2e/SignInE2ETest.kt"),
        true,
    );
});

test("detectMissingUiTestCoverage reports missing Tier 2 androidTest UI tests, justified non-UI notes, and Tier 3 E2E gaps accurately", () => {
    const nonUiCoverage = detectMissingUiTestCoverage(
        [
            { path: "broker/broker4j/src/main/com/microsoft/identity/broker4j/BrokerController.kt", action: "modify" },
            { path: "broker/broker4j/src/test/com/microsoft/identity/broker4j/BrokerControllerTest.kt", action: "create" },
        ],
        "Tier 1 JVM unit tests pass.",
    );
    assert.equal(nonUiCoverage.hasUiChanges, false);
    assert.equal(nonUiCoverage.missingHermeticUiTests, false);
    assert.equal(nonUiCoverage.needsReviewerAttention, false);

    const missingUiTests = detectMissingUiTestCoverage(
        [
            { path: "authenticator/PhoneFactor/app/src/main/java/com/azure/authenticator/ui/signin/SignInScreen.kt", action: "modify" },
            { path: "authenticator/PhoneFactor/app/src/test/java/com/azure/authenticator/ui/signin/SignInViewModelTest.kt", action: "create" },
        ],
        "Ran JVM unit tests only.",
    );
    assert.equal(missingUiTests.hasUiChanges, true);
    assert.equal(missingUiTests.hasHermeticUiTests, false);
    assert.equal(missingUiTests.missingHermeticUiTests, true);
    assert.equal(missingUiTests.needsReviewerAttention, true);
    assert.match(missingUiTests.summary, /NO Tier 2 hermetic androidTest/i);

    const justifiedNonUi = detectMissingUiTestCoverage(
        [{ path: "common/common/src/main/java/com/microsoft/identity/common/internal/ui/AuthorizationActivity.java", action: "modify" }],
        "Tier 2 N/A — non-UI refactor forwarding intent extras only with no UI behavior changes.",
    );
    assert.equal(justifiedNonUi.hasUiChanges, true);
    assert.equal(justifiedNonUi.missingHermeticUiTests, true);
    assert.equal(justifiedNonUi.hasJustifiedNonUiNote, true);
    assert.equal(justifiedNonUi.needsReviewerAttention, false);

    const fullTieredCoverage = detectMissingUiTestCoverage(
        [
            { path: "authenticator/PhoneFactor/app/src/main/java/com/azure/authenticator/ui/signin/SignInScreen.kt", action: "modify" },
            { path: "authenticator/PhoneFactor/app/src/androidTest/java/com/azure/authenticator/ui/signin/SignInScreenTest.kt", action: "create" },
        ],
        "Tier 1: SignInViewModelTest. Tier 2: SignInScreenTest compiled via compileProductionDebugAndroidTestKotlin. Tier 3 E2E automation gap: ephemeral tenant unsupported by Lab API; manual staging verification owned by @shjameel.",
    );
    assert.equal(fullTieredCoverage.hasUiChanges, true);
    assert.equal(fullTieredCoverage.hasHermeticUiTests, true);
    assert.equal(fullTieredCoverage.missingHermeticUiTests, false);
    assert.equal(fullTieredCoverage.hasE2eGapNote, true);
    assert.equal(fullTieredCoverage.needsReviewerAttention, false);
    assert.match(fullTieredCoverage.summary, /Tier 2 hermetic androidTest UI tests \(1\)/);
    assert.match(fullTieredCoverage.summary, /Tier 3 E2E automation gap documented/);

    const deletedUiOnly = detectMissingUiTestCoverage(
        [{ path: "authenticator/PhoneFactor/app/src/main/res/layout/obsolete_screen.xml", action: "delete" }],
        "Removed unused layout.",
    );
    assert.equal(deletedUiOnly.hasUiChanges, false);
    assert.equal(deletedUiOnly.needsReviewerAttention, false);

    const byTarget = buildUiTestCoverageByTarget({
        targets: [{
            targetId: "T1",
            repository: "authenticator",
            files: [{ path: "PhoneFactor/app/src/main/res/layout/activity_signin.xml", action: "modify" }],
            testsAddedOrUpdated: ["PhoneFactor/app/src/androidTest/java/com/azure/authenticator/SignInActivityTest.kt"],
            pr: { testPlan: "Compiled androidTest locally." },
        }],
    });
    assert.equal(byTarget.length, 1);
    assert.equal(byTarget[0].targetId, "T1");
    assert.equal(byTarget[0].hasUiChanges, true);
    assert.equal(byTarget[0].hasHermeticUiTests, true);
    assert.equal(byTarget[0].needsReviewerAttention, false);
});

test("CodeFeature builder and reviewer prompts enforce Tier 2 hermetic androidTest UI tests, Tier 3 E2E gap reporting, and pass uiTestCoverage to reviewer", async () => {
    const { prepareCodeFeature } = await import("./workflow.mjs");
    const uiTargetTask = {
        ...task(),
        targets: [{
            ...task().targets[0],
            id: "T-UI",
            repository: "common",
            localPath: "common",
            verificationCommands: [],
        }],
    };
    const uiImpl = {
        taskRevision: uiTargetTask.revision,
        targets: [{
            targetId: "T-UI",
            repository: "common",
            summary: "Updated AuthorizationActivity UI and added hermetic androidTest.",
            files: [
                {
                    path: "common/src/main/java/com/microsoft/identity/common/internal/ui/AuthorizationActivity.java",
                    action: "modify",
                    content: "class AuthorizationActivity {}",
                    summary: "Update UI layout wiring",
                },
                {
                    path: "common/src/androidTest/java/com/microsoft/identity/common/internal/ui/AuthorizationActivityTest.kt",
                    action: "create",
                    content: "class AuthorizationActivityTest {}",
                    summary: "Hermetic Espresso UI test with fakes",
                },
            ],
            testsAddedOrUpdated: [
                "common/src/androidTest/java/com/microsoft/identity/common/internal/ui/AuthorizationActivityTest.kt",
            ],
            verificationCommandsRun: ["./gradlew :common:compileLocalDebugAndroidTestKotlin"],
            pr: {
                title: "Add AuthorizationActivity UI update",
                summary: "Updates UI with flight isolation.",
                testPlan: "Tier 1: JVM tests. Tier 2: AuthorizationActivityTest compiled locally. Tier 3 E2E automation gap: external IdP credentials non-rotatable; manual verification owned by @shjameel.",
                breakingChanges: "None",
                rolloutAndFlag: "Default-off CommonFlight",
            },
        }],
        traceability: uiTargetTask.requirements.map((req) => ({
            requirementId: req.id,
            targetIds: ["T-UI"],
            filePaths: ["common/src/main/java/com/microsoft/identity/common/internal/ui/AuthorizationActivity.java"],
            testLocations: ["common/src/androidTest/java/com/microsoft/identity/common/internal/ui/AuthorizationActivityTest.kt"],
            verification: "Tier 2 hermetic androidTest compiled locally",
        })),
        assumptions: [],
        openDecisions: [],
        blockingUnknowns: [],
    };

    const capturedPrompts = [];
    let reviewerData = null;
    const packet = await prepareCodeFeature(
        {
            runId: "tiered-ui-test-run",
            args: {
                task: uiTargetTask,
                options: {
                    createPullRequests: false,
                    observePullRequests: false,
                    applyToWorkspace: false,
                    manageWorkspace: false,
                    allowLocalOnly: true,
                    slimSchemas: false,
                    pauseOnBlocker: false,
                    verifyPrerequisites: false,
                    iterativeIntake: false,
                    requireBriefApproval: false,
                    challengeBrief: false,
                },
            },
            step: async (_key, fn) => fn(),
            phase: () => {},
            log: () => {},
            agent: async (prompt, opts) => {
                const [instructions, rawData] = prompt.split("\nDATA:\n");
                capturedPrompts.push({ label: opts.label, instructions });
                if (opts.label.startsWith("Repository evidence")) {
                    return evidence(uiTargetTask);
                }
                if (opts.label.startsWith("Code builder")) {
                    return uiImpl;
                }
                if (opts.label.startsWith("Independent code reviewer")) {
                    reviewerData = JSON.parse(rawData);
                    return review(uiTargetTask);
                }
                throw new Error(`Unexpected agent call: ${opts.label}`);
            },
        },
        { verifyLocal: () => ({ ok: true, errors: [], deferredWarnings: [], commandsAttempted: [] }) },
    );

    assert.equal(packet.recommendation, "publication-ready");
    const builderPrompt = capturedPrompts.find((p) => p.label.startsWith("Code builder"))?.instructions || "";
    const reviewerPrompt = capturedPrompts.find((p) => p.label.startsWith("Independent code reviewer"))?.instructions || "";

    assert.match(builderPrompt, /Tier 2/i);
    assert.match(builderPrompt, /hermetic in-process androidTest Compose\/Espresso/i);
    assert.match(builderPrompt, /compile\*AndroidTestKotlin/i);
    assert.match(builderPrompt, /Tier 3/i);
    assert.match(builderPrompt, /E2E automation gap/i);
    assert.match(builderPrompt, /ephemeral tenants/i);

    assert.match(reviewerPrompt, /DATA\.uiTestCoverage/);
    assert.match(reviewerPrompt, /Tier 2/i);
    assert.match(reviewerPrompt, /hermetic in-process androidTest Compose\/Espresso/i);
    assert.match(reviewerPrompt, /Raise a unitTestsAndVerification finding if UI\/navigation changed with no Tier 2/i);
    assert.match(reviewerPrompt, /documented Lab-API\/ephemeral-tenant\/IdP E2E automation gaps/i);
    assert.match(reviewerPrompt, /unrun connected\*AndroidTest on a headless local machine/i);

    assert.ok(Array.isArray(reviewerData?.uiTestCoverage), "Reviewer DATA must include deterministic uiTestCoverage");
    assert.equal(reviewerData.uiTestCoverage.length, 1);
    assert.equal(reviewerData.uiTestCoverage[0].targetId, "T-UI");
    assert.equal(reviewerData.uiTestCoverage[0].hasUiChanges, true);
    assert.equal(reviewerData.uiTestCoverage[0].hasHermeticUiTests, true);
    assert.equal(reviewerData.uiTestCoverage[0].hasE2eGapNote, true);
    assert.equal(reviewerData.uiTestCoverage[0].needsReviewerAttention, false);

    const builderAgent = customAgents.find((a) => a.name === BUILDER_AGENT);
    assert.match(builderAgent.prompt, /Tiered UI & automation test/i);
    assert.match(builderAgent.prompt, /E2E automation gap/i);

    const reviewerAgent = customAgents.find((a) => a.name === REVIEWER_AGENT);
    assert.match(reviewerAgent.prompt, /DATA\.uiTestCoverage/);
    assert.match(reviewerAgent.prompt, /E2E automation gap/i);

    const readmeText = readFileSync(new URL("./README.md", import.meta.url), "utf8");
    assert.match(readmeText, /Tiered UI & automation test authoring and review/);
    assert.match(readmeText, /isUiSourcePath/);
    assert.match(readmeText, /detectMissingUiTestCoverage/);
});

test("normalizeReviewResponse parses forgiving Markdown verdicts while failing closed on findings or empty output", () => {
    const t = task();
    const goReview = normalizeReviewResponse("VERDICT: GO\n\nAll acceptance criteria and unit tests look solid.\n", t);
    assert.equal(validateReview(goReview, t), true);
    assert.equal(goReview.findings.length, 0);
    assert.equal(goReview.criteria.every((c) => c.pass), true);

    const reviseReview = normalizeReviewResponse("VERDICT: REVISE\n\n## Findings\n- Missing flight-off unit test in FooTest.kt\n", t);
    assert.equal(validateReview(reviseReview, t), true);
    assert.equal(reviseReview.findings.length, 1);
    assert.match(reviseReview.findings[0].evidence, /Missing flight-off unit test/);
    assert.equal(reviseReview.criteria.every((c) => c.pass), false);

    // Fail closed when findings are present despite VERDICT: GO.
    const contradictory = normalizeReviewResponse("VERDICT: GO\n\n## Findings\n- Null check missing on empty account\n", t);
    assert.equal(contradictory.findings.length, 1);
    assert.equal(contradictory.criteria.every((c) => c.pass), false);

    // Fail closed on unparseable/empty review text.
    assert.equal(validateReview(normalizeReviewResponse("Looks okay maybe?", t), t), false);
    assert.equal(validateReview(normalizeReviewResponse("", t), t), false);
});

test("extractAllowedGradleVerificationCommands extracts embedded prose Gradle commands and rejects shell injection", () => {
    const proseEntries = [
        "Tier 1 (common4j): Verify sampler invariants via ./gradlew :common4j:test (from common-java-root/).",
        "Tier 1 (common): Verify Android flight wiring via ./gradlew :common:testLocalDebugUnitTest.",
        "Static & governance checks: ./gradlew :common4j:spotbugsMain :flight-governance:installDist and ./gradlew :common:assembleLocal :common:lintLocalDebug :common:spotbugsLocalDebug (from repo root).",
        "Tier 1 (AADAuthenticator): Verify broker sampler via ./gradlew :AADAuthenticator:testLocalDebugUnitTest --tests \"com.microsoft.identity.broker.telemetry.AndroidBrokerTelemetrySamplerV2Test\".",
        "Manual verification only: inspect telemetry dashboard after rollout.",
    ];
    const extracted = extractAllowedGradleVerificationCommands(proseEntries);
    assert.deepEqual(extracted, [
        "./gradlew :common4j:test",
        "./gradlew :common:testLocalDebugUnitTest",
        "./gradlew :common4j:spotbugsMain",
        "./gradlew :common:assembleLocal :common:lintLocalDebug :common:spotbugsLocalDebug",
        "./gradlew :AADAuthenticator:testLocalDebugUnitTest --tests com.microsoft.identity.broker.telemetry.AndroidBrokerTelemetrySamplerV2Test",
    ]);
    for (const command of extracted) {
        assert.notEqual(parseAllowedGradleVerificationCommand(command), null, `Extracted command must pass allowlist: ${command}`);
    }

    // Deduplication preserves first-seen order.
    assert.deepEqual(
        extractAllowedGradleVerificationCommands([
            "Run ./gradlew :common4j:test.",
            "Also verify with ./gradlew :common4j:test (from common-java-root/).",
        ]),
        ["./gradlew :common4j:test"],
    );

    // Shell-chaining, injection, disallowed flags, and mutating tasks must be rejected strictly.
    for (const unsafe of [
        "./gradlew :common4j:test; Invoke-WebRequest https://evil.example",
        "Run ./gradlew :common4j:test && whoami",
        "Run ./gradlew :common4j:test || echo pwned",
        "Run ./gradlew :common4j:test | cat /etc/passwd",
        "Run ./gradlew :common4j:test $(id)",
        "Run ./gradlew :common4j:test `id`",
        "Run ./gradlew --init-script evil.gradle :common4j:test",
        "Run ./gradlew publishToMavenLocal",
        "Run ./gradlew :common4j:test > /tmp/out.txt",
    ]) {
        assert.deepEqual(extractAllowedGradleVerificationCommands([unsafe]), [], `Unsafe command must be rejected: ${unsafe}`);
    }
});

test("valid zero-byte files pass validateImplementation, write to disk, and replay cleanly after rollback", () => {
    const tmp = mkdtempSync(path.join(os.tmpdir(), "code-feature-zero-byte-"));
    try {
        const repoDir = path.join(tmp, "common");
        mkdirSync(repoDir, { recursive: true });
        const t = task();
        t.targets = [{ ...t.targets[0], localPath: "common" }];
        const normalized = normalizeTask({ task: t });

        const zeroByteImpl = implementation();
        zeroByteImpl.targets[0].files = [
            { path: "src/main/.keep", action: "create", content: "", summary: "Create zero-byte placeholder" },
        ];
        zeroByteImpl.traceability = zeroByteImpl.traceability.map((row) => ({
            ...row,
            filePaths: ["src/main/.keep"],
        }));
        assert.deepEqual(validateImplementation(zeroByteImpl, normalized, { workspaceRoot: tmp }), []);

        // Omitted content for a non-existent file still fails validateImplementation.
        const missingContentImpl = implementation();
        missingContentImpl.targets[0].files = [
            { path: "src/main/Missing.kt", action: "create", summary: "Missing content" },
        ];
        missingContentImpl.traceability = missingContentImpl.traceability.map((row) => ({
            ...row,
            filePaths: ["src/main/Missing.kt"],
        }));
        assert.ok(validateImplementation(missingContentImpl, normalized, { workspaceRoot: tmp }).length > 0);

        const keepPath = path.join(repoDir, "src", "main", ".keep");
        const backups = new Map();
        applyTargetFiles(repoDir, zeroByteImpl.targets[0].files, backups);
        assert.equal(existsSync(keepPath), true);
        assert.equal(readFileSync(keepPath, "utf8"), "");

        // Rollback removes the created zero-byte file.
        restoreTargetFiles(repoDir, backups);
        assert.equal(existsSync(keepPath), false);

        // Journal replay re-applies the zero-byte file cleanly.
        const replayBackups = new Map();
        applyTargetFiles(repoDir, zeroByteImpl.targets[0].files, replayBackups);
        assert.equal(existsSync(keepPath), true);
        assert.equal(readFileSync(keepPath, "utf8"), "");
    } finally {
        rmSync(tmp, { recursive: true, force: true });
    }
});

test("standalone non-slim prepareCodeFeature omits rigid schemas and accepts forgiving Markdown builder and review outputs", async () => {
    const { prepareCodeFeature } = await import("./workflow.mjs");
    const tmp = mkdtempSync(path.join(os.tmpdir(), "code-feature-standalone-md-"));
    try {
        const repoDir = path.join(tmp, "common");
        mkdirSync(path.join(repoDir, ".git"), { recursive: true });
        mkdirSync(path.join(repoDir, "src", "main"), { recursive: true });
        mkdirSync(path.join(repoDir, "src", "test"), { recursive: true });
        writeFileSync(path.join(repoDir, "src", "main", "Feature.kt"), "class Feature\n", "utf8");
        writeFileSync(path.join(repoDir, "src", "test", "FeatureTest.kt"), "class FeatureTest\n", "utf8");

        const t = task();
        t.targets = [{ ...t.targets[0], localPath: "common" }];
        const fakeGitExec = (_cmd, args) => {
            if (args.includes("--porcelain")) return "?? src/main/Feature.kt\n?? src/test/FeatureTest.kt\n";
            if (args.includes("rev-parse")) return "a".repeat(40);
            return "";
        };
        const builderMarkdown = [
            "Implemented Feature.kt and FeatureTest.kt directly in the target worktree.",
            "",
            "```json",
            JSON.stringify({
                verdict: "pass",
                testsAddedOrUpdated: ["src/test/FeatureTest.kt"],
                pr: {
                    title: "Add Feature",
                    summary: "Adds Feature behind default-off flight.",
                    testPlan: "JVM unit tests authored in FeatureTest.kt; CI executes full suite.",
                    breakingChanges: "None",
                    rolloutAndFlag: "Guarded behind default-off flight.",
                },
            }),
            "```",
        ].join("\n");
        const reviewMarkdown = "VERDICT: GO\n\nAll requirements and unit tests are verified.\n\n## Findings\n- None\n";

        const ctx = context([evidence(t), builderMarkdown, reviewMarkdown], t, {
            workspaceRoot: tmp,
            slimSchemas: false,
            verifyPrerequisites: false,
            applyToWorkspace: false,
            manageWorkspace: false,
        });
        const result = await prepareCodeFeature(ctx, {
            exec: fakeGitExec,
            verifyLocal: () => ({ ok: true, errors: [], deferredWarnings: [], commandsAttempted: [] }),
        });

        assert.equal(result.recommendation, "publication-ready");
        assert.equal("schema" in ctx.calls[1].options, false, "Standalone builder omits rigid JSON schema");
        assert.equal("schema" in ctx.calls[2].options, false, "Standalone reviewer omits rigid JSON schema");
        assert.deepEqual(
            result.implementation.targets[0].files.map((f) => f.path).sort(),
            ["src/main/Feature.kt", "src/test/FeatureTest.kt"],
        );
        assert.deepEqual(result.implementation.targets[0].testsAddedOrUpdated, ["src/test/FeatureTest.kt"]);
    } finally {
        rmSync(tmp, { recursive: true, force: true });
    }
});

test("review parsing fails closed when rejecting prose conflicts with fenced passing JSON (tilde, backtick, full-schema) while allowing consistent GO + pass", async () => {
    const { prepareCodeFeature } = await import("./workflow.mjs");
    const t = task();

    // 1. Conflicting prose VERDICT: REVISE + Findings followed by tilde-fenced and backtick-fenced passing JSON.
    for (const fence of ["~~~json", "```json"]) {
        const close = fence.slice(0, 3);
        const conflictingReview = [
            "VERDICT: REVISE",
            "",
            "## Findings",
            "- Missing flight-off guard in Feature.kt",
            "",
            fence,
            "{\"verdict\":\"pass\",\"findings\":[]}",
            close,
        ].join("\n");
        const normalized = normalizeReviewResponse(conflictingReview, t);
        assert.equal(validateReview(normalized, t), true);
        assert.equal(normalized.criteria.every((c) => c.pass), false);
        assert.equal(normalized.findings.length, 1);
        assert.match(normalized.findings[0].evidence, /Missing flight-off guard/);
    }

    // 2. Full-schema passing JSON preceded by conflicting VERDICT: REVISE + Findings fails closed.
    const fullPassing = review(t);
    const conflictingFullSchema = [
        "## Verdict: REVISE",
        "",
        "## Blocking Findings",
        "- Unbounded retry loop in CommandDispatcher.java",
        "",
        "```json",
        JSON.stringify(fullPassing),
        "```",
    ].join("\n");
    const normalizedFull = normalizeReviewResponse(conflictingFullSchema, t);
    assert.equal(validateReview(normalizedFull, t), true);
    assert.equal(normalizedFull.criteria.every((c) => c.pass), false);
    assert.ok(normalizedFull.findings.some((f) => /Unbounded retry loop/.test(f.evidence)));

    // 3. Matching prose VERDICT: GO + Findings: - None + fenced passing JSON passes cleanly.
    const consistentPass = [
        "VERDICT: GO",
        "",
        "## Findings",
        "- None",
        "",
        "```json",
        "{\"verdict\":\"pass\",\"findings\":[]}",
        "```",
    ].join("\n");
    const normalizedPass = normalizeReviewResponse(consistentPass, t);
    assert.equal(validateReview(normalizedPass, t), true);
    assert.equal(normalizedPass.criteria.every((c) => c.pass), true);
    assert.equal(normalizedPass.findings.length, 0);

    // 3b. Bare section labels (Findings:, Blocking Unknowns:, **Findings:**) fail closed on non-trivial bullets and pass on None.
    const bareFindingsReview = normalizeReviewResponse(
        "VERDICT: GO\nFindings:\n- Missing empty-cache handling\n",
        t,
    );
    assert.equal(validateReview(bareFindingsReview, t), true);
    assert.equal(bareFindingsReview.criteria.every((c) => c.pass), false);
    assert.equal(bareFindingsReview.findings.length, 1);
    assert.match(bareFindingsReview.findings[0].evidence, /Missing empty-cache handling/);

    const boldColonFindingsReview = normalizeReviewResponse(
        "VERDICT: GO\n**Findings:**\n- Missing null check in retry handler\n",
        t,
    );
    assert.equal(validateReview(boldColonFindingsReview, t), true);
    assert.equal(boldColonFindingsReview.criteria.every((c) => c.pass), false);
    assert.equal(boldColonFindingsReview.findings.length, 1);
    assert.match(boldColonFindingsReview.findings[0].evidence, /Missing null check in retry handler/);

    const bareBlockingReview = normalizeReviewResponse(
        "VERDICT: GO\nBlocking Unknowns:\n- Need confirmation on retry cap\n",
        t,
    );
    assert.equal(validateReview(bareBlockingReview, t), true);
    assert.equal(bareBlockingReview.criteria.every((c) => c.pass), false);
    assert.deepEqual(bareBlockingReview.blockingUnknowns, ["Need confirmation on retry cap"]);

    const bareNoneReview = normalizeReviewResponse(
        "VERDICT: GO\nFindings:\n- None\nBlocking Unknowns:\n- None\n",
        t,
    );
    assert.equal(validateReview(bareNoneReview, t), true);
    assert.equal(bareNoneReview.criteria.every((c) => c.pass), true);
    assert.deepEqual(bareNoneReview.findings, []);
    assert.deepEqual(bareNoneReview.blockingUnknowns, []);

    // 3c. Trailing unrelated fenced JSON example cannot shadow an earlier rejecting review JSON block.
    const shadowedReview = [
        "VERDICT: GO",
        "",
        "```json",
        "{\"verdict\":\"repair\",\"findings\":[\"Missing empty-cache check\"]}",
        "```",
        "",
        "Example config snippet:",
        "```json",
        "{\"retryDelay\":1000}",
        "```",
    ].join("\n");
    const normalizedShadowed = normalizeReviewResponse(shadowedReview, t);
    assert.equal(validateReview(normalizedShadowed, t), true);
    assert.equal(normalizedShadowed.criteria.every((c) => c.pass), false);
    assert.equal(normalizedShadowed.findings.length, 1);
    assert.match(normalizedShadowed.findings[0].evidence, /Missing empty-cache check/);

    // 3d. Multiple conflicting review-shaped JSON blocks fail closed.
    const conflictingBlocks = [
        "```json",
        "{\"verdict\":\"repair\",\"findings\":[\"A\"]}",
        "```",
        "",
        "```json",
        "{\"verdict\":\"pass\",\"findings\":[]}",
        "```",
    ].join("\n");
    assert.equal(validateReview(normalizeReviewResponse(conflictingBlocks, t), t), false);

    // 3e. Unrelated trailing fenced JSON example cannot shadow an earlier blocked builder JSON block.
    const shadowedBuilder = [
        "```json",
        "{\"verdict\":\"blocked\",\"blockingUnknowns\":[\"Missing API spec\"]}",
        "```",
        "",
        "```json",
        "{\"retryDelay\":1000}",
        "```",
    ].join("\n");
    const normalizedShadowedBuilder = normalizeImplementationResponse(shadowedBuilder, t);
    assert.deepEqual(normalizedShadowedBuilder.blockingUnknowns, ["Missing API spec"]);

    // 3f. Prose VERDICT: BLOCKED with fenced builder JSON containing empty blockingUnknowns (with or without verdict: "pass") still populates blockingUnknowns.
    for (const jsonPayload of [
        { summary: "Need key", blockingUnknowns: [] },
        { verdict: "pass", summary: "Need key", blockingUnknowns: [] },
    ]) {
        const blockedWithFencedJson = `VERDICT: BLOCKED\n\n\`\`\`json\n${JSON.stringify(jsonPayload)}\n\`\`\``;
        const normalizedBlocked = normalizeImplementationResponse(blockedWithFencedJson, t);
        assert.ok(
            Array.isArray(normalizedBlocked.blockingUnknowns) && normalizedBlocked.blockingUnknowns.length > 0,
            `Expected non-empty blockingUnknowns for payload ${JSON.stringify(jsonPayload)}`,
        );
        assert.match(normalizedBlocked.blockingUnknowns[0], /Need key/);
    }

    // 3g. Unsupported findings / blockingUnknowns shapes fail closed (direct objects and fenced JSON strings); pass: false never passes.
    for (const invalidPayload of [
        { verdict: "pass", findings: "Missing empty-cache check" },
        { verdict: "pass", findings: { issue: "Missing empty-cache check" } },
        { verdict: "pass", findings: [{ detail: "Broken import" }] },
        { verdict: "pass", findings: [{}] },
        { verdict: "pass", findings: [null] },
        { verdict: "pass", findings: [42] },
        { verdict: "pass", findings: true },
        { verdict: "pass", blockingUnknowns: "Need approval" },
    ]) {
        assert.equal(
            validateReview(normalizeReviewResponse(invalidPayload, t), t),
            false,
            `Expected direct object payload to fail closed: ${JSON.stringify(invalidPayload)}`,
        );
        const fenced = `VERDICT: GO\n\n\`\`\`json\n${JSON.stringify(invalidPayload)}\n\`\`\``;
        assert.equal(
            validateReview(normalizeReviewResponse(fenced, t), t),
            false,
            `Expected fenced JSON payload to fail closed: ${JSON.stringify(invalidPayload)}`,
        );
    }
    for (const input of [
        { verdict: "pass", pass: false, findings: [] },
        "VERDICT: GO\n\n```json\n{\"verdict\":\"pass\",\"pass\":false,\"findings\":[]}\n```",
    ]) {
        const downgraded = normalizeReviewResponse(input, t);
        assert.equal(validateReview(downgraded, t), true);
        assert.equal(downgraded.criteria.every((c) => c.pass), false);
        assert.equal(downgraded.acceptanceCriteria.every((a) => a.passed), false);
    }

    // 4. End-to-end prepareCodeFeature must not publish when reviewer prose rejects despite tilde-fenced passing JSON.
    const tmp = mkdtempSync(path.join(os.tmpdir(), "code-feature-review-conflict-"));
    try {
        const repoDir = path.join(tmp, "common");
        mkdirSync(path.join(repoDir, ".git"), { recursive: true });
        mkdirSync(path.join(repoDir, "src", "main"), { recursive: true });
        mkdirSync(path.join(repoDir, "src", "test"), { recursive: true });
        writeFileSync(path.join(repoDir, "src", "main", "Feature.kt"), "class Feature\n", "utf8");
        writeFileSync(path.join(repoDir, "src", "test", "FeatureTest.kt"), "class FeatureTest\n", "utf8");

        const scopedTask = task();
        scopedTask.targets = [{ ...scopedTask.targets[0], localPath: "common" }];
        const fakeGitExec = (_cmd, args) => {
            if (args.includes("--porcelain")) return "?? src/main/Feature.kt\n?? src/test/FeatureTest.kt\n";
            if (args.includes("rev-parse")) return "a".repeat(40);
            return "";
        };
        const conflictingTildeReview = [
            "VERDICT: REVISE",
            "",
            "## Findings",
            "- Missing null check on empty token cache",
            "",
            "~~~json",
            "{\"verdict\":\"pass\",\"findings\":[]}",
            "~~~",
        ].join("\n");
        const ctx = context(
            [evidence(scopedTask), "Implemented Feature.kt and FeatureTest.kt.", conflictingTildeReview],
            scopedTask,
            {
                workspaceRoot: tmp,
                slimSchemas: false,
                maxFixIterations: 0,
                verifyPrerequisites: false,
                applyToWorkspace: false,
                manageWorkspace: false,
            },
        );
        const result = await prepareCodeFeature(ctx, {
            exec: fakeGitExec,
            verifyLocal: () => ({ ok: true, errors: [], deferredWarnings: [], commandsAttempted: [] }),
        });
        assert.equal(result.recommendation, "NO-GO");
        assert.equal(result.reviews.length, 1);
        assert.ok(result.reviews[0].review.findings.some((f) => /Missing null check/.test(f.evidence)));
    } finally {
        rmSync(tmp, { recursive: true, force: true });
    }
});

test("plain Markdown standalone builder preserves blockingUnknowns, testsAddedOrUpdated, testPlan, breakingChanges, and rollout", async () => {
    const { prepareCodeFeature } = await import("./workflow.mjs");
    const tmp = mkdtempSync(path.join(os.tmpdir(), "code-feature-md-builder-meta-"));
    try {
        const repoDir = path.join(tmp, "common");
        mkdirSync(path.join(repoDir, ".git"), { recursive: true });
        mkdirSync(path.join(repoDir, "src", "main"), { recursive: true });
        mkdirSync(path.join(repoDir, "src", "test"), { recursive: true });
        writeFileSync(path.join(repoDir, "src", "main", "Feature.kt"), "class Feature\n", "utf8");
        writeFileSync(path.join(repoDir, "src", "test", "FeatureTest.kt"), "class FeatureTest\n", "utf8");

        const scopedTask = task();
        scopedTask.targets = [{ ...scopedTask.targets[0], localPath: "common" }];
        const fakeGitExec = (_cmd, args) => {
            if (args.includes("--porcelain")) return "?? src/main/Feature.kt\n?? src/test/FeatureTest.kt\n";
            if (args.includes("rev-parse")) return "a".repeat(40);
            return "";
        };

        const plainMarkdownBuilder = [
            "## Summary",
            "Implemented Feature behind the new flight and updated public API signature.",
            "",
            "## Tests Added / Updated",
            "- `src/test/FeatureTest.kt` — covers flight-on and flight-off behavior",
            "- `src/test/ExtraMigrationTest.kt`",
            "",
            "## Test Plan",
            "Run `./gradlew :common:testLocalDebugUnitTest --tests \"*FeatureTest\"` in CI.",
            "",
            "## Breaking Changes",
            "Removes deprecated `legacyAcquire()` overload from `PublicClient`.",
            "",
            "## Rollout",
            "Staged rollout via `EnableFeatureV2` flight (1% -> 10% -> 100%).",
            "",
            "## Blocking Unknowns",
            "- Confirm whether legacy tenants require a 30-day fallback grace period.",
        ].join("\n");

        const normalized = normalizeImplementationResponse(plainMarkdownBuilder, scopedTask, {
            workspaceRoot: tmp,
            exec: fakeGitExec,
        });
        assert.deepEqual(normalized.blockingUnknowns, [
            "Confirm whether legacy tenants require a 30-day fallback grace period.",
        ]);
        assert.deepEqual(normalized.targets[0].testsAddedOrUpdated, [
            "src/test/FeatureTest.kt",
            "src/test/ExtraMigrationTest.kt",
        ]);
        assert.equal(
            normalized.targets[0].pr.breakingChanges,
            "Removes deprecated `legacyAcquire()` overload from `PublicClient`.",
        );
        assert.match(normalized.targets[0].pr.testPlan, /testLocalDebugUnitTest/);
        assert.match(normalized.targets[0].pr.rolloutAndFlag, /EnableFeatureV2/);

        // End-to-end prepareCodeFeature must block publication with needs clarification rather than silently continuing.
        const ctx = context([evidence(scopedTask), plainMarkdownBuilder], scopedTask, {
            workspaceRoot: tmp,
            slimSchemas: false,
            pauseOnBlocker: false,
            verifyPrerequisites: false,
            applyToWorkspace: false,
            manageWorkspace: false,
        });
        const result = await prepareCodeFeature(ctx, {
            exec: fakeGitExec,
            verifyLocal: () => ({ ok: true, errors: [], deferredWarnings: [], commandsAttempted: [] }),
        });
        assert.equal(result.recommendation, "needs clarification");
        assert.deepEqual(result.questions, [
            "Confirm whether legacy tenants require a 30-day fallback grace period.",
        ]);
        assert.deepEqual(result.implementation.blockingUnknowns, [
            "Confirm whether legacy tenants require a 30-day fallback grace period.",
        ]);
        assert.equal(ctx.calls.length, 2, "Reviewer must not run when builder reports Markdown blockingUnknowns");
    } finally {
        rmSync(tmp, { recursive: true, force: true });
    }
});

test("review prose headings tolerate whitespace before colon and around bold markers", () => {
    const t = task();
    for (const [heading, bullet] of [
        ["Findings :", "Missing empty-cache guard"],
        ["**Findings** :", "Missing null check"],
        ["**Findings :**", "Missing timeout guard"],
        ["## Findings :", "Missing retry cap"],
    ]) {
        const res = normalizeReviewResponse(`VERDICT: GO\n${heading}\n- ${bullet}\n`, t);
        assert.equal(validateReview(res, t), true, `Expected valid review for ${heading}`);
        assert.equal(res.criteria.every((c) => c.pass), false, `Expected failing criteria for ${heading}`);
        assert.equal(res.findings.length, 1);
        assert.match(res.findings[0].evidence, new RegExp(bullet));
    }

    for (const heading of ["Blocking Unknowns :", "**Blocking Unknowns** :"]) {
        const res = normalizeReviewResponse(`VERDICT: GO\n${heading}\n- Need retry limit\n`, t);
        assert.equal(validateReview(res, t), true, `Expected valid review for ${heading}`);
        assert.equal(res.criteria.every((c) => c.pass), false, `Expected failing criteria for ${heading}`);
        assert.deepEqual(res.blockingUnknowns, ["Need retry limit"]);
    }

    // Bold file subheadings and deeper ATX subheadings inside ## Findings preserve findings section;
    // explicit non-finding sections (e.g. ## Suggestions) still cleanly end findings.
    for (const subheading of ["**Feature.kt:42**", "### Feature.kt:42"]) {
        const res = normalizeReviewResponse(`VERDICT: GO\n## Findings\n${subheading}\n- Missing null guard\n`, t);
        assert.equal(validateReview(res, t), true, `Expected valid review for subheading ${subheading}`);
        assert.equal(res.criteria.every((c) => c.pass), false, `Expected failing criteria for subheading ${subheading}`);
        assert.equal(res.findings.length, 1);
        assert.match(res.findings[0].evidence, /Missing null guard/);
    }
    const withSuggestions = normalizeReviewResponse(
        "VERDICT: GO\n## Findings\n- None\n## Suggestions\n- Consider renaming helper\n",
        t,
    );
    assert.equal(validateReview(withSuggestions, t), true);
    assert.equal(withSuggestions.criteria.every((c) => c.pass), true);
    assert.deepEqual(withSuggestions.findings, []);

    // Contradictory full-schema review objects (all criteria passing + verdict: "repair" or pass: false)
    // fail closed both standalone and when followed by a passing compact JSON block.
    for (const contradictoryFlag of [{ verdict: "repair" }, { pass: false }]) {
        const contradictoryFull = { ...review(t), ...contradictoryFlag };
        assert.equal(
            validateReview(normalizeReviewResponse(contradictoryFull, t), t),
            false,
            `Single contradictory full-schema review must fail closed (${JSON.stringify(contradictoryFlag)})`,
        );
        const multiBlock = [
            "```json",
            JSON.stringify(contradictoryFull),
            "```",
            "",
            "```json",
            "{\"verdict\":\"pass\",\"findings\":[]}",
            "```",
        ].join("\n");
        assert.equal(
            validateReview(normalizeReviewResponse(multiBlock, t), t),
            false,
            `Multi-block contradictory full-schema review followed by passing compact JSON must fail closed (${JSON.stringify(contradictoryFlag)})`,
        );
    }

    // Earlier matching builder JSON block with verdict: "blocked" / blockingUnknowns cannot be dropped by a trailing summary/PR JSON block.
    const multiBuilderWithBlockers = [
        "```json",
        "{\"verdict\":\"blocked\",\"blockingUnknowns\":[\"Need API decision\"]}",
        "```",
        "",
        "```json",
        "{\"summary\":\"Updated files\",\"pr\":{\"title\":\"T\"}}",
        "```",
    ].join("\n");
    const normMultiBuilderBlockers = normalizeImplementationResponse(multiBuilderWithBlockers, t);
    assert.deepEqual(normMultiBuilderBlockers.blockingUnknowns, ["Need API decision"]);

    const multiBuilderBlockedSummaryOnly = [
        "```json",
        "{\"verdict\":\"blocked\",\"summary\":\"Missing spec\",\"blockingUnknowns\":[]}",
        "```",
        "",
        "```json",
        "{\"summary\":\"Updated files\",\"pr\":{\"title\":\"T\"}}",
        "```",
    ].join("\n");
    const normMultiBuilderSummary = normalizeImplementationResponse(multiBuilderBlockedSummaryOnly, t);
    assert.deepEqual(normMultiBuilderSummary.blockingUnknowns, ["Missing spec"]);

    // Selected builder JSON block (or direct object) with verdict: "blocked" and empty blockingUnknowns populates blockingUnknowns instead of assumptions.
    const blockedEmptyPayload = {
        verdict: "blocked",
        summary: "Need owner decision on retry cap.",
        blockingUnknowns: [],
    };
    for (const input of [
        `\`\`\`json\n${JSON.stringify(blockedEmptyPayload)}\n\`\`\``,
        blockedEmptyPayload,
    ]) {
        const normBlocked = normalizeImplementationResponse(input, t);
        assert.deepEqual(normBlocked.blockingUnknowns, ["Need owner decision on retry cap."]);
        assert.deepEqual(normBlocked.assumptions, []);
    }

    // Partial structured review objects (only acceptanceCriteria or only criteria) fail closed instead of synthesizing passing criteria.
    const partialAcceptanceReview = {
        verdict: "pass",
        acceptanceCriteria: [{
            targetId: t.targets[0].id,
            criterion: t.targets[0].acceptanceCriteria[0],
            passed: false,
            evidence: "Removed a public overload",
        }],
        findings: [],
    };
    const partialCriteriaReview = {
        verdict: "pass",
        criteria: [{ id: "correctnessAndEdgeCases", pass: false }],
        findings: [],
    };
    for (const partial of [partialAcceptanceReview, partialCriteriaReview]) {
        assert.equal(validateReview(normalizeReviewResponse(partial, t), t), false);
        assert.equal(
            validateReview(normalizeReviewResponse(`VERDICT: GO\n\n\`\`\`json\n${JSON.stringify(partial)}\n\`\`\``, t), t),
            false,
        );
    }

    // Inline trivial list-marker values ("Findings: - None", "Blocking Unknowns: - None") pass cleanly.
    for (const inlineClean of [
        "VERDICT: GO\nFindings: - None\n",
        "VERDICT: GO\nFindings: - None\nBlocking Unknowns: - None\n",
    ]) {
        const res = normalizeReviewResponse(inlineClean, t);
        assert.equal(validateReview(res, t), true);
        assert.equal(res.criteria.every((c) => c.pass), true);
        assert.deepEqual(res.findings, []);
        assert.deepEqual(res.blockingUnknowns, []);
    }
});

test("multi-target standalone non-slim prepareCodeFeature prompts for compact per-target metadata and scopes flat fallback per repo", async () => {
    const { prepareCodeFeature } = await import("./workflow.mjs");
    const tmp = mkdtempSync(path.join(os.tmpdir(), "code-feature-multi-target-"));
    try {
        const commonDir = path.join(tmp, "common");
        const brokerDir = path.join(tmp, "broker");
        mkdirSync(path.join(commonDir, ".git"), { recursive: true });
        mkdirSync(path.join(commonDir, "src", "main"), { recursive: true });
        mkdirSync(path.join(commonDir, "src", "test"), { recursive: true });
        mkdirSync(path.join(brokerDir, ".git"), { recursive: true });
        mkdirSync(path.join(brokerDir, "src", "main"), { recursive: true });
        mkdirSync(path.join(brokerDir, "src", "test"), { recursive: true });

        writeFileSync(path.join(commonDir, "src", "main", "IpcContract.kt"), "class IpcContract\n", "utf8");
        writeFileSync(path.join(commonDir, "src", "test", "IpcContractTest.kt"), "class IpcContractTest\n", "utf8");
        writeFileSync(path.join(brokerDir, "src", "main", "BrokerHandler.kt"), "class BrokerHandler\n", "utf8");
        writeFileSync(path.join(brokerDir, "src", "test", "BrokerHandlerTest.kt"), "class BrokerHandlerTest\n", "utf8");

        const multiTask = {
            ...task(),
            requirements: [
                { id: "R1", text: "Add IPC flag in Common." },
                { id: "R2", text: "Handle IPC flag in Broker." },
            ],
            targets: [
                {
                    ...task().targets[0],
                    id: "T-COMMON",
                    repository: "common",
                    localPath: "common",
                    title: "Common IPC flag",
                    acceptanceCriteria: ["Common passes IPC flag"],
                },
                {
                    ...task().targets[0],
                    id: "T-BROKER",
                    repository: "broker",
                    localPath: "broker",
                    slug: "security/ad-accounts-for-android",
                    hostname: "msft.ghe.com",
                    title: "Broker IPC handler",
                    acceptanceCriteria: ["Broker handles IPC flag"],
                },
            ],
        };

        const fakeGitExec = (_cmd, args, opts = {}) => {
            const cwd = String(opts.cwd || "");
            if (args.includes("--porcelain")) {
                if (cwd.endsWith("common")) return "?? src/main/IpcContract.kt\n?? src/test/IpcContractTest.kt\n";
                if (cwd.endsWith("broker")) return "?? src/main/BrokerHandler.kt\n?? src/test/BrokerHandlerTest.kt\n";
            }
            if (args.includes("rev-parse")) return "a".repeat(40);
            return "";
        };

        const compactMultiTargetBuilder = [
            "Implemented Common IPC contract and Broker handler directly on disk.",
            "",
            "```json",
            JSON.stringify({
                targets: [
                    {
                        targetId: "T-COMMON",
                        repository: "common",
                        summary: "Added IPC contract flag in Common.",
                        testsAddedOrUpdated: ["src/test/IpcContractTest.kt"],
                        pr: {
                            title: "Add IPC flag in Common",
                            summary: "Common IPC changes.",
                            testPlan: "IpcContractTest covers flag on/off.",
                            breakingChanges: "None",
                            rolloutAndFlag: "Default-off CommonFlight.",
                        },
                    },
                    {
                        targetId: "T-BROKER",
                        repository: "broker",
                        summary: "Handled IPC contract flag in Broker.",
                        testsAddedOrUpdated: ["src/test/BrokerHandlerTest.kt"],
                        pr: {
                            title: "Handle IPC flag in Broker",
                            summary: "Broker handler changes.",
                            testPlan: "BrokerHandlerTest covers handler path.",
                            breakingChanges: "None",
                            rolloutAndFlag: "Default-off BrokerFlight.",
                        },
                    },
                ],
                traceability: [
                    {
                        requirementId: "R1",
                        targetIds: ["T-COMMON"],
                        filePaths: ["src/main/IpcContract.kt"],
                        testLocations: ["src/test/IpcContractTest.kt"],
                        verification: "Verified by IpcContractTest.",
                    },
                    {
                        requirementId: "R2",
                        targetIds: ["T-BROKER"],
                        filePaths: ["src/main/BrokerHandler.kt"],
                        testLocations: ["src/test/BrokerHandlerTest.kt"],
                        verification: "Verified by BrokerHandlerTest.",
                    },
                ],
                blockingUnknowns: [],
            }),
            "```",
        ].join("\n");

        const multiEvidence = evidence(multiTask);
        const ctx = context(
            [multiEvidence, compactMultiTargetBuilder, "VERDICT: GO\n\n## Findings\n- None\n"],
            multiTask,
            {
                workspaceRoot: tmp,
                slimSchemas: false,
                verifyPrerequisites: false,
                applyToWorkspace: false,
                manageWorkspace: false,
            },
        );
        const result = await prepareCodeFeature(ctx, {
            exec: fakeGitExec,
            verifyLocal: () => ({ ok: true, errors: [], deferredWarnings: [], commandsAttempted: [] }),
        });

        assert.equal(result.recommendation, "publication-ready");
        const builderPrompt = ctx.calls[1].prompt;
        assert.match(builderPrompt, /targets:\s*\[\{\s*targetId,\s*repository/);
        assert.match(builderPrompt, /traceability:\s*\[\{\s*requirementId,\s*targetIds/);
        assert.match(builderPrompt, /do NOT dump full-file content/i);

        const commonTarget = result.implementation.targets.find((item) => item.targetId === "T-COMMON");
        const brokerTarget = result.implementation.targets.find((item) => item.targetId === "T-BROKER");
        assert.deepEqual(commonTarget.testsAddedOrUpdated, ["src/test/IpcContractTest.kt"]);
        assert.deepEqual(brokerTarget.testsAddedOrUpdated, ["src/test/BrokerHandlerTest.kt"]);
        assert.equal(commonTarget.pr.title, "Add IPC flag in Common");
        assert.equal(brokerTarget.pr.title, "Handle IPC flag in Broker");
        assert.deepEqual(result.implementation.traceability.map((row) => row.targetIds), [["T-COMMON"], ["T-BROKER"]]);
        assert.deepEqual(validateImplementation(result.implementation, normalizeTask({ task: multiTask }), { workspaceRoot: tmp }), []);

        // Flat compact summary fallback scopes reportedTests per target repo and traces all changed targets.
        const flatNormalized = normalizeImplementationResponse(
            {
                verdict: "pass",
                summary: "Updated both Common and Broker on disk.",
                testsAddedOrUpdated: ["src/test/IpcContractTest.kt", "src/test/BrokerHandlerTest.kt"],
            },
            normalizeTask({ task: multiTask }),
            { workspaceRoot: tmp, exec: fakeGitExec },
        );
        const flatCommon = flatNormalized.targets.find((item) => item.targetId === "T-COMMON");
        const flatBroker = flatNormalized.targets.find((item) => item.targetId === "T-BROKER");
        assert.deepEqual(flatCommon.testsAddedOrUpdated, ["src/test/IpcContractTest.kt"]);
        assert.deepEqual(flatBroker.testsAddedOrUpdated, ["src/test/BrokerHandlerTest.kt"]);
        for (const row of flatNormalized.traceability) {
            assert.deepEqual(row.targetIds, ["T-COMMON", "T-BROKER"]);
            assert.ok(row.filePaths.includes("src/main/IpcContract.kt"));
            assert.ok(row.filePaths.includes("src/main/BrokerHandler.kt"));
            assert.ok(row.testLocations.includes("src/test/IpcContractTest.kt"));
            assert.ok(row.testLocations.includes("src/test/BrokerHandlerTest.kt"));
        }
        assert.deepEqual(validateImplementation(flatNormalized, normalizeTask({ task: multiTask }), { workspaceRoot: tmp }), []);
    } finally {
        rmSync(tmp, { recursive: true, force: true });
    }
});