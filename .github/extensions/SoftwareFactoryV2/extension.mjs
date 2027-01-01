// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import path from "node:path";
import { pathToFileURL } from "node:url";

const sdkModule = process.env.COPILOT_SDK_PATH
    ? pathToFileURL(path.join(process.env.COPILOT_SDK_PATH, "extension.js")).href
    : "@github/copilot-sdk/extension";
const { defineWorkflow, joinSession } = await import(sdkModule);

if (Number(process.versions.node.split(".")[0]) < 24) {
    await joinSession({
        tools: [{
            name: "sf_status",
            description: "Report why Software Factory v2 could not load in this runtime.",
            skipPermission: true,
            handler: () => JSON.stringify({
                ready: false,
                error: "Software Factory v2 requires Node.js 24+ (native TypeScript and node:sqlite).",
            }),
        }],
    });
} else {
    const { loadConfig } = await import("../../../tools/sf/core/config.ts");
    const { inspectFeatureLive } = await import("../../../tools/sf/core/feature-state.ts");
    const { evaluateFeaturePulse } = await import("../../../tools/sf/core/pr-lifecycle.ts");
    const { executeRestackPr, executeSubmoduleSync } = await import("../../../tools/sf/core/pr-stack.ts");
    const { RunStore } = await import("../../../tools/sf/core/store.ts");
    const { readWorkflowRunTerminalState } = await import("../../../tools/sf/dashboard/transcripts.ts");
    const { SF_DESIGN_META, runSfDesign } = await import("../../../tools/sf/workflows/sf-design.ts");
    const { SF_PLAN_META, runSfPlan } = await import("../../../tools/sf/workflows/sf-plan.ts");
    const { SF_CODE_META, runSfCode } = await import("../../../tools/sf/workflows/sf-code.ts");
    const { SF_WATCH_META, runSfWatch } = await import("../../../tools/sf/workflows/sf-watch.ts");
    const { SF_RETIRE_META, runSfRetire } = await import("../../../tools/sf/workflows/sf-retire.ts");

    let session;
    const getConfig = () => loadConfig(process.env.SF_WORKSPACE || process.cwd());

    const sfDesignWorkflow = defineWorkflow({
        meta: SF_DESIGN_META,
        run: async (ctx) => runSfDesign(ctx, { config: getConfig() }),
    });

    const sfPlanWorkflow = defineWorkflow({
        meta: SF_PLAN_META,
        run: async (ctx) => runSfPlan(ctx, { config: getConfig() }),
    });

    const sfCodeWorkflow = defineWorkflow({
        meta: SF_CODE_META,
        run: async (ctx) => runSfCode(ctx, { config: getConfig() }),
    });

    const sfWatchWorkflow = defineWorkflow({
        meta: SF_WATCH_META,
        run: async (ctx) => runSfWatch(ctx, { config: getConfig() }),
    });

    const sfRetireWorkflow = defineWorkflow({
        meta: SF_RETIRE_META,
        run: async (ctx) => runSfRetire(ctx, { config: getConfig() }),
    });

    const commands = [
        {
            name: "sf",
            description: "Inspect live ADO Feature state, build stacked PRs (`/sf <id> stack`), restack (`/sf <id> restack`), or run full-lifecycle Autopilot (`/sf <id> autopilot [--stack]`).",
            handler: async (context) => {
                await session.send({
                    prompt:
                        `The user invoked /sf with arguments:\n${context.args || "(none)"}\n\n` +
                        "Determine intent from the arguments:\n" +
                        "1. **`autopilot off`** / stop autopilot: clear this session's automation via `save_session_automation({ clear: true })` and confirm.\n" +
                        "2. **`restack`** (e.g., `/sf 3774178 restack`): call `sf_feature_pulse({ featureId })`, inspect `stackPlan.restackCandidates` (calling `sf_restack_pr`) AND `stackPlan.submoduleSyncCandidates` (calling `sf_sync_submodule` for any `needs-submodule-bump-to-default` PRs).\n" +
                        "3. **`stack`** (e.g., `/sf 3774178 stack`): call `sf_feature_pulse({ featureId, stackMode: true })` to enable stacked-PR mode for this feature. Launch `sf-code` for the next `stackPlan.stackReadyPbis` item passing `baseBranch`, `stackedOnPrUrl`, `stackedOnPbiId`, `stackPosition`, `stackTotal`, `publishMode: \"draft\"`, and (for cross-repo `common` -> `broker`/`msal`/`adal` submodule stacks) `submodulePinPath`, `submodulePinSha`, `submodulePinBranch`, `submoduleUpstreamRepo`. Offer to turn on `/sf <featureId> autopilot --stack` so subsequent layers, post-merge restacking, and post-merge `common/dev` submodule bumps happen automatically.\n" +
                        "4. **`autopilot`** (e.g., `/sf 3774178 autopilot` or `/sf 3774178 autopilot --stack`): call `sf_feature_pulse({ featureId, ...(stackRequested ? { stackMode: true } : {}) })`, then attach a native Copilot App session automation via `save_session_automation` " +
                        "(default `interval: \"cron\"`, `cron_expression: \"*/20 8-19 * * 1-5\"` unless the user specified another cadence) whose durable prompt instructs each wake to:\n" +
                        "   - Call `sf_feature_pulse({ featureId })`.\n" +
                        "   - If `recommendedAction.kind === \"noop\"`: reply in one short line and stop.\n" +
                        "   - If `recommendedAction.kind === \"restack-pr\"`: call `sf_restack_pr({ prUrl, repository, oldBaseBranch, newBaseBranch, markReady: true })` to rebase onto the default base branch, verify locally, push, retarget, and auto-mark Ready for review (if rebase hits conflicts, report the conflicting files or launch `sf-watch`).\n" +
                        "   - If `recommendedAction.kind === \"sync-submodule\"`: call `sf_sync_submodule({ prUrl, repository, submodulePath, upstreamRepo, upstreamTargetBranch: upstreamDefaultBase, upstreamPrUrl, markReady: true })` to bump the submodule to merged `origin/dev`, verify locally, push a forward commit, and auto-mark Ready. If `status === \"verify-failed\"` (API drift from upstream review), automatically launch `sf-watch` on `prUrl` so `code-builder` adapts the downstream call sites.\n" +
                        "   - If `recommendedAction.kind === \"run-watch\"`: run `sf-watch` via `run_dynamic_workflow` with `{ prUrl, featureId, pbiId, waitForCi: true }` (tactical human/bot comments are fixed & replied to; human design/scope questions escalate without guessing).\n" +
                        "   - If `recommendedAction.kind === \"notify-ready-to-merge\"`: highlight clearly that the PR is approved with green CI and ready for the user's manual merge (NEVER auto-merge).\n" +
                        "   - If `recommendedAction.kind === \"escalate-to-owner\"`: summarize the non-PR CI flake or human question and wait for the owner.\n" +
                        "   - If `recommendedAction.kind === \"start-next-pbi\"`: automatically launch `sf-code` via `run_dynamic_workflow` with `{ featureId, pbiId, repository, publishMode: \"draft\", ...(baseBranch ? { baseBranch, stackedOnPrUrl, stackedOnPbiId, stackPosition, stackTotal } : {}), ...(submodulePinPath ? { submodulePinPath, submodulePinSha, submodulePinBranch, submoduleUpstreamRepo } : {}) }` so the next unblocked (or stacked / submodule-pinned) PBI opens as a Draft PR.\n" +
                        "   - If `recommendedAction.kind === \"feature-complete\"`: report completion and clear the schedule via `save_session_automation({ clear: true })`.\n" +
                        "   Also act immediately on the initial pulse result right now if it is not `noop`!\n" +
                        "5. Otherwise: call `sf_feature` (and `sf_feature_pulse` / `sf_status` as needed) to inspect live external state across ADO, AuthLibrariesApiReview, and code PRs, summarize the derived stage, and recommend or launch the exact next native Dynamic Workflow (`sf-design`, `sf-plan`, `sf-code`, `sf-watch`, or `sf-retire`).",
                });
            },
        },
        {
            name: "sf-design",
            description: "Research Android Auth repos, author plain-Markdown design.md + review-brief.md, pass independent review, and publish an AuthLibrariesApiReview PR.",
            handler: async (context) => {
                await session.send({
                    prompt:
                        `The user invoked /sf-design with arguments:\n${context.args || "(none)"}\n\n` +
                        "Run the `sf-design` Dynamic Workflow via `run_dynamic_workflow` (name: \"sf-design\"). " +
                        "Pass structured `args` (`featureId`, `requirementsPath`, `prompt`, `repositories`, `designDirName`, `publishMode`, etc.). " +
                        "Do not invent workflow limit overrides unless the user requested a ceiling.",
                });
            },
        },
        {
            name: "sf-plan",
            description: "Decompose any engineering design (local file, AuthLibrariesApiReview PR, or ADO Feature) into vertical PBIs and gated ADO child work items.",
            handler: async (context) => {
                await session.send({
                    prompt:
                        `The user invoked /sf-plan with arguments:\n${context.args || "(none)"}\n\n` +
                        "Run the `sf-plan` Dynamic Workflow via `run_dynamic_workflow` (name: \"sf-plan\"). " +
                        "Pass structured `args` (`featureId`, `designPath`, `designPrUrl`, `prompt`, `backlogMode`, etc.). " +
                        "Do not invent workflow limit overrides unless the user requested a ceiling.",
                });
            },
        },
        {
            name: "sf-code",
            description: "Implement a PBI, bug fix, or spec in an isolated git worktree with local Gradle verification, independent review, and PR publication.",
            handler: async (context) => {
                await session.send({
                    prompt:
                        `The user invoked /sf-code with arguments:\n${context.args || "(none)"}\n\n` +
                        "Run the `sf-code` Dynamic Workflow via `run_dynamic_workflow` (name: \"sf-code\"). " +
                        "Pass structured `args` (`repository`, `pbiId`, `specPath`, `prompt`, `publishMode`, etc.) extracted from the request. " +
                        "Do not invent workflow limit overrides unless the user requested a ceiling.",
                });
            },
        },
        {
            name: "sf-watch",
            description: "Observe any GitHub, GHE, or ADO PR, repair actionable CI or review findings in an isolated worktree, and hand off when ready for human merge.",
            handler: async (context) => {
                await session.send({
                    prompt:
                        `The user invoked /sf-watch with arguments:\n${context.args || "(none)"}\n\n` +
                        "Run the `sf-watch` Dynamic Workflow via `run_dynamic_workflow` (name: \"sf-watch\", args: { prUrl: ... }). " +
                        "Never merge or approve a PR automatically.",
                });
            },
        },
        {
            name: "sf-retire",
            description: "Fast-path mechanical flight retirement: short retirement note, fail-closed exception guard, human note approval, worktree removal + review, and PR publication.",
            handler: async (context) => {
                await session.send({
                    prompt:
                        `The user invoked /sf-retire with arguments:\n${context.args || "(none)"}\n\n` +
                        "Run the `sf-retire` Dynamic Workflow via `run_dynamic_workflow` (name: \"sf-retire\"). " +
                        "Pass structured `args` (`flight`, `flights`, `repository`, `featureId`, `pbiId`, `prompt`, `publishMode`, `requireNoteApproval`, etc.). " +
                        "Do not invent workflow limit overrides unless the user requested a ceiling. Never auto-merge PRs or bypass the retirement-note approval pause.",
                });
            },
        },
        {
            name: "sf-dashboard",
            description: "Launch or show instructions for the lightweight Team Software Factory v2 Dashboard.",
            handler: async () => {
                await session.send({
                    prompt:
                        "The user invoked /sf-dashboard. " +
                        "Start the Software Factory v2 Team Dashboard (`node tools\\sf\\cli.ts dashboard --port 4318`) " +
                        "or report its running loopback URL (`http://127.0.0.1:4318`), and offer to open it in the browser canvas if helpful.",
                });
            },
        },
        {
            name: "sf-status",
            description: "Show recent Software Factory v2 workflow runs from the local SQLite run-index.",
            handler: async (context) => {
                const store = new RunStore(getConfig().dbPath);
                try {
                    const arg = context.args.trim();
                    if (arg) {
                        const run = store.getRun(arg);
                        if (!run) {
                            await session.log(`No sf run found with id "${arg}".`);
                            return;
                        }
                        const events = store.listEvents(arg, 30);
                        await session.log(JSON.stringify({ run, events }, null, 2));
                        return;
                    }
                    const runs = store.listRuns({ limit: 15 });
                    if (runs.length === 0) {
                        await session.log("No Software Factory v2 runs recorded yet.");
                        return;
                    }
                    const lines = runs.map(
                        (r) => `${r.id.slice(0, 8)}  ${r.workflow.padEnd(9)}  ${r.status.padEnd(9)}  ${(r.repo ?? "-").padEnd(14)}  ${r.phase}  ${r.prUrl ?? ""}`.trimEnd(),
                    );
                    await session.log(lines.join("\n"));
                } finally {
                    store.close();
                }
            },
        },
    ];

    session = await joinSession({
        tools: [
            {
                name: "sf_status",
                description: "Read recent Software Factory v2 runs (or details/events for a single runId) from the local SQLite run-index.",
                parameters: {
                    type: "object",
                    properties: {
                        runId: { type: "string", description: "Optional specific run ID to inspect with events." },
                        limit: { type: "integer", description: "Maximum runs to list when runId is omitted (default 20)." },
                    },
                    additionalProperties: false,
                },
                skipPermission: true,
                handler: (args = {}) => {
                    const cfg = getConfig();
                    const store = new RunStore(cfg.dbPath);
                    const reconcile = (r) => {
                        if (!r || r.status !== "running") return r;
                        const term = readWorkflowRunTerminalState(r.id, r.sessionId);
                        if (!term) return r;
                        try {
                            return store.upsertRun({
                                id: r.id,
                                workflow: r.workflow,
                                status: term.status,
                                ...(term.error ? { error: term.error } : {}),
                            });
                        } catch {
                            return { ...r, status: term.status, error: term.error ?? r.error };
                        }
                    };
                    try {
                        if (typeof args.runId === "string" && args.runId.trim()) {
                            const run = reconcile(store.getRun(args.runId.trim()));
                            return JSON.stringify({
                                ready: true,
                                run,
                                events: run ? store.listEvents(run.id, 50) : [],
                            });
                        }
                        const limit = typeof args.limit === "number" ? args.limit : 20;
                        return JSON.stringify({
                            ready: true,
                            workflows: [SF_DESIGN_META.name, SF_PLAN_META.name, SF_CODE_META.name, SF_WATCH_META.name, SF_RETIRE_META.name],
                            dbPath: cfg.dbPath,
                            runs: store.listRuns({ limit }).map(reconcile),
                        });
                    } finally {
                        store.close();
                    }
                },
            },
            {
                name: "sf_feature",
                description: "Derive live Software Factory v2 feature stage directly from ADO Feature, linked AuthLibrariesApiReview Design PR, child PBIs, and linked code PRs (zero local lock state).",
                parameters: {
                    type: "object",
                    required: ["featureId"],
                    properties: {
                        featureId: { type: "integer", description: "Numeric ADO Feature work item ID." },
                    },
                    additionalProperties: false,
                },
                skipPermission: true,
                handler: async (args) => {
                    const id = Number(args?.featureId);
                    if (!Number.isSafeInteger(id) || id <= 0) {
                        throw new Error("sf_feature requires a positive integer featureId.");
                    }
                    const state = await inspectFeatureLive(getConfig(), id);
                    return JSON.stringify(state, null, 2);
                },
            },
            {
                name: "sf_feature_pulse",
                description:
                    "Zero-credit deterministic full-lifecycle PR + PBI check for a Feature. Detects new human/bot PR comments, CI failures/flakes, reviewer approvals ready for merge, merged PRs, and newly unblocked next PBIs, returning one deterministic recommendedAction for `/sf <id> autopilot`.",
                parameters: {
                    type: "object",
                    required: ["featureId"],
                    properties: {
                        featureId: { type: "integer", description: "Numeric ADO Feature work item ID." },
                        stackMode: { type: "boolean", description: "Optional override to enable/disable stacked PR mode for this Feature (persisted in sf.sqlite)." },
                        markHandledPrUrl: { type: "string", description: "Optional PR URL whose current fingerprint should be marked handled before evaluating." },
                        markHandledFingerprint: { type: "string", description: "Optional fingerprint paired with markHandledPrUrl." },
                    },
                    additionalProperties: false,
                },
                skipPermission: true,
                handler: async (args) => {
                    const id = Number(args?.featureId);
                    if (!Number.isSafeInteger(id) || id <= 0) {
                        throw new Error("sf_feature_pulse requires a positive integer featureId.");
                    }
                    const cfg = getConfig();
                    const store = new RunStore(cfg.dbPath);
                    try {
                        if (typeof args?.markHandledPrUrl === "string" && args.markHandledPrUrl.trim()) {
                            store.markPrLifecycleHandled(
                                args.markHandledPrUrl.trim(),
                                typeof args?.markHandledFingerprint === "string" ? args.markHandledFingerprint : undefined,
                            );
                        }
                        const pulse = await evaluateFeaturePulse(cfg, store, id, {
                            stackMode: typeof args?.stackMode === "boolean" ? args.stackMode : undefined,
                        });
                        return JSON.stringify(pulse, null, 2);
                    } finally {
                        store.close();
                    }
                },
            },
            {
                name: "sf_restack_pr",
                description:
                    "Rebase a stacked child PR cleanly onto a new base branch (squash-merge-safe `git rebase --onto`), run local Gradle verification, push `--force-with-lease`, retarget the PR base branch on ADO/GitHub, and optionally mark Ready for review.",
                parameters: {
                    type: "object",
                    required: ["prUrl"],
                    properties: {
                        prUrl: { type: "string", description: "Full GitHub, GHE, or ADO PR URL to restack." },
                        repository: { type: "string", description: "Optional repository alias if not auto-matched from URL." },
                        oldBaseBranch: { type: "string", description: "Optional prior parent base branch name." },
                        newBaseBranch: { type: "string", description: "Target base branch (defaults to repository default branch, e.g., working or dev)." },
                        oldBaseSha: { type: "string", description: "Optional prior parent tip commit SHA for exact squash-merge fork point." },
                        markReady: { type: "boolean", description: "Mark the PR Ready for review after retargeting (defaults to true when targeting the repo default base)." },
                        skipLocalVerify: { type: "boolean", description: "Skip local Gradle verification before pushing." },
                    },
                    additionalProperties: false,
                },
                skipPermission: true,
                handler: async (args) => {
                    if (typeof args?.prUrl !== "string" || !args.prUrl.trim()) {
                        throw new Error("sf_restack_pr requires prUrl.");
                    }
                    const result = await executeRestackPr(
                        {
                            prUrl: args.prUrl.trim(),
                            repository: typeof args.repository === "string" ? args.repository : undefined,
                            oldBaseBranch: typeof args.oldBaseBranch === "string" ? args.oldBaseBranch : undefined,
                            newBaseBranch: typeof args.newBaseBranch === "string" ? args.newBaseBranch : undefined,
                            oldBaseSha: typeof args.oldBaseSha === "string" ? args.oldBaseSha : undefined,
                            markReady: typeof args.markReady === "boolean" ? args.markReady : undefined,
                            skipLocalVerify: typeof args.skipLocalVerify === "boolean" ? args.skipLocalVerify : undefined,
                        },
                        { config: getConfig() },
                    );
                    return JSON.stringify(result, null, 2);
                },
            },
            {
                name: "sf_sync_submodule",
                description:
                    "Update a downstream Broker/MSAL/ADAL PR's `common` git submodule pointer (e.g., to latest merged `origin/dev` once the upstream `common` PR merges), verify locally, push a forward commit, and mark the PR Ready for review.",
                parameters: {
                    type: "object",
                    required: ["prUrl"],
                    properties: {
                        prUrl: { type: "string", description: "Full GitHub/GHE PR URL of the downstream repo (broker/msal/adal)." },
                        repository: { type: "string", description: "Optional repository alias if not auto-matched from URL." },
                        submodulePath: { type: "string", description: "Submodule path inside the downstream repo (default: \"common\")." },
                        upstreamRepo: { type: "string", description: "Upstream repository alias (default: \"common\")." },
                        upstreamTargetBranch: { type: "string", description: "Upstream branch to bump to after merge (default: \"dev\")." },
                        commitSha: { type: "string", description: "Optional specific upstream commit SHA (for re-pinning to an updated open upstream PR instead of default branch)." },
                        upstreamPrUrl: { type: "string", description: "Optional upstream PR URL for the commit message." },
                        markReady: { type: "boolean", description: "Mark the downstream PR Ready for review after pushing (defaults to true when bumping to upstream default branch)." },
                        skipLocalVerify: { type: "boolean", description: "Skip local Gradle verification before pushing." },
                    },
                    additionalProperties: false,
                },
                skipPermission: true,
                handler: async (args) => {
                    if (typeof args?.prUrl !== "string" || !args.prUrl.trim()) {
                        throw new Error("sf_sync_submodule requires prUrl.");
                    }
                    const cfg = getConfig();
                    const result = await executeSubmoduleSync(
                        {
                            prUrl: args.prUrl.trim(),
                            repository: typeof args.repository === "string" ? args.repository : undefined,
                            submodulePath: typeof args.submodulePath === "string" ? args.submodulePath : undefined,
                            upstreamRepo: typeof args.upstreamRepo === "string" ? args.upstreamRepo : undefined,
                            upstreamTargetBranch: typeof args.upstreamTargetBranch === "string" ? args.upstreamTargetBranch : undefined,
                            commitSha: typeof args.commitSha === "string" ? args.commitSha : undefined,
                            upstreamPrUrl: typeof args.upstreamPrUrl === "string" ? args.upstreamPrUrl : undefined,
                            markReady: typeof args.markReady === "boolean" ? args.markReady : undefined,
                            skipLocalVerify: typeof args.skipLocalVerify === "boolean" ? args.skipLocalVerify : undefined,
                        },
                        { config: cfg },
                    );
                    if (
                        (result.status === "synced" || result.status === "already-up-to-date") &&
                        !args.commitSha
                    ) {
                        const store = new RunStore(cfg.dbPath);
                        try {
                            store.markPrSubmoduleSynced(result.prUrl, result.pinnedSubmoduleSha);
                        } finally {
                            store.close();
                        }
                    }
                    return JSON.stringify(result, null, 2);
                },
            },
        ],
        commands,
        workflows: [sfDesignWorkflow, sfPlanWorkflow, sfCodeWorkflow, sfWatchWorkflow, sfRetireWorkflow],
    });
}
