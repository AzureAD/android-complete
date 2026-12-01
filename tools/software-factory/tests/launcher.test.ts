// Copyright (c) Microsoft Corporation. All rights reserved.

import assert from "node:assert/strict";
import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import { copyFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import test from "node:test";
import { fileURLToPath } from "node:url";

const factoryRoot = fileURLToPath(new URL("../", import.meta.url));
const pwsh = "pwsh";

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

function createInstallFixture(baseDir: string, options: { includeProfileScript?: boolean } = {}): { root: string; env: NodeJS.ProcessEnv; script: string } {
    mkdirSync(baseDir, { recursive: true });
    copyFileSync(path.join(factoryRoot, "install.ps1"), path.join(baseDir, "install.ps1"));
    copyFileSync(path.join(factoryRoot, "package.json"), path.join(baseDir, "package.json"));
    if (options.includeProfileScript !== false) {
        copyFileSync(path.join(factoryRoot, "profile.ps1"), path.join(baseDir, "profile.ps1"));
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

    const fakeBin = path.join(baseDir, "bin");
    mkdirSync(fakeBin, { recursive: true });
    if (process.platform === "win32") {
        writeFileSync(path.join(fakeBin, "npm.cmd"), "@echo off\r\nexit /b 0\r\n");
    } else {
        writeFileSync(path.join(fakeBin, "npm"), "#!/bin/sh\nexit 0\n", { mode: 0o755 });
    }
    const env = { ...process.env, PATH: `${fakeBin}${path.delimiter}${process.env.PATH ?? ""}` };
    return { root: baseDir, env, script: path.join(baseDir, "install.ps1") };
}

test("install.ps1 -RegisterCommand manages an isolated PowerShell profile block idempotently and default install never touches profiles", () => {
    const tempBase = mkdtempSync(path.join(tmpdir(), "sf-install-profile-test-"));
    try {
        const fixtureA = createInstallFixture(path.join(tempBase, "checkout-a"));
        const fixtureB = createInstallFixture(path.join(tempBase, "checkout-b"));
        const fixtureNoProfile = createInstallFixture(path.join(tempBase, "checkout-no-profile"), { includeProfileScript: false });
        const isolatedProfile = path.join(tempBase, "nested", "profile", "Microsoft.PowerShell_profile.ps1");

        // 1. Default install without -RegisterCommand never creates or touches ProfilePath.
        execFileSync(pwsh, ["-NoProfile", "-File", fixtureA.script, "-ProfilePath", isolatedProfile], {
            env: fixtureA.env,
            encoding: "utf8",
            stdio: "pipe",
        });
        assert.equal(existsSync(isolatedProfile), false, "Default install.ps1 must not create or modify any profile file");

        // 2. -RegisterCommand fails fast if profile.ps1 is missing.
        assert.throws(
            () => execFileSync(pwsh, ["-NoProfile", "-File", fixtureNoProfile.script, "-RegisterCommand", "-ProfilePath", isolatedProfile], {
                env: fixtureNoProfile.env,
                encoding: "utf8",
                stdio: "pipe",
            }),
            /profile\.ps1.*not present/i,
        );
        assert.equal(existsSync(isolatedProfile), false);

        // 3. -RegisterCommand creates parent directory + profile with guarded marked block.
        const firstOut = execFileSync(
            pwsh,
            ["-NoProfile", "-File", fixtureA.script, "-RegisterCommand", "-ProfilePath", isolatedProfile],
            { env: fixtureA.env, encoding: "utf8", stdio: "pipe" },
        );
        assert.match(firstOut, /Registered 'sf-dashboard' and 'sf-doctor'/);
        assert.match(firstOut, /\. \$PROFILE/);
        const firstContent = readFileSync(isolatedProfile, "utf8");
        assert.match(firstContent, /# >>> software-factory >>>/);
        assert.match(firstContent, /# <<< software-factory <<</);
        assert.match(firstContent, /if \(Test-Path -LiteralPath '.*checkout-a[\\/]profile\.ps1'\) \{ \. '.*checkout-a[\\/]profile\.ps1' \}/);

        // 4. Add unrelated user content before and after the block, then re-run twice (idempotent + path update).
        const wrappedContent = `# user-before\n$env:CUSTOM_PRE = 'keep-pre'\n\n${firstContent}\n# user-after\n$env:CUSTOM_POST = 'keep-post'\n`;
        writeFileSync(isolatedProfile, wrappedContent, "utf8");

        execFileSync(
            pwsh,
            ["-NoProfile", "-File", fixtureA.script, "-RegisterCommand", "-ProfilePath", isolatedProfile],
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
            ["-NoProfile", "-File", fixtureB.script, "-RegisterCommand", "-ProfilePath", isolatedProfile],
            { env: fixtureB.env, encoding: "utf8", stdio: "pipe" },
        );
        const updatedContent = readFileSync(isolatedProfile, "utf8");
        assert.equal((updatedContent.match(/# >>> software-factory >>>/g) ?? []).length, 1);
        assert.match(updatedContent, /checkout-b[\\/]profile\.ps1/);
        assert.doesNotMatch(updatedContent, /checkout-a[\\/]profile\.ps1/);
        assert.match(updatedContent, /\$env:CUSTOM_PRE = 'keep-pre'/);
        assert.match(updatedContent, /\$env:CUSTOM_POST = 'keep-post'/);

        // 5. Incomplete marker block fails cleanly rather than corrupting the profile.
        writeFileSync(isolatedProfile, "# user-line\n# >>> software-factory >>>\nWrite-Host 'broken'\n", "utf8");
        assert.throws(
            () => execFileSync(pwsh, ["-NoProfile", "-File", fixtureA.script, "-RegisterCommand", "-ProfilePath", isolatedProfile], {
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
