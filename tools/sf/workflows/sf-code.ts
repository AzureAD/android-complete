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
    publishPr,
    type ExistingPrSummary,
    type PublishPrResult,
} from "../core/providers.ts";
import { RunStore } from "../core/store.ts";
import { runLocalVerification, type VerificationResult } from "../core/verify.ts";
import {
    commitSnapshot,
    ensureWorktree,
    inspectDiff,
    pinSubmoduleCommit,
    sanitizeSlug,
    type DiffReport,
    type WorktreeInfo,
} from "../core/worktree.ts";
import {
    BUILD_SUMMARY_SCHEMA,
    ensureRunDir,
    extractLineageRunIds,
    extractTitleFromMarkdown,
    loadAndroidAuthLessons,
    readTextIfExists,
    REVIEW_VERDICT_SCHEMA,
    roleAgentOptions,
    RunTracker,
    writeRunArtifact,
    type BuildSummaryOutput,
    type ReviewVerdictOutput,
    type WorkflowCtx,
} from "./helpers.ts";

export type PublishMode = "draft" | "ready" | "pause" | "local-only";

export interface SfCodeArgs {
    repository?: string;
    pbiId?: number | string;
    featureId?: number | string;
    specPath?: string;
    prompt?: string;
    branch?: string;
    baseBranch?: string;
    stackedOnPrUrl?: string;
    stackedOnPbiId?: number | string;
    stackPosition?: number;
    stackTotal?: number;
    submodulePinPath?: string;
    submodulePinSha?: string;
    submodulePinBranch?: string;
    submoduleUpstreamRepo?: string;
    verifyTasks?: string[];
    testFilter?: string;
    skipLocalVerify?: boolean;
    publishMode?: PublishMode;
    maxReviewRounds?: number;
    allowPipelineEdits?: boolean;
    useLessons?: boolean;
}

export interface ResolvedCodeTask {
    repository: string;
    title: string;
    specification: string;
    workItemId: number | null;
    featureId: number | null;
    assignedTo: string | null;
    branch: string;
    existingPrs: ExistingPrSummary[];
}

export interface SfCodeResult {
    status: "published" | "local-ready" | "review-revise" | "blocked";
    runId: string;
    repository: string;
    branch: string;
    worktreePath: string;
    headSha: string;
    changedFiles: string[];
    verification: VerificationResult;
    reviewVerdict: "GO" | "REVISE" | "skipped";
    reviewRounds: number;
    pr: PublishPrResult | null;
    artifactDir: string;
    warnings: string[];
    summary: string;
}

export interface SfCodeDeps {
    config?: SfConfig;
    store?: RunStore | null;
    runner?: ExecRunner;
    fetchWorkItemFn?: typeof fetchWorkItem;
    findExistingPrsFn?: typeof findExistingPrs;
    publishPrFn?: typeof publishPr;
    ensureWorktreeFn?: typeof ensureWorktree;
    pinSubmoduleCommitFn?: typeof pinSubmoduleCommit;
    inspectDiffFn?: typeof inspectDiff;
    commitSnapshotFn?: typeof commitSnapshot;
    runLocalVerificationFn?: typeof runLocalVerification;
}

export const SF_CODE_META = Object.freeze({
    name: "sf-code",
    description:
        "Implement a PBI, bug fix, or spec inside an isolated git worktree using native tools, " +
        "run deterministic local Gradle/detekt/test verification first, pass an independent code review, " +
        "and publish a Pull Request (or pause / stay local-only).",
    phases: [
        { title: "Resolve Task" },
        { title: "Prepare Worktree" },
        { title: "Build & Verify" },
        { title: "Independent Review" },
        { title: "Publish PR" },
    ],
    argsSchema: {
        type: "object",
        properties: {
            repository: {
                type: "string",
                description: "Target repository alias (common, msal, broker, adal, authenticator, android-complete).",
            },
            pbiId: {
                type: ["integer", "string"],
                description: "Optional ADO PBI work item ID to load title, description, and acceptance criteria.",
            },
            featureId: {
                type: ["integer", "string"],
                description: "Optional parent ADO Feature ID for run grouping.",
            },
            specPath: {
                type: "string",
                description: "Optional path to a Markdown specification or design file.",
            },
            prompt: {
                type: "string",
                description: "Direct task instructions or supplemental guidance.",
            },
            branch: {
                type: "string",
                description: "Optional git branch name for the isolated worktree.",
            },
            baseBranch: {
                type: "string",
                description: "Optional base branch to fork from and target (e.g., parent PR branch for stacked PRs; defaults to repo baseBranch).",
            },
            stackedOnPrUrl: {
                type: "string",
                description: "Optional parent PR URL when opening a stacked PR (adds a stack banner to the PR description).",
            },
            stackedOnPbiId: {
                type: ["integer", "string"],
                description: "Optional parent PBI ID for the stack banner.",
            },
            stackPosition: {
                type: "integer",
                description: "Optional 1-based position in the PR stack (e.g., 2).",
            },
            stackTotal: {
                type: "integer",
                description: "Optional total PR count in the stack (e.g., 3).",
            },
            submodulePinPath: {
                type: "string",
                description: "Optional submodule path to pin to an upstream PR commit (e.g., \"common\" for cross-repo broker/msal/adal stacking).",
            },
            submodulePinSha: {
                type: "string",
                description: "Optional upstream PR head commit SHA to pin the submodule to.",
            },
            submodulePinBranch: {
                type: "string",
                description: "Optional upstream PR branch name to fetch the submodule commit from.",
            },
            submoduleUpstreamRepo: {
                type: "string",
                description: "Optional upstream repository alias (e.g., \"common\").",
            },
            verifyTasks: {
                type: "array",
                items: { type: "string" },
                description: "Optional Gradle verification tasks overriding repo defaults.",
            },
            testFilter: {
                type: "string",
                description: "Optional Gradle --tests class/method filter.",
            },
            skipLocalVerify: {
                type: "boolean",
                description: "Skip local Gradle execution and defer verification to remote CI.",
            },
            publishMode: {
                type: "string",
                enum: ["draft", "ready", "pause", "local-only"],
                description: "How to handle PR publication after GO review (default: draft).",
            },
            maxReviewRounds: {
                type: "integer",
                description: "Maximum independent code review rounds (default: 2, max: 3).",
            },
            allowPipelineEdits: {
                type: "boolean",
                description: "Allow edits to CI pipeline or static-analysis config files (default: false).",
            },
            useLessons: {
                type: "boolean",
                description: "Include offline Android Auth lessons corpus in builder prompt (default: true).",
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

function inferRepoFromText(text: string): string | null {
    const lower = text.toLowerCase();
    if (/\bauthenticator\b|phonefactor|ecsflight|ad-mfa-phonefactor/.test(lower)) return "authenticator";
    if (/\bbroker\b|aadauthenticator|broker4j|brokerflight/.test(lower)) return "broker";
    if (/\bcommon4j\b|\bcommonflight\b|\bcommon\b/.test(lower)) return "common";
    if (/\bmsal\b/.test(lower)) return "msal";
    if (/\badal\b/.test(lower)) return "adal";
    return null;
}

function buildBuilderPrompt(params: {
    task: ResolvedCodeTask;
    repo: RepoConfig;
    worktreePath: string;
    lessons?: string;
    feedbackTitle?: string;
    feedbackBody?: string;
}): string {
    const guides = params.repo.skillGuides.map((g) => `- ${g}`).join("\n");
    const sections = [
        `Implement the task below directly inside the isolated git worktree at:\n\`${params.worktreePath}\``,
        "",
        "## Rules",
        `- ONLY edit files inside \`${params.worktreePath}\`. Never touch the primary workspace checkout outside this worktree.`,
        "- Use native file tools (`view`, `glob`, `grep`, `edit`, `create`, `apply_patch`).",
        "- Follow the Android Auth coding, flighting (default-off), Logger/non-PII, and tiered test standards in:",
        guides,
        "- Write new files in Kotlin with full repository license headers and LF line endings.",
        "- Do NOT edit `local.properties`, CI pipeline YAML (`.pipelines/**`, `azure-pipelines/**`, `.github/workflows/**`), or static-analysis configs (`detekt*.yml`, `checkstyle*.xml`) unless explicitly required by the task.",
        "- Do NOT run `git commit`, `git push`, or `gh pr create` — the workflow handles verification, commits, and PR creation deterministically.",
        "",
        `## Task: ${params.task.title}`,
        params.task.workItemId ? `ADO Work Item: AB#${params.task.workItemId}` : "",
        `Target Repository: ${params.repo.alias} (${params.repo.slug}, base branch: ${params.repo.baseBranch})`,
        "",
        "## Specification",
        params.task.specification,
    ];

    if (params.lessons) {
        sections.push("", "## Offline Android Auth Lessons", params.lessons);
    }

    if (params.feedbackTitle && params.feedbackBody) {
        sections.push("", `## ${params.feedbackTitle}`, params.feedbackBody);
    }

    sections.push(
        "",
        "When done editing files in the worktree, return the structured JSON summary.",
    );
    return sections.filter((line) => line !== undefined).join("\n");
}

function buildReviewerPrompt(params: {
    task: ResolvedCodeTask;
    repo: RepoConfig;
    worktreePath: string;
    diff: DiffReport;
    verification: VerificationResult;
    round: number;
    priorFindingsMarkdown?: string;
}): string {
    const lines = [
        `Perform an independent read-only code review (round ${params.round}) of the changes in worktree \`${params.worktreePath}\`.`,
        "Inspect the diff below and read surrounding files in the worktree if needed. Never modify files.",
        "",
        "Focus on real engineering defects: requirement/contract bugs, cross-repo/ABI compatibility, concurrency/lifecycle safety, default-off flight isolation, non-PII Logger usage, telemetry/sampler sync, and Tier 1/Tier 2 test quality.",
        "Do NOT fail review because local Gradle was deferred to CI or because connected emulator tests weren't run locally.",
        "Return `verdict: \"GO\"` when there are zero blocking findings; return `verdict: \"REVISE\"` only for concrete blocking defects.",
        "",
        `## Task: ${params.task.title}`,
        params.task.specification.slice(0, 8000),
        "",
        "## Deterministic Verification Status",
        `${params.verification.outcome}: ${params.verification.summary}`,
        params.verification.diagnostics ? `\nDiagnostics:\n${params.verification.diagnostics.slice(0, 2000)}` : "",
        "",
        "## Changed Files",
        params.diff.changedFiles.map((f) => `- ${f}`).join("\n") || "(none)",
        "",
        "## Diff Stat",
        params.diff.diffStat || "(empty)",
        "",
        "## Diff Patch",
        "```diff",
        params.diff.diffPatch,
        "```",
    ];
    if (params.priorFindingsMarkdown) {
        lines.push("", "## Prior Round Findings (verify resolution)", params.priorFindingsMarkdown);
    }
    return lines.join("\n");
}

function renderReviewMarkdown(round: number, review: ReviewVerdictOutput): string {
    const lines = [
        `# Independent Code Review (Round ${round})`,
        "",
        `**Verdict:** \`${review.verdict}\``,
        "",
        review.summary,
        "",
    ];
    if (review.findings.length > 0) {
        lines.push("## Findings");
        for (const f of review.findings) {
            lines.push(`- **[${f.severity.toUpperCase()}]** \`${f.file || "general"}\`: ${f.issue}`);
            if (f.suggestedFix) lines.push(`  - Suggested fix: ${f.suggestedFix}`);
        }
        lines.push("");
    }
    return lines.join("\n");
}

export async function runSfCode(ctx: WorkflowCtx<SfCodeArgs>, deps: SfCodeDeps = {}): Promise<SfCodeResult> {
    const config = deps.config ?? loadConfig();
    const ownsStore = deps.store === undefined;
    const store = ownsStore ? new RunStore(config.dbPath) : deps.store;
    const runDir = ensureRunDir(config, ctx.runId);
    const tracker = new RunTracker(ctx, "sf-code", store, runDir);

    const fetchWorkItemFn = deps.fetchWorkItemFn ?? fetchWorkItem;
    const findExistingPrsFn = deps.findExistingPrsFn ?? findExistingPrs;
    const publishPrFn = deps.publishPrFn ?? publishPr;
    const ensureWorktreeFn = deps.ensureWorktreeFn ?? ensureWorktree;
    const pinSubmoduleCommitFn = deps.pinSubmoduleCommitFn ?? pinSubmoduleCommit;
    const inspectDiffFn = deps.inspectDiffFn ?? inspectDiff;
    const commitSnapshotFn = deps.commitSnapshotFn ?? commitSnapshot;
    const runLocalVerificationFn = deps.runLocalVerificationFn ?? runLocalVerification;

    const warnings: string[] = [];
    const lessons = ctx.args.useLessons === false ? "" : loadAndroidAuthLessons(config.workspaceRoot);
    let pausedForHuman = false;

    try {
        // Phase 1: Resolve Task (journaled so replays never re-hit ADO)
        tracker.phase("Resolve Task", "Resolving task specification and target repository.");
        const task = await ctx.step<ResolvedCodeTask>("resolve-task", async () => {
            const pbiId = parseOptionalInt(ctx.args.pbiId);
            let featureId = parseOptionalInt(ctx.args.featureId);
            let title = "";
            let assignedTo: string | null = null;
            const specParts: string[] = [];

            if (pbiId) {
                const wi = await fetchWorkItemFn(config, pbiId, deps.runner);
                title = wi.title || `PBI ${pbiId}`;
                assignedTo = wi.assignedTo;
                if (!featureId && wi.parentId) featureId = wi.parentId;
                if (wi.description) specParts.push(`### ADO Description (AB#${pbiId})\n${wi.description}`);
                if (wi.acceptanceCriteria) specParts.push(`### Acceptance Criteria\n${wi.acceptanceCriteria}`);
            }

            if (ctx.args.specPath?.trim()) {
                const resolvedSpec = path.resolve(config.workspaceRoot, ctx.args.specPath.trim());
                const content = readTextIfExists(resolvedSpec);
                if (!content) {
                    throw new Error(`Specification file not found: ${resolvedSpec}`);
                }
                if (!title) title = extractTitleFromMarkdown(content, path.basename(resolvedSpec, path.extname(resolvedSpec)));
                specParts.push(`### Specification File (${ctx.args.specPath})\n${content}`);
            }

            if (ctx.args.prompt?.trim()) {
                if (!title) title = extractTitleFromMarkdown(ctx.args.prompt, ctx.args.prompt.trim().split(/\r?\n/)[0].slice(0, 80));
                specParts.push(`### Instructions\n${ctx.args.prompt.trim()}`);
            }
            if (!title) title = "Implementation Task";

            if (specParts.length === 0) {
                throw new Error("sf-code requires at least one of `pbiId`, `specPath`, or `prompt`.");
            }

            const combinedSpec = specParts.join("\n\n");
            const repoAlias = ctx.args.repository?.trim() || inferRepoFromText(`${title}\n${combinedSpec}`);
            if (!repoAlias) {
                throw new Error(
                    "Could not infer target repository. Pass `repository` (e.g., common, msal, broker, adal, authenticator).",
                );
            }
            const repo = resolveRepoConfig(config, repoAlias);

            const branch = ctx.args.branch?.trim() ||
                (pbiId
                    ? `sf/pbi-${pbiId}-${sanitizeSlug(title, 28)}`
                    : `sf/${sanitizeSlug(title, 36)}-${ctx.runId.slice(0, 6)}`);

            const existingPrs = await findExistingPrsFn(config, repo, { branch, workItemId: pbiId }, deps.runner);

            return {
                repository: repo.alias,
                title,
                specification: combinedSpec,
                workItemId: pbiId,
                featureId,
                assignedTo,
                branch,
                existingPrs,
            };
        });

        const lineageRunIds = extractLineageRunIds([ctx.args.specPath, ctx.args.prompt], ctx.runId);
        const repo = resolveRepoConfig(config, task.repository);
        tracker.update({
            featureId: task.featureId ? String(task.featureId) : null,
            pbiId: task.workItemId ? String(task.workItemId) : null,
            repo: repo.alias,
            branch: task.branch,
            ...(lineageRunIds.length > 0 ? { metrics: { lineageRunIds } } : {}),
        });

        if (task.existingPrs.length > 0) {
            const urls = task.existingPrs.map((p) => p.url).join(", ");
            warnings.push(`Existing open PR(s) already reference this work item or branch: ${urls}`);
            tracker.log(`Warning: ${warnings[warnings.length - 1]}`);
        }
        writeRunArtifact(runDir, "task.md", `# ${task.title}\n\n${task.specification}\n`);

        // Phase 2: Prepare Isolated Worktree (100% replay-safe)
        const targetBaseBranch = ctx.args.baseBranch?.trim() || repo.baseBranch;
        const isStackedPr = targetBaseBranch.toLowerCase() !== repo.baseBranch.toLowerCase();
        tracker.phase(
            "Prepare Worktree",
            `Preparing isolated worktree on branch ${task.branch}${isStackedPr ? ` (stacked on ${targetBaseBranch})` : ""}.`,
        );
        const worktree = await ctx.step<WorktreeInfo>("prepare-worktree", async () => {
            const repoRoot = resolveRepoRoot(config, repo);
            return ensureWorktreeFn({
                repo,
                repoRoot,
                worktreesDir: config.worktreesDir,
                branch: task.branch,
                baseBranch: targetBaseBranch,
                runner: deps.runner,
            });
        });
        tracker.update({ worktreePath: worktree.worktreePath });
        tracker.log(`Worktree ready at ${worktree.worktreePath} (base ${worktree.baseSha.slice(0, 8)}, reused=${worktree.reused}).`);

        // Optional cross-repo submodule pin (e.g., broker/msal/adal pinning `common` to an open common PR commit).
        const submodulePinPath = ctx.args.submodulePinPath?.trim() || "";
        const allowSubmodulePaths = submodulePinPath ? [submodulePinPath] : undefined;
        let pinnedSubmoduleSha = ctx.args.submodulePinSha?.trim() || "";
        if (submodulePinPath && (pinnedSubmoduleSha || ctx.args.submodulePinBranch?.trim())) {
            const pinRes = await ctx.step("pin-submodule", async () =>
                pinSubmoduleCommitFn({
                    repoRoot: worktree.repoRoot,
                    worktreePath: worktree.worktreePath,
                    submodulePath: submodulePinPath,
                    commitSha: pinnedSubmoduleSha || undefined,
                    branch: ctx.args.submodulePinBranch?.trim() || undefined,
                    runner: deps.runner,
                }),
            );
            pinnedSubmoduleSha = pinRes.pinnedSha;
            tracker.log(`Pinned submodule \`${submodulePinPath}\` to ${pinRes.pinnedSha.slice(0, 10)} (prev=${pinRes.previousSha?.slice(0, 10) ?? "none"}).`);
        }

        // Phase 3: Build & Deterministic Local Verification (up to 2 local verify-fix iterations)
        tracker.phase("Build & Verify", "Running code-builder inside isolated worktree.");
        let lastBuild: BuildSummaryOutput | null = null;
        let verification: VerificationResult = {
            outcome: "skipped",
            command: "",
            tasks: [],
            durationMs: 0,
            summary: "Local verification not run yet.",
            diagnostics: "",
        };

        const runVerifyAndCheck = async (stepKey: string): Promise<{ diff: DiffReport; verification: VerificationResult }> => {
            return ctx.step(stepKey, async () => {
                const diff = await inspectDiffFn(worktree.worktreePath, worktree.baseSha, {
                    allowPipelineEdits: ctx.args.allowPipelineEdits,
                    allowSubmodulePaths,
                    runner: deps.runner,
                });
                const ver = ctx.args.skipLocalVerify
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
                return { diff, verification: ver };
            });
        };

        for (let attempt = 0; attempt < 2; attempt++) {
            const feedbackTitle = attempt === 0 ? undefined : "Fix Local Verification Failures";
            const feedbackBody = attempt === 0 ? undefined : verification.diagnostics;

            const buildOut = await ctx.agent<BuildSummaryOutput>(
                buildBuilderPrompt({
                    task,
                    repo,
                    worktreePath: worktree.worktreePath,
                    lessons,
                    feedbackTitle,
                    feedbackBody,
                }),
                roleAgentOptions(config, "builder", {
                    agent: "code-builder",
                    label: attempt === 0 ? "sf-code:build" : `sf-code:fix-verify:${attempt}`,
                    schema: BUILD_SUMMARY_SCHEMA,
                    timeoutSeconds: 2400,
                }),
            );

            if (!buildOut) {
                throw new Error(`code-builder returned no structured output on attempt ${attempt + 1}.`);
            }
            lastBuild = buildOut;
            if (buildOut.status === "blocked") {
                tracker.update({ status: "failed", summary: buildOut.blocker || buildOut.summary, error: buildOut.blocker });
                return {
                    status: "blocked",
                    runId: ctx.runId,
                    repository: repo.alias,
                    branch: worktree.branch,
                    worktreePath: worktree.worktreePath,
                    headSha: worktree.baseSha,
                    changedFiles: [],
                    verification,
                    reviewVerdict: "skipped",
                    reviewRounds: 0,
                    pr: null,
                    artifactDir: runDir,
                    warnings,
                    summary: `Blocked: ${buildOut.blocker || buildOut.summary}`,
                };
            }

            const checked = await runVerifyAndCheck(`verify-build-${attempt}`);
            verification = checked.verification;
            tracker.log(`Build attempt ${attempt + 1}: ${checked.diff.changedFiles.length} files changed; ${verification.summary}`);

            if (checked.diff.protectedViolations.length > 0) {
                verification = {
                    ...verification,
                    outcome: "code-error",
                    diagnostics: `Protected CI/lint config files were modified and MUST be reverted: ${checked.diff.protectedViolations.join(", ")}\n${verification.diagnostics}`,
                };
            }
            if (verification.outcome !== "code-error") {
                break;
            }
        }

        // Durable Git snapshot commit inside worktree (makes resume across restarts 100% crash-safe)
        let currentCommit = await ctx.step("snapshot-build", async () =>
            commitSnapshotFn(worktree.worktreePath, `${task.title}`, {
                allowPipelineEdits: ctx.args.allowPipelineEdits,
                allowSubmodulePaths,
                runner: deps.runner,
            }),
        );

        // Phase 4: Independent Code Review Loop
        tracker.phase("Independent Review", "Running independent read-only code review.");
        const maxReviewRounds = Math.max(1, Math.min(ctx.args.maxReviewRounds ?? 2, 3));
        let finalReview: ReviewVerdictOutput | null = null;
        let reviewRounds = 0;
        let priorFindingsMd = "";

        for (let round = 1; round <= maxReviewRounds; round++) {
            reviewRounds = round;
            const diff = await ctx.step<DiffReport>(`diff-review-${round}`, async () =>
                inspectDiffFn(worktree.worktreePath, worktree.baseSha, {
                    allowPipelineEdits: ctx.args.allowPipelineEdits,
                    runner: deps.runner,
                }),
            );
            writeRunArtifact(runDir, `diff-r${round}.patch`, diff.diffPatch);

            const review = await ctx.agent<ReviewVerdictOutput>(
                buildReviewerPrompt({
                    task,
                    repo,
                    worktreePath: worktree.worktreePath,
                    diff,
                    verification,
                    round,
                    priorFindingsMarkdown: priorFindingsMd || undefined,
                }),
                roleAgentOptions(config, "reviewer", {
                    agent: "code-reviewer",
                    label: `sf-code:review:${round}`,
                    schema: REVIEW_VERDICT_SCHEMA,
                    timeoutSeconds: 1500,
                }),
            );
            if (!review) {
                throw new Error(`code-reviewer returned no structured output on round ${round}.`);
            }
            finalReview = review;
            const reviewMd = renderReviewMarkdown(round, review);
            writeRunArtifact(runDir, `review-r${round}.md`, reviewMd);
            tracker.log(`Review round ${round}: ${review.verdict} (${review.findings.filter((f) => f.severity === "blocking").length} blocking).`);

            if (review.verdict === "GO") {
                break;
            }
            if (round >= maxReviewRounds) {
                break;
            }

            // Address blocking findings in the isolated worktree, re-verify, and commit snapshot
            priorFindingsMd = reviewMd;
            const fixOut = await ctx.agent<BuildSummaryOutput>(
                buildBuilderPrompt({
                    task,
                    repo,
                    worktreePath: worktree.worktreePath,
                    lessons,
                    feedbackTitle: `Resolve Independent Code Review Findings (Round ${round})`,
                    feedbackBody: reviewMd,
                }),
                roleAgentOptions(config, "builder", {
                    agent: "code-builder",
                    label: `sf-code:fix-review:${round}`,
                    schema: BUILD_SUMMARY_SCHEMA,
                    timeoutSeconds: 1800,
                }),
            );
            if (fixOut) lastBuild = fixOut;

            const rechecked = await runVerifyAndCheck(`verify-review-fix-${round}`);
            verification = rechecked.verification;
            currentCommit = await ctx.step(`snapshot-review-fix-${round}`, async () =>
                commitSnapshotFn(worktree.worktreePath, `Address review round ${round} findings`, {
                    allowPipelineEdits: ctx.args.allowPipelineEdits,
                    allowSubmodulePaths,
                    runner: deps.runner,
                }),
            );
        }

        const finalDiff = await ctx.step<DiffReport>("diff-final", async () =>
            inspectDiffFn(worktree.worktreePath, worktree.baseSha, {
                allowPipelineEdits: ctx.args.allowPipelineEdits,
                allowSubmodulePaths,
                runner: deps.runner,
            }),
        );

        const reviewVerdict = finalReview?.verdict ?? "REVISE";
        const stackedParentPbiId = parseOptionalInt(ctx.args.stackedOnPbiId);
        const isCrossRepoSubmoduleStacked = Boolean(submodulePinPath && pinnedSubmoduleSha);
        const upstreamAlias = ctx.args.submoduleUpstreamRepo?.trim() || "common";
        const upstreamDefaultBase = (() => {
            try { return resolveRepoConfig(config, upstreamAlias).baseBranch; } catch { return "dev"; }
        })();
        const stackContext = isStackedPr || isCrossRepoSubmoduleStacked || ctx.args.stackedOnPrUrl?.trim()
            ? {
                parentPrUrl: ctx.args.stackedOnPrUrl?.trim() || `branch \`${targetBaseBranch}\``,
                parentPbiId: stackedParentPbiId,
                parentBranch: targetBaseBranch,
                repoDefaultBase: repo.baseBranch,
                position: ctx.args.stackPosition,
                total: ctx.args.stackTotal,
                submodulePin: isCrossRepoSubmoduleStacked
                    ? {
                        path: submodulePinPath,
                        commitSha: pinnedSubmoduleSha,
                        upstreamRepo: upstreamAlias,
                        upstreamDefaultBase,
                        upstreamBranch: ctx.args.submodulePinBranch?.trim() || undefined,
                    }
                    : null,
            }
            : null;
        const prBody = formatPrBody({
            summary: lastBuild?.summary || task.title,
            workItemId: task.workItemId,
            verificationSummary: verification.summary,
            reviewSummary: finalReview ? `${finalReview.verdict} (round ${reviewRounds}): ${finalReview.summary}` : "Not reviewed",
            testsAdded: lastBuild?.testsAdded,
            repo,
            adoOrgUrl: config.adoOrgUrl,
            adoProject: config.adoProject,
            stackContext,
        });
        writeRunArtifact(runDir, "pr-preview.md", `# ${task.title}\n\n${prBody}`);

        // Phase 5: Publish PR (gated on local verification + GO + publishMode)
        const codeMetrics = {
            reviewRounds,
            verdict: reviewVerdict,
            verifyOutcome: verification.outcome,
            changedFilesCount: finalDiff.changedFiles.length,
            ...(lineageRunIds.length > 0 ? { lineageRunIds } : {}),
        };
        const publishMode: PublishMode = ctx.args.publishMode ?? "draft";
        if (verification.outcome === "code-error") {
            const summary = `Blocked PR publication: local verification still has code/test/lint failures (${verification.summary}). Changes remain on branch ${worktree.branch} at ${worktree.worktreePath}.`;
            tracker.update({ status: "failed", summary, error: verification.diagnostics.slice(-1000) || verification.summary, metrics: codeMetrics });
            return {
                status: "blocked",
                runId: ctx.runId,
                repository: repo.alias,
                branch: worktree.branch,
                worktreePath: worktree.worktreePath,
                headSha: currentCommit.sha,
                changedFiles: finalDiff.changedFiles,
                verification,
                reviewVerdict,
                reviewRounds,
                pr: null,
                artifactDir: runDir,
                warnings,
                summary,
            };
        }
        if (reviewVerdict !== "GO") {
            const summary = `Stopped after ${reviewRounds} review round(s) with verdict REVISE. Changes remain on branch ${worktree.branch} at ${worktree.worktreePath}.`;
            tracker.update({ status: "completed", summary, metrics: codeMetrics });
            return {
                status: "review-revise",
                runId: ctx.runId,
                repository: repo.alias,
                branch: worktree.branch,
                worktreePath: worktree.worktreePath,
                headSha: currentCommit.sha,
                changedFiles: finalDiff.changedFiles,
                verification,
                reviewVerdict,
                reviewRounds,
                pr: null,
                artifactDir: runDir,
                warnings,
                summary,
            };
        }

        if (publishMode === "local-only") {
            const summary = `Review passed (GO). Left changes local on branch ${worktree.branch} at ${worktree.worktreePath}.`;
            tracker.update({ status: "completed", summary, metrics: codeMetrics });
            return {
                status: "local-ready",
                runId: ctx.runId,
                repository: repo.alias,
                branch: worktree.branch,
                worktreePath: worktree.worktreePath,
                headSha: currentCommit.sha,
                changedFiles: finalDiff.changedFiles,
                verification,
                reviewVerdict,
                reviewRounds,
                pr: null,
                artifactDir: runDir,
                warnings,
                summary,
            };
        }

        tracker.phase("Publish PR", `Publishing PR (mode: ${publishMode}).`);
        if (publishMode === "pause") {
            tracker.update({
                status: "paused",
                summary: `Review passed (GO). Ready to push ${worktree.branch} and open PR. Resume run ${ctx.runId} to publish.`,
            });
            pausedForHuman = true;
            await ctx.pause("approve-publish");
            pausedForHuman = false;
            tracker.update({ status: "running" });
        }

        const pr = await ctx.step<PublishPrResult>("publish-pr", async () =>
            publishPrFn(
                config,
                repo,
                {
                    worktreePath: worktree.worktreePath,
                    branch: worktree.branch,
                    targetBranch: targetBaseBranch,
                    title: task.title,
                    body: prBody,
                    draft: isCrossRepoSubmoduleStacked
                        ? true
                        : isStackedPr
                            ? publishMode !== "ready"
                            : publishMode === "draft",
                    workItemId: task.workItemId,
                },
                deps.runner,
            ),
        );

        const summary = `${pr.created ? "Opened" : "Updated"} PR ${pr.url} (${finalDiff.changedFiles.length} files, review GO in ${reviewRounds} round(s)).`;
        tracker.update({ status: "completed", prUrl: pr.url, summary, metrics: codeMetrics });

        return {
            status: "published",
            runId: ctx.runId,
            repository: repo.alias,
            branch: worktree.branch,
            worktreePath: worktree.worktreePath,
            headSha: pr.headSha,
            changedFiles: finalDiff.changedFiles,
            verification,
            reviewVerdict,
            reviewRounds,
            pr,
            artifactDir: runDir,
            warnings,
            summary,
        };
    } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        // Only preserve "paused" when we deliberately entered ctx.pause(); genuine timeouts/aborts mark cancelled.
        if (!pausedForHuman) {
            const isAbort = error instanceof Error && error.name === "AbortError";
            tracker.update({ status: isAbort ? "cancelled" : "failed", error: message });
        }
        throw error;
    } finally {
        if (ownsStore) store?.close();
    }
}
