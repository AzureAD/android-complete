// Copyright (c) Microsoft Corporation. All rights reserved.

import type { CopilotClient, PermissionHandler, SessionConfig } from "@github/copilot-sdk";
import { createHash, randomUUID } from "node:crypto";
import { existsSync, realpathSync, statSync } from "node:fs";
import path from "node:path";
import { DatabaseSync } from "node:sqlite";
import type { Application } from "../core/application.ts";
import { FactoryError } from "../core/contracts.ts";
import type { FactoryFeature } from "../core/lifecycle-contracts.ts";
import { runImmediateTransaction, runWithSqliteRetry } from "../core/registry.ts";

type ArtifactRecord = FactoryFeature["factory"]["artifacts"][number];
import {
    parseQaRequest,
    type FeatureQaContext,
    type FeatureQaContextSummary,
    type FeatureQaEntry,
    type FeatureQaLiveStep,
    type FeatureQaResponse,
    type FeatureQaSessionInfo,
} from "../core/qa-contracts.ts";
import { projectSdkModule, requireRuntime } from "../core/runtime-health.ts";

const CANDIDATE_SUBREPOS = [
    "common",
    "msal",
    "broker",
    "adal",
    "authenticator",
    "design-docs",
    "1ES-Pipelines",
    "tools/software-factory",
] as const;

const QA_TIMEOUT_MS = 180_000;

const QA_SYSTEM_INSTRUCTIONS = [
    "You are the Software Factory Studio Advisor — a strictly read-only engineering & architecture copilot embedded inside the Software Factory dashboard.",
    "Your job is to help the engineer understand, stress-test, and verify requirements, architecture designs, independent reviewer findings, author/planner/coder resolutions, planned PBIs, and code implementations/PRs for this feature WITHOUT disrupting any active Factory workflow.",
    "",
    "Operating rules:",
    "1. Strictly read-only: never attempt to edit files, run shell commands, or mutate Factory/ADO/GitHub state.",
    "2. Where Factory artifacts live: ALL Software Factory feature metadata, Stage 0 requirements, Stage 2 design sections/change-records/traceability/evidence/review rounds, Stage 3 plan & PBI review rounds, Stage 5 coder/reviewer/observer/repair records, and Stage 6 acceptance validation results live in the Software Factory SQLite/ADO database and are ALREADY serialized inline in the Feature Context Pack below — they do NOT exist as files in the git worktree. NEVER search the workspace for Factory artifact UUIDs, review JSONs, or execution logs.",
    "3. When to use workspace read tools: use read-only file/search tools (`view`, `read`, `glob`, `grep`, `rg`) ONLY when you need to inspect actual product source code, unit tests, build scripts, `design-docs`, or `1ES-Pipelines` beyond what is already quoted in the Feature Context Pack.",
    "4. How multi-round reviews & resolutions work: in Design, Plan, and Code review histories, Round N records the Independent Reviewer's objections (`findings` with `evidence` + `requiredChange`, failed `criteria`, `validationErrors`, `blockingUnknowns`), and Round N+1 records how the Author/Planner/Coder resolved them (visible via Round N+1's `changeChecks` rationales, updated `CHG-*` / traceability / section / PBI / builder summaries, and zero remaining findings).",
    "5. Concise, evidence-first & actionable: lead with the direct answer, cite exact finding IDs (`F-1`, `CHG-6`, `[R1]`) and `path:line` source references, explain trade-offs clearly, and when asked how to change something, provide concrete wording ready for revision feedback or PR review comments.",
    "6. Respect artifact currency: any section labeled `Historical / Superseded Artifacts (NOT Current)` contains invalidated history only — never treat it as the active design/plan or recommend obsolete work without stating that it must be regenerated against the current scope.",
].join("\n");

export interface QaResponderTurnInput {
    featureId: string;
    sessionId: string;
    turnIndex: number;
    isNewSession: boolean;
    staleContext: boolean;
    question: string;
    context: FeatureQaContext | null;
    prompt: string;
    contextPack: string;
    contextSummary: FeatureQaContextSummary;
    priorEntries: FeatureQaEntry[];
    onDelta: (delta: string) => void;
    onStepStart: (toolCallId: string, toolName: string, target: string) => void;
    onStepComplete: (toolCallId: string, success: boolean) => void;
    onPhase: (phase: string) => void;
}

export type QaResponder = (input: QaResponderTurnInput) => Promise<string>;

export type QaStreamEvent =
    | { type: "qa-started"; featureId: string; entryId: string; sessionId: string; turnIndex: number; livePhase: string }
    | { type: "qa-delta"; featureId: string; entryId: string; delta: string; livePhase: string }
    | { type: "qa-step"; featureId: string; entryId: string; livePhase: string; steps: FeatureQaLiveStep[] }
    | { type: "qa-phase"; featureId: string; entryId: string; livePhase: string }
    | { type: "qa-complete"; featureId: string; entryId: string; status: "completed" | "error" }
    | { type: "qa-reset"; featureId: string };

interface StoredSessionRow {
    session_id: string;
    feature_id: string;
    context_fingerprint: string;
    turn_count: number;
    active: number;
    created_at: string;
    updated_at: string;
}

interface StoredEntryRow {
    id: string;
    feature_id: string;
    session_id: string;
    turn_index: number;
    question: string;
    context_json: string | null;
    status: "running" | "completed" | "error";
    answer: string;
    error: string | null;
    live_phase: string | null;
    live_steps_json: string;
    duration_ms: number | null;
    created_at: string;
    completed_at: string | null;
}

interface InFlightTurnState {
    entryId: string;
    answer: string;
    livePhase: string;
    stepsByCallId: Map<string, FeatureQaLiveStep>;
    steps: FeatureQaLiveStep[];
    promise: Promise<void>;
}

function asRecord(value: unknown): Record<string, unknown> | null {
    return value !== null && typeof value === "object" && !Array.isArray(value)
        ? (value as Record<string, unknown>)
        : null;
}

function asArray(value: unknown): unknown[] {
    return Array.isArray(value) ? value : [];
}

function truncateText(value: string, maxChars: number): string {
    const trimmed = value.trim();
    if (trimmed.length <= maxChars) return trimmed;
    return `${trimmed.slice(0, maxChars)}\n…[truncated — inspect source directly if needed]`;
}

function selectCurrentArtifact(
    artifacts: ArtifactRecord[],
    kind: string,
    currentIds: Record<string, unknown> | null,
    constraints: { requirementsRevision: string; parentId?: string | null },
): ArtifactRecord | undefined {
    if (currentIds && Object.prototype.hasOwnProperty.call(currentIds, kind)) {
        const pointer = currentIds[kind];
        if (typeof pointer !== "string" || !pointer) return undefined;
        return artifacts.find((entry) => entry.id === pointer && entry.kind === kind);
    }
    for (let index = artifacts.length - 1; index >= 0; index -= 1) {
        const candidate = artifacts[index];
        if (!candidate || candidate.kind !== kind) continue;
        if (candidate.requirementsRevision !== constraints.requirementsRevision) continue;
        if (constraints.parentId !== undefined && candidate.parentId !== constraints.parentId) continue;
        return candidate;
    }
    return undefined;
}

function summarizeHistoricalArtifact(artifact: ArtifactRecord): string {
    const content = asRecord(artifact.content) ?? {};
    const innerDesign = asRecord(content.design) ?? content;
    if (artifact.kind === "design") {
        const summary = typeof innerDesign.summary === "string" && innerDesign.summary.trim()
            ? truncateText(innerDesign.summary, 400)
            : (typeof content.summary === "string" && content.summary.trim() ? truncateText(content.summary, 400) : "");
        const rec = typeof content.recommendation === "string" ? `, recommendation=\`${content.recommendation}\`` : "";
        return `- **Superseded Design** (\`${artifact.id}\`, requirementsRevision=\`${artifact.requirementsRevision}\`, generation=${artifact.generation}, created=\`${artifact.createdAt}\`${rec})${summary ? ` — ${summary}` : ""}`;
    }
    if (artifact.kind === "plan") {
        const items = asArray(content.items);
        const summary = typeof content.summary === "string" && content.summary.trim()
            ? truncateText(content.summary, 400)
            : "";
        return `- **Superseded Plan** (\`${artifact.id}\`, requirementsRevision=\`${artifact.requirementsRevision}\`, parentId=\`${artifact.parentId ?? "none"}\`, generation=${artifact.generation}, created=\`${artifact.createdAt}\`, ${items.length} PBI(s))${summary ? ` — ${summary}` : ""}`;
    }
    return `- **Superseded ${artifact.kind}** (\`${artifact.id}\`, requirementsRevision=\`${artifact.requirementsRevision}\`, created=\`${artifact.createdAt}\`)`;
}

function discoverReadableRepos(workspace: string): { names: string[]; extraRoots: string[] } {
    const names: string[] = [];
    const extraRoots: string[] = [];
    const seenRealpaths = new Set<string>();
    try {
        seenRealpaths.add(process.platform === "win32" ? realpathSync(workspace).toLowerCase() : realpathSync(workspace));
    } catch {
        // Ignore workspace realpath errors
    }
    for (const rel of CANDIDATE_SUBREPOS) {
        const candidate = path.join(workspace, ...rel.split("/"));
        try {
            if (!existsSync(candidate) || !statSync(candidate).isDirectory()) continue;
            names.push(rel);
            const resolved = realpathSync(candidate);
            const normalized = process.platform === "win32" ? resolved.toLowerCase() : resolved;
            if (!seenRealpaths.has(normalized)) {
                seenRealpaths.add(normalized);
                extraRoots.push(resolved);
            }
        } catch {
            // Skip inaccessible directories
        }
    }
    return { names, extraRoots };
}

export function buildFeatureContextPack(feature: FactoryFeature, workspace: string): {
    packText: string;
    fingerprint: string;
    summary: FeatureQaContextSummary;
} {
    const { names: readableRepos } = discoverReadableRepos(workspace);
    const artifacts = feature.factory.artifacts || [];
    const currentIds = asRecord((feature as unknown as Record<string, unknown>).currentArtifacts);
    const currentRevId = feature.current.id;
    const designArtifact = selectCurrentArtifact(artifacts, "design", currentIds, { requirementsRevision: currentRevId });
    const planArtifact = selectCurrentArtifact(artifacts, "plan", currentIds, {
        requirementsRevision: currentRevId,
        parentId: designArtifact?.id ?? null,
    });
    const implementationArtifact = currentIds && Object.prototype.hasOwnProperty.call(currentIds, "implementation")
        ? selectCurrentArtifact(artifacts, "implementation", currentIds, { requirementsRevision: currentRevId })
        : (planArtifact
            ? selectCurrentArtifact(artifacts, "implementation", null, {
                requirementsRevision: currentRevId,
                parentId: planArtifact.id,
            })
            : undefined);
    const monitorArtifact = selectCurrentArtifact(artifacts, "monitor", currentIds, {
        requirementsRevision: currentRevId,
        parentId: planArtifact?.id ?? null,
    });
    const attemptArtifacts = planArtifact
        ? artifacts.filter((entry) => entry.kind === "implementation_attempt" && entry.requirementsRevision === currentRevId && entry.parentId === planArtifact.id)
        : [];

    const lines: string[] = [];
    lines.push(`# Software Factory Feature Context Pack`);
    lines.push(`- **Feature Title:** ${feature.current.title}`);
    lines.push(`- **Feature ID:** \`${feature.id}\` (Revision \`${feature.current.id}\`, #${feature.current.number})`);
    if (feature.shared?.target?.workItemId) {
        const { organization, project, workItemId } = feature.shared.target;
        const adoUrl = `https://dev.azure.com/${encodeURIComponent(organization)}/${encodeURIComponent(project)}/_workitems/edit/${workItemId}`;
        lines.push(`- **ADO Feature:** #${workItemId} (${adoUrl})`);
    }
    lines.push(`- **Lifecycle Status:** \`${feature.lifecycleStatus}\``);
    if (feature.currentProgress) {
        lines.push(`- **Current Progress:** stage=\`${feature.currentProgress.stage}\`, status=\`${feature.currentProgress.status}\`${feature.currentProgress.summary ? ` — ${feature.currentProgress.summary}` : ""}`);
    }
    lines.push(`- **Workspace Readable Checkouts:** ${readableRepos.length ? readableRepos.map((r) => `\`${r}\``).join(", ") : "`workspace root`"}`);

    // Stage 0: Requirements & Scope
    lines.push("", "## 1. Approved Scope & Acceptance Criteria");
    if (feature.current.description?.trim()) {
        lines.push("### Problem / Brief", truncateText(feature.current.description, 4_000));
    }
    const requirements = feature.current.requirements || [];
    if (requirements.length) {
        lines.push("### Acceptance Criteria");
        for (const req of requirements) {
            lines.push(`- **[${req.id}]** ${req.text}`);
        }
    }
    if (feature.current.designTasks?.length) {
        lines.push("### Engineering Design Tasks");
        for (const task of feature.current.designTasks) {
            lines.push(`- ${task}`);
        }
    }
    if (feature.current.blockingUnknowns?.length) {
        lines.push("### Initial Blocking Unknowns");
        for (const unknown of feature.current.blockingUnknowns) {
            lines.push(`- ${unknown}`);
        }
    }

    // Stage 2: Design
    let designReviewRounds = 0;
    if (designArtifact) {
        const content = asRecord(designArtifact.content) ?? {};
        const innerDesign = asRecord(content.design) ?? content;
        const sections = asRecord(innerDesign.sections) ?? asRecord(content.sections) ?? {};
        const reviews = asArray(content.reviews);
        designReviewRounds = reviews.length;
        const recLabel = typeof content.recommendation === "string" ? `, recommendation=\`${content.recommendation}\`` : "";
        lines.push("", `## 2. Technical Design (Artifact \`${designArtifact.id}\`, ${designReviewRounds} review round(s)${recLabel})`);
        if (typeof innerDesign.summary === "string" && innerDesign.summary.trim()) {
            lines.push(truncateText(innerDesign.summary, 2_000));
        } else if (typeof content.summary === "string" && content.summary.trim()) {
            lines.push(truncateText(content.summary, 2_000));
        }
        if (typeof innerDesign.briefMarkdown === "string" && innerDesign.briefMarkdown.trim()) {
            lines.push("### Human Review Brief", truncateText(innerDesign.briefMarkdown, 4_000));
        }
        if (typeof innerDesign.markdown === "string" && innerDesign.markdown.trim()) {
            lines.push("### Detailed Engineering Design", truncateText(innerDesign.markdown, 14_000));
        } else {
            for (const [sectionKey, sectionVal] of Object.entries(sections)) {
                if (typeof sectionVal === "string" && sectionVal.trim()) {
                    lines.push(`### Design Section: ${sectionKey}`, truncateText(sectionVal, 3_600));
                }
            }
        }
        const evidenceObjForMd = asRecord(content.availableEvidence) ?? asRecord(content.evidence);
        if (typeof evidenceObjForMd?.summaryMarkdown === "string" && evidenceObjForMd.summaryMarkdown.trim()) {
            lines.push("### Verified Repository Evidence", truncateText(evidenceObjForMd.summaryMarkdown, 6_000));
        }
        const openDecisions = asArray(innerDesign.openDecisions ?? content.openDecisions).filter((v): v is string => typeof v === "string" && Boolean(v.trim()));
        if (openDecisions.length) {
            lines.push("### Open Design Decisions", ...openDecisions.map((d) => `- ${d}`));
        }
        const evidenceObj = asRecord(content.availableEvidence) ?? asRecord(content.evidence);
        const decisionRegister = asArray(content.decisionRegister).length
            ? asArray(content.decisionRegister)
            : [...asArray(evidenceObj?.decisionRegister), ...asArray(innerDesign.decisionRegister)];
        if (decisionRegister.length) {
            lines.push("### Decision Register");
            for (const rawEntry of decisionRegister.slice(0, 30)) {
                const entry = asRecord(rawEntry);
                if (!entry) continue;
                const id = typeof entry.id === "string" ? entry.id : "D";
                const category = typeof entry.category === "string" ? entry.category : "decision";
                const status = typeof entry.status === "string" ? entry.status : "open";
                const owner = typeof entry.owner === "string" ? entry.owner : "unassigned";
                const question = typeof entry.question === "string" ? truncateText(entry.question, 400) : "";
                const recommendation = typeof entry.recommendation === "string" && entry.recommendation.trim()
                    ? ` | Proposal: ${truncateText(entry.recommendation, 300)}`
                    : "";
                const resolution = typeof entry.resolution === "string" && entry.resolution.trim()
                    ? ` | Resolution: ${truncateText(entry.resolution, 300)}`
                    : "";
                lines.push(`- **${id}** (\`${category}\`, status=\`${status}\`, owner=${owner}): ${question}${recommendation}${resolution}`);
            }
        }
        const assumptions = asArray(innerDesign.assumptions ?? content.assumptions).filter((v): v is string => typeof v === "string" && Boolean(v.trim()));
        if (assumptions.length) {
            lines.push("### Design Assumptions", ...assumptions.map((a) => `- ${a}`));
        }
        const designChanges = asArray(innerDesign.changes ?? content.changes);
        if (designChanges.length) {
            lines.push("### Design Change Records (`CHG-*`)");
            for (const rawChg of designChanges.slice(0, 30)) {
                const chg = asRecord(rawChg);
                if (!chg) continue;
                const id = typeof chg.id === "string" ? chg.id : "CHG";
                const cls = typeof chg.classification === "string" ? chg.classification : "";
                const impl = typeof chg.implementation === "string" ? chg.implementation : "";
                const reqs = asArray(chg.requirementIds).filter((v): v is string => typeof v === "string");
                const baseline = typeof chg.baselineBehavior === "string" ? truncateText(chg.baselineBehavior, 500) : "";
                const delta = typeof chg.requestedDelta === "string" ? truncateText(chg.requestedDelta, 600) : "";
                const meta = [cls ? `\`${cls}\`` : "", impl ? `impl=\`${impl}\`` : "", reqs.length ? `reqs=${reqs.map((r) => `[${r}]`).join(",")}` : ""].filter(Boolean).join(", ");
                lines.push(`- **${id}**${meta ? ` (${meta})` : ""}`);
                if (baseline) lines.push(`  - **Baseline:** ${baseline}`);
                if (delta) lines.push(`  - **Requested Delta:** ${delta}`);
            }
        }
        const traceability = asArray(innerDesign.traceability ?? content.traceability);
        if (traceability.length) {
            lines.push("### Requirement Traceability Matrix");
            for (const rawTrace of traceability.slice(0, 30)) {
                const tr = asRecord(rawTrace);
                if (!tr) continue;
                const reqId = typeof tr.requirementId === "string" ? tr.requirementId : "?";
                const secIds = asArray(tr.sectionIds).filter((v): v is string => typeof v === "string");
                const evIds = asArray(tr.evidenceIds).filter((v): v is string => typeof v === "string");
                const verif = typeof tr.verification === "string" ? truncateText(tr.verification, 600) : "";
                lines.push(`- **[${reqId}]** → sections: ${secIds.map((s) => `\`${s}\``).join(", ") || "n/a"} | evidence: ${evIds.map((e) => `\`${e}\``).join(", ") || "n/a"}${verif ? ` | verification: ${verif}` : ""}`);
            }
        }
        const evidence = asRecord(content.evidence);
        const references = asArray(evidence?.references ?? content.references);
        if (references.length) {
            lines.push("### Key Source Citations (`REF-*`)");
            for (const ref of references.slice(0, 35)) {
                const r = asRecord(ref);
                if (!r) continue;
                const refId = typeof r.id === "string" && r.id ? `**[${r.id}]** ` : "";
                const repoPath = [r.repository, r.path].filter((v): v is string => typeof v === "string" && Boolean(v)).join("/");
                const locator = typeof r.locator === "string" && r.locator
                    ? r.locator
                    : (r.line !== undefined ? `line ${String(r.line)}` : "");
                const note = typeof r.note === "string" ? r.note : typeof r.reason === "string" ? r.reason : "";
                lines.push(`- ${refId}\`${repoPath || JSON.stringify(r)}\`${locator ? ` (${locator})` : ""}${note ? ` — ${note}` : ""}`);
            }
        }
        const facts = asArray(evidence?.facts);
        if (facts.length) {
            lines.push("### Verified Codebase Evidence Facts");
            for (const rawFact of facts.slice(0, 25)) {
                const fact = asRecord(rawFact);
                if (!fact || typeof fact.statement !== "string") continue;
                const refIds = asArray(fact.referenceIds).filter((v): v is string => typeof v === "string");
                lines.push(`- ${truncateText(fact.statement, 500)}${refIds.length ? ` (${refIds.map((id) => `\`${id}\``).join(", ")})` : ""}`);
            }
        }
        if (reviews.length) {
            lines.push("### Independent Design Review & Resolution History");
            reviews.forEach((rawRound, idx) => {
                const roundObj = asRecord(rawRound);
                const innerReview = asRecord(roundObj?.review) ?? roundObj;
                const validationErrors = asArray(roundObj?.validationErrors).filter((v): v is string => typeof v === "string");
                const criteria = asArray(innerReview?.criteria).map(asRecord).filter((c): c is Record<string, unknown> => Boolean(c));
                const failedCriteria = criteria.filter((c) => c.pass === false).map((c) => String(c.id ?? "criterion"));
                const findings = asArray(innerReview?.findings);
                const legacyBlockingUnknowns = asArray(innerReview?.blockingUnknowns).filter((v): v is string => typeof v === "string");
                const reviewDecisions = asArray(innerReview?.decisionRegister)
                    .map(asRecord)
                    .filter((d): d is Record<string, unknown> => Boolean(d));
                const blockingReviewDecisions = reviewDecisions
                    .filter((d) => d.status === "open" && (d.category === "missing-requirement" || d.category === "source-uncertainty"))
                    .map((d) => `${String(d.id || "D")}: ${String(d.question || "")} (Owner: ${String(d.owner || "unassigned")})`);
                const blockingUnknowns = [...legacyBlockingUnknowns, ...blockingReviewDecisions];
                const changeChecks = asArray(innerReview?.changeChecks).map(asRecord).filter((c): c is Record<string, unknown> => Boolean(c));
                const reviewerRefs = asArray(innerReview?.references).map(asRecord).filter((r): r is Record<string, unknown> => Boolean(r));
                const rawStatus = typeof roundObj?.status === "string"
                    ? roundObj.status
                    : typeof innerReview?.status === "string"
                        ? innerReview.status
                        : (validationErrors.length === 0 && findings.length === 0 && failedCriteria.length === 0 && blockingUnknowns.length === 0 && reviewDecisions.length === 0
                            ? "approved"
                            : "changes-requested");
                const criteriaLabel = criteria.length
                    ? `, rubric=${criteria.length - failedCriteria.length}/${criteria.length} passed${failedCriteria.length ? ` (failed: ${failedCriteria.map((c) => `\`${c}\``).join(", ")})` : ""}`
                    : "";
                lines.push(`- **Round ${idx + 1}** (\`${rawStatus}\`, ${findings.length} finding(s)${criteriaLabel})`);
                for (const vErr of validationErrors.slice(0, 10)) {
                    lines.push(`  - **[VALIDATION ERROR]** ${truncateText(vErr, 500)}`);
                }
                for (const unknown of blockingUnknowns.slice(0, 10)) {
                    lines.push(`  - **[BLOCKING UNKNOWN]** ${truncateText(unknown, 500)}`);
                }
                for (const rawFinding of findings.slice(0, 20)) {
                    if (typeof rawFinding === "string") {
                        lines.push(`  - [FINDING] ${truncateText(rawFinding, 700)}`);
                        continue;
                    }
                    const f = asRecord(rawFinding);
                    if (!f) continue;
                    const sev = typeof f.severity === "string" ? f.severity.toUpperCase() : "NOTE";
                    const id = typeof f.id === "string" && f.id ? `${f.id}: ` : "";
                    const rubric = typeof f.rubricId === "string" && f.rubricId
                        ? f.rubricId
                        : (typeof f.category === "string" && f.category ? f.category : "");
                    const title = typeof f.title === "string" && f.title
                        ? f.title
                        : (typeof f.section === "string" && f.section ? f.section : "");
                    const location = typeof f.location === "string" && f.location ? f.location : "";
                    const evidenceText = typeof f.evidence === "string" && f.evidence
                        ? f.evidence
                        : (typeof f.detail === "string" && f.detail
                            ? f.detail
                            : (typeof f.message === "string" && f.message
                                ? f.message
                                : (typeof f.description === "string" ? f.description : "")));
                    const requiredChange = typeof f.requiredChange === "string" && f.requiredChange
                        ? f.requiredChange
                        : (typeof f.fix === "string" && f.fix
                            ? f.fix
                            : (typeof f.recommendation === "string" ? f.recommendation : ""));
                    const headerParts = [
                        `[${sev}]`,
                        `**${id}${title || rubric || "Finding"}**`,
                        title && rubric ? `(\`${rubric}\`)` : "",
                        location ? `@ \`${location}\`` : "",
                    ].filter(Boolean).join(" ");
                    lines.push(`  - ${headerParts}`);
                    if (evidenceText) {
                        lines.push(`    - **Reviewer Objection / Evidence:** ${truncateText(evidenceText, 1_000)}`);
                    }
                    if (requiredChange) {
                        lines.push(`    - **Required Change:** ${truncateText(requiredChange, 800)}`);
                    }
                }
                if (reviewerRefs.length) {
                    lines.push(`  - **Reviewer Counter-Evidence / Verification Citations (Round ${idx + 1}):**`);
                    for (const rr of reviewerRefs.slice(0, 15)) {
                        const rId = typeof rr.id === "string" && rr.id ? `[${rr.id}] ` : "";
                        const rPath = [rr.repository, rr.path].filter((v): v is string => typeof v === "string" && Boolean(v)).join("/");
                        const rLoc = typeof rr.locator === "string" && rr.locator ? ` (${rr.locator})` : "";
                        lines.push(`    - ${rId}\`${rPath}\`${rLoc}`);
                    }
                }
                if (changeChecks.length) {
                    lines.push(`  - **Change & Resolution Verification Checks (Round ${idx + 1}):**`);
                    for (const chk of changeChecks.slice(0, 20)) {
                        const chgId = typeof chk.changeId === "string" ? chk.changeId : "CHG";
                        const allVerified = chk.baselineVerified !== false && chk.necessityConfirmed !== false && chk.counterevidenceVerified !== false;
                        const statusTag = allVerified ? "VERIFIED" : "FLAGGED";
                        const rationale = typeof chk.rationale === "string" ? truncateText(chk.rationale, 800) : "";
                        const refs = asArray(chk.referenceIds).filter((v): v is string => typeof v === "string");
                        lines.push(`    - **${chgId}** [\`${statusTag}\`]${refs.length ? ` (${refs.map((r) => `\`${r}\``).join(", ")})` : ""}${rationale ? `: ${rationale}` : ""}`);
                    }
                }
            });
        }
    }

    // Stage 3: Implementation Plan & PBIs
    let plannedPbiCount = 0;
    if (planArtifact) {
        const content = asRecord(planArtifact.content) ?? {};
        const items = asArray(content.items);
        const planReviewHistory = asArray(content.reviewHistory);
        plannedPbiCount = items.length;
        lines.push("", `## 3. Implementation Plan & PBIs (Artifact \`${planArtifact.id}\`, ${plannedPbiCount} PBI(s), ${planReviewHistory.length} review round(s))`);
        if (typeof content.summary === "string" && content.summary.trim()) {
            lines.push(truncateText(content.summary, 2_000));
        }
        if (typeof content.planMarkdown === "string" && content.planMarkdown.trim()) {
            lines.push("", "### Plan Narrative", truncateText(content.planMarkdown, 6_000));
        }
        for (const rawItem of items) {
            const item = asRecord(rawItem);
            if (!item) continue;
            const id = typeof item.id === "string" ? item.id : "PBI";
            const title = typeof item.title === "string" ? item.title : "";
            const repo = typeof item.repository === "string" ? item.repository : "unknown";
            const reqIds = asArray(item.requirementIds).filter((v): v is string => typeof v === "string");
            const deps = asArray(item.dependsOn).filter((v): v is string => typeof v === "string");
            const files = asArray(item.files).filter((v): v is string => typeof v === "string");
            const tests = asArray(item.tests).filter((v): v is string => typeof v === "string");
            const criteria = asArray(item.acceptanceCriteria).filter((v): v is string => typeof v === "string");
            lines.push(`### ${id}: ${title} (Repo: \`${repo}\`)`);
            if (reqIds.length) lines.push(`- **Covers Requirements:** ${reqIds.map((r) => `[${r}]`).join(", ")}`);
            if (deps.length) lines.push(`- **Depends On:** ${deps.join(", ")}`);
            if (files.length) lines.push(`- **Target Files:** ${files.map((f) => `\`${f}\``).join(", ")}`);
            if (tests.length) lines.push(`- **Planned Tests:** ${tests.map((t) => `\`${t}\``).join(", ")}`);
            if (criteria.length) {
                lines.push(`- **PBI Acceptance Criteria:**`, ...criteria.map((c) => `  - ${c}`));
            }
            if (typeof item.description === "string" && item.description.trim()) {
                lines.push(truncateText(item.description, 2_200));
            }
        }
        if (planReviewHistory.length) {
            lines.push("### Independent Plan Review & Revision History");
            planReviewHistory.forEach((rawAttempt, idx) => {
                const attemptObj = asRecord(rawAttempt);
                if (!attemptObj) return;
                const candidate = asRecord(attemptObj.candidate);
                const candidateItems = asArray(candidate?.items).map(asRecord).filter((i): i is Record<string, unknown> => Boolean(i));
                const rev = asRecord(attemptObj.review);
                const valErr = typeof attemptObj.validationError === "string" ? attemptObj.validationError : "";
                const findings = asArray(rev?.findings);
                const passed = rev?.pass === true && !valErr && findings.length === 0;
                lines.push(`- **Plan Round ${idx + 1}** (\`${passed ? "approved" : valErr ? "validation-error" : "changes-requested"}\`, ${candidateItems.length} candidate PBI(s), ${findings.length} finding(s))`);
                if (typeof candidate?.summary === "string" && candidate.summary.trim()) {
                    lines.push(`  - **Planner Candidate Summary:** ${truncateText(candidate.summary, 600)}`);
                }
                if (valErr) {
                    lines.push(`  - **[VALIDATION ERROR]** ${truncateText(valErr, 500)}`);
                }
                for (const rawF of findings.slice(0, 15)) {
                    if (typeof rawF === "string") {
                        lines.push(`  - **Reviewer Finding:** ${truncateText(rawF, 700)}`);
                    } else {
                        const fRec = asRecord(rawF);
                        if (fRec) lines.push(`  - **Reviewer Finding:** ${truncateText(JSON.stringify(fRec), 700)}`);
                    }
                }
            });
        }
    }

    // Stage 4–6: Backlog Work Items, Coding Implementation & PRs (scoped to current plan)
    const operations = feature.factory.operations || [];
    const workItemOps = planArtifact
        ? operations.filter((op) => op.kind === "work_item" && op.status === "completed" && op.planId === planArtifact.id)
        : [];
    const dispatchOps = planArtifact
        ? operations.filter((op) => op.kind === "dispatch" && op.status === "completed" && op.planId === planArtifact.id)
        : [];
    const prBindings = planArtifact
        ? asArray((feature.factory as unknown as Record<string, unknown>).prBindings).filter((entry) => asRecord(entry)?.planId === planArtifact.id)
        : [];
    const implByItem = new Map<string, Record<string, unknown>>();
    const mergeImplRecord = (key: string, incoming: Record<string, unknown>) => {
        const prev = implByItem.get(key);
        if (!prev) {
            implByItem.set(key, { ...incoming });
            return;
        }
        const prevHistory = asArray(prev.reviewHistory);
        const nextHistory = asArray(incoming.reviewHistory);
        const prevFiles = asArray(prev.files);
        const nextFiles = asArray(incoming.files);
        const prevTests = asArray(prev.testsAddedOrUpdated);
        const nextTests = asArray(incoming.testsAddedOrUpdated);
        const prevRepairs = asArray(prev.repairs);
        const nextRepairs = asArray(incoming.repairs);
        implByItem.set(key, {
            ...prev,
            ...incoming,
            reviewHistory: nextHistory.length >= prevHistory.length ? nextHistory : prevHistory,
            files: nextFiles.length > 0 ? nextFiles : prevFiles,
            testsAddedOrUpdated: nextTests.length > 0 ? nextTests : prevTests,
            repairs: nextRepairs.length >= prevRepairs.length ? nextRepairs : prevRepairs,
            receipt: asRecord(incoming.receipt) ?? asRecord(prev.receipt) ?? undefined,
            observer: asRecord(incoming.observer) ?? asRecord(prev.observer) ?? undefined,
            observerStatus: typeof incoming.observerStatus === "string" && incoming.observerStatus
                ? incoming.observerStatus
                : prev.observerStatus,
        });
    };
    for (const attempt of attemptArtifacts) {
        const rec = asRecord(attempt.content);
        const key = typeof rec?.itemId === "string" ? rec.itemId : typeof rec?.id === "string" ? rec.id : undefined;
        if (rec && key) mergeImplRecord(key, rec);
    }
    if (implementationArtifact) {
        const implContent = asRecord(implementationArtifact.content);
        for (const entry of asArray(implContent?.items)) {
            const rec = asRecord(entry);
            const key = typeof rec?.itemId === "string" ? rec.itemId : typeof rec?.id === "string" ? rec.id : undefined;
            if (rec && key) mergeImplRecord(key, rec);
        }
    }

    const prUrls = new Set<string>();
    for (const op of dispatchOps) {
        const r = asRecord(op.receipt);
        if (typeof r?.url === "string" && r.url) prUrls.add(r.url);
    }
    for (const binding of prBindings) {
        const b = asRecord(binding);
        if (typeof b?.url === "string" && b.url) prUrls.add(b.url);
    }
    for (const impl of implByItem.values()) {
        const receipt = asRecord(impl.receipt);
        if (typeof receipt?.url === "string" && receipt.url) prUrls.add(receipt.url);
        if (typeof impl.prUrl === "string" && impl.prUrl) prUrls.add(impl.prUrl);
    }

    if (workItemOps.length || implByItem.size || prBindings.length || monitorArtifact) {
        lines.push("", "## 4. Backlog, Coding Implementation & Pull Requests");
        if (workItemOps.length) {
            lines.push("### Provisioned ADO Child Work Items");
            for (const op of workItemOps) {
                const r = asRecord(op.receipt) ?? {};
                lines.push(`- **${String(r.key ?? op.itemId)}** → ADO #${String(r.adoId ?? "?")}${typeof r.title === "string" ? ` (${r.title})` : ""}${typeof r.url === "string" ? ` — ${r.url}` : ""}`);
            }
        }
        for (const [itemId, impl] of implByItem.entries()) {
            const receipt = asRecord(impl.receipt);
            const observer = asRecord(impl.observer);
            const branch = typeof impl.branch === "string" ? impl.branch : typeof receipt?.branch === "string" ? receipt.branch : "";
            const status = typeof impl.status === "string" ? impl.status : "recorded";
            const observerStatus = typeof impl.observerStatus === "string"
                ? impl.observerStatus
                : (typeof observer?.status === "string" ? observer.status : "");
            const prUrl = typeof receipt?.url === "string" ? receipt.url : typeof impl.prUrl === "string" ? impl.prUrl : "";
            const headSha = typeof receipt?.headSha === "string" ? receipt.headSha : "";
            lines.push(`### Implementation Record: ${itemId} (\`${status}\`${observerStatus ? `, observer=\`${observerStatus}\`` : ""})`);
            if (branch) lines.push(`- **Branch:** \`${branch}\`${headSha ? ` @ \`${headSha}\`` : ""}`);
            if (prUrl) lines.push(`- **Pull Request:** ${prUrl}`);
            const changedFiles = asArray(receipt?.files ?? impl.files);
            if (changedFiles.length) {
                lines.push("- **Changed Files:**");
                for (const rawFile of changedFiles.slice(0, 25)) {
                    if (typeof rawFile === "string") {
                        lines.push(`  - \`${rawFile}\``);
                    } else {
                        const f = asRecord(rawFile);
                        if (f && typeof f.path === "string") {
                            lines.push(`  - \`${f.path}\`${typeof f.action === "string" ? ` (${f.action})` : ""}${typeof f.summary === "string" && f.summary ? ` — ${truncateText(f.summary, 280)}` : ""}`);
                        }
                    }
                }
            }
            const testsUpdated = asArray(impl.testsAddedOrUpdated).filter((v): v is string => typeof v === "string");
            if (testsUpdated.length) {
                lines.push(`- **Tests Added / Updated:** ${testsUpdated.map((t) => `\`${t}\``).join(", ")}`);
            }
            const codeReviewHistory = asArray(impl.reviewHistory);
            if (codeReviewHistory.length) {
                lines.push(`- **Code Builder vs. Independent Reviewer Rounds (${codeReviewHistory.length}):**`);
                codeReviewHistory.forEach((rawRound, rIdx) => {
                    const rObj = asRecord(rawRound);
                    if (!rObj) return;
                    const rev = asRecord(rObj.review);
                    const rCriteria = asArray(rev?.criteria).map(asRecord).filter((c): c is Record<string, unknown> => Boolean(c));
                    const rFindings = asArray(rev?.findings);
                    const valErr = typeof rObj.validationError === "string" ? rObj.validationError : "";
                    const pass = rev?.pass === true && rFindings.length === 0 && !valErr;
                    const roundNum = typeof rObj.round === "number" ? rObj.round : rIdx + 1;
                    lines.push(`  - **Round ${roundNum}** (\`${pass ? "approved" : valErr ? "validation-error" : "changes-requested"}\`, ${rFindings.length} finding(s))`);
                    if (typeof rObj.builderSummary === "string" && rObj.builderSummary.trim()) {
                        lines.push(`    - **Builder Summary:** ${truncateText(rObj.builderSummary, 900)}`);
                    }
                    if (valErr) {
                        lines.push(`    - **Builder Validation Error:** ${truncateText(valErr, 400)}`);
                    }
                    if (typeof rev?.summary === "string" && rev.summary.trim()) {
                        lines.push(`    - **Reviewer Summary:** ${truncateText(rev.summary, 700)}`);
                    }
                    for (const crit of rCriteria.slice(0, 12)) {
                        const cStatus = typeof crit.status === "string" ? crit.status.toUpperCase() : "CHECKED";
                        const cText = typeof crit.criterion === "string" ? crit.criterion : "";
                        const cEv = typeof crit.evidence === "string" ? truncateText(crit.evidence, 400) : "";
                        lines.push(`    - **Criterion [${cStatus}]** ${cText}${cEv ? ` — ${cEv}` : ""}`);
                    }
                    for (const rawF of rFindings.slice(0, 15)) {
                        const f = asRecord(rawF);
                        if (!f) continue;
                        const sev = typeof f.severity === "string" ? f.severity.toUpperCase() : "MAJOR";
                        const fId = typeof f.id === "string" && f.id ? `${f.id} ` : "";
                        const cat = typeof f.category === "string" && f.category ? `(\`${f.category}\`) ` : "";
                        const loc = [f.file, f.location].filter((v): v is string => typeof v === "string" && Boolean(v)).join(":");
                        const ev = typeof f.evidence === "string" ? truncateText(f.evidence, 600) : "";
                        const reqFix = typeof f.requiredChange === "string" ? truncateText(f.requiredChange, 500) : "";
                        lines.push(`    - **[${sev}] ${fId}${cat}${loc ? `@ \`${loc}\`` : ""}**`);
                        if (ev) lines.push(`      - **Evidence:** ${ev}`);
                        if (reqFix) lines.push(`      - **Required Fix:** ${reqFix}`);
                    }
                });
            }
            if (observer) {
                lines.push(`- **PR Observer Verdict:** status=\`${observerStatus || String(observer.status ?? "observed")}\``);
                if (typeof observer.summary === "string" && observer.summary.trim()) {
                    lines.push(`  - **Observer Summary:** ${truncateText(observer.summary, 900)}`);
                }
                const obsEvidence = asArray(observer.evidence).filter((v): v is string => typeof v === "string");
                for (const ev of obsEvidence.slice(0, 12)) {
                    lines.push(`  - **Verified:** ${truncateText(ev, 350)}`);
                }
            }
            const repairs = asArray(impl.repairs);
            if (repairs.length) {
                lines.push(`- **Post-PR Tactical CI / Review Repairs (${repairs.length}):**`);
                repairs.forEach((rawOp, repIdx) => {
                    const op = asRecord(rawOp);
                    const rep = asRecord(op?.repair) ?? op ?? {};
                    const builder = asRecord(rep.builder);
                    const rev = asRecord(rep.review);
                    const repReceipt = asRecord(op?.receipt);
                    const fromSha = typeof rep.expectedHead === "string" ? rep.expectedHead.slice(0, 8) : "initial";
                    const toSha = typeof repReceipt?.headSha === "string"
                        ? repReceipt.headSha.slice(0, 8)
                        : (typeof rep.headSha === "string" ? rep.headSha.slice(0, 8) : "pushed");
                    lines.push(`  - **Tactical Repair #${repIdx + 1}** (\`${fromSha} → ${toSha}\`, status=\`${String(op?.status ?? "completed")}\`)`);
                    if (typeof builder?.summary === "string" && builder.summary.trim()) {
                        lines.push(`    - **Builder Root-Cause Fix:** ${truncateText(builder.summary, 600)}`);
                    }
                    if (typeof rev?.summary === "string" && rev.summary.trim()) {
                        lines.push(`    - **Pre-Push Review (\`${String(rev.verdict ?? "pass")}\`):** ${truncateText(rev.summary, 500)}`);
                    }
                });
            }
        }
        if (monitorArtifact) {
            const mon = asRecord(monitorArtifact.content) ?? {};
            const prs = asArray(mon.prs);
            const validation = asArray(mon.validation);
            const monReviews = asArray(mon.reviews);
            const monErrors = asArray(mon.errors).filter((v): v is string => typeof v === "string");
            if (prs.length || validation.length || monReviews.length || monErrors.length) {
                lines.push("### Latest Stage 6 Monitor & Acceptance Validation Snapshot");
                for (const rawPr of prs) {
                    const pr = asRecord(rawPr);
                    if (!pr) continue;
                    if (typeof pr.url === "string" && pr.url) prUrls.add(pr.url);
                    lines.push(`- **${String(pr.key ?? "PR")}** #${String(pr.number ?? "?")}: status=\`${String(pr.status ?? "?")}\`, checks=\`${String(pr.checks ?? "?")}\`${typeof pr.head === "string" ? `, head=\`${pr.head.slice(0, 10)}\`` : ""}${typeof pr.url === "string" ? ` (${pr.url})` : ""}`);
                }
                if (validation.length) {
                    lines.push("- **Stage 6 Acceptance Criteria Validation:**");
                    for (const rawVal of validation.slice(0, 25)) {
                        const v = asRecord(rawVal);
                        if (!v) continue;
                        const status = typeof v.status === "string" ? v.status.toUpperCase() : "CHECKED";
                        const itemId = typeof v.itemId === "string" ? `${v.itemId}: ` : "";
                        const crit = typeof v.criterion === "string" ? v.criterion : "";
                        const ev = typeof v.evidence === "string" ? truncateText(v.evidence, 500) : "";
                        lines.push(`  - **[${status}]** ${itemId}${crit}${ev ? ` — ${ev}` : ""}`);
                    }
                }
                if (monReviews.length) {
                    lines.push("- **Stage 6 Independent Delivery Review:**");
                    for (const rawRev of monReviews.slice(0, 10)) {
                        const mr = asRecord(rawRev);
                        if (!mr) continue;
                        const itemId = typeof mr.itemId === "string" ? mr.itemId : "PR";
                        const status = typeof mr.status === "string" ? mr.status : (mr.pass === true ? "approved" : "changes-requested");
                        const mFindings = asArray(mr.findings);
                        lines.push(`  - **${itemId}** (round ${String(mr.round ?? 1)}, \`${status}\`, ${mFindings.length} finding(s))`);
                        for (const mf of mFindings.slice(0, 10)) {
                            lines.push(`    - ${truncateText(typeof mf === "string" ? mf : JSON.stringify(mf), 500)}`);
                        }
                    }
                }
                for (const err of monErrors.slice(0, 10)) {
                    lines.push(`- **[MONITOR ERROR]** ${truncateText(err, 400)}`);
                }
            }
        }
    }

    const historicalArtifacts: ArtifactRecord[] = [];
    if (!designArtifact) {
        const latestHistoricalDesign = artifacts.findLast((entry) => entry.kind === "design");
        if (latestHistoricalDesign) historicalArtifacts.push(latestHistoricalDesign);
    }
    if (!planArtifact) {
        const latestHistoricalPlan = artifacts.findLast((entry) => entry.kind === "plan");
        if (latestHistoricalPlan) historicalArtifacts.push(latestHistoricalPlan);
    }
    if (historicalArtifacts.length) {
        lines.push(
            "",
            "## Historical / Superseded Artifacts (NOT Current)",
            `> **Note:** The artifact(s) below are invalidated/superseded for current requirements revision \`${feature.current.id}\` (#${feature.current.number}) due to a requirements revision, feedback regeneration, configuration change, or superseded parent. Do **not** treat them as active scope or recommend obsolete work without regenerating against the current scope.`,
            ...historicalArtifacts.map(summarizeHistoricalArtifact),
        );
    }

    const packText = lines.join("\n");
    const fingerprint = createHash("sha256")
        .update(packText)
        .digest("hex")
        .slice(0, 16);

    return {
        packText,
        fingerprint,
        summary: {
            requirementsCount: requirements.length,
            hasDesign: Boolean(designArtifact),
            designReviewRounds,
            plannedPbiCount,
            implementedPbiCount: implByItem.size,
            prCount: prUrls.size,
            readableRepos,
        },
    };
}

function formatPinnedContextBlock(context: FeatureQaContext | null): string {
    if (!context) return "";
    const lines = [
        "### Pinned Studio Context",
        `- **Kind:** \`${context.kind}\``,
        `- **Subject:** ${context.title}`,
    ];
    if (context.subtitle) lines.push(`- **Detail:** ${context.subtitle}`);
    if (context.path) lines.push(`- **Path / Reference:** \`${context.path}\``);
    if (context.snippet) {
        lines.push("", "```markdown", context.snippet, "```");
    }
    return lines.join("\n");
}

function summarizeToolTarget(toolName: string, rawArgs: unknown): string {
    const args = asRecord(rawArgs);
    if (!args) return toolName;
    for (const key of ["path", "filePath", "pattern", "query", "glob"]) {
        const val = args[key];
        if (typeof val === "string" && val.trim()) {
            const extra = key === "pattern" && typeof args.paths === "string" ? ` in ${args.paths}` : "";
            return `${val.trim()}${extra}`;
        }
    }
    if (Array.isArray(args.paths) && typeof args.paths[0] === "string") {
        return args.paths[0];
    }
    return toolName;
}

function sanitizedCliEnv(source: NodeJS.ProcessEnv): Record<string, string> {
    const env: Record<string, string> = {};
    for (const [name, value] of Object.entries(source)) {
        if (value !== undefined && !["SESSION_ID", "COPILOT_SDK_PATH", "COPILOT_EXTENSION_PARENT_PID"].includes(name.toUpperCase())) {
            env[name] = value;
        }
    }
    env.GIT_TERMINAL_PROMPT = "0";
    env.GCM_INTERACTIVE = "never";
    return env;
}

export class StudioQaService {
    private readonly application: Application;
    private readonly db: DatabaseSync;
    private readonly customResponder?: QaResponder;
    private readonly inFlight = new Map<string, InFlightTurnState>();
    private readonly listeners = new Set<(event: QaStreamEvent) => void>();
    private clientPromise?: Promise<CopilotClient>;
    private closed = false;

    constructor(options: { application: Application; databasePath?: string; responder?: QaResponder }) {
        this.application = options.application;
        this.customResponder = options.responder;
        const dbPath = options.databasePath ?? path.join(path.dirname(options.application.registry.databasePath), "studio-qa.sqlite");
        this.db = new DatabaseSync(dbPath);
        this.db.exec(`
            PRAGMA foreign_keys = ON;
            PRAGMA busy_timeout = 15000;
            PRAGMA journal_mode = WAL;
            PRAGMA wal_autocheckpoint = 1000;
            CREATE TABLE IF NOT EXISTS qa_sessions (
                session_id TEXT PRIMARY KEY,
                feature_id TEXT NOT NULL,
                context_fingerprint TEXT NOT NULL,
                turn_count INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_qa_sessions_feature ON qa_sessions(feature_id, active);
            CREATE TABLE IF NOT EXISTS qa_entries (
                id TEXT PRIMARY KEY,
                feature_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                turn_index INTEGER NOT NULL,
                question TEXT NOT NULL,
                context_json TEXT,
                status TEXT NOT NULL,
                answer TEXT NOT NULL DEFAULT '',
                error TEXT,
                live_phase TEXT,
                live_steps_json TEXT NOT NULL DEFAULT '[]',
                duration_ms INTEGER,
                created_at TEXT NOT NULL,
                completed_at TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_qa_entries_feature ON qa_entries(feature_id, created_at);
        `);
        const now = new Date().toISOString();
        runWithSqliteRetry(() => {
            this.db.prepare(`
                UPDATE qa_entries
                   SET status = 'error',
                       error = 'Studio server restarted before this answer finished. Ask your question again to continue.',
                       live_phase = NULL,
                       completed_at = ?
                 WHERE status = 'running'
            `).run(now);
        });
    }

    getFeatureQa(featureId: string): FeatureQaResponse {
        const feature = this.application.cachedFeature(featureId);
        const workspace = this.application.registry.project.workspace;
        const { fingerprint, summary } = buildFeatureContextPack(feature, workspace);
        const sessionRow = this.db.prepare(`
            SELECT session_id, feature_id, context_fingerprint, turn_count, active, created_at, updated_at
              FROM qa_sessions
             WHERE feature_id = ? AND active = 1
             ORDER BY updated_at DESC
             LIMIT 1
        `).get(featureId) as unknown as StoredSessionRow | undefined;

        const rows = this.db.prepare(`
            SELECT id, feature_id, session_id, turn_index, question, context_json, status, answer, error,
                   live_phase, live_steps_json, duration_ms, created_at, completed_at
              FROM qa_entries
             WHERE feature_id = ?
             ORDER BY created_at ASC, rowid ASC
             LIMIT 100
        `).all(featureId) as unknown as StoredEntryRow[];

        const running = this.inFlight.get(featureId);
        const entries: FeatureQaEntry[] = rows.map((row) => {
            let parsedContext: FeatureQaContext | null = null;
            if (row.context_json) {
                try { parsedContext = JSON.parse(row.context_json) as FeatureQaContext; } catch { parsedContext = null; }
            }
            let parsedSteps: FeatureQaLiveStep[] = [];
            try { parsedSteps = JSON.parse(row.live_steps_json) as FeatureQaLiveStep[]; } catch { parsedSteps = []; }

            if (running && running.entryId === row.id && row.status === "running") {
                return {
                    id: row.id,
                    featureId: row.feature_id,
                    sessionId: row.session_id,
                    turnIndex: row.turn_index,
                    question: row.question,
                    context: parsedContext,
                    status: "running",
                    answer: running.answer,
                    error: null,
                    livePhase: running.livePhase,
                    liveSteps: running.steps.map((step) => ({ ...step })),
                    durationMs: Date.now() - Date.parse(row.created_at),
                    createdAt: row.created_at,
                    completedAt: null,
                };
            }

            return {
                id: row.id,
                featureId: row.feature_id,
                sessionId: row.session_id,
                turnIndex: row.turn_index,
                question: row.question,
                context: parsedContext,
                status: row.status,
                answer: row.answer,
                error: row.error,
                livePhase: row.live_phase,
                liveSteps: parsedSteps,
                durationMs: row.duration_ms,
                createdAt: row.created_at,
                completedAt: row.completed_at,
            };
        });

        const activeSession: FeatureQaSessionInfo | null = sessionRow
            ? {
                sessionId: sessionRow.session_id,
                turnCount: sessionRow.turn_count,
                contextFingerprint: sessionRow.context_fingerprint,
                staleContext: sessionRow.context_fingerprint !== fingerprint,
                createdAt: sessionRow.created_at,
                updatedAt: sessionRow.updated_at,
            }
            : null;

        return {
            featureId,
            activeSession,
            contextSummary: summary,
            entries,
        };
    }

    handleRequest(featureId: string, body: unknown): { statusCode: 200 | 202; payload: FeatureQaResponse } {
        if (this.closed) {
            throw new FactoryError("server_closing", "Studio Q&A service is shutting down.", 503);
        }
        const feature = this.application.cachedFeature(featureId);
        const parsed = parseQaRequest(body);

        if (this.inFlight.has(featureId)) {
            throw new FactoryError("qa_busy", "Copilot is still answering the current question on this feature.", 409);
        }

        if (parsed.action === "reset") {
            const now = new Date().toISOString();
            runWithSqliteRetry(() => {
                this.db.prepare(`UPDATE qa_sessions SET active = 0, updated_at = ? WHERE feature_id = ? AND active = 1`).run(now, featureId);
            });
            this.emit({ type: "qa-reset", featureId });
            return { statusCode: 200, payload: this.getFeatureQa(featureId) };
        }

        const workspace = this.application.registry.project.workspace;
        const { packText, fingerprint, summary } = buildFeatureContextPack(feature, workspace);
        const now = new Date().toISOString();

        const priorSnapshot = this.getFeatureQa(featureId).entries.filter((entry) => entry.status === "completed");
        const entryId = randomUUID();
        const { sessionRow, isNewSession, staleContext, turnIndex, initialPhase } = runImmediateTransaction(this.db, () => {
            if (parsed.resetSession) {
                this.db.prepare(`UPDATE qa_sessions SET active = 0, updated_at = ? WHERE feature_id = ? AND active = 1`).run(now, featureId);
            }

            let row = this.db.prepare(`
                SELECT session_id, feature_id, context_fingerprint, turn_count, active, created_at, updated_at
                  FROM qa_sessions
                 WHERE feature_id = ? AND active = 1
                 ORDER BY updated_at DESC
                 LIMIT 1
            `).get(featureId) as unknown as StoredSessionRow | undefined;

            const freshSession = !row || row.turn_count === 0;
            const stale = Boolean(row && row.context_fingerprint !== fingerprint);

            if (!row) {
                const sessionId = `sf-qa-${randomUUID()}`;
                this.db.prepare(`
                    INSERT INTO qa_sessions (session_id, feature_id, context_fingerprint, turn_count, active, created_at, updated_at)
                    VALUES (?, ?, ?, 0, 1, ?, ?)
                `).run(sessionId, featureId, fingerprint, now, now);
                row = {
                    session_id: sessionId,
                    feature_id: featureId,
                    context_fingerprint: fingerprint,
                    turn_count: 0,
                    active: 1,
                    created_at: now,
                    updated_at: now,
                };
            }

            const nextTurn = row.turn_count + 1;
            const phase = freshSession ? "Loading feature artifacts & context…" : "Resuming Q&A session…";

            this.db.prepare(`
                INSERT INTO qa_entries (
                    id, feature_id, session_id, turn_index, question, context_json, status, answer, error, live_phase, live_steps_json, duration_ms, created_at, completed_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'running', '', NULL, ?, '[]', NULL, ?, NULL)
            `).run(
                entryId,
                featureId,
                row.session_id,
                nextTurn,
                parsed.question,
                parsed.context ? JSON.stringify(parsed.context) : null,
                phase,
                now,
            );

            return { sessionRow: row, isNewSession: freshSession, staleContext: stale, turnIndex: nextTurn, initialPhase: phase };
        });

        const promptParts: string[] = [];
        if (isNewSession) {
            promptParts.push(
                "Below is the current Software Factory Feature Context Pack. Keep it in working memory for this session and inspect repository files directly with read-only tools whenever deeper source verification helps.",
                "",
                packText,
            );
        } else if (staleContext) {
            promptParts.push(
                "[Updated Feature Context Snapshot — Factory artifacts or lifecycle state advanced since the previous turn]",
                "",
                packText,
            );
        }
        const pinnedBlock = formatPinnedContextBlock(parsed.context);
        if (pinnedBlock) {
            promptParts.push("", pinnedBlock);
        }
        promptParts.push("", "### Engineer Question", parsed.question);
        const fullPrompt = promptParts.join("\n");

        const liveState: InFlightTurnState = {
            entryId,
            answer: "",
            livePhase: initialPhase,
            stepsByCallId: new Map(),
            steps: [],
            promise: Promise.resolve(),
        };

        const startedMs = Date.now();
        const sessionId = sessionRow.session_id;
        liveState.promise = this.executeTurn({
            entryId,
            featureId,
            sessionId,
            turnIndex,
            isNewSession,
            staleContext,
            fingerprint,
            question: parsed.question,
            context: parsed.context,
            prompt: fullPrompt,
            contextPack: packText,
            contextSummary: summary,
            priorEntries: priorSnapshot,
            liveState,
            startedMs,
        });
        this.inFlight.set(featureId, liveState);
        this.emit({
            type: "qa-started",
            featureId,
            entryId,
            sessionId,
            turnIndex,
            livePhase: initialPhase,
        });

        return { statusCode: 202, payload: this.getFeatureQa(featureId) };
    }

    subscribe(listener: (event: QaStreamEvent) => void): () => void {
        this.listeners.add(listener);
        return () => {
            this.listeners.delete(listener);
        };
    }

    private emit(event: QaStreamEvent): void {
        for (const listener of this.listeners) {
            try { listener(event); } catch { /* ignore listener errors */ }
        }
    }

    private async executeTurn(params: {
        entryId: string;
        featureId: string;
        sessionId: string;
        turnIndex: number;
        isNewSession: boolean;
        staleContext: boolean;
        fingerprint: string;
        question: string;
        context: FeatureQaContext | null;
        prompt: string;
        contextPack: string;
        contextSummary: FeatureQaContextSummary;
        priorEntries: FeatureQaEntry[];
        liveState: InFlightTurnState;
        startedMs: number;
    }): Promise<void> {
        const { liveState } = params;
        const turnInput: QaResponderTurnInput = {
            featureId: params.featureId,
            sessionId: params.sessionId,
            turnIndex: params.turnIndex,
            isNewSession: params.isNewSession,
            staleContext: params.staleContext,
            question: params.question,
            context: params.context,
            prompt: params.prompt,
            contextPack: params.contextPack,
            contextSummary: params.contextSummary,
            priorEntries: params.priorEntries,
            onDelta: (delta) => {
                if (!delta) return;
                liveState.answer += delta;
                liveState.livePhase = "Drafting answer…";
                this.emit({
                    type: "qa-delta",
                    featureId: params.featureId,
                    entryId: params.entryId,
                    delta,
                    livePhase: liveState.livePhase,
                });
            },
            onStepStart: (toolCallId, toolName, target) => {
                const step: FeatureQaLiveStep = {
                    toolName,
                    target,
                    status: "running",
                    timestamp: new Date().toISOString(),
                };
                liveState.stepsByCallId.set(toolCallId, step);
                liveState.steps.push(step);
                liveState.livePhase = `Inspecting ${target}…`;
                this.emit({
                    type: "qa-step",
                    featureId: params.featureId,
                    entryId: params.entryId,
                    livePhase: liveState.livePhase,
                    steps: liveState.steps.map((s) => ({ ...s })),
                });
            },
            onStepComplete: (toolCallId, success) => {
                const existing = liveState.stepsByCallId.get(toolCallId);
                if (existing) {
                    existing.status = success ? "completed" : "failed";
                }
                this.emit({
                    type: "qa-step",
                    featureId: params.featureId,
                    entryId: params.entryId,
                    livePhase: liveState.livePhase,
                    steps: liveState.steps.map((s) => ({ ...s })),
                });
            },
            onPhase: (phase) => {
                liveState.livePhase = phase;
                this.emit({
                    type: "qa-phase",
                    featureId: params.featureId,
                    entryId: params.entryId,
                    livePhase: phase,
                });
            },
        };

        let finalStatus: "completed" | "error" = "completed";
        try {
            const responder = this.customResponder ?? ((input) => this.runSdkResponder(input));
            const finalText = (await responder(turnInput)).trim() || liveState.answer.trim();
            if (!finalText) {
                throw new Error("Copilot returned an empty response.");
            }
            if (!this.closed) {
                const completedAt = new Date().toISOString();
                const durationMs = Math.max(1, Date.now() - params.startedMs);
                runImmediateTransaction(this.db, () => {
                    this.db.prepare(`
                        UPDATE qa_entries
                           SET status = 'completed',
                               answer = ?,
                               error = NULL,
                               live_phase = NULL,
                               live_steps_json = ?,
                               duration_ms = ?,
                               completed_at = ?
                         WHERE id = ?
                    `).run(finalText, JSON.stringify(liveState.steps), durationMs, completedAt, params.entryId);
                    this.db.prepare(`
                        UPDATE qa_sessions
                           SET turn_count = ?,
                               context_fingerprint = ?,
                               updated_at = ?
                         WHERE session_id = ?
                    `).run(params.turnIndex, params.fingerprint, completedAt, params.sessionId);
                });
            }
        } catch (error: unknown) {
            finalStatus = "error";
            if (!this.closed) {
                const completedAt = new Date().toISOString();
                const durationMs = Math.max(1, Date.now() - params.startedMs);
                const message = error instanceof Error ? error.message : String(error);
                runWithSqliteRetry(() => {
                    this.db.prepare(`
                        UPDATE qa_entries
                           SET status = 'error',
                               answer = ?,
                               error = ?,
                               live_phase = NULL,
                               live_steps_json = ?,
                               duration_ms = ?,
                               completed_at = ?
                         WHERE id = ?
                    `).run(liveState.answer, message, JSON.stringify(liveState.steps), durationMs, completedAt, params.entryId);
                });
            }
        } finally {
            this.inFlight.delete(params.featureId);
            if (!this.closed) {
                this.emit({
                    type: "qa-complete",
                    featureId: params.featureId,
                    entryId: params.entryId,
                    status: finalStatus,
                });
            }
        }
    }

    private async ensureClient(): Promise<CopilotClient> {
        if (!this.clientPromise) {
            this.clientPromise = (async () => {
                const runtime = requireRuntime();
                const { CopilotClient: SdkClient, RuntimeConnection }: typeof import("@github/copilot-sdk") = await import(projectSdkModule("."));
                const workspace = this.application.registry.project.workspace;
                return new SdkClient({
                    connection: RuntimeConnection.forStdio({
                        path: runtime.runtimeExecutable,
                        env: sanitizedCliEnv(process.env),
                    }),
                    workingDirectory: workspace,
                    logLevel: "error",
                });
            })().catch((error) => {
                this.clientPromise = undefined;
                throw error;
            });
        }
        return this.clientPromise;
    }

    private readOnlySessionConfig(workspace: string, extraRoots: string[]): SessionConfig {
        const normalize = (value: string) => process.platform === "win32" ? value.toLowerCase() : value;
        const roots = [workspace, ...extraRoots].map((entry) => normalize(realpathSync(entry)));
        const onPermissionRequest: PermissionHandler = (request) => {
            if (request.kind === "read" && !request.managedApprovalRequired && !request.requestSandboxBypass) {
                try {
                    const candidate = typeof request.path === "string" && request.path.trim() ? request.path : workspace;
                    const resolved = normalize(realpathSync(path.resolve(workspace, candidate)));
                    if (roots.some((root) => resolved === root || resolved.startsWith(root + path.sep))) {
                        return { kind: "approve-once" };
                    }
                } catch {
                    return { kind: "reject", feedback: "Requested path could not be resolved inside the workspace." };
                }
            }
            return {
                kind: "reject",
                feedback: "Studio Q&A is strictly read-only and cannot modify files, execute shell commands, or mutate Software Factory state.",
            };
        };

        return {
            clientName: "software-factory-studio-qa",
            workingDirectory: workspace,
            trustWorkingDirectory: "session",
            enableConfigDiscovery: true,
            enableFileHooks: false,
            requestExtensions: false,
            availableTools: ["builtin:view", "builtin:read", "builtin:glob", "builtin:grep", "builtin:rg"],
            excludedTools: [
                "mcp:*",
                "custom:*",
                "builtin:shell",
                "builtin:powershell",
                "builtin:bash",
                "builtin:write",
                "builtin:edit",
                "builtin:create",
                "builtin:apply_patch",
                "builtin:task",
            ],
            additionalDirectories: extraRoots,
            systemMessage: {
                mode: "append",
                content: QA_SYSTEM_INSTRUCTIONS,
            },
            onPermissionRequest,
        };
    }

    private async runSdkResponder(input: QaResponderTurnInput): Promise<string> {
        const workspace = this.application.registry.project.workspace;
        const { extraRoots } = discoverReadableRepos(workspace);
        const config = this.readOnlySessionConfig(workspace, extraRoots);
        const client = await this.ensureClient();

        let session: Awaited<ReturnType<CopilotClient["createSession"]>>;
        let effectivePrompt = input.prompt;

        if (input.isNewSession) {
            input.onPhase("Starting read-only Copilot session…");
            session = await client.createSession({
                sessionId: input.sessionId,
                ...config,
            });
        } else {
            input.onPhase("Resuming Copilot Q&A session…");
            try {
                session = await client.resumeSession(input.sessionId, config);
            } catch {
                // Session state expired or CLI restarted — seamlessly rebuild with prior turn summary + full context pack
                const fallbackId = `sf-qa-${randomUUID()}`;
                runWithSqliteRetry(() => {
                    this.db.prepare(`UPDATE qa_sessions SET session_id = ? WHERE session_id = ?`).run(fallbackId, input.sessionId);
                });
                session = await client.createSession({
                    sessionId: fallbackId,
                    ...config,
                });
                const historyLines = input.priorEntries.slice(-6).flatMap((entry) => [
                    `**Prior Q (${entry.turnIndex}):** ${entry.question}`,
                    `**Prior A (${entry.turnIndex}):** ${truncateText(entry.answer, 1_500)}`,
                    "",
                ]);
                effectivePrompt = [
                    "Below is the current Software Factory Feature Context Pack and recent Q&A history from this session.",
                    "",
                    input.contextPack,
                    ...(historyLines.length ? ["", "## Prior Q&A History", ...historyLines] : []),
                    ...(input.context ? ["", formatPinnedContextBlock(input.context)] : []),
                    "",
                    "### Engineer Question",
                    input.question,
                ].join("\n");
            }
        }

        const unsubscribe = session.on((event) => {
            if (event.type === "assistant.message_delta") {
                input.onDelta(event.data.deltaContent);
            } else if (event.type === "tool.execution_start") {
                const target = summarizeToolTarget(event.data.toolName, event.data.arguments);
                input.onStepStart(event.data.toolCallId, event.data.toolName, target);
            } else if (event.type === "tool.execution_complete") {
                input.onStepComplete(event.data.toolCallId, event.data.success);
            }
        });

        try {
            input.onPhase("Thinking…");
            const result = await session.sendAndWait({ prompt: effectivePrompt }, QA_TIMEOUT_MS);
            return result?.data.content ?? "";
        } finally {
            unsubscribe();
            await session.disconnect().catch(() => undefined);
        }
    }

    async close(): Promise<void> {
        this.closed = true;
        const pending = [...this.inFlight.values()].map((entry) => entry.promise.catch(() => undefined));
        if (pending.length) {
            await Promise.race([
                Promise.allSettled(pending),
                new Promise<void>((resolve) => setTimeout(resolve, 2_000)),
            ]);
        }
        if (this.clientPromise) {
            const client = await this.clientPromise.catch(() => undefined);
            if (client) {
                await client.stop().catch(() => client.forceStop().catch(() => undefined));
            }
        }
        try {
            this.db.close();
        } catch {
            // Ignore double-close
        }
    }
}
