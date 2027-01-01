// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { readdirSync } from "node:fs";
import path from "node:path";
import {
    loadConfig,
    resolveRepoConfig,
    resolveRepoRoot,
    type SfConfig,
} from "../core/config.ts";
import type { ExecRunner } from "../core/exec.ts";
import { inspectFeatureLive, type FeatureLiveState } from "../core/feature-state.ts";
import {
    addWorkItemDependency,
    createChildPbi,
    fetchPrSnapshot,
    fetchWorkItem,
    parsePrUrl,
    postFeatureStatusNote,
    type CreatedPbiResult,
} from "../core/providers.ts";
import { RunStore } from "../core/store.ts";
import { ensurePrWorktree } from "../core/worktree.ts";
import {
    ensureRunDir,
    extractLineageRunIds,
    extractTitleFromMarkdown,
    loadAndroidAuthLessons,
    PLAN_OUTPUT_SCHEMA,
    readTextIfExists,
    REVIEW_VERDICT_SCHEMA,
    roleAgentOptions,
    RunTracker,
    writeRunArtifact,
    type PlannedPbiItem,
    type PlanOutput,
    type ReviewVerdictOutput,
    type WorkflowCtx,
} from "./helpers.ts";

export type BacklogMode = "pause" | "apply" | "local-only";

export interface SfPlanArgs {
    featureId?: number | string;
    designPath?: string;
    designPrUrl?: string;
    prompt?: string;
    backlogMode?: BacklogMode;
    maxReviewRounds?: number;
    useLessons?: boolean;
}

export interface PlanValidationResult {
    valid: boolean;
    errors: string[];
    warnings: string[];
}

export interface ResolvedPlanInput {
    featureId: number | null;
    title: string;
    areaPath: string;
    iterationPath: string;
    designMarkdown: string;
    designSource: string;
    existingChildren: Array<{ id: number; title: string; state: string }>;
}

export interface SfPlanResult {
    status: "backlog-created" | "local-ready" | "review-revise";
    runId: string;
    featureId: number | null;
    title: string;
    planPath: string;
    pbisJsonPath: string;
    pbis: PlannedPbiItem[];
    createdPbis: Array<{ localId: string; adoId: number; title: string; url: string }>;
    reviewVerdict: "GO" | "REVISE";
    reviewRounds: number;
    warnings: string[];
    artifactDir: string;
    summary: string;
}

export interface SfPlanDeps {
    config?: SfConfig;
    store?: RunStore | null;
    runner?: ExecRunner;
    fetchWorkItemFn?: typeof fetchWorkItem;
    inspectFeatureLiveFn?: typeof inspectFeatureLive;
    fetchPrSnapshotFn?: typeof fetchPrSnapshot;
    ensurePrWorktreeFn?: typeof ensurePrWorktree;
    createChildPbiFn?: typeof createChildPbi;
    addWorkItemDependencyFn?: typeof addWorkItemDependency;
    postFeatureStatusNoteFn?: typeof postFeatureStatusNote;
}

export const SF_PLAN_META = Object.freeze({
    name: "sf-plan",
    description:
        "Decompose ANY engineering design (local file, AuthLibrariesApiReview PR, or linked ADO Feature) " +
        "into vertical, single-repository PBIs with deterministic DAG validation, independent review, " +
        "and gated ADO child PBI creation.",
    phases: [
        { title: "Resolve Design" },
        { title: "Author Plan" },
        { title: "Independent Review" },
        { title: "Apply ADO Backlog" },
    ],
    argsSchema: {
        type: "object",
        properties: {
            featureId: {
                type: ["integer", "string"],
                description: "Optional ADO Feature ID (auto-discovers linked Design PR and parent for child PBIs).",
            },
            designPath: {
                type: "string",
                description: "Optional workspace path to any design.md (Factory-authored or hand-written).",
            },
            designPrUrl: {
                type: "string",
                description: "Optional AuthLibrariesApiReview PR URL containing design.md.",
            },
            prompt: {
                type: "string",
                description: "Optional extra slicing or planning instructions.",
            },
            backlogMode: {
                type: "string",
                enum: ["pause", "apply", "local-only"],
                description: "How to handle ADO child PBI creation after GO review (default: pause).",
            },
            maxReviewRounds: {
                type: "integer",
                description: "Maximum independent plan review rounds (default: 2, max: 3).",
            },
            useLessons: {
                type: "boolean",
                description: "Include offline Android Auth lessons corpus (default: true).",
            },
        },
    },
    limits: {
        maxConcurrentSubagents: 1,
        maxTotalSubagents: 10,
        timeoutSeconds: 7200,
    },
});

/**
 * Deterministic DAG, repository-routing, and anti-over-slicing validator.
 * Runs BEFORE independent review so schema/DAG mistakes never burn review rounds.
 */
export function validatePlanGraph(plan: PlanOutput, config: SfConfig): PlanValidationResult {
    const errors: string[] = [];
    const warnings: string[] = [];

    if (!plan.pbis || plan.pbis.length === 0) {
        return { valid: false, errors: ["Plan must contain at least one PBI."], warnings };
    }

    const allowedDeliveryRepos = new Set(
        Object.keys(config.repositories).filter((alias) => alias !== "design-docs"),
    );

    const byId = new Map<string, PlannedPbiItem>();
    for (const pbi of plan.pbis) {
        const id = pbi.localId.trim();
        if (!id) {
            errors.push("Every PBI must have a non-empty localId.");
            continue;
        }
        if (byId.has(id)) {
            errors.push(`Duplicate PBI localId "${id}".`);
            continue;
        }
        byId.set(id, pbi);

        if (!allowedDeliveryRepos.has(pbi.repository)) {
            errors.push(
                `PBI "${id}" targets unknown or non-delivery repository "${pbi.repository}". Allowed: ${[...allowedDeliveryRepos].join(", ")}.`,
            );
        }
        if (!pbi.title.trim()) {
            errors.push(`PBI "${id}" has an empty title.`);
        }

        // Anti-over-slicing warning for dead flag-only or telemetry-only horizontal PBIs
        if (!pbi.isPremortem && /\b(flag|flight)\s+(declaration|declarations|setup|only)\b/i.test(pbi.title)) {
            warnings.push(
                `PBI "${id}" ("${pbi.title}") looks like a standalone flight-declaration PBI; fold flight declarations into the vertical PBI that consumes them.`,
            );
        }
    }

    // Validate dependency references + self-dependencies
    for (const pbi of plan.pbis) {
        for (const dep of pbi.dependsOn) {
            if (dep.id === pbi.localId) {
                errors.push(`PBI "${pbi.localId}" cannot depend on itself.`);
            } else if (!byId.has(dep.id)) {
                errors.push(`PBI "${pbi.localId}" depends on unknown localId "${dep.id}".`);
            }
        }
    }

    // Cycle detection (3-color DFS)
    const state = new Map<string, "visiting" | "done">();
    const dfs = (id: string, stack: string[]) => {
        state.set(id, "visiting");
        const node = byId.get(id);
        for (const dep of node?.dependsOn ?? []) {
            if (!byId.has(dep.id)) continue;
            if (state.get(dep.id) === "visiting") {
                errors.push(`Dependency cycle detected: ${[...stack, id, dep.id].join(" -> ")}.`);
                return;
            }
            if (!state.has(dep.id)) {
                dfs(dep.id, [...stack, id]);
            }
        }
        state.set(id, "done");
    };
    for (const id of byId.keys()) {
        if (!state.has(id)) dfs(id, []);
    }

    // Pre-mortem ordering check: no implementation PBI may depend on a pre-mortem PBI
    const premortemIds = new Set(plan.pbis.filter((p) => p.isPremortem).map((p) => p.localId));
    if (premortemIds.size === 0) {
        warnings.push("Plan has no dedicated post-implementation pre-mortem PBI.");
    }
    for (const pbi of plan.pbis) {
        if (!pbi.isPremortem) {
            for (const dep of pbi.dependsOn) {
                if (premortemIds.has(dep.id)) {
                    errors.push(`Implementation PBI "${pbi.localId}" must not depend on pre-mortem PBI "${dep.id}".`);
                }
            }
        }
    }

    return { valid: errors.length === 0, errors, warnings };
}

/**
 * Topological sort so prerequisite PBIs are created in ADO before dependent PBIs.
 */
export function topoSortPbis(pbis: readonly PlannedPbiItem[]): PlannedPbiItem[] {
    const byId = new Map(pbis.map((p) => [p.localId, p]));
    const visited = new Set<string>();
    const ordered: PlannedPbiItem[] = [];

    const visit = (id: string) => {
        if (visited.has(id)) return;
        visited.add(id);
        const node = byId.get(id);
        if (!node) return;
        for (const dep of node.dependsOn) {
            visit(dep.id);
        }
        ordered.push(node);
    };
    for (const p of pbis) visit(p.localId);
    return ordered;
}

function parseOptionalInt(value: number | string | undefined): number | null {
    if (value === undefined || value === null || value === "") return null;
    const n = typeof value === "number" ? value : Number(String(value).trim());
    return Number.isSafeInteger(n) && n > 0 ? n : null;
}

function findDesignMarkdownInDir(dir: string): string | null {
    for (const name of ["design.md", "Design.md", "README.md"]) {
        const p = path.join(dir, name);
        const text = readTextIfExists(p);
        if (text && text.trim().length > 100) return text;
    }
    return null;
}

function formatPbiHtml(pbi: PlannedPbiItem, designSource: string): { descriptionHtml: string; acceptanceCriteriaHtml: string } {
    const esc = (s: string) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    const filesHtml = pbi.files.map((f) => `<li><code>${esc(f.path)}</code></li>`).join("");
    const testsHtml = pbi.tests.map((t) => `<li><code>${esc(t.path)}</code></li>`).join("");
    const deps = pbi.dependsOn.map((d) => d.id).join(", ") || "None";

    const descriptionHtml = [
        `<p><strong>Target Repository:</strong> <code>${esc(pbi.repository)}</code> | <strong>Local ID:</strong> ${esc(pbi.localId)} | <strong>Depends On:</strong> ${esc(deps)}</p>`,
        `<p><strong>Design Reference:</strong> ${esc(designSource)}</p>`,
        `<p>${esc(pbi.summary)}</p>`,
        filesHtml ? `<h4>Files</h4><ul>${filesHtml}</ul>` : "",
        testsHtml ? `<h4>Tests</h4><ul>${testsHtml}</ul>` : "",
    ].filter(Boolean).join("\n");

    const acItems = pbi.acceptanceCriteria.map((c) => `<li>${esc(c.criterion)}</li>`).join("");
    const acceptanceCriteriaHtml = acItems ? `<ul>${acItems}</ul>` : `<p>${esc(pbi.summary)}</p>`;
    return { descriptionHtml, acceptanceCriteriaHtml };
}

function buildPlannerPrompt(params: {
    input: ResolvedPlanInput;
    planPath: string;
    config: SfConfig;
    lessons: string;
    extraPrompt?: string;
    feedbackTitle?: string;
    feedbackBody?: string;
}): string {
    const allowedRepos = Object.keys(params.config.repositories)
        .filter((a) => a !== "design-docs")
        .join(", ");
    const existingList = params.input.existingChildren.length > 0
        ? params.input.existingChildren.map((c) => `- AB#${c.id} [${c.state}]: ${c.title}`).join("\n")
        : "(none)";

    const lines = [
        "Produce a vertical, repo-targeted implementation plan grounded in the design document below and verified local repository paths.",
        "",
        "## Output Contract",
        `- Write the human-readable narrative plan directly to \`${params.planPath}\` using native \`create\`/\`edit\`.`,
        "- Return ONLY the structured `PlanOutput` JSON (`summary`, `pbis[]`) matching the schema.",
        "",
        "## Mandatory Vertical Slicing Rules",
        "- Read `.github/skills/feature-planner/references/planning-standards.md` and `pbi-template.md`.",
        `- Each PBI must target exactly ONE repository from: ${allowedRepos}.`,
        "- Keep each flight declaration, its consuming logic, telemetry, tightly coupled UI fixes, and Tier 1/Tier 2 tests in the SAME vertical PBI/PR.",
        "- NEVER create standalone dead flight-declaration PBIs, telemetry-only PBIs, or artificial horizontal layer splits.",
        "- For single-repo features, default to 1 implementation PBI per independent flight (typically 1-2 vertical PBIs) plus 1 dedicated post-implementation pre-mortem PBI (`isPremortem: true`) depending on all implementation PBIs.",
        "- Verify referenced file and test paths exist (or follow exact repo module conventions) using native `glob`/`view`.",
        "",
        `## Feature: ${params.input.title}`,
        params.input.featureId ? `ADO Feature: AB#${params.input.featureId}` : "",
        `Design Source: ${params.input.designSource}`,
        "",
        "## Existing Child PBIs under Feature (avoid duplicating completed/matching items)",
        existingList,
        "",
        "## Design Document",
        params.input.designMarkdown.slice(0, 45_000),
    ];

    if (params.extraPrompt?.trim()) {
        lines.push("", "## Additional User Slicing Guidance", params.extraPrompt.trim());
    }
    if (params.lessons) {
        lines.push("", "## Offline Android Auth Lessons", params.lessons);
    }
    if (params.feedbackTitle && params.feedbackBody) {
        lines.push("", `## ${params.feedbackTitle}`, params.feedbackBody);
    }
    return lines.filter((l) => l !== undefined).join("\n");
}

function buildPlanReviewerPrompt(params: {
    input: ResolvedPlanInput;
    planPath: string;
    plan: PlanOutput;
    round: number;
    lessons: string;
}): string {
    return [
        `Perform an independent read-only review (round ${params.round}) of the implementation plan at \`${params.planPath}\` and the structured PBI list below.`,
        "Verify referenced file paths, test paths, build/source-set layout, vertical flight-aligned slicing, dependency ordering, and requirement coverage directly against the local repo checkouts.",
        "Never edit files. Return ONLY the structured `REVIEW_VERDICT_SCHEMA` JSON (`GO` or `REVISE` + concrete blocking findings).",
        "",
        `## Feature: ${params.input.title}`,
        "",
        "## Planned PBIs",
        "```json",
        JSON.stringify(params.plan, null, 2),
        "```",
        "",
        "## Design Document Excerpt",
        params.input.designMarkdown.slice(0, 20_000),
        params.lessons ? `\n## Engineering Invariants\n${params.lessons}` : "",
    ].filter(Boolean).join("\n");
}

function renderPlanReviewMarkdown(round: number, review: ReviewVerdictOutput): string {
    const lines = [
        `# Independent Plan Review (Round ${round})`,
        "",
        `**Verdict:** \`${review.verdict}\``,
        "",
        review.summary,
        "",
    ];
    if (review.findings.length > 0) {
        lines.push("## Findings");
        for (const f of review.findings) {
            lines.push(`- **[${f.severity.toUpperCase()}]** \`${f.file || "plan"}\`: ${f.issue}`);
            if (f.suggestedFix) lines.push(`  - Suggested fix: ${f.suggestedFix}`);
        }
        lines.push("");
    }
    return lines.join("\n");
}

export async function runSfPlan(ctx: WorkflowCtx<SfPlanArgs>, deps: SfPlanDeps = {}): Promise<SfPlanResult> {
    const config = deps.config ?? loadConfig();
    const ownsStore = deps.store === undefined;
    const store = ownsStore ? new RunStore(config.dbPath) : deps.store;
    const runDir = ensureRunDir(config, ctx.runId);
    const tracker = new RunTracker(ctx, "sf-plan", store, runDir);

    const fetchWorkItemFn = deps.fetchWorkItemFn ?? fetchWorkItem;
    const inspectFeatureLiveFn = deps.inspectFeatureLiveFn ?? inspectFeatureLive;
    const fetchPrSnapshotFn = deps.fetchPrSnapshotFn ?? fetchPrSnapshot;
    const ensurePrWorktreeFn = deps.ensurePrWorktreeFn ?? ensurePrWorktree;
    const createChildPbiFn = deps.createChildPbiFn ?? createChildPbi;
    const addWorkItemDependencyFn = deps.addWorkItemDependencyFn ?? addWorkItemDependency;
    const postFeatureStatusNoteFn = deps.postFeatureStatusNoteFn ?? postFeatureStatusNote;

    const planPath = path.join(runDir, "plan.md");
    const pbisJsonPath = path.join(runDir, "pbis.json");
    const lessons = ctx.args.useLessons === false ? "" : loadAndroidAuthLessons(config.workspaceRoot);
    let pausedForHuman = false;

    try {
        // Phase 1: Resolve Design (local file, AuthLibrariesApiReview PR, or auto-discovered from ADO Feature)
        tracker.phase("Resolve Design", "Loading engineering design and ADO Feature metadata.");
        const input = await ctx.step<ResolvedPlanInput>("resolve-design", async () => {
            const featureId = parseOptionalInt(ctx.args.featureId);
            let title = "";
            let areaPath = "";
            let iterationPath = "";
            let existingChildren: Array<{ id: number; title: string; state: string }> = [];
            let discoveredPrUrl = ctx.args.designPrUrl?.trim() || "";

            if (featureId) {
                const live: FeatureLiveState = await inspectFeatureLiveFn(config, featureId, {
                    runner: deps.runner,
                    fetchWorkItemFn,
                    fetchPrSnapshotFn,
                });
                title = live.title;
                areaPath = live.areaPath;
                iterationPath = live.iterationPath;
                existingChildren = live.children.map((c) => ({ id: c.id, title: c.title, state: c.state }));
                if (!discoveredPrUrl && live.designPrs.length > 0) {
                    discoveredPrUrl = live.designPrs[0].url;
                }
            }

            let designMarkdown = "";
            let designSource = "";

            if (ctx.args.designPath?.trim()) {
                const resolved = path.resolve(config.workspaceRoot, ctx.args.designPath.trim());
                const text = readTextIfExists(resolved);
                if (!text) throw new Error(`Design file not found: ${resolved}`);
                designMarkdown = text;
                designSource = ctx.args.designPath.trim();
                if (!title) title = extractTitleFromMarkdown(text, path.basename(resolved, path.extname(resolved)));
            } else if (discoveredPrUrl) {
                const parsed = parsePrUrl(discoveredPrUrl);
                const snap = await fetchPrSnapshotFn(config, parsed.url, deps.runner);
                const designRepo = resolveRepoConfig(config, "design-docs");
                const wt = await ensurePrWorktreeFn({
                    repo: designRepo,
                    repoRoot: resolveRepoRoot(config, designRepo),
                    worktreesDir: config.worktreesDir,
                    headBranch: snap.headBranch,
                    prNumber: parsed.prNumber,
                    runner: deps.runner,
                });
                // Search top-level [Android] folders changed or present in worktree for design.md
                const changedDesign = snap.changedFiles.find((f) => /design\.md$/i.test(f));
                if (changedDesign) {
                    designMarkdown = readTextIfExists(path.join(wt.worktreePath, changedDesign)) ?? "";
                }
                if (!designMarkdown) {
                    for (const entry of readdirSync(wt.worktreePath, { withFileTypes: true })) {
                        if (entry.isDirectory() && entry.name.startsWith("[Android]")) {
                            const found = findDesignMarkdownInDir(path.join(wt.worktreePath, entry.name));
                            if (found && (!title || entry.name.toLowerCase().includes(title.toLowerCase().slice(0, 12)))) {
                                designMarkdown = found;
                                break;
                            }
                        }
                    }
                }
                designSource = parsed.url;
                if (!title) title = snap.title;
            }

            if (!designMarkdown && ctx.args.prompt?.trim()) {
                designMarkdown = ctx.args.prompt.trim();
                designSource = "inline-prompt";
                if (!title) title = designMarkdown.split(/\r?\n/)[0].slice(0, 80);
            }

            if (!designMarkdown) {
                throw new Error(
                    "Could not resolve a design document. Supply `designPath`, `designPrUrl`, a `featureId` with a linked AuthLibrariesApiReview PR, or `prompt`.",
                );
            }

            return {
                featureId,
                title: title || "Feature Implementation Plan",
                areaPath,
                iterationPath,
                designMarkdown,
                designSource,
                existingChildren,
            };
        });

        const lineageRunIds = extractLineageRunIds([ctx.args.designPath, ctx.args.prompt], ctx.runId);
        tracker.update({
            featureId: input.featureId ? String(input.featureId) : null,
            ...(lineageRunIds.length > 0 ? { metrics: { lineageRunIds } } : {}),
        });

        // Phase 2: Author Plan + Free Deterministic DAG Validation Repair (never burns review rounds!)
        tracker.phase("Author Plan", "Drafting vertical PBI plan and validating dependency DAG.");
        let plan = await ctx.agent<PlanOutput>(
            buildPlannerPrompt({
                input,
                planPath,
                config,
                lessons,
                extraPrompt: ctx.args.prompt,
            }),
            roleAgentOptions(config, "planner", {
                agent: "general-purpose",
                label: "sf-plan:author",
                schema: PLAN_OUTPUT_SCHEMA,
                timeoutSeconds: 1500,
            }),
        );
        if (!plan) {
            throw new Error("Planner returned no structured plan output.");
        }

        let validation = validatePlanGraph(plan, config);
        if (!validation.valid) {
            tracker.log(`Deterministic DAG validation found ${validation.errors.length} error(s); running free repair retry.`);
            const repaired = await ctx.agent<PlanOutput>(
                buildPlannerPrompt({
                    input,
                    planPath,
                    config,
                    lessons,
                    extraPrompt: ctx.args.prompt,
                    feedbackTitle: "Fix Plan DAG / Routing Validation Errors",
                    feedbackBody: validation.errors.map((e) => `- ${e}`).join("\n"),
                }),
                roleAgentOptions(config, "planner", {
                    agent: "general-purpose",
                    label: "sf-plan:repair-dag",
                    schema: PLAN_OUTPUT_SCHEMA,
                    timeoutSeconds: 900,
                }),
            );
            if (!repaired) {
                throw new Error(`Plan failed DAG validation and repair returned null: ${validation.errors.join("; ")}`);
            }
            plan = repaired;
            validation = validatePlanGraph(plan, config);
            if (!validation.valid) {
                throw new Error(`Plan still failed deterministic DAG validation: ${validation.errors.join("; ")}`);
            }
        }
        writeRunArtifact(runDir, "pbis.json", JSON.stringify(plan, null, 2) + "\n");

        // Phase 3: Independent Plan Review
        tracker.phase("Independent Review", "Running independent plan review against repo sources.");
        const maxReviewRounds = Math.max(1, Math.min(ctx.args.maxReviewRounds ?? 2, 3));
        let finalReview: ReviewVerdictOutput | null = null;
        let reviewRounds = 0;

        for (let round = 1; round <= maxReviewRounds; round++) {
            reviewRounds = round;
            const review = await ctx.agent<ReviewVerdictOutput>(
                buildPlanReviewerPrompt({ input, planPath, plan, round, lessons }),
                roleAgentOptions(config, "reviewer", {
                    agent: "code-reviewer",
                    label: `sf-plan:review:${round}`,
                    schema: REVIEW_VERDICT_SCHEMA,
                    timeoutSeconds: 1200,
                }),
            );
            if (!review) {
                throw new Error(`Plan reviewer returned no structured verdict on round ${round}.`);
            }
            finalReview = review;
            const reviewMd = renderPlanReviewMarkdown(round, review);
            writeRunArtifact(runDir, `plan-review-r${round}.md`, reviewMd);
            tracker.log(`Plan review round ${round}: ${review.verdict} (${review.findings.filter((f) => f.severity === "blocking").length} blocking).`);

            if (review.verdict === "GO" || round >= maxReviewRounds) {
                break;
            }

            const revised = await ctx.agent<PlanOutput>(
                buildPlannerPrompt({
                    input,
                    planPath,
                    config,
                    lessons,
                    extraPrompt: ctx.args.prompt,
                    feedbackTitle: `Resolve Independent Plan Review Findings (Round ${round})`,
                    feedbackBody: reviewMd,
                }),
                roleAgentOptions(config, "planner", {
                    agent: "general-purpose",
                    label: `sf-plan:revise:${round}`,
                    schema: PLAN_OUTPUT_SCHEMA,
                    timeoutSeconds: 1200,
                }),
            );
            if (revised) {
                const reval = validatePlanGraph(revised, config);
                if (!reval.valid) {
                    throw new Error(`Revised plan failed DAG validation: ${reval.errors.join("; ")}`);
                }
                plan = revised;
                validation = reval;
                writeRunArtifact(runDir, "pbis.json", JSON.stringify(plan, null, 2) + "\n");
            }
        }

        const reviewVerdict = finalReview?.verdict ?? "REVISE";
        const repoList = [...new Set(plan.pbis.map((p) => p.repository))].join(",");
        tracker.update({ repo: repoList || null });

        const planMetrics = {
            reviewRounds,
            verdict: reviewVerdict,
            pbiCount: plan.pbis.length,
            ...(lineageRunIds.length > 0 ? { lineageRunIds } : {}),
        };
        if (reviewVerdict !== "GO") {
            const summary = `Plan stopped after ${reviewRounds} review round(s) with verdict REVISE. Draft saved to ${planPath} and ${pbisJsonPath}.`;
            tracker.update({ status: "completed", summary, metrics: planMetrics });
            return {
                status: "review-revise",
                runId: ctx.runId,
                featureId: input.featureId,
                title: input.title,
                planPath,
                pbisJsonPath,
                pbis: plan.pbis,
                createdPbis: [],
                reviewVerdict,
                reviewRounds,
                warnings: validation.warnings,
                artifactDir: runDir,
                summary,
            };
        }

        const backlogMode: BacklogMode = ctx.args.backlogMode ?? "pause";
        if (backlogMode === "local-only" || !input.featureId) {
            const reason = !input.featureId && backlogMode !== "local-only"
                ? " (no featureId provided to attach ADO child PBIs)"
                : "";
            const summary = `Plan passed review (GO, ${plan.pbis.length} PBIs)${reason}. Saved to ${planPath} and ${pbisJsonPath}.`;
            tracker.update({ status: "completed", summary, metrics: planMetrics });
            return {
                status: "local-ready",
                runId: ctx.runId,
                featureId: input.featureId,
                title: input.title,
                planPath,
                pbisJsonPath,
                pbis: plan.pbis,
                createdPbis: [],
                reviewVerdict,
                reviewRounds,
                warnings: validation.warnings,
                artifactDir: runDir,
                summary,
            };
        }

        // Phase 4: Apply ADO Backlog (pause by default for human approval!)
        tracker.phase("Apply ADO Backlog", `Creating ${plan.pbis.length} child PBI(s) under AB#${input.featureId}.`);
        if (backlogMode === "pause") {
            tracker.update({
                status: "paused",
                summary: `Plan passed review (GO, ${plan.pbis.length} PBIs). Inspect ${pbisJsonPath} and resume run ${ctx.runId} to create ADO child PBIs under AB#${input.featureId}.`,
            });
            pausedForHuman = true;
            await ctx.pause("approve-backlog");
            pausedForHuman = false;
            tracker.update({ status: "running" });
        }

        // Create each PBI, dependency link, and summary note in its own journaled ctx.step so a
        // partial failure mid-creation replays cleanly without creating duplicate ADO work items.
        const ordered = topoSortPbis(plan.pbis);
        const localToAdo = new Map<string, number>();
        const createdPbis: Array<{ localId: string; adoId: number; title: string; url: string }> = [];

        for (const pbi of ordered) {
            const entry = await ctx.step<{ localId: string; adoId: number; title: string; url: string }>(
                `create-ado-pbi-${pbi.localId}`,
                async () => {
                    const { descriptionHtml, acceptanceCriteriaHtml } = formatPbiHtml(pbi, input.designSource);
                    const tags = ["software-factory", `repo:${pbi.repository}`];
                    if (pbi.isPremortem) tags.push("premortem");

                    const created: CreatedPbiResult = await createChildPbiFn(
                        config,
                        {
                            parentFeatureId: input.featureId!,
                            title: pbi.title,
                            descriptionHtml,
                            acceptanceCriteriaHtml,
                            areaPath: input.areaPath || undefined,
                            iterationPath: input.iterationPath || undefined,
                            tags,
                        },
                        deps.runner,
                    );
                    return {
                        localId: pbi.localId,
                        adoId: created.id,
                        title: created.title,
                        url: created.url,
                    };
                },
            );
            localToAdo.set(pbi.localId, entry.adoId);
            createdPbis.push(entry);
        }

        // Wire predecessor dependencies in ADO (one journaled step per edge)
        for (const pbi of ordered) {
            const dependentAdoId = localToAdo.get(pbi.localId);
            if (!dependentAdoId) continue;
            for (const dep of pbi.dependsOn) {
                const prereqAdoId = localToAdo.get(dep.id);
                if (prereqAdoId) {
                    await ctx.step(`wire-ado-dep-${pbi.localId}-${dep.id}`, async () => {
                        await addWorkItemDependencyFn(config, dependentAdoId, prereqAdoId, deps.runner);
                        return true;
                    });
                }
            }
        }

        // Post clean human-readable summary comment on parent Feature
        await ctx.step("note-feature-backlog", async () => {
            const listText = createdPbis.map((r) => `${r.localId}: #${r.adoId} (${r.title})`).join("; ");
            await postFeatureStatusNoteFn(
                config,
                input.featureId!,
                {
                    comment: `Software Factory v2 created ${createdPbis.length} child PBI(s): ${listText}`,
                    addTag: "software-factory",
                },
                deps.runner,
            );
            return true;
        });

        const summary = `Created ${createdPbis.length} ADO child PBI(s) under AB#${input.featureId}: ${createdPbis.map((p) => `#${p.adoId}`).join(", ")}.`;
        tracker.update({ status: "completed", summary, metrics: planMetrics });

        return {
            status: "backlog-created",
            runId: ctx.runId,
            featureId: input.featureId,
            title: input.title,
            planPath,
            pbisJsonPath,
            pbis: plan.pbis,
            createdPbis,
            reviewVerdict,
            reviewRounds,
            warnings: validation.warnings,
            artifactDir: runDir,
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
        if (ownsStore) store?.close();
    }
}
