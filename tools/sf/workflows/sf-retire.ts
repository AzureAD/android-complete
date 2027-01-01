// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import path from "node:path";
import {
    loadConfig,
    resolveRepoConfig,
    resolveRepoRoot,
    type RepoConfig,
    type SfConfig,
} from "../core/config.ts";
import type { ExecRunner } from "../core/exec.ts";
import {
    fetchWorkItem,
    findExistingPrs,
    formatPrBody,
    postFeatureStatusNote,
    publishPr,
    type PublishPrResult,
} from "../core/providers.ts";
import { RunStore } from "../core/store.ts";
import { runLocalVerification, type VerificationResult } from "../core/verify.ts";
import {
    commitSnapshot,
    ensureWorktree,
    inspectDiff,
    sanitizeSlug,
    type DiffReport,
    type WorktreeInfo,
} from "../core/worktree.ts";
import {
    BUILD_SUMMARY_SCHEMA,
    ensureRunDir,
    loadAndroidAuthLessons,
    RETIREMENT_NOTE_SCHEMA,
    REVIEW_VERDICT_SCHEMA,
    roleAgentOptions,
    RunTracker,
    writeRunArtifact,
    type BuildSummaryOutput,
    type RetirementNoteOutput,
    type ReviewVerdictOutput,
    type WorkflowCtx,
} from "./helpers.ts";

export type RetirePublishMode = "draft" | "ready" | "pause" | "local-only";

export interface SfRetireArgs {
    flight?: string;
    flights?: string[];
    repository?: string;
    featureId?: number | string;
    pbiId?: number | string;
    prompt?: string;
    branch?: string;
    publishMode?: RetirePublishMode;
    /** Pause for human approval of retirement-note.md before editing code (default: true except local-only). */
    requireNoteApproval?: boolean;
    /**
     * When cross-repo call sites exist, call sites are always retired first while the definition
     * repository is deferred until call-site PRs merge. Set true only to retire the definition in the same run.
     */
    includeDefinitionRepo?: boolean;
    verifyTasks?: string[];
    testFilter?: string;
    skipLocalVerify?: boolean;
    maxReviewRounds?: number;
    allowPipelineEdits?: boolean;
    useLessons?: boolean;
}

export interface ResolvedRetireTarget {
    flights: string[];
    repository: string;
    featureId: number | null;
    pbiId: number | null;
    title: string;
    context: string;
    adoAreaPath: string;
}

export interface RepoRetirementOutcome {
    repository: string;
    role: "call-site" | "definition";
    branch: string;
    worktreePath: string;
    headSha: string;
    changedFiles: string[];
    verification: VerificationResult;
    reviewVerdict: "GO" | "REVISE" | "skipped";
    reviewRounds: number;
    pr: PublishPrResult | null;
    status: "published" | "local-ready" | "review-revise" | "blocked";
}

export interface SfRetireResult {
    status: "published" | "local-ready" | "review-revise" | "blocked" | "full-design-required";
    runId: string;
    flights: string[];
    definitionRepository: string;
    featureId: number | null;
    pbiId: number | null;
    notePath: string;
    exceptions: string[];
    outcomes: RepoRetirementOutcome[];
    deferredDefinitionRepo: string | null;
    followUpCommand: string | null;
    artifactDir: string;
    warnings: string[];
    summary: string;
}

export interface SfRetireDeps {
    config?: SfConfig;
    store?: RunStore | null;
    runner?: ExecRunner;
    fetchWorkItemFn?: typeof fetchWorkItem;
    findExistingPrsFn?: typeof findExistingPrs;
    postFeatureStatusNoteFn?: typeof postFeatureStatusNote;
    publishPrFn?: typeof publishPr;
    ensureWorktreeFn?: typeof ensureWorktree;
    inspectDiffFn?: typeof inspectDiff;
    commitSnapshotFn?: typeof commitSnapshot;
    runLocalVerificationFn?: typeof runLocalVerification;
}

export const SF_RETIRE_META = Object.freeze({
    name: "sf-retire",
    description:
        "Fast-path mechanical flight retirement: author a concise retirement note, enforce fail-closed " +
        "mechanical-removal exceptions (redirecting non-mechanical changes to /sf-design), pause for human " +
        "note approval, remove the flight and OFF-only dead code in an isolated worktree, verify locally, " +
        "pass independent review, and publish a PR.",
    phases: [
        { title: "Resolve Flight Target" },
        { title: "Author Retirement Note" },
        { title: "Approve Retirement Note" },
        { title: "Remove Flight & Review" },
        { title: "Publish Retirement PR" },
    ],
    argsSchema: {
        type: "object",
        properties: {
            flight: {
                type: "string",
                description: "Flight/flag name to retire (e.g., EnableRestoreMsaAccountsWithTransferTokens).",
            },
            flights: {
                type: "array",
                items: { type: "string" },
                description: "Optional list of closely coupled flight names to retire together.",
            },
            repository: {
                type: "string",
                description: "Target repository alias (common, msal, broker, adal, authenticator).",
            },
            featureId: {
                type: ["integer", "string"],
                description: "Optional ADO Feature ID (auto-infers flight name and repository if omitted).",
            },
            pbiId: {
                type: ["integer", "string"],
                description: "Optional ADO PBI ID to link with Fixes AB#<id>.",
            },
            prompt: {
                type: "string",
                description: "Additional retirement instructions or constraints.",
            },
            branch: {
                type: "string",
                description: "Optional custom git branch name for single-repo retirement.",
            },
            publishMode: {
                type: "string",
                enum: ["draft", "ready", "pause", "local-only"],
                description: "How to publish after GO review (default: draft).",
            },
            requireNoteApproval: {
                type: "boolean",
                description: "Pause for human approval of retirement-note.md before editing code (default: true except local-only).",
            },
            includeDefinitionRepo: {
                type: "boolean",
                description: "When cross-repo call sites exist, also retire the definition repo in the same run (default: false; call sites retire first).",
            },
            skipLocalVerify: {
                type: "boolean",
                description: "Skip local Gradle verification and defer to remote CI.",
            },
            maxReviewRounds: {
                type: "integer",
                description: "Maximum independent review rounds per repository (default: 2, max: 3).",
            },
            useLessons: {
                type: "boolean",
                description: "Include offline Android Auth lessons corpus (default: true).",
            },
        },
    },
    limits: {
        maxConcurrentSubagents: 1,
        maxTotalSubagents: 12,
        timeoutSeconds: 7200,
    },
});

function parseOptionalInt(value: number | string | undefined): number | null {
    if (value === undefined || value === null || value === "") return null;
    const n = typeof value === "number" ? value : Number(String(value).trim());
    return Number.isSafeInteger(n) && n > 0 ? n : null;
}

/**
 * Deterministic fail-closed mechanical guard.
 * Any non-empty return list disqualifies the fast-path and requires the standard `/sf-design` route.
 */
export function evaluateRetirementExceptions(note: RetirementNoteOutput): string[] {
    const reasons: string[] = [];
    if (note.exceptions.apiIpcContractChange) {
        reasons.push("Changes an API or IPC contract.");
    }
    if (note.exceptions.behaviorChangeBeyondSwitch) {
        reasons.push("Changes behavior beyond removing the flight switch and its OFF-only dead code.");
    }
    if (note.exceptions.addsReplacementSwitch) {
        reasons.push("Introduces a replacement flight or kill switch.");
    }
    if (note.exceptions.removesIndependentFallback) {
        reasons.push("Removes an independent capability, error, security, or lifecycle fallback.");
    }
    for (const item of note.exceptions.unresolvedDecisions) {
        const clean = item.decision.trim();
        if (clean) reasons.push(`Unresolved material decision: ${clean}`);
    }
    return reasons;
}

/**
 * Infer flight name(s) and repository alias from an ADO Feature/PBI title, description, and area path.
 */
export function inferFlightTargetFromText(
    text: string,
    areaPath = "",
): { flights: string[]; repository: string | null } {
    const flights = new Set<string>();
    const patterns = [
        /(?:retire|remove)\s+(?:stale\s+)?(?:the\s+)?(?:broker\s+|common\s+|msal\s+|authenticator\s+)?(?:flight|flag)\s*[:\-]?\s*`?([A-Za-z][A-Za-z0-9_]{3,})`?/gi,
        /\b(?:CommonFlight|BrokerFlight|AuthenticatorFlight|MsalFlight)\.([A-Z][A-Z0-9_]{3,})\b/g,
        /^retire\s+`?([A-Z][A-Za-z0-9_]{4,})`?(?:\s|$)/gim,
    ];
    for (const re of patterns) {
        for (const m of text.matchAll(re)) {
            const name = m[1].trim();
            if (name && !/^(flight|flag|stale|the|broker|common|msal|authenticator)$/i.test(name)) {
                flights.add(name);
            }
        }
    }

    const combined = `${areaPath}\n${text}`.toLowerCase();
    let repository: string | null = null;
    if (/\bauthenticator\b|phonefactor|authapp/.test(combined)) repository = "authenticator";
    else if (/\bbroker\b|aadauthenticator|broker4j/.test(combined)) repository = "broker";
    else if (/\bcommon\b|common4j/.test(combined)) repository = "common";
    else if (/\bmsal\b/.test(combined)) repository = "msal";
    else if (/\badal\b/.test(combined)) repository = "adal";

    return { flights: [...flights], repository };
}

export function renderRetirementNoteMarkdown(
    note: RetirementNoteOutput,
    exceptions: readonly string[],
    target: ResolvedRetireTarget,
): string {
    const flightList = note.flights.map((f) => `\`${f.name}\``).join(", ") || target.flights.map((f) => `\`${f}\``).join(", ");
    const lines: string[] = [
        `# Flight Retirement Note: ${note.flights.map((f) => f.name).join(", ") || target.title}`,
        "",
        `- **Route:** ${exceptions.length === 0 ? "Mechanical Flight Retirement (Fast-Path)" : "BLOCKED -> Standard /sf-design Required"}`,
        `- **Flight(s):** ${flightList}`,
        `- **Definition Repository:** \`${note.definitionRepository}\`${note.callSites.length > 0 ? ` (retired AFTER call-site repositories)` : ""}`,
        ...(note.callSites.length > 0
            ? [`- **Call-Site Repositories (retire first):** ${note.callSites.map((c) => `\`${c.repository}\``).join(", ")}`]
            : []),
        ...(target.featureId ? [`- **ADO Feature:** AB#${target.featureId}`] : []),
        ...(target.pbiId ? [`- **ADO PBI:** AB#${target.pbiId}`] : []),
        `- **Proposed Reviewer:** ${note.proposedReviewer || "(unassigned)"} *(proposed only, not assigned)*`,
        "",
    ];

    if (exceptions.length > 0) {
        lines.push(
            "## Mechanical Guard Rejected This Retirement",
            "",
            "This change is **not** a mechanical flight removal and must use `/sf-design`:",
            ...exceptions.map((r) => `- ${r}`),
            "",
        );
    }

    lines.push(
        "## Permanent Behavior (Enabled Path Kept)",
        note.permanentBehavior,
        "",
        "## Deletion Boundaries (Removed Flag & Dead OFF-Only Code)",
        ...note.deletionBoundaries.map((d) => `- ${d.detail}`),
        "",
        "## Retained Fallbacks & Contracts (MUST NOT DELETE)",
        ...(note.retainedFallbacks.length > 0
            ? note.retainedFallbacks.map((r) => `- ${r.detail}`)
            : ["- None identified."]),
        "",
        "## Expected Files & Focused Tests",
        "**Files:**",
        ...note.files.map((f) => `- \`${f.path}\``),
        "",
        "**Focused Tests:**",
        ...note.focusedTests.map((t) => `- \`${t.path}\``),
        "",
    );

    if (note.callSites.length > 0) {
        lines.push("## Cross-Repo Call Sites (Retired Before Definition Repo)");
        for (const site of note.callSites) {
            lines.push(`### \`${site.repository}\``);
            for (const b of site.deletionBoundaries) lines.push(`- ${b.detail}`);
            if (site.files.length > 0) lines.push(`- Files: ${site.files.map((f) => `\`${f.path}\``).join(", ")}`);
            if (site.focusedTests.length > 0) lines.push(`- Tests: ${site.focusedTests.map((t) => `\`${t.path}\``).join(", ")}`);
            lines.push("");
        }
    }

    lines.push(
        "## Rollback & Older-Binary Configuration Retention",
        note.rollbackConfiguration,
        "",
        "## Exposure Uncertainty",
        note.exposureUncertainty,
        "",
        "## Informational Context *(Unverified; Non-Blocking)*",
        `- **90+ Day Enablement Evidence:** \`unverified\` — ${note.historicalEnableNote || "Not provided / unverified locally."}`,
        `- **Original Authorship Context:** \`unverified\` — ${note.authorshipNote || "Not provided / unverified locally."}`,
        "",
        "---",
        "*Approving this note authorizes mechanical removal of the listed flight switch(es) and OFF-only dead code only. It does not authorize merging, releasing, production ECS changes, or deleting retained fallbacks.*",
        "",
    );
    return lines.join("\n");
}

function buildNoteAuthorPrompt(target: ResolvedRetireTarget, config: SfConfig, lessons: string): string {
    const repo = resolveRepoConfig(config, target.repository);
    const repoRoot = resolveRepoRoot(config, repo);
    const siblingCheckRepos = repo.alias === "common"
        ? ["broker", "msal", "authenticator"]
            .filter((alias) => config.repositories[alias])
            .map((alias) => `- \`${alias}\`: \`${resolveRepoRoot(config, config.repositories[alias])}\``)
        : [];

    return [
        "You are performing read-only research to author a **Mechanical Flight Retirement Note**.",
        "Do NOT edit any files. Inspect the repository thoroughly using `grep`, `glob`, and `view`.",
        "",
        "## Target Flight(s)",
        `- Flight(s): ${target.flights.length > 0 ? target.flights.join(", ") : "(identify exact symbol from context below)"}`,
        `- Primary Repository: \`${repo.alias}\` (\`${repoRoot}\`)`,
        ...(siblingCheckRepos.length > 0
            ? [
                "- Cross-repo call-site check (only because definition repo is `common`; do NOT inspect `oneauth` or `adal`):",
                ...siblingCheckRepos,
            ]
            : ["- Do NOT inspect `oneauth`, `adal`, or unrelated repositories."]),
        "",
        "## Strict Mechanical Retirement Guard Rules",
        "Set the corresponding `exceptions.*` boolean to `true` (or add to `unresolvedDecisions`) if ANY of these apply:",
        "1. `apiIpcContractChange`: Removing the flight changes a public API, AIDL/IPC contract, or wire format.",
        "2. `behaviorChangeBeyondSwitch`: Removing the flight changes behavior beyond making the currently-enabled path permanent and deleting OFF-only dead code.",
        "3. `addsReplacementSwitch`: A replacement flight or kill switch is needed.",
        "4. `removesIndependentFallback`: Removing the flight would delete an independent capability, error, security, or lifecycle fallback that is NOT solely the flight's OFF branch.",
        "5. `unresolvedDecisions`: Any material ambiguity remains (e.g., unclear whether ON or OFF is permanent, missing rollout clarity that changes code semantics).",
        "",
        "## Informational Context (Non-Blocking)",
        "- You may note original author info from `git log` / flight metadata in `authorshipNote` and any 90+ day enablement context from ADO text in `historicalEnableNote`.",
        "- Both are recorded strictly as `unverified` informational context for the human reviewer and NEVER block retirement.",
        "- Record `proposedReviewer` as a suggested name/alias only.",
        "- Check for any flight premortem / governance docs (e.g. `common/docs/premortem/` or `FlightMeta`) that must be cleaned up alongside the enum entry.",
        ...(lessons ? ["", lessons] : []),
        "",
        "## Context",
        target.context,
    ].join("\n");
}

function buildRetireBuilderPrompt(params: {
    target: ResolvedRetireTarget;
    noteMarkdown: string;
    repo: RepoConfig;
    role: "call-site" | "definition";
    worktreePath: string;
    lessons: string;
    feedbackTitle?: string;
    feedbackBody?: string;
}): string {
    const { target, noteMarkdown, repo, role, worktreePath, lessons, feedbackTitle, feedbackBody } = params;
    const guides = repo.skillGuides.map((g) => `- ${g}`).join("\n");
    return [
        "You are executing an approved **Mechanical Flight Retirement** inside an isolated git worktree:",
        `\`${worktreePath}\``,
        "",
        `## Scope: \`${repo.alias}\` (${role === "call-site" ? "Call-Site Removal Only — keep definition in upstream repo intact" : "Definition & Call-Site Removal"})`,
        "",
        "## Strict Rules",
        `- ONLY edit files inside \`${worktreePath}\`. Never touch the primary checkout outside this worktree.`,
        "- Make the currently-enabled (`ON`) behavior permanent.",
        "- Delete ONLY the retired flight switch(es), their OFF-only dead branches, OFF-only dead tests, and stale flight metadata/premortem entries if required by repo rules.",
        "- NEVER delete any independent capability, error, security, or lifecycle fallback listed under Retained Fallbacks.",
        "- NEVER introduce a replacement flight or kill switch.",
        "- NEVER modify `local.properties`, CI pipeline YAML, or static-analysis configs (`detekt*.yml`, `checkstyle*.xml`).",
        "- Keep LF line endings and follow repo coding/logging standards:",
        guides,
        "- Update/retain focused unit tests covering the now-permanent enabled behavior.",
        "- Do NOT run `git commit`, `git push`, or `gh pr create` — the workflow handles verification, commits, and PR creation deterministically.",
        ...(lessons ? ["", lessons] : []),
        "",
        "## Approved Retirement Note",
        noteMarkdown,
        ...(feedbackTitle && feedbackBody ? ["", `## ${feedbackTitle}`, feedbackBody] : []),
        ...(target.context ? ["", "## Original Task Context", target.context.slice(0, 4000)] : []),
    ].join("\n");
}

function buildRetireReviewPrompt(params: {
    noteMarkdown: string;
    repo: RepoConfig;
    role: "call-site" | "definition";
    worktreePath: string;
    diff: DiffReport;
    verification: VerificationResult;
    round: number;
}): string {
    const { noteMarkdown, repo, role, worktreePath, diff, verification, round } = params;
    const diffSnippet = diff.diffPatch.length > 60_000
        ? `${diff.diffPatch.slice(0, 60_000)}\n\n... [diff truncated at 60KB; inspect remaining files in ${worktreePath}]`
        : diff.diffPatch;

    return [
        `You are performing **Independent Read-Only Code Review (Round ${round})** for a Mechanical Flight Retirement in \`${repo.alias}\` (${role}).`,
        "Do NOT edit any files.",
        "",
        "## Mechanical Retirement Audit Checklist",
        "1. Enabled (`ON`) behavior is faithfully preserved with zero unintended semantic drift.",
        "2. All references to the retired flight in this repository (and OFF-only dead branches/tests) are cleanly removed.",
        "3. NO independent capability, error, security, or lifecycle fallback was deleted.",
        "4. NO replacement flight or kill switch was introduced.",
        "5. Focused tests cover the permanent enabled path and pass (or verify cleanly).",
        "6. No protected CI/lint config files or unrelated files were modified.",
        "",
        `## Verification Outcome: \`${verification.outcome}\``,
        verification.summary,
        ...(verification.diagnostics ? ["```", verification.diagnostics.slice(-4000), "```"] : []),
        "",
        "## Approved Retirement Note",
        noteMarkdown,
        "",
        `## Diff (${diff.changedFiles.length} file(s))`,
        "```diff",
        diffSnippet,
        "```",
        "",
        "Return `verdict: \"GO\"` only when no `blocking` findings remain.",
    ].join("\n");
}

/**
 * Native Copilot Dynamic Workflow: `sf-retire`
 * Fast-path for mechanical flight removals without heavyweight full design/plan ceremony.
 */
export async function runSfRetire(
    ctx: WorkflowCtx<SfRetireArgs>,
    deps: SfRetireDeps = {},
): Promise<SfRetireResult> {
    const config = deps.config ?? loadConfig();
    const ownsStore = deps.store === undefined;
    const store = deps.store === undefined ? new RunStore(config.dbPath) : deps.store;
    const fetchWorkItemFn = deps.fetchWorkItemFn ?? fetchWorkItem;
    const findExistingPrsFn = deps.findExistingPrsFn ?? findExistingPrs;
    const postFeatureStatusNoteFn = deps.postFeatureStatusNoteFn ?? postFeatureStatusNote;
    const publishPrFn = deps.publishPrFn ?? publishPr;
    const ensureWorktreeFn = deps.ensureWorktreeFn ?? ensureWorktree;
    const inspectDiffFn = deps.inspectDiffFn ?? inspectDiff;
    const commitSnapshotFn = deps.commitSnapshotFn ?? commitSnapshot;
    const runLocalVerificationFn = deps.runLocalVerificationFn ?? runLocalVerification;

    const runDir = ensureRunDir(config, ctx.runId);
    const tracker = new RunTracker(ctx, "sf-retire", store, runDir);
    const warnings: string[] = [];
    const lessons = ctx.args.useLessons === false ? "" : loadAndroidAuthLessons(config.workspaceRoot);
    let pausedForHuman = false;

    try {
        // Phase 1: Resolve Flight Target
        tracker.phase("Resolve Flight Target", "Resolving flight name(s), repository, and optional ADO work item.");
        const target = await ctx.step<ResolvedRetireTarget>("resolve-target", async () => {
            const featureId = parseOptionalInt(ctx.args.featureId);
            const pbiId = parseOptionalInt(ctx.args.pbiId);
            const parts: string[] = [];
            let title = "";
            let areaPath = "";
            let resolvedFeatureId = featureId;

            if (pbiId) {
                const pbi = await fetchWorkItemFn(config, pbiId, deps.runner);
                title = pbi.title;
                areaPath = pbi.areaPath;
                if (!resolvedFeatureId && pbi.parentId) resolvedFeatureId = pbi.parentId;
                parts.push(
                    `### ADO PBI AB#${pbi.id}: ${pbi.title}`,
                    `- Area: ${pbi.areaPath}`,
                    "",
                    pbi.description || "(no description)",
                    ...(pbi.acceptanceCriteria ? ["", "### Acceptance Criteria", pbi.acceptanceCriteria] : []),
                );
            }
            if (resolvedFeatureId && resolvedFeatureId !== pbiId) {
                const feat = await fetchWorkItemFn(config, resolvedFeatureId, deps.runner);
                if (!title) title = feat.title;
                if (!areaPath) areaPath = feat.areaPath;
                parts.push(
                    `### ADO Feature AB#${feat.id}: ${feat.title}`,
                    `- Area: ${feat.areaPath}`,
                    "",
                    feat.description || "(no description)",
                    ...(feat.acceptanceCriteria ? ["", "### Acceptance Criteria", feat.acceptanceCriteria] : []),
                );
            }
            if (ctx.args.prompt?.trim()) {
                parts.push(`### Additional Instructions\n${ctx.args.prompt.trim()}`);
            }

            const explicitFlights = [
                ...(ctx.args.flight?.trim() ? [ctx.args.flight.trim()] : []),
                ...(ctx.args.flights ?? []).map((f) => f.trim()).filter(Boolean),
            ];
            const inferred = inferFlightTargetFromText(`${title}\n${parts.join("\n")}`, areaPath);
            const flights = [...new Set(explicitFlights.length > 0 ? explicitFlights : inferred.flights)];

            const repoAlias = ctx.args.repository?.trim() || inferred.repository;
            if (!repoAlias) {
                throw new Error(
                    "Could not determine target repository for flight retirement. Pass `repository` (e.g., broker, common, msal, authenticator).",
                );
            }
            const repo = resolveRepoConfig(config, repoAlias);

            if (flights.length === 0 && parts.length === 0) {
                throw new Error("sf-retire requires `flight` (or `flights`), `featureId`, `pbiId`, or `prompt`.");
            }
            if (!title) {
                title = flights.length > 0 ? `Retire ${flights.join(", ")}` : "Flight Retirement";
            }

            return {
                flights,
                repository: repo.alias,
                featureId: resolvedFeatureId,
                pbiId,
                title,
                context: parts.join("\n\n") || `Retire flight(s) ${flights.join(", ")} in ${repo.alias}.`,
                adoAreaPath: areaPath,
            };
        });

        tracker.update({
            featureId: target.featureId ? String(target.featureId) : null,
            pbiId: target.pbiId ? String(target.pbiId) : null,
            repo: target.repository,
        });

        // Phase 2: Author Retirement Note & Mechanical Guard
        tracker.phase("Author Retirement Note", "Inspecting flight references and checking mechanical-removal guard.");
        const note = await ctx.agent<RetirementNoteOutput>(
            buildNoteAuthorPrompt(target, config, lessons),
            roleAgentOptions(config, "designer", {
                agent: "codebase-researcher",
                label: "sf-retire:note",
                schema: RETIREMENT_NOTE_SCHEMA,
                timeoutSeconds: 1800,
            }),
        );

        if (!note) {
            throw new Error("Retirement note author failed to return structured output.");
        }

        // Validate definition & call-site repo aliases deterministically
        const defRepo = resolveRepoConfig(config, note.definitionRepository || target.repository);
        const validCallSites = note.callSites.filter((cs) => {
            if (!cs.repository || cs.repository.toLowerCase() === defRepo.alias.toLowerCase()) return false;
            try {
                resolveRepoConfig(config, cs.repository);
                return true;
            } catch {
                warnings.push(`Ignored unknown call-site repository "${cs.repository}" in retirement note.`);
                return false;
            }
        });
        const normalizedNote: RetirementNoteOutput = {
            ...note,
            flights: note.flights.length > 0 ? note.flights : target.flights.map((name) => ({ name })),
            definitionRepository: defRepo.alias,
            callSites: validCallSites,
        };

        const exceptions = evaluateRetirementExceptions(normalizedNote);
        const noteMarkdown = renderRetirementNoteMarkdown(normalizedNote, exceptions, target);
        const notePath = writeRunArtifact(runDir, "retirement-note.md", noteMarkdown);
        writeRunArtifact(runDir, "retirement-note.json", JSON.stringify(normalizedNote, null, 2));

        const flightNames = normalizedNote.flights.map((f) => f.name);

        // Fail closed on any non-mechanical exception
        if (exceptions.length > 0) {
            const summary =
                `Mechanical flight-retirement guard rejected ${flightNames.join(", ") || target.title} ` +
                `(${exceptions.length} exception(s)). Use /sf-design instead.`;
            tracker.update({
                status: "completed",
                summary,
                metrics: { verdict: "FULL-DESIGN-REQUIRED", reviewRounds: 0 },
            });
            return {
                status: "full-design-required",
                runId: ctx.runId,
                flights: flightNames,
                definitionRepository: defRepo.alias,
                featureId: target.featureId,
                pbiId: target.pbiId,
                notePath,
                exceptions,
                outcomes: [],
                deferredDefinitionRepo: null,
                followUpCommand: target.featureId ? `/sf-design featureId:${target.featureId}` : "/sf-design",
                artifactDir: runDir,
                warnings,
                summary,
            };
        }

        // Phase 3: Human Approval Gate on Retirement Note
        const publishMode: RetirePublishMode = ctx.args.publishMode ?? "draft";
        const requireApproval = ctx.args.requireNoteApproval ?? (publishMode !== "local-only");
        if (requireApproval) {
            tracker.phase("Approve Retirement Note", `Waiting for human approval of ${notePath}.`);
            tracker.update({ status: "paused", summary: `Review ${notePath} and resume to remove flight(s).` });
            pausedForHuman = true;
            await ctx.pause("approve-retirement-note");
            pausedForHuman = false;
            tracker.update({ status: "running" });
        }

        // Phase 4: Execute Mechanical Removal in strict call-site -> definition order
        tracker.phase("Remove Flight & Review", "Removing flight switch(es) and OFF-only dead code in isolated worktree(s).");

        const planQueue: Array<{ repo: RepoConfig; role: "call-site" | "definition" }> = [];
        let deferredDefinitionRepo: string | null = null;
        let followUpCommand: string | null = null;

        if (normalizedNote.callSites.length > 0) {
            for (const cs of normalizedNote.callSites) {
                planQueue.push({ repo: resolveRepoConfig(config, cs.repository), role: "call-site" });
            }
            if (ctx.args.includeDefinitionRepo) {
                planQueue.push({ repo: defRepo, role: "definition" });
            } else {
                deferredDefinitionRepo = defRepo.alias;
                const flightArg = flightNames[0] ? ` flight:${flightNames[0]}` : "";
                const featArg = target.featureId ? ` featureId:${target.featureId}` : "";
                followUpCommand = `/sf-retire${flightArg} repository:${defRepo.alias}${featArg}`;
                warnings.push(
                    `Cross-repo retirement: retiring call-site repo(s) (${normalizedNote.callSites.map((c) => c.repository).join(", ")}) first. ` +
                    `Once merged, remove the definition in ${defRepo.alias} with: ${followUpCommand}`,
                );
            }
        } else {
            planQueue.push({ repo: defRepo, role: "definition" });
        }

        const maxReviewRounds = Math.min(Math.max(ctx.args.maxReviewRounds ?? 2, 1), 3);
        const outcomes: RepoRetirementOutcome[] = [];
        let totalReviewRounds = 0;
        let totalChangedFiles = 0;

        for (const item of planQueue) {
            const { repo, role } = item;
            const slugBase = flightNames[0] || target.title;
            const branch =
                (planQueue.length === 1 && ctx.args.branch?.trim()) ||
                `sf/retire-${sanitizeSlug(slugBase, 32)}-${ctx.runId.slice(0, 6)}`;

            const worktree = await ctx.step<WorktreeInfo>(`prepare-worktree:${repo.alias}`, async () => {
                return ensureWorktreeFn({
                    repo,
                    repoRoot: resolveRepoRoot(config, repo),
                    worktreesDir: config.worktreesDir,
                    branch,
                    runner: deps.runner,
                });
            });

            if (planQueue.length === 1) {
                tracker.update({ branch, worktreePath: worktree.worktreePath, repo: repo.alias });
            }

            const existingPrs = await ctx.step(`find-prs:${repo.alias}`, () =>
                findExistingPrsFn(config, repo, { branch, workItemId: target.pbiId }, deps.runner),
            );
            if (existingPrs.length > 0) {
                warnings.push(`Existing open PR(s) found in ${repo.alias}: ${existingPrs.map((p) => p.url).join(", ")}`);
            }

            const runVerify = (stepKey: string) =>
                ctx.step(stepKey, async () => {
                    const diff = await inspectDiffFn(worktree.worktreePath, worktree.baseSha, {
                        allowPipelineEdits: ctx.args.allowPipelineEdits,
                        runner: deps.runner,
                    });
                    const verification = ctx.args.skipLocalVerify
                        ? {
                            outcome: "skipped" as const,
                            command: "",
                            tasks: [],
                            durationMs: 0,
                            summary: "Local verification skipped by caller; remote CI will validate.",
                            diagnostics: "",
                        }
                        : await runLocalVerificationFn({
                            repo,
                            worktreePath: worktree.worktreePath,
                            tasks: ctx.args.verifyTasks,
                            changedFiles: diff.changedFiles,
                            testFilter: ctx.args.testFilter,
                            signal: ctx.signal,
                            runner: deps.runner,
                        });
                    return { diff, verification };
                });

            let lastBuild: BuildSummaryOutput | null = null;
            let verification: VerificationResult = {
                outcome: "skipped",
                command: "",
                tasks: [],
                durationMs: 0,
                summary: "Local verification not run yet.",
                diagnostics: "",
            };
            let diff: DiffReport = {
                baseSha: worktree.baseSha,
                headSha: worktree.baseSha,
                changedFiles: [],
                uncommittedFiles: [],
                protectedViolations: [],
                submoduleChanges: [],
                diffStat: "",
                diffPatch: "",
                patchTruncated: false,
            };

            for (let attempt = 0; attempt < 2; attempt++) {
                lastBuild = await ctx.agent<BuildSummaryOutput>(
                    buildRetireBuilderPrompt({
                        target,
                        noteMarkdown,
                        repo,
                        role,
                        worktreePath: worktree.worktreePath,
                        lessons,
                        feedbackTitle: attempt === 0 ? undefined : "Fix Local Verification Failures",
                        feedbackBody: attempt === 0 ? undefined : verification.diagnostics,
                    }),
                    roleAgentOptions(config, "builder", {
                        agent: "code-builder",
                        label: attempt === 0 ? `sf-retire:${repo.alias}:build` : `sf-retire:${repo.alias}:fix-verify:${attempt}`,
                        schema: BUILD_SUMMARY_SCHEMA,
                        timeoutSeconds: 2400,
                    }),
                );
                if (lastBuild?.status === "blocked") break;

                const checked = await runVerify(`verify:${repo.alias}:${attempt}`);
                diff = checked.diff;
                verification = checked.verification;
                if (verification.outcome !== "code-error") break;
            }

            if (
                lastBuild?.status === "blocked" ||
                diff.protectedViolations.length > 0 ||
                diff.changedFiles.length === 0 ||
                verification.outcome === "code-error"
            ) {
                const reason = lastBuild?.status === "blocked"
                    ? `Builder blocked: ${lastBuild.blocker || lastBuild.summary}`
                    : diff.protectedViolations.length > 0
                        ? `Protected path(s) modified: ${diff.protectedViolations.join(", ")}`
                        : verification.outcome === "code-error"
                            ? `Local verification failed (${verification.summary}); refusing to publish broken retirement changes in ${repo.alias}.`
                            : `No file changes detected in ${repo.alias}.`;
                warnings.push(reason);
                outcomes.push({
                    repository: repo.alias,
                    role,
                    branch,
                    worktreePath: worktree.worktreePath,
                    headSha: worktree.baseSha,
                    changedFiles: diff.changedFiles,
                    verification,
                    reviewVerdict: "skipped",
                    reviewRounds: 0,
                    pr: null,
                    status: "blocked",
                });
                continue;
            }

            // Independent Review Loop
            let reviewVerdict: "GO" | "REVISE" = "REVISE";
            let rounds = 0;

            for (let round = 1; round <= maxReviewRounds; round++) {
                rounds = round;
                totalReviewRounds++;
                const diffFileName = planQueue.length === 1 ? `diff-r${round}.patch` : `diff-${repo.alias}-r${round}.patch`;
                writeRunArtifact(runDir, diffFileName, diff.diffPatch);

                const verdict = await ctx.agent<ReviewVerdictOutput>(
                    buildRetireReviewPrompt({
                        noteMarkdown,
                        repo,
                        role,
                        worktreePath: worktree.worktreePath,
                        diff,
                        verification,
                        round,
                    }),
                    roleAgentOptions(config, "reviewer", {
                        agent: "code-reviewer",
                        label: `sf-retire:${repo.alias}:review:${round}`,
                        schema: REVIEW_VERDICT_SCHEMA,
                        timeoutSeconds: 1800,
                    }),
                );

                const reviewMd = [
                    `# Independent Retirement Review (${repo.alias} · Round ${round})`,
                    "",
                    `**Verdict:** \`${verdict?.verdict ?? "REVISE"}\``,
                    "",
                    verdict?.summary ?? "Reviewer returned no summary.",
                    "",
                    ...(verdict?.findings ?? []).map(
                        (f) => `- **[${f.severity.toUpperCase()}]** \`${f.file || "general"}\`: ${f.issue} — *Fix:* ${f.suggestedFix}`,
                    ),
                ].join("\n");
                writeRunArtifact(
                    runDir,
                    planQueue.length === 1 ? `review-r${round}.md` : `review-${repo.alias}-r${round}.md`,
                    reviewMd,
                );

                const blocking = (verdict?.findings ?? []).filter((f) => f.severity === "blocking");
                if (verdict?.verdict === "GO" && blocking.length === 0) {
                    reviewVerdict = "GO";
                    break;
                }
                if (round === maxReviewRounds) {
                    reviewVerdict = "REVISE";
                    break;
                }

                await ctx.agent<BuildSummaryOutput>(
                    buildRetireBuilderPrompt({
                        target,
                        noteMarkdown,
                        repo,
                        role,
                        worktreePath: worktree.worktreePath,
                        lessons,
                        feedbackTitle: `Address Independent Review Round ${round} Findings`,
                        feedbackBody: reviewMd,
                    }),
                    roleAgentOptions(config, "builder", {
                        agent: "code-builder",
                        label: `sf-retire:${repo.alias}:fix-review:${round}`,
                        schema: BUILD_SUMMARY_SCHEMA,
                        timeoutSeconds: 2400,
                    }),
                );
                const rechecked = await runVerify(`verify:${repo.alias}:after-review-${round}`);
                diff = rechecked.diff;
                verification = rechecked.verification;
            }

            totalChangedFiles += diff.changedFiles.length;

            if (reviewVerdict !== "GO") {
                outcomes.push({
                    repository: repo.alias,
                    role,
                    branch,
                    worktreePath: worktree.worktreePath,
                    headSha: worktree.baseSha,
                    changedFiles: diff.changedFiles,
                    verification,
                    reviewVerdict,
                    reviewRounds: rounds,
                    pr: null,
                    status: "review-revise",
                });
                continue;
            }

            if (verification.outcome === "code-error" || diff.protectedViolations.length > 0) {
                const reason = diff.protectedViolations.length > 0
                    ? `Protected path(s) modified after review revision: ${diff.protectedViolations.join(", ")}`
                    : `Local verification failed after review revision (${verification.summary}); refusing to publish PR in ${repo.alias}.`;
                warnings.push(reason);
                outcomes.push({
                    repository: repo.alias,
                    role,
                    branch,
                    worktreePath: worktree.worktreePath,
                    headSha: worktree.baseSha,
                    changedFiles: diff.changedFiles,
                    verification,
                    reviewVerdict,
                    reviewRounds: rounds,
                    pr: null,
                    status: "blocked",
                });
                continue;
            }

            // Phase 5: Commit & Publish Retirement PR
            tracker.phase("Publish Retirement PR", `Committing and publishing flight retirement for ${repo.alias}.`);

            const linkWorkItemId = target.pbiId ?? (deferredDefinitionRepo ? null : target.featureId);
            const relatesToFeature = !linkWorkItemId && target.featureId ? `\nRelates to AB#${target.featureId}\n` : "";
            const prTitle = `Retire flight ${flightNames.join(", ") || target.title}${role === "call-site" ? ` (${repo.alias} call site)` : ""}`;
            const prBody = formatPrBody({
                summary:
                    `Mechanical retirement of ${flightNames.map((f) => `\`${f}\``).join(", ") || target.title} in \`${repo.alias}\`.\n\n` +
                    `**Permanent behavior:** ${normalizedNote.permanentBehavior}\n` +
                    (normalizedNote.proposedReviewer ? `**Proposed reviewer:** ${normalizedNote.proposedReviewer}\n` : "") +
                    relatesToFeature,
                verificationSummary: `${verification.outcome}: ${verification.summary}`,
                reviewSummary: `Independent code review passed (GO) in ${rounds} round(s).`,
                workItemId: linkWorkItemId,
                repo,
                adoOrgUrl: config.adoOrgUrl,
                adoProject: config.adoProject,
            });

            writeRunArtifact(runDir, planQueue.length === 1 ? "pr-preview.md" : `pr-preview-${repo.alias}.md`, `# ${prTitle}\n\n${prBody}\n`);

            const commitRes = await ctx.step(`commit:${repo.alias}`, async () => {
                const msg = `${prTitle}${linkWorkItemId ? `\n\nFixes AB#${linkWorkItemId}` : ""}`;
                return commitSnapshotFn(worktree.worktreePath, msg, {
                    allowPipelineEdits: ctx.args.allowPipelineEdits,
                    runner: deps.runner,
                });
            });
            const headSha = commitRes.sha;

            if (publishMode === "local-only") {
                outcomes.push({
                    repository: repo.alias,
                    role,
                    branch,
                    worktreePath: worktree.worktreePath,
                    headSha,
                    changedFiles: diff.changedFiles,
                    verification,
                    reviewVerdict: "GO",
                    reviewRounds: rounds,
                    pr: null,
                    status: "local-ready",
                });
                continue;
            }

            if (publishMode === "pause") {
                tracker.update({ status: "paused", summary: `Ready to publish PR for ${repo.alias}; resume to push.` });
                pausedForHuman = true;
                await ctx.pause(`publish-pr:${repo.alias}`);
                pausedForHuman = false;
                tracker.update({ status: "running" });
            }

            const pr = await ctx.step(`publish:${repo.alias}`, () =>
                publishPrFn(
                    config,
                    repo,
                    {
                        worktreePath: worktree.worktreePath,
                        branch,
                        title: prTitle,
                        body: prBody,
                        draft: publishMode === "draft",
                        workItemId: linkWorkItemId,
                    },
                    deps.runner,
                ),
            );

            if (target.featureId) {
                try {
                    await ctx.step(`ado-note:${repo.alias}`, () =>
                        postFeatureStatusNoteFn(
                            config,
                            target.featureId!,
                            {
                                comment:
                                    `Mechanical flight retirement PR opened in \`${repo.alias}\` (${role}): ${pr.url}` +
                                    (deferredDefinitionRepo
                                        ? `. Definition removal in \`${deferredDefinitionRepo}\` is deferred until call-site PRs merge.`
                                        : "."),
                                addTag: "software-factory",
                                hyperlinkUrl: pr.url,
                                hyperlinkComment: `Flight retirement PR (${repo.alias}): ${flightNames.join(", ")}`,
                            },
                            deps.runner,
                        ),
                    );
                } catch (err) {
                    warnings.push(`Failed to post ADO note on AB#${target.featureId}: ${err instanceof Error ? err.message : String(err)}`);
                }
            }

            outcomes.push({
                repository: repo.alias,
                role,
                branch,
                worktreePath: worktree.worktreePath,
                headSha,
                changedFiles: diff.changedFiles,
                verification,
                reviewVerdict: "GO",
                reviewRounds: rounds,
                pr,
                status: "published",
            });
        }

        const primaryPrUrl = outcomes.find((o) => o.pr)?.pr?.url ?? null;
        if (primaryPrUrl) tracker.update({ prUrl: primaryPrUrl });

        const overallStatus: SfRetireResult["status"] = outcomes.every((o) => o.status === "published")
            ? "published"
            : outcomes.every((o) => o.status === "local-ready" || o.status === "published")
                ? "local-ready"
                : outcomes.some((o) => o.status === "blocked")
                    ? "blocked"
                    : "review-revise";

        const summary =
            overallStatus === "published"
                ? `Published ${outcomes.length} mechanical flight-retirement PR(s) for ${flightNames.join(", ")}.` +
                  (deferredDefinitionRepo ? ` Follow up after merge: ${followUpCommand}` : "")
                : overallStatus === "local-ready"
                    ? `Local flight-retirement commit ready in ${outcomes.map((o) => o.repository).join(", ")} (${totalChangedFiles} file(s)).`
                    : `Flight retirement stopped with status=${overallStatus}. Inspect ${path.join(runDir, "retirement-note.md")}.`;

        tracker.update({
            status: overallStatus === "blocked" ? "failed" : "completed",
            summary,
            metrics: {
                verdict: outcomes.every((o) => o.reviewVerdict === "GO") ? "GO" : "REVISE",
                reviewRounds: totalReviewRounds,
                changedFilesCount: totalChangedFiles,
                verifyOutcome: outcomes[0]?.verification.outcome,
            },
        });

        return {
            status: overallStatus,
            runId: ctx.runId,
            flights: flightNames,
            definitionRepository: defRepo.alias,
            featureId: target.featureId,
            pbiId: target.pbiId,
            notePath,
            exceptions: [],
            outcomes,
            deferredDefinitionRepo,
            followUpCommand,
            artifactDir: runDir,
            warnings,
            summary,
        };
    } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        if (!pausedForHuman) {
            const isAbort = error instanceof Error && error.name === "AbortError";
            tracker.update({ status: isAbort ? "cancelled" : "failed", error: message });
        }
        throw error;
    } finally {
        if (ownsStore && store) store.close();
    }
}
