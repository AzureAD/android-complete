// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { execFile } from "node:child_process";

export interface ExecOptions {
    cwd?: string;
    env?: NodeJS.ProcessEnv;
    timeoutMs?: number;
    signal?: AbortSignal;
    maxBuffer?: number;
    /** On Windows, run .cmd/.bat shims via cmd.exe /d /c when needed. */
    shell?: boolean;
}

export interface ExecResult {
    stdout: string;
    stderr: string;
    exitCode: number;
    timedOut: boolean;
    durationMs: number;
}

export class CommandError extends Error {
    readonly command: string;
    readonly args: readonly string[];
    readonly result: ExecResult;

    constructor(command: string, args: readonly string[], result: ExecResult) {
        const detail = (result.stderr || result.stdout).trim().slice(0, 800);
        const suffix = result.timedOut ? ` (timed out after ${result.durationMs}ms)` : ` (exit ${result.exitCode})`;
        super(`${command} ${args.join(" ")} failed${suffix}${detail ? `: ${detail}` : ""}`);
        this.name = "CommandError";
        this.command = command;
        this.args = args;
        this.result = result;
    }
}

export type ExecRunner = (command: string, args: readonly string[], options?: ExecOptions) => Promise<ExecResult>;

export function runCommand(command: string, args: readonly string[], options: ExecOptions = {}): Promise<ExecResult> {
    const started = Date.now();
    const needsCmdShim =
        process.platform === "win32" &&
        !options.shell &&
        /\.(bat|cmd)$/i.test(command);

    const file = needsCmdShim ? (process.env.ComSpec || "cmd.exe") : command;
    const finalArgs = needsCmdShim ? ["/d", "/s", "/c", command, ...args] : [...args];

    return new Promise((resolve) => {
        execFile(
            file,
            finalArgs,
            {
                cwd: options.cwd,
                env: options.env ?? process.env,
                timeout: options.timeoutMs ?? 120_000,
                signal: options.signal,
                maxBuffer: options.maxBuffer ?? 20 * 1024 * 1024,
                windowsHide: true,
                shell: options.shell ?? false,
            },
            (error, stdout, stderr) => {
                const durationMs = Date.now() - started;
                const out = typeof stdout === "string" ? stdout : String(stdout ?? "");
                const err = typeof stderr === "string" ? stderr : String(stderr ?? "");
                if (!error) {
                    resolve({ stdout: out, stderr: err, exitCode: 0, timedOut: false, durationMs });
                    return;
                }
                const errObj = error as NodeJS.ErrnoException & { killed?: boolean; signal?: string; code?: number | string };
                const timedOut = Boolean(errObj.killed && errObj.signal === "SIGTERM") || errObj.code === "ETIMEDOUT";
                const exitCode = typeof errObj.code === "number" ? errObj.code : 1;
                const stderrText = err || errObj.message || "Command failed";
                resolve({ stdout: out, stderr: stderrText, exitCode, timedOut, durationMs });
            },
        );
    });
}

export async function runOrThrow(
    command: string,
    args: readonly string[],
    options: ExecOptions = {},
    runner: ExecRunner = runCommand,
): Promise<ExecResult> {
    const result = await runner(command, args, options);
    if (result.exitCode !== 0 || result.timedOut) {
        throw new CommandError(command, args, result);
    }
    return result;
}

/**
 * Build a clean environment for `gh` calls.
 * When targeting non-github.com hosts (such as msft.ghe.com), strip GH_TOKEN and
 * GITHUB_TOKEN so `gh` authenticates via its host keyring entry instead of failing
 * with an invalid github.com token.
 */
export function buildGhEnv(
    hostname: string,
    baseEnv: NodeJS.ProcessEnv = process.env,
    explicitToken?: string,
): NodeJS.ProcessEnv {
    const env: NodeJS.ProcessEnv = { ...baseEnv };
    if (explicitToken) {
        env.GH_TOKEN = explicitToken;
        delete env.GITHUB_TOKEN;
        return env;
    }
    if (hostname.toLowerCase() !== "github.com") {
        delete env.GH_TOKEN;
        delete env.GITHUB_TOKEN;
    }
    return env;
}
