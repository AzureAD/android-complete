// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import type {
    CurrentUserIdentity,
    EnrichedRunSummary,
    FeatureGroupSummary,
    FeatureLiveState,
    RunStatus,
    WorkflowKind,
} from "../types";

export interface UnifiedFeature {
    id: string;
    kind: "ado" | "local" | "hybrid";
    title: string;
    featureId: number | null;
    ado: FeatureLiveState | null;
    localGroup: FeatureGroupSummary | null;
    runs: EnrichedRunSummary[];
    stages: Record<WorkflowKind, EnrichedRunSummary[]>;
    repos: string[];
    statusLabel: string;
    statusTone: "indigo" | "violet" | "cyan" | "emerald" | "amber" | "rose" | "slate";
    activeRunStatus: RunStatus | null;
    isComplete: boolean;
    hasLocal: boolean;
    isMine: boolean;
    totalCredits: number;
    totalDurationMs: number;
    totalSubagents: number;
    sortKey: string;
}

function personMatchesUser(
    name: string | null | undefined,
    email: string | null | undefined,
    user: CurrentUserIdentity | null | undefined,
): boolean {
    if (!user || (!user.name && !user.email)) return false;
    const uEmail = (user.email || "").trim().toLowerCase();
    const uName = (user.name || "").trim().toLowerCase();
    const uAlias = uEmail.includes("@") ? uEmail.split("@")[0] : "";
    const pEmail = (email || "").trim().toLowerCase();
    const pName = (name || "").trim().toLowerCase();

    if (uEmail && pEmail && uEmail === pEmail) return true;
    if (uEmail && pName && pName.includes(uEmail)) return true;
    if (uName && pName) {
        if (uName === pName) return true;
        // Handle git config short first name (e.g. "Shahzaib") paired with matching email domain/prefix
        const uParts = uName.split(/\s+/).filter(Boolean);
        const pParts = pName.split(/\s+/).filter(Boolean);
        if (uParts.length === 1 && pParts[0] === uParts[0] && uAlias && (pEmail.includes(uParts[0]) || uAlias.includes(pParts[0]))) {
            return true;
        }
    }
    return false;
}

function isFeatureMine(
    ado: FeatureLiveState,
    hasLocal: boolean,
    user: CurrentUserIdentity | null | undefined,
    pinnedIds: ReadonlySet<number>,
): boolean {
    if (hasLocal) return true;
    if (pinnedIds.has(ado.featureId)) return true;
    if (personMatchesUser(ado.assignedTo, ado.assignedToEmail, user)) return true;
    if (ado.children.some((c) => personMatchesUser(c.assignedTo, c.assignedToEmail, user))) return true;
    if (ado.designPrs.some((p) => personMatchesUser(p.createdBy, p.createdByEmail, user))) return true;
    if (ado.openCodePrs.some((p) => personMatchesUser(p.createdBy, p.createdByEmail, user))) return true;
    return false;
}

function emptyStages(): Record<WorkflowKind, EnrichedRunSummary[]> {
    return {
        "sf-design": [],
        "sf-plan": [],
        "sf-code": [],
        "sf-watch": [],
        "sf-retire": [],
    };
}

function adoStageInfo(stage: FeatureLiveState["stage"]): { label: string; tone: UnifiedFeature["statusTone"] } {
    switch (stage) {
        case "needs-design":
            return { label: "Needs Design", tone: "amber" };
        case "design-in-review":
            return { label: "Design Review", tone: "violet" };
        case "needs-plan":
            return { label: "Needs Plan", tone: "amber" };
        case "ready-to-code":
            return { label: "Ready to Code", tone: "indigo" };
        case "watching-prs":
            return { label: "Watching PRs", tone: "cyan" };
        case "complete":
            return { label: "Complete", tone: "emerald" };
        default:
            return { label: stage, tone: "slate" };
    }
}

function localStatusInfo(status: RunStatus): { label: string; tone: UnifiedFeature["statusTone"] } {
    switch (status) {
        case "running":
            return { label: "Running", tone: "cyan" };
        case "paused":
            return { label: "Awaiting Approval", tone: "amber" };
        case "failed":
            return { label: "Failed", tone: "rose" };
        case "completed":
            return { label: "Completed", tone: "emerald" };
        default:
            return { label: status, tone: "slate" };
    }
}

/**
 * Unify ADO Team Features and Local Feature Run Groups into one coherent list,
 * merged seamlessly by ADO Feature ID so engineers never have to hunt across two tabs.
 */
export function buildUnifiedFeatures(
    adoFeatures: readonly FeatureLiveState[],
    featureGroups: readonly FeatureGroupSummary[],
    allRuns: readonly EnrichedRunSummary[],
    currentUser: CurrentUserIdentity | null = null,
    pinnedIds: ReadonlySet<number> = new Set(),
): UnifiedFeature[] {
    const groupByAdoId = new Map<number, FeatureGroupSummary>();
    const localOnlyGroups: FeatureGroupSummary[] = [];

    for (const g of featureGroups) {
        const num = g.featureId ? Number(g.featureId) : NaN;
        if (Number.isSafeInteger(num) && num > 0) {
            groupByAdoId.set(num, g);
        } else {
            localOnlyGroups.push(g);
        }
    }

    const runsById = new Map(allRuns.map((r) => [r.id, r]));
    const consumedGroupKeys = new Set<string>();
    const unified: UnifiedFeature[] = [];

    const normUrl = (u: string | null | undefined): string => (u || "").trim().replace(/\/+$/, "").toLowerCase();
    const pbiFromBranch = (b: string | null | undefined): number | null => {
        const m = (b || "").trim().match(/(?:^|\/)pbi-(\d+)\b/i);
        return m ? Number(m[1]) : null;
    };

    const mergeFeatureGroups = (matched: FeatureGroupSummary[]): FeatureGroupSummary | null => {
        if (matched.length === 0) return null;
        if (matched.length === 1) return matched[0];
        const stages = emptyStages();
        const runIds: string[] = [];
        const repoSet = new Set<string>();
        let totalDurationMs = 0;
        let totalCredits = 0;
        let totalSubagents = 0;
        let startedAt = matched[0].startedAt;
        let updatedAt = matched[0].updatedAt;
        const wfPriority: WorkflowKind[] = ["sf-watch", "sf-code", "sf-retire", "sf-plan", "sf-design"];

        for (const g of matched) {
            for (const wf of wfPriority) {
                stages[wf].push(...(g.stages[wf] || []));
            }
            for (const id of g.runIds) {
                if (!runIds.includes(id)) runIds.push(id);
            }
            for (const repo of g.repos) repoSet.add(repo);
            totalDurationMs += g.totalDurationMs;
            totalCredits += g.totalCredits;
            totalSubagents += g.totalSubagents;
            if (g.startedAt < startedAt) startedAt = g.startedAt;
            if (g.updatedAt > updatedAt) updatedAt = g.updatedAt;
        }
        for (const wf of wfPriority) {
            stages[wf].sort((a, b) => b.startedAt.localeCompare(a.startedAt));
        }

        const primary = matched[0];
        const status: RunStatus = matched.some((g) => g.status === "running")
            ? "running"
            : matched.some((g) => g.status === "failed")
              ? "failed"
              : matched.some((g) => g.status === "paused")
                ? "paused"
                : primary.status;
        const latestWorkflow: WorkflowKind =
            wfPriority.find((wf) => stages[wf].length > 0) || primary.latestWorkflow;

        return {
            ...primary,
            repos: [...repoSet].sort(),
            status,
            latestWorkflow,
            runCount: runIds.length,
            totalDurationMs,
            totalCredits: Math.round(totalCredits * 100) / 100,
            totalSubagents,
            startedAt,
            updatedAt,
            runIds,
            stages,
        };
    };

    // 1. All ADO features (enriched with any matching local feature group — by Feature ID, PR URL, or child PBI ID)
    for (const f of adoFeatures) {
        const matchedGroups: FeatureGroupSummary[] = [];
        const directGrp = groupByAdoId.get(f.featureId) || null;
        if (directGrp) {
            matchedGroups.push(directGrp);
            consumedGroupKeys.add(directGrp.key);
        }

        // Also absorb local-only groups (e.g., standalone /sf-watch runs on a teammate's PR) whose
        // PR URL or PBI ID matches this ADO Feature's PRs or child PBIs.
        const featurePrUrls = new Set<string>();
        for (const p of f.designPrs) featurePrUrls.add(normUrl(p.url));
        for (const p of f.openCodePrs) featurePrUrls.add(normUrl(p.url));
        const childPbiIds = new Set<number>();
        for (const c of f.children) {
            childPbiIds.add(c.id);
            for (const p of c.linkedPrs) featurePrUrls.add(normUrl(p.url));
        }

        for (const lg of localOnlyGroups) {
            if (consumedGroupKeys.has(lg.key)) continue;
            const lgRuns = lg.runIds.map((id) => runsById.get(id)).filter((r): r is EnrichedRunSummary => Boolean(r));
            const matchesFeature = lgRuns.some((r) => {
                if (r.prUrl && featurePrUrls.has(normUrl(r.prUrl))) return true;
                const pid = r.pbiId ? Number(r.pbiId) : pbiFromBranch(r.branch);
                return Boolean(pid && childPbiIds.has(pid));
            });
            if (matchesFeature) {
                matchedGroups.push(lg);
                consumedGroupKeys.add(lg.key);
            }
        }

        const grp = mergeFeatureGroups(matchedGroups);

        const stages = grp ? grp.stages : emptyStages();
        const runs = grp
            ? grp.runIds.map((id) => runsById.get(id)).filter((r): r is EnrichedRunSummary => Boolean(r))
            : [];

        const repoSet = new Set<string>(grp?.repos ?? []);
        for (const c of f.children) {
            if (c.repository) repoSet.add(c.repository);
        }

        const runningOrAttention = grp && (grp.status === "running" || grp.status === "paused" || grp.status === "failed")
            ? grp.status
            : null;
        const st = runningOrAttention ? localStatusInfo(runningOrAttention) : adoStageInfo(f.stage);

        const hasLivePrs = f.designPrs.length > 0 || f.openCodePrs.length > 0;
        const priority = runningOrAttention
            ? "0"
            : grp || hasLivePrs
              ? "1"
              : f.stage === "complete"
                ? "3"
                : "2";
        const recency = grp?.updatedAt || f.changedDate || String(f.featureId).padStart(12, "0");

        unified.push({
            id: `ado:${f.featureId}`,
            kind: grp ? "hybrid" : "ado",
            title: f.title,
            featureId: f.featureId,
            ado: f,
            localGroup: grp,
            runs,
            stages,
            repos: [...repoSet].sort(),
            statusLabel: st.label,
            statusTone: st.tone,
            activeRunStatus: grp?.status ?? null,
            isComplete: f.stage === "complete" && !runningOrAttention,
            hasLocal: Boolean(grp),
            isMine: isFeatureMine(f, Boolean(grp), currentUser, pinnedIds),
            totalCredits: grp?.totalCredits ?? 0,
            totalDurationMs: grp?.totalDurationMs ?? 0,
            totalSubagents: grp?.totalSubagents ?? 0,
            sortKey: `${priority}:${recency}`,
        });
    }

    // 2. Remaining local groups (local-only dogfood runs OR ADO IDs not in the top 20 WIQL batch)
    for (const g of featureGroups) {
        if (consumedGroupKeys.has(g.key)) continue;
        const runs = g.runIds.map((id) => runsById.get(id)).filter((r): r is EnrichedRunSummary => Boolean(r));
        const st = localStatusInfo(g.status);
        const num = g.featureId ? Number(g.featureId) : NaN;
        const featureId = Number.isSafeInteger(num) && num > 0 ? num : null;

        unified.push({
            id: g.key,
            kind: "local",
            title: g.title,
            featureId,
            ado: null,
            localGroup: g,
            runs,
            stages: g.stages,
            repos: g.repos,
            statusLabel: st.label,
            statusTone: st.tone,
            activeRunStatus: g.status,
            isComplete: false, // Local features stay visible in Mine, Team, & Local views
            hasLocal: true,
            isMine: true,
            totalCredits: g.totalCredits,
            totalDurationMs: g.totalDurationMs,
            totalSubagents: g.totalSubagents,
            sortKey: `${g.status === "running" || g.status === "paused" || g.status === "failed" ? "0" : "1"}:${g.updatedAt}`,
        });
    }

    return unified.sort((a, b) => {
        const [pa, ka] = [a.sortKey[0], a.sortKey.slice(2)];
        const [pb, kb] = [b.sortKey[0], b.sortKey.slice(2)];
        if (pa !== pb) return pa.localeCompare(pb);
        return kb.localeCompare(ka);
    });
}
