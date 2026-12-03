// Copyright (c) Microsoft Corporation. All rights reserved.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { randomUUID } from "node:crypto";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";
import {
    digest,
    pairRevision,
    parseEvidenceOutput,
    riskCategories,
    rubric,
    runDesignFeature,
    sections,
} from "../../../.github/extensions/DevDesignDoc/workflow.mjs";
import { Application } from "../core/application.ts";
import { parseConfiguration, type Json } from "../core/lifecycle-contracts.ts";
import { sourcePins } from "../runtime/controller.ts";
import { designRun } from "../workflows/lifecycle.ts";
import { actor, fixture } from "./helpers.ts";
import { TeamProvider } from "./team-provider.ts";

const FIXTURE_PATH = path.join(path.dirname(fileURLToPath(import.meta.url)), "fixtures", "pilot2-replay.json");
const pilotFixture = JSON.parse(readFileSync(FIXTURE_PATH, "utf8")) as {
    feature: {
        id: string;
        title: string;
        stage0Revision: string;
        approvalReference: string;
        requirements: Array<{ id: string; text: string }>;
    };
    repositories: Record<string, {
        alias: string;
        slug: string;
        hostname: string;
        revision: string;
        localPath: string;
        account: string;
    }>;
    cases: {
        pilot2_864f6be7: {
            messyAssumptions: unknown[];
            invalidDecision: Record<string, unknown>;
            repairedDecision: Record<string, unknown>;
        };
        pilot2_45c4282a: {
            workerApprovalVerification: Record<string, unknown>;
        };
        pilot2_e2844e33: {
            referenceCount: number;
            traceCount: number;
            malformedDecisions: Array<Record<string, unknown>>;
            repairedDecisions: Array<Record<string, unknown>>;
        };
        pilot2_90c59290_reuse: {
            legacyAssumptions: unknown[];
        };
        pilot2_mixed_config_bindings: {
            boards: { organization: string; project: string; areaPath: string; iterationPath: string };
            config2Paths: {
                common: string;
                commonAccount: string;
                broker: string;
                brokerAccount: string;
                authenticator: string;
            };
        };
    };
};

function makeStage0() {
    return {
        title: pilotFixture.feature.title,
        revision: pilotFixture.feature.stage0Revision,
        approval: {
            approvedRevision: pilotFixture.feature.stage0Revision,
            approvedBy: "feature-reviewer",
            reference: pilotFixture.feature.approvalReference,
            timestamp: "2026-04-20T00:00:00Z",
        },
        requirements: pilotFixture.feature.requirements.map((item) => ({ ...item })),
        blockingUnknowns: [],
    };
}

function makeSourceManifest() {
    const common = pilotFixture.repositories.common!;
    const broker = pilotFixture.repositories.broker!;
    return [
        { repository: common.alias, revision: common.revision },
        { repository: broker.alias, revision: broker.revision },
    ];
}

function makeHostProvenance(stage0 = makeStage0(), sourceManifest = makeSourceManifest()) {
    return {
        attestedBy: "software-factory-host",
        approvalVerification: {
            verified: true,
            revision: stage0.revision,
            reference: stage0.approval.reference,
            rationale: "Host verified immutable Stage 0 approval record.",
        },
        sourceVerification: sourceManifest.map((pin) => ({
            repository: pin.repository,
            verified: true,
            rationale: `Host pinned ${pin.repository} at ${pin.revision}.`,
        })),
    };
}

function makeBaseEvidence(overrides: Record<string, unknown> = {}) {
    const common = pilotFixture.repositories.common!;
    const broker = pilotFixture.repositories.broker!;
    const stage0 = makeStage0();
    return {
        approvalVerification: {
            verified: true,
            revision: stage0.revision,
            reference: stage0.approval.reference,
            rationale: "Verified exact Stage 0 revision.",
        },
        priorReviewVerification: null,
        references: [
            { id: "E1", repository: common.alias, revision: common.revision, path: "src/PasskeyContract.kt", locator: "PasskeyContract:1-30" },
            { id: "E2", repository: broker.alias, revision: broker.revision, path: "src/BrokerFallback.kt", locator: "BrokerFallback:1-40" },
        ],
        facts: [
            { statement: "PasskeyContract preserves legacy fallback payload encoding.", referenceIds: ["E1"] },
            { statement: "BrokerFallback preserves existing timeout telemetry attributes.", referenceIds: ["E2"] },
        ],
        sourceVerification: [
            { repository: common.alias, revision: common.revision, verified: true, rationale: "Pinned revision inspected." },
            { repository: broker.alias, revision: broker.revision, verified: true, rationale: "Pinned revision inspected." },
        ],
        scenarioTraces: [{
            id: "T1",
            requirementIds: ["R1"],
            scenario: "Passkey fallback caller",
            trigger: "Invoke PasskeyContract.dispatch",
            conditions: "Default configuration",
            steps: [{ behavior: "PasskeyContract routes through BrokerFallback.", referenceIds: ["E1", "E2"] }],
            terminalOutcome: { behavior: "Legacy fallback contract returned unchanged.", referenceIds: ["E2"] },
            status: "verified",
            uncertaintyIds: [],
        }],
        assumptions: [],
        decisionRegister: [],
        ...overrides,
    };
}

function makeValidDesign(evidenceObj: Record<string, unknown>, stage0Revision = pilotFixture.feature.stage0Revision) {
    const decisionRegister = [
        {
            id: "D-STAGE2-1",
            category: "design-acceptance",
            status: "open",
            question: "Accept regression-only passkey fallback coverage?",
            owner: "Design lead",
            requirementIds: ["R1"],
            changeIds: ["C1"],
            sectionIds: ["requirements"],
            evidenceIds: ["E1"],
            recommendation: "Keep legacy fallback contract and add regression coverage.",
            rejectedAlternatives: ["Replace fallback payload unconditionally."],
            tradeoffs: "No runtime behavior change required for baseline contract.",
            resolution: "",
            resolutionReference: "",
        },
    ];
    const refIds = Array.isArray(evidenceObj.references)
        ? (evidenceObj.references as Array<{ id: string }>).map((r) => r.id)
        : ["E1"];
    const briefEvidenceIds = refIds.slice(0, 2);
    const traces = Array.isArray(evidenceObj.scenarioTraces)
        ? (evidenceObj.scenarioTraces as Array<{ id: string }>).map((t) => t.id)
        : ["T1"];
    return {
        stage0Revision,
        evidenceDigest: digest(evidenceObj),
        sections: Object.fromEntries(sections.map((key: string) => [key, `Grounded design content for ${key}.`])),
        featureFlags: [],
        traceability: [{ requirementId: "R1", sectionIds: ["requirements"], evidenceIds: ["E1"], verification: "Run passkey fallback compatibility test." }],
        changes: [{
            id: "C1",
            requirementIds: ["R1"],
            sectionIds: ["requirements"],
            traceIds: [traces[0] || "T1"],
            evidenceIds: ["E1"],
            classification: "preserve-existing",
            implementation: "regression-only",
            runtimeBehaviorChange: false,
            flagIds: [],
            noFlagReason: "Regression coverage only; no runtime behavior change.",
            baselineBehavior: "PasskeyContract preserves legacy fallback payload.",
            requestedDelta: "Preserve existing behavior with regression tests.",
            necessity: "Baseline already satisfies the fallback contract.",
            verification: "Run passkey fallback compatibility test.",
            counterevidence: {
                referenceIds: ["E1"],
                searchSummary: "Inspected PasskeyContract and BrokerFallback.",
                conclusion: "Existing fallback path satisfies R1.",
                result: "already-handled",
            },
        }],
        assumptions: Array.isArray(evidenceObj.assumptions) ? [...evidenceObj.assumptions] : [],
        decisionRegister,
        humanReviewBrief: {
            outcomeAndScope: {
                text: "Preserve the existing passkey fallback contract via compatibility regression coverage.",
                sectionIds: ["problemAndScope", "requirements"],
                evidenceIds: ["E1"],
            },
            behaviorSummary: [
                { situation: "Caller invokes passkey fallback", behavior: "Existing fallback response is returned unchanged." },
            ],
            architecture: {
                text: "PasskeyContract delegates through BrokerFallback while preserving existing wire format.",
                sectionIds: ["architectureAndDataControlFlow"],
                evidenceIds: briefEvidenceIds,
            },
            flowDiagram: "```mermaid\nflowchart LR\nCaller --> PasskeyContract --> BrokerFallback\n```",
            evidenceAndUncertainty: {
                text: "Pinned references confirm the fallback contract; no unresolved drafting blockers remain.",
                sectionIds: ["testsAndEvals", "dependenciesAndOpenDecisions"],
                evidenceIds: briefEvidenceIds,
            },
            risks: riskCategories.map((category: string) => ({
                category,
                applicability: "not-applicable",
                impact: "N/A: regression-only coverage changes no runtime paths or state.",
                safeguards: "Retain existing passkey fallback contract and run compatibility tests.",
                owner: "Design owner",
                sectionIds: ["requirements", "testsAndEvals"],
                evidenceIds: ["E1"],
            })),
            changesSincePriorReview: "Initial paired human review; no approval is inherited.",
        },
    };
}

function makeValidReview(designObj: Record<string, unknown>, evidenceDigest: string) {
    const changes = designObj.changes as Array<{ id: string }>;
    return {
        designDigest: digest(designObj),
        evidenceDigest,
        references: [],
        pairRevision: pairRevision(designObj),
        changeChecks: changes.map((c) => ({
            changeId: c.id,
            baselineVerified: true,
            necessityConfirmed: true,
            counterevidenceVerified: true,
            referenceIds: ["E1"],
            rationale: "Independently verified PasskeyContract and BrokerFallback.",
        })),
        criteria: rubric.map((id: string) => ({ id, pass: true })),
        findings: [],
        decisionRegister: [],
        briefChecks: {
            consistent: true,
            complete: true,
            risksVisible: true,
            evidenceDistinguished: true,
            revisionChangesAccurate: true,
            rationale: "Independently verified paired design brief and evidence.",
        },
    };
}

function makeWorkflowContext(
    args: Record<string, unknown>,
    responder: (prompt: string, options: { label?: string }) => unknown,
) {
    const calls: Array<{ label: string; prompt: string }> = [];
    const keys: string[] = [];
    return {
        args,
        calls,
        keys,
        agent: async (prompt: string, options?: { label?: string }) => {
            const label = options?.label || "";
            calls.push({ label, prompt });
            return responder(prompt, { label });
        },
        step: async <T>(key: string, producer: () => Promise<T> | T): Promise<T> => {
            assert.ok(!keys.includes(key), `Duplicate step key: ${key}`);
            keys.push(key);
            return producer();
        },
    };
}

function gitInitRepo(dir: string, fileName: string, content: string): string {
    mkdirSync(dir, { recursive: true });
    writeFileSync(path.join(dir, fileName), content);
    execFileSync("git", ["init", "-b", "dev"], { cwd: dir, stdio: "ignore" });
    execFileSync("git", ["config", "user.email", "pilot-replay@example.test"], { cwd: dir, stdio: "ignore" });
    execFileSync("git", ["config", "user.name", "Pilot Replay"], { cwd: dir, stdio: "ignore" });
    execFileSync("git", ["add", "."], { cwd: dir, stdio: "ignore" });
    execFileSync("git", ["commit", "-m", "initial"], { cwd: dir, stdio: "ignore" });
    return execFileSync("git", ["rev-parse", "HEAD"], { cwd: dir, encoding: "utf8" }).trim();
}

test("Case 1 (pilot2-864f6be7): normalizes messy assumptions & sec-* sectionIds, repairs Stage-1 design-acceptance DR-3 via 1-turn repair, and reaches Stage 2 GO", async () => {
    const c1 = pilotFixture.cases.pilot2_864f6be7;
    const stage0 = makeStage0();
    const sourceManifest = makeSourceManifest();

    const messyRaw = makeBaseEvidence({
        assumptions: c1.messyAssumptions,
        decisionRegister: [c1.invalidDecision],
    });
    const repairedRaw = makeBaseEvidence({
        assumptions: c1.messyAssumptions,
        decisionRegister: [c1.repairedDecision],
    });

    // Verify parseEvidenceOutput normalizes object assumptions and sec-* sectionIds.
    const parsedMessy = parseEvidenceOutput(
        `## Evidence Summary\nGathered references.\n\n## Evidence Metadata\n\`\`\`json\n${JSON.stringify(messyRaw)}\n\`\`\``,
        stage0,
        sourceManifest,
    );
    assert.deepEqual(parsedMessy.assumptions, [
        "A1: Credential Manager delegates assertion requests through the existing IPC envelope.",
        "Legacy clients continue receiving the unchanged error schema when passkey upgrade is off.",
    ]);
    assert.deepEqual(parsedMessy.decisionRegister[0]?.sectionIds, [
        "architectureAndDataControlFlow",
        "featureFlagsAndIsolation",
    ]);

    const hostProvenance = makeHostProvenance(stage0, sourceManifest);
    const normalizedRepaired = parseEvidenceOutput(
        `## Evidence Metadata\n\`\`\`json\n${JSON.stringify(repairedRaw)}\n\`\`\``,
        stage0,
        sourceManifest,
        undefined,
        hostProvenance,
    );
    const designObj = makeValidDesign(normalizedRepaired);
    const reviewObj = makeValidReview(designObj, designObj.evidenceDigest);

    const ctx = makeWorkflowContext(
        { stage0, sourceManifest, hostProvenance },
        (prompt, { label }) => {
            if (label === "Repository evidence") return `## Evidence Metadata\n\`\`\`json\n${JSON.stringify(messyRaw)}\n\`\`\``;
            if (label === "Evidence schema repair") return `## Evidence Metadata\n\`\`\`json\n${JSON.stringify(repairedRaw)}\n\`\`\``;
            if (label === "Design author") return designObj;
            if (label === "Independent design reviewer") return reviewObj;
            throw new Error(`Unexpected agent label: ${label}\n${prompt.slice(0, 1200)}`);
        },
    );

    const result = await runDesignFeature(ctx) as unknown as { recommendation: string; reasons: string[] };
    assert.equal(result.recommendation, "Ready for human review", `Case 1 reasons: ${JSON.stringify(result.reasons)}`);
    assert.deepEqual(
        ctx.calls.map((c) => c.label),
        ["Repository evidence", "Evidence schema repair", "Design author", "Independent design reviewer"],
    );
});

test("Case 2 (pilot2-45c4282a): hostProvenance prevents false Stage-1 approval failure while direct callers without hostProvenance still fail closed", async () => {
    const c2 = pilotFixture.cases.pilot2_45c4282a;
    const stage0 = makeStage0();
    const sourceManifest = makeSourceManifest();
    const hostProvenance = makeHostProvenance(stage0, sourceManifest);

    const failedApprovalEvidence = makeBaseEvidence({
        approvalVerification: c2.workerApprovalVerification,
    });
    const stampedEvidence = parseEvidenceOutput(
        `## Evidence Metadata\n\`\`\`json\n${JSON.stringify(failedApprovalEvidence)}\n\`\`\``,
        stage0,
        sourceManifest,
        undefined,
        hostProvenance,
    );
    assert.equal(stampedEvidence.approvalVerification.verified, true);
    const designObj = makeValidDesign(stampedEvidence);
    const reviewObj = makeValidReview(designObj, designObj.evidenceDigest);

    // With hostProvenance: succeeds deterministically without even needing repair.
    const withHost = makeWorkflowContext(
        { stage0, sourceManifest, hostProvenance },
        (_prompt, { label }) => {
            if (label === "Repository evidence") return `## Evidence Metadata\n\`\`\`json\n${JSON.stringify(failedApprovalEvidence)}\n\`\`\``;
            if (label === "Design author") return designObj;
            if (label === "Independent design reviewer") return reviewObj;
            throw new Error(`Unexpected agent label: ${label}`);
        },
    );
    const hostResult = await runDesignFeature(withHost) as unknown as { recommendation: string; reasons: string[] };
    assert.equal(hostResult.recommendation, "Ready for human review", `Case 2 reasons: ${JSON.stringify(hostResult.reasons)}`);
    assert.deepEqual(
        withHost.calls.map((c) => c.label),
        ["Repository evidence", "Design author", "Independent design reviewer"],
    );

    // Without hostProvenance: direct caller MUST still fail closed on unverified approval.
    const direct = makeWorkflowContext(
        { stage0, sourceManifest },
        (_prompt, { label }) => {
            if (label === "Repository evidence") return `## Evidence Metadata\n\`\`\`json\n${JSON.stringify(failedApprovalEvidence)}\n\`\`\``;
            throw new Error(`Direct fail-closed call should not advance to: ${label}`);
        },
    );
    const directResult = await runDesignFeature(direct) as unknown as { recommendation: string; reasons: string[] };
    assert.equal(directResult.recommendation, "needs clarification");
    assert.ok(directResult.reasons.some((err) => /approval/i.test(err)));
    assert.deepEqual(direct.calls.map((c) => c.label), ["Repository evidence"]);
});

test("Case 3 (pilot2-e2844e33): preserves 42 pinned refs & 9 traces and repairs missing resolutionReference on D1/D3 in 1 bounded turn", async () => {
    const c3 = pilotFixture.cases.pilot2_e2844e33;
    const common = pilotFixture.repositories.common!;
    const broker = pilotFixture.repositories.broker!;
    const stage0 = makeStage0();
    const sourceManifest = makeSourceManifest();

    const references = Array.from({ length: c3.referenceCount }, (_, index) => {
        const useCommon = index % 2 === 0;
        const repo = useCommon ? common : broker;
        return {
            id: `E${index + 1}`,
            repository: repo.alias,
            revision: repo.revision,
            path: `src/Module${index + 1}.kt`,
            locator: `Module${index + 1}:1-25`,
        };
    });
    const scenarioTraces = Array.from({ length: c3.traceCount }, (_, index) => ({
        id: `T${index + 1}`,
        requirementIds: ["R1"],
        scenario: `Passkey scenario ${index + 1}`,
        trigger: `Invoke handler ${index + 1}`,
        conditions: "Default configuration",
        steps: [{ behavior: `Step ${index + 1} verified in source.`, referenceIds: [`E${index + 1}`] }],
        terminalOutcome: { behavior: `Outcome ${index + 1} preserves fallback.`, referenceIds: [`E${index + 2}`] },
        status: "verified",
        uncertaintyIds: [],
    }));

    const brokenEvidence = makeBaseEvidence({
        references,
        scenarioTraces,
        decisionRegister: c3.malformedDecisions,
    });
    const fixedEvidence = makeBaseEvidence({
        references,
        scenarioTraces,
        decisionRegister: c3.repairedDecisions,
    });
    const hostProvenance = makeHostProvenance(stage0, sourceManifest);
    const normalizedFixed = parseEvidenceOutput(
        `## Evidence Metadata\n\`\`\`json\n${JSON.stringify(fixedEvidence)}\n\`\`\``,
        stage0,
        sourceManifest,
        undefined,
        hostProvenance,
    );
    const designObj = makeValidDesign(normalizedFixed);
    const reviewObj = makeValidReview(designObj, designObj.evidenceDigest);

    let repairPromptSeen = "";
    const ctx = makeWorkflowContext(
        { stage0, sourceManifest, hostProvenance },
        (prompt, { label }) => {
            if (label === "Repository evidence") return `## Evidence Metadata\n\`\`\`json\n${JSON.stringify(brokenEvidence)}\n\`\`\``;
            if (label === "Evidence schema repair") {
                repairPromptSeen = prompt;
                return `## Evidence Metadata\n\`\`\`json\n${JSON.stringify(fixedEvidence)}\n\`\`\``;
            }
            if (label === "Design author") return designObj;
            if (label === "Independent design reviewer") return reviewObj;
            throw new Error(`Unexpected agent label: ${label}`);
        },
    );

    const result = await runDesignFeature(ctx) as unknown as { recommendation: string; reasons: string[]; evidence: { references: unknown[]; scenarioTraces: unknown[] } };
    assert.equal(result.recommendation, "Ready for human review", `Case 3 reasons: ${JSON.stringify(result.reasons)}`);
    assert.equal(result.evidence.references.length, 42);
    assert.equal(result.evidence.scenarioTraces.length, 9);
    assert.match(repairPromptSeen, /resolutionReference/);
    assert.deepEqual(
        ctx.calls.map((c) => c.label),
        ["Repository evidence", "Evidence schema repair", "Design author", "Independent design reviewer"],
    );
});

test("Case 4 (pilot2-90c59290-reuse): designRun normalizes prior Stage-1 evidence with legacy object assumptions and skips Stage-1 research via native continuation", async () => {
    const c4 = pilotFixture.cases.pilot2_90c59290_reuse;
    const f = fixture();
    const prevHome = process.env.SOFTWARE_FACTORY_HOME;
    const prevWorkspace = process.env.SOFTWARE_FACTORY_WORKSPACE;
    process.env.SOFTWARE_FACTORY_HOME = f.directory;
    process.env.SOFTWARE_FACTORY_WORKSPACE = f.workspace;
    try {
        const rootRev = gitInitRepo(f.workspace, "README.md", "# synthetic workspace\n");
        const commonDir = path.join(f.workspace, "repo-common");
        const commonRev = gitInitRepo(commonDir, "PasskeyContract.kt", "class PasskeyContract { fun fallback() = true }\n");

        f.app.lifecycle.store.configure(parseConfiguration({
            boards: pilotFixture.cases.pilot2_mixed_config_bindings.boards,
            repositories: {
                common: {
                    provider: "github",
                    hostname: "github.com",
                    slug: "example-org/repo-common",
                    baseBranch: "dev",
                    localPath: "repo-common",
                    account: "acct-common",
                },
            },
        }), actor);

        const created = f.app.execute({
            kind: "create_feature",
            requestId: "pilot2-reuse-case-4",
            input: {
                title: pilotFixture.feature.title,
                requirements: [{ id: "R1", text: pilotFixture.feature.requirements[0]!.text }],
                blockingUnknowns: [],
            },
        }, actor);
        const approved = f.app.execute(
            { kind: "approve_requirements", featureId: created.id, expectedRevision: created.current.id },
            actor,
            { granted: true, revisionId: created.current.id, actor },
        );
        const stage0 = f.app.lifecycle.stage0(approved.id);
        const expectedManifest = [
            { repository: "common", revision: commonRev },
            { repository: "android-complete", revision: rootRev },
        ];

        // Seed a prior design artifact whose Stage-1 evidence contains legacy object-shaped assumptions.
        const legacyPriorEvidence = {
            approvalVerification: {
                verified: true,
                revision: stage0.revision,
                reference: stage0.approval.reference,
                rationale: "Prior run verified Stage 0 approval.",
            },
            priorReviewVerification: null,
            references: [{ id: "E1", repository: "common", revision: commonRev, path: "PasskeyContract.kt", locator: "PasskeyContract:1-1" }],
            facts: [{ statement: "PasskeyContract.fallback preserves legacy contract.", referenceIds: ["E1"] }],
            sourceVerification: expectedManifest.map((pin) => ({
                repository: pin.repository,
                revision: pin.revision,
                verified: true,
                rationale: "Verified commit.",
            })),
            scenarioTraces: [{
                id: "T1",
                requirementIds: ["R1"],
                scenario: "Existing fallback caller",
                trigger: "Call PasskeyContract.fallback",
                conditions: "Default configuration",
                steps: [{ behavior: "PasskeyContract returns true.", referenceIds: ["E1"] }],
                terminalOutcome: { behavior: "Fallback contract preserved.", referenceIds: ["E1"] },
                status: "verified",
                uncertaintyIds: [],
            }],
            assumptions: c4.legacyAssumptions,
            decisionRegister: [],
        };
        f.app.lifecycle.store.artifact(approved.id, "design", approved.current.id, {
            recommendation: "needs clarification",
            reasons: ["Transient Stage 2 timeout on prior run."],
            sourceManifest: expectedManifest,
            evidence: legacyPriorEvidence as unknown as Json,
        });

        const execution = f.app.lifecycle.begin(approved.id, "design", actor, await sourcePins(f.app.lifecycle));
        const calledLabels: string[] = [];
        const stepKeys: string[] = [];
        const context = {
            args: { featureId: approved.id, executionId: execution.id },
            runId: randomUUID(),
            session: { sessionId: execution.sessionId },
            phase: () => undefined,
            log: () => undefined,
            pause: async () => undefined,
            step: async <T>(key: string, producer: () => Promise<T> | T): Promise<T> => {
                stepKeys.push(key);
                return producer();
            },
            agent: async (prompt: string, options?: { label?: string }) => {
                const label = options?.label || "";
                calledLabels.push(label);
                assert.ok(!label.endsWith("Repository evidence"), "Stage-1 Repository evidence must be skipped via native continuation");
                if (label.endsWith("Design author")) {
                    const parsedEvidence = parseEvidenceOutput(
                        legacyPriorEvidence,
                        stage0,
                        expectedManifest,
                    );
                    const d = makeValidDesign(parsedEvidence, stage0.revision);
                    return d;
                }
                if (label.endsWith("Independent design reviewer")) {
                    const parsedEvidence = parseEvidenceOutput(
                        legacyPriorEvidence,
                        stage0,
                        expectedManifest,
                    );
                    const d = makeValidDesign(parsedEvidence, stage0.revision);
                    return makeValidReview(d, digest(parsedEvidence));
                }
                throw new Error(`Unexpected agent call: ${label}\nPrompt tail: ${prompt.slice(-800)}`);
            },
        };

        const outcome = await designRun(context as never) as { outcome: string; artifactId: string; humanApproval: string };
        assert.equal(outcome.outcome, "design_ready_for_review");
        assert.equal(outcome.humanApproval, "pending");
        const savedDesign = f.app.lifecycle.store.latest(created.id, "design");
        assert.ok(savedDesign);
        assert.equal((savedDesign.content as { recommendation?: string }).recommendation, "Ready for human review");
        assert.ok(calledLabels.every((label) => !label.endsWith("Repository evidence")));
        assert.ok(calledLabels.some((label) => label.endsWith("Design author")));
        assert.ok(calledLabels.some((label) => label.endsWith("Independent design reviewer")));
        assert.ok(stepKeys.every((key) => !key.endsWith("-evidence")), "Native continuation skips the Stage-1 evidence step cleanly");
    } finally {
        if (prevHome === undefined) delete process.env.SOFTWARE_FACTORY_HOME;
        else process.env.SOFTWARE_FACTORY_HOME = prevHome;
        if (prevWorkspace === undefined) delete process.env.SOFTWARE_FACTORY_WORKSPACE;
        else process.env.SOFTWARE_FACTORY_WORKSPACE = prevWorkspace;
        f.cleanup();
    }
});

test("Case 5 (pilot2-mixed-config-bindings): switching Settings preserves Feature A Stage-2 read model, surfaces configurationMismatch without active revision run, and retains repo-msal local bindings", async () => {
    const c5 = pilotFixture.cases.pilot2_mixed_config_bindings;
    const repos = pilotFixture.repositories;
    const f = fixture();
    try {
        const sharedProvider = new TeamProvider();
        const app = new Application({ ...f.options, sharedProvider });
        try {
            // Config 1: repo-common, repo-broker, repo-msal
            const config1 = app.lifecycle.store.configure(parseConfiguration({
                boards: c5.boards,
                repositories: {
                    common: {
                        provider: "github",
                        hostname: repos.common!.hostname,
                        slug: repos.common!.slug,
                        baseBranch: "dev",
                        localPath: repos.common!.localPath,
                        account: repos.common!.account,
                    },
                    broker: {
                        provider: "github",
                        hostname: repos.broker!.hostname,
                        slug: repos.broker!.slug,
                        baseBranch: "dev",
                        localPath: repos.broker!.localPath,
                        account: repos.broker!.account,
                    },
                    msal: {
                        provider: "github",
                        hostname: repos.msal!.hostname,
                        slug: repos.msal!.slug,
                        baseBranch: "dev",
                        localPath: repos.msal!.localPath,
                        account: repos.msal!.account,
                    },
                },
            }), actor);

            const featureA = app.execute({
                kind: "create_feature",
                requestId: "pilot2-case5-feature-a",
                input: {
                    title: pilotFixture.feature.title,
                    requirements: [{ id: "R1", text: pilotFixture.feature.requirements[0]!.text }],
                    blockingUnknowns: [],
                },
            }, actor);
            const target = { organization: c5.boards.organization, project: c5.boards.project, workItemId: 9001 };
            const publishCmd = { kind: "publish_feature", featureId: featureA.id, target };
            const preview = await app.preview(publishCmd);
            assert.ok(preview.consentKey);
            await app.submit(publishCmd, actor, { granted: true, revisionId: preview.consentKey, actor });
            const publishedRecord = await sharedProvider.read(target);
            assert.ok(publishedRecord);
            const sharedFeatureId = publishedRecord.snapshot.feature.id;
            const sharedRevisionId = publishedRecord.snapshot.feature.current.id;
            const approveCmd = { kind: "approve_requirements", featureId: sharedFeatureId, expectedRevision: sharedRevisionId };
            const approvePreview = await app.preview(approveCmd);
            await app.submit(approveCmd, actor, { granted: true, revisionId: approvePreview.consentKey || sharedRevisionId, actor });

            // Save completed Stage 2 design artifact under Config 1.
            const designExec = app.lifecycle.begin(sharedFeatureId, "design", actor);
            app.lifecycle.store.updateExecution(sharedFeatureId, designExec.id, { status: "completed", phase: "design_saved" });
            const designArt = app.lifecycle.store.artifact(sharedFeatureId, "design", sharedRevisionId, {
                recommendation: "Ready for human review",
                design: { summary: "Approved passkey fallback design under Config 1." },
                reviews: [{ status: "approved", review: { findings: [] } }],
            });

            // Switch Settings to Config 2: repo-common, repo-broker, repo-authenticator (dropping repo-msal).
            const config2 = app.lifecycle.store.configure(parseConfiguration({
                boards: c5.boards,
                repositories: {
                    common: {
                        provider: "github",
                        hostname: repos.common!.hostname,
                        slug: repos.common!.slug,
                        baseBranch: "dev",
                        localPath: c5.config2Paths.common,
                        account: c5.config2Paths.commonAccount,
                    },
                    broker: {
                        provider: "github",
                        hostname: repos.broker!.hostname,
                        slug: repos.broker!.slug,
                        baseBranch: "dev",
                        localPath: c5.config2Paths.broker,
                        account: c5.config2Paths.brokerAccount,
                    },
                    authenticator: {
                        provider: "ado",
                        hostname: repos.authenticator!.hostname,
                        slug: repos.authenticator!.slug,
                        baseBranch: "main",
                        localPath: c5.config2Paths.authenticator,
                        account: "",
                    },
                },
            }), actor);
            assert.notEqual(config2.id, config1.id);

            // (a) Dashboard read model preserves Feature A's Stage 2 state & configurationMismatch without claiming an active revision run.
            const viewA = app.cachedFeature(sharedFeatureId);
            assert.equal(viewA.lifecycleStatus, "design_review");
            assert.equal(viewA.currentArtifacts.design, null, "currentArtifacts stays strictly bound to active config");
            assert.ok(viewA.factory.artifacts.some((a) => a.id === designArt.id && a.kind === "design"));
            assert.ok(viewA.configurationMismatch);
            assert.equal(viewA.configurationMismatch.code, "shared_mapping_required");
            assert.equal(viewA.configurationMismatch.sharedConfigurationId, config1.id);
            assert.equal(viewA.configurationMismatch.localConfigurationId, config2.id);
            assert.equal(viewA.currentProgress, null, "Dashboard must not falsely claim an active revision run after config switch");
            assert.equal(
                viewA.factory.executions.some((e) => e.status === "starting" || e.status === "running"),
                false,
            );

            // (b) Loading historical Config 1 still resolves repo-msal's localPath & account from factory_local_repo_bindings.
            const historicalConfig1 = app.lifecycle.store.configuration(config1.id);
            assert.ok(historicalConfig1);
            assert.equal(historicalConfig1.value.repositories.msal?.localPath, repos.msal!.localPath);
            assert.equal(historicalConfig1.value.repositories.msal?.account, repos.msal!.account);
            assert.equal(historicalConfig1.value.repositories.common?.localPath, c5.config2Paths.common);
            assert.equal(historicalConfig1.value.repositories.common?.account, c5.config2Paths.commonAccount);
        } finally {
            app.close();
        }
    } finally {
        f.cleanup();
    }
});
