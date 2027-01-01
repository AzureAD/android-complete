// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

/**
 * Ensures the Electron runtime binary is extracted and ready under `node_modules/electron/dist`.
 * Works reliably on Node 24/25/26 and npm 11+ (where `allowScripts` or `extract-zip` stream draining
 * can otherwise leave `node_modules/electron/dist` incomplete).
 */

import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);
const APP_DIR = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const ELECTRON_DIR = path.join(APP_DIR, "node_modules", "electron");
const DIST_DIR = path.join(ELECTRON_DIR, "dist");
const PATH_TXT = path.join(ELECTRON_DIR, "path.txt");

function platformExecutable(platform = process.platform) {
    switch (platform) {
        case "win32":
            return "electron.exe";
        case "darwin":
            return "Electron.app/Contents/MacOS/Electron";
        default:
            return "electron";
    }
}

function isReady(expectedVersion) {
    const rel = platformExecutable();
    const exePath = path.join(DIST_DIR, rel);
    if (!existsSync(exePath) || !existsSync(PATH_TXT)) return false;
    try {
        const installed = readFileSync(path.join(DIST_DIR, "version"), "utf8").trim().replace(/^v/, "");
        const recorded = readFileSync(PATH_TXT, "utf8").trim();
        return installed === expectedVersion && recorded === rel;
    } catch {
        return false;
    }
}

function extractArchive(zipPath, targetDir) {
    rmSync(targetDir, { recursive: true, force: true });
    mkdirSync(targetDir, { recursive: true });

    if (process.platform === "win32") {
        // Windows 10/11 built-in bsdtar extracts Electron's 120MB zip in ~1.5s cleanly
        try {
            execFileSync("tar.exe", ["-xf", zipPath, "-C", targetDir], { stdio: "inherit" });
            return;
        } catch {
            // Fallback to .NET ZipFile via PowerShell
            execFileSync(
                "powershell.exe",
                [
                    "-NoProfile",
                    "-Command",
                    `Add-Type -AssemblyName System.IO.Compression.FileSystem; [System.IO.Compression.ZipFile]::ExtractToDirectory('${zipPath.replace(/'/g, "''")}', '${targetDir.replace(/'/g, "''")}')`,
                ],
                { stdio: "inherit" },
            );
            return;
        }
    }

    execFileSync("unzip", ["-q", "-o", zipPath, "-d", targetDir], { stdio: "inherit" });
}

async function main() {
    if (!existsSync(path.join(ELECTRON_DIR, "package.json"))) {
        throw new Error("electron package not found in node_modules. Run `npm install` in tools/sf/dashboard-app first.");
    }
    const pkg = JSON.parse(readFileSync(path.join(ELECTRON_DIR, "package.json"), "utf8"));
    const version = pkg.version;

    if (isReady(version)) {
        return;
    }

    console.log(`Downloading & extracting Electron v${version}...`);
    const { downloadArtifact } = require("@electron/get");
    const checksums = JSON.parse(readFileSync(path.join(ELECTRON_DIR, "checksums.json"), "utf8"));
    const zipPath = await downloadArtifact({
        version,
        artifactName: "electron",
        checksums,
        platform: process.platform,
        arch: process.arch,
    });

    extractArchive(zipPath, DIST_DIR);

    const srcDts = path.join(DIST_DIR, "electron.d.ts");
    if (existsSync(srcDts)) {
        renameSync(srcDts, path.join(ELECTRON_DIR, "electron.d.ts"));
    }
    writeFileSync(PATH_TXT, platformExecutable(), "utf8");

    if (!isReady(version)) {
        throw new Error(`Electron v${version} extraction finished but executable is missing at ${path.join(DIST_DIR, platformExecutable())}`);
    }
    console.log(`Electron v${version} ready.`);
}

main().catch((err) => {
    console.error(err instanceof Error ? err.message : String(err));
    process.exit(1);
});
