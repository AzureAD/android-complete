import { spawn } from 'node:child_process';
import { EventEmitter } from 'node:events';
import { resolveAgencyExecutable } from './mcp-inspector.mjs';

const DISABLED_AMBIENT_MCP_SERVERS = [
  'figma',
  'playwright',
  'azure-devops',
  'azure-devops-msazure',
  's360-breeze',
  'es-chat',
  'watch',
];

/**
 * Build the prompt sent to ACP, using native `/skill-name` slash dispatch whenever
 * the skill is registered in Copilot CLI's availableCommands.
 */
export function buildAcpPromptText({ text = '', skill = null, agent = null, availableCommands = [] }) {
  let finalPrompt = String(text || '').trim();
  if (skill && !finalPrompt.startsWith('/')) {
    const isNativeSlashCommand =
      availableCommands.length === 0 || availableCommands.some((cmd) => cmd.name === skill);
    if (isNativeSlashCommand) {
      finalPrompt = finalPrompt ? `/${skill} ${finalPrompt}` : `/${skill}`;
    } else {
      finalPrompt = finalPrompt
        ? `Read and follow the "${skill}" skill instructions, then handle this request:\n\n${finalPrompt}`
        : `Read and follow the "${skill}" skill instructions.`;
    }
  }
  if (agent) {
    finalPrompt = `[Follow the "${agent}" agent instructions in .github/agents/${agent}.agent.md]\n\n${finalPrompt}`.trim();
  }
  return finalPrompt;
}

/**
 * Build the scoped co-processor prompt for a release step skill invocation.
 * Explicitly instructs the skill NOT to print full release status tables and to return
 * a concise actionable diagnosis/summary plus any generated HTML report path.
 */
export function buildScopedSkillRunPrompt({
  skill = '',
  prompt = '',
  releaseId = '',
  phase = '',
  step = '',
  contextSummary = '',
  consoleOrigin = 'http://127.0.0.1:4317',
}) {
  const cleanSkill = String(skill || '').replace(/^\/+/, '').trim();
  const basePrompt = String(prompt || '').trim();
  const scopeTag = [releaseId && `release=${releaseId}`, phase && step ? `step=${phase}.${step}` : phase]
    .filter(Boolean)
    .join(' · ');
  const extraCtx = String(contextSummary || '').trim();
  const contextBlock = [scopeTag ? `[Context: ${scopeTag}]` : '', extraCtx].filter(Boolean).join('\n');
  const unblockEndpoint = releaseId
    ? `${consoleOrigin}/api/releases/${encodeURIComponent(releaseId)}/unblock`
    : `${consoleOrigin}/api/releases/<releaseId>/unblock`;
  const guardrail = [
    'IMPORTANT: Operate READ-ONLY by default — do NOT execute, drain, deliver, send emails/Teams messages, trigger pipelines, or mutate release state unless the user explicitly instructs you to execute an action. Do NOT print full release status tables; return a concise actionable diagnosis/summary and any generated HTML report path.',
    'CONSOLE ACTION BUTTONS (NO RAW CLI COMMANDS): NEVER instruct the user to run `python -m orchestrator.cli ...` in a terminal. Instead, when recommending a Console action while staying read-only, append a fenced `console-action` JSON block at the end of your reply so Release Console renders an interactive 1-click button directly in chat. Allowlisted schemas:',
    '```console-action\n{"type":"retry_step","phase":"<phase>","step":"<step>","reload_worker_first":true,"label":"Retry <step> (Keep Checkpoint)","description":"<what this does>"}\n```',
    '(Other allowlisted `type` values: `"rerun_step"` with `"phase","step","reason","prior_writer_stopped"`, `"drain"`, `"queue_auth_ui_tests"`, `"restart_worker"`, or `"open_url"` with `"url"`.)',
    `DIRECT EXECUTION WHEN EXPLICITLY ASKED: When the user explicitly asks you to execute/apply/run the fix (e.g., "do it", "fix it", "go ahead and retry"), execute it through the Release Console HTTP API via POST ${unblockEndpoint} with JSON body {"action": <allowlisted action object>} instead of invoking raw CLI subprocesses — this coordinates state locks, reloads the warm Python worker when "reload_worker_first": true, and updates the live UI automatically.`,
  ].join('\n');
  const body = [basePrompt, contextBlock, guardrail].filter(Boolean).join('\n\n');
  if (cleanSkill) {
    return `/${cleanSkill} ${body}`.trim();
  }
  return body;
}

/**
 * Extract a generated `.html` report path or HTTP(S)/file URL from assistant output if produced.
 */
export function extractGeneratedReportPath(text = '') {
  const src = String(text || '');
  if (!src) return null;

  // 1. Explicit file:// or https?:// URL ending in .html
  const urlMatch = src.match(/(?:https?:\/\/|file:\/\/\/?)[^\s"'`<>()]+?\.html\b/i);
  if (urlMatch) return urlMatch[0];

  // 2. Windows path ending in .html (e.g. C:\Users\...\android-release-reports\foo.html)
  const winMatch = src.match(/[A-Za-z]:\\(?:[^\\/:*?"<>|\r\n`']+\\)*[^\\/:*?"<>|\r\n`']+?\.html\b/i);
  if (winMatch) return winMatch[0];

  // 3. Relative or POSIX path ending in .html
  const relMatch = src.match(/(?:~\/|\.{0,2}\/|[A-Za-z0-9_.-]+\/)[A-Za-z0-9_./\\-]+?\.html\b/i);
  if (relMatch) return relMatch[0];

  return null;
}

/**
 * Persistent warm bridge to `agency copilot --acp`.
 * Keeps Agency's local HTTP MCP proxies and Copilot CLI warm across turns so
 * subsequent prompts stream immediately without cold-starting MCP proxies every turn.
 */
export class AgencyAcpBridge extends EventEmitter {
  constructor({ getWorkspaceRoot, mockRunner = null }) {
    super();
    this.getWorkspaceRoot = getWorkspaceRoot;
    this.mockRunner = mockRunner;
    this.autoApprove = true;
    this.child = null;
    this.nextRpcId = 1;
    this.pendingRpc = new Map();
    this.loadedSessions = new Set();
    this.sessionListeners = new Map();
    this.liveMcpProxies = {};
    this.availableModels = [];
    this.defaultModelId = 'auto';
    this.availableCommands = [];
    this.status = mockRunner ? 'ready' : 'stopped'; // 'stopped' | 'starting' | 'ready' | 'error'
    this.lastError = null;
    this.startupLogs = [];
    this.initPromise = null;
    this.warmSessionPromise = null;
  }

  getState() {
    return {
      status: this.status,
      pid: this.child?.pid || null,
      workspaceRoot: this.getWorkspaceRoot(),
      autoApprove: this.autoApprove,
      liveMcpProxies: { ...this.liveMcpProxies },
      availableModels: this.availableModels,
      defaultModelId: this.defaultModelId,
      availableCommandCount: this.availableCommands.length,
      warmSessionReady: Boolean(this.warmSessionPromise),
      lastError: this.lastError,
      startupLogs: this.startupLogs.slice(-25),
    };
  }

  setAutoApprove(enabled) {
    this.autoApprove = Boolean(enabled);
  }

  async ensureStarted() {
    if (this.mockRunner) {
      this.status = 'ready';
      return;
    }
    if (this.status === 'ready' && this.child && !this.child.killed) {
      return;
    }
    if (this.initPromise) {
      return this.initPromise;
    }
    this.initPromise = this._startInternal().finally(() => {
      this.initPromise = null;
    });
    return this.initPromise;
  }

  async restart() {
    await this.shutdown();
    await this.ensureStarted();
    if (!this.mockRunner) {
      this.prewarmSession();
    }
  }

  async shutdown() {
    this.warmSessionPromise = null;
    this.loadedSessions.clear();
    if (this.child) {
      const proc = this.child;
      this.child = null;
      try {
        proc.stdin.end();
      } catch {}
      try {
        proc.kill();
      } catch {}
    }
    for (const [, pending] of this.pendingRpc) {
      pending.reject(new Error('ACP bridge restarted'));
    }
    this.pendingRpc.clear();
    this.status = this.mockRunner ? 'ready' : 'stopped';
  }

  async _startInternal() {
    this.status = 'starting';
    this.lastError = null;
    this.liveMcpProxies = {};
    this.startupLogs = [];

    const exe = resolveAgencyExecutable();
    const cwd = this.getWorkspaceRoot();
    const args = [
      'copilot',
      '--no-config-plugins',
      '--acp',
      '--allow-all',
      '--no-auto-update',
      '--context',
      'long_context',
      ...DISABLED_AMBIENT_MCP_SERVERS.flatMap((name) => ['--disable-mcp-server', name]),
    ];

    const child = spawn(exe, args, {
      cwd,
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true,
      env: {
        ...process.env,
        COPILOT_ALLOW_ALL: 'true',
      },
    });
    this.child = child;

    let stdoutBuffer = '';
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', (chunk) => {
      stdoutBuffer += chunk;
      let idx;
      while ((idx = stdoutBuffer.indexOf('\n')) !== -1) {
        const line = stdoutBuffer.slice(0, idx).trim();
        stdoutBuffer = stdoutBuffer.slice(idx + 1);
        if (!line) continue;
        this._handleJsonRpcLine(line);
      }
    });

    let stderrBuffer = '';
    child.stderr.setEncoding('utf8');
    child.stderr.on('data', (chunk) => {
      stderrBuffer += chunk;
      let idx;
      while ((idx = stderrBuffer.indexOf('\n')) !== -1) {
        const line = stderrBuffer.slice(0, idx).trim();
        stderrBuffer = stderrBuffer.slice(idx + 1);
        if (!line) continue;
        this.startupLogs.push(line);
        if (this.startupLogs.length > 60) this.startupLogs.shift();

        const proxyMatch = line.match(/^-\s+([A-Za-z0-9_-]+):\s+(https?:\/\/[^\s]+)/);
        if (proxyMatch) {
          this.liveMcpProxies[proxyMatch[1]] = proxyMatch[2];
          this.emit('mcp_proxy', { name: proxyMatch[1], url: proxyMatch[2] });
        }
      }
    });

    child.on('error', (err) => {
      this.status = 'error';
      this.lastError = err.message;
    });

    child.on('close', (code) => {
      if (this.child === child) {
        this.child = null;
        this.status = 'stopped';
        this.loadedSessions.clear();
        this.warmSessionPromise = null;
        for (const [, pending] of this.pendingRpc) {
          pending.reject(new Error(`agency copilot --acp exited (code ${code})`));
        }
        this.pendingRpc.clear();
      }
    });

    await this._rpcRequest('initialize', {
      protocolVersion: 1,
      clientCapabilities: {
        _meta: {
          'github.com/copilot': {
            events: ['assistant.turn_start', 'assistant.idle', 'session.idle'],
          },
        },
      },
    });

    this.status = 'ready';
  }

  prewarmSession() {
    if (this.mockRunner) {
      return Promise.resolve({
        sessionId: `mock_session_${this.nextRpcId++}`,
        currentModelId: this.defaultModelId,
        availableModels: this.availableModels,
      });
    }
    if (this.warmSessionPromise) return this.warmSessionPromise;
    this.warmSessionPromise = this._createRawSession().catch((err) => {
      this.warmSessionPromise = null;
      throw err;
    });
    return this.warmSessionPromise;
  }

  async _createRawSession() {
    if (this.mockRunner) {
      const sessionId = `mock_session_${this.nextRpcId++}`;
      this.loadedSessions.add(sessionId);
      return {
        sessionId,
        currentModelId: this.defaultModelId,
        availableModels: this.availableModels,
      };
    }
    await this.ensureStarted();
    const res = await this._rpcRequest('session/new', {
      cwd: this.getWorkspaceRoot(),
      mcpServers: [],
    });
    const sessionId = res.sessionId;
    this.loadedSessions.add(sessionId);
    if (res.models?.availableModels?.length) {
      this.availableModels = res.models.availableModels.map((m) => ({
        id: m.modelId,
        name: m.name || m.modelId,
        description: m.description || '',
      }));
    }
    if (res.models?.currentModelId) {
      this.defaultModelId = res.models.currentModelId;
    }
    return {
      sessionId,
      currentModelId: res.models?.currentModelId || this.defaultModelId,
      availableModels: this.availableModels,
    };
  }

  /**
   * Create a clean, isolated ACP session without consuming the interactive chat prewarm slot.
   */
  async createIsolatedSession() {
    return this._createRawSession();
  }

  async createSession() {
    await this.ensureStarted();
    let session;
    if (this.warmSessionPromise) {
      const pendingWarm = this.warmSessionPromise;
      this.warmSessionPromise = null;
      try {
        session = await pendingWarm;
      } catch {
        session = await this._createRawSession();
      }
    } else {
      session = await this._createRawSession();
    }
    if (!this.mockRunner) {
      setTimeout(() => {
        this.prewarmSession().catch(() => {});
      }, 50);
    }
    return session;
  }

  async ensureSessionLoaded(sessionId) {
    await this.ensureStarted();
    if (this.loadedSessions.has(sessionId)) return sessionId;
    if (this.mockRunner) {
      this.loadedSessions.add(sessionId);
      return sessionId;
    }
    try {
      await this._rpcRequest('session/load', {
        sessionId,
        cwd: this.getWorkspaceRoot(),
        mcpServers: [],
      });
      this.loadedSessions.add(sessionId);
      return sessionId;
    } catch {
      const fresh = await this.createSession();
      return fresh.sessionId;
    }
  }

  async setModel(sessionId, modelId) {
    const activeId = await this.ensureSessionLoaded(sessionId);
    if (this.mockRunner) {
      return { ok: true, sessionId: activeId, modelId };
    }
    try {
      await this._rpcRequest('session/set_model', { sessionId: activeId, modelId });
      return { ok: true, sessionId: activeId, modelId };
    } catch (err) {
      return { ok: false, error: err.message };
    }
  }

  async cancelPrompt(sessionId) {
    if (!this.child || !sessionId) return;
    this._sendNotification('session/cancel', { sessionId });
  }

  /**
   * Stream a prompt turn on `sessionId`, calling `onEvent(evt)` for every incremental chunk/tool update.
   */
  async streamPrompt({ sessionId, text, skill, agent, modelId, onEvent }) {
    const activeSessionId = await this.ensureSessionLoaded(sessionId);
    if (activeSessionId !== sessionId) {
      onEvent({ type: 'session_switched', sessionId: activeSessionId });
    }

    if (modelId && modelId !== 'auto') {
      await this.setModel(activeSessionId, modelId).catch(() => {});
    }

    const finalPrompt = buildAcpPromptText({
      text,
      skill,
      agent,
      availableCommands: this.availableCommands,
    });

    if (this.mockRunner) {
      const result = await this.mockRunner({
        sessionId: activeSessionId,
        prompt: finalPrompt,
        skill,
        agent,
        modelId,
        onEvent,
      });
      return { sessionId: activeSessionId, ...(result || {}) };
    }

    const listener = (payload) => onEvent(payload);
    if (!this.sessionListeners.has(activeSessionId)) {
      this.sessionListeners.set(activeSessionId, new Set());
    }
    this.sessionListeners.get(activeSessionId).add(listener);

    try {
      const result = await this._rpcRequest('session/prompt', {
        sessionId: activeSessionId,
        prompt: [{ type: 'text', text: finalPrompt }],
      });
      return { sessionId: activeSessionId, ...result };
    } finally {
      const set = this.sessionListeners.get(activeSessionId);
      if (set) {
        set.delete(listener);
        if (set.size === 0) this.sessionListeners.delete(activeSessionId);
      }
    }
  }

  _rpcRequest(method, params) {
    if (!this.child || !this.child.stdin.writable) {
      return Promise.reject(new Error('ACP bridge process is not running'));
    }
    const id = this.nextRpcId++;
    const payload = JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n';
    return new Promise((resolve, reject) => {
      this.pendingRpc.set(id, { resolve, reject, method });
      this.child.stdin.write(payload);
    });
  }

  _sendNotification(method, params) {
    if (!this.child || !this.child.stdin.writable) return;
    this.child.stdin.write(JSON.stringify({ jsonrpc: '2.0', method, params }) + '\n');
  }

  _sendResponse(id, result) {
    if (!this.child || !this.child.stdin.writable) return;
    this.child.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, result }) + '\n');
  }

  _handleJsonRpcLine(line) {
    let msg;
    try {
      msg = JSON.parse(line);
    } catch {
      return;
    }

    if (msg.id !== undefined && msg.method === undefined) {
      const pending = this.pendingRpc.get(msg.id);
      if (!pending) return;
      this.pendingRpc.delete(msg.id);
      if (msg.error) {
        pending.reject(new Error(msg.error.message || JSON.stringify(msg.error)));
      } else {
        pending.resolve(msg.result);
      }
      return;
    }

    if (msg.id !== undefined && msg.method) {
      if (msg.method === 'session/request_permission') {
        const options = msg.params?.options || [];
        const allowOpt =
          options.find((o) => o.kind === 'allow_always') ||
          options.find((o) => o.kind === 'allow_once') ||
          options[0];
        if (this.autoApprove && allowOpt) {
          this._sendResponse(msg.id, {
            outcome: { outcome: 'selected', optionId: allowOpt.optionId },
          });
        } else {
          this._sendResponse(msg.id, { outcome: { outcome: 'cancelled' } });
        }
        return;
      }
      this._sendResponse(msg.id, null);
      return;
    }

    if (msg.method === 'session/update') {
      const { sessionId, update } = msg.params || {};
      if (update?.sessionUpdate === 'available_commands_update' && Array.isArray(update.availableCommands)) {
        this.availableCommands = update.availableCommands;
      }
      const listeners = this.sessionListeners.get(sessionId);
      if (listeners) {
        for (const fn of listeners) {
          fn({ type: 'session_update', sessionId, update });
        }
      }
      return;
    }

    if (msg.method === 'github.com/copilot/sessionEvent') {
      const { sessionId, type, data, agentId } = msg.params || {};
      const listeners = this.sessionListeners.get(sessionId);
      if (listeners) {
        for (const fn of listeners) {
          fn({ type: 'runtime_event', sessionId, eventType: type, data, agentId });
        }
      }
    }
  }
}
