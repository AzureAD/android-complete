#!/usr/bin/env node
// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { spawn } from "node:child_process";
import { existsSync, readdirSync } from "node:fs";
import path from "node:path";
import { loadConfig, resolveRepoConfig, resolveRepoRoot } from "./core/config.ts";
import { inspectFeatureLive } from "./core/feature-state.ts";
import { RunStore, type WorkflowKind } from "./core/store.ts";
import { removeWorktree } from "./core/worktree.ts";
import { startDashboardServer } from "./dashboard/server.ts";

function hasFlag(args: string[], flag: string): boolean {
    return args.includes(flag);
}

function getFlagValue(args: string[], flag: string): string | undefined {
    const idx = args.indexOf(flag);
    return idx >= 0 && idx + 1 < args.length ? args[idx + 1] : undefined;
}

function printHelp(): void {
    console.log([
        "Software Factory v2 CLI (sf)",
        "",
        "Usage:",
        "  node tools/sf/cli.ts dashboard [--port 4318] [--open]",
        "  node tools/sf/cli.ts status [--json]",
        "  node tools/sf/cli.ts feature <ado-feature-id> [--json]",
        "  node tools/sf/cli.ts runs [--workflow sf-design|sf-plan|sf-code|sf-watch|sf-retire] [--limit N] [--json]",
        "  node tools/sf/cli.ts show <run-id> [--json]",
        "  node tools/sf/cli.ts snapshot [output-path]",
        "  node tools/sf/cli.ts clean-worktrees [--repo <alias>] [--force]",
    ].join("\n"));
}

async function main(): Promise<void> {
    const args = process.argv.slice(2);
    const cmd = args[0] ?? "status";
    if (cmd === "help" || cmd === "--help" || cmd === "-h") {
        printHelp();
        return;
    }

    const config = loadConfig();
    const asJson = hasFlag(args, "--json");

    if (cmd === "dashboard") {
        const requestedPort = Number(getFlagValue(args, "--port") ?? "4318");
        const port = Number.isSafeInteger(requestedPort) && requestedPort >= 0 ? requestedPort : 4318;
        const strictPort = hasFlag(args, "--strict-port");
        const shouldOpen = hasFlag(args, "--open");

        let handle;
        let boundPort = port;
        try {
            handle = await startDashboardServer({ port }, { config });
        } catch (err) {
            const code = (err as NodeJS.ErrnoException)?.code;
            if (code !== "EADDRINUSE" || strictPort) {
                throw err;
            }
            for (let candidate = port + 1; candidate <= port + 10; candidate++) {
                try {
                    handle = await startDashboardServer({ port: candidate }, { config });
                    boundPort = candidate;
                    break;
                } catch (nextErr) {
                    if ((nextErr as NodeJS.ErrnoException)?.code !== "EADDRINUSE") throw nextErr;
                }
            }
            if (!handle) {
                handle = await startDashboardServer({ port: 0 }, { config });
                boundPort = handle.port;
            }
            console.log(`Note: port ${port} was already in use; bound to ${boundPort} instead (pass -Restart in sf-v2-dashboard.ps1 to replace an older instance).`);
        }

        console.log(`Software Factory v2 Team Dashboard running at ${handle.url}`);
        console.log(`Workspace: ${config.workspaceRoot}`);
        console.log(`Database:  ${config.dbPath}`);
        console.log("Press Ctrl+C to stop.");

        if (shouldOpen) {
            if (process.platform === "win32") {
                spawn("cmd.exe", ["/d", "/c", "start", "", handle.url], { detached: true, stdio: "ignore" }).unref();
            } else if (process.platform === "darwin") {
                spawn("open", [handle.url], { detached: true, stdio: "ignore" }).unref();
            } else {
                spawn("xdg-open", [handle.url], { detached: true, stdio: "ignore" }).unref();
            }
        }

        await new Promise<void>((resolve) => {
            const shutdown = () => {
                void handle.close().finally(resolve);
            };
            process.once("SIGINT", shutdown);
            process.once("SIGTERM", shutdown);
        });
        return;
    }

    if (cmd === "feature") {
        const featureId = Number(args[1]);
        if (!Number.isSafeInteger(featureId) || featureId <= 0) {
            console.error("Usage: node tools/sf/cli.ts feature <ado-feature-id> [--json]");
            process.exitCode = 1;
            return;
        }
        const live = await inspectFeatureLive(config, featureId);
        if (asJson) {
            console.log(JSON.stringify(live, null, 2));
            return;
        }
        console.log(`Feature AB#${live.featureId}: ${live.title}`);
        console.log(`Stage: ${live.stage}`);
        console.log(`Summary: ${live.summary}`);
        console.log(`Next: ${live.nextCommand}`);
        if (live.designPrs.length > 0) {
            console.log("\nDesign PRs:");
            for (const pr of live.designPrs) console.log(`  [${pr.state}] ${pr.url}`);
        }
        if (live.children.length > 0) {
            console.log("\nChild PBIs:");
            for (const c of live.children) {
                const tag = c.isDone ? "done" : c.isReady ? "ready" : "blocked/in-flight";
                console.log(`  AB#${c.id} [${c.state} / ${tag}] (${c.repository ?? "?"}) ${c.title}`);
                for (const pr of c.linkedPrs) console.log(`    -> PR [${pr.state}] ${pr.url}`);
            }
        }
        return;
    }

    if (cmd === "clean-worktrees") {
        const repoFilter = getFlagValue(args, "--repo");
        const force = hasFlag(args, "--force");
        if (!existsSync(config.worktreesDir)) {
            console.log("No managed worktrees found under .factory/worktrees.");
            return;
        }
        const repoDirs = readdirSync(config.worktreesDir, { withFileTypes: true })
            .filter((d) => d.isDirectory() && (!repoFilter || d.name === repoFilter));
        const found: Array<{ repo: string; path: string }> = [];
        for (const repoDir of repoDirs) {
            const fullRepoDir = path.join(config.worktreesDir, repoDir.name);
            for (const wt of readdirSync(fullRepoDir, { withFileTypes: true }).filter((d) => d.isDirectory())) {
                found.push({ repo: repoDir.name, path: path.join(fullRepoDir, wt.name) });
            }
        }
        if (found.length === 0) {
            console.log("No managed worktrees to clean.");
            return;
        }
        if (!force) {
            console.log("Managed worktrees (re-run with --force to remove):");
            for (const item of found) {
                console.log(`  [${item.repo}] ${item.path}`);
            }
            return;
        }
        for (const item of found) {
            const repoCfg = resolveRepoConfig(config, item.repo);
            await removeWorktree(resolveRepoRoot(config, repoCfg), item.path);
            console.log(`Removed worktree: ${item.path}`);
        }
        return;
    }

    const store = new RunStore(config.dbPath);
    try {
        if (cmd === "status" || cmd === "runs") {
            const workflow = getFlagValue(args, "--workflow") as WorkflowKind | undefined;
            const limit = Number(getFlagValue(args, "--limit") ?? "20") || 20;
            const runs = store.listRuns({ workflow, limit });
            if (asJson) {
                console.log(JSON.stringify({ dbPath: config.dbPath, runs }, null, 2));
                return;
            }
            if (runs.length === 0) {
                console.log(`No Software Factory v2 runs recorded yet (${config.dbPath}).`);
                return;
            }
            for (const r of runs) {
                const ref = r.prUrl || r.branch || "-";
                console.log(
                    `${r.id.slice(0, 8)}  ${r.workflow.padEnd(9)}  ${r.status.padEnd(9)}  ${(r.repo ?? "-").padEnd(14)}  ${r.phase.padEnd(20)}  ${ref}`,
                );
            }
            return;
        }

        if (cmd === "show") {
            const id = args[1];
            if (!id) {
                console.error("Usage: node tools/sf/cli.ts show <run-id>");
                process.exitCode = 1;
                return;
            }
            const run = store.getRun(id) ?? store.listRuns({ limit: 200 }).find((r) => r.id.startsWith(id)) ?? null;
            if (!run) {
                console.error(`Run not found: ${id}`);
                process.exitCode = 1;
                return;
            }
            const events = store.listEvents(run.id, 100);
            if (asJson) {
                console.log(JSON.stringify({ run, events }, null, 2));
                return;
            }
            console.log(JSON.stringify(run, null, 2));
            if (events.length > 0) {
                console.log("\nEvents:");
                for (const ev of events) {
                    console.log(`  ${ev.ts}  [${ev.phase}]  ${ev.message}`);
                }
            }
            return;
        }

        if (cmd === "snapshot") {
            const outPath = args[1]
                ? path.resolve(args[1])
                : path.join(config.factoryDir, "snapshot.v1.json");
            const snapshot = store.exportSnapshot(outPath);
            console.log(`Exported ${snapshot.runs.length} run(s) to ${outPath}`);
            return;
        }

        console.error(`Unknown command: ${cmd}`);
        printHelp();
        process.exitCode = 1;
    } finally {
        store.close();
    }
}

await main();
