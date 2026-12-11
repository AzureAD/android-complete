import { saveCachedSnapshot, getCachedSnapshot, kvGet, kvSet } from './db.js';
import { escapeHtml, renderMarkdown } from './markdown.js';

const ALL_CO_PROCESSOR_SKILLS = [
  { skill: 'release-orchestrator', short: '/release-orchestrator' },
  { skill: 'release-monitoring-report', short: '/release-monitoring-report' },
  { skill: 'incident-investigator', short: '/incident-investigator' },
  { skill: 'release-helper', short: '/release-helper' },
  { skill: 'codebase-researcher', short: '/codebase-researcher' },
  { skill: 'kusto-analyst', short: '/kusto-analyst' },
  { skill: 'test-planner', short: '/test-planner' },
  { skill: 'pbi-creator', short: '/pbi-creator' },
];

export function showToast(message, tone = 'ok', durationMs = null) {
  const container = document.getElementById('toastContainer');
  if (!container) return;
  const isDanger = tone === 'danger' || tone === 'error';
  const isWarn = tone === 'warn' || tone === 'warning';
  const effectiveMs =
    typeof durationMs === 'number' && durationMs > 0
      ? Math.max(durationMs, isDanger || isWarn ? 10000 : durationMs)
      : isDanger || isWarn
        ? 12000
        : 5000;
  const div = document.createElement('div');
  div.className = `toast-item ${isDanger ? 'danger' : isWarn ? 'warn' : ''}`.trim();
  div.style.cursor = 'pointer';
  div.title = 'Click to dismiss (hover to pause)';
  div.textContent = message;
  container.appendChild(div);

  let timer = null;
  const scheduleRemove = (ms) => {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => div.remove(), ms);
  };
  div.addEventListener('mouseenter', () => {
    if (timer) clearTimeout(timer);
  });
  div.addEventListener('mouseleave', () => scheduleRemove(4000));
  div.addEventListener('click', () => {
    if (timer) clearTimeout(timer);
    div.remove();
  });
  scheduleRemove(effectiveMs);
}

function statusIconHtml(status) {
  switch (status) {
    case 'done':
      return '<span style="color:var(--success)">✔</span>';
    case 'skipped':
      return '<span style="color:var(--text-muted)">⏭</span>';
    case 'blocked':
      return '<span style="color:var(--danger)">✖</span>';
    case 'gate':
      return '<span style="color:var(--accent)">◉</span>';
    case 'in_flight':
    case 'running':
      return '<span class="step-spinner" aria-label="In flight"></span>';
    case 'ready':
      return '<span style="color:var(--accent)">⏱</span>';
    case 'scheduled':
      return '<span style="color:var(--text-muted)">🕒</span>';
    default:
      return '<span style="color:var(--text-muted)">○</span>';
  }
}

function stepBadgeMeta(status, step = null, scheduler = null) {
  if (status === 'done') return { cls: 'ready', text: 'COMPLETED' };
  if (status === 'skipped') return { cls: 'sched', text: 'SKIPPED' };
  if (status === 'blocked') return { cls: 'blocked', text: 'BLOCKED' };
  if (status === 'in_flight') return { cls: 'test', text: 'IN FLIGHT' };
  if (status === 'gate') {
    if (step?.step_type === 'approval_gate' || step?.is_gate) return { cls: 'gate', text: 'APPROVAL GATE' };
    if (step?.step_type === 'checked_write' || step?.write_command) {
      return { cls: 'gate', text: 'CHECKED WRITE — AWAITING APPROVAL' };
    }
    if (step?.step_type === 'human_action' || step?.is_human) {
      return { cls: 'gate', text: 'OWNER ACTION / ATTESTATION' };
    }
    return { cls: 'gate', text: 'AWAITING APPROVAL' };
  }
  if (status === 'ready') {
    if (scheduler?.enabled) return { cls: 'sched', text: 'SCHEDULED FOR AUTO-DRAIN' };
    return { cls: 'ready', text: 'READY TO DRAIN' };
  }
  if (status === 'scheduled') {
    const dt = step?.available_at ? ` · OPENS ${step.available_at}` : '';
    return { cls: 'sched', text: `SCHEDULED${dt}` };
  }
  return { cls: 'sched', text: 'PENDING' };
}

function formatNextTickShort(isoStr) {
  if (!isoStr) return '';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function formatDateTime(isoStr) {
  if (!isoStr) return '';
  const d = new Date(isoStr);
  if (Number.isNaN(d.getTime())) return String(isoStr);
  return d.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
}

function phaseVisualPill(visualState) {
  switch (visualState) {
    case 'completed':
      return { cls: 'state-completed', pillCls: 'pill-completed', text: 'Completed' };
    case 'blocked':
      return { cls: 'state-blocked', pillCls: 'pill-blocked', text: 'Blocked' };
    case 'current':
      return { cls: 'state-current', pillCls: 'pill-current', text: 'Current Phase' };
    case 'next':
      return { cls: 'state-next', pillCls: 'pill-next', text: 'Next Phase' };
    default:
      return { cls: 'state-upcoming', pillCls: 'pill-upcoming', text: 'Upcoming' };
  }
}

function chipToneClass(tone) {
  if (tone === 'ok') return 'ok';
  if (tone === 'active') return 'active';
  if (tone === 'warn' || tone === 'warning') return 'warn';
  if (tone === 'danger' || tone === 'fail') return 'danger';
  if (tone === 'version' || tone === 'ver') return 'ver';
  return '';
}

function normalizeReportHref(url) {
  if (!url) return null;
  const s = String(url).trim();
  if (/^https?:\/\//i.test(s) || s.startsWith('/api/releases/report')) return s;
  return `/api/releases/report?path=${encodeURIComponent(s.replace(/^file:\/\/\/?/i, ''))}`;
}

function formatStepActor(byVal, fallback = '') {
  if (!byVal) return fallback;
  const v = String(byVal).trim();
  const low = v.toLowerCase();
  if (
    ['agent', 'external', 'auto', 'release-drainer', 'release-drainer-mcp', 'localization-automation'].includes(low)
  ) {
    return 'Release Console (automated)';
  }
  if (low === 'human' || low === 'owner') return 'Release Owner';
  return v;
}

export class ReleasesController {
  constructor({ fetchJson, onSelectReleaseView, onRunSkillInChat, onOpenModal }) {
    this.fetchJson = fetchJson;
    this.onSelectReleaseView = onSelectReleaseView;
    this.onRunSkillInChat = onRunSkillInChat;
    this.onOpenModal = onOpenModal;

    this.releases = [];
    this.candidates = [];
    this.activeProfile = 'test';
    this.scheduler = {
      enabled: true,
      window: '07:00-19:00/2h',
      lastRunAt: null,
      nextSlot: '07:00',
    };
    this.activeReleaseId = null;
    this.snapshot = null;
    this.selectedKey = null;
    this.activeSubTab = 'board'; // 'board' | 'rc_report' | 'comms' | 'activity'
    this.selectedRcReportUrl = null;
    this._lastRcReportRenderKey = null;
    this.runningStepKey = null;
    this.operationLogs = [];
    this.outputConsoleOpen = false;

    // UI expansion & transient preview caches
    this.expandedPhasesByRelease = new Map(); // releaseId -> Set<phaseId | 'readiness'>
    this.previewByStepKey = new Map(); // `${releaseId}:${stepKey}` -> preview object
    this.alertsEnabled = localStorage.getItem('releaseConsoleAlertsEnabled') !== 'false';
    this.eventSource = null;
    this.actionBusy = false;
    this.skillStreaming = false;

    this.els = {
      releaseCountBadge: document.getElementById('releaseCountBadge'),
      releaseList: document.getElementById('releaseList'),
      newReleaseQuickBtn: document.getElementById('newReleaseQuickBtn'),
      emptyCreateReleaseBtn: document.getElementById('emptyCreateReleaseBtn'),
      releasesMain: document.getElementById('releasesMain'),
      releaseHeader: document.getElementById('releaseHeader'),
      releaseHeaderId: document.getElementById('releaseHeaderId'),
      releaseCcdLabel: document.getElementById('releaseCcdLabel'),
      profileBadgeBtn: document.getElementById('profileBadgeBtn'),
      schedulerToggleBtn: document.getElementById('schedulerToggleBtn'),
      browserAlertsBtn: document.getElementById('browserAlertsBtn'),
      commsFocusComposerBtn: document.getElementById('commsFocusComposerBtn'),
      changeCcdBtn: document.getElementById('changeCcdBtn'),
      drainReadyBtn: document.getElementById('drainReadyBtn'),
      forceReverifyBtn: document.getElementById('forceReverifyBtn'),
      haltResumeBtn: document.getElementById('haltResumeBtn'),
      releasesOfflineBanner: document.getElementById('releasesOfflineBanner'),
      topCardsStrip: document.getElementById('topCardsStrip'),
      releaseSubTabs: document.getElementById('releaseSubTabs'),
      subTabBoardBtn: document.getElementById('subTabBoardBtn'),
      subTabRcReportBtn: document.getElementById('subTabRcReportBtn'),
      rcReportCountBadge: document.getElementById('rcReportCountBadge'),
      subTabCommsBtn: document.getElementById('subTabCommsBtn'),
      commsCountBadge: document.getElementById('commsCountBadge'),
      subTabJournalBtn: document.getElementById('subTabJournalBtn'),
      journalRunCountBadge: document.getElementById('journalRunCountBadge'),
      releasesEmptyState: document.getElementById('releasesEmptyState'),
      releaseSplitWorkspace: document.getElementById('releaseSplitWorkspace'),
      rcReportPane: document.getElementById('rcReportPane'),
      commsPane: document.getElementById('commsPane'),
      drainJournalPane: document.getElementById('drainJournalPane'),
      outputConsoleBar: document.getElementById('outputConsoleBar'),
      outputConsoleBody: document.getElementById('outputConsoleBody'),
      outputConsoleCount: document.getElementById('outputConsoleCount'),
      outputConsolePreview: document.getElementById('outputConsolePreview'),
      outputConsoleClearBtn: document.getElementById('outputConsoleClearBtn'),
      outputConsoleToggleBtn: document.getElementById('outputConsoleToggleBtn'),
      boardPane: document.getElementById('boardPane'),
      inspectorContent: document.getElementById('inspectorContent'),
      openAiDrawerBtn: document.getElementById('openAiDrawerBtn'),
      acpSlideDrawer: document.getElementById('acpSlideDrawer'),
      acpCloseBtn: document.getElementById('acpCloseBtn'),
      acpWideToggleBtn: document.getElementById('acpWideToggleBtn'),
      acpContextBadge: document.getElementById('acpContextBadge'),
      acpModelSelect: document.getElementById('acpModelSelect'),
      acpHistorySelect: document.getElementById('acpHistorySelect'),
      acpQuickBar: document.getElementById('acpQuickBar'),
      acpActiveSkill: document.getElementById('acpActiveSkill'),
      acpClearLogBtn: document.getElementById('acpClearLogBtn'),
      acpLog: document.getElementById('acpLog'),
      acpDrawerForm: document.getElementById('acpDrawerForm'),
      acpDrawerInput: document.getElementById('acpDrawerInput'),
      acpDrawerSendBtn: document.getElementById('acpDrawerSendBtn'),
      newReleaseModal: document.getElementById('newReleaseModal'),
      newReleaseCloseBtn: document.getElementById('newReleaseCloseBtn'),
      newReleaseCancelBtn: document.getElementById('newReleaseCancelBtn'),
      newReleaseForm: document.getElementById('newReleaseForm'),
      releaseCandidatesGrid: document.getElementById('releaseCandidatesGrid'),
      initCcdInput: document.getElementById('initCcdInput'),
      initCcdPickerBtn: document.getElementById('initCcdPickerBtn'),
      initCcdDatePicker: document.getElementById('initCcdDatePicker'),
      initReconcileCcdCheck: document.getElementById('initReconcileCcdCheck'),
      initReleaseProgress: document.getElementById('initReleaseProgress'),
      initReleaseProgressText: document.getElementById('initReleaseProgressText'),
      initReleaseError: document.getElementById('initReleaseError'),
      newReleaseSubmitBtn: document.getElementById('newReleaseSubmitBtn'),
      setCcdModal: document.getElementById('setCcdModal'),
      setCcdCloseBtn: document.getElementById('setCcdCloseBtn'),
      setCcdCancelBtn: document.getElementById('setCcdCancelBtn'),
      setCcdForm: document.getElementById('setCcdForm'),
      setCcdContextBanner: document.getElementById('setCcdContextBanner'),
      setCcdInput: document.getElementById('setCcdInput'),
      setCcdPickerBtn: document.getElementById('setCcdPickerBtn'),
      setCcdDatePicker: document.getElementById('setCcdDatePicker'),
      setCcdDefaultCheck: document.getElementById('setCcdDefaultCheck'),
      setCcdReasonInput: document.getElementById('setCcdReasonInput'),
      setCcdProgress: document.getElementById('setCcdProgress'),
      setCcdProgressText: document.getElementById('setCcdProgressText'),
      setCcdError: document.getElementById('setCcdError'),
      setCcdConfirmBtn: document.getElementById('setCcdConfirmBtn'),
    };
    this.initInProgress = false;
    this.setCcdInProgress = false;
    this._refreshInFlight = false;
    this._lastFocusRefreshAt = 0;
    this._reloadScheduled = false;
    this.healthAudit = null;
    this.healthAuditLoading = false;
    this.unblockBusyId = null;
    this._healthAuditFetchedFor = null;
    this.copilotByRelease = new Map();
    this._renderedCopilotReleaseId = null;
    this.aiDrawerOpen = false;
    this.deliveryAudienceFilter = 'all';
    this.partnerNoteDraftByRelease = new Map();
  }

  openAiDrawer({ focusInput = false } = {}) {
    if (!this.els.acpSlideDrawer) return;
    this.aiDrawerOpen = true;
    this.els.acpSlideDrawer.classList.add('open');
    this.els.acpSlideDrawer.setAttribute('aria-hidden', 'false');
    if (this.els.openAiDrawerBtn) this.els.openAiDrawerBtn.classList.add('active-pill');
    if (focusInput && this.els.acpDrawerInput) {
      setTimeout(() => this.els.acpDrawerInput.focus(), 120);
    }
  }

  closeAiDrawer() {
    if (!this.els.acpSlideDrawer) return;
    this.aiDrawerOpen = false;
    this.els.acpSlideDrawer.classList.remove('open');
    this.els.acpSlideDrawer.setAttribute('aria-hidden', 'true');
    if (this.els.openAiDrawerBtn) this.els.openAiDrawerBtn.classList.remove('active-pill');
  }

  async init() {
    this._wireEvents();
    this._wireLiveRefresh();
    this.renderAlertsPill();

    // 1. Hydrate cached release list, snapshot, and saved AI Assistance sessions from IndexedDB immediately
    const [cachedIndex, lastReleaseId, savedCopilot] = await Promise.all([
      kvGet('releasesIndex', null),
      kvGet('activeReleaseId', null),
      kvGet('copilotSessionsByRelease', null),
    ]);
    if (savedCopilot && typeof savedCopilot === 'object') {
      for (const [rid, bucket] of Object.entries(savedCopilot)) {
        if (bucket && Array.isArray(bucket.threads)) {
          this.copilotByRelease.set(rid, {
            activeId: bucket.activeId || bucket.threads[0]?.id || null,
            threads: bucket.threads.map((t) => ({
              ...t,
              messages: Array.isArray(t.messages)
                ? t.messages.map((m) => ({ ...m, streaming: false }))
                : [],
            })),
          });
        }
      }
    }
    if (cachedIndex) {
      this.releases = cachedIndex.releases || [];
      this.candidates = cachedIndex.candidates || [];
      this.activeProfile = cachedIndex.active_profile || 'test';
      if (cachedIndex.scheduler) this.scheduler = cachedIndex.scheduler;
      this.renderSidebarList();
      this.renderHeader();
    }
    if (lastReleaseId) {
      const cachedSnap = await getCachedSnapshot(lastReleaseId);
      if (cachedSnap) {
        this.activeReleaseId = lastReleaseId;
        this._applySnapshot(cachedSnap, { preserveSelection: false });
      }
    }

    // 2. Sync live from backend & connect SSE
    await this.refreshIndex();
    this.connectSse();
  }

  _isConnectionError(err) {
    if (typeof navigator !== 'undefined' && navigator.onLine === false) return true;
    if (!err) return false;
    if (err.status === 502 || err.status === 503) return true;
    if (typeof err.status === 'number') return false;
    return err.name === 'TypeError' || /failed to fetch|networkerror|load failed/i.test(String(err.message || ''));
  }

  _wireLiveRefresh() {
    const refreshIfStale = () => {
      if (this.actionBusy || this.initInProgress || this.setCcdInProgress || this._refreshInFlight) return;
      const now = Date.now();
      if (now - this._lastFocusRefreshAt < 3000) return;
      this._lastFocusRefreshAt = now;
      this.refreshIndex().catch(() => {});
    };
    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') {
        refreshIfStale();
      }
    });
    window.addEventListener('focus', () => {
      refreshIfStale();
    });
  }

  connectSse() {
    if (this.eventSource) {
      try {
        this.eventSource.close();
      } catch {}
    }
    const qs = this.activeReleaseId ? `?release=${encodeURIComponent(this.activeReleaseId)}` : '';
    const es = new EventSource(`/api/releases/events${qs}`);
    this.eventSource = es;

    let sseOpenedOnce = false;
    es.onopen = () => {
      this.els.releasesOfflineBanner.classList.add('hidden');
      if (sseOpenedOnce && !this.actionBusy && !this.initInProgress && !this._refreshInFlight) {
        this.refreshIndex().catch(() => {});
      }
      sseOpenedOnce = true;
    };

    es.addEventListener('assets_updated', (e) => {
      if (this._reloadScheduled) return;
      this._reloadScheduled = true;
      let file = '';
      try {
        file = JSON.parse(e.data)?.file || '';
      } catch {}
      showToast(`Console UI updated${file ? ` (${file})` : ''} — reloading…`, 'ok', 1500);
      setTimeout(() => {
        window.location.reload();
      }, 300);
    });

    es.addEventListener('snapshot', (e) => {
      try {
        this.els.releasesOfflineBanner.classList.add('hidden');
        const payload = JSON.parse(e.data);
        if (payload.scheduler) this.scheduler = payload.scheduler;
        if (payload.snapshot && payload.snapshot.release_id === this.activeReleaseId) {
          this._applySnapshot(payload.snapshot, { preserveSelection: true });
        }
      } catch {}
    });

    es.addEventListener('operation_log_init', (e) => {
      try {
        const payload = JSON.parse(e.data);
        if (Array.isArray(payload?.logs)) {
          this.operationLogs = payload.logs.slice(-150);
          this.renderOutputConsole();
        }
      } catch {}
    });

    es.addEventListener('operation_log', (e) => {
      try {
        const entry = JSON.parse(e.data);
        if (entry && entry.message) {
          this.operationLogs.push(entry);
          if (this.operationLogs.length > 150) {
            this.operationLogs.splice(0, this.operationLogs.length - 150);
          }
          this.renderOutputConsole();
        }
      } catch {}
    });

    es.addEventListener('release_updated', (e) => {
      try {
        this.els.releasesOfflineBanner.classList.add('hidden');
        const payload = JSON.parse(e.data);
        if (payload.scheduler) {
          this.scheduler = payload.scheduler;
          this.renderHeader();
        }
        if (payload.snapshot) {
          this._upsertSidebarSummaryFromSnapshot(payload.snapshot);
          saveCachedSnapshot(payload.snapshot).catch(() => {});
          if (payload.release_id === this.activeReleaseId) {
            this._applySnapshot(payload.snapshot, { preserveSelection: true });
          }
        } else {
          this.refreshIndex().catch(() => {});
        }
      } catch {}
    });

    es.addEventListener('owner_alert', (e) => {
      try {
        const alert = JSON.parse(e.data);
        this._handleOwnerAlert(alert);
      } catch {}
    });

    es.addEventListener('scheduler_tick', (e) => {
      try {
        const payload = JSON.parse(e.data);
        if (payload.scheduler) {
          this.scheduler = payload.scheduler;
          this.renderHeader();
          this.renderBoard();
          if (this.activeSubTab === 'comms' || this.activeSubTab === 'activity') {
            this.renderDrainJournal();
          }
        }
        if (Array.isArray(payload.drainedReleases) && payload.drainedReleases.length > 0) {
          showToast(
            `⏱ Auto-Drain slot ${payload.slot || ''} completed for ${payload.drainedReleases
              .map((d) => d.release_id)
              .join(', ')}`
          );
        }
      } catch {}
    });

    es.addEventListener('audit_update', (e) => {
      try {
        const payload = JSON.parse(e.data);
        if (payload?.releaseId === this.activeReleaseId && 'audit' in payload) {
          this.healthAudit = payload.audit || null;
          this.renderBoard();
          const crit = payload.audit?.counts?.critical || 0;
          if (payload.trigger === 'scheduled' && crit > 0) {
            showToast(
              `🩺 Copilot AI Audit flagged ${crit} critical issue(s) on ${payload.releaseId}.`,
              'danger',
              10000
            );
          }
        }
      } catch {}
    });
  }

  _handleOwnerAlert(alert) {
    const tone = alert.kind === 'blocked' ? 'danger' : 'warn';
    showToast(`${alert.title} — ${alert.body}`, tone, 6000);

    if (
      this.alertsEnabled &&
      typeof window.Notification !== 'undefined' &&
      Notification.permission === 'granted'
    ) {
      try {
        const notif = new Notification(alert.title, {
          body: alert.body,
          icon: '/icons/icon-192.png',
          tag: `${alert.release_id}:${alert.key}:${alert.status}`,
        });
        notif.onclick = () => {
          window.focus();
          this.onSelectReleaseView?.();
          this.selectRelease(alert.release_id, alert.key).catch(() => {});
          notif.close();
        };
      } catch {
        // Ignore desktop notification failure
      }
    }
  }

  async refreshIndex() {
    if (this._refreshInFlight) return;
    this._refreshInFlight = true;
    try {
      const data = await this.fetchJson('/api/releases');
      this.els.releasesOfflineBanner.classList.add('hidden');
      this.releases = Array.isArray(data.releases) ? data.releases : [];
      this.candidates = Array.isArray(data.candidates) ? data.candidates : [];
      if (data.active_profile) this.activeProfile = data.active_profile;
      if (data.scheduler) this.scheduler = data.scheduler;
      await kvSet('releasesIndex', data);

      this.renderSidebarList();
      this.renderHeader();

      const targetId =
        this.activeReleaseId && this.releases.some((r) => r.release_id === this.activeReleaseId)
          ? this.activeReleaseId
          : this.releases[0]?.release_id || null;

      if (targetId) {
        await this.selectRelease(targetId, this.selectedKey);
      } else {
        this.activeReleaseId = null;
        this.snapshot = null;
        this.renderEmptyVsBoard();
      }
    } catch (err) {
      if (this._isConnectionError(err)) {
        this.els.releasesOfflineBanner.classList.remove('hidden');
      } else if (!this.snapshot) {
        showToast(`Could not refresh releases: ${err?.message || 'RPC error'}`, 'warn');
      }
      this.renderEmptyVsBoard();
    } finally {
      this._refreshInFlight = false;
    }
  }

  async selectRelease(releaseId, preferredKey = null) {
    if (!releaseId) return;
    const switchedRelease = this.activeReleaseId !== releaseId;
    this.activeReleaseId = releaseId;
    await kvSet('activeReleaseId', releaseId);
    this.renderSidebarList();

    try {
      const res = await this.fetchJson(`/api/releases/${encodeURIComponent(releaseId)}`);
      this.els.releasesOfflineBanner.classList.add('hidden');
      if (res.scheduler) this.scheduler = res.scheduler;
      if (res.snapshot) {
        await saveCachedSnapshot(res.snapshot);
        this._applySnapshot(res.snapshot, {
          preserveSelection: !switchedRelease,
          preferredKey,
        });
      }
      if (switchedRelease) {
        this.connectSse();
      }
    } catch (err) {
      const isConnErr = this._isConnectionError(err);
      const cached = await getCachedSnapshot(releaseId);
      if (cached) {
        if (isConnErr) {
          this.els.releasesOfflineBanner.classList.remove('hidden');
        } else {
          showToast(`Refresh delayed (${err?.message || 'worker busy'}) — showing latest snapshot`, 'warn');
        }
        this._applySnapshot(cached, { preserveSelection: !switchedRelease, preferredKey });
      } else {
        if (isConnErr) this.els.releasesOfflineBanner.classList.remove('hidden');
        showToast(`Could not load release ${releaseId}: ${err.message}`, 'danger');
      }
    }
  }

  _upsertSidebarSummaryFromSnapshot(snap) {
    const entry = {
      release_id: snap.release_id,
      ccd: snap.ccd,
      owner_email: snap.owner_email,
      lifecycle_status: snap.lifecycle_status,
      halted: snap.halted,
      percent: snap.percent,
      done: snap.done,
      total: snap.total,
      updated_at: snap.updated_at,
    };
    const idx = this.releases.findIndex((r) => r.release_id === snap.release_id);
    if (idx === -1) this.releases.unshift(entry);
    else this.releases[idx] = { ...this.releases[idx], ...entry };
    this.renderSidebarList();
  }

  _ensureExpandedSet(snap) {
    const rid = snap.release_id;
    if (!this.expandedPhasesByRelease.has(rid)) {
      const initial = new Set();
      if (!snap.entry_gate?.signed) {
        initial.add('readiness');
      }
      for (const p of snap.phases || []) {
        const hasAttention = (p.steps || []).some((s) => s.status === 'blocked' || s.status === 'gate');
        if (p.visual_state === 'current' || p.visual_state === 'blocked' || hasAttention) {
          initial.add(p.id);
        }
      }
      this.expandedPhasesByRelease.set(rid, initial);
    }
    return this.expandedPhasesByRelease.get(rid);
  }

  _isValidKeyInSnapshot(snap, key) {
    if (!key) return false;
    if (key === 'readiness') return true;
    if (key.startsWith('readiness.')) {
      const id = key.slice('readiness.'.length);
      return Boolean(snap.entry_gate?.items?.some((it) => it.id === id));
    }
    for (const p of snap.phases || []) {
      for (const s of p.steps || []) {
        if ((s.key || `${p.id}.${s.id}`) === key) return true;
      }
    }
    return false;
  }

  _applySnapshot(snap, { preserveSelection = true, preferredKey = null } = {}) {
    const releaseChanged = snap.release_id && snap.release_id !== this._healthAuditFetchedFor;
    this.snapshot = snap;
    if (snap.active_profile) this.activeProfile = snap.active_profile;
    this._upsertSidebarSummaryFromSnapshot(snap);
    if (releaseChanged) {
      this._healthAuditFetchedFor = snap.release_id;
      this.healthAudit = null;
      this._fetchHealthAudit(snap.release_id, { includeAi: false }).catch(() => {});
    }

    const expanded = this._ensureExpandedSet(snap);

    if (preferredKey && this._isValidKeyInSnapshot(snap, preferredKey)) {
      this.selectedKey = preferredKey;
    } else if (!preserveSelection || !this._isValidKeyInSnapshot(snap, this.selectedKey)) {
      this.selectedKey = snap.focus_key || 'readiness';
    }

    // Ensure phase containing selectedKey is expanded when explicitly navigated
    if (preferredKey) {
      if (preferredKey.startsWith('readiness')) expanded.add('readiness');
      else {
        const phaseId = preferredKey.split('.')[0];
        if (phaseId) expanded.add(phaseId);
      }
    }

    this.renderEmptyVsBoard();
    this.renderHeader();
    this.renderTopCards();
    this.renderBoard();
    this.renderInspector();
    this.renderDrainJournal();
    if (this.activeSubTab === 'rc_report') {
      this.renderRcReportTab();
    }
  }

  setSubTab(tab) {
    if (tab === 'journal' || tab === 'activity') this.activeSubTab = 'activity';
    else if (tab === 'comms') this.activeSubTab = 'comms';
    else if (tab === 'rc_report') this.activeSubTab = 'rc_report';
    else this.activeSubTab = 'board';
    this.renderEmptyVsBoard();
    this.renderHeader();
    if (this.activeSubTab === 'rc_report') {
      this.renderRcReportTab();
    } else if (this.activeSubTab === 'comms') {
      this.renderCommunications();
    } else if (this.activeSubTab === 'activity') {
      this.renderActivityLog();
    }
  }

  renderEmptyVsBoard() {
    const hasRelease = Boolean(this.snapshot);
    const isBoard = hasRelease && this.activeSubTab === 'board';
    const isRcReport = hasRelease && this.activeSubTab === 'rc_report';
    const isComms = hasRelease && this.activeSubTab === 'comms';
    const isActivity = hasRelease && this.activeSubTab === 'activity';

    this.els.releasesEmptyState.classList.toggle('hidden', hasRelease);
    this.els.topCardsStrip.classList.toggle('hidden', !isBoard);
    this.els.releaseSubTabs?.classList.toggle('hidden', !hasRelease);
    this.els.releaseSplitWorkspace.classList.toggle('hidden', !isBoard);
    this.els.rcReportPane?.classList.toggle('hidden', !isRcReport);
    this.els.commsPane?.classList.toggle('hidden', !isComms);
    this.els.drainJournalPane?.classList.toggle('hidden', !isActivity);

    const tabs = [
      [this.els.subTabBoardBtn, isBoard],
      [this.els.subTabRcReportBtn, isRcReport],
      [this.els.subTabCommsBtn, isComms],
      [this.els.subTabJournalBtn, isActivity],
    ];
    for (const [btn, active] of tabs) {
      if (!btn) continue;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-selected', String(active));
    }
    if (this.els.rcReportCountBadge) {
      const reports = Array.isArray(this.snapshot?.rc_reports) ? this.snapshot.rc_reports : [];
      const latest = reports[0];
      this.els.rcReportCountBadge.textContent = latest?.rc != null ? `RC${latest.rc}` : String(reports.length);
    }
    if (this.els.commsCountBadge) {
      const sentCount = this.snapshot?.drain_journal?.recent_deliveries?.length || 0;
      this.els.commsCountBadge.textContent = String(sentCount);
    }
    if (this.els.journalRunCountBadge) {
      const count = this.snapshot?.drain_journal?.runs?.length || 0;
      this.els.journalRunCountBadge.textContent = String(count);
    }
  }

  /* ---------------- Sidebar Releases List ---------------- */

  renderSidebarList() {
    this.els.releaseCountBadge.textContent = String(this.releases.length);
    if (this.releases.length === 0) {
      this.els.releaseList.innerHTML = `
        <div class="toolbar-hint" style="padding:12px">
          No releases in <code>.release-runs/</code> yet. Click <strong>+ Release</strong> to initialize one.
        </div>
      `;
      return;
    }

    this.els.releaseList.innerHTML = this.releases
      .map((rel) => {
        const isSelected = rel.release_id === this.activeReleaseId;
        const snapForRel = isSelected && this.snapshot ? this.snapshot : null;
        const pct = Number(snapForRel?.percent ?? rel.percent ?? 0);
        const done = snapForRel?.done ?? rel.done ?? 0;
        const total = snapForRel?.total ?? rel.total ?? 0;
        const ownerAlias = String(rel.owner_email || snapForRel?.owner_email || 'unassigned').split('@')[0];

        let badgeCls = 'sched';
        let badgeTxt = rel.lifecycle_status || 'Scheduled';

        if (snapForRel?.halted || rel.lifecycle_status === 'halted') {
          badgeCls = 'blocked';
          badgeTxt = 'Halted';
        } else if (pct >= 100 || rel.lifecycle_status === 'completed' || rel.lifecycle_status === 'complete') {
          badgeCls = 'ready';
          badgeTxt = 'Complete';
        } else if (snapForRel) {
          const blockedCnt = (snapForRel.phases || []).reduce(
            (acc, p) => acc + (p.steps || []).filter((s) => s.status === 'blocked').length,
            0
          );
          const gateCnt = (snapForRel.phases || []).reduce(
            (acc, p) => acc + (p.steps || []).filter((s) => s.status === 'gate').length,
            0
          );
          if (!snapForRel.entry_gate?.signed) {
            badgeCls = snapForRel.entry_gate?.blocked ? 'blocked' : 'gate';
            badgeTxt = 'Entry Gate';
          } else if (blockedCnt > 0) {
            badgeCls = 'blocked';
            badgeTxt = `${blockedCnt} Blocked`;
          } else if (gateCnt > 0) {
            badgeCls = 'gate';
            badgeTxt = `${gateCnt} Gate Ready`;
          } else {
            badgeCls = 'ready';
            badgeTxt = `${done}/${total}`;
          }
        }

        return `
          <div class="release-card ${isSelected ? 'selected' : ''}" data-select-release="${escapeHtml(rel.release_id)}">
            <div class="release-card-top">
              <span>${escapeHtml(rel.release_id)}</span>
              <span class="badge ${badgeCls}">${escapeHtml(badgeTxt)}</span>
            </div>
            <div class="release-card-meta">
              CCD ${escapeHtml(rel.ccd || 'TBD')} · Owner: ${escapeHtml(ownerAlias)} (${done}/${total})
            </div>
            <div class="mini-bar">
              <span class="${pct >= 100 ? 'complete' : ''}" style="width:${Math.max(0, Math.min(100, pct))}%"></span>
            </div>
          </div>
        `;
      })
      .join('');
  }

  /* ---------------- Header & Top 6 Strip ---------------- */

  renderAlertsPill() {
    const perm = typeof window.Notification !== 'undefined' ? Notification.permission : 'unsupported';
    let label = '🔕 Alerts: Off';
    let active = false;
    if (perm === 'denied') {
      label = '🔕 Alerts: Blocked';
    } else if (this.alertsEnabled && perm === 'granted') {
      label = '🔔 Browser Alerts: On';
      active = true;
    } else if (this.alertsEnabled && perm === 'default') {
      label = '🔔 Enable Browser Alerts';
    }
    this.els.browserAlertsBtn.textContent = label;
    this.els.browserAlertsBtn.classList.toggle('active-pill', active);
  }

  renderHeader() {
    const snap = this.snapshot;
    this.els.releaseHeaderId.textContent = snap ? snap.release_id : 'Releases';
    if (snap) {
      const rcNum = snap.top_cards?.orchestrator_pipeline?.rc_iteration ?? snap.top_cards?.mrwp?.rc_iteration;
      const rcPart = rcNum != null ? ` · RC${rcNum}` : '';
      const haltedSuffix = snap.halted ? ` · ⏸ HALTED (${snap.halt_reason || 'Paused'})` : '';
      this.els.releaseCcdLabel.textContent = `CCD ${snap.ccd || 'TBD'}${rcPart} · ${snap.done}/${snap.total} (${snap.percent}%)${haltedSuffix}`;
    } else {
      this.els.releaseCcdLabel.textContent = 'No active release selected';
    }

    const isProd = String(this.activeProfile || 'test').toLowerCase() === 'prod';
    this.els.profileBadgeBtn.className = `badge ${isProd ? 'prod' : 'test'}`;
    this.els.profileBadgeBtn.textContent = isProd
      ? '🟢 PROD PROFILE (Live Team Channels & DLs)'
      : '🧪 TEST PROFILE (Owner Emails + PWA Alerts Only)';

    const sched = this.scheduler || {};
    if (sched.enabled) {
      this.els.schedulerToggleBtn.textContent = `⏱ Auto-Drain: ${sched.window || '07:00-19:00/2h'} (Next ${
        sched.nextSlot || '07:00'
      })`;
      this.els.schedulerToggleBtn.classList.add('active-pill');
    } else {
      this.els.schedulerToggleBtn.textContent = `⏸ Auto-Drain: Off (${sched.window || '07:00-19:00/2h'})`;
      this.els.schedulerToggleBtn.classList.remove('active-pill');
    }

    const tab = this.activeSubTab || 'board';
    const isBoardTab = tab === 'board';
    const isRcReportTab = tab === 'rc_report';
    const isCommsTab = tab === 'comms';
    const isActivityTab = tab === 'activity';

    if (this.els.openAiDrawerBtn) {
      this.els.openAiDrawerBtn.classList.toggle('hidden', !snap || !isBoardTab);
      if (!isBoardTab && this.aiDrawerOpen) this.closeAiDrawer();
    }
    if (this.els.commsFocusComposerBtn) {
      this.els.commsFocusComposerBtn.classList.toggle('hidden', !snap || !isCommsTab);
      this.els.commsFocusComposerBtn.disabled = !snap || this.actionBusy;
    }

    this.els.drainReadyBtn.classList.toggle('hidden', !snap || isCommsTab || isRcReportTab);
    this.els.drainReadyBtn.textContent = isActivityTab ? '▶ Run Drain Now' : '▶ Drain Ready Steps';
    this.els.drainReadyBtn.disabled = !snap || this.actionBusy || snap.halted;
    if (this.els.forceReverifyBtn) {
      const showForceReverify = Boolean(
        snap &&
          isBoardTab &&
          !snap.entry_gate?.signed &&
          snap.lifecycle_status !== 'completed' &&
          snap.lifecycle_status !== 'complete' &&
          snap.lifecycle_status !== 'cancelled'
      );
      this.els.forceReverifyBtn.classList.toggle('hidden', !showForceReverify);
      this.els.forceReverifyBtn.disabled = !showForceReverify || this.actionBusy || Boolean(snap?.halted);
    }
    this.els.haltResumeBtn.disabled = !snap || this.actionBusy;
    if (this.els.changeCcdBtn) {
      const now = new Date();
      const todayIso = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(
        now.getDate()
      ).padStart(2, '0')}`;
      const ccdItem = (snap?.entry_gate?.items || []).find((i) => i.id === 'ccd_confirmed');
      const canEditCcd = Boolean(
        snap &&
          isBoardTab &&
          snap.lifecycle_status !== 'completed' &&
          snap.lifecycle_status !== 'complete' &&
          snap.lifecycle_status !== 'cancelled' &&
          (!snap.ccd || todayIso <= snap.ccd || snap.ccd_conflict || (ccdItem && !ccdItem.satisfied))
      );
      this.els.changeCcdBtn.classList.toggle('hidden', !canEditCcd);
      this.els.changeCcdBtn.disabled = !canEditCcd || this.actionBusy;
    }
    if (snap?.halted) {
      this.els.haltResumeBtn.className = 'btn btn-success';
      this.els.haltResumeBtn.textContent = '▶ Resume';
    } else {
      this.els.haltResumeBtn.className = 'btn btn-danger';
      this.els.haltResumeBtn.textContent = '⏸ Halt';
    }
  }

  renderTopCards() {
    const tc = this.snapshot?.top_cards;
    if (!tc) {
      this.els.topCardsStrip.innerHTML = '';
      return;
    }

    const c1 = tc.orchestrator_pipeline || {};
    const c2 = tc.mrwp || {};
    const c3 = tc.auth_build_ecs || {};
    const c4 = tc.auth_ui_testing || {};
    const c5 = tc.sdk_versions || { items: [] };
    const c6 = tc.play_rollout || { rings: [] };

    const renderPrimaryLink = (primary, url) => {
      const txt = escapeHtml(primary || '—');
      if (url) {
        return `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${txt} ↗</a>`;
      }
      return txt;
    };

    const renderLaneChip = (lane) => {
      if (!lane) return '';
      const cls = `mini-chip ${chipToneClass(lane.tone)}`.trim();
      const label = escapeHtml(lane.label || '');
      if (lane.url) {
        return `<a class="${cls}" href="${escapeHtml(lane.url)}" target="_blank" rel="noopener noreferrer">${label}</a>`;
      }
      return `<span class="${cls}">${label}</span>`;
    };

    this.els.topCardsStrip.innerHTML = `
      <!-- 1. Release Orchestrator -->
      <div class="artifact-tile">
        <div class="artifact-label">
          <span>1. Release Orchestrator</span>
          <span class="mini-chip ${chipToneClass(c1.chip?.tone)}">${escapeHtml(c1.chip?.text || 'Pending')}</span>
        </div>
        <div class="artifact-val">${renderPrimaryLink(c1.primary, c1.url)}</div>
        <div class="artifact-sub">
          <span>${escapeHtml(c1.sub || '')}</span>
          ${c1.rc_iteration ? `<span class="mini-chip ver">RC${escapeHtml(String(c1.rc_iteration))}</span>` : ''}
        </div>
      </div>

      <!-- 2. MRWP (Local & ECS) -->
      <div class="artifact-tile">
        <div class="artifact-label">
          <span>2. MRWP (Local &amp; ECS)</span>
          ${c2.rc_iteration ? `<span class="mini-chip active">RC${escapeHtml(String(c2.rc_iteration))}</span>` : ''}
        </div>
        <div class="artifact-sub" style="margin-top:5px">
          ${renderLaneChip(c2.ecs)}
          ${renderLaneChip(c2.local)}
        </div>
      </div>

      <!-- 3. Auth Build (ECS) -->
      <div class="artifact-tile">
        <div class="artifact-label">
          <span>3. Auth Build (ECS)</span>
          <span class="mini-chip ${chipToneClass(c3.chip?.tone)}">${escapeHtml(c3.chip?.text || 'Pending')}</span>
        </div>
        <div class="artifact-val">${renderPrimaryLink(c3.primary, c3.url)}</div>
        <div class="artifact-sub"><span>${escapeHtml(c3.sub || '')}</span></div>
      </div>

      <!-- 4. Auth UI Testing -->
      <div class="artifact-tile">
        <div class="artifact-label">
          <span>4. Auth UI Testing</span>
          <span class="mini-chip ${chipToneClass(c4.chip?.tone)}">${escapeHtml(c4.chip?.text || 'Pending')}</span>
        </div>
        <div class="artifact-val">${renderPrimaryLink(c4.primary, c4.url)}</div>
        <div class="artifact-sub" style="margin-top:4px;gap:4px">
          ${
            Array.isArray(c4.suites) && c4.suites.length > 0
              ? c4.suites
                  .map((s) => `<span class="mini-chip ${chipToneClass(s.tone)}">${escapeHtml(s.label)}</span>`)
                  .join('')
              : `<span>${escapeHtml(c4.sub || '')}</span>`
          }
        </div>
      </div>

      <!-- 5. SDK & App Versions -->
      <div class="artifact-tile">
        <div class="artifact-label"><span>5. SDK &amp; App Versions</span></div>
        <div class="artifact-sub" style="margin-top:4px;gap:4px">
          ${(c5.items || [])
            .map((it) => `<span class="mini-chip ver">${escapeHtml(it.name)} ${escapeHtml(it.version || '—')}</span>`)
            .join('')}
        </div>
      </div>

      <!-- 6. Play Store Rollout -->
      <div class="artifact-tile">
        <div class="artifact-label">
          <span>6. Play Store Rollout</span>
          <span class="mini-chip ${chipToneClass(c6.chip?.tone)}">${escapeHtml(c6.chip?.text || 'Pre-Rollout')}</span>
        </div>
        <div class="ring-dots">
          ${(c6.rings || [])
            .map((r) => `<span class="ring-pill ${escapeHtml(r.state || 'pending')}">${escapeHtml(r.label)}</span>`)
            .join('')}
        </div>
      </div>
    `;
  }

  /* ---------------- Left Board (Legend + Octagon Entry Gate + Phases P0–P7) ---------------- */

  renderBoard() {
    const snap = this.snapshot;
    if (!snap) {
      this.els.boardPane.innerHTML = '';
      return;
    }

    const prevScrollTop = this.els.boardPane.scrollTop;
    const expanded = this._ensureExpandedSet(snap);
    const gate = snap.entry_gate || { signed: false, active: true, items: [], summary: '' };
    const gateOpen = expanded.has('readiness');
    const gateWrapCls = gate.blocked ? 'gate-blocked' : gate.active ? 'gate-active' : '';
    const gateSwatchColor = gate.blocked
      ? 'var(--danger)'
      : gate.active
        ? 'var(--warning)'
        : 'var(--success)';

    const gateJumpCls = gate.blocked ? 'state-blocked' : gate.signed ? 'state-completed' : 'state-next';
    const jumpBarHtml = `
      <div class="board-nav-bar">
        <div class="board-jump-pills" role="navigation" aria-label="Jump to phase">
          <button type="button" class="jump-pill ${gateJumpCls}" data-jump-phase="readiness" title="Jump to Entry Gate">⬡ Gate</button>
          ${(snap.phases || [])
            .map((p) => {
              const cls = `state-${p.visual_state || 'upcoming'}`;
              const label = p.visual_state === 'completed' ? `✔ P${p.num}` : `P${p.num}`;
              return `<button type="button" class="jump-pill ${cls}" data-jump-phase="${escapeHtml(
                p.id
              )}" title="Jump to P${escapeHtml(String(p.num))} · ${escapeHtml(p.name)}">${escapeHtml(label)}</button>`;
            })
            .join('')}
        </div>
        <div class="board-nav-actions">
          <button type="button" class="btn-ghost btn-xs" data-board-expand="active" title="Show only active/blocked phase">Focus</button>
          <button type="button" class="btn-ghost btn-xs" data-board-expand="all" title="Expand all phases">Expand All</button>
          <button type="button" class="btn-ghost btn-xs" data-board-expand="none" title="Collapse all phases">Collapse All</button>
        </div>
      </div>
    `;

    const legendHtml = `
      <div class="phase-legend">
        <span class="legend-swatch"><span class="swatch-oct" style="background:${gateSwatchColor}"></span>Entry Gate (Octagon)</span>
        <span class="legend-swatch"><span class="swatch-dot" style="background:var(--success)"></span>Completed</span>
        <span class="legend-swatch"><span class="swatch-dot" style="background:var(--danger)"></span>Blocked</span>
        <span class="legend-swatch"><span class="swatch-dot" style="background:var(--accent)"></span>Current</span>
        <span class="legend-swatch"><span class="swatch-dot" style="background:var(--warning)"></span>Next</span>
        <span class="legend-swatch"><span class="swatch-dot" style="background:#475569"></span>Upcoming</span>
      </div>
    `;

    const octagonHtml = `
      <div class="octagon-gate-wrap ${gateWrapCls}" data-phase-anchor="readiness">
        <div class="octagon-gate-inner">
          <div class="phase-head" data-toggle-entry-gate="1" title="Click to expand/collapse all ${
            (gate.items || []).length
          } readiness checks">
            <div class="phase-head-left">
              <span class="octagon-badge">⬡</span>
              <span>Entry Gate · Environment &amp; Access Readiness</span>
            </div>
            <div class="phase-head-right">
              <span class="phase-state-pill ${
                gate.blocked ? 'pill-next' : gate.active ? 'pill-next' : 'pill-completed'
              }">${gate.signed ? 'Signed Off' : gate.blocked ? 'Attention' : 'Gate Active'}</span>
              <span class="phase-count">${escapeHtml(gate.summary || `${gate.done || 0} / ${gate.total || 0}`)} ${
                gateOpen ? '▾' : '▸'
              }</span>
            </div>
          </div>
          ${
            gateOpen && (gate.items || []).length > 0
              ? `<div class="step-list">
                  ${(gate.items || [])
                    .map((it) => {
                      const key = `readiness.${it.id}`;
                      const selected = this.selectedKey === key ? 'selected' : '';
                      const sub = it.message || (it.verify === 'attest' ? 'Owner attestation required' : 'Automated environment check');
                      return `
                        <div class="step-row ${selected}" data-select-step="${escapeHtml(key)}">
                          <div class="step-icon">${statusIconHtml(it.status)}</div>
                          <div>
                            <div class="step-title">${escapeHtml(it.name)}</div>
                            <div class="step-sub">${escapeHtml(sub)}</div>
                          </div>
                          <div class="step-id-tag">${escapeHtml(it.id)}</div>
                        </div>
                      `;
                    })
                    .join('')}
                </div>`
              : ''
          }
        </div>
      </div>
    `;

    const phasesHtml = (snap.phases || [])
      .map((p) => {
        const vMeta = phaseVisualPill(p.visual_state);
        const isOpen = expanded.has(p.id);
        const numDisplay = p.visual_state === 'completed' ? '✔' : `P${p.num}`;
        const blockedCount = (p.steps || []).filter((s) => s.status === 'blocked').length;
        const gateCount = (p.steps || []).filter((s) => s.status === 'gate').length;
        const queuedCount = (p.steps || []).filter((s) => s.status === 'ready').length;
        const extraCounts = [];
        if (blockedCount > 0) extraCounts.push(`${blockedCount} blocked`);
        if (queuedCount > 0) extraCounts.push(`${queuedCount} queued for drain`);
        if (gateCount > 0) extraCounts.push(`${gateCount} awaiting action`);
        const countSummary = [`${p.done} / ${p.total}`, ...extraCounts].join(' · ');

        return `
          <div class="phase-block ${vMeta.cls}" data-phase-anchor="${escapeHtml(p.id)}">
            <div class="phase-head" data-toggle-phase="${escapeHtml(p.id)}">
              <div class="phase-head-left">
                <span class="phase-num">${escapeHtml(numDisplay)}</span>
                <span>P${escapeHtml(String(p.num))} · ${escapeHtml(p.name)}</span>
              </div>
              <div class="phase-head-right">
                <span class="phase-state-pill ${vMeta.pillCls}">${escapeHtml(vMeta.text)}</span>
                <span class="phase-count">${escapeHtml(countSummary)} ${isOpen ? '▾' : '▸'}</span>
              </div>
            </div>
            ${
              isOpen
                ? `<div class="step-list">
                    ${(p.steps || [])
                      .map((st) => {
                        const key = st.key || `${p.id}.${st.id}`;
                        const selected = this.selectedKey === key ? 'selected' : '';
                        const sub = this._stepBoardSubtitle(p, st);
                        const typeShort = st.step_type_short || st.kind || '';
                        const rcReports = Array.isArray(snap.rc_reports) ? snap.rc_reports : [];
                        const latestRcRep = rcReports[0] || null;
                        const rowRcBtnHtml =
                          p.id === 'build_verify' &&
                          ['rc_report_generate', 'rc_report_gate'].includes(st.id) &&
                          latestRcRep?.url
                            ? `<button type="button" class="mini-chip active journal-chip-btn" data-open-rc-report="${escapeHtml(
                                latestRcRep.url
                              )}" data-report-title="${escapeHtml(
                                latestRcRep.label || 'RC Verification Report'
                              )}" title="Open RC Verification Report">📄 View RC${escapeHtml(
                                String(latestRcRep.rc ?? '')
                              )} Report</button>`
                            : '';
                        const isRunningNow = this.runningStepKey === key;
                        const rowIcon = isRunningNow
                          ? '<span class="btn-spinner" aria-label="Re-running step"></span>'
                          : statusIconHtml(st.status);
                        return `
                          <div class="step-row ${selected}" data-select-step="${escapeHtml(key)}">
                            <div class="step-icon">${rowIcon}</div>
                            <div>
                              <div class="step-title">${escapeHtml(st.name)}</div>
                              <div class="step-sub">${escapeHtml(sub)}</div>
                            </div>
                            <div class="step-id-tag">
                              ${rowRcBtnHtml}
                              ${typeShort ? `<span class="step-type-chip">${escapeHtml(typeShort)}</span>` : ''}
                              <span>${escapeHtml(st.id)}</span>
                            </div>
                          </div>
                        `;
                      })
                      .join('')}
                  </div>`
                : ''
            }
          </div>
        `;
      })
      .join('');

    const auditHtml = this._renderHealthAuditHtml();
    this.els.boardPane.innerHTML = auditHtml + jumpBarHtml + legendHtml + octagonHtml + phasesHtml;
    this.els.boardPane.scrollTop = prevScrollTop;
  }

  async _fetchHealthAudit(releaseId, { includeAi = false } = {}) {
    if (!releaseId) return;
    this.healthAuditLoading = includeAi;
    if (includeAi) {
      this.setOutputConsoleOpen(true);
      this.renderBoard();
    }
    try {
      const url = `/api/releases/${encodeURIComponent(releaseId)}/audit`;
      const data = includeAi
        ? await this.fetchJson(url, { method: 'POST', body: JSON.stringify({}) })
        : await this.fetchJson(url);
      if (this.activeReleaseId === releaseId) {
        this.healthAudit = data?.audit || null;
        if (includeAi && data?.audit) {
          const crit = data.audit.counts?.critical || 0;
          const warn = data.audit.counts?.warning || 0;
          if (crit > 0) {
            showToast(`🩺 Copilot AI Audit flagged ${crit} critical issue(s)`, 'danger', 8000);
          } else if (warn > 0) {
            showToast(`🩺 Copilot AI Audit flagged ${warn} warning(s)`, 'warn', 8000);
          } else {
            showToast('🩺 Copilot AI Audit: Release looks healthy', 'ok', 4500);
          }
        }
      }
    } catch (err) {
      if (includeAi) {
        showToast(`Copilot AI Audit failed: ${err.message}`, 'danger', 10000);
      }
    } finally {
      this.healthAuditLoading = false;
      this.renderBoard();
    }
  }

  _extractConsoleActions(rawText = '') {
    const allowed = new Set([
      'rerun_step',
      'retry_step',
      'queue_auth_ui_tests',
      'drain',
      'restart_worker',
      'open_url',
    ]);
    const actions = [];
    const cleanText = String(rawText || '').replace(
      /```console-action\s*([\s\S]*?)```/gi,
      (_full, inner) => {
        try {
          const parsed = JSON.parse(String(inner || '').trim());
          if (parsed && typeof parsed === 'object' && allowed.has(String(parsed.type || '').trim())) {
            actions.push(parsed);
            return '';
          }
        } catch {}
        return _full;
      }
    );
    return { cleanText: cleanText.trim(), actions };
  }

  async _runUnblockAction(action, { busyKey = null } = {}) {
    const rid = this.activeReleaseId;
    if (!rid || !action) return;
    if (action.type === 'open_url' && action.url) {
      window.open(action.url, '_blank', 'noopener,noreferrer');
      return;
    }
    this.setOutputConsoleOpen(true);
    this.unblockBusyId = busyKey;
    this.renderBoard();
    this._renderCopilotThread();
    try {
      const res = await this.fetchJson(`/api/releases/${encodeURIComponent(rid)}/unblock`, {
        method: 'POST',
        body: JSON.stringify({ action }),
      });
      if (res?.ok === false) {
        const errMsg = res.error || res?.result?.summary || 'Remediation step reported an error';
        showToast(`❌ Action failed: ${errMsg}`, 'danger', 12000);
      } else {
        const blockedSteps = (res?.snapshot?.phases || [])
          .flatMap((p) => (p.steps || []).map((s) => ({ phase: p.id, ...s })))
          .filter((s) => s.status === 'blocked');
        if (blockedSteps.length > 0) {
          const first = blockedSteps[0];
          showToast(
            `⚠️ ${action.label || action.type} finished, but ${first.phase}.${first.id} is blocked: ${String(first.note || '').slice(0, 140)}`,
            'danger',
            12000
          );
        } else {
          const extra = Array.isArray(res?.notes) && res.notes.length ? ` (${res.notes.join(' ')})` : '';
          showToast(`✅ Completed: ${action.label || action.type}${extra}`, 'ok', 6000);
        }
      }
      this.healthAudit = res?.audit || null;
      if (res?.snapshot) {
        this._applySnapshot(res.snapshot, { preserveSelection: true });
      } else {
        await this.refreshActive({ silent: true });
      }
    } catch (err) {
      showToast(`Unblock failed: ${err.message}`, 'danger', 12000);
    } finally {
      this.unblockBusyId = null;
      this.renderBoard();
      this._renderCopilotThread();
    }
  }

  async _executeAuditUnblock(findingId) {
    if (findingId === '__ai_action__') {
      const aiAct = this.healthAudit?.ai_action;
      if (aiAct) await this._runUnblockAction(aiAct, { busyKey: '__ai_action__' });
      return;
    }
    const finding = (this.healthAudit?.findings || []).find((f) => f.id === findingId);
    const action = finding?.unblock_action;
    if (!action) return;
    await this._runUnblockAction(action, { busyKey: findingId });
  }

  _renderHealthAuditHtml() {
    const audit = this.healthAudit;
    const busy = this.healthAuditLoading;
    const findings = Array.isArray(audit?.findings) ? audit.findings : [];
    const crit = audit?.counts?.critical || 0;
    const warn = audit?.counts?.warning || 0;
    const toneClass = !audit
      ? ''
      : crit > 0
      ? 'audit-critical'
      : warn > 0
      ? 'audit-warn'
      : 'audit-healthy';
    const statusLabel = busy
      ? 'Running Copilot AI Health Audit…'
      : !audit
      ? 'Copilot AI Health Auditor'
      : audit.summary || (audit.healthy ? 'Release looks healthy' : `${crit + warn} issue(s) flagged`);
    const metaText = audit?.audited_at
      ? `Checked ${formatDateTime(audit.audited_at)} · Copilot AI`
      : 'Click Run AI Audit (or runs automatically after scheduled Auto-Drain)';

    const findingsHtml = findings
      .map((f) => {
        const act = f.unblock_action;
        const isUnblocking = this.unblockBusyId === f.id;
        const sevClass =
          f.severity === 'critical' ? 'sev-critical' : f.severity === 'warning' ? 'sev-warn' : 'sev-info';
        const stepTag = f.phase && f.step ? `<span class="audit-step-tag">${escapeHtml(f.phase)}.${escapeHtml(f.step)}</span>` : '';
        const actionHtml = act
          ? `<div class="audit-action-row">
               ${act.description ? `<div class="audit-what"><strong>What this does:</strong> ${escapeHtml(act.description)}</div>` : ''}
               <button type="button" class="btn btn-sm ${f.severity === 'critical' ? 'btn-primary' : 'btn-secondary'} audit-unblock-btn"
                       data-audit-unblock="${escapeHtml(f.id)}" ${isUnblocking ? 'disabled' : ''}>
                 ${isUnblocking ? '<span class="btn-spinner"></span> Running…' : `⚡ ${escapeHtml(act.label || 'Apply Fix')}`}
               </button>
             </div>`
          : '';
        return `
          <div class="audit-finding ${sevClass}">
            <div class="audit-finding-head">
              <span class="audit-sev-pill ${sevClass}">${escapeHtml(String(f.severity || 'info').toUpperCase())}</span>
              <span class="audit-src-pill">✨ Copilot AI</span>
              ${stepTag}
              <strong class="audit-finding-title">${escapeHtml(f.title)}</strong>
            </div>
            <div class="audit-finding-detail">${escapeHtml(f.detail)}</div>
            ${actionHtml}
          </div>
        `;
      })
      .join('');

    const aiAssessmentHtml = busy
      ? `<div class="audit-ai-box loading">
           <span class="btn-spinner"></span>
           <span><strong>Copilot AI Auditor</strong> is inspecting release state, step knowledge, metrics, and recent drain logs…</span>
         </div>`
      : audit?.ai_error
      ? `<div class="audit-ai-box warn">
           <div><strong>⚠️ Copilot AI Audit unavailable:</strong> ${escapeHtml(audit.ai_error)}</div>
         </div>`
      : audit?.ai_used && audit?.ai_summary
      ? `<div class="audit-ai-box">
           <div class="audit-ai-head">
             <span class="audit-src-pill">✨ Copilot AI Assessment</span>
             ${audit.audited_at ? `<span class="health-audit-meta">${escapeHtml(formatDateTime(audit.audited_at))}</span>` : ''}
           </div>
           <div class="audit-ai-text">${escapeHtml(audit.ai_summary)}</div>
           ${
             audit.ai_action
               ? `<div class="audit-action-row">
                    ${audit.ai_action.description ? `<div class="audit-what"><strong>What this does:</strong> ${escapeHtml(audit.ai_action.description)}</div>` : ''}
                    <button type="button" class="btn btn-sm btn-primary audit-unblock-btn"
                            data-audit-unblock="__ai_action__" ${this.unblockBusyId === '__ai_action__' ? 'disabled' : ''}>
                      ${this.unblockBusyId === '__ai_action__' ? '<span class="btn-spinner"></span> Running…' : `⚡ ${escapeHtml(audit.ai_action.label || 'Apply Fix')}`}
                    </button>
                  </div>`
               : ''
           }
         </div>`
      : '';

    return `
      <div class="health-audit-panel ${toneClass}">
        <div class="health-audit-bar">
          <div class="health-audit-left">
            <span class="health-audit-icon">🩺</span>
            <span class="health-audit-summary">${escapeHtml(statusLabel)}</span>
            ${metaText ? `<span class="health-audit-meta">${escapeHtml(metaText)}</span>` : ''}
          </div>
          <div class="health-audit-actions">
            <button type="button" class="btn btn-xs btn-secondary" data-audit-run="ai" ${busy ? 'disabled' : ''}>
              ${busy ? '<span class="btn-spinner"></span> Auditing…' : '✨ Run AI Audit'}
            </button>
          </div>
        </div>
        ${aiAssessmentHtml}
        ${findings.length ? `<div class="health-audit-list">${findingsHtml}</div>` : ''}
      </div>
    `;
  }

  renderDrainJournal() {
    const pane = this.els.drainJournalPane;
    if (!pane) return;
    const snap = this.snapshot;
    const j = snap?.drain_journal;
    if (!snap || !j) {
      pane.innerHTML = '';
      return;
    }

    const profile = String(j.profile || snap.active_profile || 'test').toLowerCase();
    const isTestProfile = profile === 'test';
    const nextNotif = j.next_notification || {};
    const owner = j.owner_cta || {};
    const partner = j.partner_status || {};
    const upcomingSteps = Array.isArray(j.upcoming_step_notifications) ? j.upcoming_step_notifications : [];
    const completedSteps = Array.isArray(j.completed_steps) ? j.completed_steps : [];
    const deliveries = Array.isArray(j.recent_deliveries) ? j.recent_deliveries : [];
    const runs = Array.isArray(j.runs) ? j.runs : [];
    const nextSlotLabel = this.scheduler?.nextSlot || formatNextTickShort(this.scheduler?.nextRunAt) || '';

    const fmtTimestamp = (iso) => {
      if (!iso) return '—';
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return String(iso).replace('T', ' ').slice(0, 19);
      return d.toLocaleString([], { month: 'short', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' });
    };

    const fmtRecipients = (list) =>
      Array.isArray(list) && list.length
        ? list.map((addr) => `<code>${escapeHtml(addr)}</code>`).join(', ')
        : '<span style="color:var(--text-muted)">Not configured</span>';

    const ownerTone =
      owner.status === 'active_hold' ? 'warn' : owner.status === 'paused' ? 'danger' : 'ok';
    const ownerPillText =
      owner.status === 'active_hold'
        ? 'Active Hold — Will Notify Owner'
        : owner.status === 'paused'
          ? 'Paused'
          : 'Standby (No Active Holds)';

    const partnerTone =
      partner.status === 'active'
        ? 'active'
        : partner.status === 'completed'
          ? 'ok'
          : partner.status === 'paused'
            ? 'danger'
            : '';
    const partnerPillText =
      partner.status === 'active'
        ? 'Active (Phases 2–4 Heartbeat)'
        : partner.status === 'completed'
          ? 'Completed'
          : partner.status === 'paused'
            ? 'Paused'
            : 'Upcoming (Starts at Phase 2)';

    const upcomingRowsHtml = upcomingSteps.length
      ? `<table class="journal-table">
          <thead>
            <tr>
              <th>Step</th>
              <th>Purpose / Audience</th>
              <th>Channel</th>
              <th>Actual Recipient(s)</th>
              <th>When / Status</th>
            </tr>
          </thead>
          <tbody>
            ${upcomingSteps
              .map((s) => {
                const redir = s.redirected
                  ? `<div class="journal-sub">Prod target: ${escapeHtml((s.intended_to || []).join(', '))}</div>`
                  : '';
                const when = s.available_at
                  ? `${escapeHtml(s.status)} · ${escapeHtml(s.available_at)}`
                  : escapeHtml(s.status);
                return `
                  <tr>
                    <td>
                      <button type="button" class="journal-link-btn" data-jump-step="${escapeHtml(s.key)}">
                        P${escapeHtml(String(s.phase_num))} · ${escapeHtml(s.name)}
                      </button>
                      <div class="journal-sub"><code>${escapeHtml(s.key)}</code>${s.requires_approval ? ' · approval required' : ''}</div>
                    </td>
                    <td>${escapeHtml(s.audience || '')}</td>
                    <td><span class="mini-chip">${escapeHtml(s.channel || 'Email')}</span></td>
                    <td>${fmtRecipients(s.actual_to)}${redir}</td>
                    <td><span class="mini-chip">${when}</span></td>
                  </tr>
                `;
              })
              .join('')}
          </tbody>
        </table>`
      : '<div class="toolbar-hint">All workflow notification steps have already been completed.</div>';

    const completedStepsHtml = completedSteps.length
      ? `<table class="journal-table">
          <thead>
            <tr>
              <th>Completed At</th>
              <th>Step</th>
              <th>Type</th>
              <th>By</th>
              <th>Result / Note</th>
            </tr>
          </thead>
          <tbody>
            ${completedSteps
              .map((c) => {
                const actorLabel = formatStepActor(c.by, c.status);
                const actorCls = actorLabel === 'Release Console (automated)' ? 'ok' : 'aud-owner';
                return `
                  <tr>
                    <td class="mono-cell">${escapeHtml(fmtTimestamp(c.completed_at))}</td>
                    <td>
                      <button type="button" class="journal-link-btn" data-jump-step="${escapeHtml(c.key)}">
                        P${escapeHtml(String(c.phase_num))} · ${escapeHtml(c.name)}
                      </button>
                      <div class="journal-sub"><code>${escapeHtml(c.key)}</code></div>
                    </td>
                    <td><span class="mini-chip">${escapeHtml(c.step_type_short || 'Auto')}</span></td>
                    <td><span class="mini-chip ${actorCls}">${escapeHtml(actorLabel)}</span></td>
                    <td>${escapeHtml(String(c.note || '').slice(0, 180) || '—')}</td>
                  </tr>
                `;
              })
              .join('')}
          </tbody>
        </table>`
      : '<div class="toolbar-hint">No workflow steps have completed yet.</div>';

    const audienceBadge = (aud) => {
      if (aud === 'partner_email') return '<span class="mini-chip aud-partner">Partner</span>';
      if (aud === 'owner_alert') return '<span class="mini-chip aud-owner">Owner</span>';
      if (aud === 'calendar') return '<span class="mini-chip aud-calendar">Calendar</span>';
      return '<span class="mini-chip aud-team">Team</span>';
    };

    const audCounts = {
      all: deliveries.length,
      partner_email: deliveries.filter((d) => d.audience === 'partner_email').length,
      owner_alert: deliveries.filter((d) => d.audience === 'owner_alert').length,
      team_chat: deliveries.filter((d) => (d.audience || 'team_chat') === 'team_chat').length,
      calendar: deliveries.filter((d) => d.audience === 'calendar').length,
    };
    const activeAudFilter = audCounts[this.deliveryAudienceFilter] !== undefined ? this.deliveryAudienceFilter : 'all';
    const filteredDeliveries =
      activeAudFilter === 'all'
        ? deliveries
        : deliveries.filter((d) => (d.audience || 'team_chat') === activeAudFilter);

    const deliveryFilterBarHtml = deliveries.length
      ? `<div class="delivery-filter-bar" role="group" aria-label="Filter sent messages by audience">
          ${[
            { id: 'all', label: `All (${audCounts.all})`, cls: '' },
            { id: 'partner_email', label: `Partner (${audCounts.partner_email})`, cls: 'aud-partner' },
            { id: 'owner_alert', label: `Owner (${audCounts.owner_alert})`, cls: 'aud-owner' },
            { id: 'team_chat', label: `Team (${audCounts.team_chat})`, cls: 'aud-team' },
            ...(audCounts.calendar > 0
              ? [{ id: 'calendar', label: `Calendar (${audCounts.calendar})`, cls: 'aud-calendar' }]
              : []),
          ]
            .map(
              (f) => `<button type="button" class="delivery-filter-pill ${f.cls} ${
                activeAudFilter === f.id ? 'active' : ''
              }" data-delivery-filter="${escapeHtml(f.id)}">${escapeHtml(f.label)}</button>`
            )
            .join('')}
        </div>`
      : '';

    const deliveriesHtml = filteredDeliveries.length
      ? `<table class="journal-table">
          <thead>
            <tr>
              <th>Sent At</th>
              <th>Audience / Channel</th>
              <th>Status</th>
              <th>Notification / Subject</th>
              <th>Recipient(s)</th>
            </tr>
          </thead>
          <tbody>
            ${filteredDeliveries
              .map(
                (d) => `
                  <tr>
                    <td class="mono-cell">${escapeHtml(fmtTimestamp(d.at))}</td>
                    <td>${audienceBadge(d.audience)} <span class="mini-chip">${escapeHtml(d.channel || 'Email')}</span></td>
                    <td><span class="mini-chip ${d.status === 'sent' ? 'ok' : ''}">${escapeHtml(d.status)}</span></td>
                    <td>
                      ${
                        d.step_key
                          ? `<button type="button" class="journal-link-btn" data-jump-step="${escapeHtml(d.step_key)}">${escapeHtml(
                              d.subject || d.id
                            )}</button>`
                          : escapeHtml(d.subject || d.id)
                      }
                      ${d.note ? `<div class="journal-sub">${escapeHtml(d.note)}</div>` : ''}
                    </td>
                    <td>${fmtRecipients(d.to)}</td>
                  </tr>
                `
              )
              .join('')}
          </tbody>
        </table>`
      : `<div class="toolbar-hint">${
          deliveries.length ? 'No sent notifications match the selected audience filter.' : 'No notifications have been sent for this release yet.'
        }</div>`;

    const runsHtml = runs.length
      ? `<table class="journal-table">
          <thead>
            <tr>
              <th>Date &amp; Time (Local)</th>
              <th>2h Slot / Trigger</th>
              <th>Result</th>
              <th>Automated Steps Run</th>
              <th>Email Sent / Status</th>
            </tr>
          </thead>
          <tbody>
            ${runs
              .map((r) => {
                const stTone =
                  r.status === 'advanced'
                    ? 'ok'
                    : r.status === 'interrupted' || r.status === 'error'
                      ? 'danger'
                      : r.waiting_blocked > 0
                        ? 'warn'
                        : '';
                const dur = typeof r.duration_ms === 'number' ? ` · ${r.duration_ms}ms` : '';
                const prog =
                  r.entered_done != null && r.exited_done != null && r.phase_total != null
                    ? `${r.entered_done}→${r.exited_done}/${r.phase_total}`
                    : '—';
                const slotTime = r.expected_slot ? String(r.expected_slot).slice(11, 16) : '';
                const execChips = r.executed_steps?.length
                  ? `<div style="display:flex;gap:4px;flex-wrap:wrap;margin-top:4px">${r.executed_steps
                      .map((st) => {
                        const isObj = st && typeof st === 'object';
                        const label = isObj ? st.name || st.step || 'step' : String(st);
                        const stepKey = isObj ? st.step || '' : '';
                        const toStatus = isObj ? String(st.to_status || '').toLowerCase() : 'done';
                        const fromStatus = isObj ? String(st.from_status || '').toLowerCase() : '';
                        const note = isObj ? String(st.note || '') : '';
                        const isDone = toStatus === 'done' || toStatus === 'pass' || !toStatus;
                        const isBlocked = toStatus === 'blocked' || toStatus === 'fail';
                        const isInFlight = toStatus === 'in_flight' || toStatus === 'running';
                        const cls = isDone ? 'ok' : isBlocked ? 'danger' : isInFlight ? 'warn' : '';
                        const icon = isDone ? '✔' : isBlocked ? '⛔' : isInFlight ? '⏳' : '↻';
                        const transition = fromStatus && toStatus ? `${fromStatus} → ${toStatus}` : toStatus;
                        const tooltip = [stepKey, transition, note].filter(Boolean).join(' · ');
                        const titleAttr = tooltip ? ` title="${escapeHtml(tooltip)}"` : '';
                        const chipText = `${icon} ${escapeHtml(label)}${
                          !isDone && toStatus ? ` (${escapeHtml(toStatus)})` : ''
                        }`;
                        if (stepKey && stepKey.includes('.')) {
                          return `<button type="button" class="mini-chip ${cls} journal-chip-btn" data-jump-step="${escapeHtml(
                            stepKey
                          )}"${titleAttr}>${chipText}</button>`;
                        }
                        return `<span class="mini-chip ${cls}"${titleAttr}>${chipText}</span>`;
                      })
                      .join('')}</div>`
                  : '<div class="journal-sub">No new automated steps needed</div>';
                const emailParts = [];
                if (r.notification?.sent) {
                  emailParts.push(
                    `<div><span class="mini-chip ok">Owner Email Sent</span> ${escapeHtml(
                      r.notification.subject || r.notification.reason
                    )}</div>`
                  );
                } else if (r.notification?.due) {
                  emailParts.push(
                    `<div><span class="mini-chip warn">Owner Email Due</span> ${escapeHtml(
                      r.notification.reason
                    )}</div>`
                  );
                }
                if (r.partner_status?.sent) {
                  emailParts.push(
                    `<div><span class="mini-chip ok">Partner Email Sent</span> ${escapeHtml(
                      r.partner_status.subject || r.partner_status.reason
                    )}</div>`
                  );
                }
                const emailCell = emailParts.length
                  ? emailParts.join('')
                  : `<span class="mini-chip">${escapeHtml(r.notification?.reason || 'no_email_needed')}</span>`;
                return `
                  <tr>
                    <td class="mono-cell">
                      ${escapeHtml(fmtTimestamp(r.started_at))}
                      <div class="journal-sub">${escapeHtml(dur.replace(/^ · /, ''))}</div>
                    </td>
                    <td>
                      <span class="mini-chip ${r.trigger === 'scheduled' ? 'active' : ''}">${escapeHtml(
                        r.trigger === 'scheduled' && slotTime ? `2h Auto (${slotTime})` : r.trigger
                      )}</span>
                    </td>
                    <td><span class="mini-chip ${stTone}">${escapeHtml(r.status || 'unknown')}</span></td>
                    <td>
                      <strong>${escapeHtml(r.phase_name || '—')}</strong> (${escapeHtml(prog)})
                      ${execChips}
                    </td>
                    <td>${emailCell}</td>
                  </tr>
                `;
              })
              .join('')}
          </tbody>
        </table>`
      : '<div class="toolbar-hint">No 2-hour Auto-Drain runs recorded yet in <code>drain-runs.jsonl</code>. Click <strong>▶ Drain Ready Steps</strong> to run one now.</div>';

    const slots = Array.isArray(this.scheduler?.slots) && this.scheduler.slots.length
      ? this.scheduler.slots
      : ['07:00', '09:00', '11:00', '13:00', '15:00', '17:00', '19:00'];
    const lastSlotTime = this.scheduler?.lastSlotKey ? String(this.scheduler.lastSlotKey).split('@')[1] : '';
    const slotPillsHtml = slots
      .map((sl) => {
        const isNext = sl === nextSlotLabel;
        const isLast = sl === lastSlotTime;
        const cls = isNext ? 'active' : isLast ? 'ok' : '';
        const tag = isNext ? ' · Next' : isLast ? ' · Last' : '';
        return `<span class="mini-chip ${cls}">${escapeHtml(sl)}${tag}</span>`;
      })
      .join(' ');

    const savedNote = String(partner.pending_owner_note || '');
    const draftNote = this.partnerNoteDraftByRelease.has(snap.release_id)
      ? this.partnerNoteDraftByRelease.get(snap.release_id)
      : savedNote;
    const composerRecipientLabel = isTestProfile
      ? `🧪 TEST → ${(partner.actual_to || []).join(', ') || snap.owner_email || 'owner'}`
      : `🚀 PROD → ${(partner.actual_to || []).join(', ')}`;

    const commsHtml = `
      <div class="card partner-composer-card" id="partnerComposerCard">
        <div class="card-title" style="color:var(--accent)">
          <span>✉️ Send Partner Update &amp; Owner Note</span>
          <span class="badge ${isTestProfile ? 'test' : 'prod'}">${escapeHtml(composerRecipientLabel)}</span>
        </div>
        <div style="font-size:12.5px;color:var(--text-secondary);margin-bottom:8px">
          Add an optional personalized note from the Release Owner. Save it to include in the next automatic
          Partner Heartbeat, or send a Partner Status update right now using the unified status email template.
        </div>
        <textarea
          id="partnerOwnerNoteInput"
          class="partner-note-textarea"
          placeholder="Optional note for partners (e.g. Bug Bash starts at 2 PM PT today; Broker 16.9.0 includes new flight checks)..."
        >${escapeHtml(draftNote)}</textarea>
        <div class="partner-composer-actions">
          <div style="font-size:11.5px;color:var(--text-muted)">
            ${
              savedNote
                ? '<span class="mini-chip ok">Saved for next heartbeat</span>'
                : 'No pending note queued for the next automatic heartbeat.'
            }
          </div>
          <div class="partner-composer-btns">
            <button type="button" class="btn" data-partner-action="preview">👁 Preview Email</button>
            <button type="button" class="btn" data-partner-action="save-note">💾 Save Note for Next Heartbeat</button>
            <button type="button" class="btn btn-primary" data-partner-action="send-now">📤 Send Partner Update Now</button>
          </div>
        </div>
      </div>

      <div class="card transition-card tone-sched">
        <div class="card-title" style="color:var(--accent)">
          <span>📨 Next Notification to Be Sent</span>
          <span class="mini-chip active">${escapeHtml(nextNotif.channel || '—')}</span>
        </div>
        <div class="kv-grid">
          <div class="kv-key">What</div>
          <div class="kv-val"><strong>${escapeHtml(nextNotif.title || '—')}</strong></div>
          <div class="kv-key">Where (Actual To)</div>
          <div class="kv-val">${fmtRecipients(nextNotif.actual_to)}${
            nextNotif.redirected && nextNotif.intended_to?.length
              ? ` <span class="mini-chip">Prod: ${escapeHtml(nextNotif.intended_to.join(', '))}</span>`
              : ''
          }</div>
          <div class="kv-key">Next Expected Time</div>
          <div class="kv-val"><strong>${escapeHtml(
            nextNotif.next_at && /^\d{4}-\d{2}-\d{2}T/.test(nextNotif.next_at)
              ? fmtTimestamp(nextNotif.next_at)
              : nextNotif.next_at || (nextSlotLabel ? `Next 2h Auto-Drain (${nextSlotLabel})` : 'On next drain')
          )}</strong></div>
          <div class="kv-key">Trigger / Reason</div>
          <div class="kv-val">${escapeHtml(nextNotif.when || '—')}</div>
        </div>
      </div>

      <div class="journal-forecast-grid">
        <div class="card">
          <div class="card-title">
            <span>🔔 Release Owner Alert Email (CTA)</span>
            <span class="mini-chip ${ownerTone}">${escapeHtml(ownerPillText)}</span>
          </div>
          <div class="kv-grid">
            <div class="kv-key">Recipient (To)</div>
            <div class="kv-val">${fmtRecipients(owner.to)}</div>
            <div class="kv-key">Last Sent</div>
            <div class="kv-val">${owner.last_sent_at ? escapeHtml(fmtTimestamp(owner.last_sent_at)) : '<span style="color:var(--text-muted)">Not yet sent</span>'}</div>
            <div class="kv-key">Next Expected</div>
            <div class="kv-val">${escapeHtml(
              owner.next_at && /^\d{4}-\d{2}-\d{2}T/.test(owner.next_at)
                ? fmtTimestamp(owner.next_at)
                : owner.next_at || 'Only if a hold occurs'
            )}</div>
            <div class="kv-key">Why / Cadence</div>
            <div class="kv-val">${escapeHtml(owner.when || '—')}</div>
          </div>
        </div>

        <div class="card">
          <div class="card-title">
            <span>📣 Partner Progress Email (24h Heartbeat)</span>
            <span class="mini-chip ${partnerTone}">${escapeHtml(partnerPillText)}</span>
          </div>
          <div class="kv-grid">
            <div class="kv-key">Actual To (${escapeHtml(profile.toUpperCase())})</div>
            <div class="kv-val">${fmtRecipients(partner.actual_to)}</div>
            ${
              partner.redirected
                ? `<div class="kv-key">Prod Target DL</div><div class="kv-val">${fmtRecipients(partner.intended_to)} <span class="mini-chip">redirected in test</span></div>`
                : ''
            }
            <div class="kv-key">Last Sent</div>
            <div class="kv-val">${
              partner.last_sent_at
                ? `${escapeHtml(fmtTimestamp(partner.last_sent_at))}${
                    partner.last_source ? ` <span class="mini-chip">${escapeHtml(partner.last_source)}</span>` : ''
                  }${
                    partner.last_subject
                      ? `<div class="journal-sub">${escapeHtml(partner.last_subject)}</div>`
                      : ''
                  }`
                : '<span style="color:var(--text-muted)">Not yet sent</span>'
            }</div>
            <div class="kv-key">Next Expected</div>
            <div class="kv-val">${escapeHtml(partner.next_at || '—')}</div>
            <div class="kv-key">Why / Cadence</div>
            <div class="kv-val">${escapeHtml(partner.when || '—')}</div>
          </div>
        </div>
      </div>

      <div class="card">
        <div class="card-title">
          <span>✅ Emails &amp; Teams Messages Already Sent</span>
          ${deliveryFilterBarHtml || `<span>${deliveries.length} sent</span>`}
        </div>
        ${deliveriesHtml}
      </div>

      <div class="card">
        <div class="card-title">
          <span>📬 Upcoming Workflow Notification Steps</span>
          <span>${upcomingSteps.length} remaining</span>
        </div>
        ${upcomingRowsHtml}
      </div>
    `;

    const activityHtml = `
      <div class="journal-header-banner">
        <div>
          <strong>2-Hour Auto-Drain Schedule:</strong>
          <span class="badge ${this.scheduler?.enabled ? 'ready' : 'sched'}" style="margin-left:6px">
            ${this.scheduler?.enabled ? '⏱ Active' : '⏸ Paused'} (${escapeHtml(this.scheduler?.window || '07:00-19:00/2h')})
          </span>
          <span class="badge ${isTestProfile ? 'test' : 'prod'}" style="margin-left:6px">
            ${isTestProfile ? '🧪 TEST Profile (Redirected to Owner)' : '🚀 PROD Profile'}
          </span>
        </div>
        <div class="toolbar-hint">
          Last 2h run: <code>${escapeHtml(fmtTimestamp(this.scheduler?.lastRunAt))}</code>
          ${nextSlotLabel ? ` · Next 2h run: <code>${escapeHtml(nextSlotLabel)}</code>` : ''}
        </div>
        <div style="width:100%;display:flex;gap:6px;flex-wrap:wrap;align-items:center">
          <span style="font-size:11px;color:var(--text-muted)">Today's slots:</span>
          ${slotPillsHtml}
        </div>
      </div>

      <div class="card">
        <div class="card-title">
          <span>📜 2-Hour Auto-Drain Run Log (<code>drain-runs.jsonl</code>)</span>
          <span>Last ${runs.length} run(s)</span>
        </div>
        ${runsHtml}
      </div>

      <div class="card">
        <div class="card-title">
          <span>✔ Automated &amp; Completed Steps Ledger</span>
          <span>${completedSteps.length} completed</span>
        </div>
        ${completedStepsHtml}
      </div>
    `;

    if (this.els.commsPane) {
      const activeEl = document.activeElement;
      const wasEditingNote = activeEl && activeEl.id === 'partnerOwnerNoteInput';
      const selStart = wasEditingNote ? activeEl.selectionStart : null;
      const selEnd = wasEditingNote ? activeEl.selectionEnd : null;
      this.els.commsPane.innerHTML = commsHtml;
      if (wasEditingNote) {
        const nextTa = document.getElementById('partnerOwnerNoteInput');
        if (nextTa) {
          nextTa.focus();
          if (typeof selStart === 'number' && typeof selEnd === 'number') {
            nextTa.setSelectionRange(selStart, selEnd);
          }
        }
      }
    }
    pane.innerHTML = activityHtml;
  }

  renderCommunications() {
    this.renderDrainJournal();
  }

  renderActivityLog() {
    this.renderDrainJournal();
  }

  /* ---------------- Right Contextual Inspector ---------------- */

  _findSelection() {
    const snap = this.snapshot;
    if (!snap) return null;

    if (!this.selectedKey || this.selectedKey === 'readiness') {
      const firstUnsat = (snap.entry_gate?.items || []).find((it) => !it.satisfied) || snap.entry_gate?.items?.[0] || null;
      return { kind: 'readiness', gate: snap.entry_gate, item: firstUnsat };
    }

    if (this.selectedKey.startsWith('readiness.')) {
      const id = this.selectedKey.slice('readiness.'.length);
      const item = (snap.entry_gate?.items || []).find((it) => it.id === id) || null;
      return { kind: 'readiness', gate: snap.entry_gate, item };
    }

    for (const phase of snap.phases || []) {
      for (const step of phase.steps || []) {
        const key = step.key || `${phase.id}.${step.id}`;
        if (key === this.selectedKey) {
          return { kind: 'step', phase, step };
        }
      }
    }

    return { kind: 'readiness', gate: snap.entry_gate, item: snap.entry_gate?.items?.[0] || null };
  }

  renderInspector() {
    const sel = this._findSelection();
    if (!sel) {
      this.els.inspectorContent.innerHTML = '';
      this._updateCopilotContextBadge(null);
      this._renderCopilotQuickBar(null);
      return;
    }

    if (sel.kind === 'readiness') {
      this._renderReadinessInspector(sel.gate, sel.item);
    } else {
      this._renderStepInspector(sel.phase, sel.step);
    }
    this._updateCopilotContextBadge(sel);
    this._renderCopilotQuickBar(sel);
    if (this._renderedCopilotReleaseId !== this.activeReleaseId) {
      this._renderedCopilotReleaseId = this.activeReleaseId;
      this._renderCopilotThread();
    }
  }

  _getCopilotBucket(releaseId = this.activeReleaseId) {
    const key = releaseId || '__default__';
    if (!this.copilotByRelease.has(key)) {
      const id = `ai-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
      this.copilotByRelease.set(key, {
        activeId: id,
        threads: [
          {
            id,
            title: 'Current session',
            createdAt: new Date().toISOString(),
            updatedAt: new Date().toISOString(),
            sessionId: null,
            lastContextKey: null,
            messages: [],
          },
        ],
      });
    }
    const bucket = this.copilotByRelease.get(key);
    if (!Array.isArray(bucket.threads) || bucket.threads.length === 0) {
      const id = `ai-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
      bucket.threads = [
        {
          id,
          title: 'Current session',
          createdAt: new Date().toISOString(),
          updatedAt: new Date().toISOString(),
          sessionId: null,
          lastContextKey: null,
          messages: [],
        },
      ];
      bucket.activeId = id;
    }
    return bucket;
  }

  _getCopilotThread(releaseId = this.activeReleaseId) {
    const bucket = this._getCopilotBucket(releaseId);
    const found = bucket.threads.find((t) => t.id === bucket.activeId);
    if (found) return found;
    bucket.activeId = bucket.threads[0].id;
    return bucket.threads[0];
  }

  _persistCopilotThreads() {
    const out = {};
    for (const [rid, bucket] of this.copilotByRelease.entries()) {
      const nonEmptyOrActive = (bucket.threads || [])
        .filter((t) => t.id === bucket.activeId || (Array.isArray(t.messages) && t.messages.length > 0))
        .slice(0, 20)
        .map((t) => ({
          id: t.id,
          title: t.title || 'Session',
          createdAt: t.createdAt || new Date().toISOString(),
          updatedAt: t.updatedAt || new Date().toISOString(),
          sessionId: t.sessionId || null,
          lastContextKey: t.lastContextKey || null,
          messages: (t.messages || []).slice(-40).map((m) => ({
            role: m.role,
            text: String(m.text || '').slice(0, 12000),
            contextLabel: m.contextLabel || '',
            modelId: m.modelId || '',
            tools: Array.isArray(m.tools) ? m.tools.slice(-8) : [],
          })),
        }));
      out[rid] = { activeId: bucket.activeId, threads: nonEmptyOrActive };
    }
    kvSet('copilotSessionsByRelease', out).catch(() => {});
  }

  _renderCopilotHistorySelect() {
    const selEl = this.els.acpHistorySelect;
    if (!selEl) return;
    const bucket = this._getCopilotBucket();
    const visible = bucket.threads.filter(
      (t) => t.id === bucket.activeId || (Array.isArray(t.messages) && t.messages.length > 0)
    );
    if (visible.length <= 1) {
      selEl.classList.add('hidden');
      selEl.innerHTML = '';
      return;
    }
    selEl.classList.remove('hidden');
    selEl.innerHTML = visible
      .map((t) => {
        const dt = t.updatedAt
          ? new Date(t.updatedAt).toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
          : '';
        const label = `${(t.title || 'Session').slice(0, 28)}${dt ? ` · ${dt}` : ''}`;
        return `<option value="${escapeHtml(t.id)}">${escapeHtml(label)}</option>`;
      })
      .join('');
    selEl.value = bucket.activeId;
  }

  _buildCopilotContext(sel = this._findSelection()) {
    const snap = this.snapshot;
    const lines = [];
    if (snap) {
      const schedSlot = this.scheduler?.enabled
        ? `${this.scheduler.nextSlot || 'scheduled'} (last: ${this.scheduler.lastSlotKey || 'none'})`
        : 'disabled';
      const curPhase = (snap.phases || []).find(
        (p) => p.visual_state === 'current' || p.visual_state === 'blocked'
      );
      lines.push(
        `Release Run: ${snap.release_id} | CCD: ${snap.ccd || 'unset'} | Profile: ${
          snap.active_profile || 'test'
        } | Owner: ${snap.owner_email || 'unset'} | Progress: ${snap.done}/${snap.total} (${snap.percent}%)${
          snap.halted ? ` | HALTED (${snap.halt_reason || 'paused'})` : ''
        }`
      );
      lines.push(
        `Entry Gate: ${snap.entry_gate?.signed ? 'Signed Off' : snap.entry_gate?.summary || 'Open'} | Active Phase: ${
          curPhase ? `P${curPhase.num} ${curPhase.name} (${curPhase.visual_state}, ${curPhase.done}/${curPhase.total})` : 'none'
        } | Auto-Drain: ${schedSlot}`
      );

      const tc = snap.top_cards || {};
      const pipeParts = [];
      if (tc.orchestrator_pipeline?.primary && tc.orchestrator_pipeline.primary !== 'Not yet triggered') {
        pipeParts.push(`Orchestrator ${tc.orchestrator_pipeline.primary} (${tc.orchestrator_pipeline.chip?.text || ''})`);
      }
      if (tc.mrwp?.ecs?.label) pipeParts.push(`MRWP ${tc.mrwp.ecs.label}`);
      if (tc.mrwp?.local?.label) pipeParts.push(`MRWP ${tc.mrwp.local.label}`);
      if (tc.auth_build_ecs?.primary && tc.auth_build_ecs.primary !== '—') {
        pipeParts.push(`Auth Build ${tc.auth_build_ecs.primary} (${tc.auth_build_ecs.sub || ''})`);
      }
      if (tc.auth_ui_tests?.primary && tc.auth_ui_tests.primary !== '—') {
        pipeParts.push(`Auth UI ${tc.auth_ui_tests.primary}`);
      }
      if (pipeParts.length) lines.push(`Pipelines: ${pipeParts.join(' | ')}`);

      const versions = tc.sdk_versions?.items || tc.versions || snap.versions;
      if (Array.isArray(versions)) {
        const verParts = versions
          .filter((v) => v?.value && v.value !== '—' && v.value !== 'TBD')
          .map((v) => `${v.label}=${v.value}`);
        if (verParts.length) lines.push(`Versions: ${verParts.join(', ')}`);
      } else if (versions && typeof versions === 'object') {
        const verParts = Object.entries(versions)
          .filter(([, v]) => v && typeof v === 'string')
          .map(([k, v]) => `${k}=${v}`);
        if (verParts.length) lines.push(`Versions: ${verParts.join(', ')}`);
      }

      const lastRun = snap.drain_journal?.runs?.[0];
      if (lastRun) {
        lines.push(
          `Latest Drain Run: ${lastRun.run_id || ''} (${lastRun.trigger || 'scheduled'}, slot=${
            lastRun.expected_slot || 'n/a'
          }, status=${lastRun.status || ''})`
        );
      }
    }

    let badgeText = snap ? `Release ${snap.release_id}` : 'No step selected';
    let contextKey = `${snap?.release_id || ''}|${snap?.done || 0}`;

    if (sel?.kind === 'readiness' && sel.item) {
      const it = sel.item;
      badgeText = `Entry Gate · ${it.id} (${it.status})`;
      contextKey += `|readiness.${it.id}|${it.status}|${it.message || ''}`;
      lines.push(`Selected Entry Gate check: readiness.${it.id} — ${it.name}`);
      lines.push(`Status: ${it.status}${it.message ? ` | Detail: ${it.message}` : ''}`);
    } else if (sel?.kind === 'step' && sel.step) {
      const st = sel.step;
      const stepKey = st.key || `${sel.phase.id}.${st.id}`;
      badgeText = `${stepKey} · ${st.status}`;
      contextKey += `|${stepKey}|${st.status}|${st.note || ''}|${st.diagnosis?.headline || ''}`;
      lines.push(`Selected Step: ${stepKey} — ${st.name}`);
      lines.push(
        `Status: ${st.status} (${st.step_type_label || st.kind || 'step'})${
          st.completed_at ? ` | Completed: ${st.completed_at}${st.by ? ` by ${st.by}` : ''}` : ''
        }`
      );
      if (st.note) lines.push(`Note: ${st.note}`);
      if (Array.isArray(st.depends_on) && st.depends_on.length) {
        lines.push(`Depends On: ${st.depends_on.join(', ')}`);
      }
      if (st.diagnosis?.headline) {
        lines.push(
          `Diagnosis: ${st.diagnosis.headline}${st.diagnosis.root_cause ? ` — ${st.diagnosis.root_cause}` : ''}`
        );
      }
      if (Array.isArray(st.links) && st.links.length) {
        const linkSummary = st.links
          .slice(0, 4)
          .map((l) => `${l.name || l.label || 'link'}: ${l.url}`)
          .join(' ; ');
        lines.push(`Links: ${linkSummary}`);
      }
      if (st.data && typeof st.data === 'object') {
        const compactData = {};
        for (const [k, v] of Object.entries(st.data)) {
          if (k === 'skill_reports' || k === 'ai_diagnosis' || v === null || v === undefined || v === '') continue;
          if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') {
            compactData[k] = v;
          }
        }
        const keys = Object.keys(compactData);
        if (keys.length) {
          lines.push(`Step Data: ${JSON.stringify(compactData).slice(0, 500)}`);
        }
      }
    }

    return {
      badgeText,
      contextKey,
      summary: lines.join('\n'),
    };
  }

  _updateCopilotContextBadge(sel) {
    if (!this.els.acpContextBadge) return;
    const ctx = this._buildCopilotContext(sel);
    this.els.acpContextBadge.textContent = ctx.badgeText;
    this.els.acpContextBadge.title = ctx.summary || 'Live release & step context';
  }

  _defaultQuickAction(sel) {
    if (!sel) return null;
    if (sel.kind === 'readiness') {
      const it = sel.item;
      return {
        label: '🧭 Troubleshoot Readiness Check',
        skill: 'release-orchestrator',
        phase: 'readiness',
        step: it?.id || 'gate',
        prompt: `Inspect and troubleshoot pre-release readiness check ${it?.id || ''} (${
          it?.message || 'Entry Gate'
        }) — read-only, do not execute or mutate state.`,
      };
    }
    const phase = sel.phase;
    const step = sel.step;
    const stepKey = step.key || `${phase.id}.${step.id}`;
    if (step.status === 'blocked') {
      return {
        label: '🩺 Diagnose This Blocker',
        skill: 'release-helper',
        phase: phase.id,
        step: step.id,
        prompt: `Diagnose why release ${this.activeReleaseId} step ${stepKey} (${step.name}) is blocked and explain the exact next step — read-only, do not execute, drain, or send anything.`,
      };
    }
    if (phase.id === 'monitor' || String(step.id || '').startsWith('prod_') || String(step.id || '').startsWith('bake_')) {
      return {
        label: '📊 Generate Release Health Report',
        skill: 'release-monitoring-report',
        phase: phase.id,
        step: step.id,
        prompt: `Generate a version-over-version release health report for release ${this.activeReleaseId} step ${stepKey} (${step.name}) — read-only.`,
      };
    }
    return {
      label: '🔍 Investigate This Step',
      skill: 'release-orchestrator',
      phase: phase.id,
      step: step.id,
      prompt: `Inspect and explain release ${this.activeReleaseId} step ${stepKey} (${step.name}) — read-only, do not execute, drain, or send anything.`,
    };
  }

  _renderCopilotQuickBar(sel) {
    if (!this.els.acpQuickBar) return;
    const qa = this._defaultQuickAction(sel);
    const savedReports =
      sel?.kind === 'step' && Array.isArray(sel.step?.data?.skill_reports)
        ? sel.step.data.skill_reports
        : [];

    if (!qa && savedReports.length === 0) {
      this.els.acpQuickBar.innerHTML = '';
      return;
    }

    const btnHtml = qa
      ? `<button
          type="button"
          class="btn btn-ai btn-xs"
          data-run-skill="${escapeHtml(qa.skill)}"
          data-skill-phase="${escapeHtml(qa.phase)}"
          data-skill-step="${escapeHtml(qa.step)}"
          data-skill-prompt="${escapeHtml(qa.prompt)}"
        >${escapeHtml(qa.label)}</button>`
      : '';

    const reportsHtml = savedReports.length
      ? `<div class="acp-saved-reports">
          ${savedReports
            .slice(-3)
            .reverse()
            .map((rep) => {
              const href = normalizeReportHref(rep.url);
              const label = rep.skill ? `/${rep.skill} report` : 'Saved AI Report';
              return href
                ? `<a class="mini-chip" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(
                    rep.at || ''
                  )}">📄 ${escapeHtml(label)} ↗</a>`
                : '';
            })
            .join('')}
        </div>`
      : '';

    this.els.acpQuickBar.innerHTML = btnHtml + reportsHtml;
  }

  _renderCopilotThread() {
    this._renderCopilotHistorySelect();
    if (!this.els.acpLog) return;
    const thread = this._getCopilotThread();
    if (!thread.messages.length) {
      this.els.acpLog.innerHTML =
        '<div class="toolbar-hint">Ask anything about this release or the selected step. Live context is attached automatically, and Copilot selects the right skill on its own (read-only by default).</div>';
      return;
    }
    this.els.acpLog.innerHTML = thread.messages
      .map((msg) => {
        if (msg.role === 'user') {
          return `
            <div class="acp-turn acp-turn-user">
              <div class="acp-turn-meta">
                <span>You</span>
                ${msg.contextLabel ? `<span>${escapeHtml(msg.contextLabel)}</span>` : ''}
              </div>
              <div>${escapeHtml(msg.text)}</div>
            </div>
          `;
        }
        const toolsHtml =
          Array.isArray(msg.tools) && msg.tools.length
            ? `<div style="display:flex;gap:5px;flex-wrap:wrap;margin-bottom:6px">${msg.tools
                .slice(-6)
                .map((t) => {
                  const cls = t.status === 'completed' ? 'ok' : t.status === 'failed' ? 'danger' : 'active';
                  return `<span class="mini-chip ${cls}">${escapeHtml(t.title)}</span>`;
                })
                .join('')}</div>`
            : '';
        const extracted = !msg.streaming && msg.text
          ? this._extractConsoleActions(msg.text)
          : { cleanText: msg.text || '', actions: [] };
        const bodyHtml = extracted.cleanText
          ? renderMarkdown(extracted.cleanText)
          : msg.streaming
            ? '<span class="toolbar-hint">Thinking…</span>'
            : '';
        const chatActionsHtml = extracted.actions.length
          ? `<div class="acp-action-cards">${extracted.actions
              .map((act, idx) => {
                const key = `chat-act-${idx}-${act.type}-${act.step || ''}`;
                const isBusy = this.unblockBusyId === key;
                const encoded = escapeHtml(JSON.stringify(act));
                return `
                  <div class="acp-action-card">
                    ${act.description ? `<div class="audit-what"><strong>What this does:</strong> ${escapeHtml(act.description)}</div>` : ''}
                    <button type="button" class="btn btn-sm btn-primary audit-unblock-btn"
                            data-chat-unblock="${encoded}" data-chat-unblock-key="${escapeHtml(key)}" ${isBusy ? 'disabled' : ''}>
                      ${isBusy ? '<span class="btn-spinner"></span> Running…' : `⚡ ${escapeHtml(act.label || 'Run Action')}`}
                    </button>
                  </div>
                `;
              })
              .join('')}</div>`
          : '';
        return `
          <div class="acp-turn acp-turn-assistant">
            <div class="acp-turn-meta">
              <span>Copilot${msg.modelId ? ` · ${escapeHtml(msg.modelId)}` : ''}</span>
              <span>${msg.streaming ? 'Running…' : 'Done'}</span>
            </div>
            ${toolsHtml}
            <div>${bodyHtml}</div>
            ${chatActionsHtml}
          </div>
        `;
      })
      .join('');
    this.els.acpLog.scrollTop = this.els.acpLog.scrollHeight;
  }

  _renderTaskGuideCard(
    know,
    { keyLabel = '', fallbackWhat = '', fallbackHow = '', isManualOrGate = false } = {}
  ) {
    const summary = know?.summary || '';
    const what = know?.what || fallbackWhat || '';
    const how = know?.how || fallbackHow || '';
    const who = know?.who || '';
    const where = Array.isArray(know?.where) ? know.where.filter(Boolean) : [];
    const links = Array.isArray(know?.links) ? know.links.filter((l) => l?.url) : [];
    const faqs = Array.isArray(know?.faqs) ? know.faqs.filter((f) => f?.q || f?.a) : [];

    if (!summary && !what && !how && !where.length && !links.length && !faqs.length) {
      return '';
    }

    const linksHtml = links.length
      ? `<div class="guide-links">
          ${links
            .map(
              (l) =>
                `<a class="mini-chip" href="${escapeHtml(l.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(
                  l.name || l.label || l.url
                )} ↗</a>`
            )
            .join('')}
        </div>`
      : '';

    const faqsHtml = faqs.length
      ? `<details class="guide-faq">
          <summary>Frequently Asked Questions (${faqs.length})</summary>
          <ul class="guide-list">
            ${faqs
              .map(
                (f) =>
                  `<li><strong>${escapeHtml(f.q || '')}</strong><div class="md-body">${renderMarkdown(
                    String(f.a || '')
                  )}</div></li>`
              )
              .join('')}
          </ul>
        </details>`
      : '';

    const howLabel = isManualOrGate ? 'How to complete this step' : 'If blocked — manual fallback';

    return `
      <div class="card guide-card">
        <div class="card-title">
          <span>📖 Task Guide &amp; Instructions</span>
          ${keyLabel ? `<span style="font-family:var(--font-mono);font-size:10.5px">${escapeHtml(keyLabel)}</span>` : ''}
        </div>
        ${summary ? `<div class="guide-summary">${escapeHtml(summary)}</div>` : ''}
        ${
          what && what.trim() !== summary.trim()
            ? `<div class="guide-section">
                <div class="guide-label">What &amp; Why</div>
                <div class="md-body">${renderMarkdown(String(what))}</div>
              </div>`
            : ''
        }
        ${who ? `<div class="guide-meta"><strong>Who handles this:</strong> ${escapeHtml(who)}</div>` : ''}
        ${
          how
            ? `<div class="guide-how">
                <div class="guide-label">${escapeHtml(howLabel)}</div>
                <div class="md-body">${renderMarkdown(String(how))}</div>
              </div>`
            : ''
        }
        ${
          where.length
            ? `<div class="guide-section">
                <div class="guide-label">Where to check</div>
                <ul class="guide-list">${where
                  .map((w) => `<li class="md-body">${renderMarkdown(String(w))}</li>`)
                  .join('')}</ul>
              </div>`
            : ''
        }
        ${linksHtml}
        ${faqsHtml}
        <div class="guide-footer">Stuck or seeing an unexpected result? Click <strong>✨ AI Assistance</strong> in the top bar.</div>
      </div>
    `;
  }

  _readinessStatusPill(item) {
    if (!item) return '<span class="mini-chip">—</span>';
    const raw = String(item.raw_status || 'pending').toLowerCase();
    if (raw === 'pass') return '<span class="mini-chip ok">✔ Passed</span>';
    if (raw === 'attested') return '<span class="mini-chip ok">✔ Attested</span>';
    if (raw === 'degraded' || raw === 'skipped') return '<span class="mini-chip warn">⚠ Waived / Degraded</span>';
    if (raw === 'fail' || raw === 'blocked' || raw === 'declined' || raw === 'unable') {
      return `<span class="mini-chip danger">✖ ${escapeHtml(raw.charAt(0).toUpperCase() + raw.slice(1))}</span>`;
    }
    if (raw === 'needs_input') return '<span class="mini-chip warn">? Needs Input</span>';
    if (item.verify === 'attest') return '<span class="mini-chip active">⬡ Awaiting Attestation</span>';
    return '<span class="mini-chip">◷ Pending Verification</span>';
  }

  _renderReadinessInspector(gate, item) {
    const badgeCls = gate?.signed ? 'ready' : gate?.blocked ? 'blocked' : 'gate';
    const badgeTxt = gate?.signed
      ? 'OCTAGON ENTRY GATE — SIGNED OFF'
      : `OCTAGON ENTRY GATE — ${gate?.summary || 'ACTIVE'}`;

    const autoSummary =
      typeof gate?.auto_total === 'number'
        ? `<span class="mini-chip ${gate.auto_done === gate.auto_total ? 'ok' : ''}">Auto ${gate.auto_done}/${gate.auto_total}</span>`
        : '';
    const attestSummary =
      typeof gate?.attest_total === 'number'
        ? `<span class="mini-chip ${gate.attest_done === gate.attest_total ? 'ok' : 'active'}">Attest ${gate.attest_done}/${gate.attest_total}</span>`
        : '';

    const itemLinksHtml = (item?.links || [])
      .filter((l) => l?.url)
      .map(
        (l) =>
          `<a class="mini-chip" href="${escapeHtml(l.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(
            l.name || l.label || l.url
          )} ↗</a>`
      )
      .join(' ');

    const toolsHtml = (item?.required_tools || []).length
      ? item.required_tools.map((t) => `<span class="mini-chip">${escapeHtml(t)}</span>`).join(' ')
      : '<span style="color:var(--text-muted)">None (human check)</span>';

    const checksHtml = (item?.checks || []).length
      ? `<div class="evidence-checks">
          ${item.checks
            .map((ch) => {
              const ok = ch.ok || ch.status === 'pass' || ch.satisfied;
              const failed = ch.ok === false || ch.status === 'fail';
              const tone = ok ? 'ok' : failed ? 'danger' : '';
              const sym = ok ? '✔' : failed ? '✖' : '•';
              const label = ch.url
                ? `<a href="${escapeHtml(ch.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(
                    ch.name || ch.id || 'check'
                  )} ↗</a>`
                : escapeHtml(ch.name || ch.id || 'check');
              return `<div class="evidence-check-row ${tone}">
                <span class="evidence-check-sym">${sym}</span>
                <div class="evidence-check-body">
                  <strong>${label}</strong>
                  ${ch.message || ch.detail ? `<span class="evidence-check-detail">${escapeHtml(ch.message || ch.detail)}</span>` : ''}
                </div>
              </div>`;
            })
            .join('')}
        </div>`
      : '';

    const emptyResultMsg =
      item?.verify === 'attest'
        ? 'Awaiting your manual confirmation after reviewing the instructions below.'
        : 'Not yet verified — run an automated check below to capture live evidence.';

    const verifiedAtText = item?.verified_at
      ? `${escapeHtml(item.verified_at)}${item.source ? ` · via ${escapeHtml(item.source)}` : ''}`
      : '<span style="color:var(--text-muted)">Not yet recorded</span>';

    const windowText =
      item?.window?.start && item?.window?.end
        ? `${escapeHtml(item.window.start)} → ${escapeHtml(item.window.end)}`
        : '';

    const guideHtml = item
      ? this._renderTaskGuideCard(item.knowledge, {
          keyLabel: `readiness.${item.id}`,
          fallbackWhat: item.text || '',
          fallbackHow: item.detail || '',
          isManualOrGate: item.verify === 'attest',
        })
      : '';

    const autoTotal = typeof gate?.auto_total === 'number' ? gate.auto_total : 8;

    this.els.inspectorContent.innerHTML = `
      <div class="inspector-header">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <span style="font-family:var(--font-mono);font-size:11.5px;color:var(--text-muted)">
            ⬡ Pre-Release Entry Gate · ${escapeHtml(item ? `readiness.${item.id}` : 'readiness')}
          </span>
          <span class="badge ${badgeCls}">${escapeHtml(badgeTxt)}</span>
        </div>
        <h3>${escapeHtml(item ? item.name : 'Environment, Permissions & Signer Readiness Gate')}</h3>
      </div>

      <div class="card">
        <div class="card-title">
          <span>Readiness Gate Evidence</span>
          <span style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">${autoSummary}${attestSummary}</span>
        </div>
        <div class="kv-grid">
          <div class="kv-key">Gate Progress</div>
          <div class="kv-val">${
            gate?.signed
              ? `<span class="mini-chip ok">Signed Off</span> ${escapeHtml(gate.signed_at || '')}`
              : `Open (${escapeHtml(gate?.summary || '')}) — unlocks Phase 0 once all checks are satisfied`
          }</div>
          ${
            item
              ? `
                <div class="kv-key">Check Status</div>
                <div class="kv-val">${this._readinessStatusPill(item)}</div>
                <div class="kv-key">Check Type</div>
                <div class="kv-val">${
                  item.verify === 'attest'
                    ? 'Manual Owner Attestation'
                    : 'Automated Pre-Flight Check'
                }${item.opt_out ? ' <span class="mini-chip">Opt-out / waiver allowed</span>' : ''}</div>
                <div class="kv-key">Latest Result</div>
                <div class="kv-val">${
                  item.message
                    ? escapeHtml(item.message)
                    : `<span style="color:var(--text-muted)">${escapeHtml(emptyResultMsg)}</span>`
                }</div>
                <div class="kv-key">Last Checked</div>
                <div class="kv-val">${verifiedAtText}</div>
                ${
                  windowText
                    ? `<div class="kv-key">Release Window</div><div class="kv-val">${windowText}</div>`
                    : ''
                }
                <div class="kv-key">Required Tools</div>
                <div class="kv-val" style="display:flex;gap:5px;flex-wrap:wrap">${toolsHtml}</div>
                ${
                  item.depends_on?.length
                    ? `<div class="kv-key">Depends On</div><div class="kv-val">${escapeHtml(
                        item.depends_on.join(', ')
                      )}</div>`
                    : ''
                }
                ${
                  item.override?.reason
                    ? `<div class="kv-key">Override Note</div><div class="kv-val">${escapeHtml(
                        item.override.reason
                      )}</div>`
                    : ''
                }
                ${
                  itemLinksHtml
                    ? `<div class="kv-key">Quick Links</div><div class="kv-val" style="display:flex;gap:6px;flex-wrap:wrap">${itemLinksHtml}</div>`
                    : ''
                }
              `
              : ''
          }
        </div>
        ${checksHtml ? `<div style="margin-top:10px">${checksHtml}</div>` : ''}
      </div>

      ${guideHtml}

      <div class="card">
        <div class="card-title"><span>Readiness Actions</span></div>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          ${
            item && item.verify === 'auto'
              ? `<button type="button" class="btn btn-primary" data-gate-rerun="${escapeHtml(item.id)}">
                  ↻ Re-run "${escapeHtml(item.name)}"
                </button>`
              : ''
          }
          ${
            item && item.id === 'ccd_confirmed'
              ? `<button type="button" class="btn btn-success" data-open-set-ccd="1">
                  📅 Reconcile / Set CCD (Pipeline 3155)
                </button>`
              : ''
          }
          ${
            item && item.verify === 'attest'
              ? `<button type="button" class="btn btn-success" data-gate-attest="${escapeHtml(item.id)}">
                  ${item.satisfied ? '↻ Re-attest' : '⬡ Attest'} "${escapeHtml(item.name)}"
                </button>`
              : ''
          }
        </div>

        <ul class="action-help-list">
          ${
            item && item.verify === 'attest'
              ? `<li><strong>${item.satisfied ? 'Re-attest' : 'Attest'} "${escapeHtml(item.name)}":</strong> Confirms this individual check after you have personally verified the steps in the Task Guide above.</li>`
              : item && item.verify === 'auto'
                ? `<li><strong>Re-run "${escapeHtml(item.name)}":</strong> Re-verifies only this check right now without re-running the other ${autoTotal - 1} automated checks.</li>`
                : `<li>Select a readiness check on the left to inspect or re-run it.</li>`
          }
        </ul>

        ${
          item && !item.satisfied
            ? `
              <div style="margin-top:12px">
                <label class="field-label" for="readinessNoteInput">Attestation / Waiver / Manual Verification Note:</label>
                <div class="form-row" style="margin-top:4px">
                  <input
                    id="readinessNoteInput"
                    class="input"
                    placeholder="Reason or verification note for ${escapeHtml(item.id)}..."
                  />
                  ${
                    item.opt_out || item.status === 'blocked'
                      ? `<button type="button" class="btn" data-gate-resolve="${escapeHtml(
                          item.id
                        )}" data-resolve-mode="waived">Waive Item</button>`
                      : ''
                  }
                  <button type="button" class="btn" data-gate-resolve="${escapeHtml(
                    item.id
                  )}" data-resolve-mode="manual">✓ Complete Manually</button>
                </div>
              </div>
            `
            : ''
        }
      </div>
    `;
  }

  _stepBoardSubtitle(phase, step) {
    if (step.diagnosis?.headline) return step.diagnosis.headline;
    if (step.note) return step.note;
    const sched = this.scheduler;
    const nextTick = formatNextTickShort(sched?.nextRunAt);
    if (step.status === 'ready') {
      if (sched?.enabled) {
        return nextTick
          ? `Scheduled for Auto-Drain (next ${nextTick}) · or run now`
          : `Scheduled for Auto-Drain (${sched.window || '07:00-19:00/2h'}) · or run now`;
      }
      return 'Ready — click ▶ Drain Ready Steps to run (Auto-Drain is off)';
    }
    if (step.status === 'scheduled') {
      const opens = step.available_at || phase?.opens;
      const behavior = step.auto_drainable ? 'auto-drains when open' : 'owner action when open';
      return opens ? `Scheduled · opens ${opens} (${behavior})` : step.unavailable_reason || 'Scheduled for later window';
    }
    if (step.status === 'gate') {
      if (step.step_type === 'approval_gate') return 'Awaiting your approve / deny decision';
      if (step.step_type === 'checked_write') return 'Awaiting preview & confirmation to execute';
      return 'Awaiting your manual completion / attestation';
    }
    if (step.status === 'in_flight') {
      return 'In progress — monitored automatically by Auto-Drain';
    }
    if (!this.snapshot?.entry_gate?.signed) {
      return 'Waiting for Entry Gate sign-off';
    }
    if (step.depends_on?.length) {
      return `Waiting on ${step.depends_on.join(', ')}`;
    }
    return step.step_type_label || step.kind || '';
  }

  _renderStepTransitionCard(phase, step) {
    if (step.status === 'done' || step.status === 'skipped' || step.status === 'blocked') {
      return '';
    }
    const sched = this.scheduler;
    const nextTick = formatNextTickShort(sched?.nextRunAt);
    const typeLabel = step.step_type_label || step.kind || 'Step';

    if (step.status === 'ready') {
      const schedCopy = sched?.enabled
        ? `Queued for <strong>Auto-Drain</strong> (${escapeHtml(sched.window || '07:00-19:00/2h')}${
            nextTick ? `, next tick around <code>${escapeHtml(nextTick)}</code>` : ''
          }). You don't need to wait — click below to run ready automated steps right now.`
        : `This <strong>${escapeHtml(typeLabel)}</strong> is ready to execute now. Auto-Drain is currently off; click below to run ready steps immediately.`;
      return `
        <div class="card transition-card tone-sched">
          <div class="card-title" style="color:var(--accent)">
            <span>⏱ ${sched?.enabled ? 'Scheduled for Auto-Drain' : 'Ready to Drain'}</span>
            <span class="mini-chip active">${escapeHtml(typeLabel)}</span>
          </div>
          <div style="font-size:12.5px;color:#e2e8f0;line-height:1.45">${schedCopy}</div>
          <div style="margin-top:8px">
            <button type="button" class="btn btn-primary" data-step-drain-now="1">▶ Run Now (Drain Ready Steps)</button>
          </div>
        </div>
      `;
    }

    if (step.status === 'scheduled') {
      const opens = step.available_at || phase?.opens || 'its scheduled date';
      const afterOpen = step.auto_drainable
        ? 'Once the window opens, Auto-Drain will run it automatically (or you can trigger it with Drain Ready Steps).'
        : 'Once the window opens, it will wait for your explicit owner action or approval.';
      return `
        <div class="card transition-card tone-muted">
          <div class="card-title">
            <span>🕒 Scheduled Window · Opens ${escapeHtml(opens)}</span>
            <span class="mini-chip">${escapeHtml(typeLabel)}</span>
          </div>
          <div style="font-size:12.5px;color:var(--text-secondary);line-height:1.45">
            ${escapeHtml(step.unavailable_reason || `Not available before ${opens}.`)} ${escapeHtml(afterOpen)}
          </div>
        </div>
      `;
    }

    if (step.status === 'gate') {
      return `
        <div class="card transition-card tone-gate">
          <div class="card-title" style="color:var(--warning)">
            <span>◉ Waiting on Owner Action</span>
            <span class="mini-chip warn">${escapeHtml(typeLabel)}</span>
          </div>
          <div style="font-size:12.5px;color:#fef3c7;line-height:1.45">
            This step will <strong>not</strong> execute automatically. Review the Task Guide below and complete it via <strong>Step Actions</strong>.
          </div>
        </div>
      `;
    }

    if (step.status === 'in_flight') {
      return `
        <div class="card transition-card tone-sched">
          <div class="card-title" style="color:var(--accent)">
            <span>⟳ In Progress (Monitored Automatically)</span>
            <span class="mini-chip active">${escapeHtml(typeLabel)}</span>
          </div>
          <div style="font-size:12.5px;color:#e2e8f0;line-height:1.45">
            Auto-Drain reconciles this in-flight step automatically on each pass. Click <strong>▶ Drain Ready Steps</strong> to check status immediately.
          </div>
        </div>
      `;
    }

    // pending (waiting on Entry Gate or upstream dependencies)
    const waitReason = !this.snapshot?.entry_gate?.signed
      ? 'Sign off all 12 Pre-Release Entry Gate checks to unlock Phase 0.'
      : step.depends_on?.length
        ? `Waiting on upstream prerequisite(s): ${step.depends_on.join(', ')}.`
        : 'Waiting on earlier phase completion.';
    return `
      <div class="card transition-card tone-muted">
        <div class="card-title">
          <span>⏳ Waiting on Prerequisites</span>
          <span class="mini-chip">${escapeHtml(typeLabel)}</span>
        </div>
        <div style="font-size:12.5px;color:var(--text-secondary);line-height:1.45">${escapeHtml(waitReason)}</div>
      </div>
    `;
  }

  _renderStepInspector(phase, step) {
    const badge = stepBadgeMeta(step.status, step, this.scheduler);
    const vMeta = phaseVisualPill(phase.visual_state);
    const stepKey = step.key || `${phase.id}.${step.id}`;
    const cacheKey = `${this.activeReleaseId}:${stepKey}`;
    const cachedPreview = this.previewByStepKey.get(cacheKey) || step.execution?.preview || null;
    const reviewHash = cachedPreview?.review_hash || step.data?.review_hash || '';

    const linksList = [...(step.links || [])];
    if (Array.isArray(step.diagnosis?.links)) {
      for (const dl of step.diagnosis.links) {
        if (dl?.url && !linksList.some((x) => x.url === dl.url)) linksList.push(dl);
      }
    }
    const linksHtml = linksList
      .filter((l) => l?.url)
      .map((l) => {
        const href = normalizeReportHref(l.url);
        const isLocalReport = href.startsWith('/api/releases/report');
        const label = l.name || l.label || l.url;
        if (isLocalReport) {
          return `<a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer" data-open-report-modal="1" data-report-title="${escapeHtml(label)}">📄 ${escapeHtml(label)}</a>`;
        }
        return `<a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer">${escapeHtml(label)} ↗</a>`;
      })
      .join(' · ');

    // Prominent in-app RC Verification Report card on rc_report_generate, rc_report_notify, and rc_report_gate
    const rcReports = Array.isArray(this.snapshot?.rc_reports) ? [...this.snapshot.rc_reports] : [];
    if (rcReports.length === 0) {
      const fallbackUrl =
        step.data?.report_url ||
        (linksList.find((l) => l?.url && normalizeReportHref(l.url)?.startsWith('/api/releases/report')) || {}).url ||
        null;
      if (fallbackUrl) {
        rcReports.push({
          rc: step.data?.rc ?? null,
          label: step.data?.rc != null ? `RC${step.data.rc} Verification Report` : 'RC Verification Report',
          subject: step.data?.subject || '',
          url: normalizeReportHref(fallbackUrl),
          generated_at: step.data?.generated_at || step.completed_at || '',
        });
      }
    }
    const showRcReportCard =
      phase.id === 'build_verify' &&
      ['rc_report_generate', 'rc_report_notify', 'rc_report_gate'].includes(step.id) &&
      rcReports.length > 0;
    const latestRcReport = rcReports[0] || null;
    const rcReportCardHtml =
      showRcReportCard && latestRcReport
        ? `
          <div class="card rc-report-banner">
            <div class="card-title" style="color:#7dd3fc">
              <span>📄 ${escapeHtml(latestRcReport.label || 'RC Verification Report')}</span>
              ${
                rcReports.length > 1
                  ? `<span class="mini-chip">${rcReports.length} RC versions available</span>`
                  : ''
              }
            </div>
            <div style="font-size:12.5px;color:var(--text-secondary);margin-bottom:10px">
              ${escapeHtml(latestRcReport.subject || 'Consolidated MRWP ECS, MRWP Local, Authenticator ECS, Kusto telemetry, and triage report.')}
              ${
                latestRcReport.generated_at
                  ? `<div class="toolbar-hint" style="margin-top:4px">Generated ${escapeHtml(formatDateTime(latestRcReport.generated_at))}</div>`
                  : ''
              }
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap">
              <button
                type="button"
                class="btn btn-primary btn-sm"
                data-open-rc-report="${escapeHtml(latestRcReport.url)}"
                data-report-title="${escapeHtml(latestRcReport.label || 'RC Verification Report')}"
              >📄 View ${escapeHtml(latestRcReport.label || 'RC Report')} in Console</button>
              <a
                href="${escapeHtml(latestRcReport.url)}"
                target="_blank"
                rel="noopener noreferrer"
                class="btn btn-sm"
              >↗ Open in New Tab</a>
            </div>
          </div>
        `
        : '';

    // Diagnosis card (shown when blocked or when deterministic/AI diagnosis exists)
    const diag = step.diagnosis;
    const diagHtml = diag
      ? `
        <div class="card danger-card">
          <div class="card-title" style="color:#fca5a5">
            <span>🩺 Root-Cause Diagnosis (${escapeHtml(diag.source || 'deterministic')})</span>
            <span class="mini-chip danger">${escapeHtml(diag.failure_nature || diag.confidence || 'blocker')}</span>
          </div>
          <div style="font-weight:650;margin-bottom:4px">${escapeHtml(diag.headline || '')}</div>
          <div style="font-size:12.5px;color:#e2e8f0;margin-bottom:6px">${escapeHtml(diag.root_cause || '')}</div>
          ${
            Array.isArray(diag.evidence) && diag.evidence.length
              ? `<div class="preview-box" style="margin-top:6px">${diag.evidence
                  .map((b) => `• ${escapeHtml(b)}`)
                  .join('\n')}</div>`
              : ''
          }
          ${
            Array.isArray(diag.recommended_actions) && diag.recommended_actions.length
              ? `<div style="margin-top:8px;font-size:12px;color:#cbd5e1">
                  <strong>Recommended:</strong> ${diag.recommended_actions.map((a) => escapeHtml(a)).join(' · ')}
                </div>`
              : ''
          }
        </div>
      `
      : '';

    // Remediation card
    const remed = step.remediation;
    const remedHtml =
      remed && (remed.system || remed.how_to_fix)
        ? `
          <div class="card remed-card">
            <div class="card-title" style="color:var(--warning)">
              <span>🛠 Remediation Hint${remed.system ? ` · ${escapeHtml(remed.system)}` : ''}</span>
            </div>
            <div style="font-size:12.5px;color:#fef3c7">${escapeHtml(remed.how_to_fix || '')}</div>
          </div>
        `
        : '';

    // Context-sensitive primary deterministic controls
    const thresholdBlocked = Boolean(
      step.gate_view?.threshold_blocked ||
        (Array.isArray(step.gate_view?.below_threshold_legs) && step.gate_view.below_threshold_legs.length > 0)
    );
    const isOrchestratorGate = step.approval_command === 'approve-orchestrator-gate';
    const isCheckedWrite = Boolean(
      !step.auto_drainable && (step.write_command || (step.is_notification && step.requires_approval))
    );
    const isDistributeTests = step.write_command === 'distribute-tests';
    const supportsManagerOverride =
      Boolean(step.write_command) && !isDistributeTests && step.write_command.includes('play-store');

    let specificControlsHtml = '';

    if (step.is_gate) {
      const legsWarn = Array.isArray(step.gate_view?.below_threshold_legs)
        ? `<div class="inline-error" style="margin-bottom:8px">
            Threshold warning (&lt;90%): ${escapeHtml(
              step.gate_view.below_threshold_legs
                .map((l) => (typeof l === 'string' ? l : l.leg || l.name || JSON.stringify(l)))
                .join(', ')
            )}
          </div>`
        : thresholdBlocked
          ? `<div class="inline-error" style="margin-bottom:8px">Gate threshold blocked — explicit override + comment required.</div>`
          : '';

      specificControlsHtml = `
        <div style="margin-bottom:12px;padding-bottom:12px;border-bottom:1px solid var(--border-subtle)">
          <div class="field-label">Approval Gate Decision</div>
          ${legsWarn}
          ${
            cachedPreview
              ? `<div class="preview-box" style="margin-bottom:8px">${escapeHtml(
                  JSON.stringify(cachedPreview, null, 2)
                )}</div>`
              : ''
          }
          <input id="gateCommentInput" class="input" placeholder="Approval / denial audit comment..." value="Approved in Release Console" />
          ${
            thresholdBlocked
              ? `<label class="toggle-pill" style="margin-top:8px">
                  <input id="gateOverrideThresholdInput" type="checkbox" />
                  <span>Override &lt;90% suite threshold (<code>override_threshold</code>)</span>
                </label>`
              : ''
          }
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px">
            ${
              isOrchestratorGate
                ? `<button type="button" class="btn" data-step-preview-gate="1">👁 Preview Exact Gate</button>`
                : ''
            }
            <button type="button" class="btn btn-success" data-step-approve-gate="1" data-review-hash="${escapeHtml(
              reviewHash
            )}">
              ✓ Approve Gate${reviewHash ? ` (${escapeHtml(reviewHash.slice(0, 8))})` : ''}
            </button>
            <button type="button" class="btn btn-danger" data-step-deny-gate="1">✖ Deny Gate</button>
          </div>
          ${
            phase.id === 'build_verify' && step.id === 'rc_report_gate'
              ? this._renderRcGateRecoveryHtml(step)
              : ''
          }
        </div>
      `;
    } else if (isCheckedWrite) {
      const previewText = cachedPreview
        ? typeof cachedPreview === 'string'
          ? cachedPreview
          : cachedPreview.summary && !cachedPreview.assignments && !cachedPreview.payload
            ? `${cachedPreview.summary}\n\n${JSON.stringify(cachedPreview, null, 2)}`
            : JSON.stringify(cachedPreview, null, 2)
        : 'Click "👁 Preview Exact Write" to inspect the exact payload and compute its review_hash before executing.';

      specificControlsHtml = `
        <div style="margin-bottom:12px;padding-bottom:12px;border-bottom:1px solid var(--border-subtle)">
          <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
            <span class="field-label" style="margin:0">Checked Write / Notification Approval</span>
            ${
              reviewHash
                ? `<span class="mini-chip ok">review_hash: ${escapeHtml(reviewHash.slice(0, 10))}</span>`
                : `<span class="mini-chip">Not yet previewed</span>`
            }
          </div>
          <div class="preview-box">${escapeHtml(previewText)}</div>
          ${
            isDistributeTests
              ? `<div style="margin-top:8px">
                  <label class="field-label" for="writeOofInput">Optional OOF Engineer Aliases (comma-separated):</label>
                  <input id="writeOofInput" class="input" placeholder="e.g. sarahm,chenw" />
                </div>`
              : ''
          }
          ${
            supportsManagerOverride
              ? `<div style="margin-top:8px">
                  <label class="field-label" for="writeManagerApprovedInput">Optional Friday Guardrail Manager Approval (<code>manager_approved_by</code>):</label>
                  <input id="writeManagerApprovedInput" class="input" placeholder="Only needed on Fridays (e.g. manager@microsoft.com)" />
                </div>`
              : ''
          }
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
            <button type="button" class="btn" data-step-preview-write="1">👁 Preview Exact Write</button>
            <button type="button" class="btn btn-success" data-step-execute-write="1" data-review-hash="${escapeHtml(
              reviewHash
            )}">
              🚀 Confirm &amp; Execute${reviewHash ? ` (${escapeHtml(reviewHash.slice(0, 8))})` : ''}
            </button>
          </div>
        </div>
      `;
    } else if (phase.id === 'build_verify' && step.id === 'auth_ecs_ui') {
      specificControlsHtml = `
        <div style="margin-bottom:12px;padding-bottom:12px;border-bottom:1px solid var(--border-subtle)">
          <div class="field-label">Queue Fresh Authenticator UI Tests (Pipeline 444678)</div>
          <div class="toolbar-hint" style="margin-bottom:8px">
            Need to run 444678 with a YAML or test fix on the working-release branch? This queues 444678 with <code>Resources → authenticatorBuild</code> automatically pinned to your exact RC APK (avoiding ADO's default <code>working</code> APK trap).
          </div>
          <button type="button" class="btn btn-primary btn-sm" data-queue-auth-ui="1">🚀 Queue Auth UI Tests (444678) for RC APK</button>
        </div>
      `;
    } else if (step.is_human) {
      specificControlsHtml = `
        <div style="margin-bottom:12px;padding-bottom:12px;border-bottom:1px solid var(--border-subtle)">
          <label class="field-label" for="humanCompleteNoteInput">Human Action / Attestation Completion Note:</label>
          <div class="form-row" style="margin-top:4px">
            <input id="humanCompleteNoteInput" class="input" placeholder="Record verification note or sign-off detail..." />
            <button type="button" class="btn btn-success" data-step-record-human="1">✓ Record Completed</button>
          </div>
        </div>
      `;
    }

    // Dynamic Rerun Parameter Inputs (`step.parameter_fields`)
    const paramFields = Array.isArray(step.parameter_fields) ? step.parameter_fields : [];
    const rerunParamsHtml = paramFields.length
      ? `<div class="form-grid-2" style="margin-top:6px">
          ${paramFields
            .map(
              (f) => `
                <div>
                  <label class="field-label" for="rerunParam_${escapeHtml(f.name)}">
                    <code>${escapeHtml(f.name)}</code>${f.required ? ' *' : ''} ${
                      f.description ? `— ${escapeHtml(f.description)}` : ''
                    }
                  </label>
                  <input
                    id="rerunParam_${escapeHtml(f.name)}"
                    class="input"
                    data-rerun-param="${escapeHtml(f.name)}"
                    placeholder="${escapeHtml(f.cli_name || f.name)}"
                  />
                </div>
              `
            )
            .join('')}
        </div>`
      : '';

    // Upfront Task Guide & Instructions (`step.knowledge`)
    const knowledgeHtml = this._renderTaskGuideCard(step.knowledge, {
      keyLabel: stepKey,
      isManualOrGate: Boolean(step.is_gate || step.is_human || !step.auto_drainable),
    });
    const transitionHtml = this._renderStepTransitionCard(phase, step);

    // Scoped Repo Skill Co-Processors (`step.recommended_skills` + 7 core skills + saved `skill_reports`)
    const recSkills = Array.isArray(step.recommended_skills) ? step.recommended_skills : [];
    const recNames = new Set(recSkills.map((s) => s.skill));
    const additionalSkills = ALL_CO_PROCESSOR_SKILLS.filter((s) => !recNames.has(s.skill));
    const savedReports = Array.isArray(step.data?.skill_reports) ? step.data.skill_reports : [];

    const isFinished = step.status === 'done' || step.status === 'skipped';
    const hasLiveDetails = Boolean(step.note || linksHtml || step.completed_at);
    const formatActor = (byVal) => formatStepActor(byVal, '');
    const formatTimestamp = (iso) => {
      if (!iso) return '';
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return String(iso);
      return d.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
    };

    const resolveDepStep = (depRaw) => {
      const raw = String(depRaw || '').trim();
      if (!raw) return null;
      const [depPhaseId, depStepId] = raw.includes('.') ? raw.split('.', 2) : [phase.id, raw];
      const depPhase = (this.snapshot?.phases || []).find((p) => p.id === depPhaseId);
      const depStep = (depPhase?.steps || []).find((s) => s.id === depStepId);
      const key = `${depPhaseId}.${depStepId}`;
      return {
        key,
        name: depStep?.name || raw,
        status: depStep?.status || 'pending',
      };
    };

    const depChipsHtml =
      Array.isArray(step.depends_on) && step.depends_on.length
        ? `<div style="display:flex;flex-wrap:wrap;gap:6px">${step.depends_on
            .map(resolveDepStep)
            .filter(Boolean)
            .map((dep) => {
              const tone =
                dep.status === 'done' || dep.status === 'skipped'
                  ? 'ok'
                  : dep.status === 'blocked'
                    ? 'danger'
                    : dep.status === 'in_flight' || dep.status === 'ready'
                      ? 'active'
                      : '';
              return `<button type="button" class="mini-chip ${tone}" style="cursor:pointer" data-jump-step="${escapeHtml(
                dep.key
              )}" title="Jump to ${escapeHtml(dep.key)}">${statusIconHtml(dep.status)} ${escapeHtml(
                dep.name
              )}</button>`;
            })
            .join('')}</div>`
        : '';

    const evidenceRows = [];
    if (isFinished) {
      evidenceRows.push(
        `<div class="kv-key">Outcome</div><div class="kv-val">${step.status === 'skipped' ? 'Skipped' : 'Completed'}</div>`
      );
      if (step.by) {
        evidenceRows.push(
          `<div class="kv-key">Performed By</div><div class="kv-val">${escapeHtml(formatActor(step.by))}</div>`
        );
      }
      if (step.completed_at) {
        evidenceRows.push(
          `<div class="kv-key">Completed At</div><div class="kv-val" title="${escapeHtml(step.completed_at)}">${escapeHtml(
            formatTimestamp(step.completed_at)
          )}</div>`
        );
      }
    }
    if (step.note) {
      evidenceRows.push(
        `<div class="kv-key">${isFinished ? 'Summary' : 'Latest Update'}</div><div class="kv-val">${escapeHtml(
          step.note
        )}</div>`
      );
    }
    if (linksHtml) {
      evidenceRows.push(
        `<div class="kv-key">Artifacts &amp; Links</div><div class="kv-val">${linksHtml}</div>`
      );
    }
    if (depChipsHtml) {
      evidenceRows.push(
        `<div class="kv-key">Depends On</div><div class="kv-val">${depChipsHtml}</div>`
      );
    }

    const cardTitle = isFinished
      ? 'Completion Details'
      : hasLiveDetails
        ? 'Latest Activity'
        : 'Prerequisites';

    const evidenceCardHtml =
      evidenceRows.length > 0
        ? `
          <div class="card">
            <div class="card-title">
              <span>${cardTitle}</span>
            </div>
            <div class="kv-grid">
              ${evidenceRows.join('')}
            </div>
          </div>
        `
        : '';

    this.els.inspectorContent.innerHTML = `
      <div class="inspector-header">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap">
          <span style="font-family:var(--font-mono);font-size:11.5px;color:var(--text-muted)">
            Phase ${escapeHtml(String(phase.num))} (${escapeHtml(vMeta.text)}) · ${escapeHtml(stepKey)}
          </span>
          <span class="badge ${badge.cls}">${escapeHtml(badge.text)}</span>
        </div>
        <h3>${escapeHtml(step.name)}</h3>
      </div>

      ${rcReportCardHtml}
      ${diagHtml}
      ${remedHtml}
      ${transitionHtml}
      ${evidenceCardHtml}
      ${knowledgeHtml}

      <div class="card">
        <div class="card-title">
          <span>Step Actions</span>
        </div>

        ${specificControlsHtml}

        <!-- Universal Retry / Rerun with Dynamic Parameter Fields -->
        <div>
          <div class="field-label">
            ↻ Retry / Rerun Step${paramFields.length ? ' (with optional parameter overrides)' : ''}:
          </div>
          ${rerunParamsHtml}
          <div class="form-row">
            ${
              step.status === 'blocked' || step.status === 'running'
                ? `<button type="button" class="btn btn-primary" data-step-retry="1" title="Retries in place while keeping saved checkpoints/resources">⚡ Retry Step (Keep Checkpoint)</button>`
                : ''
            }
            <button type="button" class="btn ${step.status === 'blocked' || step.status === 'running' ? 'btn-secondary' : 'btn-primary'}" data-step-rerun="1">↻ Rerun Step</button>
          </div>
        </div>

        <!-- Universal Owner Escape Hatches -->
        <div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--border-subtle)">
          <div class="field-label">Owner Manual Override / Skip:</div>
          <div class="form-row">
            <input id="ownerOverrideNoteInput" class="input" placeholder="Audit note / skip reason..." />
            <button type="button" class="btn" data-step-complete-manual="1">✓ Mark Completed Manually</button>
            <button type="button" class="btn" data-step-skip="1">⏭ Skip Step</button>
          </div>
        </div>
      </div>
    `;
  }

  _renderRcGateRecoveryHtml(step) {
    const belowRaw = Array.isArray(step?.gate_view?.below_threshold_legs) ? step.gate_view.below_threshold_legs : [];
    const belowText = belowRaw
      .map((l) => (typeof l === 'string' ? l : l?.leg || l?.name || ''))
      .join(' | ')
      .toLowerCase();
    const authBlocked = belowText.includes('authenticator') || belowText.includes('auth');
    const ecsBlocked = belowText.includes('mrwp ecs');
    const localBlocked = belowText.includes('mrwp local');
    const anyBlocked = Boolean(step?.gate_view?.threshold_blocked || belowRaw.length > 0);
    const nature = String(step?.diagnosis?.failure_nature || '').toLowerCase();
    const authMissing = belowText.includes('no result') || belowText.includes('missing');
    const authUiRun = this.snapshot?.top_cards?.auth_ui_testing?.primary || '';

    const allOptions = [
      {
        step: 'auth_ecs_ui',
        label: '🔁 Re-verify Auth UI (auth_ecs_ui)',
        reason: 'Retried flaky/OOM Authenticator Firebase UI stage on same APK',
        title: 'Reopens auth_ecs_ui -> rc_report_generate -> rc_report_gate (keeps MRWP & APK build untouched)',
        effect: 'Re-reads the latest 444678 UI test run for the same APK, regenerates the RC report + AI triage, and reopens rc_report_gate. MRWP ECS/Local and the APK build stay untouched.',
      },
      {
        step: 'mrwp_ecs',
        label: '🔁 Re-verify MRWP ECS',
        reason: 'Retried flaky MRWP ECS stage on same RC',
        title: 'Reopens mrwp_ecs -> rc_report_generate -> rc_report_gate',
        effect: 'Re-reads the current MRWP ECS run, regenerates the RC report + AI triage, and reopens rc_report_gate. Keeps the same RC number.',
      },
      {
        step: 'mrwp_local',
        label: '🔁 Re-verify MRWP Local',
        reason: 'Retried flaky MRWP Local stage on same RC',
        title: 'Reopens mrwp_local -> rc_report_generate -> rc_report_gate',
        effect: 'Re-reads the current MRWP Local run, regenerates the RC report + AI triage, and reopens rc_report_gate. Keeps the same RC number.',
      },
      {
        step: 'auth_ecs',
        label: '🩹 Auth Patch — Reopen from auth_ecs',
        reason: 'Authenticator code patch cherry-picked; reopening from auth_ecs for new APK + UI tests',
        title: 'Reopens auth_ecs -> telemetry_verify + auth_ecs_ui -> RC report (keeps MRWP intact)',
        effect: 'Reopens auth_ecs → telemetry_verify + auth_ecs_ui → RC report to pick up a new cherry-picked Authenticator APK build. MRWP ECS/Local stay untouched.',
      },
      {
        step: 'orchestrator_health',
        label: '🚀 New RC — Reopen from orchestrator_health',
        reason: 'Broker/SDK code patch cherry-picked; reopening from orchestrator_health for RC(N+1)',
        title: 'Reopens full Phase 2 from orchestrator_health for a fresh RC(N+1) with ECS/Local parity',
        effect: 'Reopens all of Phase 2 from orchestrator_health to track a fresh RC(N+1) across MRWP ECS, MRWP Local, Authenticator APK, UI tests, and a new RC report.',
      },
    ];

    let primaryStep = null;
    let hint = '';
    if (anyBlocked) {
      if (authBlocked && !ecsBlocked && !localBlocked) {
        if (nature === 'deterministic_blocker' && !authMissing) {
          primaryStep = 'auth_ecs';
          hint = 'MRWP ECS & Local are ≥90% (safe to proceed). After cherry-picking the Authenticator fix, reopen from auth_ecs to pick up the new APK + UI tests.';
        } else {
          primaryStep = 'auth_ecs_ui';
          hint = `MRWP ECS & Local are ≥90% (safe to proceed). Retry the failed stage on Authenticator UI ${authUiRun || '444678'} in Azure DevOps, then click below to re-verify (no build ID needed).`;
        }
      } else if (ecsBlocked || localBlocked) {
        if (nature === 'deterministic_blocker') {
          primaryStep = 'orchestrator_health';
          hint = 'After cherry-picking the Broker/SDK fix and triggering RC(N+1) on Release Orchestrator, reopen from orchestrator_health for full ECS/Local parity.';
        } else {
          primaryStep = ecsBlocked ? 'mrwp_ecs' : 'mrwp_local';
          hint = `Retry the failed stage on ${ecsBlocked ? 'MRWP ECS' : 'MRWP Local'} in Azure DevOps, then click below to re-verify on the same RC (no build ID needed).`;
        }
      }
    }

    const renderBtn = (opt, isPrimary = false) => `
      <button
        type="button"
        class="btn ${isPrimary ? 'btn-primary' : ''} btn-sm"
        data-rc-recover-step="${escapeHtml(opt.step)}"
        data-rc-recover-reason="${escapeHtml(opt.reason)}"
        title="${escapeHtml(opt.title)}"
      >${escapeHtml(opt.label)}</button>
    `;

    const primaryOpt = primaryStep ? allOptions.find((o) => o.step === primaryStep) : null;
    const secondaryOpts = allOptions.filter((o) => o.step !== primaryStep);

    const primaryBlock = primaryOpt
      ? `
        <div style="margin-bottom:8px">
          <div class="field-label" style="color:#7dd3fc">Recommended Recovery Action</div>
          <div class="toolbar-hint" style="margin-bottom:8px">${escapeHtml(hint)}</div>
          <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
            ${renderBtn(primaryOpt, true)}
            ${
              primaryOpt.step === 'auth_ecs_ui'
                ? `<button type="button" class="btn btn-sm" data-queue-auth-ui="1" title="Queues pipeline 444678 on the RC working branch with Resources -> authenticatorBuild automatically pinned to your RC APK">🚀 Queue Auth UI Tests (444678) for RC APK</button>`
                : ''
            }
          </div>
          <div class="toolbar-hint" style="margin-top:6px">
            <strong>What this does:</strong> ${escapeHtml(primaryOpt.effect)}
            ${
              primaryOpt.step === 'auth_ecs_ui'
                ? ' Need to run a new 444678 build with a YAML/test fix on the working-release branch? Click <strong>🚀 Queue Auth UI Tests (444678)</strong> so ADO automatically pins your exact RC APK.'
                : ''
            }
          </div>
        </div>
      `
      : '';

    const summaryLabel = primaryOpt
      ? 'Other recovery options (code patch / other legs)'
      : 'Need to re-verify a leg or reopen Phase 2 for a code patch?';

    return `
      <div style="margin-top:12px;padding-top:12px;border-top:1px solid var(--border-subtle)">
        ${primaryBlock}
        <details style="margin-top:6px">
          <summary style="cursor:pointer;font-size:12px;color:var(--text-secondary);user-select:none">
            ${escapeHtml(summaryLabel)}
          </summary>
          <div style="display:flex;flex-direction:column;gap:8px;margin-top:8px">
            ${secondaryOpts
              .map(
                (o) => `
                  <div>
                    ${renderBtn(o, false)}
                    <div class="toolbar-hint" style="margin-top:3px">${escapeHtml(o.effect)}</div>
                  </div>
                `
              )
              .join('')}
          </div>
        </details>
      </div>
    `;
  }

  renderRcReportTab() {
    const pane = this.els.rcReportPane;
    if (!pane) return;
    const reports = Array.isArray(this.snapshot?.rc_reports) ? this.snapshot.rc_reports : [];
    if (reports.length === 0) {
      const emptyKey = `empty:${this.activeReleaseId || ''}`;
      if (this._lastRcReportRenderKey === emptyKey && pane.querySelector('[data-rc-jump-step]')) {
        return;
      }
      this._lastRcReportRenderKey = emptyKey;
      pane.innerHTML = `
        <div class="journal-pane">
          <div class="card">
            <div class="card-title"><span>📄 RC Verification Report</span></div>
            <p style="margin:0 0 12px;color:var(--text-secondary);font-size:13px">
              No RC verification report has been generated for this release yet. Complete Phase 2
              (<code>build_verify.rc_report_generate</code>) to generate the consolidated MRWP ECS,
              MRWP Local, Authenticator ECS, and telemetry report.
            </p>
            <button type="button" class="btn btn-primary btn-sm" data-rc-jump-step="build_verify.rc_report_generate">
              Go to Phase 2 · Generate RC Report →
            </button>
          </div>
        </div>
      `;
      return;
    }

    const picked =
      reports.find((r) => normalizeReportHref(r.url) === normalizeReportHref(this.selectedRcReportUrl)) ||
      reports[0];
    const targetUrl = normalizeReportHref(picked.url) || picked.url;
    this.selectedRcReportUrl = targetUrl;
    const verToken = picked.content_sha256 || picked.generated_at || '';
    const sep = targetUrl.includes('?') ? '&' : '?';
    const iframeUrl = verToken ? `${targetUrl}${sep}_v=${encodeURIComponent(String(verToken))}` : targetUrl;

    const p2 = (this.snapshot?.phases || []).find((p) => p.id === 'build_verify');
    const gate = (p2?.steps || []).find((s) => s.id === 'rc_report_gate');
    const showGateJump = Boolean(gate && gate.status !== 'done' && gate.status !== 'skipped');

    const renderKey = JSON.stringify({
      release: this.activeReleaseId || '',
      iframeUrl,
      showGateJump,
      reports: reports.map((r) => [r.rc, r.url, r.content_sha256 || r.generated_at || '']),
    });
    if (this._lastRcReportRenderKey === renderKey && document.getElementById('rcReportTabFrame')) {
      return;
    }
    this._lastRcReportRenderKey = renderKey;

    const selectHtml =
      reports.length > 1
        ? `<select id="rcReportTabSelect" class="input" style="width:auto;min-width:170px;padding:5px 10px;font-size:12.5px" aria-label="Select RC report version">
            ${reports
              .map((r) => {
                const u = normalizeReportHref(r.url) || r.url;
                const sel = u === targetUrl ? 'selected' : '';
                return `<option value="${escapeHtml(u)}" ${sel}>${escapeHtml(r.label || `RC${r.rc ?? ''}`)}</option>`;
              })
              .join('')}
          </select>`
        : '';

    const metaParts = [];
    if (picked.generated_at) metaParts.push(`Generated ${formatDateTime(picked.generated_at)}`);
    if (picked.subject) metaParts.push(picked.subject);

    pane.innerHTML = `
      <div class="rc-report-toolbar">
        <div class="rc-report-toolbar-meta">
          <div class="rc-report-toolbar-title">📄 ${escapeHtml(picked.label || 'RC Verification Report')}</div>
          <div class="toolbar-hint">${escapeHtml(metaParts.join(' · ') || 'Rendered locally from ~/android-release-reports/')}</div>
        </div>
        <div class="rc-report-toolbar-actions">
          ${selectHtml}
          <button id="rcReportRunTriageBtn" type="button" class="btn btn-ai btn-sm" title="Run Copilot AI Failure Triage across Local, ECS, and Authenticator">✨ Run AI Failure Triage</button>
          ${
            showGateJump
              ? `<button type="button" class="btn btn-primary btn-sm" data-rc-jump-step="build_verify.rc_report_gate">Go to RC Quality Gate →</button>`
              : ''
          }
        </div>
      </div>
      <div id="rcReportTriageBanner" class="hidden" style="display:flex;align-items:center;gap:8px;padding:10px 18px;background:rgba(99,102,241,0.14);border-bottom:1px solid rgba(99,102,241,0.35);color:#e2e8f0;font-size:12.5px">
        <span class="btn-spinner" aria-hidden="true"></span>
        <span>Running Copilot AI Failure Triage across MRWP Local, MRWP ECS, and Authenticator ECS (typically 15–30s)…</span>
      </div>
      <iframe id="rcReportTabFrame" class="rc-report-tab-frame" title="${escapeHtml(
        picked.label || 'RC Verification Report'
      )}" src="${escapeHtml(iframeUrl)}"></iframe>
    `;
    const frame = document.getElementById('rcReportTabFrame');
    if (frame) {
      frame.addEventListener('load', () => this._applyDarkThemeToReportFrame(frame));
    }
  }

  _applyDarkThemeToReportFrame(frame) {
    try {
      const doc = frame?.contentDocument;
      if (!doc || !doc.head || doc.getElementById('console-dark-theme')) return;
      const style = doc.createElement('style');
      style.id = 'console-dark-theme';
      style.textContent = `
        html, body {
          background: #0b0f19 !important;
          color: #f1f5f9 !important;
          color-scheme: dark;
        }
        .rc-report-shell {
          max-width: 960px !important;
          background: rgba(22, 31, 51, 0.72) !important;
          border: 1px solid #26334d !important;
          box-shadow: 0 8px 28px rgba(0, 0, 0, 0.35) !important;
          color: #f1f5f9 !important;
        }
        .rc-report-shell > div[style*="max-width:720px"] {
          max-width: 100% !important;
          color: #f1f5f9 !important;
        }
        /* Banner header */
        table[style*="background:#0b5cad"] {
          background: linear-gradient(135deg, #0c4a6e, #1e3a8a) !important;
          border: 1px solid rgba(56, 189, 248, 0.25) !important;
        }
        /* Cards & inner surfaces */
        [style*="background:#ffffff"],
        [style*="background:#fff"],
        [style*="background:#F8FAFC"],
        [style*="background:#f8fafc"],
        [style*="background:#f9fafb"] {
          background: rgba(17, 24, 39, 0.78) !important;
          color: #f1f5f9 !important;
        }
        table[style*="border:1px solid #e4e7ec"] {
          background: rgba(17, 24, 39, 0.65) !important;
          border-color: #26334d !important;
        }
        [style*="border-color:#e4e7ec"],
        [style*="border:1px solid #e4e7ec"],
        [style*="border-top:1px solid #eef0f3"],
        [style*="border-right:1px solid #eef0f3"],
        [style*="border:1px solid #eef0f3"] {
          border-color: #26334d !important;
        }
        /* Status-tinted boxes & chips */
        [style*="background:#fef3f2"],
        [style*="background:#FEF3F2"] {
          background: rgba(248, 113, 113, 0.12) !important;
          border-color: rgba(248, 113, 113, 0.35) !important;
          color: #fecaca !important;
        }
        [style*="background:#fffaeb"] {
          background: rgba(251, 191, 36, 0.12) !important;
          border-color: rgba(251, 191, 36, 0.35) !important;
          color: #fde68a !important;
        }
        [style*="background:#ecfdf3"] {
          background: rgba(52, 211, 153, 0.12) !important;
          border-color: rgba(52, 211, 153, 0.35) !important;
          color: #a7f3d0 !important;
        }
        [style*="background:#eef4ff"] {
          background: rgba(56, 189, 248, 0.16) !important;
          color: #7dd3fc !important;
        }
        [style*="background:#eef0f3"] {
          background: rgba(148, 163, 184, 0.16) !important;
          color: #cbd5e1 !important;
        }
        /* Neutral text remapping */
        [style*="color:#101828"],
        [style*="color:#1d2939"],
        [style*="color:#1D2939"] {
          color: #f1f5f9 !important;
        }
        [style*="color:#344054"] {
          color: #e2e8f0 !important;
        }
        [style*="color:#475467"],
        [style*="color:#667085"] {
          color: #94a3b8 !important;
        }
        [style*="color:#98a2b3"] {
          color: #64748b !important;
        }
        /* Semantic status colors tuned for dark surfaces */
        [style*="color:#067647"],
        [style*="color:#12b76a"] {
          color: #34d399 !important;
        }
        [style*="color:#b54708"] {
          color: #fbbf24 !important;
        }
        [style*="color:#b42318"],
        [style*="color:#7A271A"] {
          color: #f87171 !important;
        }
        /* Links & inline code */
        a,
        a[style*="color:#0b5cad"],
        a[style*="color:#175CD3"] {
          color: #38bdf8 !important;
        }
        a:hover {
          color: #7dd3fc !important;
        }
        code {
          background: rgba(148, 163, 184, 0.18) !important;
          color: #e2e8f0 !important;
        }
        /* Scrollbars */
        ::-webkit-scrollbar { width: 8px; height: 8px; }
        ::-webkit-scrollbar-track { background: #0b0f19; }
        ::-webkit-scrollbar-thumb { background: #26334d; border-radius: 4px; }
        ::-webkit-scrollbar-thumb:hover { background: #334155; }
      `;
      doc.head.appendChild(style);
    } catch {
      // Best-effort theme injection; report still renders cleanly if unavailable.
    }
  }

  openReportModal({ url, title = 'RC Verification Report', reports = null } = {}) {
    const resolvedUrl = normalizeReportHref(url);
    if (!resolvedUrl) return;
    const list = Array.isArray(reports) && reports.length
      ? reports
      : (Array.isArray(this.snapshot?.rc_reports) ? this.snapshot.rc_reports : []);
    const isRcReport = list.some((r) => normalizeReportHref(r.url) === resolvedUrl) || /-rc\d*-verification-report\.html/i.test(resolvedUrl);
    if (isRcReport && this.els.rcReportPane) {
      this.selectedRcReportUrl = resolvedUrl;
      this.setSubTab('rc_report');
      return;
    }

    const modal = document.getElementById('rcReportModal');
    const frame = document.getElementById('rcReportFrame');
    const titleEl = document.getElementById('rcReportModalTitle');
    const selectEl = document.getElementById('rcReportModalSelect');
    const openTabEl = document.getElementById('rcReportOpenTabLink');
    const metaEl = document.getElementById('rcReportMeta');
    const jumpGateBtn = document.getElementById('rcReportJumpGateBtn');
    if (!modal || !frame) {
      window.open(resolvedUrl, '_blank', 'noopener,noreferrer');
      return;
    }

    this._activeReportModalList = list;

    const setReport = (targetUrl, targetTitle, entry = null) => {
      const normalized = normalizeReportHref(targetUrl) || targetUrl;
      if (titleEl) titleEl.textContent = targetTitle || entry?.label || 'RC Verification Report';
      if (openTabEl) openTabEl.href = normalized;
      frame.src = normalized;
      if (metaEl) {
        const parts = [];
        if (entry?.generated_at) parts.push(`Generated ${formatDateTime(entry.generated_at)}`);
        if (entry?.subject) parts.push(entry.subject);
        metaEl.textContent = parts.join(' · ') || 'Rendered locally from ~/android-release-reports/';
      }
    };

    const matched = list.find((r) => normalizeReportHref(r.url) === resolvedUrl) || null;
    if (selectEl) {
      if (list.length > 1 && matched) {
        selectEl.innerHTML = list
          .map((r) => `<option value="${escapeHtml(r.url)}">${escapeHtml(r.label || `RC${r.rc ?? ''}`)}</option>`)
          .join('');
        selectEl.value = matched.url;
        selectEl.classList.remove('hidden');
      } else {
        selectEl.classList.add('hidden');
        selectEl.innerHTML = '';
      }
    }

    // Show "Go to RC Quality Gate" shortcut when Phase 2 rc_report_gate is open/ready
    if (jumpGateBtn) {
      const p2 = (this.snapshot?.phases || []).find((p) => p.id === 'build_verify');
      const gate = (p2?.steps || []).find((s) => s.id === 'rc_report_gate');
      const canJump = Boolean(gate && gate.status !== 'done' && gate.status !== 'skipped' && this.selectedKey !== 'build_verify.rc_report_gate');
      jumpGateBtn.classList.toggle('hidden', !canJump);
    }

    setReport(resolvedUrl, title, matched);
    modal.classList.remove('hidden');
  }

  closeReportModal() {
    const modal = document.getElementById('rcReportModal');
    const frame = document.getElementById('rcReportFrame');
    if (modal) modal.classList.add('hidden');
    if (frame) frame.src = 'about:blank';
  }

  /* ---------------- RPC Actions & Scoped Skill Runner ---------------- */

  _setInspectorBusy(busy, label = '', triggerBtn = null) {
    const container = this.els.inspectorContent;
    if (!container) return;
    const existing = container.querySelector('.action-busy-bar');
    if (existing) existing.remove();

    const actionSelector =
      'button[data-gate-rerun], button[data-gate-attest], button[data-gate-resolve], button[data-open-set-ccd], button[data-step-drain-now], button[data-step-retry], button[data-step-rerun], button[data-rc-recover-step], button[data-queue-auth-ui], button[data-step-approve-gate], button[data-step-deny-gate], button[data-step-preview-gate], button[data-step-preview-write], button[data-step-execute-write], button[data-step-record-human], button[data-step-complete-manual], button[data-step-skip]';
    for (const btn of container.querySelectorAll(actionSelector)) {
      btn.disabled = Boolean(busy);
    }

    if (busy) {
      const bar = document.createElement('div');
      bar.className = 'action-busy-bar';
      bar.setAttribute('role', 'status');
      bar.setAttribute('aria-live', 'polite');
      bar.innerHTML = `<span class="btn-spinner" aria-hidden="true"></span><span>${escapeHtml(
        label || 'Running action…'
      )}</span>`;
      container.prepend(bar);
    }

    if (triggerBtn && triggerBtn.isConnected) {
      if (busy) {
        if (!triggerBtn.dataset.origHtml) {
          triggerBtn.dataset.origHtml = triggerBtn.innerHTML;
        }
        triggerBtn.classList.add('is-loading');
        triggerBtn.disabled = true;
        triggerBtn.innerHTML = `<span class="btn-spinner" aria-hidden="true"></span> ${escapeHtml(
          label || 'Running…'
        )}`;
      } else if (triggerBtn.dataset.origHtml) {
        triggerBtn.innerHTML = triggerBtn.dataset.origHtml;
        delete triggerBtn.dataset.origHtml;
        triggerBtn.classList.remove('is-loading');
        triggerBtn.disabled = false;
      }
    }
  }

  setOutputConsoleOpen(open) {
    this.outputConsoleOpen = Boolean(open);
    if (this.els.outputConsoleBody) {
      this.els.outputConsoleBody.classList.toggle('hidden', !this.outputConsoleOpen);
    }
    if (this.els.outputConsoleToggleBtn) {
      this.els.outputConsoleToggleBtn.textContent = this.outputConsoleOpen ? '▾' : '▴';
    }
    if (this.els.outputConsoleBar) {
      this.els.outputConsoleBar.setAttribute('aria-expanded', String(this.outputConsoleOpen));
    }
    if (this.outputConsoleOpen && this.els.outputConsoleBody) {
      this.els.outputConsoleBody.scrollTop = this.els.outputConsoleBody.scrollHeight;
    }
  }

  renderOutputConsole() {
    const logs = this.operationLogs || [];
    if (this.els.outputConsoleCount) {
      this.els.outputConsoleCount.textContent = String(logs.length);
    }
    if (this.els.outputConsolePreview) {
      const latest = logs[logs.length - 1];
      this.els.outputConsolePreview.textContent = latest
        ? `${latest.message}${latest.detail ? ` — ${latest.detail}` : ''}`
        : 'Idle — operations and results will stream here live.';
    }
    if (!this.els.outputConsoleBody) return;
    if (logs.length === 0) {
      this.els.outputConsoleBody.innerHTML =
        '<div style="color:var(--text-muted)">No operations logged yet. Trigger a rerun, drain, or AI triage to watch live progress here.</div>';
      return;
    }
    this.els.outputConsoleBody.innerHTML = logs
      .map((entry) => {
        const t = entry.at ? new Date(entry.at).toLocaleTimeString([], { hour12: false }) : '';
        const lvl = ['ok', 'warn', 'error'].includes(entry.level) ? entry.level : 'info';
        const det = entry.detail ? `<span class="output-log-detail">— ${escapeHtml(entry.detail)}</span>` : '';
        return `
          <div class="output-log-line ${lvl}">
            <span class="output-log-time">${escapeHtml(t)}</span>
            <span class="output-log-src">[${escapeHtml(entry.source || 'log')}]</span>
            <span class="output-log-msg">${escapeHtml(entry.message)}${det}</span>
          </div>
        `;
      })
      .join('');
    if (this.outputConsoleOpen) {
      this.els.outputConsoleBody.scrollTop = this.els.outputConsoleBody.scrollHeight;
    }
  }

  async runAction(method, params = {}, successToast = null, { triggerBtn = null, busyLabel = null } = {}) {
    if (!this.activeReleaseId || this.actionBusy) return null;
    const label = busyLabel || `Running ${method.replace(/_/g, ' ')}…`;
    if (['rerun_step', 'drain', 'verify_readiness', 'execute_write', 'approve_gate'].includes(method)) {
      this.setOutputConsoleOpen(true);
    }
    this.actionBusy = true;
    this.runningStepKey =
      method === 'rerun_step' && params?.phase && params?.step ? `${params.phase}.${params.step}` : null;
    this.renderHeader();
    if (this.runningStepKey) this.renderBoard();
    this._setInspectorBusy(true, label, triggerBtn);
    try {
      const res = await this.fetchJson(`/api/releases/${encodeURIComponent(this.activeReleaseId)}/action`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ method, ...params }),
      });

      if (res.snapshot) {
        await saveCachedSnapshot(res.snapshot);
        this._applySnapshot(res.snapshot, { preserveSelection: true });
      }

      if (res.ok === false) {
        const msg = res.error || res.result?.error || res.preview?.error || `${method} reported an issue`;
        showToast(msg, 'danger', 5000);
      } else if (successToast) {
        showToast(successToast, 'ok');
      }
      return res;
    } catch (err) {
      showToast(`${method} failed: ${err.message}`, 'danger', 5000);
      return null;
    } finally {
      const hadRunningStep = Boolean(this.runningStepKey);
      this.actionBusy = false;
      this.runningStepKey = null;
      this._setInspectorBusy(false, '', triggerBtn);
      this.renderHeader();
      if (hadRunningStep) this.renderBoard();
    }
  }

  async runScopedSkill({ skill = '', prompt = '', phase = '', step = '' }) {
    if (!this.els.acpLog || !this.els.acpDrawerSendBtn || !this.els.acpActiveSkill) {
      return;
    }
    this.openAiDrawer();
    if (!this.activeReleaseId || this.skillStreaming) return;
    this.skillStreaming = true;
    this.els.acpDrawerSendBtn.disabled = true;

    const thread = this._getCopilotThread();
    const ctx = this._buildCopilotContext();
    const shouldAttachContext = !thread.sessionId || thread.lastContextKey !== ctx.contextKey;
    const contextSummary = shouldAttachContext ? ctx.summary : '';
    const effectiveSkill = skill || (!thread.sessionId ? 'release-orchestrator' : '');
    const selectedModel = this.els.acpModelSelect?.value || null;
    const modelId = selectedModel && selectedModel !== 'auto' ? selectedModel : null;

    const displayPrompt = skill ? `/${skill}${prompt ? ` ${prompt}` : ''}` : prompt;
    const label = effectiveSkill ? `/${effectiveSkill}` : 'Copilot';
    this.els.acpActiveSkill.textContent = `Running ${label}…`;

    if (!thread.messages.length) {
      thread.title = (prompt || displayPrompt || 'Session').replace(/\s+/g, ' ').trim().slice(0, 48);
    }
    thread.updatedAt = new Date().toISOString();
    thread.messages.push({
      role: 'user',
      text: displayPrompt,
      contextLabel: shouldAttachContext ? ctx.badgeText : '',
    });
    const assistantMsg = {
      role: 'assistant',
      text: '',
      tools: [],
      modelId: modelId || selectedModel || '',
      streaming: true,
    };
    thread.messages.push(assistantMsg);
    this._persistCopilotThreads();
    this._renderCopilotThread();

    try {
      const res = await fetch(`/api/releases/${encodeURIComponent(this.activeReleaseId)}/skill-run`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          skill: effectiveSkill,
          prompt,
          phase,
          step,
          sessionId: thread.sessionId,
          modelId,
          contextSummary,
        }),
      });

      if (!res.ok || !res.body) {
        const errObj = await res.json().catch(() => ({}));
        throw new Error(errObj.error || `HTTP ${res.status}`);
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = '';

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });

        let sep;
        while ((sep = buf.indexOf('\n\n')) !== -1) {
          const block = buf.slice(0, sep);
          buf = buf.slice(sep + 2);
          let evtName = 'message';
          let dataStr = '';
          for (const line of block.split('\n')) {
            if (line.startsWith('event:')) evtName = line.slice(6).trim();
            else if (line.startsWith('data:')) dataStr += line.slice(5).trim();
          }
          if (!dataStr) continue;
          const payload = JSON.parse(dataStr);

          if (evtName === 'started') {
            if (payload.sessionId) thread.sessionId = payload.sessionId;
            if (payload.modelId) assistantMsg.modelId = payload.modelId;
            thread.lastContextKey = ctx.contextKey;
            this._renderCopilotThread();
          } else if (evtName === 'session_switched' && payload.sessionId) {
            thread.sessionId = payload.sessionId;
          } else if (evtName === 'chunk') {
            assistantMsg.text += payload.text || '';
            this._renderCopilotThread();
          } else if (evtName === 'tool_call') {
            assistantMsg.tools.push({
              id: payload.toolCallId,
              title: payload.title || 'tool',
              status: payload.status || 'running',
            });
            this._renderCopilotThread();
          } else if (evtName === 'tool_call_update') {
            const found = assistantMsg.tools.find((t) => t.id === payload.toolCallId);
            if (found && payload.status) found.status = payload.status;
            this._renderCopilotThread();
          } else if (evtName === 'done') {
            assistantMsg.streaming = false;
            if (payload.reportUrl) {
              assistantMsg.text += `\n\n**[📄 Open Generated HTML Report](${window.location.origin}${payload.reportUrl})**`;
            }
            this._renderCopilotThread();
            if (payload.snapshot) {
              await saveCachedSnapshot(payload.snapshot);
              this._applySnapshot(payload.snapshot, { preserveSelection: true });
            }
            this.els.acpActiveSkill.textContent = 'Idle';
          } else if (evtName === 'error') {
            assistantMsg.streaming = false;
            assistantMsg.text += `\n\n> **Error:** ${payload.message || 'Copilot request failed'}`;
            this._renderCopilotThread();
            this.els.acpActiveSkill.textContent = 'Error';
          }
        }
      }
    } catch (err) {
      assistantMsg.streaming = false;
      assistantMsg.text = `> **Error:** ${err.message}`;
      this._renderCopilotThread();
      this.els.acpActiveSkill.textContent = 'Error';
    } finally {
      assistantMsg.streaming = false;
      thread.updatedAt = new Date().toISOString();
      this._persistCopilotThreads();
      this.skillStreaming = false;
      this.els.acpDrawerSendBtn.disabled = false;
    }
  }

  /* ---------------- New Release Modal ---------------- */

  openNewReleaseModal() {
    this.els.initReleaseError.classList.add('hidden');
    this.els.initReleaseProgress.classList.add('hidden');
    if (this.els.initReconcileCcdCheck) this.els.initReconcileCcdCheck.checked = true;
    const allCands = this.candidates || [];
    const recIdx = Math.max(
      0,
      allCands.findIndex((c) => c.recommended)
    );
    const cands = allCands.slice(recIdx, recIdx + 2);
    const defaultCand = cands[0] || null;

    if (defaultCand?.ccd) {
      this.els.initCcdInput.value = defaultCand.ccd;
    } else {
      const now = new Date();
      this.els.initCcdInput.value = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(
        now.getDate()
      ).padStart(2, '0')}`;
    }

    this.els.releaseCandidatesGrid.innerHTML = cands.length
      ? cands
          .map(
            (c, idx) => `
              <button
                type="button"
                class="candidate-card ${c.ccd === this.els.initCcdInput.value ? 'selected' : ''}"
                data-pick-ccd="${escapeHtml(c.ccd || '')}"
              >
                <div style="display:flex;justify-content:space-between;align-items:center;gap:6px">
                  <strong style="font-family:var(--font-mono)">${escapeHtml(c.ccd || c.release_id)}</strong>
                  ${idx === 0 ? '<span class="mini-chip ok">Default</span>' : '<span class="mini-chip">Next Month</span>'}
                </div>
                <div style="font-size:11.5px;color:var(--text-secondary);margin-top:3px">
                  ${escapeHtml(c.ship_label || c.label || '')} · ${escapeHtml(c.ccd_pretty || `CCD ${c.ccd || ''}`)}
                </div>
              </button>
            `
          )
          .join('')
      : `<div class="toolbar-hint">Pick a Code Complete Day (YYYY-MM-DD) below.</div>`;

    this.els.newReleaseModal.classList.remove('hidden');
  }

  closeNewReleaseModal() {
    if (this.initInProgress) return;
    this.els.newReleaseModal.classList.add('hidden');
  }

  /* ---------------- Change / Reconcile CCD Modal ---------------- */

  openSetCcdModal() {
    const snap = this.snapshot;
    if (!snap || !this.els.setCcdModal) return;
    this.els.setCcdError.classList.add('hidden');
    this.els.setCcdProgress.classList.add('hidden');
    this.els.setCcdDefaultCheck.checked = false;
    this.els.setCcdInput.disabled = false;
    if (this.els.setCcdPickerBtn) this.els.setCcdPickerBtn.disabled = false;
    this.els.setCcdInput.value = snap.ccd || '';
    this.els.setCcdReasonInput.value = snap.ccd_conflict
      ? `Reconcile pipeline 3155 override (${snap.ccd_conflict}) with planned CCD ${snap.ccd}`
      : 'Update Code Complete Day in Release Console';

    const conflictHtml = snap.ccd_conflict
      ? ` · <strong style="color:var(--warning)">Pipeline 3155 override: ${escapeHtml(snap.ccd_conflict)}</strong>`
      : '';
    this.els.setCcdContextBanner.innerHTML =
      `Release <code>${escapeHtml(snap.release_id)}</code> · Current CCD: <strong>${escapeHtml(
        snap.ccd || 'unset'
      )}</strong> (${escapeHtml(snap.ccd_source || 'default')})${conflictHtml}`;

    this.els.setCcdModal.classList.remove('hidden');
  }

  closeSetCcdModal() {
    if (this.setCcdInProgress) return;
    this.els.setCcdModal?.classList.add('hidden');
  }

  async _runSetCcd() {
    if (this.setCcdInProgress || !this.activeReleaseId) return;
    const useDefault = Boolean(this.els.setCcdDefaultCheck.checked);
    const dateVal = this.els.setCcdInput.value.trim();
    const reason = this.els.setCcdReasonInput.value.trim();

    if (!reason) {
      this.els.setCcdError.textContent = 'An audit reason is required.';
      this.els.setCcdError.classList.remove('hidden');
      return;
    }
    if (!useDefault && !/^\d{4}-\d{2}-\d{2}$/.test(dateVal)) {
      this.els.setCcdError.textContent = 'Enter a valid YYYY-MM-DD date or check "Reset to default".';
      this.els.setCcdError.classList.remove('hidden');
      return;
    }

    this.setCcdInProgress = true;
    this.els.setCcdError.classList.add('hidden');
    this.els.setCcdProgressText.textContent = 'Writing CCD override to ADO Pipeline 3155 and refreshing Entry Gate…';
    this.els.setCcdProgress.classList.remove('hidden');
    this.els.setCcdConfirmBtn.disabled = true;
    this.els.setCcdCancelBtn.disabled = true;
    this.els.setCcdCloseBtn.disabled = true;
    this.els.setCcdInput.disabled = true;
    this.els.setCcdDefaultCheck.disabled = true;
    if (this.els.setCcdPickerBtn) this.els.setCcdPickerBtn.disabled = true;

    try {
      const res = await this.fetchJson(`/api/releases/${encodeURIComponent(this.activeReleaseId)}/action`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          method: 'set_ccd',
          date: useDefault ? undefined : dateVal,
          default: useDefault,
          reason,
          confirm: true,
        }),
      });
      if (res.ok === false) {
        const errMsg = res.error || res.result?.message || res.result?.error || 'Failed to update CCD on Pipeline 3155.';
        this.els.setCcdError.textContent = errMsg;
        this.els.setCcdError.classList.remove('hidden');
        return;
      }
      if (res.snapshot) {
        this._applySnapshot(res.snapshot, { preserveSelection: true });
        await saveCachedSnapshot(res.snapshot).catch(() => {});
      }
      this.setCcdInProgress = false;
      this.closeSetCcdModal();
      showToast(`CCD updated to ${res.snapshot?.ccd || dateVal} on Pipeline 3155`);
    } catch (err) {
      this.els.setCcdError.textContent = err.message;
      this.els.setCcdError.classList.remove('hidden');
    } finally {
      this.setCcdInProgress = false;
      this.els.setCcdProgress.classList.add('hidden');
      this.els.setCcdConfirmBtn.disabled = false;
      this.els.setCcdCancelBtn.disabled = false;
      this.els.setCcdCloseBtn.disabled = false;
      this.els.setCcdDefaultCheck.disabled = false;
      const isDef = Boolean(this.els.setCcdDefaultCheck.checked);
      this.els.setCcdInput.disabled = isDef;
      if (this.els.setCcdPickerBtn) this.els.setCcdPickerBtn.disabled = isDef;
    }
  }

  /* ---------------- Event Listeners ---------------- */

  _wireEvents() {
    this.els.releaseList.addEventListener('click', (e) => {
      const card = e.target.closest('[data-select-release]');
      if (!card) return;
      this.onSelectReleaseView?.();
      this.selectRelease(card.dataset.selectRelease);
    });

    this.els.newReleaseQuickBtn.addEventListener('click', () => this.openNewReleaseModal());
    this.els.emptyCreateReleaseBtn.addEventListener('click', () => this.openNewReleaseModal());
    this.els.newReleaseCloseBtn.addEventListener('click', () => this.closeNewReleaseModal());
    this.els.newReleaseCancelBtn.addEventListener('click', () => this.closeNewReleaseModal());
    this.els.newReleaseModal.addEventListener('click', (e) => {
      if (e.target === this.els.newReleaseModal) this.closeNewReleaseModal();
    });

    this.els.changeCcdBtn?.addEventListener('click', () => this.openSetCcdModal());
    this.els.setCcdCloseBtn?.addEventListener('click', () => this.closeSetCcdModal());
    this.els.setCcdCancelBtn?.addEventListener('click', () => this.closeSetCcdModal());
    this.els.setCcdModal?.addEventListener('click', (e) => {
      if (e.target === this.els.setCcdModal) this.closeSetCcdModal();
    });
    this.els.setCcdDefaultCheck?.addEventListener('change', () => {
      const isDef = Boolean(this.els.setCcdDefaultCheck.checked);
      this.els.setCcdInput.disabled = isDef;
      if (this.els.setCcdPickerBtn) this.els.setCcdPickerBtn.disabled = isDef;
      this.els.setCcdPreviewBox.classList.add('hidden');
    });
    this.els.setCcdPickerBtn?.addEventListener('click', () => {
      if (this.setCcdInProgress || this.els.setCcdDefaultCheck.checked || !this.els.setCcdDatePicker) return;
      const cur = this.els.setCcdInput.value.trim();
      if (/^\d{4}-\d{2}-\d{2}$/.test(cur)) this.els.setCcdDatePicker.value = cur;
      if (typeof this.els.setCcdDatePicker.showPicker === 'function') {
        this.els.setCcdDatePicker.showPicker();
      } else {
        this.els.setCcdDatePicker.click();
      }
    });
    this.els.setCcdDatePicker?.addEventListener('change', () => {
      const picked = this.els.setCcdDatePicker.value;
      if (!picked) return;
      this.els.setCcdInput.value = picked;
      this.els.setCcdPreviewBox.classList.add('hidden');
    });
    this.els.setCcdForm?.addEventListener('submit', (e) => {
      e.preventDefault();
      this._runSetCcd();
    });

    this.els.releaseCandidatesGrid.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-pick-ccd]');
      if (!btn || this.initInProgress) return;
      if (btn.dataset.pickCcd) this.els.initCcdInput.value = btn.dataset.pickCcd;
      for (const el of this.els.releaseCandidatesGrid.querySelectorAll('.candidate-card')) {
        el.classList.toggle('selected', el === btn);
      }
    });

    this.els.initCcdInput.addEventListener('input', () => {
      const chosen = this.els.initCcdInput.value.trim();
      for (const el of this.els.releaseCandidatesGrid.querySelectorAll('.candidate-card')) {
        el.classList.toggle('selected', el.dataset.pickCcd === chosen);
      }
    });

    this.els.initCcdPickerBtn?.addEventListener('click', () => {
      if (this.initInProgress || !this.els.initCcdDatePicker) return;
      const cur = this.els.initCcdInput.value.trim();
      if (/^\d{4}-\d{2}-\d{2}$/.test(cur)) this.els.initCcdDatePicker.value = cur;
      if (typeof this.els.initCcdDatePicker.showPicker === 'function') {
        this.els.initCcdDatePicker.showPicker();
      } else {
        this.els.initCcdDatePicker.click();
      }
    });

    this.els.initCcdDatePicker?.addEventListener('change', () => {
      const picked = this.els.initCcdDatePicker.value;
      if (!picked) return;
      this.els.initCcdInput.value = picked;
      this.els.initCcdInput.dispatchEvent(new Event('input', { bubbles: true }));
    });

    this.els.newReleaseForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (this.initInProgress) return;
      const ccd = this.els.initCcdInput.value.trim();
      if (!ccd) return;

      let detectedTz;
      try {
        detectedTz = Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;
      } catch {
        detectedTz = undefined;
      }

      this.initInProgress = true;
      const reconcileCcd = Boolean(this.els.initReconcileCcdCheck?.checked);
      this.els.initReleaseError.classList.add('hidden');
      this.els.initReleaseProgressText.textContent = reconcileCcd
        ? `Initializing ${ccd}, reconciling Pipeline 3155, and running Entry Gate checks…`
        : `Initializing ${ccd} and running Entry Gate checks (ADO, Agency MCP, M365, Teams, ADX, IcM, Play Console)…`;
      this.els.initReleaseProgress.classList.remove('hidden');
      this.els.newReleaseSubmitBtn.disabled = true;
      this.els.newReleaseSubmitBtn.innerHTML = '<span class="spin-inline" aria-hidden="true">⟳</span> Initializing &amp; Verifying…';
      this.els.newReleaseCancelBtn.disabled = true;
      this.els.newReleaseCloseBtn.disabled = true;
      this.els.initCcdInput.disabled = true;
      if (this.els.initCcdPickerBtn) this.els.initCcdPickerBtn.disabled = true;
      if (this.els.initReconcileCcdCheck) this.els.initReconcileCcdCheck.disabled = true;

      try {
        const res = await this.fetchJson('/api/releases/init', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            release: ccd,
            ccd,
            timezone: detectedTz,
            reconcile_ccd: reconcileCcd,
          }),
        });
        const newId = res.snapshot?.release_id || res.result?.release_id || ccd;
        this.initInProgress = false;
        this.closeNewReleaseModal();
        this.onSelectReleaseView?.();
        await this.refreshIndex();
        if (newId) await this.selectRelease(newId);
        const snapAfter = this.snapshot || res.snapshot;
        if (res.reconcile_ccd && res.reconcile_ccd.ok === false) {
          const recErr = res.reconcile_ccd.error || res.reconcile_ccd.message || 'Pipeline 3155 update failed';
          this.selectedKey = 'gate:ccd_confirmed';
          this.renderBoard();
          this.renderInspector();
          this.openSetCcdModal();
          showToast(`Initialized ${newId}, but Pipeline 3155 reconciliation failed: ${recErr}`, 'error');
        } else if (snapAfter?.ccd_conflict) {
          this.selectedKey = 'gate:ccd_confirmed';
          this.renderBoard();
          this.renderInspector();
          this.openSetCcdModal();
          showToast(
            `Initialized ${newId} — Pipeline 3155 override (${snapAfter.ccd_conflict}) differs from ${snapAfter.ccd}; please reconcile.`,
            'warning'
          );
        } else if (res.reconcile_ccd?.ok) {
          showToast(`Initialized release ${newId} and reconciled Pipeline 3155 to ${snapAfter?.ccd || ccd}`);
        } else {
          showToast(`Initialized release ${newId}`);
        }
      } catch (err) {
        this.els.initReleaseError.textContent = err.message;
        this.els.initReleaseError.classList.remove('hidden');
      } finally {
        this.initInProgress = false;
        this.els.initReleaseProgress.classList.add('hidden');
        this.els.newReleaseSubmitBtn.disabled = false;
        this.els.newReleaseSubmitBtn.textContent = 'Initialize & Verify Gate';
        this.els.newReleaseCancelBtn.disabled = false;
        this.els.newReleaseCloseBtn.disabled = false;
        this.els.initCcdInput.disabled = false;
        if (this.els.initCcdPickerBtn) this.els.initCcdPickerBtn.disabled = false;
        if (this.els.initReconcileCcdCheck) this.els.initReconcileCcdCheck.disabled = false;
      }
    });

    // Profile toggle (with confirmation when switching to PROD)
    this.els.profileBadgeBtn.addEventListener('click', async () => {
      const isProd = String(this.activeProfile || 'test').toLowerCase() === 'prod';
      const target = isProd ? 'test' : 'prod';
      if (target === 'prod') {
        const ok = window.confirm(
          'Switch delivery profile to PROD?\n\nIn PROD mode, emails and Teams announcements go to live engineering DLs and channels instead of owner-only test routing.'
        );
        if (!ok) return;
      }
      try {
        const res = await this.fetchJson('/api/releases/profile', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ profile: target, release: this.activeReleaseId }),
        });
        this.activeProfile = target;
        if (res.snapshot) {
          this._applySnapshot(res.snapshot, { preserveSelection: true });
        } else {
          this.renderHeader();
        }
        showToast(`Switched active profile to ${target.toUpperCase()}`);
      } catch (err) {
        showToast(`Profile switch failed: ${err.message}`, 'danger');
      }
    });

    // Auto-Drain Scheduler toggle
    this.els.schedulerToggleBtn.addEventListener('click', async () => {
      const nextEnabled = !this.scheduler?.enabled;
      try {
        const res = await this.fetchJson('/api/releases/scheduler', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ enabled: nextEnabled }),
        });
        if (res.scheduler) this.scheduler = res.scheduler;
        this.renderHeader();
        showToast(nextEnabled ? 'Enabled 07:00–19:00/2h Auto-Drain scheduler' : 'Paused Auto-Drain scheduler');
      } catch (err) {
        showToast(`Scheduler update failed: ${err.message}`, 'danger');
      }
    });

    // Browser Web Notifications permission toggle
    const showNotificationsBlockedGuide = () => {
      const origin = window.location.origin;
      const bodyHtml = `
        <div class="md-body">
          <p>Notifications are currently blocked for <code>${escapeHtml(origin)}</code>. Follow the steps for your browser to unblock them:</p>
          <h4>Microsoft Edge</h4>
          <ol>
            <li>Click the <strong>site info icon</strong> (lock / tune / info) on the left of the address bar.</li>
            <li>Open <strong>Permissions for this site</strong> and change <strong>Notifications</strong> from <em>Block</em> to <strong>Allow</strong>.</li>
            <li>Or open <code>edge://settings/content/notifications</code>, remove <code>${escapeHtml(origin)}</code> from <em>Block</em>, and add it to <em>Allow</em>.</li>
          </ol>
          <h4>Google Chrome</h4>
          <ol>
            <li>Click the <strong>site info icon</strong> (tune icon) on the left of the address bar.</li>
            <li>Toggle <strong>Notifications</strong> on (or click <strong>Site settings</strong> → set <strong>Notifications</strong> to <strong>Allow</strong>).</li>
            <li>Or open <code>chrome://settings/content/notifications</code> and remove <code>${escapeHtml(origin)}</code> from <em>Not allowed</em>.</li>
          </ol>
          <h4>Windows Settings (if alerts still don't appear)</h4>
          <p>Open <strong>Settings → System → Notifications</strong>, ensure <strong>Notifications</strong> is On, your browser is allowed, and <strong>Do not disturb</strong> is off.</p>
          <p>After allowing notifications, reload this page and click <strong>🔔 Alerts</strong> again.</p>
        </div>
      `;
      if (typeof this.onOpenModal === 'function') {
        this.onOpenModal({
          subtitle: `SITE PERMISSIONS · ${origin}`,
          title: '🔕 Unblock Browser Notifications',
          bodyHtml,
          actionLabel: 'Reload Page',
          onAction: () => window.location.reload(),
        });
      } else {
        showToast(
          `Notifications blocked for ${origin}: click the site info icon in the address bar → Permissions → set Notifications to Allow, then reload.`,
          'warn',
          10000
        );
      }
    };

    this.els.browserAlertsBtn.addEventListener('click', async () => {
      if (typeof window.Notification === 'undefined') {
        showToast('Browser Web Notifications are not supported in this browser.', 'warn');
        return;
      }
      if (Notification.permission === 'default') {
        const perm = await Notification.requestPermission();
        this.alertsEnabled = perm === 'granted';
        if (perm === 'denied') {
          localStorage.setItem('releaseConsoleAlertsEnabled', 'false');
          this.renderAlertsPill();
          showNotificationsBlockedGuide();
          return;
        }
      } else if (Notification.permission === 'granted') {
        this.alertsEnabled = !this.alertsEnabled;
      } else {
        showNotificationsBlockedGuide();
        return;
      }
      localStorage.setItem('releaseConsoleAlertsEnabled', String(this.alertsEnabled));
      this.renderAlertsPill();
      showToast(this.alertsEnabled ? '🔔 Browser Owner Alerts enabled' : '🔕 Browser Owner Alerts muted');
    });

    // Drain Ready Steps
    this.els.drainReadyBtn.addEventListener('click', async () => {
      await this.runAction('drain', { deliver: true }, 'Completed Python drain pass', {
        triggerBtn: this.els.drainReadyBtn,
        busyLabel: 'Draining ready steps…',
      });
    });

    // Force Re-verify Auto Checks (non-standard recovery / refresh action with confirmation)
    this.els.forceReverifyBtn?.addEventListener('click', async () => {
      const autoTotal = typeof this.snapshot?.entry_gate?.auto_total === 'number'
        ? this.snapshot.entry_gate.auto_total
        : 8;
      const ok = window.confirm(
        `Force Re-verify Auto Checks is a non-standard action.\n\n` +
          `It re-runs ALL ${autoTotal} automated readiness checks from scratch — including checks that already passed (which can overwrite prior pass results if a live service or VPN is currently unreachable).\n\n` +
          `Use this only to retry a failed check after fixing access/auth or to force-refresh live evidence. Continue?`
      );
      if (!ok) return;
      await this.runAction(
        'verify_readiness',
        { pending_only: false },
        'Force re-verified all automated readiness checks',
        { triggerBtn: this.els.forceReverifyBtn, busyLabel: 'Re-verifying all auto checks…' }
      );
    });

    // Halt / Resume
    this.els.haltResumeBtn.addEventListener('click', async () => {
      if (!this.snapshot) return;
      const isHalted = Boolean(this.snapshot.halted);
      const verb = isHalted ? 'resume' : 'halt';
      const reason = window.prompt(
        isHalted ? 'Reason for resuming release:' : 'Reason for halting release:',
        isHalted ? 'Resumed by release owner in Release Console' : 'Paused by release owner in Release Console'
      );
      if (reason === null) return;
      await this.runAction(verb, { reason }, isHalted ? 'Release resumed' : 'Release halted');
    });

    // Sub-tab switcher: Release Board vs Drain Journal & Emails
    this.els.releaseSubTabs?.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-release-subtab]');
      if (btn) {
        this.setSubTab(btn.dataset.releaseSubtab);
      }
    });

    if (this.els.commsFocusComposerBtn) {
      this.els.commsFocusComposerBtn.addEventListener('click', () => {
        if (this.activeSubTab !== 'comms') this.setSubTab('comms');
        const ta = document.getElementById('partnerOwnerNoteInput');
        if (ta) {
          ta.scrollIntoView({ behavior: 'smooth', block: 'center' });
          ta.focus();
        }
      });
    }

    const handleJumpStepFromPane = (jump) => {
      if (!jump || !this.snapshot) return;
      this.selectedKey = jump.dataset.jumpStep;
      const phaseId = this.selectedKey.split('.')[0];
      if (phaseId) {
        const exp = this._ensureExpandedSet(this.snapshot);
        exp.add(phaseId);
      }
      this.setSubTab('board');
      this.renderBoard();
      this.renderInspector();
    };

    this.els.commsPane?.addEventListener('input', (e) => {
      if (e.target && e.target.id === 'partnerOwnerNoteInput' && this.activeReleaseId) {
        this.partnerNoteDraftByRelease.set(this.activeReleaseId, e.target.value);
      }
    });

    this.els.commsPane?.addEventListener('click', async (e) => {
      const filterBtn = e.target.closest('[data-delivery-filter]');
      if (filterBtn) {
        this.deliveryAudienceFilter = filterBtn.dataset.deliveryFilter || 'all';
        this.renderCommunications();
        return;
      }

      const partnerBtn = e.target.closest('[data-partner-action]');
      if (partnerBtn && this.activeReleaseId) {
        const action = partnerBtn.dataset.partnerAction;
        const ta = document.getElementById('partnerOwnerNoteInput');
        const noteText = ta ? ta.value.trim() : '';
        this.partnerNoteDraftByRelease.set(this.activeReleaseId, noteText);

        if (action === 'save-note') {
          const res = await this.runAction(
            'save_partner_note',
            { note: noteText },
            noteText ? 'Saved owner note for next Partner Heartbeat' : 'Cleared saved partner note',
            { triggerBtn: partnerBtn, busyLabel: 'Saving…' }
          );
          if (res?.ok) this.partnerNoteDraftByRelease.delete(this.activeReleaseId);
          return;
        }

        const isProd = String(this.activeProfile || 'test').toLowerCase() === 'prod';
        const openPreviewModal = async (forceConfirmSend) => {
          const prevRes = await this.runAction(
            'send_partner_update',
            { note: noteText, preview: true },
            null,
            { triggerBtn: partnerBtn, busyLabel: 'Building preview…' }
          );
          const p = prevRes?.preview;
          if (!prevRes?.ok || !p) return;
          const bodyHtml = `
            <div class="kv-grid" style="margin-bottom:8px">
              <div class="kv-key">Profile</div>
              <div class="kv-val"><span class="badge ${p.profile === 'prod' ? 'prod' : 'test'}">${escapeHtml(
                String(p.profile || 'test').toUpperCase()
              )}</span></div>
              <div class="kv-key">To</div>
              <div class="kv-val">${(p.to || []).map((a) => `<code>${escapeHtml(a)}</code>`).join(', ')}</div>
              <div class="kv-key">Subject</div>
              <div class="kv-val"><strong>${escapeHtml(p.subject || '')}</strong></div>
            </div>
            <div class="email-preview-frame">${p.html || ''}</div>
          `;
          if (typeof this.onOpenModal === 'function') {
            this.onOpenModal({
              subtitle: forceConfirmSend ? 'CONFIRM PARTNER EMAIL SEND' : 'PARTNER EMAIL PREVIEW',
              title: p.profile === 'prod' ? '🚀 Confirm Send to Partner DL (PROD)' : '🧪 Partner Update Preview (TEST)',
              bodyHtml,
              actionLabel: '📤 Confirm & Send Email',
              onAction: async () => {
                const sendRes = await this.runAction(
                  'send_partner_update',
                  { note: noteText, preview: false },
                  'Sent Partner Status update email'
                );
                if (sendRes?.ok) this.partnerNoteDraftByRelease.delete(this.activeReleaseId);
              },
            });
          }
        };

        if (action === 'preview' || isProd) {
          await openPreviewModal(action === 'send-now');
          return;
        }

        if (action === 'send-now') {
          const sendRes = await this.runAction(
            'send_partner_update',
            { note: noteText, preview: false },
            'Sent Partner Status update email (TEST)',
            { triggerBtn: partnerBtn, busyLabel: 'Sending…' }
          );
          if (sendRes?.ok) this.partnerNoteDraftByRelease.delete(this.activeReleaseId);
          return;
        }
      }

      const jump = e.target.closest('[data-jump-step]');
      if (jump) handleJumpStepFromPane(jump);
    });

    // Activity Log click delegation (jump to step on Release Board)
    this.els.drainJournalPane?.addEventListener('click', (e) => {
      const jump = e.target.closest('[data-jump-step]');
      if (jump) handleJumpStepFromPane(jump);
    });

    // Left Board click delegation
    this.els.boardPane.addEventListener('click', (e) => {
      const runAuditBtn = e.target.closest('[data-audit-run]');
      if (runAuditBtn && this.activeReleaseId) {
        e.stopPropagation();
        this._fetchHealthAudit(this.activeReleaseId, { includeAi: true });
        return;
      }

      const unblockBtn = e.target.closest('[data-audit-unblock]');
      if (unblockBtn && this.activeReleaseId) {
        e.stopPropagation();
        this._executeAuditUnblock(unblockBtn.dataset.auditUnblock);
        return;
      }

      const openRcBtn = e.target.closest('[data-open-rc-report]');
      if (openRcBtn) {
        e.stopPropagation();
        this.openReportModal({
          url: openRcBtn.dataset.openRcReport,
          title: openRcBtn.dataset.reportTitle || 'RC Verification Report',
          reports: this.snapshot?.rc_reports || [],
        });
        return;
      }

      const jumpBtn = e.target.closest('[data-jump-phase]');
      if (jumpBtn && this.snapshot) {
        const target = jumpBtn.dataset.jumpPhase;
        const set = this._ensureExpandedSet(this.snapshot);
        set.add(target);
        this.renderBoard();
        const anchor = this.els.boardPane.querySelector(`[data-phase-anchor="${CSS.escape(target)}"]`);
        if (anchor) {
          anchor.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
        return;
      }

      const expandBtn = e.target.closest('[data-board-expand]');
      if (expandBtn && this.snapshot) {
        const mode = expandBtn.dataset.boardExpand;
        const set = this._ensureExpandedSet(this.snapshot);
        set.clear();
        if (mode === 'all') {
          set.add('readiness');
          for (const p of this.snapshot.phases || []) set.add(p.id);
        } else if (mode === 'active') {
          if (!this.snapshot.entry_gate?.signed) set.add('readiness');
          for (const p of this.snapshot.phases || []) {
            if (p.visual_state === 'current' || p.visual_state === 'blocked') {
              set.add(p.id);
            }
          }
          if (set.size === 0 && (this.snapshot.phases || []).length > 0) {
            set.add(this.snapshot.phases[0].id);
          }
        }
        this.renderBoard();
        if (mode !== 'all') this.els.boardPane.scrollTop = 0;
        return;
      }

      const gateHead = e.target.closest('[data-toggle-entry-gate]');
      if (gateHead && this.snapshot) {
        const set = this._ensureExpandedSet(this.snapshot);
        if (set.has('readiness')) set.delete('readiness');
        else set.add('readiness');
        if (!this.selectedKey?.startsWith('readiness')) {
          const firstItem = (this.snapshot.entry_gate?.items || []).find((i) => !i.satisfied) || this.snapshot.entry_gate?.items?.[0];
          this.selectedKey = firstItem ? `readiness.${firstItem.id}` : 'readiness';
        }
        this.renderBoard();
        this.renderInspector();
        return;
      }

      const phaseHead = e.target.closest('[data-toggle-phase]');
      if (phaseHead && this.snapshot) {
        const pid = phaseHead.dataset.togglePhase;
        const set = this._ensureExpandedSet(this.snapshot);
        if (set.has(pid)) set.delete(pid);
        else set.add(pid);
        this.renderBoard();
        return;
      }

      const stepRow = e.target.closest('[data-select-step]');
      if (stepRow) {
        this.selectedKey = stepRow.dataset.selectStep;
        this.renderBoard();
        this.renderInspector();
      }
    });

    // Right Inspector click delegation
    this.els.inspectorContent.addEventListener('click', async (e) => {
      const openRcBtn = e.target.closest('[data-open-rc-report]');
      if (openRcBtn) {
        this.openReportModal({
          url: openRcBtn.dataset.openRcReport,
          title: openRcBtn.dataset.reportTitle || 'RC Verification Report',
          reports: this.snapshot?.rc_reports || [],
        });
        return;
      }

      const localReportLink = e.target.closest('a[data-open-report-modal="1"]');
      if (localReportLink && !e.ctrlKey && !e.metaKey && !e.shiftKey && e.button === 0) {
        e.preventDefault();
        this.openReportModal({
          url: localReportLink.getAttribute('href'),
          title: localReportLink.dataset.reportTitle || localReportLink.textContent?.trim() || 'Report',
          reports: this.snapshot?.rc_reports || [],
        });
        return;
      }

      const jumpStepBtn = e.target.closest('[data-jump-step]');
      if (jumpStepBtn && this.snapshot) {
        const key = jumpStepBtn.dataset.jumpStep;
        if (key) {
          this.selectedKey = key;
          const phaseId = key.split('.')[0];
          if (phaseId) this._ensureExpandedSet(this.snapshot).add(phaseId);
          this.renderBoard();
          this.renderInspector();
          const row = this.els.boardPane.querySelector(`[data-select-step="${CSS.escape(key)}"]`);
          if (row) row.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        }
        return;
      }

      const sel = this._findSelection();
      if (!sel) return;

      // Readiness Gate actions
      if (e.target.closest('[data-open-set-ccd]')) {
        this.openSetCcdModal();
        return;
      }

      const rerunGateBtn = e.target.closest('[data-gate-rerun]');
      if (rerunGateBtn) {
        const itemId = rerunGateBtn.dataset.gateRerun;
        const itemObj = (this.snapshot?.entry_gate?.items || []).find((i) => i.id === itemId);
        const displayName = itemObj?.name || itemId;
        await this.runAction(
          'verify_readiness',
          { item: itemId, pending_only: false },
          `Re-ran readiness check "${displayName}"`,
          { triggerBtn: rerunGateBtn, busyLabel: `Re-running "${displayName}"…` }
        );
        return;
      }

      const attestBtn = e.target.closest('[data-gate-attest]');
      if (attestBtn) {
        const note = document.getElementById('readinessNoteInput')?.value?.trim() || 'Attested in Release Console';
        const itemId = attestBtn.dataset.gateAttest;
        await this.runAction(
          'attest_readiness',
          { item: itemId, note },
          `Attested ${itemId}`,
          { triggerBtn: attestBtn, busyLabel: 'Recording attestation…' }
        );
        return;
      }

      const resolveBtn = e.target.closest('[data-gate-resolve]');
      if (resolveBtn) {
        const item = resolveBtn.dataset.gateResolve;
        const mode = resolveBtn.dataset.resolveMode || 'manual';
        const note =
          document.getElementById('readinessNoteInput')?.value?.trim() || 'Confirmed manually in Release Console';
        await this.runAction(
          'resolve_readiness_item',
          { item, mode, reason: note, note },
          `Resolved readiness check ${item}`
        );
        return;
      }

      // Scoped Skill Co-Processor launch
      const skillBtn = e.target.closest('[data-run-skill]');
      if (skillBtn) {
        await this.runScopedSkill({
          skill: skillBtn.dataset.runSkill,
          phase: skillBtn.dataset.skillPhase,
          step: skillBtn.dataset.skillStep,
          prompt: skillBtn.dataset.skillPrompt,
        });
        return;
      }

      if (sel.kind !== 'step') return;
      const { phase, step } = sel;
      const stepKey = step.key || `${phase.id}.${step.id}`;
      const cacheKey = `${this.activeReleaseId}:${stepKey}`;

      // Drain Ready Steps directly from a ready step's transition card
      const drainNowBtn = e.target.closest('[data-step-drain-now]');
      if (drainNowBtn) {
        await this.runAction('drain', { deliver: true }, 'Completed Python drain pass', {
          triggerBtn: drainNowBtn,
          busyLabel: 'Draining ready steps…',
        });
        return;
      }

      // Preview Orchestrator Gate
      if (e.target.closest('[data-step-preview-gate]')) {
        const comment = document.getElementById('gateCommentInput')?.value?.trim() || 'Approved in Release Console';
        const res = await this.runAction('approve_gate', {
          phase: phase.id,
          step: step.id,
          comment,
          preview: true,
        });
        if (res?.preview) {
          this.previewByStepKey.set(cacheKey, res.preview);
          this.renderInspector();
          showToast('Gate preview ready');
        }
        return;
      }

      // Approve Gate
      const approveGateBtn = e.target.closest('[data-step-approve-gate]');
      if (approveGateBtn) {
        const comment = document.getElementById('gateCommentInput')?.value?.trim() || 'Approved in Release Console';
        const overrideThreshold = Boolean(document.getElementById('gateOverrideThresholdInput')?.checked);
        const reviewHash = approveGateBtn.dataset.reviewHash || undefined;
        await this.runAction(
          'approve_gate',
          {
            phase: phase.id,
            step: step.id,
            comment,
            override_threshold: overrideThreshold,
            review_hash: reviewHash,
          },
          `Approved gate ${stepKey}`,
          { triggerBtn: approveGateBtn, busyLabel: `Approving ${step.id} & advancing next phase…` }
        );
        return;
      }

      // Deny Gate
      const denyGateBtn = e.target.closest('[data-step-deny-gate]');
      if (denyGateBtn) {
        const comment = document.getElementById('gateCommentInput')?.value?.trim() || 'Denied in Release Console';
        await this.runAction(
          'deny_gate',
          { phase: phase.id, step: step.id, comment },
          `Denied gate ${stepKey}`,
          { triggerBtn: denyGateBtn, busyLabel: `Denying ${step.id}…` }
        );
        return;
      }

      // Queue Auth UI Tests (444678) with RC working branch + exact RC APK pinned
      const queueAuthUiBtn = e.target.closest('[data-queue-auth-ui]');
      if (queueAuthUiBtn) {
        const prev = await this.fetchJson(`/api/releases/${encodeURIComponent(this.activeReleaseId)}/action`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ method: 'queue_auth_ui_tests', confirm: false }),
        }).catch((err) => ({ ok: false, error: err?.message || String(err) }));
        if (!prev?.ok || !prev?.preview) {
          showToast(prev?.error || 'Could not prepare pipeline 444678 queue parameters', 'danger', 5000);
          return;
        }
        const { pipeline_def, branch, apk_build_id, apk_build_number } = prev.preview;
        const confirmed = window.confirm(
          `Queue Authenticator Post-Build UI Tests (pipeline ${pipeline_def})?\n\n` +
            `Branch: ${branch}\n` +
            `Pinned RC APK: ${apk_build_number} (build #${apk_build_id})\n\n` +
            `This ensures ADO tests your exact RC APK instead of defaulting to the working branch APK.`
        );
        if (!confirmed) return;
        await this.runAction(
          'queue_auth_ui_tests',
          { confirm: true },
          `Queued Authenticator UI Tests (444678) for RC APK ${apk_build_number}`,
          { triggerBtn: queueAuthUiBtn, busyLabel: 'Queueing pipeline 444678…' }
        );
        return;
      }

      // Guided Phase-2 Recovery Actions on rc_report_gate (Flaky retry vs Code patch / New RC)
      const recoverBtn = e.target.closest('[data-rc-recover-step]');
      if (recoverBtn) {
        const targetStep = recoverBtn.dataset.rcRecoverStep;
        const defaultReason = recoverBtn.dataset.rcRecoverReason || `Reopen build_verify.${targetStep} from RC Quality Gate`;
        const reason = window.prompt(
          `Reopen Phase 2 from build_verify.${targetStep}?\n\nAudit reason:`,
          defaultReason
        );
        if (reason === null) return;
        await this.runAction(
          'rerun_step',
          { phase: 'build_verify', step: targetStep, reason: reason.trim() || defaultReason },
          `Reopened build_verify.${targetStep}`,
          { triggerBtn: recoverBtn, busyLabel: `Reopening build_verify.${targetStep}…` }
        );
        this.selectedKey = `build_verify.${targetStep}`;
        this.renderBoard();
        this.renderInspector();
        return;
      }

      // Preview Write
      if (e.target.closest('[data-step-preview-write]')) {
        const oof = document.getElementById('writeOofInput')?.value?.trim() || undefined;
        const managerApprovedBy = document.getElementById('writeManagerApprovedInput')?.value?.trim() || undefined;
        const res = await this.runAction('preview_write', {
          phase: phase.id,
          step: step.id,
          oof,
          manager_approved_by: managerApprovedBy,
        });
        if (res?.preview) {
          this.previewByStepKey.set(cacheKey, res.preview);
          this.renderInspector();
          showToast('Exact write preview prepared');
        }
        return;
      }

      // Execute Write
      const execWriteBtn = e.target.closest('[data-step-execute-write]');
      if (execWriteBtn) {
        const oof = document.getElementById('writeOofInput')?.value?.trim() || undefined;
        const managerApprovedBy = document.getElementById('writeManagerApprovedInput')?.value?.trim() || undefined;
        const reviewHash = execWriteBtn.dataset.reviewHash || undefined;
        const res = await this.runAction(
          'execute_write',
          {
            phase: phase.id,
            step: step.id,
            review_hash: reviewHash,
            oof,
            manager_approved_by: managerApprovedBy,
          },
          `Executed ${stepKey}`
        );
        if (res?.ok) this.previewByStepKey.delete(cacheKey);
        return;
      }

      // Record Human Action Completed
      if (e.target.closest('[data-step-record-human]')) {
        const note =
          document.getElementById('humanCompleteNoteInput')?.value?.trim() || 'Completed in Release Console';
        await this.runAction('complete_manually', { phase: phase.id, step: step.id, note }, `Recorded ${stepKey} done`);
        return;
      }

      // Non-destructive Retry Step (preserves saved checkpoints/resources)
      const retryBtn = e.target.closest('[data-step-retry]');
      if (retryBtn) {
        await this.runAction(
          'retry_step',
          { phase: phase.id, step: step.id },
          `Retried ${stepKey} (kept checkpoint) and drained ready work`,
          { triggerBtn: retryBtn, busyLabel: `Retrying ${step.id} (keeping checkpoint)…` }
        );
        return;
      }

      // Universal Rerun Step with dynamic parameter_fields
      const rerunBtn = e.target.closest('[data-step-rerun]');
      if (rerunBtn) {
        const params = {};
        for (const inp of this.els.inspectorContent.querySelectorAll('[data-rerun-param]')) {
          const val = inp.value.trim();
          if (val) params[inp.dataset.rerunParam] = val;
        }
        const busyLabel =
          phase.id === 'build_verify' && step.id === 'rc_report_generate'
            ? `Re-running ${step.id} & Copilot AI Failure Triage…`
            : `Re-running ${step.id}…`;
        await this.runAction(
          'rerun_step',
          { phase: phase.id, step: step.id, reason: 'Re-run requested from Release Console', params },
          `Re-ran ${stepKey} and drained ready work`,
          { triggerBtn: rerunBtn, busyLabel }
        );
        return;
      }

      // Universal Mark Completed Manually
      if (e.target.closest('[data-step-complete-manual]')) {
        const typed = document.getElementById('ownerOverrideNoteInput')?.value?.trim();
        const note =
          typed || window.prompt(`Audit note for marking ${stepKey} completed manually:`, 'Completed manually in Release Console');
        if (note === null) return;
        await this.runAction(
          'complete_manually',
          { phase: phase.id, step: step.id, note: note.trim() || 'Completed manually in Release Console' },
          `Marked ${stepKey} completed manually`
        );
        return;
      }

      // Universal Skip Step
      if (e.target.closest('[data-step-skip]')) {
        const typed = document.getElementById('ownerOverrideNoteInput')?.value?.trim();
        const reason =
          typed || window.prompt(`Audit reason for skipping ${stepKey}:`, 'Skipped by release owner in Release Console');
        if (reason === null) return;
        await this.runAction(
          'skip_step',
          { phase: phase.id, step: step.id, reason: reason.trim() || 'Skipped by release owner in Release Console' },
          `Skipped ${stepKey}`
        );
      }
    });

    // Contextual ACP Drawer freeform / slash submit (when drawer is present)
    if (this.els.acpDrawerForm) {
      this.els.acpDrawerForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const raw = this.els.acpDrawerInput.value.trim();
        if (!raw || this.skillStreaming) return;
        this.els.acpDrawerInput.value = '';

        const sel = this._findSelection();
        const phase = sel?.kind === 'step' ? sel.phase.id : 'readiness';
        const step = sel?.kind === 'step' ? sel.step.id : sel?.item?.id || 'gate';

        let skill = '';
        let prompt = raw;
        const slashMatch = raw.match(/^\/([A-Za-z0-9_-]+)(?:\s+([\s\S]*))?$/);
        if (slashMatch) {
          skill = slashMatch[1];
          prompt = (slashMatch[2] || '').trim();
        }
        await this.runScopedSkill({ skill, prompt, phase, step });
      });
    }

    if (this.els.openAiDrawerBtn) {
      this.els.openAiDrawerBtn.addEventListener('click', () => {
        if (this.aiDrawerOpen) this.closeAiDrawer();
        else this.openAiDrawer({ focusInput: true });
      });
    }

    if (this.els.acpCloseBtn) {
      this.els.acpCloseBtn.addEventListener('click', () => this.closeAiDrawer());
    }

    if (this.els.acpWideToggleBtn && this.els.acpSlideDrawer) {
      this.els.acpWideToggleBtn.addEventListener('click', () => {
        const isWide = this.els.acpSlideDrawer.classList.toggle('wide');
        this.els.acpWideToggleBtn.textContent = isWide ? '⇥' : '⤢';
        this.els.acpWideToggleBtn.title = isWide ? 'Restore default drawer width' : 'Expand wide reading mode';
      });
    }

    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && this.aiDrawerOpen) {
        this.closeAiDrawer();
      }
    });

    if (this.els.acpQuickBar) {
      this.els.acpQuickBar.addEventListener('click', async (e) => {
        const skillBtn = e.target.closest('[data-run-skill]');
        if (!skillBtn) return;
        await this.runScopedSkill({
          skill: skillBtn.dataset.runSkill,
          phase: skillBtn.dataset.skillPhase,
          step: skillBtn.dataset.skillStep,
          prompt: skillBtn.dataset.skillPrompt,
        });
      });
    }

    if (this.els.acpLog) {
      this.els.acpLog.addEventListener('click', (e) => {
        const btn = e.target.closest('[data-chat-unblock]');
        if (!btn) return;
        e.preventDefault();
        try {
          const action = JSON.parse(btn.dataset.chatUnblock || 'null');
          const key = btn.dataset.chatUnblockKey || 'chat-unblock';
          if (action) this._runUnblockAction(action, { busyKey: key });
        } catch {}
      });
    }

    if (this.els.acpHistorySelect) {
      this.els.acpHistorySelect.addEventListener('change', () => {
        const bucket = this._getCopilotBucket();
        const chosenId = this.els.acpHistorySelect.value;
        if (bucket.threads.some((t) => t.id === chosenId)) {
          bucket.activeId = chosenId;
          this._persistCopilotThreads();
          this._renderCopilotThread();
        }
      });
    }

    if (this.els.acpClearLogBtn) {
      this.els.acpClearLogBtn.addEventListener('click', () => {
        const bucket = this._getCopilotBucket();
        const cur = this._getCopilotThread();
        if (cur.messages.length > 0) {
          const id = `ai-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
          bucket.threads.unshift({
            id,
            title: 'New session',
            createdAt: new Date().toISOString(),
            updatedAt: new Date().toISOString(),
            sessionId: null,
            lastContextKey: null,
            messages: [],
          });
          bucket.activeId = id;
        } else {
          cur.sessionId = null;
          cur.lastContextKey = null;
        }
        if (this.els.acpActiveSkill) this.els.acpActiveSkill.textContent = 'Idle';
        this._persistCopilotThreads();
        this._renderCopilotThread();
      });
    }

    if (this.els.rcReportPane) {
      this.els.rcReportPane.addEventListener('change', (e) => {
        if (e.target && e.target.id === 'rcReportTabSelect') {
          this.selectedRcReportUrl = e.target.value;
          this.renderRcReportTab();
        }
      });
      this.els.rcReportPane.addEventListener('click', async (e) => {
        const triageBtn = e.target.closest('#rcReportRunTriageBtn');
        if (triageBtn && this.activeReleaseId && !this.actionBusy) {
          this.setOutputConsoleOpen(true);
          this.actionBusy = true;
          triageBtn.disabled = true;
          triageBtn.textContent = '✨ Running AI Triage…';
          const banner = document.getElementById('rcReportTriageBanner');
          if (banner) banner.classList.remove('hidden');
          try {
            const res = await this.fetchJson(
              `/api/releases/${encodeURIComponent(this.activeReleaseId)}/triage-rc-report`,
              { method: 'POST', body: JSON.stringify({}) }
            );
            if (res?.snapshot) {
              this._applySnapshot(res.snapshot, { preserveSelection: true });
            }
            showToast('Copilot AI Failure Triage updated the RC report');
          } catch (err) {
            showToast(`AI Failure Triage failed: ${err?.message || err}`, 'error');
          } finally {
            this.actionBusy = false;
            const btn = document.getElementById('rcReportRunTriageBtn');
            if (btn) {
              btn.disabled = false;
              btn.textContent = '✨ Run AI Failure Triage';
            }
            const b = document.getElementById('rcReportTriageBanner');
            if (b) b.classList.add('hidden');
            this.renderRcReportTab();
          }
          return;
        }
        const jumpBtn = e.target.closest('[data-rc-jump-step]');
        if (jumpBtn && this.snapshot) {
          const key = jumpBtn.dataset.rcJumpStep;
          if (key) {
            this.selectedKey = key;
            const phaseId = key.split('.')[0];
            if (phaseId) this._ensureExpandedSet(this.snapshot).add(phaseId);
            this.setSubTab('board');
            this.renderBoard();
            this.renderInspector();
            const row = this.els.boardPane?.querySelector(`[data-select-step="${CSS.escape(key)}"]`);
            if (row) row.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
          }
        }
      });
    }

    if (this.els.outputConsoleBar) {
      this.els.outputConsoleBar.addEventListener('click', (e) => {
        if (e.target.closest('#outputConsoleClearBtn')) return;
        this.setOutputConsoleOpen(!this.outputConsoleOpen);
      });
    }
    if (this.els.outputConsoleClearBtn) {
      this.els.outputConsoleClearBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        this.operationLogs = [];
        this.renderOutputConsole();
      });
    }

    this._wireReportModalEvents();
  }

  _wireReportModalEvents() {
    const modal = document.getElementById('rcReportModal');
    const closeBtn = document.getElementById('rcReportCloseBtn');
    const selectEl = document.getElementById('rcReportModalSelect');
    const printBtn = document.getElementById('rcReportPrintBtn');
    const jumpGateBtn = document.getElementById('rcReportJumpGateBtn');
    const frame = document.getElementById('rcReportFrame');

    if (closeBtn) closeBtn.addEventListener('click', () => this.closeReportModal());
    if (modal) {
      modal.addEventListener('click', (e) => {
        if (e.target === modal) this.closeReportModal();
      });
    }
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && modal && !modal.classList.contains('hidden')) {
        this.closeReportModal();
      }
    });
    if (selectEl) {
      selectEl.addEventListener('change', () => {
        const list = this._activeReportModalList || this.snapshot?.rc_reports || [];
        const picked = list.find((r) => r.url === selectEl.value);
        if (picked) {
          this.openReportModal({ url: picked.url, title: picked.label, reports: list });
        }
      });
    }
    if (printBtn) {
      printBtn.addEventListener('click', () => {
        try {
          frame?.contentWindow?.print();
        } catch {
          const href = document.getElementById('rcReportOpenTabLink')?.href;
          if (href) window.open(href, '_blank', 'noopener,noreferrer');
        }
      });
    }
    if (jumpGateBtn) {
      jumpGateBtn.addEventListener('click', () => {
        this.closeReportModal();
        if (!this.snapshot) return;
        this.setSubTab('board');
        this.selectedKey = 'build_verify.rc_report_gate';
        this._ensureExpandedSet(this.snapshot).add('build_verify');
        this.renderBoard();
        this.renderInspector();
        const row = this.els.boardPane?.querySelector('[data-select-step="build_verify.rc_report_gate"]');
        if (row) row.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
      });
    }
  }
}
