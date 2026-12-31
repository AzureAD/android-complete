// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { describe, it } from "node:test";
import type { RepoConfig } from "../core/config.ts";
import { commitSnapshot, ensureWorktree, inspectDiff, removeWorktree } from "../core/worktree.ts";

function initTempGitRepo(root: string): void {
    execFileSync("git", ["init", "-b", "dev"], { cwd: root, stdio: "pipe" });
    execFileSync("git", ["config", "user.email", "sf-test@example.com"], { cwd: root, stdio: "pipe" });
    execFileSync("git", ["config", "user.name", "SF Test"], { cwd: root, stdio: "pipe" });
    writeFileSync(path.join(root, "README.md"), "# Test Repo\n", "utf8");
    execFileSync("git", ["add", "README.md"], { cwd: root, stdio: "pipe" });
    execFileSync("git", ["commit", "-m", "Initial commit"], { cwd: root, stdio: "pipe" });
}

describe("worktree manager", () => {
    it("creates isolated worktrees, reuses safely on replay, excludes local.properties, and blocks protected paths", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-wt-"));
        const repoRoot = path.join(tmp, "repo");
        const worktreesDir = path.join(tmp, ".factory", "worktrees");
        mkdirSync(repoRoot, { recursive: true });

        try {
            initTempGitRepo(repoRoot);
            // Untracked local.properties in main checkout should copy into worktree but never commit.
            writeFileSync(path.join(repoRoot, "local.properties"), "sdk.dir=C:\\\\Android\\\\Sdk\n", "utf8");

            const repo: RepoConfig = {
                alias: "common",
                localPath: "common",
                provider: "github",
                hostname: "github.com",
                slug: "AzureAD/test",
                baseBranch: "dev",
                defaultVerifyTasks: [],
                skillGuides: [],
            };

            const wt1 = await ensureWorktree({
                repo,
                repoRoot,
                worktreesDir,
                branch: "sf/test-feature",
                fetchRemote: false,
            });
            assert.equal(wt1.reused, false);
            assert.ok(existsSync(path.join(wt1.worktreePath, "local.properties")));

            // Edit a file inside the worktree with CRLF — main checkout must remain clean,
            // and commitSnapshot must normalize newly added text files to LF so `git diff --check` passes.
            writeFileSync(path.join(wt1.worktreePath, "Feature.kt"), "class Feature {\r\n    val ok = true\r\n}\r\n", "utf8");
            const mainStatus = execFileSync("git", ["status", "--porcelain"], { cwd: repoRoot, encoding: "utf8" });
            assert.equal(mainStatus.trim(), "?? local.properties");

            // Replay safety: calling ensureWorktree again while worktree has uncommitted edits reuses cleanly!
            const wt2 = await ensureWorktree({
                repo,
                repoRoot,
                worktreesDir,
                branch: "sf/test-feature",
                fetchRemote: false,
            });
            assert.equal(wt2.reused, true);
            assert.equal(wt2.worktreePath, wt1.worktreePath);
            assert.match(readFileSync(path.join(wt2.worktreePath, "Feature.kt"), "utf8"), /class Feature/);

            // Inspect diff before commit
            const diff1 = await inspectDiff(wt1.worktreePath, wt1.baseSha);
            assert.deepEqual(diff1.changedFiles, ["Feature.kt"]);
            assert.deepEqual(diff1.protectedViolations, []);

            // Commit snapshot excludes local.properties and normalizes new CRLF file to LF
            const commit1 = await commitSnapshot(wt1.worktreePath, "Add Feature");
            assert.equal(commit1.committed, true);
            assert.deepEqual(commit1.changedFiles, ["Feature.kt"]);
            assert.equal(readFileSync(path.join(wt1.worktreePath, "Feature.kt"), "utf8").includes("\r"), false);
            execFileSync("git", ["diff", `${wt1.baseSha}..HEAD`, "--check"], { cwd: wt1.worktreePath, stdio: "pipe" });

            // Idempotent commit when nothing changed
            const commit2 = await commitSnapshot(wt1.worktreePath, "No-op");
            assert.equal(commit2.committed, false);

            // Protected CI/lint file edits MUST be blocked
            mkdirSync(path.join(wt1.worktreePath, ".pipelines"), { recursive: true });
            writeFileSync(path.join(wt1.worktreePath, ".pipelines", "pr.yml"), "steps: []\n", "utf8");
            const diffBad = await inspectDiff(wt1.worktreePath, wt1.baseSha);
            assert.ok(diffBad.protectedViolations.includes(".pipelines/pr.yml"));
            await assert.rejects(
                () => commitSnapshot(wt1.worktreePath, "Sneaky pipeline edit"),
                /protected CI\/lint config paths/i,
            );

            await removeWorktree(repoRoot, wt1.worktreePath);
            assert.equal(existsSync(wt1.worktreePath), false);
        } finally {
            rmSync(tmp, { recursive: true, force: true });
        }
    });

    it("retries commitSnapshot automatically on transient git index.lock contention", async () => {
        const tmp = mkdtempSync(path.join(os.tmpdir(), "sf-wt-lock-"));
        const repoRoot = path.join(tmp, "repo");
        mkdirSync(repoRoot, { recursive: true });
        initTempGitRepo(repoRoot);

        try {
            writeFileSync(path.join(repoRoot, "Change.kt"), "class Change\n", "utf8");
            let addAttempts = 0;
            let commitAttempts = 0;

            const result = await commitSnapshot(repoRoot, "Retry index.lock test", {
                lockRetryDelaysMs: [1, 1, 1],
                runner: async (cmd, args, opts) => {
                    if (args[0] === "add" && args[1] === "-A") {
                        addAttempts++;
                        if (addAttempts <= 2) {
                            return {
                                stdout: "",
                                stderr: "fatal: Unable to create 'C:/tmp/.git/index.lock': File exists.",
                                exitCode: 128,
                                timedOut: false,
                                durationMs: 5,
                            };
                        }
                    }
                    if (args[0] === "commit") {
                        commitAttempts++;
                        if (commitAttempts === 1) {
                            return {
                                stdout: "",
                                stderr: "fatal: Unable to create 'C:/tmp/.git/index.lock': File exists.",
                                exitCode: 128,
                                timedOut: false,
                                durationMs: 5,
                            };
                        }
                    }
                    const out = execFileSync(cmd, [...args], {
                        cwd: opts.cwd,
                        encoding: "utf8",
                        stdio: ["ignore", "pipe", "pipe"],
                    });
                    return { stdout: out, stderr: "", exitCode: 0, timedOut: false, durationMs: 5 };
                },
            });

            assert.equal(result.committed, true);
            assert.deepEqual(result.changedFiles, ["Change.kt"]);
            assert.equal(addAttempts, 3);
            assert.equal(commitAttempts, 2);
        } finally {
            rmSync(tmp, { recursive: true, force: true });
        }
    });
});
