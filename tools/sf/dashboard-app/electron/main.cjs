// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

const { app, BrowserWindow, ipcMain, Menu, nativeImage, Notification, screen, shell } = require("electron");
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");

const APP_DIR = path.resolve(__dirname, "..");
const REPO_ROOT = path.resolve(APP_DIR, "..", "..", "..");
const CLI_PATH = path.join(REPO_ROOT, "tools", "sf", "cli.ts");
const STATE_DIR = process.env.SF_HOME || (
    process.platform === "win32" && process.env.LOCALAPPDATA
        ? path.join(process.env.LOCALAPPDATA, "SoftwareFactoryV2")
        : path.join(os.homedir(), ".software-factory-v2")
);
const WINDOW_STATE_FILE = path.join(STATE_DIR, "window-state.json");

let mainWindow = null;
let serverChild = null;
let ownsServer = false;
let activeOrigin = "";

function isSafeExternalUrl(raw) {
    try {
        const parsed = new URL(String(raw));
        return parsed.protocol === "https:" || parsed.protocol === "http:";
    } catch {
        return false;
    }
}

function isLocalDashboardUrl(raw) {
    if (!activeOrigin) return false;
    try {
        const parsed = new URL(String(raw));
        return parsed.origin === activeOrigin;
    } catch {
        return false;
    }
}

function isAuthorizedIpcSender(event) {
    if (!activeOrigin) return false;
    const url = event?.senderFrame?.url || event?.sender?.getURL?.() || "";
    if (!url) return false;
    try {
        return new URL(url).origin === activeOrigin;
    } catch {
        return false;
    }
}

function loadWindowState() {
    const fallback = { width: 1480, height: 920, isMaximized: false, zoomLevel: 0 };
    try {
        if (!fs.existsSync(WINDOW_STATE_FILE)) return fallback;
        const saved = JSON.parse(fs.readFileSync(WINDOW_STATE_FILE, "utf8"));
        const width = Math.max(1024, Number(saved.width) || fallback.width);
        const height = Math.max(680, Number(saved.height) || fallback.height);
        const zoomLevel = typeof saved.zoomLevel === "number" && Number.isFinite(saved.zoomLevel)
            ? Math.max(-2, Math.min(3, saved.zoomLevel))
            : 0;
        const state = { width, height, isMaximized: Boolean(saved.isMaximized), zoomLevel };
        if (typeof saved.x === "number" && typeof saved.y === "number") {
            const visible = screen.getAllDisplays().some((d) => {
                const b = d.workArea;
                return saved.x >= b.x - 100 && saved.x < b.x + b.width - 100 &&
                    saved.y >= b.y - 40 && saved.y < b.y + b.height - 80;
            });
            if (visible) {
                state.x = saved.x;
                state.y = saved.y;
            }
        }
        return state;
    } catch {
        return fallback;
    }
}

function saveWindowState(win) {
    if (!win || win.isDestroyed()) return;
    try {
        fs.mkdirSync(STATE_DIR, { recursive: true });
        const isMaximized = win.isMaximized();
        const bounds = isMaximized ? win.getNormalBounds() : win.getBounds();
        const zoomLevel = win.webContents ? win.webContents.getZoomLevel() : 0;
        fs.writeFileSync(WINDOW_STATE_FILE, JSON.stringify({
            x: bounds.x,
            y: bounds.y,
            width: bounds.width,
            height: bounds.height,
            isMaximized,
            zoomLevel,
        }, null, 2), "utf8");
    } catch {
        // Ignore persistence errors
    }
}

function probeHealth(url) {
    return new Promise((resolve) => {
        const req = http.get(`${url.replace(/\/+$/, "")}/api/health`, { timeout: 1500 }, (res) => {
            let body = "";
            res.setEncoding("utf8");
            res.on("data", (chunk) => { body += chunk; });
            res.on("end", () => {
                if (res.statusCode !== 200) { resolve(false); return; }
                try {
                    const parsed = JSON.parse(body);
                    resolve(Boolean(parsed && parsed.ok && Array.isArray(parsed.workflows)));
                } catch {
                    resolve(false);
                }
            });
        });
        req.on("error", () => resolve(false));
        req.on("timeout", () => { req.destroy(); resolve(false); });
    });
}

async function waitForHealth(url, timeoutMs = 15_000) {
    const deadline = Date.now() + timeoutMs;
    while (Date.now() < deadline) {
        if (await probeHealth(url)) return true;
        await new Promise((r) => setTimeout(r, 120));
    }
    return false;
}

async function ensureBackendUrl() {
    if (process.env.SF_DASHBOARD_URL) {
        const url = process.env.SF_DASHBOARD_URL.replace(/\/+$/, "");
        await waitForHealth(url, 15_000);
        return url;
    }

    const requestedPort = Number(process.env.SF_DASHBOARD_PORT || "4318") || 4318;
    const candidateUrl = `http://127.0.0.1:${requestedPort}`;

    // Reuse an already-warm Software Factory v2 backend unless forced to spawn fresh
    if (process.env.SF_DASHBOARD_FORCE_SPAWN !== "1" && await probeHealth(candidateUrl)) {
        ownsServer = false;
        return candidateUrl;
    }

    const nodeBin = process.env.SF_NODE_BIN || "node";
    const child = spawn(nodeBin, [CLI_PATH, "dashboard", "--port", String(requestedPort)], {
        cwd: REPO_ROOT,
        stdio: ["ignore", "pipe", "pipe"],
        windowsHide: true,
        env: { ...process.env },
    });
    serverChild = child;
    ownsServer = true;

    let detectedUrl = candidateUrl;
    let stderrBuf = "";

    const urlPromise = new Promise((resolve, reject) => {
        let settled = false;
        const finish = (u) => {
            if (settled) return;
            settled = true;
            resolve(u);
        };
        child.stdout.setEncoding("utf8");
        child.stdout.on("data", (chunk) => {
            const m = chunk.match(/running at (http:\/\/127\.0\.0\.1:\d+)/i);
            if (m) {
                detectedUrl = m[1];
                finish(detectedUrl);
            }
        });
        child.stderr.setEncoding("utf8");
        child.stderr.on("data", (chunk) => { stderrBuf += chunk; });
        child.once("exit", (code) => {
            if (!settled) {
                settled = true;
                reject(new Error(`Dashboard server exited early (code ${code}): ${stderrBuf.trim()}`));
            }
        });
        setTimeout(() => finish(detectedUrl), 4000);
    });

    const targetUrl = await urlPromise;
    const healthy = await waitForHealth(targetUrl, 12_000);
    if (!healthy) {
        throw new Error(`Dashboard server failed to respond at ${targetUrl}. ${stderrBuf.trim()}`);
    }
    return targetUrl;
}

function stopOwnedServer() {
    if (!ownsServer || !serverChild || serverChild.killed) return;
    try {
        serverChild.kill();
    } catch {
        // Ignore termination race
    }
    serverChild = null;
}

function isSafeLocalPath(raw) {
    if (!raw || typeof raw !== "string") return null;
    const resolved = path.resolve(raw);
    if (!fs.existsSync(resolved)) return null;
    return resolved;
}

function findWindowsVsCodeExe() {
    const candidates = [
        process.env.LOCALAPPDATA && path.join(process.env.LOCALAPPDATA, "Programs", "Microsoft VS Code", "Code.exe"),
        process.env.ProgramFiles && path.join(process.env.ProgramFiles, "Microsoft VS Code", "Code.exe"),
        process.env["ProgramFiles(x86)"] && path.join(process.env["ProgramFiles(x86)"], "Microsoft VS Code", "Code.exe"),
    ].filter(Boolean);
    for (const candidate of candidates) {
        if (fs.existsSync(candidate)) return candidate;
    }
    return null;
}

function spawnDetachedChecked(cmd, args, stdinPayload) {
    return new Promise((resolve) => {
        let settled = false;
        const done = (ok) => {
            if (!settled) {
                settled = true;
                resolve(ok);
            }
        };
        try {
            const child = spawn(cmd, args, {
                detached: stdinPayload === undefined,
                stdio: stdinPayload !== undefined ? ["pipe", "ignore", "ignore"] : "ignore",
                windowsHide: true,
                shell: false,
            });
            child.once("error", () => done(false));
            child.once("spawn", () => {
                if (stdinPayload !== undefined && child.stdin) {
                    try {
                        child.stdin.end(stdinPayload);
                    } catch {
                        // ignore pipe write race
                    }
                }
                try { child.unref(); } catch { /* ignore */ }
                done(true);
            });
        } catch {
            done(false);
        }
    });
}

async function openInVsCode(targetPath) {
    const resolved = isSafeLocalPath(targetPath);
    if (!resolved) return false;
    if (process.platform !== "win32") {
        return spawnDetachedChecked("code", [resolved]);
    }
    const exe = findWindowsVsCodeExe();
    if (exe) {
        return spawnDetachedChecked(exe, [resolved]);
    }
    // Fallback for custom PATH installations: invoke code.cmd via PowerShell JSON-stdin (shell: false).
    const dispatchScript =
        "$p = [Console]::In.ReadToEnd() | ConvertFrom-Json; " +
        "$c = Get-Command code.cmd -ErrorAction SilentlyContinue; " +
        "if (-not $c) { exit 1 }; " +
        "Start-Process -FilePath $c.Source -ArgumentList @($p.target) -WindowStyle Hidden";
    const payload = JSON.stringify({ target: resolved });
    const okPwsh = await spawnDetachedChecked(
        "pwsh",
        ["-NoProfile", "-NonInteractive", "-Command", dispatchScript],
        payload,
    );
    if (okPwsh) return true;
    return spawnDetachedChecked(
        "powershell.exe",
        ["-NoProfile", "-NonInteractive", "-Command", dispatchScript],
        payload,
    );
}

function loadAppIcon() {
    const pngPath = path.join(__dirname, "icon.png");
    if (fs.existsSync(pngPath)) {
        const img = nativeImage.createFromPath(pngPath);
        if (!img.isEmpty()) return img;
    }
    return undefined;
}

async function createMainWindow(targetUrl) {
    activeOrigin = new URL(targetUrl).origin;
    const bounds = loadWindowState();
    const isMac = process.platform === "darwin";

    const win = new BrowserWindow({
        width: bounds.width,
        height: bounds.height,
        x: bounds.x,
        y: bounds.y,
        minWidth: 1024,
        minHeight: 680,
        show: false,
        title: "Software Factory v2",
        backgroundColor: "#0d1017",
        icon: loadAppIcon(),
        autoHideMenuBar: true,
        titleBarStyle: "hidden",
        ...(isMac
            ? { trafficLightPosition: { x: 16, y: 17 } }
            : {
                titleBarOverlay: {
                    color: "#0d1017",
                    symbolColor: "#cbd5e1",
                    height: 48,
                },
            }),
        webPreferences: {
            preload: path.join(__dirname, "preload.cjs"),
            contextIsolation: true,
            nodeIntegration: false,
            sandbox: true,
            spellcheck: true,
        },
    });

    Menu.setApplicationMenu(null);

    win.webContents.setWindowOpenHandler(({ url }) => {
        if (isSafeExternalUrl(url)) {
            void shell.openExternal(url);
        }
        return { action: "deny" };
    });

    win.webContents.on("will-navigate", (event, url) => {
        if (!isLocalDashboardUrl(url)) {
            event.preventDefault();
            if (isSafeExternalUrl(url)) {
                void shell.openExternal(url);
            }
        }
    });

    win.webContents.on("before-input-event", (event, input) => {
        if (input.type !== "keyDown") return;
        const accel = input.control || input.meta;
        if ((accel && input.key.toLowerCase() === "r") || input.key === "F5") {
            event.preventDefault();
            win.webContents.reload();
        } else if (accel && input.shift && input.key.toLowerCase() === "i") {
            event.preventDefault();
            win.webContents.toggleDevTools();
        } else if (accel && (input.key === "=" || input.key === "+")) {
            event.preventDefault();
            win.webContents.setZoomLevel(Math.min(3, win.webContents.getZoomLevel() + 0.5));
            saveWindowState(win);
        } else if (accel && input.key === "-") {
            event.preventDefault();
            win.webContents.setZoomLevel(Math.max(-2, win.webContents.getZoomLevel() - 0.5));
            saveWindowState(win);
        } else if (accel && input.key === "0") {
            event.preventDefault();
            win.webContents.setZoomLevel(0);
            saveWindowState(win);
        }
    });

    win.webContents.on("did-finish-load", () => {
        if (bounds.zoomLevel) {
            win.webContents.setZoomLevel(bounds.zoomLevel);
        }
    });

    let saveTimer = null;
    const scheduleSave = () => {
        clearTimeout(saveTimer);
        saveTimer = setTimeout(() => saveWindowState(win), 250);
    };
    win.on("resize", scheduleSave);
    win.on("move", scheduleSave);
    win.on("maximize", scheduleSave);
    win.on("unmaximize", scheduleSave);
    win.on("close", () => saveWindowState(win));

    win.once("ready-to-show", () => {
        if (bounds.isMaximized) win.maximize();
        win.show();
        win.focus();
    });

    await win.loadURL(targetUrl);
    mainWindow = win;
    return win;
}

if (!app.requestSingleInstanceLock()) {
    app.quit();
} else {
    app.on("second-instance", () => {
        if (mainWindow && !mainWindow.isDestroyed()) {
            if (mainWindow.isMinimized()) mainWindow.restore();
            mainWindow.show();
            mainWindow.focus();
        }
    });

    ipcMain.handle("sf:open-external", (event, url) => {
        if (!isAuthorizedIpcSender(event)) return undefined;
        if (isSafeExternalUrl(url)) {
            return shell.openExternal(url);
        }
        return undefined;
    });

    ipcMain.handle("sf:reveal-path", (event, targetPath) => {
        if (!isAuthorizedIpcSender(event)) return false;
        const resolved = isSafeLocalPath(targetPath);
        if (!resolved) return false;
        try {
            const st = fs.statSync(resolved);
            if (st.isDirectory()) {
                void shell.openPath(resolved);
            } else {
                shell.showItemInFolder(resolved);
            }
            return true;
        } catch {
            return false;
        }
    });

    ipcMain.handle("sf:open-in-vscode", (event, targetPath) => {
        if (!isAuthorizedIpcSender(event)) return false;
        return openInVsCode(targetPath);
    });

    ipcMain.handle("sf:set-theme", (event, theme) => {
        if (!isAuthorizedIpcSender(event)) return;
        if (!mainWindow || mainWindow.isDestroyed()) return;
        const isLight = theme === "light";
        mainWindow.setBackgroundColor(isLight ? "#f4f6fa" : "#0d1017");
        if (process.platform !== "darwin" && typeof mainWindow.setTitleBarOverlay === "function") {
            mainWindow.setTitleBarOverlay({
                color: isLight ? "#f4f6fa" : "#0d1017",
                symbolColor: isLight ? "#334155" : "#cbd5e1",
                height: 48,
            });
        }
    });

    ipcMain.handle("sf:notify", (event, payload) => {
        if (!isAuthorizedIpcSender(event)) return false;
        if (!Notification.isSupported()) return false;
        const title = String(payload?.title || "Software Factory v2").slice(0, 120);
        const body = String(payload?.body || "").slice(0, 260);
        const runId = typeof payload?.runId === "string" ? payload.runId : "";
        const n = new Notification({
            title,
            body,
            icon: loadAppIcon(),
        });
        n.on("click", () => {
            if (mainWindow && !mainWindow.isDestroyed()) {
                if (mainWindow.isMinimized()) mainWindow.restore();
                mainWindow.show();
                mainWindow.focus();
                if (runId) {
                    mainWindow.webContents.send("sf:navigate-run", runId);
                }
            }
        });
        n.show();
        return true;
    });

    app.whenReady().then(async () => {
        try {
            const url = await ensureBackendUrl();
            await createMainWindow(url);
        } catch (err) {
            console.error("Failed to start Software Factory v2 desktop app:", err);
            stopOwnedServer();
            app.exit(1);
        }
    });

    app.on("window-all-closed", () => {
        stopOwnedServer();
        app.quit();
    });

    app.on("before-quit", () => {
        stopOwnedServer();
    });
}
