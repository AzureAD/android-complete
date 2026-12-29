// Copyright (c) Microsoft Corporation. All rights reserved.

import { esc, formatDuration, plural, renderMarkdown, renderMarkdownWithToc, renderUnifiedDiff } from "./markdown.js";
import { renderTranscriptStudio } from "./transcript.js";

function formatCredits(c) {
    const v = Number(c || 0);
    if (!Number.isFinite(v) || v <= 0) return "—";
    return v >= 100 ? `${v.toFixed(1)} cr` : `${v.toFixed(2)} cr`;
}

export function statusBadge(status) {
    const cls = { running: "cyan", paused: "amber", completed: "green", failed: "red" }[status] || "";
    return `<span class="badge ${cls}">${esc(status)}</span>`;
}

export function verdictBadge(verdict) {
    if (!verdict) return "";
    const u = String(verdict).toUpperCase();
    const cls = u === "GO" || u === "READY" ? "green" : u === "REVISE" || u === "WAITING-FOR-CI" ? "amber" : "red";
    return `<span class="badge ${cls}">${esc(verdict)}</span>`;
}

export function renderFlightTimeline(events) {
    if (!events || events.length === 0) {
        return '<div class="empty-state">No phase events recorded for this run.</div>';
    }
    return `<div class="timeline">${events.map((ev, i) => {
        const cur = Date.parse(ev.ts);
        const prev = i > 0 ? Date.parse(events[i - 1].ts) : cur;
        const delta = Number.isFinite(cur) && Number.isFinite(prev) ? Math.max(0, cur - prev) : 0;
        return `<div class="timeline-row">
            <span class="timeline-ts tabular-nums">${esc(ev.ts.slice(11, 19))}</span>
            <strong>${esc(ev.phase)}</strong>
            <span class="muted">${esc(ev.message)}</span>
            <span class="timeline-delta tabular-nums">${i === 0 ? "start" : `+${formatDuration(delta)}`}</span>
        </div>`;
    }).join("")}</div>`;
}

export function renderScorecardStrip(run, detail) {
    const m = detail.inferredMetrics || run.metrics || {};
    const usage = detail.usage || {};
    const duration = detail.durationMs || 0;
    const rounds = m.reviewRounds || (detail.reviewRounds?.length ?? 0);
    const verdict = m.verdict || (run.status === "completed" ? "GO" : run.status);
    const subagents = usage.subagentCount || 0;
    const credits = usage.totalCredits || 0;
    const modelTag = usage.models?.[0] || run.workflow;

    return `<div class="metric-strip">
        <div class="metric-cell">
            <span class="metric-k">AI CREDITS</span>
            <span class="metric-v tabular-nums">${credits > 0 ? formatCredits(credits) : "—"}</span>
            <span class="metric-sub">${subagents > 0 ? `${plural(subagents, "specialist")} · ${esc(modelTag)}` : esc(run.workflow)}</span>
        </div>
        <div class="metric-cell">
            <span class="metric-k">DURATION</span>
            <span class="metric-v tabular-nums">${duration > 0 ? formatDuration(duration) : "—"}</span>
            <span class="metric-sub tabular-nums">${plural(detail.events?.length || 0, "phase event")}</span>
        </div>
        <div class="metric-cell">
            <span class="metric-k">INDEPENDENT REVIEW</span>
            <span class="metric-v tabular-nums">${rounds > 0 ? plural(rounds, "round") : "—"}</span>
            <span class="metric-sub">Verdict: ${esc(verdict)}</span>
        </div>
        <div class="metric-cell">
            <span class="metric-k">${run.workflow === "sf-code" ? "VERIFICATION" : run.workflow === "sf-plan" ? "PLANNED PBIS" : "TARGET REPOS"}</span>
            <span class="metric-v">${esc(
                run.workflow === "sf-code"
                    ? (m.verifyOutcome || "ci-deferred")
                    : run.workflow === "sf-plan"
                        ? plural(m.pbiCount ?? detail.planData?.pbis?.length ?? 0, "PBI")
                        : (run.repo || "—"),
            )}</span>
            <span class="metric-sub">${esc(run.branch || run.repo || run.phase)}</span>
        </div>
    </div>`;
}

function renderReviewRounds(rounds, runId) {
    if (!rounds || rounds.length === 0) {
        return '<div class="empty-state">No independent review rounds recorded yet.</div>';
    }
    return rounds.map((r, i) => {
        const isGo = /\*\*Verdict:\*\*\s*`GO`/i.test(r.content);
        const askPayload = encodeURIComponent(JSON.stringify({
            kind: "review-finding",
            title: `Review Round ${i + 1} (${r.name})`,
            excerpt: r.content.slice(0, 3500),
            runId,
        }));
        return `<div class="review-card ${isGo ? "" : "revise"}">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:10px">
                <div class="badge-row">
                    <strong>Round ${i + 1}</strong>
                    <span class="badge ${isGo ? "green" : "amber"}">${isGo ? "GO" : "REVISE"}</span>
                    <span class="muted" style="font-size:12px"><code>${esc(r.name)}</code></span>
                </div>
                <button class="btn btn-violet btn-xs" data-ask-payload="${askPayload}">Ask Copilot</button>
            </div>
            <div class="prose wide">${renderMarkdown(r.content)}</div>
        </div>`;
    }).join("");
}

function renderSubTabs(tabs, activeTab) {
    return `<div class="underline-tabs">
        ${tabs.map(([id, label, count]) => `<button class="utab ${activeTab === id ? "active" : ""}" data-subtab="${id}">
            ${esc(label)}${count !== undefined ? `<span class="utab-count tabular-nums">${count}</span>` : ""}
        </button>`).join("")}
    </div>`;
}

export function renderDesignExplorer(detail, artifactsMap, activeSubTab, transcriptState) {
    const run = detail.run;
    const meta = detail.designMeta || {};
    const tab = activeSubTab || "brief";
    const flags = Array.isArray(meta.featureFlags) ? meta.featureFlags : [];
    const openDecisions = Array.isArray(meta.openDecisions) ? meta.openDecisions : [];
    const subagentCount = detail.usage?.subagentCount || undefined;

    const flagRow = flags.length > 0
        ? `<div class="badge-row" style="margin-bottom:14px">${flags.map((f) => `<span class="badge violet">Flight: ${esc(f.name)} (${f.defaultOff ? "default off" : "check"})</span>`).join("")}</div>`
        : "";
    const openCallout = openDecisions.length > 0
        ? `<div class="callout amber"><strong>Open Decisions (${openDecisions.length})</strong><ul style="margin:6px 0 0;padding-left:18px">${openDecisions.map((d) => `<li><strong>${esc(d.question)}</strong> · Recommendation: ${esc(d.recommendation)}</li>`).join("")}</ul></div>`
        : "";

    const tabs = [
        ["brief", "Review Brief"],
        ["design", "Full Design"],
        ["evidence", "Codebase Evidence"],
        ["reviews", "Review Rounds", detail.reviewRounds?.length || 0],
        ["transcripts", "Agent Transcripts", subagentCount],
        ["timeline", "Phase Events"],
    ];

    let content = "";
    if (tab === "transcripts") {
        content = renderTranscriptStudio(transcriptState);
    } else if (tab === "brief") {
        content = `<div class="glass-card"><div class="prose">${renderMarkdown(artifactsMap["review-brief.md"] || "_No review-brief.md saved._")}</div></div>`;
    } else if (tab === "design") {
        const { html, headings } = renderMarkdownWithToc(artifactsMap["design.md"] || "_No design.md saved._");
        const toc = headings.length > 0
            ? `<nav class="toc-rail" aria-label="Design sections"><span class="eyebrow" style="padding:4px 8px 6px">Contents</span>${headings.map((h) => `<button class="toc-link ${h.level === 3 ? "sub" : ""}" data-scroll-id="${esc(h.id)}">${esc(h.title)}</button>`).join("")}</nav>`
            : "";
        content = headings.length > 0
            ? `<div class="toc-layout">${toc}<div class="glass-card"><div class="prose">${html}</div></div></div>`
            : `<div class="glass-card"><div class="prose">${html}</div></div>`;
    } else if (tab === "evidence") {
        content = `<div class="glass-card"><div class="prose wide">${renderMarkdown(artifactsMap["evidence.md"] || "_No evidence.md saved._")}</div></div>`;
    } else if (tab === "reviews") {
        content = renderReviewRounds(detail.reviewRounds, run.id);
    } else {
        content = renderFlightTimeline(detail.events);
    }

    return `${flagRow}${openCallout}${renderSubTabs(tabs, tab)}${content}`;
}

function groupPbisIntoWaves(pbis) {
    const byId = new Map(pbis.map((p) => [p.localId, p]));
    const depth = new Map();
    const getDepth = (id, seen = new Set()) => {
        if (depth.has(id)) return depth.get(id);
        if (seen.has(id)) return 0;
        seen.add(id);
        const item = byId.get(id);
        if (!item || !Array.isArray(item.dependsOn) || item.dependsOn.length === 0) {
            depth.set(id, 0);
            return 0;
        }
        const d = 1 + Math.max(...item.dependsOn.map((dep) => getDepth(dep.id || dep, seen)));
        depth.set(id, d);
        return d;
    };
    const waves = new Map();
    for (const p of pbis) {
        const w = p.isPremortem ? 999 : getDepth(p.localId);
        if (!waves.has(w)) waves.set(w, []);
        waves.get(w).push(p);
    }
    return [...waves.entries()].sort((a, b) => a[0] - b[0]);
}

function renderPlanDagSvg(waves) {
    if (!waves || waves.length === 0) return "";
    const colW = 240;
    const colGap = 72;
    const nodeH = 74;
    const rowGap = 20;
    const padX = 24;
    const padY = 26;

    const maxRows = Math.max(...waves.map(([, items]) => items.length), 1);
    const width = padX * 2 + waves.length * colW + Math.max(0, waves.length - 1) * colGap;
    const height = padY * 2 + maxRows * nodeH + Math.max(0, maxRows - 1) * rowGap + 18;

    const pos = new Map();
    const nodes = [];
    waves.forEach(([wNum, items], colIdx) => {
        const x = padX + colIdx * (colW + colGap);
        const totalColH = items.length * nodeH + Math.max(0, items.length - 1) * rowGap;
        const startY = padY + 18 + (height - padY * 2 - 18 - totalColH) / 2;
        const colLabel = wNum === 999 ? "FINAL GATE" : `WAVE ${colIdx + 1}`;
        nodes.push(`<text x="${x}" y="${padY + 4}" fill="#647189" font-size="10" font-weight="700" letter-spacing="1">${esc(colLabel)}</text>`);
        items.forEach((p, rowIdx) => {
            const y = startY + rowIdx * (nodeH + rowGap);
            pos.set(p.localId, { x, y, cx: x + colW / 2, cy: y + nodeH / 2 });
            const dotColor = p.isPremortem ? "#c084fc" : p.repository === "broker" ? "#22d3ee" : p.repository === "authenticator" ? "#fbbf24" : "#34d399";
            const shortTitle = p.title.length > 31 ? `${p.title.slice(0, 30)}…` : p.title;
            nodes.push(`<g class="dag-node" data-scroll-id="pbi-card-${esc(p.localId)}">
                <rect class="dag-node-rect" x="${x}" y="${y}" width="${colW}" height="${nodeH}" />
                <circle cx="${x + 16}" cy="${y + 22}" r="4.5" fill="${dotColor}" />
                <text x="${x + 28}" y="${y + 26}" fill="#f3f6fb" font-size="12" font-weight="700">${esc(p.localId)} · ${esc(p.repository)}</text>
                <text x="${x + 14}" y="${y + 50}" fill="#8f9bb3" font-size="11.5">${esc(shortTitle)}</text>
            </g>`);
        });
    });

    const edges = [];
    for (const [, items] of waves) {
        for (const p of items) {
            const to = pos.get(p.localId);
            if (!to) continue;
            for (const dep of p.dependsOn || []) {
                const from = pos.get(dep.id || dep);
                if (!from) continue;
                const x1 = from.x + colW;
                const y1 = from.cy;
                const x2 = to.x;
                const y2 = to.cy;
                const mid = (x1 + x2) / 2;
                edges.push(`<path class="dag-edge" d="M ${x1} ${y1} C ${mid} ${y1}, ${mid} ${y2}, ${x2 - 4} ${y2}" marker-end="url(#dagArrow)" />`);
            }
        }
    }

    return `<div class="dag-wrap">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
            <span class="eyebrow">EXECUTION DEPENDENCY GRAPH</span>
            <span class="muted" style="font-size:11.5px">Click any node to jump to its PBI card</span>
        </div>
        <svg class="dag-svg" viewBox="0 0 ${width} ${height}" xmlns="http://www.w3.org/2000/svg">
            <defs>
                <linearGradient id="dagGrad" gradientUnits="userSpaceOnUse" x1="0" y1="0" x2="${width}" y2="0">
                    <stop offset="0%" stop-color="#6366f1" />
                    <stop offset="100%" stop-color="#22d3ee" />
                </linearGradient>
                <marker id="dagArrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
                    <path d="M 0 1 L 10 5 L 0 9 z" fill="#22d3ee" />
                </marker>
            </defs>
            ${edges.join("")}
            ${nodes.join("")}
        </svg>
    </div>`;
}

export function renderPlanExplorer(detail, artifactsMap, activeSubTab, transcriptState) {
    const run = detail.run;
    const pbis = Array.isArray(detail.planData?.pbis) ? detail.planData.pbis : [];
    const tab = activeSubTab || "waves";
    const subagentCount = detail.usage?.subagentCount || undefined;

    const tabs = [
        ["waves", "Dependency DAG & Waves", pbis.length],
        ["narrative", "Plan Narrative"],
        ["reviews", "Review Rounds", detail.reviewRounds?.length || 0],
        ["transcripts", "Agent Transcripts", subagentCount],
        ["timeline", "Phase Events"],
    ];

    let content = "";
    if (tab === "transcripts") {
        content = renderTranscriptStudio(transcriptState);
    } else if (tab === "waves") {
        if (pbis.length === 0) {
            content = '<div class="empty-state">No structured PBIs in pbis.json.</div>';
        } else {
            const waves = groupPbisIntoWaves(pbis);
            const dagSvg = renderPlanDagSvg(waves);
            const waveCards = waves.map(([waveNum, items]) => {
                const label = waveNum === 999 ? "Final Gate · Post-Implementation Pre-Mortem" : `Wave ${waveNum + 1}`;
                const cards = items.map((p) => {
                    const deps = (p.dependsOn || []).map((d) => d.id || d);
                    const files = (p.files || []).map((f) => f.path || f);
                    const tests = (p.tests || []).map((t) => t.path || t);
                    const acs = (p.acceptanceCriteria || []).map((c) => c.criterion || c);
                    const askPayload = encodeURIComponent(JSON.stringify({
                        kind: "pbi",
                        title: `${p.localId}: ${p.title}`,
                        subtitle: `Repo: ${p.repository}`,
                        excerpt: JSON.stringify(p, null, 2).slice(0, 3500),
                        runId: run.id,
                    }));
                    return `<div class="pbi-card" id="pbi-card-${esc(p.localId)}">
                        <div class="pbi-card-head">
                            <div>
                                <div class="badge-row">
                                    <span class="badge green">${esc(p.localId)}</span>
                                    <span class="badge cyan">${esc(p.repository)}</span>
                                    ${p.isPremortem ? '<span class="badge violet">Pre-mortem</span>' : ""}
                                </div>
                                <h4>${esc(p.title)}</h4>
                            </div>
                            <button class="btn btn-violet btn-xs" data-ask-payload="${askPayload}">Ask</button>
                        </div>
                        <p class="muted" style="font-size:12.5px;margin:0">${esc(p.summary)}</p>
                        ${deps.length ? `<div style="font-size:12px" class="muted">Depends on: ${deps.map((d) => `<code>${esc(d)}</code>`).join(", ")}</div>` : ""}
                        ${acs.length ? `<details class="pbi-details"><summary>Acceptance criteria (${acs.length})</summary><ul>${acs.map((c) => `<li>${esc(c)}</li>`).join("")}</ul></details>` : ""}
                        ${(files.length || tests.length) ? `<details class="pbi-details"><summary>Files (${files.length}) &amp; tests (${tests.length})</summary><div style="margin-top:6px;display:flex;flex-direction:column;gap:3px">${files.map((f) => `<code>${esc(f)}</code>`).join("")}${tests.map((t) => `<code style="color:var(--emerald)">${esc(t)}</code>`).join("")}</div></details>` : ""}
                    </div>`;
                }).join("");
                return `<section class="wave-section"><div class="wave-header"><span>${esc(label)}</span><span class="wave-line"></span></div><div class="pbi-grid">${cards}</div></section>`;
            }).join("");
            content = dagSvg + waveCards;
        }
    } else if (tab === "narrative") {
        content = `<div class="glass-card"><div class="prose">${renderMarkdown(artifactsMap["plan.md"] || "_No plan.md saved._")}</div></div>`;
    } else if (tab === "reviews") {
        content = renderReviewRounds(detail.reviewRounds, run.id);
    } else {
        content = renderFlightTimeline(detail.events);
    }

    const pauseBanner = run.status === "paused"
        ? `<div class="next-action-card"><div><div class="eyebrow" style="color:var(--cyan)">ACTION NEEDED · APPROVE BACKLOG</div><div class="next-action-cmd">Resume workflow run ${esc(run.id)}</div></div><button class="btn btn-primary btn-sm" data-copy="Resume workflow run ${esc(run.id)}">Copy Resume Prompt</button></div>`
        : "";

    return `${pauseBanner}${renderSubTabs(tabs, tab)}${content}`;
}

export function renderCodeExplorer(detail, artifactsMap, activeSubTab, transcriptState) {
    const run = detail.run;
    const diffNames = (detail.artifacts || [])
        .map((a) => a.name)
        .filter((n) => /^diff-r\d+\.patch$/i.test(n))
        .sort()
        .reverse();
    const latestDiff = diffNames[0] ? (artifactsMap[diffNames[0]] || "") : "";
    const tab = activeSubTab || "diff";
    const subagentCount = detail.usage?.subagentCount || undefined;

    const tabs = [
        ["diff", "Code Diff"],
        ["transcripts", "Agent Transcripts", subagentCount],
        ["reviews", "Independent Review", detail.reviewRounds?.length || 0],
        ["preview", "PR Preview"],
        ["task", "Task Spec"],
        ["timeline", "Phase Events"],
    ];

    let content = "";
    if (tab === "transcripts") {
        content = renderTranscriptStudio(transcriptState);
    } else if (tab === "diff") {
        content = renderUnifiedDiff(latestDiff);
    } else if (tab === "reviews") {
        content = renderReviewRounds(detail.reviewRounds, run.id);
    } else if (tab === "preview") {
        content = `<div class="glass-card"><div class="prose">${renderMarkdown(artifactsMap["pr-preview.md"] || "_No pr-preview.md saved._")}</div></div>`;
    } else if (tab === "task") {
        content = `<div class="glass-card"><div class="prose">${renderMarkdown(artifactsMap["task.md"] || "_No task.md saved._")}</div></div>`;
    } else {
        content = renderFlightTimeline(detail.events);
    }

    return `${renderSubTabs(tabs, tab)}${content}`;
}

export function renderWatchExplorer(detail, artifactsMap, activeSubTab, transcriptState) {
    const watchFiles = (detail.artifacts || [])
        .map((a) => a.name)
        .filter((n) => /^watch-\d+\.md$/i.test(n))
        .sort();
    const tab = activeSubTab || "iterations";
    const subagentCount = detail.usage?.subagentCount || undefined;

    const tabs = [
        ["iterations", "Watch Iterations", watchFiles.length],
        ["transcripts", "Agent Transcripts", subagentCount],
        ["timeline", "Phase Events"],
    ];

    let content = "";
    if (tab === "transcripts") {
        content = renderTranscriptStudio(transcriptState);
    } else if (tab === "timeline") {
        content = renderFlightTimeline(detail.events);
    } else {
        content = watchFiles.length > 0
            ? watchFiles.map((f) => `<div class="review-card"><div class="prose wide">${renderMarkdown(artifactsMap[f] || "")}</div></div>`).join("")
            : '<div class="empty-state">No watch iterations recorded yet.</div>';
    }

    return `${renderSubTabs(tabs, tab)}${content}`;
}

function renderStageDonutSvg(stages, totalCredits, totalDurationMs) {
    const colors = { "sf-design": "#c084fc", "sf-plan": "#22d3ee", "sf-code": "#34d399", "sf-watch": "#fbbf24" };
    const useCredits = totalCredits > 0;
    const total = useCredits ? totalCredits : Math.max(totalDurationMs, 1);
    const radius = 58;
    const circ = 2 * Math.PI * radius;
    let offset = 0;

    const arcs = stages.map((st) => {
        const val = useCredits ? st.totalCredits : st.totalDurationMs;
        const frac = total > 0 ? val / total : 0;
        const len = frac * circ;
        const arc = len > 0.5
            ? `<circle cx="76" cy="76" r="${radius}" fill="none" stroke="${colors[st.workflow] || "#6366f1"}" stroke-width="15" stroke-dasharray="${len.toFixed(2)} ${(circ - len).toFixed(2)}" stroke-dashoffset="${(-offset).toFixed(2)}" stroke-linecap="butt" />`
            : "";
        offset += len;
        return arc;
    }).join("");

    const legend = stages.map((st) => `
        <div class="donut-leg-row">
            <span><span class="donut-swatch" style="background:${colors[st.workflow] || "#6366f1"}"></span><strong>${esc(st.workflow)}</strong></span>
            <span class="muted tabular-nums">${useCredits ? formatCredits(st.totalCredits) : formatDuration(st.totalDurationMs)} (${useCredits ? st.creditSharePct : st.timeSharePct}%)</span>
        </div>
    `).join("");

    return `<div class="donut-wrap">
        <svg width="152" height="152" viewBox="0 0 152 152">
            <g transform="rotate(-90 76 76)">
                <circle cx="76" cy="76" r="${radius}" fill="none" stroke="rgba(148,163,184,0.12)" stroke-width="15" />
                ${arcs}
            </g>
            <text x="76" y="73" text-anchor="middle" fill="var(--text-primary)" font-size="18" font-weight="700">${esc(useCredits ? `${totalCredits.toFixed(0)} cr` : formatDuration(totalDurationMs))}</text>
            <text x="76" y="91" text-anchor="middle" fill="var(--text-tertiary)" font-size="10.5">${useCredits ? "AI CREDITS" : "WALL TIME"}</text>
        </svg>
        <div class="donut-legend">${legend}</div>
    </div>`;
}

export function renderAnalyticsView(analytics, runs) {
    if (!analytics) return '<div class="empty-state">Loading analytics...</div>';
    const bars = (analytics.stages || []).map((st) => `
        <div class="stage-bar-row">
            <strong>${esc(st.workflow)}</strong>
            <div class="bar-track"><div class="bar-fill" style="width:${Math.max(st.runs ? 5 : 0, st.creditSharePct || st.timeSharePct)}%"></div></div>
            <span class="muted tabular-nums">${plural(st.runs, "run")} · ${formatDuration(st.totalDurationMs)}${st.totalCredits > 0 ? ` · ${formatCredits(st.totalCredits)}` : ""}</span>
        </div>
    `).join("");

    const rows = (runs || []).slice(0, 25).map((r) => `
        <tr style="cursor:pointer" data-jump-run="${esc(r.id)}">
            <td><strong>${esc(r.displayTitle || r.workflow)}</strong><div class="muted" style="font-size:11.5px"><code>${esc(r.id.slice(0, 8))}</code> · ${esc(r.workflow)}</div></td>
            <td>${statusBadge(r.status)}</td>
            <td>${esc(r.repo || "—")}</td>
            <td class="tabular-nums">${r.usage?.subagentCount ? plural(r.usage.subagentCount, "agent") : "—"}</td>
            <td class="tabular-nums">${r.usage?.totalCredits ? formatCredits(r.usage.totalCredits) : "—"}</td>
            <td class="tabular-nums">${formatDuration(r.durationMs || 0)}</td>
        </tr>
    `).join("");

    return `<div class="page-header">
        <span class="eyebrow">WORKSPACE TELEMETRY</span>
        <h1>Run Scorecard &amp; Autonomous Convergence</h1>
        <p class="page-subtitle">Aggregated across ${plural(analytics.totalRuns, "Dynamic Workflow run")} and ${plural(analytics.totalSubagents || 0, "specialist subagent")} on this DevBox.</p>
    </div>
    <div class="metric-strip">
        <div class="metric-cell"><span class="metric-k">TOTAL AI CREDITS</span><span class="metric-v tabular-nums">${formatCredits(analytics.totalCredits || 0)}</span><span class="metric-sub">${plural(analytics.totalSubagents || 0, "specialist subagent")}</span></div>
        <div class="metric-cell"><span class="metric-k">TOTAL RUNS</span><span class="metric-v tabular-nums">${analytics.totalRuns}</span><span class="metric-sub">${analytics.completedRuns} completed · ${analytics.failedRuns} failed</span></div>
        <div class="metric-cell"><span class="metric-k">TOTAL WALL TIME</span><span class="metric-v tabular-nums">${formatDuration(analytics.totalDurationMs)}</span><span class="metric-sub">All 4 workflows</span></div>
        <div class="metric-cell"><span class="metric-k">LIVE STATUS</span><span class="metric-v tabular-nums">${analytics.activeRuns} active</span><span class="metric-sub">${analytics.pausedRuns} awaiting approval</span></div>
    </div>
    <div class="analytics-grid">
        <div class="glass-card">
            <div class="card-head"><h3>Distribution by Stage</h3></div>
            ${renderStageDonutSvg(analytics.stages || [], analytics.totalCredits || 0, analytics.totalDurationMs || 0)}
        </div>
        <div class="glass-card">
            <div class="card-head"><h3>Stage Breakdown</h3></div>
            <div class="stage-bars">${bars}</div>
        </div>
    </div>
    <div class="glass-card">
        <div class="card-head"><h3>Recent Runs</h3></div>
        <div class="prose wide">
            <table>
                <thead><tr><th>Run</th><th>Status</th><th>Repo</th><th>Subagents</th><th>Credits</th><th>Duration</th></tr></thead>
                <tbody>${rows || '<tr><td colspan="6" class="muted">No runs recorded yet.</td></tr>'}</tbody>
            </table>
        </div>
    </div>`;
}
