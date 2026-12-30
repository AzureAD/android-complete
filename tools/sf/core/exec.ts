// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { execFile, spawn } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";

export interface ExecOptions {
    cwd?: string;
    env?: NodeJS.ProcessEnv;
    timeoutMs?: number;
    signal?: AbortSignal;
    maxBuffer?: number;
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

// Constant PowerShell dispatch script for Windows .bat/.cmd shims (e.g., az.cmd, gradlew.bat).
// Passes executable + argument array strictly as JSON over stdin so cmd.exe is never invoked
// and shell metacharacters in arguments or paths are never interpreted.
const PWSH_SHIM_DISPATCH =
    "$p = [Console]::In.ReadToEnd() | ConvertFrom-Json; $c = [string]$p.c; $a = @($p.a); & $c @a; exit $LASTEXITCODE";

function runWindowsBatchShim(
    command: string,
    args: readonly string[],
    options: ExecOptions,
    started: number,
    shellBin: "pwsh" | "powershell.exe" = "pwsh",
): Promise<ExecResult> {
    const maxBuffer = options.maxBuffer ?? 20 * 1024 * 1024;
    const timeoutMs = options.timeoutMs ?? 120_000;
    // PowerShell does not search cwd for bare script names like `gradlew.bat`; resolve local files explicitly.
    const cwd = options.cwd ?? process.cwd();
    const resolvedCommand =
        !command.includes("\\") && !command.includes("/") && existsSync(path.join(cwd, command))
            ? path.join(cwd, command)
            : command;

    return new Promise((resolve) => {
        let settled = false;
        let timedOut = false;
        let stdout = "";
        let stderr = "";
        let outBytes = 0;
        let errBytes = 0;

        const child = spawn(
            shellBin,
            ["-NoProfile", "-NonInteractive", "-Command", PWSH_SHIM_DISPATCH],
            {
                cwd: options.cwd,
                env: options.env ?? process.env,
                windowsHide: true,
                shell: false,
                stdio: ["pipe", "pipe", "pipe"],
            },
        );

        const finish = (exitCode: number, fallbackErr = "") => {
            if (settled) return;
            settled = true;
            if (timer) clearTimeout(timer);
            if (options.signal) options.signal.removeEventListener("abort", onAbort);
            resolve({
                stdout,
                stderr: stderr || fallbackErr,
                exitCode,
                timedOut,
                durationMs: Date.now() - started,
            });
        };

        const onAbort = () => {
            timedOut = true;
            try { child.kill(); } catch { /* ignore */ }
        };
        if (options.signal) {
            if (options.signal.aborted) onAbort();
            else options.signal.addEventListener("abort", onAbort, { once: true });
        }

        const timer = timeoutMs > 0
            ? setTimeout(() => {
                timedOut = true;
                try { child.kill(); } catch { /* ignore */ }
            }, timeoutMs)
            : null;
        timer?.unref();

        child.stdout.setEncoding("utf8").on("data", (chunk: string) => {
            outBytes += Buffer.byteLength(chunk);
            if (outBytes <= maxBuffer) stdout += chunk;
            else try { child.kill(); } catch { /* ignore */ }
        });
        child.stderr.setEncoding("utf8").on("data", (chunk: string) => {
            errBytes += Buffer.byteLength(chunk);
            if (errBytes <= maxBuffer) stderr += chunk;
            else try { child.kill(); } catch { /* ignore */ }
        });

        child.once("error", (err: NodeJS.ErrnoException) => {
            if (err.code === "ENOENT" && shellBin === "pwsh") {
                if (settled) return;
                settled = true;
                if (timer) clearTimeout(timer);
                if (options.signal) options.signal.removeEventListener("abort", onAbort);
                void runWindowsBatchShim(command, args, options, started, "powershell.exe").then(resolve);
                return;
            }
            finish(1, err.message || "Command failed");
        });

        child.once("close", (code) => {
            finish(typeof code === "number" ? code : 1, timedOut ? "Command timed out" : "");
        });

        child.stdin.on("error", () => { /* ignore EPIPE */ });
        child.stdin.end(JSON.stringify({ c: resolvedCommand, a: [...args] }));
    });
}

export function runCommand(command: string, args: readonly string[], options: ExecOptions = {}): Promise<ExecResult> {
    const started = Date.now();
    if (process.platform === "win32" && /\.(bat|cmd)$/i.test(command)) {
        return runWindowsBatchShim(command, args, options, started);
    }

    return new Promise((resolve) => {
        execFile(
            command,
            [...args],
            {
                cwd: options.cwd,
                env: options.env ?? process.env,
                timeout: options.timeoutMs ?? 120_000,
                signal: options.signal,
                maxBuffer: options.maxBuffer ?? 20 * 1024 * 1024,
                windowsHide: true,
                shell: false,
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
