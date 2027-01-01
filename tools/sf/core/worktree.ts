// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { copyFileSync, existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import path from "node:path";
import { isProtectedPath, type RepoConfig } from "./config.ts";
import { runCommand, runOrThrow, type ExecRunner } from "./exec.ts";

export interface WorktreeInfo {
    repoAlias: string;
    repoRoot: string;
    worktreePath: string;
    branch: string;
    baseRef: string;
    baseSha: string;
    reused: boolean;
}

export interface DiffReport {
    baseSha: string;
    headSha: string;
    changedFiles: string[];
    uncommittedFiles: string[];
    protectedViolations: string[];
    submoduleChanges: string[];
    diffStat: string;
    diffPatch: string;
    patchTruncated: boolean;
}

export interface CommitResult {
    committed: boolean;
    sha: string;
    changedFiles: string[];
}

export function sanitizeSlug(input: string, maxLen = 48): string {
    const cleaned = input
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "-")
        .replace(/^-+|-+$/g, "")
        .slice(0, maxLen)
        .replace(/-+$/g, "");
    return cleaned || "task";
}

const DEFAULT_LOCK_RETRY_DELAYS_MS: readonly number[] = [250, 500, 1000, 2000];

export function isGitIndexLockError(stderr: string): boolean {
    return /index\.lock['"]?:\s*File exists|Unable to create '.*index\.lock'|Another git process seems to be running/i.test(stderr);
}

async function git(
    cwd: string,
    args: readonly string[],
    runner: ExecRunner = runCommand,
    retryDelaysMs: readonly number[] = DEFAULT_LOCK_RETRY_DELAYS_MS,
) {
    let res = await runner("git", args, { cwd, timeoutMs: 120_000 });
    for (const delayMs of retryDelaysMs) {
        if (res.exitCode === 0 || !isGitIndexLockError(res.stderr)) break;
        await new Promise((r) => setTimeout(r, delayMs));
        res = await runner("git", args, { cwd, timeoutMs: 120_000 });
    }
    return res;
}

async function gitOrThrow(
    cwd: string,
    args: readonly string[],
    runner: ExecRunner = runCommand,
    retryDelaysMs: readonly number[] = DEFAULT_LOCK_RETRY_DELAYS_MS,
) {
    let attempt = 0;
    while (true) {
        try {
            return await runOrThrow("git", args, { cwd, timeoutMs: 120_000 }, runner);
        } catch (err) {
            const msg = err instanceof Error ? err.message : String(err);
            if (attempt >= retryDelaysMs.length || !isGitIndexLockError(msg)) {
                throw err;
            }
            const delayMs = retryDelaysMs[attempt++];
            await new Promise((r) => setTimeout(r, delayMs));
        }
    }
}

interface PorcelainWorktree {
    path: string;
    branch?: string;
    head?: string;
}

async function listWorktrees(repoRoot: string, runner: ExecRunner): Promise<PorcelainWorktree[]> {
    const res = await gitOrThrow(repoRoot, ["worktree", "list", "--porcelain"], runner);
    const items: PorcelainWorktree[] = [];
    let current: PorcelainWorktree | null = null;
    for (const rawLine of res.stdout.split(/\r?\n/)) {
        const line = rawLine.trim();
        if (!line) {
            if (current) items.push(current);
            current = null;
            continue;
        }
        if (line.startsWith("worktree ")) {
            current = { path: path.resolve(line.slice("worktree ".length)) };
        } else if (current && line.startsWith("HEAD ")) {
            current.head = line.slice("HEAD ".length).trim();
        } else if (current && line.startsWith("branch refs/heads/")) {
            current.branch = line.slice("branch refs/heads/".length).trim();
        }
    }
    if (current) items.push(current);
    return items;
}

function copyLocalPropertiesIfPresent(repoRoot: string, worktreePath: string, gradleDir?: string): void {
    const candidates = ["local.properties"];
    if (gradleDir && gradleDir !== ".") {
        candidates.push(path.join(gradleDir, "local.properties"));
    }
    for (const rel of candidates) {
        const src = path.join(repoRoot, rel);
        const dst = path.join(worktreePath, rel);
        if (existsSync(src) && !existsSync(dst)) {
            mkdirSync(path.dirname(dst), { recursive: true });
            copyFileSync(src, dst);
        }
    }
}

async function resolveStartRef(
    repoRoot: string,
    baseBranch: string,
    fetchRemote: boolean,
    runner: ExecRunner,
): Promise<{ baseRef: string; baseSha: string }> {
    if (fetchRemote) {
        await git(repoRoot, ["fetch", "origin", baseBranch, "--quiet"], runner);
    }
    for (const candidate of [`origin/${baseBranch}`, baseBranch, "HEAD"]) {
        const check = await git(repoRoot, ["rev-parse", "--verify", "--quiet", candidate], runner);
        if (check.exitCode === 0 && check.stdout.trim()) {
            return { baseRef: candidate, baseSha: check.stdout.trim() };
        }
    }
    throw new Error(`Could not resolve base ref "${baseBranch}" in ${repoRoot}.`);
}

async function resolveMergeBase(
    worktreePath: string,
    baseRefOrSha: string,
    headRef: string,
    fallbackSha: string,
    runner: ExecRunner,
    retryDelays: readonly number[] = DEFAULT_LOCK_RETRY_DELAYS_MS,
): Promise<string> {
    const res = await git(worktreePath, ["merge-base", baseRefOrSha, headRef], runner, retryDelays);
    return res.exitCode === 0 && res.stdout.trim() ? res.stdout.trim() : fallbackSha;
}

/**
 * Parse submodule relative paths from `.gitmodules` (0ms, no subprocess spawn).
 */
export function readSubmodulePaths(worktreePath: string): string[] {
    const gitmodulesPath = path.join(worktreePath, ".gitmodules");
    if (!existsSync(gitmodulesPath)) return [];
    try {
        const text = readFileSync(gitmodulesPath, "utf8");
        const paths: string[] = [];
        for (const line of text.split(/\r?\n/)) {
            const match = line.match(/^\s*path\s*=\s*(.+?)\s*$/);
            if (!match) continue;
            const normalized = match[1].replace(/\\/g, "/").replace(/\/+$/, "");
            if (normalized) paths.push(normalized);
        }
        return [...new Set(paths)];
    } catch {
        return [];
    }
}

function isSubmodulePath(filePath: string, submodulePaths: readonly string[]): boolean {
    const norm = filePath.replace(/\\/g, "/").replace(/\/+$/, "");
    for (const sub of submodulePaths) {
        if (norm === sub || norm.startsWith(`${sub}/`)) return true;
    }
    return false;
}

/**
 * Idempotently create or reuse an isolated git worktree under `.factory/worktrees/<repo>/<slug>`.
 * Never modifies the user's primary repository checkout.
 * Safe to invoke across Dynamic Workflow restarts and replays.
 */
export async function ensureWorktree(options: {
    repo: RepoConfig;
    repoRoot: string;
    worktreesDir: string;
    branch: string;
    baseBranch?: string;
    worktreeSlug?: string;
    fetchRemote?: boolean;
    runner?: ExecRunner;
}): Promise<WorktreeInfo> {
    const runner = options.runner ?? runCommand;
    const { repo, repoRoot, branch } = options;
    const effectiveBaseBranch = options.baseBranch?.trim() || repo.baseBranch;
    if (!existsSync(repoRoot)) {
        throw new Error(`Repository checkout not found at ${repoRoot}.`);
    }

    const slug = sanitizeSlug(options.worktreeSlug ?? branch);
    const worktreePath = path.resolve(options.worktreesDir, repo.alias, slug);
    mkdirSync(path.dirname(worktreePath), { recursive: true });

    const { baseRef, baseSha } = await resolveStartRef(
        repoRoot,
        effectiveBaseBranch,
        options.fetchRemote ?? true,
        runner,
    );

    const existingWorktrees = await listWorktrees(repoRoot, runner);
    const normTarget = worktreePath.toLowerCase();

    // Case 1: Target worktree path is already registered on this branch -> reuse cleanly (replay-safe).
    const samePath = existingWorktrees.find((w) => w.path.toLowerCase() === normTarget);
    if (samePath && existsSync(worktreePath)) {
        if (samePath.branch && samePath.branch !== branch) {
            throw new Error(
                `Worktree ${worktreePath} is checked out on "${samePath.branch}", expected "${branch}".`,
            );
        }
        copyLocalPropertiesIfPresent(repoRoot, worktreePath, repo.gradleDir);
        const mergeBase = await git(worktreePath, ["merge-base", baseRef, "HEAD"], runner);
        return {
            repoAlias: repo.alias,
            repoRoot,
            worktreePath,
            branch,
            baseRef,
            baseSha: mergeBase.exitCode === 0 && mergeBase.stdout.trim() ? mergeBase.stdout.trim() : baseSha,
            reused: true,
        };
    }

    // Case 2: Branch is already checked out in another worktree.
    const sameBranch = existingWorktrees.find((w) => w.branch === branch);
    if (sameBranch) {
        const managedRoot = path.resolve(options.worktreesDir).toLowerCase();
        if (sameBranch.path.toLowerCase().startsWith(managedRoot) && existsSync(sameBranch.path)) {
            copyLocalPropertiesIfPresent(repoRoot, sameBranch.path, repo.gradleDir);
            const effectiveBaseSha = await resolveMergeBase(sameBranch.path, baseRef, "HEAD", baseSha, runner);
            return {
                repoAlias: repo.alias,
                repoRoot,
                worktreePath: sameBranch.path,
                branch,
                baseRef,
                baseSha: effectiveBaseSha,
                reused: true,
            };
        }
        throw new Error(
            `Branch "${branch}" is already checked out at ${sameBranch.path}. Choose a different branch name or remove that worktree first.`,
        );
    }

    // Clean up any stale unattached directory at worktreePath before creating.
    if (existsSync(worktreePath)) {
        rmSync(worktreePath, { recursive: true, force: true });
    }
    await git(repoRoot, ["worktree", "prune"], runner);

    // Case 3: Branch ref already exists locally -> attach worktree to existing branch.
    const branchExists = await git(repoRoot, ["show-ref", "--verify", "--quiet", `refs/heads/${branch}`], runner);
    if (branchExists.exitCode === 0) {
        await gitOrThrow(repoRoot, ["worktree", "add", worktreePath, branch], runner);
    } else {
        await gitOrThrow(repoRoot, ["worktree", "add", "-b", branch, worktreePath, baseRef], runner);
    }

    copyLocalPropertiesIfPresent(repoRoot, worktreePath, repo.gradleDir);
    const effectiveBaseSha = await resolveMergeBase(worktreePath, baseRef, "HEAD", baseSha, runner);

    return {
        repoAlias: repo.alias,
        repoRoot,
        worktreePath,
        branch,
        baseRef,
        baseSha: effectiveBaseSha,
        reused: false,
    };
}

/**
 * Create or update an isolated worktree checked out to an existing remote PR branch.
 * Used by `sf-watch` so repairs never touch the user's main checkout.
 */
export async function ensurePrWorktree(options: {
    repo: RepoConfig;
    repoRoot: string;
    worktreesDir: string;
    headBranch: string;
    baseBranch?: string;
    prNumber: number;
    runner?: ExecRunner;
}): Promise<WorktreeInfo> {
    const runner = options.runner ?? runCommand;
    const { repo, repoRoot, headBranch, prNumber } = options;
    const effectiveBaseBranch = options.baseBranch?.trim() || repo.baseBranch;
    if (!existsSync(repoRoot)) {
        throw new Error(`Repository checkout not found at ${repoRoot}.`);
    }

    await gitOrThrow(repoRoot, ["fetch", "origin", headBranch, effectiveBaseBranch, "--quiet"], runner);
    const baseShaRes = await git(repoRoot, ["rev-parse", "--verify", "--quiet", `origin/${effectiveBaseBranch}`], runner);
    const baseTipSha = baseShaRes.exitCode === 0 && baseShaRes.stdout.trim() ? baseShaRes.stdout.trim() : "HEAD";
    // Compute merge-base so upstream commits on origin/<baseBranch> after PR creation
    // never show up as PR edits or trigger false-positive protected-path blocks.
    const baseSha = await resolveMergeBase(
        repoRoot,
        `origin/${effectiveBaseBranch}`,
        `origin/${headBranch}`,
        baseTipSha,
        runner,
    );

    const worktreePath = path.resolve(options.worktreesDir, repo.alias, `pr-${prNumber}`);
    mkdirSync(path.dirname(worktreePath), { recursive: true });

    const existing = await listWorktrees(repoRoot, runner);
    const normTarget = worktreePath.toLowerCase();
    const samePath = existing.find((w) => w.path.toLowerCase() === normTarget);

    if (samePath && existsSync(worktreePath)) {
        await gitOrThrow(worktreePath, ["checkout", "-B", headBranch, `origin/${headBranch}`], runner);
        await gitOrThrow(worktreePath, ["clean", "-fd"], runner);
        copyLocalPropertiesIfPresent(repoRoot, worktreePath, repo.gradleDir);
        return {
            repoAlias: repo.alias,
            repoRoot,
            worktreePath,
            branch: headBranch,
            baseRef: `origin/${effectiveBaseBranch}`,
            baseSha,
            reused: true,
        };
    }

    const sameBranch = existing.find((w) => w.branch === headBranch);
    if (sameBranch) {
        const managedRoot = path.resolve(options.worktreesDir).toLowerCase();
        if (sameBranch.path.toLowerCase().startsWith(managedRoot) && existsSync(sameBranch.path)) {
            await gitOrThrow(sameBranch.path, ["reset", "--hard", `origin/${headBranch}`], runner);
            copyLocalPropertiesIfPresent(repoRoot, sameBranch.path, repo.gradleDir);
            return {
                repoAlias: repo.alias,
                repoRoot,
                worktreePath: sameBranch.path,
                branch: headBranch,
                baseRef: `origin/${effectiveBaseBranch}`,
                baseSha,
                reused: true,
            };
        }
        // Detach from branch collision by using a local tracking branch name.
        const localBranch = `sf-watch/pr-${prNumber}`;
        await git(repoRoot, ["worktree", "prune"], runner);
        await gitOrThrow(repoRoot, ["worktree", "add", "-B", localBranch, worktreePath, `origin/${headBranch}`], runner);
        copyLocalPropertiesIfPresent(repoRoot, worktreePath, repo.gradleDir);
        return {
            repoAlias: repo.alias,
            repoRoot,
            worktreePath,
            branch: localBranch,
            baseRef: `origin/${effectiveBaseBranch}`,
            baseSha,
            reused: false,
        };
    }

    if (existsSync(worktreePath)) {
        rmSync(worktreePath, { recursive: true, force: true });
    }
    await git(repoRoot, ["worktree", "prune"], runner);
    await gitOrThrow(repoRoot, ["worktree", "add", "-B", headBranch, worktreePath, `origin/${headBranch}`], runner);
    copyLocalPropertiesIfPresent(repoRoot, worktreePath, repo.gradleDir);

    return {
        repoAlias: repo.alias,
        repoRoot,
        worktreePath,
        branch: headBranch,
        baseRef: `origin/${effectiveBaseBranch}`,
        baseSha,
        reused: false,
    };
}

function isLocalProperties(filePath: string): boolean {
    return /(^|\/)local\.properties$/i.test(filePath.replace(/\\/g, "/"));
}

/**
 * Inspect committed + uncommitted changes inside a worktree relative to `baseSha`,
 * flagging protected-path violations and unintended submodule pointer changes.
 */
export async function inspectDiff(
    worktreePath: string,
    baseSha: string,
    options: {
        allowPipelineEdits?: boolean;
        allowSubmodulePaths?: readonly string[];
        maxPatchBytes?: number;
        runner?: ExecRunner;
    } = {},
): Promise<DiffReport> {
    const runner = options.runner ?? runCommand;
    const maxPatchBytes = options.maxPatchBytes ?? 80_000;
    const allowedSubs = new Set(
        (options.allowSubmodulePaths ?? []).map((p) => p.replace(/\\/g, "/").replace(/\/+$/, "")),
    );

    const headSha = (await gitOrThrow(worktreePath, ["rev-parse", "HEAD"], runner)).stdout.trim();
    // Always diff from the merge-base with HEAD so upstream commits on the base branch
    // never appear as PR changes or false-positive protected-file violations.
    const effectiveBase = await resolveMergeBase(worktreePath, baseSha, "HEAD", baseSha, runner);
    const submodulePaths = readSubmodulePaths(worktreePath).filter((p) => !allowedSubs.has(p));

    const committedRes = await git(worktreePath, ["diff", "--name-only", `${effectiveBase}..HEAD`], runner);
    const committedFiles = committedRes.exitCode === 0
        ? committedRes.stdout.split(/\r?\n/).map((s) => s.trim()).filter(Boolean)
        : [];

    const statusRes = await gitOrThrow(worktreePath, ["status", "--porcelain=v1", "-uall"], runner);
    const uncommittedFiles: string[] = [];
    for (const line of statusRes.stdout.split(/\r?\n/)) {
        if (line.length < 4) continue;
        let file = line.slice(3).trim();
        const arrow = file.indexOf(" -> ");
        if (arrow >= 0) file = file.slice(arrow + 4);
        if (file.startsWith("\"") && file.endsWith("\"")) {
            file = file.slice(1, -1);
        }
        const normalized = file.replace(/\\/g, "/");
        if (normalized && !isLocalProperties(normalized) && !isSubmodulePath(normalized, submodulePaths)) {
            uncommittedFiles.push(normalized);
        }
    }

    const changedSet = new Set<string>([
        ...committedFiles.map((f) => f.replace(/\\/g, "/")),
        ...uncommittedFiles,
    ]);
    const changedFiles = [...changedSet].sort();

    const protectedViolations = changedFiles.filter((file) => {
        if (isLocalProperties(file)) return true;
        if (options.allowPipelineEdits) return false;
        return isProtectedPath(file);
    });

    const rawRes = await git(worktreePath, ["diff", "--raw", effectiveBase], runner);
    const submoduleChanges: string[] = [];
    if (rawRes.exitCode === 0) {
        for (const line of rawRes.stdout.split(/\r?\n/)) {
            // Format: ":160000 160000 <old> <new> M\t<path>"
            if (line.startsWith(":160000 ") || line.includes(" 160000 ")) {
                const tab = line.indexOf("\t");
                if (tab >= 0) submoduleChanges.push(line.slice(tab + 1).trim());
            }
        }
    }

    const statRes = await git(worktreePath, ["diff", "--stat", effectiveBase], runner);
    const patchRes = await git(worktreePath, ["diff", effectiveBase], runner);
    const fullPatch = patchRes.exitCode === 0 ? patchRes.stdout : "";
    const patchTruncated = fullPatch.length > maxPatchBytes;
    const diffPatch = patchTruncated ? fullPatch.slice(0, maxPatchBytes) + "\n... [diff truncated]" : fullPatch;

    return {
        baseSha: effectiveBase,
        headSha,
        changedFiles,
        uncommittedFiles,
        protectedViolations,
        submoduleChanges,
        diffStat: statRes.exitCode === 0 ? statRes.stdout.trim() : "",
        diffPatch,
        patchTruncated,
    };
}

function isWindowsBatchScript(filePath: string): boolean {
    return /\.(bat|cmd)$/i.test(filePath);
}

/**
 * Normalize CRLF -> LF on newly added non-binary text files so Windows agent edits
 * always pass `git diff --check`. Never touches binary files or `.bat`/`.cmd` scripts.
 */
function normalizeNewTextFilesToLf(worktreePath: string, addedFiles: readonly string[]): string[] {
    const normalized: string[] = [];
    for (const rel of addedFiles) {
        if (isWindowsBatchScript(rel)) continue;
        const full = path.join(worktreePath, rel);
        if (!existsSync(full)) continue;
        const buf = readFileSync(full);
        // Skip binary files (NUL byte heuristic)
        if (buf.includes(0)) continue;
        if (!buf.includes(0x0d)) continue;
        const text = buf.toString("utf8");
        const lf = text.replace(/\r\n/g, "\n");
        if (lf !== text) {
            writeFileSync(full, lf, "utf8");
            normalized.push(rel);
        }
    }
    return normalized;
}

/**
 * Stage and commit current worktree edits as a durable, replay-safe snapshot.
 * Automatically excludes `local.properties`, normalizes newly added text files to LF,
 * and fails closed on protected path edits.
 */
export async function commitSnapshot(
    worktreePath: string,
    message: string,
    options: {
        allowPipelineEdits?: boolean;
        allowSubmodulePaths?: readonly string[];
        runner?: ExecRunner;
        lockRetryDelaysMs?: readonly number[];
    } = {},
): Promise<CommitResult> {
    const runner = options.runner ?? runCommand;
    const retryDelays = options.lockRetryDelaysMs ?? DEFAULT_LOCK_RETRY_DELAYS_MS;
    const allowedSubs = new Set(
        (options.allowSubmodulePaths ?? []).map((p) => p.replace(/\\/g, "/").replace(/\/+$/, "")),
    );

    await gitOrThrow(worktreePath, ["add", "-A"], runner, retryDelays);

    // Explicitly unstage any local.properties files or unintended submodule pointers/noise if staged.
    const stagedRes = await gitOrThrow(worktreePath, ["diff", "--cached", "--name-only"], runner, retryDelays);
    const staged = stagedRes.stdout.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
    const submodulePaths = readSubmodulePaths(worktreePath).filter((p) => !allowedSubs.has(p));
    const stagedGitlinks = new Set<string>();
    const cachedRawRes = await git(worktreePath, ["diff", "--cached", "--raw"], runner, retryDelays);
    if (cachedRawRes.exitCode === 0) {
        for (const line of cachedRawRes.stdout.split(/\r?\n/)) {
            if (line.startsWith(":160000 ") || line.includes(" 160000 ")) {
                const tab = line.indexOf("\t");
                if (tab >= 0) {
                    const subPath = line.slice(tab + 1).trim().replace(/\\/g, "/").replace(/\/+$/, "");
                    if (!allowedSubs.has(subPath)) stagedGitlinks.add(subPath);
                }
            }
        }
    }
    const excludedStaged = staged.filter((p) => {
        const norm = p.replace(/\\/g, "/").replace(/\/+$/, "");
        return isLocalProperties(norm) || isSubmodulePath(norm, submodulePaths) || stagedGitlinks.has(norm);
    });
    for (const ex of excludedStaged) {
        await git(worktreePath, ["reset", "HEAD", "--", ex], runner, retryDelays);
    }

    // Normalize newly added text files from CRLF to LF before committing (keeps `git diff --check` clean on Windows).
    const addedRes = await git(worktreePath, ["diff", "--cached", "--diff-filter=A", "--name-only"], runner, retryDelays);
    if (addedRes.exitCode === 0 && addedRes.stdout.trim()) {
        const added = addedRes.stdout.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);
        const fixed = normalizeNewTextFilesToLf(worktreePath, added);
        if (fixed.length > 0) {
            await gitOrThrow(worktreePath, ["add", "--", ...fixed], runner, retryDelays);
        }
    }

    const finalStagedRes = await gitOrThrow(worktreePath, ["diff", "--cached", "--name-only"], runner, retryDelays);
    const finalStaged = finalStagedRes.stdout.split(/\r?\n/).map((s) => s.trim()).filter(Boolean);

    if (finalStaged.length === 0) {
        const sha = (await gitOrThrow(worktreePath, ["rev-parse", "HEAD"], runner, retryDelays)).stdout.trim();
        return { committed: false, sha, changedFiles: [] };
    }

    const violations = finalStaged.filter((file) => !options.allowPipelineEdits && isProtectedPath(file));
    if (violations.length > 0) {
        throw new Error(
            `Blocked commit: protected CI/lint config paths were modified (${violations.join(", ")}). Revert those files and fix the source/test code instead.`,
        );
    }

    const fullMessage = `${message.trim()}\n\nCo-authored-by: Copilot App <223556219+Copilot@users.noreply.github.com>`;
    await gitOrThrow(worktreePath, ["commit", "-m", fullMessage], runner, retryDelays);
    const sha = (await gitOrThrow(worktreePath, ["rev-parse", "HEAD"], runner, retryDelays)).stdout.trim();

    return { committed: true, sha, changedFiles: finalStaged };
}

export interface RebaseStackedResult {
    status: "rebased" | "conflict";
    worktreePath: string;
    branch: string;
    headSha: string;
    newBaseSha: string;
    oldBaseSha: string;
    conflictFiles: string[];
    diagnostics: string;
}

/**
 * Squash-merge-safe rebase of a stacked child PR branch onto `origin/<newBaseBranch>` inside
 * an isolated worktree using `git rebase --onto origin/<newBaseBranch> <oldBaseCommit> HEAD`.
 * Replays only the child PR's own commits so squash-merging the parent PR never produces duplicate commits.
 * Aborts cleanly on conflict and reports the conflicting files so the caller can escalate or resolve safely.
 */
export async function rebaseStackedPrBranch(options: {
    repo: RepoConfig;
    repoRoot: string;
    worktreesDir: string;
    headBranch: string;
    oldBaseBranch: string;
    newBaseBranch: string;
    oldBaseSha?: string;
    prNumber: number;
    runner?: ExecRunner;
}): Promise<RebaseStackedResult> {
    const runner = options.runner ?? runCommand;
    const { repo, repoRoot, worktreesDir, headBranch, oldBaseBranch, newBaseBranch, prNumber } = options;

    // Fetch target + head branches; fetch oldBaseBranch best-effort (may already be deleted after PR merge!).
    await gitOrThrow(repoRoot, ["fetch", "origin", headBranch, newBaseBranch, "--quiet"], runner);
    if (oldBaseBranch && oldBaseBranch !== newBaseBranch) {
        await git(repoRoot, ["fetch", "origin", oldBaseBranch, "--quiet"], runner);
    }

    const wt = await ensurePrWorktree({
        repo,
        repoRoot,
        worktreesDir,
        headBranch,
        baseBranch: newBaseBranch,
        prNumber,
        runner,
    });

    const newBaseSha = (await gitOrThrow(wt.worktreePath, ["rev-parse", `origin/${newBaseBranch}`], runner)).stdout.trim();

    // Determine exact fork point of the child branch off the old parent branch so squash-merge
    // commits from parent PR are NOT replayed.
    let oldBaseCommit = "";
    if (options.oldBaseSha?.trim()) {
        const valid = await git(wt.worktreePath, ["cat-file", "-e", `${options.oldBaseSha.trim()}^{commit}`], runner);
        if (valid.exitCode === 0) {
            const mb = await git(wt.worktreePath, ["merge-base", options.oldBaseSha.trim(), "HEAD"], runner);
            if (mb.exitCode === 0 && mb.stdout.trim()) oldBaseCommit = mb.stdout.trim();
        }
    }
    if (!oldBaseCommit && oldBaseBranch) {
        for (const candidate of [`origin/${oldBaseBranch}`, oldBaseBranch]) {
            const check = await git(wt.worktreePath, ["rev-parse", "--verify", "--quiet", candidate], runner);
            if (check.exitCode === 0 && check.stdout.trim()) {
                const mb = await git(wt.worktreePath, ["merge-base", candidate, "HEAD"], runner);
                if (mb.exitCode === 0 && mb.stdout.trim()) {
                    oldBaseCommit = mb.stdout.trim();
                    break;
                }
            }
        }
    }
    if (!oldBaseCommit) {
        oldBaseCommit = await resolveMergeBase(wt.worktreePath, newBaseSha, "HEAD", newBaseSha, runner);
    }

    const rebaseRes = await git(
        wt.worktreePath,
        ["rebase", "--onto", newBaseSha, oldBaseCommit, "HEAD"],
        runner,
    );

    if (rebaseRes.exitCode !== 0) {
        const unmerged = await git(wt.worktreePath, ["diff", "--name-only", "--diff-filter=U"], runner);
        const conflictFiles = unmerged.stdout
            .split(/\r?\n/)
            .map((s) => s.trim())
            .filter(Boolean);
        await git(wt.worktreePath, ["rebase", "--abort"], runner);
        const headSha = (await gitOrThrow(wt.worktreePath, ["rev-parse", "HEAD"], runner)).stdout.trim();
        return {
            status: "conflict",
            worktreePath: wt.worktreePath,
            branch: wt.branch,
            headSha,
            newBaseSha,
            oldBaseSha: oldBaseCommit,
            conflictFiles,
            diagnostics: `${rebaseRes.stdout}\n${rebaseRes.stderr}`.trim().slice(-2000),
        };
    }

    const headSha = (await gitOrThrow(wt.worktreePath, ["rev-parse", "HEAD"], runner)).stdout.trim();
    return {
        status: "rebased",
        worktreePath: wt.worktreePath,
        branch: wt.branch,
        headSha,
        newBaseSha,
        oldBaseSha: oldBaseCommit,
        conflictFiles: [],
        diagnostics: "",
    };
}

export interface PinSubmoduleResult {
    submodulePath: string;
    previousSha: string | null;
    pinnedSha: string;
    changed: boolean;
}

/**
 * Read the committed 160000 gitlink SHA for a submodule path at HEAD in `worktreePath`.
 */
export async function readSubmodulePointer(
    worktreePath: string,
    submodulePath: string,
    runner: ExecRunner = runCommand,
): Promise<string | null> {
    const norm = submodulePath.replace(/\\/g, "/").replace(/\/+$/, "");
    const res = await git(worktreePath, ["ls-tree", "HEAD", "--", norm], runner);
    if (res.exitCode !== 0) return null;
    const match = res.stdout.match(/^160000\s+commit\s+([0-9a-f]{40})\t/m);
    return match ? match[1] : null;
}

/**
 * Initialize a submodule inside an isolated worktree (using `--reference` against the local
 * primary checkout for fast ~1s setup) and pin it to either a specific commit SHA (unmerged
 * upstream PR) or the latest `origin/<targetBranch>` (post-merge bump to `dev`).
 */
export async function pinSubmoduleCommit(options: {
    repoRoot: string;
    worktreePath: string;
    submodulePath: string;
    commitSha?: string;
    branch?: string;
    targetBranch?: string;
    runner?: ExecRunner;
}): Promise<PinSubmoduleResult> {
    const runner = options.runner ?? runCommand;
    const normPath = options.submodulePath.replace(/\\/g, "/").replace(/\/+$/, "");
    const previousSha = await readSubmodulePointer(options.worktreePath, normPath, runner);

    const refCandidate = path.join(options.repoRoot, normPath);
    const updateArgs = ["submodule", "update", "--init"];
    if (existsSync(path.join(refCandidate, ".git"))) {
        updateArgs.push("--reference", refCandidate);
    }
    updateArgs.push("--", normPath);
    await gitOrThrow(options.worktreePath, updateArgs, runner);

    const subDir = path.join(options.worktreePath, normPath);
    let targetRef = "";
    if (options.commitSha?.trim()) {
        const sha = options.commitSha.trim();
        // Fetch by branch name when available (required by hosts that disallow bare-SHA fetch),
        // then fall back to bare SHA fetch or full origin fetch.
        const fetchedBranch = options.branch?.trim()
            ? await git(subDir, ["fetch", "origin", options.branch.trim(), "--quiet"], runner)
            : { exitCode: 1 };
        if (fetchedBranch.exitCode !== 0) {
            const fetchedSha = await git(subDir, ["fetch", "origin", sha, "--quiet"], runner);
            if (fetchedSha.exitCode !== 0) {
                await gitOrThrow(subDir, ["fetch", "origin", "--quiet"], runner);
            }
        }
        targetRef = sha;
    } else if (options.targetBranch?.trim()) {
        const tb = options.targetBranch.trim();
        await gitOrThrow(subDir, ["fetch", "origin", tb, "--quiet"], runner);
        targetRef = `origin/${tb}`;
    } else if (options.branch?.trim()) {
        const b = options.branch.trim();
        await gitOrThrow(subDir, ["fetch", "origin", b, "--quiet"], runner);
        targetRef = `origin/${b}`;
    } else {
        throw new Error("pinSubmoduleCommit requires one of `commitSha`, `targetBranch`, or `branch`.");
    }

    await gitOrThrow(subDir, ["checkout", "--detach", targetRef], runner);
    const pinnedSha = (await gitOrThrow(subDir, ["rev-parse", "HEAD"], runner)).stdout.trim();

    return {
        submodulePath: normPath,
        previousSha,
        pinnedSha,
        changed: previousSha !== pinnedSha,
    };
}

export async function removeWorktree(
    repoRoot: string,
    worktreePath: string,
    runner: ExecRunner = runCommand,
): Promise<void> {
    if (existsSync(worktreePath)) {
        await git(repoRoot, ["worktree", "remove", "--force", worktreePath], runner);
    }
    await git(repoRoot, ["worktree", "prune"], runner);
}
