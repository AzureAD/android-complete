import { spawn, execFileSync } from 'node:child_process';
import { EventEmitter } from 'node:events';
import fs from 'node:fs/promises';
import fsSync from 'node:fs';
import path from 'node:path';

export const DEFAULT_SCHEDULE_WINDOW = '07:00-19:00/2h';

const MUTATING_METHODS = new Set([
  'set_profile',
  'init_release',
  'verify_readiness',
  'attest_readiness',
  'resolve_readiness_item',
  'set_ccd',
  'drain',
  'approve_gate',
  'deny_gate',
  'preview_write',
  'execute_write',
  'rerun_step',
  'skip_step',
  'complete_manually',
  'save_partner_note',
  'send_partner_update',
  'halt',
  'resume',
  'record_skill_report',
]);

/**
 * Parse a daily window spec like `07:00-19:00/2h` into `HH:MM` slot strings.
 */
export function parseWindowSlots(windowSpec = DEFAULT_SCHEDULE_WINDOW) {
  const match = String(windowSpec || DEFAULT_SCHEDULE_WINDOW)
    .trim()
    .match(/^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})\s*\/\s*(\d+)([hm])$/i);
  if (!match) {
    return ['07:00', '09:00', '11:00', '13:00', '15:00', '17:00', '19:00'];
  }
  const startMin = Number(match[1]) * 60 + Number(match[2]);
  const endMin = Number(match[3]) * 60 + Number(match[4]);
  const stepVal = Number(match[5]);
  const stepMin = match[6].toLowerCase() === 'h' ? stepVal * 60 : stepVal;
  if (stepMin <= 0 || endMin < startMin) {
    return ['07:00', '09:00', '11:00', '13:00', '15:00', '17:00', '19:00'];
  }
  const slots = [];
  for (let m = startMin; m <= endMin; m += stepMin) {
    const hh = String(Math.floor(m / 60)).padStart(2, '0');
    const mm = String(m % 60).padStart(2, '0');
    slots.push(`${hh}:${mm}`);
  }
  return slots;
}

function formatLocalDate(d) {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

function slotToMinutes(slot) {
  const [h, m] = slot.split(':').map(Number);
  return h * 60 + m;
}

/**
 * Compute whether a scheduled drain slot is currently due and what the next slot is.
 */
export function computeSchedulerTiming(
  now = new Date(),
  windowSpec = DEFAULT_SCHEDULE_WINDOW,
  lastSlotKey = null
) {
  const slots = parseWindowSlots(windowSpec);
  const slotMins = slots.map(slotToMinutes);
  const stepMin = slotMins.length >= 2 ? slotMins[1] - slotMins[0] : 120;
  const nowMinutes = now.getHours() * 60 + now.getMinutes();
  const dateKey = formatLocalDate(now);

  let latestIdx = -1;
  for (let i = 0; i < slotMins.length; i++) {
    if (nowMinutes >= slotMins[i]) {
      latestIdx = i;
    }
  }

  let dueSlot = null;
  let dueSlotKey = null;
  if (latestIdx !== -1) {
    const latestSlotMin = slotMins[latestIdx];
    const withinWindow = nowMinutes < latestSlotMin + stepMin;
    if (withinWindow) {
      const candidateSlot = slots[latestIdx];
      const candidateKey = `${dateKey}@${candidateSlot}`;
      if (!lastSlotKey || lastSlotKey < candidateKey) {
        dueSlot = candidateSlot;
        dueSlotKey = candidateKey;
      }
    }
  }

  const nextTodayIdx = slotMins.findIndex((m) => m > nowMinutes);
  const nextSlot = nextTodayIdx !== -1 ? slots[nextTodayIdx] : slots[0];

  return {
    slots,
    dueSlot,
    dueSlotKey,
    nextSlot,
    dateKey,
  };
}

function indexSnapshotItems(snapshot) {
  const map = new Map();
  if (!snapshot || typeof snapshot !== 'object') return map;

  for (const item of snapshot.entry_gate?.items || []) {
    if (!item?.id) continue;
    const key = `readiness.${item.id}`;
    map.set(key, {
      key,
      phase: 'readiness',
      step: item.id,
      name: item.name || item.id,
      status: item.status || 'pending',
      note: item.message || '',
      headline: item.message || item.name || item.id,
      is_gate: item.verify === 'attest',
    });
  }

  for (const phase of snapshot.phases || []) {
    for (const step of phase.steps || []) {
      const key = step.key || `${phase.id}.${step.id}`;
      const diagHeadline = step.diagnosis?.headline || '';
      map.set(key, {
        key,
        phase: phase.id,
        step: step.id,
        name: step.name || step.id,
        status: step.status || 'pending',
        note: step.note || '',
        headline: diagHeadline || step.note || step.name || key,
        is_gate: Boolean(step.is_gate),
      });
    }
  }

  return map;
}

/**
 * Diff two consecutive `ReleaseBoardSnapshot` objects for the same release and emit
 * owner alerts when any step newly transitions into `blocked` or `gate`.
 */
export function diffSnapshotsForAlerts(prevSnapshot, nextSnapshot) {
  if (!prevSnapshot || !nextSnapshot) return [];
  if (prevSnapshot.release_id !== nextSnapshot.release_id) return [];

  const prevMap = indexSnapshotItems(prevSnapshot);
  const nextMap = indexSnapshotItems(nextSnapshot);
  const alerts = [];

  for (const [key, nextItem] of nextMap.entries()) {
    const prevItem = prevMap.get(key);
    const prevStatus = prevItem ? prevItem.status : null;
    if (nextItem.status === prevStatus) continue;

    if (nextItem.status === 'blocked' || nextItem.status === 'gate') {
      const title =
        nextItem.status === 'blocked'
          ? `[${nextSnapshot.release_id}] Step Blocked: ${nextItem.name}`
          : `[${nextSnapshot.release_id}] Approval Ready: ${nextItem.name}`;
      alerts.push({
        release_id: nextSnapshot.release_id,
        kind: nextItem.status,
        key,
        phase: nextItem.phase,
        step: nextItem.step,
        name: nextItem.name,
        previous_status: prevStatus,
        status: nextItem.status,
        title,
        body: nextItem.headline || nextItem.note || `${nextItem.phase}.${nextItem.step}`,
        at: nextSnapshot.updated_at || new Date().toISOString(),
      });
    }
  }

  return alerts;
}

function isCommandOnPath(binName) {
  try {
    const locator = process.platform === 'win32' ? 'where.exe' : 'which';
    const out = execFileSync(locator, [binName], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] })
      .trim()
      .split(/\r?\n/)[0];
    return Boolean(out);
  } catch {
    return false;
  }
}

/**
 * Resolve how to spawn the Python `console-rpc --stdio` worker.
 * Prefers `uv run python ...` when `uv` is on PATH and `uv.lock` exists in `releaseAgentRoot`,
 * else falls back to `.venv` Python if present, else `PYTHON_BIN` / `python`.
 */
export function resolvePythonRpcCommand({ releaseAgentRoot, runsRoot }) {
  const uvLockPath = path.join(releaseAgentRoot, 'uv.lock');
  const cliArgs = ['-m', 'orchestrator.cli', '--runs-root', runsRoot, 'console-rpc', '--stdio'];

  if (fsSync.existsSync(uvLockPath) && isCommandOnPath('uv')) {
    return { command: 'uv', args: ['run', 'python', ...cliArgs] };
  }

  const venvCandidates =
    process.platform === 'win32'
      ? [path.join(releaseAgentRoot, '.venv', 'Scripts', 'python.exe')]
      : [path.join(releaseAgentRoot, '.venv', 'bin', 'python')];

  for (const candidate of venvCandidates) {
    if (fsSync.existsSync(candidate)) {
      return { command: candidate, args: cliArgs };
    }
  }

  return {
    command: process.env.PYTHON_BIN || 'python',
    args: cliArgs,
  };
}

/**
 * Persistent warm bridge to `python -m orchestrator.cli console-rpc --stdio`,
 * `.release-runs/` debounced file watcher, owner-alert differ, and `07:00-19:00/2h` scheduler.
 */
export class ReleaseBridge extends EventEmitter {
  constructor({
    getReleaseAgentRoot,
    getRunsRoot,
    rpcHandler = null,
    spawnImpl = spawn,
    schedulerIntervalMs = 60_000,
    watchDebounceMs = 180,
    nowFn = () => new Date(),
  }) {
    super();
    this.getReleaseAgentRoot = getReleaseAgentRoot;
    this.getRunsRoot = getRunsRoot;
    this.rpcHandler = rpcHandler;
    this.spawnImpl = spawnImpl;
    this.schedulerIntervalMs = schedulerIntervalMs;
    this.watchDebounceMs = watchDebounceMs;
    this.nowFn = nowFn;

    this.child = null;
    this.status = rpcHandler ? 'ready' : 'stopped';
    this.lastError = null;
    this.stderrTail = [];
    this.nextId = 1;
    this.pending = new Map();
    this.startPromise = null;

    this.lastSnapshots = new Map();
    this.watcher = null;
    this.watchedPath = null;
    this.watchTimers = new Map();
    this.extraWatchers = [];
    this.workflowWatchTimer = null;
    this.workflowWatchNeedsRestart = false;
    this.workflowWatchLastFile = null;
    this.assetsWatchTimer = null;
    this.assetsWatchLastFile = null;

    this.schedulerTimer = null;
    this.schedulerTickInFlight = false;
    this.keepAwakeProc = null;
    this.schedulerState = {
      enabled: true,
      window: DEFAULT_SCHEDULE_WINDOW,
      lastRunAt: null,
      lastSlotKey: null,
      nextSlot: computeSchedulerTiming(this.nowFn(), DEFAULT_SCHEDULE_WINDOW, null).nextSlot,
    };
  }

  getState() {
    return {
      status: this.status,
      pid: this.child?.pid || null,
      releaseAgentRoot: this.getReleaseAgentRoot(),
      runsRoot: this.getRunsRoot(),
      lastError: this.lastError,
      scheduler: this.getSchedulerState(),
    };
  }

  getSchedulerState() {
    const timing = computeSchedulerTiming(
      this.nowFn(),
      this.schedulerState.window || DEFAULT_SCHEDULE_WINDOW,
      this.schedulerState.lastSlotKey
    );
    return {
      enabled: Boolean(this.schedulerState.enabled),
      window: this.schedulerState.window || DEFAULT_SCHEDULE_WINDOW,
      slots: timing.slots,
      lastRunAt: this.schedulerState.lastRunAt || null,
      lastSlotKey: this.schedulerState.lastSlotKey || null,
      nextSlot: timing.nextSlot,
    };
  }

  schedulerFilePath() {
    return path.join(this.getRunsRoot(), 'console-scheduler.json');
  }

  async loadSchedulerState() {
    const filePath = this.schedulerFilePath();
    try {
      if (fsSync.existsSync(filePath)) {
        const raw = JSON.parse(await fs.readFile(filePath, 'utf8'));
        if (typeof raw.enabled === 'boolean') this.schedulerState.enabled = raw.enabled;
        if (typeof raw.window === 'string' && raw.window.trim()) {
          this.schedulerState.window = raw.window.trim();
        }
        if (raw.lastRunAt) this.schedulerState.lastRunAt = raw.lastRunAt;
        if (raw.lastSlotKey) this.schedulerState.lastSlotKey = raw.lastSlotKey;
      } else {
        await this.saveSchedulerState();
      }
    } catch {
      // Keep safe in-memory defaults if file is unreadable
    }
    return this.getSchedulerState();
  }

  async saveSchedulerState() {
    const runsRoot = this.getRunsRoot();
    await fs.mkdir(runsRoot, { recursive: true });
    const payload = {
      enabled: Boolean(this.schedulerState.enabled),
      window: this.schedulerState.window || DEFAULT_SCHEDULE_WINDOW,
      lastRunAt: this.schedulerState.lastRunAt || null,
      lastSlotKey: this.schedulerState.lastSlotKey || null,
      nextSlot: this.getSchedulerState().nextSlot,
    };
    await fs.writeFile(this.schedulerFilePath(), JSON.stringify(payload, null, 2) + '\n', 'utf8');
    return this.getSchedulerState();
  }

  async setSchedulerConfig({ enabled, window } = {}) {
    if (typeof enabled === 'boolean') {
      this.schedulerState.enabled = enabled;
    }
    if (typeof window === 'string' && window.trim()) {
      this.schedulerState.window = window.trim();
    }
    const updated = await this.saveSchedulerState();
    this._syncKeepAwake();
    this.emit('scheduler_tick', { scheduler: updated, reason: 'config_changed' });
    return updated;
  }

  async start({ enableWatcher = true, enableScheduler = true } = {}) {
    await this.loadSchedulerState();
    await this.ensureWorker();
    if (enableWatcher) {
      await this.startWatcher();
    }
    if (enableScheduler) {
      this.startScheduler();
    }
  }

  async ensureWorker() {
    if (this.rpcHandler) {
      this.status = 'ready';
      return;
    }
    if (this.child && !this.child.killed && this.child.stdin?.writable) {
      return;
    }
    if (this.startPromise) {
      return this.startPromise;
    }
    this.startPromise = this._spawnWorker().finally(() => {
      this.startPromise = null;
    });
    return this.startPromise;
  }

  async _spawnWorker() {
    const releaseAgentRoot = this.getReleaseAgentRoot();
    const runsRoot = this.getRunsRoot();
    await fs.mkdir(runsRoot, { recursive: true });

    const { command, args } = resolvePythonRpcCommand({ releaseAgentRoot, runsRoot });
    this.status = 'starting';
    this.lastError = null;

    const child = this.spawnImpl(command, args, {
      cwd: releaseAgentRoot,
      stdio: ['pipe', 'pipe', 'pipe'],
      windowsHide: true,
      env: {
        ...process.env,
        PYTHONIOENCODING: 'utf-8',
      },
    });
    this.child = child;

    let stdoutBuf = '';
    child.stdout.setEncoding('utf8');
    child.stdout.on('data', (chunk) => {
      stdoutBuf += chunk;
      let nl;
      while ((nl = stdoutBuf.indexOf('\n')) !== -1) {
        const line = stdoutBuf.slice(0, nl).trim();
        stdoutBuf = stdoutBuf.slice(nl + 1);
        if (!line) continue;
        this._handleStdoutLine(line);
      }
    });

    let stderrBuf = '';
    child.stderr.setEncoding('utf8');
    child.stderr.on('data', (chunk) => {
      stderrBuf += chunk;
      let nl;
      while ((nl = stderrBuf.indexOf('\n')) !== -1) {
        const line = stderrBuf.slice(0, nl).trim();
        stderrBuf = stderrBuf.slice(nl + 1);
        if (!line) continue;
        this.stderrTail.push(line);
        if (this.stderrTail.length > 30) this.stderrTail.shift();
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
        const err = new Error(
          `Python console-rpc worker exited (code ${code})${
            this.stderrTail.length ? `: ${this.stderrTail.at(-1)}` : ''
          }`
        );
        for (const [, entry] of this.pending) {
          clearTimeout(entry.timer);
          entry.reject(err);
        }
        this.pending.clear();
      }
    });

    const ping = await this._sendRawRpc('ping', {}, 15_000);
    if (!ping?.ok) {
      throw new Error('Python console-rpc ping failed');
    }
    this.status = 'ready';
  }

  _handleStdoutLine(line) {
    let msg;
    try {
      msg = JSON.parse(line);
    } catch {
      return;
    }
    if (msg.id === undefined) return;
    const entry = this.pending.get(msg.id);
    if (!entry) return;
    this.pending.delete(msg.id);
    clearTimeout(entry.timer);
    if (msg.error) {
      entry.reject(new Error(msg.error.message || JSON.stringify(msg.error)));
    } else {
      entry.resolve(msg.result);
    }
  }

  _sendRawRpc(method, params = {}, timeoutMs = 120_000) {
    if (!this.child || !this.child.stdin?.writable) {
      return Promise.reject(new Error('Python console-rpc worker is not running'));
    }
    const id = this.nextId++;
    const line = JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n';
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`Timed out waiting for console-rpc '${method}'`));
      }, timeoutMs);
      this.pending.set(id, { resolve, reject, timer, method });
      this.child.stdin.write(line);
    });
  }

  /**
   * Invoke a `console-rpc` method on the warm Python worker (auto-restarting if needed).
   */
  async call(method, params = {}, { emitUpdates = true } = {}) {
    let res;
    if (this.rpcHandler) {
      res = await this.rpcHandler(method, params);
    } else {
      await this.ensureWorker();
      try {
        res = await this._sendRawRpc(method, params);
      } catch (err) {
        // Auto-restart once transparently if the worker exited between calls
        const isReadOnly = method === 'ping' || method === 'list_releases' || method === 'snapshot';
        if (!this.child && isReadOnly) {
          await this.ensureWorker();
          res = await this._sendRawRpc(method, params);
        } else {
          throw err;
        }
      }
    }

    const snap = res?.snapshot;
    if (snap && snap.release_id) {
      this._ingestSnapshot(snap, {
        emitReleaseUpdated: emitUpdates && MUTATING_METHODS.has(method),
        reason: method,
      });
    }

    return res;
  }

  _ingestSnapshot(snapshot, { emitReleaseUpdated = false, reason = 'rpc' } = {}) {
    if (!snapshot?.release_id) return;
    const prev = this.lastSnapshots.get(snapshot.release_id) || null;
    const alerts = diffSnapshotsForAlerts(prev, snapshot);
    this.lastSnapshots.set(snapshot.release_id, snapshot);

    if (emitReleaseUpdated) {
      this.emit('release_updated', {
        release_id: snapshot.release_id,
        snapshot,
        reason,
        at: new Date().toISOString(),
      });
    }

    for (const alert of alerts) {
      this.emit('owner_alert', alert);
    }
  }

  async startWatcher() {
    this.stopWatcher();
    const runsRoot = this.getRunsRoot();
    await fs.mkdir(runsRoot, { recursive: true });
    this.watchedPath = runsRoot;

    this.watcher = this._watchDir(runsRoot, (filename) => {
      this._onWatchedFileChange(filename);
    });

    const releaseAgentRoot = this.getReleaseAgentRoot?.();
    if (releaseAgentRoot) {
      for (const subdir of ['config', 'steps', 'orchestrator']) {
        const dirPath = path.join(releaseAgentRoot, subdir);
        if (fsSync.existsSync(dirPath)) {
          const w = this._watchDir(dirPath, (filename) => {
            this._onWorkflowFileChange(subdir, filename);
          });
          if (w) this.extraWatchers.push(w);
        }
      }

      const publicDir = path.join(releaseAgentRoot, 'console', 'public');
      if (fsSync.existsSync(publicDir)) {
        const w = this._watchDir(publicDir, (filename) => {
          this._onPublicAssetChange(filename);
        });
        if (w) this.extraWatchers.push(w);
      }
    }
  }

  _watchDir(dirPath, onChange) {
    try {
      const w = fsSync.watch(dirPath, { recursive: true }, (_eventType, filename) => {
        if (!filename) return;
        onChange(String(filename));
      });
      w.on('error', () => {
        // Ignore transient Windows directory lock notifications
      });
      return w;
    } catch {
      try {
        const w = fsSync.watch(dirPath, (_eventType, filename) => {
          if (!filename) return;
          onChange(String(filename));
        });
        w.on('error', () => {});
        return w;
      } catch {
        return null;
      }
    }
  }

  _onWorkflowFileChange(subdir, relPath) {
    const normalized = relPath.replace(/\\/g, '/');
    if (
      normalized.includes('__pycache__/') ||
      normalized.endsWith('.pyc') ||
      normalized.endsWith('.tmp')
    ) {
      return;
    }
    const ext = path.posix.extname(normalized).toLowerCase();
    const isConfig = subdir === 'config' && (ext === '.yaml' || ext === '.yml' || ext === '.json');
    const isPython = (subdir === 'steps' || subdir === 'orchestrator') && ext === '.py';
    if (!isConfig && !isPython) return;

    if (isPython) {
      this.workflowWatchNeedsRestart = true;
    }
    this.workflowWatchLastFile = `${subdir}/${normalized}`;

    if (this.workflowWatchTimer) clearTimeout(this.workflowWatchTimer);
    this.workflowWatchTimer = setTimeout(async () => {
      this.workflowWatchTimer = null;
      const needsRestart = this.workflowWatchNeedsRestart;
      const changedFile = this.workflowWatchLastFile || subdir;
      this.workflowWatchNeedsRestart = false;
      this.workflowWatchLastFile = null;

      try {
        if (needsRestart && !this.rpcHandler) {
          await this.stopWorker();
          await this.ensureWorker();
        }
        let releaseIds = Array.from(this.lastSnapshots.keys());
        if (releaseIds.length === 0) {
          const listRes = await this.call('list_releases', {}, { emitUpdates: false });
          if (listRes?.ok && Array.isArray(listRes.releases)) {
            releaseIds = listRes.releases.map((r) => r.release_id).filter(Boolean);
          }
        }
        for (const releaseId of releaseIds) {
          const res = await this.call('snapshot', { release: releaseId }, { emitUpdates: false });
          if (res?.ok && res.snapshot) {
            this.lastSnapshots.set(releaseId, res.snapshot);
            this.emit('release_updated', {
              release_id: releaseId,
              snapshot: res.snapshot,
              reason: `fs_watch:${changedFile}`,
              at: new Date().toISOString(),
            });
          }
        }
      } catch {
        // Ignore transient read/reload race while files are being saved
      }
    }, this.watchDebounceMs);
    this.workflowWatchTimer.unref?.();
  }

  _onPublicAssetChange(relPath) {
    const normalized = relPath.replace(/\\/g, '/');
    if (normalized.endsWith('.tmp')) return;
    const ext = path.posix.extname(normalized).toLowerCase();
    if (!['.html', '.js', '.css', '.webmanifest'].includes(ext)) return;

    this.assetsWatchLastFile = normalized;
    if (this.assetsWatchTimer) clearTimeout(this.assetsWatchTimer);
    this.assetsWatchTimer = setTimeout(() => {
      this.assetsWatchTimer = null;
      const file = this.assetsWatchLastFile || normalized;
      this.assetsWatchLastFile = null;
      this.emit('assets_updated', {
        file,
        at: new Date().toISOString(),
      });
    }, this.watchDebounceMs);
    this.assetsWatchTimer.unref?.();
  }

  _onWatchedFileChange(relPath) {
    const normalized = relPath.replace(/\\/g, '/');
    if (
      normalized === 'console-scheduler.json' ||
      normalized.endsWith('/.state.lock') ||
      normalized.endsWith('.tmp')
    ) {
      return;
    }
    const base = path.posix.basename(normalized);
    if (base !== 'release-state.json' && base !== 'drain-runs.jsonl') {
      return;
    }
    const parts = normalized.split('/').filter(Boolean);
    const releaseId = parts.length >= 2 ? parts[0] : null;
    if (!releaseId) return;

    const prevTimer = this.watchTimers.get(releaseId);
    if (prevTimer) clearTimeout(prevTimer);

    const timer = setTimeout(async () => {
      this.watchTimers.delete(releaseId);
      try {
        const res = await this.call('snapshot', { release: releaseId }, { emitUpdates: false });
        if (res?.ok && res.snapshot) {
          this.emit('release_updated', {
            release_id: releaseId,
            snapshot: res.snapshot,
            reason: `fs_watch:${base}`,
            at: new Date().toISOString(),
          });
        }
      } catch {
        // Ignore transient read race
      }
    }, this.watchDebounceMs);
    timer.unref?.();
    this.watchTimers.set(releaseId, timer);
  }

  stopWatcher() {
    for (const [, t] of this.watchTimers) clearTimeout(t);
    this.watchTimers.clear();
    if (this.workflowWatchTimer) {
      clearTimeout(this.workflowWatchTimer);
      this.workflowWatchTimer = null;
    }
    this.workflowWatchNeedsRestart = false;
    this.workflowWatchLastFile = null;
    if (this.assetsWatchTimer) {
      clearTimeout(this.assetsWatchTimer);
      this.assetsWatchTimer = null;
    }
    this.assetsWatchLastFile = null;
    if (this.watcher) {
      try {
        this.watcher.close();
      } catch {}
      this.watcher = null;
    }
    for (const w of this.extraWatchers) {
      try {
        w.close();
      } catch {}
    }
    this.extraWatchers = [];
  }

  startScheduler() {
    this.stopScheduler();
    this.schedulerTimer = setInterval(() => {
      this.checkAndRunScheduledDrain().catch(() => {});
    }, this.schedulerIntervalMs);
    this.schedulerTimer.unref?.();
    this._syncKeepAwake();
  }

  stopScheduler() {
    if (this.schedulerTimer) {
      clearInterval(this.schedulerTimer);
      this.schedulerTimer = null;
    }
    this.stopKeepAwake();
  }

  _syncKeepAwake() {
    if (process.platform !== 'win32' || this.rpcHandler) return;
    if (this.schedulerTimer && this.schedulerState.enabled) {
      this.startKeepAwake();
    } else {
      this.stopKeepAwake();
    }
  }

  startKeepAwake() {
    if (process.platform !== 'win32' || this.rpcHandler || this.keepAwakeProc) return;
    const releaseAgentRoot = this.getReleaseAgentRoot?.();
    if (!releaseAgentRoot) return;
    const scriptPath = path.join(releaseAgentRoot, 'setup', 'keep-awake-ac.ps1');
    if (!fsSync.existsSync(scriptPath)) return;
    try {
      const child = this.spawnImpl(
        'powershell.exe',
        [
          '-NoProfile',
          '-WindowStyle',
          'Hidden',
          '-ExecutionPolicy',
          'Bypass',
          '-File',
          scriptPath,
          '-ParentPid',
          String(process.pid),
        ],
        {
          cwd: releaseAgentRoot,
          stdio: 'ignore',
          windowsHide: true,
        }
      );
      child.unref?.();
      child.on('exit', () => {
        if (this.keepAwakeProc === child) this.keepAwakeProc = null;
      });
      child.on('error', () => {
        if (this.keepAwakeProc === child) this.keepAwakeProc = null;
      });
      this.keepAwakeProc = child;
    } catch {
      this.keepAwakeProc = null;
    }
  }

  stopKeepAwake() {
    if (this.keepAwakeProc) {
      const proc = this.keepAwakeProc;
      this.keepAwakeProc = null;
      try {
        proc.kill();
      } catch {}
    }
  }

  /**
   * Check whether a `07:00-19:00/2h` slot is due; if enabled and due, drain all active
   * non-halted releases and persist `lastRunAt` & `nextSlot`.
   */
  async checkAndRunScheduledDrain(now = this.nowFn()) {
    if (!this.schedulerState.enabled || this.schedulerTickInFlight) {
      return { ran: false, scheduler: this.getSchedulerState(), drainedReleases: [] };
    }

    const timing = computeSchedulerTiming(
      now,
      this.schedulerState.window || DEFAULT_SCHEDULE_WINDOW,
      this.schedulerState.lastSlotKey
    );

    if (!timing.dueSlot || !timing.dueSlotKey) {
      return { ran: false, scheduler: this.getSchedulerState(), drainedReleases: [] };
    }

    this.schedulerTickInFlight = true;
    try {
      const listRes = await this.call('list_releases', {}, { emitUpdates: false });
      const releases = Array.isArray(listRes?.releases) ? listRes.releases : [];
      const activeReleases = releases.filter((r) => {
        if (!r?.release_id) return false;
        const st = String(r.lifecycle_status || '').toLowerCase();
        if (['completed', 'complete', 'cancelled', 'canceled', 'halted', 'error'].includes(st)) {
          return false;
        }
        return !r.halted && !r.cancelled;
      });

      const drainedReleases = [];
      for (const rel of activeReleases) {
        const snapCheck = await this.call('snapshot', { release: rel.release_id }, { emitUpdates: false });
        if (snapCheck?.snapshot?.halted || snapCheck?.snapshot?.cancelled) {
          continue;
        }
        const drainRes = await this.call('drain', {
          release: rel.release_id,
          trigger: 'scheduled',
          deliver: true,
        });
        drainedReleases.push({
          release_id: rel.release_id,
          ok: Boolean(drainRes?.ok),
        });
      }

      this.schedulerState.lastSlotKey = timing.dueSlotKey;
      this.schedulerState.lastRunAt = now.toISOString();
      const updated = await this.saveSchedulerState();
      this.emit('scheduler_tick', {
        scheduler: updated,
        slot: timing.dueSlot,
        drainedReleases,
      });

      return { ran: true, slot: timing.dueSlot, scheduler: updated, drainedReleases };
    } finally {
      this.schedulerTickInFlight = false;
    }
  }

  async restart() {
    await this.stopWorker();
    await this.ensureWorker();
    if (this.watchedPath !== this.getRunsRoot()) {
      await this.startWatcher();
    }
  }

  async stopWorker() {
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
    for (const [, entry] of this.pending) {
      clearTimeout(entry.timer);
      entry.reject(new Error('Release bridge stopped'));
    }
    this.pending.clear();
    this.status = this.rpcHandler ? 'ready' : 'stopped';
  }

  async shutdown() {
    this.stopScheduler();
    this.stopWatcher();
    await this.stopWorker();
  }
}
