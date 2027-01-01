// Copyright (c) Microsoft Corporation. All rights reserved.
// Licensed under the MIT License.

import type { FeatureLiveState, WorkflowKind } from "../types";

export const STAGE_ORDER: Array<{ wf: WorkflowKind; num: number; short: string; title: string; cmd: string }> = [
    { wf: "sf-design", num: 1, short: "Design", title: "Engineering Design", cmd: "/sf-design" },
    { wf: "sf-plan", num: 2, short: "Plan", title: "Implementation Plan", cmd: "/sf-plan" },
    { wf: "sf-code", num: 3, short: "Code", title: "Code & Verification", cmd: "/sf-code" },
    { wf: "sf-watch", num: 4, short: "Watch", title: "PR Observer", cmd: "/sf-watch" },
];

export const RETIRE_STAGE_META = {
    wf: "sf-retire" as WorkflowKind,
    num: 1,
    short: "Retire",
    title: "Flight Retirement",
    cmd: "/sf-retire",
};

export function plural(count: number, singular: string, pluralWord = `${singular}s`): string {
    return `${count} ${count === 1 ? singular : pluralWord}`;
}

export function formatDuration(ms: number | null | undefined): string {
    const v = Number(ms || 0);
    if (!Number.isFinite(v) || v <= 0) return "—";
    if (v < 1000) return `${Math.round(v)}ms`;
    const totalSec = Math.round(v / 1000);
    const hrs = Math.floor(totalSec / 3600);
    const mins = Math.floor((totalSec % 3600) / 60);
    const secs = totalSec % 60;
    if (hrs > 0) return `${hrs}h ${mins}m`;
    if (mins > 0) return `${mins}m ${secs}s`;
    return `${secs}s`;
}

export function formatCredits(credits: number | null | undefined, fallback = "—"): string {
    const v = Number(credits || 0);
    if (!Number.isFinite(v) || v <= 0) return fallback;
    return v >= 100 ? `${v.toFixed(1)} cr` : `${v.toFixed(2)} cr`;
}

export function formatTokens(n: number | null | undefined): string {
    const v = Number(n || 0);
    if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`;
    if (v >= 1_000) return `${(v / 1_000).toFixed(1)}k`;
    return String(v);
}

export function formatRelativeTime(iso: string | null | undefined): string {
    if (!iso) return "";
    const ts = Date.parse(iso);
    if (!Number.isFinite(ts)) return "";
    const diffSec = Math.max(0, Math.round((Date.now() - ts) / 1000));
    if (diffSec < 45) return "just now";
    if (diffSec < 3600) return `${Math.floor(diffSec / 60)}m ago`;
    if (diffSec < 86_400) return `${Math.floor(diffSec / 3600)}h ago`;
    const days = Math.floor(diffSec / 86_400);
    if (days < 14) return `${days}d ago`;
    return new Date(ts).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export type Tone = "indigo" | "violet" | "cyan" | "emerald" | "amber" | "rose" | "slate";

export function stageMeta(stage: FeatureLiveState["stage"]): { label: string; tone: Tone } {
    switch (stage) {
        case "needs-design":
            return { label: "Needs Design", tone: "amber" };
        case "design-in-review":
            return { label: "Design Review", tone: "violet" };
        case "needs-plan":
            return { label: "Needs Plan", tone: "amber" };
        case "ready-to-code":
            return { label: "Ready to Code", tone: "indigo" };
        case "watching-prs":
            return { label: "Watching PRs", tone: "cyan" };
        case "complete":
            return { label: "Complete", tone: "emerald" };
        default:
            return { label: stage, tone: "slate" };
    }
}

export function prettyAgentRole(label: string, agentType: string): { name: string; badge: string; tone: Tone } {
    const l = String(label || "");
    if (l.includes(":note")) return { name: "Retirement Note", badge: "Researcher", tone: "violet" };
    if (l.includes(":research")) return { name: "Codebase Research", badge: "Researcher", tone: "cyan" };
    if (l.includes(":author")) return { name: l.includes("plan") ? "Implementation Planner" : "Design Author", badge: "Author", tone: "violet" };
    if (l.includes(":revise")) return { name: `Design Revision ${l.split(":").pop()}`, badge: "Reviser", tone: "violet" };
    if (l.includes(":build")) return { name: "Code Builder", badge: "Builder", tone: "emerald" };
    if (l.includes(":fix-verify")) return { name: `Verify Fix #${l.split(":").pop()}`, badge: "Fixer", tone: "amber" };
    if (l.includes(":fix-review")) return { name: `Review Fix R${l.split(":").pop()}`, badge: "Fixer", tone: "amber" };
    if (l.includes(":review:")) return { name: `Independent Review R${l.split(":").pop()}`, badge: "Reviewer", tone: "indigo" };
    if (l.includes(":classify:")) return { name: `PR Observer #${l.split(":")[2] || "1"}`, badge: "Observer", tone: "cyan" };
    if (l.includes(":repair:")) return { name: `PR Repair #${l.split(":")[2] || "1"}`, badge: "Repair", tone: "amber" };
    return { name: label || agentType || "Specialist", badge: agentType || "Agent", tone: "indigo" };
}

export function shortWorkspacePath(raw: string | null | undefined): string {
    if (!raw) return "";
    return String(raw)
        .replace(/^[A-Za-z]:\\Users\\[^\\]+\\Repos\\android-complete\\/i, "")
        .replace(/\.factory\\worktrees\\[^\\]+\\[^\\]+\\/i, "worktree/")
        .replace(/\\/g, "/");
}

export function toolTone(toolName: string | null | undefined): Tone {
    const n = String(toolName || "").toLowerCase();
    if (n.includes("edit") || n.includes("create") || n.includes("patch")) return "emerald";
    if (n.includes("powershell") || n.includes("shell") || n.includes("bash")) return "amber";
    if (n.includes("grep") || n.includes("glob") || n.includes("search")) return "cyan";
    return "indigo";
}

export async function copyToClipboard(text: string): Promise<boolean> {
    try {
        await navigator.clipboard.writeText(text);
        return true;
    } catch {
        return false;
    }
}
