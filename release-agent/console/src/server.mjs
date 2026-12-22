import http from 'node:http';
import crypto from 'node:crypto';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs/promises';
import fsSync from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
  PORT,
  HOST,
  getWorkspaceRoot,
  setWorkspaceRoot,
  getReleaseAgentRoot,
  getRunsRoot,
} from './config.mjs';
import { discoverWorkspaceCatalog, readSkillOrAgentDetail } from './skills.mjs';
import { listConfiguredMcps, probeAgencyMcp } from './mcp-inspector.mjs';
import {
  AgencyAcpBridge,
  buildScopedSkillRunPrompt,
  extractGeneratedReportPath,
  normalizeMcpSelection,
  resolveSmartMcpSelection,
} from './acp-bridge.mjs';
import { ReleaseBridge } from './release-bridge.mjs';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const PUBLIC_DIR = path.resolve(__dirname, '..', 'public');

const MIME_TYPES = {
  '.html': 'text/html; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8',
  '.json': 'application/json; charset=utf-8',
  '.webmanifest': 'application/manifest+json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.png': 'image/png',
  '.ico': 'image/x-icon',
};

const ALLOWED_RELEASE_ACTIONS = new Set([
  'verify_readiness',
  'attest_readiness',
  'resolve_readiness_item',
  'set_ccd',
  'drain',
  'approve_gate',
  'deny_gate',
  'preview_write',
  'execute_write',
  'discover_distribution_participants',
  'bind_meeting_chat',
  'rerun_step',
  'retry_step',
  'queue_auth_ui_tests',
  'retry_failed_pipeline_stages',
  'skip_step',
  'complete_manually',
  'save_partner_note',
  'send_partner_update',
  'halt',
  'resume',
  'record_skill_report',
]);

function sendJson(res, statusCode, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(statusCode, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
  });
  res.end(body);
}

async function readJsonBody(req) {
  const chunks = [];
  for await (const chunk of req) {
    chunks.push(chunk);
  }
  if (chunks.length === 0) return {};
  const raw = Buffer.concat(chunks).toString('utf8').trim();
  return raw ? JSON.parse(raw) : {};
}

const LOOPBACK_HOSTS = new Set(['localhost', '127.0.0.1', '::1', '[::1]']);
const SESSION_COOKIE_NAME = 'release_console_auth';

export function ensureConsoleAuthToken(runsRoot) {
  const dir = path.resolve(runsRoot);
  fsSync.mkdirSync(dir, { recursive: true });
  const tokenPath = path.join(dir, '.console-auth.token');
  let token = '';
  if (fsSync.existsSync(tokenPath)) {
    try {
      const existing = fsSync.readFileSync(tokenPath, 'utf8').trim();
      if (/^[0-9a-f]{64}$/i.test(existing)) {
        token = existing.toLowerCase();
      }
    } catch {}
  }
  if (!token) {
    token = crypto.randomBytes(32).toString('hex');
    fsSync.writeFileSync(tokenPath, `${token}\n`, { encoding: 'utf8', mode: 0o600 });
  }
  if (process.platform === 'win32') {
    const user = process.env.USERNAME || os.userInfo().username;
    if (user) {
      try {
        spawnSync('icacls', [tokenPath, '/inheritance:r', '/grant:r', `${user}:(F)`], {
          windowsHide: true,
          stdio: 'ignore',
          timeout: 5000,
        });
      } catch {}
    }
  } else {
    try {
      fsSync.chmodSync(tokenPath, 0o600);
    } catch {}
  }
  return token;
}

export function parseCookieHeader(rawCookie = '') {
  const out = {};
  for (const part of String(rawCookie || '').split(';')) {
    const eq = part.indexOf('=');
    if (eq <= 0) continue;
    const k = part.slice(0, eq).trim();
    const v = part.slice(eq + 1).trim();
    if (k) out[k] = v;
  }
  return out;
}

export function validateSessionToken(req, expectedToken) {
  if (!expectedToken) return true;
  const headerTok = String(req.headers['x-release-console-token'] || '').trim();
  const cookies = parseCookieHeader(req.headers.cookie || '');
  const candidate = headerTok || String(cookies[SESSION_COOKIE_NAME] || '').trim();
  if (!candidate || candidate.length !== expectedToken.length) return false;
  try {
    return crypto.timingSafeEqual(Buffer.from(candidate, 'utf8'), Buffer.from(expectedToken, 'utf8'));
  } catch {
    return false;
  }
}

function parseHostHeader(rawHost) {
  const txt = String(rawHost || '').trim();
  if (!txt) return { hostname: '', port: '' };
  try {
    const parsed = new URL(`http://${txt}`);
    return { hostname: parsed.hostname.toLowerCase(), port: parsed.port || '80' };
  } catch {
    return { hostname: '', port: '' };
  }
}

function validateApiRequestOrigin(req) {
  const hostInfo = parseHostHeader(req.headers.host);
  if (hostInfo.hostname && !LOOPBACK_HOSTS.has(hostInfo.hostname)) {
    return { ok: false, status: 403, error: 'Rejected non-loopback Host header' };
  }

  if (req.method !== 'GET' && req.method !== 'HEAD' && req.method !== 'OPTIONS') {
    const secFetchSite = String(req.headers['sec-fetch-site'] || '').trim().toLowerCase();
    if (secFetchSite && secFetchSite !== 'same-origin' && secFetchSite !== 'none') {
      return { ok: false, status: 403, error: `Cross-origin request blocked (Sec-Fetch-Site: ${secFetchSite})` };
    }
    const originHeader = String(req.headers.origin || '').trim();
    if (originHeader) {
      let originUrl;
      try {
        originUrl = new URL(originHeader);
      } catch {
        return { ok: false, status: 403, error: 'Invalid Origin header' };
      }
      const originHost = originUrl.hostname.toLowerCase();
      const originPort = originUrl.port || (originUrl.protocol === 'https:' ? '443' : '80');
      if (!LOOPBACK_HOSTS.has(originHost) || (hostInfo.port && originPort !== hostInfo.port)) {
        return { ok: false, status: 403, error: `Cross-origin request blocked (Origin: ${originHeader})` };
      }
    }
    const contentLength = Number(req.headers['content-length'] || 0);
    const hasBody = contentLength > 0 || Boolean(req.headers['transfer-encoding']);
    if (hasBody) {
      const contentType = String(req.headers['content-type'] || '').toLowerCase();
      if (!contentType.includes('application/json')) {
        return {
          ok: false,
          status: 415,
          error: 'Mutating JSON requests must specify Content-Type: application/json',
        };
      }
    }
  }
  return { ok: true };
}

function isAllowedLocalReportHtml(targetPath, runsRoot) {
  if (!targetPath || path.extname(targetPath).toLowerCase() !== '.html') return false;
  if (!fsSync.existsSync(targetPath)) return false;
  let resolved;
  try {
    resolved = fsSync.realpathSync(targetPath);
  } catch {
    return false;
  }
  const home = os.homedir();
  const envReportsDir = String(process.env.RELEASE_AGENT_REPORTS_DIR || '').trim();
  const candidateRoots = [
    path.resolve(runsRoot),
    ...(envReportsDir ? [path.resolve(envReportsDir)] : []),
    path.resolve(home, 'android-release-reports'),
    path.resolve(home, 'android-oce-reports'),
  ];
  const normResolved = process.platform === 'win32' ? resolved.toLowerCase() : resolved;
  return candidateRoots.some((root) => {
    let realRoot = root;
    try {
      if (fsSync.existsSync(root)) realRoot = fsSync.realpathSync(root);
    } catch {
      realRoot = root;
    }
    const normRoot = (process.platform === 'win32' ? realRoot.toLowerCase() : realRoot) + path.sep;
    return normResolved.startsWith(normRoot);
  });
}

/**
 * Create an HTTP server wired to an `AgencyAcpBridge` and `ReleaseBridge` instance.
 * Exported separately from `startServer` so unit tests can inject stubbed bridges.
 */
export function createAppServer({
  acpBridge,
  releaseBridge,
  workspaceGetter = getWorkspaceRoot,
  workspaceSetter = setWorkspaceRoot,
  requireAuth = false,
} = {}) {
  const bridge = acpBridge || new AgencyAcpBridge({ getWorkspaceRoot: workspaceGetter });
  const releases =
    releaseBridge ||
    new ReleaseBridge({
      getReleaseAgentRoot,
      getRunsRoot,
      acpBridge: bridge,
    });
  const authToken = requireAuth ? ensureConsoleAuthToken(releases.getRunsRoot()) : null;
  const buildAuthCookieHeader = () =>
    authToken ? `${SESSION_COOKIE_NAME}=${authToken}; HttpOnly; SameSite=Strict; Path=/` : null;

  const releaseSseClients = new Set();

  const broadcastReleaseSse = (event, data) => {
    const frame = `event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;
    for (const clientRes of releaseSseClients) {
      if (clientRes.writableEnded) {
        releaseSseClients.delete(clientRes);
        continue;
      }
      clientRes.write(frame);
    }
  };

  releases.on('release_updated', (payload) => {
    broadcastReleaseSse('release_updated', {
      ...payload,
      active_action: releases.getActiveAction?.(payload?.release_id) || null,
      active_bake_ai_triage: releases.getActiveBakeAiTriage?.(payload?.release_id) || null,
      scheduler: releases.getSchedulerState(),
    });
  });

  releases.on('action_state', (payload) => {
    broadcastReleaseSse('action_state', payload);
  });

  releases.on('bake_ai_triage_state', (payload) => {
    broadcastReleaseSse('bake_ai_triage_state', payload);
  });
  releases.on('owner_alert', (payload) => {
    broadcastReleaseSse('owner_alert', payload);
  });
  releases.on('scheduler_tick', (payload) => {
    broadcastReleaseSse('scheduler_tick', payload);
  });
  releases.on('assets_updated', (payload) => {
    broadcastReleaseSse('assets_updated', payload);
  });
  releases.on('operation_log', (entry) => {
    broadcastReleaseSse('operation_log', entry);
  });

  async function handleApi(req, res, url) {
    const { pathname } = url;
    const originCheck = validateApiRequestOrigin(req);
    if (!originCheck.ok) {
      return sendJson(res, originCheck.status, { ok: false, error: originCheck.error });
    }
    const isMutating = req.method !== 'GET' && req.method !== 'HEAD' && req.method !== 'OPTIONS';
    const isSensitiveGet = pathname === '/api/releases/report';
    if (authToken && (isMutating || isSensitiveGet) && !validateSessionToken(req, authToken)) {
      return sendJson(res, 401, {
        ok: false,
        error: 'Missing or invalid Release Console session token (reload Console tab or supply X-Release-Console-Token).',
      });
    }
    if (
      authToken &&
      !isMutating &&
      String(req.headers['sec-fetch-site'] || '').trim().toLowerCase() === 'same-origin' &&
      !validateSessionToken(req, authToken)
    ) {
      res.setHeader('Set-Cookie', buildAuthCookieHeader());
    }

    // GET /api/status
    if (req.method === 'GET' && pathname === '/api/status') {
      return sendJson(res, 200, {
        ...bridge.getState(),
        releaseBridge: releases.getState(),
      });
    }

    // POST /api/workspace
    if (req.method === 'POST' && pathname === '/api/workspace') {
      const body = await readJsonBody(req);
      if (!body.workspaceRoot) {
        return sendJson(res, 400, { error: 'workspaceRoot is required' });
      }
      const updated = workspaceSetter(body.workspaceRoot);
      await Promise.all([bridge.restart(), releases.restart()]);
      return sendJson(res, 200, { workspaceRoot: updated, bridge: bridge.getState() });
    }

    // POST /api/bridge/restart
    if (req.method === 'POST' && pathname === '/api/bridge/restart') {
      const body = await readJsonBody(req).catch(() => ({}));
      const force = Boolean(body?.force) || url.searchParams.get('force') === '1';
      if (!force && typeof releases.hasActiveWork === 'function' && releases.hasActiveWork()) {
        const active = releases.activeAction;
        return sendJson(res, 409, {
          ok: false,
          already_running: true,
          active_action: active || null,
          error: `Cannot restart Python worker while '${active?.method || 'an action'}' is actively running — wait for it to finish or pass force=true.`,
        });
      }
      await Promise.all([bridge.restart(), releases.restart()]);
      return sendJson(res, 200, bridge.getState());
    }

    // POST /api/bridge/settings
    if (req.method === 'POST' && pathname === '/api/bridge/settings') {
      const body = await readJsonBody(req);
      if (typeof body.autoApprove === 'boolean') {
        bridge.setAutoApprove(body.autoApprove);
      }
      return sendJson(res, 200, bridge.getState());
    }

    // ---------------- Releases Mission Control Routes ----------------

    // GET /api/releases
    if (req.method === 'GET' && pathname === '/api/releases') {
      if (releases.hasActiveWork?.()) {
        const cached = releases.getCachedListReleases?.();
        if (cached) {
          return sendJson(res, 200, {
            ...cached,
            busy: true,
            scheduler: releases.getSchedulerState(),
          });
        }
      }
      const data = await releases.call('list_releases', {}, { emitUpdates: false });
      return sendJson(res, 200, {
        ...data,
        scheduler: releases.getSchedulerState(),
      });
    }

    // POST /api/releases/init
    if (req.method === 'POST' && pathname === '/api/releases/init') {
      const body = await readJsonBody(req);
      const releaseKind = body.release_kind || body.kind || undefined;
      const targets = Array.isArray(body.targets) ? body.targets : undefined;
      const data = await releases.call('init_release', {
        release: body.release || undefined,
        ccd: body.ccd || body.date || undefined,
        release_kind: releaseKind,
        profile: body.profile || undefined,
        targets,
        source_branch: body.source_branch || undefined,
        broker_version: body.broker_version || undefined,
        common_version: body.common_version || undefined,
        msal_version: body.msal_version || undefined,
        is_latest_release: body.is_latest_release === undefined ? undefined : Boolean(body.is_latest_release),
        sdk_run_id: body.sdk_run_id || undefined,
        broker_override: body.broker_override || undefined,
        common_override: body.common_override || undefined,
        msal_override: body.msal_override || undefined,
        owner_email: body.owner_email || undefined,
        timezone: body.timezone || undefined,
        auto_verify: body.auto_verify !== false,
        reconcile_ccd: releaseKind === 'hotfix' ? false : Boolean(body.reconcile_ccd),
      });
      return sendJson(res, data?.ok === false ? 400 : 200, {
        ...data,
        scheduler: releases.getSchedulerState(),
      });
    }

    // GET /api/releases/events (SSE live stream)
    if (req.method === 'GET' && pathname === '/api/releases/events') {
      res.writeHead(200, {
        'Content-Type': 'text/event-stream; charset=utf-8',
        'Cache-Control': 'no-cache, no-transform',
        Connection: 'keep-alive',
        'X-Accel-Buffering': 'no',
      });

      releaseSseClients.add(res);

      const writeEvent = (event, payload) => {
        if (!res.writableEnded) {
          res.write(`event: ${event}\ndata: ${JSON.stringify(payload)}\n\n`);
        }
      };

      writeEvent('scheduler_tick', { scheduler: releases.getSchedulerState(), reason: 'connected' });
      writeEvent('operation_log_init', { logs: releases.getOperationLogs?.() || [] });

      const requestedRelease = url.searchParams.get('release');
      if (requestedRelease) {
        const activeAction = releases.getActiveAction?.(requestedRelease) || null;
        const activeBakeAiTriage = releases.getActiveBakeAiTriage?.(requestedRelease) || null;
        if (activeAction) {
          writeEvent('action_state', {
            release_id: requestedRelease,
            active_action: activeAction,
          });
        }
        if (activeBakeAiTriage) {
          writeEvent('bake_ai_triage_state', {
            release_id: requestedRelease,
            active_bake_ai_triage: activeBakeAiTriage,
          });
        }
        const cachedDuringBusy =
          releases.isReleaseMutating?.(requestedRelease)
            ? releases.getCachedSnapshot?.(requestedRelease)
            : null;
        if (cachedDuringBusy) {
          writeEvent('snapshot', {
            release_id: requestedRelease,
            snapshot: cachedDuringBusy,
            active_action: activeAction,
            active_bake_ai_triage: activeBakeAiTriage,
            scheduler: releases.getSchedulerState(),
          });
        } else {
          releases
            .call('snapshot', { release: requestedRelease }, { emitUpdates: false })
            .then((snapRes) => {
              if (snapRes?.ok && snapRes.snapshot) {
                writeEvent('snapshot', {
                  release_id: requestedRelease,
                  snapshot: snapRes.snapshot,
                  active_action: releases.getActiveAction?.(requestedRelease) || null,
                  active_bake_ai_triage: releases.getActiveBakeAiTriage?.(requestedRelease) || null,
                  scheduler: releases.getSchedulerState(),
                });
              }
            })
            .catch(() => {});
        }
      }

      const heartbeat = setInterval(() => {
        if (!res.writableEnded) res.write(': ping\n\n');
      }, 15_000);
      heartbeat.unref?.();

      req.on('close', () => {
        clearInterval(heartbeat);
        releaseSseClients.delete(res);
      });
      return;
    }

    // POST /api/releases/profile
    if (req.method === 'POST' && pathname === '/api/releases/profile') {
      const body = await readJsonBody(req);
      if (!body.profile) {
        return sendJson(res, 400, { ok: false, error: 'profile is required ("test" or "prod")' });
      }
      const data = await releases.call('set_profile', {
        profile: body.profile,
        release: body.release || undefined,
      });
      return sendJson(res, data?.ok === false ? 400 : 200, data);
    }

    // POST /api/releases/scheduler
    if (req.method === 'POST' && pathname === '/api/releases/scheduler') {
      const body = await readJsonBody(req);
      const scheduler = await releases.setSchedulerConfig({
        enabled: typeof body.enabled === 'boolean' ? body.enabled : undefined,
        window: typeof body.window === 'string' ? body.window : undefined,
      });
      return sendJson(res, 200, { ok: true, scheduler });
    }

    // POST /api/releases/scheduler/tick (used by Windows Task Scheduler wake-drain helper)
    if (req.method === 'POST' && pathname === '/api/releases/scheduler/tick') {
      const result = await releases.checkAndRunScheduledDrain();
      return sendJson(res, 200, { ok: true, ...result });
    }

    // GET /api/releases/report?path=... (serves generated local HTML reports safely)
    if (req.method === 'GET' && pathname === '/api/releases/report') {
      const rawPath = url.searchParams.get('path') || '';
      const cleaned = rawPath.replace(/^file:\/\/\/?/i, '');
      if (!isAllowedLocalReportHtml(cleaned, releases.getRunsRoot())) {
        return sendJson(res, 404, { error: 'Report HTML file not found or outside allowed report directories' });
      }
      const html = await fs.readFile(cleaned);
      res.writeHead(200, {
        'Content-Type': 'text/html; charset=utf-8',
        'Cache-Control': 'no-store',
        'X-Content-Type-Options': 'nosniff',
        'Content-Security-Policy':
          "default-src 'none'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'",
      });
      res.end(html);
      return;
    }

    // GET /api/releases/:id
    const releaseGetMatch = pathname.match(/^\/api\/releases\/([^/]+)$/);
    if (req.method === 'GET' && releaseGetMatch) {
      const releaseId = decodeURIComponent(releaseGetMatch[1]);
      const activeAction = releases.getActiveAction?.(releaseId) || null;
      const activeBakeAiTriage = releases.getActiveBakeAiTriage?.(releaseId) || null;
      const releaseBusy = Boolean(
        activeAction || releases.isReleaseMutating?.(releaseId)
      );
      if (releaseBusy) {
        const cached = releases.getCachedSnapshot?.(releaseId);
        if (cached) {
          return sendJson(res, 200, {
            ok: true,
            snapshot: cached,
            busy: true,
            active_action: activeAction,
            active_bake_ai_triage: activeBakeAiTriage,
            scheduler: releases.getSchedulerState(),
          });
        }
      }
      const data = await releases.call('snapshot', { release: releaseId }, { emitUpdates: false });
      if (!data?.ok) {
        return sendJson(res, 404, { ok: false, error: data?.error || `Release '${releaseId}' not found` });
      }
      const latestActiveAction = releases.getActiveAction?.(releaseId) || null;
      return sendJson(res, 200, {
        ...data,
        ...(latestActiveAction || releases.isReleaseMutating?.(releaseId) ? { busy: true } : {}),
        active_action: latestActiveAction,
        active_bake_ai_triage: releases.getActiveBakeAiTriage?.(releaseId) || null,
        scheduler: releases.getSchedulerState(),
      });
    }

    // POST /api/releases/:id/action
    const releaseActionMatch = pathname.match(/^\/api\/releases\/([^/]+)\/action$/);
    if (req.method === 'POST' && releaseActionMatch) {
      const releaseId = decodeURIComponent(releaseActionMatch[1]);
      const body = await readJsonBody(req);
      const { method, ...params } = body || {};
      if (!method || !ALLOWED_RELEASE_ACTIONS.has(method)) {
        return sendJson(res, 400, {
          ok: false,
          error: `Unsupported release action method: ${String(method || '')}`,
        });
      }
      const data = await releases.call(method, { ...params, release: releaseId });
      return sendJson(res, data?.already_running ? 409 : 200, data);
    }

    // POST /api/releases/:id/triage-rc-report (Run 3-section Copilot AI Failure Triage + regenerate report)
    const rcTriageMatch = pathname.match(/^\/api\/releases\/([^/]+)\/triage-rc-report$/);
    if (req.method === 'POST' && rcTriageMatch) {
      const releaseId = decodeURIComponent(rcTriageMatch[1]);
      const data = await releases.triageRcReport(releaseId);
      return sendJson(res, data?.ok === false ? 400 : 200, data);
    }

    // POST /api/releases/:id/triage-bake-report (Run Tier 2 AI Rollout Causal Deep-Dive + regenerate HTML)
    const bakeTriageMatch = pathname.match(/^\/api\/releases\/([^/]+)\/triage-bake-report$/);
    if (req.method === 'POST' && bakeTriageMatch) {
      const releaseId = decodeURIComponent(bakeTriageMatch[1]);
      const body = await readJsonBody(req);
      const data = await releases.triageBakeReport(releaseId, body?.step || '');
      return sendJson(res, data?.already_running ? 409 : data?.ok === false ? 400 : 200, data);
    }

    // POST /api/releases/:id/unblock (Execute an allowlisted AI Assistance console-action)
    const unblockMatch = pathname.match(/^\/api\/releases\/([^/]+)\/unblock$/);
    if (req.method === 'POST' && unblockMatch) {
      const releaseId = decodeURIComponent(unblockMatch[1]);
      const body = await readJsonBody(req);
      const data = await releases.executeUnblock(releaseId, body?.action);
      return sendJson(res, data?.ok === false ? 400 : 200, data);
    }

    // POST /api/releases/:id/skill-cancel (Abort an in-flight AI Assistance turn)
    const skillCancelMatch = pathname.match(/^\/api\/releases\/([^/]+)\/skill-cancel$/);
    if (req.method === 'POST' && skillCancelMatch) {
      const body = await readJsonBody(req);
      const sid = typeof body?.sessionId === 'string' ? body.sessionId.trim() : '';
      if (sid && typeof bridge.cancelPrompt === 'function') {
        await bridge.cancelPrompt(sid);
      }
      return sendJson(res, 200, { ok: true, cancelled: Boolean(sid), sessionId: sid || null });
    }

    // POST /api/releases/:id/skill-run (Contextual multi-turn ACP Copilot SSE stream)
    const skillRunMatch = pathname.match(/^\/api\/releases\/([^/]+)\/skill-run$/);
    if (req.method === 'POST' && skillRunMatch) {
      const releaseId = decodeURIComponent(skillRunMatch[1]);
      const body = await readJsonBody(req);
      const rawSkill = String(body.skill || '').replace(/^\/+/, '').trim();
      const rawPrompt = String(body.prompt || '').trim();
      const phase = String(body.phase || '').trim();
      const step = String(body.step || '').trim();
      const requestedSessionId = String(body.sessionId || '').trim() || null;
      const requestedModelId = String(body.modelId || '').trim() || null;
      const contextSummary = String(body.contextSummary || '').trim();
      const allowEdits = Boolean(body.allowEdits);
      const drawerPermissionMode = allowEdits ? 'allow_edits' : 'safe';
      const mcpMode = body.mcpMode === 'manual' ? 'manual' : 'auto';
      const requiredTools = Array.isArray(body.requiredTools) ? body.requiredTools : [];
      const targetMcps =
        mcpMode === 'manual'
          ? normalizeMcpSelection(body.manualMcps)
          : resolveSmartMcpSelection({
              phase,
              step,
              skill: rawSkill,
              prompt: rawPrompt,
              requiredTools,
            });

      if (!rawSkill && !rawPrompt) {
        return sendJson(res, 400, { error: 'skill or prompt is required' });
      }

      const scopedPrompt = buildScopedSkillRunPrompt({
        skill: rawSkill,
        prompt: rawPrompt,
        releaseId,
        phase,
        step,
        contextSummary,
        consoleOrigin: `http://${HOST}:${PORT}`,
      });

      res.writeHead(200, {
        'Content-Type': 'text/event-stream; charset=utf-8',
        'Cache-Control': 'no-cache, no-transform',
        Connection: 'keep-alive',
        'X-Accel-Buffering': 'no',
      });

      const writeSse = (event, data) => {
        if (!res.writableEnded) {
          res.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
        }
        broadcastReleaseSse('skill_stream', {
          release_id: releaseId,
          phase,
          step,
          skill: rawSkill || 'copilot',
          event,
          data,
        });
      };

      const heartbeat = setInterval(() => {
        if (!res.writableEnded) res.write(': ping\n\n');
      }, 15_000);
      heartbeat.unref?.();

      let fullText = '';
      const toolOutputs = [];
      let activeSessionId = requestedSessionId;
      let promptCompleted = false;
      let clientCancelled = false;

      req.on('close', () => {
        clearInterval(heartbeat);
        if (!promptCompleted) {
          clientCancelled = true;
          if (activeSessionId && typeof bridge.cancelPrompt === 'function') {
            Promise.resolve(bridge.cancelPrompt(activeSessionId)).catch(() => {});
          }
        }
      });

      try {
        if (!activeSessionId) {
          const isolatedSession = await bridge.createIsolatedSession(targetMcps, {
            permissionMode: drawerPermissionMode,
          });
          activeSessionId = isolatedSession.sessionId;
        }
        if (clientCancelled) return;
        writeSse('started', {
          sessionId: activeSessionId,
          modelId: requestedModelId || bridge.defaultModelId || null,
          mcpMode,
          mcpIds: targetMcps,
          permissionMode: drawerPermissionMode,
          releaseId,
          phase,
          step,
          skill: rawSkill || null,
          prompt: scopedPrompt,
          timestamp: new Date().toISOString(),
        });

        const isContextBudgetOverflow = (txt) =>
          /exceed(?:s)? (?:the|this) model's (?:usable )?context budget/i.test(String(txt || ''));

        const runStreamPass = async (sid, modId, suppressBudgetChunk = false) => {
          let passText = '';
          await bridge.streamPrompt({
            sessionId: sid,
            text: scopedPrompt,
            skill: null, // `scopedPrompt` already starts with `/<skill> ...`
            modelId: modId,
            mcpIds: targetMcps,
            permissionMode: drawerPermissionMode,
            onEvent: (evt) => {
              if (evt.type === 'session_switched' && evt.sessionId) {
                activeSessionId = evt.sessionId;
                writeSse('session_switched', { sessionId: activeSessionId });
                return;
              }
              if (evt.type === 'permission_denied') {
                writeSse('permission_denied', {
                  toolTitle: evt.toolTitle || 'tool',
                  command: evt.command || '',
                  permissionMode: drawerPermissionMode,
                });
                return;
              }
              if (evt.type === 'session_update' && evt.update) {
                const u = evt.update;
                if (u.sessionUpdate === 'agent_message_chunk') {
                  const chunkText = u.content?.text || '';
                  passText += chunkText;
                  if (suppressBudgetChunk && isContextBudgetOverflow(passText)) {
                    return;
                  }
                  fullText += chunkText;
                  writeSse('chunk', { text: chunkText });
                } else if (u.sessionUpdate === 'agent_thought_chunk') {
                  writeSse('thought', { text: u.content?.text || '' });
                } else if (u.sessionUpdate === 'tool_call') {
                  const rawTitle = String(u.title || 'Tool execution');
                  const desc = typeof u.rawInput?.description === 'string' ? u.rawInput.description.trim() : '';
                  const preferDesc = desc && (rawTitle.length > 72 || /[\r\n]|^@['"]|\|\s*python\b/i.test(rawTitle));
                  writeSse('tool_call', {
                    toolCallId: u.toolCallId,
                    title: preferDesc ? desc : rawTitle,
                    rawTitle,
                    kind: u.kind || 'other',
                    status: u.status || 'pending',
                  });
                } else if (u.sessionUpdate === 'tool_call_update') {
                  const outContent = u.rawOutput?.content ? String(u.rawOutput.content).slice(0, 1200) : '';
                  if (outContent) toolOutputs.push(outContent);
                  writeSse('tool_call_update', {
                    toolCallId: u.toolCallId,
                    title: u.title,
                    status: u.status || 'completed',
                    output: outContent,
                  });
                }
              }
            },
          });
          return passText;
        };

        const firstPassText = await runStreamPass(activeSessionId, requestedModelId, true);
        if (!clientCancelled && isContextBudgetOverflow(firstPassText)) {
          fullText = '';
          const fallbackModel = 'claude-sonnet-5.5';
          const freshSession = await bridge.createIsolatedSession(targetMcps, {
            permissionMode: drawerPermissionMode,
          });
          activeSessionId = freshSession.sessionId;
          writeSse('session_switched', { sessionId: activeSessionId, modelId: fallbackModel });
          writeSse('chunk', {
            text: `*(Switched to a fresh \`${fallbackModel}\` long-context session because the previous session/model exceeded its static context budget.)*\n\n`,
          });
          await runStreamPass(activeSessionId, fallbackModel, false);
        }

        promptCompleted = true;
        if (clientCancelled) return;

        const reportPath =
          extractGeneratedReportPath(fullText) ||
          extractGeneratedReportPath(toolOutputs.join('\n')) ||
          null;

        let reportUrl = reportPath;
        if (reportPath && !/^https?:\/\//i.test(reportPath)) {
          reportUrl = `/api/releases/report?path=${encodeURIComponent(reportPath.replace(/^file:\/\/\/?/i, ''))}`;
        }

        let updatedSnapshot = null;
        if (phase && step && phase !== 'readiness') {
          const recRes = await releases.call('record_skill_report', {
            release: releaseId,
            phase,
            step,
            skill: rawSkill || 'copilot',
            summary: fullText.trim().slice(0, 2000) || `Completed /${rawSkill || 'copilot'} analysis`,
            url: reportUrl || reportPath || '',
          });
          updatedSnapshot = recRes?.snapshot || null;
        }

        writeSse('done', {
          ok: true,
          releaseId,
          phase,
          step,
          skill: rawSkill || 'copilot',
          summary: fullText.trim(),
          reportPath,
          reportUrl,
          snapshot: updatedSnapshot,
        });
      } catch (err) {
        writeSse('error', { message: err.message || String(err) });
      } finally {
        clearInterval(heartbeat);
        if (!res.writableEnded) res.end();
      }
      return;
    }

    // ---------------- Existing Catalog, MCP, and Interactive Chat Routes ----------------

    // GET /api/catalog
    if (req.method === 'GET' && pathname === '/api/catalog') {
      const workspaceRoot = workspaceGetter();
      const catalog = await discoverWorkspaceCatalog(workspaceRoot);
      return sendJson(res, 200, { workspaceRoot, ...catalog });
    }

    // GET /api/catalog/:kind/:name
    const catalogDetailMatch = pathname.match(/^\/api\/catalog\/(skill|agent)\/([^/]+)$/);
    if (req.method === 'GET' && catalogDetailMatch) {
      const [, kind, encodedName] = catalogDetailMatch;
      const detail = await readSkillOrAgentDetail(workspaceGetter(), kind, decodeURIComponent(encodedName));
      if (!detail) return sendJson(res, 404, { error: `${kind} not found` });
      return sendJson(res, 200, detail);
    }

    // GET /api/mcp
    if (req.method === 'GET' && pathname === '/api/mcp') {
      const servers = await listConfiguredMcps(workspaceGetter(), bridge.liveMcpProxies);
      return sendJson(res, 200, {
        workspaceRoot: workspaceGetter(),
        servers,
      });
    }

    // POST /api/mcp/check
    if (req.method === 'POST' && pathname === '/api/mcp/check') {
      const body = await readJsonBody(req);
      const workspaceRoot = workspaceGetter();
      const servers = await listConfiguredMcps(workspaceRoot, bridge.liveMcpProxies);

      if (body.all) {
        const targetServers = servers.filter((s) => s.canProbeViaAgency);
        const queue = [...targetServers];
        const workers = Array.from({ length: Math.min(3, queue.length) }, async () => {
          while (queue.length > 0) {
            const srv = queue.shift();
            if (!srv) break;
            await probeAgencyMcp(srv.mcpType, srv.name, workspaceRoot);
          }
        });
        await Promise.all(workers);
        const refreshed = await listConfiguredMcps(workspaceRoot, bridge.liveMcpProxies);
        return sendJson(res, 200, { servers: refreshed });
      }

      const target = servers.find((s) => s.name === body.name) || {
        name: body.name,
        mcpType: body.mcpType || body.name,
      };
      if (!target.name) {
        return sendJson(res, 400, { error: 'MCP server name is required' });
      }
      const probe = await probeAgencyMcp(target.mcpType, target.name, workspaceRoot);
      return sendJson(res, 200, { name: target.name, probe });
    }

    // POST /api/sessions
    if (req.method === 'POST' && pathname === '/api/sessions') {
      const session = await bridge.createSession();
      return sendJson(res, 200, session);
    }

    // POST /api/sessions/:id/model
    const modelMatch = pathname.match(/^\/api\/sessions\/([^/]+)\/model$/);
    if (req.method === 'POST' && modelMatch) {
      const sessionId = decodeURIComponent(modelMatch[1]);
      const body = await readJsonBody(req);
      const result = await bridge.setModel(sessionId, body.modelId);
      return sendJson(res, 200, result);
    }

    // POST /api/sessions/:id/cancel
    const cancelMatch = pathname.match(/^\/api\/sessions\/([^/]+)\/cancel$/);
    if (req.method === 'POST' && cancelMatch) {
      const sessionId = decodeURIComponent(cancelMatch[1]);
      await bridge.cancelPrompt(sessionId);
      return sendJson(res, 200, { ok: true });
    }

    // POST /api/sessions/:id/prompt (SSE streaming)
    const promptMatch = pathname.match(/^\/api\/sessions\/([^/]+)\/prompt$/);
    if (req.method === 'POST' && promptMatch) {
      const sessionId = decodeURIComponent(promptMatch[1]);
      const body = await readJsonBody(req);
      const hasText = Boolean(body.text && String(body.text).trim());
      if (!hasText && !body.skill) {
        return sendJson(res, 400, { error: 'Prompt text or an attached skill is required' });
      }

      res.writeHead(200, {
        'Content-Type': 'text/event-stream; charset=utf-8',
        'Cache-Control': 'no-cache, no-transform',
        Connection: 'keep-alive',
        'X-Accel-Buffering': 'no',
      });

      const writeSse = (event, data) => {
        if (res.writableEnded) return;
        res.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
      };

      writeSse('started', { sessionId, timestamp: new Date().toISOString() });

      const heartbeat = setInterval(() => {
        if (!res.writableEnded) res.write(': ping\n\n');
      }, 15_000);
      heartbeat.unref?.();

      req.on('close', () => {
        clearInterval(heartbeat);
      });

      try {
        const doneResult = await bridge.streamPrompt({
          sessionId,
          text: body.text,
          skill: body.skill || null,
          agent: body.agent || null,
          modelId: body.modelId || null,
          onEvent: (evt) => {
            if (evt.type === 'session_switched') {
              writeSse('session_switched', { sessionId: evt.sessionId });
              return;
            }
            if (evt.type === 'runtime_event') {
              writeSse('runtime', { eventType: evt.eventType, data: evt.data, agentId: evt.agentId || null });
              return;
            }
            if (evt.type === 'session_update' && evt.update) {
              const u = evt.update;
              switch (u.sessionUpdate) {
                case 'agent_message_chunk':
                  writeSse('chunk', { text: u.content?.text || '' });
                  break;
                case 'agent_thought_chunk':
                  writeSse('thought', { text: u.content?.text || '' });
                  break;
                case 'tool_call': {
                  const rawTitle = String(u.title || 'Tool execution');
                  const desc = typeof u.rawInput?.description === 'string' ? u.rawInput.description.trim() : '';
                  const preferDesc = desc && (rawTitle.length > 72 || /[\r\n]|^@['"]|\|\s*python\b/i.test(rawTitle));
                  writeSse('tool_call', {
                    toolCallId: u.toolCallId,
                    title: preferDesc ? desc : rawTitle,
                    rawTitle,
                    kind: u.kind || 'other',
                    status: u.status || 'pending',
                    rawInput: u.rawInput || null,
                    locations: u.locations || [],
                  });
                  break;
                }
                case 'tool_call_update':
                  writeSse('tool_call_update', {
                    toolCallId: u.toolCallId,
                    title: u.title,
                    status: u.status || 'completed',
                    rawOutput: u.rawOutput
                      ? {
                          content: String(u.rawOutput.content || '').slice(0, 1200),
                        }
                      : null,
                  });
                  break;
                case 'usage_update':
                  writeSse('usage', { used: u.used, size: u.size });
                  break;
                case 'session_info_update':
                  writeSse('session_info', { title: u.title, updatedAt: u.updatedAt });
                  break;
                case 'plan':
                  writeSse('plan', { entries: u.entries || [] });
                  break;
                default:
                  break;
              }
            }
          },
        });

        writeSse('done', doneResult);
      } catch (err) {
        writeSse('error', { message: err.message || String(err) });
      } finally {
        clearInterval(heartbeat);
        if (!res.writableEnded) res.end();
      }
      return;
    }

    return sendJson(res, 404, { error: `Unknown API route: ${req.method} ${pathname}` });
  }

  async function handleStatic(req, res, url) {
    let relPath = decodeURIComponent(url.pathname);
    if (relPath === '/' || relPath === '') relPath = '/index.html';

    const safePath = path.normalize(path.join(PUBLIC_DIR, relPath));
    if (safePath !== PUBLIC_DIR && !safePath.startsWith(PUBLIC_DIR + path.sep)) {
      res.writeHead(403);
      res.end('Forbidden');
      return;
    }

    let filePath = safePath;
    if (!fsSync.existsSync(filePath) || fsSync.statSync(filePath).isDirectory()) {
      filePath = path.join(PUBLIC_DIR, 'index.html');
    }

    const ext = path.extname(filePath).toLowerCase();
    const contentType = MIME_TYPES[ext] || 'application/octet-stream';
    const content = await fs.readFile(filePath);

    const headers = {
      'Content-Type': contentType,
      'Cache-Control': ext === '.png' || ext === '.svg' ? 'public, max-age=3600' : 'no-store, must-revalidate',
    };
    if (path.basename(filePath) === 'sw.js') {
      headers['Service-Worker-Allowed'] = '/';
    }
    if (authToken && (ext === '.html' || ext === '.js')) {
      headers['Set-Cookie'] = buildAuthCookieHeader();
    }

    res.writeHead(200, headers);
    res.end(content);
  }

  const server = http.createServer(async (req, res) => {
    try {
      const url = new URL(req.url || '/', `http://${req.headers.host || `${HOST}:${PORT}`}`);
      if (url.pathname.startsWith('/api/')) {
        await handleApi(req, res, url);
      } else {
        await handleStatic(req, res, url);
      }
    } catch (err) {
      console.error('[release-console] Request error:', err);
      if (!res.headersSent) {
        sendJson(res, 500, { error: err.message || 'Internal server error' });
      } else if (!res.writableEnded) {
        res.end();
      }
    }
  });

  // Allow long-running rerun_step / drain / AI triage calls without Node dropping the socket.
  server.requestTimeout = 0;
  server.headersTimeout = 60_000;

  return { server, bridge, releaseBridge: releases, authToken };
}

export function startServer(port = PORT, host = HOST) {
  const { server, bridge, releaseBridge } = createAppServer({ requireAuth: true });

  server.listen(port, host, () => {
    console.log(`\n🚀 Agency Release Console PWA running at http://localhost:${port}`);
    console.log(`📁 Target workspace: ${getWorkspaceRoot()}`);
    console.log(`🐍 Warming Python console-rpc bridge & .release-runs watcher...`);
    releaseBridge
      .start({ enableWatcher: true, enableScheduler: true })
      .then(() => {
        console.log(`✅ Python console-rpc worker ready (Auto-Drain: ${releaseBridge.getSchedulerState().window}).`);
      })
      .catch((err) => {
        console.warn(`⚠️ Python console-rpc warmup warning: ${err.message}`);
      });

    console.log(`⚡ Warming up persistent Agency + Copilot ACP session in background...`);
    bridge
      .ensureStarted()
      .then(() => bridge.prewarmSession())
      .then((s) => {
        console.log(
          `✅ Agency ACP session pre-warmed (${s.sessionId.slice(0, 8)}...) with ${
            Object.keys(bridge.liveMcpProxies).length
          } MCP proxies ready.`
        );
      })
      .catch((err) => {
        console.warn(`⚠️ Agency ACP warmup warning: ${err.message}`);
      });
  });

  const cleanExit = async () => {
    await Promise.allSettled([bridge.shutdown(), releaseBridge.shutdown()]);
    server.close(() => process.exit(0));
    setTimeout(() => process.exit(0), 1000).unref();
  };

  process.on('SIGINT', cleanExit);
  process.on('SIGTERM', cleanExit);

  return { server, bridge, releaseBridge };
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  startServer();
}
