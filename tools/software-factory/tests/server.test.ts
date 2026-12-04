// Copyright (c) Microsoft Corporation. All rights reserved.

import assert from "node:assert/strict";
import { existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import http from "node:http";
import path from "node:path";
import test from "node:test";
import {
    databasePathHash,
    findRunningStudioInstance,
    startServer,
    studioInstanceLockPath,
    studioStartupClaimPath,
    workspacePathHash,
    type StudioInstanceIdentity,
} from "../server/server.ts";
import { Application } from "../core/application.ts";
import { buildFeatureContextPack, type QaResponder } from "../server/qa.ts";
import { MAX_COMMAND_BYTES } from "../core/contracts.ts";
import { actor, transportFixture as fixture, requirements } from "./helpers.ts";

async function setup(qaResponder?: QaResponder) {
    const f = fixture();
    const assets = path.join(f.directory, "assets");
    mkdirSync(assets);
    writeFileSync(path.join(assets, "index.html"), "<!doctype html><title>Software Factory</title>");
    const server = await startServer({ application: f.app, assets, qaResponder });
    const bootstrap = await fetch(`${server.url}/api/session`);
    const cookie = bootstrap.headers.get("set-cookie")?.split(";")[0];
    assert.ok(cookie);
    const session = await bootstrap.json() as { csrf: string };
    const headers = { Cookie: cookie, Origin: server.url, "Content-Type": "application/json", "X-Software-Factory-CSRF": session.csrf };
    return { ...f, server, headers, cleanup: async () => { await server.close(); f.cleanup(); } };
}

test("UI HTTP commands and chat/core reads share exact revisions and approval rules", async () => {
    const f = await setup();
    try {
        const response = await fetch(`${f.server.url}/api/commands`, {
            method: "POST", headers: f.headers,
            body: JSON.stringify({ kind: "create_feature", requestId: "web-request", input: requirements() }),
        });
        assert.equal(response.status, 200);
        const feature = f.app.registry.list()[0];
        assert.ok(feature);
        const command = { kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id };
        const preview = f.app.prepare(command);
        const approval = await fetch(`${f.server.url}/api/commands`, {
            method: "POST", headers: { ...f.headers, "X-Software-Factory-Scope": preview.consentKey! },
            body: JSON.stringify(command),
        });
        assert.equal(approval.status, 200);
        assert.equal(f.app.registry.get(feature.id).status, "ready_for_design");
        f.app.execute({
            kind: "revise_requirements", featureId: feature.id, expectedRevision: feature.current.id,
            input: { ...requirements(), title: "Changed in chat" },
        }, actor);
        const stale = await fetch(`${f.server.url}/api/commands`, {
            method: "POST", headers: f.headers,
            body: JSON.stringify({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }),
        });
        assert.equal(stale.status, 409);
        const result = await fetch(`${f.server.url}/api/features`, { headers: f.headers });
        const payload = await result.json() as { features: unknown[] };
        assert.deepEqual(payload.features, f.app.registry.list().map((entry) => f.app.lifecycle.store.view(entry.id)));
    } finally { await f.cleanup(); }
});

test("HTTP requires local host/origin, session cookie and anti-forgery token", async () => {
    const f = await setup();
    try {
        const body = JSON.stringify({ kind: "create_feature", requestId: "rejected", input: requirements() });
        const cases = [
            { ...f.headers, Origin: "https://example.com" },
            { ...f.headers, "X-Software-Factory-CSRF": "" },
            { ...f.headers, Cookie: "" },
        ];
        for (const headers of cases) {
            const response = await fetch(`${f.server.url}/api/commands`, { method: "POST", headers, body });
            assert.ok([401, 403].includes(response.status));
        }
        const wrongHost = await new Promise<number>((resolve, reject) => {
            const request = http.request(`${f.server.url}/api/features`, {
                headers: { ...f.headers, Host: "attacker.example" },
            }, (response) => { response.resume(); resolve(response.statusCode || 0); });
            request.on("error", reject);
            request.end();
        });
        assert.equal(wrongHost, 403);
        assert.equal(f.app.registry.list().length, 0);
        const forged = await fetch(`${f.server.url}/api/commands`, {
            method: "POST", headers: f.headers, body: JSON.stringify({ kind: "create_feature", requestId: "forged", input: requirements(), actor: { channel: "chat" } }),
        });
        assert.equal(forged.status, 400);
        const malformed = await fetch(`${f.server.url}/api/commands`, { method: "POST", headers: f.headers, body: "{" });
        assert.equal(malformed.status, 400);
        const crossSite = await fetch(`${f.server.url}/api/session`, { headers: { "Sec-Fetch-Site": "cross-site" } });
        assert.equal(crossSite.status, 403);
        const unauthenticated = await fetch(`${f.server.url}/api/features`);
        assert.equal(unauthenticated.status, 401);
        const wrongType = await fetch(`${f.server.url}/api/commands`, {
            method: "POST", headers: { ...f.headers, "Content-Type": "application/jsonp" }, body,
        });
        assert.equal(wrongType.status, 415);
        const oversized = await fetch(`${f.server.url}/api/commands`, {
            method: "POST", headers: f.headers,
            body: JSON.stringify({ kind: "create_feature", requestId: "oversized", input: { ...requirements(), title: "x".repeat(MAX_COMMAND_BYTES) } }),
        });
        assert.equal(oversized.status, 413);
        assert.equal(f.app.registry.list().length, 0);
    } finally { await f.cleanup(); }
});

test("GET /api/executions/:featureId/:executionId/transcript indexes full subagent prompts, reasoning thoughts, messages, and tool calls from session state", async () => {
    const f = await setup();
    const previousStateRoot = process.env.SOFTWARE_FACTORY_SESSION_STATE_ROOT;
    const stateRoot = path.join(f.directory, "session-state");
    process.env.SOFTWARE_FACTORY_SESSION_STATE_ROOT = stateRoot;
    try {
        const { DatabaseSync } = await import("node:sqlite");
        const feature = f.app.execute({ kind: "create_feature", requestId: "tx-feature", input: requirements() }, actor);
        f.app.execute(
            { kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id },
            actor,
            { granted: true, revisionId: feature.current.id, actor },
        );
        const run = f.app.lifecycle.begin(feature.id, "design", actor);
        const sessionId = "session-tx-test-1";
        const runtimeId = "wf-run-design-1";
        f.app.lifecycle.store.updateExecution(feature.id, run.id, {
            runtimeId,
            sessionId,
            status: "completed",
            phase: "Ready for human design review",
        });

        const sessionDir = path.join(stateRoot, sessionId);
        mkdirSync(sessionDir, { recursive: true });
        const db = new DatabaseSync(path.join(sessionDir, "session.db"));
        db.exec(`
            CREATE TABLE workflow_runs (run_id TEXT PRIMARY KEY, parent_run_id TEXT, root_run_id TEXT, workflow_name TEXT);
            CREATE TABLE workflow_agents (run_id TEXT, agent_id TEXT, label TEXT, agent_type TEXT, status TEXT, requested_model TEXT, resolved_model TEXT, started_at_ms INTEGER, completed_at_ms INTEGER, active_ms INTEGER);
            CREATE TABLE workflow_agent_observability (run_id TEXT, agent_id TEXT, resolved_reasoning_effort TEXT);
            CREATE TABLE workflow_credit_charges (run_id TEXT, charge_id TEXT PRIMARY KEY, nano_aiu INTEGER);
            CREATE TABLE workflow_credit_charge_attribution (charge_id TEXT, run_id TEXT, agent_id TEXT);
            CREATE TABLE workflow_progress (run_id TEXT, seq INTEGER, kind TEXT, text TEXT, recorded_at INTEGER);
        `);
        db.prepare("INSERT INTO workflow_runs VALUES (?, NULL, ?, 'design')").run(runtimeId, runtimeId);
        db.prepare("INSERT INTO workflow_agents VALUES (?, 'ag-1', 'Design author', 'software-factory-design-author', 'completed', NULL, 'gemini-4-carbon', 1000, 9000, 8000)").run(runtimeId);
        db.prepare("INSERT INTO workflow_agent_observability VALUES (?, 'ag-1', 'high')").run(runtimeId);
        db.prepare("INSERT INTO workflow_credit_charges VALUES (?, 'chg-1', 62700000000)").run(runtimeId);
        db.prepare("INSERT INTO workflow_credit_charge_attribution VALUES ('chg-1', ?, 'ag-1')").run(runtimeId);
        db.prepare("INSERT INTO workflow_progress VALUES (?, 1, 'log', ?, 1763003460000)").run(
            runtimeId,
            `[workflow-milestone-v1]${JSON.stringify({ title: "Design draft completed", outcome: "success", summary: "10 sections authored." })}`,
        );
        db.close();

        const events = [
            { type: "user.message", agentId: "ag-1", timestamp: "2026-11-13T03:10:00.000Z", data: { content: "Author complete Android design.\n\nDATA:\n{\"stage0\":\"R1\"}" } },
            { type: "assistant.message", agentId: "ag-1", timestamp: "2026-11-13T03:10:05.000Z", data: { interactionId: "ix-1", turnId: "0", reasoningText: "**Analyzing IPC Envelope**\n\nChecking BrokerController wire compatibility first.", content: "I will inspect BrokerController before authoring the specification." } },
            { type: "session.usage_record", agentId: "ag-1", timestamp: "2026-11-13T03:10:05.100Z", data: { interactionId: "ix-1", usage: { inputTokens: 4200, reasoningTokens: 580, outputTokens: 120, duration: 4800 } } },
            { type: "tool.execution_start", agentId: "ag-1", timestamp: "2026-11-13T03:10:06.000Z", data: { toolCallId: "tc-1", toolName: "software_factory_read", arguments: { repository: "common", path: "src/BrokerController.kt", startLine: 1, endLine: 40 } } },
            { type: "tool.execution_complete", agentId: "ag-1", timestamp: "2026-11-13T03:10:06.400Z", data: { toolCallId: "tc-1", success: true, result: { content: "[Application source receipt]\nrepository: common\n\nclass BrokerController { fun execute() {} }" } } },
            { type: "subagent.completed", agentId: "ag-1", timestamp: "2026-11-13T03:10:15.000Z", data: { totalToolCalls: 1, totalTokens: 4900, durationMs: 8000 } },
        ];
        writeFileSync(path.join(sessionDir, "events.jsonl"), events.map((e) => JSON.stringify(e)).join("\n") + "\n");

        const res = await fetch(`${f.server.url}/api/executions/${feature.id}/${run.id}/transcript`, { headers: f.headers });
        assert.equal(res.status, 200);
        const body = await res.json() as {
            source: string;
            selectedAgentId: string;
            agents: Array<{ agentId: string; thoughtCount: number; messageCount: number; toolCallCount: number; nanoAiu: number; reasoningEffort: string }>;
            progress: Array<{ title: string; summary?: string }>;
            transcript: Array<{ kind: string; content: string; attachedDataPreview?: string; toolOutput?: string; tokens?: { reasoning: number } }>;
        };
        assert.equal(body.source, "session_events");
        assert.equal(body.selectedAgentId, "ag-1");
        assert.equal(body.agents.length, 1);
        assert.equal(body.agents[0]?.thoughtCount, 1);
        assert.equal(body.agents[0]?.messageCount, 1);
        assert.equal(body.agents[0]?.toolCallCount, 1);
        assert.equal(body.agents[0]?.nanoAiu, 62700000000);
        assert.equal(body.agents[0]?.reasoningEffort, "high");
        assert.equal(body.progress[0]?.title, "Design draft completed");
        assert.deepEqual(body.transcript.map((i) => i.kind), ["prompt", "thought", "assistant", "tool_call", "lifecycle"]);
        assert.equal(body.transcript[0]?.content, "Author complete Android design.");
        assert.ok(body.transcript[0]?.attachedDataPreview?.includes("stage0"));
        assert.ok(body.transcript[1]?.content.includes("Analyzing IPC Envelope"));
        assert.equal(body.transcript[1]?.tokens?.reasoning, 580);
        assert.equal(body.transcript[2]?.content, "I will inspect BrokerController before authoring the specification.");
        assert.equal(body.transcript[3]?.toolOutput, "class BrokerController { fun execute() {} }");
    } finally {
        if (previousStateRoot === undefined) delete process.env.SOFTWARE_FACTORY_SESSION_STATE_ROOT;
        else process.env.SOFTWARE_FACTORY_SESSION_STATE_ROOT = previousStateRoot;
        await f.cleanup();
    }
});

test("Studio AI Q&A streams read-only multi-turn answers, tracks pinned context, blocks concurrent turns per feature, supports session reset, and never mutates Factory state", async () => {
    let releaseFirstTurn: (() => void) | undefined;
    const firstTurnStarted = new Promise<void>((resolve) => {
        releaseFirstTurn = () => resolve();
    });
    let gateFirstTurn = new Promise<void>(() => {});
    gateFirstTurn = new Promise<void>((resolve) => {
        const prev = releaseFirstTurn;
        releaseFirstTurn = () => {
            prev?.();
            resolve();
        };
    });

    const seenTurns: Array<{ sessionId: string; turnIndex: number; question: string; contextTitle?: string; contextPack: string }> = [];
    let notifyTurn1Entered: (() => void) | undefined;
    const turn1Entered = new Promise<void>((resolve) => { notifyTurn1Entered = resolve; });

    const responder: QaResponder = async (turn) => {
        seenTurns.push({
            sessionId: turn.sessionId,
            turnIndex: turn.turnIndex,
            question: turn.question,
            contextTitle: turn.context?.title,
            contextPack: turn.contextPack,
        });
        turn.onPhase("Inspecting design and source files…");
        turn.onStepStart("call-1", "grep", "LastRequestTelemetry in common");
        turn.onDelta("Analyzing `LastRequestTelemetry`… ");
        if (turn.turnIndex === 1) {
            notifyTurn1Entered?.();
            await gateFirstTurn;
        }
        turn.onStepComplete("call-1", true);
        const finalAnswer = `Analyzing \`LastRequestTelemetry\`… Grounded answer for turn #${turn.turnIndex} (${turn.context?.title ?? "general"}).`;
        return finalAnswer;
    };

    const f = await setup(responder);
    try {
        const feature = f.app.execute({ kind: "create_feature", requestId: "qa-feature", input: requirements() }, actor);
        const beforeSnapshot = f.app.lifecycle.store.view(feature.id);

        // CSRF enforcement on POST /api/features/:featureId/qa
        const missingCsrf = await fetch(`${f.server.url}/api/features/${feature.id}/qa`, {
            method: "POST",
            headers: { ...f.headers, "X-Software-Factory-CSRF": "" },
            body: JSON.stringify({ action: "ask", question: "Should fail CSRF" }),
        });
        assert.equal(missingCsrf.status, 403);

        // Initial GET returns empty Q&A state + summary
        const initialRes = await fetch(`${f.server.url}/api/features/${feature.id}/qa`, { headers: f.headers });
        assert.equal(initialRes.status, 200);
        const initialQa = await initialRes.json() as {
            activeSession: unknown;
            entries: unknown[];
            contextSummary: { requirementsCount: number };
        };
        assert.equal(initialQa.activeSession, null);
        assert.equal(initialQa.entries.length, 0);
        assert.equal(initialQa.contextSummary.requirementsCount, beforeSnapshot.current.requirements.length);

        // Turn 1 with pinned context starts asynchronously and exposes live partial delta + running step
        const ask1Res = await fetch(`${f.server.url}/api/features/${feature.id}/qa`, {
            method: "POST",
            headers: f.headers,
            body: JSON.stringify({
                action: "ask",
                question: "Why did we choose a cap of 25 failed requests?",
                context: {
                    kind: "design-section",
                    title: "5. State, Failures & Reversibility",
                    snippet: "Cap failed entries at 25 to respect HTTP header limits.",
                },
            }),
        });
        assert.equal(ask1Res.status, 202);
        await turn1Entered;

        const midFlightRes = await fetch(`${f.server.url}/api/features/${feature.id}/qa`, { headers: f.headers });
        const midFlightQa = await midFlightRes.json() as {
            entries: Array<{ status: string; answer: string; livePhase: string | null; liveSteps: Array<{ toolName: string; status: string }> }>;
        };
        assert.equal(midFlightQa.entries.length, 1);
        assert.equal(midFlightQa.entries[0]?.status, "running");
        assert.ok(midFlightQa.entries[0]?.answer.includes("Analyzing `LastRequestTelemetry`"));
        assert.equal(midFlightQa.entries[0]?.liveSteps[0]?.toolName, "grep");
        assert.equal(midFlightQa.entries[0]?.liveSteps[0]?.status, "running");

        // Concurrent question on the same feature returns 409 qa_busy instead of corrupting turn order
        const busyRes = await fetch(`${f.server.url}/api/features/${feature.id}/qa`, {
            method: "POST",
            headers: f.headers,
            body: JSON.stringify({ action: "ask", question: "Concurrent question while running" }),
        });
        assert.equal(busyRes.status, 409);

        // Release Turn 1 and poll until completed
        releaseFirstTurn?.();
        let completedQa: {
            activeSession: { sessionId: string; turnCount: number } | null;
            entries: Array<{ id: string; sessionId: string; turnIndex: number; status: string; answer: string; liveSteps: Array<{ status: string }> }>;
        } | undefined;
        for (let attempt = 0; attempt < 40; attempt += 1) {
            const poll = await fetch(`${f.server.url}/api/features/${feature.id}/qa`, { headers: f.headers });
            const body = await poll.json() as NonNullable<typeof completedQa>;
            if (body.entries[0]?.status === "completed") {
                completedQa = body;
                break;
            }
            await new Promise((resolve) => setTimeout(resolve, 25));
        }
        assert.ok(completedQa?.activeSession);
        const firstSessionId = completedQa.activeSession.sessionId;
        assert.equal(completedQa.activeSession.turnCount, 1);
        assert.ok(completedQa.entries[0]?.answer.includes("Grounded answer for turn #1"));
        assert.equal(completedQa.entries[0]?.liveSteps[0]?.status, "completed");

        // Turn 2 reuses the same multi-turn sessionId
        const ask2Res = await fetch(`${f.server.url}/api/features/${feature.id}/qa`, {
            method: "POST",
            headers: f.headers,
            body: JSON.stringify({ action: "ask", question: "What happens if an older app sends pipes?" }),
        });
        assert.equal(ask2Res.status, 202);
        for (let attempt = 0; attempt < 40; attempt += 1) {
            const poll = await fetch(`${f.server.url}/api/features/${feature.id}/qa`, { headers: f.headers });
            const body = await poll.json() as NonNullable<typeof completedQa>;
            if (body.entries[1]?.status === "completed") {
                completedQa = body;
                break;
            }
            await new Promise((resolve) => setTimeout(resolve, 25));
        }
        assert.equal(completedQa?.activeSession?.sessionId, firstSessionId);
        assert.equal(completedQa?.activeSession?.turnCount, 2);
        assert.equal(seenTurns.length, 2);
        assert.equal(seenTurns[0]?.sessionId, firstSessionId);
        assert.equal(seenTurns[1]?.sessionId, firstSessionId);
        assert.ok(seenTurns[0]?.contextPack.includes(feature.current.title));

        // Reset closes active session while keeping prior Q&A history visible, and Turn 3 starts a fresh sessionId
        const resetRes = await fetch(`${f.server.url}/api/features/${feature.id}/qa`, {
            method: "POST",
            headers: f.headers,
            body: JSON.stringify({ action: "reset" }),
        });
        assert.equal(resetRes.status, 200);
        const afterReset = await resetRes.json() as NonNullable<typeof completedQa>;
        assert.equal(afterReset.activeSession, null);
        assert.equal(afterReset.entries.length, 2);

        const ask3Res = await fetch(`${f.server.url}/api/features/${feature.id}/qa`, {
            method: "POST",
            headers: f.headers,
            body: JSON.stringify({ action: "ask", question: "Fresh session question" }),
        });
        assert.equal(ask3Res.status, 202);
        for (let attempt = 0; attempt < 40; attempt += 1) {
            const poll = await fetch(`${f.server.url}/api/features/${feature.id}/qa`, { headers: f.headers });
            const body = await poll.json() as NonNullable<typeof completedQa>;
            if (body.entries[2]?.status === "completed") {
                completedQa = body;
                break;
            }
            await new Promise((resolve) => setTimeout(resolve, 25));
        }
        assert.ok(completedQa?.activeSession);
        assert.notEqual(completedQa.activeSession.sessionId, firstSessionId);
        assert.equal(completedQa.activeSession.turnCount, 1);
        assert.equal(completedQa.entries.length, 3);

        // Verify zero mutation of FactoryFeature revisions, approvals, artifacts, executions, or status
        const afterSnapshot = f.app.lifecycle.store.view(feature.id);
        assert.deepEqual(afterSnapshot, beforeSnapshot);
    } finally {
        releaseFirstTurn?.();
        await f.cleanup();
    }
});

test("Studio AI Q&A context pack serializes multi-stage reviewer findings, author resolutions, merged implementation history, and refreshes stale sessions", async () => {
    const seenTurns: Array<{
        turnIndex: number;
        isNewSession: boolean;
        staleContext: boolean;
        prompt: string;
        contextPack: string;
    }> = [];

    const f = await setup(async (input) => {
        seenTurns.push({
            turnIndex: input.turnIndex,
            isNewSession: input.isNewSession,
            staleContext: input.staleContext,
            prompt: input.prompt,
            contextPack: input.contextPack,
        });
        return `Grounded answer for turn ${input.turnIndex}`;
    });

    try {
        const createRes = await fetch(`${f.server.url}/api/commands`, {
            method: "POST",
            headers: f.headers,
            body: JSON.stringify({ kind: "create_feature", requestId: "qa-rich-context-feature", input: requirements() }),
        });
        assert.equal(createRes.status, 200);
        const feature = f.app.registry.list()[0]!;
        const rev = feature.current.id;

        const designArtifact = f.app.lifecycle.store.artifact(feature.id, "design", rev, {
            recommendation: "GO",
            design: {
                summary: "Hardened LastRequestTelemetry cap and pipe delimiter sanitization.",
                sections: {
                    architectureOverview: "Enforce FIFO cap in LastRequestTelemetry and strip pipes in HeaderSerialization.",
                    interfacesAndContracts: "LastRequestTelemetry.appendFailedRequest(FailedRequest)",
                    stateFailuresRecoveryReversibility: "Evict oldest entry at index 0 when failedRequests reaches 50.",
                },
                openDecisions: [],
                assumptions: ["Backward-compatible header wire format"],
                changes: [{
                    id: "CHG-1",
                    classification: "behavioral-hardening",
                    implementation: "common",
                    requirementIds: ["R1"],
                    baselineBehavior: "failedRequests grows until serialization byte budget is checked.",
                    requestedDelta: "Enforce 50-entry FIFO cap on failed requests and sanitize pipe characters.",
                }],
                traceability: [{
                    requirementId: "R1",
                    sectionIds: ["architectureOverview", "interfacesAndContracts"],
                    evidenceIds: ["REF-1"],
                    verification: "LastRequestTelemetryTest#testCapEnforcement",
                }],
            },
            evidence: {
                references: [{
                    id: "REF-1",
                    repository: "common",
                    path: "common4j/src/main/com/microsoft/identity/common/java/eststelemetry/LastRequestTelemetry.java",
                    locator: "lines 84-112",
                    note: "Current appendFailedRequest list growth path",
                }],
                facts: [{
                    id: "FACT-1",
                    statement: "failedRequests grows unbounded across consecutive offline token failures.",
                    referenceIds: ["REF-1"],
                }],
            },
            reviews: [
                {
                    status: "changes-requested",
                    validationErrors: [],
                    review: {
                        criteria: [
                            { id: "consistency", pass: false },
                            { id: "completeness", pass: true },
                        ],
                        blockingUnknowns: [],
                        findings: [
                            {
                                id: "F-1",
                                severity: "major",
                                rubricId: "consistency",
                                location: "design.sections.stateFailuresRecoveryReversibility",
                                evidence: "Section 3 specifies retaining newest 50 failures, while Section 5 states dropping incoming entries.",
                                requiredChange: "Unify both sections on FIFO eviction (remove oldest index 0 when size >= 50).",
                            },
                        ],
                        references: [
                            {
                                id: "REF-REV-1",
                                repository: "common",
                                path: "common4j/src/main/com/microsoft/identity/common/java/eststelemetry/SchemaConstants.java",
                                locator: "line 42",
                            },
                        ],
                        changeChecks: [],
                    },
                },
                {
                    status: "approved",
                    validationErrors: [],
                    review: {
                        criteria: [
                            { id: "consistency", pass: true },
                            { id: "completeness", pass: true },
                        ],
                        blockingUnknowns: [],
                        findings: [],
                        references: [],
                        changeChecks: [
                            {
                                changeId: "CHG-1",
                                baselineVerified: true,
                                necessityConfirmed: true,
                                counterevidenceVerified: true,
                                referenceIds: ["REF-1"],
                                rationale: "Author updated Section 3, Section 5, and CHG-1 to consistently specify FIFO eviction of oldest entry at index 0.",
                            },
                        ],
                    },
                },
            ],
        });

        const initialView = f.app.lifecycle.store.view(feature.id);
        const initialPack = buildFeatureContextPack(initialView, f.directory);
        assert.equal(initialPack.summary.hasDesign, true);
        assert.equal(initialPack.summary.designReviewRounds, 2);
        assert.ok(initialPack.packText.includes("**CHG-1** (`behavioral-hardening`, impl=`common`, reqs=[R1])"));
        assert.ok(initialPack.packText.includes("**[REF-1]** `common/common4j/src/main/com/microsoft/identity/common/java/eststelemetry/LastRequestTelemetry.java` (lines 84-112)"));
        assert.ok(initialPack.packText.includes("failedRequests grows unbounded across consecutive offline token failures. (`REF-1`)"));
        assert.ok(initialPack.packText.includes("failed: `consistency`"));
        assert.ok(initialPack.packText.includes("[MAJOR] **F-1: consistency** @ `design.sections.stateFailuresRecoveryReversibility`"));
        assert.ok(initialPack.packText.includes("**Required Change:** Unify both sections on FIFO eviction"));
        assert.ok(initialPack.packText.includes("[REF-REV-1] `common/common4j/src/main/com/microsoft/identity/common/java/eststelemetry/SchemaConstants.java` (line 42)"));
        assert.ok(initialPack.packText.includes("Change & Resolution Verification Checks (Round 2):"));
        assert.ok(initialPack.packText.includes("**CHG-1** [`VERIFIED`] (`REF-1`): Author updated Section 3, Section 5, and CHG-1"));

        // Turn 1: establishes Q&A session with initial Design context pack
        const ask1Res = await fetch(`${f.server.url}/api/features/${feature.id}/qa`, {
            method: "POST",
            headers: f.headers,
            body: JSON.stringify({
                action: "ask",
                question: "What did the Independent Design Reviewer flag across rounds, and how did the Design Author resolve it?",
            }),
        });
        assert.equal(ask1Res.status, 202);
        for (let attempt = 0; attempt < 40; attempt += 1) {
            const poll = await fetch(`${f.server.url}/api/features/${feature.id}/qa`, { headers: f.headers });
            const body = await poll.json() as { entries: Array<{ status: string }> };
            if (body.entries[0]?.status === "completed") break;
            await new Promise((resolve) => setTimeout(resolve, 25));
        }
        assert.equal(seenTurns.length, 1);
        assert.equal(seenTurns[0]?.isNewSession, true);
        assert.equal(seenTurns[0]?.staleContext, false);
        assert.ok(seenTurns[0]?.prompt.includes("**CHG-1** [`VERIFIED`] (`REF-1`): Author updated Section 3, Section 5, and CHG-1"));

        // Advance feature state with Plan, Implementation Attempt + Implementation (testing mergeImplRecord), and Monitor artifacts
        const planArtifact = f.app.lifecycle.store.artifact(feature.id, "plan", rev, {
            summary: "Single-repo PBI in common.",
            items: [{
                id: "PBI-1",
                title: "Enforce LastRequestTelemetry cap and pipe sanitization",
                repository: "common",
                requirementIds: ["R1"],
                dependsOn: [],
                files: ["common4j/src/main/com/microsoft/identity/common/java/eststelemetry/LastRequestTelemetry.java"],
                tests: ["common4j/src/test/com/microsoft/identity/common/java/eststelemetry/LastRequestTelemetryTest.java"],
                acceptanceCriteria: ["Failed requests list never exceeds 50 entries"],
                description: "Implement FIFO cap and delimiter sanitization.",
            }],
            reviewHistory: [{
                attempt: 1,
                candidate: { summary: "Initial single-PBI plan", items: [{ id: "PBI-1" }] },
                review: { pass: true, findings: [] },
            }],
        }, designArtifact.id);
        f.app.lifecycle.store.artifact(feature.id, "implementation_attempt", rev, {
            itemId: "PBI-1",
            mode: "local",
            recommendation: "REVIEWED",
            files: ["common4j/src/main/com/microsoft/identity/common/java/eststelemetry/LastRequestTelemetry.java"],
            testsAddedOrUpdated: ["common4j/src/test/com/microsoft/identity/common/java/eststelemetry/LastRequestTelemetryTest.java"],
            reviewHistory: [
                {
                    round: 1,
                    builderSummary: "First builder pass",
                    review: {
                        pass: false,
                        summary: "Missing null guard on pipe sanitizer.",
                        criteria: [{ criterion: "R1", status: "partial", evidence: "Null input throws NPE" }],
                        findings: [{
                            id: "CF-1",
                            severity: "major",
                            category: "correctness",
                            file: "LastRequestTelemetry.java",
                            location: "sanitizeHeaderValue:48",
                            evidence: "value.replace('|', '_') called before null check",
                            requiredChange: "Return empty string when value is null.",
                        }],
                    },
                },
                {
                    round: 2,
                    builderSummary: "Added null guard and testNullValueSanitization",
                    review: {
                        pass: true,
                        summary: "Null guard verified.",
                        criteria: [{ criterion: "R1", status: "addressed", evidence: "Covered by unit test" }],
                        findings: [],
                    },
                },
            ],
        }, planArtifact.id);
        f.app.lifecycle.store.artifact(feature.id, "implementation", rev, {
            items: [{
                itemId: "PBI-1",
                status: "published",
                observerStatus: "awaiting-human-review",
                receipt: {
                    url: "https://github.com/AzureAD/microsoft-authentication-library-common-for-android/pull/3354",
                    number: 3354,
                    branch: "factory/ab-3822503-pbi-1",
                    headSha: "4edafa0f7f2d57ebe9b6111ab6ce9ee3ae82e3ba",
                },
                observer: {
                    status: "awaiting-human-review",
                    summary: "All 37 CI checks green and 0 unresolved review threads.",
                    evidence: ["Common4j Build & Test: SUCCESS", "Copilot Code Review: 0 open issues"],
                },
                repairs: [{
                    status: "completed",
                    repair: {
                        expectedHead: "1111111122222222",
                        builder: { summary: "Fixed trailing whitespace in test fixture." },
                        review: { verdict: "pass", summary: "Clean tactical repair.", findings: [] },
                    },
                    receipt: {
                        headSha: "4edafa0f7f2d57ebe9b6111ab6ce9ee3ae82e3ba",
                    },
                }],
            }],
        }, planArtifact.id);
        f.app.lifecycle.store.artifact(feature.id, "monitor", rev, {
            observedAt: "2026-04-20T01:40:00.000Z",
            delivered: false,
            items: [],
            prs: [{
                key: "PBI-1",
                repository: "common",
                number: 3354,
                url: "https://github.com/AzureAD/microsoft-authentication-library-common-for-android/pull/3354",
                status: "open",
                head: "4edafa0f7f2d57ebe9b6111ab6ce9ee3ae82e3ba",
                checks: "passing",
                title: "Enforce LastRequestTelemetry cap",
                baseBranch: "dev",
                workItemIds: [3822503],
            }],
            validation: [{
                itemId: "PBI-1",
                criterion: "[R1] Cap failed requests at 50",
                status: "addressed",
                evidence: "Verified in LastRequestTelemetry.java and passing PR #3354 CI.",
            }],
            reviews: [{
                itemId: "PBI-1",
                head: "4edafa0f7f2d57ebe9b6111ab6ce9ee3ae82e3ba",
                round: 1,
                maxRounds: 1,
                pass: true,
                status: "approved",
                findings: [],
                suggestedFeedback: null,
            }],
            errors: [],
        }, planArtifact.id);

        // Turn 2 on the same session must detect staleContext and inject [Updated Feature Context Snapshot] with merged Stage 3/5/6 details
        const ask2Res = await fetch(`${f.server.url}/api/features/${feature.id}/qa`, {
            method: "POST",
            headers: f.headers,
            body: JSON.stringify({
                action: "ask",
                question: "What happened during pre-PR code review, CI observation, and Stage 6 validation?",
            }),
        });
        assert.equal(ask2Res.status, 202);
        for (let attempt = 0; attempt < 40; attempt += 1) {
            const poll = await fetch(`${f.server.url}/api/features/${feature.id}/qa`, { headers: f.headers });
            const body = await poll.json() as { entries: Array<{ status: string }> };
            if (body.entries[1]?.status === "completed") break;
            await new Promise((resolve) => setTimeout(resolve, 25));
        }
        assert.equal(seenTurns.length, 2);
        assert.equal(seenTurns[1]?.isNewSession, false);
        assert.equal(seenTurns[1]?.staleContext, true);
        assert.ok(seenTurns[1]?.prompt.includes("[Updated Feature Context Snapshot"));
        assert.ok(seenTurns[1]?.prompt.includes("Plan Round 1"));
        // Merged from implementation_attempt + implementation without losing reviewHistory OR observer/repairs!
        assert.ok(seenTurns[1]?.prompt.includes("Code Builder vs. Independent Reviewer Rounds (2):"));
        assert.ok(seenTurns[1]?.prompt.includes("**[MAJOR] CF-1 (`correctness`) @ `LastRequestTelemetry.java:sanitizeHeaderValue:48`**"));
        assert.ok(seenTurns[1]?.prompt.includes("**PR Observer Verdict:** status=`awaiting-human-review`"));
        assert.ok(seenTurns[1]?.prompt.includes("**Tactical Repair #1** (`11111111 → 4edafa0f`, status=`completed`)"));
        assert.ok(seenTurns[1]?.prompt.includes("Latest Stage 6 Monitor & Acceptance Validation Snapshot"));
        assert.ok(seenTurns[1]?.prompt.includes("**[ADDRESSED]** PBI-1: [R1] Cap failed requests at 50"));
        assert.ok(seenTurns[1]?.prompt.includes("**PBI-1** (round 1, `approved`, 0 finding(s))"));
    } finally {
        await f.cleanup();
    }
});

test("buildFeatureContextPack respects null currentArtifacts pointers after requirements revision, feedback regeneration, and parent replacement", () => {
    const f = fixture();
    try {
        const created = f.app.execute({ kind: "create_feature", requestId: "qa-invalidated-artifacts", input: requirements() }, actor);
        const rev1 = created.current.id;
        const designV1 = f.app.lifecycle.store.artifact(created.id, "design", rev1, {
            recommendation: "GO",
            design: { summary: "Superseded v1 design for old scope." },
            reviews: [{ status: "approved", review: { findings: [] } }],
        });
        const planV1 = f.app.lifecycle.store.artifact(created.id, "plan", rev1, {
            summary: "Superseded v1 plan.",
            items: [{ id: "PBI-OLD", title: "Old PBI", repository: "common", requirementIds: ["R1"] }],
        }, designV1.id);
        f.app.lifecycle.store.artifact(created.id, "implementation", rev1, {
            items: [{ itemId: "PBI-OLD", status: "published", receipt: { url: "https://example.test/pr/1" } }],
        }, planV1.id);
        f.app.lifecycle.store.artifact(created.id, "monitor", rev1, {
            observedAt: "2026-04-20T01:40:00.000Z",
            delivered: false,
            items: [],
            prs: [{ key: "PBI-OLD", number: 1, status: "open", checks: "passing", url: "https://example.test/pr/1" }],
            validation: [],
            reviews: [],
            errors: [],
        }, planV1.id);

        // Before revision: all current artifacts are active
        const activeView = f.app.lifecycle.store.view(created.id);
        assert.equal(activeView.currentArtifacts.design, designV1.id);
        assert.equal(activeView.currentArtifacts.plan, planV1.id);
        const activePack = buildFeatureContextPack(activeView, f.directory);
        assert.equal(activePack.summary.hasDesign, true);
        assert.equal(activePack.summary.designReviewRounds, 1);
        assert.equal(activePack.summary.plannedPbiCount, 1);
        assert.equal(activePack.summary.implementedPbiCount, 1);
        assert.equal(activePack.summary.prCount, 1);
        assert.ok(activePack.packText.includes("## 2. Technical Design"));
        assert.ok(!activePack.packText.includes("## Historical / Superseded Artifacts (NOT Current)"));

        // 1. Real requirements revision invalidates latest design/plan/monitor pointers
        const revised = f.app.execute({
            kind: "revise_requirements",
            featureId: created.id,
            expectedRevision: rev1,
            input: { ...requirements(), title: "Revised scope v2" },
        }, actor);
        assert.equal(f.app.lifecycle.store.latest(created.id, "design"), null);
        const revisedView = f.app.lifecycle.store.view(created.id);
        assert.equal(revisedView.currentArtifacts.design, null);
        assert.equal(revisedView.currentArtifacts.plan, null);
        assert.equal(revisedView.currentArtifacts.monitor, null);

        const revisedPack = buildFeatureContextPack(revisedView, f.directory);
        assert.equal(revisedPack.summary.hasDesign, false);
        assert.equal(revisedPack.summary.designReviewRounds, 0);
        assert.equal(revisedPack.summary.plannedPbiCount, 0);
        assert.equal(revisedPack.summary.implementedPbiCount, 0);
        assert.equal(revisedPack.summary.prCount, 0);
        assert.ok(!revisedPack.packText.includes("## 2. Technical Design"));
        assert.ok(!revisedPack.packText.includes("## 3. Implementation Plan & PBIs"));
        assert.ok(!revisedPack.packText.includes("## 4. Backlog, Coding Implementation & Pull Requests"));
        assert.ok(revisedPack.packText.includes("## Historical / Superseded Artifacts (NOT Current)"));
        assert.ok(revisedPack.packText.includes(`**Superseded Design** (\`${designV1.id}\``));
        assert.ok(revisedPack.packText.includes(`**Superseded Plan** (\`${planV1.id}\``));

        // 2. New design on rev2 leaves old plan invalidated by parentage
        const designV2 = f.app.lifecycle.store.artifact(created.id, "design", revised.current.id, {
            recommendation: "GO",
            design: { summary: "Current v2 design." },
            reviews: [],
        });
        const v2DesignView = f.app.lifecycle.store.view(created.id);
        assert.equal(v2DesignView.currentArtifacts.design, designV2.id);
        assert.equal(v2DesignView.currentArtifacts.plan, null);
        const v2DesignPack = buildFeatureContextPack(v2DesignView, f.directory);
        assert.equal(v2DesignPack.summary.hasDesign, true);
        assert.equal(v2DesignPack.summary.plannedPbiCount, 0);
        assert.ok(v2DesignPack.packText.includes(`## 2. Technical Design (Artifact \`${designV2.id}\``));
        assert.ok(!v2DesignPack.packText.includes("## 3. Implementation Plan & PBIs"));
        assert.ok(v2DesignPack.packText.includes(`**Superseded Plan** (\`${planV1.id}\``));
        assert.ok(!v2DesignPack.packText.includes(`**Superseded Design**`));

        // 3. Feedback bumping generation on the SAME requirementsRevision invalidates currentArtifacts.design
        f.app.lifecycle.store.change(created.id, (state) => {
            state.feedback.push({
                id: "fb-1",
                stage: "design",
                revision: revised.current.id,
                text: "Rework storage strategy.",
                createdAt: "2026-04-20T02:00:00.000Z",
            });
        });
        const feedbackView = f.app.lifecycle.store.view(created.id);
        assert.equal(feedbackView.currentArtifacts.design, null);
        const feedbackPack = buildFeatureContextPack(feedbackView, f.directory);
        assert.equal(feedbackPack.summary.hasDesign, false);
        assert.ok(!feedbackPack.packText.includes("## 2. Technical Design"));
        assert.ok(feedbackPack.packText.includes(`**Superseded Design** (\`${designV2.id}\``));
    } finally {
        f.cleanup();
    }
});

test("server returns 503 server_closing cleanly if SQLite closes during shutdown instead of crashing", async () => {
    const f = await setup();
    try {
        f.app.close();
        const res = await fetch(`${f.server.url}/api/features`, { headers: f.headers });
        assert.equal(res.status, 503);
        const body = await res.json() as { error: { code: string } };
        assert.equal(body.error.code, "server_closing");
    } finally {
        await f.cleanup();
    }
});

test("single-instance Studio lock discovers healthy instance via /api/health, overwrites stale locks, serializes concurrent startups, and isolates distinct workspaces", async () => {
    const f = fixture();
    const assets = path.join(f.directory, "assets");
    mkdirSync(assets);
    writeFileSync(path.join(assets, "index.html"), "<!doctype html><title>Software Factory</title>");
    const identity: StudioInstanceIdentity = {
        databasePath: f.app.registry.databasePath,
        projectId: f.app.registry.project.id,
        workspace: f.app.registry.project.workspace,
    };
    const lockFile = studioInstanceLockPath(identity);
    const claimFile = studioStartupClaimPath(identity);
    try {
        // Seed a stale instance lock pointing at an unreachable port + a stale .lock claim from a dead PID; both must be recovered cleanly.
        writeFileSync(lockFile, JSON.stringify({
            pid: 999999,
            port: 1,
            url: "http://127.0.0.1:1",
            projectId: identity.projectId,
            workspace: identity.workspace,
            workspaceHash: workspacePathHash(identity.workspace),
            databasePath: identity.databasePath,
            databaseHash: databasePathHash(identity.databasePath),
            startedAt: "2026-01-01T00:00:00.000Z",
        }));
        writeFileSync(claimFile, JSON.stringify({
            pid: 999999,
            token: "stale-claim-token",
            createdAt: "2026-01-01T00:00:00.000Z",
        }));
        assert.equal(await findRunningStudioInstance(identity, 300), null);

        // Concurrent startups for the same workspace+DB serialize on the exclusive claim: one binds, the other reuses it without overwriting the lock.
        const [first, second] = await Promise.all([
            startServer({ application: f.app, assets, instanceLock: true }),
            startServer({ application: f.app, assets, instanceLock: true }),
        ]);
        const owner = first.reused ? second : first;
        const reused = first.reused ? first : second;
        try {
            assert.equal(owner.reused, false);
            assert.equal(reused.reused, true);
            assert.equal(reused.url, owner.url);
            assert.equal(reused.port, owner.port);
            assert.equal(existsSync(claimFile), false, "startup claim must be released after startup completes");
            assert.ok(existsSync(lockFile));
            const rawLock = JSON.parse(readFileSync(lockFile, "utf8")) as {
                pid: number; port: number; url: string; projectId: string; databaseHash: string; workspaceHash: string;
            };
            assert.equal(rawLock.pid, process.pid);
            assert.equal(rawLock.port, owner.port);
            assert.equal(rawLock.url, owner.url);
            assert.equal(rawLock.projectId, identity.projectId);
            assert.equal(rawLock.databaseHash, databasePathHash(identity.databasePath));
            assert.equal(rawLock.workspaceHash, workspacePathHash(identity.workspace));

            // Closing the reused handle must be a no-op and must not stop the owner or remove its lock.
            await reused.close();
            assert.ok(existsSync(lockFile));

            // /api/health returns databaseHash, projectId, and workspaceHash without leaking local filesystem paths.
            const healthRes = await fetch(`${owner.url}/api/health`);
            assert.equal(healthRes.status, 200);
            const healthText = await healthRes.text();
            assert.ok(!healthText.includes(f.app.registry.databasePath));
            assert.ok(!healthText.includes(f.directory));
            const health = JSON.parse(healthText) as {
                ok: boolean; status: string; port: number; databaseHash: string; workspaceHash: string; projectId: string;
            };
            assert.equal(health.ok, true);
            assert.equal(health.status, "ok");
            assert.equal(health.port, owner.port);
            assert.equal(health.databaseHash, databasePathHash(identity.databasePath));
            assert.equal(health.workspaceHash, workspacePathHash(identity.workspace));
            assert.equal(health.projectId, identity.projectId);

            // Live discovery returns the active instance for the same identity, and null for a different DB or different workspace.
            const discovered = await findRunningStudioInstance(identity, 1000);
            assert.ok(discovered);
            assert.equal(discovered.url, owner.url);
            assert.equal(await findRunningStudioInstance({ ...identity, databasePath: path.join(f.directory, "other.sqlite") }, 300), null);

            // Launching Studio from a second workspace sharing the SAME database must NOT attach to the first workspace's Studio.
            const secondWorkspace = path.join(f.directory, "workspace-b");
            mkdirSync(secondWorkspace);
            const secondApp = new Application({ database: f.database, workspace: secondWorkspace });
            try {
                const secondIdentity: StudioInstanceIdentity = {
                    databasePath: secondApp.registry.databasePath,
                    projectId: secondApp.registry.project.id,
                    workspace: secondApp.registry.project.workspace,
                };
                assert.equal(await findRunningStudioInstance(secondIdentity, 300), null);
                const secondServer = await startServer({ application: secondApp, assets, instanceLock: true });
                try {
                    assert.equal(secondServer.reused, false);
                    assert.notEqual(secondServer.port, owner.port);
                    const secondHealth = await (await fetch(`${secondServer.url}/api/health`)).json() as { projectId: string; workspaceHash: string };
                    assert.equal(secondHealth.projectId, secondIdentity.projectId);
                    assert.equal(secondHealth.workspaceHash, workspacePathHash(secondIdentity.workspace));
                    assert.notEqual(secondHealth.projectId, identity.projectId);
                    assert.equal((await findRunningStudioInstance(secondIdentity, 1000))?.url, secondServer.url);
                    assert.equal((await findRunningStudioInstance(identity, 1000))?.url, owner.url);
                } finally {
                    await secondServer.close();
                }
            } finally {
                secondApp.close();
            }
        } finally {
            await owner.close();
        }
        assert.equal(existsSync(lockFile), false);
    } finally {
        f.cleanup();
    }
});

test("server.close() rejects new requests with 503 server_closing and drains in-flight requests cleanly", async () => {
    const f = await setup();
    let releaseSlowFeatures: (() => void) | undefined;
    let notifyEntered: (() => void) | undefined;
    const entered = new Promise<void>((resolve) => { notifyEntered = resolve; });
    const origFeatures = f.app.features.bind(f.app);
    f.app.features = async () => {
        notifyEntered?.();
        await new Promise<void>((resolve) => { releaseSlowFeatures = resolve; });
        return origFeatures();
    };
    try {
        const inFlightPromise = fetch(`${f.server.url}/api/features`, { headers: f.headers });
        await entered;

        let closeFinished = false;
        const closePromise = f.server.close().then(() => { closeFinished = true; });

        // Give close() a tick to enter closing state while in-flight request is still held.
        await new Promise((resolve) => setTimeout(resolve, 25));
        assert.equal(closeFinished, false);

        // New requests while closing receive 503 server_closing.
        const rejectedRes = await fetch(`${f.server.url}/api/health`);
        assert.equal(rejectedRes.status, 503);
        const rejectedBody = await rejectedRes.json() as { error: { code: string } };
        assert.equal(rejectedBody.error.code, "server_closing");

        // Release the in-flight request; it completes with 200 and shutdown finishes cleanly.
        releaseSlowFeatures?.();
        const inFlightRes = await inFlightPromise;
        assert.equal(inFlightRes.status, 200);
        await closePromise;
        assert.equal(closeFinished, true);
    } finally {
        releaseSlowFeatures?.();
        f.cleanup();
    }
});