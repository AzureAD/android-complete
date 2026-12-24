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
    const { RunStore } = await import("../../../tools/sf/core/store.ts");
    const { SF_CODE_META, runSfCode } = await import("../../../tools/sf/workflows/sf-code.ts");
    const { SF_WATCH_META, runSfWatch } = await import("../../../tools/sf/workflows/sf-watch.ts");

    let session;
    const getConfig = () => loadConfig(process.env.SF_WORKSPACE || process.cwd());

    const sfCodeWorkflow = defineWorkflow({
        meta: SF_CODE_META,
        run: async (ctx) => runSfCode(ctx, { config: getConfig() }),
    });

    const sfWatchWorkflow = defineWorkflow({
        meta: SF_WATCH_META,
        run: async (ctx) => runSfWatch(ctx, { config: getConfig() }),
    });

    const commands = [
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
        tools: [{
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
                try {
                    if (typeof args.runId === "string" && args.runId.trim()) {
                        const run = store.getRun(args.runId.trim());
                        return JSON.stringify({
                            ready: true,
                            run,
                            events: run ? store.listEvents(run.id, 50) : [],
                        });
                    }
                    const limit = typeof args.limit === "number" ? args.limit : 20;
                    return JSON.stringify({
                        ready: true,
                        workflows: [SF_CODE_META.name, SF_WATCH_META.name],
                        dbPath: cfg.dbPath,
                        runs: store.listRuns({ limit }),
                    });
                } finally {
                    store.close();
                }
            },
        }],
        commands,
        workflows: [sfCodeWorkflow, sfWatchWorkflow],
    });
}
