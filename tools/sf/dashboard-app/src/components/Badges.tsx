// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import { Check, Copy } from "lucide-react";
import { useState, type ReactNode } from "react";
import type { RunStatus } from "../types";
import { copyToClipboard, type Tone } from "../utils/format";

const TONE_CLASSES: Record<Tone, string> = {
    indigo: "bg-indigo-500/15 text-indigo-300 border-indigo-400/25",
    violet: "bg-violet-500/15 text-violet-300 border-violet-400/25",
    cyan: "bg-sky-500/15 text-sky-300 border-sky-400/25",
    emerald: "bg-emerald-500/15 text-emerald-300 border-emerald-400/25",
    amber: "bg-amber-500/15 text-amber-300 border-amber-400/25",
    rose: "bg-rose-500/15 text-rose-300 border-rose-400/25",
    slate: "bg-slate-500/15 text-slate-300 border-slate-400/20",
};

export function Badge({
    children,
    tone = "slate",
    className = "",
}: {
    children: ReactNode;
    tone?: Tone;
    className?: string;
}) {
    return (
        <span
            className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-0.5 text-xs font-medium leading-5 tracking-[0.01em] whitespace-nowrap ${TONE_CLASSES[tone]} ${className}`}
        >
            {children}
        </span>
    );
}

export function StatusDot({
    tone = "slate",
    pulse = false,
}: {
    tone?: Tone;
    pulse?: boolean;
}) {
    const color =
        tone === "emerald"
            ? "bg-emerald-400 shadow-[0_0_8px_rgba(52,211,153,0.65)]"
            : tone === "cyan" || tone === "indigo"
              ? "bg-sky-400 shadow-[0_0_8px_rgba(56,189,248,0.65)]"
              : tone === "amber"
                ? "bg-amber-400 shadow-[0_0_8px_rgba(251,191,36,0.55)]"
                : tone === "rose"
                  ? "bg-rose-400 shadow-[0_0_8px_rgba(251,113,133,0.6)]"
                  : tone === "violet"
                    ? "bg-violet-400 shadow-[0_0_8px_rgba(167,139,250,0.6)]"
                    : "bg-slate-500";
    return (
        <span className="relative inline-flex h-2 w-2 shrink-0 items-center justify-center">
            {pulse && <span className={`absolute inline-flex h-full w-full animate-ping rounded-full opacity-60 ${color}`} />}
            <span className={`relative inline-flex h-2 w-2 rounded-full ${color}`} />
        </span>
    );
}

export function statusToTone(status: RunStatus | string): Tone {
    switch (status) {
        case "completed":
            return "emerald";
        case "running":
            return "cyan";
        case "paused":
            return "amber";
        case "failed":
            return "rose";
        default:
            return "slate";
    }
}

export function StatusBadge({ status }: { status: RunStatus | string }) {
    const tone = statusToTone(status);
    return (
        <Badge tone={tone}>
            <StatusDot tone={tone} pulse={status === "running"} />
            <span className="capitalize">{status}</span>
        </Badge>
    );
}

export function VerdictBadge({ verdict }: { verdict?: string | null }) {
    if (!verdict) return null;
    const upper = String(verdict).toUpperCase();
    const tone: Tone =
        upper === "GO" || upper === "READY"
            ? "emerald"
            : upper === "REVISE" || upper === "WAITING-FOR-CI"
              ? "amber"
              : "rose";
    return <Badge tone={tone}>{upper}</Badge>;
}

export function CopyButton({
    text,
    label = "Copy",
    onCopied,
    className = "",
}: {
    text: string;
    label?: string;
    onCopied?: (msg: string) => void;
    className?: string;
}) {
    const [copied, setCopied] = useState(false);

    const handleClick = async () => {
        const ok = await copyToClipboard(text);
        if (ok) {
            setCopied(true);
            onCopied?.("Copied to clipboard");
            setTimeout(() => setCopied(false), 1600);
        }
    };

    return (
        <button
            type="button"
            onClick={() => void handleClick()}
            className={`inline-flex items-center gap-2 rounded-lg border border-white/12 bg-white/[0.05] px-3.5 py-2 text-[13px] font-medium text-slate-100 transition hover:border-white/25 hover:bg-white/[0.1] active:scale-[0.98] cursor-pointer ${className}`}
        >
            {copied ? <Check className="h-4 w-4 text-emerald-400" /> : <Copy className="h-4 w-4 text-slate-300" />}
            <span>{copied ? "Copied" : label}</span>
        </button>
    );
}

export function EmptyState({
    icon,
    title,
    description,
}: {
    icon?: ReactNode;
    title: string;
    description?: string;
}) {
    return (
        <div className="sf-card-subtle flex flex-col items-center justify-center rounded-xl px-6 py-14 text-center">
            {icon && <div className="mb-3 text-slate-400">{icon}</div>}
            <div className="text-[15px] font-semibold text-slate-100">{title}</div>
            {description && <p className="mt-2 max-w-lg text-[13.5px] leading-relaxed text-slate-400">{description}</p>}
        </div>
    );
}
