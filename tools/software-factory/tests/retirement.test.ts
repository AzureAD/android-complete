// Copyright (c) Microsoft Corporation. All rights reserved.

import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import test from "node:test";
import { Application } from "../core/application.ts";
import { FactoryError, object } from "../core/contracts.ts";
import type { Configuration } from "../core/lifecycle-contracts.ts";
import { nextStep } from "../core/progress.ts";
import { assertMechanical, deriveRetirementPlan, isEvidenceOnlyDesignAttempt, parseRetirementNote, RETIREMENT_ITEM_ID } from "../core/retirement.ts";
import { actor, fixture, requirements } from "./helpers.ts";

const config = (baseBranch = "dev"): Configuration => ({
    repositories: { common: { provider: "github", hostname: "github.com", slug: "example/common", baseBranch, account: "test-account", localPath: "." } },
    boards: { organization: "example", project: "Engineering", workItemType: "Product Backlog Item", areaPath: "Engineering\\Client", iterationPath: "Engineering\\Current", assignee: "", parentId: null },
});

const noExceptions = () => ({ apiIpcContractChange: false, behaviorChangeBeyondSwitch: false, addsReplacementSwitch: false, removesIndependentFallback: false, unresolvedDecisions: [] as string[] });
const note = (overrides: Record<string, unknown> = {}): Record<string, unknown> => ({
    flights: ["compat_v1_enabled"],
    repository: "common",
    permanentBehavior: "The compatible response shape that is returned while the flight is ON becomes the only behavior.",
    deletionBoundaries: ["Flight definition compat_v1_enabled", "The OFF-only branch in A.call"],
    retainedFallbacks: ["The error path for an unavailable provider", "The public A.call signature"],
    exposureUncertainty: "Current production exposure of the flight has not been confirmed from this note.",
    focusedTests: ["A compatibility test"],
    proposedReviewer: "Example Reviewer",
    rollbackConfiguration: "Keep the remote configuration entry until older binaries age out.",
    exceptions: noExceptions(),
    files: ["A.kt"],
    ...overrides,
});

const rejects = (code: string) => (error: unknown) => error instanceof FactoryError && error.code === code;

function consent() {
    return { ...actor, reference: randomUUID() };
}

function approveRequirements(app: Application) {
    const feature = app.execute({ kind: "create_feature", requestId: randomUUID(), input: requirements() }, actor);
    app.execute({ kind: "approve_requirements", featureId: feature.id, expectedRevision: feature.current.id }, actor,
        { granted: true, revisionId: feature.current.id, actor });
    return app.registry.get(feature.id);
}

function readyFeature() {
    const f = fixture();
    f.app.lifecycle.configure(config(), actor);
    return { f, feature: approveRequirements(f.app) };
}

function approve(app: Application, featureId: string, stage: "retirement" | "backlog" | "dispatch") {
    const preview = app.lifecycle.gate(featureId, stage);
    return app.lifecycle.decide(featureId, stage, preview.scopeHash, true, consent());
}

test("a note records unverified history and authorship without ever upgrading them to verified", () => {
    const missing = parseRetirementNote(note(), config());
    assert.deepEqual(missing.historicalEnableEvidence, { status: "not_provided" });
    assert.deepEqual(missing.authorshipContext, { status: "not_provided" });
    assert.deepEqual(missing.proposedReviewer, { name: "Example Reviewer", assignment: "proposed" });

    const provided = parseRetirementNote(note({ historicalEnableEvidence: "Enabled in production for 90 days per prior report.", authorshipContext: "Believed to be added by the owning team." }), config());
    assert.deepEqual(provided.historicalEnableEvidence, { status: "unverified", detail: "Enabled in production for 90 days per prior report." });
    assert.deepEqual(provided.authorshipContext, { status: "unverified", detail: "Believed to be added by the owning team." });
    assert.deepEqual(parseRetirementNote(provided, config()), provided, "a stored note must parse to itself");

    for (const field of ["historicalEnableEvidence", "authorshipContext"]) {
        assert.throws(() => parseRetirementNote(note({ [field]: { status: "verified", detail: "Checked." } }), config()), rejects("invalid_retirement_note"));
    }
    assert.throws(() => parseRetirementNote(note({ proposedReviewer: { name: "Example Reviewer", assignment: "accepted" } }), config()), rejects("invalid_retirement_note"));
});

test("a note is strict about shape, repository, flights, and explicit exception answers", () => {
    assert.throws(() => parseRetirementNote(note({ surprise: true }), config()));
    assert.throws(() => parseRetirementNote(note({ repository: "missing" }), config()), rejects("invalid_retirement_note"));
    assert.throws(() => parseRetirementNote(note({ flights: ["one", "one"] }), config()), rejects("invalid_retirement_note"));
    assert.throws(() => parseRetirementNote(note({ flights: [] }), config()));
    assert.throws(() => parseRetirementNote(note({ deletionBoundaries: [] }), config()));
    assert.throws(() => parseRetirementNote(note({ retainedFallbacks: [] }), config()));
    assert.throws(() => parseRetirementNote(note({ exceptions: { ...noExceptions(), apiIpcContractChange: "no" } }), config()), rejects("invalid_retirement_note"));
    const { apiIpcContractChange: _omitted, ...incomplete } = noExceptions();
    assert.throws(() => parseRetirementNote(note({ exceptions: incomplete }), config()));
});

for (const [name, exceptions] of [
    ["an API or IPC contract change", { apiIpcContractChange: true }],
    ["a behavior change beyond removing the switch", { behaviorChangeBeyondSwitch: true }],
    ["a replacement switch", { addsReplacementSwitch: true }],
    ["removing an independent fallback", { removesIndependentFallback: true }],
    ["an unresolved material decision", { unresolvedDecisions: ["Whether older clients still read the old field."] }],
] as const) {
    test(`${name} requires the standard design route and stores nothing`, async () => {
        const { f, feature } = readyFeature();
        try {
            const input = note({ exceptions: { ...noExceptions(), ...exceptions } });
            assert.throws(() => assertMechanical(parseRetirementNote(input, config())), rejects("full_design_required"));
            assert.throws(() => f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, input), rejects("full_design_required"));
            assert.throws(() => f.app.prepare({ kind: "save_retirement_note", featureId: feature.id, expectedRevision: feature.current.id, note: input }), rejects("full_design_required"));
            assert.equal(f.store.onRetirementRoute(feature.id), false);
            assert.equal(f.store.latest(feature.id, "retirement"), null);
            assert.throws(() => f.app.lifecycle.plan(feature.id), rejects("plan_required"), "the standard route keeps its planning requirement");
        } finally { f.cleanup(); }
    });
}

test("saving a note requires approved current criteria, a current revision, and a configured repository", () => {
    const f = fixture();
    try {
        f.app.lifecycle.configure(config(), actor);
        const draft = f.app.execute({ kind: "create_feature", requestId: randomUUID(), input: requirements() }, actor);
        assert.throws(() => f.app.lifecycle.saveRetirementNote(draft.id, draft.current.id, note()), rejects("requirements_approval_required"));
        const approved = approveRequirements(f.app);
        assert.throws(() => f.app.lifecycle.saveRetirementNote(approved.id, "stale-revision", note()), rejects("stale_revision"));
        assert.throws(() => f.app.lifecycle.saveRetirementNote(approved.id, approved.current.id, note({ repository: "other" })), rejects("invalid_retirement_note"));
        assert.equal(f.store.latest(approved.id, "retirement"), null);
    } finally { f.cleanup(); }
});

const requirementList = requirements().requirements;

test("call sites are retired in parallel first and the definition repository last, with one item per repository", () => {
    const withRepos = config();
    for (const key of ["msal", "broker"]) withRepos.repositories[key] = { ...withRepos.repositories.common!, slug: `example/${key}` };
    const callSites = [
        { repository: "msal", deletionBoundaries: ["The OFF branch in M.call"], files: ["M.kt"], focusedTests: ["An MSAL test"] },
        { repository: "broker", deletionBoundaries: ["The OFF branch in B.call"], focusedTests: ["A broker test"] },
    ];
    const parsed = parseRetirementNote(note({ callSites }), withRepos);
    assert.deepEqual(parseRetirementNote(parsed, withRepos), parsed, "a stored multi-repository note must parse to itself");
    const items = deriveRetirementPlan(parsed, withRepos, requirementList).items;
    assert.deepEqual(items.map((item) => [item.id, item.repository]), [
        [`${RETIREMENT_ITEM_ID}-msal`, "msal"], [`${RETIREMENT_ITEM_ID}-broker`, "broker"], [RETIREMENT_ITEM_ID, "common"],
    ]);
    assert.deepEqual(items[0]!.dependsOn, []);
    assert.deepEqual(items[1]!.dependsOn, []);
    assert.deepEqual(items[2]!.dependsOn, [`${RETIREMENT_ITEM_ID}-msal`, `${RETIREMENT_ITEM_ID}-broker`]);
    assert.match(items[0]!.description, /The OFF branch in M\.call/);
    assert.doesNotMatch(items[0]!.description, /The OFF branch in A\.call/);
    assert.match(items[0]!.description, /Leave the flight definition in common untouched/);
    assert.match(items[2]!.description, /runs only after the call sites in msal, broker are removed/);
    for (const bad of [
        [{ ...callSites[0]!, repository: "common" }],
        [callSites[0]!, callSites[0]!],
        [{ ...callSites[0]!, repository: "missing" }],
    ]) assert.throws(() => parseRetirementNote(note({ callSites: bad }), withRepos), rejects("invalid_retirement_note"));
    for (const bad of [[], [{ ...callSites[0]!, surprise: true }], [{ ...callSites[0]!, focusedTests: [] }]]) {
        assert.throws(() => parseRetirementNote(note({ callSites: bad }), withRepos));
    }
});

test("a note without call sites derives exactly the same single item as before", () => {
    const parsed = parseRetirementNote(note(), config());
    assert.equal("callSites" in parsed, false, "the stored note must not gain a callSites key");
    const items = deriveRetirementPlan(parsed, config(), requirementList).items;
    assert.equal(items.length, 1);
    assert.equal(items[0]!.id, RETIREMENT_ITEM_ID);
    assert.deepEqual(items[0]!.dependsOn, []);
    assert.doesNotMatch(items[0]!.description, /call-site removal|definition removal/);
});

test("a saved note derives one execution item and needs a genuine approval without any design or plan", async () => {
    const { f, feature } = readyFeature();
    try {
        assert.throws(() => f.app.lifecycle.gate(feature.id, "retirement"), rejects("retirement_note_required"));
        const saved = await f.app.dispatch({ kind: "save_retirement_note", featureId: feature.id, expectedRevision: feature.current.id, note: note() }, actor);
        assert.ok(object(saved.retirementNote, "Saved note").id);
        assert.equal(f.store.onRetirementRoute(feature.id), true);
        assert.equal(f.store.latest(feature.id, "design"), null);
        assert.equal(f.store.latest(feature.id, "plan"), null);

        const derived = f.app.lifecycle.plan(feature.id).value;
        assert.equal(derived.items.length, 1);
        assert.equal(derived.items[0]!.id, RETIREMENT_ITEM_ID);
        assert.deepEqual(derived.items[0]!.dependsOn, []);
        assert.deepEqual(derived.items[0]!.tests, ["A compatibility test"]);
        assert.match(derived.items[0]!.description, /Do not add a replacement flight, kill switch/);
        assert.match(derived.items[0]!.description, /The public A\.call signature/);

        const gate = f.app.lifecycle.gate(feature.id, "retirement");
        assert.equal(gate.ready, true);
        assert.equal(gate.approved, false);
        assert.match(String(object(gate.scope, "Scope").effect), /does not authorize merging, releasing, production configuration changes/);
        assert.throws(() => f.app.lifecycle.gate(feature.id, "plan"), rejects("retirement_route_active"));
        assert.throws(() => f.app.lifecycle.gate(feature.id, "design"), rejects("retirement_route_active"));

        const command = { kind: "approve_stage", featureId: feature.id, stage: "retirement", expectedScopeHash: gate.scopeHash, approved: true };
        const prepared = f.app.prepare(command);
        assert.ok(prepared.consentKey, "approving the note is an exact-scope human confirmation");
        assert.match(prepared.decision!.review, /Flight-retirement note approval review/);
        assert.match(prepared.decision!.review, /Flight\(s\): compat_v1_enabled/);
        assert.match(prepared.decision!.review, /The OFF-only branch in A\.call/);
        assert.match(prepared.decision!.review, /The public A\.call signature/);
        assert.match(prepared.decision!.review, /Historical production-enable evidence: Not provided \(not verified here and not a gate\)/, "missing evidence stays visible rather than being hidden or waived");
        assert.ok(prepared.decision!.review.includes(gate.scopeHash));
        await assert.rejects(() => f.app.dispatch(command, actor), rejects("consent_required"));
        await assert.rejects(() => f.app.dispatch(command, actor, { granted: true, revisionId: "another-scope", actor }), rejects("consent_required"));
        assert.equal(f.app.lifecycle.gate(feature.id, "retirement").approved, false);
        await f.app.dispatch(command, actor, { granted: true, revisionId: prepared.consentKey, actor });
        assert.equal(f.app.lifecycle.gate(feature.id, "retirement").approved, true);

        // The note approval authorizes nothing else: remote work and coding still need their own approvals.
        assert.equal(f.app.lifecycle.gate(feature.id, "backlog").approved, false);
        assert.equal(f.app.lifecycle.gate(feature.id, "dispatch").approved, false);
        assert.equal(f.app.lifecycle.gate(feature.id, "complete").ready, false);
    } finally { f.cleanup(); }
});

test("backlog and dispatch cannot run on an unapproved, stale, or replaced note", async () => {
    const { f, feature } = readyFeature();
    try {
        f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note());
        const backlog = f.app.lifecycle.gate(feature.id, "backlog");
        assert.equal(backlog.ready, false);
        assert.match(backlog.blockers.join("\n"), /Approve the exact retirement note before creating remote work/);
        await assert.rejects(() => f.app.lifecycle.backlog(feature.id), FactoryError);
        assert.throws(() => f.app.lifecycle.begin(feature.id, "implement", actor), FactoryError);

        const approval = approve(f.app, feature.id, "retirement");
        assert.equal(f.app.lifecycle.gate(feature.id, "backlog").ready, true);
        assert.equal(object(f.app.lifecycle.gate(feature.id, "backlog").scope, "Backlog scope").retirementApprovalId, approval.id);

        // A different note is a different scope: the earlier approval no longer applies.
        f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note({ deletionBoundaries: ["Flight definition compat_v1_enabled"] }));
        assert.equal(f.app.lifecycle.gate(feature.id, "retirement").approved, false);
        assert.equal(f.app.lifecycle.gate(feature.id, "backlog").ready, false);
        const stale = { kind: "approve_stage", featureId: feature.id, stage: "retirement", expectedScopeHash: approval.scopeHash, approved: true };
        assert.throws(() => f.app.prepare(stale), rejects("stale_scope"));

        // A changed repository configuration makes the note stale; the route stays closed to design/plan.
        approve(f.app, feature.id, "retirement");
        f.app.lifecycle.configure(config("release"), actor);
        assert.throws(() => f.app.lifecycle.gate(feature.id, "retirement"), rejects("retirement_note_required"));
        assert.throws(() => f.app.lifecycle.plan(feature.id), rejects("retirement_note_required"));
        assert.equal(f.store.onRetirementRoute(feature.id), true);
        assert.throws(() => f.app.lifecycle.begin(feature.id, "design", actor), rejects("retirement_route_active"));
        const step = nextStep(f.store.view(feature.id), []);
        assert.equal(step.title, "Save a current retirement note");
        f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note());
        assert.equal(f.app.lifecycle.gate(feature.id, "retirement").approved, false);
    } finally { f.cleanup(); }
});

test("the retirement and standard routes are mutually exclusive", async () => {
    const { f, feature } = readyFeature();
    const standard = approveRequirements(f.app);
    try {
        f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note());
        for (const workflow of ["design", "plan"]) {
            assert.throws(() => f.app.lifecycle.begin(feature.id, workflow as "design" | "plan", actor), rejects("retirement_route_active"));
            assert.throws(() => f.app.prepare({ kind: "start_workflow", featureId: feature.id, workflow }), rejects("retirement_route_active"));
        }
        for (const stage of ["design", "plan"]) {
            assert.throws(() => f.app.prepare({ kind: "request_revision", featureId: feature.id, stage, expectedArtifactId: "any", feedback: "Change it." }), rejects("retirement_route_active"));
        }

        // The other direction: a feature that already has a design cannot pick up a note.
        f.store.artifact(standard.id, "design", standard.current.id, { recommendation: "GO to Planning" });
        assert.throws(() => f.app.lifecycle.saveRetirementNote(standard.id, standard.current.id, note()), rejects("standard_route_active"));
        assert.throws(() => f.app.lifecycle.gate(standard.id, "retirement"), rejects("retirement_note_required"));
        assert.throws(() => f.app.lifecycle.plan(standard.id), rejects("plan_required"));
        assert.equal(f.store.onRetirementRoute(standard.id), false);
    } finally { f.cleanup(); }
});

const evidenceOnlyDesign = (overrides: Record<string, unknown> = {}) => ({
    recommendation: "needs clarification", reviewReady: false, planningReady: false, design: null, evidence: [], ...overrides,
});

test("evidence-only unsuccessful design attempts do not keep a feature off the retirement route", async () => {
    const { f, feature } = readyFeature();
    try {
        const first = f.store.artifact(feature.id, "design", feature.current.id, evidenceOnlyDesign());
        const second = f.store.artifact(feature.id, "design", feature.current.id, evidenceOnlyDesign({ evidence: ["source reference format"] }));
        assert.notEqual(first.id, second.id);

        const saved = f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note());
        assert.equal(f.store.onRetirementRoute(feature.id), true);
        assert.deepEqual(f.store.state(feature.id).artifacts.filter((item) => item.kind === "design").map((item) => item.id), [first.id, second.id],
            "the historical attempts are retained, not deleted or rewritten");
        assert.equal(f.store.state(feature.id).artifacts.some((item) => item.kind === "plan"), false, "no plan is created");
        assert.equal(f.store.latest(feature.id, "retirement")?.id, saved.id);
        assert.equal(f.store.view(feature.id).lifecycleStatus, "retirement_review");

        for (const workflow of ["design", "plan"]) {
            assert.throws(() => f.app.lifecycle.begin(feature.id, workflow as "design" | "plan", actor), rejects("retirement_route_active"));
        }
        assert.throws(() => f.app.lifecycle.decide(feature.id, "design", "0".repeat(64), true, consent()), rejects("retirement_route_active"));

        const gates = (["design", "plan", "retirement", "backlog", "dispatch", "complete"] as const).map((stage) => {
            try { return { available: true, ...f.app.lifecycle.gate(feature.id, stage) }; }
            catch (error) { return { available: false, stage, reason: (error as Error).message }; }
        });
        assert.equal(nextStep(f.store.view(feature.id), gates).title, "Review the retirement note");

        approve(f.app, feature.id, "retirement");
        assert.equal(f.store.view(feature.id).lifecycleStatus, "ready_for_backlog");
        const backlog = f.app.lifecycle.gate(feature.id, "backlog");
        assert.equal(backlog.ready, true, "the approved note makes the backlog scope reviewable");
        assert.equal(backlog.approved, false, "backlog still needs its own approval");
        assert.equal(f.app.lifecycle.plan(feature.id).value.items[0]?.id, RETIREMENT_ITEM_ID);
    } finally { f.cleanup(); }
});

test("a genuine design, plan, approval, run, or delivery effect still keeps a feature on the standard route", () => {
    const standardCases: Array<[string, (f: ReturnType<typeof fixture>, featureId: string, revision: string) => void]> = [
        ["a ready design", (f, id, rev) => { f.store.artifact(id, "design", rev, evidenceOnlyDesign({ recommendation: "Ready for human review", reviewReady: true, design: { title: "Design" } })); }],
        ["a design that was authored but is not ready", (f, id, rev) => { f.store.artifact(id, "design", rev, evidenceOnlyDesign({ design: { title: "Draft design" } })); }],
        ["a sparse design packet without the evidence-only markers", (f, id, rev) => { f.store.artifact(id, "design", rev, { recommendation: "needs clarification" }); }],
        ["a design that claims review readiness", (f, id, rev) => { f.store.artifact(id, "design", rev, evidenceOnlyDesign({ reviewReady: true })); }],
        ["a plan", (f, id, rev) => { f.store.artifact(id, "design", rev, evidenceOnlyDesign()); f.store.artifact(id, "plan", rev, { items: [] }); }],
        ["an approved decision on an evidence-only design", (f, id, rev) => {
            const design = f.store.artifact(id, "design", rev, evidenceOnlyDesign());
            f.store.change(id, (state) => { state.decisions.push({ id: randomUUID(), stage: "design", targetId: design.id, scopeHash: "x", scope: null, approved: true, actor, createdAt: new Date().toISOString() }); });
        }],
        ["an active run", (f, id, rev) => {
            f.store.artifact(id, "design", rev, evidenceOnlyDesign());
            f.store.change(id, (state) => { state.executions.push({ id: randomUUID(), status: "running", kind: "design" } as never); });
        }],
    ];
    for (const [name, arrange] of standardCases) {
        const { f, feature } = readyFeature();
        try {
            arrange(f, feature.id, feature.current.id);
            const expected = name === "an active run" ? "execution_exists" : "standard_route_active";
            assert.throws(() => f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note()), rejects(expected), name);
            assert.equal(f.store.onRetirementRoute(feature.id), false, name);
        } finally { f.cleanup(); }
    }

    // Delivery effects created from an earlier note still lock it, even when only evidence-only attempts exist.
    const { f, feature } = readyFeature();
    try {
        f.store.artifact(feature.id, "design", feature.current.id, evidenceOnlyDesign());
        const saved = f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note());
        f.store.change(feature.id, (state) => {
            state.operations.push({ id: randomUUID(), planId: saved.id, itemId: RETIREMENT_ITEM_ID, kind: "work_item", status: "completed" } as never);
        });
        assert.throws(() => f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note({ exposureUncertainty: "Changed after work was created." })), rejects("retirement_note_locked"));
    } finally { f.cleanup(); }
});

test("only an unsuccessful design that authored nothing counts as an evidence-only attempt", () => {
    const attempt = (kind: "design" | "plan", content: unknown) => isEvidenceOnlyDesignAttempt({ kind, content } as never);
    assert.equal(attempt("design", evidenceOnlyDesign()), true);
    assert.equal(attempt("design", evidenceOnlyDesign({ recommendation: "Ready for human review" })), false);
    assert.equal(attempt("design", evidenceOnlyDesign({ recommendation: "GO to Planning" })), false);
    assert.equal(attempt("design", evidenceOnlyDesign({ planningReady: true })), false);
    assert.equal(attempt("design", (() => { const d = evidenceOnlyDesign(); delete (d as Record<string, unknown>).reviewReady; return d; })()), true);
    assert.equal(attempt("design", evidenceOnlyDesign({ design: undefined })), false);
    assert.equal(attempt("design", evidenceOnlyDesign({ design: {} })), false);
    assert.equal(attempt("design", "needs clarification"), false);
    assert.equal(attempt("design", null), false);
    assert.equal(attempt("design", []), false);
    assert.equal(attempt("plan", evidenceOnlyDesign()), false);
});

test("a note cannot be replaced once remote work or a run exists for it", () => {
    const { f, feature } = readyFeature();
    try {
        // Work created from a note of an earlier requirements revision still locks replacement.
        f.store.change(feature.id, (state) => {
            state.artifacts.push({ id: "earlier-note", kind: "retirement", requirementsRevision: "earlier-revision" } as never);
            state.operations.push({ id: randomUUID(), planId: "earlier-note", itemId: RETIREMENT_ITEM_ID, kind: "work_item", status: "completed" } as never);
        });
        assert.throws(() => f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note()), rejects("retirement_note_locked"));
    } finally { f.cleanup(); }
});

test("a stale-configuration note still drives the displayed retirement status", () => {
    const { f, feature } = readyFeature();
    try {
        f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note());
        const before = f.store.view(feature.id);
        assert.ok(before.currentArtifacts.retirement);
        f.app.lifecycle.configure(config("release"), actor);
        const stale = f.store.view(feature.id);
        assert.equal(stale.lifecycleStatus, before.lifecycleStatus, "status does not regress to a design status");
        assert.equal(stale.currentArtifacts.retirement, undefined, "currentArtifacts stays strict");
    } finally { f.cleanup(); }
});

test("a note with created work cannot be replaced", () => {
    const { f, feature } = readyFeature();
    try {
        const saved = f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note());
        f.store.change(feature.id, (state) => {
            state.operations.push({ id: randomUUID(), planId: saved.id, itemId: RETIREMENT_ITEM_ID, kind: "work_item", status: "completed" } as never);
        });
        assert.throws(() => f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note({ exposureUncertainty: "Changed after work was created." })), rejects("retirement_note_locked"));
    } finally { f.cleanup(); }
});

test("re-saving an earlier note makes it current again", async () => {
    const { f, feature } = readyFeature();
    try {
        const a = f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note());
        f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note({ deletionBoundaries: ["Flight definition compat_v1_enabled"] }));
        const again = f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note());
        assert.equal(f.store.basis(feature.id)?.id, again.id);
        assert.notEqual(again.id, a.id, "an earlier identical note must not be reused while it is not the latest");
        assert.equal(f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note()).id, again.id, "an identical re-save of the current note is unchanged");
    } finally { f.cleanup(); }
});

test("restoring an earlier configuration does not reactivate a superseded note or its approval", () => {
    const { f, feature } = readyFeature();
    try {
        f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note());
        approve(f.app, feature.id, "retirement");
        f.app.lifecycle.configure(config("release"), actor);
        f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note());
        f.app.lifecycle.configure(config(), actor);
        assert.equal(f.store.latest(feature.id, "retirement"), null);
        assert.throws(() => f.app.lifecycle.gate(feature.id, "retirement"), rejects("retirement_note_required"));
    } finally { f.cleanup(); }
});

test("a call-site item carries repo-scoped criteria while the single-repository item is unchanged", () => {
    const withRepos = config();
    withRepos.repositories.msal = { ...withRepos.repositories.common!, slug: "example/msal" };
    const callSites = [{ repository: "msal", deletionBoundaries: ["The OFF branch in M.call"], focusedTests: ["An MSAL test"] }];
    const items = deriveRetirementPlan(parseRetirementNote(note({ callSites }), withRepos), withRepos, requirementList).items;
    const single = deriveRetirementPlan(parseRetirementNote(note(), config()), config(), requirementList).items[0]!;
    assert.notDeepEqual(items[0]!.acceptanceCriteria, items[1]!.acceptanceCriteria);
    assert.match(items[0]!.acceptanceCriteria[0]!, /flight definition is untouched/);
    assert.deepEqual(items[1]!.acceptanceCriteria, single.acceptanceCriteria);
});

test("saving a note is a shared command that a local draft cannot advance", async () => {
    const { f, feature } = readyFeature();
    try {
        const command = { kind: "save_retirement_note", featureId: feature.id, expectedRevision: feature.current.id, note: note() };
        await assert.rejects(() => f.app.preview(command), rejects("publish_required"));
        const prepared = f.app.prepare(command);
        assert.equal(prepared.consentKey, null, "recording a note authorizes nothing, so it needs no confirmation");
        assert.throws(() => f.app.prepare({ ...command, extra: true }));
    } finally { f.cleanup(); }
});

test("the next step and gate listing follow the retirement route", () => {
    const { f, feature } = readyFeature();
    try {
        f.app.lifecycle.saveRetirementNote(feature.id, feature.current.id, note());
        const gates = (["design", "plan", "retirement", "backlog", "dispatch", "complete"] as const).map((stage) => {
            try { return { available: true, ...f.app.lifecycle.gate(feature.id, stage) }; }
            catch (error) { return { available: false, stage, reason: (error as Error).message }; }
        });
        assert.equal(gates.find((gate) => gate.stage === "plan")?.available, false);
        assert.equal(gates.find((gate) => gate.stage === "retirement")?.available, true);
        const review = nextStep(f.store.view(feature.id), gates);
        assert.equal(review.title, "Review the retirement note");
        assert.ok(!review.action, "a note review is a decision, not a workflow launch");

        approve(f.app, feature.id, "retirement");
        const afterApproval = gates.map((gate) => {
            try { return { available: true, ...f.app.lifecycle.gate(feature.id, gate.stage as never) }; }
            catch (error) { return { available: false, stage: gate.stage, reason: (error as Error).message }; }
        });
        const next = nextStep(f.store.view(feature.id), afterApproval);
        assert.notEqual(next.title, "Turn the design into a plan");
        assert.notEqual(next.title, "Ready, not running.");
        assert.notEqual(next.action?.command?.workflow, "plan");
    } finally { f.cleanup(); }
});

test("a derived plan is rejected when it cannot represent the note", () => {
    const parsed = parseRetirementNote(note({ files: ["C:\\Users\\someone\\A.kt"] }), config());
    assert.throws(() => deriveRetirementPlan(parsed, config(), requirementList));
    const plan = deriveRetirementPlan(parseRetirementNote(note(), config()), config(), requirementList);
    assert.deepEqual(plan.blockingUnknowns, []);
    assert.ok(plan.items[0]!.acceptanceCriteria.some((entry) => /unchanged/.test(entry)));
    assert.ok(plan.items[0]!.acceptanceCriteria.includes(requirementList[0]!.text));
});

test("an unrelated standard feature is unaffected by the new route", () => {
    const f = fixture();
    try {
        f.app.lifecycle.configure(config(), actor);
        const feature = approveRequirements(f.app);
        assert.throws(() => f.app.lifecycle.gate(feature.id, "plan"), rejects("plan_required"));
        assert.equal(f.store.onRetirementRoute(feature.id), false);
        const step = nextStep(f.store.view(feature.id), []);
        assert.equal(step.action?.command?.workflow, "design");
    } finally { f.cleanup(); }
});
