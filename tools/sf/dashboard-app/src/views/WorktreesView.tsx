// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { Code2, FolderGit2, FolderOpen, GitBranch, Terminal } from "lucide-react";
import { openPathInVsCode, revealLocalPath } from "../api";
import type { ManagedWorktreeSummary } from "../types";
import { Badge, CopyButton, EmptyState } from "../components/Badges";

export function WorktreesView({
    worktreesDir,
    worktrees,
    onToast,
}: {
    worktreesDir: string;
    worktrees: ManagedWorktreeSummary[];
    onToast: (msg: string) => void;
}) {
    const cleanAllCmd = "node tools/sf/cli.ts clean-worktrees --force";
    const isDesktop = Boolean(window.sfDesktop?.isElectron);

    return (
        <div className="sf-fade-in mx-auto max-w-[1160px] space-y-6 p-6">
            <div className="flex flex-wrap items-end justify-between gap-4">
                <div>
                    <div className="text-xs font-semibold uppercase tracking-[0.08em] text-indigo-300">
                        Isolated Execution Sandboxes
                    </div>
                    <h1 className="mt-1 text-[26px] font-semibold tracking-[-0.02em] text-white">
                        Managed Git Worktrees
                    </h1>
                    <p className="mt-1 text-[13.5px] text-slate-300">
                        All automated coding and PR repair runs happen inside isolated git worktrees under{" "}
                        <code className="text-slate-200">{worktreesDir || ".factory/worktrees"}</code>, leaving primary checkouts untouched.
                    </p>
                </div>
                {worktrees.length > 0 && (
                    <CopyButton text={cleanAllCmd} label="Copy Clean-All CLI" onCopied={onToast} />
                )}
            </div>

            {worktrees.length === 0 ? (
                <EmptyState
                    icon={<FolderGit2 className="h-9 w-9" />}
                    title="No active worktrees"
                    description="Managed worktrees appear here automatically whenever sf-code or sf-watch runs on a repository."
                />
            ) : (
                <div className="grid grid-cols-1 gap-3.5 md:grid-cols-2">
                    {worktrees.map((wt) => (
                        <div key={wt.path} className="sf-card flex flex-col justify-between gap-3 rounded-xl p-4">
                            <div className="space-y-2">
                                <div className="flex items-center justify-between gap-2">
                                    <div className="flex items-center gap-2">
                                        <Badge tone="cyan">{wt.repo}</Badge>
                                        <span className="font-mono text-xs font-semibold text-slate-100">
                                            {wt.name}
                                        </span>
                                    </div>
                                    <Badge tone={wt.dirtyCount > 0 ? "amber" : "emerald"}>
                                        {wt.dirtyCount > 0 ? `${wt.dirtyCount} uncommitted` : "Clean"}
                                    </Badge>
                                </div>
                                <div className="flex items-center gap-1.5 text-xs text-slate-300">
                                    <GitBranch className="h-3.5 w-3.5 text-indigo-300" />
                                    <code className="truncate font-mono text-[11.5px]">{wt.branch}</code>
                                </div>
                                <div className="rounded-lg border border-white/[0.06] bg-[#080a0f] px-2.5 py-1.5 font-mono text-[11px] text-slate-400 break-all">
                                    {wt.path}
                                </div>
                            </div>
                            <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                                <div className="flex flex-wrap items-center gap-2">
                                    {isDesktop && (
                                        <>
                                            <button
                                                type="button"
                                                onClick={() => {
                                                    void openPathInVsCode(wt.path).then((ok) =>
                                                        onToast(ok ? "Opened worktree in VS Code" : "VS Code CLI (`code`) not found"),
                                                    );
                                                }}
                                                className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-400/35 bg-indigo-500/15 px-3 py-2 text-[13px] font-medium text-indigo-100 transition hover:bg-indigo-500/25 cursor-pointer"
                                            >
                                                <Code2 className="h-4 w-4" />
                                                <span>VS Code</span>
                                            </button>
                                            <button
                                                type="button"
                                                onClick={() => void revealLocalPath(wt.path)}
                                                className="inline-flex items-center gap-1.5 rounded-lg border border-white/12 bg-white/[0.05] px-3 py-2 text-[13px] font-medium text-slate-200 transition hover:bg-white/[0.1] cursor-pointer"
                                            >
                                                <FolderOpen className="h-4 w-4" />
                                                <span>Folder</span>
                                            </button>
                                        </>
                                    )}
                                    <CopyButton text={wt.path} label="Copy Path" onCopied={onToast} />
                                </div>
                                <CopyButton
                                    text={`node tools/sf/cli.ts clean-worktrees --repo ${wt.repo} --force`}
                                    label="Copy Cleanup"
                                    onCopied={onToast}
                                />
                            </div>
                        </div>
                    ))}
                </div>
            )}

            <div className="sf-card-subtle flex items-center gap-3 rounded-xl px-4 py-3 text-xs text-slate-400">
                <Terminal className="h-4 w-4 shrink-0 text-slate-500" />
                <span>
                    Tip: Dry-run cleanup anytime with <code className="text-slate-200">node tools/sf/cli.ts clean-worktrees</code>.
                </span>
            </div>
        </div>
    );
}
