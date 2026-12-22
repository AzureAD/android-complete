import { spawn, spawnSync } from 'node:child_process';
import { EventEmitter } from 'node:events';
import os from 'node:os';
import path from 'node:path';
import { resolveAgencyExecutable } from './mcp-inspector.mjs';

const ALL_CLI_DISABLED_MCPS = [
  'figma',
  'playwright',
  'azure-devops',
  'azure-devops-msazure',
  's360-breeze',
  'es-chat',
  'watch',
  'ado',
  'kusto',
  'icm',
  'workiq',
  'm365-user',
];

export const CONSOLE_MCP_CATALOG = [
  { id: 'ado', label: 'ADO', description: 'Pipelines, builds, PRs & Test Plans', proxies: ['ado'] },
  { id: 'kusto', label: 'Kusto', description: 'Android & Authenticator telemetry', proxies: ['kusto'] },
  { id: 'icm', label: 'IcM', description: 'Active incidents & primary on-call', proxies: ['icm'] },
  { id: 'workiq', label: 'WorkIQ', description: 'Calendar, mail, Teams & roster', proxies: ['workiq', 'm365-user'] },
];

const VALID_MCP_IDS = new Set(CONSOLE_MCP_CATALOG.map((m) => m.id));

/**
 * Deterministically select the minimal set of MCP groups needed for a Release Console
 * AI Assistance turn based on the active step's contract (`requiredTools`), phase/step,
 * invoked skill, and prompt keywords.
 */
export function resolveSmartMcpSelection({
  phase = '',
  step = '',
  skill = '',
  prompt = '',
  requiredTools = [],
} = {}) {
  const chosen = new Set();
  const cleanSkill = String(skill || '').replace(/^\/+/, '').trim().toLowerCase();
  const p = String(phase || '').trim().toLowerCase();
  const s = String(step || '').trim().toLowerCase();
  const text = String(prompt || '');

  for (const rawTool of Array.isArray(requiredTools) ? requiredTools : []) {
    const t = String(rawTool || '').trim().toLowerCase();
    if (t === 'az') chosen.add('ado');
    else if (t === 'kusto') chosen.add('kusto');
    else if (t === 'icm') chosen.add('icm');
    else if (t === 'workiq' || t === 'microsoft_teams' || t === 'teams' || t === 'mail' || t === 'calendar') {
      chosen.add('workiq');
    }
  }

  if (cleanSkill === 'kusto-analyst') {
    chosen.add('kusto');
  } else if (cleanSkill === 'release-monitoring-report' || cleanSkill === 'oncall-weekly-telemetry-report') {
    chosen.add('kusto');
    chosen.add('icm');
    chosen.add('ado');
  } else if (cleanSkill === 'incident-investigator' || cleanSkill === 'aria-alert-investigator') {
    chosen.add('icm');
    chosen.add('kusto');
    chosen.add('ado');
  } else if (['release-helper', 'pbi-creator', 'test-planner', 'feature-planner'].includes(cleanSkill)) {
    chosen.add('ado');
  }

  if (p === 'readiness') {
    if (/oncall|oce|icm|incident/.test(s)) {
      chosen.add('icm');
      chosen.add('workiq');
    } else if (/ccd|calendar|schedule|roster/.test(s)) {
      chosen.add('workiq');
      chosen.add('ado');
    } else {
      chosen.add('ado');
      chosen.add('icm');
    }
  } else if (p === 'monitor') {
    chosen.add('kusto');
    chosen.add('icm');
    chosen.add('ado');
  } else if (p === 'build_verify') {
    if (s === 'telemetry_verify') chosen.add('kusto');
    chosen.add('ado');
  } else if (p === 'bug_bash') {
    if (s === 'distribute_tests') {
      chosen.add('ado');
      chosen.add('workiq');
      chosen.add('icm');
    } else if (['send_invite', 'activate_chat', 'bugbash_updates', 'notify_native_auth'].includes(s)) {
      chosen.add('workiq');
      chosen.add('ado');
    } else {
      chosen.add('ado');
    }
  } else if (p === 'ccd' || p === 'finalize' || p === 'rollout_start') {
    chosen.add('ado');
  }

  if (/\bkusto|telemetry|android_spans|crash(?:es)?|vitals|anr\b/i.test(text)) {
    chosen.add('kusto');
  }
  if (/\bicm|incident|outage|on-?call|\boce\b|sev\s*[0-4]\b/i.test(text)) {
    chosen.add('icm');
  }
  if (/\bcalendar|invite|\boof\b|out of office|teams|chat|email|mail|roster|meeting\b/i.test(text)) {
    chosen.add('workiq');
  }
  if (/\bpipeline|build|mrwp|\bpr\b|pull request|test plan|suite|artifact|\bado\b|stage|flank\b/i.test(text)) {
    chosen.add('ado');
  }

  if (chosen.size === 0) {
    chosen.add('ado');
    chosen.add('icm');
  }

  return CONSOLE_MCP_CATALOG.map((m) => m.id).filter((id) => chosen.has(id));
}

export function normalizeMcpSelection(mcpIds) {
  if (!Array.isArray(mcpIds)) return [];
  const wanted = new Set(mcpIds.map((x) => String(x || '').trim().toLowerCase()).filter((x) => VALID_MCP_IDS.has(x)));
  return CONSOLE_MCP_CATALOG.map((m) => m.id).filter((id) => wanted.has(id));
}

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
    'IMPORTANT: Operate READ-ONLY by default for Tier 2/3 state mutations and code changes; follow the 3-tier safety & unblocking protocol below:',
    '- TIER 1 (Safe / Reversible local or read-only recovery: `restart_worker`, `verify_readiness`, `retry_step` on read-only pollers, `drain`): Emit a 1-click `console-action` button, or when `🔧 Code Fixes On` is enabled, you may call POST ' + unblockEndpoint + ' with header `X-Release-Console-Token` read from `.release-runs\\.console-auth.token`.',
    '- TIER 2 (State or ADO pipeline recovery: `rerun_step` with optional `"params":{...}`, `complete_manually`, `skip_step`, `retry_failed_pipeline_stages`, `queue_auth_ui_tests`, or multi-step `"sequence"`): During initial diagnosis, DO NOT mutate state yet — emit an executable 1-click `console-action` JSON block (NEVER fall back to `open_url` if a real Console action or `sequence` can resolve it!). Include `"requires_confirmation": true` and a clear `"warning"` explaining what changes and whether it cannot be undone. When the user explicitly replies to execute (e.g., "do it", "fix it", "go ahead"), execute the full recovery via POST ' + unblockEndpoint + ' (including header `X-Release-Console-Token` from `.release-runs\\.console-auth.token`) and confirm the step unblocked.',
    '- TIER 3 (Irreversible external publish / Play Store ring promotions / PROD approvals / gate overrides): NEVER auto-execute — ALWAYS require explicit human confirmation with a prominent warning that the action cannot be undone.',
    '- SUPERVISED CODE SELF-CORRECTION: If you detect a real bug in `release-agent/` code itself, DO NOT silently edit code during diagnosis. Pinpoint the exact file/line and minimal fix. Only when the user explicitly approves fixing the code, edit the file, run targeted `pytest` / `node --test` to verify, then reload the warm Python worker via `{"type":"retry_step","phase":"...","step":"...","reload_worker_first":true}`.',
    'CONSOLE ACTION BUTTONS (NO RAW CLI COMMANDS): NEVER instruct the user to run `python -m orchestrator.cli ...` in a terminal. Emit fenced `console-action` JSON blocks so Release Console renders interactive 1-click buttons directly in chat. Allowlisted schemas:',
    '```console-action\n{"type":"rerun_step","phase":"<phase>","step":"<step>","params":{"build_id":"123"},"reason":"<why>","auto_drain":true,"label":"<button label>","description":"<what this does>"}\n```',
    '(All allowlisted `type` values: `"retry_step"`, `"rerun_step"` (supports `"params"`, `"reason"`, `"prior_writer_stopped"`, `"auto_drain"`, `"reload_worker_first"`), `"complete_manually"` (`"phase","step","note","auto_drain"`), `"skip_step"` (`"phase","step","reason","auto_drain"`), `"retry_failed_pipeline_stages"` (`"phase","step"`), `"verify_readiness"`, `"queue_auth_ui_tests"`, `"drain"`, `"restart_worker"`, `"sequence"` (`"steps":[...]` up to 5 actions, e.g. fix + drain), or `"open_url"` ONLY when no programmatic action exists.)',
    'Do NOT print full release status tables; return a concise actionable diagnosis/summary and any generated HTML report path.',
  ].join('\n');
  const body = [basePrompt, contextBlock, guardrail].filter(Boolean).join('\n\n');
  if (cleanSkill) {
    return `/${cleanSkill} ${body}`.trim();
  }
  return body;
}

function isAllowedLocalReportPath(rawPath = '') {
  const cleaned = String(rawPath || '')
    .replace(/^file:\/\/\/?/i, '')
    .replace(/\\/g, '/')
    .toLowerCase();
  if (!cleaned.endsWith('.html')) return false;
  if (/(?:^|\/)(?:android-release-reports|android-oce-reports)\//.test(cleaned)) return true;
  const customDir = String(process.env.RELEASE_AGENT_REPORTS_DIR || '')
    .trim()
    .replace(/\\/g, '/')
    .replace(/\/+$/, '')
    .toLowerCase();
  if (customDir && cleaned.startsWith(`${customDir}/`)) return true;
  return false;
}

/**
 * Extract a generated `.html` report path or HTTP(S) URL from assistant output if produced.
 * Local/file paths are restricted to `android-release-reports` / `android-oce-reports` (or
 * `RELEASE_AGENT_REPORTS_DIR`) so repo source files like `console/public/index.html` are ignored.
 */
export function extractGeneratedReportPath(text = '') {
  const src = String(text || '');
  if (!src) return null;

  // 1. Explicit https?:// URL ending in .html
  const httpMatch = src.match(/https?:\/\/[^\s"'`<>()]+?\.html\b/i);
  if (httpMatch) return httpMatch[0];

  // 2. Explicit file:// URL ending in .html inside a report directory
  for (const m of src.matchAll(/file:\/\/\/?[^\s"'`<>()]+?\.html\b/gi)) {
    if (isAllowedLocalReportPath(m[0])) return m[0];
  }

  // 3. Windows path ending in .html inside a report directory (e.g. C:\Users\...\android-release-reports\foo.html)
  for (const m of src.matchAll(/[A-Za-z]:\\(?:[^\\/:*?"<>|\r\n`']+\\)*[^\\/:*?"<>|\r\n`']+?\.html\b/gi)) {
    if (isAllowedLocalReportPath(m[0])) return m[0];
  }

  // 4. Relative or POSIX path ending in .html inside a report directory
  for (const m of src.matchAll(/(?:~\/|\.{0,2}\/|[A-Za-z0-9_.-]+\/)[A-Za-z0-9_./\\-]+?\.html\b/gi)) {
    if (isAllowedLocalReportPath(m[0])) return m[0];
  }

  return null;
}

const READ_ONLY_MCP_TOOL_PATTERNS = [
  /^(?:agency-)?kusto[_-](?:kusto_)?(?:query|describe|list|sample|known_services|show_queryplan)/i,
  /^(?:agency-)?icm[_-](?:get_|search_|is_)/i,
  /^(?:agency-)?ado[_-](?:core_list|pipelines_build|pipelines_definition|pipelines_artifact|repo_branch|repo_file|repo_repository|repo_search_commits|repo_pull_request$|repo_pull_request_thread$|search_|wit_query|wit_work_item$)/i,
  /^(?:agency-)?(?:workiq|m365-user)[_-](?:fetch|get_|list_|search_|discover|retrieve|ask)/i,
];

const READ_ONLY_DISPLAY_TITLE_RE =
  /^(?:get|list|read|view|fetch|search|find|query|describe|show|inspect|check|sample|lookup|discover|retrieve|ask|explain|summarize|analyze|preview|count|diff|run\s+(?:kql|query))\b/i;

const MUTATING_TOOL_PATTERN =
  /(?:^|[_.\-\s])(write|edit|delete|remove|create|update|upsert|send|post|reply|submit|approve|merge|push|commit|queue|trigger|halt|upload|patch|put|set|cancel|resolve|mitigate|acknowledge|transfer|declare|rename|archive|install|uninstall)(?:$|[_.\-\s])/i;

const SAFE_READ_ONLY_SHELL_RE =
  /^\s*(?:git\s+(?:(?:-C\s+(?:"[^"]+"|'[^']+'|[^\s;&|><`$()]+)|--no-pager)\s+)*(?:log|show|diff|tag|status|rev-parse|rev-list|describe|ls-tree|remote\s+-v|branch\s+(?:-a|--list))\b|(?:(?:pwsh|powershell(?:\.exe)?)\s+(?:-(?:NoProfile|NonInteractive)\s+|-(?:ExecutionPolicy)\s+\w+\s+)*-File\s+)?(?:"|\')?(?:\.[\\/])?\.github[\\/]skills[\\/]release-monitoring-report[\\/]assets[\\/]scripts[\\/](?:find-suspect-prs|run-kql)\.ps1(?:"|\')?(?:\s|$))/i;

const UNSAFE_UNQUOTED_SHELL_META_RE = /[;&|><`\r\n]|(?:\$\()/;
const UNSAFE_EXPANSION_OUTSIDE_SINGLE_QUOTES_RE = /[`\r\n]|(?:\$\()/;

function stripQuotedForShellScan(cmd) {
  let out = '';
  let quote = null;
  for (let i = 0; i < cmd.length; i++) {
    const ch = cmd[i];
    if (quote) {
      if (ch === '\\' && quote === '"' && i + 1 < cmd.length) {
        i += 1;
        continue;
      }
      if (ch === quote) quote = null;
      continue;
    }
    if (ch === "'" || ch === '"') {
      quote = ch;
      out += ' ';
      continue;
    }
    out += ch;
  }
  return out;
}

function stripSingleQuoted(cmd) {
  let out = '';
  let inSingle = false;
  for (let i = 0; i < cmd.length; i++) {
    const ch = cmd[i];
    if (inSingle) {
      if (ch === "'") inSingle = false;
      continue;
    }
    if (ch === "'") {
      inSingle = true;
      continue;
    }
    out += ch;
  }
  return out;
}

/**
 * Determine whether an ACP `session/request_permission` request is strictly read-only.
 * Used to enforce read-only execution for unattended background AI triage sessions so
 * prompt-injected logs/crash strings cannot invoke write tools or arbitrary shell commands.
 */
export function isReadOnlyToolPermission(params) {
  const toolCall = params?.toolCall && typeof params.toolCall === 'object' ? params.toolCall : {};
  const kind = String(toolCall.kind || '').trim().toLowerCase();
  const title = String(toolCall.title || '').trim();
  const rawInput = toolCall.rawInput && typeof toolCall.rawInput === 'object' ? toolCall.rawInput : {};

  if (['edit', 'write', 'delete', 'move'].includes(kind)) {
    return false;
  }

  if (kind === 'execute' || /\b(?:powershell|bash|shell|terminal|exec|run_command)\b/i.test(title)) {
    const cmd = String(rawInput.command || rawInput.cmd || title || '').trim();
    if (!cmd) return false;
    if (UNSAFE_EXPANSION_OUTSIDE_SINGLE_QUOTES_RE.test(stripSingleQuoted(cmd))) return false;
    if (UNSAFE_UNQUOTED_SHELL_META_RE.test(stripQuotedForShellScan(cmd))) return false;
    return SAFE_READ_ONLY_SHELL_RE.test(cmd);
  }

  if (kind === 'read' || kind === 'search' || kind === 'fetch') {
    return !MUTATING_TOOL_PATTERN.test(title);
  }

  if (READ_ONLY_MCP_TOOL_PATTERNS.some((re) => re.test(title))) {
    return !MUTATING_TOOL_PATTERN.test(title);
  }

  if (READ_ONLY_DISPLAY_TITLE_RE.test(title)) {
    return !MUTATING_TOOL_PATTERN.test(title);
  }

  if (/^(?:view|read_file|grep|glob|list_dir|find_files)$/i.test(title)) {
    return true;
  }

  return false;
}

const SAFE_REPORT_SCRIPT_RE =
  /^\s*(?:(?:pwsh|powershell(?:\.exe)?)\s+(?:-(?:NoProfile|NonInteractive)\s+|-(?:ExecutionPolicy)\s+\w+\s+)*-File\s+)?(?:"|\')?(?:\.[\\/])?\.github[\\/]skills[\\/](?:release-monitoring-report|oncall-weekly-telemetry-report)[\\/][^\s;&|><`$()]+?\.ps1(?:"|\')?(?:\s|$)/i;

function isReportOutputPathAllowed(rawTarget = '') {
  const cleaned = String(rawTarget || '').trim().replace(/^file:\/\/\/?/i, '');
  if (!cleaned) return false;
  const ext = path.extname(cleaned).toLowerCase();
  if (!['.html', '.json', '.jsonl'].includes(ext)) return false;
  const resolved = path.resolve(cleaned.replace(/^~(?=[\\/])/, os.homedir()));
  const norm = process.platform === 'win32' ? resolved.toLowerCase() : resolved;
  const home = os.homedir();
  const envDir = String(process.env.RELEASE_AGENT_REPORTS_DIR || '').trim();
  const roots = [
    path.resolve(home, 'android-release-reports'),
    path.resolve(home, 'android-oce-reports'),
    ...(envDir ? [path.resolve(envDir)] : []),
  ];
  return roots.some((r) => {
    const nr = (process.platform === 'win32' ? r.toLowerCase() : r) + path.sep;
    return norm.startsWith(nr);
  });
}

function isSupervisedWorkspaceEditAllowed(rawTarget = '', workspaceRoot = '') {
  const cleaned = String(rawTarget || '').trim().replace(/^file:\/\/\/?/i, '');
  if (!cleaned || !workspaceRoot) return false;
  const resolved = path.resolve(workspaceRoot, cleaned);
  const rootResolved = path.resolve(workspaceRoot);
  const norm = process.platform === 'win32' ? resolved.toLowerCase() : resolved;
  const normRoot = (process.platform === 'win32' ? rootResolved.toLowerCase() : rootResolved) + path.sep;
  if (!norm.startsWith(normRoot)) return false;
  const rel = norm.slice(normRoot.length).replace(/\\/g, '/');
  if (rel.startsWith('.git/') || rel.startsWith('.release-runs/')) return false;
  return true;
}

function extractToolCallPaths(toolCall = {}) {
  const rawInput = toolCall.rawInput && typeof toolCall.rawInput === 'object' ? toolCall.rawInput : {};
  const paths = [];
  for (const key of ['path', 'file_path', 'filePath', 'target_file', 'filename']) {
    const val = String(rawInput[key] || '').trim();
    if (val) paths.push(val);
  }
  if (Array.isArray(toolCall.locations)) {
    for (const loc of toolCall.locations) {
      if (!loc || typeof loc !== 'object') continue;
      const p = String(loc.path || loc.uri || '').trim();
      if (p) paths.push(p);
    }
  }
  if (Array.isArray(toolCall.content)) {
    for (const item of toolCall.content) {
      if (!item || typeof item !== 'object') continue;
      const p = String(item.path || item.uri || '').trim();
      if (p) paths.push(p);
    }
  }
  return Array.from(new Set(paths));
}

/**
 * Evaluate interactive ✨ AI Assistance (`/skill-run`) tool permissions:
 *  - `'safe'` (default): allows read-only tools/MCPs/git/report-scripts PLUS writing `.html`/`.json`
 *    files strictly inside `~/android-release-reports/` or `~/android-oce-reports/`.
 *  - `'allow_edits'` (opt-in drawer toggle): allows workspace file edits (checking `rawInput` AND
 *    ACP `toolCall.locations`), dev/test shell commands, and localhost `/unblock` calls, while
 *    STILL blocking raw MCP writes (`agency-*`) and direct edits to `.git/` or `.release-runs/`.
 */
export function isSafeDrawerToolPermission(params, { allowEdits = false, workspaceRoot = '' } = {}) {
  if (isReadOnlyToolPermission(params)) return true;

  const toolCall = params?.toolCall && typeof params.toolCall === 'object' ? params.toolCall : {};
  const kind = String(toolCall.kind || '').trim().toLowerCase();
  const title = String(toolCall.title || '').trim();
  const rawInput = toolCall.rawInput && typeof toolCall.rawInput === 'object' ? toolCall.rawInput : {};

  // Never permit raw MCP writes (email, Teams, ADO pipeline approvals/PR writes, IcM mutations) directly from ACP
  if (/^agency[_-]/i.test(title)) {
    return false;
  }

  const targetPaths = extractToolCallPaths(toolCall);
  const isFileWrite =
    ['edit', 'write', 'create'].includes(kind) ||
    /^(?:edit_file|create_file|write_file|replace_string|apply_patch)\b/i.test(title) ||
    (/^(?:edit|create|write)\b/i.test(title) && (targetPaths.length > 0 || /^(?:edit|create|write)(?:\s+file)?$/i.test(title)));

  if (isFileWrite) {
    if (targetPaths.length > 0) {
      if (targetPaths.every((p) => isReportOutputPathAllowed(p))) return true;
      if (
        allowEdits &&
        targetPaths.every((p) => isReportOutputPathAllowed(p) || isSupervisedWorkspaceEditAllowed(p, workspaceRoot))
      ) {
        return true;
      }
      return false;
    }
    // Some ACP `session/request_permission` frames for `edit`/`create` omit `rawInput.path` and `locations`.
    return Boolean(allowEdits);
  }

  if (kind === 'execute' || /\b(?:powershell|bash|shell|terminal|exec|run_command)\b/i.test(title)) {
    if (allowEdits) return true;
    const cmd = String(rawInput.command || rawInput.cmd || title || '').trim();
    if (!cmd) return false;
    if (UNSAFE_EXPANSION_OUTSIDE_SINGLE_QUOTES_RE.test(stripSingleQuoted(cmd))) return false;
    if (UNSAFE_UNQUOTED_SHELL_META_RE.test(stripQuotedForShellScan(cmd))) return false;
    return SAFE_REPORT_SCRIPT_RE.test(cmd);
  }

  return false;
}

/**
 * Persistent warm bridge to `agency copilot --acp`.
 * Keeps Agency's local HTTP MCP proxies and Copilot CLI warm across turns so
 * subsequent prompts stream immediately without cold-starting MCP proxies every turn.
 */
export class AgencyAcpBridge extends EventEmitter {
  constructor({ getWorkspaceRoot, mockRunner = null, controlRpcTimeoutMs = 120_000, rpcTimeoutMs = null }) {
    super();
    this.getWorkspaceRoot = getWorkspaceRoot;
    this.mockRunner = mockRunner;
    const rawTimeout = rpcTimeoutMs !== null ? rpcTimeoutMs : controlRpcTimeoutMs;
    this.controlRpcTimeoutMs = Number.isFinite(rawTimeout) && rawTimeout > 0 ? rawTimeout : 120_000;
    this.autoApprove = true;
    this.child = null;
    this.nextRpcId = 1;
    this.pendingRpc = new Map();
    this.loadedSessions = new Set();
    this.readOnlySessions = new Set();
    this.drawerSessionModes = new Map();
    this.sessionMcpSignatures = new Map();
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
      mcpCatalog: CONSOLE_MCP_CATALOG,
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
    this.readOnlySessions.clear();
    this.drawerSessionModes.clear();
    this.sessionMcpSignatures.clear();
    if (this.child) {
      const proc = this.child;
      this.child = null;
      try {
        proc.stdin.end();
      } catch {}
      if (process.platform === 'win32' && Number.isInteger(proc.pid) && proc.pid > 0) {
        try {
          spawnSync('taskkill', ['/PID', String(proc.pid), '/T', '/F'], {
            windowsHide: true,
            stdio: 'ignore',
            timeout: 5000,
          });
        } catch {}
      }
      try {
        proc.kill();
      } catch {}
    }
    for (const [, pending] of this.pendingRpc) {
      if (pending.timer) clearTimeout(pending.timer);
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
      '--no-auto-update',
      '--context',
      'long_context',
      '--disable-builtin-mcps',
      ...ALL_CLI_DISABLED_MCPS.flatMap((name) => ['--disable-mcp-server', name]),
    ];

    const child = spawn(exe, args, {
      cwd,
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true,
      env: {
        ...process.env,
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
        this.readOnlySessions.clear();
        this.drawerSessionModes.clear();
        this.sessionMcpSignatures.clear();
        this.warmSessionPromise = null;
        for (const [, pending] of this.pendingRpc) {
          if (pending.timer) clearTimeout(pending.timer);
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

  _buildAcpMcpServers(mcpIds = ['ado', 'icm']) {
    const cleanIds = normalizeMcpSelection(mcpIds);
    const servers = [];
    const seenProxies = new Set();
    for (const id of cleanIds) {
      const entry = CONSOLE_MCP_CATALOG.find((m) => m.id === id);
      if (!entry) continue;
      for (const proxyName of entry.proxies) {
        if (seenProxies.has(proxyName)) continue;
        const url = this.liveMcpProxies[proxyName];
        if (url) {
          seenProxies.add(proxyName);
          servers.push({
            type: 'http',
            name: `agency-${proxyName}`,
            url,
            headers: [],
          });
        }
      }
    }
    return { mcpIds: cleanIds, signature: cleanIds.join(','), mcpServers: servers };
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
    this.warmSessionPromise = this._createRawSession(['ado', 'icm']).catch((err) => {
      this.warmSessionPromise = null;
      throw err;
    });
    return this.warmSessionPromise;
  }

  async _createRawSession(mcpIds = ['ado', 'icm']) {
    const { mcpIds: cleanIds, signature, mcpServers } = this._buildAcpMcpServers(mcpIds);
    if (this.mockRunner) {
      const sessionId = `mock_session_${this.nextRpcId++}`;
      this.loadedSessions.add(sessionId);
      this.sessionMcpSignatures.set(sessionId, signature);
      return {
        sessionId,
        mcpIds: cleanIds,
        currentModelId: this.defaultModelId,
        availableModels: this.availableModels,
      };
    }
    await this.ensureStarted();
    const res = await this._rpcRequest('session/new', {
      cwd: this.getWorkspaceRoot(),
      mcpServers,
    });
    const sessionId = res.sessionId;
    this.loadedSessions.add(sessionId);
    this.sessionMcpSignatures.set(sessionId, signature);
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
      mcpIds: cleanIds,
      currentModelId: res.models?.currentModelId || this.defaultModelId,
      availableModels: this.availableModels,
    };
  }

  /**
   * Create a clean, isolated ACP session scoped to the requested MCP server IDs.
   * When `readOnly: true`, `session/request_permission` strictly enforces read-only tools.
   */
  async createIsolatedSession(mcpIds = ['ado', 'icm'], { readOnly = false, permissionMode = null } = {}) {
    const session = await this._createRawSession(mcpIds);
    if (session?.sessionId) {
      if (readOnly) {
        this.readOnlySessions.add(session.sessionId);
      }
      if (permissionMode === 'safe' || permissionMode === 'allow_edits') {
        this.drawerSessionModes.set(session.sessionId, permissionMode);
      }
    }
    return session;
  }

  async createSession(mcpIds = ['ado', 'kusto', 'icm', 'workiq']) {
    await this.ensureStarted();
    const { signature } = this._buildAcpMcpServers(mcpIds);
    let session;
    if (this.warmSessionPromise) {
      const pendingWarm = this.warmSessionPromise;
      this.warmSessionPromise = null;
      try {
        const candidate = await pendingWarm;
        if (this.sessionMcpSignatures.get(candidate.sessionId) === signature) {
          session = candidate;
        } else {
          session = await this._createRawSession(mcpIds);
        }
      } catch {
        session = await this._createRawSession(mcpIds);
      }
    } else {
      session = await this._createRawSession(mcpIds);
    }
    if (!this.mockRunner) {
      setTimeout(() => {
        this.prewarmSession().catch(() => {});
      }, 50);
    }
    return session;
  }

  async ensureSessionLoaded(sessionId, mcpIds = null) {
    await this.ensureStarted();
    const hasTargetMcps = Array.isArray(mcpIds);
    const { signature, mcpServers } = this._buildAcpMcpServers(
      hasTargetMcps ? mcpIds : ['ado', 'icm']
    );
    if (!sessionId) {
      const fresh = await this._createRawSession(hasTargetMcps ? mcpIds : ['ado', 'icm']);
      return fresh.sessionId;
    }
    const currentSig = this.sessionMcpSignatures.get(sessionId);
    if (this.loadedSessions.has(sessionId) && (!hasTargetMcps || currentSig === signature)) {
      return sessionId;
    }
    if (this.mockRunner) {
      this.loadedSessions.add(sessionId);
      if (hasTargetMcps || currentSig === undefined) {
        this.sessionMcpSignatures.set(sessionId, signature);
      }
      return sessionId;
    }
    try {
      await this._rpcRequest('session/load', {
        sessionId,
        cwd: this.getWorkspaceRoot(),
        mcpServers,
      });
      this.loadedSessions.add(sessionId);
      this.sessionMcpSignatures.set(sessionId, signature);
      return sessionId;
    } catch {
      const fresh = await this._createRawSession(hasTargetMcps ? mcpIds : ['ado', 'icm']);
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
  async streamPrompt({
    sessionId,
    text,
    skill,
    agent,
    modelId,
    mcpIds = null,
    readOnly = false,
    permissionMode = null,
    idleTimeoutMs = 0,
    onEvent,
  }) {
    const activeSessionId = await this.ensureSessionLoaded(sessionId, mcpIds);
    if (readOnly && activeSessionId) {
      this.readOnlySessions.add(activeSessionId);
    }
    if (activeSessionId && (permissionMode === 'safe' || permissionMode === 'allow_edits')) {
      this.drawerSessionModes.set(activeSessionId, permissionMode);
    }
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
        mcpIds: Array.isArray(mcpIds) ? normalizeMcpSelection(mcpIds) : null,
        onEvent,
      });
      return { sessionId: activeSessionId, ...(result || {}) };
    }

    const effectiveIdleMs = Number.isFinite(idleTimeoutMs) && idleTimeoutMs > 0 ? idleTimeoutMs : 0;
    let idleTimer = null;
    let rejectIdle = null;
    const armIdleWatchdog = () => {
      if (!effectiveIdleMs) return;
      if (idleTimer) clearTimeout(idleTimer);
      idleTimer = setTimeout(() => {
        this.cancelPrompt(activeSessionId).catch(() => {});
        for (const [rpcId, entry] of this.pendingRpc.entries()) {
          if (entry.method === 'session/prompt' && entry.sessionId === activeSessionId) {
            if (entry.timer) clearTimeout(entry.timer);
            this.pendingRpc.delete(rpcId);
          }
        }
        rejectIdle?.(new Error(`ACP session/prompt idle timeout after ${effectiveIdleMs}ms without activity`));
      }, effectiveIdleMs);
    };

    const listener = (payload) => {
      armIdleWatchdog();
      onEvent(payload);
    };
    if (!this.sessionListeners.has(activeSessionId)) {
      this.sessionListeners.set(activeSessionId, new Set());
    }
    this.sessionListeners.get(activeSessionId).add(listener);

    try {
      // Never enforce a short static wall-clock timeout on streaming `session/prompt` turns;
      // multi-repo MCP/Kusto/reasoning turns can run 15-30+ min while streaming events,
      // while optional `idleTimeoutMs` catches dead/wedged pipes that stop emitting updates.
      const rpcPromise = this._rpcRequest(
        'session/prompt',
        {
          sessionId: activeSessionId,
          prompt: [{ type: 'text', text: finalPrompt }],
        },
        0
      );
      const result = effectiveIdleMs
        ? await Promise.race([
            rpcPromise,
            new Promise((_, reject) => {
              rejectIdle = reject;
              armIdleWatchdog();
            }),
          ])
        : await rpcPromise;
      return { sessionId: activeSessionId, ...result };
    } finally {
      if (idleTimer) clearTimeout(idleTimer);
      const set = this.sessionListeners.get(activeSessionId);
      if (set) {
        set.delete(listener);
        if (set.size === 0) this.sessionListeners.delete(activeSessionId);
      }
    }
  }

  _rpcRequest(method, params, timeoutMs = undefined) {
    if (!this.child || !this.child.stdin.writable) {
      return Promise.reject(new Error('ACP bridge process is not running'));
    }
    const id = this.nextRpcId++;
    const payload = JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n';
    const resolvedTimeout =
      timeoutMs !== undefined
        ? timeoutMs
        : method === 'session/prompt'
          ? 0
          : this.controlRpcTimeoutMs;
    return new Promise((resolve, reject) => {
      const effectiveTimeout = Number.isFinite(resolvedTimeout) && resolvedTimeout > 0 ? resolvedTimeout : 0;
      const timer = effectiveTimeout
        ? setTimeout(() => {
            if (!this.pendingRpc.has(id)) return;
            this.pendingRpc.delete(id);
            if (params?.sessionId) {
              this.cancelPrompt(params.sessionId).catch(() => {});
            }
            reject(new Error(`ACP RPC '${method}' timed out after ${effectiveTimeout}ms`));
          }, effectiveTimeout)
        : null;
      timer?.unref?.();
      this.pendingRpc.set(id, { resolve, reject, method, sessionId: params?.sessionId || null, timer });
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
      if (pending.timer) clearTimeout(pending.timer);
      if (msg.error) {
        pending.reject(new Error(msg.error.message || JSON.stringify(msg.error)));
      } else {
        pending.resolve(msg.result);
      }
      return;
    }

    if (msg.id !== undefined && msg.method) {
      if (msg.method === 'session/request_permission') {
        const sid = msg.params?.sessionId;
        const isReadOnly = Boolean(sid && this.readOnlySessions.has(sid));
        const drawerMode = sid ? this.drawerSessionModes.get(sid) || null : null;
        const isScopedPolicy = isReadOnly || Boolean(drawerMode);
        const options = msg.params?.options || [];
        const allowOpt = isScopedPolicy
          ? options.find((o) => o.kind === 'allow_once') || options.find((o) => o.kind === 'allow_always') || options[0]
          : options.find((o) => o.kind === 'allow_always') || options.find((o) => o.kind === 'allow_once') || options[0];
        const rejectOpt =
          options.find((o) => o.kind === 'reject_once') ||
          options.find((o) => o.kind === 'reject_always') ||
          null;
        const permitted = isReadOnly
          ? isReadOnlyToolPermission(msg.params)
          : drawerMode
            ? isSafeDrawerToolPermission(msg.params, {
                allowEdits: drawerMode === 'allow_edits',
                workspaceRoot: this.getWorkspaceRoot(),
              })
            : Boolean(this.autoApprove);
        if (permitted && allowOpt) {
          this._sendResponse(msg.id, {
            outcome: { outcome: 'selected', optionId: allowOpt.optionId },
          });
        } else {
          const toolCall = msg.params?.toolCall || {};
          const rawInput = toolCall.rawInput && typeof toolCall.rawInput === 'object' ? toolCall.rawInput : {};
          const listeners = sid ? this.sessionListeners.get(sid) : null;
          if (listeners) {
            const deniedEvt = {
              type: 'permission_denied',
              sessionId: sid,
              toolTitle: String(toolCall.title || toolCall.kind || 'tool'),
              command: String(rawInput.command || rawInput.cmd || '').slice(0, 200),
            };
            for (const fn of listeners) fn(deniedEvt);
          }
          // Prefer `reject_once` over `cancelled` so only this single tool call is rejected
          // and the agent can recover with a permitted read-only command instead of aborting the turn.
          if (rejectOpt) {
            this._sendResponse(msg.id, {
              outcome: { outcome: 'selected', optionId: rejectOpt.optionId },
            });
          } else {
            this._sendResponse(msg.id, { outcome: { outcome: 'cancelled' } });
          }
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
