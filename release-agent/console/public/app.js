import {
  listThreads,
  saveThread,
  deleteThread,
  listMessages,
  saveMessage,
  kvGet,
  kvSet,
} from './db.js';
import { renderMarkdown, escapeHtml } from './markdown.js';
import { ReleasesController } from './releases.js';

const state = {
  activeTab: 'releases', // 'releases' | 'chats' | 'skills' | 'mcps'
  online: true,
  bridge: null,
  catalog: { workspaceRoot: 'C:\\repos\\android-complete', skills: [], agents: [] },
  mcps: [],
  mcpChecking: new Set(),
  threads: [],
  activeThreadId: null,
  messages: [],
  attachedSkill: null,
  attachedAgent: null,
  selectedModel: 'auto',
  streaming: false,
  slashCandidates: [],
  slashIndex: 0,
  deferredInstallPrompt: null,
};

const els = {
  sidebar: document.getElementById('sidebar'),
  toggleSidebarBtn: document.getElementById('toggleSidebarBtn'),
  toggleSidebarReleasesBtn: document.getElementById('toggleSidebarReleasesBtn'),
  workspaceLabel: document.getElementById('workspaceLabel'),
  heroWorkspacePath: document.getElementById('heroWorkspacePath'),
  primaryNewBtn: document.getElementById('primaryNewBtn'),
  newChatBtn: document.getElementById('newChatBtn'),
  tabBtns: [...document.querySelectorAll('.tab-btn')],
  tabPanels: {
    releases: document.getElementById('tab-releases'),
    chats: document.getElementById('tab-chats'),
    skills: document.getElementById('tab-skills'),
    mcps: document.getElementById('tab-mcps'),
  },
  releasesMain: document.getElementById('releasesMain'),
  chatMain: document.getElementById('chatMain'),
  skillCountBadge: document.getElementById('skillCountBadge'),
  mcpCountBadge: document.getElementById('mcpCountBadge'),
  threadList: document.getElementById('threadList'),
  skillSearchInput: document.getElementById('skillSearchInput'),
  skillsList: document.getElementById('skillsList'),
  checkAllMcpsBtn: document.getElementById('checkAllMcpsBtn'),
  mcpList: document.getElementById('mcpList'),
  bridgeDot: document.getElementById('bridgeDot'),
  bridgeStatusText: document.getElementById('bridgeStatusText'),
  restartBridgeBtn: document.getElementById('restartBridgeBtn'),
  activeThreadTitle: document.getElementById('activeThreadTitle'),
  modelSelect: document.getElementById('modelSelect'),
  acpModelSelect: document.getElementById('acpModelSelect'),
  autoApproveToggle: document.getElementById('autoApproveToggle'),
  installPwaBtn: document.getElementById('installPwaBtn'),
  installPwaReleasesBtn: document.getElementById('installPwaReleasesBtn'),
  offlineBanner: document.getElementById('offlineBanner'),
  messagesScroll: document.getElementById('messagesScroll'),
  emptyState: document.getElementById('emptyState'),
  messagesList: document.getElementById('messagesList'),
  slashMenu: document.getElementById('slashMenu'),
  activeChipsRow: document.getElementById('activeChipsRow'),
  composerForm: document.getElementById('composerForm'),
  promptInput: document.getElementById('promptInput'),
  contextUsageLabel: document.getElementById('contextUsageLabel'),
  stopBtn: document.getElementById('stopBtn'),
  sendBtn: document.getElementById('sendBtn'),
  detailModal: document.getElementById('detailModal'),
  modalSubtitle: document.getElementById('modalSubtitle'),
  modalTitle: document.getElementById('modalTitle'),
  modalActionBtn: document.getElementById('modalActionBtn'),
  modalCloseBtn: document.getElementById('modalCloseBtn'),
  modalBody: document.getElementById('modalBody'),
};

function uid(prefix = 'id') {
  return `${prefix}_${
    crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}_${Math.random().toString(36).slice(2)}`
  }`;
}

async function fetchJson(url, options) {
  let reqOpts = options;
  if (reqOpts && typeof reqOpts.body === 'string') {
    const hdrs = new Headers(reqOpts.headers || {});
    if (!hdrs.has('Content-Type')) {
      hdrs.set('Content-Type', 'application/json');
    }
    reqOpts = { ...reqOpts, headers: hdrs };
  }
  const res = await fetch(url, reqOpts);
  if (!res.ok) {
    const errBody = await res.json().catch(() => ({}));
    const err = new Error(errBody.error || `HTTP ${res.status}`);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

const releasesController = new ReleasesController({
  fetchJson,
  onSelectReleaseView: () => switchTab('releases'),
  onOpenModal: (opts) => openModal(opts),
});

function switchTab(tab) {
  state.activeTab = tab;
  for (const b of els.tabBtns) {
    b.classList.toggle('active', b.dataset.tab === tab);
  }
  for (const [key, panel] of Object.entries(els.tabPanels)) {
    if (panel) panel.classList.toggle('active', key === tab);
  }

  els.releasesMain.classList.remove('hidden');
  if (els.chatMain) els.chatMain.classList.add('hidden');
  els.primaryNewBtn.textContent = '+ Release';
  els.primaryNewBtn.title = 'Initialize a new monthly release';
}

function classifyToolBadge(title = '', kind = '') {
  const lower = title.toLowerCase();
  const mcpNames = state.mcps.map((m) => m.name.toLowerCase());
  for (const mcp of mcpNames) {
    if (lower.includes(mcp) || lower.includes(mcp.replace(/-/g, '_'))) {
      return { label: `MCP · ${mcp}`, cls: 'badge-ok' };
    }
  }
  if (lower.includes('skill') || lower.includes('skill.md')) {
    return { label: 'SKILL', cls: 'badge-purple' };
  }
  return { label: (kind || 'tool').toUpperCase(), cls: 'badge-info' };
}

/* ---------------- Rendering ---------------- */

function renderBridgeStatus() {
  if (!state.online || !state.bridge) {
    els.bridgeDot.className = 'status-dot offline';
    els.bridgeStatusText.textContent = 'Daemon offline (local cache)';
    els.offlineBanner.classList.remove('hidden');
    return;
  }
  els.offlineBanner.classList.add('hidden');
  const proxyCount = Object.keys(state.bridge.liveMcpProxies || {}).length;
  const pyReady = state.bridge.releaseBridge?.status === 'ready';
  const activeModel = state.selectedModel && state.selectedModel !== 'auto'
    ? state.selectedModel
    : state.bridge.defaultModelId || 'auto';

  const acpModelBadge = document.getElementById('acpModelBadge');
  if (state.bridge.status === 'ready') {
    els.bridgeDot.className = 'status-dot ready';
    els.bridgeStatusText.textContent = `ACP · ${activeModel} · ${proxyCount} MCPs${pyReady ? ' · Py' : ''}`;
    els.bridgeStatusText.title = `Agency Copilot model: ${activeModel} · ${proxyCount} MCP proxies${pyReady ? ' · Python RPC ready' : ''}`;
    if (acpModelBadge) {
      acpModelBadge.textContent = `(scoped to selected step · model: ${activeModel})`;
    }
  } else if (state.bridge.status === 'starting') {
    els.bridgeDot.className = 'status-dot starting';
    els.bridgeStatusText.textContent = pyReady ? 'Py RPC Live · Warming ACP...' : 'Warming Agency + Py RPC...';
  } else if (pyReady) {
    els.bridgeDot.className = 'status-dot ready';
    els.bridgeStatusText.textContent = 'Py RPC Ready · ACP Idle';
  } else {
    els.bridgeDot.className = 'status-dot offline';
    els.bridgeStatusText.textContent = state.bridge.lastError || 'Agency stopped';
  }

  const wsName = (state.bridge.workspaceRoot || state.catalog.workspaceRoot || '').split(/[\\/]/).pop();
  if (wsName) els.workspaceLabel.textContent = wsName;
  if (state.bridge.workspaceRoot) {
    els.workspaceLabel.title = `${state.bridge.workspaceRoot} (click to switch workspace)`;
    els.heroWorkspacePath.textContent = state.bridge.workspaceRoot;
  }

  els.autoApproveToggle.checked = state.bridge.autoApprove !== false;

  if (Array.isArray(state.bridge.availableModels) && state.bridge.availableModels.length > 0) {
    const prev = state.selectedModel;
    const optionsHtml = state.bridge.availableModels
      .map((m) => `<option value="${escapeHtml(m.id)}">${escapeHtml(m.name)}</option>`)
      .join('');
    let chosen = prev;
    if (!state.bridge.availableModels.some((m) => m.id === chosen)) {
      chosen = state.bridge.defaultModelId || 'auto';
      state.selectedModel = chosen;
    }
    if (els.modelSelect) {
      els.modelSelect.innerHTML = optionsHtml;
      els.modelSelect.value = chosen;
    }
    if (els.acpModelSelect) {
      els.acpModelSelect.innerHTML = optionsHtml;
      els.acpModelSelect.value = chosen;
    }
  }
}

function renderThreads() {
  if (!els.threadList) return;
  if (state.threads.length === 0) {
    els.threadList.innerHTML = `<div class="toolbar-hint" style="padding:12px;">No saved chats yet. Start typing or pick a starter card!</div>`;
    return;
  }
  els.threadList.innerHTML = state.threads
    .map((t) => {
      const selected = t.id === state.activeThreadId ? 'selected' : '';
      const timeStr = new Date(t.updatedAt || Date.now()).toLocaleTimeString([], {
        hour: '2-digit',
        minute: '2-digit',
      });
      return `
        <div class="list-card ${selected}" data-thread-id="${escapeHtml(t.id)}">
          <div class="card-top">
            <span class="card-title">${escapeHtml(t.title || 'New Chat')}</span>
            <button class="btn-icon delete-thread-btn" data-delete-thread="${escapeHtml(t.id)}" title="Delete chat">✕</button>
          </div>
          <div class="card-meta">
            <span>${t.skill ? `<span class="badge badge-info">/${escapeHtml(t.skill)}</span>` : 'General'}</span>
            <span>${escapeHtml(timeStr)}</span>
          </div>
        </div>
      `;
    })
    .join('');
}

function renderSkillsAndAgents() {
  if (!els.skillsList || !els.skillSearchInput) return;
  const q = (els.skillSearchInput.value || '').trim().toLowerCase();
  const skills = state.catalog.skills.filter(
    (s) => !q || s.name.toLowerCase().includes(q) || s.description.toLowerCase().includes(q)
  );
  const agents = state.catalog.agents.filter(
    (a) => !q || a.name.toLowerCase().includes(q) || a.description.toLowerCase().includes(q)
  );

  els.skillCountBadge.textContent = String(state.catalog.skills.length + state.catalog.agents.length);

  const html = [];
  html.push(`<div class="section-divider">Repo Skills (${skills.length})</div>`);
  for (const s of skills) {
    const isAttached = state.attachedSkill === s.name;
    html.push(`
      <div class="list-card ${isAttached ? 'selected' : ''}" data-attach-skill="${escapeHtml(s.name)}">
        <div class="card-top">
          <span class="card-title">/${escapeHtml(s.name)}</span>
          <button class="btn-ghost btn-xs" data-inspect-kind="skill" data-inspect-name="${escapeHtml(s.name)}">SKILL.md</button>
        </div>
        <div class="card-desc">${escapeHtml(s.description || 'Repository skill')}</div>
      </div>
    `);
  }

  if (agents.length > 0) {
    html.push(`<div class="section-divider">Repo Agents (${agents.length})</div>`);
    for (const a of agents) {
      const isAttached = state.attachedAgent === a.name;
      html.push(`
        <div class="list-card ${isAttached ? 'selected' : ''}" data-attach-agent="${escapeHtml(a.name)}">
          <div class="card-top">
            <span class="card-title">@${escapeHtml(a.name)}</span>
            <button class="btn-ghost btn-xs" data-inspect-kind="agent" data-inspect-name="${escapeHtml(a.name)}">Spec</button>
          </div>
          <div class="card-desc">${escapeHtml(a.description || 'Custom agent')}</div>
        </div>
      `);
    }
  }

  els.skillsList.innerHTML = html.join('');
}

function renderMcps() {
  els.mcpCountBadge.textContent = String(state.mcps.length);
  if (state.mcps.length === 0) {
    els.mcpList.innerHTML = `<div class="toolbar-hint" style="padding:12px;">No MCP servers discovered yet.</div>`;
    return;
  }

  els.mcpList.innerHTML = state.mcps
    .map((m) => {
      const checking = state.mcpChecking.has(m.name);
      let statusBadge = `<span class="badge badge-info">${escapeHtml(m.source)}</span>`;
      if (checking) {
        statusBadge = `<span class="badge badge-warn">Checking...</span>`;
      } else if (m.probe?.ok) {
        statusBadge = `<span class="badge badge-ok">✓ ${m.probe.toolCount} tools (${m.probe.latencyMs}ms)</span>`;
      } else if (m.probe && !m.probe.ok) {
        statusBadge = `<span class="badge badge-err">✗ Error</span>`;
      } else if (m.proxyRunning) {
        statusBadge = `<span class="badge badge-ok">● Proxy Live</span>`;
      }

      const orgExtra = m.config?.organization ? ` · org: ${m.config.organization}` : '';
      return `
        <div class="list-card" data-inspect-mcp="${escapeHtml(m.name)}">
          <div class="card-top">
            <span class="card-title">${escapeHtml(m.name)}</span>
            ${
              m.canProbeViaAgency
                ? `<button class="btn-ghost btn-xs" data-check-mcp="${escapeHtml(m.name)}" data-mcp-type="${escapeHtml(
                    m.mcpType
                  )}" ${checking ? 'disabled' : ''}>${checking ? '...' : 'Check'}</button>`
                : ''
            }
          </div>
          <div class="card-desc">${escapeHtml(m.note || `Type: ${m.mcpType}${orgExtra}`)}</div>
          <div class="card-meta">
            ${statusBadge}
            <span>${m.proxyUrl ? escapeHtml(new URL(m.proxyUrl).host) : escapeHtml(m.source)}</span>
          </div>
        </div>
      `;
    })
    .join('');
}

function renderActiveChips() {
  const chips = [];
  if (state.attachedSkill) {
    chips.push(
      `<span class="active-chip"><span>Skill: /${escapeHtml(
        state.attachedSkill
      )}</span><button type="button" data-clear-skill="1" title="Detach skill">✕</button></span>`
    );
  }
  if (state.attachedAgent) {
    chips.push(
      `<span class="active-chip agent"><span>Agent: @${escapeHtml(
        state.attachedAgent
      )}</span><button type="button" data-clear-agent="1" title="Detach agent">✕</button></span>`
    );
  }
  if (chips.length === 0) {
    els.activeChipsRow.classList.add('hidden');
    els.activeChipsRow.innerHTML = '';
  } else {
    els.activeChipsRow.classList.remove('hidden');
    els.activeChipsRow.innerHTML = chips.join('');
  }
}

function renderMessageItem(msg) {
  if (msg.role === 'user') {
    const pills = [];
    if (msg.skill) pills.push(`<span class="badge badge-info">/${escapeHtml(msg.skill)}</span>`);
    if (msg.agent) pills.push(`<span class="badge badge-purple">@${escapeHtml(msg.agent)}</span>`);
    return `
      <div class="msg-row user" data-msg-id="${escapeHtml(msg.id)}">
        ${pills.length ? `<div class="msg-context-pills">${pills.join('')}</div>` : ''}
        <div class="msg-bubble user">${escapeHtml(msg.content)}</div>
      </div>
    `;
  }

  const tools = Array.isArray(msg.toolCalls) ? msg.toolCalls : [];
  const toolHtml =
    tools.length > 0
      ? `<div class="tool-trace-list">${tools
          .map((tc) => {
            const statusIcon =
              tc.status === 'completed' ? '✓' : tc.status === 'failed' ? '✗' : '⟳';
            const statusCls =
              tc.status === 'completed'
                ? 'badge-ok'
                : tc.status === 'failed'
                  ? 'badge-err'
                  : 'badge-warn';
            const kindBadge = classifyToolBadge(tc.title, tc.kind);
            const detailsParts = [];
            if (tc.rawInput) detailsParts.push(`Input:\n${JSON.stringify(tc.rawInput, null, 2)}`);
            if (tc.output) detailsParts.push(`Output:\n${tc.output}`);
            return `
              <details class="tool-card">
                <summary>
                  <span class="badge ${statusCls}">${statusIcon}</span>
                  <span class="badge ${kindBadge.cls}">${escapeHtml(kindBadge.label)}</span>
                  <span class="tool-title">${escapeHtml(tc.title)}</span>
                </summary>
                ${
                  detailsParts.length
                    ? `<div class="tool-details-body">${escapeHtml(detailsParts.join('\n\n'))}</div>`
                    : ''
                }
              </details>
            `;
          })
          .join('')}</div>`
      : '';

  const thoughtHtml = msg.thoughts
    ? `<details class="thought-box"><summary>Reasoning trace</summary><div>${escapeHtml(msg.thoughts)}</div></details>`
    : '';

  const bodyHtml = msg.content
    ? renderMarkdown(msg.content)
    : msg.status === 'streaming'
      ? '<span class="toolbar-hint">Thinking &amp; running Agency tools...</span>'
      : '';

  const cursor = msg.status === 'streaming' ? '<span class="streaming-cursor"></span>' : '';

  return `
    <div class="msg-row assistant" data-msg-id="${escapeHtml(msg.id)}">
      <div class="msg-bubble assistant">
        ${thoughtHtml}
        ${toolHtml}
        <div class="md-body">${bodyHtml}${cursor}</div>
      </div>
    </div>
  `;
}

function renderMessages(scrollToBottom = true) {
  const activeThread = state.threads.find((t) => t.id === state.activeThreadId);
  els.activeThreadTitle.textContent = activeThread?.title || 'New Chat';

  if (state.messages.length === 0) {
    els.emptyState.classList.remove('hidden');
    els.messagesList.innerHTML = '';
    return;
  }

  els.emptyState.classList.add('hidden');
  els.messagesList.innerHTML = state.messages.map(renderMessageItem).join('');
  if (scrollToBottom) {
    els.messagesScroll.scrollTop = els.messagesScroll.scrollHeight;
  }
}

/* ---------------- Data Sync & Chat Actions ---------------- */

async function refreshServerState() {
  try {
    const [status, catalog, mcpData] = await Promise.all([
      fetchJson('/api/status'),
      fetchJson('/api/catalog'),
      fetchJson('/api/mcp'),
    ]);
    state.online = true;
    state.bridge = status;
    state.catalog = catalog;
    state.mcps = mcpData.servers || [];
    await Promise.all([kvSet('catalog', catalog), kvSet('mcps', state.mcps)]);
  } catch {
    state.online = false;
  }
  renderBridgeStatus();
  renderSkillsAndAgents();
  renderMcps();
}

async function selectThread(threadId) {
  state.activeThreadId = threadId;
  await kvSet('activeThreadId', threadId);
  const thread = state.threads.find((t) => t.id === threadId);
  if (thread) {
    state.attachedSkill = thread.skill || null;
    state.attachedAgent = thread.agent || null;
    if (thread.modelId) {
      state.selectedModel = thread.modelId;
      els.modelSelect.value = thread.modelId;
    }
  }
  state.messages = threadId ? await listMessages(threadId) : [];
  renderThreads();
  renderActiveChips();
  renderSkillsAndAgents();
  renderMessages(true);
}

async function startNewChat() {
  switchTab('chats');
  state.activeThreadId = null;
  state.messages = [];
  els.contextUsageLabel.textContent = '';
  await kvSet('activeThreadId', null);
  renderThreads();
  renderMessages();
  els.promptInput.focus();
}

async function ensureActiveThread(initialTitle) {
  let thread = state.threads.find((t) => t.id === state.activeThreadId);
  if (thread) return thread;

  let acpSessionId = null;
  if (state.online) {
    const created = await fetchJson('/api/sessions', { method: 'POST' });
    acpSessionId = created.sessionId;
  }

  thread = {
    id: uid('thread'),
    acpSessionId,
    title: initialTitle.slice(0, 60),
    skill: state.attachedSkill,
    agent: state.attachedAgent,
    modelId: state.selectedModel,
    createdAt: Date.now(),
    updatedAt: Date.now(),
  };
  state.threads.unshift(thread);
  state.activeThreadId = thread.id;
  await saveThread(thread);
  await kvSet('activeThreadId', thread.id);
  renderThreads();
  return thread;
}

async function sendPrompt(rawText) {
  const text = rawText.trim();
  if ((!text && !state.attachedSkill) || state.streaming) return;

  let effectiveText = text;
  let usedSkill = state.attachedSkill;
  let badgeSkill = state.attachedSkill;
  const slashMatch = text.match(/^\/([A-Za-z0-9_-]+)(?:\s+([\s\S]*))?$/);
  if (slashMatch) {
    const candidate = state.catalog.skills.find((s) => s.name === slashMatch[1]);
    if (candidate) {
      badgeSkill = candidate.name;
      usedSkill = null;
    }
  }

  state.streaming = true;
  els.sendBtn.disabled = true;
  els.stopBtn.classList.remove('hidden');
  els.promptInput.value = '';
  els.promptInput.style.height = 'auto';
  hideSlashMenu();

  const displayUserText = effectiveText || `/${usedSkill}`;

  let assistantMsg = null;
  try {
    const thread = await ensureActiveThread(displayUserText);
    if (!thread.acpSessionId) {
      const created = await fetchJson('/api/sessions', { method: 'POST' });
      thread.acpSessionId = created.sessionId;
    }
    thread.skill = badgeSkill || null;
    thread.agent = state.attachedAgent || null;
    thread.modelId = state.selectedModel;
    thread.updatedAt = Date.now();
    await saveThread(thread);

    const userMsg = {
      id: uid('msg'),
      threadId: thread.id,
      role: 'user',
      content: displayUserText,
      skill: effectiveText.startsWith('/') ? null : badgeSkill,
      agent: state.attachedAgent,
      createdAt: Date.now(),
      status: 'done',
    };
    state.messages.push(userMsg);
    await saveMessage(userMsg);

    assistantMsg = {
      id: uid('msg'),
      threadId: thread.id,
      role: 'assistant',
      content: '',
      thoughts: '',
      toolCalls: [],
      createdAt: Date.now() + 1,
      status: 'streaming',
    };
    state.messages.push(assistantMsg);
    await saveMessage(assistantMsg);
    renderMessages(true);

    const response = await fetch(`/api/sessions/${encodeURIComponent(thread.acpSessionId)}/prompt`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        text: effectiveText,
        skill: usedSkill,
        agent: state.attachedAgent,
        modelId: state.selectedModel,
      }),
    });

    if (!response.ok || !response.body) {
      throw new Error(`Prompt request failed (${response.status})`);
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let sseBuffer = '';

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      sseBuffer += decoder.decode(value, { stream: true });

      let sepIdx;
      while ((sepIdx = sseBuffer.indexOf('\n\n')) !== -1) {
        const rawBlock = sseBuffer.slice(0, sepIdx);
        sseBuffer = sseBuffer.slice(sepIdx + 2);
        let currentEvent = 'message';
        let dataLine = '';
        for (const line of rawBlock.split('\n')) {
          if (line.startsWith('event:')) currentEvent = line.slice(6).trim();
          else if (line.startsWith('data:')) dataLine += line.slice(5).trim();
        }
        if (!dataLine) continue;
        const payload = JSON.parse(dataLine);
        await handleSseEvent(currentEvent, payload, thread, assistantMsg);
      }
    }

    assistantMsg.status = 'done';
    await saveMessage(assistantMsg);
    thread.updatedAt = Date.now();
    await saveThread(thread);
    renderThreads();
    renderMessages(false);
  } catch (err) {
    if (assistantMsg) {
      assistantMsg.status = 'error';
      assistantMsg.content += `\n\n> **Error:** ${err.message}`;
      await saveMessage(assistantMsg);
      renderMessages(true);
    }
  } finally {
    state.streaming = false;
    els.sendBtn.disabled = false;
    els.stopBtn.classList.add('hidden');
  }
}

async function handleSseEvent(event, payload, thread, assistantMsg) {
  switch (event) {
    case 'session_switched':
      thread.acpSessionId = payload.sessionId;
      await saveThread(thread);
      break;
    case 'chunk':
      assistantMsg.content += payload.text || '';
      renderMessages(true);
      break;
    case 'thought':
      assistantMsg.thoughts += payload.text || '';
      renderMessages(false);
      break;
    case 'tool_call': {
      const existing = assistantMsg.toolCalls.find((t) => t.toolCallId === payload.toolCallId);
      if (!existing) {
        assistantMsg.toolCalls.push({
          toolCallId: payload.toolCallId,
          title: payload.title,
          kind: payload.kind,
          status: payload.status,
          rawInput: payload.rawInput,
          output: '',
        });
      }
      renderMessages(true);
      break;
    }
    case 'tool_call_update': {
      const existing = assistantMsg.toolCalls.find((t) => t.toolCallId === payload.toolCallId);
      if (existing) {
        if (payload.status) existing.status = payload.status;
        if (payload.title) existing.title = payload.title;
        if (payload.rawOutput?.content) existing.output = payload.rawOutput.content;
      }
      renderMessages(false);
      break;
    }
    case 'usage':
      if (payload.used && payload.size) {
        const pct = Math.round((payload.used / payload.size) * 100);
        els.contextUsageLabel.textContent = `Context: ${Math.round(payload.used / 1000)}k / ${Math.round(
          payload.size / 1000
        )}k (${pct}%)`;
      }
      break;
    case 'session_info':
      if (payload.title && (!thread.title || thread.title === 'New Chat')) {
        thread.title = payload.title.slice(0, 60);
        await saveThread(thread);
        renderThreads();
      }
      break;
    case 'error':
      assistantMsg.content += `\n\n> **Error:** ${payload.message || 'Unknown error'}`;
      renderMessages(true);
      break;
    default:
      break;
  }
}

/* ---------------- Slash Skill Picker ---------------- */

function updateSlashMenu() {
  const val = els.promptInput.value;
  const match = val.match(/^\/([A-Za-z0-9_-]*)$/);
  if (!match) {
    hideSlashMenu();
    return;
  }
  const query = match[1].toLowerCase();
  state.slashCandidates = state.catalog.skills.filter((s) => s.name.toLowerCase().includes(query)).slice(0, 8);
  if (state.slashCandidates.length === 0) {
    hideSlashMenu();
    return;
  }
  state.slashIndex = Math.min(state.slashIndex, state.slashCandidates.length - 1);
  els.slashMenu.classList.remove('hidden');
  els.slashMenu.innerHTML = state.slashCandidates
    .map(
      (s, idx) => `
      <div class="slash-item ${idx === state.slashIndex ? 'active' : ''}" data-slash-skill="${escapeHtml(s.name)}">
        <span class="slash-name">/${escapeHtml(s.name)}</span>
        <span class="slash-desc">${escapeHtml(s.description)}</span>
      </div>
    `
    )
    .join('');
}

function hideSlashMenu() {
  state.slashCandidates = [];
  state.slashIndex = 0;
  els.slashMenu.classList.add('hidden');
}

/* ---------------- Inspector Modal ---------------- */

function openModal({ subtitle, title, bodyHtml, actionLabel, onAction }) {
  els.modalSubtitle.textContent = subtitle || '';
  els.modalTitle.textContent = title || '';
  els.modalBody.innerHTML = bodyHtml || '';
  if (actionLabel && onAction) {
    els.modalActionBtn.textContent = actionLabel;
    els.modalActionBtn.classList.remove('hidden');
    els.modalActionBtn.onclick = () => {
      onAction();
      closeModal();
    };
  } else {
    els.modalActionBtn.classList.add('hidden');
    els.modalActionBtn.onclick = null;
  }
  els.detailModal.classList.remove('hidden');
}

function closeModal() {
  els.detailModal.classList.add('hidden');
}

async function checkSingleMcp(name, mcpType) {
  state.mcpChecking.add(name);
  renderMcps();
  try {
    const res = await fetchJson('/api/mcp/check', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, mcpType }),
    });
    const target = state.mcps.find((m) => m.name === name);
    if (target) target.probe = res.probe;
    await kvSet('mcps', state.mcps);
  } finally {
    state.mcpChecking.delete(name);
    renderMcps();
  }
}

function openMcpModal(mcp) {
  const probe = mcp.probe;
  let statusBlock = `<p>Configured in <code>${escapeHtml(mcp.source)}</code>${
    mcp.proxyUrl ? ` · Active Agency proxy: <code>${escapeHtml(mcp.proxyUrl)}</code>` : ''
  }</p>`;

  if (probe?.ok) {
    statusBlock += `
      <p><span class="badge badge-ok">✓ Healthy (${probe.latencyMs}ms)</span> Discovered <strong>${
        probe.toolCount
      }</strong> MCP tools via <code>agency mcp ${escapeHtml(mcp.mcpType)}</code>.</p>
      ${probe.instructions ? `<blockquote class="thought-box">${escapeHtml(probe.instructions)}</blockquote>` : ''}
      <div class="mcp-tools-grid">
        ${probe.tools
          .map(
            (t) => `
            <div class="mcp-tool-row">
              <code>${escapeHtml(t.name)}</code>
              <p>${escapeHtml(t.description || 'No description')}</p>
            </div>
          `
          )
          .join('')}
      </div>
    `;
  } else if (probe && !probe.ok) {
    statusBlock += `<p><span class="badge badge-err">✗ Check failed</span> ${escapeHtml(probe.error || '')}</p>`;
  } else {
    statusBlock += `<p class="toolbar-hint">Click <strong>Check</strong> on this MCP card to run a live JSON-RPC <code>initialize</code> + <code>tools/list</code> handshake outside VS Code.</p>`;
  }

  openModal({
    subtitle: `AGENCY MCP · ${mcp.mcpType}`,
    title: mcp.name,
    bodyHtml: `<div class="md-body">${statusBlock}</div>`,
    actionLabel: 'Test in Chat',
    onAction: () => {
      switchTab('chats');
      els.promptInput.value = `Use the "${mcp.name}" MCP server to run a safe read-only check and show me what it returns.`;
      els.promptInput.focus();
    },
  });
}

/* ---------------- Event Wiring ---------------- */

function wireEvents() {
  const toggleSidebar = () => els.sidebar.classList.toggle('collapsed');
  els.toggleSidebarBtn.addEventListener('click', toggleSidebar);
  els.toggleSidebarReleasesBtn.addEventListener('click', toggleSidebar);

  els.primaryNewBtn.addEventListener('click', () => {
    releasesController.openNewReleaseModal();
  });

  if (els.newChatBtn) {
    els.newChatBtn.addEventListener('click', () => startNewChat());
  }

  els.workspaceLabel.addEventListener('click', async () => {
    const current = state.bridge?.workspaceRoot || state.catalog.workspaceRoot;
    const next = window.prompt('Target repository workspace path:', current);
    if (!next || next.trim() === current) return;
    try {
      await fetchJson('/api/workspace', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ workspaceRoot: next.trim() }),
      });
      await Promise.all([refreshServerState(), releasesController.refreshIndex()]);
    } catch (err) {
      window.alert(`Could not switch workspace: ${err.message}`);
    }
  });

  for (const btn of els.tabBtns) {
    btn.addEventListener('click', () => {
      switchTab(btn.dataset.tab);
    });
  }

  if (els.skillSearchInput) {
    els.skillSearchInput.addEventListener('input', () => renderSkillsAndAgents());
  }

  if (els.threadList) {
    els.threadList.addEventListener('click', async (e) => {
      const delBtn = e.target.closest('[data-delete-thread]');
      if (delBtn) {
        e.stopPropagation();
        const id = delBtn.dataset.deleteThread;
        await deleteThread(id);
        state.threads = state.threads.filter((t) => t.id !== id);
        if (state.activeThreadId === id) {
          await selectThread(state.threads[0]?.id || null);
        } else {
          renderThreads();
        }
        return;
      }
      const card = e.target.closest('[data-thread-id]');
      if (card) {
        switchTab('chats');
        await selectThread(card.dataset.threadId);
      }
    });
  }

  if (els.skillsList) {
    els.skillsList.addEventListener('click', async (e) => {
    const inspectBtn = e.target.closest('[data-inspect-kind]');
    if (inspectBtn) {
      e.stopPropagation();
      const kind = inspectBtn.dataset.inspectKind;
      const name = inspectBtn.dataset.inspectName;
      try {
        const detail = await fetchJson(`/api/catalog/${kind}/${encodeURIComponent(name)}`);
        openModal({
          subtitle: `${kind.toUpperCase()} · ${detail.path}`,
          title: kind === 'skill' ? `/${detail.name}` : `@${detail.name}`,
          bodyHtml: `<div class="md-body">${renderMarkdown(detail.content)}</div>`,
          actionLabel: kind === 'skill' ? `Attach /${detail.name} in Chat` : `Attach @${detail.name} in Chat`,
          onAction: () => {
            if (kind === 'skill') state.attachedSkill = detail.name;
            else state.attachedAgent = detail.name;
            switchTab('chats');
            renderActiveChips();
            renderSkillsAndAgents();
            els.promptInput.focus();
          },
        });
      } catch (err) {
        window.alert(err.message);
      }
      return;
    }

    const skillCard = e.target.closest('[data-attach-skill]');
    if (skillCard) {
      const name = skillCard.dataset.attachSkill;
      state.attachedSkill = state.attachedSkill === name ? null : name;
      switchTab('chats');
      renderActiveChips();
      renderSkillsAndAgents();
      els.promptInput.focus();
      return;
    }

    const agentCard = e.target.closest('[data-attach-agent]');
    if (agentCard) {
      const name = agentCard.dataset.attachAgent;
      state.attachedAgent = state.attachedAgent === name ? null : name;
      switchTab('chats');
      renderActiveChips();
      renderSkillsAndAgents();
      els.promptInput.focus();
    }
    });
  }

  els.mcpList.addEventListener('click', async (e) => {
    const checkBtn = e.target.closest('[data-check-mcp]');
    if (checkBtn) {
      e.stopPropagation();
      const name = checkBtn.dataset.checkMcp;
      const mcpType = checkBtn.dataset.mcpType;
      await checkSingleMcp(name, mcpType);
      const updated = state.mcps.find((m) => m.name === name);
      if (updated) openMcpModal(updated);
      return;
    }
    const mcpCard = e.target.closest('[data-inspect-mcp]');
    if (mcpCard) {
      const mcp = state.mcps.find((m) => m.name === mcpCard.dataset.inspectMcp);
      if (mcp) openMcpModal(mcp);
    }
  });

  els.checkAllMcpsBtn.addEventListener('click', async () => {
    const targets = state.mcps.filter((m) => m.canProbeViaAgency);
    for (const t of targets) state.mcpChecking.add(t.name);
    renderMcps();
    try {
      const res = await fetchJson('/api/mcp/check', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ all: true }),
      });
      state.mcps = res.servers || state.mcps;
      await kvSet('mcps', state.mcps);
    } finally {
      state.mcpChecking.clear();
      renderMcps();
    }
  });

  els.restartBridgeBtn.addEventListener('click', async () => {
    els.bridgeDot.className = 'status-dot starting';
    els.bridgeStatusText.textContent = 'Restarting bridges...';
    await fetchJson('/api/bridge/restart', { method: 'POST' }).catch(() => {});
    await Promise.all([refreshServerState(), releasesController.refreshIndex()]);
  });

  const onModelChanged = (nextModel) => {
    state.selectedModel = nextModel;
    if (els.modelSelect) els.modelSelect.value = nextModel;
    if (els.acpModelSelect) els.acpModelSelect.value = nextModel;
    kvSet('selectedModel', nextModel).catch(() => {});
    renderBridgeStatus();
  };

  if (els.modelSelect) {
    els.modelSelect.addEventListener('change', () => onModelChanged(els.modelSelect.value));
  }
  if (els.acpModelSelect) {
    els.acpModelSelect.addEventListener('change', () => onModelChanged(els.acpModelSelect.value));
  }

  els.autoApproveToggle.addEventListener('change', async () => {
    await fetchJson('/api/bridge/settings', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ autoApprove: els.autoApproveToggle.checked }),
    }).catch(() => {});
  });

  els.activeChipsRow.addEventListener('click', (e) => {
    if (e.target.closest('[data-clear-skill]')) {
      state.attachedSkill = null;
      renderActiveChips();
      renderSkillsAndAgents();
    }
    if (e.target.closest('[data-clear-agent]')) {
      state.attachedAgent = null;
      renderActiveChips();
      renderSkillsAndAgents();
    }
  });

  document.querySelectorAll('.starter-card').forEach((card) => {
    card.addEventListener('click', () => {
      const skill = card.dataset.skill || null;
      const prompt = card.dataset.prompt || '';
      state.attachedSkill = skill;
      renderActiveChips();
      renderSkillsAndAgents();
      sendPrompt(prompt);
    });
  });

  document.addEventListener('click', async (e) => {
    const copyBtn = e.target.closest('.copy-code-btn');
    if (copyBtn) {
      const raw = decodeURIComponent(copyBtn.dataset.code || '');
      await navigator.clipboard.writeText(raw);
      copyBtn.textContent = 'Copied!';
      setTimeout(() => {
        copyBtn.textContent = 'Copy';
      }, 1200);
    }
  });

  els.slashMenu.addEventListener('click', (e) => {
    const item = e.target.closest('[data-slash-skill]');
    if (!item) return;
    els.promptInput.value = `/${item.dataset.slashSkill} `;
    hideSlashMenu();
    els.promptInput.focus();
  });

  els.promptInput.addEventListener('input', () => {
    els.promptInput.style.height = 'auto';
    els.promptInput.style.height = `${Math.min(els.promptInput.scrollHeight, 180)}px`;
    updateSlashMenu();
  });

  els.promptInput.addEventListener('keydown', (e) => {
    if (state.slashCandidates.length > 0) {
      if (e.key === 'ArrowDown') {
        e.preventDefault();
        state.slashIndex = (state.slashIndex + 1) % state.slashCandidates.length;
        updateSlashMenu();
        return;
      }
      if (e.key === 'ArrowUp') {
        e.preventDefault();
        state.slashIndex = (state.slashIndex - 1 + state.slashCandidates.length) % state.slashCandidates.length;
        updateSlashMenu();
        return;
      }
      if (e.key === 'Tab') {
        e.preventDefault();
        const chosen = state.slashCandidates[state.slashIndex];
        if (chosen) {
          els.promptInput.value = `/${chosen.name} `;
          hideSlashMenu();
        }
        return;
      }
      if (e.key === 'Enter' && !e.shiftKey) {
        const chosen = state.slashCandidates[state.slashIndex];
        const exactTyped = chosen && els.promptInput.value.trim() === `/${chosen.name}`;
        if (chosen && !exactTyped) {
          e.preventDefault();
          els.promptInput.value = `/${chosen.name} `;
          hideSlashMenu();
          return;
        }
        hideSlashMenu();
      }
      if (e.key === 'Escape') {
        hideSlashMenu();
        return;
      }
    }

    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendPrompt(els.promptInput.value);
    }
  });

  els.composerForm.addEventListener('submit', (e) => {
    e.preventDefault();
    sendPrompt(els.promptInput.value);
  });

  els.stopBtn.addEventListener('click', async () => {
    const thread = state.threads.find((t) => t.id === state.activeThreadId);
    if (thread?.acpSessionId) {
      await fetchJson(`/api/sessions/${encodeURIComponent(thread.acpSessionId)}/cancel`, { method: 'POST' }).catch(
        () => {}
      );
    }
  });

  els.modalCloseBtn.addEventListener('click', closeModal);
  els.detailModal.addEventListener('click', (e) => {
    if (e.target === els.detailModal) closeModal();
  });

  // PWA install prompt
  window.addEventListener('beforeinstallprompt', (e) => {
    e.preventDefault();
    state.deferredInstallPrompt = e;
    els.installPwaBtn.classList.remove('hidden');
    els.installPwaReleasesBtn.classList.remove('hidden');
  });

  const triggerPwaInstall = async () => {
    if (!state.deferredInstallPrompt) return;
    state.deferredInstallPrompt.prompt();
    await state.deferredInstallPrompt.userChoice;
    state.deferredInstallPrompt = null;
    els.installPwaBtn.classList.add('hidden');
    els.installPwaReleasesBtn.classList.add('hidden');
  };
  els.installPwaBtn.addEventListener('click', triggerPwaInstall);
  els.installPwaReleasesBtn.addEventListener('click', triggerPwaInstall);
}

async function bootstrap() {
  if ('serviceWorker' in navigator) {
    navigator.serviceWorker.register('/sw.js').catch(() => {});
  }

  wireEvents();
  switchTab('releases');

  // 1. Hydrate local IndexedDB caches
  const [cachedCatalog, cachedMcps, savedThreads, lastActiveId, savedModel] = await Promise.all([
    kvGet('catalog', null),
    kvGet('mcps', []),
    listThreads(),
    kvGet('activeThreadId', null),
    kvGet('selectedModel', null),
  ]);
  if (cachedCatalog) state.catalog = cachedCatalog;
  if (cachedMcps?.length) state.mcps = cachedMcps;
  if (savedModel) state.selectedModel = savedModel;
  state.threads = savedThreads;

  renderSkillsAndAgents();
  renderMcps();
  const initialThread = state.threads.some((t) => t.id === lastActiveId) ? lastActiveId : null;
  await selectThread(initialThread);

  // 2. Initialize Releases Mission Control + sync live server status
  await Promise.all([releasesController.init(), refreshServerState()]);
  setInterval(refreshServerState, 10000);
}

bootstrap();
