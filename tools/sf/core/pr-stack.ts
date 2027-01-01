// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import {
    loadConfig,
    resolveRepoConfig,
    resolveRepoRoot,
    type RepoConfig,
    type SfConfig,
} from "./config.ts";
import { runCommand, runOrThrow, type ExecRunner } from "./exec.ts";
import type { ChildPbiState, FeatureLiveState, LinkedPrInfo } from "./feature-state.ts";
import {
    fetchPrSnapshot,
    markPrReady,
    parsePrUrl,
    retargetPr,
    type PrSnapshot,
} from "./providers.ts";
import { runLocalVerification, type VerificationResult } from "./verify.ts";
import {
    commitSnapshot,
    ensurePrWorktree,
    inspectDiff,
    pinSubmoduleCommit,
    rebaseStackedPrBranch,
} from "./worktree.ts";

/**
 * Verified git-submodule consumer relationships in android-complete.
 * Only these cross-repo pairs support parallel submodule-pinned stacked PRs;
 * Maven-consumed dependencies (e.g., broker -> authenticator) remain wait-for-merge.
 */
export const SUBMODULE_CONSUMER_EDGES: ReadonlyArray<{
    upstreamRepo: string;
    downstreamRepo: string;
    submodulePath: string;
}> = Object.freeze([
    { upstreamRepo: "common", downstreamRepo: "broker", submodulePath: "common" },
    { upstreamRepo: "common", downstreamRepo: "msal", submodulePath: "common" },
    { upstreamRepo: "common", downstreamRepo: "adal", submodulePath: "common" },
]);

export function findSubmoduleEdge(
    upstreamRepo: string | null | undefined,
    downstreamRepo: string | null | undefined,
): { upstreamRepo: string; downstreamRepo: string; submodulePath: string } | null {
    if (!upstreamRepo || !downstreamRepo) return null;
    const up = upstreamRepo.trim().toLowerCase();
    const down = downstreamRepo.trim().toLowerCase();
    return (
        SUBMODULE_CONSUMER_EDGES.find(
            (e) => e.upstreamRepo === up && e.downstreamRepo === down,
        ) ?? null
    );
}

export interface SubmodulePinSpec {
    path: string;
    upstreamRepo: string;
    upstreamDefaultBase: string;
    upstreamBranch: string;
    commitSha: string;
}

export interface StackReadyPbi {
    pbiId: number;
    pbiTitle: string;
    repository: string;
    baseBranch: string;
    repoDefaultBase: string;
    stackedOnPrUrl: string | null;
    stackedOnPbiId: number | null;
    stackPosition: number;
    stackTotal: number;
    isPremortem: boolean;
    submodulePin?: SubmodulePinSpec | null;
}

export interface SubmoduleSyncCandidate {
    kind: "needs-submodule-bump-to-default" | "waiting-upstream-merge";
    prUrl: string;
    prNumber: number;
    pbiId: number | null;
    repo: string;
    headBranch: string;
    submodulePath: string;
    upstreamRepo: string;
    upstreamDefaultBase: string;
    upstreamPrUrl: string | null;
    upstreamPbiId: number | null;
    markReady: boolean;
    reason: string;
}

export interface SubmoduleSyncResult {
    status: "synced" | "already-up-to-date" | "verify-failed" | "mark-ready-failed";
    prUrl: string;
    repository: string;
    headBranch: string;
    headSha: string;
    submodulePath: string;
    previousSubmoduleSha: string | null;
    pinnedSubmoduleSha: string;
    markedReady: boolean;
    worktreePath: string;
    verification: VerificationResult | null;
    diagnostics: string;
    summary: string;
}

export interface StackBlockedPbi {
    pbiId: number;
    pbiTitle: string;
    repository: string | null;
    reason: string;
}

export interface RestackCandidate {
    kind: "needs-restack-to-default" | "sync-with-open-parent";
    prUrl: string;
    prNumber: number;
    pbiId: number | null;
    repo: string;
    headBranch: string;
    oldBaseBranch: string;
    newBaseBranch: string;
    oldBaseSha?: string;
    markReady: boolean;
    reason: string;
}

export interface FeatureStackPlan {
    featureId: number;
    stackReadyPbis: StackReadyPbi[];
    blockedPbis: StackBlockedPbi[];
    restackCandidates: RestackCandidate[];
    submoduleSyncCandidates: SubmoduleSyncCandidate[];
}

export interface RestackPrResult {
    status: "restacked" | "conflict" | "verify-failed" | "retarget-failed";
    prUrl: string;
    repository: string;
    headBranch: string;
    headSha: string;
    oldBaseBranch: string;
    newBaseBranch: string;
    markedReady: boolean;
    conflictFiles: string[];
    verification: VerificationResult | null;
    summary: string;
}

function isOpenPrState(state: string): boolean {
    const s = (state || "").trim().toLowerCase();
    // Keep unreadable/unknown PR states in-flight (fail closed) until a terminal state is verified.
    return s === "open" || s === "active" || s === "unknown" || s === "";
}

function isMergedPrState(state: string): boolean {
    const s = (state || "").trim().toLowerCase();
    return s === "merged" || s === "completed";
}

function isPremortemTitle(title: string): boolean {
    return /\bpre[-\s]?mortem\b/i.test(title);
}

/**
 * Compute transitive reduction of PBI predecessor edges so chains like
 * `PBI-1 -> PBI-2 -> PBI-3` (where PBI-3 lists both `[PBI-1, PBI-2]`) resolve cleanly
 * to linear immediate parents (`PBI-3`'s immediate parent is strictly `[PBI-2]`).
 */
export function computeTransitiveImmediateParents(
    children: readonly Pick<ChildPbiState, "id" | "predecessorIds">[],
): Map<number, number[]> {
    const byId = new Map<number, number[]>();
    for (const c of children) {
        byId.set(c.id, [...new Set(c.predecessorIds.filter((pid) => pid !== c.id))]);
    }

    const ancestorsCache = new Map<number, Set<number>>();
    const getAncestors = (id: number, visiting = new Set<number>()): Set<number> => {
        const cached = ancestorsCache.get(id);
        if (cached) return cached;
        const result = new Set<number>();
        if (visiting.has(id)) return result;
        visiting.add(id);
        for (const p of byId.get(id) ?? []) {
            result.add(p);
            for (const anc of getAncestors(p, visiting)) {
                result.add(anc);
            }
        }
        visiting.delete(id);
        ancestorsCache.set(id, result);
        return result;
    };

    const reduced = new Map<number, number[]>();
    for (const c of children) {
        const preds = byId.get(c.id) ?? [];
        const immediate = preds.filter((candidate) => {
            // Drop `candidate` if any OTHER predecessor `other` already has `candidate` as an ancestor.
            return !preds.some((other) => other !== candidate && getAncestors(other).has(candidate));
        });
        reduced.set(c.id, immediate);
    }
    return reduced;
}

function resolveRepoForPrOrPbi(
    config: SfConfig,
    repoAlias: string | null | undefined,
    prUrl?: string,
): RepoConfig | null {
    if (repoAlias) {
        try {
            return resolveRepoConfig(config, repoAlias);
        } catch {
            // fall through to URL match
        }
    }
    if (prUrl) {
        try {
            const parsed = parsePrUrl(prUrl);
            const match = Object.values(config.repositories).find(
                (r) => r.slug.toLowerCase() === parsed.slug.toLowerCase(),
            );
            if (match) return match;
        } catch {
            // ignore
        }
    }
    return null;
}

/**
 * Pure stack planner over a Feature's live PBI DAG and open PRs.
 * - Allows same-repo linear chains (including pre-mortem Draft PRs) to stack immediately once parent PRs open.
 * - Keeps cross-repo dependencies (`common` -> `broker`) and true multi-parent diamonds blocked until upstream merges.
 * - Detects open stacked PRs whose parent PR merged so Autopilot rebases, retargets, and undrafts them automatically.
 */
export function planFeatureStack(
    feature: FeatureLiveState,
    config: SfConfig,
    liveSnapshotsByUrl: ReadonlyMap<string, PrSnapshot> = new Map(),
): FeatureStackPlan {
    const immediateParents = computeTransitiveImmediateParents(feature.children);
    const childById = new Map<number, ChildPbiState>(feature.children.map((c) => [c.id, c]));

    const openPrForChild = (child: ChildPbiState): { pr: LinkedPrInfo; headBranch: string; baseBranch: string; headSha?: string } | null => {
        const open = child.linkedPrs.find((p) => isOpenPrState(p.state));
        if (!open) return null;
        const snap = liveSnapshotsByUrl.get(open.url);
        return {
            pr: open,
            headBranch: snap?.headBranch || open.headBranch || "",
            baseBranch: snap?.baseBranch || open.baseBranch || "",
            headSha: snap?.headSha || open.headSha,
        };
    };

    // Compute per-repo chain depth & total length for clean `(position/total)` PR stack banners.
    const sameRepoDepth = (id: number, visited = new Set<number>()): number => {
        if (visited.has(id)) return 1;
        visited.add(id);
        const cur = childById.get(id);
        if (!cur) return 1;
        const preds = (immediateParents.get(id) ?? [])
            .map((pid) => childById.get(pid))
            .filter((p): p is ChildPbiState => Boolean(p && !p.isDone && p.repository && p.repository === cur.repository));
        if (preds.length === 0) return 1;
        return 1 + Math.max(...preds.map((p) => sameRepoDepth(p.id, visited)));
    };

    const maxChainByRepo = new Map<string, number>();
    for (const c of feature.children) {
        if (c.isDone || !c.repository) continue;
        const d = sameRepoDepth(c.id);
        maxChainByRepo.set(c.repository, Math.max(maxChainByRepo.get(c.repository) ?? 1, d));
    }

    const stackReadyPbis: StackReadyPbi[] = [];
    const blockedPbis: StackBlockedPbi[] = [];
    const restackCandidates: RestackCandidate[] = [];
    const submoduleSyncCandidates: SubmoduleSyncCandidate[] = [];

    // 1. Inspect existing open PRs to find:
    //    (a) same-repo stacked PRs needing rebase+retarget or on-demand sync, and
    //    (b) cross-repo submodule-stacked PRs waiting on upstream merge or ready to bump submodule to `dev`.
    const openPrByHeadBranch = new Map<string, { child: ChildPbiState; pr: LinkedPrInfo; headSha?: string }>();
    for (const child of feature.children) {
        const info = openPrForChild(child);
        if (info?.headBranch) {
            openPrByHeadBranch.set(`${child.repository ?? ""}::${info.headBranch}`, {
                child,
                pr: info.pr,
                headSha: info.headSha,
            });
        }
    }

    for (const child of feature.children) {
        const info = openPrForChild(child);
        if (!info || !info.headBranch) continue;
        const repo = resolveRepoForPrOrPbi(config, child.repository, info.pr.url);
        if (!repo) continue;

        // Check cross-repo submodule dependency (e.g., broker/msal/adal PR depending on common PBI)
        for (const predId of immediateParents.get(child.id) ?? []) {
            const pred = childById.get(predId);
            if (!pred) continue;
            const edge = findSubmoduleEdge(pred.repository, repo.alias);
            if (!edge) continue;
            const upstreamRepoCfg = resolveRepoForPrOrPbi(config, edge.upstreamRepo);
            const upstreamDefaultBase = upstreamRepoCfg?.baseBranch ?? "dev";
            const predOpen = openPrForChild(pred);
            if (predOpen) {
                submoduleSyncCandidates.push({
                    kind: "waiting-upstream-merge",
                    prUrl: info.pr.url,
                    prNumber: info.pr.prNumber,
                    pbiId: child.id,
                    repo: repo.alias,
                    headBranch: info.headBranch,
                    submodulePath: edge.submodulePath,
                    upstreamRepo: edge.upstreamRepo,
                    upstreamDefaultBase,
                    upstreamPrUrl: predOpen.pr.url,
                    upstreamPbiId: pred.id,
                    markReady: false,
                    reason: `Waiting for upstream ${edge.upstreamRepo} PR !${predOpen.pr.prNumber} (AB#${pred.id}) to merge before bumping \`${edge.submodulePath}\` submodule to \`${upstreamDefaultBase}\` and merging.`,
                });
            } else if (pred.isDone) {
                const mergedPredPr = pred.linkedPrs.find((p) => !isOpenPrState(p.state));
                submoduleSyncCandidates.push({
                    kind: "needs-submodule-bump-to-default",
                    prUrl: info.pr.url,
                    prNumber: info.pr.prNumber,
                    pbiId: child.id,
                    repo: repo.alias,
                    headBranch: info.headBranch,
                    submodulePath: edge.submodulePath,
                    upstreamRepo: edge.upstreamRepo,
                    upstreamDefaultBase,
                    upstreamPrUrl: mergedPredPr?.url ?? null,
                    upstreamPbiId: pred.id,
                    markReady: true,
                    reason: `Upstream ${edge.upstreamRepo} (AB#${pred.id}) merged; bump \`${edge.submodulePath}\` submodule in PR !${info.pr.prNumber} to \`origin/${upstreamDefaultBase}\`, verify locally, push, and mark Ready for review.`,
                });
            }
        }

        if (!info.baseBranch || info.baseBranch.toLowerCase() === repo.baseBranch.toLowerCase()) continue;

        const parentOpen = openPrByHeadBranch.get(`${repo.alias}::${info.baseBranch}`);
        if (parentOpen) {
            restackCandidates.push({
                kind: "sync-with-open-parent",
                prUrl: info.pr.url,
                prNumber: info.pr.prNumber,
                pbiId: child.id,
                repo: repo.alias,
                headBranch: info.headBranch,
                oldBaseBranch: info.baseBranch,
                newBaseBranch: info.baseBranch,
                oldBaseSha: parentOpen.headSha,
                markReady: false,
                reason: `Stacked on open PR !${parentOpen.pr.prNumber} (\`${info.baseBranch}\`); available for on-demand /sf ${feature.featureId} restack.`,
            });
            continue;
        }

        // Only recommend automatic rebase + retarget to default base when a KNOWN immediate same-repo
        // predecessor PBI has a CONFIRMED merged PR matching `info.baseBranch`. Never force-push/retarget
        // PRs targeting release branches, external branches, or abandoned parent PRs!
        const confirmedMergedParent = (immediateParents.get(child.id) ?? [])
            .map((pid) => childById.get(pid))
            .filter((p): p is ChildPbiState => Boolean(p && p.repository?.toLowerCase() === repo.alias.toLowerCase()))
            .some((pred) =>
                pred.linkedPrs.some((p) => {
                    if (!isMergedPrState(p.state)) return false;
                    const snap = liveSnapshotsByUrl.get(p.url);
                    const predHead = (snap?.headBranch || p.headBranch || "").toLowerCase();
                    return Boolean(predHead) && predHead === info.baseBranch.toLowerCase();
                }),
            );
        if (confirmedMergedParent) {
            restackCandidates.push({
                kind: "needs-restack-to-default",
                prUrl: info.pr.url,
                prNumber: info.pr.prNumber,
                pbiId: child.id,
                repo: repo.alias,
                headBranch: info.headBranch,
                oldBaseBranch: info.baseBranch,
                newBaseBranch: repo.baseBranch,
                markReady: true,
                reason: `Confirmed parent branch \`${info.baseBranch}\` merged; rebase PR !${info.pr.prNumber} onto \`${repo.baseBranch}\`, retarget, and mark ready for review.`,
            });
        }
    }

    // 2. Determine which non-done PBIs without an open PR can start right now (root or stacked).
    const externalDoneMap = feature.resolvedExternalPredecessors ?? {};
    for (const child of feature.children) {
        if (child.isDone) continue;
        if (openPrForChild(child)) continue;

        const repo = resolveRepoForPrOrPbi(config, child.repository);
        const rawImmediate = immediateParents.get(child.id) ?? [];
        // Preserve external predecessors (not in this Feature's children) fail-closed!
        const unresolvedExternalIds = rawImmediate.filter(
            (pid) => !childById.has(pid) && externalDoneMap[pid] !== true,
        );
        if (unresolvedExternalIds.length > 0) {
            blockedPbis.push({
                pbiId: child.id,
                pbiTitle: child.title,
                repository: child.repository,
                reason: `External predecessor(s) ${unresolvedExternalIds.map((id) => `AB#${id}`).join(", ")} are unfinished or unreadable; waiting for upstream completion.`,
            });
            continue;
        }
        const unresolvedPreds = rawImmediate
            .map((pid) => childById.get(pid))
            .filter((p): p is ChildPbiState => Boolean(p && !p.isDone));

        if (unresolvedPreds.length === 0) {
            if (!repo) {
                blockedPbis.push({
                    pbiId: child.id,
                    pbiTitle: child.title,
                    repository: child.repository,
                    reason: "No target repository tag (`repo:<alias>`) on PBI.",
                });
                continue;
            }
            stackReadyPbis.push({
                pbiId: child.id,
                pbiTitle: child.title,
                repository: repo.alias,
                baseBranch: repo.baseBranch,
                repoDefaultBase: repo.baseBranch,
                stackedOnPrUrl: null,
                stackedOnPbiId: null,
                stackPosition: 1,
                stackTotal: maxChainByRepo.get(repo.alias) ?? 1,
                isPremortem: isPremortemTitle(child.title),
            });
            continue;
        }

        if (unresolvedPreds.length > 1) {
            blockedPbis.push({
                pbiId: child.id,
                pbiTitle: child.title,
                repository: child.repository,
                reason: `Diamond dependency on ${unresolvedPreds.map((p) => `AB#${p.id}`).join(", ")}; waiting for one branch to merge first.`,
            });
            continue;
        }

        const parent = unresolvedPreds[0];
        const parentOpen = openPrForChild(parent);
        if (!repo || !parent.repository) {
            blockedPbis.push({
                pbiId: child.id,
                pbiTitle: child.title,
                repository: child.repository,
                reason: `Missing repository tag on AB#${child.id} or predecessor AB#${parent.id}.`,
            });
            continue;
        }

        const isSameRepo = parent.repository.toLowerCase() === repo.alias.toLowerCase();
        if (!isSameRepo) {
            const subEdge = findSubmoduleEdge(parent.repository, repo.alias);
            if (!subEdge) {
                blockedPbis.push({
                    pbiId: child.id,
                    pbiTitle: child.title,
                    repository: repo.alias,
                    reason: `Cross-repo dependency on AB#${parent.id} (${parent.repository} -> ${repo.alias}, no git submodule link); waiting for upstream repo PR to merge.`,
                });
                continue;
            }
            if (!parentOpen) {
                blockedPbis.push({
                    pbiId: child.id,
                    pbiTitle: child.title,
                    repository: repo.alias,
                    reason: `Waiting for upstream ${parent.repository} PBI AB#${parent.id} to open its PR before pinning \`${subEdge.submodulePath}\` submodule.`,
                });
                continue;
            }
            if (!parentOpen.headSha && !parentOpen.headBranch) {
                blockedPbis.push({
                    pbiId: child.id,
                    pbiTitle: child.title,
                    repository: repo.alias,
                    reason: `Upstream ${parent.repository} PR !${parentOpen.pr.prNumber} commit SHA / branch could not be resolved yet.`,
                });
                continue;
            }
            const upstreamRepoCfg = resolveRepoForPrOrPbi(config, subEdge.upstreamRepo);
            stackReadyPbis.push({
                pbiId: child.id,
                pbiTitle: child.title,
                repository: repo.alias,
                baseBranch: repo.baseBranch,
                repoDefaultBase: repo.baseBranch,
                stackedOnPrUrl: parentOpen.pr.url,
                stackedOnPbiId: parent.id,
                stackPosition: 2,
                stackTotal: 2,
                isPremortem: isPremortemTitle(child.title),
                submodulePin: {
                    path: subEdge.submodulePath,
                    upstreamRepo: subEdge.upstreamRepo,
                    upstreamDefaultBase: upstreamRepoCfg?.baseBranch ?? "dev",
                    upstreamBranch: parentOpen.headBranch,
                    commitSha: parentOpen.headSha ?? "",
                },
            });
            continue;
        }

        if (!parentOpen) {
            blockedPbis.push({
                pbiId: child.id,
                pbiTitle: child.title,
                repository: repo.alias,
                reason: `Waiting for predecessor AB#${parent.id} to open its PR before stacking.`,
            });
            continue;
        }
        if (!parentOpen.headBranch) {
            blockedPbis.push({
                pbiId: child.id,
                pbiTitle: child.title,
                repository: repo.alias,
                reason: `Predecessor PR !${parentOpen.pr.prNumber} head branch could not be resolved yet.`,
            });
            continue;
        }

        stackReadyPbis.push({
            pbiId: child.id,
            pbiTitle: child.title,
            repository: repo.alias,
            baseBranch: parentOpen.headBranch,
            repoDefaultBase: repo.baseBranch,
            stackedOnPrUrl: parentOpen.pr.url,
            stackedOnPbiId: parent.id,
            stackPosition: sameRepoDepth(child.id),
            stackTotal: Math.max(sameRepoDepth(child.id), maxChainByRepo.get(repo.alias) ?? 2),
            isPremortem: isPremortemTitle(child.title),
            submodulePin: null,
        });
    }

    // Prefer non-premortem PBIs first, and shallower stack positions first.
    stackReadyPbis.sort(
        (a, b) => Number(a.isPremortem) - Number(b.isPremortem) || a.stackPosition - b.stackPosition || a.pbiId - b.pbiId,
    );

    return {
        featureId: feature.featureId,
        stackReadyPbis,
        blockedPbis,
        restackCandidates,
        submoduleSyncCandidates,
    };
}

/**
 * Deterministic end-to-end restack of a stacked PR:
 * 1. Squash-merge-safe rebase onto `origin/<newBaseBranch>` in an isolated worktree.
 * 2. Local Gradle/Detekt verification (unless `skipLocalVerify` is true).
 * 3. `git push --force-with-lease` to update the PR branch.
 * 4. Retarget PR base branch on ADO/GitHub and auto-mark Ready for Review when targeting default base.
 */
export async function executeRestackPr(
    options: {
        prUrl: string;
        repository?: string;
        newBaseBranch?: string;
        oldBaseBranch?: string;
        oldBaseSha?: string;
        markReady?: boolean;
        skipLocalVerify?: boolean;
    },
    deps: {
        config?: SfConfig;
        runner?: ExecRunner;
        fetchFn?: typeof globalThis.fetch;
        fetchPrSnapshotFn?: typeof fetchPrSnapshot;
        rebaseStackedPrBranchFn?: typeof rebaseStackedPrBranch;
        inspectDiffFn?: typeof inspectDiff;
        runLocalVerificationFn?: typeof runLocalVerification;
        retargetPrFn?: typeof retargetPr;
    } = {},
): Promise<RestackPrResult> {
    const config = deps.config ?? loadConfig();
    const runner = deps.runner ?? runCommand;
    const fetchPrSnapshotFn = deps.fetchPrSnapshotFn ?? fetchPrSnapshot;
    const rebaseFn = deps.rebaseStackedPrBranchFn ?? rebaseStackedPrBranch;
    const inspectDiffFn = deps.inspectDiffFn ?? inspectDiff;
    const verifyFn = deps.runLocalVerificationFn ?? runLocalVerification;
    const retargetPrFn = deps.retargetPrFn ?? retargetPr;

    const parsed = parsePrUrl(options.prUrl);
    const snap = await fetchPrSnapshotFn(config, parsed.url, runner);
    const repo = resolveRepoForPrOrPbi(config, options.repository, parsed.url);
    if (!repo) {
        throw new Error(`Could not resolve repository config for PR ${parsed.url}.`);
    }

    const headBranch = snap.headBranch;
    const oldBaseBranch = options.oldBaseBranch?.trim() || snap.baseBranch;
    const newBaseBranch = options.newBaseBranch?.trim() || repo.baseBranch;
    const isTargetingDefault = newBaseBranch.toLowerCase() === repo.baseBranch.toLowerCase();
    const markReady = options.markReady ?? isTargetingDefault;

    const rebase = await rebaseFn({
        repo,
        repoRoot: resolveRepoRoot(config, repo),
        worktreesDir: config.worktreesDir,
        headBranch,
        oldBaseBranch,
        newBaseBranch,
        oldBaseSha: options.oldBaseSha,
        prNumber: parsed.prNumber,
        runner,
    });

    if (rebase.status === "conflict") {
        return {
            status: "conflict",
            prUrl: parsed.url,
            repository: repo.alias,
            headBranch,
            headSha: rebase.headSha,
            oldBaseBranch,
            newBaseBranch,
            markedReady: false,
            conflictFiles: rebase.conflictFiles,
            verification: null,
            summary:
                `Rebase of PR !${parsed.prNumber} onto \`${newBaseBranch}\` hit conflicts in: ` +
                `${rebase.conflictFiles.join(", ") || "unknown files"}. Run /sf-watch or resolve in ${rebase.worktreePath}.`,
        };
    }

    let verification: VerificationResult | null = null;
    if (!options.skipLocalVerify) {
        const diff = await inspectDiffFn(rebase.worktreePath, rebase.newBaseSha, { runner });
        verification = await verifyFn({
            repo,
            worktreePath: rebase.worktreePath,
            changedFiles: diff.changedFiles,
            runner,
        });
        if (verification.outcome === "code-error") {
            return {
                status: "verify-failed",
                prUrl: parsed.url,
                repository: repo.alias,
                headBranch,
                headSha: rebase.headSha,
                oldBaseBranch,
                newBaseBranch,
                markedReady: false,
                conflictFiles: [],
                verification,
                summary:
                    `Rebased PR !${parsed.prNumber} onto \`${newBaseBranch}\`, but local verification failed (${verification.summary}). ` +
                    `Left unpushed in ${rebase.worktreePath} for repair.`,
            };
        }
    }

    await runOrThrow(
        "git",
        ["push", "--force-with-lease", "origin", `HEAD:refs/heads/${headBranch}`],
        { cwd: rebase.worktreePath, timeoutMs: 120_000 },
        runner,
    );

    const needsTargetChange = oldBaseBranch.toLowerCase() !== newBaseBranch.toLowerCase();
    let markedReady = false;
    if (needsTargetChange || (markReady && snap.isDraft)) {
        const ok = await retargetPrFn(
            config,
            parsed,
            { targetBranch: newBaseBranch, markReady },
            runner,
            deps.fetchFn,
        );
        if (!ok) {
            return {
                status: "retarget-failed",
                prUrl: parsed.url,
                repository: repo.alias,
                headBranch,
                headSha: rebase.headSha,
                oldBaseBranch,
                newBaseBranch,
                markedReady: false,
                conflictFiles: [],
                verification,
                summary: `Pushed rebased commit ${rebase.headSha.slice(0, 8)} to \`${headBranch}\`, but retargeting PR !${parsed.prNumber} to \`${newBaseBranch}\` failed.`,
            };
        }
        markedReady = markReady;
    }

    return {
        status: "restacked",
        prUrl: parsed.url,
        repository: repo.alias,
        headBranch,
        headSha: rebase.headSha,
        oldBaseBranch,
        newBaseBranch,
        markedReady,
        conflictFiles: [],
        verification,
        summary:
            `Rebased PR !${parsed.prNumber} (\`${rebase.headSha.slice(0, 8)}\`) onto \`${newBaseBranch}\`` +
            (needsTargetChange ? `, retargeted base from \`${oldBaseBranch}\` -> \`${newBaseBranch}\`` : "") +
            (markedReady ? ", and marked Ready for review." : "."),
    };
}

/**
 * Deterministic post-merge (or on-demand) submodule sync for a downstream Broker/MSAL/ADAL PR:
 * 1. Checks out the downstream PR branch in an isolated worktree.
 * 2. Updates `<submodulePath>` (e.g., `common`) to latest `origin/<upstreamBranch>` (default: `dev`)
 *    or a specific `commitSha` (for re-pinning to an updated open upstream PR).
 * 3. Runs local Gradle verification; on `code-error` (API drift from upstream review), returns
 *    `status: "verify-failed"` with diagnostics + `worktreePath` so Autopilot launches `sf-watch` to adapt call sites.
 * 4. Commits the updated submodule pointer (`allowSubmodulePaths`), pushes a normal forward commit
 *    (no force-push needed), and marks the PR Ready for review when bumping to the upstream default branch.
 */
export async function executeSubmoduleSync(
    options: {
        prUrl: string;
        repository?: string;
        submodulePath?: string;
        upstreamRepo?: string;
        upstreamTargetBranch?: string;
        commitSha?: string;
        upstreamPrUrl?: string;
        markReady?: boolean;
        skipLocalVerify?: boolean;
    },
    deps: {
        config?: SfConfig;
        runner?: ExecRunner;
        fetchFn?: typeof globalThis.fetch;
        fetchPrSnapshotFn?: typeof fetchPrSnapshot;
        ensurePrWorktreeFn?: typeof ensurePrWorktree;
        pinSubmoduleCommitFn?: typeof pinSubmoduleCommit;
        inspectDiffFn?: typeof inspectDiff;
        runLocalVerificationFn?: typeof runLocalVerification;
        commitSnapshotFn?: typeof commitSnapshot;
        markPrReadyFn?: typeof markPrReady;
    } = {},
): Promise<SubmoduleSyncResult> {
    const config = deps.config ?? loadConfig();
    const runner = deps.runner ?? runCommand;
    const fetchPrSnapshotFn = deps.fetchPrSnapshotFn ?? fetchPrSnapshot;
    const ensurePrWorktreeFn = deps.ensurePrWorktreeFn ?? ensurePrWorktree;
    const pinFn = deps.pinSubmoduleCommitFn ?? pinSubmoduleCommit;
    const inspectDiffFn = deps.inspectDiffFn ?? inspectDiff;
    const verifyFn = deps.runLocalVerificationFn ?? runLocalVerification;
    const commitFn = deps.commitSnapshotFn ?? commitSnapshot;
    const markReadyFn = deps.markPrReadyFn ?? markPrReady;

    const parsed = parsePrUrl(options.prUrl);
    const snap = await fetchPrSnapshotFn(config, parsed.url, runner);
    const repo = resolveRepoForPrOrPbi(config, options.repository, parsed.url);
    if (!repo) {
        throw new Error(`Could not resolve repository config for PR ${parsed.url}.`);
    }

    const upstreamAlias = options.upstreamRepo?.trim() || "common";
    const upstreamCfg = resolveRepoForPrOrPbi(config, upstreamAlias);
    const submodulePath = options.submodulePath?.trim() || findSubmoduleEdge(upstreamAlias, repo.alias)?.submodulePath || "common";
    const upstreamTargetBranch = options.upstreamTargetBranch?.trim() || upstreamCfg?.baseBranch || "dev";
    const isBumpingToDefault = !options.commitSha?.trim();
    const shouldMarkReady = options.markReady ?? isBumpingToDefault;

    const repoRoot = resolveRepoRoot(config, repo);
    const wt = await ensurePrWorktreeFn({
        repo,
        repoRoot,
        worktreesDir: config.worktreesDir,
        headBranch: snap.headBranch,
        baseBranch: snap.baseBranch || repo.baseBranch,
        prNumber: parsed.prNumber,
        runner,
    });

    const pinned = await pinFn({
        repoRoot,
        worktreePath: wt.worktreePath,
        submodulePath,
        commitSha: options.commitSha?.trim() || undefined,
        targetBranch: isBumpingToDefault ? upstreamTargetBranch : undefined,
        runner,
    });

    if (!pinned.changed) {
        let markedReady = false;
        if (shouldMarkReady && snap.isDraft) {
            const ok = await markReadyFn(config, parsed, runner, deps.fetchFn);
            if (!ok) {
                return {
                    status: "mark-ready-failed",
                    prUrl: parsed.url,
                    repository: repo.alias,
                    headBranch: snap.headBranch,
                    headSha: snap.headSha,
                    submodulePath,
                    previousSubmoduleSha: pinned.previousSha,
                    pinnedSubmoduleSha: pinned.pinnedSha,
                    markedReady: false,
                    worktreePath: wt.worktreePath,
                    verification: null,
                    diagnostics: "",
                    summary: `Submodule \`${submodulePath}\` is already at \`${pinned.pinnedSha.slice(0, 8)}\`, but marking PR !${parsed.prNumber} Ready failed.`,
                };
            }
            markedReady = true;
        }
        return {
            status: "already-up-to-date",
            prUrl: parsed.url,
            repository: repo.alias,
            headBranch: snap.headBranch,
            headSha: snap.headSha,
            submodulePath,
            previousSubmoduleSha: pinned.previousSha,
            pinnedSubmoduleSha: pinned.pinnedSha,
            markedReady,
            worktreePath: wt.worktreePath,
            verification: null,
            diagnostics: "",
            summary:
                `Submodule \`${submodulePath}\` in PR !${parsed.prNumber} is already at \`${pinned.pinnedSha.slice(0, 8)}\`` +
                (markedReady ? " and PR was marked Ready for review." : "."),
        };
    }

    let verification: VerificationResult | null = null;
    if (!options.skipLocalVerify) {
        const diff = await inspectDiffFn(wt.worktreePath, wt.baseSha, {
            allowSubmodulePaths: [submodulePath],
            runner,
        });
        verification = await verifyFn({
            repo,
            worktreePath: wt.worktreePath,
            changedFiles: diff.changedFiles,
            runner,
        });
        if (verification.outcome === "code-error") {
            return {
                status: "verify-failed",
                prUrl: parsed.url,
                repository: repo.alias,
                headBranch: snap.headBranch,
                headSha: snap.headSha,
                submodulePath,
                previousSubmoduleSha: pinned.previousSha,
                pinnedSubmoduleSha: pinned.pinnedSha,
                markedReady: false,
                worktreePath: wt.worktreePath,
                verification,
                diagnostics: verification.diagnostics,
                summary:
                    `Updated \`${submodulePath}\` submodule to \`${pinned.pinnedSha.slice(0, 8)}\`, but local verification failed (${verification.summary}). ` +
                    `Upstream API may have changed during review; run sf-watch to adapt ${repo.alias} call sites.`,
            };
        }
    }

    const refLabel = isBumpingToDefault ? `${upstreamAlias}/${upstreamTargetBranch}` : `${upstreamAlias} PR`;
    const upstreamNote = options.upstreamPrUrl ? ` (${options.upstreamPrUrl})` : "";
    const commitRes = await commitFn(
        wt.worktreePath,
        `Update ${submodulePath} submodule to ${refLabel} (${pinned.pinnedSha.slice(0, 8)})${upstreamNote}`,
        { allowSubmodulePaths: [submodulePath], runner },
    );

    await runOrThrow(
        "git",
        ["push", "origin", `HEAD:refs/heads/${snap.headBranch}`],
        { cwd: wt.worktreePath, timeoutMs: 120_000 },
        runner,
    );

    let markedReady = false;
    if (shouldMarkReady && snap.isDraft) {
        const ok = await markReadyFn(config, parsed, runner, deps.fetchFn);
        if (!ok) {
            return {
                status: "mark-ready-failed",
                prUrl: parsed.url,
                repository: repo.alias,
                headBranch: snap.headBranch,
                headSha: commitRes.sha,
                submodulePath,
                previousSubmoduleSha: pinned.previousSha,
                pinnedSubmoduleSha: pinned.pinnedSha,
                markedReady: false,
                worktreePath: wt.worktreePath,
                verification,
                diagnostics: "",
                summary: `Pushed \`${submodulePath}\` submodule update (\`${commitRes.sha.slice(0, 8)}\`), but marking PR !${parsed.prNumber} Ready failed.`,
            };
        }
        markedReady = true;
    }

    return {
        status: "synced",
        prUrl: parsed.url,
        repository: repo.alias,
        headBranch: snap.headBranch,
        headSha: commitRes.sha,
        submodulePath,
        previousSubmoduleSha: pinned.previousSha,
        pinnedSubmoduleSha: pinned.pinnedSha,
        markedReady,
        worktreePath: wt.worktreePath,
        verification,
        diagnostics: "",
        summary:
            `Updated \`${submodulePath}\` submodule in PR !${parsed.prNumber} to \`${pinned.pinnedSha.slice(0, 8)}\` (${refLabel}), ` +
            `pushed commit \`${commitRes.sha.slice(0, 8)}\`` +
            (markedReady ? ", and marked Ready for review." : "."),
    };
}
