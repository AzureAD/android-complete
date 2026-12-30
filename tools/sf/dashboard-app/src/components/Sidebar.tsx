// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { BarChart3, FolderGit2, Home, Layers, Plus, Search, X } from "lucide-react";
import { useState, type FormEvent } from "react";
import type { FeatureFilter, NavSection } from "../types";
import { formatCredits, plural, RETIRE_STAGE_META, STAGE_ORDER } from "../utils/format";
import type { UnifiedFeature } from "../utils/unified";
import { StatusDot } from "./Badges";

interface SidebarProps {
    width: number;
    nav: NavSection;
    onSelectNav: (nav: NavSection) => void;
    unifiedFeatures: UnifiedFeature[];
    featureFilter: FeatureFilter;
    onSelectFilter: (filter: FeatureFilter) => void;
    featuresRefreshing: boolean;
    totalRuns: number;
    worktreesCount: number;
    selectedFeatureKey: string | null;
    onSelectUnifiedFeature: (id: string) => void;
    onPinFeature: (id: number) => Promise<void>;
    pinningFeature: boolean;
}

export function Sidebar({
    width,
    nav,
    onSelectNav,
    unifiedFeatures,
    featureFilter,
    onSelectFilter,
    featuresRefreshing,
    totalRuns,
    worktreesCount,
    selectedFeatureKey,
    onSelectUnifiedFeature,
    onPinFeature,
    pinningFeature,
}: SidebarProps) {
    const [searchText, setSearchText] = useState("");
    const [pinInput, setPinInput] = useState("");

    const q = searchText.trim().toLowerCase();

    const filterCounts: Record<FeatureFilter, number> = {
        mine: unifiedFeatures.filter((f) => !f.isComplete && f.isMine).length,
        team: unifiedFeatures.filter((f) => !f.isComplete).length,
        local: unifiedFeatures.filter((f) => f.hasLocal).length,
        done: unifiedFeatures.filter((f) => f.isComplete).length,
    };

    const visibleFeatures = unifiedFeatures.filter((f) => {
        if (featureFilter === "mine" && (f.isComplete || !f.isMine)) return false;
        if (featureFilter === "team" && f.isComplete) return false;
        if (featureFilter === "local" && !f.hasLocal) return false;
        if (featureFilter === "done" && !f.isComplete) return false;
        if (!q) return true;
        return `${f.title} ${f.featureId ? `ab#${f.featureId}` : "local"} ${f.statusLabel} ${f.repos.join(" ")} ${f.ado?.areaPath || ""}`
            .toLowerCase()
            .includes(q);
    });

    const handlePinSubmit = (e: FormEvent) => {
        e.preventDefault();
        const cleaned = pinInput.replace(/[^0-9]/g, "");
        const id = Number(cleaned);
        if (!Number.isSafeInteger(id) || id <= 0) return;
        setPinInput("");
        void onPinFeature(id);
    };

    const navItems: Array<{ id: NavSection; label: string; count?: number; icon: typeof Home }> = [
        { id: "home", label: "Home", icon: Home },
        { id: "features", label: "Features", count: filterCounts.mine || filterCounts.team, icon: Layers },
        { id: "analytics", label: "Analytics", count: totalRuns, icon: BarChart3 },
        { id: "worktrees", label: "Worktrees", count: worktreesCount, icon: FolderGit2 },
    ];

    const filterTabs: Array<{ id: FeatureFilter; label: string; title: string }> = [
        { id: "mine", label: "Mine", title: "Features assigned to you, with your PRs, pinned, or run locally" },
        { id: "team", label: "Team", title: "All active Software Factory features across the team" },
        { id: "local", label: "Local", title: "Features with local v2 workflow runs & transcripts on this machine" },
        { id: "done", label: "Done", title: "Completed features" },
    ];

    return (
        <aside
            style={{ width: `${width}px` }}
            className="sf-rail flex shrink-0 flex-col border-r"
        >
            {/* Primary Navigation */}
            <nav className="flex flex-col gap-0.5 p-2.5">
                {navItems.map((item) => {
                    const Icon = item.icon;
                    const active = nav === item.id;
                    return (
                        <button
                            key={item.id}
                            type="button"
                            onClick={() => onSelectNav(item.id)}
                            className={`group relative flex items-center justify-between rounded-lg px-3 py-2 text-[14px] font-medium transition cursor-pointer ${
                                active
                                    ? "bg-indigo-500/[0.14] text-white"
                                    : "text-slate-300 hover:bg-white/[0.05] hover:text-white"
                            }`}
                        >
                            {active && (
                                <span className="absolute left-0 top-2 bottom-2 w-[3px] rounded-r bg-indigo-400" />
                            )}
                            <span className="flex items-center gap-3">
                                <Icon
                                    className={`h-[18px] w-[18px] ${
                                        active ? "text-indigo-300" : "text-slate-400 group-hover:text-slate-200"
                                    }`}
                                />
                                <span>{item.label}</span>
                            </span>
                            {item.count !== undefined && (
                                <span
                                    className={`rounded-md px-2 py-0.5 font-mono text-xs tabular-nums ${
                                        active
                                            ? "bg-indigo-400/22 text-indigo-100"
                                            : "bg-white/[0.06] text-slate-400"
                                    }`}
                                >
                                    {item.count}
                                </span>
                            )}
                        </button>
                    );
                })}
            </nav>

            {/* Filter Chips + Search + Pin */}
            <div className="flex flex-col gap-2 border-y border-white/[0.07] px-3 py-2.5">
                {/* Unified Filter Pills */}
                <div className="grid grid-cols-4 gap-1 rounded-lg bg-black/20 p-1">
                    {filterTabs.map((t) => {
                        const active = featureFilter === t.id;
                        return (
                            <button
                                key={t.id}
                                type="button"
                                title={t.title}
                                onClick={() => onSelectFilter(t.id)}
                                className={`rounded-md px-1.5 py-1 text-center text-xs font-medium transition cursor-pointer ${
                                    active
                                        ? "bg-indigo-500/25 text-white shadow-xs"
                                        : "text-slate-400 hover:text-slate-200"
                                }`}
                            >
                                {t.label}
                            </button>
                        );
                    })}
                </div>

                {/* Search Input */}
                <div className="relative flex items-center">
                    <Search className="pointer-events-none absolute left-3 h-4 w-4 text-slate-400" />
                    <input
                        type="text"
                        value={searchText}
                        onChange={(e) => setSearchText(e.target.value)}
                        placeholder="Filter features..."
                        className="sf-input h-9 w-full rounded-lg pl-9 pr-8 text-[13px] placeholder:text-slate-400 focus:border-indigo-400/55 focus:outline-none"
                    />
                    {searchText && (
                        <button
                            type="button"
                            onClick={() => setSearchText("")}
                            className="absolute right-2.5 text-slate-400 hover:text-slate-200 cursor-pointer"
                            aria-label="Clear filter"
                        >
                            <X className="h-4 w-4" />
                        </button>
                    )}
                </div>

                {/* Pin ADO Feature # */}
                <form onSubmit={handlePinSubmit} className="flex items-center gap-1.5">
                    <input
                        type="text"
                        value={pinInput}
                        onChange={(e) => setPinInput(e.target.value)}
                        placeholder="Pin ADO Feature # (e.g. 3755243)"
                        className="sf-input h-8 min-w-0 flex-1 rounded-lg px-2.5 font-mono text-xs placeholder:font-sans placeholder:text-slate-400 focus:border-indigo-400/55 focus:outline-none"
                    />
                    <button
                        type="submit"
                        disabled={pinningFeature || !pinInput.trim()}
                        className="inline-flex h-8 shrink-0 items-center gap-1 rounded-lg border border-white/12 bg-white/[0.05] px-2.5 text-xs font-medium text-slate-200 transition hover:border-indigo-400/45 hover:bg-indigo-500/18 hover:text-white disabled:opacity-40 cursor-pointer"
                    >
                        <Plus className="h-3.5 w-3.5" />
                        <span>Pin</span>
                    </button>
                </form>
            </div>

            {/* Section Header */}
            <div className="flex items-center justify-between px-4 pt-2.5 pb-1.5">
                <span className="text-[11px] font-semibold uppercase tracking-[0.08em] text-slate-400">
                    Features ({visibleFeatures.length})
                </span>
                {featuresRefreshing && <span className="text-xs text-sky-400">syncing...</span>}
            </div>

            {/* Unified Scrollable Feature List */}
            <div className="flex-1 space-y-1 overflow-y-auto px-2.5 pb-4">
                {visibleFeatures.length === 0 ? (
                    <div className="px-3 py-8 text-center text-[13px] text-slate-400">
                        {featuresRefreshing
                            ? "Syncing ADO features..."
                            : featureFilter === "mine"
                              ? "No features matched Mine yet. Switch to Team or pin an ADO Feature #."
                              : "No features match this filter. Try Team or pin an ADO Feature #."}
                    </div>
                ) : (
                    visibleFeatures.map((f) => {
                        const selected = nav === "features" && f.id === selectedFeatureKey;
                        const cr = formatCredits(f.totalCredits, "");
                        return (
                            <button
                                key={f.id}
                                type="button"
                                onClick={() => onSelectUnifiedFeature(f.id)}
                                className={`group relative flex w-full flex-col gap-1.5 rounded-xl border px-3 py-2.5 text-left transition cursor-pointer ${
                                    selected
                                        ? "border-indigo-400/40 bg-indigo-500/[0.14] text-white"
                                        : "border-transparent bg-transparent text-slate-200 hover:border-white/[0.08] hover:bg-white/[0.04]"
                                }`}
                            >
                                <div className="flex min-w-0 items-start gap-2.5">
                                    <span className="mt-1.5">
                                        <StatusDot
                                            tone={f.statusTone}
                                            pulse={f.activeRunStatus === "running"}
                                        />
                                    </span>
                                    <span className="min-w-0 flex-1 line-clamp-2 [overflow-wrap:anywhere] text-[13.5px] font-medium leading-snug">
                                        {f.title}
                                    </span>
                                </div>

                                {f.hasLocal && (
                                    <div className="flex flex-wrap items-center gap-1 pl-4">
                                        {[...STAGE_ORDER, RETIRE_STAGE_META].map((s) => {
                                            const stageRuns = f.stages[s.wf] || [];
                                            const latest = stageRuns[0];
                                            if (!latest) return null;
                                            const pillCls =
                                                latest.status === "completed"
                                                    ? "border-emerald-400/30 bg-emerald-500/14 text-emerald-200"
                                                    : latest.status === "running"
                                                      ? "border-sky-400/40 bg-sky-500/16 text-sky-200"
                                                      : latest.status === "failed"
                                                        ? "border-rose-400/40 bg-rose-500/16 text-rose-200"
                                                        : "border-amber-400/35 bg-amber-500/14 text-amber-200";
                                            return (
                                                <span
                                                    key={s.wf}
                                                    className={`rounded border px-1.5 py-px text-[10.5px] font-medium leading-tight ${pillCls}`}
                                                >
                                                    {s.short}
                                                    {stageRuns.length > 1 ? ` ×${stageRuns.length}` : ""}
                                                </span>
                                            );
                                        })}
                                    </div>
                                )}

                                <div className="flex flex-wrap items-center gap-1.5 pl-4 text-xs text-slate-400 tabular-nums">
                                    {f.featureId ? (
                                        <span className="font-mono text-indigo-300">AB#{f.featureId}</span>
                                    ) : (
                                        <span className="rounded bg-violet-500/15 px-1.5 py-px text-[10.5px] font-medium text-violet-300">
                                            Local
                                        </span>
                                    )}
                                    <span>·</span>
                                    <span className="truncate">{f.statusLabel}</span>
                                    {f.ado && f.ado.children.length > 0 && (
                                        <>
                                            <span>·</span>
                                            <span className="shrink-0">{plural(f.ado.children.length, "PBI")}</span>
                                        </>
                                    )}
                                    {cr && (
                                        <>
                                            <span>·</span>
                                            <span className="shrink-0 font-mono text-indigo-300/90">{cr}</span>
                                        </>
                                    )}
                                </div>
                            </button>
                        );
                    })
                )}
            </div>
        </aside>
    );
}
