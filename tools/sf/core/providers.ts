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
    buildId?: number;
    buildResult?: string;
    failedJobs?: string[];
    diagnosticExcerpt?: string;
}

export interface PrApprovalSummary {
    decision: "approved" | "changes-requested" | "review-required" | "unknown";
    approvedBy: string[];
    changesRequestedBy: string[];
    requiredApprovalsMet: boolean;
}

export interface PrReviewThread {
    id: string;
    filePath: string | null;
    line: number | null;
    author: string;
    isBot?: boolean;
    lastUpdatedAt?: string | null;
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
    approval?: PrApprovalSummary;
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
        comment?: string;
        addTag?: string;
        hyperlinkUrl?: string;
        hyperlinkComment?: string;
    },
    runner: ExecRunner = runCommand,
): Promise<void> {
    const trimmedComment = options.comment?.trim();
    if (trimmedComment || options.addTag) {
        const updateArgs = [
            "boards", "work-item", "update",
            "--org", config.adoOrgUrl,
            "--id", String(workItemId),
            "--output", "json",
        ];
        if (trimmedComment) {
            updateArgs.push("--discussion", trimmedComment);
        }
        if (options.addTag) {
            const current = await fetchWorkItem(config, workItemId, runner);
            const merged = new Set([...current.tags, options.addTag]);
            updateArgs.push("--fields", `System.Tags=${[...merged].join("; ")}`);
        }
        await runOrThrow(AZ_CMD, updateArgs, { timeoutMs: 30_000 }, runner);
    }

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

const ADO_PR_DESCRIPTION_MAX_CHARS = 3900;
const ADO_PR_TRUNCATION_NOTE = "\n\n...(truncated to fit Azure DevOps 4,000-character PR description limit)";

/**
 * Enforce Azure DevOps's 4,000-character PR description ceiling while preserving
 * leading `WiClose:` / `Fixes AB#` / `Related ADO Feature:` linkage lines intact.
 */
export function truncateAdoPrDescription(body: string, maxChars = ADO_PR_DESCRIPTION_MAX_CHARS): string {
    if (body.length <= maxChars) return body;
    const lines = body.split("\n");
    const headerLines: string[] = [];
    let idx = 0;
    while (idx < lines.length) {
        const trimmed = lines[idx].trim();
        if (
            trimmed === "" ||
            /^WiClose:\s+/i.test(trimmed) ||
            /^(?:Fixes|Relates to)\s+AB#\d+/i.test(trimmed) ||
            /^Related ADO Feature:/i.test(trimmed)
        ) {
            headerLines.push(lines[idx]);
            idx++;
        } else {
            break;
        }
    }
    const header = headerLines.join("\n");
    const rest = lines.slice(idx).join("\n");
    const budget = Math.max(0, maxChars - ADO_PR_TRUNCATION_NOTE.length);
    if (header.length >= budget) {
        return header.slice(0, budget).trimEnd() + ADO_PR_TRUNCATION_NOTE;
    }
    const restBudget = budget - header.length - (header ? 1 : 0);
    const trimmedRest = rest.slice(0, Math.max(0, restBudget)).trimEnd();
    return (header ? `${header}\n${trimmedRest}` : trimmedRest).trimEnd() + ADO_PR_TRUNCATION_NOTE;
}

const ADVISORY_BOT_BANNER_PATTERNS = [
    /<!--\s*authapp-review-intelligence:/i,
    /^##\s*(?:🤖\s*)?AuthApp PR Reviewer\b/im,
    /^##\s*AI review intelligence\b/im,
    /^\*\*Automated PR Review Summary\*\*/im,
];

const LIKELY_BOT_AUTHOR_RE =
    /(?:\[bot\]$|^(?:copilot|github-actions|dependabot|renovate|one build service|authapp pr reviewer|microsoft-github-policy-service)\b|\b(?:build service|pr reviewer|automation bot)\b)/i;

/**
 * Heuristic check identifying automated reviewer/service accounts vs. human teammates.
 */
export function isLikelyBotAuthor(authorName: string, isContainer = false): boolean {
    if (isContainer) return true;
    return LIKELY_BOT_AUTHOR_RE.test((authorName || "").trim());
}

/**
 * Returns true for PR-level automated summary banners (never inline code review comments
 * and never human PR-level comments) that otherwise pollute active thread counts across pushes.
 */
export function isAdvisoryBotSummaryThread(thread: { filePath: string | null; body: string }): boolean {
    if (thread.filePath) return false;
    return ADVISORY_BOT_BANNER_PATTERNS.some((re) => re.test(thread.body));
}

function extractAdoOrgName(orgUrl: string): string {
    const clean = orgUrl.trim().replace(/\/+$/, "");
    const devMatch = clean.match(/^https?:\/\/dev\.azure\.com\/([^/]+)/i);
    if (devMatch) return devMatch[1];
    const vsMatch = clean.match(/^https?:\/\/([^.]+)\.visualstudio\.com/i);
    if (vsMatch) return vsMatch[1];
    return clean;
}

export interface PrStackBannerContext {
    parentPrUrl: string;
    parentPbiId?: number | null;
    parentBranch: string;
    repoDefaultBase: string;
    position?: number;
    total?: number;
    submodulePin?: {
        path: string;
        commitSha: string;
        upstreamRepo: string;
        upstreamDefaultBase: string;
        upstreamBranch?: string;
    } | null;
}

/**
 * Format PR description honoring repository conventions:
 * - For Common/GitHub PRs, put `Fixes AB#<id>` on its own line with NO trailing punctuation.
 * - For cross-org ADO PRs (e.g., Authenticator in `msazure/One` linking an `IdentityDivision/Engineering` PBI),
 *   include `WiClose: https://<org>.visualstudio.com/<project>/_workitems/edit/<id>` per `authenticator/AGENTS.md`.
 * - For stacked PRs (same-repo or cross-repo submodule pins), adds a clear stack/merge-order banner below work-item links.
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
    stackContext?: PrStackBannerContext | null;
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
    if (options.stackContext) {
        const sc = options.stackContext;
        const parentRef = sc.parentPbiId ? `${sc.parentPrUrl} (AB#${sc.parentPbiId})` : sc.parentPrUrl;
        if (sc.submodulePin) {
            const sp = sc.submodulePin;
            const shaShort = sp.commitSha ? sp.commitSha.slice(0, 10) : "PR head";
            const branchNote = sp.upstreamBranch ? ` (\`${sp.upstreamBranch}\`)` : "";
            lines.push(
                `> **Cross-Repo Stacked PR (DO NOT MERGE BEFORE UPSTREAM)** · Depends on ${parentRef}`,
                `> Submodule \`${sp.path}\` is temporarily pinned to unmerged \`${sp.upstreamRepo}\` PR commit \`${shaShort}\`${branchNote}.`,
                `> Once ${sc.parentPrUrl} merges into \`${sp.upstreamRepo}/${sp.upstreamDefaultBase}\`, Factory will bump \`${sp.path}\` to \`origin/${sp.upstreamDefaultBase}\`, re-run CI, and mark this PR ready for review.`,
                "",
            );
        } else {
            const posLabel = sc.position && sc.total ? ` (${sc.position}/${sc.total})` : "";
            lines.push(
                `> **Stacked PR${posLabel}** · Depends on ${parentRef} · Base: \`${sc.parentBranch}\``,
                `> Full CI policies run automatically once the parent PR merges and this PR is rebased & retargeted to \`${sc.repoDefaultBase}\`.`,
                "",
            );
        }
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
        targetBranch?: string;
        title: string;
        body: string;
        draft: boolean;
        workItemId?: number | null;
        fetchFn?: typeof globalThis.fetch;
    },
    runner: ExecRunner = runCommand,
): Promise<PublishPrResult> {
    const targetBranch = options.targetBranch?.trim() || repo.baseBranch;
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
            targetRefName: `refs/heads/${targetBranch}`,
            title: options.title,
            description: truncateAdoPrDescription(options.body),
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
                    {
                        comment: `Software Factory v2 opened cross-org PR (${repo.alias}): ${prUrl}`,
                        hyperlinkUrl: prUrl,
                    },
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
        "--base", targetBranch,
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

interface AdoTimelineRecord {
    id?: string;
    parentId?: string | null;
    type?: string;
    name?: string;
    state?: string;
    result?: string;
    issues?: Array<{ type?: string; message?: string }>;
    log?: { url?: string };
}

async function fetchAdoBuildDiagnostics(
    orgUrl: string,
    project: string,
    buildId: number,
    headers: Record<string, string>,
    fetchFn: typeof globalThis.fetch,
): Promise<{ buildResult?: string; failedJobs: string[]; diagnosticExcerpt?: string; webUrl?: string }> {
    const encodedProject = encodeURIComponent(project);
    const buildUrl = `${orgUrl}/${encodedProject}/_apis/build/builds/${buildId}?api-version=7.1`;
    const timelineUrl = `${orgUrl}/${encodedProject}/_apis/build/builds/${buildId}/timeline?api-version=7.1`;

    try {
        const [buildResp, tlResp] = await Promise.all([
            fetchFn(buildUrl, { headers }),
            fetchFn(timelineUrl, { headers }),
        ]);

        let buildResult: string | undefined;
        let webUrl: string | undefined;
        if (buildResp.ok) {
            const b = (await buildResp.json()) as {
                result?: string;
                status?: string;
                _links?: { web?: { href?: string } };
            };
            buildResult = b.result || b.status;
            webUrl = b._links?.web?.href;
        }

        const failedJobs: string[] = [];
        const issueLines: string[] = [];
        let firstFailedTaskLogUrl: string | undefined;

        if (tlResp.ok) {
            const tl = (await tlResp.json()) as { records?: AdoTimelineRecord[] };
            const records = tl.records ?? [];
            const jobNameById = new Map<string, string>();
            for (const r of records) {
                if (r.type === "Job" && r.id && r.name) {
                    jobNameById.set(r.id, r.name);
                }
            }

            const isBadResult = (res?: string): boolean => {
                const low = (res ?? "").toLowerCase();
                return low === "failed" || low === "succeededwithissues" || low === "canceled" || low === "cancelled";
            };

            for (const r of records) {
                if (r.type === "Job" && isBadResult(r.result) && r.name) {
                    failedJobs.push(`${r.name} (${r.result})`);
                }
            }

            for (const r of records) {
                if (!isBadResult(r.result)) continue;
                if (r.type !== "Task" && r.type !== "Job") continue;
                const jobName = r.type === "Job" ? r.name : (r.parentId ? jobNameById.get(r.parentId) : undefined);
                const prefix = jobName && jobName !== r.name ? `[${jobName} / ${r.name}]` : `[${r.name ?? r.type}]`;
                const errs = (r.issues ?? [])
                    .filter((i) => (i.type ?? "").toLowerCase() === "error" && i.message?.trim())
                    .map((i) => i.message!.trim().replace(/\s+/g, " "));
                if (errs.length > 0) {
                    for (const msg of errs.slice(0, 4)) {
                        issueLines.push(`${prefix} ${msg.slice(0, 320)}`);
                    }
                } else if (r.type === "Task") {
                    issueLines.push(`${prefix} finished with result=${r.result}`);
                }
                if (!firstFailedTaskLogUrl && r.type === "Task" && r.log?.url) {
                    firstFailedTaskLogUrl = r.log.url;
                }
            }
        }

        let excerpt = issueLines.join("\n").slice(0, 1400);
        if (excerpt.length < 200 && firstFailedTaskLogUrl) {
            try {
                const logResp = await fetchFn(firstFailedTaskLogUrl, { headers: { Authorization: headers.Authorization } });
                if (logResp.ok) {
                    const logText = await logResp.text();
                    const tail = logText.split(/\r?\n/).slice(-35).join("\n").trim();
                    if (tail) {
                        excerpt = `${excerpt ? `${excerpt}\n` : ""}${tail.slice(-1200)}`.slice(0, 1800);
                    }
                }
            } catch {
                // Best-effort task log tail.
            }
        }

        return {
            buildResult,
            failedJobs,
            diagnosticExcerpt: excerpt || undefined,
            webUrl,
        };
    } catch {
        return { failedJobs: [] };
    }
}

/**
 * Fetch a live PR snapshot (status, head SHA, mergeability, CI checks with ADO build diagnostics,
 * and actionable unresolved review threads) for any GitHub, GHE, or ADO pull request URL.
 */
export async function fetchPrSnapshot(
    config: SfConfig,
    prUrl: string,
    runner: ExecRunner = runCommand,
    fetchFn: typeof globalThis.fetch = globalThis.fetch,
): Promise<PrSnapshot> {
    const parsed = parsePrUrl(prUrl);
    const repoMatch = Object.values(config.repositories).find(
        (r) => r.slug.toLowerCase() === parsed.slug.toLowerCase(),
    );

    if (parsed.provider === "ado") {
        const orgUrl = `https://dev.azure.com/${parsed.org}`;
        const token = await fetchAdoBearerToken(runner);
        const headers = {
            Authorization: `Bearer ${token}`,
            Accept: "application/json",
        };
        const encProj = encodeURIComponent(parsed.project);
        const encRepo = encodeURIComponent(parsed.repoName);
        const prBaseUrl = `${orgUrl}/${encProj}/_apis/git/repositories/${encRepo}/pullRequests/${parsed.prNumber}`;

        const prResp = await fetchFn(`${prBaseUrl}?api-version=7.1`, { headers });
        if (!prResp.ok) {
            const errText = await prResp.text().catch(() => "");
            throw new Error(`Failed to fetch ADO PR #${parsed.prNumber} (HTTP ${prResp.status}): ${errText.slice(0, 300)}`);
        }
        const pr = (await prResp.json()) as {
            title?: string;
            status?: string;
            isDraft?: boolean;
            sourceRefName?: string;
            targetRefName?: string;
            mergeStatus?: string;
            lastMergeSourceCommit?: { commitId?: string };
            repository?: { id?: string; project?: { id?: string } };
            reviewers?: Array<{ displayName?: string; uniqueName?: string; vote?: number; isContainer?: boolean }>;
        };

        let projectId = pr.repository?.project?.id;
        if (!projectId) {
            const projResp = await fetchFn(`${orgUrl}/_apis/projects/${encProj}?api-version=7.1`, { headers }).catch(() => null);
            if (projResp?.ok) {
                const projData = (await projResp.json()) as { id?: string };
                projectId = projData.id;
            }
        }

        if (!projectId) {
            throw new Error(`Failed to resolve ADO project ID for PR #${parsed.prNumber}; refusing incomplete snapshot.`);
        }

        const [threadsResp, policiesResp] = await Promise.all([
            fetchFn(`${prBaseUrl}/threads?api-version=7.1`, { headers }),
            fetchFn(
                `${orgUrl}/${encProj}/_apis/policy/evaluations?artifactId=${encodeURIComponent(`vstfs:///CodeReview/CodeReviewId/${projectId}/${parsed.prNumber}`)}&api-version=7.1-preview.1`,
                { headers },
            ),
        ]);

        // Fail closed when required thread or policy endpoints fail so unknown state never becomes
        // "0 open comments / green CI / approved-ready-to-merge".
        if (!threadsResp.ok) {
            const errText = await threadsResp.text().catch(() => "");
            throw new Error(`Failed to fetch ADO PR #${parsed.prNumber} review threads (HTTP ${threadsResp.status}): ${errText.slice(0, 300)}`);
        }
        if (!policiesResp.ok) {
            const errText = await policiesResp.text().catch(() => "");
            throw new Error(`Failed to fetch ADO PR #${parsed.prNumber} policy evaluations (HTTP ${policiesResp.status}): ${errText.slice(0, 300)}`);
        }

        const unresolvedThreads: PrReviewThread[] = [];
        {
            const threadPayload = (await threadsResp.json()) as {
                value?: Array<{
                    id: number;
                    status?: string;
                    isDeleted?: boolean;
                    lastUpdatedDate?: string;
                    threadContext?: { filePath?: string; rightFileStart?: { line?: number } };
                    comments?: Array<{
                        commentType?: string;
                        content?: string;
                        publishedDate?: string;
                        lastUpdatedDate?: string;
                        author?: { displayName?: string; isContainer?: boolean };
                    }>;
                }>;
            };
            for (const thread of threadPayload.value ?? []) {
                if (thread.isDeleted) continue;
                const status = (thread.status ?? "").toLowerCase();
                if (status !== "active" && status !== "pending") continue;
                const nonSystemComments = (thread.comments ?? []).filter((c) => c.commentType !== "system" && c.content?.trim());
                const firstHumanOrBot = nonSystemComments[0];
                if (!firstHumanOrBot) continue;
                const latestComment = nonSystemComments[nonSystemComments.length - 1];
                const filePath = thread.threadContext?.filePath?.replace(/^\//, "") ?? null;
                const body = (firstHumanOrBot.content ?? "").slice(0, 1500);
                if (isAdvisoryBotSummaryThread({ filePath, body })) continue;
                const authorName = firstHumanOrBot.author?.displayName ?? "reviewer";
                unresolvedThreads.push({
                    id: String(thread.id),
                    filePath,
                    line: thread.threadContext?.rightFileStart?.line ?? null,
                    author: authorName,
                    isBot: isLikelyBotAuthor(authorName, Boolean(firstHumanOrBot.author?.isContainer)),
                    lastUpdatedAt: latestComment?.lastUpdatedDate || latestComment?.publishedDate || thread.lastUpdatedDate || null,
                    body,
                    isResolved: false,
                });
            }
        }

        const checks: PrCheckStatus[] = [];
        {
            const evalPayload = (await policiesResp.json()) as {
                value?: Array<{
                    status?: string;
                    context?: { buildId?: number; isExpired?: boolean };
                    configuration?: {
                        isEnabled?: boolean;
                        type?: { displayName?: string };
                        settings?: { displayName?: string };
                    };
                }>;
            };
            for (const p of evalPayload.value ?? []) {
                if (p.configuration?.isEnabled === false) continue;
                const name = p.configuration?.settings?.displayName || p.configuration?.type?.displayName || "policy";
                const status = String(p.status ?? "unknown");
                const buildId = typeof p.context?.buildId === "number" && p.context.buildId > 0 ? p.context.buildId : undefined;
                checks.push({
                    name,
                    status,
                    conclusion: status,
                    ...(buildId ? { buildId, url: `${orgUrl}/${parsed.project}/_build/results?buildId=${buildId}` } : {}),
                });
            }
        }

        // Enrich failed/rejected build policies (up to 3) with exact build result, failed job names, and error lines.
        const failedBuildChecks = checks
            .filter((c) => {
                if (!c.buildId) return false;
                const low = c.conclusion.toLowerCase();
                return low === "rejected" || low === "failed" || low === "failure" || low === "broken";
            })
            .slice(0, 3);

        await Promise.all(
            failedBuildChecks.map(async (check) => {
                const diag = await fetchAdoBuildDiagnostics(orgUrl, parsed.project, check.buildId!, headers, fetchFn);
                if (diag.buildResult) check.buildResult = diag.buildResult;
                if (diag.failedJobs.length > 0) check.failedJobs = diag.failedJobs;
                if (diag.diagnosticExcerpt) check.diagnosticExcerpt = diag.diagnosticExcerpt;
                if (diag.webUrl) check.url = diag.webUrl;
            }),
        );

        const approvedBy: string[] = [];
        const changesRequestedBy: string[] = [];
        for (const rev of pr.reviewers ?? []) {
            if (rev.isContainer) continue;
            const name = rev.displayName || rev.uniqueName || "reviewer";
            const vote = typeof rev.vote === "number" ? rev.vote : 0;
            if (vote >= 5) approvedBy.push(name);
            else if (vote <= -5) changesRequestedBy.push(name);
        }
        const reviewerPolicies = checks.filter((c) =>
            /^(?:required reviewers|minimum number of reviewers)$/i.test(c.name.trim()),
        );
        const requiredApprovalsMet = reviewerPolicies.length > 0
            ? reviewerPolicies.every((p) => p.status.toLowerCase() === "approved")
            : approvedBy.length > 0 && changesRequestedBy.length === 0;
        const approval: PrApprovalSummary = {
            decision:
                changesRequestedBy.length > 0
                    ? "changes-requested"
                    : requiredApprovalsMet && (approvedBy.length > 0 || reviewerPolicies.length > 0)
                        ? "approved"
                        : "review-required",
            approvedBy,
            changesRequestedBy,
            requiredApprovalsMet,
        };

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
            approval,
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
            "--json", "title,state,isDraft,headRefName,headRefOid,baseRefName,mergeable,mergeStateStatus,reviewDecision,reviews,statusCheckRollup,files",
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
        reviewDecision?: string;
        reviews?: Array<{ author?: { login?: string }; state?: string }>;
        statusCheckRollup?: Array<{ name?: string; context?: string; status?: string; state?: string; conclusion?: string; detailsUrl?: string }>;
        files?: Array<{ path: string }>;
    };

    const checks: PrCheckStatus[] = (pr.statusCheckRollup ?? []).map((c) => ({
        name: c.name || c.context || "check",
        status: c.status || c.state || "UNKNOWN",
        conclusion: c.conclusion || c.state || "",
        url: c.detailsUrl,
    }));

    // Fetch ALL unresolved inline review threads via paginated GraphQL (fail closed on error or truncation)
    const [owner, repoName] = parsed.slug.split("/");
    const gqlQuery = `query($owner:String!,$name:String!,$number:Int!,$cursor:String){repository(owner:$owner,name:$name){pullRequest(number:$number){reviewThreads(first:50,after:$cursor){pageInfo{hasNextPage endCursor} nodes{id isResolved path line comments(last:5){nodes{author{login} body updatedAt}}}}}}}`;

    const unresolvedThreads: PrReviewThread[] = [];
    const MAX_THREAD_PAGES = 20;
    let cursor: string | null = null;
    let hasMorePages = true;

    for (let page = 0; page < MAX_THREAD_PAGES && hasMorePages; page++) {
        const gqlArgs = [
            "api", "graphql",
            "--hostname", parsed.hostname,
            "-f", `query=${gqlQuery}`,
            "-F", `owner=${owner}`,
            "-F", `name=${repoName}`,
            "-F", `number=${parsed.prNumber}`,
        ];
        if (cursor) {
            gqlArgs.push("-F", `cursor=${cursor}`);
        }
        const gqlRes = await runner("gh", gqlArgs, { env: ghEnv, timeoutMs: 30_000 });

        if (gqlRes.exitCode !== 0 || !gqlRes.stdout.trim()) {
            throw new Error(
                `Failed to fetch GitHub PR #${parsed.prNumber} review threads (exit ${gqlRes.exitCode}): ${(gqlRes.stderr || "empty GraphQL response").slice(0, 300)}`,
            );
        }

        const gql = JSON.parse(gqlRes.stdout) as {
            errors?: Array<{ message?: string }>;
            data?: {
                repository?: {
                    pullRequest?: {
                        reviewThreads?: {
                            pageInfo?: { hasNextPage?: boolean; endCursor?: string | null };
                            nodes?: Array<{
                                id: string;
                                isResolved: boolean;
                                path: string | null;
                                line: number | null;
                                comments?: { nodes?: Array<{ author?: { login?: string }; body?: string; updatedAt?: string }> };
                            }>;
                        };
                    };
                };
            };
        };
        if (gql.errors && gql.errors.length > 0) {
            throw new Error(
                `GitHub GraphQL review-thread query failed for PR #${parsed.prNumber}: ${gql.errors.map((e) => e.message || "error").join("; ")}`,
            );
        }
        const conn = gql.data?.repository?.pullRequest?.reviewThreads;
        if (!conn) {
            throw new Error(`Incomplete GraphQL review-thread payload for PR #${parsed.prNumber}.`);
        }
        for (const node of conn.nodes ?? []) {
            if (node.isResolved) continue;
            const nodes = node.comments?.nodes ?? [];
            const first = nodes[0];
            if (!first?.body?.trim()) continue;
            const latest = nodes[nodes.length - 1];
            const authorLogin = first.author?.login ?? "reviewer";
            unresolvedThreads.push({
                id: node.id,
                filePath: node.path,
                line: node.line,
                author: authorLogin,
                isBot: isLikelyBotAuthor(authorLogin),
                lastUpdatedAt: latest?.updatedAt ?? null,
                body: first.body.slice(0, 1500),
                isResolved: false,
            });
        }

        hasMorePages = Boolean(conn.pageInfo?.hasNextPage);
        cursor = conn.pageInfo?.endCursor ?? null;
        if (hasMorePages && !cursor) {
            throw new Error(`GitHub review-thread pagination for PR #${parsed.prNumber} reported hasNextPage without endCursor.`);
        }
    }

    if (hasMorePages) {
        throw new Error(`GitHub PR #${parsed.prNumber} exceeded ${MAX_THREAD_PAGES} review-thread pages; refusing truncated snapshot.`);
    }

    const latestReviewByUser = new Map<string, string>();
    for (const r of pr.reviews ?? []) {
        const login = r.author?.login?.trim();
        const st = (r.state ?? "").toUpperCase();
        if (!login || (st !== "APPROVED" && st !== "CHANGES_REQUESTED" && st !== "DISMISSED")) continue;
        latestReviewByUser.set(login, st);
    }
    const ghApprovedBy = [...latestReviewByUser.entries()].filter(([, st]) => st === "APPROVED").map(([u]) => u);
    const ghChangesRequestedBy = [...latestReviewByUser.entries()].filter(([, st]) => st === "CHANGES_REQUESTED").map(([u]) => u);
    const rd = (pr.reviewDecision ?? "").toUpperCase();
    const ghApproval: PrApprovalSummary = {
        decision:
            rd === "CHANGES_REQUESTED" || ghChangesRequestedBy.length > 0
                ? "changes-requested"
                : rd === "APPROVED" || (rd === "" && ghApprovedBy.length > 0 && ghChangesRequestedBy.length === 0)
                    ? "approved"
                    : rd === "REVIEW_REQUIRED"
                        ? "review-required"
                        : "unknown",
        approvedBy: ghApprovedBy,
        changesRequestedBy: ghChangesRequestedBy,
        requiredApprovalsMet: rd === "APPROVED" || (rd === "" && ghApprovedBy.length > 0 && ghChangesRequestedBy.length === 0),
    };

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
        approval: ghApproval,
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

/**
 * Retarget an existing PR's base branch (e.g., when a stacked parent PR merges into `working`/`dev`)
 * and optionally mark it ready for review (`isDraft: false` / `gh pr ready`).
 */
export async function retargetPr(
    config: SfConfig,
    parsed: ParsedPrUrl,
    options: { targetBranch: string; markReady?: boolean },
    runner: ExecRunner = runCommand,
    fetchFn: typeof globalThis.fetch = globalThis.fetch,
): Promise<boolean> {
    const targetBranch = options.targetBranch.trim().replace(/^refs\/heads\//, "");
    if (!targetBranch) return false;

    if (parsed.provider === "ado") {
        const orgUrl = `https://dev.azure.com/${parsed.org}`;
        const token = await fetchAdoBearerToken(runner);
        const url =
            `${orgUrl}/${encodeURIComponent(parsed.project)}/_apis/git/repositories/${encodeURIComponent(parsed.repoName)}` +
            `/pullRequests/${parsed.prNumber}?api-version=7.1`;
        const body: Record<string, unknown> = {
            targetRefName: `refs/heads/${targetBranch}`,
        };
        if (options.markReady) {
            body.isDraft = false;
        }
        const resp = await fetchFn(url, {
            method: "PATCH",
            headers: {
                Authorization: `Bearer ${token}`,
                "Content-Type": "application/json",
                Accept: "application/json",
            },
            body: JSON.stringify(body),
        });
        return resp.ok;
    }

    const repoMatch = Object.values(config.repositories).find(
        (r) => r.slug.toLowerCase() === parsed.slug.toLowerCase(),
    );
    const ghEnv = repoMatch
        ? await resolveGhEnv(config, repoMatch, runner)
        : buildGhEnv(parsed.hostname);

    const editRes = await runner(
        "gh",
        [
            "pr", "edit", String(parsed.prNumber),
            "--repo", `${parsed.hostname}/${parsed.slug}`,
            "--base", targetBranch,
        ],
        { env: ghEnv, timeoutMs: 30_000 },
    );
    if (editRes.exitCode !== 0) return false;

    if (options.markReady) {
        const readyRes = await runner(
            "gh",
            [
                "pr", "ready", String(parsed.prNumber),
                "--repo", `${parsed.hostname}/${parsed.slug}`,
            ],
            { env: ghEnv, timeoutMs: 30_000 },
        );
        return readyRes.exitCode === 0;
    }
    return true;
}

/**
 * Mark an existing Draft PR Ready for review without changing its target branch.
 */
export async function markPrReady(
    config: SfConfig,
    parsed: ParsedPrUrl,
    runner: ExecRunner = runCommand,
    fetchFn: typeof globalThis.fetch = globalThis.fetch,
): Promise<boolean> {
    if (parsed.provider === "ado") {
        const orgUrl = `https://dev.azure.com/${parsed.org}`;
        const token = await fetchAdoBearerToken(runner);
        const url =
            `${orgUrl}/${encodeURIComponent(parsed.project)}/_apis/git/repositories/${encodeURIComponent(parsed.repoName)}` +
            `/pullRequests/${parsed.prNumber}?api-version=7.1`;
        const resp = await fetchFn(url, {
            method: "PATCH",
            headers: {
                Authorization: `Bearer ${token}`,
                "Content-Type": "application/json",
                Accept: "application/json",
            },
            body: JSON.stringify({ isDraft: false }),
        });
        return resp.ok;
    }

    const repoMatch = Object.values(config.repositories).find(
        (r) => r.slug.toLowerCase() === parsed.slug.toLowerCase(),
    );
    const ghEnv = repoMatch
        ? await resolveGhEnv(config, repoMatch, runner)
        : buildGhEnv(parsed.hostname);

    const res = await runner(
        "gh",
        [
            "pr", "ready", String(parsed.prNumber),
            "--repo", `${parsed.hostname}/${parsed.slug}`,
        ],
        { env: ghEnv, timeoutMs: 30_000 },
    );
    return res.exitCode === 0;
}
