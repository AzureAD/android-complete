// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { BarChart3, Cpu, FolderGit2, Home, Layers, RefreshCw, Search, Sparkles } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import type { NavSection } from "../types";
import type { UnifiedFeature } from "../utils/unified";

interface PaletteItem {
    id: string;
    group: string;
    title: string;
    subtitle: string;
    icon: typeof Search;
    onSelect: () => void;
}

export function CommandPalette({
    open,
    unifiedFeatures,
    onClose,
    onSelectNav,
    onSelectFeature,
    onRefresh,
    onOpenQa,
}: {
    open: boolean;
    unifiedFeatures: UnifiedFeature[];
    onClose: () => void;
    onSelectNav: (nav: NavSection) => void;
    onSelectFeature: (id: string) => void;
    onRefresh: () => void;
    onOpenQa: () => void;
}) {
    const [query, setQuery] = useState("");
    const [selectedIdx, setSelectedIdx] = useState(0);
    const inputRef = useRef<HTMLInputElement>(null);

    useEffect(() => {
        if (open) {
            setQuery("");
            setSelectedIdx(0);
            setTimeout(() => inputRef.current?.focus(), 20);
        }
    }, [open]);

    const items = useMemo<PaletteItem[]>(() => {
        const list: PaletteItem[] = [
            {
                id: "act:qa",
                group: "Actions",
                title: "Ask Copilot (Read-Only Q&A)",
                subtitle: "Open the Q&A drawer for the active feature or run",
                icon: Sparkles,
                onSelect: () => {
                    onClose();
                    onOpenQa();
                },
            },
            {
                id: "act:refresh",
                group: "Actions",
                title: "Force Refresh ADO & Workspace",
                subtitle: "Sync live ADO features, PBIs, and local runs",
                icon: RefreshCw,
                onSelect: () => {
                    onClose();
                    onRefresh();
                },
            },
            {
                id: "nav:home",
                group: "Views",
                title: "Home Overview",
                subtitle: "Active runs, ready PBIs, and open PRs needing attention",
                icon: Home,
                onSelect: () => {
                    onClose();
                    onSelectNav("home");
                },
            },
            {
                id: "nav:features",
                group: "Views",
                title: "All Features",
                subtitle: `${unifiedFeatures.length} unified ADO & local features`,
                icon: Layers,
                onSelect: () => {
                    onClose();
                    onSelectNav("features");
                },
            },
            {
                id: "nav:analytics",
                group: "Views",
                title: "Workspace Analytics",
                subtitle: "AI credit share, durations, and first-pass review rates",
                icon: BarChart3,
                onSelect: () => {
                    onClose();
                    onSelectNav("analytics");
                },
            },
            {
                id: "nav:worktrees",
                group: "Views",
                title: "Managed Worktrees",
                subtitle: "Inspect isolated .factory/worktrees directories",
                icon: FolderGit2,
                onSelect: () => {
                    onClose();
                    onSelectNav("worktrees");
                },
            },
        ];

        for (const f of unifiedFeatures) {
            list.push({
                id: `uf:${f.id}`,
                group: f.hasLocal ? "Local / Active" : "Team Features",
                title: f.featureId ? `AB#${f.featureId} · ${f.title}` : f.title,
                subtitle: `${f.statusLabel}${f.runs.length ? ` · ${f.runs.length} local run(s)` : ""}${
                    f.ado?.children.length ? ` · ${f.ado.children.length} PBIs` : ""
                }`,
                icon: f.hasLocal ? Cpu : Layers,
                onSelect: () => {
                    onClose();
                    onSelectFeature(f.id);
                },
            });
        }

        const q = query.trim().toLowerCase();
        if (!q) return list.slice(0, 18);
        return list
            .filter((it) => `${it.title} ${it.subtitle} ${it.group}`.toLowerCase().includes(q))
            .slice(0, 18);
    }, [unifiedFeatures, query, onClose, onOpenQa, onRefresh, onSelectFeature, onSelectNav]);

    useEffect(() => {
        setSelectedIdx((i) => Math.min(i, Math.max(0, items.length - 1)));
    }, [items.length]);

    if (!open) return null;

    return (
        <div
            className="fixed inset-0 z-50 flex items-start justify-center bg-black/55 pt-[11vh] backdrop-blur-sm"
            onMouseDown={(e) => {
                if (e.target === e.currentTarget) onClose();
            }}
        >
            <div className="sf-card w-[600px] max-w-[92vw] overflow-hidden rounded-2xl shadow-[0_24px_80px_rgba(0,0,0,0.6)]">
                <div className="flex items-center gap-3 border-b border-white/[0.08] px-4 py-3.5">
                    <Search className="h-4 w-4 text-indigo-300" />
                    <input
                        ref={inputRef}
                        type="text"
                        value={query}
                        onChange={(e) => setQuery(e.target.value)}
                        onKeyDown={(e) => {
                            if (e.key === "Escape") {
                                onClose();
                            } else if (e.key === "ArrowDown") {
                                e.preventDefault();
                                setSelectedIdx((i) => (items.length ? (i + 1) % items.length : 0));
                            } else if (e.key === "ArrowUp") {
                                e.preventDefault();
                                setSelectedIdx((i) => (items.length ? (i - 1 + items.length) % items.length : 0));
                            } else if (e.key === "Enter" && items[selectedIdx]) {
                                e.preventDefault();
                                items[selectedIdx].onSelect();
                            }
                        }}
                        placeholder="Jump to any feature, run, view, or command..."
                        className="flex-1 bg-transparent text-[14.5px] text-slate-100 placeholder:text-slate-400 focus:outline-none"
                    />
                    <kbd className="rounded border border-white/12 bg-black/25 px-1.5 py-0.5 font-mono text-[11px] text-slate-300">
                        Esc
                    </kbd>
                </div>

                <div className="max-h-[400px] overflow-y-auto p-2">
                    {items.length === 0 ? (
                        <div className="py-10 text-center text-sm text-slate-400">No matches found.</div>
                    ) : (
                        items.map((item, idx) => {
                            const Icon = item.icon;
                            const active = idx === selectedIdx;
                            return (
                                <button
                                    key={item.id}
                                    type="button"
                                    onMouseEnter={() => setSelectedIdx(idx)}
                                    onClick={item.onSelect}
                                    className={`flex w-full items-center gap-3 rounded-xl px-3.5 py-2.5 text-left transition cursor-pointer ${
                                        active ? "bg-indigo-500/20 text-white" : "text-slate-200 hover:bg-white/[0.04]"
                                    }`}
                                >
                                    <Icon className={`h-4 w-4 shrink-0 ${active ? "text-indigo-300" : "text-slate-400"}`} />
                                    <div className="min-w-0 flex-1">
                                        <div className="truncate text-[13.5px] font-medium">{item.title}</div>
                                        <div className="truncate text-xs text-slate-400">{item.subtitle}</div>
                                    </div>
                                    <span className="shrink-0 rounded bg-white/[0.06] px-2 py-0.5 text-[11px] text-slate-300">
                                        {item.group}
                                    </span>
                                </button>
                            );
                        })
                    )}
                </div>
            </div>
        </div>
    );
}
