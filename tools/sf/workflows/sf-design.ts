// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { copyFileSync, existsSync, mkdirSync, readFileSync } from "node:fs";
import path from "node:path";
import {
    loadConfig,
    resolveRepoConfig,
    resolveRepoRoot,
    type SfConfig,
} from "../core/config.ts";
import type { ExecRunner } from "../core/exec.ts";
import {
    fetchWorkItem,
    postFeatureStatusNote,
    publishPr,
    type PublishPrResult,
} from "../core/providers.ts";
import { RunStore } from "../core/store.ts";
import { commitSnapshot, ensureWorktree, sanitizeSlug } from "../core/worktree.ts";
import {
    DESIGN_META_SCHEMA,
    ensureRunDir,
    extractTitleFromMarkdown,
    loadAndroidAuthLessons,
    readTextIfExists,
    REVIEW_VERDICT_SCHEMA,
    roleAgentOptions,
    RunTracker,
    writeRunArtifact,
    type DesignMetaOutput,
    type ReviewVerdictOutput,
    type WorkflowCtx,
} from "./helpers.ts";

export type DesignPublishMode = "draft" | "pr" | "pause" | "local-only";

export interface SfDesignArgs {
    featureId?: number | string;
    requirementsPath?: string;
    prompt?: string;
    repositories?: string[];
    designDirName?: string;
    publishMode?: DesignPublishMode;
    maxReviewRounds?: number;
    useLessons?: boolean;
}

export interface ResolvedDesignInput {
    featureId: number | null;
    title: string;
    requirements: string;
    targetRepos: string[];
    designDirName: string;
}

export interface SfDesignResult {
    status: "published" | "local-ready" | "review-revise";
    runId: string;
    featureId: number | null;
    title: string;
    targetRepos: string[];
    designPath: string;
    briefPath: string;
    evidencePath: string;
    reviewVerdict: "GO" | "REVISE";
    reviewRounds: number;
    pr: PublishPrResult | null;
    artifactDir: string;
    openDecisions: Array<{ question: string; recommendation: string }>;
    summary: string;
}

export interface SfDesignDeps {
    config?: SfConfig;
    store?: RunStore | null;
    runner?: ExecRunner;
    fetchWorkItemFn?: typeof fetchWorkItem;
    postFeatureStatusNoteFn?: typeof postFeatureStatusNote;
    publishPrFn?: typeof publishPr;
    ensureWorktreeFn?: typeof ensureWorktree;
    commitSnapshotFn?: typeof commitSnapshot;
}

export const SF_DESIGN_META = Object.freeze({
    name: "sf-design",
    description:
        "Research Android Auth repositories, author plain-Markdown design.md and review-brief.md on disk, " +
        "pass an independent read-only review (with surgical in-place revisions), and optionally open " +
        "an AuthLibrariesApiReview PR linked on the ADO Feature.",
    phases: [
        { title: "Resolve Requirements" },
        { title: "Research Codebase" },
        { title: "Author Design" },
        { title: "Independent Review" },
        { title: "Publish Design PR" },
    ],
    argsSchema: {
        type: "object",
        properties: {
            featureId: {
                type: ["integer", "string"],
                description: "Optional ADO Feature work item ID to load requirements and link the design PR.",
            },
            requirementsPath: {
                type: "string",
                description: "Optional path to a Markdown requirements document.",
            },
            prompt: {
                type: "string",
                description: "Direct requirements text or supplemental design guidance.",
            },
            repositories: {
                type: "array",
                items: { type: "string" },
                description: "Optional target repository aliases (e.g., [\"authenticator\"] or [\"common\", \"broker\"]).",
            },
            designDirName: {
                type: "string",
                description: "Optional folder name inside AuthLibrariesApiReview (default: \"[Android] <Title>\").",
            },
            publishMode: {
                type: "string",
                enum: ["draft", "pr", "pause", "local-only"],
                description: "How to publish to AuthLibrariesApiReview after GO review (default: draft).",
            },
            maxReviewRounds: {
                type: "integer",
                description: "Maximum independent design review rounds (default: 2, max: 3).",
            },
            useLessons: {
                type: "boolean",
                description: "Include offline Android Auth lessons corpus for grounding (default: true).",
            },
        },
    },
    limits: {
        maxConcurrentSubagents: 1,
        maxTotalSubagents: 10,
        timeoutSeconds: 7200,
    },
});

function parseOptionalInt(value: number | string | undefined): number | null {
    if (value === undefined || value === null || value === "") return null;
    const n = typeof value === "number" ? value : Number(String(value).trim());
    return Number.isSafeInteger(n) && n > 0 ? n : null;
}

function sanitizeDesignFolderName(title: string): string {
    const cleaned = title
        .replace(/^\[Android\]\s*/i, "")
        .replace(/[<>:"/\\|?*]+/g, " ")
        .replace(/\s+/g, " ")
        .trim()
        .slice(0, 64);
    return `[Android] ${cleaned || "Feature Design"}`;
}

function buildResearchPrompt(input: ResolvedDesignInput, config: SfConfig, lessons: string): string {
    const repoList = Object.values(config.repositories)
        .filter((r) => r.alias !== "android-complete")
        .map((r) => `- \`${r.alias}\` (${r.localPath}, base \`${r.baseBranch}\`)`)
        .join("\n");

    return [
        "You are performing read-only codebase research for an Android Auth engineering design.",
        "Inspect the relevant local repository checkouts using native read/search tools (`view`, `glob`, `grep`).",
        "Cite exact `repo:path:lines` references for every existing class, caller, IPC/contract boundary, feature flag framework, telemetry span/attribute, and test infrastructure.",
        "Do NOT edit files or run Gradle builds. Return clean, well-structured Markdown directly (no JSON wrapper).",
        "",
        `## Feature: ${input.title}`,
        input.featureId ? `ADO Feature: AB#${input.featureId}` : "",
        input.targetRepos.length > 0 ? `Hinted target repos: ${input.targetRepos.join(", ")}` : "",
        "",
        "## Workspace Repositories",
        repoList,
        "",
        "## Requirements",
        input.requirements,
        lessons ? `\n## Engineering Lessons to Verify\n${lessons}` : "",
    ].filter(Boolean).join("\n");
}

function buildAuthorPrompt(params: {
    input: ResolvedDesignInput;
    designPath: string;
    briefPath: string;
    evidencePath: string;
    lessons: string;
    revisionRound?: number;
    reviewMarkdown?: string;
}): string {
    const isRevision = Boolean(params.revisionRound && params.reviewMarkdown);
    const lines = [
        isRevision
            ? `Revise the engineering design and review brief to resolve every blocking finding from Independent Review round ${params.revisionRound}.`
            : "Author a complete, grounded, implementation-ready engineering design document and a concise paired human review brief.",
        "",
        "## File Output Rules (Plain Markdown on Disk)",
        `- Detailed design path: \`${params.designPath}\``,
        `- Human review brief (~1-2 pages) path: \`${params.briefPath}\``,
        `- Research evidence path (read directly): \`${params.evidencePath}\``,
        isRevision
            ? "- Use native `edit` to apply **surgical in-place updates** to `design.md` and `review-brief.md` so all passing sections remain intact."
            : "- Use native `create` to write BOTH `design.md` and `review-brief.md` directly as plain Markdown files.",
        "- Do NOT embed Markdown inside your JSON reply. Return ONLY the small structured metadata JSON matching the schema.",
        "",
        "## Required Design Standards",
        "- Read and follow `.github/skills/design-author/references/design-standards.md`.",
        "- Include concrete alternatives, compatibility/ABI analysis, error/edge cases, default-off feature flag contract (Boolean `false` defaults, zero off-path side effects), telemetry/KQL plan, Accessibility design (or justified non-UI N/A), Tier 1/Tier 2/Tier 3 test strategy, and a design-time Pre-mortem brief (`Pre-mortem artifact: Pending implementation completion and PBI dispatch`).",
        "- Strictly source-only: never run Gradle builds during design.",
        "",
        `## Feature: ${params.input.title}`,
        params.input.featureId ? `ADO Feature: AB#${params.input.featureId}` : "",
        "",
        "## Requirements",
        params.input.requirements,
    ];

    if (params.lessons) {
        lines.push("", "## Offline Android Auth Lessons", params.lessons);
    }
    if (isRevision && params.reviewMarkdown) {
        lines.push("", `## Independent Review Round ${params.revisionRound} Findings`, params.reviewMarkdown);
    }
    return lines.filter((l) => l !== undefined).join("\n");
}

function buildDesignReviewerPrompt(params: {
    input: ResolvedDesignInput;
    designPath: string;
    briefPath: string;
    evidencePath: string;
    round: number;
    lessons: string;
}): string {
    return [
        `Perform a fresh, independent principal-level read-only design review (round ${params.round}).`,
        `Read \`${params.designPath}\`, \`${params.briefPath}\`, and \`${params.evidencePath}\` directly using native \`view\`, and independently verify critical claims against the local repository source files.`,
        "Never edit any files. Return ONLY the compact structured verdict JSON (`GO` or `REVISE` + concrete `findings`).",
        "",
        "Focus on real engineering defects: requirements coverage, cross-repo/IPC/ABI compatibility, concurrency/lifecycle races, default-off flight isolation, non-PII Logger/telemetry contracts, accessibility, tiered testing, and consistency between `design.md` and `review-brief.md`.",
        "Do NOT nitpick heading names or demand local Gradle builds during design.",
        "",
        `## Feature: ${params.input.title}`,
        params.input.requirements.slice(0, 6000),
        params.lessons ? `\n## Engineering Invariants to Check\n${params.lessons}` : "",
    ].filter(Boolean).join("\n");
}

function renderDesignReviewMarkdown(round: number, review: ReviewVerdictOutput): string {
    const lines = [
        `# Independent Design Review (Round ${round})`,
        "",
        `**Verdict:** \`${review.verdict}\``,
        "",
        review.summary,
        "",
    ];
    if (review.findings.length > 0) {
        lines.push("## Findings");
        for (const f of review.findings) {
            lines.push(`- **[${f.severity.toUpperCase()}]** \`${f.file || "design"}\`: ${f.issue}`);
            if (f.suggestedFix) lines.push(`  - Suggested fix: ${f.suggestedFix}`);
        }
        lines.push("");
    }
    return lines.join("\n");
}

export async function runSfDesign(ctx: WorkflowCtx<SfDesignArgs>, deps: SfDesignDeps = {}): Promise<SfDesignResult> {
    const config = deps.config ?? loadConfig();
    const ownsStore = deps.store === undefined;
    const store = ownsStore ? new RunStore(config.dbPath) : deps.store;
    const runDir = ensureRunDir(config, ctx.runId);
    const tracker = new RunTracker(ctx, "sf-design", store, runDir);

    const fetchWorkItemFn = deps.fetchWorkItemFn ?? fetchWorkItem;
    const postFeatureStatusNoteFn = deps.postFeatureStatusNoteFn ?? postFeatureStatusNote;
    const publishPrFn = deps.publishPrFn ?? publishPr;
    const ensureWorktreeFn = deps.ensureWorktreeFn ?? ensureWorktree;
    const commitSnapshotFn = deps.commitSnapshotFn ?? commitSnapshot;

    const evidencePath = path.join(runDir, "evidence.md");
    const designPath = path.join(runDir, "design.md");
    const briefPath = path.join(runDir, "review-brief.md");
    const lessons = ctx.args.useLessons === false ? "" : loadAndroidAuthLessons(config.workspaceRoot);
    let pausedForHuman = false;

    try {
        // Phase 1: Resolve Requirements
        tracker.phase("Resolve Requirements", "Loading requirements from ADO Feature / file / prompt.");
        const input = await ctx.step<ResolvedDesignInput>("resolve-requirements", async () => {
            const featureId = parseOptionalInt(ctx.args.featureId);
            let title = "";
            const parts: string[] = [];

            if (featureId) {
                const wi = await fetchWorkItemFn(config, featureId, deps.runner);
                title = wi.title || `Feature ${featureId}`;
                if (wi.description) parts.push(`### ADO Feature Description (AB#${featureId})\n${wi.description}`);
                if (wi.acceptanceCriteria) parts.push(`### Acceptance Criteria\n${wi.acceptanceCriteria}`);
            }

            if (ctx.args.requirementsPath?.trim()) {
                const resolved = path.resolve(config.workspaceRoot, ctx.args.requirementsPath.trim());
                const text = readTextIfExists(resolved);
                if (!text) throw new Error(`Requirements file not found: ${resolved}`);
                if (!title) title = extractTitleFromMarkdown(text, path.basename(resolved, path.extname(resolved)));
                parts.push(`### Requirements Document (${ctx.args.requirementsPath})\n${text}`);
            }

            if (ctx.args.prompt?.trim()) {
                if (!title) title = extractTitleFromMarkdown(ctx.args.prompt, ctx.args.prompt.trim().split(/\r?\n/)[0].slice(0, 80));
                parts.push(`### Additional Guidance\n${ctx.args.prompt.trim()}`);
            }
            if (!title) title = "Feature Design";

            if (parts.length === 0) {
                throw new Error("sf-design requires at least one of `featureId`, `requirementsPath`, or `prompt`.");
            }

            const targetRepos = (ctx.args.repositories ?? []).map((r) => resolveRepoConfig(config, r).alias);
            const designDirName = ctx.args.designDirName?.trim() || sanitizeDesignFolderName(title);

            return {
                featureId,
                title,
                requirements: parts.join("\n\n"),
                targetRepos,
                designDirName,
            };
        });

        tracker.update({
            featureId: input.featureId ? String(input.featureId) : null,
            repo: input.targetRepos.join(",") || null,
        });
        writeRunArtifact(runDir, "requirements.md", `# ${input.title}\n\n${input.requirements}\n`);

        // Phase 2: Research Codebase (plain Markdown output, zero JSON wrapping)
        tracker.phase("Research Codebase", "Gathering source-verified repository evidence.");
        const evidenceMd = await ctx.agent<string>(
            buildResearchPrompt(input, config, lessons),
            roleAgentOptions(config, "designer", {
                agent: "codebase-researcher",
                label: "sf-design:research",
                timeoutSeconds: 1500,
            }),
        );
        if (!evidenceMd || !evidenceMd.trim()) {
            throw new Error("codebase-researcher returned empty evidence.");
        }
        await ctx.step("save-evidence", () => {
            writeRunArtifact(runDir, "evidence.md", evidenceMd);
            return evidencePath;
        });

        // Phase 3: Author Design (plain Markdown files on disk + tiny native-schema metadata)
        tracker.phase("Author Design", "Authoring design.md and review-brief.md on disk.");
        let meta = await ctx.agent<DesignMetaOutput>(
            buildAuthorPrompt({ input, designPath, briefPath, evidencePath, lessons }),
            roleAgentOptions(config, "designer", {
                agent: "general-purpose",
                label: "sf-design:author",
                schema: DESIGN_META_SCHEMA,
                timeoutSeconds: 1800,
            }),
        );
        if (!meta) {
            throw new Error("Design author returned no structured metadata.");
        }

        // Verify plain Markdown files were actually written to disk (never silently store raw JSON).
        const filesReady = await ctx.step("verify-design-files", () => ({
            hasDesign: existsSync(designPath) && readFileSync(designPath, "utf8").trim().length > 100,
            hasBrief: existsSync(briefPath) && readFileSync(briefPath, "utf8").trim().length > 40,
        }));
        if (!filesReady.hasDesign || !filesReady.hasBrief) {
            const repaired = await ctx.agent<DesignMetaOutput>(
                `Ensure BOTH plain Markdown files exist and are complete on disk right now:\n` +
                `- \`${designPath}\` (currently ${filesReady.hasDesign ? "present" : "MISSING"})\n` +
                `- \`${briefPath}\` (currently ${filesReady.hasBrief ? "present" : "MISSING"})\n` +
                `Use \`create\` to write the missing file(s) from \`${evidencePath}\`, then return the structured metadata JSON.`,
                roleAgentOptions(config, "designer", {
                    agent: "general-purpose",
                    label: "sf-design:author-files-fix",
                    schema: DESIGN_META_SCHEMA,
                    timeoutSeconds: 900,
                }),
            );
            if (repaired) meta = repaired;
        }
        writeRunArtifact(runDir, "design-meta.json", JSON.stringify(meta, null, 2) + "\n");

        // Phase 4: Independent Design Review (surgical in-place revision on REVISE)
        tracker.phase("Independent Review", "Running independent principal-level design review.");
        const maxReviewRounds = Math.max(1, Math.min(ctx.args.maxReviewRounds ?? 2, 3));
        let finalReview: ReviewVerdictOutput | null = null;
        let reviewRounds = 0;

        for (let round = 1; round <= maxReviewRounds; round++) {
            reviewRounds = round;
            const review = await ctx.agent<ReviewVerdictOutput>(
                buildDesignReviewerPrompt({ input, designPath, briefPath, evidencePath, round, lessons }),
                roleAgentOptions(config, "reviewer", {
                    agent: "code-reviewer",
                    label: `sf-design:review:${round}`,
                    schema: REVIEW_VERDICT_SCHEMA,
                    timeoutSeconds: 1500,
                }),
            );
            if (!review) {
                throw new Error(`Design reviewer returned no structured verdict on round ${round}.`);
            }
            finalReview = review;
            const reviewMd = renderDesignReviewMarkdown(round, review);
            writeRunArtifact(runDir, `review-r${round}.md`, reviewMd);
            tracker.log(`Design review round ${round}: ${review.verdict} (${review.findings.filter((f) => f.severity === "blocking").length} blocking).`);

            if (review.verdict === "GO" || round >= maxReviewRounds) {
                break;
            }

            // Surgical in-place edit to design.md and review-brief.md
            const revised = await ctx.agent<DesignMetaOutput>(
                buildAuthorPrompt({
                    input,
                    designPath,
                    briefPath,
                    evidencePath,
                    lessons,
                    revisionRound: round,
                    reviewMarkdown: reviewMd,
                }),
                roleAgentOptions(config, "designer", {
                    agent: "general-purpose",
                    label: `sf-design:revise:${round}`,
                    schema: DESIGN_META_SCHEMA,
                    timeoutSeconds: 1500,
                }),
            );
            if (revised) {
                meta = revised;
                writeRunArtifact(runDir, "design-meta.json", JSON.stringify(meta, null, 2) + "\n");
            }
        }

        const reviewVerdict = finalReview?.verdict ?? "REVISE";
        const targetRepos = meta.targetRepos.length > 0
            ? meta.targetRepos.map((r) => r.alias)
            : input.targetRepos;

        const designMetrics = { reviewRounds, verdict: reviewVerdict };
        if (reviewVerdict !== "GO") {
            const summary = `Design stopped after ${reviewRounds} review round(s) with verdict REVISE. Draft files saved at ${runDir}.`;
            tracker.update({ status: "completed", summary, metrics: designMetrics });
            return {
                status: "review-revise",
                runId: ctx.runId,
                featureId: input.featureId,
                title: meta.title || input.title,
                targetRepos,
                designPath,
                briefPath,
                evidencePath,
                reviewVerdict,
                reviewRounds,
                pr: null,
                artifactDir: runDir,
                openDecisions: meta.openDecisions,
                summary,
            };
        }

        const publishMode: DesignPublishMode = ctx.args.publishMode ?? "draft";
        if (publishMode === "local-only") {
            const summary = `Design passed review (GO in ${reviewRounds} round(s)). Files ready at ${designPath} and ${briefPath}.`;
            tracker.update({ status: "completed", summary, metrics: designMetrics });
            return {
                status: "local-ready",
                runId: ctx.runId,
                featureId: input.featureId,
                title: meta.title || input.title,
                targetRepos,
                designPath,
                briefPath,
                evidencePath,
                reviewVerdict,
                reviewRounds,
                pr: null,
                artifactDir: runDir,
                openDecisions: meta.openDecisions,
                summary,
            };
        }

        // Phase 5: Publish Design PR in AuthLibrariesApiReview (design-docs/)
        tracker.phase("Publish Design PR", `Publishing design PR to AuthLibrariesApiReview (${publishMode}).`);
        if (publishMode === "pause") {
            tracker.update({
                status: "paused",
                summary: `Design passed review (GO). Inspect ${designPath} and ${briefPath}, then resume run ${ctx.runId} to open the AuthLibrariesApiReview PR.`,
            });
            pausedForHuman = true;
            await ctx.pause("approve-design-pr");
            pausedForHuman = false;
            tracker.update({ status: "running" });
        }

        const designDocsRepo = resolveRepoConfig(config, "design-docs");
        const branch = input.featureId
            ? `sf/design-${input.featureId}-${sanitizeSlug(input.title, 28)}`
            : `sf/design-${sanitizeSlug(input.title, 34)}-${ctx.runId.slice(0, 6)}`;

        const pr = await ctx.step<PublishPrResult>("publish-design-pr", async () => {
            const wt = await ensureWorktreeFn({
                repo: designDocsRepo,
                repoRoot: resolveRepoRoot(config, designDocsRepo),
                worktreesDir: config.worktreesDir,
                branch,
                runner: deps.runner,
            });
            const targetFolder = path.join(wt.worktreePath, input.designDirName);
            mkdirSync(targetFolder, { recursive: true });
            copyFileSync(designPath, path.join(targetFolder, "design.md"));
            if (existsSync(briefPath)) {
                copyFileSync(briefPath, path.join(targetFolder, "human-design-review-brief.md"));
            }
            await commitSnapshotFn(wt.worktreePath, `Add design: ${meta.title || input.title}`, {
                runner: deps.runner,
            });
            const prBody = [
                input.featureId ? `Related ADO Feature: #${input.featureId}` : "",
                "",
                "## Summary",
                meta.summary,
                "",
                "## Independent Design Review",
                `${reviewVerdict} (round ${reviewRounds}): ${finalReview?.summary ?? ""}`,
                "",
                `Files: \`${input.designDirName}/design.md\`, \`${input.designDirName}/human-design-review-brief.md\``,
            ].filter((l) => l !== undefined).join("\n");

            return publishPrFn(
                config,
                designDocsRepo,
                {
                    worktreePath: wt.worktreePath,
                    branch: wt.branch,
                    title: `[Design] ${meta.title || input.title}`,
                    body: prBody,
                    draft: publishMode === "draft",
                    workItemId: input.featureId,
                },
                deps.runner,
            );
        });

        // Native zero-lock teammate handoff: link Design PR & tag on ADO Feature (no JSON blob!)
        if (input.featureId) {
            await ctx.step("note-feature-design-pr", async () => {
                await postFeatureStatusNoteFn(
                    config,
                    input.featureId!,
                    {
                        comment: `Software Factory v2 opened Design PR: ${pr.url} (folder: ${input.designDirName}, review: GO in ${reviewRounds} round(s)).`,
                        addTag: "software-factory",
                        hyperlinkUrl: pr.url,
                    },
                    deps.runner,
                );
                return true;
            });
        }

        const summary = `Published Design PR ${pr.url} (${input.designDirName}, review GO in ${reviewRounds} round(s)).`;
        tracker.update({ status: "completed", branch, prUrl: pr.url, summary, metrics: designMetrics });

        return {
            status: "published",
            runId: ctx.runId,
            featureId: input.featureId,
            title: meta.title || input.title,
            targetRepos,
            designPath,
            briefPath,
            evidencePath,
            reviewVerdict,
            reviewRounds,
            pr,
            artifactDir: runDir,
            openDecisions: meta.openDecisions,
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
