// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { existsSync, readdirSync, readFileSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import type { RepoConfig } from "./config.ts";
import { runCommand, type ExecResult, type ExecRunner } from "./exec.ts";

export type VerificationOutcome = "passed" | "code-error" | "infra-deferred" | "skipped";

export interface VerificationResult {
    outcome: VerificationOutcome;
    command: string;
    tasks: string[];
    durationMs: number;
    summary: string;
    diagnostics: string;
}

const CODE_ERROR_PATTERNS: readonly RegExp[] = [
    /^e:\s+file:\/\//m,
    /\berror:\s+cannot find symbol\b/i,
    /\bunresolved reference:/i,
    /\bcompilation error\b/i,
    /\bcompile[A-Za-z0-9]*Kotlin FAILED\b/,
    /\bcompile[A-Za-z0-9]*Java[A-Za-z0-9]* FAILED\b/,
    /\bThere were failing tests\b/i,
    /\bAssertionError\b/,
    /\bComparisonFailure\b/,
    /\bdetekt\b.*\bweighted issues\b/i,
    /\bdetektCheck FAILED\b/i,
    /\bCheckstyle rule violations were found\b/i,
    /\bSpotBugs rule violations were found\b/i,
    /\bPMD rule violations were found\b/i,
    /\bLint found errors\b/i,
    /\bflight_governance\b.*\bfail/i,
];

const INFRA_ERROR_PATTERNS: readonly RegExp[] = [
    /\b401\s+Unauthorized\b/i,
    /\b403\s+Forbidden\b/i,
    /\bCould not resolve all (files|dependencies)\b/i,
    /\bUnknownHostException\b/i,
    /\bConnectException\b/i,
    /\bSocketTimeoutException\b/i,
    /\bSDK location not found\b/i,
    /\bJAVA_HOME is not set\b/i,
    /\bAndroid SDK\b.*\bnot found\b/i,
    /\bOutOfMemoryError\b/i,
    /\bGradle build daemon disappeared\b/i,
    /\bENV_VSTS_MVN_CRED\b/i,
];

/**
 * Parse major Java version from `<jdkHome>/release` (e.g., `JAVA_VERSION="1.8.0_392"` -> 8, `JAVA_VERSION="21.0.4"` -> 21).
 * Returns null if the release file is missing or unparseable.
 */
export function readJdkMajorVersion(jdkHome: string): number | null {
    const releasePath = path.join(jdkHome, "release");
    if (!existsSync(releasePath)) return null;
    try {
        const text = readFileSync(releasePath, "utf8");
        const match = text.match(/^JAVA_VERSION="([^"]+)"/m);
        if (!match) return null;
        const ver = match[1].trim();
        if (ver.startsWith("1.")) {
            const minor = Number(ver.split(".")[1]);
            return Number.isFinite(minor) ? minor : null;
        }
        const major = Number(ver.split(/[._+-]/)[0]);
        return Number.isFinite(major) ? major : null;
    } catch {
        return null;
    }
}

function isUsableJdk(jdkHome: string, minMajor: number): boolean {
    if (!jdkHome || !existsSync(path.join(jdkHome, "bin"))) return false;
    const major = readJdkMajorVersion(jdkHome);
    if (major !== null) return major >= minMajor;
    // Fallback when a synthetic/custom JDK lacks a release file: reject obvious jdk1.8 / jdk8 path names.
    return !/\b(jdk|jre)[-_.]?(1\.8|8)\b/i.test(jdkHome);
}

/**
 * Resolve a usable JDK directory (default major >= 17 for AGP 8+) without mutating user settings.
 * Rejects JDK 8 JAVA_HOME and falls back to Android Studio JBR or installed JDK 17/21+.
 */
export function resolveJavaHome(
    env: NodeJS.ProcessEnv = process.env,
    minMajor = 17,
    extraCandidates: readonly string[] = [],
): string | undefined {
    const candidates: string[] = [];
    if (env.JAVA_HOME?.trim()) candidates.push(env.JAVA_HOME.trim());
    candidates.push(...extraCandidates);

    if (process.platform === "win32") {
        candidates.push("C:\\Program Files\\Android\\Android Studio\\jbr");
        for (const root of ["C:\\Program Files\\Microsoft", "C:\\Program Files\\Eclipse Adoptium", "C:\\Program Files\\Java"]) {
            if (!existsSync(root)) continue;
            const dirs = readdirSync(root)
                .filter((name) => /^jdk/i.test(name))
                .sort()
                .reverse();
            for (const dir of dirs) candidates.push(path.join(root, dir));
        }
    } else if (process.platform === "darwin") {
        const jvmRoot = "/Library/Java/JavaVirtualMachines";
        if (existsSync(jvmRoot)) {
            for (const dir of readdirSync(jvmRoot).sort().reverse()) {
                candidates.push(path.join(jvmRoot, dir, "Contents", "Home"));
            }
        }
    }

    for (const candidate of candidates) {
        if (isUsableJdk(candidate, minMajor)) {
            return candidate;
        }
    }
    return undefined;
}

/**
 * Classify a Gradle result into `passed`, `code-error` (builder should fix),
 * or `infra-deferred` (timeout/auth/SDK/network issue -> fail forward to CI).
 */
export function classifyVerificationResult(result: ExecResult): { outcome: VerificationOutcome; diagnostics: string } {
    if (result.exitCode === 0 && !result.timedOut) {
        return { outcome: "passed", diagnostics: "" };
    }

    const combined = `${result.stdout}\n${result.stderr}`;
    const tail = extractRelevantDiagnostics(combined);

    if (result.timedOut) {
        return {
            outcome: "infra-deferred",
            diagnostics: `Local verification timed out after ${Math.round(result.durationMs / 1000)}s; deferring to remote CI.\n${tail}`,
        };
    }

    if (CODE_ERROR_PATTERNS.some((re) => re.test(combined))) {
        return { outcome: "code-error", diagnostics: tail };
    }
    if (INFRA_ERROR_PATTERNS.some((re) => re.test(combined))) {
        return { outcome: "infra-deferred", diagnostics: tail };
    }

    // Default unknown non-zero Gradle failures with explicit task failures to code-error
    // only when a compile/test/lint/detekt task failed; otherwise defer cleanly to CI.
    if (/>\s+Task\s+:[A-Za-z0-9:_-]*(compile|test|detekt|lint|checkstyle|spotbugs|pmd)[A-Za-z0-9_-]*\s+FAILED/i.test(combined)) {
        return { outcome: "code-error", diagnostics: tail };
    }
    return { outcome: "infra-deferred", diagnostics: tail };
}

function extractRelevantDiagnostics(output: string, maxChars = 6000): string {
    const lines = output.split(/\r?\n/);
    const interesting: string[] = [];
    for (let i = 0; i < lines.length; i++) {
        const line = lines[i];
        if (
            /^e:\s/.test(line) ||
            /FAILED\s*$/.test(line) ||
            /FAILURE:/.test(line) ||
            /\* What went wrong:/.test(line) ||
            /AssertionError|Exception|error:/i.test(line) ||
            /detekt|checkstyle|spotbugs/i.test(line)
        ) {
            const start = Math.max(0, i - 1);
            const end = Math.min(lines.length, i + 4);
            for (let j = start; j < end; j++) {
                if (interesting[interesting.length - 1] !== lines[j]) {
                    interesting.push(lines[j]);
                }
            }
        }
    }
    const chosen = interesting.length > 0 ? interesting.join("\n") : lines.slice(-80).join("\n");
    return chosen.length > maxChars ? chosen.slice(-maxChars) : chosen;
}

export function readGradlePropertiesVstsCreds(gradlePropsPath?: string): { username?: string; token?: string } {
    const target = gradlePropsPath ?? path.join(os.homedir(), ".gradle", "gradle.properties");
    if (!existsSync(target)) return {};
    try {
        const text = readFileSync(target, "utf8");
        let username: string | undefined;
        let token: string | undefined;
        for (const rawLine of text.split(/\r?\n/)) {
            const line = rawLine.trim();
            if (!line || line.startsWith("#") || line.startsWith("!")) continue;
            const eq = line.indexOf("=");
            if (eq < 0) continue;
            const key = line.slice(0, eq).trim();
            const val = line.slice(eq + 1).trim();
            if (!val) continue;
            if (key === "vstsUsername") username = val;
            if (key === "vstsMavenAccessToken") token = val;
        }
        return { username, token };
    } catch {
        return {};
    }
}

async function fetchAzAdoBearerToken(
    env: NodeJS.ProcessEnv,
    runner: ExecRunner,
): Promise<string | undefined> {
    const azCmd = process.platform === "win32" ? "az.cmd" : "az";
    const res = await runner(
        azCmd,
        ["account", "get-access-token", "--resource", "499b84ac-1321-427f-aa17-267ca6975798", "--query", "accessToken", "-o", "tsv"],
        { env, timeoutMs: 20_000 },
    );
    return res.exitCode === 0 && res.stdout.trim() ? res.stdout.trim() : undefined;
}

async function resolveVstsCredentials(
    env: NodeJS.ProcessEnv,
    runner: ExecRunner,
    gradlePropsPath?: string,
    needsSystemAccessToken = false,
): Promise<{ username?: string; token?: string; systemAccessToken?: string }> {
    let systemAccessToken = env.SYSTEM_ACCESSTOKEN?.trim() || undefined;
    const ensureBearer = async () => {
        if (!systemAccessToken) {
            systemAccessToken = await fetchAzAdoBearerToken(env, runner);
        }
        return systemAccessToken;
    };

    if (needsSystemAccessToken) {
        await ensureBearer();
    }

    if (env.ENV_VSTS_MVN_CRED_ACCESSTOKEN?.trim()) {
        return {
            username: env.ENV_VSTS_MVN_CRED_USERNAME?.trim() || "vsts",
            token: env.ENV_VSTS_MVN_CRED_ACCESSTOKEN.trim(),
            systemAccessToken,
        };
    }

    // Prefer user's ~/.gradle/gradle.properties PAT first (works reliably on pkgs.visualstudio.com feeds).
    const fromProps = readGradlePropertiesVstsCreds(gradlePropsPath);
    if (fromProps.token) {
        return {
            username: fromProps.username || env.ENV_VSTS_MVN_CRED_USERNAME?.trim() || "vsts",
            token: fromProps.token,
            systemAccessToken,
        };
    }

    const bearer = await ensureBearer();
    if (bearer) {
        return {
            username: env.ENV_VSTS_MVN_CRED_USERNAME?.trim() || "vsts",
            token: bearer,
            systemAccessToken: bearer,
        };
    }
    return { systemAccessToken };
}

const GRADLE_TEST_TASK_RE = /:(?:test[^:]*|[^:]*UnitTest)$/i;
const MAX_AUTO_TEST_CLASSES = 25;

export interface SmartVerifyPlan {
    tasks: string[];
    testFiltersByTask: Record<string, string[]>;
}

/**
 * Derive a targeted local verification plan from changed files:
 * - For Authenticator, adds `:app:lintProductionDebug` when `res/` files change
 *   and `:app:compileProductionDebugAndroidTestKotlin` when `src/androidTest/` files change.
 * - Auto-scopes `--tests <FQN>` on matching Gradle unit-test tasks when changed/added
 *   `*Test.(kt|java)` files exist on disk, avoiding 12-minute full-suite timeouts.
 */
export function deriveSmartVerifyPlan(options: {
    repo: RepoConfig;
    worktreePath: string;
    changedFiles?: readonly string[];
    explicitTasks?: readonly string[];
    explicitTestFilter?: string;
}): SmartVerifyPlan {
    const hasExplicitTasks = Boolean(options.explicitTasks && options.explicitTasks.length > 0);
    const tasks = [...(hasExplicitTasks ? options.explicitTasks! : options.repo.defaultVerifyTasks)];
    const testFiltersByTask: Record<string, string[]> = {};
    const changed = (options.changedFiles ?? []).map((f) => f.replace(/\\/g, "/"));

    if (!hasExplicitTasks && changed.length > 0 && options.repo.alias === "authenticator") {
        const hasResChange = changed.some((f) => /(^|\/)res\//i.test(f));
        if (hasResChange && !tasks.includes(":app:lintProductionDebug")) {
            tasks.push(":app:lintProductionDebug");
        }
        const hasAndroidTestChange = changed.some((f) => /(^|\/)src\/androidTest\//i.test(f));
        if (hasAndroidTestChange && !tasks.includes(":app:compileProductionDebugAndroidTestKotlin")) {
            tasks.push(":app:compileProductionDebugAndroidTestKotlin");
        }
        const hasScenarioValidationTrigger = changed.some(
            (f) =>
                /(^|\/)ScenarioValidation\//i.test(f) ||
                /(^|\/)(?:EntraAddAccount|FirstMfa|DeviceRegistration|PasskeyRegistration)[^/]*\.(?:kt|java)$/i.test(f),
        );
        const scenarioDir = path.join(options.worktreePath, options.repo.gradleDir ?? "", "ScenarioValidation");
        if (
            hasScenarioValidationTrigger &&
            existsSync(scenarioDir) &&
            !tasks.includes(":ScenarioValidation:appScenarioTest")
        ) {
            tasks.push(":ScenarioValidation:appScenarioTest");
        }
    }

    const explicitFilter = options.explicitTestFilter?.trim();
    if (explicitFilter) {
        const testTasks = tasks.filter((t) => GRADLE_TEST_TASK_RE.test(t));
        if (testTasks.length > 0) {
            for (const t of testTasks) {
                testFiltersByTask[t] = [explicitFilter];
            }
        }
        return { tasks, testFiltersByTask };
    }

    if (changed.length > 0) {
        const gradlePrefix = options.repo.gradleDir
            ? `${options.repo.gradleDir.replace(/\\/g, "/").replace(/\/+$/, "")}/`
            : "";

        for (const task of tasks) {
            if (!GRADLE_TEST_TASK_RE.test(task)) continue;
            const parts = task.split(":").filter(Boolean);
            const modulePath = parts.length >= 2 ? parts.slice(0, -1).join("/") : "";
            const fqns: string[] = [];
            for (const rel of changed) {
                const underGradle = gradlePrefix && rel.toLowerCase().startsWith(gradlePrefix.toLowerCase())
                    ? rel.slice(gradlePrefix.length)
                    : rel;
                const match = underGradle.match(/^(?:(.+?)\/)?src\/test\/(?:java|kotlin)\/(.+)\.(?:kt|java)$/i);
                if (!match) continue;
                const fileModule = (match[1] ?? "").replace(/\/+$/, "");
                if (modulePath && fileModule.toLowerCase() !== modulePath.toLowerCase()) continue;
                const fqn = match[2].replace(/\//g, ".");
                const simpleName = fqn.split(".").pop() ?? "";
                if (!/Tests?$/i.test(simpleName)) continue;
                // Skip deleted test files so Gradle never fails with "No tests found for given includes".
                if (!existsSync(path.join(options.worktreePath, rel))) continue;
                if (!fqns.includes(fqn)) fqns.push(fqn);
            }
            if (fqns.length > 0 && fqns.length <= MAX_AUTO_TEST_CLASSES) {
                testFiltersByTask[task] = fqns;
            }
        }
    }

    return { tasks, testFiltersByTask };
}

/**
 * Run deterministic local Gradle verification inside the isolated worktree.
 * Single bounded attempt (default 12 min) with automatic `--offline` retry on auth/network
 * resolution failures and clean fail-forward to CI on infra blockers.
 */
export async function runLocalVerification(options: {
    repo: RepoConfig;
    worktreePath: string;
    tasks?: readonly string[];
    changedFiles?: readonly string[];
    testFilter?: string;
    timeoutMs?: number;
    signal?: AbortSignal;
    env?: NodeJS.ProcessEnv;
    gradlePropertiesPath?: string;
    runner?: ExecRunner;
}): Promise<VerificationResult> {
    const runner = options.runner ?? runCommand;
    const plan = deriveSmartVerifyPlan({
        repo: options.repo,
        worktreePath: options.worktreePath,
        changedFiles: options.changedFiles,
        explicitTasks: options.tasks,
        explicitTestFilter: options.testFilter,
    });
    const tasks = plan.tasks;
    if (tasks.length === 0) {
        return {
            outcome: "skipped",
            command: "",
            tasks: [],
            durationMs: 0,
            summary: `No local verification tasks configured for ${options.repo.alias}.`,
            diagnostics: "",
        };
    }

    const gradleCwd = options.repo.gradleDir
        ? path.join(options.worktreePath, options.repo.gradleDir)
        : options.worktreePath;
    const wrapperName = process.platform === "win32" ? "gradlew.bat" : "./gradlew";
    const wrapperPath = path.join(gradleCwd, process.platform === "win32" ? "gradlew.bat" : "gradlew");

    if (!existsSync(wrapperPath)) {
        return {
            outcome: "infra-deferred",
            command: wrapperName,
            tasks,
            durationMs: 0,
            summary: `Gradle wrapper not found at ${wrapperPath}; deferring verification to remote CI.`,
            diagnostics: `Missing ${wrapperPath}`,
        };
    }

    const env: NodeJS.ProcessEnv = { ...(options.env ?? process.env) };
    const javaHome = resolveJavaHome(env, 17);
    if (javaHome) {
        env.JAVA_HOME = javaHome;
        env.PATH = `${path.join(javaHome, "bin")}${path.delimiter}${env.PATH ?? ""}`;
    }

    const needsSystemAccessToken =
        options.repo.alias === "authenticator" || options.repo.provider === "ado";
    const creds = await resolveVstsCredentials(env, runner, options.gradlePropertiesPath, needsSystemAccessToken);
    if (creds.token) {
        env.ENV_VSTS_MVN_CRED_USERNAME = creds.username || "vsts";
        env.ENV_VSTS_MVN_CRED_ACCESSTOKEN = creds.token;
    }
    // Authenticator's PhoneFactor/settings.gradle & build.gradle authenticate AuthApp feeds via SYSTEM_ACCESSTOKEN.
    if (creds.systemAccessToken && !env.SYSTEM_ACCESSTOKEN?.trim()) {
        env.SYSTEM_ACCESSTOKEN = creds.systemAccessToken;
    }

    // Place each `--tests` immediately after its owning test task so Gradle applies it only to that task.
    const args: string[] = [];
    let attachedAnyFilter = false;
    for (const task of tasks) {
        args.push(task);
        for (const filter of plan.testFiltersByTask[task] ?? []) {
            args.push("--tests", filter);
            attachedAnyFilter = true;
        }
    }
    if (!attachedAnyFilter && options.testFilter?.trim()) {
        args.push("--tests", options.testFilter.trim());
    }
    args.push(
        "--max-workers=2",
        "--no-daemon",
        "-Pkotlin.compiler.execution.strategy=in-process",
    );

    const displayCmd = `${wrapperName} ${args.join(" ")}`;
    let result = await runner(wrapperPath, args, {
        cwd: gradleCwd,
        env,
        timeoutMs: options.timeoutMs ?? 12 * 60 * 1000,
        signal: options.signal,
    });

    let { outcome, diagnostics } = classifyVerificationResult(result);

    // If online dependency resolution hit 401/network infra issues (not timeout), try one quick `--offline` pass
    // with non-secret placeholders so cached Gradle builds still verify locally.
    if (outcome === "infra-deferred" && !result.timedOut) {
        const offlineEnv: NodeJS.ProcessEnv = {
            ...env,
            ENV_VSTS_MVN_CRED_USERNAME: env.ENV_VSTS_MVN_CRED_USERNAME || "offline",
            ENV_VSTS_MVN_CRED_ACCESSTOKEN: env.ENV_VSTS_MVN_CRED_ACCESSTOKEN || "offline",
        };
        const offlineResult = await runner(wrapperPath, [...args, "--offline"], {
            cwd: gradleCwd,
            env: offlineEnv,
            timeoutMs: Math.min(options.timeoutMs ?? 12 * 60 * 1000, 4 * 60 * 1000),
            signal: options.signal,
        });
        const offlineClassified = classifyVerificationResult(offlineResult);
        if (offlineClassified.outcome === "passed" || offlineClassified.outcome === "code-error") {
            result = offlineResult;
            outcome = offlineClassified.outcome;
            diagnostics = offlineClassified.diagnostics;
        }
    }
    const secs = (result.durationMs / 1000).toFixed(1);
    const summary =
        outcome === "passed"
            ? `Local verification passed (${tasks.join(", ")}) in ${secs}s.`
            : outcome === "code-error"
                ? `Local verification found code/test/lint failures (${tasks.join(", ")}) in ${secs}s.`
                : `Local verification deferred to remote CI (${tasks.join(", ")}) after ${secs}s.`;

    return {
        outcome,
        command: displayCmd,
        tasks,
        durationMs: result.durationMs,
        summary,
        diagnostics,
    };
}
