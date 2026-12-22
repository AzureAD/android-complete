// Copyright (c) Microsoft Corporation. All rights reserved.

import assert from "node:assert/strict";
import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const factoryRoot = fileURLToPath(new URL("../", import.meta.url));
const pwsh = (() => {
    try {
        const cmd = process.platform === "win32" ? "where.exe" : "which";
        const resolved = execFileSync(cmd, ["pwsh"], { encoding: "utf8", stdio: "pipe" })
            .split(/\r?\n/)
            .map((line) => line.trim())
            .find((line) => line.length > 0 && existsSync(line));
        return resolved || "pwsh";
    } catch {
        return "pwsh";
    }
})();
const winPowershell = (() => {
    if (process.platform !== "win32") return null;
    try {
        const resolved = execFileSync("where.exe", ["powershell.exe"], { encoding: "utf8", stdio: "pipe" })
            .split(/\r?\n/)
            .map((line) => line.trim())
            .find((line) => line.length > 0 && existsSync(line));
        if (resolved) return resolved;
    } catch {
        // Fall through to standard Windows PowerShell path.
    }
    const fallback = path.join(process.env.SystemRoot || "C:\\Windows", "System32", "WindowsPowerShell", "v1.0", "powershell.exe");
    return existsSync(fallback) ? fallback : null;
})();

function normalizePowerShellError(text: string): string {
    return text
        .replace(/\x1b\[[0-9;]*m/g, "")
        .replace(/\r?\n\s*\|\s*/g, " ")
        .replace(/\s+/g, " ");
}
function cleanCiEnv(base: NodeJS.ProcessEnv = process.env): NodeJS.ProcessEnv {
    const env: NodeJS.ProcessEnv = { ...base };
    delete env.CI;
    delete env.TF_BUILD;
    return env;
}

function isProcessAlive(pid: number): boolean {
    try {
        process.kill(pid, 0);
        return true;
    } catch {
        return false;
    }
}

async function waitForOutput(child: ChildProcess, pattern: RegExp, timeoutMs = 20_000): Promise<{ match: RegExpMatchArray; output: string }> {
    return new Promise((resolve, reject) => {
        let output = "";
        let settled = false;
        const timer = setTimeout(() => {
            if (!settled) {
                settled = true;
                reject(new Error(`Timed out waiting for ${pattern} in output:\n${output}`));
            }
        }, timeoutMs);

        const onData = (chunk: Buffer) => {
            output += chunk.toString("utf8");
            const match = output.match(pattern);
            if (match && !settled) {
                settled = true;
                clearTimeout(timer);
                resolve({ match, output });
            }
        };

        child.stdout?.on("data", onData);
        child.stderr?.on("data", onData);
        child.once("exit", (code, signal) => {
            if (!settled) {
                settled = true;
                clearTimeout(timer);
                reject(new Error(`Process exited early (code=${code}, signal=${signal}) before matching ${pattern}. Output:\n${output}`));
            }
        });
    });
}

async function waitForExit(child: ChildProcess, timeoutMs = 15_000): Promise<number | null> {
    if (child.exitCode !== null) return child.exitCode;
    return new Promise((resolve, reject) => {
        const timer = setTimeout(() => reject(new Error("Timed out waiting for process to exit.")), timeoutMs);
        child.once("exit", (code) => {
            clearTimeout(timer);
            resolve(code);
        });
    });
}

function createInstallFixture(
    baseDir: string,
    options: {
        includeProfileScript?: boolean;
        includeWebUi?: boolean;
        includeStubCli?: boolean;
        binDir?: string;
    } = {},
): { root: string; env: NodeJS.ProcessEnv; script: string; npmLog: string } {
    mkdirSync(baseDir, { recursive: true });
    copyFileSync(path.join(factoryRoot, "install.ps1"), path.join(baseDir, "install.ps1"));
    copyFileSync(path.join(factoryRoot, "package.json"), path.join(baseDir, "package.json"));
    if (options.includeProfileScript !== false) {
        copyFileSync(path.join(factoryRoot, "profile.ps1"), path.join(baseDir, "profile.ps1"));
    }
    if (options.includeWebUi) {
        mkdirSync(path.join(baseDir, "web"), { recursive: true });
        writeFileSync(path.join(baseDir, "web", "package.json"), JSON.stringify({ name: "stub-web", scripts: { build: "echo built" } }), "utf8");
    }
    if (options.includeStubCli) {
        writeFileSync(
            path.join(baseDir, "cli.ts"),
            'console.log(JSON.stringify({ product: "Software Factory", stub: true }));\n',
            "utf8",
        );
    }
    mkdirSync(path.join(baseDir, "core"), { recursive: true });
    for (const file of ["contracts.ts", "doctor.ts", "runtime-health.ts"]) {
        copyFileSync(path.join(factoryRoot, "core", file), path.join(baseDir, "core", file));
    }
    symlinkSync(
        path.join(factoryRoot, "node_modules"),
        path.join(baseDir, "node_modules"),
        process.platform === "win32" ? "junction" : "dir",
    );

    const fakeBin = options.binDir ?? path.join(baseDir, "bin");
    mkdirSync(fakeBin, { recursive: true });
    const npmLog = path.join(fakeBin, "npm-calls.log");
    if (process.platform === "win32") {
        writeFileSync(path.join(fakeBin, "npm.cmd"), `@echo off\r\necho %*>>"${npmLog}"\r\nexit /b 0\r\n`);
    } else {
        writeFileSync(path.join(fakeBin, "npm"), `#!/bin/sh\necho "$*" >> "${npmLog}"\nexit 0\n`, { mode: 0o755 });
    }
    const env = { ...cleanCiEnv(), PATH: `${fakeBin}${path.delimiter}${process.env.PATH ?? ""}` };
    return { root: baseDir, env, script: path.join(baseDir, "install.ps1"), npmLog };
}

test("install.ps1 defaults to building Web UI and registering sf-dashboard/sf-doctor idempotently without extra flags", () => {
    const tempBase = mkdtempSync(path.join(tmpdir(), "sf-install-profile-test-"));
    try {
        const fixtureA = createInstallFixture(path.join(tempBase, "checkout-a"), { includeWebUi: true, includeStubCli: true });
        const fixtureB = createInstallFixture(path.join(tempBase, "checkout-b"), { includeWebUi: true, includeStubCli: true });
        const fixtureNoProfile = createInstallFixture(path.join(tempBase, "checkout-no-profile"), { includeProfileScript: false });
        const isolatedProfile = path.join(tempBase, "nested", "profile", "Microsoft.PowerShell_profile.ps1");

        // 1. Default install.ps1 (with isolated -ProfilePath) builds core + Web UI and registers profile without -WebUI or -RegisterCommand.
        const firstOut = execFileSync(
            pwsh,
            ["-NoProfile", "-File", fixtureA.script, "-ProfilePath", isolatedProfile],
            { env: fixtureA.env, encoding: "utf8", stdio: "pipe" },
        );
        assert.match(firstOut, /Registered 'sf-dashboard' and 'sf-doctor'/);
        assert.match(firstOut, /Dashboard ready:.*sf-dashboard/);
        const npmCalls = readFileSync(fixtureA.npmLog, "utf8");
        assert.match(npmCalls, /--prefix.*checkout-a.*ci/);
        assert.match(npmCalls, /--prefix.*checkout-a.*run check/);
        assert.match(npmCalls, /--prefix.*checkout-a[\\/]web.*ci/);
        assert.match(npmCalls, /--prefix.*checkout-a[\\/]web.*run build/);

        const firstBytes = readFileSync(isolatedProfile);
        assert.deepEqual(Array.from(firstBytes.subarray(0, 3)), [0xef, 0xbb, 0xbf], "New profile must be written with UTF-8 BOM");
        const firstContent = firstBytes.toString("utf8").replace(/^\uFEFF/, "");
        assert.match(firstContent, /# >>> software-factory >>>/);
        assert.match(firstContent, /# <<< software-factory <<</);
        assert.match(firstContent, /if \(Test-Path -LiteralPath '.*checkout-a[\\/]profile\.ps1'\) \{ \. '.*checkout-a[\\/]profile\.ps1' \}/);

        // 2. Add unrelated user content before and after the block, then re-run (idempotent + checkout path update).
        const wrappedContent = `# user-before\n$env:CUSTOM_PRE = 'keep-pre'\n\n${firstContent}\n# user-after\n$env:CUSTOM_POST = 'keep-post'\n`;
        writeFileSync(isolatedProfile, wrappedContent, "utf8");

        execFileSync(
            pwsh,
            ["-NoProfile", "-File", fixtureA.script, "-ProfilePath", isolatedProfile],
            { env: fixtureA.env, encoding: "utf8", stdio: "pipe" },
        );
        const repeatedContent = readFileSync(isolatedProfile, "utf8");
        assert.equal((repeatedContent.match(/# >>> software-factory >>>/g) ?? []).length, 1);
        assert.equal((repeatedContent.match(/# <<< software-factory <<</g) ?? []).length, 1);
        assert.match(repeatedContent, /# user-before/);
        assert.match(repeatedContent, /\$env:CUSTOM_PRE = 'keep-pre'/);
        assert.match(repeatedContent, /# user-after/);
        assert.match(repeatedContent, /\$env:CUSTOM_POST = 'keep-post'/);

        // Updating from checkout-b replaces the path in-place without duplicating or disturbing surrounding lines.
        execFileSync(
            pwsh,
            ["-NoProfile", "-File", fixtureB.script, "-ProfilePath", isolatedProfile],
            { env: fixtureB.env, encoding: "utf8", stdio: "pipe" },
        );
        const updatedContent = readFileSync(isolatedProfile, "utf8");
        assert.equal((updatedContent.match(/# >>> software-factory >>>/g) ?? []).length, 1);
        assert.match(updatedContent, /checkout-b[\\/]profile\.ps1/);
        assert.doesNotMatch(updatedContent, /checkout-a[\\/]profile\.ps1/);
        assert.match(updatedContent, /\$env:CUSTOM_PRE = 'keep-pre'/);
        assert.match(updatedContent, /\$env:CUSTOM_POST = 'keep-post'/);

        // 3. -RegisterCommand fails fast if profile.ps1 is missing.
        assert.throws(
            () => execFileSync(pwsh, ["-NoProfile", "-File", fixtureNoProfile.script, "-RegisterCommand", "-ProfilePath", isolatedProfile], {
                env: fixtureNoProfile.env,
                encoding: "utf8",
                stdio: "pipe",
            }),
            /profile\.ps1.*not present/i,
        );

        // 4. Incomplete marker block fails cleanly rather than corrupting the profile.
        writeFileSync(isolatedProfile, "# user-line\n# >>> software-factory >>>\nWrite-Host 'broken'\n", "utf8");
        assert.throws(
            () => execFileSync(pwsh, ["-NoProfile", "-File", fixtureA.script, "-ProfilePath", isolatedProfile], {
                env: fixtureA.env,
                encoding: "utf8",
                stdio: "pipe",
            }),
            /incomplete or malformed software-factory marker block/i,
        );
    } finally {
        rmSync(tempBase, { recursive: true, force: true });
    }
});

test("install.ps1 supports -NoWebUI, -NoProfile, conflict checks, and skips profile edits in CI unless explicitly requested", () => {
    const tempBase = mkdtempSync(path.join(tmpdir(), "sf-install-optout-test-"));
    try {
        const fixture = createInstallFixture(path.join(tempBase, "checkout"), { includeWebUi: true, includeStubCli: true });
        const optOutProfile = path.join(tempBase, "optout-profile.ps1");

        // 1. Conflicting flags fail fast.
        assert.throws(
            () => execFileSync(pwsh, ["-NoProfile", "-File", fixture.script, "-WebUI", "-NoWebUI", "-ProfilePath", optOutProfile], {
                env: fixture.env,
                encoding: "utf8",
                stdio: "pipe",
            }),
            /Cannot pass both -WebUI and -NoWebUI/i,
        );
        assert.throws(
            () => execFileSync(pwsh, ["-NoProfile", "-File", fixture.script, "-RegisterCommand", "-NoProfile", "-ProfilePath", optOutProfile], {
                env: fixture.env,
                encoding: "utf8",
                stdio: "pipe",
            }),
            /Cannot pass both -RegisterCommand and -NoProfile/i,
        );

        // 2. -NoWebUI and -NoProfile skip web build and leave profile untouched.
        const out = execFileSync(
            pwsh,
            ["-NoProfile", "-File", fixture.script, "-NoWebUI", "-NoProfile", "-ProfilePath", optOutProfile],
            { env: fixture.env, encoding: "utf8", stdio: "pipe" },
        );
        assert.equal(existsSync(optOutProfile), false, "-NoProfile must not create or modify profile");
        assert.doesNotMatch(out, /Dashboard ready:/);
        const npmCalls = readFileSync(fixture.npmLog, "utf8");
        assert.doesNotMatch(npmCalls, /checkout[\\/]web/);

        // 3. CI=true skips profile edits by default (redirecting $PROFILE in the child shell so real profile is never at risk).
        const ciDefaultProfile = path.join(tempBase, "ci-default-profile.ps1");
        const escapedScript = fixture.script.replace(/'/g, "''");
        const escapedCiProfile = ciDefaultProfile.replace(/'/g, "''");
        execFileSync(
            pwsh,
            ["-NoProfile", "-Command", `$PROFILE = '${escapedCiProfile}'; & '${escapedScript}' -NoWebUI`],
            { env: { ...fixture.env, CI: "true" }, encoding: "utf8", stdio: "pipe" },
        );
        assert.equal(existsSync(ciDefaultProfile), false, "CI=true must skip profile edits unless explicitly requested");

        // TF_BUILD=True also skips profile edits by default.
        execFileSync(
            pwsh,
            ["-NoProfile", "-Command", `$PROFILE = '${escapedCiProfile}'; & '${escapedScript}' -NoWebUI`],
            { env: { ...fixture.env, TF_BUILD: "True" }, encoding: "utf8", stdio: "pipe" },
        );
        assert.equal(existsSync(ciDefaultProfile), false, "TF_BUILD=True must skip profile edits unless explicitly requested");

        // 4. CI=true with explicit -RegisterCommand still writes to the target profile.
        execFileSync(
            pwsh,
            ["-NoProfile", "-Command", `$PROFILE = '${escapedCiProfile}'; & '${escapedScript}' -NoWebUI -RegisterCommand`],
            { env: { ...fixture.env, CI: "true" }, encoding: "utf8", stdio: "pipe" },
        );
        assert.equal(existsSync(ciDefaultProfile), true, "-RegisterCommand must override CI skip");

        // 5. CI=true with explicit -ProfilePath still writes to that profile.
        const ciExplicitProfile = path.join(tempBase, "ci-explicit-profile.ps1");
        execFileSync(
            pwsh,
            ["-NoProfile", "-File", fixture.script, "-NoWebUI", "-ProfilePath", ciExplicitProfile],
            { env: { ...fixture.env, CI: "true" }, encoding: "utf8", stdio: "pipe" },
        );
        assert.equal(existsSync(ciExplicitProfile), true, "-ProfilePath must override CI skip");
    } finally {
        rmSync(tempBase, { recursive: true, force: true });
    }
});

test("install.ps1 auto-installs Node 24+ via winget when missing and produces actionable errors when unavailable or shadowed", { skip: process.platform !== "win32" }, () => {
    const tempBase = mkdtempSync(path.join(tmpdir(), "sf-install-node-test-"));
    try {
        const systemRoot = process.env.SystemRoot || "C:\\Windows";
        const minimalSysPath = path.join(systemRoot, "System32");

        // Case 1: Missing node + stub winget available -> invokes exact winget command and completes setup.
        const fixtureAuto = createInstallFixture(path.join(tempBase, "auto-install"), { includeStubCli: true });
        const autoBin = path.join(fixtureAuto.root, "bin");
        const wingetLog = path.join(tempBase, "winget-auto.log");
        const realNode = process.execPath;
        writeFileSync(
            path.join(autoBin, "winget.cmd"),
            [
                "@echo off",
                `echo %*>>"${wingetLog}"`,
                `> "${path.join(autoBin, "node.cmd")}" echo @echo off`,
                `>> "${path.join(autoBin, "node.cmd")}" echo if "%%~1"=="--version" (echo v24.1.0 ^& exit /b 0)`,
                `>> "${path.join(autoBin, "node.cmd")}" echo "${realNode}" %%*`,
                "exit /b 0",
            ].join("\r\n") + "\r\n",
            "utf8",
        );
        const autoEnv: NodeJS.ProcessEnv = {
            ...cleanCiEnv(),
            PATH: `${autoBin}${path.delimiter}${minimalSysPath}`,
        };
        const autoOut = execFileSync(
            pwsh,
            ["-NoProfile", "-File", fixtureAuto.script, "-NoProfile", "-NoWebUI"],
            { env: autoEnv, encoding: "utf8", stdio: "pipe" },
        );
        assert.match(autoOut, /Installing OpenJS\.NodeJS\.LTS via winget/i);
        assert.match(autoOut, /Software Factory core is installed/);
        const wingetArgs = readFileSync(wingetLog, "utf8");
        assert.match(
            wingetArgs,
            /install --id OpenJS\.NodeJS\.LTS --exact --accept-package-agreements --accept-source-agreements/,
        );

        // Case 2: Missing node + no winget on PATH -> actionable error, never CommandNotFoundException.
        const fixtureNoWinget = createInstallFixture(path.join(tempBase, "no-winget"), { includeStubCli: true });
        const noWingetBin = path.join(fixtureNoWinget.root, "bin");
        const noWingetEnv: NodeJS.ProcessEnv = {
            ...cleanCiEnv(),
            PATH: `${noWingetBin}${path.delimiter}${minimalSysPath}`,
        };
        let noWingetError = "";
        try {
            execFileSync(
                pwsh,
                ["-NoProfile", "-File", fixtureNoWinget.script, "-NoProfile", "-NoWebUI"],
                { env: noWingetEnv, encoding: "utf8", stdio: "pipe" },
            );
            assert.fail("Expected install.ps1 to fail when node and winget are unavailable");
        } catch (err) {
            const e = err as { stderr?: string; stdout?: string; message?: string };
            noWingetError = `${e.stderr ?? ""}\n${e.stdout ?? ""}\n${e.message ?? ""}`;
        }
        assert.match(normalizePowerShellError(noWingetError), /winget install --id OpenJS\.NodeJS\.LTS --exact/i);
        assert.match(normalizePowerShellError(noWingetError), /https:\/\/nodejs\.org\//i);
        assert.doesNotMatch(noWingetError, /CommandNotFoundException/i);

        // Case 3: Older node (v20) still shadows PATH after winget succeeds -> clear actionable error.
        const fixtureShadow = createInstallFixture(path.join(tempBase, "shadow-node"), { includeStubCli: true });
        const shadowBin = path.join(fixtureShadow.root, "bin");
        const shadowWingetLog = path.join(tempBase, "winget-shadow.log");
        writeFileSync(path.join(shadowBin, "node.cmd"), "@echo off\r\necho v20.11.0\r\nexit /b 0\r\n", "utf8");
        writeFileSync(
            path.join(shadowBin, "winget.cmd"),
            `@echo off\r\necho %*>>"${shadowWingetLog}"\r\nexit /b 0\r\n`,
            "utf8",
        );
        const shadowEnv: NodeJS.ProcessEnv = {
            ...cleanCiEnv(),
            PATH: `${shadowBin}${path.delimiter}${minimalSysPath}`,
        };
        let shadowError = "";
        try {
            execFileSync(
                pwsh,
                ["-NoProfile", "-File", fixtureShadow.script, "-NoProfile", "-NoWebUI"],
                { env: shadowEnv, encoding: "utf8", stdio: "pipe" },
            );
            assert.fail("Expected install.ps1 to fail when older node shadows PATH");
        } catch (err) {
            const e = err as { stderr?: string; stdout?: string; message?: string };
            shadowError = `${e.stderr ?? ""}\n${e.stdout ?? ""}\n${e.message ?? ""}`;
        }
        assert.match(readFileSync(shadowWingetLog, "utf8"), /install --id OpenJS\.NodeJS\.LTS --exact/);
        const normalizedShadowError = normalizePowerShellError(shadowError);
        assert.match(normalizedShadowError, /v20\.11\.0/);
        assert.match(normalizedShadowError, /new PowerShell window/i);
        assert.match(normalizedShadowError, /winget install --id OpenJS\.NodeJS\.LTS --exact/i);

        // Case 4: sf-dashboard.ps1 with missing node points to install.ps1 and winget command.
        let dashboardError = "";
        try {
            execFileSync(
                pwsh,
                ["-NoProfile", "-File", path.join(factoryRoot, "sf-dashboard.ps1"), "-NoOpen"],
                { env: noWingetEnv, encoding: "utf8", stdio: "pipe" },
            );
            assert.fail("Expected sf-dashboard.ps1 to fail when node is missing");
        } catch (err) {
            const e = err as { stderr?: string; stdout?: string; message?: string };
            dashboardError = `${e.stderr ?? ""}\n${e.stdout ?? ""}\n${e.message ?? ""}`;
        }
        const normalizedDashboardError = normalizePowerShellError(dashboardError);
        assert.match(normalizedDashboardError, /install\.ps1/i);
        assert.match(normalizedDashboardError, /winget install --id OpenJS\.NodeJS\.LTS --exact/i);
        assert.doesNotMatch(dashboardError, /CommandNotFoundException/i);
    } finally {
        rmSync(tempBase, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
    }
});

test(
    "install.ps1 preserves Windows PowerShell 5.1-compatible profile encodings for non-ASCII checkout paths and existing Unicode/ANSI profiles",
    { skip: process.platform !== "win32" || !winPowershell },
    () => {
        const tempBase = mkdtempSync(path.join(tmpdir(), "sf-install-winps51-encoding-"));
        try {
            const outsideDir = path.join(tempBase, "outside-cwd");
            mkdirSync(outsideDir, { recursive: true });

            const nonAsciiCheckout = path.join(tempBase, "caf\u00e9-checkout");
            const fixture = createInstallFixture(nonAsciiCheckout, {
                includeStubCli: true,
                binDir: path.join(tempBase, "ascii-bin"),
            });

            const verifyInWinPs51 = (profilePath: string, expectMarker: boolean): { markerCodes: number[] | null; doctor: { product: string; stub: boolean } } => {
                const escapedProfile = profilePath.replace(/'/g, "''");
                const cmd = [
                    "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8",
                    `$global:ExistingMarker = $null`,
                    `. '${escapedProfile}'`,
                    "if (-not (Get-Command sf-doctor -CommandType Function -ErrorAction SilentlyContinue)) { throw 'sf-doctor missing after dot-sourcing profile' }",
                    "$doc = sf-doctor | ConvertFrom-Json",
                    "$codes = if ($null -ne $global:ExistingMarker) { @([int[]][char[]]$global:ExistingMarker) } else { $null }",
                    "@{ markerCodes = $codes; doctor = $doc } | ConvertTo-Json -Compress",
                ].join("; ");

                const out = execFileSync(
                    winPowershell!,
                    ["-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                    { cwd: outsideDir, encoding: "utf8", stdio: "pipe" },
                );
                const parsed = JSON.parse(out.trim()) as { markerCodes: number[] | null; doctor: { product: string; stub: boolean } };
                if (expectMarker) {
                    assert.deepEqual(
                        parsed.markerCodes,
                        [0x63, 0x61, 0x66, 0x00e9],
                        "Windows PowerShell 5.1 must interpret existing marker as exact U+00E9 (not mojibake U+00C3 U+00A9)",
                    );
                }
                assert.equal(parsed.doctor.product, "Software Factory");
                assert.equal(parsed.doctor.stub, true);
                return parsed;
            };

            // 1. Existing UTF-16LE (with BOM) profile containing U+00E9 + non-ASCII checkout path, run under Windows PowerShell 5.1.
            const utf16Profile = path.join(tempBase, "utf16le-profile.ps1");
            writeFileSync(
                utf16Profile,
                Buffer.concat([
                    Buffer.from([0xff, 0xfe]),
                    Buffer.from("$global:ExistingMarker = 'caf\u00e9'\r\n", "utf16le"),
                ]),
            );
            execFileSync(
                winPowershell!,
                ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", fixture.script, "-NoWebUI", "-ProfilePath", utf16Profile],
                { env: fixture.env, encoding: "utf8", stdio: "pipe" },
            );
            const utf16Bytes = readFileSync(utf16Profile);
            assert.deepEqual(Array.from(utf16Bytes.subarray(0, 2)), [0xff, 0xfe], "Existing UTF-16LE BOM encoding must be preserved");
            const utf16Decoded = utf16Bytes.subarray(2).toString("utf16le");
            assert.equal(utf16Decoded.includes("\uFEFF"), false, "Decoded UTF-16LE content must not contain leaked U+FEFF");
            verifyInWinPs51(utf16Profile, true);

            // 2. Brand-new profile + non-ASCII checkout path -> written with UTF-8 BOM and works in Windows PowerShell 5.1.
            const newProfile = path.join(tempBase, "new-utf8bom-profile.ps1");
            execFileSync(
                winPowershell!,
                ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", fixture.script, "-NoWebUI", "-ProfilePath", newProfile],
                { env: fixture.env, encoding: "utf8", stdio: "pipe" },
            );
            const newBytes = readFileSync(newProfile);
            assert.deepEqual(Array.from(newBytes.subarray(0, 3)), [0xef, 0xbb, 0xbf], "New profile must be written with UTF-8 BOM");
            verifyInWinPs51(newProfile, false);

            // 3. Existing BOM-less legacy Windows-1252 ANSI profile containing 0xE9 -> upgraded cleanly to UTF-8 with BOM (tested under both pwsh and WinPS 5.1).
            for (const [label, shellExe, extraArgs] of [
                ["pwsh", pwsh, [] as string[]],
                ["winps51", winPowershell!, ["-ExecutionPolicy", "Bypass"]],
            ] as const) {
                const ansiProfile = path.join(tempBase, `ansi-${label}-profile.ps1`);
                const prefix = Buffer.from("$global:ExistingMarker = 'caf", "ascii");
                const suffix = Buffer.from("'\r\n", "ascii");
                writeFileSync(ansiProfile, Buffer.concat([prefix, Buffer.from([0xe9]), suffix]));

                execFileSync(
                    shellExe,
                    ["-NoProfile", ...extraArgs, "-File", fixture.script, "-NoWebUI", "-ProfilePath", ansiProfile],
                    { env: fixture.env, encoding: "utf8", stdio: "pipe" },
                );
                const upgradedBytes = readFileSync(ansiProfile);
                assert.deepEqual(Array.from(upgradedBytes.subarray(0, 3)), [0xef, 0xbb, 0xbf], `${label}: BOM-less profile must be written with UTF-8 BOM`);
                assert.equal(upgradedBytes.toString("utf8").includes("\uFFFD"), false, `${label}: legacy ANSI byte must not turn into U+FFFD`);
                verifyInWinPs51(ansiProfile, true);
            }
        } finally {
            rmSync(tempBase, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
        }
    },
);

test("dot-sourcing profile.ps1 from another directory registers sf-dashboard and sf-doctor and runs doctor cleanly", () => {
    const outsideDir = mkdtempSync(path.join(tmpdir(), "sf-profile-cwd-test-"));
    try {
        const profileScript = path.join(factoryRoot, "profile.ps1").replace(/'/g, "''");
        const outsideEscaped = outsideDir.replace(/'/g, "''");
        const cmd = [
            `. '${profileScript}'`,
            `Set-Location -LiteralPath '${outsideEscaped}'`,
            "if (-not (Get-Command sf-dashboard -CommandType Function -ErrorAction SilentlyContinue)) { throw 'sf-dashboard missing' }",
            "if (-not (Get-Command sf-doctor -CommandType Function -ErrorAction SilentlyContinue)) { throw 'sf-doctor missing' }",
            "sf-doctor",
        ].join("; ");

        const out = execFileSync(pwsh, ["-NoProfile", "-Command", cmd], {
            cwd: outsideDir,
            encoding: "utf8",
            stdio: "pipe",
        });
        const report = JSON.parse(out) as { product: string; nodeSupported: boolean };
        assert.equal(report.product, "Software Factory");
        assert.equal(report.nodeSupported, true);
    } finally {
        rmSync(outsideDir, { recursive: true, force: true });
    }
});

test("sf-dashboard.ps1 -NoOpen -Port 0 starts the server, emits a loopback URL, and -Stop stops only this checkout's server", async () => {
    const tempBase = mkdtempSync(path.join(tmpdir(), "sf-launcher-serve-test-"));
    const children: ChildProcess[] = [];
    try {
        const outsideDir = path.join(tempBase, "outside-cwd");
        const checkoutA = path.join(tempBase, "checkout-a");
        const checkoutB = path.join(tempBase, "checkout-b");
        mkdirSync(outsideDir, { recursive: true });

        const stubCliSource = `
import http from "node:http";
const [command, ...args] = process.argv.slice(2);
if (command !== "serve") {
    console.error("unexpected command:", command);
    process.exit(2);
}
let port = 0;
if (args[0] === "--port") port = Number(args[1]);
const server = http.createServer((_req, res) => {
    res.writeHead(200, { "content-type": "text/plain" });
    res.end("ok");
});
server.listen(port, "127.0.0.1", () => {
    const addr = server.address();
    console.log("Software Factory: http://127.0.0.1:" + addr.port);
});
const shutdown = () => { server.close(() => process.exit(0)); };
process.once("SIGINT", shutdown);
process.once("SIGTERM", shutdown);
`;
        for (const dir of [checkoutA, checkoutB]) {
            mkdirSync(path.join(dir, "node_modules"), { recursive: true });
            mkdirSync(path.join(dir, "web", "dist"), { recursive: true });
            writeFileSync(path.join(dir, "web", "dist", "index.html"), "<!doctype html><html><body>ok</body></html>", "utf8");
            writeFileSync(path.join(dir, "cli.ts"), stubCliSource, "utf8");
            copyFileSync(path.join(factoryRoot, "sf-dashboard.ps1"), path.join(dir, "sf-dashboard.ps1"));
        }

        // Reject invalid ports cleanly.
        assert.throws(
            () => execFileSync(pwsh, ["-NoProfile", "-File", path.join(checkoutA, "sf-dashboard.ps1"), "-NoOpen", "-Port", "70000"], {
                cwd: outsideDir,
                encoding: "utf8",
                stdio: "pipe",
            }),
            /Port must be between 0 and 65535/i,
        );

        // Start an unrelated node process and a second checkout's server to prove -Stop is strictly checkout-scoped.
        const unrelatedNode = spawn(process.execPath, ["-e", "setInterval(() => {}, 60000); console.log('unrelated-ready');"], {
            cwd: outsideDir,
            stdio: ["ignore", "pipe", "pipe"],
        });
        children.push(unrelatedNode);
        await waitForOutput(unrelatedNode, /unrelated-ready/);

        const serverB = spawn(pwsh, ["-NoProfile", "-File", path.join(checkoutB, "sf-dashboard.ps1"), "-NoOpen", "-Port", "0"], {
            cwd: outsideDir,
            stdio: ["ignore", "pipe", "pipe"],
        });
        children.push(serverB);
        await waitForOutput(serverB, /Software Factory:\s*(http:\/\/127\.0\.0\.1:\d+)/);

        // Start checkoutA's dashboard from outsideDir.
        const serverA = spawn(pwsh, ["-NoProfile", "-File", path.join(checkoutA, "sf-dashboard.ps1"), "-NoOpen", "-Port", "0"], {
            cwd: outsideDir,
            stdio: ["ignore", "pipe", "pipe"],
        });
        children.push(serverA);
        const { match } = await waitForOutput(serverA, /Software Factory:\s*(http:\/\/127\.0\.0\.1:\d+)/);
        const boundUrl = match[1]!;

        // Verify loopback HTTP server is actually live.
        const resp = await fetch(boundUrl);
        assert.equal(resp.status, 200);
        assert.equal(await resp.text(), "ok");

        // Stop checkoutA's server using -Stop from outsideDir.
        const stopOut = execFileSync(pwsh, ["-NoProfile", "-File", path.join(checkoutA, "sf-dashboard.ps1"), "-Stop"], {
            cwd: outsideDir,
            encoding: "utf8",
            stdio: "pipe",
        });
        assert.match(stopOut, /Stopped Software Factory dashboard server \(PID:/);
        await waitForExit(serverA);

        // Second -Stop reports none running.
        const stopAgainOut = execFileSync(pwsh, ["-NoProfile", "-File", path.join(checkoutA, "sf-dashboard.ps1"), "-Stop"], {
            cwd: outsideDir,
            encoding: "utf8",
            stdio: "pipe",
        });
        assert.match(stopAgainOut, /No Software Factory dashboard server is running for this checkout/i);

        // Unrelated node process and checkoutB's server must both still be alive.
        assert.ok(unrelatedNode.pid && isProcessAlive(unrelatedNode.pid), "Unrelated node process must not be stopped");
        assert.ok(serverB.pid && isProcessAlive(serverB.pid), "Other checkout server must not be stopped");

        // Cleanly stop checkoutB via its own -Stop as well.
        const stopBOut = execFileSync(pwsh, ["-NoProfile", "-File", path.join(checkoutB, "sf-dashboard.ps1"), "-Stop"], {
            cwd: outsideDir,
            encoding: "utf8",
            stdio: "pipe",
        });
        assert.match(stopBOut, /Stopped Software Factory dashboard server \(PID:/);
        await waitForExit(serverB);
    } finally {
        for (const child of children) {
            if (child.pid && isProcessAlive(child.pid)) {
                try {
                    child.kill();
                } catch {
                    // ignore cleanup failure
                }
            }
            try {
                await waitForExit(child, 5_000);
            } catch {
                // ignore wait timeout during cleanup
            }
        }
        rmSync(tempBase, { recursive: true, force: true, maxRetries: 5, retryDelay: 100 });
    }
});
