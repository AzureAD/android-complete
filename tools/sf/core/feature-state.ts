// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { fetchAdoPrBasicRest, fetchWorkItemsBatchRest, getAdoAccessToken, type FetchLike } from "./ado-rest.ts";
import type { SfConfig } from "./config.ts";
import { runCommand, type ExecRunner } from "./exec.ts";
import {
    fetchPrSnapshot,
    fetchWorkItem,
    parsePrUrl,
    type AdoRelation,
    type AdoWorkItem,
    type PrSnapshot,
} from "./providers.ts";

export type DerivedFeatureStage =
    | "needs-design"
    | "design-in-review"
    | "needs-plan"
    | "ready-to-code"
    | "watching-prs"
    | "complete";

export interface LinkedPrInfo {
    url: string;
    prNumber: number;
    repoSlug: string;
    state: string;
    isDraft: boolean;
    title: string;
    headBranch?: string;
    baseBranch?: string;
    headSha?: string;
    createdBy?: string | null;
    createdByEmail?: string | null;
}

export interface ChildPbiState {
    id: number;
    title: string;
    state: string;
    adoUrl: string;
    assignedTo: string | null;
    assignedToEmail?: string | null;
    predecessorIds: number[];
    repository: string | null;
    linkedPrs: LinkedPrInfo[];
    isDone: boolean;
    isReady: boolean;
}

export interface FeatureLiveState {
    featureId: number;
    title: string;
    state: string;
    description: string;
    acceptanceCriteria: string;
    adoUrl: string;
    areaPath: string;
    iterationPath: string;
    changedDate?: string;
    assignedTo: string | null;
    assignedToEmail?: string | null;
    tags: string[];
    stage: DerivedFeatureStage;
    designPrs: LinkedPrInfo[];
    children: ChildPbiState[];
    readyPbis: ChildPbiState[];
    openCodePrs: LinkedPrInfo[];
    resolvedExternalPredecessors?: Record<number, boolean>;
    nextCommand: string;
    summary: string;
}

const DONE_STATES = new Set(["done", "closed", "resolved", "removed", "completed"]);

export function isWorkItemDone(state: string): boolean {
    return DONE_STATES.has(state.trim().toLowerCase());
}

/**
 * Decode an ADO native Git Pull Request ArtifactLink:
 *   `vstfs:///Git/PullRequestId/<projectId>%2F<repoId>%2F<prId>`
 * into a parseable ADO PR URL under `adoOrgUrl`.
 */
export function decodeAdoPrArtifactLink(vstfsUrl: string, adoOrgUrl: string): string | null {
    const match = vstfsUrl.match(/^vstfs:\/\/\/Git\/PullRequestId\/(.+)$/i);
    if (!match || !adoOrgUrl.trim()) return null;
    let decoded: string;
    try {
        decoded = decodeURIComponent(match[1]);
    } catch {
        return null;
    }
    const parts = decoded.split("/").filter(Boolean);
    if (parts.length !== 3) return null;
    const [projectId, repoId, prId] = parts;
    if (!/^\d+$/.test(prId)) return null;
    const orgBase = adoOrgUrl.trim().replace(/\/+$/, "");
    return `${orgBase}/${encodeURIComponent(projectId)}/_git/${encodeURIComponent(repoId)}/pullrequest/${prId}`;
}

/**
 * Extract PR URLs from ADO work item relations (Hyperlinks and Git PR ArtifactLinks)
 * and optional fallback text.
 */
export function extractPrUrlsFromRelations(
    relations: readonly AdoRelation[],
    fallbackText = "",
    adoOrgUrl = "",
): string[] {
    const urls = new Set<string>();
    const urlPattern = /https?:\/\/(?:github\.com|msft\.ghe\.com|dev\.azure\.com|[a-z0-9-]+\.visualstudio\.com)\/[^\s"'<>)]+(?:\/pull\/\d+|\/pullrequest\/\d+)/gi;

    for (const rel of relations) {
        if (!rel.url) continue;
        if (rel.rel === "Hyperlink") {
            const matches = rel.url.match(urlPattern);
            for (const m of matches ?? []) urls.add(m);
        } else if (rel.rel === "ArtifactLink") {
            const decoded = decodeAdoPrArtifactLink(rel.url, adoOrgUrl);
            if (decoded) urls.add(decoded);
        }
    }

    if (fallbackText) {
        for (const m of fallbackText.match(urlPattern) ?? []) {
            urls.add(m);
        }
    }

    return [...urls];
}

function inferRepoTag(wi: AdoWorkItem): string | null {
    for (const tag of wi.tags) {
        const lower = tag.toLowerCase();
        if (lower.startsWith("repo:")) return lower.slice(5).trim();
        if (["common", "msal", "broker", "adal", "authenticator"].includes(lower)) return lower;
    }
    const text = `${wi.title}\n${wi.description}`.toLowerCase();
    if (/\bauthenticator\b|phonefactor|ecsflight/.test(text)) return "authenticator";
    if (/\bbroker\b|aadauthenticator|broker4j/.test(text)) return "broker";
    if (/\bcommon4j\b|\bcommonflight\b|\bcommon\b/.test(text)) return "common";
    if (/\bmsal\b/.test(text)) return "msal";
    if (/\badal\b/.test(text)) return "adal";
    return null;
}

function isDesignDocPr(pr: LinkedPrInfo): boolean {
    return pr.repoSlug.toLowerCase().includes("authlibrariesapireview");
}

function isPrOpen(state: string): boolean {
    const s = state.trim().toLowerCase();
    // Treat unreadable/unknown PR states as still in-flight (fail closed) until a terminal state is verified.
    return s === "open" || s === "active" || s === "unknown" || s === "";
}

function isPrMerged(state: string): boolean {
    const s = state.trim().toLowerCase();
    return s === "merged" || s === "completed";
}

export function isFlightRetirementFeature(title: string, description = ""): boolean {
    return (
        /^\s*(?:retire|remove)\s+(?:stale\s+)?(?:flight|flag)\b/i.test(title) ||
        /^\s*retire\s+[A-Z][A-Za-z0-9_]{5,}/i.test(title) ||
        /\bflight[-\s]retirement\b/i.test(`${title}\n${description}`)
    );
}

/**
 * Pure deterministic stage derivation from live ADO Feature + Design PRs + Child PBIs + Code PRs.
 * Enables zero-lock teammate handoff from any clean DevBox (no ADO JSON blobs or CAS claims).
 */
export function deriveFeatureState(params: {
    feature: AdoWorkItem;
    designPrs: LinkedPrInfo[];
    children: Array<{ workItem: AdoWorkItem; linkedPrs: LinkedPrInfo[] }>;
    externalPredecessorDoneById?: ReadonlyMap<number, boolean>;
    adoBaseUrl?: string;
}): FeatureLiveState {
    const { feature, designPrs } = params;
    const doneById = new Map<number, boolean>();
    if (params.externalPredecessorDoneById) {
        for (const [id, done] of params.externalPredecessorDoneById.entries()) {
            doneById.set(id, done);
        }
    }
    for (const child of params.children) {
        const hasMergedPrOnly =
            child.linkedPrs.length > 0 &&
            child.linkedPrs.some((p) => isPrMerged(p.state)) &&
            !child.linkedPrs.some((p) => isPrOpen(p.state));
        doneById.set(child.workItem.id, isWorkItemDone(child.workItem.state) || hasMergedPrOnly);
    }

    const adoBase = (params.adoBaseUrl || "https://dev.azure.com/IdentityDivision/Engineering").replace(/\/+$/, "");

    const children: ChildPbiState[] = params.children.map(({ workItem, linkedPrs }) => {
        const isDone = doneById.get(workItem.id) ?? isWorkItemDone(workItem.state);
        const hasOpenPr = linkedPrs.some((p) => isPrOpen(p.state));
        // Fail closed: any unknown or unreadable external predecessor blocks readiness.
        const allPrereqsDone = workItem.predecessorIds.every((predId) => doneById.get(predId) === true);
        const isReady = !isDone && !hasOpenPr && allPrereqsDone;
        return {
            id: workItem.id,
            title: workItem.title,
            state: workItem.state,
            adoUrl: `${adoBase}/_workitems/edit/${workItem.id}`,
            assignedTo: workItem.assignedTo,
            ...(workItem.assignedToEmail ? { assignedToEmail: workItem.assignedToEmail } : {}),
            predecessorIds: workItem.predecessorIds,
            repository: inferRepoTag(workItem),
            linkedPrs,
            isDone,
            isReady,
        };
    });

    const readyPbis = children.filter((c) => c.isReady);
    const openCodePrs = children.flatMap((c) => c.linkedPrs.filter((p) => isPrOpen(p.state)));
    const activeDesignPr = designPrs.find((p) => isPrOpen(p.state));
    const mergedDesignPr = designPrs.find((p) => isPrMerged(p.state));

    let stage: DerivedFeatureStage;
    let nextCommand: string;
    let summary: string;

    if (children.length === 0) {
        if (mergedDesignPr) {
            stage = "needs-plan";
            nextCommand = `/sf-plan featureId:${feature.id}`;
            summary = `Design PR !${mergedDesignPr.prNumber} is merged with 0 child PBIs. Ready for planning.`;
        } else if (activeDesignPr) {
            stage = "design-in-review";
            nextCommand = `/sf-plan featureId:${feature.id}`;
            summary = `Design PR !${activeDesignPr.prNumber} is open for review (${activeDesignPr.url}). Review/approve it, then run /sf-plan.`;
        } else {
            stage = "needs-design";
            if (isFlightRetirementFeature(feature.title, feature.description)) {
                nextCommand = `/sf-retire featureId:${feature.id}`;
                summary = `Flight retirement Feature AB#${feature.id} has no PR or child PBIs yet. Use the fast-path /sf-retire (redirects to /sf-design if non-mechanical).`;
            } else {
                nextCommand = `/sf-design featureId:${feature.id}`;
                summary = `Feature AB#${feature.id} has no linked AuthLibrariesApiReview design PR or child PBIs yet. Start with /sf-design.`;
            }
        }
    } else if (children.every((c) => c.isDone)) {
        stage = "complete";
        nextCommand = "(all child PBIs completed)";
        summary = `All ${children.length} child PBI(s) under Feature AB#${feature.id} are done.`;
    } else if (openCodePrs.length > 0) {
        stage = "watching-prs";
        nextCommand = `/sf-watch prUrl:${openCodePrs[0].url}`;
        const readyNote = readyPbis.length > 0 ? ` (${readyPbis.length} more PBI(s) also ready to code)` : "";
        summary = `${openCodePrs.length} open PR(s) in flight${readyNote}. Next: watch ${openCodePrs[0].url}.`;
    } else if (readyPbis.length > 0) {
        stage = "ready-to-code";
        const first = readyPbis[0];
        const repoPart = first.repository ? ` repository:${first.repository}` : "";
        nextCommand = `/sf-code pbiId:${first.id}${repoPart}`;
        const ownerNote = first.assignedTo ? ` (assigned to ${first.assignedTo})` : "";
        summary = `${readyPbis.length} dependency-ready PBI(s). Next: AB#${first.id} "${first.title}"${ownerNote}.`;
    } else {
        stage = "ready-to-code";
        const firstOpen = children.find((c) => !c.isDone)!;
        nextCommand = `/sf-code pbiId:${firstOpen.id}`;
        summary = `Remaining PBIs have unresolved predecessors; inspect AB#${firstOpen.id}.`;
    }

    const resolvedExternalPredecessors = params.externalPredecessorDoneById && params.externalPredecessorDoneById.size > 0
        ? Object.fromEntries(params.externalPredecessorDoneById.entries())
        : undefined;

    return {
        featureId: feature.id,
        title: feature.title,
        state: feature.state,
        description: feature.description,
        acceptanceCriteria: feature.acceptanceCriteria,
        adoUrl: `${adoBase}/_workitems/edit/${feature.id}`,
        areaPath: feature.areaPath,
        iterationPath: feature.iterationPath,
        ...(feature.changedDate ? { changedDate: feature.changedDate } : {}),
        assignedTo: feature.assignedTo,
        ...(feature.assignedToEmail ? { assignedToEmail: feature.assignedToEmail } : {}),
        tags: feature.tags,
        stage,
        designPrs,
        children,
        readyPbis,
        openCodePrs,
        ...(resolvedExternalPredecessors ? { resolvedExternalPredecessors } : {}),
        nextCommand,
        summary,
    };
}

async function resolvePrInfo(
    config: SfConfig,
    url: string,
    fetchSnapshotFn: typeof fetchPrSnapshot,
    runner: ExecRunner,
    restContext?: { token: string; fetchFn?: FetchLike },
): Promise<LinkedPrInfo | null> {
    let parsed;
    try {
        parsed = parsePrUrl(url);
    } catch {
        return null;
    }
    if (parsed.provider === "ado" && restContext) {
        try {
            const basic = await fetchAdoPrBasicRest(parsed, restContext);
            if (basic) {
                return {
                    url: basic.canonicalUrl,
                    prNumber: parsed.prNumber,
                    repoSlug: basic.canonicalSlug,
                    state: basic.state,
                    isDraft: basic.isDraft,
                    title: basic.title,
                    ...(basic.headBranch ? { headBranch: basic.headBranch } : {}),
                    ...(basic.baseBranch ? { baseBranch: basic.baseBranch } : {}),
                    ...(basic.headSha ? { headSha: basic.headSha } : {}),
                    ...(basic.createdBy ? { createdBy: basic.createdBy } : {}),
                    ...(basic.createdByEmail ? { createdByEmail: basic.createdByEmail } : {}),
                };
            }
        } catch {
            // Fall through to CLI snapshot below.
        }
    }
    try {
        const snap: PrSnapshot = await fetchSnapshotFn(config, parsed.url, runner);
        return {
            url: snap.parsed.url,
            prNumber: snap.parsed.prNumber,
            repoSlug: snap.parsed.slug,
            state: snap.state,
            isDraft: snap.isDraft,
            title: snap.title,
            ...(snap.headBranch ? { headBranch: snap.headBranch } : {}),
            ...(snap.baseBranch ? { baseBranch: snap.baseBranch } : {}),
            ...(snap.headSha ? { headSha: snap.headSha } : {}),
        };
    } catch {
        return {
            url: parsed.url,
            prNumber: parsed.prNumber,
            repoSlug: parsed.slug,
            state: "unknown",
            isDraft: false,
            title: "",
        };
    }
}

/**
 * Inspect an ADO Feature live from external systems (ADO + linked Design PR + child PBIs + Code PRs).
 * Uses fast direct-REST batched reads when available (~1s) with automatic fallback to `az` CLI.
 * Works identically on any teammate's fresh DevBox with zero local state.
 */
export async function inspectFeatureLive(
    config: SfConfig,
    featureId: number,
    deps: {
        runner?: ExecRunner;
        fetchWorkItemFn?: typeof fetchWorkItem;
        fetchPrSnapshotFn?: typeof fetchPrSnapshot;
        fetchFn?: FetchLike;
        adoToken?: string;
    } = {},
): Promise<FeatureLiveState> {
    const runner = deps.runner ?? runCommand;
    const fetchWorkItemFn = deps.fetchWorkItemFn ?? fetchWorkItem;
    const fetchPrSnapshotFn = deps.fetchPrSnapshotFn ?? fetchPrSnapshot;

    // Use fast batched REST when caller didn't inject a custom mock fetchWorkItemFn
    const useRest = !deps.fetchWorkItemFn;
    let restToken: string | null = null;
    if (useRest) {
        restToken = deps.adoToken ?? (await getAdoAccessToken(runner));
    }
    const restContext = restToken ? { token: restToken, fetchFn: deps.fetchFn } : undefined;

    let feature: AdoWorkItem;
    let childItems: AdoWorkItem[];

    if (restContext) {
        const featureMap = await fetchWorkItemsBatchRest(config, [featureId], restContext);
        const found = featureMap.get(featureId);
        if (!found) throw new Error(`ADO Feature #${featureId} not found.`);
        feature = found;
        if (feature.childIds.length > 0) {
            const childMap = await fetchWorkItemsBatchRest(config, feature.childIds, restContext);
            childItems = feature.childIds
                .map((id) => childMap.get(id))
                .filter((w): w is AdoWorkItem => w !== undefined);
        } else {
            childItems = [];
        }
    } else {
        feature = await fetchWorkItemFn(config, featureId, runner);
        childItems = await Promise.all(feature.childIds.map((id) => fetchWorkItemFn(config, id, runner)));
    }

    const featurePrUrls = extractPrUrlsFromRelations(
        feature.relations,
        `${feature.description}\n${feature.acceptanceCriteria}`,
        config.adoOrgUrl,
    );

    const featurePrs = (
        await Promise.all(featurePrUrls.map((u) => resolvePrInfo(config, u, fetchPrSnapshotFn, runner, restContext)))
    ).filter((x): x is LinkedPrInfo => x !== null);
    const designPrs = featurePrs.filter(isDesignDocPr);

    const children = await Promise.all(
        childItems.map(async (wi) => {
            // Child PBI code PRs come strictly from work-item relations (Hyperlink / ArtifactLink),
            // never from description prose (which routinely cites requirements or prior-art PRs).
            const urls = extractPrUrlsFromRelations(wi.relations, "", config.adoOrgUrl);
            const prs = (
                await Promise.all(urls.map((u) => resolvePrInfo(config, u, fetchPrSnapshotFn, runner, restContext)))
            ).filter((x): x is LinkedPrInfo => x !== null && !isDesignDocPr(x));
            return { workItem: wi, linkedPrs: prs };
        }),
    );

    const childIdSet = new Set(childItems.map((w) => w.id));
    const externalPredIds = [...new Set(
        childItems.flatMap((w) => w.predecessorIds).filter((pid) => !childIdSet.has(pid)),
    )];
    const externalPredecessorDoneById = new Map<number, boolean>();
    if (externalPredIds.length > 0) {
        if (restContext) {
            try {
                const extMap = await fetchWorkItemsBatchRest(config, externalPredIds, restContext);
                for (const [id, wi] of extMap.entries()) {
                    externalPredecessorDoneById.set(id, isWorkItemDone(wi.state));
                }
            } catch {
                // Leave unreadable external predecessors unset so deriveFeatureState fails closed.
            }
        } else {
            const settled = await Promise.allSettled(externalPredIds.map((id) => fetchWorkItemFn(config, id, runner)));
            for (const res of settled) {
                if (res.status === "fulfilled") {
                    externalPredecessorDoneById.set(res.value.id, isWorkItemDone(res.value.state));
                }
            }
        }
    }

    return deriveFeatureState({
        feature,
        designPrs,
        children,
        externalPredecessorDoneById,
        adoBaseUrl: `${config.adoOrgUrl.replace(/\/+$/, "")}/${config.adoProject}`,
    });
}

/**
 * Lightweight PR state lookup (state/draft/title only — never fetches GraphQL review threads).
 * Bounded to 8s so slow/unauthenticated remotes never stall dashboard feature sync.
 */
async function resolvePrInfoFast(
    config: SfConfig,
    url: string,
    fetchSnapshotFn: typeof fetchPrSnapshot,
    runner: ExecRunner,
    restContext?: { token: string; fetchFn?: FetchLike },
    useCustomSnapshot = false,
): Promise<LinkedPrInfo | null> {
    let parsed;
    try {
        parsed = parsePrUrl(url);
    } catch {
        return null;
    }
    if (useCustomSnapshot) {
        return resolvePrInfo(config, url, fetchSnapshotFn, runner, restContext);
    }
    if (parsed.provider === "ado" && restContext) {
        try {
            const basic = await fetchAdoPrBasicRest(parsed, restContext);
            if (basic) {
                return {
                    url: basic.canonicalUrl,
                    prNumber: parsed.prNumber,
                    repoSlug: basic.canonicalSlug,
                    state: basic.state,
                    isDraft: basic.isDraft,
                    title: basic.title,
                    ...(basic.createdBy ? { createdBy: basic.createdBy } : {}),
                    ...(basic.createdByEmail ? { createdByEmail: basic.createdByEmail } : {}),
                };
            }
        } catch {
            // Fall through cleanly
        }
        return { url: parsed.url, prNumber: parsed.prNumber, repoSlug: parsed.slug, state: "unknown", isDraft: false, title: "" };
    }
    if (parsed.provider === "github" || parsed.provider === "ghe") {
        try {
            const { buildGhEnv } = await import("./exec.ts");
            const ghEnv = buildGhEnv(parsed.hostname);
            const res = await runner(
                "gh",
                ["pr", "view", String(parsed.prNumber), "--repo", `${parsed.hostname}/${parsed.slug}`, "--json", "state,isDraft,title"],
                { env: ghEnv, timeoutMs: 8000 },
            );
            if (res.exitCode === 0 && res.stdout.trim()) {
                const pr = JSON.parse(res.stdout) as { state?: string; isDraft?: boolean; title?: string };
                return {
                    url: parsed.url,
                    prNumber: parsed.prNumber,
                    repoSlug: parsed.slug,
                    state: pr.state || "unknown",
                    isDraft: Boolean(pr.isDraft),
                    title: pr.title || "",
                };
            }
        } catch {
            // Fall through cleanly
        }
    }
    return { url: parsed.url, prNumber: parsed.prNumber, repoSlug: parsed.slug, state: "unknown", isDraft: false, title: "" };
}

async function runWithConcurrency<T>(items: readonly T[], concurrency: number, fn: (item: T) => Promise<void>): Promise<void> {
    let idx = 0;
    const workers = Array.from({ length: Math.min(concurrency, items.length) }, async () => {
        while (idx < items.length) {
            const item = items[idx++];
            await fn(item);
        }
    });
    await Promise.all(workers);
}

/**
 * High-speed batched live inspection for many ADO Features at once:
 * - 1 REST batch call for all Features
 * - 1 REST batch call for all unique child PBIs across all Features
 * - Skips remote PR lookups for already-Done work items; resolves active PRs with bounded concurrency
 * Cuts cold multi-feature dashboard sync from 30s+ down to ~2s.
 */
export async function inspectFeaturesBatchLive(
    config: SfConfig,
    featureIds: readonly number[],
    deps: {
        runner?: ExecRunner;
        fetchWorkItemFn?: typeof fetchWorkItem;
        fetchPrSnapshotFn?: typeof fetchPrSnapshot;
        fetchFn?: FetchLike;
        adoToken?: string;
    } = {},
): Promise<FeatureLiveState[]> {
    const uniqueIds = [...new Set(featureIds.filter((id) => Number.isSafeInteger(id) && id > 0))];
    if (uniqueIds.length === 0) return [];

    const runner = deps.runner ?? runCommand;
    const fetchPrSnapshotFn = deps.fetchPrSnapshotFn ?? fetchPrSnapshot;
    const restToken = !deps.fetchWorkItemFn
        ? (deps.adoToken ?? (await getAdoAccessToken(runner)))
        : null;

    if (!restToken) {
        const settled = await Promise.allSettled(uniqueIds.map((id) => inspectFeatureLive(config, id, deps)));
        return settled
            .filter((r): r is PromiseFulfilledResult<FeatureLiveState> => r.status === "fulfilled")
            .map((r) => r.value)
            .sort((a, b) => b.featureId - a.featureId);
    }

    const restContext = { token: restToken, fetchFn: deps.fetchFn };

    // Call 1: fetch all requested Features in a single batched REST request
    const featureMap = await fetchWorkItemsBatchRest(config, uniqueIds, restContext);

    // Call 2: fetch all unique child PBIs across every Feature in a single batched REST request
    const allChildIds: number[] = [];
    for (const f of featureMap.values()) {
        for (const cid of f.childIds) allChildIds.push(cid);
    }
    const childMap = allChildIds.length > 0
        ? await fetchWorkItemsBatchRest(config, allChildIds, restContext)
        : new Map<number, AdoWorkItem>();

    // Seed predecessor completion states from ALL child items loaded in this batch (so cross-Feature
    // predecessors between two batched Features are visible to each Feature's deriveFeatureState),
    // then batch-fetch any remaining external predecessors outside the batch.
    const externalPredecessorDoneById = new Map<number, boolean>();
    for (const [id, wi] of childMap.entries()) {
        externalPredecessorDoneById.set(id, isWorkItemDone(wi.state));
    }
    const externalPredIds = [...new Set(
        [...childMap.values()].flatMap((w) => w.predecessorIds).filter((pid) => !childMap.has(pid)),
    )];
    if (externalPredIds.length > 0) {
        try {
            const extMap = await fetchWorkItemsBatchRest(config, externalPredIds, restContext);
            for (const [id, wi] of extMap.entries()) {
                externalPredecessorDoneById.set(id, isWorkItemDone(wi.state));
            }
        } catch {
            // Fail closed when external predecessors cannot be loaded.
        }
    }

    // Collect PR URLs; skip remote lookups for already-Done work items so completed features don't spawn gh/ADO calls.
    const activePrUrls = new Set<string>();
    const prInfoMap = new Map<string, LinkedPrInfo>();
    const featureUrlMap = new Map<number, string[]>();
    const childUrlMap = new Map<number, string[]>();

    const recordUrl = (url: string, parentDone: boolean) => {
        if (!parentDone) {
            activePrUrls.add(url);
            return;
        }
        if (!prInfoMap.has(url)) {
            try {
                const parsed = parsePrUrl(url);
                prInfoMap.set(url, {
                    url: parsed.url,
                    prNumber: parsed.prNumber,
                    repoSlug: parsed.slug,
                    state: "completed",
                    isDraft: false,
                    title: "",
                });
            } catch {
                // ignore invalid URL
            }
        }
    };

    for (const f of featureMap.values()) {
        const urls = extractPrUrlsFromRelations(f.relations, `${f.description}\n${f.acceptanceCriteria}`, config.adoOrgUrl);
        featureUrlMap.set(f.id, urls);
        const fDone = isWorkItemDone(f.state);
        for (const u of urls) recordUrl(u, fDone);
    }
    for (const c of childMap.values()) {
        // Child PBI code PRs come strictly from work-item relations, never prose citations.
        const urls = extractPrUrlsFromRelations(c.relations, "", config.adoOrgUrl);
        childUrlMap.set(c.id, urls);
        const cDone = isWorkItemDone(c.state);
        for (const u of urls) recordUrl(u, cDone);
    }

    // Resolve active unique PR URLs with bounded concurrency (max 4 at once, 8s cap, no GraphQL).
    await runWithConcurrency([...activePrUrls], 4, async (u) => {
        const info = await resolvePrInfoFast(config, u, fetchPrSnapshotFn, runner, restContext, Boolean(deps.fetchPrSnapshotFn));
        if (info) prInfoMap.set(u, info);
    });

    const adoBaseUrl = `${config.adoOrgUrl.replace(/\/+$/, "")}/${config.adoProject}`;
    const results: FeatureLiveState[] = [];

    for (const id of uniqueIds) {
        const feature = featureMap.get(id);
        if (!feature) continue;
        const designPrs = (featureUrlMap.get(id) ?? [])
            .map((u) => prInfoMap.get(u))
            .filter((p): p is LinkedPrInfo => Boolean(p) && isDesignDocPr(p));

        const children = feature.childIds
            .map((cid) => childMap.get(cid))
            .filter((wi): wi is AdoWorkItem => Boolean(wi))
            .map((wi) => ({
                workItem: wi,
                linkedPrs: (childUrlMap.get(wi.id) ?? [])
                    .map((u) => prInfoMap.get(u))
                    .filter((p): p is LinkedPrInfo => Boolean(p) && !isDesignDocPr(p)),
            }));

        results.push(deriveFeatureState({ feature, designPrs, children, externalPredecessorDoneById, adoBaseUrl }));
    }

    return results.sort((a, b) => {
        const da = a.changedDate ?? "";
        const db = b.changedDate ?? "";
        if (da !== db) return db.localeCompare(da);
        return b.featureId - a.featureId;
    });
}
