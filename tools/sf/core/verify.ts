// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { existsSync, readdirSync } from "node:fs";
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
 * Resolve a usable JDK directory on Windows/macOS/Linux without mutating user settings.
 */
export function resolveJavaHome(env: NodeJS.ProcessEnv = process.env): string | undefined {
    if (env.JAVA_HOME && existsSync(path.join(env.JAVA_HOME, "bin"))) {
        return env.JAVA_HOME;
    }
    if (process.platform === "win32") {
        const jbr = "C:\\Program Files\\Android\\Android Studio\\jbr";
        if (existsSync(path.join(jbr, "bin"))) return jbr;
        const msRoot = "C:\\Program Files\\Microsoft";
        if (existsSync(msRoot)) {
            const jdks = readdirSync(msRoot)
                .filter((name) => /^jdk-/i.test(name))
                .sort()
                .reverse();
            for (const dir of jdks) {
                const full = path.join(msRoot, dir);
                if (existsSync(path.join(full, "bin"))) return full;
            }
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

async function resolveVstsToken(env: NodeJS.ProcessEnv, runner: ExecRunner): Promise<string | undefined> {
    if (env.ENV_VSTS_MVN_CRED_ACCESSTOKEN?.trim()) {
        return env.ENV_VSTS_MVN_CRED_ACCESSTOKEN.trim();
    }
    const azCmd = process.platform === "win32" ? "az.cmd" : "az";
    const res = await runner(
        azCmd,
        ["account", "get-access-token", "--resource", "499b84ac-1321-427f-aa17-267ca6975798", "--query", "accessToken", "-o", "tsv"],
        { env, timeoutMs: 20_000 },
    );
    if (res.exitCode === 0 && res.stdout.trim()) {
        return res.stdout.trim();
    }
    return undefined;
}

/**
 * Run deterministic local Gradle verification inside the isolated worktree.
 * Single bounded attempt (default 12 min) with automatic fail-forward to CI on infra blockers.
 */
export async function runLocalVerification(options: {
    repo: RepoConfig;
    worktreePath: string;
    tasks?: readonly string[];
    testFilter?: string;
    timeoutMs?: number;
    signal?: AbortSignal;
    env?: NodeJS.ProcessEnv;
    runner?: ExecRunner;
}): Promise<VerificationResult> {
    const runner = options.runner ?? runCommand;
    const tasks = [...(options.tasks && options.tasks.length > 0 ? options.tasks : options.repo.defaultVerifyTasks)];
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
    const javaHome = resolveJavaHome(env);
    if (javaHome) {
        env.JAVA_HOME = javaHome;
        env.PATH = `${path.join(javaHome, "bin")}${path.delimiter}${env.PATH ?? ""}`;
    }

    const token = await resolveVstsToken(env, runner);
    if (token) {
        env.ENV_VSTS_MVN_CRED_USERNAME = env.ENV_VSTS_MVN_CRED_USERNAME || "vsts";
        env.ENV_VSTS_MVN_CRED_ACCESSTOKEN = token;
    }

    const args = [...tasks];
    if (options.testFilter?.trim()) {
        args.push("--tests", options.testFilter.trim());
    }
    args.push(
        "--max-workers=2",
        "--no-daemon",
        "-Pkotlin.compiler.execution.strategy=in-process",
    );

    const displayCmd = `${wrapperName} ${args.join(" ")}`;
    const result = await runner(wrapperPath, args, {
        cwd: gradleCwd,
        env,
        timeoutMs: options.timeoutMs ?? 12 * 60 * 1000,
        signal: options.signal,
    });

    const { outcome, diagnostics } = classifyVerificationResult(result);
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
