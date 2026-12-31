// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import type { ProviderKind, RepoConfig, SfConfig } from "./config.ts";
import { buildGhEnv, runCommand, runOrThrow, type ExecRunner } from "./exec.ts";

export interface ParsedPrUrl {
    provider: ProviderKind;
    hostname: string;
    /** GitHub/GHE: "owner/repo". ADO: "org/project/repo". */
    slug: string;
    org: string;
    project?: string;
    repoName: string;
    prNumber: number;
    url: string;
}

export interface AdoRelation {
    rel: string;
    url: string;
    attributes?: Record<string, unknown>;
}

export interface AdoWorkItem {
    id: number;
    title: string;
    type: string;
    state: string;
    assignedTo: string | null;
    assignedToEmail?: string | null;
    description: string;
    acceptanceCriteria: string;
    areaPath: string;
    iterationPath: string;
    changedDate?: string;
    tags: string[];
    parentId: number | null;
    childIds: number[];
    predecessorIds: number[];
    relations: AdoRelation[];
}

export interface CreatedPbiResult {
    id: number;
    title: string;
    url: string;
}

export interface ExistingPrSummary {
    number: number;
    title: string;
    url: string;
    branch: string;
    state: string;
}

export interface PrCheckStatus {
    name: string;
    status: string;
    conclusion: string;
    url?: string;
}

export interface PrReviewThread {
    id: string;
    filePath: string | null;
    line: number | null;
    author: string;
    body: string;
    isResolved: boolean;
}

export interface PrSnapshot {
    parsed: ParsedPrUrl;
    title: string;
    state: string;
    isDraft: boolean;
    headBranch: string;
    headSha: string;
    baseBranch: string;
    mergeable: string;
    checks: PrCheckStatus[];
    unresolvedThreads: PrReviewThread[];
    changedFiles: string[];
}

export interface PublishPrResult {
    url: string;
    number: number;
    branch: string;
    headSha: string;
    created: boolean;
}

const AZ_CMD = process.platform === "win32" ? "az.cmd" : "az";

/**
 * Parse GitHub, GHE, or Azure DevOps pull request URLs into structured coordinates.
 */
export function parsePrUrl(rawUrl: string): ParsedPrUrl {
    const trimmed = rawUrl.trim();
    let url: URL;
    try {
        url = new URL(trimmed);
    } catch {
        throw new Error(`Invalid pull request URL: "${rawUrl}"`);
    }

    const host = url.hostname.toLowerCase();
    const parts = url.pathname.split("/").filter(Boolean);

    // GitHub / GHE: https://<host>/<owner>/<repo>/pull/<number>
    if (parts.length >= 4 && parts[2] === "pull" && /^\d+$/.test(parts[3])) {
        const owner = parts[0];
        const repoName = parts[1];
        const prNumber = Number(parts[3]);
        const provider: ProviderKind = host === "github.com" ? "github" : "ghe";
        return {
            provider,
            hostname: host,
            slug: `${owner}/${repoName}`,
            org: owner,
            repoName,
            prNumber,
            url: `https://${host}/${owner}/${repoName}/pull/${prNumber}`,
        };
    }

    // ADO modern: https://dev.azure.com/<org>/<project>/_git/<repo>/pullrequest/<number>
    if (host === "dev.azure.com" && parts.length >= 6 && parts[2] === "_git" && parts[4] === "pullrequest" && /^\d+$/.test(parts[5])) {
        const [org, project, , repoName, , num] = parts;
        const prNumber = Number(num);
        return {
            provider: "ado",
            hostname: "dev.azure.com",
            slug: `${org}/${project}/${repoName}`,
            org,
            project,
            repoName,
            prNumber,
            url: `https://dev.azure.com/${org}/${project}/_git/${repoName}/pullrequest/${prNumber}`,
        };
    }

    // ADO legacy: https://<org>.visualstudio.com/<project>/_git/<repo>/pullrequest/<number>
    if (host.endsWith(".visualstudio.com") && parts.length >= 5 && parts[1] === "_git" && parts[3] === "pullrequest" && /^\d+$/.test(parts[4])) {
        const org = host.slice(0, -".visualstudio.com".length);
        const [project, , repoName, , num] = parts;
        const prNumber = Number(num);
        return {
            provider: "ado",
            hostname: "dev.azure.com",
            slug: `${org}/${project}/${repoName}`,
            org,
            project,
            repoName,
            prNumber,
            url: `https://dev.azure.com/${org}/${project}/_git/${repoName}/pullrequest/${prNumber}`,
        };
    }

    throw new Error(`Unsupported pull request URL format: "${rawUrl}"`);
}

const HTML_ENTITY_MAP: Readonly<Record<string, string>> = Object.freeze({
    "&nbsp;": " ",
    "&lt;": "<",
    "&gt;": ">",
    "&quot;": "\"",
    "&#39;": "'",
    "&amp;": "&",
});

/**
 * Convert ADO HTML work-item descriptions to plain text using a linear character-by-character
 * tag scanner (zero tag-stripping regexes) and single-pass HTML entity decoding.
 */
export function stripHtml(html: string): string {
    const src = String(html ?? "");
    const parts: string[] = [];
    let i = 0;

    while (i < src.length) {
        if (src[i] === "<" && i + 1 < src.length && /[a-zA-Z/!?<]/.test(src[i + 1])) {
            let depth = 1;
            let j = i + 1;
            while (j < src.length && depth > 0) {
                if (src[j] === "<") depth++;
                else if (src[j] === ">") depth--;
                j++;
            }
            if (depth === 0) {
                const rawTag = src.slice(i + 1, j - 1).trim();
                const tagName = rawTag.replace(/\s.*$/, "").replace(/\/$/, "").toLowerCase();
                if (
                    tagName === "br" ||
                    tagName === "/p" ||
                    tagName === "/div" ||
                    tagName === "/li" ||
                    tagName === "/tr" ||
                    /^\/h[1-6]$/.test(tagName)
                ) {
                    parts.push("\n");
                } else if (tagName === "li") {
                    parts.push("- ");
                }
                i = j;
                continue;
            }
            // Unclosed tag fragment (e.g., trailing `<script`) — stop scanning safely.
            break;
        }
        parts.push(src[i]);
        i++;
    }

    // Single-pass entity decode prevents double-unescaping (e.g., `&amp;lt;` -> `&lt;`, never `<`).
    return parts
        .join("")
        .replace(/&(?:nbsp|lt|gt|quot|#39|amp);/gi, (match) => HTML_ENTITY_MAP[match.toLowerCase()] ?? match)
        .replace(/\n{3,}/g, "\n\n")
        .trim();
}

export async function fetchWorkItem(
    config: SfConfig,
    workItemId: number,
    runner: ExecRunner = runCommand,
): Promise<AdoWorkItem> {
    const res = await runOrThrow(
        AZ_CMD,
        ["boards", "work-item", "show", "--id", String(workItemId), "--org", config.adoOrgUrl, "--output", "json"],
        { timeoutMs: 30_000 },
        runner,
    );
    const data = JSON.parse(res.stdout) as {
        id: number;
        fields?: Record<string, unknown>;
        relations?: Array<{ rel?: string; url?: string; attributes?: Record<string, unknown> }>;
    };
    const fields = data.fields ?? {};
    const assigned = fields["System.AssignedTo"] as { displayName?: string; uniqueName?: string } | string | undefined;
    const assignedTo = typeof assigned === "string"
        ? assigned
        : assigned?.displayName || assigned?.uniqueName || null;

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
        description: stripHtml(String(fields["System.Description"] ?? "")),
        acceptanceCriteria: stripHtml(String(fields["Microsoft.VSTS.Common.AcceptanceCriteria"] ?? "")),
        areaPath: String(fields["System.AreaPath"] ?? ""),
        iterationPath: String(fields["System.IterationPath"] ?? ""),
        tags,
        parentId,
        childIds,
        predecessorIds,
        relations,
    };
}

/**
 * Create a child Product Backlog Item linked to a parent ADO Feature.
 */
export async function createChildPbi(
    config: SfConfig,
    options: {
        parentFeatureId: number;
        title: string;
        descriptionHtml: string;
        acceptanceCriteriaHtml: string;
        areaPath?: string;
        iterationPath?: string;
        tags?: readonly string[];
    },
    runner: ExecRunner = runCommand,
): Promise<CreatedPbiResult> {
    const args = [
        "boards", "work-item", "create",
        "--org", config.adoOrgUrl,
        "--project", config.adoProject,
        "--type", "Product Backlog Item",
        "--title", options.title,
        "--description", options.descriptionHtml,
        "--fields", `Microsoft.VSTS.Common.AcceptanceCriteria=${options.acceptanceCriteriaHtml}`,
        "--output", "json",
    ];
    if (options.areaPath) args.push("--area", options.areaPath);
    if (options.iterationPath) args.push("--iteration", options.iterationPath);
    if (options.tags && options.tags.length > 0) {
        args.push("--fields", `System.Tags=${options.tags.join("; ")}`);
    }

    const res = await runOrThrow(AZ_CMD, args, { timeoutMs: 45_000 }, runner);
    const created = JSON.parse(res.stdout) as { id: number };

    // Link as child of parent Feature.
    await runOrThrow(
        AZ_CMD,
        [
            "boards", "work-item", "relation", "add",
            "--org", config.adoOrgUrl,
            "--id", String(created.id),
            "--relation-type", "parent",
            "--target-id", String(options.parentFeatureId),
            "--output", "json",
        ],
        { timeoutMs: 30_000 },
        runner,
    );

    return {
        id: created.id,
        title: options.title,
        url: `${config.adoOrgUrl}/${config.adoProject}/_workitems/edit/${created.id}`,
    };
}

/**
 * Link two ADO work items with a Predecessor/Successor dependency (dependentId depends on prerequisiteId).
 */
export async function addWorkItemDependency(
    config: SfConfig,
    dependentId: number,
    prerequisiteId: number,
    runner: ExecRunner = runCommand,
): Promise<void> {
    await runOrThrow(
        AZ_CMD,
        [
            "boards", "work-item", "relation", "add",
            "--org", config.adoOrgUrl,
            "--id", String(dependentId),
            "--relation-type", "predecessor",
            "--target-id", String(prerequisiteId),
            "--output", "json",
        ],
        { timeoutMs: 30_000 },
        runner,
    );
}

/**
 * Post a clean human-readable status note on an ADO Feature (optionally adding a tag and/or hyperlink).
 * Never attaches opaque JSON blobs or CAS lock metadata.
 */
export async function postFeatureStatusNote(
    config: SfConfig,
    workItemId: number,
    options: {
        comment: string;
        addTag?: string;
        hyperlinkUrl?: string;
        hyperlinkComment?: string;
    },
    runner: ExecRunner = runCommand,
): Promise<void> {
    const updateArgs = [
        "boards", "work-item", "update",
        "--org", config.adoOrgUrl,
        "--id", String(workItemId),
        "--discussion", options.comment,
        "--output", "json",
    ];

    if (options.addTag) {
        const current = await fetchWorkItem(config, workItemId, runner);
        const merged = new Set([...current.tags, options.addTag]);
        updateArgs.push("--fields", `System.Tags=${[...merged].join("; ")}`);
    }
    await runOrThrow(AZ_CMD, updateArgs, { timeoutMs: 30_000 }, runner);

    if (options.hyperlinkUrl) {
        // Best-effort hyperlink attachment (ignore if identical link already exists).
        await runner(
            AZ_CMD,
            [
                "boards", "work-item", "relation", "add",
                "--org", config.adoOrgUrl,
                "--id", String(workItemId),
                "--relation-type", "hyperlink",
                "--target-url", options.hyperlinkUrl,
                "--output", "json",
            ],
            { timeoutMs: 20_000 },
        );
    }
}

const ADO_RESOURCE_ID = "499b84ac-1321-427f-aa17-267ca6975798";

async function fetchAdoBearerToken(runner: ExecRunner): Promise<string> {
    const res = await runOrThrow(
        AZ_CMD,
        ["account", "get-access-token", "--resource", ADO_RESOURCE_ID, "--query", "accessToken", "-o", "tsv"],
        { timeoutMs: 20_000 },
        runner,
    );
    const token = res.stdout.trim();
    if (!token) {
        throw new Error("Azure CLI returned an empty Azure DevOps access token. Run `az login` and retry.");
    }
    return token;
}

function extractAdoOrgName(orgUrl: string): string {
    const clean = orgUrl.trim().replace(/\/+$/, "");
    const devMatch = clean.match(/^https?:\/\/dev\.azure\.com\/([^/]+)/i);
    if (devMatch) return devMatch[1];
    const vsMatch = clean.match(/^https?:\/\/([^.]+)\.visualstudio\.com/i);
    if (vsMatch) return vsMatch[1];
    return clean;
}

/**
 * Format PR description honoring repository conventions:
 * - For Common/GitHub PRs, put `Fixes AB#<id>` on its own line with NO trailing punctuation.
 * - For cross-org ADO PRs (e.g., Authenticator in `msazure/One` linking an `IdentityDivision/Engineering` PBI),
 *   include `WiClose: https://<org>.visualstudio.com/<project>/_workitems/edit/<id>` per `authenticator/AGENTS.md`.
 */
export function formatPrBody(options: {
    summary: string;
    workItemId?: number | null;
    verificationSummary: string;
    reviewSummary: string;
    testsAdded?: readonly { file: string; coverage: string }[];
    repo?: RepoConfig;
    adoOrgUrl?: string;
    adoProject?: string;
}): string {
    const lines: string[] = [];
    if (options.workItemId) {
        const wiOrg = extractAdoOrgName(options.adoOrgUrl ?? "https://dev.azure.com/IdentityDivision");
        const wiProject = options.adoProject ?? "Engineering";
        const prOrg = options.repo?.provider === "ado" ? options.repo.slug.split("/")[0] ?? "" : "";
        if (options.repo?.provider === "ado" && prOrg && prOrg.toLowerCase() !== wiOrg.toLowerCase()) {
            lines.push(
                `WiClose: https://${wiOrg.toLowerCase()}.visualstudio.com/${encodeURIComponent(wiProject)}/_workitems/edit/${options.workItemId}`,
                "",
            );
        }
        lines.push(`Fixes AB#${options.workItemId}`, "");
    }
    lines.push("## Summary", options.summary.trim(), "");
    if (options.testsAdded && options.testsAdded.length > 0) {
        lines.push("## Tests Added / Updated");
        for (const t of options.testsAdded) {
            lines.push(`- \`${t.file}\`: ${t.coverage}`);
        }
        lines.push("");
    }
    lines.push(
        "## Verification",
        options.verificationSummary.trim(),
        "",
        "## Independent Review",
        options.reviewSummary.trim(),
        "",
    );
    return lines.join("\n");
}

function splitAdoSlug(slug: string): { orgUrl: string; project: string; repoName: string } {
    const [org, project, repoName] = slug.split("/");
    if (!org || !project || !repoName) {
        throw new Error(`Invalid ADO repository slug "${slug}". Expected "org/project/repo".`);
    }
    return { orgUrl: `https://dev.azure.com/${org}`, project, repoName };
}

async function resolveGhEnv(config: SfConfig, repo: RepoConfig, runner: ExecRunner): Promise<NodeJS.ProcessEnv> {
    const configuredAccount = config.githubAccounts[repo.slug] || config.githubAccounts[repo.alias];
    if (configuredAccount) {
        const cleanEnv = buildGhEnv(repo.hostname);
        const tokenRes = await runner(
            "gh",
            ["auth", "token", "--hostname", repo.hostname, "--user", configuredAccount],
            { env: cleanEnv, timeoutMs: 10_000 },
        );
        if (tokenRes.exitCode === 0 && tokenRes.stdout.trim()) {
            return buildGhEnv(repo.hostname, process.env, tokenRes.stdout.trim());
        }
    }
    return buildGhEnv(repo.hostname);
}

/**
 * Non-deadlocking duplicate check: detect existing open PRs matching a branch or work item ID.
 */
export async function findExistingPrs(
    config: SfConfig,
    repo: RepoConfig,
    options: { branch?: string; workItemId?: number | null },
    runner: ExecRunner = runCommand,
): Promise<ExistingPrSummary[]> {
    if (repo.provider === "ado") {
        const { orgUrl, project, repoName } = splitAdoSlug(repo.slug);
        const args = [
            "repos", "pr", "list",
            "--org", orgUrl,
            "--project", project,
            "--repository", repoName,
            "--status", "active",
            "--output", "json",
        ];
        if (options.branch) args.push("--source-branch", options.branch);
        const res = await runner(AZ_CMD, args, { timeoutMs: 30_000 });
        if (res.exitCode !== 0 || !res.stdout.trim()) return [];
        const items = JSON.parse(res.stdout) as Array<{
            pullRequestId: number;
            title?: string;
            sourceRefName?: string;
            status?: string;
        }>;
        return items
            .filter((item) => {
                if (options.branch) return true;
                if (options.workItemId) {
                    const text = `${item.title ?? ""} ${item.sourceRefName ?? ""}`;
                    return text.includes(String(options.workItemId));
                }
                return false;
            })
            .map((item) => ({
                number: item.pullRequestId,
                title: item.title ?? "",
                url: `${orgUrl}/${project}/_git/${repoName}/pullrequest/${item.pullRequestId}`,
                branch: (item.sourceRefName ?? "").replace(/^refs\/heads\//, ""),
                state: item.status ?? "active",
            }));
    }

    const ghEnv = await resolveGhEnv(config, repo, runner);
    const args = [
        "pr", "list",
        "--repo", `${repo.hostname}/${repo.slug}`,
        "--state", "open",
        "--json", "number,title,url,headRefName,state",
        "--limit", "20",
    ];
    if (options.branch) {
        args.push("--head", options.branch);
    } else if (options.workItemId) {
        args.push("--search", String(options.workItemId));
    }
    const res = await runner("gh", args, { env: ghEnv, timeoutMs: 30_000 });
    if (res.exitCode !== 0 || !res.stdout.trim()) return [];
    const items = JSON.parse(res.stdout) as Array<{
        number: number;
        title: string;
        url: string;
        headRefName: string;
        state: string;
    }>;
    return items.map((item) => ({
        number: item.number,
        title: item.title,
        url: item.url,
        branch: item.headRefName,
        state: item.state,
    }));
}

/**
 * Push a worktree branch and create (or reuse) a Pull Request on GitHub, GHE, or ADO.
 */
export async function publishPr(
    config: SfConfig,
    repo: RepoConfig,
    options: {
        worktreePath: string;
        branch: string;
        title: string;
        body: string;
        draft: boolean;
        workItemId?: number | null;
        fetchFn?: typeof globalThis.fetch;
    },
    runner: ExecRunner = runCommand,
): Promise<PublishPrResult> {
    await runOrThrow("git", ["push", "-u", "origin", options.branch], { cwd: options.worktreePath, timeoutMs: 120_000 }, runner);
    const headSha = (await runOrThrow("git", ["rev-parse", "HEAD"], { cwd: options.worktreePath }, runner)).stdout.trim();

    const existing = await findExistingPrs(config, repo, { branch: options.branch }, runner);
    if (existing.length > 0) {
        return {
            url: existing[0].url,
            number: existing[0].number,
            branch: options.branch,
            headSha,
            created: false,
        };
    }

    if (repo.provider === "ado") {
        const { orgUrl, project, repoName } = splitAdoSlug(repo.slug);
        const prOrg = extractAdoOrgName(orgUrl);
        const wiOrg = extractAdoOrgName(config.adoOrgUrl);
        const isSameAdoOrg = prOrg.toLowerCase() === wiOrg.toLowerCase();

        // Create ADO PRs over REST JSON instead of `az.cmd repos pr create --description`
        // so multi-line markdown descriptions are never truncated on Windows and cross-org
        // work items are never passed to the wrong ADO org.
        const token = await fetchAdoBearerToken(runner);
        const payload: Record<string, unknown> = {
            sourceRefName: `refs/heads/${options.branch}`,
            targetRefName: `refs/heads/${repo.baseBranch}`,
            title: options.title,
            description: options.body,
            isDraft: Boolean(options.draft),
        };
        if (options.workItemId && isSameAdoOrg) {
            payload.workItemRefs = [{ id: String(options.workItemId) }];
        }

        const apiUrl = `${orgUrl}/${encodeURIComponent(project)}/_apis/git/repositories/${encodeURIComponent(repoName)}/pullrequests?api-version=7.1`;
        const fetchImpl = options.fetchFn ?? globalThis.fetch;
        const resp = await fetchImpl(apiUrl, {
            method: "POST",
            headers: {
                Authorization: `Bearer ${token}`,
                "Content-Type": "application/json",
                Accept: "application/json",
            },
            body: JSON.stringify(payload),
        });
        if (!resp.ok) {
            const errBody = await resp.text().catch(() => "");
            throw new Error(`ADO PR creation failed (HTTP ${resp.status}): ${errBody.slice(0, 500)}`);
        }
        const created = (await resp.json()) as { pullRequestId: number };
        const prUrl = `${orgUrl}/${project}/_git/${repoName}/pullrequest/${created.pullRequestId}`;

        // For cross-org PRs (e.g., Authenticator in msazure/One -> PBI in IdentityDivision/Engineering),
        // attach the PR hyperlink to the work item in IdentityDivision best-effort.
        if (options.workItemId && !isSameAdoOrg) {
            try {
                await postFeatureStatusNote(
                    config,
                    options.workItemId,
                    { hyperlinkUrl: prUrl },
                    runner,
                );
            } catch {
                // Best-effort cross-org hyperlink; WiClose in PR description remains authoritative.
            }
        }

        return {
            url: prUrl,
            number: created.pullRequestId,
            branch: options.branch,
            headSha,
            created: true,
        };
    }

    const ghEnv = await resolveGhEnv(config, repo, runner);
    const args = [
        "pr", "create",
        "--repo", `${repo.hostname}/${repo.slug}`,
        "--base", repo.baseBranch,
        "--head", options.branch,
        "--title", options.title,
        "--body", options.body,
    ];
    if (options.draft) args.push("--draft");

    const createRes = await runOrThrow("gh", args, { cwd: options.worktreePath, env: ghEnv, timeoutMs: 60_000 }, runner);
    const prUrl = createRes.stdout.trim().split(/\r?\n/).pop()?.trim() ?? "";
    const parsed = parsePrUrl(prUrl);

    // Best-effort software-factory label tagging.
    await runner(
        "gh",
        ["pr", "edit", String(parsed.prNumber), "--repo", `${repo.hostname}/${repo.slug}`, "--add-label", "software-factory"],
        { env: ghEnv, timeoutMs: 15_000 },
    );

    return {
        url: parsed.url,
        number: parsed.prNumber,
        branch: options.branch,
        headSha,
        created: true,
    };
}

/**
 * Fetch a live PR snapshot (status, head SHA, mergeability, CI checks, unresolved review threads)
 * for any GitHub, GHE, or ADO pull request URL.
 */
export async function fetchPrSnapshot(
    config: SfConfig,
    prUrl: string,
    runner: ExecRunner = runCommand,
): Promise<PrSnapshot> {
    const parsed = parsePrUrl(prUrl);
    const repoMatch = Object.values(config.repositories).find(
        (r) => r.slug.toLowerCase() === parsed.slug.toLowerCase(),
    );

    if (parsed.provider === "ado") {
        const orgUrl = `https://dev.azure.com/${parsed.org}`;
        const prRes = await runOrThrow(
            AZ_CMD,
            ["repos", "pr", "show", "--id", String(parsed.prNumber), "--org", orgUrl, "--output", "json"],
            { timeoutMs: 30_000 },
            runner,
        );
        const pr = JSON.parse(prRes.stdout) as {
            title?: string;
            status?: string;
            isDraft?: boolean;
            sourceRefName?: string;
            targetRefName?: string;
            mergeStatus?: string;
            lastMergeSourceCommit?: { commitId?: string };
            repository?: { id?: string };
        };

        const threadsRes = await runner(
            AZ_CMD,
            [
                "devops", "invoke",
                "--org", orgUrl,
                "--area", "git",
                "--resource", "pullRequestThreads",
                "--route-parameters", `project=${parsed.project}`, `repositoryId=${parsed.repoName}`, `pullRequestId=${parsed.prNumber}`,
                "--api-version", "7.1",
                "--output", "json",
            ],
            { timeoutMs: 30_000 },
        );

        const unresolvedThreads: PrReviewThread[] = [];
        if (threadsRes.exitCode === 0 && threadsRes.stdout.trim()) {
            const threadPayload = JSON.parse(threadsRes.stdout) as {
                value?: Array<{
                    id: number;
                    status?: string;
                    isDeleted?: boolean;
                    threadContext?: { filePath?: string; rightFileStart?: { line?: number } };
                    comments?: Array<{ commentType?: string; content?: string; author?: { displayName?: string } }>;
                }>;
            };
            for (const thread of threadPayload.value ?? []) {
                if (thread.isDeleted) continue;
                const status = (thread.status ?? "").toLowerCase();
                if (status !== "active" && status !== "pending") continue;
                const firstHumanOrBot = (thread.comments ?? []).find((c) => c.commentType !== "system" && c.content?.trim());
                if (!firstHumanOrBot) continue;
                unresolvedThreads.push({
                    id: String(thread.id),
                    filePath: thread.threadContext?.filePath?.replace(/^\//, "") ?? null,
                    line: thread.threadContext?.rightFileStart?.line ?? null,
                    author: firstHumanOrBot.author?.displayName ?? "reviewer",
                    body: (firstHumanOrBot.content ?? "").slice(0, 1500),
                    isResolved: false,
                });
            }
        }

        const policiesRes = await runner(
            AZ_CMD,
            ["repos", "pr", "policy", "list", "--id", String(parsed.prNumber), "--org", orgUrl, "--output", "json"],
            { timeoutMs: 30_000 },
        );
        const checks: PrCheckStatus[] = [];
        if (policiesRes.exitCode === 0 && policiesRes.stdout.trim()) {
            const policies = JSON.parse(policiesRes.stdout) as Array<{
                status?: string;
                configuration?: { type?: { displayName?: string }; settings?: { displayName?: string } };
            }>;
            for (const p of policies) {
                const name = p.configuration?.settings?.displayName || p.configuration?.type?.displayName || "policy";
                const status = String(p.status ?? "unknown");
                checks.push({ name, status, conclusion: status });
            }
        }

        return {
            parsed,
            title: pr.title ?? "",
            state: pr.status ?? "active",
            isDraft: Boolean(pr.isDraft),
            headBranch: (pr.sourceRefName ?? "").replace(/^refs\/heads\//, ""),
            headSha: pr.lastMergeSourceCommit?.commitId ?? "",
            baseBranch: (pr.targetRefName ?? "").replace(/^refs\/heads\//, ""),
            mergeable: pr.mergeStatus ?? "unknown",
            checks,
            unresolvedThreads,
            changedFiles: [],
        };
    }

    // GitHub / GHE snapshot via gh CLI
    const ghEnv = repoMatch
        ? await resolveGhEnv(config, repoMatch, runner)
        : buildGhEnv(parsed.hostname);

    const viewRes = await runOrThrow(
        "gh",
        [
            "pr", "view", String(parsed.prNumber),
            "--repo", `${parsed.hostname}/${parsed.slug}`,
            "--json", "title,state,isDraft,headRefName,headRefOid,baseRefName,mergeable,mergeStateStatus,statusCheckRollup,files",
        ],
        { env: ghEnv, timeoutMs: 30_000 },
        runner,
    );
    const pr = JSON.parse(viewRes.stdout) as {
        title: string;
        state: string;
        isDraft: boolean;
        headRefName: string;
        headRefOid: string;
        baseRefName: string;
        mergeable: string;
        mergeStateStatus?: string;
        statusCheckRollup?: Array<{ name?: string; context?: string; status?: string; state?: string; conclusion?: string; detailsUrl?: string }>;
        files?: Array<{ path: string }>;
    };

    const checks: PrCheckStatus[] = (pr.statusCheckRollup ?? []).map((c) => ({
        name: c.name || c.context || "check",
        status: c.status || c.state || "UNKNOWN",
        conclusion: c.conclusion || c.state || "",
        url: c.detailsUrl,
    }));

    // Fetch unresolved inline review threads via GraphQL
    const [owner, repoName] = parsed.slug.split("/");
    const gqlQuery = `query($owner:String!,$name:String!,$number:Int!){repository(owner:$owner,name:$name){pullRequest(number:$number){reviewThreads(first:50){nodes{id isResolved path line comments(first:3){nodes{author{login} body}}}}}}}`;
    const gqlRes = await runner(
        "gh",
        [
            "api", "graphql",
            "--hostname", parsed.hostname,
            "-f", `query=${gqlQuery}`,
            "-F", `owner=${owner}`,
            "-F", `name=${repoName}`,
            "-F", `number=${parsed.prNumber}`,
        ],
        { env: ghEnv, timeoutMs: 30_000 },
    );

    const unresolvedThreads: PrReviewThread[] = [];
    if (gqlRes.exitCode === 0 && gqlRes.stdout.trim()) {
        const gql = JSON.parse(gqlRes.stdout) as {
            data?: {
                repository?: {
                    pullRequest?: {
                        reviewThreads?: {
                            nodes?: Array<{
                                id: string;
                                isResolved: boolean;
                                path: string | null;
                                line: number | null;
                                comments?: { nodes?: Array<{ author?: { login?: string }; body?: string }> };
                            }>;
                        };
                    };
                };
            };
        };
        for (const node of gql.data?.repository?.pullRequest?.reviewThreads?.nodes ?? []) {
            if (node.isResolved) continue;
            const first = node.comments?.nodes?.[0];
            if (!first?.body?.trim()) continue;
            unresolvedThreads.push({
                id: node.id,
                filePath: node.path,
                line: node.line,
                author: first.author?.login ?? "reviewer",
                body: first.body.slice(0, 1500),
                isResolved: false,
            });
        }
    }

    return {
        parsed,
        title: pr.title,
        state: pr.state,
        isDraft: pr.isDraft,
        headBranch: pr.headRefName,
        headSha: pr.headRefOid,
        baseBranch: pr.baseRefName,
        mergeable: pr.mergeStateStatus || pr.mergeable || "UNKNOWN",
        checks,
        unresolvedThreads,
        changedFiles: (pr.files ?? []).map((f) => f.path),
    };
}

/**
 * Post a reply referencing the repair commit and resolve/mark fixed an addressed inline PR review thread.
 * Supports Azure DevOps (REST API) and GitHub / GitHub Enterprise (GraphQL via `gh`).
 */
export async function resolvePrReviewThread(
    config: SfConfig,
    parsed: ParsedPrUrl,
    threadId: string,
    replyBody: string,
    runner: ExecRunner = runCommand,
    fetchFn: typeof globalThis.fetch = globalThis.fetch,
): Promise<boolean> {
    const cleanId = threadId.trim();
    if (!cleanId) return false;

    if (parsed.provider === "ado") {
        const orgUrl = `https://dev.azure.com/${parsed.org}`;
        const token = await fetchAdoBearerToken(runner);
        const headers = {
            Authorization: `Bearer ${token}`,
            "Content-Type": "application/json",
            Accept: "application/json",
        };
        const baseThreadUrl =
            `${orgUrl}/${encodeURIComponent(parsed.project)}/_apis/git/repositories/${encodeURIComponent(parsed.repoName)}` +
            `/pullRequests/${parsed.prNumber}/threads/${encodeURIComponent(cleanId)}`;

        const replyResp = await fetchFn(`${baseThreadUrl}/comments?api-version=7.1`, {
            method: "POST",
            headers,
            body: JSON.stringify({
                content: replyBody,
                parentCommentId: 1,
                commentType: 1,
            }),
        });
        if (!replyResp.ok) return false;

        const patchResp = await fetchFn(`${baseThreadUrl}?api-version=7.1`, {
            method: "PATCH",
            headers,
            body: JSON.stringify({ status: "fixed" }),
        });
        return patchResp.ok;
    }

    const repoMatch = Object.values(config.repositories).find(
        (r) => r.slug.toLowerCase() === parsed.slug.toLowerCase(),
    );
    const ghEnv = repoMatch
        ? await resolveGhEnv(config, repoMatch, runner)
        : buildGhEnv(parsed.hostname);

    const mutation =
        `mutation($threadId:ID!,$body:String!){` +
        `addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$threadId,body:$body}){comment{id}} ` +
        `resolveReviewThread(input:{threadId:$threadId}){thread{isResolved}}` +
        `}`;
    const res = await runner(
        "gh",
        [
            "api", "graphql",
            "--hostname", parsed.hostname,
            "-f", `query=${mutation}`,
            "-F", `threadId=${cleanId}`,
            "-F", `body=${replyBody}`,
        ],
        { env: ghEnv, timeoutMs: 30_000 },
    );
    return res.exitCode === 0;
}
