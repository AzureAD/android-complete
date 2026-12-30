// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import type { SfConfig } from "./config.ts";
import { runCommand, type ExecRunner } from "./exec.ts";
import type { AdoRelation, AdoWorkItem, ParsedPrUrl } from "./providers.ts";

const ADO_RESOURCE_ID = "499b84ac-1321-427f-aa17-267ca6975798";
const AZ_CMD = process.platform === "win32" ? "az.cmd" : "az";

export type FetchLike = typeof globalThis.fetch;

interface CachedToken {
    token: string;
    expiresAtMs: number;
}

interface RawAdoWorkItem {
    id: number;
    fields?: Record<string, unknown>;
    relations?: Array<{ rel?: string; url?: string; attributes?: Record<string, unknown> }>;
}

export interface AdoUserIdentity {
    name: string | null;
    email: string | null;
}

let cachedToken: CachedToken | null = null;
let inFlightTokenPromise: Promise<string | null> | null = null;

export function clearAdoTokenCache(): void {
    cachedToken = null;
    inFlightTokenPromise = null;
}

/**
 * Decode display name and UPN/email directly from an Entra JWT access token (0ms, no network).
 */
export function decodeUserFromJwt(token: string | null | undefined): AdoUserIdentity {
    if (!token) return { name: null, email: null };
    const parts = token.split(".");
    if (parts.length < 2) return { name: null, email: null };
    try {
        const payload = JSON.parse(Buffer.from(parts[1], "base64url").toString("utf8")) as {
            name?: string;
            upn?: string;
            unique_name?: string;
            preferred_username?: string;
        };
        const name = typeof payload.name === "string" && payload.name.trim() ? payload.name.trim() : null;
        const rawEmail = payload.upn || payload.unique_name || payload.preferred_username || "";
        const email = typeof rawEmail === "string" && rawEmail.trim() ? rawEmail.trim() : null;
        return { name, email };
    } catch {
        return { name: null, email: null };
    }
}

export function getCachedAdoUser(): AdoUserIdentity {
    return decodeUserFromJwt(cachedToken?.token);
}

function stripHtml(html: string): string {
    return html
        .replace(/<br\s*\/?>/gi, "\n")
        .replace(/<\/(p|div|li|h[1-6]|tr)>/gi, "\n")
        .replace(/<li[^>]*>/gi, "- ")
        .replace(/<[^>]+>/g, "")
        .replace(/&nbsp;/g, " ")
        .replace(/&amp;/g, "&")
        .replace(/&lt;/g, "<")
        .replace(/&gt;/g, ">")
        .replace(/&quot;/g, "\"")
        .replace(/\n{3,}/g, "\n\n")
        .trim();
}

export function normalizeAdoWorkItem(data: RawAdoWorkItem): AdoWorkItem {
    const fields = data.fields ?? {};
    const assigned = fields["System.AssignedTo"] as { displayName?: string; uniqueName?: string } | string | undefined;
    const assignedTo = typeof assigned === "string"
        ? assigned
        : assigned?.displayName || assigned?.uniqueName || null;
    const assignedToEmail = typeof assigned === "object" && assigned?.uniqueName ? assigned.uniqueName : null;

    let parentId: number | null = null;
    const childIds: number[] = [];
    const predecessorIds: number[] = [];
    const relations: AdoRelation[] = [];

    for (const rel of data.relations ?? []) {
        if (!rel.rel || !rel.url) continue;
        relations.push({ rel: rel.rel, url: rel.url, attributes: rel.attributes });
        const idMatch = rel.url.match(/\/workItems\/(\d+)$/i);
        if (rel.rel === "System.LinkTypes.Hierarchy-Reverse" && idMatch) {
            parentId = Number(idMatch[1]);
        } else if (rel.rel === "System.LinkTypes.Hierarchy-Forward" && idMatch) {
            childIds.push(Number(idMatch[1]));
        } else if (rel.rel === "System.LinkTypes.Dependency-Reverse" && idMatch) {
            predecessorIds.push(Number(idMatch[1]));
        }
    }

    const rawTags = String(fields["System.Tags"] ?? "");
    const tags = rawTags.split(";").map((t) => t.trim()).filter(Boolean);

    return {
        id: data.id,
        title: String(fields["System.Title"] ?? ""),
        type: String(fields["System.WorkItemType"] ?? ""),
        state: String(fields["System.State"] ?? ""),
        assignedTo,
        ...(assignedToEmail ? { assignedToEmail } : {}),
        description: stripHtml(String(fields["System.Description"] ?? "")),
        acceptanceCriteria: stripHtml(String(fields["Microsoft.VSTS.Common.AcceptanceCriteria"] ?? "")),
        areaPath: String(fields["System.AreaPath"] ?? ""),
        iterationPath: String(fields["System.IterationPath"] ?? ""),
        ...(fields["System.ChangedDate"] ? { changedDate: String(fields["System.ChangedDate"]) } : {}),
        tags,
        parentId,
        childIds,
        predecessorIds,
        relations,
    };
}

/**
 * Acquire and cache an Azure DevOps Entra bearer token via `az` CLI.
 * Refreshes automatically 2 minutes before expiry.
 */
export async function getAdoAccessToken(
    runner: ExecRunner = runCommand,
    env: NodeJS.ProcessEnv = process.env,
): Promise<string | null> {
    if (env.SF_ADO_TOKEN?.trim()) return env.SF_ADO_TOKEN.trim();

    const now = Date.now();
    if (cachedToken && cachedToken.expiresAtMs - now > 120_000) {
        return cachedToken.token;
    }

    if (runner === runCommand && env === process.env && inFlightTokenPromise) {
        return inFlightTokenPromise;
    }

    const fetchPromise = (async (): Promise<string | null> => {
        const res = await runner(
            AZ_CMD,
            ["account", "get-access-token", "--resource", ADO_RESOURCE_ID, "--output", "json"],
            { env, timeoutMs: 25_000 },
        );
        if (res.exitCode !== 0 || !res.stdout.trim()) return null;

        try {
            const parsed = JSON.parse(res.stdout) as { accessToken?: string; expires_on?: number; expiresOn?: string };
            if (!parsed.accessToken) return null;
            let expiresAtMs = Date.now() + 30 * 60_000;
            if (typeof parsed.expires_on === "number" && Number.isFinite(parsed.expires_on)) {
                expiresAtMs = parsed.expires_on * 1000;
            } else if (parsed.expiresOn) {
                const ts = Date.parse(parsed.expiresOn);
                if (!Number.isNaN(ts)) expiresAtMs = ts;
            }
            cachedToken = { token: parsed.accessToken, expiresAtMs };
            return parsed.accessToken;
        } catch {
            return null;
        }
    })();

    if (runner === runCommand && env === process.env) {
        inFlightTokenPromise = fetchPromise.finally(() => {
            if (inFlightTokenPromise === fetchPromise) inFlightTokenPromise = null;
        });
        return inFlightTokenPromise;
    }
    return fetchPromise;
}

async function adoGetJson<T>(url: string, token: string, fetchFn: FetchLike = globalThis.fetch): Promise<T> {
    const res = await fetchFn(url, {
        method: "GET",
        headers: {
            Authorization: `Bearer ${token}`,
            Accept: "application/json",
        },
        signal: AbortSignal.timeout(20_000),
    });
    if (!res.ok) {
        throw new Error(`ADO REST GET ${url} failed with HTTP ${res.status}`);
    }
    return (await res.json()) as T;
}

async function adoPostJson<T>(
    url: string,
    token: string,
    body: unknown,
    fetchFn: FetchLike = globalThis.fetch,
): Promise<T> {
    const res = await fetchFn(url, {
        method: "POST",
        headers: {
            Authorization: `Bearer ${token}`,
            "Content-Type": "application/json",
            Accept: "application/json",
        },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(20_000),
    });
    if (!res.ok) {
        throw new Error(`ADO REST POST ${url} failed with HTTP ${res.status}`);
    }
    return (await res.json()) as T;
}

/**
 * Fetch up to 200 ADO work items with full relations in a SINGLE HTTP request.
 */
export async function fetchWorkItemsBatchRest(
    config: SfConfig,
    ids: readonly number[],
    deps: { token?: string; runner?: ExecRunner; fetchFn?: FetchLike } = {},
): Promise<Map<number, AdoWorkItem>> {
    const uniqueIds = [...new Set(ids.filter((id) => Number.isSafeInteger(id) && id > 0))];
    const map = new Map<number, AdoWorkItem>();
    if (uniqueIds.length === 0) return map;

    const token = deps.token ?? (await getAdoAccessToken(deps.runner));
    if (!token) throw new Error("Unable to acquire Azure DevOps access token.");

    const base = config.adoOrgUrl.replace(/\/+$/, "");
    for (let i = 0; i < uniqueIds.length; i += 200) {
        const chunk = uniqueIds.slice(i, i + 200);
        const url = `${base}/_apis/wit/workitems?ids=${chunk.join(",")}&$expand=relations&api-version=7.1`;
        const payload = await adoGetJson<{ value?: RawAdoWorkItem[] }>(url, token, deps.fetchFn);
        for (const item of payload.value ?? []) {
            map.set(item.id, normalizeAdoWorkItem(item));
        }
    }
    return map;
}

/**
 * Build the WIQL `UNDER` filter clause for one or more `;`-separated ADO Area Paths.
 * Returns empty string when unscoped (`""` or `"*"`).
 */
export function buildAreaPathWiqlClause(rawAreaPath: string | undefined): string {
    const trimmed = (rawAreaPath ?? "").trim();
    if (!trimmed || trimmed === "*") return "";
    const parts = trimmed
        .split(";")
        .map((p) => p.trim())
        .filter((p) => p.length > 0 && p !== "*");
    if (parts.length === 0) return "";
    const clauses = parts.map((p) => `[System.AreaPath] UNDER '${p.replace(/'/g, "''")}'`);
    return clauses.length === 1 ? ` AND ${clauses[0]}` : ` AND (${clauses.join(" OR ")})`;
}

/**
 * Discover all shared team ADO Features tagged `software-factory` via a single WIQL query,
 * scoped to `config.adoAreaPath` (default `Engineering\Auth Client`) and excluding `Removed` items.
 */
export async function listTaggedFeatureIdsRest(
    config: SfConfig,
    options: {
        tag?: string;
        areaPath?: string;
        limit?: number;
        token?: string;
        runner?: ExecRunner;
        fetchFn?: FetchLike;
    } = {},
): Promise<number[]> {
    const token = options.token ?? (await getAdoAccessToken(options.runner));
    if (!token) return [];

    const tag = (options.tag ?? "software-factory").replace(/'/g, "''");
    const areaClause = buildAreaPathWiqlClause(options.areaPath !== undefined ? options.areaPath : config.adoAreaPath);
    const limit = Math.max(1, Math.min(options.limit ?? 25, 100));
    const base = config.adoOrgUrl.replace(/\/+$/, "");
    const project = encodeURIComponent(config.adoProject);
    const url = `${base}/${project}/_apis/wit/wiql?$top=${limit}&api-version=7.1`;
    const query =
        `SELECT [System.Id] FROM WorkItems ` +
        `WHERE [System.WorkItemType] = 'Feature' AND [System.Tags] CONTAINS '${tag}' ` +
        `AND [System.State] <> 'Removed'${areaClause} ` +
        `ORDER BY [System.ChangedDate] DESC`;

    const payload = await adoPostJson<{ workItems?: Array<{ id: number }> }>(
        url,
        token,
        { query },
        options.fetchFn,
    );
    return (payload.workItems ?? []).map((w) => w.id);
}

/**
 * Fast direct-REST metadata fetch for an Azure DevOps Pull Request (~200ms vs ~4s via az CLI).
 * Also returns canonical `projectName`, `repoName`, `canonicalSlug`, and `canonicalUrl` so
 * GUID-based `vstfs:///Git/PullRequestId/...` links resolve to real clickable PR URLs.
 */
export async function fetchAdoPrBasicRest(
    parsed: ParsedPrUrl,
    deps: { token?: string; runner?: ExecRunner; fetchFn?: FetchLike } = {},
): Promise<{
    title: string;
    state: string;
    isDraft: boolean;
    headBranch: string;
    headSha: string;
    projectName: string;
    repoName: string;
    canonicalSlug: string;
    canonicalUrl: string;
    createdBy: string | null;
    createdByEmail: string | null;
} | null> {
    if (parsed.provider !== "ado" || !parsed.project) return null;
    const token = deps.token ?? (await getAdoAccessToken(deps.runner));
    if (!token) return null;

    const url =
        `https://dev.azure.com/${encodeURIComponent(parsed.org)}/${encodeURIComponent(parsed.project)}` +
        `/_apis/git/repositories/${encodeURIComponent(parsed.repoName)}/pullrequests/${parsed.prNumber}?api-version=7.1`;
    const pr = await adoGetJson<{
        title?: string;
        status?: string;
        isDraft?: boolean;
        sourceRefName?: string;
        lastMergeSourceCommit?: { commitId?: string };
        repository?: { name?: string; project?: { name?: string } };
        createdBy?: { displayName?: string; uniqueName?: string };
    }>(url, token, deps.fetchFn);

    const projectName = pr.repository?.project?.name || parsed.project;
    const repoName = pr.repository?.name || parsed.repoName;
    const canonicalSlug = `${parsed.org}/${projectName}/${repoName}`;
    const canonicalUrl = `https://dev.azure.com/${encodeURIComponent(parsed.org)}/${encodeURIComponent(projectName)}/_git/${encodeURIComponent(repoName)}/pullrequest/${parsed.prNumber}`;

    return {
        title: pr.title ?? "",
        state: pr.status ?? "active",
        isDraft: Boolean(pr.isDraft),
        headBranch: (pr.sourceRefName ?? "").replace(/^refs\/heads\//, ""),
        headSha: pr.lastMergeSourceCommit?.commitId ?? "",
        projectName,
        repoName,
        canonicalSlug,
        canonicalUrl,
        createdBy: pr.createdBy?.displayName || null,
        createdByEmail: pr.createdBy?.uniqueName || null,
    };
}
