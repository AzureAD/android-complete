// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import {
    loadConfig,
    resolveRepoConfig,
    resolveRepoRoot,
    type RepoConfig,
    type SfConfig,
} from "../core/config.ts";
import { runCommand, runOrThrow, type ExecRunner } from "../core/exec.ts";
import { derivePrLifecycle } from "../core/pr-lifecycle.ts";
import { fetchPrSnapshot, isLikelyBotAuthor, parsePrUrl, resolvePrReviewThread, type PrSnapshot } from "../core/providers.ts";
import { RunStore } from "../core/store.ts";
import { runLocalVerification } from "../core/verify.ts";
import { commitSnapshot, ensurePrWorktree, inspectDiff } from "../core/worktree.ts";
import {
    BUILD_SUMMARY_SCHEMA,
    ensureRunDir,
    OBSERVER_VERDICT_SCHEMA,
    roleAgentOptions,
    RunawayGuard,
    RunTracker,
    sleepAbortable,
    writeRunArtifact,
    type BuildSummaryOutput,
    type ObserverVerdictOutput,
    type WorkflowCtx,
} from "./helpers.ts";

export interface SfWatchArgs {
    prUrl: string;
    featureId?: number | string;
    pbiId?: number | string;
    repository?: string;
    maxIterations?: number;
    waitForCi?: boolean;
    pollIntervalSeconds?: number;
    maxCiWaitMinutes?: number;
    pushRepairs?: boolean;
    resolveThreads?: boolean;
    verifyTasks?: string[];
    skipLocalVerify?: boolean;
    allowPipelineEdits?: boolean;
}

export interface SfWatchResult {
    verdict: "ready" | "waiting-for-ci" | "needs-owner-decision" | "repaired-local" | "max-iterations";
    runId: string;
    prUrl: string;
    repository: string | null;
    headSha: string;
    iterations: number;
    repairsApplied: number;
    threadsResolved?: number;
    artifactDir: string;
    summary: string;
}

export interface SfWatchDeps {
    config?: SfConfig;
    store?: RunStore | null;
    runner?: ExecRunner;
    fetchPrSnapshotFn?: typeof fetchPrSnapshot;
    resolvePrReviewThreadFn?: typeof resolvePrReviewThread;
    ensurePrWorktreeFn?: typeof ensurePrWorktree;
    inspectDiffFn?: typeof inspectDiff;
    commitSnapshotFn?: typeof commitSnapshot;
    runLocalVerificationFn?: typeof runLocalVerification;
    sleepFn?: (ms: number, signal?: AbortSignal) => Promise<void>;
}

export const SF_WATCH_META = Object.freeze({
    name: "sf-watch",
    description:
        "Observe ANY GitHub, GHE, or Azure DevOps pull request (Factory-created or manual), " +
        "repair actionable CI failures or review comments inside an isolated git worktree, " +
        "and hand off cleanly when ready for human merge.",
    phases: [
        { title: "Fetch Snapshot" },
        { title: "Wait for CI" },
        { title: "Classify" },
        { title: "Repair & Verify" },
        { title: "Push & Re-check" },
    ],
    argsSchema: {
        type: "object",
        required: ["prUrl"],
        properties: {
            prUrl: { type: "string", description: "Full GitHub, GHE, or Azure DevOps PR URL." },
            featureId: { type: ["integer", "string"], description: "Optional ADO Feature ID to associate with this watch run." },
            pbiId: { type: ["integer", "string"], description: "Optional ADO PBI ID to associate with this watch run." },
            repository: { type: "string", description: "Optional repository alias if not auto-matched from the URL." },
            maxIterations: { type: "integer", description: "Maximum observe/repair iterations (default: 6, max: 10). CI-wait polls do not consume repair iterations." },
            waitForCi: { type: "boolean", description: "Wait deterministically (0 AI credits) when CI build checks are still in progress (default: true)." },
            pollIntervalSeconds: { type: "integer", description: "Seconds to wait between CI polls when waitForCi is true (default: 180)." },
            maxCiWaitMinutes: { type: "integer", description: "Maximum total minutes to wait for in-progress CI builds before returning waiting-for-ci (default: 60, max: 120)." },
            pushRepairs: { type: "boolean", description: "Push verified repair commits to the PR branch (default: true)." },
            resolveThreads: { type: "boolean", description: "Reply with the repair commit SHA and resolve addressed inline review threads after push (default: true)." },
            verifyTasks: { type: "array", items: { type: "string" }, description: "Optional local Gradle verification tasks." },
            skipLocalVerify: { type: "boolean", description: "Skip local Gradle verification after repair." },
            allowPipelineEdits: { type: "boolean", description: "Allow editing CI/lint configs (default: false)." },
        },
    },
    limits: {
        maxConcurrentSubagents: 1,
        maxTotalSubagents: 16,
        timeoutSeconds: 7200,
    },
});

function buildObserverPrompt(snapshot: PrSnapshot, iteration: number): string {
    const checksText = snapshot.checks.length > 0
        ? snapshot.checks
            .map((c) => {
                const parts = [
                    `- ${c.name}: status=${c.status} conclusion=${c.conclusion}` +
                    (c.buildResult ? ` buildResult=${c.buildResult}` : "") +
                    (c.buildId ? ` buildId=${c.buildId}` : "") +
                    (c.url ? ` (${c.url})` : ""),
                ];
                if (c.failedJobs && c.failedJobs.length > 0) {
                    parts.push(`  failedJobs: ${c.failedJobs.join(", ")}`);
                }
                if (c.diagnosticExcerpt) {
                    parts.push(`  diagnostics:\n    ${c.diagnosticExcerpt.split("\n").join("\n    ")}`);
                }
                return parts.join("\n");
            })
            .join("\n")
        : "(no checks reported yet)";
    const threadsText = snapshot.unresolvedThreads.length > 0
        ? snapshot.unresolvedThreads
            .map((t) => {
                const kind = (t.isBot ?? isLikelyBotAuthor(t.author)) ? "BOT" : "HUMAN";
                return `- [${kind}] [threadId=${t.id}] ${t.author} on ${t.filePath ?? "PR"}${t.line ? `:${t.line}` : ""}: ${t.body}`;
            })
            .join("\n")
        : "(none)";

    return [
        `Classify pull request snapshot (iteration ${iteration}) in a SINGLE turn directly from the DATA below.`,
        "Do NOT run broad repo searches. Return structured JSON with `verdict`, `repairKind`, `summary`, and `findings`.",
        "For every finding derived from an inline review thread, copy its exact `threadId` from `[threadId=...]` below into `findings[].threadId` (use empty string `\"\"` for CI or non-thread findings).",
        "",
        "Verdict rules:",
        "- `ready`: all checks passing, no merge conflicts, zero unresolved actionable review threads.",
        "- `repair`: concrete tactical fix needed in PR code (compile/test/detekt/lint/coverage failure caused by PR code, actionable `[BOT]` or `[HUMAN]` tactical code/test/bug/concurrency/lint review comment, or merge conflict). Never assign edits to `.pipelines/**`, `.github/workflows/**`, or `detekt*.yml`.",
        "- `waiting-for-ci`: checks are still queued/in-progress and there are no actionable failures or unresolved actionable review threads yet.",
        "- `needs-owner-decision`: a `[HUMAN]` reviewer asks a question, raises an architectural/design/product scope concern, or requests a trade-off decision (NEVER guess or edit code for design questions — include a concise suggested reply for the PR owner in `summary`); OR the PR is closed/merged; OR human approval/policy is the only blocker; OR CI failed solely due to non-PR infra/base-branch issues (for example `Base branch coverage report` failing on a stale target branch or intermittent ADO `TestManagement` REST timeouts with zero PR code errors).",
        "",
        `PR: ${snapshot.parsed.url}`,
        `Title: ${snapshot.title}`,
        `State: ${snapshot.state} (draft=${snapshot.isDraft})`,
        `Branch: ${snapshot.headBranch} -> ${snapshot.baseBranch} (head SHA: ${snapshot.headSha})`,
        `Mergeable: ${snapshot.mergeable}`,
        "",
        "## CI Checks / Policies",
        checksText,
        "",
        "## Unresolved Review Threads",
        threadsText,
    ].join("\n");
}

const NON_BUILD_POLICY_RE =
    /^(required reviewers|minimum number of reviewers|comment requirements|require a merge strategy|proof of presence|status|ai pr review)$/i;

/**
 * Returns true when at least one automated CI build check is still running/queued
 * and no automated CI build check has failed yet. Used to avoid repairing review comments
 * mid-build and triggering two back-to-back CI runs when CI also surfaces lint/test errors.
 */
export function hasInProgressBuildCheck(snapshot: PrSnapshot): boolean {
    let anyBuildRunning = false;
    for (const check of snapshot.checks) {
        const name = (check.name || "").trim();
        if (!name || NON_BUILD_POLICY_RE.test(name)) continue;
        const st = (check.status || "").toLowerCase();
        const conc = (check.conclusion || "").toLowerCase();
        if (conc === "failure" || conc === "failed" || conc === "rejected" || conc === "cancelled" || conc === "timed_out") {
            return false;
        }
        if (st === "running" || st === "in_progress" || st === "queued" || st === "pending" || conc === "running" || conc === "queued") {
            anyBuildRunning = true;
        }
    }
    return anyBuildRunning;
}

function buildRepairPrompt(params: {
    snapshot: PrSnapshot;
    repo: RepoConfig;
    worktreePath: string;
    classification: ObserverVerdictOutput;
    iteration: number;
    verifyFeedback?: string;
}): string {
    const findingsText = params.classification.findings
        .map((f) => `- [${f.source}] ${f.file || "general"}: ${f.issue} -> ${f.action}`)
        .join("\n");
    return [
        `Apply surgical PR repair (iteration ${params.iteration}) inside the isolated git worktree at:\n\`${params.worktreePath}\``,
        "",
        "## Rules",
        `- ONLY edit files inside \`${params.worktreePath}\`. Never touch the primary repo checkout.`,
        "- Fix the underlying source/test code. NEVER modify `.pipelines/**`, `azure-pipelines/**`, `.github/workflows/**`, `detekt*.yml`, `checkstyle*.xml`, or `local.properties`.",
        "- Keep methods and classes within Detekt/Checkstyle limits (e.g., extract small private helpers rather than growing existing methods past 60 lines).",
        "- Do NOT run `git commit` or `git push` — the workflow verifies, commits, and pushes deterministically.",
        "",
        `PR: ${params.snapshot.parsed.url} (${params.snapshot.title})`,
        `Repair Kind: ${params.classification.repairKind}`,
        `Summary: ${params.classification.summary}`,
        "",
        "## Actionable Findings",
        findingsText || params.classification.summary,
        ...(params.verifyFeedback
            ? [
                "",
                "## Fix Local Verification Failures From Previous Repair Attempt",
                "Local Gradle/Detekt verification failed after your previous edit. Fix every error below without reverting valid PR repairs:",
                "```",
                params.verifyFeedback.slice(-6000),
                "```",
            ]
            : []),
        "",
        "Return the structured JSON build summary once edits are complete.",
    ].join("\n");
}

function matchRepoForPr(config: SfConfig, prUrl: string, explicitAlias?: string): RepoConfig | null {
    if (explicitAlias?.trim()) {
        return resolveRepoConfig(config, explicitAlias);
    }
    const parsed = parsePrUrl(prUrl);
    return (
        Object.values(config.repositories).find((r) => r.slug.toLowerCase() === parsed.slug.toLowerCase()) ??
        null
    );
}

export async function runSfWatch(ctx: WorkflowCtx<SfWatchArgs>, deps: SfWatchDeps = {}): Promise<SfWatchResult> {
    if (!ctx.args.prUrl?.trim()) {
        throw new Error("sf-watch requires `prUrl`.");
    }

    const config = deps.config ?? loadConfig();
    const ownsStore = deps.store === undefined;
    const store = ownsStore ? new RunStore(config.dbPath) : deps.store;
    const runDir = ensureRunDir(config, ctx.runId);
    const tracker = new RunTracker(ctx, "sf-watch", store, runDir);

    const fetchPrSnapshotFn = deps.fetchPrSnapshotFn ?? fetchPrSnapshot;
    const resolvePrReviewThreadFn = deps.resolvePrReviewThreadFn ?? resolvePrReviewThread;
    const ensurePrWorktreeFn = deps.ensurePrWorktreeFn ?? ensurePrWorktree;
    const inspectDiffFn = deps.inspectDiffFn ?? inspectDiff;
    const commitSnapshotFn = deps.commitSnapshotFn ?? commitSnapshot;
    const runLocalVerificationFn = deps.runLocalVerificationFn ?? runLocalVerification;
    const sleepFn = deps.sleepFn ?? sleepAbortable;
    const runner = deps.runner ?? runCommand;

    const parsed = parsePrUrl(ctx.args.prUrl);
    const repo = matchRepoForPr(config, parsed.url, ctx.args.repository);
    const maxIterations = Math.max(1, Math.min(ctx.args.maxIterations ?? 6, 10));
    const waitForCi = ctx.args.waitForCi ?? true;
    const pollDelayMs = Math.max(15, Math.min(ctx.args.pollIntervalSeconds ?? 180, 600)) * 1000;
    const maxCiWaitMs = Math.max(1, Math.min(ctx.args.maxCiWaitMinutes ?? 60, 120)) * 60_000;
    const pushRepairs = ctx.args.pushRepairs ?? true;
    const resolveThreads = ctx.args.resolveThreads ?? true;
    const guard = new RunawayGuard(1);

    let featureIdStr = ctx.args.featureId !== undefined && String(ctx.args.featureId).trim()
        ? String(ctx.args.featureId).trim()
        : null;
    let pbiIdStr = ctx.args.pbiId !== undefined && String(ctx.args.pbiId).trim()
        ? String(ctx.args.pbiId).trim()
        : null;

    // Auto-inherit featureId & pbiId from prior sf.sqlite runs/pr_lifecycle or sf/pbi-<id> branch name
    // so standalone `/sf-watch prUrl:...` runs attach cleanly to their owning Feature in the Dashboard.
    const inferFeatureLinkage = (headBranch?: string | null): void => {
        if (!pbiIdStr && headBranch) {
            const m = headBranch.match(/(?:^|\/)pbi-(\d+)\b/i);
            if (m) pbiIdStr = m[1];
        }
        if (!store || (featureIdStr && pbiIdStr)) return;
        try {
            const lc = store.getPrLifecycle(parsed.url);
            if (lc) {
                if (!featureIdStr && lc.featureId) featureIdStr = lc.featureId;
                if (!pbiIdStr && lc.pbiId) pbiIdStr = lc.pbiId;
            }
            if (!featureIdStr || !pbiIdStr) {
                const normPr = parsed.url.replace(/\/+$/, "").toLowerCase();
                const normBranch = (headBranch ?? "").trim().toLowerCase();
                const recent = store.listRuns({ limit: 80 });
                const match = recent.find((r) => {
                    if (r.id === ctx.runId) return false;
                    if (!r.featureId && !r.pbiId) return false;
                    if (r.prUrl && r.prUrl.replace(/\/+$/, "").toLowerCase() === normPr) return true;
                    if (normBranch && r.branch && r.branch.trim().toLowerCase() === normBranch) return true;
                    if (pbiIdStr && r.pbiId && r.pbiId.trim() === pbiIdStr) return true;
                    return false;
                });
                if (match) {
                    if (!featureIdStr && match.featureId) featureIdStr = match.featureId;
                    if (!pbiIdStr && match.pbiId) pbiIdStr = match.pbiId;
                }
            }
        } catch {
            // Best-effort linkage lookup.
        }
    };
    inferFeatureLinkage(null);

    tracker.update({
        prUrl: parsed.url,
        featureId: featureIdStr,
        pbiId: pbiIdStr,
        repo: repo?.alias ?? null,
    });

    const recordLifecycleState = (snap: PrSnapshot, markHandled: boolean) => {
        if (!store) return;
        try {
            const lc = derivePrLifecycle(snap);
            store.upsertPrLifecycle({
                prUrl: parsed.url,
                featureId: featureIdStr,
                pbiId: pbiIdStr,
                repo: repo?.alias ?? null,
                phase: lc.phase,
                fingerprint: lc.fingerprint,
                headSha: lc.headSha,
                summary: lc.summary,
                payload: lc as unknown as Record<string, unknown>,
            });
            if (markHandled) {
                store.markPrLifecycleHandled(parsed.url, lc.fingerprint);
            }
        } catch {
            // Never fail a healthy watch run on SQLite bookkeeping contention.
        }
    };

    let lastHeadSha = "";
    let iterations = 0;
    let repairsApplied = 0;
    let threadsResolved = 0;
    let pollSeq = 0;
    let ciWaitElapsedMs = 0;

    try {
        while (iterations < maxIterations) {
            pollSeq++;
            tracker.phase("Fetch Snapshot", `Fetching live PR snapshot (poll ${pollSeq}, iteration ${iterations + 1}/${maxIterations}).`);
            const snapshot = await ctx.step<PrSnapshot>(`snapshot-${pollSeq}`, async () =>
                fetchPrSnapshotFn(config, parsed.url, runner),
            );
            lastHeadSha = snapshot.headSha;
            inferFeatureLinkage(snapshot.headBranch);
            tracker.update({
                branch: snapshot.headBranch,
                ...(featureIdStr ? { featureId: featureIdStr } : {}),
                ...(pbiIdStr ? { pbiId: pbiIdStr } : {}),
            });

            // Deterministic zero-credit CI-wait short-circuit: while an automated CI build is still running
            // with no failures and no merge conflicts on an active PR, sleep without invoking `pr-observer`
            // and without consuming a repair iteration.
            const isClosedPr = /^(closed|merged|abandoned|completed)$/i.test(snapshot.state || "");
            const hasMergeConflict = /conflict/i.test(snapshot.mergeable || "");
            if (waitForCi && !isClosedPr && !hasMergeConflict && hasInProgressBuildCheck(snapshot)) {
                if (ciWaitElapsedMs >= maxCiWaitMs) {
                    const msg = `CI build checks are still running after waiting ${Math.round(ciWaitElapsedMs / 60_000)} min at ${snapshot.headSha.slice(0, 8)}.`;
                    tracker.update({ status: "completed", summary: msg });
                    return {
                        verdict: "waiting-for-ci",
                        runId: ctx.runId,
                        prUrl: parsed.url,
                        repository: repo?.alias ?? null,
                        headSha: lastHeadSha,
                        iterations,
                        repairsApplied,
                        threadsResolved,
                        artifactDir: runDir,
                        summary: msg,
                    };
                }
                tracker.phase(
                    "Wait for CI",
                    `CI build in progress at ${snapshot.headSha.slice(0, 8)}; waiting ${Math.round(pollDelayMs / 1000)}s (0 AI credits, ${Math.round(ciWaitElapsedMs / 60_000)}/${Math.round(maxCiWaitMs / 60_000)} min elapsed).`,
                );
                await ctx.step(`wait-ci-${pollSeq}`, async () => {
                    await sleepFn(pollDelayMs, ctx.signal);
                    return true;
                }, { volatile: true });
                ciWaitElapsedMs += pollDelayMs;
                continue;
            }

            const iter = ++iterations;
            tracker.phase("Classify", `Classifying PR #${parsed.prNumber} at ${snapshot.headSha.slice(0, 8)}.`);
            const classification = await ctx.agent<ObserverVerdictOutput>(
                buildObserverPrompt(snapshot, iter),
                roleAgentOptions(config, "observer", {
                    agent: "pr-observer",
                    label: `sf-watch:classify:${iter}:${snapshot.headSha.slice(0, 8)}`,
                    schema: OBSERVER_VERDICT_SCHEMA,
                    timeoutSeconds: 600,
                }),
            );
            if (!classification) {
                throw new Error(`pr-observer returned no structured output on iteration ${iter}.`);
            }

            writeRunArtifact(
                runDir,
                `watch-${iter}.md`,
                `# PR Watch Iteration ${iter}\n\n- **PR:** ${parsed.url}\n- **Head SHA:** \`${snapshot.headSha}\`\n- **Verdict:** \`${classification.verdict}\` (${classification.repairKind})\n\n${classification.summary}\n`,
            );
            tracker.log(`Iteration ${iter}: verdict=${classification.verdict} (${classification.repairKind}) — ${classification.summary}`);

            if (classification.verdict === "ready" || classification.verdict === "needs-owner-decision") {
                recordLifecycleState(snapshot, true);
                tracker.update({ status: "completed", summary: classification.summary, metrics: { verdict: classification.verdict, repairsApplied } });
                return {
                    verdict: classification.verdict,
                    runId: ctx.runId,
                    prUrl: parsed.url,
                    repository: repo?.alias ?? null,
                    headSha: lastHeadSha,
                    iterations,
                    repairsApplied,
                    threadsResolved,
                    artifactDir: runDir,
                    summary: classification.summary,
                };
            }

            if (classification.verdict === "waiting-for-ci") {
                if (!waitForCi || ciWaitElapsedMs >= maxCiWaitMs) {
                    tracker.update({ status: "completed", summary: classification.summary });
                    return {
                        verdict: "waiting-for-ci",
                        runId: ctx.runId,
                        prUrl: parsed.url,
                        repository: repo?.alias ?? null,
                        headSha: lastHeadSha,
                        iterations,
                        repairsApplied,
                        threadsResolved,
                        artifactDir: runDir,
                        summary: classification.summary,
                    };
                }
                // Do not burn a repair iteration when waiting on non-build CI checks (e.g. AI PR Review).
                iterations--;
                tracker.phase("Wait for CI", `CI still running; waiting ${Math.round(pollDelayMs / 1000)}s before re-checking.`);
                await ctx.step(`wait-${pollSeq}`, async () => {
                    await sleepFn(pollDelayMs, ctx.signal);
                    return true;
                }, { volatile: true });
                ciWaitElapsedMs += pollDelayMs;
                continue;
            }

            // If review comments arrived while an automated CI build is still running (and hasn't failed yet),
            // wait for CI to finish so review fixes and any CI lint/test failures land in one single commit.
            if (
                classification.repairKind === "review-comment" &&
                waitForCi &&
                ciWaitElapsedMs < maxCiWaitMs &&
                hasInProgressBuildCheck(snapshot)
            ) {
                iterations--;
                tracker.phase(
                    "Wait for CI",
                    `Actionable review comments found, but CI build is still in progress; waiting ${Math.round(pollDelayMs / 1000)}s so review and CI fixes land in one commit.`,
                );
                await ctx.step(`wait-ci-before-repair-${pollSeq}`, async () => {
                    await sleepFn(pollDelayMs, ctx.signal);
                    return true;
                }, { volatile: true });
                ciWaitElapsedMs += pollDelayMs;
                continue;
            }

            // classification.verdict === "repair"
            const guardCheck = guard.recordRepair(snapshot.headSha);
            if (!guardCheck.allowed) {
                const msg = `Halted by RunawayGuard: already attempted repair on commit ${snapshot.headSha.slice(0, 8)} without head advancing. Human review needed.`;
                tracker.update({ status: "completed", summary: msg });
                return {
                    verdict: "needs-owner-decision",
                    runId: ctx.runId,
                    prUrl: parsed.url,
                    repository: repo?.alias ?? null,
                    headSha: lastHeadSha,
                    iterations,
                    repairsApplied,
                    artifactDir: runDir,
                    summary: msg,
                };
            }

            if (!repo) {
                const msg = `PR requires repair (${classification.repairKind}), but no local repository checkout is configured for ${parsed.slug}. Pass \`repository\` to enable worktree repairs.`;
                tracker.update({ status: "completed", summary: msg });
                return {
                    verdict: "needs-owner-decision",
                    runId: ctx.runId,
                    prUrl: parsed.url,
                    repository: null,
                    headSha: lastHeadSha,
                    iterations,
                    repairsApplied,
                    artifactDir: runDir,
                    summary: msg,
                };
            }

            tracker.phase("Repair & Verify", `Checking out ${snapshot.headBranch} in isolated worktree.`);
            const worktree = await ctx.step(`worktree-${iter}`, async () =>
                ensurePrWorktreeFn({
                    repo,
                    repoRoot: resolveRepoRoot(config, repo),
                    worktreesDir: config.worktreesDir,
                    headBranch: snapshot.headBranch,
                    prNumber: parsed.prNumber,
                    runner,
                }),
            );
            tracker.update({ worktreePath: worktree.worktreePath });

            // Repair + deterministic local verify-fix loop (up to 2 attempts on code-error, matching sf-code)
            let repairOut: BuildSummaryOutput | null = null;
            let verifyCheck: {
                diff: Awaited<ReturnType<typeof inspectDiff>>;
                verification: { outcome: string; summary: string; diagnostics: string };
            } | null = null;

            for (let attempt = 0; attempt < 2; attempt++) {
                const verifyFeedback = attempt === 0 ? undefined : verifyCheck?.verification.diagnostics;
                repairOut = await ctx.agent<BuildSummaryOutput>(
                    buildRepairPrompt({
                        snapshot,
                        repo,
                        worktreePath: worktree.worktreePath,
                        classification,
                        iteration: iter,
                        verifyFeedback,
                    }),
                    roleAgentOptions(config, "builder", {
                        agent: "code-builder",
                        label: attempt === 0
                            ? `sf-watch:repair:${iter}:${snapshot.headSha.slice(0, 8)}`
                            : `sf-watch:repair-fix:${iter}:${attempt}:${snapshot.headSha.slice(0, 8)}`,
                        schema: BUILD_SUMMARY_SCHEMA,
                        timeoutSeconds: 1800,
                    }),
                );
                if (!repairOut || repairOut.status === "blocked") {
                    const msg = `Repair blocked on iteration ${iter}: ${repairOut?.blocker || "no output from code-builder"}`;
                    tracker.update({ status: "completed", summary: msg });
                    return {
                        verdict: "needs-owner-decision",
                        runId: ctx.runId,
                        prUrl: parsed.url,
                        repository: repo.alias,
                        headSha: lastHeadSha,
                        iterations,
                        repairsApplied,
                        artifactDir: runDir,
                        summary: msg,
                    };
                }

                verifyCheck = await ctx.step(`verify-repair-${iter}-${attempt}`, async () => {
                    const diff = await inspectDiffFn(worktree.worktreePath, worktree.baseSha, {
                        allowPipelineEdits: ctx.args.allowPipelineEdits,
                        runner,
                    });
                    const ver = ctx.args.skipLocalVerify
                        ? { outcome: "skipped" as const, summary: "Local verify skipped.", diagnostics: "" }
                        : await runLocalVerificationFn({
                            repo,
                            worktreePath: worktree.worktreePath,
                            tasks: ctx.args.verifyTasks,
                            changedFiles: diff.changedFiles,
                            signal: ctx.signal,
                            runner,
                        });
                    return { diff, verification: ver };
                });

                if (verifyCheck.diff.protectedViolations.length > 0) {
                    const msg = `Blocked repair push: protected CI/lint config files were modified (${verifyCheck.diff.protectedViolations.join(", ")}).`;
                    tracker.update({ status: "completed", summary: msg });
                    return {
                        verdict: "needs-owner-decision",
                        runId: ctx.runId,
                        prUrl: parsed.url,
                        repository: repo.alias,
                        headSha: lastHeadSha,
                        iterations,
                        repairsApplied,
                        artifactDir: runDir,
                        summary: msg,
                    };
                }

                if (verifyCheck.verification.outcome !== "code-error") {
                    break;
                }
                if (attempt === 0) {
                    tracker.log(`Repair verification hit code-error on iteration ${iter}; feeding diagnostics back to code-builder for retry.`);
                }
            }

            if (!repairOut || !verifyCheck || verifyCheck.verification.outcome === "code-error") {
                const diag = verifyCheck?.verification.diagnostics || "";
                const logPath = diag
                    ? writeRunArtifact(runDir, `verify-repair-${iter}.log`, diag)
                    : null;
                if (diag) {
                    writeRunArtifact(
                        runDir,
                        `watch-${iter}.md`,
                        `# PR Watch Iteration ${iter}\n\n- **PR:** ${parsed.url}\n- **Head SHA:** \`${snapshot.headSha}\`\n- **Verdict:** \`repair\` (${classification.repairKind})\n\n${classification.summary}\n\n## Local Verification Failure After Repair\n\`\`\`\n${diag.slice(-4000)}\n\`\`\`\n`,
                    );
                }
                const msg =
                    `Local verification failed after repair retry on iteration ${iter}; leaving worktree unpushed at ${worktree.worktreePath} for review.` +
                    (logPath ? ` Diagnostics saved to ${logPath}.` : "");
                tracker.update({ status: "completed", summary: msg });
                return {
                    verdict: "needs-owner-decision",
                    runId: ctx.runId,
                    prUrl: parsed.url,
                    repository: repo.alias,
                    headSha: lastHeadSha,
                    iterations,
                    repairsApplied,
                    artifactDir: runDir,
                    summary: msg,
                };
            }

            tracker.phase("Push & Re-check", "Committing verified repair in isolated worktree.");
            const commitRes = await ctx.step(`commit-repair-${iter}`, async () =>
                commitSnapshotFn(
                    worktree.worktreePath,
                    `PR repair (${classification.repairKind}): ${repairOut.summary.slice(0, 72)}`,
                    { allowPipelineEdits: ctx.args.allowPipelineEdits, runner },
                ),
            );

            if (!commitRes.committed) {
                const msg = `Repair produced no file changes on iteration ${iter}; escalating to PR owner.`;
                tracker.update({ status: "completed", summary: msg });
                return {
                    verdict: "needs-owner-decision",
                    runId: ctx.runId,
                    prUrl: parsed.url,
                    repository: repo.alias,
                    headSha: lastHeadSha,
                    iterations,
                    repairsApplied,
                    artifactDir: runDir,
                    summary: msg,
                };
            }

            repairsApplied++;
            lastHeadSha = commitRes.sha;

            if (!pushRepairs) {
                const msg = `Applied repair commit ${commitRes.sha.slice(0, 8)} locally in ${worktree.worktreePath} (pushRepairs=false).`;
                tracker.update({ status: "completed", summary: msg });
                return {
                    verdict: "repaired-local",
                    runId: ctx.runId,
                    prUrl: parsed.url,
                    repository: repo.alias,
                    headSha: lastHeadSha,
                    iterations,
                    repairsApplied,
                    artifactDir: runDir,
                    summary: msg,
                };
            }

            await ctx.step(`push-repair-${iter}`, async () => {
                await runOrThrow(
                    "git",
                    ["push", "origin", `HEAD:refs/heads/${snapshot.headBranch}`],
                    { cwd: worktree.worktreePath, timeoutMs: 120_000 },
                    runner,
                );
                return true;
            });
            tracker.log(`Pushed repair commit ${commitRes.sha.slice(0, 8)} to ${snapshot.headBranch}.`);

            // Reply with the repair commit SHA and mark addressed inline review threads fixed/resolved
            // so the next poll doesn't re-flag them and ADO `Comment requirements` passes.
            if (resolveThreads) {
                const validThreadIds = new Set(snapshot.unresolvedThreads.map((t) => t.id));
                const addressedThreadIds = [
                    ...new Set(
                        classification.findings
                            .map((f) => (f.threadId || "").trim())
                            .filter((id) => Boolean(id) && validThreadIds.has(id)),
                    ),
                ];
                if (addressedThreadIds.length > 0) {
                    const resolvedCount = await ctx.step<number>(`resolve-threads-${iter}`, async () => {
                        let count = 0;
                        const reply = `Addressed in commit \`${commitRes.sha.slice(0, 10)}\`: ${repairOut.summary}`;
                        for (const tid of addressedThreadIds) {
                            try {
                                const ok = await resolvePrReviewThreadFn(config, parsed, tid, reply, runner);
                                if (ok) count++;
                            } catch {
                                // Best-effort per thread; never fail a pushed repair over thread API hiccups.
                            }
                        }
                        return count;
                    });
                    threadsResolved += resolvedCount;
                    tracker.log(`Replied to and resolved ${resolvedCount}/${addressedThreadIds.length} review thread(s).`);
                }
            }
            // Reset CI wait budget for the newly pushed commit so fresh CI gets a full window.
            ciWaitElapsedMs = 0;
        }

        const msg = `Reached maxIterations (${maxIterations}) after ${repairsApplied} repair(s) on ${parsed.url}.`;
        tracker.update({ status: "completed", summary: msg });
        return {
            verdict: "max-iterations",
            runId: ctx.runId,
            prUrl: parsed.url,
            repository: repo?.alias ?? null,
            headSha: lastHeadSha,
            iterations,
            repairsApplied,
            threadsResolved,
            artifactDir: runDir,
            summary: msg,
        };
    } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        const isAbort = error instanceof Error && error.name === "AbortError";
        // sf-watch never calls ctx.pause(); any AbortError is a real timeout or user cancellation.
        tracker.update({ status: isAbort ? "cancelled" : "failed", error: message });
        throw error;
    } finally {
        if (ownsStore) store?.close();
    }
}
