// Copyright (c) Microsoft Corporation. All rights reserved.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, symlinkSync, writeFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { Application } from "../core/application.ts";
import { FactoryError, object } from "../core/contracts.ts";
import { analysisConfiguration, jsonValue, parseCodeImplementation, parseConfiguration, parsePlan, parsePlanOutput, parsePlanReviewOutput, sharedConfiguration, type Configuration, type Execution, type Json, type LocalPublicationBinding, type ObserverEffectPlan, type ObserverMutation, type Operation, type Plan, type PlannedItem, type PullRequest, type RepositoryTarget, type WorkItem } from "../core/lifecycle-contracts.ts";
import { diffPlanSnapshots } from "../core/diff.ts";
import { nextStep } from "../core/progress.ts";
import { hash } from "../core/lifecycle-store.ts";
import type { LocalImplementationInput, ObserverEffectRequest, Provider, RepairPublicationInput } from "../providers/provider.ts";
import { applyLocalFiles, buildDesignSourceManifest, compactDesignForDownstream, designRun, designWorkflow, implementRun, implementWorkflow, intakeWorkflow, planRun, planWorkflow, monitorRun, monitorWorkflow, restoreLocalFiles, verifyPlanPaths, type FactoryContext, type LocalBackup } from "../workflows/lifecycle.ts";
import { ensureWorkspaceRepositories, repositorySourceRoot, sourcePins } from "../runtime/controller.ts";
import { activeCoderScope, createReaderTools } from "../runtime/reader.ts";
import { sourceInventory, sourceReceipt } from "../runtime/sources.ts";
import { resolveCheckedFiles, unrunPlannedTests } from "../workflows/coding.ts";
import { digest, workflowDefinition as standaloneDesign } from "../../../.github/extensions/DevDesignDoc/workflow.mjs";
import { rubric as codingRubric } from "../../../.github/extensions/CodeFeature/workflow.mjs";
import { renderObserverDescription, runPrObserver } from "../../../.github/extensions/CodeFeature/observer.mjs";
import { factoryObserver } from "../workflows/observer.ts";
import { actor, adoObserverFixture, fixture, requirements } from "./helpers.ts";

const config = (): Configuration => ({
    repositories: { common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev", account: "test-account", localPath: "." } },
    boards: { organization: "example", project: "Engineering", workItemType: "Product Backlog Item", areaPath: "Engineering\\Client", iterationPath: "Engineering\\Current", assignee: "", parentId: null },
});
const plan = (): Plan => ({
    summary: "Implement all approved compatibility requirements.",
    items: ["A", "B", "C"].map((id) => ({
        id, title: `Implement ${id}`, repository: "common", description: `Self-contained implementation specification for ${id}.`,
        requirementIds: ["R1"], acceptanceCriteria: [`${id} preserves the response contract.`],
        dependsOn: id === "C" ? ["A", "B"] : [], files: [`${id}.kt`], tests: [`${id} compatibility test`],
    })),
    blockingUnknowns: [],
});

function initializeRepository(root: string, content = "// baseline\n") {
    execFileSync("git", ["init", "--quiet", root]);
    writeFileSync(path.join(root, "A.kt"), content);
    execFileSync("git", ["add", "A.kt"], { cwd: root });
    execFileSync("git", ["-c", "user.name=Factory Test", "-c", "user.email=factory@example.invalid",
        "commit", "--quiet", "-m", "Fixture"], { cwd: root });
    execFileSync("git", ["update-ref", "refs/remotes/origin/dev", "HEAD"], { cwd: root });
    return execFileSync("git", ["rev-parse", "HEAD"], { cwd: root, encoding: "utf8" }).trim();
}

test("Factory declares no AI-credit cap while preserving independent design bounds", () => {
    for (const workflow of [intakeWorkflow, designWorkflow, planWorkflow, implementWorkflow, monitorWorkflow]) {
        assert.equal(workflow.meta.limits?.maxAiCredits, undefined, workflow.meta.name);
    }
    assert.deepEqual(designWorkflow.meta.limits, {
        maxConcurrentSubagents: standaloneDesign.meta.limits.maxConcurrentSubagents,
        maxTotalSubagents: standaloneDesign.meta.limits.maxTotalSubagents,
        timeoutSeconds: standaloneDesign.meta.limits.timeoutSeconds,
    });
    assert.equal(standaloneDesign.meta.limits.maxAiCredits, 20, "The standalone workflow is not changed by Factory's override.");
});

class FakeProvider implements Provider {
    items = new Map<string, WorkItem>();
    dispatches = new Map<string, Json>();
    localPublications = new Map<string, LocalImplementationInput>();
    prs = new Map<string, PullRequest>();
    creations = 0;
    sends = 0;
    localPreparations = 0;
    localPublishes = 0;
    comments = 0;
    prBodies = new Map<number, string>();
    statusUpdates = 0;
    failAfterCreate = false;
    afterCreate?: () => void;
    onFeedbackPosted?: (repo: RepositoryTarget, number: number, body: string) => void;
    async findWorkItem(_config: Configuration, marker: string) { return this.items.get(marker) || null; }
    async createWorkItem(_config: Configuration, item: PlannedItem, marker: string) {
        const result: WorkItem = { key: item.id, adoId: 1000 + ++this.creations, title: item.title, repository: item.repository, url: `https://dev.azure.com/example/Engineering/_workitems/edit/${1000 + this.creations}`, status: "Committed" };
        this.items.set(marker, result);
        this.afterCreate?.();
        if (this.failAfterCreate) { this.failAfterCreate = false; throw new Error("Connection lost after remote success"); }
        return result;
    }
    async linkWorkItem(_config: Configuration, item: WorkItem) { return { adoId: item.adoId, linked: true }; }
    async inspectWorkItem(_config: Configuration, item: WorkItem) { return { ...item, status: this.prs.get(item.key)?.status === "merged" ? "Resolved" : "Active" }; }
    async dispatch(_config: Configuration, item: PlannedItem, workItem: WorkItem, marker: string) {
        this.sends++;
        const result = { submitted: true, marker, itemId: item.id };
        this.dispatches.set(marker, result);
        this.prs.set(item.id, {
            key: item.id, repository: "example/common", number: workItem.adoId, url: `https://github.com/example/common/pull/${workItem.adoId}`,
            status: "open", head: `sha-${item.id}`, title: item.title, checks: "passing", baseBranch: "dev", workItemIds: [workItem.adoId],
        });
        return result;
    }
    async prepareLocalPublication(config: Configuration, item: PlannedItem, _workItem: WorkItem, _marker: string, implementation: LocalImplementationInput): Promise<LocalPublicationBinding> {
        this.localPreparations++;
        const repo = config.repositories[item.repository]!;
        return {
            branch: implementation.branch, headSha: implementation.sourceBinding.tree, source: implementation.sourceBinding,
            target: { provider: repo.provider, hostname: repo.hostname, slug: repo.slug, baseBranch: repo.baseBranch,
                publisherId: "1", publisherAccount: repo.account },
        };
    }
    async publishLocal(_config: Configuration, item: PlannedItem, workItem: WorkItem, marker: string, implementation: LocalImplementationInput, binding: LocalPublicationBinding) {
        this.localPublishes++;
        this.localPublications.set(item.id, implementation);
        const result = {
            submitted: true, mode: "local", provider: "github", marker,
            branch: binding.branch, headSha: binding.headSha, prNumber: workItem.adoId,
            url: `https://github.com/example/common/pull/${workItem.adoId}`,
        };
        this.dispatches.set(marker, result);
        this.prs.set(item.id, {
            key: item.id, repository: "example/common", number: workItem.adoId, url: `https://github.com/example/common/pull/${workItem.adoId}`,
            status: "open", head: binding.headSha, title: item.title, checks: "passing", baseBranch: "dev", workItemIds: [workItem.adoId],
        });
        return result;
    }
    async findLocalPublication(_config: Configuration, _item: PlannedItem, _workItem: WorkItem, marker: string, _binding: LocalPublicationBinding) {
        return this.dispatches.get(marker) || null;
    }
    async findDispatch(_config: Configuration, _item: PlannedItem, _workItem: WorkItem, marker: string) { return this.dispatches.get(marker) || null; }
    async inspectPr(_repo: unknown, number: number) {
        const pr = [...this.prs.values()].find((item) => item.number === number);
        if (!pr) throw new Error("PR not found");
        return pr;
    }
    async findPr(_config: Configuration, item: PlannedItem) { return this.prs.get(item.id) || null; }
    async diff() { return "Verified implementation and tests for the exact acceptance criterion."; }
    async preflight() { return { verified: true }; }
    async findFeedback(_repo: RepositoryTarget, _number: number, _marker: string): Promise<Json | null> { return null; }
    async postFeedback(repo: RepositoryTarget, number: number, body: string) {
        this.comments++;
        this.onFeedbackPosted?.(repo, number, body);
        return { posted: true, commentId: this.comments };
    }
    async markDispatched(_config: Configuration, item: WorkItem) { return { adoId: item.adoId, state: "Active", tagged: true }; }
    async review(_repo?: RepositoryTarget, number?: number) {
        return { body: this.prBodies.get(number || 0) || "Human-authored PR description.", comments: [],
            reviewThreadsComplete: true, unresolvedReviewThreadCount: 0, activeReviewThreads: [] };
    }
    async prepareObserverEffect(_repo: RepositoryTarget, number: number, snapshot: Json, request: ObserverEffectRequest): Promise<ObserverEffectPlan> {
        if (request.kind !== "status") throw new Error("This fixture expects status publication only.");
        const value = object(snapshot, "Snapshot");
        const ci = object(request.ci, "CI");
        const before = this.prBodies.get(number) || "Human-authored PR description.";
        const body = renderObserverDescription({ provider: "github" }, { ...value, body: before }, request.block, {
            status: String(ci.status), headSha: ci.headSha, evidence: Array.isArray(ci.evidence) ? ci.evidence : [],
        });
        return { result: body, mutations: [{ kind: "status" as const, prNumber: number, headSha: String(value.headRefOid), before, body }] };
    }
    async sendObserverMutation(_repo: RepositoryTarget, mutation: ObserverMutation, _publisher: LocalPublicationBinding["target"], beforeSend: () => Promise<void>): Promise<Json> {
        await beforeSend();
        if (mutation.kind !== "status") throw new Error("Unexpected fixture mutation.");
        this.prBodies.set(mutation.prNumber, mutation.body);
        this.statusUpdates++;
        return { accepted: true };
    }
    async findObserverMutation(_repo: RepositoryTarget, mutation: ObserverMutation): Promise<Json | null> {
        return mutation.kind === "status" && this.prBodies.get(mutation.prNumber) === mutation.body ? { accepted: true, reconciled: true } : null;
    }
}

class Checkpoint extends Error {}

function harness(app: Application, execution: Execution) {
    const journal = new Map<string, Json>();
    const labels: string[] = [];
    const checkpoints: string[] = [];
    const phases: string[] = [];
    const stage0 = app.lifecycle.stage0(app.registry.list()[0]!.id);
    const revision = Object.values(execution.sourcePins)[0]?.split(":")[0] || "";
    const context: FactoryContext = {
        args: { featureId: app.registry.list()[0]!.id, executionId: execution.id }, runId: randomUUID(),
        session: { sessionId: execution.sessionId },
        phase: (title) => { phases.push(title); }, log: () => undefined,
        pause: async (key) => { checkpoints.push(key); throw new Checkpoint(key); },
        step: async (key, producer, options) => {
            if (options?.volatile) return producer();
            if (!journal.has(key)) journal.set(key, await producer());
            return journal.get(key)!;
        },
        agent: async (prompt, options) => {
            const label = options?.label || "";
            labels.push(label);
            if (label.endsWith("Repository evidence") || label.endsWith("Design author") || label.endsWith("Independent design reviewer")) {
                for (const task of stage0.designTasks || []) assert.ok(prompt.includes(task), "approved design obligations must reach every design worker and reviewer");
            }
            const mockEvidence = (rev: string) => ({
                status: "verified",
                summary: "Inspected pinned test fixture A.kt.",
                evidenceMarkdown: [
                    "## Verified Repositories",
                    `- common@${rev.slice(0, 12)}: Inspected pinned test fixture.`,
                    "",
                    "## Findings",
                    "- `common:A.kt:1`: Baseline compatibility contract exists and returns compatible response.",
                ].join("\n"),
                verifiedRepos: [`common@${rev}`],
                blockingReason: "",
            });
            const mockDesign = () => ({
                title: stage0.title,
                summary: "Preserve R1 response compatibility behind default-off flag common.compatibility_v1.",
                targetRepos: ["common"],
                assumptions: [],
                openDecisions: ["How should R1 compatibility be isolated during rollout?"],
                blockingUnknowns: [],
                featureFlags: [{
                    name: "common.compatibility_v1",
                    repo: "common",
                    purpose: "Isolate R1 compatibility path behind default-off flag at A.call.",
                    defaultState: "false",
                }],
                designMarkdown: [
                    `# ${stage0.title}`,
                    "",
                    "## Problem & Goals",
                    "Preserve R1 response compatibility behind default-off flag `common.compatibility_v1`.",
                    "",
                    "## Architecture & Data Flow",
                    "Guard `A.call` in `common` (`A.kt`) behind `common.compatibility_v1`.",
                    "",
                    "## Telemetry & Feature Flags",
                    "- `common.compatibility_v1` (default `false`): rollback immediately restores baseline.",
                    "",
                    "## Rollout & Testing Plan",
                    "- Run compatibility tests with flag OFF and ON.",
                ].join("\n"),
                briefMarkdown: [
                    `# Executive Brief: ${stage0.title}`,
                    "",
                    "Guard `A.call` in `common` behind default-off flag `common.compatibility_v1` so baseline behavior is unchanged when OFF.",
                ].join("\n"),
            });
            if (label.endsWith("Repository evidence")) {
                return mockEvidence(revision);
            }
            if (label.endsWith("Design author") || label.endsWith("Design revision")) {
                return mockDesign();
            }
            if (label.endsWith("Independent design reviewer")) {
                return {
                    verdict: "GO",
                    summary: "Independently verified design and brief against Stage 0 and pinned evidence.",
                    findings: [],
                    reviewMarkdown: "All Stage 0 requirements and design tasks satisfied.",
                };
            }
            if (label.includes(":planner:")) return plan();
            if (label.includes(":plan-review:")) return { pass: true, findings: [] };
            if (label.includes(":validate:")) {
                const id = label.split(":")[2];
                const item = plan().items.find((entry) => entry.id === id)!;
                return { criteria: item.acceptanceCriteria.map((criterion) => ({ criterion, status: "addressed", evidence: `${item.files[0]} and compatibility tests.` })) };
            }
            if (label.startsWith("Observe PR #")) {
                return {
                    verdict: "ready",
                    repairKind: "none",
                    summary: "All CI checks passing and no active review threads.",
                    evidence: ["CI green"],
                    actionableFindings: [],
                };
            }
            throw new Error(`Unexpected model task: ${label}`);
        },
    };
    return { context, labels, checkpoints, phases };
}

async function finished(app: Application, featureId: string, execution: Execution, action: () => Promise<Json>) {
    const result = await action();
    app.lifecycle.store.updateExecution(featureId, execution.id, { status: "completed", outcome: result });
    return result;
}

// Keep the scenario-specific fixtures below while speaking the real shared engine's schemas.
function useCodeFeatureFixtures(h: ReturnType<typeof harness>) {
    const scenario = h.context.agent;
    h.context.agent = async (prompt, options) => {
        if (/^(Observe PR|Tactical repair|Verify tactical repair)/.test(options?.label || "")) return scenario(prompt, options);
        assert.doesNotMatch(prompt, /\/SKILL\.md/, "shared preparation must keep Factory workers on domain references, not phase launchers");
        const data = JSON.parse(prompt.split("\nDATA:\n").at(-1)!.split(/\n(?:READ-ONLY|WRITABLE WORKTREE) TOOL SCOPE/)[0]!);
        const task = data.task;
        const target = task.targets[0];
        if (options?.label === "Repository evidence") return {
            approvalVerification: { verified: true, revision: task.revision, reference: task.approval.reference,
                rationale: "Fixture checked the supplied exact Factory dispatch." },
            references: [{ id: "E1", repository: target.repository, revision: "fixture", path: "A.kt", locator: "A" }],
            facts: [{ statement: "A has the baseline response contract.", referenceIds: ["E1"] }],
            conflicts: [], assumptions: [], unknowns: [], blockingUnknowns: [],
        };
        const builder = options?.agent === "software-factory-coder";
        const round = data.round;
        const raw = await scenario(prompt, { ...options,
            label: `Factory:${builder ? "coder" : "code-reviewer"}:${target.id}:round-${round}` });
        if (typeof raw === "string") return raw;
        const result = object(raw, "Scenario response");
        if (builder) {
            if (!Array.isArray(result.files)) return result;
            const files = (result.files as Record<string, Json>[]).map((file) => ({
                path: file.path, content: file.content, action: file.action === "delete" ? "delete" : "modify", summary: "Fixture change.",
            }));
            return {
                taskRevision: task.revision,
                targets: [{
                    targetId: target.id, repository: target.repository, summary: result.summary, files,
                    testsAddedOrUpdated: result.testsAddedOrUpdated, verificationCommandsRun: [],
                    pr: { title: task.title, summary: result.summary, testPlan: "Source-only test fixture; commands unrun.",
                        breakingChanges: "None.", rolloutAndFlag: "Preserve baseline compatibility." },
                }],
                traceability: task.requirements.map((requirement: { id: string }) => ({
                    requirementId: requirement.id, targetIds: [target.id], filePaths: files.map((file) => file.path),
                    testLocations: result.testsAddedOrUpdated, verification: "Fixture source assertions.",
                })),
                assumptions: [], openDecisions: [], blockingUnknowns: result.blockingUnknowns,
            };
        }
        return {
            criteria: codingRubric.map((id: string) => ({ id, pass: result.pass })),
            acceptanceCriteria: (result.criteria as Record<string, Json>[]).map((criterion) => ({
                targetId: target.id, criterion: criterion.criterion, passed: criterion.status === "addressed", evidence: criterion.evidence,
            })),
            findings: (result.findings as (string | Record<string, Json>)[]).map((finding, index) =>
                typeof finding === "string"
                    ? {
                        id: `F-${index + 1}`, severity: "major", targetId: target.id, rubricId: "correctnessAndEdgeCases",
                        file: "ATest.kt", location: "1", evidence: finding, requiredChange: finding,
                    }
                    : { ...finding, targetId: target.id, rubricId: "correctnessAndEdgeCases" }),
            blockingUnknowns: [],
        };
    };
}

function approve(app: Application, featureId: string, stage: "design" | "plan" | "retirement" | "backlog" | "dispatch" | "complete") {
    const preview = app.lifecycle.gate(featureId, stage);
    return app.lifecycle.decide(featureId, stage, preview.scopeHash, true, { ...actor, reference: randomUUID() });
}

async function approvedDispatchWave(app: Application, mode: "local" | "remote", planned = plan(), configuration = config()) {
    app.lifecycle.configure({ ...configuration, delivery: { mode, maxReviewRounds: 3 } }, actor);
    const feature = app.execute({ kind: "create_feature", requestId: randomUUID(), input: requirements() }, actor);
    app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
        { granted: true, revisionId: feature.current.id, actor });
    const design = app.lifecycle.store.artifact(feature.id, "design", feature.current.id, { recommendation: "GO to Planning" });
    approve(app, feature.id, "design");
    app.lifecycle.store.artifact(feature.id, "plan", feature.current.id, planned, design.id);
    approve(app, feature.id, "plan");
    approve(app, feature.id, "backlog");
    await app.lifecycle.backlog(feature.id);
    const decision = approve(app, feature.id, "dispatch");
    const approved = object(decision.scope, "Approved dispatch");
    const eligible = approved.eligible as Record<string, unknown>[];
    return { feature, decision, item: app.lifecycle.plan(feature.id).value.items[0]!, entry: eligible[0]! };
}

test("direct dispatch and local publication enforce the approved mode and exact work set", async () => {
    for (const mode of ["local", "remote"] as const) {
        const f = fixture();
        const provider = new FakeProvider();
        const app = new Application({ ...f.options, provider });
        try {
            const { feature, decision, item, entry } = await approvedDispatchWave(app, mode);
            const implementation: LocalImplementationInput = {
                branch: "factory/approved", summary: "Reviewed implementation.",
                files: [{ path: "A.kt", action: "write", content: "reviewed" }],
                roundsCompleted: 1, maxRounds: 3, reviewHistory: [],
                sourceBinding: { head: "a".repeat(40), indexTree: "b".repeat(40), base: "a".repeat(40), tree: "c".repeat(40) },
                verification: {},
            };
            const rejectsChangedScope = (error: unknown) => error instanceof FactoryError && error.code === "dispatch_scope_changed";
            if (mode === "local") {
                await assert.rejects(() => app.lifecycle.dispatch(feature.id), rejectsChangedScope);
                await assert.rejects(() => app.lifecycle.dispatchItem(feature.id, item, entry.dependencyContext, decision), rejectsChangedScope);
                await assert.rejects(() => app.lifecycle.publishLocalItem(feature.id, item, entry.dependencyContext,
                    { ...implementation, maxRounds: 2 }, decision), rejectsChangedScope);
                const execution = app.lifecycle.begin(feature.id, "implement", actor);
                await assert.rejects(() => app.lifecycle.publishLocalItem(feature.id, item, entry.dependencyContext,
                    implementation, decision, execution.id),
                (error: unknown) => error instanceof FactoryError && error.code === "review_evidence_required");
            } else {
                await assert.rejects(() => app.lifecycle.publishLocalItem(feature.id, item, entry.dependencyContext,
                    implementation, decision), rejectsChangedScope);
                await assert.rejects(() => app.lifecycle.dispatchItem(feature.id, { ...item, description: "Unapproved change." },
                    entry.dependencyContext, decision), rejectsChangedScope);
                await assert.rejects(() => app.lifecycle.dispatchItem(feature.id, app.lifecycle.plan(feature.id).value.items[2]!,
                    [], decision), rejectsChangedScope);
                await assert.rejects(() => app.lifecycle.dispatchItem(feature.id, item, undefined, decision), rejectsChangedScope);
                await assert.rejects(() => app.lifecycle.dispatchItem(feature.id, item, entry.dependencyContext,
                    { ...decision, scopeHash: "changed" }),
                (error: unknown) => error instanceof FactoryError && error.code === "approval_lineage_changed");
            }
            assert.equal(provider.sends, 0);
            assert.equal(provider.localPreparations, 0, "a rejected scope must not prepare a commit");
            assert.equal(provider.localPublishes, 0);
        } finally { app.close(); f.cleanup(); }
    }
});

test("local publication requires matching review evidence from its active execution", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    try {
        const { feature, decision, item, entry } = await approvedDispatchWave(app, "local");
        const execution = app.lifecycle.begin(feature.id, "implement", actor);
        const source = { head: "a".repeat(40), indexTree: "b".repeat(40), base: "a".repeat(40), tree: "c".repeat(40) };
        const verification = { passed: [], failed: [], unrun: item.tests };
        const round = {
            round: 1, mode: "local", builderSummary: "Reviewed implementation.", files: ["A.kt"], verification, sourceBinding: source,
            review: { pass: true, criteria: [{ criterion: item.acceptanceCriteria[0]!, status: "addressed", evidence: "Reviewed A.kt." }], findings: [] },
        };
        const implementation: LocalImplementationInput = {
            branch: "factory/approved", summary: round.builderSummary,
            files: [{ path: "A.kt", action: "write", content: "reviewed" }],
            roundsCompleted: 1, maxRounds: 3, reviewHistory: [round], sourceBinding: source, verification,
        };
        const planId = app.lifecycle.plan(feature.id).artifact.id;
        const saved = {
            itemId: item.id, mode: "local", recommendation: "REVIEWED", branch: implementation.branch,
            maxRounds: 3, roundsCompleted: 1, verification, sourceBinding: source, reviewHistory: [round],
        };
        const rejectsReview = (error: unknown) => error instanceof FactoryError && error.code === "review_evidence_required";
        const first = app.lifecycle.store.artifact(feature.id, "implementation_attempt", feature.current.id, saved, planId, execution.id);
        for (const changed of [
            { ...implementation, branch: "factory/other" },
            { ...implementation, summary: "Different summary." },
            { ...implementation, files: [{ path: "other.kt", action: "write" as const, content: "reviewed" }] },
            { ...implementation, sourceBinding: { ...source, tree: "d".repeat(40) } },
            { ...implementation, verification: { ...verification, unrun: [] } },
            { ...implementation, reviewHistory: [] },
        ]) {
            await assert.rejects(() => app.lifecycle.publishLocalItem(feature.id, item, entry.dependencyContext, changed, decision, execution.id), rejectsReview);
        }
        const failedRound = { ...round, review: { ...round.review, pass: false } };
        app.lifecycle.store.artifact(feature.id, "implementation_attempt", feature.current.id,
            { ...saved, reviewHistory: [failedRound] }, planId, execution.id);
        await assert.rejects(() => app.lifecycle.publishLocalItem(feature.id, item, entry.dependencyContext,
            { ...implementation, reviewHistory: [failedRound] }, decision, execution.id), rejectsReview);
        const partialRound = { ...round, review: { ...round.review, criteria: [{ ...round.review.criteria[0]!, status: "partial" }] } };
        app.lifecycle.store.artifact(feature.id, "implementation_attempt", feature.current.id,
            { ...saved, reviewHistory: [partialRound] }, planId, execution.id);
        await assert.rejects(() => app.lifecycle.publishLocalItem(feature.id, item, entry.dependencyContext,
            { ...implementation, reviewHistory: [partialRound] }, decision, execution.id), rejectsReview);

        app.lifecycle.store.updateExecution(feature.id, execution.id, { status: "paused" });
        await assert.rejects(() => app.lifecycle.publishLocalItem(feature.id, item, entry.dependencyContext,
            implementation, decision, execution.id),
        (error: unknown) => error instanceof FactoryError && error.code === "execution_not_active");
        app.lifecycle.store.updateExecution(feature.id, execution.id, { status: "cancelled" });
        const successor = app.lifecycle.begin(feature.id, "implement", actor);
        const successorArtifact = app.lifecycle.store.artifact(feature.id, "implementation_attempt", feature.current.id, saved, planId, successor.id);
        assert.notEqual(successorArtifact.id, first.id, "identical review evidence must retain its execution owner");
        assert.equal(successorArtifact.executionId, successor.id);
        assert.equal(provider.localPreparations, 0);
        assert.equal(provider.localPublishes, 0);
    } finally { app.close(); f.cleanup(); }
});

test("dispatch rechecks authorization after the final shared checkpoint", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    try {
        const { feature, decision, item, entry } = await approvedDispatchWave(app, "remote");
        let checkpoints = 0;
        app.lifecycle.checkpoint = async () => {
            if (++checkpoints === 2) {
                app.lifecycle.configure({
                    ...config(),
                    repositories: { common: { ...config().repositories.common!, account: "changed-account" } },
                    delivery: { mode: "remote", maxReviewRounds: 3 },
                }, actor);
            }
        };
        await assert.rejects(() => app.lifecycle.dispatchItem(feature.id, item, entry.dependencyContext, decision),
            (error: unknown) => error instanceof FactoryError && error.code === "stale_scope");
        assert.equal(provider.sends, 0);
        assert.equal(app.lifecycle.store.state(feature.id).operations.find((operation) => operation.kind === "dispatch")?.status, "failed");
    } finally { app.close(); f.cleanup(); }
});

test("dispatch does not send after its execution is paused or cancelled at the final checkpoint", async () => {
    for (const status of ["paused", "cancelled"] as const) {
        const f = fixture();
        const provider = new FakeProvider();
        const app = new Application({ ...f.options, provider });
        try {
            const { feature, decision, item, entry } = await approvedDispatchWave(app, "remote");
            const execution = app.lifecycle.begin(feature.id, "implement", actor);
            let checkpoints = 0;
            app.lifecycle.checkpoint = async () => {
                if (++checkpoints === 2) app.lifecycle.store.updateExecution(feature.id, execution.id, { status });
            };
            await assert.rejects(() => app.lifecycle.dispatchItem(feature.id, item, entry.dependencyContext, decision, execution.id),
                (error: unknown) => error instanceof FactoryError &&
                    error.code === (status === "paused" ? "execution_not_active" : "execution_stale"));
            assert.equal(provider.sends, 0);
            assert.equal(app.lifecycle.store.state(feature.id).operations.find((operation) => operation.kind === "dispatch")?.status, "failed");
        } finally { app.close(); f.cleanup(); }
    }
});

test("automatic review feedback rechecks run and canonical PR authority before posting", async () => {
    for (const change of ["cancel-during-lookup", "head-changed", "cancel-at-checkpoint", "canonical-changed"] as const) {
        const f = fixture();
        const provider = new FakeProvider();
        const app = new Application({ ...f.options, provider });
        try {
            const { feature, decision, item, entry } = await approvedDispatchWave(app, "remote");
            const execution = app.lifecycle.begin(feature.id, "implement", actor);
            await app.lifecycle.dispatchItem(feature.id, item, entry.dependencyContext, decision, execution.id);
            const pr = structuredClone(provider.prs.get(item.id)!);
            provider.findFeedback = async () => {
                if (change === "cancel-during-lookup") app.lifecycle.store.updateExecution(feature.id, execution.id, { status: "cancelled" });
                if (change === "head-changed") provider.prs.get(item.id)!.head = "new-head";
                return null;
            };
            let checkpoints = 0;
            app.lifecycle.checkpoint = async () => {
                if (++checkpoints !== 2) return;
                if (change === "cancel-at-checkpoint") app.lifecycle.store.updateExecution(feature.id, execution.id, { status: "cancelled" });
                if (change === "canonical-changed") {
                    app.lifecycle.store.change(feature.id, (state) => state.prBindings.push({
                        planId: app.lifecycle.plan(feature.id).artifact.id, itemId: item.id, number: pr.number + 1, actor,
                    }));
                }
            };
            await assert.rejects(() => app.lifecycle.postReviewRoundFeedback(feature.id, item, pr, 1, "Fix the reviewed issue.", actor, execution.id),
                (error: unknown) => error instanceof FactoryError &&
                    error.code === (change.startsWith("cancel") ? "execution_stale" : "stale_pr"));
            assert.equal(provider.comments, 0, `${change} must not post feedback`);
        } finally { app.close(); f.cleanup(); }
    }
});

test("uncertain automatic review feedback is reconciled without reposting", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    try {
        const { feature, decision, item, entry } = await approvedDispatchWave(app, "remote");
        const execution = app.lifecycle.begin(feature.id, "implement", actor);
        await app.lifecycle.dispatchItem(feature.id, item, entry.dependencyContext, decision, execution.id);
        const pr = structuredClone(provider.prs.get(item.id)!);
        provider.postFeedback = async () => { provider.comments++; throw new Error("Response lost after posting."); };
        const post = (body = "Fix the reviewed issue.") =>
            app.lifecycle.postReviewRoundFeedback(feature.id, item, pr, 1, body, actor, execution.id);
        await assert.rejects(() => post(), /Response lost/);
        const operation = app.lifecycle.store.state(feature.id).operations.find((entry) => entry.kind === "feedback")!;
        assert.equal(operation.status, "reconciliation_required");
        await assert.rejects(() => post("A different issue."),
            (error: unknown) => error instanceof FactoryError && error.code === "request_conflict");
        await assert.rejects(() => post(),
            (error: unknown) => error instanceof FactoryError && error.code === "reconciliation_required");
        assert.equal(provider.comments, 1);
        provider.findFeedback = async () => ({ commentId: "original" });
        assert.deepEqual(await post(), { commentId: "original" });
        assert.equal(provider.comments, 1);
        assert.equal(app.lifecycle.store.state(feature.id).operations.find((entry) => entry.key === operation.key)?.status, "completed");
    } finally { app.close(); f.cleanup(); }
});

async function feedbackFeature(app: Application) {
    app.lifecycle.configure({ ...config(), delivery: { mode: "remote", maxReviewRounds: 3 } }, actor);
    const feature = app.execute({ kind: "create_feature", requestId: "feedback", input: requirements() }, actor);
    app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor, { granted: true, revisionId: feature.current.id, actor });
    const design = app.lifecycle.store.artifact(feature.id, "design", feature.current.id, { recommendation: "GO to Planning" });
    approve(app, feature.id, "design");
    const artifact = app.lifecycle.store.artifact(feature.id, "plan", feature.current.id, plan(), design.id);
    approve(app, feature.id, "plan"); approve(app, feature.id, "backlog");
    await app.lifecycle.backlog(feature.id);
    approve(app, feature.id, "dispatch");
    await app.lifecycle.dispatch(feature.id);
    app.lifecycle.store.artifact(feature.id, "monitor", feature.current.id, await app.lifecycle.observe(feature.id), artifact.id);
    return feature;
}

test("the actual workflow functions complete design -> plan -> backlog -> dependency waves -> validation -> completion", async () => {
    const f = fixture();
    initializeRepository(f.workspace);
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        app.lifecycle.configure({ ...config(), delivery: { mode: "remote", maxReviewRounds: 3 } }, actor);
        const feature = app.execute({ kind: "create_feature", requestId: "lifecycle",
            input: { ...requirements(), designTasks: ["Trace IPC compatibility and specify request-context propagation."] } }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor, { granted: true, revisionId: feature.current.id, actor });
        const design = app.lifecycle.begin(feature.id, "design", actor, await sourcePins(app.lifecycle));
        const d = harness(app, design);
        const designResult = await finished(app, feature.id, design, () => designRun(d.context, { provider }));
        assert.equal(object(designResult, "Design result").outcome, "design_ready_for_review");
        assert.equal(d.labels.length, 3);
        assert.equal(d.checkpoints.length, 0, "business approval must not pause a workflow");
        assert.equal(app.lifecycle.gate(feature.id, "design").approved, false);
        approve(app, feature.id, "design");

        const delivery = app.lifecycle.begin(feature.id, "plan", actor);
        const l = harness(app, delivery);
        const planResult = await finished(app, feature.id, delivery, () => planRun(l.context, { provider }));
        assert.equal(object(planResult, "Plan result").outcome, "plan_ready_for_review");
        assert.equal(l.checkpoints.length, 0);
        assert.equal(provider.creations, 0);
        approve(app, feature.id, "plan");
        await assert.rejects(() => app.lifecycle.backlog(feature.id), /approval/);
        assert.equal(provider.creations, 0, "plan approval is not backlog authorization");
        approve(app, feature.id, "backlog");

        await app.lifecycle.backlog(feature.id);
        assert.equal(provider.creations, 3);
        approve(app, feature.id, "dispatch");
        await app.lifecycle.dispatch(feature.id);
        assert.equal(provider.sends, 2, "one approval must cover both independent roots, not only the first");
        assert.equal(app.lifecycle.gate(feature.id, "dispatch").ready, false);

        const review = app.lifecycle.begin(feature.id, "monitor", actor);
        const r = harness(app, review);
        await finished(app, feature.id, review, () => monitorRun(r.context, { provider }));
        await app.lifecycle.attachPr(feature.id, "A", provider.prs.get("A")!.number, actor);
        await assert.rejects(() => app.lifecycle.attachPr(feature.id, "A", provider.prs.get("B")!.number, actor), /exact work item/);
        await app.lifecycle.postFeedback(feature.id, "A", "feedback-1", "@copilot Please address the reviewed compatibility gap.", actor);
        await app.lifecycle.postFeedback(feature.id, "A", "feedback-1", "@copilot Please address the reviewed compatibility gap.", actor);
        assert.equal(provider.comments, 1, "posting retries must return the original receipt");
        assert.throws(() => app.lifecycle.feedbackScope(feature.id, "A", "feedback-1", "Different body"), /different body/);

        for (const id of ["A", "B"]) provider.prs.get(id)!.status = "merged";
        const monitor = app.lifecycle.begin(feature.id, "monitor", actor);
        const m = harness(app, monitor);
        await finished(app, feature.id, monitor, () => monitorRun(m.context, { provider }));
        assert.equal(app.lifecycle.gate(feature.id, "dispatch").ready, true);
        approve(app, feature.id, "dispatch");
        await app.lifecycle.dispatch(feature.id);
        assert.equal(provider.creations, 3);
        assert.equal(provider.sends, 3);
        provider.prs.get("C")!.status = "merged";
        const final = app.lifecycle.begin(feature.id, "monitor", actor);
        const finalContext = harness(app, final);
        const agent = finalContext.context.agent;
        finalContext.context.agent = async (prompt, options) => {
            if (options?.label?.includes(":validate:C:")) return {
                criteria: [{ criterion: plan().items[2]!.acceptanceCriteria[0]!, status: "unknown", evidence: "Requires a separately reviewed E2E receipt." }],
            };
            return agent(prompt, options);
        };
        await finished(app, feature.id, final, () => monitorRun(finalContext.context, { provider }));
        assert.equal(app.lifecycle.gate(feature.id, "complete").ready, false);
        app.lifecycle.waive(feature.id, app.lifecycle.store.latest(feature.id, "monitor")!.id, "C",
            plan().items[2]!.acceptanceCriteria[0]!, "Operator reviewed the required E2E receipt.", actor);
        const preview = app.lifecycle.gate(feature.id, "complete");
        const completion = { kind: "approve_stage", featureId: feature.id, stage: "complete", expectedScopeHash: preview.scopeHash, approved: true };
        const consent = { granted: true as const, revisionId: app.prepare(completion).consentKey!, actor };
        provider.prs.get("C")!.checks = "failing";
        await assert.rejects(() => app.dispatch(completion, actor, consent), /delivery state changed/);
        provider.prs.get("C")!.checks = "passing";
        await app.dispatch(completion, actor, consent);
        assert.equal(app.lifecycle.store.view(feature.id).lifecycleStatus, "completed");
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("design source manifests require the corresponding checkout and pin for every repository", async () => {
    const f = fixture();
    try {
        const revision = initializeRepository(f.workspace);
        const second = path.join(f.workspace, "second");
        mkdirSync(second);
        const configuration = config();
        configuration.repositories.second = { ...configuration.repositories.common!, localPath: "second" };
        f.app.lifecycle.configure(configuration, actor);
        await assert.rejects(() => sourcePins(f.app.lifecycle),
            (error: unknown) => error instanceof FactoryError && error.code === "source_repository_missing");

        const secondRevision = initializeRepository(second, "// second repository baseline\n");
        assert.notEqual(secondRevision, revision);
        const pins = await sourcePins(f.app.lifecycle);
        assert.deepEqual(buildDesignSourceManifest(f.app.lifecycle, { sourcePins: pins }), [
            { repository: "common", revision }, { repository: "second", revision: secondRevision },
        ]);
        const withoutSecond = { ...pins };
        delete withoutSecond[Object.keys(pins).find((key) => key.toLowerCase() === second.toLowerCase())!];
        assert.throws(() => buildDesignSourceManifest(f.app.lifecycle, { sourcePins: withoutSecond }),
            (error: unknown) => error instanceof FactoryError && error.code === "source_pin_missing");
        configuration.repositories.common!.localPath = "second";
        f.app.lifecycle.configure(configuration, actor);
        assert.deepEqual(buildDesignSourceManifest(f.app.lifecycle, { sourcePins: pins }), [
            { repository: "common", revision: secondRevision }, { repository: "second", revision: secondRevision },
            { repository: "android-complete", revision },
        ], "the integration workspace must be citable when standalone and integrated dependency mappings differ");
        const unconfigured = path.join(f.workspace, "unconfigured");
        mkdirSync(unconfigured);
        initializeRepository(unconfigured, "// unconfigured repository\n");
        await assert.rejects(() => sourcePins(f.app.lifecycle),
            (error: unknown) => error instanceof FactoryError && error.code === "source_repository_unpinned");
        const otherReference = path.join(f.workspace, "other-reference");
        mkdirSync(otherReference);
        initializeRepository(otherReference, "// other consumer baseline\n");
        configuration.referenceRepositories = {
            caller: { ...configuration.repositories.common!, localPath: "unconfigured" },
            otherCaller: { ...configuration.repositories.common!, localPath: "other-reference" },
        };
        f.app.lifecycle.configure(configuration, actor);
        const referencePins = await sourcePins(f.app.lifecycle);
        assert.ok(Object.keys(referencePins).some((root) => root.toLowerCase() === unconfigured.toLowerCase()));
        assert.ok(buildDesignSourceManifest(f.app.lifecycle, { sourcePins: referencePins }).some((source) => source.repository === "caller"));
        assert.throws(() => parsePlan({ ...plan(), items: [{ ...plan().items[0], repository: "caller" }] }, configuration, ["R1"]),
            /Unknown repository: caller/, "research admission must not grant a backlog or delivery target");
        f.app.lifecycle.configure({ ...configuration,
            referenceRepositories: Object.fromEntries(Object.entries(configuration.referenceRepositories).reverse()) }, actor);
        assert.equal(JSON.stringify(await sourcePins(f.app.lifecycle)), JSON.stringify(referencePins),
            "shared canonical ordering must not look like source drift after admission");
    } finally { f.cleanup(); }
});

test("reference source configuration keeps legacy scopes stable and rejects ambiguous aliases", () => {
    const legacy = config();
    assert.deepEqual(parseConfiguration(legacy), legacy);
    assert.deepEqual(parseConfiguration({ ...legacy, referenceRepositories: {} }), legacy);
    const reference = { ...legacy.repositories.common!, localPath: "consumer", account: "local-reader" };
    const configured = parseConfiguration({ ...legacy, referenceRepositories: { consumer: reference } });
    assert.deepEqual(configured.repositories, legacy.repositories);
    assert.deepEqual(analysisConfiguration(configured), {
        repositories: { common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev" } },
        referenceRepositories: { consumer: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev" } },
    });
    assert.deepEqual(sharedConfiguration(configured).referenceRepositories?.consumer,
        { ...reference, localPath: ".", account: "local-account-required" });
    assert.throws(() => parseConfiguration({ ...legacy, referenceRepositories: { common: reference } }), /distinct aliases/);
    assert.throws(() => parseConfiguration({ ...legacy, referenceRepositories: { consumer: { ...reference, hostname: "https://github.com" } } }), /hostname/i);
});

test("admitting a reference repository requires new confirmation and invalidates the previous execution scope", async () => {
    const f = fixture();
    try {
        f.app.lifecycle.configure(config(), actor);
        const feature = f.app.execute({ kind: "create_feature", requestId: "reference-scope", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const execution = f.app.lifecycle.begin(feature.id, "design", actor);
        const configuration = config();
        configuration.referenceRepositories = { consumer: { ...configuration.repositories.common!, localPath: "consumer" } };
        const command = { kind: "configure", configuration };
        const preview = f.app.prepare(command);
        assert.ok(preview.consentKey);
        await assert.rejects(() => f.app.dispatch(command, actor), /confirmation|approval|consent/i);
        await f.app.dispatch(command, actor, { granted: true, revisionId: preview.consentKey!, actor });
        assert.throws(() => f.app.lifecycle.assertFresh(feature.id, execution.id), /configuration.*changed/);
        assert.equal(f.app.lifecycle.store.execution(feature.id, execution.id).configurationId, execution.configurationId);
    } finally { f.cleanup(); }
});

test("completion cannot waive an unresolved independent review before its round limit", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    try {
        const { feature } = await approvedDispatchWave(app, "remote");
        await app.lifecycle.dispatch(feature.id);
        for (const pr of provider.prs.values()) pr.status = "merged";
        const planArtifact = app.lifecycle.plan(feature.id).artifact;
        app.lifecycle.store.artifact(feature.id, "monitor", feature.current.id,
            await app.lifecycle.observe(feature.id), planArtifact.id);
        approve(app, feature.id, "dispatch");
        await app.lifecycle.dispatch(feature.id);
        provider.prs.get("C")!.status = "merged";
        const report = await app.lifecycle.observe(feature.id);
        report.validation = plan().items.flatMap((item) => item.acceptanceCriteria.map((criterion) => ({
            itemId: item.id, criterion, status: "addressed" as const, evidence: "Verified behavior.",
        })));
        report.reviews = [{
            itemId: "A", head: provider.prs.get("A")!.head, round: 1, maxRounds: 3,
            pass: false, status: "changes_requested", suggestedFeedback: "Fix the ownership defect.",
            findings: [{ id: "F1", severity: "major", category: "concurrency", file: "A.kt",
                location: "A.call", evidence: "Ownership is lost before delivery.", requiredChange: "Retain ownership." }],
        }];
        app.lifecycle.store.artifact(feature.id, "monitor", feature.current.id, report, planArtifact.id);
        const blocked = app.lifecycle.gate(feature.id, "complete");
        assert.equal(report.delivered, true, "provider delivery alone is not source-review approval");
        assert.equal(blocked.ready, false);
        assert.match(blocked.blockers.join(" "), /independent.*review/i);
        assert.throws(() => approve(app, feature.id, "complete"), /independent.*review/i);
        report.reviews[0] = { ...report.reviews[0]!, pass: true, status: "approved", findings: [], suggestedFeedback: null };
        app.lifecycle.store.artifact(feature.id, "monitor", feature.current.id, report, planArtifact.id);
        assert.equal(app.lifecycle.gate(feature.id, "complete").ready, true);
    } finally { app.close(); f.cleanup(); }
});

test("monitor rejects PR drift during review and never saves stale validation", async () => {
    for (const change of ["head", "canonical-pr"] as const) {
        const f = fixture();
        const provider = new FakeProvider();
        const app = new Application({ ...f.options, provider });
        const oldHome = process.env.SOFTWARE_FACTORY_HOME;
        const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
        process.env.SOFTWARE_FACTORY_HOME = f.directory;
        process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
        try {
            const { feature } = await approvedDispatchWave(app, "remote");
            await app.lifecycle.dispatch(feature.id);
            const execution = app.lifecycle.begin(feature.id, "monitor", actor);
            const h = harness(app, execution);
            const agent = h.context.agent;
            h.context.agent = async (prompt, options) => {
                const result = await agent(prompt, options);
                if (options?.label?.includes(":validate:A:")) {
                    const pr = provider.prs.get("A")!;
                    provider.prs.set("A", change === "head" ? { ...pr, head: "new-head" }
                        : { ...pr, number: pr.number + 100, url: `${pr.url}00` });
                }
                return result;
            };
            await assert.rejects(() => monitorRun(h.context, { provider }),
                (error: unknown) => error instanceof FactoryError && error.code === "stale_pr");
            assert.equal(app.lifecycle.store.latest(feature.id, "monitor"), null);
        } finally {
            if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
            if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
            app.close(); f.cleanup();
        }
    }
});

test("monitor does not reuse cached validation for another PR with the same head", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        const { feature } = await approvedDispatchWave(app, "remote");
        await app.lifecycle.dispatch(feature.id);
        const first = app.lifecycle.begin(feature.id, "monitor", actor);
        await finished(app, feature.id, first, () => monitorRun(harness(app, first).context, { provider }));
        const pr = provider.prs.get("A")!;
        provider.prs.set("A", { ...pr, number: pr.number + 100, url: `${pr.url}00` });
        const second = app.lifecycle.begin(feature.id, "monitor", actor);
        const h = harness(app, second);
        await finished(app, feature.id, second, () => monitorRun(h.context, { provider }));
        assert.equal(h.labels.filter((label) => label.includes(":validate:A:")).length, 1);
        assert.equal(h.labels.filter((label) => label.includes(":validate:B:")).length, 0,
            "unchanged PR evidence still avoids another model invocation");
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("source pinning never falls back to or follows a checkout outside the workspace", () => {
    const f = fixture();
    try {
        initializeRepository(f.workspace);
        const outside = path.join(f.directory, "outside");
        mkdirSync(outside);
        initializeRepository(outside);
        assert.throws(() => repositorySourceRoot(f.workspace, "../outside"),
            (error: unknown) => error instanceof FactoryError && error.code === "source_repository_outside_workspace");
        const link = path.join(f.workspace, "linked");
        symlinkSync(outside, link, process.platform === "win32" ? "junction" : "dir");
        assert.throws(() => repositorySourceRoot(f.workspace, "linked"),
            (error: unknown) => error instanceof FactoryError && error.code === "source_repository_outside_workspace");
        assert.throws(() => repositorySourceRoot(f.workspace, "missing"),
            (error: unknown) => error instanceof FactoryError && error.code === "source_repository_missing");
    } finally { f.cleanup(); }
});

test("partial local application restores only completed writes and never follows an escaping link", () => {
    const f = fixture();
    try {
        writeFileSync(path.join(f.workspace, "A.kt"), "original");
        const outside = path.join(f.directory, "outside");
        mkdirSync(outside);
        symlinkSync(outside, path.join(f.workspace, "link"), process.platform === "win32" ? "junction" : "dir");
        const backups = new Map<string, LocalBackup>();
        assert.throws(() => applyLocalFiles(f.workspace, [
            { path: "A.kt", action: "write", content: "generated" },
            { path: "link/escape.kt", action: "write", content: "blocked" },
        ], backups), /escapes repository root/);
        backups.set("untouched.kt", { content: Buffer.from("untouched"), mode: undefined, applied: false, written: null });
        restoreLocalFiles(f.workspace, backups);
        assert.equal(readFileSync(path.join(f.workspace, "A.kt"), "utf8"), "original");
    } finally { f.cleanup(); }
});

test("local restoration preserves concurrent edits while restoring unrelated files", () => {
    const f = fixture();
    try {
        writeFileSync(path.join(f.workspace, "A.kt"), "original");
        writeFileSync(path.join(f.workspace, "B.kt"), "original B");
        const backups = new Map<string, LocalBackup>();
        applyLocalFiles(f.workspace, [
            { path: "A.kt", action: "write", content: "generated A" },
            { path: "B.kt", action: "delete", content: "" },
        ], backups);
        writeFileSync(path.join(f.workspace, "A.kt"), "user edit");
        assert.throws(() => restoreLocalFiles(f.workspace, backups), /preserved/);
        assert.equal(readFileSync(path.join(f.workspace, "A.kt"), "utf8"), "user edit");
        assert.equal(readFileSync(path.join(f.workspace, "B.kt"), "utf8"), "original B");
    } finally { f.cleanup(); }
});

test("plan semantics reject cycles, missing coverage and unknown repositories", () => {
    const cyclic = plan();
    cyclic.items[0]!.dependsOn = ["C"];
    assert.throws(() => parsePlan(cyclic, config(), ["R1"]), /cycle/);
    assert.throws(() => parsePlan(plan(), config(), ["R1", "R2"]), /Every approved requirement/);
    const unknown = plan();
    unknown.items[0]!.repository = "toString";
    assert.throws(() => parsePlan(unknown, config(), ["R1"]), /Unknown repository/);
});

test("parsePlanOutput accepts Markdown narrative + trailing fenced JSON, dedupes criteria and allows omitted tests", () => {
    const raw = [
        "# Rollout Plan",
        "",
        "Deliver the common flag guard in wave 1 with full unit coverage.",
        "",
        "```json",
        JSON.stringify({
            items: [{
                id: "C1",
                title: "Add common guard",
                repository: "common",
                description: "Implement the common guard cleanly.",
                requirementIds: ["R1", "R1"],
                acceptanceCriteria: ["Guarded by default-off flag", "Guarded by default-off flag", "Unit test passes"],
                files: ["src/Guard.kt", "src/Guard.kt"],
            }],
        }, null, 2),
        "```",
    ].join("\n");

    const parsed = parsePlanOutput(raw, config(), ["R1"]);
    assert.equal(parsed.summary, "Deliver the common flag guard in wave 1 with full unit coverage.");
    assert.match(parsed.planMarkdown ?? "", /^# Rollout Plan/);
    assert.deepEqual(parsed.items[0]?.requirementIds, ["R1"]);
    assert.deepEqual(parsed.items[0]?.acceptanceCriteria, ["Guarded by default-off flag", "Unit test passes"]);
    assert.deepEqual(parsed.items[0]?.files, ["src/Guard.kt"]);
    assert.deepEqual(parsed.items[0]?.tests, []);
    assert.deepEqual(parsed.blockingUnknowns, []);

    const diff = diffPlanSnapshots(
        parsed as unknown as Record<string, unknown>,
        { ...parsed, planMarkdown: "# Rollout Plan\n\nWave 1 and wave 2 rollout details." } as unknown as Record<string, unknown>,
    );
    assert.equal(diff.changed, true);
    assert.equal(diff.markdownDiff?.changed, true);
});

test("parsePlanReviewOutput handles Markdown VERDICT: GO, VERDICT: REVISE and fail-closed edge cases", () => {
    const go = parsePlanReviewOutput("VERDICT: GO\n\nAll requirements, repositories, and dependencies check out.\n\n## Findings\n- None");
    assert.equal(go.pass, true);
    assert.equal(go.verdict, "GO");
    assert.deepEqual(go.findings, []);

    const revise = parsePlanReviewOutput("VERDICT: REVISE\n\n## Findings\n- PBI C1 omits rollback criteria\n- Missing test command for common");
    assert.equal(revise.pass, false);
    assert.equal(revise.verdict, "REVISE");
    assert.deepEqual(revise.findings, ["PBI C1 omits rollback criteria", "Missing test command for common"]);

    const goWithBlocker = parsePlanReviewOutput("VERDICT: GO\n\n## Findings\n- Blocking: requirement R2 is uncovered");
    assert.equal(goWithBlocker.pass, false);
    assert.equal(goWithBlocker.verdict, "REVISE");
    assert.deepEqual(goWithBlocker.findings, ["Blocking: requirement R2 is uncovered"]);

    const jsonGo = parsePlanReviewOutput({ pass: true, findings: [] });
    assert.equal(jsonGo.pass, true);

    const empty = parsePlanReviewOutput("");
    assert.equal(empty.pass, false);
    assert.equal(empty.unparseable, true);

    assert.throws(() => parsePlanOutput("{not json}", config(), ["R1"]), /invalid_plan|JSON object/i);
    const malformedReview = parsePlanReviewOutput("{not json}");
    assert.equal(malformedReview.pass, false);
    assert.equal(malformedReview.unparseable, true);

    const singleObjFinding = parsePlanReviewOutput({ pass: true, findings: { issue: "PBI A leaves R2 uncovered" } });
    assert.equal(singleObjFinding.pass, false);
    assert.equal(singleObjFinding.verdict, "REVISE");
    assert.deepEqual(singleObjFinding.findings, ["PBI A leaves R2 uncovered"]);

    const singleObjSuggestion = parsePlanReviewOutput({ pass: true, findings: { severity: "suggestion", issue: "Optional naming tweak" } });
    assert.equal(singleObjSuggestion.pass, true);
    assert.equal(singleObjSuggestion.verdict, "GO");
    assert.deepEqual(singleObjSuggestion.findings, []);

    const unknownKeyFinding = parsePlanReviewOutput({ pass: true, findings: { detail: "Missing rollback step" } });
    assert.equal(unknownKeyFinding.pass, false);
    assert.equal(unknownKeyFinding.verdict, "REVISE");
    assert.equal(unknownKeyFinding.findings.length, 1);
    assert.match(unknownKeyFinding.findings[0]!, /Missing rollback step/);

    for (const invalidFindings of [true, 42, {}, [null], [123]]) {
        const parsed = parsePlanReviewOutput({ pass: true, findings: invalidFindings });
        assert.equal(parsed.pass, false, `findings=${JSON.stringify(invalidFindings)} must never pass`);
        assert.equal(parsed.unparseable, true, `findings=${JSON.stringify(invalidFindings)} must fail closed as unparseable`);
    }
});

test("planRun accepts Markdown + fenced JSON planner output and Markdown plan-review verdicts", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    const app = new Application({ ...f.options, provider });
    try {
        app.lifecycle.configure(config(), actor);
        const feature = app.execute({ kind: "create_feature", requestId: "md-plan", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor, { granted: true, revisionId: feature.current.id, actor });
        app.lifecycle.store.artifact(feature.id, "design", feature.current.id, { recommendation: "Ready for human review", design: { title: "Guard", summary: "Markdown design", markdown: "# Design\nDetails." } });
        approve(app, feature.id, "design");

        const execution = app.lifecycle.begin(feature.id, "plan", actor);
        let plannerCalls = 0;
        let reviewCalls = 0;
        const schemasSeen: unknown[] = [];
        const h = harness(app, execution);
        h.context.agent = async (_prompt, options) => {
            schemasSeen.push(options?.schema);
            if (options?.label?.startsWith("Factory:planner:")) {
                plannerCalls++;
                return [
                    "## Rollout Waves",
                    "",
                    `Wave ${plannerCalls}: implement guard in common.`,
                    "",
                    "```json",
                    JSON.stringify({
                        items: [{
                            id: "C1",
                            title: "Common guard",
                            repository: "common",
                            description: `Round ${plannerCalls} self-contained spec`,
                            requirementIds: ["R1"],
                            acceptanceCriteria: ["Guard default off", "Guard default off"],
                            files: ["src/Guard.kt"],
                        }],
                    }),
                    "```",
                ].join("\n");
            }
            reviewCalls++;
            return reviewCalls === 1
                ? "VERDICT: REVISE\n\n## Findings\n- Clarify rollback verification in C1"
                : "VERDICT: GO\n\n## Findings\n- None";
        };

        const result = object(await finished(app, feature.id, execution, () => planRun(h.context, { provider })), "Plan result");
        assert.equal(result.outcome, "plan_ready_for_review");
        assert.equal(plannerCalls, 2);
        assert.equal(reviewCalls, 2);
        assert.ok(schemasSeen.every((s) => s === undefined), "planRun should not pass rigid JSON schemas");
        const planArtifact = app.lifecycle.store.state(feature.id).artifacts.findLast((a) => a.kind === "plan");
        const content = object(planArtifact?.content, "saved plan");
        assert.match(String(content.planMarkdown ?? ""), /Wave 2: implement guard in common/);
        assert.equal(Array.isArray(content.reviewHistory) ? content.reviewHistory.length : 0, 2);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close();
        f.cleanup();
    }
});

test("external success followed by connection loss is reconciled, never duplicated", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    try {
        app.lifecycle.configure(config(), actor);
        const feature = app.execute({ kind: "create_feature", requestId: "reconcile", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor, { granted: true, revisionId: feature.current.id, actor });
        const design = app.lifecycle.store.artifact(feature.id, "design", feature.current.id, { recommendation: "GO to Planning" });
        approve(app, feature.id, "design");
        app.lifecycle.store.artifact(feature.id, "plan", feature.current.id, plan(), design.id);
        approve(app, feature.id, "plan"); approve(app, feature.id, "backlog");
        provider.failAfterCreate = true;
        await assert.rejects(() => app.lifecycle.backlog(feature.id), /Connection lost/);
        assert.equal(provider.creations, 1);
        assert.equal(app.lifecycle.store.state(feature.id).operations[0]?.status, "reconciliation_required");
        await app.lifecycle.backlog(feature.id);
        assert.equal(provider.creations, 3);
        const evidence = app.lifecycle.stage0(feature.id).approval.reference;
        writeFileSync(evidence, "{}");
        assert.throws(() => app.lifecycle.stage0(feature.id), /modified/);
        assert.equal(readFileSync(evidence, "utf8"), "{}");
    } finally { app.close(); f.cleanup(); }
});

test("revoking a parent approval stops future sends and invalidates downstream approval lineage", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    try {
        app.lifecycle.configure(config(), actor);
        const feature = app.execute({ kind: "create_feature", requestId: "revocation", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor, { granted: true, revisionId: feature.current.id, actor });
        const design = app.lifecycle.store.artifact(feature.id, "design", feature.current.id, { recommendation: "GO to Planning" });
        approve(app, feature.id, "design");
        app.lifecycle.store.artifact(feature.id, "plan", feature.current.id, plan(), design.id);
        approve(app, feature.id, "plan"); approve(app, feature.id, "backlog");
        provider.afterCreate = () => {
            provider.afterCreate = undefined;
            const preview = app.lifecycle.gate(feature.id, "design");
            app.lifecycle.decide(feature.id, "design", preview.scopeHash, false, { ...actor, reference: randomUUID() });
        };
        await assert.rejects(() => app.lifecycle.backlog(feature.id), /approval was revoked/);
        assert.equal(provider.creations, 1, "an already-admitted send is retained, but no later item is created");
        assert.equal(app.lifecycle.gate(feature.id, "plan").approved, false);
        approve(app, feature.id, "design");
        assert.equal(app.lifecycle.gate(feature.id, "plan").approved, false, "renewing a parent does not silently renew its descendants");
    } finally { app.close(); f.cleanup(); }
});

test("PR feedback rechecks configuration, requirements, cancellation, binding and live head after asynchronous reads", async () => {
    const cases = { configuration: "stale_scope", requirements: "plan_required", cancellation: "feature_cancelled", binding: "monitor_required", head: "stale_pr" };
    for (const [change, code] of Object.entries(cases)) {
        const f = fixture();
        const provider = new FakeProvider();
        const app = new Application({ ...f.options, provider });
        try {
            const feature = await feedbackFeature(app);
            const command = { kind: "post_pr_feedback", featureId: feature.id, itemId: "A", requestId: "racing-feedback", body: "@copilot Address this reviewed gap." };
            const consent = { granted: true as const, revisionId: app.prepare(command).consentKey!, actor };
            provider.findFeedback = async () => {
                if (change === "configuration") {
                    const updated = config();
                    updated.repositories.common!.account = "new-account";
                    app.lifecycle.configure(updated, actor);
                } else if (change === "requirements") {
                    app.execute({ kind: "revise_requirements", featureId: feature.id, expectedRevision: feature.current.id,
                        input: { ...requirements(), title: "Revised requirements" } }, actor);
                } else if (change === "cancellation") {
                    app.lifecycle.store.change(feature.id, (state) => { state.cancelled = true; });
                } else if (change === "binding") {
                    const replacement = { ...provider.prs.get("A")!, number: 9001, url: "https://github.com/example/common/pull/9001" };
                    provider.prs.set("replacement", replacement);
                    await app.lifecycle.attachPr(feature.id, "A", replacement.number, actor);
                } else provider.prs.get("A")!.head = "new-head";
                return null;
            };
            await assert.rejects(() => app.dispatch(command, actor, consent),
                (error: unknown) => error instanceof FactoryError && error.code === code, change);
            assert.equal(provider.comments, 0, `${change} must stop feedback before the provider send`);
            assert.equal(app.lifecycle.store.state(feature.id).operations.find((entry) => entry.kind === "feedback")?.status, "failed");
        } finally { app.close(); f.cleanup(); }
    }
});

test("uncertain feedback reconciles its original target after canonical PR and configuration changes without reposting", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const lookups: { slug: string; number: number }[] = [];
    let remoteReceipt: Json | null = null;
    try {
        const feature = await feedbackFeature(app);
        const original = provider.prs.get("A")!;
        provider.findFeedback = async (repo, number) => {
            lookups.push({ slug: repo.slug, number });
            return remoteReceipt;
        };
        provider.postFeedback = async () => {
            provider.comments++;
            remoteReceipt = { commentId: 71, url: `${original.url}#issuecomment-71` };
            throw new Error("Connection lost after posting");
        };
        const command = { kind: "post_pr_feedback", featureId: feature.id, itemId: "A", requestId: "uncertain-feedback", body: "@copilot Address this reviewed gap." };
        await assert.rejects(() => app.dispatch(command, actor, { granted: true, revisionId: app.prepare(command).consentKey!, actor }), /Connection lost/);
        const operation = app.lifecycle.store.state(feature.id).operations.find((entry) => entry.kind === "feedback")!;
        assert.equal(operation.status, "reconciliation_required");
        const replacement = { ...original, number: 9002, url: "https://github.com/example/common/pull/9002" };
        provider.prs.set("replacement", replacement);
        await app.lifecycle.attachPr(feature.id, "A", replacement.number, actor);
        const updated = config();
        updated.repositories.common!.slug = "example/replacement";
        app.lifecycle.configure(updated, actor);
        const reconcile = { kind: "reconcile_operation", featureId: feature.id, operationKey: operation.key };
        await app.dispatch(reconcile, actor, { granted: true, revisionId: app.prepare(reconcile).consentKey!, actor });
        assert.deepEqual(lookups.at(-1), { slug: "example/common", number: original.number });
        assert.equal(provider.comments, 1, "reconciliation only reads the original target");
        assert.equal(app.lifecycle.store.state(feature.id).operations.find((entry) => entry.key === operation.key)?.status, "completed");
    } finally { app.close(); f.cleanup(); }
});

test("Stage 3 defaults to local coding mode and runs the multi-round builder <-> independent reviewer loop before publishing a PR", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        initializeRepository(f.workspace);
        app.lifecycle.configure(config(), actor);
        const feature = app.execute({ kind: "create_feature", requestId: "local-loop", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor, { granted: true, revisionId: feature.current.id, actor });
        const design = app.lifecycle.store.artifact(feature.id, "design", feature.current.id, { recommendation: "GO to Planning" });
        approve(app, feature.id, "design");
        const singleItemPlan: Plan = {
            summary: "Implement A locally.",
            items: [plan().items[0]!],
            blockingUnknowns: [],
        };
        app.lifecycle.store.artifact(feature.id, "plan", feature.current.id, singleItemPlan, design.id);
        approve(app, feature.id, "plan");
        approve(app, feature.id, "backlog");
        await app.lifecycle.backlog(feature.id);

        const dispatchGate = app.lifecycle.gate(feature.id, "dispatch");
        const dispatchScope = object(dispatchGate.scope, "Dispatch scope");
        assert.deepEqual(dispatchScope.delivery, { mode: "local", maxReviewRounds: 3 }, "local coding mode with 3 review rounds must be the default");
        approve(app, feature.id, "dispatch");
        const preparedDispatch = app.prepare({ kind: "dispatch_work", featureId: feature.id });
        assert.deepEqual(object(preparedDispatch.scope, "Prepared dispatch_work scope").delivery, { mode: "local", maxReviewRounds: 3 });

        const implementExec = app.lifecycle.begin(feature.id, "implement", actor);
        assert.deepEqual(implementExec.delivery, { mode: "local", maxReviewRounds: 3 });
        const h = harness(app, implementExec);
        const baseAgent = h.context.agent;
        h.context.agent = async (prompt, options) => {
            const label = options?.label || "";
            h.labels.push(label);
            if (label === "Factory:coder:A:round-1") {
                assert.doesNotMatch(prompt, /retirementNoteApproval/, "the standard route's coding handoff is unchanged");
                return {
                    summary: "Initial implementation of A.",
                    files: [{ path: "A.kt", action: "write", content: "class A { fun call() = \"v1\" }\n" }],
                    testsAddedOrUpdated: ["ATest.kt"],
                    blockingUnknowns: [],
                };
            }
            if (label === "Factory:code-reviewer:A:round-1") {
                assert.match(prompt, /\+class A \{ fun call\(\) = \\"v1\\" \}/, "independent reviewer must receive the actual diff from round 1");
                return {
                    pass: false,
                    summary: "Missing null-safety guard for legacy response shape.",
                    criteria: [{ criterion: "A preserves the response contract.", status: "partial", evidence: "A.kt omits null-check on legacy field." }],
                    findings: [{
                        id: "F1", severity: "major", category: "compatibility",
                        file: "A.kt", location: "A.call",
                        evidence: "Null legacy field causes NPE.",
                        requiredChange: "Preserve null-safe response shape in A.call.",
                    }],
                };
            }
            if (label === "Factory:coder:A:round-2") {
                assert.match(prompt, /Preserve null-safe response shape in A\.call/, "builder round 2 must receive reviewer findings from round 1");
                return {
                    summary: "Fixed null-safety guard in A.kt per independent reviewer.",
                    files: [{ path: "A.kt", action: "write", content: "class A { fun call(input: String?) = input ?: \"default\" }\n" }],
                    testsAddedOrUpdated: ["ATest.kt"],
                    blockingUnknowns: [],
                };
            }
            if (label === "Factory:code-reviewer:A:round-2") {
                assert.match(prompt, /input \?: \\"default\\"/, "independent reviewer round 2 must inspect the updated diff");
                return {
                    pass: true,
                    summary: "All findings resolved and compatibility contract verified.",
                    criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "A.kt handles null inputs safely." }],
                    findings: [],
                };
            }
            return baseAgent(prompt, options);
        };

        useCodeFeatureFixtures(h);
        const result = object(await finished(app, feature.id, implementExec, () => implementRun(h.context, { provider })), "Implement result");
        assert.equal(result.outcome, "implementation_reviewed");
        assert.equal(result.mode, "local");
        assert.equal(result.maxRounds, 3);
        assert.equal(provider.localPublishes, 1, "local mode must publish the branch and open a PR after reviewer passes");
        assert.equal(provider.sends, 0, "local mode must not invoke remote coding-agent dispatch");
        assert.equal(provider.localPublications.get("A")?.roundsCompleted, 2);
        const resultItems = result.items as Record<string, unknown>[];
        assert.equal(resultItems[0]?.observerStatus, "ready-for-human-merge", "implementRun must automatically continue into runPrObserver until ready-for-human-merge");
        assert.equal(readFileSync(path.join(f.workspace, "A.kt"), "utf8"), "// baseline\n");
        const declaredImplementPhases = implementWorkflow.meta.phases.map((entry) => entry.title);
        assert.ok(h.phases.length > 0);
        for (const emitted of h.phases) {
            assert.ok(declaredImplementPhases.includes(emitted), `undeclared implement phase emitted: ${emitted}`);
        }
        assert.deepEqual(h.phases, declaredImplementPhases);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("a flight-retirement note reaches independently reviewed local coding without any design, plan, or remote dispatch", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        initializeRepository(f.workspace);
        app.lifecycle.configure(config(), actor);
        const feature = app.execute({ kind: "create_feature", requestId: "retirement-route", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor, { granted: true, revisionId: feature.current.id, actor });
        const noExceptions = { apiIpcContractChange: false, behaviorChangeBeyondSwitch: false, addsReplacementSwitch: false, removesIndependentFallback: false, unresolvedDecisions: [] };
        app.lifecycle.saveRetirementNote(feature.id, feature.current.id, {
            flights: ["compat_v1_enabled"], repository: "common",
            permanentBehavior: "The compatible response shape returned while the flight is ON becomes the only behavior.",
            deletionBoundaries: ["Flight definition compat_v1_enabled", "The OFF-only branch in A.call"],
            retainedFallbacks: ["The error path for an unavailable provider"],
            exposureUncertainty: "Production exposure has not been confirmed from this note.",
            focusedTests: ["A compatibility test"], proposedReviewer: "Example Reviewer",
            rollbackConfiguration: "Keep the remote configuration entry until older binaries age out.",
            exceptions: noExceptions, files: ["A.kt"],
        });
        assert.equal(app.lifecycle.store.latest(feature.id, "design"), null);
        assert.equal(app.lifecycle.store.latest(feature.id, "plan"), null);

        // Nothing downstream is reachable before the exact note is approved.
        assert.equal(app.lifecycle.gate(feature.id, "backlog").ready, false);
        assert.throws(() => app.lifecycle.begin(feature.id, "implement", actor), FactoryError);
        const approver = { id: "ado-approver-1", displayName: "Example Approver" };
        const noteDecision = app.lifecycle.decide(feature.id, "retirement", app.lifecycle.gate(feature.id, "retirement").scopeHash, true,
            { ...actor, reference: randomUUID(), ado: approver });
        approve(app, feature.id, "backlog");
        await app.lifecycle.backlog(feature.id);
        assert.equal(provider.creations, 1, "exactly one work item is created for the one derived execution item");
        assert.throws(() => app.lifecycle.begin(feature.id, "implement", actor), FactoryError, "dispatch needs its own approval");
        approve(app, feature.id, "dispatch");
        assert.equal(provider.sends, 0);

        const implementExec = app.lifecycle.begin(feature.id, "implement", actor);
        const h = harness(app, implementExec);
        const criteria = app.lifecycle.plan(feature.id).value.items[0]!.acceptanceCriteria;
        const baseAgent = h.context.agent;
        h.context.agent = async (prompt, options) => {
            const label = options?.label || "";
            h.labels.push(label);
            if (label === "Factory:coder:FLIGHT-RETIREMENT:round-1") {
                assert.match(prompt, /Flight definition compat_v1_enabled/, "the coder receives the approved deletion boundaries");
                assert.match(prompt, /The error path for an unavailable provider/, "the coder receives the retained fallbacks");
                // The workers must be able to see which exact note was approved by whom, apart from the requirements approval.
                assert.match(prompt, /retirementNoteApproval/);
                for (const evidence of [noteDecision.id, noteDecision.targetId, noteDecision.scopeHash, approver.id, approver.displayName]) {
                    assert.ok(prompt.includes(evidence), `the coder receives the recorded retirement approval (${evidence})`);
                }
                assert.match(prompt, /software_factory_approval_evidence/);
                return { summary: "Remove the retired flight.", files: [{ path: "A.kt", action: "write", content: "class A { fun call() = \"v1\" }\n" }],
                    testsAddedOrUpdated: ["A compatibility test"], blockingUnknowns: [] };
            }
            if (label === "Factory:code-reviewer:FLIGHT-RETIREMENT:round-1") {
                return { pass: true, summary: "Only the approved flight was removed.", findings: [],
                    criteria: criteria.map((criterion) => ({ criterion, status: "addressed", evidence: "A.kt inspected against the approved note." })) };
            }
            return baseAgent(prompt, options);
        };
        useCodeFeatureFixtures(h);
        const result = object(await finished(app, feature.id, implementExec, () => implementRun(h.context, { provider })), "Implement result");
        assert.equal(result.outcome, "implementation_reviewed");
        assert.equal(result.mode, "local");
        assert.ok(h.labels.includes("Factory:code-reviewer:FLIGHT-RETIREMENT:round-1"), "the independent code reviewer still runs");
        assert.equal(provider.localPublishes, 1);
        assert.equal(provider.sends, 0, "local coding never uses remote coding-agent dispatch");
        assert.equal((result.items as Record<string, unknown>[])[0]?.observerStatus, "ready-for-human-merge");
        assert.equal(readFileSync(path.join(f.workspace, "A.kt"), "utf8"), "// baseline\n", "the source checkout is only changed by a reviewed publication");

        // Delivery still needs monitor evidence and a separate human acceptance; there is still no design or plan.
        assert.equal(app.lifecycle.gate(feature.id, "complete").ready, false);
        provider.prs.get("FLIGHT-RETIREMENT")!.status = "merged";
        const monitorExec = app.lifecycle.begin(feature.id, "monitor", actor);
        const monitor = harness(app, monitorExec);
        const agent = monitor.context.agent;
        monitor.context.agent = async (prompt, options) => options?.label?.includes(":validate:FLIGHT-RETIREMENT:")
            ? { criteria: criteria.map((criterion) => ({ criterion, status: "addressed", evidence: "A.kt and the compatibility test." })) }
            : agent(prompt, options);
        await finished(app, feature.id, monitorExec, () => monitorRun(monitor.context, { provider }));
        const complete = app.lifecycle.gate(feature.id, "complete");
        assert.equal(complete.ready, true, complete.blockers.join("; "));
        assert.equal(complete.approved, false, "acceptance is a separate human decision");
        approve(app, feature.id, "complete");
        assert.equal(app.lifecycle.gate(feature.id, "complete").approved, true);
        assert.equal(app.lifecycle.store.latest(feature.id, "design"), null);
        assert.equal(app.lifecycle.store.latest(feature.id, "plan"), null);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

for (const correction of ["verbatim", "still-paraphrased"] as const) test(`a retirement review that paraphrases the derived criteria gets one format correction (${correction})`, async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        initializeRepository(f.workspace);
        app.lifecycle.configure(config(), actor);
        const feature = app.execute({ kind: "create_feature", requestId: `retirement-format-${correction}`, input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor, { granted: true, revisionId: feature.current.id, actor });
        app.lifecycle.saveRetirementNote(feature.id, feature.current.id, {
            flights: ["compat_v1_enabled"], repository: "common",
            permanentBehavior: "The compatible response shape returned while the flight is ON becomes the only behavior.",
            deletionBoundaries: ["Flight definition compat_v1_enabled", "The OFF-only branch in A.call"],
            retainedFallbacks: ["The error path for an unavailable provider"],
            exposureUncertainty: "Production exposure has not been confirmed from this note.",
            focusedTests: ["A compatibility test"], proposedReviewer: "Example Reviewer",
            rollbackConfiguration: "Keep the remote configuration entry until older binaries age out.",
            exceptions: { apiIpcContractChange: false, behaviorChangeBeyondSwitch: false, addsReplacementSwitch: false, removesIndependentFallback: false, unresolvedDecisions: [] },
            files: ["A.kt"],
        });
        app.lifecycle.decide(feature.id, "retirement", app.lifecycle.gate(feature.id, "retirement").scopeHash, true,
            { ...actor, reference: randomUUID(), ado: { id: "ado-approver-1", displayName: "Example Approver" } });
        approve(app, feature.id, "backlog");
        await app.lifecycle.backlog(feature.id);
        approve(app, feature.id, "dispatch");

        const implementExec = app.lifecycle.begin(feature.id, "implement", actor);
        const h = harness(app, implementExec);
        const criteria = app.lifecycle.plan(feature.id).value.items[0]!.acceptanceCriteria;
        const reviews: string[][] = [];
        const baseAgent = h.context.agent;
        h.context.agent = async (prompt, options) => {
            const label = options?.label || "";
            h.labels.push(label);
            if (label === "Factory:coder:FLIGHT-RETIREMENT:round-1") {
                return { summary: "Remove the retired flight.", files: [{ path: "A.kt", action: "write", content: "class A { fun call() = \"v1\" }\n" }],
                    testsAddedOrUpdated: ["A compatibility test"], blockingUnknowns: [] };
            }
            if (label === "Factory:code-reviewer:FLIGHT-RETIREMENT:round-1") {
                const returned = reviews.length === 0 || correction === "still-paraphrased"
                    ? criteria.map((criterion) => `Reviewer summary of: ${criterion.slice(0, 24)}`) : criteria;
                reviews.push(returned);
                if (reviews.length === 2) assert.match(prompt, /unmatchedCriteria/, "the format correction names the criteria that did not match");
                return { pass: true, summary: "Only the approved flight was removed.", findings: [],
                    criteria: returned.map((criterion) => ({ criterion, status: "addressed", evidence: "A.kt inspected against the approved note." })) };
            }
            return baseAgent(prompt, options);
        };
        useCodeFeatureFixtures(h);
        const run = () => finished(app, feature.id, implementExec, () => implementRun(h.context, { provider }));
        if (correction === "verbatim") {
            const result = object(await run(), "Implement result");
            assert.equal(result.outcome, "implementation_reviewed");
            assert.equal(provider.localPublishes, 1);
        } else {
            await assert.rejects(run, (error: unknown) => error instanceof FactoryError && error.code === "implementation_review_no_go");
            assert.equal(provider.localPublishes, 0, "an invalid review after the one correction still publishes nothing");
        }
        assert.equal(reviews.length, 2, "exactly one format correction is requested");
        assert.equal(provider.sends, 0);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

for (const initialState of ["failing", "pending", "cancelled", "cancelled-review"] as const) test(`Stage 3 continues the original publication after ${initialState} observation`, async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    const controller = new AbortController();
    try {
        initializeRepository(f.workspace);
        app.lifecycle.configure(config(), actor);
        const feature = app.execute({ kind: "create_feature", requestId: "observer-continuation", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor, { granted: true, revisionId: feature.current.id, actor });
        const design = app.lifecycle.store.artifact(feature.id, "design", feature.current.id, { recommendation: "GO to Planning" });
        approve(app, feature.id, "design");
        app.lifecycle.store.artifact(feature.id, "plan", feature.current.id, { summary: "Implement A and observe PR.", items: [plan().items[0]!], blockingUnknowns: [] }, design.id);
        approve(app, feature.id, "plan");
        approve(app, feature.id, "backlog");
        await app.lifecycle.backlog(feature.id);
        approve(app, feature.id, "dispatch");

        const origPublishLocal = provider.publishLocal.bind(provider);
        provider.publishLocal = async (cfg, item, wi, marker, impl, binding) => {
            const res = await origPublishLocal(cfg, item, wi, marker, impl, binding);
            provider.prs.get(item.id)!.checks = initialState === "cancelled" ? "pending"
                : initialState === "cancelled-review" ? "passing" : initialState;
            if (initialState === "cancelled") controller.abort();
            return res;
        };

        const implementExec = app.lifecycle.begin(feature.id, "implement", actor);
        const h = harness(app, implementExec);
        h.context.signal = controller.signal;
        if (initialState === "cancelled-review") {
            const step = h.context.step;
            let interrupted = false;
            h.context.step = async (key, producer, options) => {
                const result = await step(key, producer, options);
                if (!interrupted && key.includes("independent-review-v2")) {
                    interrupted = true;
                    controller.abort();
                }
                return result;
            };
        }
        const baseAgent = h.context.agent;
        h.context.agent = async (prompt, options) => {
            const label = options?.label || "";
            h.labels.push(label);
            if (label === "Factory:coder:A:round-1") {
                return {
                    summary: "Initial implementation of A.",
                    files: [{ path: "A.kt", action: "write", content: "class A { fun call() = \"v1\" }\n" }],
                    testsAddedOrUpdated: ["ATest.kt"],
                    blockingUnknowns: [],
                };
            }
            if (label === "Factory:code-reviewer:A:round-1") {
                return {
                    pass: true,
                    summary: "Initial implementation looks good.",
                    criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "A.kt verified." }],
                    findings: [],
                };
            }
            return baseAgent(prompt, options);
        };

        useCodeFeatureFixtures(h);
        let continuation = h.context;
        let continuedExecution = implementExec;
        if (initialState === "pending") {
            const pending = object(await finished(app, feature.id, implementExec,
                () => implementRun(h.context, { provider })), "Pending implementation");
            assert.equal(pending.outcome, "implementation_pending");
            assert.equal(object((pending.items as Json[])[0], "Pending PR").observerStatus, "waiting-for-ci");
            const step = nextStep(app.lifecycle.store.view(feature.id), []);
            assert.equal(step.failed, undefined);
            assert.equal(step.action?.label, "Refresh published PRs");
            assert.equal(step.action?.command?.workflow, "implement");
            continuedExecution = app.lifecycle.begin(feature.id, "implement", actor);
            continuation = harness(app, continuedExecution).context;
            continuation.agent = async () => { throw new Error("Observation continuation must not rebuild or review source"); };
        } else {
            await assert.rejects(() => implementRun(h.context, { provider }),
                (error: unknown) => initialState.startsWith("cancelled")
                    ? error instanceof Error && error.name === "AbortError"
                    : error instanceof FactoryError && error.code === "pr_observer_blocked");
        }
        assert.equal(provider.localPublishes, initialState === "cancelled-review" ? 0 : 1);
        assert.equal(readFileSync(path.join(f.workspace, "A.kt"), "utf8"), "// baseline\n");
        if (provider.prs.has("A")) provider.prs.get("A")!.checks = "passing";
        continuation.signal = new AbortController().signal;
        const result = object(await finished(app, feature.id, continuedExecution,
            () => implementRun(continuation, { provider })), "Implement + Observer result");
        assert.equal(result.outcome, "implementation_reviewed");
        assert.equal(provider.localPublishes, 1, "continuation must not republish or repair the PR");
        assert.equal(h.labels.filter((label) => label.startsWith("Factory:coder:")).length, 1, "continuation must not restart the builder");
        assert.equal(h.labels.filter((label) => label.startsWith("Factory:code-reviewer:")).length, 1);
        const items = result.items as Record<string, unknown>[];
        assert.equal(items[0]?.observerStatus, "ready-for-human-merge");
        const observer = object(items[0]?.observer, "Observer result");
        assert.equal(observer.status, "ready-for-human-merge");
        assert.equal(readFileSync(path.join(f.workspace, "A.kt"), "utf8"), "// baseline\n");
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

for (const scenario of ["checkout", "stale", "fallback", "lost-stage", "partial-retry", "lost-policy", "lost-status", "uncertain", "revoked", "cancelled", "legacy-effects", "repeat-head"] as const) {
test(`Factory runs complete observer effects: ${scenario}`, async () => {
    const f = fixture();
    const service = adoObserverFixture(scenario === "stale" || scenario === "lost-policy" ? "stale" : scenario === "fallback" ? "fallback" : "checkout");
    if (scenario === "partial-retry") {
        service.state.stages.push({ type: "Stage", id: "another-stage", identifier: "Second", attempt: 1, state: "completed", result: "failed" });
    }
    const provider = new FakeProvider();
    provider.prepareObserverEffect = service.provider.prepareObserverEffect.bind(service.provider);
    provider.sendObserverMutation = service.provider.sendObserverMutation.bind(service.provider);
    provider.findObserverMutation = service.provider.findObserverMutation.bind(service.provider);
    const app = new Application({ ...f.options, provider });
    const abort = new AbortController();
    try {
        const { feature, decision, item } = await approvedDispatchWave(app, "local", { ...plan(), items: [plan().items[0]!] },
            { ...config(), repositories: { common: service.repository } });
        if (scenario === "legacy-effects") {
            app.lifecycle.store.change(feature.id, (state) => {
                const grant = state.decisions.find((entry) => entry.id === decision.id)!;
                const scope = object(grant.scope, "Dispatch scope");
                scope.observer = { engine: "pr-observer", maxRepairs: 2 };
                grant.scopeHash = hash(scope);
            });
        }
        const execution = app.lifecycle.begin(feature.id, "implement", actor);
        app.lifecycle.store.updateExecution(feature.id, execution.id, { status: "running" });
        const publication: Operation = {
            key: hash("fixture-publication"), kind: "dispatch", itemId: item.id,
            planId: app.lifecycle.plan(feature.id).artifact.id, configurationId: app.lifecycle.store.configuration()!.id,
            claimId: randomUUID(), approvalId: decision.id, dispatchMode: "local", status: "completed", error: null,
            updatedAt: new Date().toISOString(),
            publicationBinding: { branch: "factory/test", headSha: service.state.head,
                source: { head: "d".repeat(40), base: "d".repeat(40), indexTree: "e".repeat(40), tree: "f".repeat(40) },
                target: { provider: "ado", hostname: service.repository.hostname, slug: service.repository.slug, baseBranch: "dev",
                    publisherId: service.state.publisher, publisherAccount: "" } },
            receipt: { mode: "local", provider: "ado", marker: `software-factory-${hash("fixture-publication")}`, branch: "factory/test",
                headSha: service.state.head, prNumber: 42, url: String(object(service.snapshot(), "PR snapshot").url) },
        };
        provider.dispatches.set(`software-factory-${publication.key}`, publication.receipt!);
        app.lifecycle.store.change(feature.id, (state) => state.operations.push(publication));
        const workItem = [...provider.items.values()].find((entry) => entry.key === item.id)!;
        const h = harness(app, execution);
        h.context.signal = abort.signal;
        let workers = 0;
        h.context.agent = async () => { workers++; throw new Error("Infrastructure recovery must not spend a source repair turn."); };
        const originalSend = provider.sendObserverMutation.bind(provider);
        let revokeAtSend = scenario === "revoked" || scenario === "cancelled";
        provider.sendObserverMutation = async (...args) => {
            if (revokeAtSend) {
                revokeAtSend = false;
                if (scenario === "cancelled") abort.abort();
                else app.lifecycle.store.change(feature.id, (state) => {
                    state.decisions.push({ ...decision, id: randomUUID(), approved: false, createdAt: new Date().toISOString() });
                });
            }
            return originalSend(...args);
        };
        const run = async () => {
            const managed = await factoryObserver({
                factory: app.lifecycle, featureId: feature.id, executionId: execution.id, publication, item, workItem,
                ctx: h.context, agent: h.context.agent, assertCurrent: async () => { h.context.signal?.throwIfAborted(); },
            });
            if (scenario === "fallback") {
                assert.equal(await managed.effects.retryFailedBuilds!(null, service.snapshot(), { stageOnly: false, iteration: 0 }), true);
            }
            return object(await runPrObserver({
                ...h.context, step: managed.step, agent: managed.agent,
                args: { prUrl: String(object(publication.receipt, "PR").url), repository: item.repository,
                    options: { workspaceRoot: f.workspace, pauseOnBlocker: false, ciPollIntervalMs: 0, maxCiPollAttempts: 2,
                        publishStatus: Boolean(managed.effects.publishStatus) } },
            }, {
                repairHost: managed.repairHost, ...managed.effects, exec: () => "", fetchPrSnapshot: service.snapshot,
                trustedRepository: { ...service.repository, repository: item.repository, headSha: service.state.head, headBranch: "factory/test" },
            }), "Observer result");
        };
        if (scenario === "lost-stage") service.state.loseResponse = "build/builds/77/stages/Failed";
        if (scenario === "partial-retry") service.state.loseResponse = "build/builds/77/stages/Second";
        if (scenario === "lost-policy") service.state.loseResponse = `policy/evaluations/${service.state.policy.evaluationId}`;
        if (scenario === "lost-status") service.state.loseResponse = "git/repositories/authenticator/pullrequests/42";
        if (scenario === "uncertain") service.state.denyWrite = true;
        if (["lost-stage", "partial-retry", "lost-policy", "uncertain", "revoked", "cancelled"].includes(scenario)) {
            await assert.rejects(run);
            if (scenario === "lost-stage" || scenario === "partial-retry" || scenario === "lost-policy") {
                assert.equal((await run()).status, "ready-for-human-merge");
            } else if (scenario === "uncertain") {
                service.state.denyWrite = false;
                await assert.rejects(run, /uncertain|not confirmed/);
                assert.equal(service.state.writes.length, 0, "a negative receipt lookup cannot authorize another retry");
            } else assert.equal(service.state.writes.length, 0);
        } else {
            const result = await run();
            if (scenario === "legacy-effects") {
                assert.equal(result.blockerKind, "ci-infrastructure");
                assert.equal(service.state.writes.length, 0);
            } else if (scenario === "lost-status") {
                assert.equal(object(result.statusPublication, "Status publication").status, "failed");
                const operation = app.lifecycle.store.state(feature.id).operations.find((entry) => entry.observer?.purpose === "status")!;
                const writes = service.state.writes.length;
                await app.lifecycle.reconcile(feature.id, operation.key);
                assert.equal(service.state.writes.length, writes, "reconciliation must never repost the status update");
                assert.equal(app.lifecycle.store.state(feature.id).operations.find((entry) => entry.key === operation.key)!.status, "completed");
            } else {
                assert.equal(result.status, "ready-for-human-merge");
                assert.equal(object(result.statusPublication, "Status publication").status, "updated");
                assert.match(service.state.body, /^Human description\. Fixes AB#1001/);
                assert.match(service.state.body, /ready-for-human-merge/);
                if (scenario === "repeat-head") {
                    service.state.passed = false;
                    service.state.stages[1]!.result = "failed";
                    const repeated = await run();
                    assert.equal(repeated.blockerKind, "ci-infrastructure");
                }
            }
        }
        const mutations = service.state.writes.filter((target) => !target.startsWith("git/"));
        assert.ok(mutations.length <= (scenario === "partial-retry" ? 2 : 1), "each failed stage is retried once across continuations");
        if (scenario === "fallback" || scenario === "stale") assert.match(mutations[0]!, /^policy\/evaluations\//);
        assert.equal(workers, 0);
        assert.equal(app.lifecycle.store.state(feature.id).operations.filter((entry) => entry.kind === "repair").length, 0);
    } finally { app.close(); f.cleanup(); }
});
}

for (const scenario of ["success", "lost-push", "pending-after-repair", "review-exhausted", "source-drift", "merge-conflict", "cancelled-review", "legacy-approval"] as const) {
test(`Factory uses the existing observer repair engine: ${scenario}`, async () => {
    const f = fixture();
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    const git = (cwd: string, ...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["pipe", "pipe", "pipe"] }).trim();
    const remote = path.join(f.directory, "origin.git");
    const provider = Object.assign(new FakeProvider(), {
        repairs: 0,
        async prepareRepair(_repo: RepositoryTarget, input: RepairPublicationInput) {
            return git(path.resolve(f.workspace, input.localPath), "-c", "user.name=Factory Test", "-c", "user.email=factory@example.invalid",
                "commit-tree", input.source.tree, "-p", input.expectedHead, ...(input.mergeParent ? ["-p", input.mergeParent] : []), "-m", input.summary);
        },
        async publishRepair(_cfg: Configuration, item: PlannedItem, _wi: WorkItem, marker: string, original: LocalPublicationBinding,
            input: RepairPublicationInput, head: string, beforeSend: () => Promise<void>) {
            await beforeSend();
            const root = path.resolve(f.workspace, input.localPath);
            assert.equal(git(root, "rev-list", "--parents", "-n", "1", head), [head, input.expectedHead, ...(input.mergeParent ? [input.mergeParent] : [])].join(" "));
            if (scenario === "merge-conflict") assert.ok(input.mergeParent, "conflict repair must preserve the target merge parent");
            git(root, "push", remote, `${head}:refs/heads/${original.branch}`);
            this.repairs++;
            provider.prs.get(item.id)!.head = head;
            provider.prs.get(item.id)!.checks = scenario === "pending-after-repair" ? "pending" : "passing";
            const result = { ...object(provider.dispatches.get(marker), "Original receipt"), headSha: head };
            provider.dispatches.set(marker, result);
            if (scenario === "lost-push" && this.repairs === 1) throw new Error("Lost repair push response");
            return result;
        },
    });
    const app = new Application({ ...f.options, provider });
    try {
        const initialHead = initializeRepository(f.workspace);
        writeFileSync(path.join(f.workspace, ".git", "info", "exclude"), ".software-factory-repairs/\n");
        const initialIndex = git(f.workspace, "write-tree");
        git(f.workspace, "init", "--bare", "--quiet", remote);
        git(f.workspace, "remote", "add", "origin", remote);
        git(f.workspace, "push", "--quiet", "origin", "HEAD:refs/heads/dev");
        const { feature } = await approvedDispatchWave(app, "local", { ...plan(), items: [plan().items[0]!] });
        if (scenario === "legacy-approval") {
            app.lifecycle.store.change(feature.id, (state) => {
                const grant = state.decisions.findLast((decision) => decision.stage === "dispatch")!;
                const scope = { ...object(grant.scope, "Legacy dispatch scope") };
                delete scope.observer;
                scope.effect = "Publish the initial reviewed implementation. Observe the PR without repairs.";
                grant.scope = jsonValue(scope);
                grant.scopeHash = hash(scope);
            });
        }
        const initialPrepare = provider.prepareLocalPublication.bind(provider);
        provider.prepareLocalPublication = async (...args) => {
            const result = await initialPrepare(...args);
            return { ...result, headSha: git(f.workspace, "-c", "user.name=Factory Test", "-c", "user.email=factory@example.invalid",
                "commit-tree", result.source.tree, "-p", result.source.head, "-m", "Initial reviewed implementation") };
        };
        const initialPublish = provider.publishLocal.bind(provider);
        provider.publishLocal = async (...args) => {
            const receipt = await initialPublish(...args);
            git(f.workspace, "push", "--quiet", "origin", `${receipt.headSha}:refs/heads/${receipt.branch}`);
            provider.prs.get("A")!.checks = scenario === "merge-conflict" ? "passing" : "failing";
            if (scenario === "merge-conflict") {
                const baseRoot = path.join(f.directory, "base-update");
                git(f.workspace, "worktree", "add", "--detach", baseRoot, initialHead);
                writeFileSync(path.join(baseRoot, "A.kt"), "class A { fun call() = 3 }\n");
                git(baseRoot, "add", "A.kt");
                git(baseRoot, "-c", "user.name=Factory Test", "-c", "user.email=factory@example.invalid", "commit", "-m", "Advance target");
                git(baseRoot, "push", "--quiet", "origin", "HEAD:refs/heads/dev");
            }
            return receipt;
        };
        provider.findLocalPublication = async (_cfg, _item, _wi, marker, binding) => {
            const receipt = provider.dispatches.get(marker);
            if (receipt && object(receipt, "Receipt").headSha !== binding.headSha) {
                throw new FactoryError("publication_identity_changed", "Unexpected remote head", 409);
            }
            return receipt || null;
        };
        const execution = app.lifecycle.begin(feature.id, "implement", actor);
        const h = harness(app, execution);
        if (scenario === "cancelled-review") {
            const controller = new AbortController();
            h.context.signal = controller.signal;
            const step = h.context.step;
            let cancelled = false;
            h.context.step = async (key, producer, options) => {
                const result = await step(key, producer, options);
                if (!cancelled && /-review-repair-0$/.test(key)) { cancelled = true; controller.abort(); }
                return result;
            };
        }
        let builders = 0;
        let repairBuilders = 0;
        let repairReviewers = 0;
        h.context.agent = async (prompt, options) => {
            const label = options?.label || "";
            if (label === "Factory:coder:A:round-1") {
                builders++;
                return { summary: "Implement A", files: [{ path: "A.kt", action: "write", content: "class A { fun call() = 1 }\n" }],
                    testsAddedOrUpdated: ["A compatibility test"], blockingUnknowns: [] };
            }
            if (label === "Factory:code-reviewer:A:round-1") return {
                pass: true, summary: "Contract retained.", findings: [],
                criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "A.kt inspected." }],
            };
            if (label.startsWith("Observe PR")) return {
                verdict: "repair", repairKind: scenario === "merge-conflict" ? "merge-conflict" : "ci-failure", summary: "A.kt needs a tactical correction.",
                actionableFindings: ["Fix A.kt compile error."], evidence: ["CI compile failure in A.kt"],
            };
            if (label.startsWith("Tactical repair")) {
                repairBuilders++;
                assert.match(prompt, /software_factory_edit_file/);
                return { verdict: "pass", summary: "Fix A.kt compilation", evidence: ["A.kt compile error corrected"],
                    files: [{ path: "A.kt", action: "write", content: "class A { fun call() = 2 }\n" }] };
            }
            if (label.startsWith("Verify tactical repair")) {
                repairReviewers++;
                assert.match(prompt, /sourceBinding/);
                assert.match(prompt, /fun call\(\) = 2/);
                if (scenario === "source-drift") {
                    const operation = app.lifecycle.store.state(feature.id).operations.find((entry) => entry.kind === "repair")!;
                    writeFileSync(path.join(f.workspace, ".software-factory-repairs", operation.repair!.publicationKey, "0", "A.kt"), "// concurrent edit\n");
                }
                return { verdict: scenario === "review-exhausted" ? "repair" : "pass", summary: "Reviewed actual repair.",
                    evidence: ["A.kt source diff"], findings: scenario === "review-exhausted" ? ["A.kt still violates the response contract"] : [] };
            }
            throw new Error(`Unexpected agent ${label}`);
        };
        useCodeFeatureFixtures(h);
        const dependencies = { provider, observerSnapshot: async (): Promise<Json> => {
            const pr = provider.prs.get("A")!;
            const publication = app.lifecycle.store.state(feature.id).operations.find((entry) => entry.kind === "dispatch")!;
            return {
                number: pr.number, url: pr.url, state: "OPEN", title: pr.title, headRefOid: pr.head,
                body: provider.prBodies.get(pr.number) || "Human-authored PR description.",
                headRefName: publication.publicationBinding!.branch, baseRefName: "dev",
                mergeStateStatus: scenario === "merge-conflict" && !provider.repairs ? "DIRTY" : "CLEAN",
                reviewThreadsComplete: true, unresolvedReviewThreadCount: 0, inlineReviewComments: [],
                statusCheckRollup: [{ name: "compileKotlin", state: pr.checks === "passing" ? "SUCCESS" : pr.checks === "pending" ? "PENDING" : "FAILURE" }],
                prBuilds: pr.checks === "failing" ? [{ id: 1, status: "completed", result: "failed", sourceVersion: pr.head,
                    failedTasks: [{ name: "compileKotlin", issues: ["A.kt:1 unresolved reference"], excerpt: ["e: A.kt:1 unresolved reference: response"] }] }] : [],
            };
        } };
        const run = () => finished(app, feature.id, execution, () => implementRun(h.context, dependencies));
        if (scenario === "lost-push" || scenario === "cancelled-review") {
            await assert.rejects(run, scenario === "lost-push" ? /Lost repair push response/ : /abort/i);
            assert.equal(provider.repairs, scenario === "lost-push" ? 1 : 0);
            h.context.signal = new AbortController().signal;
            const result = object(await run(), "Reconciled observer");
            assert.equal(result.outcome, "implementation_reviewed");
            assert.equal(repairBuilders, 1, "reconciliation must not rebuild a pushed repair");
            assert.equal(repairReviewers, 1, "review replay must reuse its exact-source result");
        } else if (scenario === "review-exhausted") {
            await assert.rejects(run, (error: unknown) => error instanceof FactoryError && error.code === "pr_observer_blocked");
            assert.equal(repairBuilders, 2);
            assert.equal(provider.repairs, 0, "failed independent reviews must never push");
            app.lifecycle.store.updateExecution(feature.id, execution.id, { status: "completed" });
            const successor = app.lifecycle.begin(feature.id, "implement", actor);
            const next = { ...h.context, args: { featureId: feature.id, executionId: successor.id }, runId: randomUUID() };
            await assert.rejects(() => implementRun(next, dependencies), (error: unknown) => error instanceof FactoryError && error.code === "pr_observer_blocked");
            assert.equal(repairBuilders, 2, "a successor cannot reset the original two-repair allowance");
        } else if (scenario === "legacy-approval") {
            await assert.rejects(run, (error: unknown) => error instanceof FactoryError && error.code === "pr_observer_blocked");
            assert.equal(repairBuilders, 0, "historical approval cannot gain repair authority");
            assert.equal(provider.repairs, 0);
        } else if (scenario === "source-drift") {
            await assert.rejects(run, /read-only observer worker changed source|repair checkout changed/);
            assert.equal(provider.repairs, 0);
        } else {
            const result = object(await run(), "Observer result");
            assert.equal(result.outcome, scenario === "pending-after-repair" ? "implementation_pending" : "implementation_reviewed");
            if (scenario === "pending-after-repair") {
                provider.prs.get("A")!.checks = "passing";
                const successor = app.lifecycle.begin(feature.id, "implement", actor);
                const next = { ...h.context, args: { featureId: feature.id, executionId: successor.id }, runId: randomUUID() };
                assert.equal(object(await implementRun(next, dependencies), "Continuation").outcome, "implementation_reviewed");
            }
            assert.equal(repairBuilders, 1);
            assert.equal(repairReviewers, 1);
            assert.equal(provider.repairs, 1);
        }
        assert.equal(builders, 1, "the original PBI is never redispatched");
        assert.equal(provider.localPublishes, 1);
        if (provider.repairs) {
            const state = app.lifecycle.store.state(feature.id);
            const publication = state.operations.find((operation) => operation.kind === "dispatch")!;
            assert.equal(object(publication.receipt, "Original publication").headSha, publication.publicationBinding!.headSha);
            assert.notEqual(provider.prs.get("A")!.head, publication.publicationBinding!.headSha);
            const actualHead = provider.prs.get("A")!.head;
            const receipt = provider.dispatches.get(`software-factory-${publication.key}`)!;
            provider.dispatches.set(`software-factory-${publication.key}`, { ...object(receipt, "Receipt"), headSha: "f".repeat(40) });
            await assert.rejects(() => app.lifecycle.verifyRecordedLocalPublication(feature.id, plan().items[0]!,
                [...provider.items.values()].find((item) => item.key === "A")!, publication), /Unexpected remote head/);
            provider.dispatches.set(`software-factory-${publication.key}`, receipt);
            assert.equal(provider.prs.get("A")!.head, actualHead);
        }
        assert.equal(git(f.workspace, "rev-parse", "HEAD"), initialHead);
        assert.equal(git(f.workspace, "write-tree"), initialIndex);
        assert.equal(readFileSync(path.join(f.workspace, "A.kt"), "utf8"), "// baseline\n");
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});
}

test("an uncertain local branch creation never restarts the builder or republishes", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        initializeRepository(f.workspace);
        const { feature } = await approvedDispatchWave(app, "local");
        let branchCreated = false;
        provider.publishLocal = async () => {
            provider.localPublishes++;
            branchCreated = true;
            throw new Error("Connection lost after branch creation.");
        };
        const execution = app.lifecycle.begin(feature.id, "implement", actor);
        const h = harness(app, execution);
        h.context.agent = async (_prompt, options) => {
            const label = options?.label || "";
            h.labels.push(label);
            if (label === "Factory:coder:A:round-1") return {
                summary: "Implement A.",
                files: [{ path: "A.kt", action: "write", content: "class A\n" }],
                testsAddedOrUpdated: ["ATest.kt"], blockingUnknowns: [],
            };
            if (label === "Factory:code-reviewer:A:round-1") return {
                pass: true, summary: "Reviewed A.",
                criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "A.kt verified." }],
                findings: [],
            };
            throw new Error(`Unexpected label: ${label}`);
        };

        useCodeFeatureFixtures(h);
        await assert.rejects(() => implementRun(h.context, { provider }), /Connection lost after branch creation/);
        const operation = app.lifecycle.store.state(feature.id).operations.find((entry) => entry.kind === "dispatch" && entry.itemId === "A")!;
        assert.equal(operation.status, "reconciliation_required");
        assert.equal(branchCreated, true);
        await assert.rejects(() => app.lifecycle.reconcile(feature.id, operation.key),
            (error: unknown) => error instanceof FactoryError && error.code === "reconciliation_required");
        await assert.rejects(() => implementRun(h.context, { provider }),
            (error: unknown) => error instanceof FactoryError && error.code === "reconciliation_required");
        assert.equal(provider.localPreparations, 1);
        assert.equal(provider.localPublishes, 1);
        assert.equal(h.labels.filter((label) => label.startsWith("Factory:coder:")).length, 1);
        assert.equal(h.labels.filter((label) => label.startsWith("Factory:code-reviewer:")).length, 1);
        assert.equal(readFileSync(path.join(f.workspace, "A.kt"), "utf8"), "// baseline\n");
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("Stage 3 configurable 2-round limit fails closed and restores local files when findings remain unresolved", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        initializeRepository(f.workspace, "// original baseline\n");
        app.lifecycle.configure({ ...config(), delivery: { mode: "local", maxReviewRounds: 2 } }, actor);
        const feature = app.execute({ kind: "create_feature", requestId: "two-round-cap", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor, { granted: true, revisionId: feature.current.id, actor });
        const design = app.lifecycle.store.artifact(feature.id, "design", feature.current.id, { recommendation: "GO to Planning" });
        approve(app, feature.id, "design");
        app.lifecycle.store.artifact(feature.id, "plan", feature.current.id, { summary: "Implement A.", items: [plan().items[0]!], blockingUnknowns: [] }, design.id);
        approve(app, feature.id, "plan");
        approve(app, feature.id, "backlog");
        await app.lifecycle.backlog(feature.id);
        approve(app, feature.id, "dispatch");

        const implementExec = app.lifecycle.begin(feature.id, "implement", actor, {}, {}, undefined, undefined, { mode: "local", maxReviewRounds: 2 });
        const h = harness(app, implementExec);
        h.context.agent = async (_prompt, options) => {
            const label = options?.label || "";
            if (label.startsWith("Factory:coder:A:")) {
                return {
                    summary: "Attempted implementation.",
                    files: [{ path: "A.kt", action: "write", content: "// incomplete implementation\n" }],
                    testsAddedOrUpdated: ["ATest.kt"],
                    blockingUnknowns: [],
                };
            }
            if (label.startsWith("Factory:code-reviewer:A:")) {
                return {
                    pass: false,
                    summary: "Still missing required regression test.",
                    criteria: [{ criterion: "A preserves the response contract.", status: "partial", evidence: "Regression test is missing." }],
                    findings: [{
                        id: "F-TEST", severity: "blocker", category: "tests",
                        file: "ATest.kt", location: "suite",
                        evidence: "No assertion for legacy error code.",
                        requiredChange: "Add legacy error code assertion.",
                    }],
                };
            }
            throw new Error(`Unexpected label: ${label}`);
        };

        useCodeFeatureFixtures(h);
        await assert.rejects(() => implementRun(h.context, { provider }),
            (error: unknown) => error instanceof FactoryError && error.code === "implementation_review_no_go");
        assert.equal(provider.localPublishes, 0, "NO-GO must never push a branch or open a PR");
        assert.equal(readFileSync(`${f.workspace}/A.kt`, "utf8"), "// original baseline\n", "failed local loop must restore original working tree file");
        const attempt = app.lifecycle.store.latest(feature.id, "implementation_attempt");
        assert.ok(attempt);
        assert.equal(object(attempt.content, "Attempt").recommendation, "NO-GO");
        assert.equal(object(attempt.content, "Attempt").maxRounds, 2);
        assert.equal(object(attempt.content, "Attempt").roundsCompleted, 2);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("Stage 3 remote PR mode runs the independent reviewer loop and posts feedback to the remote builder across rounds", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        app.lifecycle.configure({ ...config(), delivery: { mode: "remote", maxReviewRounds: 3 } }, actor);
        const feature = app.execute({ kind: "create_feature", requestId: "remote-loop", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor, { granted: true, revisionId: feature.current.id, actor });
        const design = app.lifecycle.store.artifact(feature.id, "design", feature.current.id, { recommendation: "GO to Planning" });
        approve(app, feature.id, "design");
        app.lifecycle.store.artifact(feature.id, "plan", feature.current.id, { summary: "Implement A remotely.", items: [plan().items[0]!], blockingUnknowns: [] }, design.id);
        approve(app, feature.id, "plan");
        approve(app, feature.id, "backlog");
        await app.lifecycle.backlog(feature.id);
        approve(app, feature.id, "dispatch");

        const dispatchCommand = { kind: "dispatch_work", featureId: feature.id, mode: "remote" };
        const dispatchPreview = app.prepare(dispatchCommand);
        assert.match(dispatchPreview.confirmation!, /does not start independent PR review/i);
        await app.dispatch(dispatchCommand, actor, { granted: true, revisionId: dispatchPreview.consentKey!, actor });
        assert.equal(provider.sends, 1);
        assert.equal(provider.comments, 0, "remote dispatch alone must not post review feedback");
        assert.equal(app.lifecycle.store.state(feature.id).executions.length, 0, "remote dispatch alone must not start a review workflow");
        const gates = () => (["design", "plan", "backlog", "dispatch", "complete"] as const)
            .map((stage) => ({ available: true, ...app.lifecycle.gate(feature.id, stage) }));
        const next = nextStep(app.lifecycle.store.view(feature.id), gates());
        assert.deepEqual(next.action?.command, { kind: "start_workflow", featureId: feature.id, workflow: "implement", mode: "remote" });
        assert.match(next.description, /confirm|approval/i);
        const reviewPreview = app.prepare(next.action!.command!);
        assert.match(reviewPreview.confirmation!, /post feedback/i);
        assert.match(reviewPreview.confirmation!, /may trigger further coding-agent work/i);

        provider.onFeedbackPosted = () => {
            const pr = provider.prs.get("A");
            if (pr) pr.head = "sha-A-round-2";
        };

        const implementExec = app.lifecycle.begin(feature.id, "implement", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
        const h = harness(app, implementExec);
        h.context.agent = async (_prompt, options) => {
            const label = options?.label || "";
            if (label === "Factory:code-reviewer:A:round-1") {
                return {
                    pass: false,
                    summary: "Remote PR needs thread-safety fix.",
                    criteria: [{ criterion: "A preserves the response contract.", status: "partial", evidence: "Shared map is unsynchronized." }],
                    findings: [{
                        id: "F-SYNC", severity: "major", category: "concurrency",
                        file: "A.kt", location: "cache",
                        evidence: "HashMap mutated concurrently.",
                        requiredChange: "Use ConcurrentHashMap.",
                    }],
                };
            }
            if (label === "Factory:code-reviewer:A:round-2") {
                return {
                    pass: true,
                    summary: "Remote PR fixed concurrency issue.",
                    criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "ConcurrentHashMap used and tested." }],
                    findings: [],
                };
            }
            throw new Error(`Unexpected label: ${label}`);
        };

        const result = object(await finished(app, feature.id, implementExec, () => implementRun(h.context, { provider })), "Remote implement result");
        assert.equal(result.outcome, "implementation_reviewed");
        assert.equal(result.mode, "remote");
        assert.equal(provider.sends, 1, "remote mode must dispatch to the remote coding agent once");
        assert.equal(provider.comments, 1, "remote mode must post round-1 reviewer findings back to the PR");
        const items = result.items as Record<string, unknown>[];
        assert.equal(items[0]?.status, "review_passed");
        assert.equal(items[0]?.roundsCompleted, 2);
        assert.equal(nextStep(app.lifecycle.store.view(feature.id), gates()).action?.command?.workflow, "monitor");
        const declaredImplementPhases = implementWorkflow.meta.phases.map((entry) => entry.title);
        assert.ok(h.phases.length > 0);
        for (const emitted of h.phases) {
            assert.ok(declaredImplementPhases.includes(emitted), `undeclared remote implement phase emitted: ${emitted}`);
        }
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("remote review remains pending while awaiting a PR or updated head and preserves the bounded review history", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        app.lifecycle.configure({ ...config(), delivery: { mode: "remote", maxReviewRounds: 2 } }, actor);
        const feature = app.execute({ kind: "create_feature", requestId: "remote-pending", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor, { granted: true, revisionId: feature.current.id, actor });
        const design = app.lifecycle.store.artifact(feature.id, "design", feature.current.id, { recommendation: "GO to Planning" });
        approve(app, feature.id, "design");
        app.lifecycle.store.artifact(feature.id, "plan", feature.current.id, { summary: "Implement A remotely.", items: [plan().items[0]!], blockingUnknowns: [] }, design.id);
        approve(app, feature.id, "plan");
        approve(app, feature.id, "backlog");
        await app.lifecycle.backlog(feature.id);
        approve(app, feature.id, "dispatch");
        await app.lifecycle.dispatch(feature.id);
        const pr = provider.prs.get("A")!;
        provider.prs.delete("A");

        const runReview = async (review?: Json) => {
            const execution = app.lifecycle.begin(feature.id, "implement", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 2 });
            const h = harness(app, execution);
            const labels: string[] = [];
            h.context.agent = async (_prompt, options) => {
                labels.push(options?.label || "");
                if (!review) throw new Error("No independent review should run for an unchanged or missing PR.");
                return review;
            };
            const result = object(await finished(app, feature.id, execution, () => implementRun(h.context, { provider })), "Remote review result");
            const declaredImplementPhases = implementWorkflow.meta.phases.map((entry) => entry.title);
            for (const emitted of h.phases) {
                assert.ok(declaredImplementPhases.includes(emitted), `undeclared remote review phase emitted: ${emitted}`);
            }
            return { execution, result, item: (result.items as Record<string, unknown>[])[0]!, labels, phases: h.phases };
        };
        const waitingForPr = await runReview();
        assert.equal(waitingForPr.result.outcome, "implementation_pending");
        assert.equal(waitingForPr.item.status, "dispatched_awaiting_pr");
        assert.match(app.lifecycle.store.execution(feature.id, waitingForPr.execution.id).phase, /await|waiting/i);
        assert.equal(waitingForPr.labels.length, 0);

        provider.prs.set("A", pr);
        const feedback = await runReview({
            pass: true, summary: "The test is missing.",
            criteria: [{ criterion: "A preserves the response contract.", status: "partial", evidence: "Regression test missing." }],
            findings: [{ id: "F-TEST", severity: "major", category: "tests", file: "ATest.kt", location: "suite",
                evidence: "The compatibility case is missing.", requiredChange: "Add the missing test." }],
        });
        assert.equal(feedback.result.outcome, "implementation_pending");
        assert.equal(feedback.item.status, "feedback_posted_awaiting_builder");
        assert.equal(feedback.item.roundsCompleted, 1);
        assert.ok(feedback.item.feedbackReceipt);
        assert.equal(provider.comments, 1);

        const unchanged = await runReview();
        assert.equal(unchanged.result.outcome, "implementation_pending");
        assert.equal(unchanged.item.status, "feedback_posted_awaiting_builder");
        assert.equal(unchanged.item.roundsCompleted, 1);
        assert.deepEqual(unchanged.item.feedbackReceipt, feedback.item.feedbackReceipt);
        assert.deepEqual(unchanged.item.reviewHistory, feedback.item.reviewHistory);
        assert.equal(provider.comments, 1, "an unchanged PR must not receive duplicate feedback");

        pr.head = "sha-A-round-2";
        const passed = await runReview({
            pass: true, summary: "The regression test was added.",
            criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "Regression test added." }],
            findings: [],
        });
        assert.equal(passed.result.outcome, "implementation_reviewed");
        assert.equal(passed.item.status, "review_passed");
        assert.equal(passed.item.roundsCompleted, 2);
        const unchangedPass = await runReview();
        assert.equal(unchangedPass.result.outcome, "implementation_reviewed");
        assert.equal(unchangedPass.item.status, "review_passed");
        assert.equal(unchangedPass.item.prNumber, pr.number);
        assert.deepEqual(unchangedPass.item.reviewHistory, passed.item.reviewHistory);

        provider.prs.set("A", { ...pr, number: pr.number + 1, url: `${pr.url}-replacement` });
        const replacedPr = await runReview();
        assert.equal(replacedPr.result.outcome, "implementation_pending");
        assert.equal(replacedPr.item.status, "review_limit_reached", "a different PR is not reviewed even when its head matches");
        assert.match(app.lifecycle.store.execution(feature.id, replacedPr.execution.id).phase, /limit|attention/i);
        assert.equal(nextStep(app.lifecycle.store.view(feature.id), []).action?.target, "runs");
        pr.head = "sha-A-after-limit";
        provider.prs.set("A", pr);
        const newHead = await runReview();
        assert.equal(newHead.result.outcome, "implementation_pending");
        assert.equal(newHead.item.status, "review_limit_reached", "a new head is not covered by the earlier review");
        assert.deepEqual(newHead.item.reviewHistory, passed.item.reviewHistory);
        assert.equal(provider.sends, 1, "successor reviews must not redispatch");
        assert.equal(provider.comments, 1);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("a remote wave stays pending until every dispatched item has a reviewed PR", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        const { feature } = await approvedDispatchWave(app, "remote");
        await app.lifecycle.dispatch(feature.id);
        const laterPr = provider.prs.get("B")!;
        provider.prs.delete("B");
        const labels: string[] = [];
        const runReview = async () => {
            const execution = app.lifecycle.begin(feature.id, "implement", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const h = harness(app, execution);
            h.context.agent = async (_prompt, options) => {
                const label = options?.label || "";
                labels.push(label);
                const itemId = label.includes(":B:") ? "B" : "A";
                return {
                    pass: true, summary: "The PR passed review.",
                    criteria: [{ criterion: `${itemId} preserves the response contract.`, status: "addressed", evidence: "Verified." }],
                    findings: [],
                };
            };
            return object(await finished(app, feature.id, execution, () => implementRun(h.context, { provider })), "Remote wave result");
        };
        const first = await runReview();
        assert.equal(first.outcome, "implementation_pending");
        assert.deepEqual((first.items as Record<string, unknown>[]).map((item) => item.status), ["review_passed", "dispatched_awaiting_pr"]);
        assert.equal(nextStep(app.lifecycle.store.view(feature.id), []).action?.command?.workflow, "implement");

        provider.prs.set("B", laterPr);
        const second = await runReview();
        assert.equal(second.outcome, "implementation_reviewed");
        assert.deepEqual((second.items as Record<string, unknown>[]).map((item) => item.status), ["review_passed", "review_passed"]);
        assert.deepEqual(labels, ["Factory:code-reviewer:A:round-1", "Factory:code-reviewer:B:round-1"]);
        assert.equal(provider.sends, 2, "reviewing the wave again must reuse both dispatches");
        assert.equal(nextStep(app.lifecycle.store.view(feature.id), []).action?.command?.workflow, "monitor");
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("remote review cannot report a changed PR head as reviewed", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        const { feature } = await approvedDispatchWave(app, "remote");
        await app.lifecycle.dispatch(feature.id);
        const execution = app.lifecycle.begin(feature.id, "implement", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
        const h = harness(app, execution);
        h.context.agent = async (_prompt, options) => {
            const itemId = options?.label?.includes(":B:") ? "B" : "A";
            if (itemId === "A") provider.prs.get("A")!.head = "updated-during-review";
            return {
                pass: true, summary: "The reviewed revision passed.",
                criteria: [{ criterion: `${itemId} preserves the response contract.`, status: "addressed", evidence: "Verified." }],
                findings: [],
            };
        };
        await assert.rejects(() => implementRun(h.context, { provider }),
            (error: unknown) => error instanceof FactoryError && error.code === "stale_pr");
        assert.equal(app.lifecycle.store.latest(feature.id, "implementation"), null);
        assert.equal(provider.comments, 0);

        app.lifecycle.store.updateExecution(feature.id, execution.id, { status: "error", error: "The reviewed head changed." });
        provider.prs.get("A")!.baseBranch = "wrong-base";
        const wrongTargetExecution = app.lifecycle.begin(feature.id, "implement", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
        const wrongTarget = harness(app, wrongTargetExecution);
        wrongTarget.context.agent = async () => { throw new Error("A mismatched PR must not be sent to a reviewer."); };
        await assert.rejects(() => implementRun(wrongTarget.context, { provider }),
            (error: unknown) => error instanceof FactoryError && error.code === "stale_pr");
        assert.equal(app.lifecycle.store.latest(feature.id, "implementation"), null);
        assert.equal(provider.comments, 0);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("local implementation checks live remote base readiness before spending paid coding subagent turns", async () => {
    const f = fixture();
    let readinessChecked = 0;
    const provider = Object.assign(new FakeProvider(), {
        async verifyLocalReadiness(_repo: RepositoryTarget, expectedBase: string) {
            readinessChecked++;
            throw new FactoryError("local_base_changed", `Remote dev moved ahead of local ${expectedBase.slice(0, 12)}.`, 409);
        },
    });
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        initializeRepository(f.workspace);
        const { feature } = await approvedDispatchWave(app, "local");
        const execution = app.lifecycle.begin(feature.id, "implement", actor);
        const h = harness(app, execution);
        let agentCalls = 0;
        h.context.agent = async () => {
            agentCalls++;
            throw new Error("Paid coding subagents must not start when remote base readiness fails.");
        };
        useCodeFeatureFixtures(h);
        await assert.rejects(() => finished(app, feature.id, execution, () => implementRun(h.context, { provider })),
            (error: unknown) => error instanceof FactoryError && error.code === "local_base_changed");
        assert.equal(readinessChecked, 1);
        assert.equal(agentCalls, 0);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("planRun distinguishes target repositories from read-only referenceRepositories in prompts and replays journaled steps on resume", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        app.lifecycle.configure({
            ...config(),
            referenceRepositories: {
                msal: { provider: "github", hostname: "github.com", slug: "example/msal", baseBranch: "dev", account: "reader", localPath: "." },
            },
        }, actor);
        const feature = app.execute({ kind: "create_feature", requestId: "plan-ref-journal", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        app.lifecycle.store.artifact(feature.id, "design", feature.current.id, { recommendation: "GO to Planning" });
        approve(app, feature.id, "design");

        const execution = app.lifecycle.begin(feature.id, "plan", actor);
        const journal = new Map<string, Json>();
        let plannerCalls = 0;
        let reviewerCalls = 0;
        let failReviewOnce = true;

        const h = harness(app, execution);
        h.context.step = async (key, producer) => {
            if (journal.has(key)) return journal.get(key)!;
            const value = await producer();
            journal.set(key, value);
            return value;
        };
        h.context.agent = async (prompt, options) => {
            assert.match(prompt, /referenceRepositories are read-only evidence sources/);
            assert.match(prompt, /"allowedTargetRepositories":\["common"\]/);
            if (options?.label?.startsWith("Factory:planner:")) {
                plannerCalls++;
                return { ...plan(), items: [plan().items[0]!] };
            }
            if (options?.label?.startsWith("Factory:plan-review:")) {
                reviewerCalls++;
                if (failReviewOnce) {
                    failReviewOnce = false;
                    throw new Error("Simulated transient network interruption before review step journaled");
                }
                return { pass: true, findings: [] };
            }
            throw new Error(`Unexpected label ${options?.label}`);
        };
        const runAttempt = () => planRun(h.context, { provider });

        await assert.rejects(runAttempt, /Simulated transient network interruption/);
        assert.equal(plannerCalls, 1);
        assert.equal(reviewerCalls, 1);

        const completed = object(await finished(app, feature.id, execution, runAttempt), "Plan result");
        assert.equal(completed.outcome, "plan_ready_for_review");
        assert.equal(plannerCalls, 1, "journaled planner step must not rerun on resume");
        assert.equal(reviewerCalls, 2);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("designRun normalizes prior Stage-1 evidence via parseEvidenceOutput before validating reuse", async () => {
    const f = fixture();
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    try {
        initializeRepository(f.workspace);
        app.lifecycle.configure(config(), actor);
        const feature = app.execute({ kind: "create_feature", requestId: "design-reuse-norm", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });

        const stage0 = app.lifecycle.stage0(feature.id);
        const execution = app.lifecycle.begin(feature.id, "design", actor, await sourcePins(app.lifecycle));
        const sourceManifest = buildDesignSourceManifest(app.lifecycle, execution);
        const rev = sourceManifest[0]!.revision;

        // Persist a prior design packet whose evidence uses object-shaped assumptions,
        // alias sectionIds, and omitted optional decisionRegister fields (as observed in Pilot 2).
        const rawPriorEvidence = {
            approvalVerification: {
                verified: true,
                revision: stage0.revision,
                reference: stage0.approval.reference,
                rationale: "Inspected via software_factory_approval_evidence.",
            },
            priorReviewVerification: null,
            references: [{ id: "E1", repository: "common", revision: rev, path: "A.kt", locator: "A" }],
            facts: [{ statement: "The compatibility contract exists.", referenceIds: ["E1"] }],
            sourceVerification: [{ repository: "common", revision: rev, verified: true, rationale: "Verified pin." }],
            scenarioTraces: [{
                id: "T1",
                requirementIds: ["R1"],
                scenario: "Compatibility",
                trigger: "Caller request",
                conditions: "Supported caller",
                steps: [{ behavior: "A accepts the request.", referenceIds: ["E1"] }],
                terminalOutcome: { behavior: "A returns compatible response.", referenceIds: ["E1"] },
                status: "verified",
                uncertaintyIds: [],
            }],
            assumptions: [{ id: "A1", statement: "Existing consumer contracts remain backward-compatible." }],
            decisionRegister: [{
                id: "DR-1",
                category: "release-check",
                status: "open",
                question: "Verify release telemetry after rollout.",
                owner: "Android Auth Eng",
                requirementIds: ["R1"],
                sectionIds: ["sec-telemetry"],
                evidenceIds: ["E1"],
            }],
        };
        app.lifecycle.store.artifact(feature.id, "design", feature.current.id, {
            recommendation: "needs clarification",
            sourceManifest,
            evidence: rawPriorEvidence,
            reviews: [],
        });

        const h = harness(app, execution);
        const baseAgent = h.context.agent;
        h.context.agent = async (prompt, options) => {
            if (options?.label === "Repository evidence") {
                throw new Error("Repository evidence worker must not re-crawl when normalized prior evidence is reusable");
            }
            return baseAgent(prompt, options);
        };

        const result = object(await finished(app, feature.id, execution, () => designRun(h.context, { provider })), "Reused design result");
        assert.equal(result.outcome, "design_ready_for_review");
        assert.ok(!h.labels.includes("Repository evidence"), "normalized prior evidence should skip Stage 1 re-crawl");
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("designRun wires native from-draft continuation and resets to fresh when requirements change", async () => {
    const f = fixture();
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    try {
        initializeRepository(f.workspace);
        app.lifecycle.configure(config(), actor);
        const feature = app.execute({ kind: "create_feature", requestId: "design-host-prov-cont", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });

        // First run: gathers evidence, authors design, passes review.
        const execution1 = app.lifecycle.begin(feature.id, "design", actor, await sourcePins(app.lifecycle));
        const h1 = harness(app, execution1);
        const res1 = object(await finished(app, feature.id, execution1, () => designRun(h1.context, { provider })), "Fresh design result");
        assert.equal(res1.outcome, "design_ready_for_review", JSON.stringify(res1));
        assert.ok(h1.labels.some((label) => label.endsWith("Repository evidence")));
        assert.ok(h1.labels.some((label) => label.endsWith("Design author")));

        // Add design feedback and re-run -> native from-draft continuation skips Repository evidence and runs Design revision.
        app.lifecycle.feedback(feature.id, "design", String(res1.artifactId), "Clarify rollback path.");
        const execution2 = app.lifecycle.begin(feature.id, "design", actor, await sourcePins(app.lifecycle));
        const h2 = harness(app, execution2);
        const baseAgent2 = h2.context.agent;
        h2.context.agent = async (prompt, options) => {
            const label = options?.label || "";
            if (label.endsWith("Repository evidence")) {
                throw new Error("Repository evidence must not run when native continuation has validated evidence and draft");
            }
            return baseAgent2(prompt, options);
        };
        const res2 = object(await finished(app, feature.id, execution2, () => designRun(h2.context, { provider })), "From-draft continuation result");
        assert.equal(res2.outcome, "design_ready_for_review", JSON.stringify(res2));
        assert.ok(!h2.labels.some((label) => label.endsWith("Repository evidence")));
        assert.ok(!h2.labels.some((label) => label.endsWith("Design author")));
        assert.ok(h2.labels.some((label) => label.endsWith("Design revision")));
        const savedArtifact = app.lifecycle.store.latest(feature.id, "design");
        assert.equal((savedArtifact?.content as Record<string, Json>)?.continuationMode, "from-draft");

        // Revise requirement text while keeping the same requirement ID (R1) and identical sourceManifest pins ->
        // automatic continuation MUST NOT fire; Stage 1 Repository evidence must run fresh with older evidence only as advisory context.
        const revised = app.execute({
            kind: "revise_requirements",
            featureId: feature.id,
            expectedRevision: feature.current.id,
            input: {
                ...requirements(),
                requirements: [{ id: "R1", text: "Require explicit nonce binding on every passkey challenge." }],
            },
        }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: revised.current.id }, actor,
            { granted: true, revisionId: revised.current.id, actor });
        const execution3 = app.lifecycle.begin(feature.id, "design", actor, await sourcePins(app.lifecycle));
        const h3 = harness(app, execution3);
        const baseAgent3 = h3.context.agent;
        let sawAdvisoryPriorEvidence = false;
        h3.context.agent = async (prompt, options) => {
            const label = options?.label || "";
            if (label.endsWith("Repository evidence")) {
                sawAdvisoryPriorEvidence = /EARLIER Stage 0 requirements revision/i.test(prompt);
            }
            return baseAgent3(prompt, options);
        };
        const res3 = object(await finished(app, feature.id, execution3, () => designRun(h3.context, { provider })), "Revised-requirements design result");
        assert.equal(res3.outcome, "design_ready_for_review", JSON.stringify(res3));
        assert.ok(h3.labels.some((label) => label.endsWith("Repository evidence")), "Stage 1 must run fresh when requirementsRevision changed");
        assert.ok(h3.labels.some((label) => label.endsWith("Design author")));
        assert.equal(sawAdvisoryPriorEvidence, true);
        const revisedArtifact = app.lifecycle.store.latest(feature.id, "design");
        assert.equal((revisedArtifact?.content as Record<string, Json>)?.continuationMode, "fresh");
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("ensureWorkspaceRepositories, sourcePins, sourceReceipt, and buildDesignSourceManifest auto-clone missing repos and treat optional referenceRepositories as non-blocking", async () => {
    const f = fixture();
    try {
        const rootRevision = initializeRepository(f.workspace);
        const presentRefDir = path.join(f.workspace, "ref-present");
        mkdirSync(presentRefDir);
        const presentRefRevision = initializeRepository(presentRefDir, "// present reference\n");

        const cloneAttempts: string[] = [];
        const provider: Provider = Object.assign(new FakeProvider(), {
            ensureLocalRepository: async (repo: RepositoryTarget, workspace: string) => {
                cloneAttempts.push(repo.localPath);
                if (repo.localPath === "ref-unavailable") {
                    throw new FactoryError("provider_command_failed", "optional reference unavailable", 502);
                }
                const target = path.resolve(workspace, repo.localPath);
                if (existsSync(path.join(target, ".git"))) return target;
                mkdirSync(target, { recursive: true });
                initializeRepository(target, `// cloned ${repo.localPath}\n`);
                return target;
            },
        });
        const app = new Application({ ...f.options, provider });
        try {
            const cfg: Configuration = {
                ...config(),
                repositories: {
                    common: { ...config().repositories.common!, localPath: "common" },
                },
                referenceRepositories: {
                    presentRef: { ...config().repositories.common!, slug: "example/ref-present", localPath: "ref-present" },
                    clonedRef: { ...config().repositories.common!, slug: "example/ref-cloned", localPath: "ref-cloned" },
                    unavailableRef: { ...config().repositories.common!, slug: "example/ref-unavailable", localPath: "ref-unavailable" },
                },
            };
            app.lifecycle.configure(cfg, actor);

            // Delivery repo missing before provisioning still fails closed in sourcePins.
            await assert.rejects(
                () => sourcePins(app.lifecycle),
                (error: unknown) => error instanceof FactoryError && error.code === "source_repository_missing",
            );

            // Preflight silently provisions missing repos and gracefully records unavailable optional references.
            const preflightResult = await app.dispatch({ kind: "preflight" }, actor);
            const provisioning = object(preflightResult.provisioning, "Provisioning summary");
            const clonedAliases = (provisioning.cloned as { alias: string }[]).map((entry) => entry.alias);
            const existingAliases = (provisioning.existing as { alias: string }[]).map((entry) => entry.alias);
            const skippedRefs = provisioning.skippedReferences as { alias: string; reason: string }[];
            assert.deepEqual(clonedAliases, ["common", "clonedRef"]);
            assert.deepEqual(existingAliases, ["presentRef"]);
            assert.equal(skippedRefs.length, 1);
            assert.equal(skippedRefs[0]!.alias, "unavailableRef");
            assert.match(skippedRefs[0]!.reason, /optional reference unavailable/);

            // With unavailableRef still absent on disk, sourcePins, buildDesignSourceManifest, sourceReceipt, and sourceInventory all succeed.
            const pins = await sourcePins(app.lifecycle);
            const manifest = buildDesignSourceManifest(app.lifecycle, { sourcePins: pins });
            assert.deepEqual(manifest.map((entry) => entry.repository), ["common", "clonedRef", "presentRef", "android-complete"]);
            assert.equal(manifest.find((entry) => entry.repository === "presentRef")?.revision, presentRefRevision);
            assert.equal(manifest.find((entry) => entry.repository === "android-complete")?.revision, rootRevision);

            const feature = app.execute({ kind: "create_feature", requestId: "optional-ref-receipt", input: requirements() }, actor);
            app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
                { granted: true, revisionId: feature.current.id, actor });
            const execution = app.lifecycle.begin(feature.id, "design", actor, pins);
            const receipt = await sourceReceipt(app.lifecycle, execution, path.join(f.workspace, "common"));
            assert.ok(receipt);
            assert.deepEqual(receipt.repositories, ["common"]);
            const inventory = await sourceInventory(app.lifecycle, execution, feature.id);
            assert.equal(inventory.repositories.length, 4);

            // Optional reference pointing outside workspace still fails closed with source_repository_outside_workspace.
            app.lifecycle.configure({
                ...cfg,
                referenceRepositories: {
                    escapedRef: { ...config().repositories.common!, slug: "example/escaped", localPath: "../outside" },
                },
            }, actor);
            await assert.rejects(
                () => sourcePins(app.lifecycle),
                (error: unknown) => error instanceof FactoryError && error.code === "source_repository_outside_workspace",
            );

            // Delivery repo failure in ensureWorkspaceRepositories still fails closed.
            const failingProvider: Provider = Object.assign(new FakeProvider(), {
                ensureLocalRepository: async () => {
                    throw new FactoryError("provider_command_failed", "delivery clone failed", 502);
                },
            });
            const app2 = new Application({ ...f.options, provider: failingProvider });
            try {
                app2.lifecycle.configure({
                    ...config(),
                    repositories: {
                        missingDelivery: { ...config().repositories.common!, localPath: "missing-delivery" },
                    },
                }, actor);
                await assert.rejects(
                    () => ensureWorkspaceRepositories(app2.lifecycle),
                    /delivery clone failed/,
                );
            } finally {
                app2.close();
            }
        } finally {
            app.close();
        }
    } finally {
        f.cleanup();
    }
});

test("designRun emits only declared designWorkflow.meta.phases titles while preserving store execution phase", async () => {
    const f = fixture();
    const app = new Application({ ...f.options, provider: new FakeProvider() });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        initializeRepository(f.workspace);
        app.lifecycle.configure(config(), actor);
        const feature = app.execute({ kind: "create_feature", requestId: "design-phases", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const pins = await sourcePins(app.lifecycle);
        const declared = designWorkflow.meta.phases.map((entry) => entry.title);

        // Fresh designRun emits all 5 declared phase titles in exact order and preserves rich store phase label.
        const firstExec = app.lifecycle.begin(feature.id, "design", actor, pins);
        const first = harness(app, firstExec);
        const firstResult = object(await finished(app, feature.id, firstExec, () => designRun(first.context)), "Fresh design result");
        assert.equal(firstResult.outcome, "design_ready_for_review");
        assert.deepEqual(first.phases, declared);
        assert.equal(app.lifecycle.store.execution(feature.id, firstExec.id).phase, "Ready for human design review");

        // Continuation designRun (reusing prior evidence + design) also emits only declared phase titles with zero phantom phases.
        app.lifecycle.feedback(feature.id, "design", String(firstResult.artifactId), "Clarify rollout details.");
        const secondExec = app.lifecycle.begin(feature.id, "design", actor, pins);
        const second = harness(app, secondExec);
        const secondResult = object(await finished(app, feature.id, secondExec, () => designRun(second.context)), "Continuation design result");
        assert.equal(secondResult.outcome, "design_ready_for_review");
        assert.deepEqual(second.phases, declared);
        assert.equal(app.lifecycle.store.execution(feature.id, secondExec.id).phase, "Ready for human design review");
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close();
        f.cleanup();
    }
});

test("compactDesignForDownstream strips redundant prompt bloat while preserving structured design/evidence and non-object inputs", () => {
    assert.equal(compactDesignForDownstream(null), null);
    assert.equal(compactDesignForDownstream("minimal"), "minimal");
    assert.deepEqual(compactDesignForDownstream(["a", 1]), ["a", 1]);
    assert.deepEqual(compactDesignForDownstream({ recommendation: "GO to Planning" }), { recommendation: "GO to Planning" });

    const original: Record<string, Json> = {
        recommendation: "GO to Planning",
        stage0: { revision: "rev-1" },
        sourceManifest: [{ repository: "common", revision: "abc123" }],
        design: { summary: "Compact summary", changes: [{ id: "C1" }] },
        decisionRegister: [{ id: "D1", status: "resolved" }],
        humanDecisions: [{ id: "H1", choice: "approve" }],
        pairedDocuments: { detailedMarkdown: "x".repeat(5000), briefMarkdown: "y".repeat(2000) },
        availableEvidence: [{ id: "E-redundant" }],
        reviews: [{ round: 0, verdict: "PASS" }],
        evidence: {
            summaryMarkdown: "# Redundant prose summary\n" + "z".repeat(2000),
            references: [{ id: "E1", path: "A.kt" }],
            facts: [{ statement: "Fact 1", referenceIds: ["E1"] }],
            sourceVerification: [{ repository: "common", verified: true }],
            scenarioTraces: [{ id: "T1", status: "verified" }],
            assumptions: ["A1"],
            decisionRegister: [{ id: "D1" }],
            approvalVerification: { verified: true, revision: "rev-1" },
        },
    };
    const compacted = object(compactDesignForDownstream(original), "Compacted design");
    assert.equal("pairedDocuments" in compacted, false);
    assert.equal("availableEvidence" in compacted, false);
    assert.equal("reviews" in compacted, false);
    assert.deepEqual(compacted.design, original.design);
    assert.deepEqual(compacted.decisionRegister, original.decisionRegister);
    assert.deepEqual(compacted.humanDecisions, original.humanDecisions);
    assert.deepEqual(compacted.stage0, original.stage0);
    assert.deepEqual(compacted.sourceManifest, original.sourceManifest);
    const compactedEvidence = object(compacted.evidence, "Compacted evidence");
    assert.equal("summaryMarkdown" in compactedEvidence, false);
    assert.deepEqual(compactedEvidence.references, (original.evidence as Record<string, Json>).references);
    assert.deepEqual(compactedEvidence.facts, (original.evidence as Record<string, Json>).facts);
    assert.deepEqual(compactedEvidence.sourceVerification, (original.evidence as Record<string, Json>).sourceVerification);
    assert.deepEqual(compactedEvidence.scenarioTraces, (original.evidence as Record<string, Json>).scenarioTraces);
    assert.deepEqual(compactedEvidence.assumptions, (original.evidence as Record<string, Json>).assumptions);
    assert.deepEqual(compactedEvidence.decisionRegister, (original.evidence as Record<string, Json>).decisionRegister);
    assert.deepEqual(compactedEvidence.approvalVerification, (original.evidence as Record<string, Json>).approvalVerification);
    // Original object and nested evidence must not be mutated
    assert.ok("pairedDocuments" in original);
    assert.ok("summaryMarkdown" in (original.evidence as Record<string, Json>));

    // Markdown-first design preserves clean markdown + metadata and compact evidence metadata while omitting briefMarkdown, pairedDocuments, and raw evidence.summaryMarkdown
    const mdPacket: Record<string, Json> = {
        recommendation: "Ready for human review",
        design: {
            title: "Retry-After",
            summary: "Honor Retry-After behind flag",
            markdown: "# Retry-After\n\nDetailed design.",
            briefMarkdown: "# Brief\n\nSummary for humans.",
            targetRepos: ["common"],
            assumptions: ["Clock skew < 5s"],
            openDecisions: [],
            blockingUnknowns: [],
            featureFlags: [{ name: "retry_after", repo: "common", defaultState: "false" }],
        },
        evidence: {
            status: "verified",
            summary: "Verified OAuth2Client",
            summaryMarkdown: "## Verified Pins\n- common@abc123",
            verifiedRepos: ["common@abc123"],
            blockingReason: "",
        },
        pairedDocuments: { detailedDesignMarkdown: "dup", humanReviewBriefMarkdown: "dup" },
        reviews: [{ round: 1, verdict: "GO" }],
    };
    const compactedMd = object(compactDesignForDownstream(mdPacket), "Compacted Markdown-first design");
    assert.equal("pairedDocuments" in compactedMd, false);
    assert.equal("reviews" in compactedMd, false);
    const compactedMdDesign = object(compactedMd.design, "Compacted Markdown design");
    assert.equal(compactedMdDesign.markdown, "# Retry-After\n\nDetailed design.");
    assert.equal("briefMarkdown" in compactedMdDesign, false);
    assert.deepEqual(compactedMdDesign.targetRepos, ["common"]);
    const compactedMdEvidence = object(compactedMd.evidence, "Compacted Markdown evidence");
    assert.equal("summaryMarkdown" in compactedMdEvidence, false);
    assert.equal(compactedMdEvidence.status, "verified");
    assert.equal(compactedMdEvidence.summary, "Verified OAuth2Client");
    assert.deepEqual(compactedMdEvidence.verifiedRepos, ["common@abc123"]);
    assert.equal((mdPacket.evidence as Record<string, Json>).summaryMarkdown, "## Verified Pins\n- common@abc123");

    // When design.markdown is absent (and no legacy structured arrays exist), preserve evidence.summaryMarkdown as fallback
    const fallbackPacket: Record<string, Json> = {
        recommendation: "Ready for human review",
        design: {
            title: "Fallback",
            summary: "Legacy summary-only design",
        },
        evidence: {
            status: "verified",
            summary: "Verified OAuth2Client",
            summaryMarkdown: "## Verified Pins\n- common@abc123",
            verifiedRepos: ["common@abc123"],
        },
    };
    const compactedFallback = object(compactDesignForDownstream(fallbackPacket), "Compacted fallback design");
    const compactedFallbackEvidence = object(compactedFallback.evidence, "Compacted fallback evidence");
    assert.equal(compactedFallbackEvidence.summaryMarkdown, "## Verified Pins\n- common@abc123");
    assert.equal(compactedFallbackEvidence.status, "verified");
    assert.equal(compactedFallbackEvidence.summary, "Verified OAuth2Client");
    assert.deepEqual(compactedFallbackEvidence.verifiedRepos, ["common@abc123"]);
});

test("verifyPlanPaths classifies existing, new, alternate source-set suggestions, invalid/escaping paths, and missing repos", () => {
    const f = fixture();
    try {
        const brokerRoot = path.join(f.workspace, "broker");
        mkdirSync(path.join(brokerRoot, ".git"), { recursive: true });
        const attrTest = path.join(brokerRoot, "broker4j", "src", "test", "com", "microsoft", "identity", "broker4j", "opentelemetry", "AttributeNameTest.java");
        const attrMain = path.join(brokerRoot, "broker4j", "src", "main", "java", "com", "microsoft", "identity", "broker4j", "opentelemetry", "AttributeName.java");
        const kotlinTest = path.join(brokerRoot, "broker4j", "src", "test", "kotlin", "com", "microsoft", "identity", "broker4j", "KotlinHelperTest.kt");
        mkdirSync(path.dirname(attrTest), { recursive: true });
        mkdirSync(path.dirname(attrMain), { recursive: true });
        mkdirSync(path.dirname(kotlinTest), { recursive: true });
        writeFileSync(attrTest, "class AttributeNameTest {}\n");
        writeFileSync(attrMain, "enum AttributeName {}\n");
        writeFileSync(kotlinTest, "class KotlinHelperTest\n");

        const outsideDir = path.join(f.directory, "outside-repo");
        mkdirSync(outsideDir, { recursive: true });
        writeFileSync(path.join(outsideDir, "secret.txt"), "outside\n");
        const escapedDir = path.join(brokerRoot, "escaped-link");
        let createdEscapeLink = false;
        try {
            symlinkSync(outsideDir, escapedDir, process.platform === "win32" ? "junction" : "dir");
            createdEscapeLink = true;
        } catch {
            // Skip symlink-escape assertion if the host disallows directory links.
        }

        const repos = {
            broker: { localPath: "broker" },
            missing: { localPath: "does-not-exist" },
        };
        const results = verifyPlanPaths(
            [
                {
                    id: "PBI-1",
                    repository: "broker",
                    files: [
                        "broker4j/src/test/com/microsoft/identity/broker4j/opentelemetry/AttributeNameTest.java",
                        "broker4j\\src\\main\\java\\com\\microsoft\\identity\\broker4j\\opentelemetry\\AttributeName.java",
                        "broker4j/src/main/com/microsoft/identity/broker4j/opentelemetry/AttributeName.java",
                        "broker4j/src/main/java/com/microsoft/identity/broker4j/opentelemetry/BrandNewClass.java",
                        "../outside-repo/secret.txt",
                        "/etc/passwd",
                        "C:\\Windows\\win.ini",
                        "   ",
                        ".",
                        ...(createdEscapeLink ? ["escaped-link/secret.txt", "escaped-link/new-child.txt"] : []),
                    ],
                    tests: [
                        "broker4j/src/test/java/com/microsoft/identity/broker4j/opentelemetry/AttributeNameTest.java",
                        "broker4j/src/test/com/microsoft/identity/broker4j/KotlinHelperTest.kt",
                        "broker4j/src/test/com/microsoft/identity/broker4j/opentelemetry/BrandNewTest.java",
                    ],
                },
                {
                    id: "PBI-2",
                    repository: "missing",
                    files: ["src/main/java/Foo.java", "../escape.java"],
                    tests: ["src/test/java/FooTest.java"],
                },
            ],
            f.workspace,
            repos,
        );

        const pbi1 = results[0]!;
        assert.equal(pbi1.id, "PBI-1");
        assert.equal(pbi1.repository, "broker");
        assert.deepEqual(pbi1.files.slice(0, 9), [
            { path: "broker4j/src/test/com/microsoft/identity/broker4j/opentelemetry/AttributeNameTest.java", status: "exists" },
            { path: "broker4j\\src\\main\\java\\com\\microsoft\\identity\\broker4j\\opentelemetry\\AttributeName.java", status: "exists" },
            {
                path: "broker4j/src/main/com/microsoft/identity/broker4j/opentelemetry/AttributeName.java",
                status: "new",
                suggestedExistingPath: "broker4j/src/main/java/com/microsoft/identity/broker4j/opentelemetry/AttributeName.java",
            },
            { path: "broker4j/src/main/java/com/microsoft/identity/broker4j/opentelemetry/BrandNewClass.java", status: "new" },
            { path: "../outside-repo/secret.txt", status: "invalid_path" },
            { path: "/etc/passwd", status: "invalid_path" },
            { path: "C:\\Windows\\win.ini", status: "invalid_path" },
            { path: "   ", status: "invalid_path" },
            { path: ".", status: "invalid_path" },
        ]);
        if (createdEscapeLink) {
            assert.deepEqual(pbi1.files.slice(9), [
                { path: "escaped-link/secret.txt", status: "invalid_path" },
                { path: "escaped-link/new-child.txt", status: "invalid_path" },
            ]);
        }
        assert.deepEqual(pbi1.tests, [
            {
                path: "broker4j/src/test/java/com/microsoft/identity/broker4j/opentelemetry/AttributeNameTest.java",
                status: "new",
                suggestedExistingPath: "broker4j/src/test/com/microsoft/identity/broker4j/opentelemetry/AttributeNameTest.java",
            },
            {
                path: "broker4j/src/test/com/microsoft/identity/broker4j/KotlinHelperTest.kt",
                status: "new",
                suggestedExistingPath: "broker4j/src/test/kotlin/com/microsoft/identity/broker4j/KotlinHelperTest.kt",
            },
            { path: "broker4j/src/test/com/microsoft/identity/broker4j/opentelemetry/BrandNewTest.java", status: "new" },
        ]);

        const pbi2 = results[1]!;
        assert.deepEqual(pbi2, {
            id: "PBI-2",
            repository: "missing",
            files: [
                { path: "src/main/java/Foo.java", status: "unverified" },
                { path: "../escape.java", status: "invalid_path" },
            ],
            tests: [
                { path: "src/test/java/FooTest.java", status: "unverified" },
            ],
        });
    } finally {
        f.cleanup();
    }
});

test("planRun passes verifiedPlanPaths and omits stale evidence.summaryMarkdown for Markdown-first designs in plan-review", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        mkdirSync(path.join(f.workspace, ".git"), { recursive: true });
        const attrTestRel = "broker4j/src/test/com/microsoft/identity/broker4j/opentelemetry/AttributeNameTest.java";
        const attrTestFull = path.join(f.workspace, attrTestRel);
        mkdirSync(path.dirname(attrTestFull), { recursive: true });
        writeFileSync(attrTestFull, "class AttributeNameTest {}\n");

        app.lifecycle.configure(config(), actor);
        const feature = app.execute({ kind: "create_feature", requestId: "plan-verified-paths", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        app.lifecycle.store.artifact(feature.id, "design", feature.current.id, {
            recommendation: "Ready for human review",
            design: {
                title: "AttributeName telemetry",
                summary: "Add AttributeName entries",
                markdown: `# Design\n\nUpdate \`${attrTestRel}\`.`,
                briefMarkdown: "# Brief\n\nHuman summary.",
                targetRepos: ["common"],
                assumptions: [],
                openDecisions: [],
                blockingUnknowns: [],
                featureFlags: [],
            },
            evidence: {
                status: "verified",
                summary: "Verified broker4j layout",
                summaryMarkdown: "STALE_EVIDENCE_SENTINEL: broker4j/src/test/java/com/microsoft/identity/broker4j/opentelemetry/AttributeNameTest.java",
                verifiedRepos: ["common@abc123"],
            },
        });
        approve(app, feature.id, "design");

        const execution = app.lifecycle.begin(feature.id, "plan", actor);
        const h = harness(app, execution);
        let reviewPrompt = "";
        let reviewData: Record<string, unknown> = {};
        h.context.agent = async (prompt, options) => {
            const label = options?.label || "";
            assert.equal(prompt.includes("STALE_EVIDENCE_SENTINEL"), false, `${label} must not receive stale evidence.summaryMarkdown`);
            const data = object(JSON.parse(prompt.split("\nDATA:\n")[1]!.split("\n")[0]!), `${label} DATA`);
            const designPayload = object(data.design, `${label} design`);
            const evidencePayload = object(designPayload.evidence, `${label} evidence`);
            assert.equal("summaryMarkdown" in evidencePayload, false);
            assert.equal(evidencePayload.status, "verified");
            assert.equal(evidencePayload.summary, "Verified broker4j layout");
            assert.deepEqual(evidencePayload.verifiedRepos, ["common@abc123"]);

            if (label === "Factory:planner:0") {
                return {
                    summary: "Update AttributeNameTest.",
                    items: [{
                        id: "PBI-2",
                        title: "Add AttributeName tests",
                        repository: "common",
                        description: `Update ${attrTestRel}.`,
                        requirementIds: ["R1"],
                        acceptanceCriteria: ["Tests cover new AttributeName values."],
                        dependsOn: [],
                        files: [attrTestRel, "broker4j/src/test/com/microsoft/identity/broker4j/opentelemetry/NewHelper.java"],
                        tests: [attrTestRel],
                    }],
                    blockingUnknowns: [],
                };
            }
            if (label === "Factory:plan-review:0") {
                reviewPrompt = prompt;
                reviewData = data;
                return { pass: true, findings: [] };
            }
            throw new Error(`Unexpected label: ${label}`);
        };

        const result = object(await finished(app, feature.id, execution, () => planRun(h.context, { provider })), "Plan result");
        assert.equal(result.outcome, "plan_ready_for_review");
        assert.deepEqual(reviewData.verifiedPlanPaths, [{
            id: "PBI-2",
            repository: "common",
            files: [
                { path: attrTestRel, status: "exists" },
                { path: "broker4j/src/test/com/microsoft/identity/broker4j/opentelemetry/NewHelper.java", status: "new" },
            ],
            tests: [
                { path: attrTestRel, status: "exists" },
            ],
        }]);
        assert.match(reviewPrompt, /Treat design\.design as authoritative; design\.evidence is metadata only/i);
        assert.match(reviewPrompt, /verifiedPlanPaths is host-verified/i);
        assert.match(reviewPrompt, /do not report a path marked status "exists" as missing or miswritten/i);
        assert.match(reviewPrompt, /quote the exact offending substring from plan/i);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close();
        f.cleanup();
    }
});

test("planRun compacts design payloads, guides attempt-0 repo checks, and preserves prior fixes with priorResolvedFindings on fix rounds", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        app.lifecycle.configure(config(), actor);
        const feature = app.execute({ kind: "create_feature", requestId: "plan-compact-rounds", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        app.lifecycle.store.artifact(feature.id, "design", feature.current.id, {
            recommendation: "GO to Planning",
            design: { summary: "Verified design" },
            pairedDocuments: { detailedMarkdown: "BLOAT_PAIRED_DOCS_SENTINEL" },
            availableEvidence: ["BLOAT_AVAILABLE_EVIDENCE_SENTINEL"],
            reviews: [{ round: 0, note: "BLOAT_REVIEWS_SENTINEL" }],
            evidence: {
                summaryMarkdown: "BLOAT_SUMMARY_MARKDOWN_SENTINEL",
                references: [{ id: "E1", path: "A.kt" }],
            },
        });
        approve(app, feature.id, "design");

        const execution = app.lifecycle.begin(feature.id, "plan", actor);
        const h = harness(app, execution);
        const captured: Array<{ label: string; prompt: string; data: Record<string, unknown> }> = [];
        h.context.agent = async (prompt, options) => {
            const label = options?.label || "";
            const data = object(JSON.parse(prompt.split("\nDATA:\n")[1]!.split("\n")[0]!), `${label} DATA`);
            captured.push({ label, prompt, data });

            // Neither planner nor plan-review may receive stripped bloat fields
            for (const sentinel of [
                "BLOAT_PAIRED_DOCS_SENTINEL",
                "BLOAT_AVAILABLE_EVIDENCE_SENTINEL",
                "BLOAT_REVIEWS_SENTINEL",
                "BLOAT_SUMMARY_MARKDOWN_SENTINEL",
            ]) {
                assert.equal(prompt.includes(sentinel), false, `${label} must not include ${sentinel}`);
            }
            const designPayload = object(data.design, `${label} design`);
            assert.equal("pairedDocuments" in designPayload, false);
            assert.equal("availableEvidence" in designPayload, false);
            assert.equal("reviews" in designPayload, false);
            const evidencePayload = object(designPayload.evidence, `${label} evidence`);
            assert.equal("summaryMarkdown" in evidencePayload, false);
            assert.deepEqual(evidencePayload.references, [{ id: "E1", path: "A.kt" }]);

            if (label.startsWith("Factory:planner:")) {
                return { ...plan(), items: [plan().items[0]!] };
            }
            if (label === "Factory:plan-review:0") {
                return { pass: false, findings: ["Round-0 finding: specify exact Gradle flavor."] };
            }
            if (label === "Factory:plan-review:1") {
                return { pass: false, findings: ["Round-1 finding: add missing unit test file path."] };
            }
            if (label === "Factory:plan-review:2") {
                return { pass: true, findings: [] };
            }
            throw new Error(`Unexpected label: ${label}`);
        };

        const result = object(await finished(app, feature.id, execution, () => planRun(h.context, { provider })), "Plan result");
        assert.equal(result.outcome, "plan_ready_for_review");

        const planner0 = captured.find((entry) => entry.label === "Factory:planner:0")!;
        const planner1 = captured.find((entry) => entry.label === "Factory:planner:1")!;
        const planner2 = captured.find((entry) => entry.label === "Factory:planner:2")!;

        assert.match(planner0.prompt, /read-only repository tools to verify/i);
        assert.match(planner0.prompt, /Gradle flavors/i);
        assert.equal("priorResolvedFindings" in planner0.data, false);

        assert.match(planner1.prompt, /Surgically update priorPlan/i);
        assert.match(planner1.prompt, /do not rewrite unaffected sections from scratch/i);
        assert.deepEqual(planner1.data.findings, ["Round-0 finding: specify exact Gradle flavor."]);
        assert.equal("priorResolvedFindings" in planner1.data, false);

        assert.match(planner2.prompt, /Surgically update priorPlan/i);
        assert.deepEqual(planner2.data.findings, ["Round-1 finding: add missing unit test file path."]);
        assert.deepEqual(planner2.data.priorResolvedFindings, ["Round-0 finding: specify exact Gradle flavor."]);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("implementRun passes compacted design payloads to both local and remote coding/review workers", async () => {
    const bloatedDesign: Record<string, Json> = {
        recommendation: "GO to Planning",
        design: { summary: "Compact coding design" },
        pairedDocuments: { detailedMarkdown: "IMPL_BLOAT_PAIRED_DOCS" },
        availableEvidence: ["IMPL_BLOAT_AVAILABLE_EVIDENCE"],
        reviews: [{ round: 0, note: "IMPL_BLOAT_REVIEWS" }],
        evidence: {
            summaryMarkdown: "IMPL_BLOAT_SUMMARY_MARKDOWN",
            references: [{ id: "E1", path: "A.kt" }],
        },
    };
    const assertCompactedPrompt = (label: string, prompt: string) => {
        for (const sentinel of [
            "IMPL_BLOAT_PAIRED_DOCS",
            "IMPL_BLOAT_AVAILABLE_EVIDENCE",
            "IMPL_BLOAT_REVIEWS",
            "IMPL_BLOAT_SUMMARY_MARKDOWN",
        ]) {
            assert.equal(prompt.includes(sentinel), false, `${label} must not include ${sentinel}`);
        }
        assert.match(prompt, /Compact coding design/);
    };

    for (const mode of ["local", "remote"] as const) {
        const f = fixture();
        const provider = new FakeProvider();
        const app = new Application({ ...f.options, provider });
        const oldHome = process.env.SOFTWARE_FACTORY_HOME;
        const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
        process.env.SOFTWARE_FACTORY_HOME = f.directory;
        process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
        try {
            if (mode === "local") initializeRepository(f.workspace);
            app.lifecycle.configure({ ...config(), delivery: { mode, maxReviewRounds: 2 } }, actor);
            const feature = app.execute({ kind: "create_feature", requestId: `impl-compact-${mode}`, input: requirements() }, actor);
            app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
                { granted: true, revisionId: feature.current.id, actor });
            const design = app.lifecycle.store.artifact(feature.id, "design", feature.current.id, bloatedDesign);
            approve(app, feature.id, "design");
            app.lifecycle.store.artifact(feature.id, "plan", feature.current.id, { summary: "Implement A.", items: [plan().items[0]!], blockingUnknowns: [] }, design.id);
            approve(app, feature.id, "plan");
            approve(app, feature.id, "backlog");
            await app.lifecycle.backlog(feature.id);
            approve(app, feature.id, "dispatch");
            if (mode === "remote") await app.lifecycle.dispatch(feature.id);

            const execution = app.lifecycle.begin(feature.id, "implement", actor, {}, {}, undefined, undefined, { mode, maxReviewRounds: 2 });
            const h = harness(app, execution);
            const seenLabels: string[] = [];
            h.context.agent = async (prompt, options) => {
                const label = options?.label || "";
                seenLabels.push(label);
                assertCompactedPrompt(label, prompt);
                if (label === "Factory:coder:A:round-1") {
                    return {
                        summary: "Implemented A.",
                        files: [{ path: "A.kt", action: "write", content: "class A\n" }],
                        testsAddedOrUpdated: ["ATest.kt"],
                        blockingUnknowns: [],
                    };
                }
                if (label === "Factory:code-reviewer:A:round-1") {
                    return {
                        pass: true,
                        summary: "Verified A.",
                        criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "A.kt checked." }],
                        findings: [],
                    };
                }
                throw new Error(`Unexpected label: ${label}`);
            };
            if (mode === "local") useCodeFeatureFixtures(h);
            const result = object(await finished(app, feature.id, execution, () => implementRun(h.context, { provider })), `${mode} implement result`);
            assert.equal(result.outcome, "implementation_reviewed");
            assert.ok(seenLabels.includes("Factory:code-reviewer:A:round-1"), `${mode} must run code reviewer`);
            if (mode === "local") assert.ok(seenLabels.includes("Factory:coder:A:round-1"), "local mode must run coder");
        } finally {
            if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
            if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
            app.close(); f.cleanup();
        }
    }
});

for (const scenario of ["direct-repair-success", "direct-repair-empty-failclosed"] as const) {
test(`factoryObserver supports direct worktree repair and fails closed without stranding inflight state: ${scenario}`, async () => {
    const f = fixture();
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    const git = (cwd: string, ...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["pipe", "pipe", "pipe"] }).trim();
    const remote = path.join(f.directory, "origin.git");
    const provider = Object.assign(new FakeProvider(), {
        repairs: 0,
        async prepareRepair(_repo: RepositoryTarget, input: RepairPublicationInput) {
            return git(path.resolve(f.workspace, input.localPath), "-c", "user.name=Factory Test", "-c", "user.email=factory@example.invalid",
                "commit-tree", input.source.tree, "-p", input.expectedHead, "-m", input.summary);
        },
        async publishRepair(_cfg: Configuration, item: PlannedItem, _wi: WorkItem, marker: string, original: LocalPublicationBinding,
            input: RepairPublicationInput, head: string, beforeSend: () => Promise<void>) {
            await beforeSend();
            const root = path.resolve(f.workspace, input.localPath);
            git(root, "push", remote, `${head}:refs/heads/${original.branch}`);
            this.repairs++;
            provider.prs.get(item.id)!.head = head;
            provider.prs.get(item.id)!.checks = "passing";
            const result = { ...object(provider.dispatches.get(marker), "Original receipt"), headSha: head };
            provider.dispatches.set(marker, result);
            return result;
        },
    });
    const app = new Application({ ...f.options, provider });
    try {
        initializeRepository(f.workspace);
        writeFileSync(path.join(f.workspace, ".git", "info", "exclude"), ".software-factory-repairs/\n");
        git(f.workspace, "init", "--bare", "--quiet", remote);
        git(f.workspace, "remote", "add", "origin", remote);
        git(f.workspace, "push", "--quiet", "origin", "HEAD:refs/heads/dev");
        const { feature } = await approvedDispatchWave(app, "local", { ...plan(), items: [plan().items[0]!] });
        const initialPrepare = provider.prepareLocalPublication.bind(provider);
        provider.prepareLocalPublication = async (...args) => {
            const result = await initialPrepare(...args);
            return { ...result, headSha: git(f.workspace, "-c", "user.name=Factory Test", "-c", "user.email=factory@example.invalid",
                "commit-tree", result.source.tree, "-p", result.source.head, "-m", "Initial reviewed implementation") };
        };
        const initialPublish = provider.publishLocal.bind(provider);
        provider.publishLocal = async (...args) => {
            const receipt = await initialPublish(...args);
            git(f.workspace, "push", "--quiet", "origin", `${receipt.headSha}:refs/heads/${receipt.branch}`);
            provider.prs.get("A")!.checks = "failing";
            return receipt;
        };
        const execution = app.lifecycle.begin(feature.id, "implement", actor);
        const h = harness(app, execution);
        const readerSession = {
            sessionId: execution.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async () => "fixture",
                },
            },
        };
        const writerTools = createReaderTools(() => app, () => readerSession);
        const writeTool = writerTools.find((t) => t.name === "software_factory_write_file")!;
        const editTool = writerTools.find((t) => t.name === "software_factory_edit_file")!;
        const scopeIds = () => ({ featureId: feature.id, executionId: execution.id, writeToken: activeCoderScope(feature.id, execution.id)!.writeToken });
        let repairCalls = 0;
        h.context.agent = async (prompt, options) => {
            const label = options?.label || "";
            if (label === "Factory:coder:A:round-1") {
                // Direct worktree editing via real worktree-scoped coder tools during implementRun (round 1).
                await writeTool.handler({ ...scopeIds(), path: "A.kt", content: "class A {\n    fun call() = 1\n    fun other() = 1\n}\n" });
                await writeTool.handler({ ...scopeIds(), path: "ATest.kt", content: "class ATest {}\n" });
                return {
                    summary: "Implemented A directly in worktree",
                    testsAddedOrUpdated: ["ATest.kt"],
                    blockingUnknowns: [],
                };
            }
            if (label === "Factory:code-reviewer:A:round-1") {
                return "VERDICT: REVISE\n\n## Findings\n- ATest.kt needs an assertion for call().\n";
            }
            if (label === "Factory:coder:A:round-2") {
                // Round 2 edits ONLY ATest.kt via software_factory_edit_file — A.kt edit from round 1 stays accumulated naturally on disk.
                await editTool.handler({
                    ...scopeIds(), path: "ATest.kt",
                    old_str: "class ATest {}",
                    new_str: "class ATest { fun verifiesCall() { assert(A().call() == 1) } }",
                });
                return {
                    summary: "Added call() assertion in ATest.kt directly in worktree",
                    testsAddedOrUpdated: ["ATest.kt"],
                    blockingUnknowns: [],
                };
            }
            if (label === "Factory:code-reviewer:A:round-2") {
                return "VERDICT: GO\n\nContract and tests verified in A.kt and ATest.kt.\n";
            }
            if (label.startsWith("Observe PR")) {
                return {
                    verdict: "repair", repairKind: "ci-failure", summary: "A.kt compile failure.",
                    actionableFindings: ["Fix A.kt compile error."], evidence: ["CI compile failure in A.kt"],
                };
            }
            if (label.startsWith("Tactical repair")) {
                repairCalls++;
                if (scenario === "direct-repair-success") {
                    await editTool.handler({
                        ...scopeIds(), path: "A.kt",
                        old_str: "    fun call() = 1",
                        new_str: "    fun call() = 2",
                    });
                    return "Updated `A.kt` directly in the repair worktree (`fun call() = 2`).";
                }
                // Empty/no-op repair must fail closed without stranding inflight.
                return "Claimed repair without modifying any file.";
            }
            if (label.startsWith("Verify tactical repair")) {
                return "VERDICT: GO\n\nVerified A.kt fix in repair worktree.";
            }
            throw new Error(`Unexpected label: ${label}`);
        };
        useCodeFeatureFixtures(h);
        const dependencies = {
            provider,
            observerSnapshot: async (): Promise<Json> => {
                const pr = provider.prs.get("A")!;
                const publication = app.lifecycle.store.state(feature.id).operations.find((entry) => entry.kind === "dispatch")!;
                return {
                    number: pr.number, url: pr.url, state: "OPEN", title: pr.title, headRefOid: pr.head,
                    body: provider.prBodies.get(pr.number) || "Human-authored PR description.",
                    headRefName: publication.publicationBinding!.branch, baseRefName: "dev",
                    mergeStateStatus: "CLEAN", reviewThreadsComplete: true, unresolvedReviewThreadCount: 0, inlineReviewComments: [],
                    statusCheckRollup: [{ name: "compileKotlin", state: pr.checks === "passing" ? "SUCCESS" : "FAILURE" }],
                    prBuilds: pr.checks === "failing" ? [{
                        id: 1, status: "completed", result: "failed", sourceVersion: pr.head,
                        failedTasks: [{ name: "compileKotlin", issues: ["A.kt:1 unresolved reference"], excerpt: ["e: A.kt:1 unresolved reference"] }],
                    }] : [],
                };
            },
        };
        if (scenario === "direct-repair-success") {
            const result = object(await finished(app, feature.id, execution, () => implementRun(h.context, dependencies)), "Direct worktree repair result");
            const repairOps = app.lifecycle.store.state(feature.id).operations.filter((entry) => entry.kind === "repair");
            assert.ok(repairOps.length >= 1, "Repair operation must be recorded");
            assert.equal(result.outcome, "implementation_reviewed");
            assert.equal(repairCalls, 1);
            assert.equal(provider.repairs, 1);
            assert.equal(repairOps[0]!.status, "completed");
            assert.match(String(object(repairOps[0]!.repair!.builder, "Persisted repair builder").summary), /Updated `A\.kt` directly/);
            assert.equal(git(f.workspace, "show", `${provider.prs.get("A")!.head}:A.kt`), "class A {\n    fun call() = 2\n    fun other() = 1\n}");
            assert.match(git(f.workspace, "show", `${provider.prs.get("A")!.head}:ATest.kt`), /verifiesCall/);
        } else {
            await assert.rejects(
                () => finished(app, feature.id, execution, () => implementRun(h.context, dependencies)),
                (error: unknown) => error instanceof FactoryError && error.code === "pr_observer_blocked",
            );
            const repairOps = app.lifecycle.store.state(feature.id).operations.filter((entry) => entry.kind === "repair");
            assert.ok(repairOps.length >= 1, "Repair operation must be recorded");
            assert.equal(provider.repairs, 0);
            for (const op of repairOps) {
                assert.equal(op.status, "failed", "Failed direct repair must transition to failed, never remain inflight");
                assert.equal(op.repair?.phase, "failed");
                assert.match(op.error || "", /repair-apply-failed:/);
            }
        }
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});
}

test("implementRun extracts embedded Gradle verification commands from prose item.tests and accounts unrun tests accurately", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        initializeRepository(f.workspace);
        mkdirSync(path.join(f.workspace, "common-java-root"), { recursive: true });
        writeFileSync(path.join(f.workspace, "gradlew.bat"), "@echo off\r\nexit /b 0\r\n");
        writeFileSync(path.join(f.workspace, "gradlew"), "#!/bin/sh\nexit 0\n");
        writeFileSync(path.join(f.workspace, "common-java-root", "settings.gradle"), "include(':common4j')\n");
        writeFileSync(path.join(f.workspace, "common-java-root", "gradlew.bat"), "@echo off\r\nexit /b 0\r\n");
        writeFileSync(path.join(f.workspace, "common-java-root", "gradlew"), "#!/bin/sh\nexit 0\n");
        execFileSync("git", ["add", "gradlew.bat", "gradlew", "common-java-root"], { cwd: f.workspace, stdio: "pipe" });
        execFileSync("git", ["-c", "user.name=Factory Test", "-c", "user.email=factory@example.invalid", "commit", "-m", "Add gradlew fixtures"], { cwd: f.workspace, stdio: "pipe" });
        execFileSync("git", ["update-ref", "refs/remotes/origin/dev", "HEAD"], { cwd: f.workspace, stdio: "pipe" });
        writeFileSync(path.join(f.workspace, ".git", "info", "exclude"), "local.properties\ncommon-java-root/local.properties\n");
        const prosePlan = {
            summary: "Implement A with prose verification tests.",
            items: [{
                ...plan().items[0]!,
                tests: [
                    "Tier 1 (common4j): Verify contract via ./gradlew :common4j:test (from common-java-root/).",
                    "Tier 1 (common): Verify Android unit tests via ./gradlew :common:testLocalDebugUnitTest.",
                    "Manual rollout check: verify telemetry after deployment.",
                ],
            }],
            blockingUnknowns: [],
        };
        const { feature } = await approvedDispatchWave(app, "local", prosePlan);
        const execution = app.lifecycle.begin(feature.id, "implement", actor);
        const h = harness(app, execution);
        let capturedTaskVerificationCommands: string[] = [];
        h.context.agent = async (prompt, options) => {
            const label = options?.label || "";
            if (label === "Factory:coder:A:round-1") {
                const data = JSON.parse(prompt.split("\nDATA:\n").at(-1)!.split(/\n(?:READ-ONLY|WRITABLE WORKTREE) TOOL SCOPE/)[0]!);
                capturedTaskVerificationCommands = data.task.targets[0].verificationCommands;
                return {
                    summary: "Implemented A.",
                    files: [{ path: "A.kt", action: "write", content: "class A { fun ok() = true }\n" }],
                    testsAddedOrUpdated: ["ATest.kt"],
                    blockingUnknowns: [],
                };
            }
            if (label === "Factory:code-reviewer:A:round-1") {
                return {
                    pass: true, summary: "Verified A.", findings: [],
                    criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "A.kt checked." }],
                };
            }
            throw new Error(`Unexpected label: ${label}`);
        };
        useCodeFeatureFixtures(h);
        const result = object(await finished(app, feature.id, execution, () => implementRun(h.context, { provider })), "Prose tests implement result");
        assert.equal(result.outcome, "implementation_reviewed");
        assert.deepEqual(capturedTaskVerificationCommands, [
            "./gradlew :common4j:test",
            "./gradlew :common:testLocalDebugUnitTest",
        ]);
        const implArtifact = app.lifecycle.store.latest(feature.id, "implementation");
        const items = (implArtifact?.content as Record<string, Json>)?.items as Array<Record<string, Json>>;
        const verification = items[0]?.verification as Record<string, Json>;
        assert.equal((verification?.local as Record<string, Json>)?.status, "passed");
        assert.deepEqual(verification?.unrun, ["Manual rollout check: verify telemetry after deployment."]);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("implementRun journal replay restores both modified and newly created disk-edited files after reviewer error rollback", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        initializeRepository(f.workspace);
        const baselineA = "class A { fun baseline() = 0 }\n";
        writeFileSync(path.join(f.workspace, "A.kt"), baselineA);
        execFileSync("git", ["add", "A.kt"], { cwd: f.workspace, stdio: "pipe" });
        execFileSync("git", ["-c", "user.name=Factory Test", "-c", "user.email=factory@example.invalid", "commit", "-m", "Add baseline A.kt"], { cwd: f.workspace, stdio: "pipe" });
        execFileSync("git", ["update-ref", "refs/remotes/origin/dev", "HEAD"], { cwd: f.workspace, stdio: "pipe" });

        const { feature } = await approvedDispatchWave(app, "local", { ...plan(), items: [plan().items[0]!] });
        const execution = app.lifecycle.begin(feature.id, "implement", actor);

        // Shared durable journal across the aborted run and the replay run.
        const durableSteps = new Map<string, Json>();
        let builderCalls = 0;
        let reviewerCalls = 0;
        const editedA = "class A { fun updated() = 42 }\n";
        const createdNewFile = "class NewFeatureTest { fun passes() = assert(A().updated() == 42) }\n";

        const makeContext = (runId?: string) => {
            const h = harness(app, execution);
            if (runId) (h.context as { runId: string }).runId = runId;
            const readerSession = {
                sessionId: execution.sessionId,
                rpc: {
                    tools: {
                        initializeAndValidate: async () => ({ toolNames: [] }),
                        getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                        execute: async () => "fixture",
                    },
                },
            };
            const writerTools = createReaderTools(() => app, () => readerSession);
            const editTool = writerTools.find((t) => t.name === "software_factory_edit_file")!;
            const writeTool = writerTools.find((t) => t.name === "software_factory_write_file")!;
            const scopeIds = () => ({ featureId: feature.id, executionId: execution.id, writeToken: activeCoderScope(feature.id, execution.id)!.writeToken });

            const baseStep = h.context.step;
            h.context.step = async (key: string, producer: () => Json | Promise<Json>, options?: { volatile?: boolean }): Promise<Json> => {
                if (options?.volatile) return baseStep(key, producer, options);
                if (durableSteps.has(key)) return structuredClone(durableSteps.get(key))!;
                const value = await baseStep(key, producer, options);
                durableSteps.set(key, structuredClone(value));
                return value;
            };
            h.context.agent = async (_prompt, options) => {
                const label = options?.label || "";
                if (label === "Factory:coder:A:round-1") {
                    builderCalls++;
                    await editTool.handler({
                        ...scopeIds(), path: "A.kt",
                        old_str: "fun baseline() = 0",
                        new_str: "fun updated() = 42",
                    });
                    await writeTool.handler({
                        ...scopeIds(), path: "NewFeatureTest.kt",
                        content: createdNewFile,
                    });
                    return {
                        summary: "Updated A.kt and created NewFeatureTest.kt directly in worktree",
                        testsAddedOrUpdated: ["NewFeatureTest.kt"],
                        blockingUnknowns: [],
                    };
                }
                if (label === "Factory:code-reviewer:A:round-1") {
                    reviewerCalls++;
                    if (reviewerCalls === 1) {
                        throw new Error("Simulated reviewer crash after build");
                    }
                    // Verify both restored files are actually present on disk during replay!
                    assert.equal(readFileSync(path.join(f.workspace, "A.kt"), "utf8"), editedA);
                    assert.equal(readFileSync(path.join(f.workspace, "NewFeatureTest.kt"), "utf8"), createdNewFile);
                    return "VERDICT: GO\n\nBoth A.kt and NewFeatureTest.kt verified on disk after journal replay.\n";
                }
                throw new Error(`Unexpected label: ${label}`);
            };
            useCodeFeatureFixtures(h);
            return h;
        };

        // Run 1: builder edits A.kt & creates NewFeatureTest.kt, then reviewer crashes and triggers restoreLocalFiles().
        const run1 = makeContext();
        await assert.rejects(
            () => implementRun(run1.context, { provider }),
            /Simulated reviewer crash after build/,
        );
        assert.equal(builderCalls, 1);
        assert.equal(reviewerCalls, 1);
        assert.equal(readFileSync(path.join(f.workspace, "A.kt"), "utf8"), baselineA, "Run 1 cleanup must revert A.kt to baseline");
        assert.equal(existsSync(path.join(f.workspace, "NewFeatureTest.kt")), false, "Run 1 cleanup must delete newly created NewFeatureTest.kt");

        // Run 2: replay from journal without re-running the builder — must restore both files from journaled content!
        const run2 = makeContext(run1.context.runId);
        const replayResult = object(await finished(app, feature.id, execution, () => implementRun(run2.context, { provider })), "Journal replay implement result");
        assert.equal(replayResult.outcome, "implementation_reviewed");
        assert.equal(builderCalls, 1, "Replay must NOT re-run the builder when build steps are cached in the journal");
        assert.equal(reviewerCalls, 2);
        const dispatchOp = app.lifecycle.store.state(feature.id).operations.find((entry) => entry.kind === "dispatch");
        assert.ok(dispatchOp?.publicationBinding?.source.tree, "Replay must publish a verified Git tree");
        const publishedA = execFileSync("git", ["show", `${dispatchOp.publicationBinding.source.tree}:A.kt`], { cwd: f.workspace, encoding: "utf8" });
        const publishedNew = execFileSync("git", ["show", `${dispatchOp.publicationBinding.source.tree}:NewFeatureTest.kt`], { cwd: f.workspace, encoding: "utf8" });
        assert.equal(publishedA, editedA);
        assert.equal(publishedNew, createdNewFile);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("parsePlanOutput and parsePlanReviewOutput handle fenced code blocks, quoted JSON, bold verdicts, and prose/JSON reconciliation (#9, #10, #15, #16, #17)", () => {
    // #15: Non-JSON fenced block (```kotlin) before trailing ```json block must not corrupt fence pairing.
    const planMarkdownWithKotlin = [
        "# Implementation Plan",
        "",
        "Example API signature:",
        "```kotlin",
        "class Foo { fun bar(): Int = 1 }",
        "```",
        "",
        "```json",
        JSON.stringify({
            summary: "Implement Foo across common",
            items: [{
                id: "PBI-1",
                title: "Add Foo",
                repository: "common",
                description: "Add Foo.bar() implementation.",
                requirementIds: ["R1"],
                acceptanceCriteria: ["Foo.bar() returns 1"],
                dependsOn: [],
                files: ["Foo.kt"],
                tests: ["./gradlew :common:test"],
            }],
            blockingUnknowns: [],
        }),
        "```",
    ].join("\n");
    const parsedPlan = parsePlanOutput(planMarkdownWithKotlin, config(), ["R1"]);
    assert.equal(parsedPlan.items.length, 1);
    assert.equal(parsedPlan.items[0]!.id, "PBI-1");
    assert.match(parsedPlan.planMarkdown || "", /class Foo/);

    // #9: Both `pass` and `verdict` are evaluated; either non-passing value or unrecognized verdict fails closed.
    const passTrueVerdictRevise = parsePlanReviewOutput({ pass: true, verdict: "REVISE", summary: "Needs split", findings: [] });
    assert.equal(passTrueVerdictRevise.pass, false);
    assert.equal(passTrueVerdictRevise.verdict, "REVISE");

    const passFalseVerdictGo = parsePlanReviewOutput({ pass: false, verdict: "GO", summary: "Contradictory", findings: [] });
    assert.equal(passFalseVerdictGo.pass, false);
    assert.equal(passFalseVerdictGo.verdict, "REVISE");

    const passTrueUnrecognizedVerdict = parsePlanReviewOutput({ pass: true, verdict: "MAYBE", summary: "Ambiguous", findings: [] });
    assert.equal(passTrueUnrecognizedVerdict.pass, false);

    // #10: Markdown prose verdict/findings reconcile with trailing JSON and embedded reviewMarkdown.
    const proseReviseWithPassJson = parsePlanReviewOutput(
        "VERDICT: REVISE\n\n## Blocking Findings\n- PBI-1 omits R2 migration test.\n\n```json\n{\"pass\":true,\"findings\":[]}\n```",
    );
    assert.equal(proseReviseWithPassJson.pass, false);
    assert.ok(proseReviseWithPassJson.findings.some((f) => f.includes("R2 migration test")));

    const embeddedReviewMarkdownBlocker = parsePlanReviewOutput({
        pass: true,
        findings: [],
        reviewMarkdown: "VERDICT: REVISE\n\n## Blocking Findings\n- Missing dependency edge from B to A.",
    });
    assert.equal(embeddedReviewMarkdownBlocker.pass, false);
    assert.ok(embeddedReviewMarkdownBlocker.findings.some((f) => f.includes("Missing dependency edge")));

    // #16: Markdown review quoting an unrelated PBI JSON snippet (no review fields) falls through to Markdown verdict.
    const quotedPbiGo = parsePlanReviewOutput([
        "**Verdict:** GO",
        "",
        "Reviewed item payload:",
        "```json",
        JSON.stringify({ id: "PBI-1", repository: "common", files: ["Foo.kt"] }),
        "```",
        "",
        "All requirements are covered.",
    ].join("\n"));
    assert.equal(quotedPbiGo.pass, true);
    assert.equal(quotedPbiGo.verdict, "GO");

    const quotedPbiRevise = parsePlanReviewOutput([
        "**VERDICT:** REVISE",
        "",
        "Quoted snippet:",
        "```json",
        JSON.stringify({ id: "PBI-1", repository: "common" }),
        "```",
        "",
        "## Blocking Findings",
        "- Missing rollback handling.",
    ].join("\n"));
    assert.equal(quotedPbiRevise.pass, false);
    assert.ok(quotedPbiRevise.findings.some((f) => f.includes("Missing rollback handling")));

    // #17: Bold and heading Markdown verdict variants parse cleanly.
    assert.equal(parsePlanReviewOutput("**Verdict:** GO\n\nLooks ready.").pass, true);
    assert.equal(parsePlanReviewOutput("### **Verdict:** GO\n\nApproved.").pass, true);
    assert.equal(parsePlanReviewOutput("**VERDICT:** REVISE\n\n- Needs fix.").pass, false);
});

test("sourcePins skips optional reference repos with corrupt git metadata while preserving worker read fail-closed bounds (#18)", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    const app = new Application({ ...f.options, provider });
    try {
        initializeRepository(f.workspace);
        const brokenRef = path.join(f.workspace, "broken-optional-ref");
        mkdirSync(brokenRef, { recursive: true });
        // Corrupt `.git` file pointing to a non-existent gitdir makes `git rev-parse` fail.
        writeFileSync(path.join(brokenRef, ".git"), "gitdir: /nonexistent/corrupt/gitdir\n");
        writeFileSync(path.join(brokenRef, "Notes.md"), "unpinned ref content\n");

        const cfg = parseConfiguration({
            repositories: {
                common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev", account: "test", localPath: "." },
            },
            referenceRepositories: {
                oneauth: { provider: "github", hostname: "github.com", slug: "example/oneauth", baseBranch: "main", account: "test", localPath: "broken-optional-ref" },
            },
            boards: config().boards,
        });
        app.lifecycle.configure(cfg, actor);

        const pins = await sourcePins(app.lifecycle);
        const workspaceRoot = repositorySourceRoot(f.workspace, ".");
        const brokenRefRoot = repositorySourceRoot(f.workspace, "broken-optional-ref");
        assert.ok(pins[workspaceRoot], "Primary workspace repository must still be pinned");
        assert.equal(pins[brokenRefRoot], undefined, "Corrupt optional reference repo must be skipped rather than throwing");

        // Workers reading inside the primary repo succeed, while reading inside the skipped broken optional ref fails closed.
        const feature = app.execute({ kind: "create_feature", requestId: "src-18", input: requirements() }, actor);
        app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const execution = app.lifecycle.begin(feature.id, "design", actor, pins);
        await assert.doesNotReject(() => sourceReceipt(app.lifecycle, execution, path.join(f.workspace, "A.kt"), feature.id));
        await assert.rejects(
            () => sourceReceipt(app.lifecycle, execution, path.join(brokenRef, "Notes.md"), feature.id),
            (err: unknown) => err instanceof FactoryError && err.code === "source_repository_unpinned" && err.status === 409,
        );
    } finally {
        app.close();
        f.cleanup();
    }
});

test("unrunPlannedTests keeps mixed Gradle-and-manual verification entries in unrun while clearing pure Gradle commands (#19)", () => {
    const pureGradle = "./gradlew :common:testLocalDebugUnitTest";
    const proseGradle = "Tier 1 (common4j): Verify contract via ./gradlew :common4j:test (from common-java-root/).";
    const chainedGradle = "Run ./gradlew :common:testLocalDebugUnitTest and ./gradlew :common:lintLocalDebug";
    const mixedManual = "Run ./gradlew :common:testLocalDebugUnitTest and manually verify rollback on a device";
    const mixedSecondAction = "Run ./gradlew :common:testLocalDebugUnitTest and verify telemetry logs";
    const mixedSemicolon = "Run ./gradlew :common:testLocalDebugUnitTest; inspect dark mode UI";
    const disallowedTaskSuffix = "./gradlew :common:test :tools:installDist";
    const secondSentenceStaging = "Run ./gradlew :common:test. Verify rollback in staging.";
    const manualOnly = "Verify dark mode layout manually";
    const unrun = unrunPlannedTests([
        pureGradle, proseGradle, chainedGradle, mixedManual, mixedSecondAction,
        mixedSemicolon, disallowedTaskSuffix, secondSentenceStaging, manualOnly,
    ]);
    assert.deepEqual(unrun, [
        mixedManual, mixedSecondAction, mixedSemicolon, disallowedTaskSuffix, secondSentenceStaging, manualOnly,
    ]);
});

test("resolveCheckedFiles rejects in-repo symlink targeting outside file and supports valid zero-byte files", () => {
    const f = fixture();
    try {
        const outsideSecret = path.join(f.directory, "outside-secret.txt");
        writeFileSync(outsideSecret, "TOP_SECRET_OUTSIDE_DATA\n");
        const symlinkPath = path.join(f.workspace, "Leak.kt");
        let symlinkCreated = false;
        try {
            symlinkSync(outsideSecret, symlinkPath, "file");
            symlinkCreated = true;
        } catch {
            // Fall back to directory junction if file symlinks require elevation on Windows.
            const outsideDir = path.join(f.directory, "outside-dir");
            mkdirSync(outsideDir, { recursive: true });
            writeFileSync(path.join(outsideDir, "Leak.kt"), "TOP_SECRET_OUTSIDE_DATA\n");
            symlinkSync(outsideDir, path.join(f.workspace, "linked-outside"), "junction");
        }
        const escapingRel = symlinkCreated ? "Leak.kt" : "linked-outside/Leak.kt";
        assert.throws(
            () => resolveCheckedFiles([{ path: escapingRel, action: "write" }], f.workspace),
            (err: unknown) => err instanceof FactoryError && err.code === "invalid_implementation",
            "contentless disk fallback must reject symlinks/junctions resolving outside effectiveRepoRoot",
        );

        // Non-regular directory entry must also be rejected.
        mkdirSync(path.join(f.workspace, "dir-entry"), { recursive: true });
        assert.throws(
            () => resolveCheckedFiles([{ path: "dir-entry", action: "write" }], f.workspace),
            (err: unknown) => err instanceof FactoryError && err.code === "invalid_implementation",
        );

        // Valid zero-byte file ("") must pass parseCodeImplementation & resolveCheckedFiles without disk fallback.
        const zeroByteParsed = parseCodeImplementation({
            summary: "Add empty marker file",
            files: [{ path: "src/main/.keep", action: "write", content: "" }],
            testsAddedOrUpdated: [],
            blockingUnknowns: [],
        });
        assert.deepEqual(zeroByteParsed.files, [{ path: "src/main/.keep", action: "write", content: "" }]);

        // Non-string / undefined content must still fail parseCodeImplementation.
        assert.throws(
            () => parseCodeImplementation({
                summary: "Missing content",
                files: [{ path: "src/main/Missing.kt", action: "write" }],
                testsAddedOrUpdated: [],
                blockingUnknowns: [],
            }),
            (err: unknown) => err instanceof FactoryError && err.code === "invalid_implementation",
        );

        // Existing non-empty file on disk should still be overwritten with explicit "" (zero-byte) without disk fallback.
        const existingFile = path.join(f.workspace, "Marker.txt");
        writeFileSync(existingFile, "non-empty-before\n");
        const resolvedZero = resolveCheckedFiles([{ path: "Marker.txt", action: "write", content: "" }], f.workspace);
        assert.deepEqual(resolvedZero, [{ path: "Marker.txt", action: "write", content: "" }]);

        const backups = new Map<string, LocalBackup>();
        applyLocalFiles(f.workspace, resolvedZero, backups);
        assert.equal(readFileSync(existingFile, "utf8"), "");
        restoreLocalFiles(f.workspace, backups);
        assert.equal(readFileSync(existingFile, "utf8"), "non-empty-before\n");
    } finally { f.cleanup(); }
});

test("factoryObserver recovers from builder crash/interruption before apply and supports unchanged modify/delete merge conflict resolutions (#20, #21)", async () => {
    const f = fixture();
    const remote = path.join(f.directory, "remote.git");
    const git = (cwd: string, ...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }).trim();
    const provider = Object.assign(new FakeProvider(), {
        async prepareRepair(_repo: RepositoryTarget, input: RepairPublicationInput) {
            return git(path.resolve(f.workspace, input.localPath), "-c", "user.name=Factory Test", "-c", "user.email=factory@example.invalid",
                "commit-tree", input.source.tree, "-p", input.expectedHead, ...(input.mergeParent ? ["-p", input.mergeParent] : []), "-m", input.summary);
        },
        async publishRepair(_cfg: Configuration, item: PlannedItem, _wi: WorkItem, marker: string, original: LocalPublicationBinding,
            input: RepairPublicationInput, head: string, beforeSend: () => Promise<void>) {
            await beforeSend();
            const root = path.resolve(f.workspace, input.localPath);
            git(root, "push", remote, `${head}:refs/heads/${original.branch}`);
            provider.prs.get(item.id)!.head = head;
            const result = { ...object(provider.dispatches.get(marker) || { branch: original.branch }, "Original receipt"), headSha: head };
            provider.dispatches.set(marker, result);
            return result;
        },
    });
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        initializeRepository(f.workspace, "class A { fun v() = 1 }\n");
        writeFileSync(path.join(f.workspace, ".git", "info", "exclude"), ".software-factory-repairs/\n");
        git(f.workspace, "init", "--bare", "--quiet", remote);
        git(f.workspace, "remote", "add", "origin", remote);
        git(f.workspace, "push", "--quiet", "origin", "HEAD:refs/heads/dev");

        // Create a PR branch that modifies A.kt, while origin/dev deletes A.kt (a modify/delete merge conflict where keeping A.kt unchanged is valid!).
        const defaultBranch = git(f.workspace, "rev-parse", "--abbrev-ref", "HEAD");
        const prBranch = "factory/conflict-test";
        git(f.workspace, "checkout", "--quiet", "-b", prBranch);
        writeFileSync(path.join(f.workspace, "A.kt"), "class A { fun v() = 2 }\n");
        git(f.workspace, "add", "A.kt");
        git(f.workspace, "-c", "user.name=Factory Test", "-c", "user.email=factory@example.invalid", "commit", "--quiet", "-m", "PR edit A.kt");
        const prHead = git(f.workspace, "rev-parse", "HEAD");
        git(f.workspace, "push", "--quiet", "origin", `${prHead}:refs/heads/${prBranch}`);

        git(f.workspace, "checkout", "--quiet", defaultBranch);
        git(f.workspace, "rm", "--quiet", "A.kt");
        git(f.workspace, "-c", "user.name=Factory Test", "-c", "user.email=factory@example.invalid", "commit", "--quiet", "-m", "Base deletes A.kt");
        git(f.workspace, "push", "--quiet", "origin", "HEAD:refs/heads/dev");

        const { feature } = await approvedDispatchWave(app, "local", { ...plan(), items: [plan().items[0]!] });
        const item = plan().items[0]!;
        const delivery = { mode: "local" as const, maxReviewRounds: 3 };
        const grant = app.lifecycle.requireDispatchDecision(feature.id, delivery);
        const state = app.lifecycle.store.state(feature.id);
        const planId = state.artifacts.findLast((a) => a.kind === "plan")!.id;
        const configurationId = app.lifecycle.store.configuration()!.id;
        const workItem: WorkItem = { key: item.id, adoId: 101, url: "https://dev.azure.com/example/Engineering/_workitems/edit/101", title: item.title, repository: "common", status: "Active" };
        const pr: PullRequest = {
            key: item.id, repository: "common", url: "https://github.com/example/common/pull/10",
            number: 10, title: item.title, status: "open", baseBranch: "dev", head: prHead, checks: "passing", workItemIds: [101],
        };
        provider.prs.set(item.id, pr);
        const prTree = git(f.workspace, "rev-parse", `${prHead}^{tree}`);
        const pubKey = hash({ itemId: item.id, kind: "dispatch" });
        const marker = `software-factory-${pubKey}`;
        const pubReceipt = jsonValue({
            provider: "github",
            mode: "local",
            marker,
            branch: prBranch,
            headSha: prHead,
            prNumber: 10,
            url: pr.url,
        });
        provider.dispatches.set(marker, pubReceipt);
        const publication: Operation = {
            key: pubKey,
            kind: "dispatch",
            dispatchMode: "local",
            itemId: item.id,
            planId,
            configurationId,
            approvalId: grant.decision.id,
            claimId: randomUUID(),
            status: "completed",
            receipt: pubReceipt,
            error: null,
            updatedAt: new Date().toISOString(),
            publicationBinding: {
                branch: prBranch,
                headSha: prHead,
                source: { head: prHead, indexTree: prTree, tree: prTree, base: "dev" },
                target: {
                    provider: "github",
                    hostname: "github.com",
                    slug: "example/common",
                    baseBranch: "dev",
                    publisherId: "1",
                    publisherAccount: "test-account",
                },
            },
        };
        app.lifecycle.store.change(feature.id, (s) => { s.operations.push(publication); });

        const execution = app.lifecycle.begin(feature.id, "monitor", actor, {}, {}, undefined, undefined, delivery);
        const h = harness(app, execution);
        const readerSession = {
            sessionId: execution.sessionId,
            rpc: {
                tools: {
                    initializeAndValidate: async () => ({ toolNames: [] }),
                    getCurrentMetadata: async () => ({ tools: ["view", "glob", "grep"].map((name) => ({ name, description: "fixture" })) }),
                    execute: async () => "fixture",
                },
            },
        };
        const writerTools = createReaderTools(() => app, () => readerSession);
        const writeTool = writerTools.find((t) => t.name === "software_factory_write_file")!;

        let builderAttempt = 0;
        h.context.agent = async (_prompt, options) => {
            const label = options?.label || "";
            if (label.startsWith("Tactical repair")) {
                builderAttempt++;
                const scope = activeCoderScope(feature.id, execution.id)!;
                if (builderAttempt === 1) {
                    // #20 part A: builder writes partial edits to disk, then throws in-process before apply().
                    await writeTool.handler({ featureId: feature.id, executionId: execution.id, writeToken: scope.writeToken, path: "PartialCrash.kt", content: "broken\n" });
                    throw new Error("Simulated mid-builder crash");
                }
                // #21: keep A.kt unchanged from the prepared merge tree (modify/delete conflict) and explicitly confirm it in resolvedConflicts.
                return JSON.stringify({
                    verdict: "pass",
                    summary: "Resolved modify/delete conflict by keeping A.kt from the PR branch.",
                    resolvedConflicts: ["A.kt"],
                });
            }
            if (label.startsWith("Verify tactical repair")) {
                return "**Verdict:** GO\n\nVerified modify/delete resolution keeps A.kt cleanly.";
            }
            return "VERDICT: GO";
        };

        const managed = await factoryObserver({
            factory: app.lifecycle,
            featureId: feature.id,
            executionId: execution.id,
            publication,
            item,
            workItem,
            ctx: h.context,
            agent: h.context.agent,
            assertCurrent: async () => { h.context.signal?.throwIfAborted(); },
        });

        const conflictArgs = { iteration: 0, snapshot: { headRefOid: prHead }, observation: { repairKind: "merge-conflict" } };

        // #20 part A: prepare -> builder crashes after partial write -> worktree is restored cleanly!
        const repairRoot = await managed.repairHost.prepare(conflictArgs);
        assert.ok(repairRoot);
        await assert.rejects(
            () => managed.agent("Fix conflict", { label: "Tactical repair 1", agent: "code-builder" }),
            /Simulated mid-builder crash/,
        );
        assert.equal(existsSync(path.join(repairRoot, "PartialCrash.kt")), false, "In-process builder crash must clean partial edits");

        // #20 part B: simulate hard process kill mid-builder (`builderInFlight: true` persisted with dirty file on disk),
        // then verify prepare() on resume resets cleanly instead of failing with repair_source_changed!
        writeFileSync(path.join(repairRoot, "OrphanCrashEdit.kt"), "leftover from SIGKILL\n");
        app.lifecycle.store.change(feature.id, (s) => {
            const repairOp = s.operations.find((o) => o.kind === "repair")!;
            repairOp.repair!.builderInFlight = true;
        });

        const resumedRoot = await managed.repairHost.prepare(conflictArgs);
        assert.equal(resumedRoot, repairRoot);
        assert.equal(existsSync(path.join(repairRoot, "OrphanCrashEdit.kt")), false, "Resumed prepare() must clean interrupted builder edits");

        // Genuine external tampering when builderInFlight is false MUST still throw repair_source_changed.
        writeFileSync(path.join(repairRoot, "ExternalTamper.kt"), "tampered\n");
        await assert.rejects(
            () => managed.repairHost.prepare(conflictArgs),
            (err: unknown) => err instanceof FactoryError && err.code === "repair_source_changed",
        );
        git(repairRoot, "clean", "-fd", "--quiet");

        // #21: run builder (returns resolvedConflicts: ["A.kt"] with zero byte diff vs prepared merge tree) and verify apply() succeeds!
        const builderOut = await managed.agent("Fix modify/delete conflict", { label: "Tactical repair 1", agent: "code-builder" });
        const parsedBuilder = JSON.parse(String(builderOut));
        await assert.doesNotReject(() => managed.repairHost.apply({
            iteration: 0,
            repairResult: parsedBuilder,
        }));

        // Also verify that WITHOUT acknowledging A.kt (empty resolvedConflicts and no file diff), apply() rejects with merge_conflicts_unresolved.
        const secondOpRoot = await managed.repairHost.prepare({ iteration: 1, snapshot: { headRefOid: prHead }, observation: { repairKind: "merge-conflict" } });
        assert.ok(secondOpRoot);
        await assert.rejects(
            () => managed.repairHost.apply({
                iteration: 1,
                repairResult: { verdict: "pass", summary: "Forgot to acknowledge conflict" },
            }),
            (err: unknown) => err instanceof FactoryError && err.code === "merge_conflicts_unresolved",
        );
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("monitorRun reuses verified local Stage 5 review receipts across waves with zero duplicate validation agents or diff calls", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    let diffCalls = 0;
    const baseDiff = provider.diff.bind(provider);
    provider.diff = async () => { diffCalls++; return baseDiff(); };
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        initializeRepository(f.workspace);
        const twoWavePlan: Plan = {
            summary: "Implement A then C.",
            items: [
                plan().items[0]!,
                { ...plan().items[2]!, dependsOn: ["A"] },
            ],
            blockingUnknowns: [],
        };
        const { feature } = await approvedDispatchWave(app, "local", twoWavePlan);

        const runLocalWave = async (itemId: "A" | "C", file: string, content: string, evidence: string) => {
            const implExec = app.lifecycle.begin(feature.id, "implement", actor);
            const h = harness(app, implExec);
            const baseAgent = h.context.agent;
            h.context.agent = async (prompt, options) => {
                const label = options?.label || "";
                if (label === `Factory:coder:${itemId}:round-1`) {
                    return {
                        summary: `Implement ${itemId}.`,
                        files: [{ path: file, action: "write", content }],
                        testsAddedOrUpdated: [`${itemId} compatibility test`],
                        blockingUnknowns: [],
                    };
                }
                if (label === `Factory:code-reviewer:${itemId}:round-1`) {
                    return {
                        pass: true,
                        summary: `Verified ${itemId} in Stage 5.`,
                        criteria: [{ criterion: `${itemId} preserves the response contract.`, status: "addressed", evidence }],
                        findings: [],
                    };
                }
                return baseAgent(prompt, options);
            };
            useCodeFeatureFixtures(h);
            const res = object(await finished(app, feature.id, implExec, () => implementRun(h.context, { provider })), `Wave ${itemId}`);
            assert.equal(res.outcome, "implementation_reviewed");
        };

        // Wave 1: publish A, merge A, and run Wave 1 monitor (reusing Stage 5 receipt for A) so Wave 2 (C) becomes eligible.
        await runLocalWave("A", "A.kt", "class A { fun call() = 1 }\n", "Stage 5 verified A.kt");
        provider.prs.get("A")!.status = "merged";
        diffCalls = 0;
        const wave1Monitor = app.lifecycle.begin(feature.id, "monitor", actor);
        const w1h = harness(app, wave1Monitor);
        await finished(app, feature.id, wave1Monitor, () => monitorRun(w1h.context, { provider }));
        assert.equal(w1h.labels.filter((label) => label.includes(":validate:")).length, 0, "Wave 1 monitor must reuse Stage 5 receipt for merged A");
        assert.equal(diffCalls, 0);

        approve(app, feature.id, "dispatch");

        // Wave 2: publish C (produces a second implementation artifact containing only C).
        await runLocalWave("C", "C.kt", "class C { fun call() = 2 }\n", "Stage 5 verified C.kt");

        // Clear the intermediate Wave 1 monitor artifact so Stage 6 must resolve A from Wave 1 and C from Wave 2 via Stage 5 artifacts.
        app.lifecycle.store.change(feature.id, (state) => {
            state.artifacts = state.artifacts.filter((a) => a.kind !== "monitor");
        });

        diffCalls = 0;
        const monitorExec = app.lifecycle.begin(feature.id, "monitor", actor);
        const mh = harness(app, monitorExec);
        const monitorResult = object(await finished(app, feature.id, monitorExec, () => monitorRun(mh.context, { provider })), "Monitor result");
        assert.equal(monitorResult.outcome, "observed");
        assert.equal(mh.labels.filter((label) => label.includes(":validate:")).length, 0, "Stage 6 monitor must reuse verified Stage 5 receipts without running Factory:validate");
        assert.equal(diffCalls, 0, "Stage 6 monitor must not fetch PR diffs for reused Stage 5 heads");

        const savedMonitor = app.lifecycle.monitor(feature.id)!;
        assert.deepEqual(savedMonitor.validation, [
            { itemId: "A", criterion: "A preserves the response contract.", status: "addressed", evidence: "Stage 5 verified A.kt" },
            { itemId: "C", criterion: "C preserves the response contract.", status: "addressed", evidence: "Stage 5 verified C.kt" },
        ]);
        assert.deepEqual(savedMonitor.reviews, [
            { itemId: "A", head: provider.prs.get("A")!.head, round: 1, maxRounds: 3, pass: true, status: "approved", findings: [], suggestedFeedback: null },
            { itemId: "C", head: provider.prs.get("C")!.head, round: 1, maxRounds: 3, pass: true, status: "approved", findings: [], suggestedFeedback: null },
        ]);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("monitorRun does not reuse pre-repair Stage 5 acceptance-criteria evidence after observer tactical repair advances the PR head", async () => {
    const f = fixture();
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    const git = (cwd: string, ...args: string[]) => execFileSync("git", args, { cwd, encoding: "utf8", stdio: ["pipe", "pipe", "pipe"] }).trim();
    const remote = path.join(f.directory, "origin.git");
    let diffCalls = 0;
    const provider = Object.assign(new FakeProvider(), {
        repairs: 0,
        async prepareRepair(_repo: RepositoryTarget, input: RepairPublicationInput) {
            return git(path.resolve(f.workspace, input.localPath), "-c", "user.name=Factory Test", "-c", "user.email=factory@example.invalid",
                "commit-tree", input.source.tree, "-p", input.expectedHead, "-m", input.summary);
        },
        async publishRepair(_cfg: Configuration, item: PlannedItem, _wi: WorkItem, marker: string, original: LocalPublicationBinding,
            input: RepairPublicationInput, head: string, beforeSend: () => Promise<void>) {
            await beforeSend();
            const root = path.resolve(f.workspace, input.localPath);
            git(root, "push", remote, `${head}:refs/heads/${original.branch}`);
            this.repairs++;
            provider.prs.get(item.id)!.head = head;
            provider.prs.get(item.id)!.checks = "passing";
            const result = { ...object(provider.dispatches.get(marker), "Original receipt"), headSha: head };
            provider.dispatches.set(marker, result);
            return result;
        },
    });
    const baseDiff = provider.diff.bind(provider);
    provider.diff = async () => { diffCalls++; return baseDiff(); };
    const app = new Application({ ...f.options, provider });
    try {
        initializeRepository(f.workspace);
        writeFileSync(path.join(f.workspace, ".git", "info", "exclude"), ".software-factory-repairs/\n");
        git(f.workspace, "init", "--bare", "--quiet", remote);
        git(f.workspace, "remote", "add", "origin", remote);
        git(f.workspace, "push", "--quiet", "origin", "HEAD:refs/heads/dev");
        const { feature } = await approvedDispatchWave(app, "local", { ...plan(), items: [plan().items[0]!] });
        const initialPrepare = provider.prepareLocalPublication.bind(provider);
        provider.prepareLocalPublication = async (...args) => {
            const result = await initialPrepare(...args);
            return {
                ...result,
                headSha: git(f.workspace, "-c", "user.name=Factory Test", "-c", "user.email=factory@example.invalid",
                    "commit-tree", result.source.tree, "-p", result.source.head, "-m", "Initial reviewed implementation"),
            };
        };
        const initialPublish = provider.publishLocal.bind(provider);
        provider.publishLocal = async (...args) => {
            const receipt = await initialPublish(...args);
            git(f.workspace, "push", "--quiet", "origin", `${receipt.headSha}:refs/heads/${receipt.branch}`);
            provider.prs.get("A")!.checks = "failing";
            return receipt;
        };

        const implExec = app.lifecycle.begin(feature.id, "implement", actor);
        const ih = harness(app, implExec);
        ih.context.agent = async (_prompt, options) => {
            const label = options?.label || "";
            if (label === "Factory:coder:A:round-1") {
                return {
                    summary: "Implement A",
                    files: [{ path: "A.kt", action: "write", content: "class A { fun call() = 1 }\n" }],
                    testsAddedOrUpdated: ["A compatibility test"],
                    blockingUnknowns: [],
                };
            }
            if (label === "Factory:code-reviewer:A:round-1") {
                return {
                    pass: true, summary: "Contract retained.", findings: [],
                    criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "Stage 5 A.kt verified." }],
                };
            }
            if (label.startsWith("Observe PR")) {
                return {
                    verdict: "repair", repairKind: "ci-failure", summary: "Fix compile error.",
                    actionableFindings: ["Fix A.kt"], evidence: ["compileKotlin failed"],
                };
            }
            if (label.startsWith("Tactical repair")) {
                return {
                    verdict: "pass", summary: "Fix A.kt compile error", evidence: ["Fixed A.kt"],
                    files: [{ path: "A.kt", action: "write", content: "class A { fun call() = 2 }\n" }],
                };
            }
            if (label.startsWith("Verify tactical repair")) {
                return { verdict: "pass", summary: "Repair verified.", evidence: ["A.kt diff"], findings: [] };
            }
            throw new Error(`Unexpected agent ${label}`);
        };
        useCodeFeatureFixtures(ih);
        const implResult = object(await finished(app, feature.id, implExec, () => implementRun(ih.context, {
            provider,
            observerSnapshot: async (): Promise<Json> => {
                const pr = provider.prs.get("A")!;
                const pub = app.lifecycle.store.state(feature.id).operations.find((entry) => entry.kind === "dispatch")!;
                return {
                    number: pr.number, url: pr.url, state: "OPEN", title: pr.title, headRefOid: pr.head,
                    body: provider.prBodies.get(pr.number) || "Human-authored PR description.",
                    headRefName: pub.publicationBinding!.branch, baseRefName: "dev",
                    mergeStateStatus: "CLEAN", reviewThreadsComplete: true, unresolvedReviewThreadCount: 0, inlineReviewComments: [],
                    statusCheckRollup: [{ name: "compileKotlin", state: pr.checks === "passing" ? "SUCCESS" : "FAILURE" }],
                    prBuilds: pr.checks === "failing" ? [{ id: 1, status: "completed", result: "failed", sourceVersion: pr.head,
                        failedTasks: [{ name: "compileKotlin", issues: ["A.kt:1 error"], excerpt: ["e: A.kt:1 error"] }] }] : [],
                };
            },
        })), "Implement with tactical repair");
        assert.equal(implResult.outcome, "implementation_reviewed");
        assert.equal(provider.repairs, 1);

        const dispatchOp = app.lifecycle.store.state(feature.id).operations.find((op) => op.kind === "dispatch")!;
        const repairedHead = provider.prs.get("A")!.head;
        assert.notEqual(repairedHead, dispatchOp.publicationBinding!.headSha, "repair must advance PR head to H2");

        // Even with a passing tactical repair review, observer repairs do not re-attest every acceptance criterion,
        // so Stage 6 must run fresh Factory:validate against the repaired commit H2.
        diffCalls = 0;
        const m1 = app.lifecycle.begin(feature.id, "monitor", actor);
        const mh1 = harness(app, m1);
        await finished(app, feature.id, m1, () => monitorRun(mh1.context, { provider }));
        assert.equal(mh1.labels.filter((l) => l.includes(`:validate:A:${repairedHead}`)).length, 1);
        assert.equal(diffCalls, 1);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("monitorRun invalidates Stage 5 reuse when an external unreviewed commit advances the PR head", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    let diffCalls = 0;
    const baseDiff = provider.diff.bind(provider);
    provider.diff = async () => { diffCalls++; return baseDiff(); };
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        initializeRepository(f.workspace);
        const { feature } = await approvedDispatchWave(app, "local", { ...plan(), items: [plan().items[0]!] });
        const implExec = app.lifecycle.begin(feature.id, "implement", actor);
        const ih = harness(app, implExec);
        const baseAgent = ih.context.agent;
        ih.context.agent = async (prompt, options) => {
            const label = options?.label || "";
            if (label === "Factory:coder:A:round-1") {
                return {
                    summary: "Implement A.",
                    files: [{ path: "A.kt", action: "write", content: "class A { fun call() = 1 }\n" }],
                    testsAddedOrUpdated: ["A compatibility test"],
                    blockingUnknowns: [],
                };
            }
            if (label === "Factory:code-reviewer:A:round-1") {
                return {
                    pass: true, summary: "Verified A.", findings: [],
                    criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "Stage 5 verified A.kt" }],
                };
            }
            return baseAgent(prompt, options);
        };
        useCodeFeatureFixtures(ih);
        await finished(app, feature.id, implExec, () => implementRun(ih.context, { provider }));

        // Simulate an external unreviewed commit pushed to the PR branch.
        const externalHead = "e".repeat(40);
        provider.prs.get("A")!.head = externalHead;

        diffCalls = 0;
        const monitorExec = app.lifecycle.begin(feature.id, "monitor", actor);
        const mh = harness(app, monitorExec);
        await finished(app, feature.id, monitorExec, () => monitorRun(mh.context, { provider }));
        assert.equal(mh.labels.filter((l) => l.includes(`:validate:A:${externalHead}`)).length, 1);
        assert.equal(diffCalls, 1);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("monitorRun invalidates Stage 5 reuse on PR/work-item/scope mismatches, closed PRs, and malformed Stage 5 artifacts", async () => {
    const scenarios = [
        "different-pr",
        "changed-config",
        "changed-plan",
        "changed-revision",
        "missing-work-item",
        "closed-pr",
        "corrupt-artifact",
    ] as const;

    for (const scenario of scenarios) {
        const f = fixture();
        const provider = new FakeProvider();
        let diffCalls = 0;
        const baseDiff = provider.diff.bind(provider);
        provider.diff = async () => { diffCalls++; return baseDiff(); };
        const app = new Application({ ...f.options, provider });
        const oldHome = process.env.SOFTWARE_FACTORY_HOME;
        const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
        process.env.SOFTWARE_FACTORY_HOME = f.directory;
        process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
        try {
            initializeRepository(f.workspace);
            const { feature } = await approvedDispatchWave(app, "local", { ...plan(), items: [plan().items[0]!] });
            const implExec = app.lifecycle.begin(feature.id, "implement", actor);
            const ih = harness(app, implExec);
            const baseAgent = ih.context.agent;
            ih.context.agent = async (prompt, options) => {
                const label = options?.label || "";
                if (label === "Factory:coder:A:round-1") {
                    return {
                        summary: "Implement A.",
                        files: [{ path: "A.kt", action: "write", content: "class A { fun call() = 1 }\n" }],
                        testsAddedOrUpdated: ["A compatibility test"],
                        blockingUnknowns: [],
                    };
                }
                if (label === "Factory:code-reviewer:A:round-1") {
                    return {
                        pass: true, summary: "Verified A.", findings: [],
                        criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "Stage 5 verified A.kt" }],
                    };
                }
                return baseAgent(prompt, options);
            };
            useCodeFeatureFixtures(ih);
            await finished(app, feature.id, implExec, () => implementRun(ih.context, { provider }));

            if (scenario === "different-pr") {
                const pr = provider.prs.get("A")!;
                provider.prs.set("A", { ...pr, number: pr.number + 50, url: `${pr.url}50` });
            } else if (scenario === "changed-config") {
                app.lifecycle.configure({
                    ...config(),
                    boards: { ...config().boards, assignee: "other@example.com" },
                    delivery: { mode: "local", maxReviewRounds: 3 },
                }, actor);
            } else if (scenario === "changed-plan") {
                app.lifecycle.store.change(feature.id, (state) => {
                    const impl = state.artifacts.findLast((a) => a.kind === "implementation")!;
                    impl.parentId = "other-plan-id";
                });
            } else if (scenario === "changed-revision") {
                app.lifecycle.store.change(feature.id, (state) => {
                    const impl = state.artifacts.findLast((a) => a.kind === "implementation")!;
                    impl.requirementsRevision = "older-revision";
                });
            } else if (scenario === "missing-work-item") {
                const baseInspect = provider.inspectWorkItem.bind(provider);
                provider.inspectWorkItem = async (cfg, wi) => ({ ...(await baseInspect(cfg, wi)), adoId: 999999 });
            } else if (scenario === "closed-pr") {
                provider.prs.get("A")!.status = "closed";
            } else if (scenario === "corrupt-artifact") {
                app.lifecycle.store.change(feature.id, (state) => {
                    const impl = state.artifacts.findLast((a) => a.kind === "implementation")!;
                    impl.content = { items: [{ itemId: "A", mode: "local", status: "published", receipt: "not-an-object", reviewHistory: "corrupt" }] };
                });
            }

            diffCalls = 0;
            const monitorExec = app.lifecycle.begin(feature.id, "monitor", actor);
            const mh = harness(app, monitorExec);
            await finished(app, feature.id, monitorExec, () => monitorRun(mh.context, { provider }));
            assert.equal(mh.labels.filter((l) => l.includes(":validate:A:")).length, 1, `scenario ${scenario} must not reuse Stage 5 validation`);
            assert.equal(diffCalls, 1, `scenario ${scenario} must fetch diff for fresh validation`);
        } finally {
            if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
            if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
            app.close(); f.cleanup();
        }
    }
});

test("monitorRun reuses verified remote Stage 5 review_passed receipt and invalidates when remote head advances", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    let diffCalls = 0;
    const baseDiff = provider.diff.bind(provider);
    provider.diff = async () => { diffCalls++; return baseDiff(); };
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        const { feature } = await approvedDispatchWave(app, "remote", { ...plan(), items: [plan().items[0]!] });
        const implExec = app.lifecycle.begin(feature.id, "implement", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
        const ih = harness(app, implExec);
        ih.context.agent = async (_prompt, options) => {
            const label = options?.label || "";
            if (label === "Factory:code-reviewer:A:round-1") {
                return {
                    pass: true, summary: "Verified remote PR A.", findings: [],
                    criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "Stage 5 remote diff verified A.kt" }],
                };
            }
            throw new Error(`Unexpected agent ${label}`);
        };
        const implResult = object(await finished(app, feature.id, implExec, () => implementRun(ih.context, { provider })), "Remote implement");
        assert.equal(implResult.outcome, "implementation_reviewed");

        // 1) Same remote prNumber + head reuses Stage 5 review_passed with 0 Factory:validate calls.
        diffCalls = 0;
        const m1 = app.lifecycle.begin(feature.id, "monitor", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
        const mh1 = harness(app, m1);
        await finished(app, feature.id, m1, () => monitorRun(mh1.context, { provider }));
        assert.equal(mh1.labels.filter((l) => l.includes(":validate:")).length, 0);
        assert.equal(diffCalls, 0);
        const savedMonitor = app.lifecycle.monitor(feature.id)!;
        assert.deepEqual(savedMonitor.validation, [
            { itemId: "A", criterion: "A preserves the response contract.", status: "addressed", evidence: "Stage 5 remote diff verified A.kt" },
        ]);
        assert.deepEqual(savedMonitor.reviews, [
            { itemId: "A", head: "sha-A", round: 1, maxRounds: 3, pass: true, status: "approved", findings: [], suggestedFeedback: null },
        ]);

        // 2) Advancing remote head invalidates reuse and runs fresh Factory:validate.
        provider.prs.get("A")!.head = "sha-A-v2";
        diffCalls = 0;
        const m2 = app.lifecycle.begin(feature.id, "monitor", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
        const mh2 = harness(app, m2);
        await finished(app, feature.id, m2, () => monitorRun(mh2.context, { provider }));
        assert.equal(mh2.labels.filter((l) => l.includes(":validate:A:sha-A-v2")).length, 1);
        assert.equal(diffCalls, 1);
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("monitorRun does not overwrite a prior Stage 6 failing review with an older passing Stage 5 receipt for the same PR head", async () => {
    for (const reviewStatus of ["changes_requested", "max_rounds_exceeded"] as const) {
        const f = fixture();
        const provider = new FakeProvider();
        let diffCalls = 0;
        const baseDiff = provider.diff.bind(provider);
        provider.diff = async () => { diffCalls++; return baseDiff(); };
        const app = new Application({ ...f.options, provider });
        const oldHome = process.env.SOFTWARE_FACTORY_HOME;
        const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
        process.env.SOFTWARE_FACTORY_HOME = f.directory;
        process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
        try {
            const { feature } = await approvedDispatchWave(app, "remote", { ...plan(), items: [plan().items[0]!] });
            const implExec = app.lifecycle.begin(feature.id, "implement", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const ih = harness(app, implExec);
            ih.context.agent = async (_prompt, options) => {
                if (options?.label === "Factory:code-reviewer:A:round-1") {
                    return {
                        pass: true, summary: "Verified remote PR A.", findings: [],
                        criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "Stage 5 verified A.kt" }],
                    };
                }
                throw new Error(`Unexpected agent ${options?.label}`);
            };
            await finished(app, feature.id, implExec, () => implementRun(ih.context, { provider }));

            const planArtifact = app.lifecycle.plan(feature.id).artifact;
            const livePr = provider.prs.get("A")!;
            const liveWi = [...provider.items.values()].find((entry) => entry.key === "A")!;
            const failingFinding = {
                id: "F-1",
                severity: "major" as const,
                category: "correctness" as const,
                file: "A.kt",
                location: "line 1",
                evidence: "Stage 6 found regression.",
                requiredChange: "Fix regression in A.kt.",
            };
            app.lifecycle.store.artifact(feature.id, "monitor", feature.current.id, {
                observedAt: new Date().toISOString(),
                items: [{ ...liveWi, status: "Active" }],
                prs: [{ ...livePr }],
                validation: [{ itemId: "A", criterion: "A preserves the response contract.", status: "addressed", evidence: "Checked A.kt." }],
                reviews: [{
                    itemId: "A",
                    head: livePr.head,
                    round: reviewStatus === "max_rounds_exceeded" ? 3 : 1,
                    maxRounds: 3,
                    pass: false,
                    status: reviewStatus,
                    findings: [failingFinding],
                    suggestedFeedback: reviewStatus === "changes_requested" ? "Fix F-1" : null,
                }],
                errors: reviewStatus === "max_rounds_exceeded" ? ["A: Independent code review still has unresolved findings after 3/3 rounds."] : [],
                delivered: false,
            }, planArtifact.id);

            diffCalls = 0;
            const monitorExec = app.lifecycle.begin(feature.id, "monitor", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const mh = harness(app, monitorExec);
            await finished(app, feature.id, monitorExec, () => monitorRun(mh.context, { provider }));
            assert.equal(mh.labels.filter((l) => l.includes(`:validate:A:${livePr.head}`)).length, 1,
                `prior Stage 6 ${reviewStatus} failure must trigger fresh Factory:validate instead of reusing Stage 5`);
            assert.equal(diffCalls, 1);

            // Once a new reviewed Stage 5 head H2 is pushed, reuse works again for H2 despite the old H1 Stage 6 failure.
            const newHead = "sha-A-h2";
            provider.prs.get("A")!.head = newHead;
            app.lifecycle.store.artifact(feature.id, "monitor", feature.current.id, {
                observedAt: new Date().toISOString(),
                items: [{ ...liveWi, status: "Active" }],
                prs: [{ ...livePr, head: "sha-A" }],
                validation: [{ itemId: "A", criterion: "A preserves the response contract.", status: "partial", evidence: "Incomplete on H1." }],
                reviews: [{
                    itemId: "A",
                    head: "sha-A",
                    round: 1,
                    maxRounds: 3,
                    pass: false,
                    status: reviewStatus,
                    findings: [failingFinding],
                    suggestedFeedback: null,
                }],
                errors: [],
                delivered: false,
            }, planArtifact.id);
            const implExec2 = app.lifecycle.begin(feature.id, "implement", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const ih2 = harness(app, implExec2);
            ih2.context.agent = async (_prompt, options) => {
                if (options?.label?.startsWith("Factory:code-reviewer:A:round-")) {
                    return {
                        pass: true, summary: "Verified remote PR A on H2.", findings: [],
                        criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "Stage 5 verified H2 A.kt" }],
                    };
                }
                throw new Error(`Unexpected agent ${options?.label}`);
            };
            await finished(app, feature.id, implExec2, () => implementRun(ih2.context, { provider }));

            diffCalls = 0;
            const monitorExec2 = app.lifecycle.begin(feature.id, "monitor", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const mh2 = harness(app, monitorExec2);
            await finished(app, feature.id, monitorExec2, () => monitorRun(mh2.context, { provider }));
            assert.equal(mh2.labels.filter((l) => l.includes(":validate:")).length, 0,
                "new verified Stage 5 head H2 should still reuse Stage 5 after an older Stage 6 failure on H1");
            assert.equal(diffCalls, 0);
            assert.equal(app.lifecycle.monitor(feature.id)!.reviews?.[0]?.head, newHead);
        } finally {
            if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
            if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
            app.close(); f.cleanup();
        }
    }
});

test("monitorRun does not reuse Stage 5 receipt when prior Stage 6 monitor recorded an unaddressed criterion for the same PR", async () => {
    for (const status of ["partial", "missing", "unknown"] as const) {
        const f = fixture();
        const provider = new FakeProvider();
        let diffCalls = 0;
        const baseDiff = provider.diff.bind(provider);
        provider.diff = async () => { diffCalls++; return baseDiff(); };
        const app = new Application({ ...f.options, provider });
        const oldHome = process.env.SOFTWARE_FACTORY_HOME;
        const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
        process.env.SOFTWARE_FACTORY_HOME = f.directory;
        process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
        try {
            const { feature } = await approvedDispatchWave(app, "remote", { ...plan(), items: [plan().items[0]!] });
            const implExec = app.lifecycle.begin(feature.id, "implement", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const ih = harness(app, implExec);
            ih.context.agent = async (_prompt, options) => {
                if (options?.label === "Factory:code-reviewer:A:round-1") {
                    return {
                        pass: true, summary: "Verified remote PR A.", findings: [],
                        criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "Stage 5 verified A.kt" }],
                    };
                }
                throw new Error(`Unexpected agent ${options?.label}`);
            };
            await finished(app, feature.id, implExec, () => implementRun(ih.context, { provider }));

            const planArtifact = app.lifecycle.plan(feature.id).artifact;
            const livePr = provider.prs.get("A")!;
            const liveWi = [...provider.items.values()].find((entry) => entry.key === "A")!;
            app.lifecycle.store.artifact(feature.id, "monitor", feature.current.id, {
                observedAt: new Date().toISOString(),
                items: [{ ...liveWi, status: "Active" }],
                prs: [{ ...livePr }],
                validation: [{ itemId: "A", criterion: "A preserves the response contract.", status, evidence: `Stage 6 marked criterion ${status}.` }],
                errors: [],
                delivered: false,
            }, planArtifact.id);

            diffCalls = 0;
            const monitorExec = app.lifecycle.begin(feature.id, "monitor", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const mh = harness(app, monitorExec);
            await finished(app, feature.id, monitorExec, () => monitorRun(mh.context, { provider }));
            assert.equal(mh.labels.filter((l) => l.includes(`:validate:A:${livePr.head}`)).length, 1,
                `prior Stage 6 unaddressed criterion (${status}) must trigger fresh Factory:validate instead of reusing Stage 5`);
            assert.equal(diffCalls, 1);
        } finally {
            if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
            if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
            app.close(); f.cleanup();
        }
    }
});

test("monitorRun rejects local Stage 5 reuse when dispatch.receipt mismatches live PR or stored review omits findings array", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    let diffCalls = 0;
    const baseDiff = provider.diff.bind(provider);
    provider.diff = async () => { diffCalls++; return baseDiff(); };
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        initializeRepository(f.workspace);
        const { feature } = await approvedDispatchWave(app, "local", { ...plan(), items: [plan().items[0]!] });
        const implExec = app.lifecycle.begin(feature.id, "implement", actor);
        const ih = harness(app, implExec);
        const baseAgent = ih.context.agent;
        ih.context.agent = async (prompt, options) => {
            const label = options?.label || "";
            if (label === "Factory:coder:A:round-1") {
                return {
                    summary: "Implement A.",
                    files: [{ path: "A.kt", action: "write", content: "class A { fun call() = 1 }\n" }],
                    testsAddedOrUpdated: ["A compatibility test"],
                    blockingUnknowns: [],
                };
            }
            if (label === "Factory:code-reviewer:A:round-1") {
                return {
                    pass: true, summary: "Verified A.", findings: [],
                    criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "Stage 5 verified A.kt" }],
                };
            }
            return baseAgent(prompt, options);
        };
        useCodeFeatureFixtures(ih);
        await finished(app, feature.id, implExec, () => implementRun(ih.context, { provider }));

        const baselineState = app.lifecycle.store.state(feature.id);
        const baselineImplContent = structuredClone(baselineState.artifacts.findLast((a) => a.kind === "implementation")!.content);
        const baselineDispatchReceipt = structuredClone(baselineState.operations.findLast((op) => op.kind === "dispatch")!.receipt);

        const mutations: Array<{ name: string; apply: (state: ReturnType<typeof app.lifecycle.store.state>) => void }> = [
            {
                name: "dispatch-receipt-prNumber-mismatch",
                apply: (state) => {
                    const op = state.operations.findLast((entry) => entry.kind === "dispatch")!;
                    op.receipt = { ...object(op.receipt, "dispatch receipt"), prNumber: 9999 };
                },
            },
            {
                name: "dispatch-receipt-url-mismatch",
                apply: (state) => {
                    const op = state.operations.findLast((entry) => entry.kind === "dispatch")!;
                    op.receipt = { ...object(op.receipt, "dispatch receipt"), url: "https://github.com/example/common/pull/9999" };
                },
            },
            {
                name: "dispatch-receipt-marker-mismatch",
                apply: (state) => {
                    const op = state.operations.findLast((entry) => entry.kind === "dispatch")!;
                    op.receipt = { ...object(op.receipt, "dispatch receipt"), marker: "software-factory-other" };
                },
            },
            {
                name: "dispatch-receipt-branch-mismatch",
                apply: (state) => {
                    const op = state.operations.findLast((entry) => entry.kind === "dispatch")!;
                    op.receipt = { ...object(op.receipt, "dispatch receipt"), branch: "factory/other-branch" };
                },
            },
            {
                name: "artifact-receipt-coerced-prNumber",
                apply: (state) => {
                    const impl = state.artifacts.findLast((a) => a.kind === "implementation")!;
                    const content = object(impl.content, "impl");
                    const savedItem = object((content.items as Json[])[0], "saved item");
                    const savedReceipt = object(savedItem.receipt, "saved receipt");
                    savedReceipt.prNumber = String(savedReceipt.prNumber);
                },
            },
            {
                name: "local-review-omitted-findings",
                apply: (state) => {
                    const impl = state.artifacts.findLast((a) => a.kind === "implementation")!;
                    const content = object(impl.content, "impl");
                    const savedItem = object((content.items as Json[])[0], "saved item");
                    const lastRound = object((savedItem.reviewHistory as Json[]).at(-1), "last round");
                    const review = object(lastRound.review, "review");
                    delete review.findings;
                },
            },
            {
                name: "local-review-null-findings",
                apply: (state) => {
                    const impl = state.artifacts.findLast((a) => a.kind === "implementation")!;
                    const content = object(impl.content, "impl");
                    const savedItem = object((content.items as Json[])[0], "saved item");
                    const lastRound = object((savedItem.reviewHistory as Json[]).at(-1), "last round");
                    const review = object(lastRound.review, "review");
                    review.findings = null;
                },
            },
        ];

        for (const mutation of mutations) {
            app.lifecycle.store.change(feature.id, (state) => {
                state.artifacts = state.artifacts.filter((a) => a.kind !== "monitor");
                const impl = state.artifacts.findLast((a) => a.kind === "implementation")!;
                impl.content = structuredClone(baselineImplContent);
                const dispatch = state.operations.findLast((entry) => entry.kind === "dispatch")!;
                dispatch.receipt = structuredClone(baselineDispatchReceipt);
                mutation.apply(state);
            });
            diffCalls = 0;
            const m = app.lifecycle.begin(feature.id, "monitor", actor);
            const mh = harness(app, m);
            await finished(app, feature.id, m, () => monitorRun(mh.context, { provider }));
            assert.equal(mh.labels.filter((l) => l.includes(":validate:A:")).length, 1,
                `${mutation.name} must not reuse Stage 5 validation`);
            assert.equal(diffCalls, 1, `${mutation.name} must fetch diff for fresh validation`);
        }
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("monitorRun rejects remote Stage 5 reuse on missing/coerced fields or omitted/null findings array", async () => {
    const f = fixture();
    const provider = new FakeProvider();
    let diffCalls = 0;
    const baseDiff = provider.diff.bind(provider);
    provider.diff = async () => { diffCalls++; return baseDiff(); };
    const app = new Application({ ...f.options, provider });
    const oldHome = process.env.SOFTWARE_FACTORY_HOME;
    const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        const { feature } = await approvedDispatchWave(app, "remote", { ...plan(), items: [plan().items[0]!] });
        const implExec = app.lifecycle.begin(feature.id, "implement", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
        const ih = harness(app, implExec);
        ih.context.agent = async (_prompt, options) => {
            if (options?.label === "Factory:code-reviewer:A:round-1") {
                return {
                    pass: true, summary: "Verified remote PR A.", findings: [],
                    criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "Stage 5 remote diff verified A.kt" }],
                };
            }
            throw new Error(`Unexpected agent ${options?.label}`);
        };
        await finished(app, feature.id, implExec, () => implementRun(ih.context, { provider }));

        const baselineImplContent = structuredClone(
            app.lifecycle.store.state(feature.id).artifacts.findLast((a) => a.kind === "implementation")!.content,
        );

        const mutations: Array<{ name: string; apply: (savedItem: Record<string, unknown>, lastEntry: Record<string, unknown>) => void }> = [
            { name: "missing-savedItem-prNumber", apply: (savedItem) => { delete savedItem.prNumber; } },
            { name: "string-savedItem-prNumber", apply: (savedItem) => { savedItem.prNumber = String(savedItem.prNumber); } },
            { name: "string-lastEntry-prNumber", apply: (_savedItem, lastEntry) => { lastEntry.prNumber = String(lastEntry.prNumber); } },
            { name: "missing-savedItem-head", apply: (savedItem) => { delete savedItem.head; } },
            { name: "missing-savedItem-roundsCompleted", apply: (savedItem) => { delete savedItem.roundsCompleted; } },
            { name: "string-savedItem-roundsCompleted", apply: (savedItem) => { savedItem.roundsCompleted = "1"; } },
            { name: "missing-lastEntry-round", apply: (_savedItem, lastEntry) => { delete lastEntry.round; } },
            { name: "string-lastEntry-round", apply: (_savedItem, lastEntry) => { lastEntry.round = "1"; } },
            {
                name: "omitted-review-findings",
                apply: (_savedItem, lastEntry) => {
                    const review = object(lastEntry.review, "review");
                    delete review.findings;
                },
            },
            {
                name: "null-review-findings",
                apply: (_savedItem, lastEntry) => {
                    const review = object(lastEntry.review, "review");
                    review.findings = null;
                },
            },
        ];

        for (const mutation of mutations) {
            app.lifecycle.store.change(feature.id, (state) => {
                state.artifacts = state.artifacts.filter((a) => a.kind !== "monitor");
                const impl = state.artifacts.findLast((a) => a.kind === "implementation")!;
                impl.content = structuredClone(baselineImplContent);
                const content = object(impl.content, "impl");
                const savedItem = object((content.items as Json[])[0], "saved item");
                const lastEntry = object((savedItem.reviewHistory as Json[]).at(-1), "last entry");
                mutation.apply(savedItem, lastEntry);
            });
            diffCalls = 0;
            const m = app.lifecycle.begin(feature.id, "monitor", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const mh = harness(app, m);
            await finished(app, feature.id, m, () => monitorRun(mh.context, { provider }));
            assert.equal(mh.labels.filter((l) => l.includes(":validate:A:")).length, 1,
                `${mutation.name} must not reuse Stage 5 validation`);
            assert.equal(diffCalls, 1, `${mutation.name} must fetch diff for fresh validation`);
        }
    } finally {
        if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
        if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
        app.close(); f.cleanup();
    }
});

test("monitorRun does not overwrite an earlier Stage 6 failure after an intervening transient provider error omits the PR", async () => {
    for (const failureKind of ["changes_requested", "partial_criterion"] as const) {
        const f = fixture();
        const provider = new FakeProvider();
        let diffCalls = 0;
        const baseDiff = provider.diff.bind(provider);
        provider.diff = async () => { diffCalls++; return baseDiff(); };
        const baseFindPr = provider.findPr.bind(provider);
        let failFindPr = false;
        provider.findPr = async (cfg, item) => {
            if (failFindPr) throw new Error("Transient GitHub API 503");
            return baseFindPr(cfg, item);
        };
        const app = new Application({ ...f.options, provider });
        const oldHome = process.env.SOFTWARE_FACTORY_HOME;
        const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
        process.env.SOFTWARE_FACTORY_HOME = f.directory;
        process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
        try {
            const { feature } = await approvedDispatchWave(app, "remote", { ...plan(), items: [plan().items[0]!] });
            const implExec = app.lifecycle.begin(feature.id, "implement", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const ih = harness(app, implExec);
            ih.context.agent = async (_prompt, options) => {
                if (options?.label === "Factory:code-reviewer:A:round-1") {
                    return {
                        pass: true, summary: "Verified remote PR A.", findings: [],
                        criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "Stage 5 verified A.kt" }],
                    };
                }
                throw new Error(`Unexpected agent ${options?.label}`);
            };
            await finished(app, feature.id, implExec, () => implementRun(ih.context, { provider }));

            const planArtifact = app.lifecycle.plan(feature.id).artifact;
            const livePr = provider.prs.get("A")!;
            const liveWi = [...provider.items.values()].find((entry) => entry.key === "A")!;

            // Monitor Run 1: Stage 6 records a failure for (pr, head).
            app.lifecycle.store.artifact(feature.id, "monitor", feature.current.id, {
                observedAt: new Date().toISOString(),
                items: [{ ...liveWi, status: "Active" }],
                prs: [{ ...livePr }],
                validation: [{
                    itemId: "A",
                    criterion: "A preserves the response contract.",
                    status: failureKind === "partial_criterion" ? "partial" : "addressed",
                    evidence: failureKind === "partial_criterion" ? "Stage 6 found partial coverage." : "Checked A.kt.",
                }],
                ...(failureKind === "changes_requested" ? {
                    reviews: [{
                        itemId: "A",
                        head: livePr.head,
                        round: 1,
                        maxRounds: 3,
                        pass: false,
                        status: "changes_requested",
                        findings: [{
                            id: "F-1",
                            severity: "major",
                            category: "correctness",
                            file: "A.kt",
                            location: "line 1",
                            evidence: "Stage 6 found defect.",
                            requiredChange: "Fix defect.",
                        }],
                        suggestedFeedback: "Fix F-1",
                    }],
                } : {}),
                errors: [],
                delivered: false,
            }, planArtifact.id);

            // Monitor Run 2: transient provider error causes PR A to be omitted from the latest saved monitor report.
            failFindPr = true;
            diffCalls = 0;
            const m2 = app.lifecycle.begin(feature.id, "monitor", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const mh2 = harness(app, m2);
            await finished(app, feature.id, m2, () => monitorRun(mh2.context, { provider }));
            assert.equal(app.lifecycle.monitor(feature.id)!.prs.length, 0, "transient error monitor report must omit PR A");
            assert.equal(diffCalls, 0);

            // Monitor Run 3: PR A reappears unchanged at the same head; MUST NOT reuse Stage 5 pass and MUST run fresh Factory:validate.
            failFindPr = false;
            diffCalls = 0;
            const m3 = app.lifecycle.begin(feature.id, "monitor", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const mh3 = harness(app, m3);
            await finished(app, feature.id, m3, () => monitorRun(mh3.context, { provider }));
            assert.equal(mh3.labels.filter((l) => l.includes(`:validate:A:${livePr.head}`)).length, 1,
                `intervening transient error after Stage 6 ${failureKind} must not allow older Stage 5 pass reuse`);
            assert.equal(diffCalls, 1);
        } finally {
            if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
            if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
            app.close(); f.cleanup();
        }
    }
});

test("monitorRun fails closed when a newer Stage 5 implementation artifact contains a malformed item row instead of reusing an older wave", async () => {
    const malformedRows: Array<{ name: string; items: Json[] }> = [
        { name: "missing-itemId", items: [{ mode: "remote", status: "review_passed" }] },
        { name: "empty-itemId", items: [{ itemId: "   ", mode: "remote", status: "review_passed" }] },
        { name: "non-object-row", items: ["corrupt-row"] },
    ];

    for (const scenario of malformedRows) {
        const f = fixture();
        const provider = new FakeProvider();
        let diffCalls = 0;
        const baseDiff = provider.diff.bind(provider);
        provider.diff = async () => { diffCalls++; return baseDiff(); };
        const app = new Application({ ...f.options, provider });
        const oldHome = process.env.SOFTWARE_FACTORY_HOME;
        const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
        process.env.SOFTWARE_FACTORY_HOME = f.directory;
        process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
        try {
            const { feature } = await approvedDispatchWave(app, "remote", { ...plan(), items: [plan().items[0]!] });
            const implExec = app.lifecycle.begin(feature.id, "implement", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const ih = harness(app, implExec);
            ih.context.agent = async (_prompt, options) => {
                if (options?.label === "Factory:code-reviewer:A:round-1") {
                    return {
                        pass: true, summary: "Verified remote PR A.", findings: [],
                        criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "Stage 5 Wave 1 verified A.kt" }],
                    };
                }
                throw new Error(`Unexpected agent ${options?.label}`);
            };
            await finished(app, feature.id, implExec, () => implementRun(ih.context, { provider }));

            // Append a newer implementation artifact for the same plan/revision/config containing a malformed item row.
            const planArtifact = app.lifecycle.plan(feature.id).artifact;
            app.lifecycle.store.artifact(feature.id, "implementation", feature.current.id, {
                mode: "remote",
                maxRounds: 3,
                items: scenario.items,
            }, planArtifact.id);

            diffCalls = 0;
            const monitorExec = app.lifecycle.begin(feature.id, "monitor", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const mh = harness(app, monitorExec);
            await finished(app, feature.id, monitorExec, () => monitorRun(mh.context, { provider }));
            assert.equal(mh.labels.filter((l) => l.includes(":validate:A:")).length, 1,
                `${scenario.name} in newer implementation artifact must fail closed instead of falling back to older wave`);
            assert.equal(diffCalls, 1);
        } finally {
            if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
            if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
            app.close(); f.cleanup();
        }
    }
});

test("monitorRun preserves prior Stage 6 failure even when an unrelated work-item ID is added or removed on the PR", async () => {
    const scenarios = [
        { name: "added-extra-work-item-partial", initialExtra: false, nextExtra: true, failureKind: "partial_criterion" as const },
        { name: "removed-extra-work-item-partial", initialExtra: true, nextExtra: false, failureKind: "partial_criterion" as const },
        { name: "added-extra-work-item-review-failure", initialExtra: false, nextExtra: true, failureKind: "changes_requested" as const },
        { name: "removed-extra-work-item-review-failure", initialExtra: true, nextExtra: false, failureKind: "changes_requested" as const },
    ];

    for (const scenario of scenarios) {
        const f = fixture();
        const provider = new FakeProvider();
        let diffCalls = 0;
        const baseDiff = provider.diff.bind(provider);
        provider.diff = async () => { diffCalls++; return baseDiff(); };
        const app = new Application({ ...f.options, provider });
        const oldHome = process.env.SOFTWARE_FACTORY_HOME;
        const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
        process.env.SOFTWARE_FACTORY_HOME = f.directory;
        process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
        try {
            const { feature } = await approvedDispatchWave(app, "remote", { ...plan(), items: [plan().items[0]!] });
            const implExec = app.lifecycle.begin(feature.id, "implement", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const ih = harness(app, implExec);
            ih.context.agent = async (_prompt, options) => {
                if (options?.label === "Factory:code-reviewer:A:round-1") {
                    return {
                        pass: true, summary: "Verified remote PR A.", findings: [],
                        criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "Stage 5 verified A.kt" }],
                    };
                }
                throw new Error(`Unexpected agent ${options?.label}`);
            };
            await finished(app, feature.id, implExec, () => implementRun(ih.context, { provider }));

            const planArtifact = app.lifecycle.plan(feature.id).artifact;
            const livePr = provider.prs.get("A")!;
            const liveWi = [...provider.items.values()].find((entry) => entry.key === "A")!;
            const priorWorkItemIds = scenario.initialExtra ? [...livePr.workItemIds, 888888] : [...livePr.workItemIds];
            const nextWorkItemIds = scenario.nextExtra ? [...livePr.workItemIds, 888888] : [...livePr.workItemIds];

            // Record prior Stage 6 failure on the same PR head with priorWorkItemIds.
            app.lifecycle.store.artifact(feature.id, "monitor", feature.current.id, {
                observedAt: new Date().toISOString(),
                items: [{ ...liveWi, status: "Active" }],
                prs: [{ ...livePr, workItemIds: priorWorkItemIds }],
                validation: [{
                    itemId: "A",
                    criterion: "A preserves the response contract.",
                    status: scenario.failureKind === "partial_criterion" ? "partial" : "addressed",
                    evidence: scenario.failureKind === "partial_criterion" ? "Stage 6 marked partial." : "Checked A.kt.",
                }],
                ...(scenario.failureKind === "changes_requested" ? {
                    reviews: [{
                        itemId: "A",
                        head: livePr.head,
                        round: 1,
                        maxRounds: 3,
                        pass: false,
                        status: "changes_requested",
                        findings: [{
                            id: "F-1",
                            severity: "major",
                            category: "correctness",
                            file: "A.kt",
                            location: "line 1",
                            evidence: "Stage 6 found defect.",
                            requiredChange: "Fix defect.",
                        }],
                        suggestedFeedback: "Fix F-1",
                    }],
                } : {}),
                errors: [],
                delivered: false,
            }, planArtifact.id);

            // Mutate live PR workItemIds to add or remove the unrelated extra AB# link while keeping the required work item & same head.
            provider.prs.set("A", { ...livePr, workItemIds: nextWorkItemIds });

            diffCalls = 0;
            const monitorExec = app.lifecycle.begin(feature.id, "monitor", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const mh = harness(app, monitorExec);
            await finished(app, feature.id, monitorExec, () => monitorRun(mh.context, { provider }));
            assert.equal(mh.labels.filter((l) => l.includes(`:validate:A:${livePr.head}`)).length, 1,
                `${scenario.name} must not mask prior Stage 6 failure or reuse Stage 5`);
            assert.equal(diffCalls, 1);
        } finally {
            if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
            if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
            app.close(); f.cleanup();
        }
    }
});

test("monitorRun tolerates a malformed superseded historical monitor artifact by disabling Stage 5 reuse and running fresh validation", async () => {
    const corruptPayloads: Array<{ name: string; content: Json }> = [
        { name: "non-object-superseded-monitor", content: "corrupt-historical-monitor" },
        {
            name: "schema-invalid-object-with-bad-prs-entry",
            content: {
                observedAt: 12345,
                items: [],
                prs: ["not-an-object-pr"],
                validation: [],
                errors: [],
                delivered: false,
            },
        },
    ];

    for (const scenario of corruptPayloads) {
        const f = fixture();
        const provider = new FakeProvider();
        let diffCalls = 0;
        const baseDiff = provider.diff.bind(provider);
        provider.diff = async () => { diffCalls++; return baseDiff(); };
        const app = new Application({ ...f.options, provider });
        const oldHome = process.env.SOFTWARE_FACTORY_HOME;
        const oldWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
        process.env.SOFTWARE_FACTORY_HOME = f.directory;
        process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
        try {
            const { feature } = await approvedDispatchWave(app, "remote", { ...plan(), items: [plan().items[0]!] });
            const implExec = app.lifecycle.begin(feature.id, "implement", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const ih = harness(app, implExec);
            ih.context.agent = async (_prompt, options) => {
                if (options?.label === "Factory:code-reviewer:A:round-1") {
                    return {
                        pass: true, summary: "Verified remote PR A.", findings: [],
                        criteria: [{ criterion: "A preserves the response contract.", status: "addressed", evidence: "Stage 5 verified A.kt" }],
                    };
                }
                throw new Error(`Unexpected agent ${options?.label}`);
            };
            await finished(app, feature.id, implExec, () => implementRun(ih.context, { provider }));

            const planArtifact = app.lifecycle.plan(feature.id).artifact;
            const liveWi = [...provider.items.values()].find((entry) => entry.key === "A")!;

            // Save a malformed historical monitor artifact, followed by a valid latest monitor artifact (e.g. transient empty-PR report)
            // so factory.monitor() succeeds while the superseded historical monitor artifact is corrupt.
            app.lifecycle.store.artifact(feature.id, "monitor", feature.current.id, scenario.content, planArtifact.id);
            app.lifecycle.store.artifact(feature.id, "monitor", feature.current.id, {
                observedAt: new Date().toISOString(),
                items: [{ ...liveWi, status: "Active" }],
                prs: [],
                validation: [],
                errors: ["A: Provider observation failed."],
                delivered: false,
            }, planArtifact.id);

            diffCalls = 0;
            const monitorExec = app.lifecycle.begin(feature.id, "monitor", actor, {}, {}, undefined, undefined, { mode: "remote", maxReviewRounds: 3 });
            const mh = harness(app, monitorExec);
            const res = object(await finished(app, feature.id, monitorExec, () => monitorRun(mh.context, { provider })), "Monitor result");
            assert.equal(res.outcome, "observed", `${scenario.name} must not abort monitorRun`);
            assert.equal(mh.labels.filter((l) => l.includes(":validate:A:")).length, 1,
                `${scenario.name} must disable Stage 5 reuse and run fresh Factory:validate`);
            assert.equal(diffCalls, 1);
        } finally {
            if (oldHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME; else process.env.SOFTWARE_FACTORY_HOME = oldHome;
            if (oldWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE; else process.env.SOFTWARE_FACTORY_WORKSPACE = oldWorkspace;
            app.close(); f.cleanup();
        }
    }
});
