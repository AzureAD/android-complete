// Copyright (c) Microsoft Corporation. All rights reserved.

import { esc, formatDuration, plural, renderMarkdown } from "./markdown.js";

function formatTokens(n) {
    const v = Number(n || 0);
    if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`;
    if (v >= 1_000) return `${(v / 1_000).toFixed(1)}k`;
    return String(v);
}

function formatCredits(c) {
    const v = Number(c || 0);
    if (!Number.isFinite(v) || v <= 0) return "0 cr";
    return v >= 100 ? `${v.toFixed(1)} cr` : `${v.toFixed(2)} cr`;
}

function prettyAgentRole(label, agentType) {
    const l = String(label || "");
    if (l.includes(":research")) return { name: "Codebase Research", badge: "Researcher", tone: "cyan" };
    if (l.includes(":author")) return { name: l.includes("plan") ? "Implementation Planner" : "Design Author", badge: "Author", tone: "violet" };
    if (l.includes(":revise")) return { name: `Design Revision ${l.split(":").pop()}`, badge: "Reviser", tone: "violet" };
    if (l.includes(":build")) return { name: "Code Builder", badge: "Builder", tone: "emerald" };
    if (l.includes(":fix-verify")) return { name: `Verify Fix #${l.split(":").pop()}`, badge: "Fixer", tone: "amber" };
    if (l.includes(":fix-review")) return { name: `Review Fix R${l.split(":").pop()}`, badge: "Fixer", tone: "amber" };
    if (l.includes(":review:")) return { name: `Independent Review R${l.split(":").pop()}`, badge: "Reviewer", tone: "blue" };
    if (l.includes(":classify:")) return { name: `PR Observer #${l.split(":")[2] || "1"}`, badge: "Observer", tone: "cyan" };
    if (l.includes(":repair:")) return { name: `PR Repair #${l.split(":")[2] || "1"}`, badge: "Repair", tone: "amber" };
    return { name: label || agentType || "Specialist", badge: agentType || "Agent", tone: "blue" };
}

function shortWorkspacePath(raw) {
    if (!raw) return "";
    return String(raw)
        .replace(/^[A-Za-z]:\\Users\\[^\\]+\\Repos\\android-complete\\/i, "")
        .replace(/\.factory\\worktrees\\[^\\]+\\[^\\]+\\/i, "worktree/")
        .replace(/\\/g, "/");
}

function toolTone(toolName) {
    const n = String(toolName || "").toLowerCase();
    if (n.includes("edit") || n.includes("create") || n.includes("patch")) return "emerald";
    if (n.includes("powershell") || n.includes("shell") || n.includes("bash")) return "amber";
    if (n.includes("grep") || n.includes("glob") || n.includes("search")) return "cyan";
    return "blue";
}

function renderDeliverableBody(content) {
    const trimmed = String(content || "").trim();
    if (trimmed.startsWith("{") || trimmed.startsWith("[")) {
        try {
            const parsed = JSON.parse(trimmed);
            if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
                const rows = Object.entries(parsed).slice(0, 8).map(([k, v]) => {
                    const display = typeof v === "string" ? v.slice(0, 260)
                        : Array.isArray(v) ? `${v.length} item(s)`
                        : typeof v === "object" && v ? Object.keys(v).join(", ")
                        : String(v);
                    return `<div class="tr-kv"><span class="tr-k">${esc(k)}</span><span class="tr-v">${esc(display)}</span></div>`;
                }).join("");
                return `<div class="tr-struct">${rows}</div>
                    <details class="tr-json-toggle"><summary>{ } Inspect Raw Structured JSON</summary><pre><code>${esc(JSON.stringify(parsed, null, 2))}</code></pre></details>`;
            }
        } catch { /* fall through to markdown */ }
    }
    return `<div class="prose wide">${renderMarkdown(trimmed)}</div>`;
}

/**
 * Render the next-gen Split Subagent Transcript Studio (Polaris + v1 Flight Recorder fusion).
 */
export function renderTranscriptStudio(transcriptState) {
    const { data, loading, filter, search } = transcriptState;
    if (loading && !data) {
        return '<div class="glass-card empty-state"><span class="dot blue" style="margin-right:8px"></span>Loading specialist subagent transcripts from session store...</div>';
    }
    if (!data || !data.available || !data.agents?.length) {
        return `<div class="glass-card empty-state">
            <div style="font-size:15px;font-weight:600;color:var(--text-primary);margin-bottom:6px">No subagent transcripts available for this run</div>
            <p class="muted" style="max-width:54ch;margin:0 auto">Transcripts are read directly from Copilot's local <code>~/.copilot/session-state/&lt;session&gt;/session.db</code> and <code>events.jsonl</code> for Dynamic Workflow runs executed on this machine.</p>
        </div>`;
    }

    const agents = data.agents;
    const selectedId = data.selectedAgentId || agents[0].agentId;
    const activeAgent = agents.find((a) => a.agentId === selectedId) || agents[0];
    const items = data.transcript || [];

    const q = (search || "").trim().toLowerCase();
    const filtered = items.filter((item) => {
        if (filter === "conversation" && (item.kind === "tool_call" || item.kind === "thought")) return false;
        if (filter === "reasoning" && item.kind !== "thought") return false;
        if (filter === "tools" && item.kind !== "tool_call") return false;
        if (!q) return true;
        return `${item.title || ""} ${item.toolName || ""} ${item.toolTarget || ""} ${item.content || ""} ${item.toolOutput || ""}`.toLowerCase().includes(q);
    });

    const counts = {
        all: items.length,
        conversation: items.filter((i) => i.kind !== "tool_call" && i.kind !== "thought").length,
        reasoning: items.filter((i) => i.kind === "thought").length,
        tools: items.filter((i) => i.kind === "tool_call").length,
    };

    const railHtml = agents.map((ag, idx) => {
        const role = prettyAgentRole(ag.label, ag.agentType);
        const dotCls = ag.status === "running" ? "blue" : ag.status === "completed" ? "green" : "red";
        return `<button class="tr-agent-card ${ag.agentId === selectedId ? "active" : ""}" data-tr-agent="${esc(ag.agentId)}">
            <div class="tr-agent-top">
                <span class="tr-agent-idx tabular-nums">${String(idx + 1).padStart(2, "0")}</span>
                <span class="dot ${dotCls}"></span>
                <span class="tr-agent-name">${esc(role.name)}</span>
            </div>
            <div class="tr-agent-meta tabular-nums">
                <span class="badge ${role.tone}" style="font-size:10px;padding:1px 6px">${esc(ag.model || role.badge)}</span>
                <span>${formatDuration(ag.activeMs)}</span>
                <span>${ag.credits > 0 ? formatCredits(ag.credits) : ""}</span>
            </div>
            <div class="tr-agent-stats tabular-nums">
                <span>${plural(ag.toolCallCount, "tool")}</span>
                <span>· ${plural(ag.thoughtCount, "thought")}</span>
                ${ag.totalTokens > 0 ? `<span>· ${formatTokens(ag.totalTokens)} tok</span>` : ""}
            </div>
        </button>`;
    }).join("");

    const activeRole = prettyAgentRole(activeAgent.label, activeAgent.agentType);
    const streamRows = filtered.length === 0
        ? '<div class="empty-state">No transcript items match this filter.</div>'
        : filtered.map((item) => {
            const clock = item.timestamp ? item.timestamp.slice(11, 19) : "";
            const tokStr = item.tokens
                ? `${formatTokens(item.tokens.input)} in · ${formatTokens(item.tokens.output)} out${item.tokens.reasoning ? ` · ${formatTokens(item.tokens.reasoning)} rsn` : ""}`
                : "";

            if (item.kind === "tool_call") {
                const tone = toolTone(item.toolName);
                const statusIcon = item.toolStatus === "failed" ? "✗" : item.toolStatus === "running" ? "…" : "✓";
                const statusCls = item.toolStatus === "failed" ? "red" : item.toolStatus === "running" ? "blue" : "green";
                const target = shortWorkspacePath(item.toolTarget || item.content);
                if (item.toolOutput) {
                    return `<details class="tr-tool-chip">
                        <summary>
                            <span class="badge ${tone}" style="font-size:10.5px;padding:1px 7px">${esc(item.title)}</span>
                            <code class="tr-tool-target" title="${esc(target)}">${esc(target)}</code>
                            <span class="tr-tool-right">
                                <span class="badge ${statusCls}" style="font-size:10px;padding:0 6px">${statusIcon}</span>
                                <span class="tr-clock tabular-nums">${esc(clock)}</span>
                            </span>
                        </summary>
                        <pre class="tr-tool-out"><code>${esc(item.toolOutput)}</code></pre>
                    </details>`;
                }
                return `<div class="tr-tool-chip static">
                    <span class="badge ${tone}" style="font-size:10.5px;padding:1px 7px">${esc(item.title)}</span>
                    <code class="tr-tool-target" title="${esc(target)}">${esc(target)}</code>
                    <span class="tr-tool-right">
                        <span class="badge ${statusCls}" style="font-size:10px;padding:0 6px">${statusIcon}</span>
                        <span class="tr-clock tabular-nums">${esc(clock)}</span>
                    </span>
                </div>`;
            }

            if (item.kind === "thought") {
                return `<details class="tr-thought">
                    <summary>
                        <span class="tr-thought-left">
                            <span class="badge violet" style="font-size:10.5px;padding:1px 7px">Reasoning</span>
                            <span>${esc(item.title)}</span>
                        </span>
                        <span class="tr-tool-right tabular-nums">
                            ${tokStr ? `<span class="tr-tok">${esc(tokStr)}</span>` : ""}
                            <span class="tr-clock">${esc(clock)}</span>
                        </span>
                    </summary>
                    <div class="tr-thought-body prose wide">${renderMarkdown(item.content)}</div>
                </details>`;
            }

            if (item.kind === "prompt") {
                return `<details class="tr-prompt">
                    <summary>
                        <span class="tr-thought-left">
                            <span class="badge blue" style="font-size:10.5px;padding:1px 7px">Prompt</span>
                            <span>${esc(item.title)}</span>
                        </span>
                        <span class="tr-clock tabular-nums">${esc(clock)}</span>
                    </summary>
                    <div class="tr-thought-body prose wide">${renderMarkdown(item.content)}</div>
                    ${item.attachedDataPreview ? `<details class="tr-json-toggle" style="margin:8px 14px 12px"><summary>Attached Specification / Context</summary><pre><code>${esc(item.attachedDataPreview)}</code></pre></details>` : ""}
                </details>`;
            }

            if (item.kind === "lifecycle") {
                return `<div class="tr-lifecycle">
                    <span class="dot green"></span>
                    <strong>${esc(item.title)}</strong>
                    <span class="muted">${esc(item.content)}</span>
                    <span class="tr-clock tabular-nums" style="margin-left:auto">${esc(clock)}</span>
                </div>`;
            }

            return `<div class="tr-assistant">
                <div class="tr-assistant-head">
                    <span class="badge green">${esc(item.title)}</span>
                    <span class="tr-tool-right tabular-nums">
                        ${tokStr ? `<span class="tr-tok">${esc(tokStr)}</span>` : ""}
                        <span class="tr-clock">${esc(clock)}</span>
                    </span>
                </div>
                ${renderDeliverableBody(item.content)}
            </div>`;
        }).join("");

    return `<div class="tr-studio">
        <div class="tr-rail">
            <div class="tr-rail-head">
                <span class="eyebrow">SPECIALISTS (${agents.length})</span>
                <span class="badge violet tabular-nums">${formatCredits(data.totalCredits)}</span>
            </div>
            <div class="tr-rail-list">${railHtml}</div>
        </div>
        <div class="tr-main glass-card">
            <div class="tr-main-head">
                <div>
                    <div class="badge-row" style="margin-bottom:4px">
                        <strong style="font-size:15px">${esc(activeRole.name)}</strong>
                        ${activeAgent.model ? `<span class="badge cyan">${esc(activeAgent.model)}</span>` : ""}
                        ${activeAgent.reasoningEffort ? `<span class="badge violet">${esc(activeAgent.reasoningEffort)}</span>` : ""}
                    </div>
                    <div class="muted tabular-nums" style="font-size:12px">
                        ${formatDuration(activeAgent.activeMs)} · ${plural(activeAgent.toolCallCount, "tool call")} · ${plural(activeAgent.thoughtCount, "reasoning turn")}${activeAgent.credits > 0 ? ` · ${formatCredits(activeAgent.credits)}` : ""}
                    </div>
                </div>
                <div class="tr-controls">
                    <div class="seg-group">
                        ${[["all", "All"], ["conversation", "Output"], ["reasoning", "Reasoning"], ["tools", "Tools"]].map(([k, lbl]) => `
                            <button class="seg-btn ${filter === k ? "active" : ""}" data-tr-filter="${k}">${lbl} <span class="tabular-nums">${counts[k]}</span></button>
                        `).join("")}
                    </div>
                    <input class="tr-search" id="tr-search-input" type="search" value="${esc(search || "")}" placeholder="Filter tools, files, thoughts..." />
                </div>
            </div>
            <div class="tr-stream">${streamRows}</div>
        </div>
    </div>`;
}
