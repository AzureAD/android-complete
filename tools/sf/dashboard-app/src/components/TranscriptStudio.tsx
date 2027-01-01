// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import {
    Bot,
    Brain,
    CheckCircle2,
    ChevronDown,
    ChevronRight,
    FileText,
    Loader2,
    Search,
    Terminal,
    Wrench,
    XCircle,
} from "lucide-react";
import { useMemo, useState } from "react";
import type { RunTranscriptResponse, TranscriptItem } from "../types";
import {
    formatCredits,
    formatDuration,
    formatTokens,
    plural,
    prettyAgentRole,
    shortWorkspacePath,
    toolTone,
} from "../utils/format";
import { Badge, EmptyState, StatusDot, statusToTone } from "./Badges";
import { MarkdownView } from "./MarkdownView";

type FilterMode = "all" | "conversation" | "reasoning" | "tools";

function StructuredDeliverable({ content }: { content: string }) {
    const [showRaw, setShowRaw] = useState(false);
    const trimmed = content.trim();

    const parsedObj = useMemo(() => {
        if (!trimmed.startsWith("{") && !trimmed.startsWith("[")) return null;
        try {
            const p = JSON.parse(trimmed) as unknown;
            if (p && typeof p === "object" && !Array.isArray(p)) {
                return p as Record<string, unknown>;
            }
        } catch {
            return null;
        }
        return null;
    }, [trimmed]);

    if (!parsedObj) {
        return <MarkdownView markdown={trimmed} />;
    }

    const entries = Object.entries(parsedObj).slice(0, 10);
    return (
        <div className="space-y-2.5">
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                {entries.map(([k, v]) => {
                    const display =
                        typeof v === "string"
                            ? v.slice(0, 260)
                            : Array.isArray(v)
                              ? `${v.length} item${v.length === 1 ? "" : "s"}`
                              : typeof v === "object" && v
                                ? Object.keys(v).join(", ")
                                : String(v);
                    return (
                        <div
                            key={k}
                            className="rounded-lg border border-white/[0.06] bg-black/25 px-3 py-2"
                        >
                            <div className="font-mono text-[10.5px] uppercase tracking-wider text-indigo-300/85">
                                {k}
                            </div>
                            <div className="mt-0.5 text-xs text-slate-200 break-words">{display}</div>
                        </div>
                    );
                })}
            </div>
            <button
                type="button"
                onClick={() => setShowRaw((s) => !s)}
                className="inline-flex items-center gap-1.5 rounded-md border border-white/10 bg-white/[0.03] px-2.5 py-1 font-mono text-[11px] text-slate-400 hover:bg-white/[0.06] hover:text-slate-200 cursor-pointer"
            >
                {showRaw ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
                <span>{showRaw ? "Hide Raw JSON" : "Inspect Raw Structured JSON"}</span>
            </button>
            {showRaw && (
                <pre className="max-h-96 overflow-auto rounded-lg border border-white/10 bg-[#080a0f] p-3 font-mono text-[11.5px] leading-relaxed text-slate-300">
                    {JSON.stringify(parsedObj, null, 2)}
                </pre>
            )}
        </div>
    );
}

function TranscriptEntryCard({ item }: { item: TranscriptItem }) {
    const [open, setOpen] = useState(item.kind === "prompt" || item.kind === "assistant");
    const [showAttached, setShowAttached] = useState(false);

    const ts = item.timestamp ? item.timestamp.slice(11, 19) : "";
    const tokenLine = item.tokens
        ? `${formatTokens(item.tokens.input + item.tokens.reasoning + item.tokens.output)} tok${
              item.tokens.durationMs ? ` · ${formatDuration(item.tokens.durationMs)}` : ""
          }`
        : "";

    if (item.kind === "tool_call") {
        const tone = toolTone(item.toolName);
        const failed = item.toolStatus === "failed";
        return (
            <div className="shrink-0 overflow-hidden rounded-xl border border-white/[0.08] bg-[#0d111a]">
                <button
                    type="button"
                    onClick={() => setOpen((v) => !v)}
                    className="flex w-full items-center gap-2.5 px-3.5 py-2.5 text-left text-[13px] transition hover:bg-white/[0.04] cursor-pointer"
                >
                    {open ? (
                        <ChevronDown className="h-4 w-4 shrink-0 text-slate-400" />
                    ) : (
                        <ChevronRight className="h-4 w-4 shrink-0 text-slate-400" />
                    )}
                    <Badge tone={tone} className="font-mono text-xs">
                        {item.toolName || "tool"}
                    </Badge>
                    <span className="min-w-0 flex-1 truncate font-mono text-[13px] text-slate-200">
                        {shortWorkspacePath(item.toolTarget || item.title)}
                    </span>
                    <span className="flex shrink-0 items-center gap-2 font-mono text-xs text-slate-400 tabular-nums">
                        {failed ? (
                            <XCircle className="h-4 w-4 text-rose-400" />
                        ) : (
                            <CheckCircle2 className="h-4 w-4 text-emerald-400/85" />
                        )}
                        {ts}
                    </span>
                </button>
                {open && (
                    <div className="space-y-2.5 border-t border-white/[0.07] bg-[#080a0f] px-4 py-3">
                        {item.content && (
                            <pre className="max-h-60 overflow-auto font-mono text-[13px] leading-relaxed text-slate-200 whitespace-pre-wrap">
                                {item.content}
                            </pre>
                        )}
                        {item.toolOutput && (
                            <div className="border-t border-white/[0.07] pt-2.5">
                                <div className="mb-1 text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                                    Output
                                </div>
                                <pre className="max-h-72 overflow-auto font-mono text-[12.5px] leading-relaxed text-slate-300 whitespace-pre-wrap">
                                    {item.toolOutput}
                                </pre>
                            </div>
                        )}
                    </div>
                )}
            </div>
        );
    }

    if (item.kind === "thought") {
        return (
            <div className="shrink-0 overflow-hidden rounded-xl border border-indigo-400/25 bg-indigo-500/[0.07]">
                <button
                    type="button"
                    onClick={() => setOpen((v) => !v)}
                    className="flex w-full items-center justify-between gap-2 px-4 py-3 text-left transition hover:bg-indigo-500/[0.1] cursor-pointer"
                >
                    <span className="flex min-w-0 items-center gap-2 text-[13.5px] font-medium text-indigo-100">
                        {open ? <ChevronDown className="h-4 w-4 shrink-0" /> : <ChevronRight className="h-4 w-4 shrink-0" />}
                        <Brain className="h-4 w-4 shrink-0 text-indigo-300" />
                        <span className="truncate">{item.title}</span>
                    </span>
                    <span className="shrink-0 font-mono text-xs text-slate-400 tabular-nums">
                        {tokenLine ? `${tokenLine} · ` : ""}
                        {ts}
                    </span>
                </button>
                {open && (
                    <div className="sf-card-subtle border-t border-indigo-400/20 px-4 py-3.5">
                        <MarkdownView markdown={item.content} className="text-[14px]" />
                    </div>
                )}
            </div>
        );
    }

    if (item.kind === "prompt") {
        return (
            <div className="shrink-0 rounded-xl border border-sky-400/25 bg-sky-500/[0.06] p-4">
                <div className="mb-2.5 flex items-center justify-between gap-2">
                    <span className="flex items-center gap-2 text-[13.5px] font-semibold text-sky-100">
                        <FileText className="h-4 w-4 text-sky-300" />
                        {item.title}
                    </span>
                    <span className="font-mono text-xs text-slate-400 tabular-nums">{ts}</span>
                </div>
                <div className="text-[14px] leading-relaxed text-slate-100 whitespace-pre-wrap">
                    {item.content}
                </div>
                {item.attachedDataPreview && (
                    <div className="mt-3 border-t border-white/[0.07] pt-2.5">
                        <button
                            type="button"
                            onClick={() => setShowAttached((v) => !v)}
                            className="inline-flex items-center gap-1.5 text-xs font-medium text-sky-300 hover:text-sky-200 cursor-pointer"
                        >
                            {showAttached ? <ChevronDown className="h-4 w-4" /> : <ChevronRight className="h-4 w-4" />}
                            <span>{showAttached ? "Hide attached context" : "Show attached context"}</span>
                        </button>
                        {showAttached && (
                            <pre className="mt-2 max-h-72 overflow-auto rounded-lg bg-[#080a0f] p-3.5 font-mono text-[12.5px] text-slate-300 whitespace-pre-wrap">
                                {item.attachedDataPreview}
                            </pre>
                        )}
                    </div>
                )}
            </div>
        );
    }

    // Assistant / Deliverable or Lifecycle
    return (
        <div className="sf-card shrink-0 rounded-xl p-4">
            <div className="mb-3 flex items-center justify-between gap-2">
                <span className="flex items-center gap-2 text-[13.5px] font-semibold text-emerald-200">
                    <Bot className="h-4 w-4 text-emerald-400" />
                    {item.title}
                </span>
                <span className="font-mono text-xs text-slate-400 tabular-nums">
                    {tokenLine ? `${tokenLine} · ` : ""}
                    {ts}
                </span>
            </div>
            <StructuredDeliverable content={item.content} />
        </div>
    );
}

export function TranscriptStudio({
    data,
    loading,
    onSelectAgent,
}: {
    data: RunTranscriptResponse | null;
    loading: boolean;
    onSelectAgent: (agentId: string) => void;
}) {
    const [filter, setFilter] = useState<FilterMode>("all");
    const [search, setSearch] = useState("");

    if (loading && !data) {
        return (
            <div className="sf-card-subtle flex items-center justify-center gap-2.5 rounded-xl py-16 text-xs text-slate-400">
                <Loader2 className="h-4 w-4 animate-spin text-indigo-400" />
                <span>Loading specialist subagent transcripts from session store...</span>
            </div>
        );
    }

    if (!data || !data.available || data.agents.length === 0) {
        return (
            <EmptyState
                icon={<Terminal className="h-8 w-8" />}
                title="No subagent transcripts available for this run"
                description="Transcripts are read directly from Copilot's local ~/.copilot/session-state/<session>/session.db and events.jsonl for Dynamic Workflow runs executed on this machine."
            />
        );
    }

    const selectedId = data.selectedAgentId || data.agents[0].agentId;
    const activeAgent = data.agents.find((a) => a.agentId === selectedId) || data.agents[0];
    const items = data.transcript || [];
    const q = search.trim().toLowerCase();

    const filtered = items.filter((item) => {
        if (filter === "conversation" && (item.kind === "tool_call" || item.kind === "thought")) return false;
        if (filter === "reasoning" && item.kind !== "thought") return false;
        if (filter === "tools" && item.kind !== "tool_call") return false;
        if (!q) return true;
        return `${item.title} ${item.toolName || ""} ${item.toolTarget || ""} ${item.content} ${item.toolOutput || ""}`
            .toLowerCase()
            .includes(q);
    });

    const counts: Record<FilterMode, number> = {
        all: items.length,
        conversation: items.filter((i) => i.kind !== "tool_call" && i.kind !== "thought").length,
        reasoning: items.filter((i) => i.kind === "thought").length,
        tools: items.filter((i) => i.kind === "tool_call").length,
    };

    return (
        <div className="grid grid-cols-1 gap-4 lg:grid-cols-[305px_minmax(0,1fr)]">
            {/* Specialist Roster */}
            <div className="sf-card-subtle flex max-h-[720px] flex-col overflow-hidden rounded-xl">
                <div className="flex items-center justify-between border-b border-white/[0.07] px-4 py-3">
                    <span className="text-xs font-semibold uppercase tracking-[0.07em] text-slate-300">
                        Specialists ({data.agents.length})
                    </span>
                    <span className="font-mono text-xs font-semibold text-indigo-300 tabular-nums">
                        {formatCredits(data.totalCredits, "0 cr")}
                    </span>
                </div>
                <div className="flex-1 space-y-2 overflow-y-auto p-2.5">
                    {data.agents.map((ag, idx) => {
                        const role = prettyAgentRole(ag.label, ag.agentType);
                        const active = ag.agentId === selectedId;
                        return (
                            <button
                                key={ag.agentId}
                                type="button"
                                onClick={() => onSelectAgent(ag.agentId)}
                                className={`flex w-full flex-col gap-2 rounded-xl border p-3 text-left transition cursor-pointer ${
                                    active
                                        ? "border-indigo-400/50 bg-indigo-500/[0.16]"
                                        : "border-transparent bg-white/[0.025] hover:border-white/[0.09] hover:bg-white/[0.05]"
                                }`}
                            >
                                <div className="flex items-center gap-2">
                                    <span className="font-mono text-xs text-slate-400 tabular-nums">
                                        {String(idx + 1).padStart(2, "0")}
                                    </span>
                                    <StatusDot tone={statusToTone(ag.status)} pulse={ag.status === "running"} />
                                    <span className="truncate text-[13.5px] font-semibold text-slate-50">
                                        {role.name}
                                    </span>
                                </div>
                                <div className="flex flex-wrap items-center gap-2 text-xs text-slate-300 tabular-nums">
                                    <Badge tone={role.tone} className="text-[11px] py-0">
                                        {ag.model || role.badge}
                                    </Badge>
                                    <span>{formatDuration(ag.activeMs)}</span>
                                    {ag.credits > 0 && (
                                        <span className="font-mono text-indigo-300">{formatCredits(ag.credits)}</span>
                                    )}
                                </div>
                                <div className="flex items-center gap-3 text-xs text-slate-400 tabular-nums">
                                    <span className="inline-flex items-center gap-1">
                                        <Wrench className="h-3.5 w-3.5" />
                                        {plural(ag.toolCallCount, "tool")}
                                    </span>
                                    <span className="inline-flex items-center gap-1">
                                        <Brain className="h-3.5 w-3.5" />
                                        {plural(ag.thoughtCount, "thought")}
                                    </span>
                                    {ag.totalTokens > 0 && <span>{formatTokens(ag.totalTokens)} tok</span>}
                                </div>
                            </button>
                        );
                    })}
                </div>
            </div>

            {/* Execution Stream */}
            <div className="sf-card-subtle flex max-h-[720px] flex-col overflow-hidden rounded-xl">
                {/* Stream Header + Filters */}
                <div className="flex flex-wrap items-center justify-between gap-2.5 border-b border-white/[0.07] bg-white/[0.025] px-4 py-3">
                    <div className="flex flex-wrap items-center gap-1.5">
                        {(
                            [
                                ["all", "All"],
                                ["conversation", "Conversation"],
                                ["reasoning", "Reasoning"],
                                ["tools", "Tools"],
                            ] as Array<[FilterMode, string]>
                        ).map(([mode, label]) => (
                            <button
                                key={mode}
                                type="button"
                                onClick={() => setFilter(mode)}
                                className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-[13px] font-medium transition cursor-pointer ${
                                    filter === mode
                                        ? "bg-indigo-500/22 text-indigo-100 border border-indigo-400/40"
                                        : "text-slate-300 hover:bg-white/[0.05] hover:text-white border border-transparent"
                                }`}
                            >
                                <span>{label}</span>
                                <span className="font-mono text-xs opacity-80 tabular-nums">
                                    {counts[mode]}
                                </span>
                            </button>
                        ))}
                    </div>

                    <div className="relative flex w-60 items-center">
                        <Search className="pointer-events-none absolute left-3 h-4 w-4 text-slate-400" />
                        <input
                            type="text"
                            value={search}
                            onChange={(e) => setSearch(e.target.value)}
                            placeholder="Filter stream..."
                            className="h-8 w-full rounded-lg border border-white/[0.09] bg-[#080a0f] pl-9 pr-3 text-[13px] text-slate-100 placeholder:text-slate-400 focus:border-indigo-400/55 focus:outline-none"
                        />
                    </div>
                </div>

                {/* Active agent bar */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-white/[0.06] px-4 py-2.5 text-[13px] text-slate-300 tabular-nums">
                    <span className="inline-flex items-center gap-2 font-semibold text-slate-100">
                        <span>
                            {prettyAgentRole(activeAgent.label, activeAgent.agentType).name}
                            {activeAgent.reasoningEffort ? ` · reasoning: ${activeAgent.reasoningEffort}` : ""}
                        </span>
                        {loading && <Loader2 className="h-3.5 w-3.5 animate-spin text-indigo-400" />}
                    </span>
                    <span className="flex items-center gap-3">
                        <span>{formatDuration(activeAgent.activeMs)}</span>
                        {activeAgent.credits > 0 && (
                            <span className="font-mono text-indigo-300">{formatCredits(activeAgent.credits)}</span>
                        )}
                    </span>
                </div>

                {/* Stream Entries */}
                <div className="flex flex-1 flex-col gap-2.5 overflow-y-auto p-4">
                    {filtered.length === 0 ? (
                        <div className="py-12 text-center text-xs text-slate-500">
                            No transcript entries match the current filter.
                        </div>
                    ) : (
                        filtered.map((item) => <TranscriptEntryCard key={item.id} item={item} />)
                    )}
                </div>
            </div>
        </div>
    );
}
