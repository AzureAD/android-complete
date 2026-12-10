// Copyright (c) Microsoft Corporation. All rights reserved.

import assert from "node:assert/strict";
import test from "node:test";
import type { ElicitationParams, ElicitationResult } from "@github/copilot-sdk";
import { createChatTools, type ChatHost } from "../chat/tools.ts";
import { requestDecision } from "../chat/confirmation.ts";
import { object } from "../core/contracts.ts";
import { decisionMessage, describeDecision } from "../core/decisions.ts";
import { nextStep } from "../core/progress.ts";
import { actor, transportFixture as fixture, requirements } from "./helpers.ts";

test("publishing confirmation says plainly what will be shared and where", () => {
    const f = fixture();
    try {
        const feature = f.app.execute({ kind: "create_feature", requestId: "publish-copy", input: requirements() }, actor);
        const draftNext = nextStep(f.app.lifecycle.store.view(feature.id), []);
        assert.match(draftNext.description, /existing ADO Feature ID/i);
        assert.match(draftNext.description, /create a new ADO Feature/i);
        assert.match(draftNext.description, /create:\s*true/);

        const decision = describeDecision(f.app, { kind: "publish_feature", featureId: feature.id }, {
            feature: { title: feature.current.title, number: feature.current.number },
            target: { organization: "IdentityDivision", project: "Engineering", workItemId: 3802483 },
            effect: "Internal scope metadata.",
        });
        const message = decisionMessage(decision);
        assert.match(message, /^Publish this draft\?/);
        assert.match(message, /Draft revision 1/);
        assert.match(message, /Save this draft to ADO Feature 3802483 \(IdentityDivision\/Engineering\) so your team can access it\./);
        assert.match(message, /does not approve the scope or start design/i);
        assert.ok(!message.includes("successor"));
        assert.ok(!message.includes("historical approval"));

        const createDecision = describeDecision(f.app, { kind: "publish_feature", featureId: feature.id }, {
            feature: { title: feature.current.title, number: feature.current.number },
            target: { organization: "IdentityDivision", project: "Engineering", create: true },
            effect: "Create a new ADO Feature and publish.",
        });
        const createMessage = decisionMessage(createDecision);
        assert.match(createMessage, /^Publish this draft\?/);
        assert.match(createMessage, /a new ADO Feature in IdentityDivision\/Engineering/);
        assert.match(createMessage, /does not approve the scope or start design/i);
    } finally { f.cleanup(); }
});

test("connection confirmation shows repository and ADO targets in readable form", () => {
    const f = fixture();
    try {
        const decision = describeDecision(f.app, { kind: "configure" }, {
            repositories: {
                broker: { hostname: "msft.ghe.com", slug: "security/ad-accounts-for-android", baseBranch: "dev", account: "shjameel", localPath: "broker" },
                common: { hostname: "github.com", slug: "AzureAD/microsoft-authentication-library-common-for-android", baseBranch: "dev", account: "shahzaibj", localPath: "common" },
            },
            referenceRepositories: {
                msal: { hostname: "github.com", slug: "example/msal", baseBranch: "dev", account: "reader", localPath: "msal" },
            },
            boards: { organization: "IdentityDivision", project: "Engineering", areaPath: "AndroidM" },
        });
        const message = decisionMessage(decision);
        assert.match(message, /^Save these project connections\?/);
        assert.match(message, /broker: msft\.ghe\.com\/security\/ad-accounts-for-android; branch dev; account shjameel; local folder broker/);
        assert.match(message, /common: github\.com\/AzureAD\/microsoft-authentication-library-common-for-android; branch dev; account shahzaibj; local folder common/);
        assert.match(message, /ADO backlog: IdentityDivision\/Engineering; area AndroidM/);
        assert.match(message, /msal \(read-only reference, not a delivery target\): github.com\/example\/msal/);
        assert.match(message, /No credentials or ADO work items are changed/);
    } finally { f.cleanup(); }
});

test("connection confirmation renders a concise diff when updating an existing saved configuration", () => {
    const f = fixture();
    try {
        f.app.lifecycle.configure({
            repositories: {
                broker: { provider: "github", hostname: "msft.ghe.com", slug: "example/broker", baseBranch: "dev", account: "user-ghe", localPath: "broker" },
                common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev", account: "user-gh", localPath: "common" },
            },
            referenceRepositories: {
                msal: { provider: "github", hostname: "github.com", slug: "example/msal", baseBranch: "dev", account: "user-ref", localPath: "msal" },
            },
            boards: { organization: "example-org", project: "Engineering", workItemType: "Product Backlog Item", areaPath: "Engineering\\Client", iterationPath: "Engineering\\Current", assignee: "", parentId: null },
            delivery: { mode: "local", maxReviewRounds: 3 },
        }, actor);

        const updated = describeDecision(f.app, { kind: "configure" }, {
            repositories: {
                broker: { provider: "github", hostname: "msft.ghe.com", slug: "example/broker", baseBranch: "dev", account: "user-ghe", localPath: "broker" },
                common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "main", account: "user-gh", localPath: "common" },
            },
            referenceRepositories: {
                authenticator: { provider: "ado", hostname: "dev.azure.com", slug: "example-org/Engineering/authenticator", baseBranch: "working", account: "", localPath: "authenticator" },
            },
            boards: { organization: "example-org", project: "Engineering", workItemType: "Product Backlog Item", areaPath: "Engineering\\Mobile", iterationPath: "Engineering\\Current", assignee: "", parentId: null },
            delivery: { mode: "remote", maxReviewRounds: 3 },
        });
        const updateMessage = decisionMessage(updated);
        assert.match(updateMessage, /^Update project connections\?/);
        assert.equal(updated.approveLabel, "Update connections");
        assert.match(updateMessage, /Changed repository common: baseBranch dev -> main/);
        assert.match(updateMessage, /Added reference repository authenticator/);
        assert.match(updateMessage, /Removed reference repository msal/);
        assert.match(updateMessage, /ADO backlog changed: areaPath Engineering\\Client -> Engineering\\Mobile/);
        assert.match(updateMessage, /Delivery changed: mode local -> remote/);
        assert.ok(!updateMessage.includes("broker"), "unchanged repositories must be omitted from the update diff");

        const identical = describeDecision(f.app, { kind: "configure" }, {
            repositories: {
                broker: { provider: "github", hostname: "msft.ghe.com", slug: "example/broker", baseBranch: "dev", account: "user-ghe", localPath: "broker" },
                common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev", account: "user-gh", localPath: "common" },
            },
            referenceRepositories: {
                msal: { provider: "github", hostname: "github.com", slug: "example/msal", baseBranch: "dev", account: "user-ref", localPath: "msal" },
            },
            boards: { organization: "example-org", project: "Engineering", workItemType: "Product Backlog Item", areaPath: "Engineering\\Client", iterationPath: "Engineering\\Current", assignee: "", parentId: null },
            delivery: { mode: "local", maxReviewRounds: 3 },
        });
        assert.match(decisionMessage(identical), /No connection changes detected\./);
    } finally { f.cleanup(); }
});

test("scope confirmation is short and labeled; full requirements stay available without approval", async () => {
    const f = fixture();
    let prompt: ElicitationParams | undefined;
    let response: ElicitationResult = { action: "accept", content: { decision: "review" } };
    const host: ChatHost = {
        sessionId: actor.sessionId!, capabilities: { ui: { elicitation: true } },
        ui: {
            confirm: async () => { throw new Error("The generic confirmed checkbox must not be used by a form-capable host."); },
            elicitation: async (request) => { prompt = request; return response; },
        },
    };
    try {
        const criteria = Array.from({ length: 14 }, (_, index) => ({ id: `R${index + 1}`, text: `Criterion ${index + 1}: ${"Preserve the reviewed compatibility constraint. ".repeat(6)}` }));
        const feature = f.app.execute({ kind: "create_feature", requestId: "readable-decision",
            input: { ...requirements(), requirements: criteria, designTasks: ["Design a bounded cache without dropping active cooldowns."] } }, actor);
        const toolsForReview = createChatTools(() => f.app, () => host);
        const tool = toolsForReview.find((entry) => entry.name === "software_factory_approve_requirements")!;
        const args = { featureId: feature.id, expectedRevision: feature.current.id };
        const result = await tool.handler(args, { sessionId: host.sessionId, toolCallId: "scope-review" });
        assert.ok(prompt);
        assert.match(prompt.message, /^Approve feature scope/);
        assert.match(prompt.message, /Scope revision 1/);
        assert.ok(prompt.message.length < 900);
        assert.ok(!prompt.message.includes(feature.id) && !prompt.message.includes(feature.current.id));
        assert.ok(!prompt.message.includes("Scope hash") && !prompt.message.includes('"requirements"'));
        const decision = prompt.requestedSchema.properties.decision;
        assert.ok(decision && decision.type === "string" && "oneOf" in decision);
        assert.equal(decision.title, "Action");
        assert.equal(decision.default, "approve");
        assert.equal(decision.oneOf[0]?.const, "approve");
        assert.ok(decision.oneOf.some((option) => option.title === "Approve scope"));
        assert.ok(decision.oneOf.some((option) => option.title === "Review full details in chat"));
        assert.deepEqual(Object.keys(prompt.requestedSchema.properties), ["decision"]);
        assert.ok(result && typeof result === "object" && "outcome" in result && result.outcome === "review_required" && "review" in result);
        assert.equal(typeof result.review, "string");
        for (const criterion of feature.current.requirements) assert.ok(String(result.review).includes(criterion.text), "the opt-in review may not truncate scope");
        assert.ok(String(result.review).includes("Design a bounded cache"));
        assert.equal(f.app.registry.get(feature.id).approvals.length, 0);
        const nextAction = object(object(result, "Review result").nextAction, "Next action");
        assert.equal(nextAction.tool, "software_factory_decide_after_review");
        assert.equal(f.app.lifecycle.store.view(feature.id).currentProgress?.status, "waiting_for_user");
        response = { action: "accept", content: { decision: "approve" } };
        const decisionTool = toolsForReview.find((entry) => entry.name === "software_factory_decide_after_review")!;
        await decisionTool.handler(nextAction.arguments, { sessionId: host.sessionId, toolCallId: "scope-approval" });
        assert.equal(f.app.registry.get(feature.id).approvals[0]?.actor.reference, "scope-approval");
        assert.equal(f.app.lifecycle.store.state(feature.id).executions.length, 0);
    } finally { f.cleanup(); }
});

test("cancel, decline and Not now cannot authorize a scope, and malformed host data fails explicitly", async () => {
    const f = fixture();
    try {
        const feature = f.app.execute({ kind: "create_feature", requestId: "decision-options", input: requirements() }, actor);
        const decision = f.app.prepare({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }).decision!;
        assert.equal(await requestDecision({ confirm: async () => true, elicitation: async () => ({ action: "cancel" }) }, decision), "cancelled");
        for (const result of [
            { action: "decline", content: { decision: "approve" } },
            { action: "accept", content: { decision: "not_now" } },
        ] as ElicitationResult[]) {
            assert.equal(await requestDecision({ confirm: async () => true, elicitation: async () => result }, decision), "not_now");
        }
        await assert.rejects(() => requestDecision({
            confirm: async () => true, elicitation: async () => ({ action: "accept", content: { confirmed: true } }),
        }, decision), /no valid user decision/);
        assert.equal(f.app.registry.get(feature.id).approvals.length, 0);
    } finally { f.cleanup(); }
});

test("host cancel is distinguished from user decline or explicit Not now without granting approval", async () => {
    const f = fixture();
    try {
        const feature = f.app.execute({ kind: "create_feature", requestId: "cancel-vs-decline", input: requirements() }, actor);
        const args = { featureId: feature.id, expectedRevision: feature.current.id };
        const runWithResponse = async (response: ElicitationResult, toolCallId: string) => {
            const host: ChatHost = {
                sessionId: actor.sessionId!,
                capabilities: { ui: { elicitation: true } },
                ui: { confirm: async () => { throw new Error("Use elicitation."); }, elicitation: async () => response },
            };
            const approve = createChatTools(() => f.app, () => host).find((entry) => entry.name === "software_factory_approve_requirements")!;
            return await approve.handler(args, { sessionId: host.sessionId, toolCallId }) as Record<string, unknown>;
        };

        const cancelled = await runWithResponse({ action: "cancel" }, "host-cancel");
        assert.equal(cancelled.outcome, "not_approved");
        assert.equal(cancelled.cancelled, true);
        assert.equal(cancelled.retryViaAskUser, true);
        assert.equal(typeof cancelled.decisionTitle, "string");
        assert.ok(String(cancelled.decisionTitle).length > 0);
        assert.match(String(cancelled.message), /host cancelled or could not display/i);
        assert.match(String(cancelled.message), /ask_user/i);
        assert.match(String(cancelled.message), /Open confirmation form/);
        assert.match(String(cancelled.message), /Pause for now/);
        assert.doesNotMatch(String(cancelled.message), /Paused on the user's choice/);
        const afterCancel = f.app.lifecycle.store.view(feature.id);
        assert.equal(afterCancel.currentProgress?.status, "waiting_for_user");
        assert.match(afterCancel.currentProgress?.summary ?? "", /Waiting for you to return to open the confirmation form/i);
        assert.match(afterCancel.currentProgress?.summary ?? "", /Nothing new was approved or started/i);
        assert.match(afterCancel.currentProgress?.requestId ?? "", /:decision-cancelled$/);
        assert.equal(afterCancel.approvals.length, 0);

        let resolveDeferredCancel!: (value: ElicitationResult) => void;
        const deferredCancelHost: ChatHost = {
            sessionId: actor.sessionId!,
            capabilities: { ui: { elicitation: true } },
            ui: {
                confirm: async () => { throw new Error("Use elicitation."); },
                elicitation: () => new Promise<ElicitationResult>((resolve) => { resolveDeferredCancel = resolve; }),
            },
        };
        const deferredApprove = createChatTools(() => f.app, () => deferredCancelHost, { decisionWaitMs: 0 })
            .find((entry) => entry.name === "software_factory_approve_requirements")!;
        const pending = await deferredApprove.handler(args, { sessionId: deferredCancelHost.sessionId, toolCallId: "deferred-host-cancel" }) as Record<string, unknown>;
        assert.equal(pending.outcome, "decision_pending");
        resolveDeferredCancel({ action: "cancel" });
        await new Promise((resolve) => setTimeout(resolve, 25));
        const afterDeferredCancel = f.app.lifecycle.store.view(feature.id);
        assert.equal(afterDeferredCancel.currentProgress?.status, "idle");
        assert.match(afterDeferredCancel.currentProgress?.requestId ?? "", /:decision-cancelled$/);
        assert.equal(afterDeferredCancel.approvals.length, 0);

        for (const [response, callId] of [
            [{ action: "decline", content: { decision: "approve" } } as ElicitationResult, "user-decline"],
            [{ action: "accept", content: { decision: "not_now" } } as ElicitationResult, "user-not-now"],
        ] as const) {
            const paused = await runWithResponse(response, callId);
            assert.equal(paused.outcome, "not_approved");
            assert.equal("cancelled" in paused, false);
            assert.equal("retryViaAskUser" in paused, false);
            assert.match(String(paused.message), /Paused on the user's choice/);
            const state = f.app.lifecycle.store.view(feature.id);
            assert.equal(state.currentProgress?.status, "idle");
            assert.match(state.currentProgress?.requestId ?? "", /:decision-paused$/);
            assert.equal(state.approvals.length, 0);
        }
    } finally { f.cleanup(); }
});

test("a scope edit while the labeled form is open invalidates the response", async () => {
    const f = fixture();
    try {
        const feature = f.app.execute({ kind: "create_feature", requestId: "stale-readable-decision", input: requirements() }, actor);
        const host: ChatHost = {
            sessionId: actor.sessionId!, capabilities: { ui: { elicitation: true } },
            ui: { confirm: async () => { throw new Error("Use the form."); }, elicitation: async () => {
                f.app.execute({ kind: "revise_requirements", featureId: feature.id, expectedRevision: feature.current.id, input: { ...requirements(), title: "Changed during review" } }, actor);
                return { action: "accept", content: { decision: "approve" } };
            } },
        };
        const tool = createChatTools(() => f.app, () => host).find((entry) => entry.name === "software_factory_approve_requirements")!;
        await assert.rejects(async () => tool.handler({ featureId: feature.id, expectedRevision: feature.current.id },
            { sessionId: host.sessionId, toolCallId: "stale-form" }), /current requirements revision/);
        assert.equal(f.app.registry.get(feature.id).approvals.length, 0);
    } finally { f.cleanup(); }
});

test("an unchanged approved scope is not re-confirmed and execution permission remains separate", async () => {
    const f = fixture();
    let confirmations = 0;
    const host: ChatHost = {
        sessionId: actor.sessionId!, capabilities: { ui: { elicitation: true } },
        ui: { confirm: async () => { confirmations++; return true; } },
    };
    try {
        const feature = f.app.execute({ kind: "create_feature", requestId: "scope-once", input: requirements() }, actor);
        const tools = createChatTools(() => f.app, () => host);
        const approve = tools.find((entry) => entry.name === "software_factory_approve_requirements")!;
        const args = { featureId: feature.id, expectedRevision: feature.current.id };
        await approve.handler(args, { sessionId: host.sessionId, toolCallId: "approve-once" });
        const repeated = await approve.handler(args, { sessionId: host.sessionId, toolCallId: "approve-again" });
        assert.ok(repeated && typeof repeated === "object" && "outcome" in repeated && repeated.outcome === "already_approved");
        assert.equal(confirmations, 1);
        assert.equal(f.app.registry.get(feature.id).approvals.length, 1);
        const start = f.app.prepare({ kind: "start_workflow", featureId: feature.id, workflow: "design" });
        assert.ok(start.consentKey);
        assert.equal(start.decision?.title, "Start design work");
        assert.match(start.confirmation!, /Copilot allowance/);
        assert.match(start.confirmation!, /Does not change code/);
        assert.equal(f.app.lifecycle.store.state(feature.id).executions.length, 0);
    } finally { f.cleanup(); }
});

test("design gate and review presentation accept Ready for human review and surface canonical decisionRegister entries", () => {
    const f = fixture();
    try {
        const feature = f.app.execute({ kind: "create_feature", requestId: "ready-for-human-review", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        f.app.lifecycle.store.artifact(feature.id, "design", feature.current.id, {
            recommendation: "Ready for human review",
            decisionRegister: [
                { id: "D1", category: "design-acceptance", status: "open", owner: "Platform owner", question: "Approve default-off isolation?" },
                { id: "L1", category: "release-check", status: "open", owner: "Telemetry owner", question: "Validate KQL queries in enabled cohort." },
            ],
            design: {
                sections: { overview: "Readable design summary." },
                changes: [{ id: "C1", classification: "new-feature", implementation: "required", requirementIds: ["R1"], requestedDelta: "Add flag-gated path." }],
                assumptions: [],
                decisionRegister: [],
            },
        });
        const gate = f.app.lifecycle.gate(feature.id, "design");
        assert.equal(gate.ready, true);
        assert.deepEqual(gate.blockers, []);
        const prepared = f.app.prepare({ kind: "approve_stage", featureId: feature.id, stage: "design", approved: true, expectedScopeHash: gate.scopeHash });
        assert.match(prepared.decision!.review, /Gate recommendation: Ready for human review/);
        assert.match(prepared.decision!.review, /D1 \[design-acceptance\]: Approve default-off isolation\?/);
        assert.match(prepared.decision!.review, /L1 \[release-check\]: Validate KQL queries in enabled cohort\./);
        assert.throws(
            () => f.app.prepare({ kind: "start_workflow", featureId: feature.id, workflow: "design" }),
            /revision_request_required|current design already exists/,
        );
    } finally { f.cleanup(); }
});

test("repeating an approved design gate is a receipt read, not another confirmation or a new decision", async () => {
    const f = fixture();
    let confirmations = 0;
    try {
        const feature = f.app.execute({ kind: "create_feature", requestId: "design-once", input: requirements() }, actor);
        f.app.lifecycle.store.artifact(feature.id, "design", feature.current.id, { recommendation: "GO to Planning" });
        const gate = f.app.lifecycle.gate(feature.id, "design");
        const host: ChatHost = { sessionId: actor.sessionId!, capabilities: { ui: { elicitation: true } }, ui: { confirm: async () => { confirmations++; return true; } } };
        const tool = createChatTools(() => f.app, () => host).find((entry) => entry.name === "software_factory_command")!;
        const input = { command: { kind: "approve_stage", featureId: feature.id, stage: "design", approved: true, expectedScopeHash: gate.scopeHash } };
        await tool.handler(input, { sessionId: host.sessionId, toolCallId: "approve-design-once" });
        const repeated = await tool.handler(input, { sessionId: host.sessionId, toolCallId: "read-design-approval" });
        assert.ok(repeated && typeof repeated === "object" && "outcome" in repeated && repeated.outcome === "already_approved");
        assert.equal(confirmations, 1);
        assert.equal(f.app.lifecycle.store.state(feature.id).decisions.length, 1);
    } finally { f.cleanup(); }
});

test("design, plan, and supersede_execution reviews stay bounded and readable even with large evidence and trace transcripts while preserving exact consentKey", () => {
    const f = fixture();
    try {
        f.app.lifecycle.configure({
            repositories: { common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev", account: "test-account", localPath: "." } },
            boards: { organization: "example", project: "Engineering", workItemType: "Product Backlog Item", areaPath: "Engineering\\Client", iterationPath: "Engineering\\Current", assignee: "", parentId: null },
        }, actor);
        const feature = f.app.execute({ kind: "create_feature", requestId: "bounded-stage-reviews", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const hugeEvidence = Array.from({ length: 40 }, (_, idx) => ({ id: `E${idx}`, summary: "X".repeat(2500) }));
        const designArtifact = f.app.lifecycle.store.artifact(feature.id, "design", feature.current.id, {
            recommendation: "GO to Planning",
            sourceManifest: [{ repository: "broker", revision: "a".repeat(40) }],
            evidence: { findings: hugeEvidence },
            availableEvidence: hugeEvidence,
            reviews: [{ verdict: "approve", transcript: "Y".repeat(40_000) }],
            design: {
                sections: { overview: "Clear throttling overview.", rollout: "Guarded rollout." },
                changes: [{ id: "C1", classification: "behavior", implementation: "broker", requirementIds: ["R1"], requestedDelta: "Honor Retry-After." }],
                assumptions: ["eSTS returns standard Retry-After."],
                openDecisions: [],
                blockingUnknowns: [],
            },
        });
        const designGate = f.app.lifecycle.gate(feature.id, "design");
        const designPrepared = f.app.prepare({ kind: "approve_stage", featureId: feature.id, stage: "design", approved: true, expectedScopeHash: designGate.scopeHash });
        assert.ok(designPrepared.decision!.review.length < 4_000, `Expected bounded design review, got ${designPrepared.decision!.review.length}`);
        assert.match(designPrepared.decision!.review, /Clear throttling overview/);
        assert.match(designPrepared.decision!.review, /Honor Retry-After/);
        assert.ok(designPrepared.decision!.review.includes(designGate.scopeHash));

        f.app.lifecycle.decide(feature.id, "design", designGate.scopeHash, true, actor);
        f.app.lifecycle.store.artifact(feature.id, "plan", feature.current.id, {
            summary: "Two-repo rollout.",
            items: [{
                id: "PBI-1", title: "Add Common contract", repository: "common", dependsOn: [],
                requirementIds: ["R1"], description: "Add shared throttle entry.",
                acceptanceCriteria: ["Preserves Retry-After"], files: ["ThrottleCache.kt"], tests: ["ThrottleCacheTest"],
            }],
            blockingUnknowns: [],
            reviewHistory: Array.from({ length: 3 }, (_, idx) => ({ round: idx + 1, rawCandidate: "Z".repeat(35_000) })),
        }, designArtifact.id);
        const planGate = f.app.lifecycle.gate(feature.id, "plan");
        const planPrepared = f.app.prepare({ kind: "approve_stage", featureId: feature.id, stage: "plan", approved: true, expectedScopeHash: planGate.scopeHash });
        assert.ok(planPrepared.decision!.review.length < 4_000, `Expected bounded plan review, got ${planPrepared.decision!.review.length}`);
        assert.match(planPrepared.decision!.review, /PBI-1: Add Common contract/);
        assert.ok(planPrepared.decision!.review.includes(planGate.scopeHash));

        const stuck = f.app.lifecycle.begin(feature.id, "check", actor);
        f.app.lifecycle.store.change(feature.id, (state) => {
            const target = state.executions.find((entry) => entry.id === stuck.id)!;
            target.trace = Array.from({ length: 50 }, (_, idx) => ({
                id: `trace-${idx}`,
                kind: "tool_call" as const,
                timestamp: new Date().toISOString(),
                status: "completed" as const,
                detail: `read ${idx}`,
                outputPreview: "T".repeat(2000),
            }));
        });
        const supersedePrepared = f.app.prepare({
            kind: "supersede_execution", featureId: feature.id, executionId: stuck.id, reason: "Session exited",
        });
        assert.ok(supersedePrepared.decision!.review.length < 2_500, `Expected bounded supersede review, got ${supersedePrepared.decision!.review.length}`);
        assert.match(supersedePrepared.decision!.review, /Recorded trace entries: 50/);
        assert.ok(supersedePrepared.consentKey);

        f.app.lifecycle.decide(feature.id, "plan", planGate.scopeHash, true, actor);
        f.app.lifecycle.store.artifact(feature.id, "monitor", feature.current.id, {
            observedAt: new Date().toISOString(),
            items: [{ key: "PBI-1", adoId: 1001, title: "Add Common contract", repository: "common", status: "Resolved", url: "https://dev.azure.com/example/Engineering/_workitems/edit/1001" }],
            prs: [{ key: "PBI-1", repository: "example/common", number: 42, url: "https://github.com/example/common/pull/42", status: "merged", head: "a".repeat(40), checks: "passing", title: "Add Common contract", baseBranch: "dev", workItemIds: [1001] }],
            validation: [{ itemId: "PBI-1", criterion: "Preserves Retry-After", status: "addressed", evidence: "Verified in ThrottleCacheTest." }],
            reviews: [{ itemId: "PBI-1", head: "a".repeat(40), round: 1, maxRounds: 3, pass: true, status: "approved", findings: [], suggestedFeedback: null }],
            errors: [],
            delivered: true,
        }, f.app.lifecycle.store.latest(feature.id, "plan")!.id);
        const completeGate = f.app.lifecycle.gate(feature.id, "complete");
        const completePrepared = f.app.prepare({ kind: "approve_stage", featureId: feature.id, stage: "complete", approved: true, expectedScopeHash: completeGate.scopeHash });
        assert.ok(completePrepared.decision!.review.length < 2_500);
        assert.match(completePrepared.decision!.review, /Feature completion approval review/);
        assert.match(completePrepared.decision!.review, /example\/common#42/);
        assert.ok(completePrepared.decision!.review.includes(completeGate.scopeHash));
    } finally { f.cleanup(); }
});

test("native SDK elicitation carries the readable choice schema without starting agents or granting approval", async () => {
    const f = fixture();
    const { createClient, sessionConfiguration } = await import("../runtime/host.ts");
    const client = createClient(f.workspace, f.directory);
    let timer: NodeJS.Timeout | undefined;
    try {
        await client.start();
        let captured: ElicitationParams | undefined;
        const session = await client.createSession({
            ...sessionConfiguration(f.workspace, "Readable decision transport fixture"),
            availableTools: [], requestExtensions: false, enableConfigDiscovery: false,
            onElicitationRequest: (request) => {
                captured = { message: request.message, requestedSchema: request.requestedSchema! };
                return { action: "accept", content: { decision: "review" } };
            },
        });
        const feature = f.app.execute({ kind: "create_feature", requestId: "native-readable-form", input: requirements() }, actor);
        const decision = f.app.prepare({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }).decision!;
        const result = await Promise.race([
            requestDecision(session.ui, decision),
            new Promise<never>((_resolve, reject) => { timer = setTimeout(() => reject(new Error("Native decision transport timed out.")), 20_000); }),
        ]);
        assert.equal(result, "review");
        assert.ok(captured);
        assert.match(captured.message, /^Approve feature scope/);
        assert.deepEqual(Object.keys(captured.requestedSchema.properties), ["decision"]);
        assert.equal(f.app.registry.get(feature.id).approvals.length, 0);
        assert.equal(f.app.lifecycle.store.state(feature.id).executions.length, 0);
    } finally {
        if (timer) clearTimeout(timer);
        const errors = await client.stop();
        f.cleanup();
        if (errors.length) throw new AggregateError(errors, "Decision transport fixture cleanup failed.");
    }
});

test("planApprovalReview includes full planMarkdown verbatim without 1200-char truncation", () => {
    const f = fixture();
    try {
        f.app.lifecycle.configure({
            repositories: { common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch: "dev", account: "test-account", localPath: "." } },
            boards: { organization: "example", project: "Engineering", workItemType: "Product Backlog Item", areaPath: "Engineering\\Client", iterationPath: "Engineering\\Current", assignee: "", parentId: null },
        }, actor);
        const feature = f.app.execute({ kind: "create_feature", requestId: "full-plan-markdown-review", input: requirements() }, actor);
        f.app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
            { granted: true, revisionId: feature.current.id, actor });
        const designArtifact = f.app.lifecycle.store.artifact(feature.id, "design", feature.current.id, {
            recommendation: "Ready for human review",
            design: { title: "Test design", summary: "Summary", markdown: "# Design\nDetails.", targetRepos: ["common"], assumptions: [], openDecisions: [], blockingUnknowns: [] },
        });
        const designGate = f.app.lifecycle.gate(feature.id, "design");
        f.app.lifecycle.decide(feature.id, "design", designGate.scopeHash, true, actor);

        const tailMarker = "FINAL-UNTRUNCATED-PLAN-MARKER-98765";
        const longPlanMarkdown = `# Full Implementation Plan\n\n${"Detailed PBI sequencing and rollout rationale. ".repeat(40)}\n\n## Final Verification\n${tailMarker}`;
        assert.ok(longPlanMarkdown.length > 1_200, "fixture planMarkdown must exceed 1,200 characters");
        f.app.lifecycle.store.artifact(feature.id, "plan", feature.current.id, {
            summary: "Multi-step rollout.",
            planMarkdown: longPlanMarkdown,
            items: [{
                id: "PBI-1", title: "Add Common contract", repository: "common", dependsOn: [],
                requirementIds: ["R1"], description: "Add shared contract.",
                acceptanceCriteria: ["Preserves contract"], files: ["Contract.kt"], tests: ["./gradlew :common:testLocalDebugUnitTest"],
            }],
            blockingUnknowns: [],
        }, designArtifact.id);
        const planGate = f.app.lifecycle.gate(feature.id, "plan");
        const prepared = f.app.prepare({
            kind: "approve_stage", featureId: feature.id, stage: "plan", approved: true, expectedScopeHash: planGate.scopeHash,
        });
        assert.ok(prepared.decision!.review.includes(longPlanMarkdown), "decision.review must include complete planMarkdown verbatim");
        assert.ok(prepared.decision!.review.includes(tailMarker));
        assert.doesNotMatch(prepared.decision!.review, /truncated for readability/i);
    } finally { f.cleanup(); }
});
