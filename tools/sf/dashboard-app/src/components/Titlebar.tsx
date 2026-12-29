// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { Moon, PanelLeftClose, PanelLeftOpen, RefreshCw, Search, Sparkles, Sun } from "lucide-react";
import type { ThemeMode } from "../types";

interface TitlebarProps {
    sseConnected: boolean;
    featuresRefreshing: boolean;
    sidebarOpen: boolean;
    theme: ThemeMode;
    qaOpen: boolean;
    qaCount: number;
    onToggleSidebar: () => void;
    onToggleTheme: () => void;
    onOpenPalette: () => void;
    onRefresh: () => void;
    onToggleQa: () => void;
}

export function Titlebar({
    sseConnected,
    featuresRefreshing,
    sidebarOpen,
    theme,
    qaOpen,
    qaCount,
    onToggleSidebar,
    onToggleTheme,
    onOpenPalette,
    onRefresh,
    onToggleQa,
}: TitlebarProps) {
    const isElectron = Boolean(window.sfDesktop?.isElectron);
    const isMac = window.sfDesktop?.platform === "darwin";

    return (
        <header
            className={`app-drag sf-frame relative z-30 flex h-[48px] shrink-0 items-center justify-between border-b border-white/[0.08] backdrop-blur-md ${
                isElectron && isMac ? "pl-[82px] pr-4" : isElectron ? "pl-3 pr-[148px]" : "px-3.5"
            }`}
        >
            {/* Left: Sidebar Focus Toggle + Brand + Live Status */}
            <div className="flex min-w-0 items-center gap-2.5">
                <button
                    type="button"
                    onClick={onToggleSidebar}
                    title={sidebarOpen ? "Focus mode: hide sidebar ([)" : "Show sidebar ([)"}
                    className="app-no-drag inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-slate-400 transition hover:bg-white/[0.07] hover:text-white cursor-pointer"
                >
                    {sidebarOpen ? (
                        <PanelLeftClose className="h-[18px] w-[18px]" />
                    ) : (
                        <PanelLeftOpen className="h-[18px] w-[18px]" />
                    )}
                </button>

                <img src="/icon.svg" alt="" className="h-6 w-6 shrink-0 rounded-md" />

                <div className="flex items-baseline gap-2 truncate">
                    <span className="text-[14.5px] font-semibold tracking-[-0.015em] text-slate-100">
                        Software Factory
                    </span>
                    <span className="rounded bg-indigo-500/15 px-1.5 py-0.5 font-mono text-[11px] font-semibold text-indigo-300 border border-indigo-400/20">
                        v2
                    </span>
                </div>

                <div
                    className="hidden sm:inline-flex items-center gap-2 rounded-full border border-white/[0.08] bg-white/[0.035] px-2.5 py-0.5 text-xs font-medium text-slate-300"
                    title={sseConnected ? "Live SSE connection active" : "Reconnecting to local backend"}
                >
                    <span
                        className={`h-2 w-2 rounded-full ${
                            featuresRefreshing
                                ? "animate-pulse bg-sky-400"
                                : sseConnected
                                  ? "bg-emerald-400"
                                  : "bg-amber-400"
                        }`}
                    />
                    <span>{featuresRefreshing ? "Syncing" : sseConnected ? "Live" : "Offline"}</span>
                </div>
            </div>

            {/* Center Spotlight Search */}
            <button
                type="button"
                onClick={onOpenPalette}
                className="app-no-drag group mx-4 flex h-[34px] w-full max-w-[420px] items-center justify-between gap-2.5 rounded-lg border border-white/[0.09] bg-white/[0.04] px-3 text-[13px] text-slate-300 transition hover:border-indigo-400/40 hover:bg-white/[0.07] hover:text-white cursor-pointer"
            >
                <span className="flex items-center gap-2 truncate">
                    <Search className="h-4 w-4 shrink-0 text-slate-400 group-hover:text-indigo-300" />
                    <span className="truncate">Search features, runs, AB# IDs...</span>
                </span>
                <kbd className="hidden md:inline-flex shrink-0 items-center rounded border border-white/12 bg-black/25 px-1.5 py-0.5 font-mono text-[11px] text-slate-300">
                    Ctrl K
                </kbd>
            </button>

            {/* Right Controls */}
            <div className="app-no-drag flex shrink-0 items-center gap-1.5">
                <button
                    type="button"
                    onClick={onToggleTheme}
                    title={theme === "dark" ? "Switch to Soft Light theme" : "Switch to Dark Slate theme"}
                    className="inline-flex h-[34px] w-[34px] items-center justify-center rounded-lg border border-white/[0.08] bg-white/[0.035] text-slate-300 transition hover:border-white/20 hover:bg-white/[0.08] hover:text-white cursor-pointer"
                >
                    {theme === "dark" ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
                </button>

                <button
                    type="button"
                    onClick={onRefresh}
                    title="Force refresh live ADO & workspace state"
                    className="inline-flex h-[34px] items-center gap-1.5 rounded-lg border border-white/[0.08] bg-white/[0.035] px-3 text-[13px] font-medium text-slate-200 transition hover:border-white/20 hover:bg-white/[0.08] hover:text-white cursor-pointer"
                >
                    <RefreshCw className={`h-4 w-4 ${featuresRefreshing ? "animate-spin text-sky-400" : "text-slate-300"}`} />
                    <span className="hidden lg:inline">Refresh</span>
                </button>

                <button
                    type="button"
                    onClick={onToggleQa}
                    title="Toggle Ask Copilot read-only Q&A"
                    className={`inline-flex h-[34px] items-center gap-2 rounded-lg border px-3.5 text-[13px] font-medium transition cursor-pointer ${
                        qaOpen
                            ? "border-indigo-400/60 bg-indigo-500/24 text-white"
                            : "border-indigo-400/35 bg-indigo-500/14 text-indigo-100 hover:border-indigo-400/55 hover:bg-indigo-500/22"
                    }`}
                >
                    <Sparkles className="h-4 w-4 text-indigo-300" />
                    <span>Ask Copilot</span>
                    {qaCount > 0 && (
                        <span className="rounded-full bg-indigo-400/28 px-1.5 py-0.5 font-mono text-[11px] text-indigo-50 tabular-nums">
                            {qaCount}
                        </span>
                    )}
                </button>
            </div>
        </header>
    );
}
