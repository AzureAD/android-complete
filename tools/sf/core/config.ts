// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { existsSync, readFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";

export type ProviderKind = "github" | "ghe" | "ado";

export type AgentRole = "builder" | "reviewer" | "observer" | "designer" | "planner";

export type ReasoningEffort = "low" | "medium" | "high" | "xhigh";

export interface RoleModelConfig {
    model?: string;
    reasoningEffort?: ReasoningEffort;
}

export interface RepoConfig {
    alias: string;
    localPath: string;
    provider: ProviderKind;
    hostname: string;
    /** GitHub/GHE: "owner/repo". ADO: "org/project/repo". */
    slug: string;
    baseBranch: string;
    /** Relative working directory inside the repo for Gradle (default "."). */
    gradleDir?: string;
    /** Default Gradle verification tasks run inside the isolated worktree. */
    defaultVerifyTasks: readonly string[];
    /** Skill/instruction guides relevant to this repository. */
    skillGuides: readonly string[];
}

export interface SfConfig {
    workspaceRoot: string;
    factoryDir: string;
    worktreesDir: string;
    runsDir: string;
    dbPath: string;
    adoOrgUrl: string;
    adoProject: string;
    /** Default ADO Area Path filter (`UNDER` clause in WIQL). Supports `;`-separated paths or `*` to disable. */
    adoAreaPath: string;
    repositories: Record<string, RepoConfig>;
    roles: Record<AgentRole, RoleModelConfig>;
    githubAccounts: Record<string, string>;
}

export const DEFAULT_REPOSITORIES: Readonly<Record<string, RepoConfig>> = Object.freeze({
    common: Object.freeze({
        alias: "common",
        localPath: "common",
        provider: "github",
        hostname: "github.com",
        slug: "AzureAD/microsoft-authentication-library-common-for-android",
        baseBranch: "dev",
        defaultVerifyTasks: [":common4j:test", ":common:testLocalDebugUnitTest"],
        skillGuides: [
            ".github/copilot-instructions.md",
            ".github/skills/code-author/SKILL.md",
            "common/AGENTS.md",
            "common/.github/copilot-instructions.md",
        ],
    }),
    msal: Object.freeze({
        alias: "msal",
        localPath: "msal",
        provider: "github",
        hostname: "github.com",
        slug: "AzureAD/microsoft-authentication-library-for-android",
        baseBranch: "dev",
        defaultVerifyTasks: [":msal:testLocalDebugUnitTest"],
        skillGuides: [
            ".github/copilot-instructions.md",
            ".github/skills/code-author/SKILL.md",
            "msal/AGENTS.md",
            "msal/.github/copilot-instructions.md",
        ],
    }),
    broker: Object.freeze({
        alias: "broker",
        localPath: "broker",
        provider: "ghe",
        hostname: "msft.ghe.com",
        slug: "security/ad-accounts-for-android",
        baseBranch: "dev",
        defaultVerifyTasks: [":broker4j:test", ":AADAuthenticator:testLocalDebugUnitTest"],
        skillGuides: [
            ".github/copilot-instructions.md",
            ".github/skills/code-author/SKILL.md",
            "broker/.github/copilot-instructions.md",
        ],
    }),
    adal: Object.freeze({
        alias: "adal",
        localPath: "adal",
        provider: "github",
        hostname: "github.com",
        slug: "AzureAD/azure-activedirectory-library-for-android",
        baseBranch: "dev",
        defaultVerifyTasks: [":adal:testLocalDebugUnitTest"],
        skillGuides: [
            ".github/copilot-instructions.md",
            ".github/skills/code-author/SKILL.md",
            "adal/.github/copilot-instructions.md",
        ],
    }),
    authenticator: Object.freeze({
        alias: "authenticator",
        localPath: "authenticator",
        provider: "ado",
        hostname: "dev.azure.com",
        slug: "msazure/One/AD-MFA-phonefactor-phoneApp-android",
        baseBranch: "working",
        gradleDir: "PhoneFactor",
        defaultVerifyTasks: [":app:detektCheck", ":app:testProductionDebugUnitTest"],
        skillGuides: [
            ".github/copilot-instructions.md",
            ".github/skills/code-author/SKILL.md",
            "authenticator/AGENTS.md",
            "authenticator/.github/copilot-instructions.md",
        ],
    }),
    "design-docs": Object.freeze({
        alias: "design-docs",
        localPath: "design-docs",
        provider: "ado",
        hostname: "dev.azure.com",
        slug: "IdentityDivision/DevEx/AuthLibrariesApiReview",
        baseBranch: "dev",
        defaultVerifyTasks: [],
        skillGuides: [".github/copilot-instructions.md"],
    }),
    "android-complete": Object.freeze({
        alias: "android-complete",
        localPath: ".",
        provider: "github",
        hostname: "github.com",
        slug: "AzureAD/android-complete",
        baseBranch: "master",
        defaultVerifyTasks: [],
        skillGuides: [".github/copilot-instructions.md", "AGENTS.md"],
    }),
});

export const DEFAULT_ROLE_MODELS: Readonly<Record<AgentRole, RoleModelConfig>> = Object.freeze({
    builder: Object.freeze({ reasoningEffort: "medium" }),
    reviewer: Object.freeze({ reasoningEffort: "high" }),
    observer: Object.freeze({ reasoningEffort: "low" }),
    designer: Object.freeze({ reasoningEffort: "high" }),
    planner: Object.freeze({ reasoningEffort: "high" }),
});

export const PROTECTED_PATH_PATTERNS: readonly RegExp[] = Object.freeze([
    /(^|\/)local\.properties$/i,
    /^\.pipelines\//i,
    /^azure-pipelines\//i,
    /^\.github\/workflows\//i,
    /^1ES-Pipelines\//i,
    /(^|\/)detekt[^/]*\.ya?ml$/i,
    /(^|\/)checkstyle[^/]*\.xml$/i,
    /(^|\/)pmd[^/]*\.xml$/i,
    /(^|\/)spotbugs[^/]*\.xml$/i,
    /(^|\/)lint[^/]*\.xml$/i,
]);

export function defaultDataDir(env: NodeJS.ProcessEnv = process.env): string {
    if (env.SF_HOME && env.SF_HOME.trim()) return path.resolve(env.SF_HOME.trim());
    if (process.platform === "win32") {
        const localAppData = env.LOCALAPPDATA || path.join(os.homedir(), "AppData", "Local");
        return path.join(localAppData, "SoftwareFactoryV2");
    }
    const xdg = env.XDG_DATA_HOME || path.join(os.homedir(), ".local", "share");
    return path.join(xdg, "software-factory-v2");
}

interface RawLocalOverrides {
    adoOrgUrl?: string;
    adoProject?: string;
    adoAreaPath?: string;
    roles?: Partial<Record<AgentRole, RoleModelConfig>>;
    githubAccounts?: Record<string, string>;
    repositories?: Record<string, Partial<RepoConfig>>;
}

function readJsonIfExists(filePath: string): RawLocalOverrides {
    if (!existsSync(filePath)) return {};
    try {
        const parsed = JSON.parse(readFileSync(filePath, "utf8")) as unknown;
        if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
            return parsed as RawLocalOverrides;
        }
    } catch {
        // Ignore malformed optional override files rather than failing startup.
    }
    return {};
}

function parseReasoning(value: string | undefined): ReasoningEffort | undefined {
    if (value === "low" || value === "medium" || value === "high" || value === "xhigh") {
        return value;
    }
    return undefined;
}

export function loadConfig(workspaceRoot = process.cwd(), env: NodeJS.ProcessEnv = process.env): SfConfig {
    const resolvedRoot = path.resolve(env.SF_WORKSPACE || workspaceRoot);
    const factoryDir = path.join(resolvedRoot, ".factory");
    const repoOverrides = readJsonIfExists(path.join(resolvedRoot, ".github", "sf.config.json"));
    const devLocal = readJsonIfExists(path.join(resolvedRoot, ".github", "developer-local.json"));

    const repositories: Record<string, RepoConfig> = {};
    for (const [alias, base] of Object.entries(DEFAULT_REPOSITORIES)) {
        const extra = repoOverrides.repositories?.[alias];
        repositories[alias] = extra ? { ...base, ...extra, alias } : { ...base };
    }
    if (repoOverrides.repositories) {
        for (const [alias, extra] of Object.entries(repoOverrides.repositories)) {
            if (!repositories[alias] && extra.localPath && extra.provider && extra.hostname && extra.slug && extra.baseBranch) {
                repositories[alias] = {
                    alias,
                    localPath: extra.localPath,
                    provider: extra.provider,
                    hostname: extra.hostname,
                    slug: extra.slug,
                    baseBranch: extra.baseBranch,
                    gradleDir: extra.gradleDir,
                    defaultVerifyTasks: extra.defaultVerifyTasks ?? [],
                    skillGuides: extra.skillGuides ?? [],
                };
            }
        }
    }

    const roles = {} as Record<AgentRole, RoleModelConfig>;
    for (const role of Object.keys(DEFAULT_ROLE_MODELS) as AgentRole[]) {
        const upper = role.toUpperCase();
        const merged: RoleModelConfig = {
            ...DEFAULT_ROLE_MODELS[role],
            ...repoOverrides.roles?.[role],
            ...devLocal.roles?.[role],
        };
        const envModel = env[`SF_MODEL_${upper}`]?.trim();
        const envEffort = parseReasoning(env[`SF_REASONING_${upper}`]?.trim());
        if (envModel) merged.model = envModel;
        if (envEffort) merged.reasoningEffort = envEffort;
        roles[role] = merged;
    }

    const dbPath = env.SF_DB_PATH?.trim()
        ? path.resolve(env.SF_DB_PATH.trim())
        : path.join(defaultDataDir(env), "sf.sqlite");

    const rawAreaPath =
        env.SF_ADO_AREA_PATH !== undefined
            ? env.SF_ADO_AREA_PATH.trim()
            : (devLocal.adoAreaPath ?? repoOverrides.adoAreaPath ?? "Engineering\\Auth Client").trim();
    const adoAreaPath = rawAreaPath === "*" ? "" : rawAreaPath;

    return {
        workspaceRoot: resolvedRoot,
        factoryDir,
        worktreesDir: path.join(factoryDir, "worktrees"),
        runsDir: path.join(factoryDir, "runs"),
        dbPath,
        adoOrgUrl: env.SF_ADO_ORG_URL?.trim() || repoOverrides.adoOrgUrl || "https://dev.azure.com/IdentityDivision",
        adoProject: env.SF_ADO_PROJECT?.trim() || repoOverrides.adoProject || "Engineering",
        adoAreaPath,
        repositories,
        roles,
        githubAccounts: {
            ...(repoOverrides.githubAccounts ?? {}),
            ...(devLocal.githubAccounts ?? {}),
        },
    };
}

export function resolveRepoConfig(config: SfConfig, aliasOrSlug: string): RepoConfig {
    const normalized = aliasOrSlug.trim().toLowerCase();
    for (const repo of Object.values(config.repositories)) {
        if (
            repo.alias.toLowerCase() === normalized ||
            repo.slug.toLowerCase() === normalized ||
            repo.localPath.toLowerCase() === normalized
        ) {
            return repo;
        }
    }
    const known = Object.keys(config.repositories).join(", ");
    throw new Error(`Unknown repository "${aliasOrSlug}". Known repositories: ${known}.`);
}

export function resolveRepoRoot(config: SfConfig, repo: RepoConfig): string {
    return path.resolve(config.workspaceRoot, repo.localPath);
}

export function isProtectedPath(repoRelativePath: string): boolean {
    const normalized = repoRelativePath.replace(/\\/g, "/").replace(/^\.\/+/, "");
    return PROTECTED_PATH_PATTERNS.some((pattern) => pattern.test(normalized));
}
