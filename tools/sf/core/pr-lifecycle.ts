// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { createHash } from "node:crypto";
import type { SfConfig } from "./config.ts";
import { runCommand, type ExecRunner } from "./exec.ts";
import { inspectFeatureLive, type ChildPbiState, type FeatureLiveState } from "./feature-state.ts";
import { planFeatureStack, type FeatureStackPlan } from "./pr-stack.ts";
import {
    fetchPrSnapshot,
    isLikelyBotAuthor,
    type PrApprovalSummary,
    type PrCheckStatus,
    type PrSnapshot,
} from "./providers.ts";
import type { PrLifecycleRecord, RunStore } from "./store.ts";

export type PrLifecyclePhase =
    | "ci-running"
    | "ci-failed"
    | "ci-infra-flake"
    | "human-comments"
    | "bot-comments"
    | "merge-conflict"
    | "awaiting-approval"
    | "approved-ready-to-merge"
    | "merged"
    | "closed";

export interface PrLifecycleSummary {
    prUrl: string;
    prNumber: number;
    title: string;
    state: string;
    isDraft: boolean;
    headSha: string;
    headBranch: string;
    baseBranch: string;
    phase: PrLifecyclePhase;
    fingerprint: string;
    readyToMerge: boolean;
    humanThreadCount: number;
    botThreadCount: number;
    humanAuthors: string[];
    failedPrChecks: string[];
    infraOnlyFailedChecks: string[];
    inProgressChecks: string[];
    approvedBy: string[];
    changesRequestedBy: string[];
    requiredApprovalsMet: boolean;
    summary: string;
}

export interface PrPulseEntry {
    prUrl: string;
    pbiId: number | null;
    repo: string | null;
    lifecycle: PrLifecycleSummary;
    previousPhase: string | null;
    changed: boolean;
    unhandled: boolean;
}

export type FeaturePulseAction =
    | {
        kind: "run-watch";
        prUrl: string;
        pbiId: number | null;
        repo: string | null;
        phase: PrLifecyclePhase;
        hasHumanComments: boolean;
        humanPolicy: "auto-tactical-escalate-design";
        fingerprint: string;
        reason: string;
        command: string;
    }
    | {
        kind: "notify-ready-to-merge";
        prUrl: string;
        pbiId: number | null;
        repo: string | null;
        approvedBy: string[];
        headSha: string;
        reason: string;
    }
    | {
        kind: "escalate-to-owner";
        prUrl: string;
        pbiId: number | null;
        repo: string | null;
        phase: PrLifecyclePhase;
        fingerprint: string;
        reason: string;
    }
    | {
        kind: "restack-pr";
        prUrl: string;
        pbiId: number | null;
        repo: string;
        headBranch: string;
        oldBaseBranch: string;
        newBaseBranch: string;
        markReady: boolean;
        reason: string;
        command: string;
    }
    | {
        kind: "sync-submodule";
        prUrl: string;
        pbiId: number | null;
        repo: string;
        headBranch: string;
        submodulePath: string;
        upstreamRepo: string;
        upstreamDefaultBase: string;
        upstreamPrUrl: string | null;
        markReady: boolean;
        reason: string;
        command: string;
    }
    | {
        kind: "start-next-pbi";
        pbiId: number;
        pbiTitle: string;
        repository: string | null;
        baseBranch?: string;
        stackedOnPrUrl?: string | null;
        stackedOnPbiId?: number | null;
        stackPosition?: number;
        stackTotal?: number;
        submodulePinPath?: string;
        submodulePinSha?: string;
        submodulePinBranch?: string;
        submoduleUpstreamRepo?: string;
        publishMode: "draft";
        mergedPrUrls: string[];
        reason: string;
        command: string;
    }
    | {
        kind: "feature-complete";
        reason: string;
        clearAutomation: true;
    }
    | {
        kind: "noop";
        reason: string;
    };

export interface FeaturePulseResult {
    featureId: number;
    title: string;
    stage: FeatureLiveState["stage"];
    stackMode: boolean;
    checkedAt: string;
    prs: PrPulseEntry[];
    newlyMergedPrUrls: string[];
    readyPbis: Array<{ id: number; title: string; repository: string | null }>;
    stackPlan: FeatureStackPlan;
    recommendedAction: FeaturePulseAction;
}

const HUMAN_POLICY_ONLY_RE =
    /^(?:required reviewers|minimum number of reviewers|comment requirements|require a merge strategy|proof of presence|status)$/i;

const INFRA_FLAKE_EXCERPT_RE =
    /(?:GetTestRunSummaryAsync|Run summary is not available|TF400898|503 Service Unavailable|Base branch coverage report)/i;

function isInfraOnlyCiFailure(check: PrCheckStatus): boolean {
    const failedJobs = check.failedJobs ?? [];
    if (failedJobs.length > 0 && failedJobs.every((j) => /base branch coverage report/i.test(j))) {
        return true;
    }
    if (
        check.diagnosticExcerpt &&
        INFRA_FLAKE_EXCERPT_RE.test(check.diagnosticExcerpt) &&
        !/\b(Compilation error|Detekt|Checkstyle|MissingDefaultResource|FAILED\s*$)/im.test(check.diagnosticExcerpt)
    ) {
        return true;
    }
    return false;
}

function isCheckRunning(c: PrCheckStatus): boolean {
    const st = (c.status || "").toLowerCase();
    const conc = (c.conclusion || "").toLowerCase();
    return (
        st === "running" ||
        st === "in_progress" ||
        st === "queued" ||
        st === "pending" ||
        conc === "running" ||
        conc === "queued"
    );
}

function isCheckFailed(c: PrCheckStatus): boolean {
    const conc = (c.conclusion || "").toLowerCase();
    return (
        conc === "failure" ||
        conc === "failed" ||
        conc === "rejected" ||
        conc === "broken" ||
        conc === "cancelled" ||
        conc === "canceled" ||
        conc === "timed_out" ||
        conc === "action_required" ||
        conc === "startup_failure"
    );
}

function defaultApproval(): PrApprovalSummary {
    return {
        decision: "unknown",
        approvedBy: [],
        changesRequestedBy: [],
        requiredApprovalsMet: false,
    };
}

/**
 * Pure deterministic PR lifecycle state derivation (0 I/O, 0 AI credits).
 * Computes both the human-readable phase and a stable fingerprint so polling
 * detects genuine deltas (new human comments, follow-up replies, approval, merge).
 */
export function derivePrLifecycle(snapshot: PrSnapshot): PrLifecycleSummary {
    const rawState = (snapshot.state || "").trim().toLowerCase();
    const approval = snapshot.approval ?? defaultApproval();

    const automatedChecks = snapshot.checks.filter((c) => {
        const name = (c.name || "").trim();
        return Boolean(name) && !HUMAN_POLICY_ONLY_RE.test(name);
    });

    const inProgressChecks = automatedChecks.filter(isCheckRunning).map((c) => c.name);
    const failedAll = automatedChecks.filter(isCheckFailed);
    const infraOnlyFailedChecks = failedAll.filter(isInfraOnlyCiFailure).map((c) => c.name);
    const failedPrChecks = failedAll.filter((c) => !isInfraOnlyCiFailure(c)).map((c) => c.name);

    const humanThreads = snapshot.unresolvedThreads.filter(
        (t) => !(t.isBot ?? isLikelyBotAuthor(t.author)),
    );
    const botThreads = snapshot.unresolvedThreads.filter(
        (t) => t.isBot ?? isLikelyBotAuthor(t.author),
    );
    const humanAuthors = [...new Set(humanThreads.map((t) => t.author))];
    const hasConflict = /conflict/i.test(snapshot.mergeable || "");

    let phase: PrLifecyclePhase;
    let readyToMerge = false;
    let summary: string;

    if (rawState === "merged" || rawState === "completed") {
        phase = "merged";
        summary = `PR !${snapshot.parsed.prNumber} is merged.`;
    } else if (rawState === "closed" || rawState === "abandoned") {
        phase = "closed";
        summary = `PR !${snapshot.parsed.prNumber} is closed (${rawState}).`;
    } else if (hasConflict) {
        phase = "merge-conflict";
        summary = `PR !${snapshot.parsed.prNumber} has merge conflicts with ${snapshot.baseBranch}.`;
    } else if (failedPrChecks.length > 0) {
        phase = "ci-failed";
        summary = `CI failed on PR !${snapshot.parsed.prNumber}: ${failedPrChecks.join(", ")}.`;
    } else if (inProgressChecks.length > 0 && humanThreads.length === 0 && botThreads.length === 0) {
        phase = "ci-running";
        summary = `CI running on PR !${snapshot.parsed.prNumber}: ${inProgressChecks.join(", ")}.`;
    } else if (humanThreads.length > 0) {
        phase = "human-comments";
        summary = `${humanThreads.length} unresolved human comment(s) from ${humanAuthors.join(", ")}.`;
    } else if (botThreads.length > 0) {
        phase = "bot-comments";
        summary = `${botThreads.length} unresolved automated review thread(s).`;
    } else if (inProgressChecks.length > 0) {
        phase = "ci-running";
        summary = `CI running on PR !${snapshot.parsed.prNumber}: ${inProgressChecks.join(", ")}.`;
    } else if (infraOnlyFailedChecks.length > 0) {
        phase = "ci-infra-flake";
        summary = `Non-PR CI flake/base-branch issue on PR !${snapshot.parsed.prNumber}: ${infraOnlyFailedChecks.join(", ")}.`;
    } else if (!snapshot.isDraft && approval.decision === "approved" && approval.requiredApprovalsMet) {
        phase = "approved-ready-to-merge";
        readyToMerge = true;
        const who = approval.approvedBy.length > 0 ? ` by ${approval.approvedBy.join(", ")}` : "";
        summary = `PR !${snapshot.parsed.prNumber} approved${who} with green CI and 0 open threads. Ready for your merge.`;
    } else if (snapshot.isDraft) {
        phase = "awaiting-approval";
        summary = `Draft PR !${snapshot.parsed.prNumber} is green with 0 open threads; mark ready for review when ready.`;
    } else {
        phase = "awaiting-approval";
        summary = approval.changesRequestedBy.length > 0
            ? `Waiting on re-approval from ${approval.changesRequestedBy.join(", ")}.`
            : `CI green with 0 open threads; waiting on human reviewer approval.`;
    }

    const threadSig = snapshot.unresolvedThreads
        .map((t) => `${t.id}:${t.lastUpdatedAt ?? ""}`)
        .sort();

    const fingerprint = createHash("sha256")
        .update(
            JSON.stringify({
                state: rawState,
                isDraft: snapshot.isDraft,
                headSha: snapshot.headSha,
                mergeable: snapshot.mergeable,
                phase,
                approvalDecision: approval.decision,
                requiredApprovalsMet: approval.requiredApprovalsMet,
                approvedBy: [...approval.approvedBy].sort(),
                failedPrChecks: [...failedPrChecks].sort(),
                infraOnlyFailedChecks: [...infraOnlyFailedChecks].sort(),
                threads: threadSig,
            }),
        )
        .digest("hex")
        .slice(0, 16);

    return {
        prUrl: snapshot.parsed.url,
        prNumber: snapshot.parsed.prNumber,
        title: snapshot.title,
        state: snapshot.state,
        isDraft: snapshot.isDraft,
        headSha: snapshot.headSha,
        headBranch: snapshot.headBranch,
        baseBranch: snapshot.baseBranch,
        phase,
        fingerprint,
        readyToMerge,
        humanThreadCount: humanThreads.length,
        botThreadCount: botThreads.length,
        humanAuthors,
        failedPrChecks,
        infraOnlyFailedChecks,
        inProgressChecks,
        approvedBy: approval.approvedBy,
        changesRequestedBy: approval.changesRequestedBy,
        requiredApprovalsMet: approval.requiredApprovalsMet,
        summary,
    };
}

function isPremortemPbi(pbi: ChildPbiState): boolean {
    return /\bpre[-\s]?mortem\b/i.test(pbi.title);
}

/**
 * Evaluate a Feature's full PR + PBI lifecycle (0 AI credits), persist deltas in `sf.sqlite`,
 * and return the single deterministic next action for `/sf <featureId> autopilot` or the Dashboard.
 */
export async function evaluateFeaturePulse(
    config: SfConfig,
    store: RunStore,
    featureId: number,
    deps: {
        runner?: ExecRunner;
        stackMode?: boolean;
        inspectFeatureLiveFn?: typeof inspectFeatureLive;
        fetchPrSnapshotFn?: typeof fetchPrSnapshot;
    } = {},
): Promise<FeaturePulseResult> {
    const runner = deps.runner ?? runCommand;
    const inspectFeatureLiveFn = deps.inspectFeatureLiveFn ?? inspectFeatureLive;
    const fetchPrSnapshotFn = deps.fetchPrSnapshotFn ?? fetchPrSnapshot;
    const checkedAt = new Date().toISOString();

    if (typeof deps.stackMode === "boolean") {
        store.setFeatureStackMode(featureId, deps.stackMode);
    }
    const stackMode = typeof deps.stackMode === "boolean"
        ? deps.stackMode
        : store.getFeatureStackMode(featureId);

    const feature = await inspectFeatureLiveFn(config, featureId, { runner });

    // Map every open code PR to its owning PBI & repository.
    const prTargets = new Map<string, { pbiId: number | null; repo: string | null }>();
    for (const child of feature.children) {
        for (const pr of child.linkedPrs) {
            const st = (pr.state || "").toLowerCase();
            if (st === "open" || st === "active") {
                prTargets.set(pr.url, { pbiId: child.id, repo: child.repository });
            }
        }
    }

    // Also inspect any previously active tracked PR for this feature so we detect merge transitions!
    const existingRows = store.listPrLifecycles(String(featureId), 50);
    const prevByUrl = new Map<string, PrLifecycleRecord>(existingRows.map((r) => [r.prUrl, r]));
    for (const row of existingRows) {
        if (row.phase !== "merged" && row.phase !== "closed" && !prTargets.has(row.prUrl)) {
            prTargets.set(row.prUrl, {
                pbiId: row.pbiId ? Number(row.pbiId) : null,
                repo: row.repo,
            });
        }
    }

    const prs: PrPulseEntry[] = [];
    const newlyMergedPrUrls: string[] = [];
    const liveSnapshotsByUrl = new Map<string, PrSnapshot>();

    for (const [prUrl, meta] of prTargets.entries()) {
        try {
            const snap = await fetchPrSnapshotFn(config, prUrl, runner);
            liveSnapshotsByUrl.set(prUrl, snap);
            const lifecycle = derivePrLifecycle(snap);
            const prev = prevByUrl.get(prUrl) ?? null;
            const changed = !prev || prev.fingerprint !== lifecycle.fingerprint;
            const unhandled = !prev || prev.lastHandledFingerprint !== lifecycle.fingerprint;

            store.upsertPrLifecycle({
                prUrl,
                featureId: String(featureId),
                pbiId: meta.pbiId ? String(meta.pbiId) : null,
                repo: meta.repo,
                phase: lifecycle.phase,
                fingerprint: lifecycle.fingerprint,
                headSha: lifecycle.headSha,
                summary: lifecycle.summary,
                payload: lifecycle as unknown as Record<string, unknown>,
            });

            if (lifecycle.phase === "merged" && prev && prev.phase !== "merged") {
                newlyMergedPrUrls.push(prUrl);
            }

            prs.push({
                prUrl,
                pbiId: meta.pbiId,
                repo: meta.repo,
                lifecycle,
                previousPhase: prev?.phase ?? null,
                changed,
                unhandled,
            });
        } catch {
            // Skip transient single-PR read error; keep evaluating other PRs & PBIs.
        }
    }

    const stackPlan = planFeatureStack(feature, config, liveSnapshotsByUrl);
    const stackedOpenUrls = new Set(stackPlan.restackCandidates.map((c) => c.prUrl));
    const waitingUpstreamSubmoduleUrls = new Set(
        stackPlan.submoduleSyncCandidates
            .filter((c) => c.kind === "waiting-upstream-merge")
            .map((c) => c.prUrl),
    );

    const makeResult = (recommendedAction: FeaturePulseAction): FeaturePulseResult => ({
        featureId,
        title: feature.title,
        stage: feature.stage,
        stackMode,
        checkedAt,
        prs,
        newlyMergedPrUrls,
        readyPbis: feature.readyPbis.map((p) => ({ id: p.id, title: p.title, repository: p.repository })),
        stackPlan,
        recommendedAction,
    });

    // Active runs in sf.sqlite for this feature prevent duplicate concurrent sf-watch / sf-code launches.
    const activeRuns = store
        .listRuns({ featureId: String(featureId), status: "running", limit: 20 });
    const activeWatchUrls = new Set(activeRuns.filter((r) => r.workflow === "sf-watch" && r.prUrl).map((r) => r.prUrl!));
    const activeCodePbiIds = new Set(activeRuns.filter((r) => r.workflow === "sf-code" && r.pbiId).map((r) => Number(r.pbiId)));

    // 0a. Same-repo stacked PR whose parent PR merged -> rebase onto default base, retarget & mark Ready!
    const needsRestack = stackPlan.restackCandidates.find((c) => c.kind === "needs-restack-to-default");
    if (needsRestack) {
        return makeResult({
            kind: "restack-pr",
            prUrl: needsRestack.prUrl,
            pbiId: needsRestack.pbiId,
            repo: needsRestack.repo,
            headBranch: needsRestack.headBranch,
            oldBaseBranch: needsRestack.oldBaseBranch,
            newBaseBranch: needsRestack.newBaseBranch,
            markReady: needsRestack.markReady,
            reason: needsRestack.reason,
            command: `sf_restack_pr(prUrl: "${needsRestack.prUrl}", newBaseBranch: "${needsRestack.newBaseBranch}", markReady: true)`,
        });
    }

    // 0b. Cross-repo submodule-stacked PR whose upstream PR (e.g., common) merged -> bump submodule to origin/dev & mark Ready!
    const needsSubmoduleBump = stackPlan.submoduleSyncCandidates.find((c) => {
        if (c.kind !== "needs-submodule-bump-to-default") return false;
        const prev = prevByUrl.get(c.prUrl);
        return !prev?.submoduleSyncedSha;
    });
    if (needsSubmoduleBump) {
        return makeResult({
            kind: "sync-submodule",
            prUrl: needsSubmoduleBump.prUrl,
            pbiId: needsSubmoduleBump.pbiId,
            repo: needsSubmoduleBump.repo,
            headBranch: needsSubmoduleBump.headBranch,
            submodulePath: needsSubmoduleBump.submodulePath,
            upstreamRepo: needsSubmoduleBump.upstreamRepo,
            upstreamDefaultBase: needsSubmoduleBump.upstreamDefaultBase,
            upstreamPrUrl: needsSubmoduleBump.upstreamPrUrl,
            markReady: needsSubmoduleBump.markReady,
            reason: needsSubmoduleBump.reason,
            command: `sf_sync_submodule(prUrl: "${needsSubmoduleBump.prUrl}", submodulePath: "${needsSubmoduleBump.submodulePath}", upstreamTargetBranch: "${needsSubmoduleBump.upstreamDefaultBase}", markReady: true)`,
        });
    }

    // 1. Actionable PR needing tactical watch/repair (prefer root/default-base PRs first;
    // still respond to human comments on stacked child PRs).
    const isActionablePhase = (p: PrLifecyclePhase): boolean =>
        p === "human-comments" || p === "bot-comments" || p === "ci-failed" || p === "merge-conflict";
    const actionablePr =
        prs.find(
            (entry) =>
                entry.unhandled &&
                !activeWatchUrls.has(entry.prUrl) &&
                !stackedOpenUrls.has(entry.prUrl) &&
                isActionablePhase(entry.lifecycle.phase),
        ) ??
        prs.find(
            (entry) =>
                entry.unhandled &&
                !activeWatchUrls.has(entry.prUrl) &&
                entry.lifecycle.phase === "human-comments",
        );

    if (actionablePr) {
        const hasHuman = actionablePr.lifecycle.humanThreadCount > 0;
        return makeResult({
            kind: "run-watch",
            prUrl: actionablePr.prUrl,
            pbiId: actionablePr.pbiId,
            repo: actionablePr.repo,
            phase: actionablePr.lifecycle.phase,
            hasHumanComments: hasHuman,
            humanPolicy: "auto-tactical-escalate-design",
            fingerprint: actionablePr.lifecycle.fingerprint,
            reason: actionablePr.lifecycle.summary,
            command: `/sf-watch prUrl:${actionablePr.prUrl}`,
        });
    }

    // 2. Newly approved & ready for human merge (default-base PRs whose upstream submodule PR is already merged!)
    const readyMergePr = prs.find((entry) => {
        if (stackedOpenUrls.has(entry.prUrl) || waitingUpstreamSubmoduleUrls.has(entry.prUrl)) return false;
        if (entry.lifecycle.phase !== "approved-ready-to-merge") return false;
        const prev = prevByUrl.get(entry.prUrl);
        return !(
            prev &&
            prev.lastNotifiedPhase === "approved-ready-to-merge" &&
            prev.lastNotifiedHeadSha === entry.lifecycle.headSha
        );
    });

    if (readyMergePr) {
        store.markPrLifecycleNotified(
            readyMergePr.prUrl,
            "approved-ready-to-merge",
            readyMergePr.lifecycle.headSha,
        );
        return makeResult({
            kind: "notify-ready-to-merge",
            prUrl: readyMergePr.prUrl,
            pbiId: readyMergePr.pbiId,
            repo: readyMergePr.repo,
            approvedBy: readyMergePr.lifecycle.approvedBy,
            headSha: readyMergePr.lifecycle.headSha,
            reason: readyMergePr.lifecycle.summary,
        });
    }

    // 3. Non-PR CI infra flake / base-branch failure (escalate once per fingerprint)
    const infraFlakePr = prs.find(
        (entry) => !stackedOpenUrls.has(entry.prUrl) && entry.unhandled && entry.lifecycle.phase === "ci-infra-flake",
    );
    if (infraFlakePr) {
        store.markPrLifecycleHandled(infraFlakePr.prUrl, infraFlakePr.lifecycle.fingerprint);
        return makeResult({
            kind: "escalate-to-owner",
            prUrl: infraFlakePr.prUrl,
            pbiId: infraFlakePr.pbiId,
            repo: infraFlakePr.repo,
            phase: infraFlakePr.lifecycle.phase,
            fingerprint: infraFlakePr.lifecycle.fingerprint,
            reason: infraFlakePr.lifecycle.summary,
        });
    }

    // 4. Advance automatically to the next PBI:
    //    - In stackMode: start same-repo child PBIs immediately once their predecessor PR is open (stacked Draft PR!).
    //    - In sequential mode: start once predecessor PRs are merged (standard `feature.readyPbis`).
    if (stackMode) {
        const nextStacked = stackPlan.stackReadyPbis.find((p) => !activeCodePbiIds.has(p.pbiId));
        if (nextStacked) {
            const subPin = nextStacked.submodulePin ?? null;
            const isSameRepoStacked = Boolean(nextStacked.stackedOnPrUrl && !subPin);
            const stackNote = subPin
                ? `Cross-repo submodule stack (pin \`${subPin.path}\` to ${subPin.upstreamRepo} PR commit \`${(subPin.commitSha || subPin.upstreamBranch).slice(0, 10)}\`) — `
                : isSameRepoStacked
                    ? `Stacked (${nextStacked.stackPosition}/${nextStacked.stackTotal}) on ${nextStacked.stackedOnPrUrl} (base \`${nextStacked.baseBranch}\`) — `
                    : "";
            const cmdParts = [
                `/sf-code featureId:${featureId} pbiId:${nextStacked.pbiId} repository:${nextStacked.repository} publishMode:draft`,
            ];
            if (isSameRepoStacked) {
                cmdParts.push(`baseBranch:${nextStacked.baseBranch}`, `stackedOnPrUrl:${nextStacked.stackedOnPrUrl}`);
            } else if (subPin) {
                cmdParts.push(
                    `stackedOnPrUrl:${nextStacked.stackedOnPrUrl}`,
                    `submodulePinPath:${subPin.path}`,
                    ...(subPin.commitSha ? [`submodulePinSha:${subPin.commitSha}`] : []),
                    ...(subPin.upstreamBranch ? [`submodulePinBranch:${subPin.upstreamBranch}`] : []),
                    `submoduleUpstreamRepo:${subPin.upstreamRepo}`,
                );
            }
            return makeResult({
                kind: "start-next-pbi",
                pbiId: nextStacked.pbiId,
                pbiTitle: nextStacked.pbiTitle,
                repository: nextStacked.repository,
                baseBranch: nextStacked.baseBranch,
                stackedOnPrUrl: nextStacked.stackedOnPrUrl,
                stackedOnPbiId: nextStacked.stackedOnPbiId,
                stackPosition: nextStacked.stackPosition,
                stackTotal: nextStacked.stackTotal,
                ...(subPin
                    ? {
                        submodulePinPath: subPin.path,
                        submodulePinSha: subPin.commitSha,
                        submodulePinBranch: subPin.upstreamBranch,
                        submoduleUpstreamRepo: subPin.upstreamRepo,
                    }
                    : {}),
                publishMode: "draft",
                mergedPrUrls: newlyMergedPrUrls,
                reason: `${stackNote}PBI AB#${nextStacked.pbiId} ("${nextStacked.pbiTitle}") is ready to code as a Draft PR.`,
                command: cmdParts.join(" "),
            });
        }
    } else {
        const eligibleReadyPbis = feature.readyPbis
            .filter((p) => !activeCodePbiIds.has(p.id))
            .sort((a, b) => Number(isPremortemPbi(a)) - Number(isPremortemPbi(b)));

        if (eligibleReadyPbis.length > 0) {
            const nextPbi = eligibleReadyPbis[0];
            const repoArg = nextPbi.repository ? ` repository:${nextPbi.repository}` : "";
            const mergedNote =
                newlyMergedPrUrls.length > 0
                    ? `Predecessor PR merged (${newlyMergedPrUrls.join(", ")}); `
                    : "";
            return makeResult({
                kind: "start-next-pbi",
                pbiId: nextPbi.id,
                pbiTitle: nextPbi.title,
                repository: nextPbi.repository,
                publishMode: "draft",
                mergedPrUrls: newlyMergedPrUrls,
                reason: `${mergedNote}PBI AB#${nextPbi.id} ("${nextPbi.title}") is unblocked and ready to implement as a Draft PR.`,
                command: `/sf-code featureId:${featureId} pbiId:${nextPbi.id}${repoArg} publishMode:draft`,
            });
        }
    }

    // 5. All PBIs complete -> clear automation cleanly!
    if (feature.stage === "complete") {
        return makeResult({
            kind: "feature-complete",
            reason: `All ${feature.children.length} child PBI(s) under Feature AB#${featureId} are completed/merged.`,
            clearAutomation: true,
        });
    }

    const waitReason = prs.length > 0
        ? prs.map((p) => `!${p.lifecycle.prNumber}: ${p.lifecycle.summary}`).join(" | ")
        : feature.summary;
    return makeResult({
        kind: "noop",
        reason: waitReason,
    });
}
