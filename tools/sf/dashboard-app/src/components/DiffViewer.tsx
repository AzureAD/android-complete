// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { ChevronDown, ChevronRight, FileCode2 } from "lucide-react";
import { useMemo, useState } from "react";
import { parseUnifiedDiff } from "../utils/markdown";
import { EmptyState } from "./Badges";

export function DiffViewer({ patch }: { patch: string }) {
    const files = useMemo(() => parseUnifiedDiff(patch), [patch]);
    const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});

    if (files.length === 0) {
        return (
            <EmptyState
                icon={<FileCode2 className="h-8 w-8" />}
                title="No code diff captured yet"
                description="Once sf-code produces a diff-r*.patch artifact, per-file changes will render here."
            />
        );
    }

    const totalAdd = files.reduce((s, f) => s + f.additions, 0);
    const totalDel = files.reduce((s, f) => s + f.deletions, 0);

    const toggleFile = (p: string) => setCollapsed((prev) => ({ ...prev, [p]: !prev[p] }));
    const setAll = (val: boolean) => {
        const next: Record<string, boolean> = {};
        for (const f of files) next[f.path] = val;
        setCollapsed(next);
    };

    return (
        <div className="space-y-3.5">
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-white/[0.08] bg-white/[0.03] px-4 py-3 text-[13.5px]">
                <div className="flex items-center gap-3 tabular-nums">
                    <span className="font-medium text-slate-100">
                        {files.length} changed {files.length === 1 ? "file" : "files"}
                    </span>
                    <span className="font-mono text-emerald-400">+{totalAdd}</span>
                    <span className="font-mono text-rose-400">-{totalDel}</span>
                </div>
                <div className="flex items-center gap-2">
                    <button
                        type="button"
                        onClick={() => setAll(false)}
                        className="rounded-md px-2.5 py-1 text-xs font-medium text-slate-300 hover:bg-white/[0.06] hover:text-white cursor-pointer"
                    >
                        Expand all
                    </button>
                    <button
                        type="button"
                        onClick={() => setAll(true)}
                        className="rounded-md px-2.5 py-1 text-xs font-medium text-slate-300 hover:bg-white/[0.06] hover:text-white cursor-pointer"
                    >
                        Collapse all
                    </button>
                </div>
            </div>

            {files.map((file) => {
                const isCollapsed = Boolean(collapsed[file.path]);
                return (
                    <div
                        key={file.path}
                        className="overflow-hidden rounded-xl border border-white/[0.09] bg-[#0b0e16]"
                    >
                        <button
                            type="button"
                            onClick={() => toggleFile(file.path)}
                            className="flex w-full items-center justify-between gap-3 border-b border-white/[0.07] bg-white/[0.035] px-4 py-3 text-left transition hover:bg-white/[0.06] cursor-pointer"
                        >
                            <span className="flex min-w-0 items-center gap-2.5">
                                {isCollapsed ? (
                                    <ChevronRight className="h-4 w-4 shrink-0 text-slate-400" />
                                ) : (
                                    <ChevronDown className="h-4 w-4 shrink-0 text-slate-400" />
                                )}
                                <FileCode2 className="h-4 w-4 shrink-0 text-indigo-300" />
                                <span className="truncate font-mono text-[13px] font-medium text-slate-100">
                                    {file.path}
                                </span>
                            </span>
                            <span className="flex shrink-0 items-center gap-2.5 font-mono text-xs tabular-nums">
                                <span className="text-emerald-400">+{file.additions}</span>
                                <span className="text-rose-400">-{file.deletions}</span>
                            </span>
                        </button>

                        {!isCollapsed && (
                            <div className="overflow-x-auto font-mono text-[13px] leading-[1.68]">
                                {file.lines.map((line, idx) => {
                                    if (line.kind === "meta") return null;
                                    const rowCls =
                                        line.kind === "add"
                                            ? "bg-emerald-500/[0.11] text-emerald-100"
                                            : line.kind === "del"
                                              ? "bg-rose-500/[0.12] text-rose-100"
                                              : line.kind === "hunk"
                                                ? "bg-indigo-500/[0.13] text-indigo-200 border-y border-indigo-400/20"
                                                : "text-slate-200";
                                    return (
                                        <div key={idx} className={`flex whitespace-pre ${rowCls}`}>
                                            <span className="w-12 shrink-0 select-none border-r border-white/[0.06] pr-2.5 text-right text-xs text-slate-500 tabular-nums">
                                                {line.oldNum ?? ""}
                                            </span>
                                            <span className="w-12 shrink-0 select-none border-r border-white/[0.06] pr-2.5 text-right text-xs text-slate-500 tabular-nums">
                                                {line.newNum ?? ""}
                                            </span>
                                            <span className="flex-1 px-3.5">{line.text}</span>
                                        </div>
                                    );
                                })}
                            </div>
                        )}
                    </div>
                );
            })}
        </div>
    );
}
