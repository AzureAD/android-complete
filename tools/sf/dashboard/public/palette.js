// Copyright (c) Microsoft Corporation. All rights reserved.

import { esc, formatDuration } from "./markdown.js";

/**
 * Raycast / Linear / Polaris-style Ctrl+K Command Palette.
 */
export function buildPaletteItems(state) {
    const items = [];
    for (const g of state.featureGroups || []) {
        const phasesDone = ["sf-design", "sf-plan", "sf-code", "sf-watch"]
            .filter((wf) => (g.stages?.[wf]?.length || 0) > 0)
            .map((wf) => wf.replace("sf-", ""))
            .join(" · ");
        items.push({
            id: `lfeat:${g.key}`,
            group: "Local Features",
            title: g.title,
            subtitle: `${phasesDone} · ${g.runCount} run${g.runCount === 1 ? "" : "s"} · ${formatDuration(g.totalDurationMs || 0)}`,
            badge: g.status,
            action: { type: "local-feature", key: g.key },
        });
    }
    for (const r of state.runs || []) {
        items.push({
            id: `run:${r.id}`,
            group: "Phase Runs",
            title: `${r.workflow} · ${r.displayTitle || r.id.slice(0, 8)}`,
            subtitle: `${r.repo || ""} · ${formatDuration(r.durationMs || 0)}`,
            badge: r.status,
            action: { type: "run", id: r.id },
        });
        items.push({
            id: `tr:${r.id}`,
            group: "Agent Transcripts",
            title: `Transcript · ${r.workflow} · ${r.displayTitle || r.id.slice(0, 8)}`,
            subtitle: `Inspect specialist prompts, thoughts & tool calls (${r.workflow})`,
            badge: "Stream",
            action: { type: "transcript", id: r.id },
        });
    }
    for (const f of state.features || []) {
        items.push({
            id: `feat:${f.featureId}`,
            group: "Team Features",
            title: `AB#${f.featureId}: ${f.title}`,
            subtitle: `${f.stage} · ${f.children?.length || 0} PBI(s)`,
            badge: f.stage,
            action: { type: "feature", id: f.featureId },
        });
    }
    items.push(
        { id: "act:qa", group: "Quick Actions", title: "Toggle Ask Copilot Q&A Sidebar", subtitle: "Read-only artifact & codebase assistant", badge: "AI", action: { type: "qa" } },
        { id: "act:analytics", group: "Quick Actions", title: "Open Workspace Analytics", subtitle: "Credits, wall time, convergence charts", badge: "View", action: { type: "nav", nav: "analytics" } },
        { id: "act:worktrees", group: "Quick Actions", title: "Inspect Managed Worktrees", subtitle: ".factory/worktrees isolation inventory", badge: "View", action: { type: "nav", nav: "worktrees" } },
        { id: "act:theme", group: "Quick Actions", title: "Toggle Dark / Light Theme", subtitle: "Switch dashboard appearance", badge: "UI", action: { type: "theme" } },
    );
    return items;
}

export function renderCommandPalette(paletteState, state) {
    const root = document.getElementById("cmd-palette");
    if (!root) return;
    if (!paletteState.open) {
        root.classList.remove("open");
        root.innerHTML = "";
        return;
    }

    const q = (paletteState.query || "").trim().toLowerCase();
    const all = buildPaletteItems(state);
    const matches = all
        .filter((item) => !q || `${item.group} ${item.title} ${item.subtitle}`.toLowerCase().includes(q))
        .slice(0, 14);
    paletteState.visible = matches;
    if (paletteState.selectedIdx >= matches.length) paletteState.selectedIdx = 0;

    const listHtml = matches.length === 0
        ? '<div class="empty-state" style="padding:24px">No matching features, runs, or commands.</div>'
        : matches.map((item, idx) => `
            <button class="pal-row ${idx === paletteState.selectedIdx ? "active" : ""}" data-pal-idx="${idx}">
                <div style="min-width:0">
                    <div class="pal-title">${esc(item.title)}</div>
                    <div class="pal-sub">${esc(item.group)} · ${esc(item.subtitle)}</div>
                </div>
                <span class="badge">${esc(item.badge)}</span>
            </button>
        `).join("");

    root.classList.add("open");
    root.innerHTML = `<div class="pal-backdrop" data-pal-close></div>
        <div class="pal-modal" role="dialog" aria-label="Command Palette">
            <div class="pal-input-row">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" class="muted"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>
                <input id="pal-input" type="text" value="${esc(paletteState.query)}" placeholder="Jump to any feature, run, agent transcript, or action..." autocomplete="off" />
                <kbd>Esc</kbd>
            </div>
            <div class="pal-list">${listHtml}</div>
            <div class="pal-foot">
                <span><kbd>↑</kbd> <kbd>↓</kbd> Navigate · <kbd>Enter</kbd> Open</span>
                <span>Software Factory v2</span>
            </div>
        </div>`;

    const input = document.getElementById("pal-input");
    if (input) {
        input.focus();
        input.setSelectionRange(input.value.length, input.value.length);
    }
}
