// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("sfDesktop", {
    isElectron: true,
    platform: process.platform,
    openExternal: (url) => ipcRenderer.invoke("sf:open-external", String(url || "")),
    revealPath: (targetPath) => ipcRenderer.invoke("sf:reveal-path", String(targetPath || "")),
    openInVsCode: (targetPath) => ipcRenderer.invoke("sf:open-in-vscode", String(targetPath || "")),
    setTheme: (theme) => ipcRenderer.invoke("sf:set-theme", theme === "light" ? "light" : "dark"),
    notify: (payload) => ipcRenderer.invoke("sf:notify", payload),
    onNavigateRun: (cb) => {
        const handler = (_event, runId) => cb(String(runId || ""));
        ipcRenderer.on("sf:navigate-run", handler);
        return () => ipcRenderer.removeListener("sf:navigate-run", handler);
    },
});
