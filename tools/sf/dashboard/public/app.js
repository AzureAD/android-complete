// Copyright (c) Microsoft Corporation. All rights reserved.

import {
    renderAnalyticsView,
    renderCodeExplorer,
    renderDesignExplorer,
    renderPlanExplorer,
    renderScorecardStrip,
    renderWatchExplorer,
    statusBadge,
    verdictBadge,
} from "./explorers.js";
import { esc, formatDuration, plural, renderMarkdown } from "./markdown.js";
import { renderCommandPalette } from "./palette.js";
import { renderQaDrawer } from "./qa-drawer.js";

const STAGE_ORDER = [
    { wf: "sf-design", num: 1, short: "Design", title: "Design" },
    { wf: "sf-plan", num: 2, short: "Plan", title: "Plan" },
    { wf: "sf-code", num: 3, short: "Code", title: "Code" },
    { wf: "sf-watch", num: 4, short: "Watch", title: "Watch PRs" },
];

const state = {
    nav: "features",
    search: "",
    features: [],
    featuresLoading: false,
    featureError: null,
    selectedFeatureId: null,
    selectedFeatureStage: null,
    selectedFeatureStageRunId: null,
    runs: [],
    featureGroups: [],
    selectedGroupKey: null,
    selectedLocalStage: null,
    selectedRunId: null,
    runDetails: new Map(),
    artifactsCache: new Map(),
    activeSubTab: null,
    analytics: null,
    worktrees: [],
    transcript: {
        runId: null,
        agentId: null,
        data: null,
        loading: false,
        filter: "all",
        search: "",
    },
    palette: {
        open: false,
        query: "",
        selectedIdx: 0,
        visible: [],
    },
    qa: {
        open: false,
        scopeKey: "workspace",
        scopeLabel: "Workspace",
        runId: undefined,
        featureId: undefined,
        contextHint: "general",
        pinned: null,
        entries: [],
        loading: false,
        error: "",
    },
};

function toast(msg) {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.style.display = "block";
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { el.style.display = "none"; }, 2200);
}

async function copyText(text, label = "Copied to clipboard") {
    try {
        await navigator.clipboard.writeText(text);
        toast(label);
    } catch {
        toast("Copy failed — select text manually");
    }
}

function stageDisplay(stage) {
    const map = {
        "needs-design": ["Needs Design", "amber"],
        "design-in-review": ["Design Review", "violet"],
        "needs-plan": ["Needs Plan", "amber"],
        "ready-to-code": ["Ready to Code", "blue"],
        "watching-prs": ["Watching PRs", "cyan"],
        "complete": ["Complete", "green"],
    };
    return map[stage] || [stage, ""];
}

function formatCreditsShort(c) {
    const v = Number(c || 0);
    if (!Number.isFinite(v) || v <= 0) return "";
    return v >= 100 ? `${v.toFixed(1)} cr` : `${v.toFixed(2)} cr`;
}

function getSelectedLocalGroup() {
    if (state.featureGroups.length === 0) return null;
    if (state.selectedGroupKey) {
        const found = state.featureGroups.find((g) => g.key === state.selectedGroupKey);
        if (found) return found;
    }
    return state.featureGroups[0];
}

function getActiveLocalStageAndRun(group) {
    if (!group) return { stage: "sf-design", stageRuns: [], activeRun: null };
    const stage = state.selectedLocalStage || group.latestWorkflow || "sf-design";
    const stageRuns = group.stages?.[stage] || [];
    const activeRun = stageRuns.find((r) => r.id === state.selectedRunId) || stageRuns[0] || null;
    return { stage, stageRuns, activeRun };
}

function currentQaScope() {
    if (state.nav === "runs") {
        const group = getSelectedLocalGroup();
        const { activeRun } = getActiveLocalStageAndRun(group);
        const fallbackRun = activeRun || (group ? state.runs.find((r) => group.runIds.includes(r.id)) : null);
        if (fallbackRun) {
            return {
                scopeKey: `run:${fallbackRun.id}`,
                scopeLabel: `${fallbackRun.workflow} · ${fallbackRun.id.slice(0, 8)}`,
                runId: fallbackRun.id,
                featureId: fallbackRun.featureId ? Number(fallbackRun.featureId) : undefined,
                contextHint: "run",
            };
        }
    }
    if (state.nav === "features" && state.selectedFeatureId) {
        return {
            scopeKey: `feature:${state.selectedFeatureId}`,
            scopeLabel: `Feature AB#${state.selectedFeatureId}`,
            runId: undefined,
            featureId: state.selectedFeatureId,
            contextHint: "feature",
        };
    }
    return { scopeKey: "workspace", scopeLabel: "Workspace", runId: undefined, featureId: undefined, contextHint: "general" };
}

async function syncQaScope(forceFetch = false) {
    const next = currentQaScope();
    const changed = next.scopeKey !== state.qa.scopeKey;
    Object.assign(state.qa, next);
    if (!state.qa.open) return;
    if (changed || forceFetch) {
        state.qa.loading = true;
        state.qa.error = "";
        renderQaDrawer(state.qa);
        try {
            const res = await fetch(`/api/qa?scope=${encodeURIComponent(state.qa.scopeKey)}`);
            const data = await res.json();
            state.qa.entries = data.entries || [];
        } catch (err) {
            state.qa.error = String(err);
        } finally {
            state.qa.loading = false;
            renderQaDrawer(state.qa);
        }
    } else {
        renderQaDrawer(state.qa);
    }
}

async function openQaWithPayload(pinned = null, explicitRunId = undefined) {
    state.qa.open = true;
    state.qa.pinned = pinned;
    const scope = currentQaScope();
    if (explicitRunId) {
        scope.scopeKey = `run:${explicitRunId}`;
        scope.runId = explicitRunId;
        scope.scopeLabel = `Run ${explicitRunId.slice(0, 8)}`;
    }
    Object.assign(state.qa, scope);
    await syncQaScope(true);
    document.getElementById("qa-input")?.focus();
}

async function submitQaQuestion(questionText) {
    const q = questionText.trim();
    if (!q) return;
    state.qa.error = "";
    const res = await fetch("/api/qa/ask", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
            scopeKey: state.qa.scopeKey,
            question: q,
            runId: state.qa.runId,
            featureId: state.qa.featureId,
            pinnedContext: state.qa.pinned,
        }),
    });
    const data = await res.json();
    if (!res.ok) {
        state.qa.error = data.error || "Failed to ask Copilot";
        renderQaDrawer(state.qa);
        return;
    }
    state.qa.entries = data.entries || [];
    state.qa.pinned = null;
    renderQaDrawer(state.qa);
}

async function loadTranscript(runId, agentId = null) {
    if (!runId) return;
    state.transcript.runId = runId;
    state.transcript.agentId = agentId;
    state.transcript.loading = true;
    renderMain();
    try {
        const qs = agentId ? `?agentId=${encodeURIComponent(agentId)}` : "";
        const res = await fetch(`/api/runs/${encodeURIComponent(runId)}/transcript${qs}`);
        state.transcript.data = res.ok ? await res.json() : null;
        if (state.transcript.data?.selectedAgentId) {
            state.transcript.agentId = state.transcript.data.selectedAgentId;
        }
    } catch {
        state.transcript.data = null;
    } finally {
        state.transcript.loading = false;
        renderMain();
    }
}

async function ensureRunLoaded(runId) {
    const res = await fetch(`/api/runs/${encodeURIComponent(runId)}`);
    if (!res.ok) return null;
    const detail = await res.json();
    state.runDetails.set(runId, detail);

    const toFetch = (detail.artifacts || [])
        .map((a) => a.name)
        .filter((n) => /^(review-brief\.md|design\.md|evidence\.md|plan\.md|pr-preview\.md|task\.md|diff-r\d+\.patch|watch-\d+\.md)$/i.test(n));

    await Promise.all(toFetch.map(async (name) => {
        const key = `${runId}:${name}`;
        if (state.artifactsCache.has(key)) return;
        const artRes = await fetch(`/api/runs/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(name)}`);
        if (artRes.ok) {
            const art = await artRes.json();
            state.artifactsCache.set(key, art.content || "");
        }
    }));
    return detail;
}

function artifactsMapFor(runId) {
    const map = {};
    const prefix = `${runId}:`;
    for (const [k, v] of state.artifactsCache.entries()) {
        if (k.startsWith(prefix)) map[k.slice(prefix.length)] = v;
    }
    return map;
}

function renderSidebar() {
    document.getElementById("nav-count-features").textContent = String(state.features.length);
    document.getElementById("nav-count-runs").textContent = String(state.featureGroups.length);
    document.getElementById("nav-count-analytics").textContent = String(state.runs.length);
    document.getElementById("nav-count-worktrees").textContent = String(state.worktrees.length);

    document.querySelectorAll(".rail-item").forEach((btn) => {
        btn.classList.toggle("active", btn.dataset.nav === state.nav);
    });

    const q = state.search.trim().toLowerCase();
    const listEl = document.getElementById("sidebar-list");
    const labelEl = document.getElementById("sidebar-list-label");

    if (state.nav === "runs") {
        labelEl.textContent = "LOCAL FEATURES";
        const activeGroup = getSelectedLocalGroup();
        const items = state.featureGroups.filter((g) => {
            if (!q) return true;
            const hay = `${g.title} ${g.featureId || ""} ${(g.repos || []).join(" ")} ${(g.runIds || []).join(" ")}`.toLowerCase();
            return hay.includes(q);
        });
        listEl.innerHTML = items.length === 0
            ? '<div class="muted" style="padding:10px;font-size:12px">No local features match.</div>'
            : items.map((g) => {
                const dotCls = g.status === "running" ? "blue" : g.status === "completed" ? "green" : g.status === "failed" ? "red" : "";
                const pills = STAGE_ORDER.map((s) => {
                    const list = g.stages?.[s.wf] || [];
                    const latest = list[0];
                    const cls = !latest ? "" : latest.status === "completed" ? "done" : latest.status === "running" ? "running" : latest.status === "failed" ? "failed" : "paused";
                    const countSuffix = list.length > 1 ? ` ×${list.length}` : "";
                    return `<span class="phase-pill ${cls}">${esc(s.short)}${countSuffix}</span>`;
                }).join("");
                const cr = formatCreditsShort(g.totalCredits);
                return `<button class="rail-row ${activeGroup && g.key === activeGroup.key ? "selected" : ""}" data-select-group="${esc(g.key)}">
                    <span class="dot ${dotCls}"></span>
                    <span class="rail-row-body">
                        <span class="rail-row-title">${esc(g.title)}</span>
                        <span class="phase-pills">${pills}</span>
                        <span class="rail-row-meta">
                            ${g.featureId ? `<span class="rail-tag">AB#${esc(g.featureId)}</span><span>·</span>` : ""}
                            <span>${plural(g.runCount, "run")}</span>
                            ${g.totalDurationMs ? `<span class="tabular-nums">· ${esc(formatDuration(g.totalDurationMs))}</span>` : ""}
                            ${cr ? `<span class="tabular-nums">· ${esc(cr)}</span>` : ""}
                        </span>
                    </span>
                </button>`;
            }).join("");
        return;
    }

    labelEl.textContent = "SHARED FEATURES";
    const feats = state.features.filter((f) =>
        !q || `ab#${f.featureId} ${f.title} ${f.stage} ${f.areaPath || ""}`.toLowerCase().includes(q),
    );
    listEl.innerHTML = feats.length === 0
        ? '<div class="muted" style="padding:10px;font-size:12px">No features loaded. Enter an ADO Feature # above.</div>'
        : feats.map((f) => {
            const [stLabel] = stageDisplay(f.stage);
            const dotCls = f.stage === "complete" ? "green" : f.stage === "watching-prs" ? "blue" : "";
            return `<button class="rail-row ${f.featureId === state.selectedFeatureId && state.nav === "features" ? "selected" : ""}" data-select-feature="${f.featureId}">
                <span class="dot ${dotCls}"></span>
                <span class="rail-row-body">
                    <span class="rail-row-title">${esc(f.title)}</span>
                    <span class="rail-row-meta">
                        <span class="rail-tag">AB#${f.featureId}</span>
                        <span>· ${esc(stLabel)}</span>
                        ${f.children.length ? `<span>· ${plural(f.children.length, "PBI")}</span>` : ""}
                    </span>
                </span>
            </button>`;
        }).join("");
}

function summarizeStageNode(stageMeta, stageRuns) {
    if (!stageRuns || stageRuns.length === 0) {
        return { cls: "", orb: String(stageMeta.num), detail: "Pending" };
    }
    const latest = stageRuns[0];
    const m = latest.inferredMetrics || latest.metrics || {};
    const cls = latest.status === "running" ? "active"
        : latest.status === "failed" ? "failed"
        : latest.status === "paused" ? "paused"
        : "done";
    const orb = cls === "done" ? "✓" : cls === "failed" ? "!" : String(stageMeta.num);
    const totalMs = stageRuns.reduce((sum, r) => sum + (r.durationMs || 0), 0);

    let detail = "";
    if (stageRuns.length > 1) {
        detail = `${plural(stageRuns.length, "run")}${totalMs ? ` · ${formatDuration(totalMs)}` : ""}`;
    } else if (stageMeta.wf === "sf-design") {
        detail = `${m.verdict || latest.status}${latest.durationMs ? ` · ${formatDuration(latest.durationMs)}` : ""}`;
    } else if (stageMeta.wf === "sf-plan") {
        const left = m.pbiCount ? plural(m.pbiCount, "PBI") : (m.verdict || latest.status);
        detail = `${left}${latest.durationMs ? ` · ${formatDuration(latest.durationMs)}` : ""}`;
    } else if (stageMeta.wf === "sf-code") {
        const left = m.changedFilesCount ? plural(m.changedFilesCount, "file") : (m.verdict || latest.status);
        detail = `${left}${latest.durationMs ? ` · ${formatDuration(latest.durationMs)}` : ""}`;
    } else {
        detail = `${m.verdict || latest.status}${latest.durationMs ? ` · ${formatDuration(latest.durationMs)}` : ""}`;
    }
    return { cls, orb, detail };
}

function renderPhaseRunPicker(stageRuns, activeRunId, attrName) {
    if (!stageRuns || stageRuns.length <= 1) return "";
    return `<div class="run-picker-strip">
        <span class="run-picker-label">${plural(stageRuns.length, "run")} in this phase</span>
        ${stageRuns.map((r, idx) => {
            const m = r.inferredMetrics || r.metrics || {};
            const dotCls = r.status === "running" ? "blue" : r.status === "completed" ? "green" : r.status === "failed" ? "red" : "";
            const label = r.pbiId ? `AB#${r.pbiId}` : r.branch ? r.branch.replace(/^sf\//, "") : `Run ${stageRuns.length - idx}`;
            return `<button class="run-picker-btn ${r.id === activeRunId ? "active" : ""}" data-${attrName}="${esc(r.id)}">
                <span class="dot ${dotCls}"></span>
                <span>${esc(label)}</span>
                ${r.repo ? `<span class="muted">· ${esc(r.repo)}</span>` : ""}
                ${m.verdict ? `<span class="muted">· ${esc(m.verdict)}</span>` : ""}
                ${r.durationMs ? `<span class="muted tabular-nums">· ${esc(formatDuration(r.durationMs))}</span>` : ""}
            </button>`;
        }).join("")}
    </div>`;
}

function renderEmptyPhaseCard(group, wf) {
    const meta = STAGE_ORDER.find((s) => s.wf === wf) || { title: wf };
    const designRun = group.stages?.["sf-design"]?.[0];
    const planRun = group.stages?.["sf-plan"]?.[0];
    const codeRunWithPr = (group.stages?.["sf-code"] || []).find((r) => r.prUrl);
    const primaryRepo = group.repos?.[0] || "common";

    let hint = `No <code>${esc(wf)}</code> run has been executed for this feature yet.`;
    let cmd = "";

    if (wf === "sf-design") {
        cmd = group.featureId ? `/sf-design featureId:${group.featureId}` : `/sf-design prompt:"${group.title}" repositories:["${primaryRepo}"]`;
    } else if (wf === "sf-plan") {
        if (group.featureId) cmd = `/sf-plan featureId:${group.featureId}`;
        else if (designRun?.artifactDir) cmd = `/sf-plan designPath:"${designRun.artifactDir}\\design.md"`;
        else cmd = `/sf-plan prompt:"${group.title}"`;
    } else if (wf === "sf-code") {
        const spec = designRun?.artifactDir ? `${designRun.artifactDir}\\design.md` : planRun?.artifactDir ? `${planRun.artifactDir}\\plan.md` : "";
        cmd = spec
            ? `/sf-code repository:${primaryRepo} specPath:"${spec}"`
            : `/sf-code repository:${primaryRepo} prompt:"${group.title}"`;
    } else if (wf === "sf-watch") {
        if (codeRunWithPr?.prUrl) {
            cmd = `/sf-watch prUrl:${codeRunWithPr.prUrl}`;
        } else {
            hint = `No PR has been published for this feature yet (previous code runs were local-only). Once a PR is opened, watch CI and review threads with <code>/sf-watch</code>.`;
            cmd = `/sf-watch prUrl:<pull-request-url>`;
        }
    }

    return `<div class="glass-card">
        <span class="eyebrow">PHASE NOT RUN YET</span>
        <h2 style="margin:6px 0 8px;font-size:18px">${esc(meta.title)}</h2>
        <p class="muted" style="margin-bottom:14px">${hint}</p>
        ${cmd ? `<div class="next-action-card" style="margin-bottom:0">
            <div>
                <div class="eyebrow" style="color:var(--cyan)">LAUNCH ${esc(wf.toUpperCase())} IN COPILOT CHAT</div>
                <div class="next-action-cmd">${esc(cmd)}</div>
            </div>
            <button class="btn btn-primary btn-sm" data-copy="${esc(cmd)}">Copy Command</button>
        </div>` : ""}
    </div>`;
}

function renderRunExplorerForWorkflow(wf, det, map) {
    return wf === "sf-design" ? renderDesignExplorer(det, map, state.activeSubTab, state.transcript)
        : wf === "sf-plan" ? renderPlanExplorer(det, map, state.activeSubTab, state.transcript)
        : wf === "sf-code" ? renderCodeExplorer(det, map, state.activeSubTab, state.transcript)
        : renderWatchExplorer(det, map, state.activeSubTab, state.transcript);
}

function renderFeatureView() {
    const stageEl = document.getElementById("stage-content");
    if (state.features.length === 0) {
        if (state.featuresLoading) {
            stageEl.innerHTML = `<div class="glass-card empty-state">
                <span class="dot blue" style="margin-right:8px"></span>
                Syncing shared team features from Azure DevOps...
                <div class="muted" style="margin-top:8px;font-size:12px">Local Features, Analytics, and Worktrees are ready now in the sidebar.</div>
            </div>`;
            return;
        }
        const note = state.featureError ? `<div class="callout amber" style="margin-top:14px">${esc(state.featureError)}</div>` : "";
        stageEl.innerHTML = `<div class="glass-card">
            <span class="eyebrow">TEAM FEATURES</span>
            <h1 style="margin:6px 0 8px;font-size:20px">No Shared Features Loaded Yet</h1>
            <p class="muted">Enter any ADO Feature ID in the top bar (for example <code>3755243</code>) or press <kbd>Ctrl K</kbd> to jump straight to your local features.</p>
            ${note}
        </div>`;
        return;
    }

    if (!state.selectedFeatureId || !state.features.some((f) => f.featureId === state.selectedFeatureId)) {
        state.selectedFeatureId = state.features[0].featureId;
    }
    const f = state.features.find((item) => item.featureId === state.selectedFeatureId);
    const activeStage = state.selectedFeatureStage;
    const stageLabel = activeStage ? (STAGE_ORDER.find((s) => s.wf === activeStage)?.title || activeStage) : "Overview";
    document.getElementById("topbar-crumb").textContent = `Team Features / AB#${f.featureId} / ${stageLabel}`;

    const [stLabel, stColor] = stageDisplay(f.stage);
    const featureRuns = state.runs.filter((r) => String(r.featureId) === String(f.featureId));
    const runsFor = (wf) => featureRuns.filter((r) => r.workflow === wf);

    const order = ["needs-design", "design-in-review", "needs-plan", "ready-to-code", "watching-prs", "complete"];
    const idx = order.indexOf(f.stage);

    const stages = [
        { wf: "sf-design", num: 1, title: "Design", done: idx > 1 || runsFor("sf-design").some((r) => r.status === "completed"), active: idx <= 1, detail: f.designPrs.length ? `PR !${f.designPrs[0].prNumber}` : (runsFor("sf-design").length ? plural(runsFor("sf-design").length, "local run") : "Pending") },
        { wf: "sf-plan", num: 2, title: "Plan", done: idx > 2 || runsFor("sf-plan").some((r) => r.status === "completed"), active: idx === 2, detail: f.children.length ? plural(f.children.length, "PBI") : (runsFor("sf-plan").length ? plural(runsFor("sf-plan").length, "local run") : "Pending") },
        { wf: "sf-code", num: 3, title: "Code", done: idx > 3 || runsFor("sf-code").some((r) => r.status === "completed"), active: idx === 3, detail: runsFor("sf-code").length ? `${plural(runsFor("sf-code").length, "run")} · ${f.readyPbis.length} ready` : `${f.readyPbis.length} ready` },
        { wf: "sf-watch", num: 4, title: "Watch PRs", done: f.stage === "complete", active: f.stage === "watching-prs", detail: plural(f.openCodePrs.length, "open PR") },
    ];

    const trackHtml = `<div class="pipeline-rail">
        ${stages.map((s) => `<button class="pipe-node ${s.done ? "done" : ""} ${s.active ? "active" : ""} ${activeStage === s.wf ? "selected" : ""}" data-feature-stage="${s.wf}">
            <div class="pipe-node-top">
                <span class="pipe-orb">${s.done ? "✓" : s.num}</span>
                <small>${esc(s.detail)}</small>
            </div>
            <strong>${s.title}</strong>
            <div class="pipe-bar"><div class="pipe-bar-fill"></div></div>
        </button>`).join("")}
    </div>`;

    const nextActionHtml = f.stage !== "complete"
        ? `<div class="next-action-card">
            <div>
                <div class="eyebrow" style="color:var(--cyan)">NEXT STEP · LAUNCH IN COPILOT CHAT</div>
                <div class="next-action-cmd">${esc(f.nextCommand)}</div>
            </div>
            <button class="btn btn-primary btn-sm" data-copy="${esc(f.nextCommand)}">Copy Command</button>
        </div>`
        : `<div class="callout blue"><strong>Feature complete:</strong> ${esc(f.summary)}</div>`;

    const pbisHtml = f.children.length > 0
        ? `<div class="pbi-grid">${f.children.map((c) => {
            const badge = c.isDone ? '<span class="badge green">Done</span>'
                : c.isReady ? '<span class="badge blue">Ready</span>'
                : '<span class="badge amber">Waiting</span>';
            const codeCmd = `/sf-code pbiId:${c.id}${c.repository ? " repository:" + c.repository : ""}`;
            const prs = c.linkedPrs.map((p) => `<div style="font-size:12px;display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap">
                <span><a href="${esc(p.url)}" target="_blank" rel="noopener">PR !${p.prNumber} ↗</a> <span class="badge">${esc(p.state)}</span></span>
                <button class="btn btn-surface btn-xs" data-copy="/sf-watch prUrl:${esc(p.url)}">Copy /sf-watch</button>
            </div>`).join("");
            const askPayload = encodeURIComponent(JSON.stringify({ kind: "pbi", title: `AB#${c.id}: ${c.title}`, subtitle: `State: ${c.state} · Repo: ${c.repository || "?"}` }));
            return `<div class="pbi-card">
                <div class="pbi-card-head">
                    <div>
                        <div class="badge-row">
                            <span class="badge">AB#${c.id}</span>
                            ${c.repository ? `<span class="badge cyan">${esc(c.repository)}</span>` : ""}
                            ${badge}
                        </div>
                        <h4>${esc(c.title)}</h4>
                    </div>
                    <button class="btn btn-violet btn-xs" data-ask-payload="${askPayload}">Ask</button>
                </div>
                <div class="muted" style="font-size:12px">${esc(c.state)}${c.assignedTo ? ` · ${esc(c.assignedTo)}` : ""}${c.predecessorIds.length ? ` · Depends on ${c.predecessorIds.map((id) => "AB#" + id).join(", ")}` : ""}</div>
                ${prs}
                ${!c.isDone && c.linkedPrs.length === 0 ? `<div><button class="btn btn-surface btn-xs" data-copy="${esc(codeCmd)}">Copy /sf-code</button></div>` : ""}
            </div>`;
        }).join("")}</div>`
        : '<div class="muted" style="font-size:13px">No child PBIs created under this Feature yet.</div>';

    const requirementsCard = (f.description || f.acceptanceCriteria)
        ? `<div class="glass-card">
            <div class="card-head"><h3>Requirements &amp; Scope (ADO)</h3></div>
            ${f.description ? `<div class="prose">${renderMarkdown(f.description.slice(0, 4000))}</div>` : ""}
            ${f.acceptanceCriteria ? `<h4 style="margin:14px 0 6px;font-size:13px">Acceptance Criteria</h4><div class="prose">${renderMarkdown(f.acceptanceCriteria.slice(0, 3000))}</div>` : ""}
        </div>`
        : "";

    const rightRail = `<div class="glass-card">
        <div class="card-head"><h3>Feature Details</h3></div>
        <div class="kv-list">
            <div class="kv-row"><span class="kv-k">Work Item</span><span class="kv-v"><a href="${esc(f.adoUrl || "#")}" target="_blank" rel="noopener">AB#${f.featureId} ↗</a></span></div>
            <div class="kv-row"><span class="kv-k">ADO State</span><span class="kv-v">${esc(f.state)}</span></div>
            <div class="kv-row"><span class="kv-k">Owner</span><span class="kv-v">${esc(f.assignedTo || "Unassigned")}</span></div>
            ${f.areaPath ? `<div class="kv-row"><span class="kv-k">Area</span><span class="kv-v" style="font-size:11.5px">${esc(f.areaPath)}</span></div>` : ""}
            ${f.iterationPath ? `<div class="kv-row"><span class="kv-k">Iteration</span><span class="kv-v" style="font-size:11.5px">${esc(f.iterationPath)}</span></div>` : ""}
        </div>
        ${f.tags?.length ? `<div class="badge-row" style="margin-top:12px;padding-top:10px;border-top:1px solid var(--border-subtle)">${f.tags.map((t) => `<span class="badge">${esc(t)}</span>`).join("")}</div>` : ""}
    </div>
    <div class="glass-card">
        <div class="card-head"><h3>Design PRs</h3></div>
        ${f.designPrs.length > 0
            ? f.designPrs.map((p) => `<div style="margin-bottom:8px;font-size:12.5px"><a href="${esc(p.url)}" target="_blank" rel="noopener">AuthLibrariesApiReview !${p.prNumber} ↗</a> <span class="badge">${esc(p.state)}</span></div>`).join("")
            : '<div class="muted" style="font-size:12.5px">No linked AuthLibrariesApiReview PR yet.</div>'}
    </div>
    <div class="glass-card">
        <div class="card-head"><h3>Local Runs (${featureRuns.length})</h3></div>
        ${featureRuns.length > 0
            ? featureRuns.map((r) => `<button class="rail-row" style="padding:7px 8px" data-jump-run="${esc(r.id)}"><span class="dot ${r.status === "completed" ? "green" : "blue"}"></span><span class="rail-row-body"><span class="rail-row-title">${esc(r.workflow)}</span><span class="rail-row-meta">${esc(r.status)} · ${esc(formatDuration(r.durationMs || 0))}</span></span></button>`).join("")
            : '<div class="muted" style="font-size:12.5px">No local runs recorded for this feature on this DevBox.</div>'}
    </div>`;

    let mainArea = "";
    if (activeStage) {
        const stageRuns = runsFor(activeStage);
        const stageRun = stageRuns.find((r) => r.id === state.selectedFeatureStageRunId) || stageRuns[0] || null;
        const backBar = `<div class="stage-mode-bar">
            <button class="btn btn-surface btn-sm" data-feature-overview>← Feature Overview</button>
            <span class="muted" style="font-size:12px">Viewing <strong>${esc(stageLabel)}</strong> phase${stageRuns.length ? ` (${plural(stageRuns.length, "local run")})` : ""}</span>
        </div>`;

        if (stageRun) {
            const det = state.runDetails.get(stageRun.id);
            if (!det) {
                mainArea = `${backBar}<div class="glass-card empty-state">Loading ${esc(stageLabel)} artifacts...</div>`;
                void ensureRunLoaded(stageRun.id).then(() => renderMain());
            } else {
                const map = artifactsMapFor(stageRun.id);
                mainArea = backBar
                    + renderPhaseRunPicker(stageRuns, stageRun.id, "feature-stage-run")
                    + renderScorecardStrip(det.run, det)
                    + renderRunExplorerForWorkflow(activeStage, det, map);
            }
        } else {
            mainArea = `${backBar}<div class="glass-card">
                <span class="eyebrow">NO LOCAL ${esc(activeStage.toUpperCase())} RUN ON THIS DEVBOX</span>
                <h2 style="margin:6px 0 8px;font-size:17px">${esc(stageLabel)}</h2>
                <p class="muted">No local <code>${esc(activeStage)}</code> run is recorded in SQLite for AB#${f.featureId} on this machine.</p>
            </div>`;
        }
    } else {
        mainArea = `<div class="feature-grid">
            <div>
                <div class="glass-card">
                    <div class="card-head"><h3>Child PBIs &amp; Pull Requests (${f.children.length})</h3></div>
                    ${pbisHtml}
                </div>
                ${requirementsCard}
            </div>
            <div>${rightRail}</div>
        </div>`;
    }

    stageEl.innerHTML = `<div class="page-header">
        <div class="page-header-top">
            <div style="min-width:0;flex:1">
                <div class="badge-row" style="margin-bottom:6px">
                    <span class="badge ${stColor}">${esc(stLabel)}</span>
                    <span class="badge">AB#${f.featureId}</span>
                    <span class="muted" style="font-size:12px">${esc(f.state)}</span>
                </div>
                <h1>${esc(f.title)}</h1>
                <p class="page-subtitle">${esc(f.summary)}</p>
            </div>
            <div class="page-actions">
                ${f.adoUrl ? `<a class="btn btn-surface btn-sm" href="${esc(f.adoUrl)}" target="_blank" rel="noopener">Open in ADO ↗</a>` : ""}
            </div>
        </div>
    </div>
    ${trackHtml}
    ${nextActionHtml}
    ${mainArea}`;
}

function renderRunView() {
    const stageEl = document.getElementById("stage-content");
    if (state.featureGroups.length === 0) {
        stageEl.innerHTML = `<div class="glass-card"><span class="eyebrow">LOCAL FEATURES</span><h1 style="margin:6px 0 8px;font-size:20px">No Local Features Recorded Yet</h1><p class="muted">Run <code>/sf-design</code>, <code>/sf-plan</code>, <code>/sf-code</code>, or <code>/sf-watch</code> in Copilot Chat and phases will group automatically under one feature here.</p></div>`;
        return;
    }

    const group = getSelectedLocalGroup();
    if (!group) return;
    state.selectedGroupKey = group.key;

    const { stage: activeStage, stageRuns, activeRun } = getActiveLocalStageAndRun(group);
    state.selectedLocalStage = activeStage;
    state.selectedRunId = activeRun ? activeRun.id : null;

    const activeStageMeta = STAGE_ORDER.find((s) => s.wf === activeStage) || STAGE_ORDER[0];
    document.getElementById("topbar-crumb").textContent = `Local Features / ${group.title} / ${activeStageMeta.title}`;

    const det = activeRun ? state.runDetails.get(activeRun.id) : null;
    if (activeRun && !det) {
        void ensureRunLoaded(activeRun.id).then(() => renderMain());
    }

    const r = det?.run || activeRun;
    const m = det?.inferredMetrics || r?.inferredMetrics || r?.metrics || {};
    const phasesCompleted = STAGE_ORDER.filter((s) => (group.stages?.[s.wf] || []).some((x) => x.status === "completed")).length;
    const totalCr = formatCreditsShort(group.totalCredits);

    const trackHtml = `<div class="pipeline-rail">
        ${STAGE_ORDER.map((s) => {
            const list = group.stages?.[s.wf] || [];
            const node = summarizeStageNode(s, list);
            return `<button class="pipe-node ${node.cls} ${activeStage === s.wf ? "selected" : ""}" data-local-stage="${s.wf}">
                <div class="pipe-node-top">
                    <span class="pipe-orb">${node.orb}</span>
                    <small class="tabular-nums">${esc(node.detail)}</small>
                </div>
                <strong>${s.title}</strong>
                <div class="pipe-bar"><div class="pipe-bar-fill"></div></div>
            </button>`;
        }).join("")}
    </div>`;

    const runPickerHtml = renderPhaseRunPicker(stageRuns, activeRun?.id, "local-run");

    let phaseBodyHtml = "";
    if (!activeRun) {
        phaseBodyHtml = renderEmptyPhaseCard(group, activeStage);
    } else if (!det) {
        phaseBodyHtml = `<div class="glass-card empty-state">Loading ${esc(activeStageMeta.title)} phase artifacts...</div>`;
    } else {
        const map = artifactsMapFor(det.run.id);
        phaseBodyHtml = `${det.run.error ? `<div class="callout red" style="margin-bottom:14px"><strong>Error:</strong> ${esc(det.run.error)}</div>` : ""}${renderScorecardStrip(det.run, det)}${renderRunExplorerForWorkflow(det.run.workflow, det, map)}`;
    }

    stageEl.innerHTML = `<div class="page-header">
        <div class="page-header-top">
            <div style="min-width:0;flex:1">
                <div class="badge-row" style="margin-bottom:6px">
                    ${group.featureId
                        ? `<button class="badge amber" style="cursor:pointer" data-select-feature="${esc(group.featureId)}" title="Open in Team Features">AB#${esc(group.featureId)} ↗</button>`
                        : '<span class="badge violet">Local Feature</span>'}
                    ${statusBadge(group.status)}
                    ${r ? verdictBadge(m.verdict) : ""}
                    ${(group.repos || []).map((repo) => `<span class="badge cyan">${esc(repo)}</span>`).join("")}
                    ${r?.branch ? `<button class="badge" style="cursor:pointer" data-copy="${esc(r.branch)}" title="Copy branch">${esc(r.branch)}</button>` : ""}
                </div>
                <h1>${esc(group.title)}</h1>
                <div class="feature-totals-line tabular-nums">
                    <span>${phasesCompleted} of 4 phases complete</span>
                    <span class="feature-totals-sep">·</span>
                    <span>${plural(group.runCount, "run")}</span>
                    ${group.totalDurationMs ? `<span class="feature-totals-sep">·</span><span>${esc(formatDuration(group.totalDurationMs))} total</span>` : ""}
                    ${totalCr ? `<span class="feature-totals-sep">·</span><span>${esc(totalCr)} total</span>` : ""}
                    ${group.totalSubagents ? `<span class="feature-totals-sep">·</span><span>${plural(group.totalSubagents, "specialist")}</span>` : ""}
                </div>
            </div>
            <div class="page-actions">
                ${det?.usage?.subagentCount ? `<button class="btn btn-surface btn-sm" data-open-transcripts="${esc(det.run.id)}">Transcripts (${det.usage.subagentCount})</button>` : ""}
                ${r?.worktreePath ? `<button class="btn btn-surface btn-sm" data-copy="${esc(r.worktreePath)}" title="${esc(r.worktreePath)}">Copy Worktree</button>` : ""}
                ${r?.prUrl ? `<a class="btn btn-primary btn-sm" href="${esc(r.prUrl)}" target="_blank" rel="noopener">Open PR ↗</a>` : ""}
            </div>
        </div>
    </div>
    ${trackHtml}
    ${runPickerHtml}
    ${phaseBodyHtml}`;
}

function renderWorktreesView() {
    document.getElementById("topbar-crumb").textContent = "Worktrees";
    const stageEl = document.getElementById("stage-content");
    if (state.worktrees.length === 0) {
        stageEl.innerHTML = '<div class="glass-card"><span class="eyebrow">ISOLATED GIT WORKTREES</span><h1 style="margin:6px 0 8px;font-size:20px">No Active Managed Worktrees</h1><p class="muted"><code>sf-code</code> and <code>sf-watch</code> create isolated git worktrees under <code>.factory/worktrees/</code> so your primary repo checkouts stay clean.</p></div>';
        return;
    }
    stageEl.innerHTML = `<div class="page-header">
        <div class="page-header-top">
            <div>
                <span class="eyebrow">ISOLATED GIT WORKTREES</span>
                <h1>Managed Worktrees (${state.worktrees.length})</h1>
                <p class="page-subtitle">Isolated branches under <code>.factory/worktrees/</code>; your primary repo checkouts remain untouched.</p>
            </div>
            <div class="page-actions">
                <button class="btn btn-surface btn-sm" data-copy="node tools\\sf\\cli.ts clean-worktrees --force">Copy Cleanup Command</button>
            </div>
        </div>
    </div>
    <div class="pbi-grid">
        ${state.worktrees.map((w) => `<div class="pbi-card">
            <div class="badge-row">
                <span class="badge cyan">${esc(w.repo)}</span>
                ${w.dirtyCount > 0 ? `<span class="badge amber">${plural(w.dirtyCount, "uncommitted file")}</span>` : '<span class="badge green">Clean</span>'}
            </div>
            <h4>${esc(w.branch)}</h4>
            <code style="font-size:11.5px;color:var(--text-secondary);word-break:break-all">${esc(w.path)}</code>
            <div><button class="btn btn-surface btn-xs" data-copy="${esc(w.path)}">Copy Path</button></div>
        </div>`).join("")}
    </div>`;
}

function renderMain() {
    renderSidebar();
    if (state.nav === "features") renderFeatureView();
    else if (state.nav === "runs") renderRunView();
    else if (state.nav === "analytics") {
        document.getElementById("topbar-crumb").textContent = "Analytics";
        document.getElementById("stage-content").innerHTML = renderAnalyticsView(state.analytics, state.runs);
    } else if (state.nav === "worktrees") {
        renderWorktreesView();
    }
    if (state.qa.open) renderQaDrawer(state.qa);
    if (state.palette.open) renderCommandPalette(state.palette, state);
}

async function focusLocalGroup(groupKey, preferredStage = null, preferredRunId = null) {
    const group = state.featureGroups.find((g) => g.key === groupKey) || state.featureGroups[0];
    if (!group) return;
    state.nav = "runs";
    state.selectedGroupKey = group.key;
    const stage = preferredStage || group.latestWorkflow || "sf-design";
    state.selectedLocalStage = stage;
    const stageRuns = group.stages?.[stage] || [];
    const runId = preferredRunId && stageRuns.some((r) => r.id === preferredRunId)
        ? preferredRunId
        : (stageRuns[0]?.id || null);
    state.selectedRunId = runId;
    state.activeSubTab = null;
    state.transcript.data = null;
    if (runId) await ensureRunLoaded(runId);
    renderMain();
    void syncQaScope();
}

async function focusRunById(runId, openTranscripts = false) {
    const run = state.runs.find((r) => r.id === runId);
    const group = state.featureGroups.find((g) => (g.runIds || []).includes(runId)) || state.featureGroups[0];
    state.nav = "runs";
    if (group) {
        state.selectedGroupKey = group.key;
        state.selectedLocalStage = run?.workflow || group.latestWorkflow || "sf-design";
    }
    state.selectedRunId = runId;
    state.activeSubTab = openTranscripts ? "transcripts" : null;
    state.transcript.data = null;
    await ensureRunLoaded(runId);
    if (openTranscripts) {
        state.transcript.filter = "all";
        state.transcript.search = "";
        await loadTranscript(runId);
    } else {
        renderMain();
    }
    void syncQaScope();
}

async function executePaletteAction(item) {
    state.palette.open = false;
    state.palette.query = "";
    renderCommandPalette(state.palette, state);
    if (!item) return;
    const act = item.action;
    if (act.type === "feature") {
        state.nav = "features";
        state.selectedFeatureId = act.id;
        state.selectedFeatureStage = null;
        state.selectedFeatureStageRunId = null;
        state.activeSubTab = null;
        renderMain();
        void syncQaScope();
    } else if (act.type === "local-feature") {
        await focusLocalGroup(act.key);
    } else if (act.type === "run") {
        await focusRunById(act.id, false);
    } else if (act.type === "transcript") {
        await focusRunById(act.id, true);
    } else if (act.type === "nav") {
        state.nav = act.nav;
        if (state.nav === "runs" && state.featureGroups.length > 0) {
            await focusLocalGroup(state.selectedGroupKey || state.featureGroups[0].key, state.selectedLocalStage, state.selectedRunId);
            return;
        }
        renderMain();
    } else if (act.type === "qa") {
        if (state.qa.open) { state.qa.open = false; renderQaDrawer(state.qa); }
        else await openQaWithPayload(null);
    } else if (act.type === "theme") {
        const app = document.getElementById("app");
        app.dataset.theme = app.dataset.theme === "dark" ? "light" : "dark";
    }
}

async function loadLocalWorkspace() {
    const [runsRes, wtRes, analyticsRes] = await Promise.all([
        fetch("/api/runs?limit=100").then((r) => r.json()),
        fetch("/api/worktrees").then((r) => r.json()),
        fetch("/api/analytics").then((r) => r.json()),
    ]);
    state.runs = runsRes.runs || [];
    state.featureGroups = runsRes.featureGroups || [];
    state.worktrees = wtRes.worktrees || [];
    state.analytics = analyticsRes;

    if (state.nav === "runs" && state.featureGroups.length > 0) {
        const group = getSelectedLocalGroup();
        state.selectedGroupKey = group.key;
        const { stage, activeRun } = getActiveLocalStageAndRun(group);
        state.selectedLocalStage = stage;
        state.selectedRunId = activeRun ? activeRun.id : null;
        if (activeRun) await ensureRunLoaded(activeRun.id);
    }
    renderMain();
}

async function loadTeamFeaturesAsync(forceRefresh = false) {
    state.featuresLoading = true;
    if (state.nav === "features" && state.features.length === 0) renderMain();
    try {
        const url = forceRefresh ? "/api/features?refresh=1" : "/api/features?fast=1";
        const featRes = await fetch(url).then((r) => r.json());
        state.features = featRes.features || [];
        state.featureError = featRes.error || null;
        state.featuresLoading = Boolean(featRes.refreshing);
        if (!state.featuresLoading && state.features.length === 0 && state.featureGroups.length > 0 && state.nav === "features") {
            state.nav = "runs";
        }
    } catch (err) {
        state.featureError = String(err);
        state.featuresLoading = false;
    }
    renderMain();
}

async function loadAll(refreshFeatures = false) {
    // Paint local SQLite data (<50ms) without waiting for Azure DevOps network calls.
    const featuresPromise = loadTeamFeaturesAsync(refreshFeatures);
    await loadLocalWorkspace();
    if (refreshFeatures) await featuresPromise;
}

async function inspectFeatureInput() {
    const raw = document.getElementById("lookup-id").value.trim().replace(/^AB#/i, "");
    if (!/^\d+$/.test(raw)) { toast("Enter a numeric ADO Feature ID"); return; }
    toast(`Loading Feature AB#${raw}...`);
    const res = await fetch(`/api/features/${raw}`);
    const data = await res.json();
    if (!res.ok) { toast(data.error || "Lookup failed"); return; }
    state.features = [data.feature, ...state.features.filter((f) => f.featureId !== data.feature.featureId)];
    state.selectedFeatureId = data.feature.featureId;
    state.selectedFeatureStage = null;
    state.selectedFeatureStageRunId = null;
    state.nav = "features";
    renderMain();
    void syncQaScope();
    toast(`Loaded AB#${raw}`);
}

document.addEventListener("click", async (ev) => {
    if (ev.target.closest("[data-pal-close]")) {
        state.palette.open = false;
        renderCommandPalette(state.palette, state);
        return;
    }
    const palRow = ev.target.closest("[data-pal-idx]");
    if (palRow) {
        await executePaletteAction(state.palette.visible[Number(palRow.dataset.palIdx)]);
        return;
    }
    const navBtn = ev.target.closest("[data-nav]");
    if (navBtn) {
        state.nav = navBtn.dataset.nav;
        state.activeSubTab = null;
        if (state.nav === "runs" && state.featureGroups.length > 0) {
            const group = getSelectedLocalGroup();
            state.selectedGroupKey = group.key;
            const { stage, activeRun } = getActiveLocalStageAndRun(group);
            state.selectedLocalStage = stage;
            state.selectedRunId = activeRun ? activeRun.id : null;
            if (activeRun) await ensureRunLoaded(activeRun.id);
        }
        renderMain();
        void syncQaScope();
        return;
    }
    const selGroup = ev.target.closest("[data-select-group]");
    if (selGroup) {
        await focusLocalGroup(selGroup.dataset.selectGroup);
        return;
    }
    const localStageBtn = ev.target.closest("[data-local-stage]");
    if (localStageBtn) {
        const group = getSelectedLocalGroup();
        if (group) {
            await focusLocalGroup(group.key, localStageBtn.dataset.localStage);
        }
        return;
    }
    const localRunBtn = ev.target.closest("[data-local-run]");
    if (localRunBtn) {
        const group = getSelectedLocalGroup();
        if (group) {
            await focusLocalGroup(group.key, state.selectedLocalStage, localRunBtn.dataset.localRun);
        }
        return;
    }
    const selFeat = ev.target.closest("[data-select-feature]");
    if (selFeat) {
        state.nav = "features";
        state.selectedFeatureId = Number(selFeat.dataset.selectFeature);
        state.selectedFeatureStage = null;
        state.selectedFeatureStageRunId = null;
        state.activeSubTab = null;
        renderMain();
        void syncQaScope();
        return;
    }
    const featOverviewBtn = ev.target.closest("[data-feature-overview]");
    if (featOverviewBtn) {
        state.selectedFeatureStage = null;
        state.selectedFeatureStageRunId = null;
        state.activeSubTab = null;
        renderMain();
        return;
    }
    const featStageRunBtn = ev.target.closest("[data-feature-stage-run]");
    if (featStageRunBtn) {
        state.selectedFeatureStageRunId = featStageRunBtn.dataset.featureStageRun;
        state.activeSubTab = null;
        state.transcript.data = null;
        await ensureRunLoaded(state.selectedFeatureStageRunId);
        renderMain();
        return;
    }
    const selRun = ev.target.closest("[data-select-run], [data-jump-run]");
    if (selRun) {
        const id = selRun.dataset.selectRun || selRun.dataset.jumpRun;
        await focusRunById(id, false);
        return;
    }
    const openTr = ev.target.closest("[data-open-transcripts]");
    if (openTr) {
        const id = openTr.dataset.openTranscripts;
        state.activeSubTab = "transcripts";
        state.transcript.filter = "all";
        state.transcript.search = "";
        await loadTranscript(id);
        return;
    }
    const stageBtn = ev.target.closest("[data-feature-stage]");
    if (stageBtn) {
        const clicked = stageBtn.dataset.featureStage;
        state.selectedFeatureStage = state.selectedFeatureStage === clicked ? null : clicked;
        state.selectedFeatureStageRunId = null;
        state.activeSubTab = null;
        state.transcript.data = null;
        if (state.selectedFeatureStage) {
            const fRun = state.runs.find((r) => String(r.featureId) === String(state.selectedFeatureId) && r.workflow === state.selectedFeatureStage);
            if (fRun) {
                state.selectedFeatureStageRunId = fRun.id;
                await ensureRunLoaded(fRun.id);
            }
        }
        renderMain();
        return;
    }
    const subTab = ev.target.closest("[data-subtab]");
    if (subTab) {
        state.activeSubTab = subTab.dataset.subtab;
        if (state.activeSubTab === "transcripts") {
            const activeRunId = state.nav === "runs"
                ? state.selectedRunId
                : (state.selectedFeatureStageRunId || state.runs.find((r) => String(r.featureId) === String(state.selectedFeatureId) && r.workflow === state.selectedFeatureStage)?.id);
            if (activeRunId && state.transcript.runId !== activeRunId) {
                state.transcript.data = null;
                state.transcript.filter = "all";
                state.transcript.search = "";
                await loadTranscript(activeRunId);
                return;
            }
        }
        renderMain();
        return;
    }
    const trAgent = ev.target.closest("[data-tr-agent]");
    if (trAgent && state.transcript.runId) {
        await loadTranscript(state.transcript.runId, trAgent.dataset.trAgent);
        return;
    }
    const trFilter = ev.target.closest("[data-tr-filter]");
    if (trFilter) {
        state.transcript.filter = trFilter.dataset.trFilter;
        renderMain();
        return;
    }
    const scrollBtn = ev.target.closest("[data-scroll-id]");
    if (scrollBtn) {
        document.getElementById(scrollBtn.dataset.scrollId)?.scrollIntoView({ behavior: "smooth", block: "start" });
        return;
    }
    const copyBtn = ev.target.closest("[data-copy]");
    if (copyBtn) { ev.stopPropagation(); copyText(copyBtn.dataset.copy, "Copied to clipboard"); return; }
    const copyQa = ev.target.closest("[data-copy-qa]");
    if (copyQa) {
        const item = state.qa.entries.find((e) => e.id === copyQa.dataset.copyQa);
        if (item?.answer) copyText(item.answer, "Copied Copilot answer");
        return;
    }
    const askBtn = ev.target.closest("[data-ask-payload]");
    if (askBtn) {
        ev.stopPropagation();
        try {
            const payload = JSON.parse(decodeURIComponent(askBtn.dataset.askPayload));
            await openQaWithPayload(payload, payload.runId);
        } catch {
            await openQaWithPayload(null);
        }
        return;
    }
    if (ev.target.closest("[data-qa-close]")) { state.qa.open = false; renderQaDrawer(state.qa); return; }
    if (ev.target.closest("[data-qa-unpin]")) { state.qa.pinned = null; renderQaDrawer(state.qa); return; }
    if (ev.target.closest("[data-qa-reset]")) {
        await fetch("/api/qa/reset", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ scopeKey: state.qa.scopeKey }),
        });
        state.qa.entries = [];
        renderQaDrawer(state.qa);
        return;
    }
    const sug = ev.target.closest("[data-qa-suggest]");
    if (sug) { await submitQaQuestion(sug.dataset.qaSuggest); return; }
});

document.addEventListener("input", (ev) => {
    if (ev.target.id === "tr-search-input") {
        state.transcript.search = ev.target.value;
        const pos = ev.target.selectionStart;
        renderMain();
        const el = document.getElementById("tr-search-input");
        if (el) { el.focus(); el.setSelectionRange(pos, pos); }
        return;
    }
    if (ev.target.id === "pal-input") {
        state.palette.query = ev.target.value;
        state.palette.selectedIdx = 0;
        renderCommandPalette(state.palette, state);
    }
});

document.addEventListener("submit", async (ev) => {
    if (ev.target.id === "qa-form") {
        ev.preventDefault();
        const input = document.getElementById("qa-input");
        const q = input?.value || "";
        if (input) input.value = "";
        state.qa.draft = "";
        await submitQaQuestion(q);
    }
});

document.addEventListener("keydown", async (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        state.palette.open = !state.palette.open;
        state.palette.query = "";
        state.palette.selectedIdx = 0;
        renderCommandPalette(state.palette, state);
        return;
    }
    if (state.palette.open) {
        if (ev.key === "Escape") {
            state.palette.open = false;
            renderCommandPalette(state.palette, state);
        } else if (ev.key === "ArrowDown") {
            ev.preventDefault();
            state.palette.selectedIdx = Math.min(state.palette.selectedIdx + 1, Math.max(0, state.palette.visible.length - 1));
            renderCommandPalette(state.palette, state);
        } else if (ev.key === "ArrowUp") {
            ev.preventDefault();
            state.palette.selectedIdx = Math.max(0, state.palette.selectedIdx - 1);
            renderCommandPalette(state.palette, state);
        } else if (ev.key === "Enter") {
            ev.preventDefault();
            await executePaletteAction(state.palette.visible[state.palette.selectedIdx]);
        }
        return;
    }
    if (ev.target.id === "qa-input" && (ev.ctrlKey || ev.metaKey) && ev.key === "Enter") {
        ev.preventDefault();
        document.getElementById("qa-form")?.requestSubmit();
    }
});

document.getElementById("rail-cmd-btn").onclick = () => {
    state.palette.open = true;
    state.palette.query = "";
    state.palette.selectedIdx = 0;
    renderCommandPalette(state.palette, state);
};
document.getElementById("sidebar-search").oninput = (e) => { state.search = e.target.value; renderSidebar(); };
document.getElementById("lookup-btn").onclick = inspectFeatureInput;
document.getElementById("lookup-id").onkeydown = (e) => { if (e.key === "Enter") inspectFeatureInput(); };
document.getElementById("qa-open-btn").onclick = () => {
    if (state.qa.open) { state.qa.open = false; renderQaDrawer(state.qa); }
    else { void openQaWithPayload(null); }
};
document.getElementById("refresh-btn").onclick = async () => { toast("Refreshing..."); await loadAll(true); toast("Updated"); };
document.getElementById("theme-btn").onclick = () => {
    const app = document.getElementById("app");
    app.dataset.theme = app.dataset.theme === "dark" ? "light" : "dark";
};

function connectSse() {
    const dot = document.getElementById("sse-dot");
    const label = document.getElementById("sse-label");
    const es = new EventSource("/api/events");
    es.onopen = () => { dot.className = "dot green"; label.textContent = "Live"; };
    es.addEventListener("runs", async () => {
        await loadLocalWorkspace();
        if (state.activeSubTab === "transcripts" && state.transcript.runId) {
            await loadTranscript(state.transcript.runId, state.transcript.agentId);
        }
    });
    es.addEventListener("features", async () => {
        const res = await fetch("/api/features?fast=1").then((r) => r.json());
        state.features = res.features || [];
        state.featureError = res.error || null;
        state.featuresLoading = Boolean(res.refreshing);
        renderMain();
    });
    es.addEventListener("qa", async (ev) => {
        try {
            const payload = JSON.parse(ev.data);
            if (state.qa.open && payload.scopeKey === state.qa.scopeKey) await syncQaScope(true);
        } catch { /* ignore */ }
    });
    es.onerror = () => { dot.className = "dot red"; label.textContent = "Reconnecting"; };
}

(async () => {
    connectSse();
    await loadAll(false);
})();
