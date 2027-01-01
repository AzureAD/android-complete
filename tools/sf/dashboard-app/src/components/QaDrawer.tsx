// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { Loader2, Pin, RotateCcw, Send, ShieldCheck, Sparkles, X } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
import type { QaMessageEntry, QaPinnedContext } from "../types";
import { formatDuration } from "../utils/format";
import { CopyButton } from "./Badges";
import { MarkdownView } from "./MarkdownView";

interface QaDrawerProps {
    open: boolean;
    width: number;
    scopeLabel: string;
    contextHint: "feature" | "run" | "general";
    pinned: QaPinnedContext | null;
    entries: QaMessageEntry[];
    loading: boolean;
    error: string;
    onClose: () => void;
    onClearPinned: () => void;
    onAsk: (question: string) => Promise<boolean>;
    onReset: () => Promise<void>;
    onToast: (msg: string) => void;
}

const STARTERS: Record<"feature" | "run" | "general", string[]> = {
    feature: [
        "Summarize the current status, blockers, and next step.",
        "Which PBIs are ready to code in parallel right now?",
        "Are there any open design or cross-repo risks?",
    ],
    run: [
        "What were the main findings from the independent review?",
        "Explain the key architectural or code changes in this run.",
        "Are there any edge cases or missing tests I should double-check?",
    ],
    general: [
        "Summarize recent Software Factory runs and their outcomes.",
        "Which workflows used the most AI credits or review rounds?",
        "Are any runs currently paused or failed?",
    ],
};

export function QaDrawer({
    open,
    width,
    scopeLabel,
    contextHint,
    pinned,
    entries,
    loading,
    error,
    onClose,
    onClearPinned,
    onAsk,
    onReset,
    onToast,
}: QaDrawerProps) {
    const [question, setQuestion] = useState("");
    const [submitting, setSubmitting] = useState(false);
    const inputRef = useRef<HTMLTextAreaElement>(null);
    const listEndRef = useRef<HTMLDivElement>(null);

    useEffect(() => {
        if (open) {
            setTimeout(() => inputRef.current?.focus(), 60);
        }
    }, [open, pinned]);

    useEffect(() => {
        if (open) {
            listEndRef.current?.scrollIntoView({ behavior: "smooth" });
        }
    }, [entries.length, open]);

    const hasRunning = entries.some((e) => e.status === "running");

    const handleSubmit = async (e?: FormEvent) => {
        e?.preventDefault();
        const q = question.trim();
        if (!q || submitting || hasRunning) return;
        setSubmitting(true);
        try {
            const accepted = await onAsk(q);
            if (accepted) {
                setQuestion("");
            }
        } finally {
            setSubmitting(false);
        }
    };

    if (!open) return null;

    return (
        <aside
            style={{ width: `${width}px` }}
            className="sf-rail fixed top-[48px] right-0 bottom-0 z-40 flex max-w-[92vw] shrink-0 flex-col border-l shadow-[-16px_0_40px_rgba(0,0,0,0.45)] backdrop-blur-xl xl:static xl:z-auto xl:h-full xl:shadow-none"
        >
            {/* Header */}
            <div className="flex items-center justify-between border-b border-white/[0.08] px-4 py-3.5">
                <div className="min-w-0">
                    <div className="flex items-center gap-2">
                        <Sparkles className="h-[18px] w-[18px] text-indigo-400" />
                        <span className="text-[15px] font-semibold text-slate-50">Ask Copilot</span>
                        <span className="inline-flex items-center gap-1 rounded-full border border-emerald-400/30 bg-emerald-500/12 px-2 py-0.5 text-[11px] font-medium text-emerald-200">
                            <ShieldCheck className="h-3.5 w-3.5" />
                            Read-only
                        </span>
                    </div>
                    <div className="mt-0.5 truncate text-xs text-slate-400">Scope: {scopeLabel}</div>
                </div>
                <div className="flex items-center gap-1">
                    {entries.length > 0 && (
                        <button
                            type="button"
                            onClick={() => void onReset()}
                            title="Clear Q&A thread for this scope"
                            className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-slate-300 hover:bg-white/[0.08] hover:text-white cursor-pointer"
                        >
                            <RotateCcw className="h-4 w-4" />
                        </button>
                    )}
                    <button
                        type="button"
                        onClick={onClose}
                        title="Close Ask Copilot"
                        className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-slate-300 hover:bg-white/[0.08] hover:text-white cursor-pointer"
                    >
                        <X className="h-4 w-4" />
                    </button>
                </div>
            </div>

            {/* Thread */}
            <div className="flex-1 space-y-3.5 overflow-y-auto p-4">
                {loading && entries.length === 0 && (
                    <div className="flex items-center justify-center gap-2 py-10 text-sm text-slate-400">
                        <Loader2 className="h-4 w-4 animate-spin text-indigo-400" />
                        <span>Loading conversation...</span>
                    </div>
                )}

                {!loading && entries.length === 0 && (
                    <div className="space-y-4 pt-1">
                        <div className="rounded-xl border border-indigo-400/25 bg-indigo-500/[0.08] p-4 text-[13.5px] leading-relaxed text-slate-200">
                            Ask questions about this feature, design doc, PBI plan, review rounds, or code diffs.
                            Copilot inspects workspace files read-only and never modifies repos or ADO.
                        </div>
                        <div className="space-y-2">
                            <div className="text-[11.5px] font-semibold uppercase tracking-[0.08em] text-slate-400">
                                Suggested questions
                            </div>
                            {STARTERS[contextHint].map((prompt) => (
                                <button
                                    key={prompt}
                                    type="button"
                                    disabled={submitting || hasRunning}
                                    onClick={() => void onAsk(prompt)}
                                    className="block w-full rounded-xl border border-white/[0.09] bg-white/[0.03] px-3.5 py-2.5 text-left text-[13.5px] text-slate-200 transition hover:border-indigo-400/45 hover:bg-indigo-500/12 hover:text-white disabled:opacity-50 cursor-pointer"
                                >
                                    {prompt}
                                </button>
                            ))}
                        </div>
                    </div>
                )}

                {entries.map((entry) => (
                    <div key={entry.id} className="space-y-2.5">
                        {/* User Question */}
                        <div className="ml-6 rounded-xl border border-indigo-400/30 bg-indigo-500/18 px-4 py-3 text-[13.5px] leading-relaxed text-indigo-50">
                            {entry.question}
                        </div>

                        {/* Assistant Answer */}
                        <div className="sf-card-subtle rounded-xl p-4">
                            {entry.status === "running" ? (
                                <div className="flex items-center gap-2 text-[13.5px] text-indigo-200">
                                    <Loader2 className="h-4 w-4 animate-spin" />
                                    <span>Copilot is reading artifacts and workspace files...</span>
                                </div>
                            ) : entry.status === "failed" ? (
                                <div className="text-[13.5px] text-rose-300">
                                    Failed: {entry.error || "Unknown error"}
                                </div>
                            ) : (
                                <>
                                    <MarkdownView markdown={entry.answer || "_No response returned._"} className="text-[14px]" />
                                    <div className="mt-3 flex items-center justify-between border-t border-white/[0.07] pt-2.5 text-xs text-slate-400 tabular-nums">
                                        <span>
                                            {entry.elapsedMs ? `Answered in ${formatDuration(entry.elapsedMs)}` : "Answered"}
                                        </span>
                                        {entry.answer && (
                                            <CopyButton
                                                text={entry.answer}
                                                label="Copy"
                                                onCopied={onToast}
                                                className="py-1 px-2.5 text-xs"
                                            />
                                        )}
                                    </div>
                                </>
                            )}
                        </div>
                    </div>
                ))}

                {error && (
                    <div className="rounded-lg border border-rose-400/35 bg-rose-500/12 px-3.5 py-2.5 text-[13px] text-rose-200">
                        {error}
                    </div>
                )}
                <div ref={listEndRef} />
            </div>

            {/* Composer */}
            <form onSubmit={(e) => void handleSubmit(e)} className="border-t border-white/[0.08] bg-[#090b10]/95 p-3.5">
                {pinned && (
                    <div className="mb-2.5 flex items-center justify-between gap-2 rounded-lg border border-violet-400/35 bg-violet-500/15 px-3 py-2 text-xs text-violet-100">
                        <span className="flex min-w-0 items-center gap-1.5">
                            <Pin className="h-3.5 w-3.5 shrink-0 text-violet-300" />
                            <span className="truncate font-medium">{pinned.title}</span>
                        </span>
                        <button
                            type="button"
                            onClick={onClearPinned}
                            className="text-violet-200 hover:text-white cursor-pointer"
                            aria-label="Remove pinned context"
                        >
                            <X className="h-4 w-4" />
                        </button>
                    </div>
                )}
                <div className="flex items-end gap-2">
                    <textarea
                        ref={inputRef}
                        rows={2}
                        value={question}
                        onChange={(e) => setQuestion(e.target.value)}
                        onKeyDown={(e) => {
                            if (e.key === "Enter" && !e.shiftKey) {
                                e.preventDefault();
                                void handleSubmit();
                            }
                        }}
                        placeholder={hasRunning ? "Copilot is answering the current question..." : "Ask about this scope... (Enter to send)"}
                        className="min-h-[48px] max-h-36 flex-1 resize-none rounded-xl border border-white/12 bg-[#111520] px-3.5 py-2.5 text-[13.5px] text-slate-100 placeholder:text-slate-400 focus:border-indigo-400/55 focus:outline-none"
                    />
                    <button
                        type="submit"
                        disabled={!question.trim() || submitting || hasRunning}
                        className="inline-flex h-[44px] w-[44px] shrink-0 items-center justify-center rounded-xl bg-indigo-500 text-white shadow-[0_0_20px_rgba(99,102,241,0.35)] transition hover:bg-indigo-400 disabled:opacity-40 cursor-pointer"
                        aria-label="Send question"
                    >
                        {submitting ? <Loader2 className="h-4 w-4 animate-spin" /> : <Send className="h-4 w-4" />}
                    </button>
                </div>
            </form>
        </aside>
    );
}
