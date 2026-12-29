import { saveCachedSnapshot, getCachedSnapshot, pruneCachedSnapshots, kvGet, kvSet } from './db.js';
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

let _outputConsoleSink = null;

export function showToast(message, tone = 'ok', _durationMs = null) {
  const level =
    tone === 'danger' || tone === 'error'
      ? 'error'
      : tone === 'warn' || tone === 'warning'
        ? 'warn'
        : tone === 'info'
          ? 'info'
          : 'ok';
  if (typeof _outputConsoleSink === 'function') {
    _outputConsoleSink(level, 'console', String(message || ''));
  }
}

function statusIconHtml(status, rawStatus = null) {
  switch (status) {
    case 'done':
      return '<span style="color:var(--success)">✔</span>';
    case 'skipped':
      return '<span style="color:var(--text-muted)">⏭</span>';
    case 'blocked':
      return '<span style="color:var(--danger)">✖</span>';
    case 'gate':
      return '<span style="color:var(--accent)">◉</span>';
    case 'running':
      return '<span class="step-spinner" aria-label="Running"></span>';
    case 'in_flight':
      if (rawStatus === 'running') {
        return '<span class="step-spinner" aria-label="Running"></span>';
      }
      return '<span style="color:var(--warning)" title="Waiting on external status — re-checked automatically by Auto-Drain" aria-label="Waiting / Polling">⏳</span>';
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
  if (status === 'in_flight') {
    if (step?.raw_status === 'running') return { cls: 'test', text: 'RUNNING' };
    const stall = step?.stall_info;
    if (stall?.severity === 'stuck') {
      const dur = stall.waiting_display ? ` · ${stall.waiting_display}` : '';
      return { cls: 'blocked', text: `🚨 STUCK${dur}` };
    }
    if (stall?.severity === 'warning') {
      const dur = stall.waiting_display ? ` · ${stall.waiting_display}` : '';
      return { cls: 'warn', text: `⚠️ CHECK ADO${dur}` };
    }
    const pollMin = Number(step?.data?.poll_in_min);
    const pollSuffix = Number.isFinite(pollMin) && pollMin > 0 ? ` · POLLS ${pollMin}M` : '';
    return { cls: 'test', text: `WAITING${pollSuffix}` };
  }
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

const MCP_GROUPS = [
  { id: 'ado', label: 'ADO', desc: 'Pipelines, builds, PRs & Test Plans' },
  { id: 'kusto', label: 'Kusto', desc: 'Android & Authenticator telemetry' },
  { id: 'icm', label: 'IcM', desc: 'Active incidents & primary on-call' },
  { id: 'workiq', label: 'WorkIQ', desc: 'Calendar, mail, Teams & roster' },
];

export class ReleasesController {
  constructor({ fetchJson, onSelectReleaseView, onRunSkillInChat, onOpenModal }) {
    this.fetchJson = fetchJson;
    this.onSelectReleaseView = onSelectReleaseView;
    this.onRunSkillInChat = onRunSkillInChat;
    this.onOpenModal = onOpenModal;

    this.releases = [];
    this.candidates = [];
    this.hotfixDefaults = {};
    this.initKind = 'monthly';
    this.activeProfile = 'test';
    this.scheduler = {
      enabled: true,
      window: '07:00-19:00/2h',
      lastRunAt: null,
      nextSlot: '07:00',
    };
    this.activeReleaseId = null;
    this._selectReleaseSeq = 0;
    this._selectReleaseAbort = null;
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
    this.eventSource = null;
    this.actionBusy = false;
    this.actionBusyLabel = '';
    this.serverActiveActionByRelease = new Map(); // releaseId -> { method, phase, step, mutating, startedAt }
    this.activeBakeAiTriageByRelease = new Map(); // releaseId -> { step_id, trigger, startedAt }
    this._bakeAiElapsedTimer = null;
    this._pendingAssetReloadFile = null;
    this.skillStreaming = false;
    this.skillAbortController = null;
    this.activeSkillSessionId = null;
    this.mcpMode = localStorage.getItem('releaseConsoleMcpMode') === 'manual' ? 'manual' : 'auto';
    let savedManualMcps = ['ado', 'icm'];
    try {
      const parsed = JSON.parse(localStorage.getItem('releaseConsoleManualMcps') || 'null');
      if (Array.isArray(parsed)) {
        savedManualMcps = parsed.filter((id) => MCP_GROUPS.some((g) => g.id === id));
      }
    } catch {}
    this.manualMcps = new Set(savedManualMcps);
    this.mcpPopoverOpen = false;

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
      subTabRolloutReportBtn: document.getElementById('subTabRolloutReportBtn'),
      rolloutReportCountBadge: document.getElementById('rolloutReportCountBadge'),
      subTabCommsBtn: document.getElementById('subTabCommsBtn'),
      commsCountBadge: document.getElementById('commsCountBadge'),
      subTabJournalBtn: document.getElementById('subTabJournalBtn'),
      journalRunCountBadge: document.getElementById('journalRunCountBadge'),
      bakeAiRunningPill: document.getElementById('bakeAiRunningPill'),
      bakeAiRunningPillText: document.getElementById('bakeAiRunningPillText'),
      releasesEmptyState: document.getElementById('releasesEmptyState'),
      releaseSplitWorkspace: document.getElementById('releaseSplitWorkspace'),
      rcReportPane: document.getElementById('rcReportPane'),
      rolloutReportPane: document.getElementById('rolloutReportPane'),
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
      assetsUpdatedBtn: document.getElementById('assetsUpdatedBtn'),
      openAiDrawerBtn: document.getElementById('openAiDrawerBtn'),
      acpSlideDrawer: document.getElementById('acpSlideDrawer'),
      acpCloseBtn: document.getElementById('acpCloseBtn'),
      acpWideToggleBtn: document.getElementById('acpWideToggleBtn'),
      acpContextBadge: document.getElementById('acpContextBadge'),
      acpMcpPillBtn: document.getElementById('acpMcpPillBtn'),
      acpMcpPopover: document.getElementById('acpMcpPopover'),
      acpModelSelect: document.getElementById('acpModelSelect'),
      acpHistorySelect: document.getElementById('acpHistorySelect'),
      acpQuickBar: document.getElementById('acpQuickBar'),
      acpActiveSkill: document.getElementById('acpActiveSkill'),
      acpClearLogBtn: document.getElementById('acpClearLogBtn'),
      acpLog: document.getElementById('acpLog'),
      acpDrawerForm: document.getElementById('acpDrawerForm'),
      acpDrawerInput: document.getElementById('acpDrawerInput'),
      acpDrawerSendBtn: document.getElementById('acpDrawerSendBtn'),
      acpDrawerStopBtn: document.getElementById('acpDrawerStopBtn'),
      newReleaseModal: document.getElementById('newReleaseModal'),
      newReleaseModalTitle: document.getElementById('newReleaseModalTitle'),
      newReleaseCloseBtn: document.getElementById('newReleaseCloseBtn'),
      newReleaseCancelBtn: document.getElementById('newReleaseCancelBtn'),
      newReleaseForm: document.getElementById('newReleaseForm'),
      initCandidatesSection: document.getElementById('initCandidatesSection'),
      releaseCandidatesGrid: document.getElementById('releaseCandidatesGrid'),
      initCcdSection: document.getElementById('initCcdSection'),
      initCcdLabel: document.getElementById('initCcdLabel'),
      initCcdHint: document.getElementById('initCcdHint'),
      initCcdInput: document.getElementById('initCcdInput'),
      initCcdPickerBtn: document.getElementById('initCcdPickerBtn'),
      initCcdDatePicker: document.getElementById('initCcdDatePicker'),
      initReconcileCcdRow: document.getElementById('initReconcileCcdRow'),
      initReconcileCcdCheck: document.getElementById('initReconcileCcdCheck'),
      hotfixTargetsBox: document.getElementById('hotfixTargetsBox'),
      initTargetsLabel: document.getElementById('initTargetsLabel'),
      hotfixTargetSdk: document.getElementById('hotfixTargetSdk'),
      initTargetSdkHint: document.getElementById('initTargetSdkHint'),
      hotfixTargetAuth: document.getElementById('hotfixTargetAuth'),
      initTargetAuthHint: document.getElementById('initTargetAuthHint'),
      hotfixSdkBox: document.getElementById('hotfixSdkBox'),
      initSdkTrainSelect: document.getElementById('initSdkTrainSelect'),
      initSdkCommonCheck: document.getElementById('initSdkCommonCheck'),
      initSdkCommonVersionLabel: document.getElementById('initSdkCommonVersionLabel'),
      initSdkMsalCheck: document.getElementById('initSdkMsalCheck'),
      initSdkMsalVersionLabel: document.getElementById('initSdkMsalVersionLabel'),
      initSdkBrokerCheck: document.getElementById('initSdkBrokerCheck'),
      initSdkBrokerVersionLabel: document.getElementById('initSdkBrokerVersionLabel'),
      hotfixSdkCascadeNote: document.getElementById('hotfixSdkCascadeNote'),
      hotfixSdkLatestPreview: document.getElementById('hotfixSdkLatestPreview'),
      initSdkReleaseIdInput: document.getElementById('initSdkReleaseIdInput'),
      initSdkRunIdInput: document.getElementById('initSdkRunIdInput'),
      initSdkCommonOverride: document.getElementById('initSdkCommonOverride'),
      initSdkMsalOverride: document.getElementById('initSdkMsalOverride'),
      initSdkBrokerOverride: document.getElementById('initSdkBrokerOverride'),
      hotfixBranchBox: document.getElementById('hotfixBranchBox'),
      sourceBranchCombo: document.getElementById('sourceBranchCombo'),
      initSourceBranchInput: document.getElementById('initSourceBranchInput'),
      initSourceBranchTagBadge: document.getElementById('initSourceBranchTagBadge'),
      initSourceBranchToggleBtn: document.getElementById('initSourceBranchToggleBtn'),
      hotfixSourceBranchMenu: document.getElementById('hotfixSourceBranchMenu'),
      hotfixBranchPreview: document.getElementById('hotfixBranchPreview'),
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
    this._persistCopilotTimer = null;
    this.unblockBusyId = null;
    this.distParticipantsByRelease = new Map();
    this.distLoadingByRelease = new Set();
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
    _outputConsoleSink = (level, source, message, detail = '') => {
      this.appendOutputLog(level, source, message, detail);
    };
    this._wireEvents();
    this._wireLiveRefresh();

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
                ? t.messages.map((m) => {
                    const wasStreaming = m.status === 'streaming' || m.streaming === true;
                    const hasContent = Boolean(String(m.text || '').trim()) || (Array.isArray(m.tools) && m.tools.length > 0);
                    const hydratedStatus =
                      m.role === 'assistant'
                        ? wasStreaming
                          ? 'interrupted'
                          : m.status || (hasContent ? 'done' : 'interrupted')
                        : m.status || 'done';
                    return { ...m, streaming: false, status: hydratedStatus };
                  })
                : [],
            })),
          });
        }
      }
    }
    if (cachedIndex) {
      this.releases = cachedIndex.releases || [];
      this.candidates = cachedIndex.candidates || [];
      this.hotfixDefaults = cachedIndex.hotfix_defaults || {};
      this.activeProfile = cachedIndex.active_profile || 'test';
      if (cachedIndex.scheduler) this.scheduler = cachedIndex.scheduler;
      this.renderSidebarList();
      this.renderHeader();
    }
    const validCachedId =
      lastReleaseId &&
      this.releases.some((r) => r.release_id === lastReleaseId && r.lifecycle_status !== 'error')
        ? lastReleaseId
        : this.releases.find((r) => r.lifecycle_status !== 'error')?.release_id || null;
    if (validCachedId) {
      const cachedSnap = await getCachedSnapshot(validCachedId);
      if (cachedSnap) {
        this.activeReleaseId = validCachedId;
        this._applySnapshot(cachedSnap, { preserveSelection: false });
      }
    } else if (cachedIndex) {
      this.activeReleaseId = null;
      this.snapshot = null;
      this.renderEmptyVsBoard();
    }

    // 2. Sync live from backend & connect SSE
    await this.refreshIndex();
    this.connectSse();

    try {
      if (sessionStorage.getItem('releaseConsoleReopenAiDrawer') === '1') {
        sessionStorage.removeItem('releaseConsoleReopenAiDrawer');
        this.openAiDrawer({ focusInput: false });
      }
    } catch {}
  }

  _isConnectionError(err) {
    if (typeof navigator !== 'undefined' && navigator.onLine === false) return true;
    if (!err) return false;
    if (err.status === 502 || err.status === 503) return true;
    if (typeof err.status === 'number') return false;
    return err.name === 'TypeError' || /failed to fetch|networkerror|load failed/i.test(String(err.message || ''));
  }

  isReleaseBusy(releaseId = this.activeReleaseId) {
    if (this.actionBusy || this.unblockBusyId) return true;
    if (!releaseId) return false;
    return Boolean(this.serverActiveActionByRelease.get(releaseId));
  }

  _hasActiveAiContext() {
    return Boolean(
      this.skillStreaming ||
        this.aiDrawerOpen ||
        (this.els.acpDrawerInput && this.els.acpDrawerInput.value.trim())
    );
  }

  _setPendingAssetReload(file) {
    const nextFile = file || this._pendingAssetReloadFile || 'assets';
    const isNew = this._pendingAssetReloadFile !== nextFile;
    this._pendingAssetReloadFile = nextFile;
    const btn = this.els.assetsUpdatedBtn;
    if (btn) {
      btn.classList.remove('hidden');
      btn.title = `Console UI updated (${this._pendingAssetReloadFile}) — click to reload when ready`;
    }
    if (isNew) {
      this.appendOutputLog(
        'info',
        'ui',
        `Console UI updated (${nextFile}) — auto-reload deferred while AI/action is active`,
        'Click "🔄 UI Updated · Reload" in the header when ready'
      );
    }
  }

  _triggerControlledReload() {
    if (this.skillStreaming) {
      showToast('AI Assistant is still running — wait for it to finish or click Stop before reloading.', 'warn', 6000);
      return;
    }
    this._pendingAssetReloadFile = null;
    this._reloadScheduled = true;
    try {
      sessionStorage.setItem('releaseConsoleReopenAiDrawer', this.aiDrawerOpen ? '1' : '0');
    } catch {}
    window.location.reload();
  }

  _syncAiDrawerButton() {
    const btn = this.els.openAiDrawerBtn;
    if (!btn) return;
    if (this.skillStreaming) {
      btn.classList.add('streaming');
      btn.innerHTML = '<span class="btn-spinner" aria-hidden="true"></span> AI Running…';
      btn.title = 'AI Assistance is actively streaming — click to view conversation';
    } else {
      btn.classList.remove('streaming');
      btn.textContent = '✨ AI Assistance';
      btn.title = 'Open AI Assistance slide-over panel';
    }
  }

  _setAcpActiveStatus(text, { active = false } = {}) {
    const el = this.els.acpActiveSkill;
    if (!el) return;
    el.textContent = text || 'Idle';
    el.classList.toggle('hidden', !active);
  }

  _effectiveBusyLabel(releaseId = this.activeReleaseId) {
    if (this.actionBusyLabel) return this.actionBusyLabel;
    const srv = releaseId ? this.serverActiveActionByRelease.get(releaseId) : null;
    if (srv?.method) {
      const stepText = srv.phase && srv.step ? ` on ${srv.phase}.${srv.step}` : '';
      return `Running ${String(srv.method).replace(/_/g, ' ')}${stepText} in console…`;
    }
    return 'Running action…';
  }

  _effectiveRunningStepKey(releaseId = this.activeReleaseId) {
    if (this.runningStepKey) return this.runningStepKey;
    const srv = releaseId ? this.serverActiveActionByRelease.get(releaseId) : null;
    if (srv?.phase && srv?.step) return `${srv.phase}.${srv.step}`;
    return null;
  }

  _syncServerActiveAction(releaseId, activeAction) {
    if (!releaseId) return;
    const prev = this.serverActiveActionByRelease.get(releaseId) || null;
    if (activeAction && typeof activeAction === 'object') {
      this.serverActiveActionByRelease.set(releaseId, activeAction);
      if (releaseId === this.activeReleaseId && activeAction.mutating) {
        this.setOutputConsoleOpen(true);
      }
    } else {
      this.serverActiveActionByRelease.delete(releaseId);
    }
    const changed = JSON.stringify(prev) !== JSON.stringify(activeAction || null);
    if (changed && releaseId === this.activeReleaseId) {
      this.renderHeader();
      this.renderBoard();
      this.renderInspector();
    }
    if (!this.isReleaseBusy() && this._pendingAssetReloadFile && !this._reloadScheduled) {
      this._setPendingAssetReload(this._pendingAssetReloadFile);
    }
  }

  _formatBakeAiElapsed(startedAt) {
    if (!startedAt) return '';
    const ms = Date.now() - Date.parse(startedAt);
    if (!Number.isFinite(ms) || ms < 0) return '';
    const mins = Math.floor(ms / 60000);
    if (mins < 1) return `${Math.max(1, Math.floor(ms / 1000))}s`;
    if (mins < 60) return `${mins}m`;
    const hrs = Math.floor(mins / 60);
    return `${hrs}h ${mins % 60}m`;
  }

  _syncBakeAiTriageState(releaseId, triageState) {
    if (!releaseId) return;
    const prev = this.activeBakeAiTriageByRelease.get(releaseId) || null;
    if (triageState && typeof triageState === 'object' && triageState.step_id) {
      this.activeBakeAiTriageByRelease.set(releaseId, triageState);
    } else {
      this.activeBakeAiTriageByRelease.delete(releaseId);
    }
    const next = this.activeBakeAiTriageByRelease.get(releaseId) || null;
    if (releaseId === this.activeReleaseId) {
      this._renderBakeAiRunningIndicator();
      if (prev && !next) {
        showToast(`Tier 2 AI Rollout Deep-Dive finished for ${prev.step_id}`, 'ok');
        this.renderRolloutReportTab();
      }
    }
  }

  _renderBakeAiRunningIndicator() {
    const active = this.activeReleaseId
      ? this.activeBakeAiTriageByRelease.get(this.activeReleaseId) || null
      : null;
    const pill = this.els.bakeAiRunningPill;
    const pillText = this.els.bakeAiRunningPillText;
    if (pill) {
      if (active) {
        const reports = Array.isArray(this.snapshot?.bake_reports) ? this.snapshot.bake_reports : [];
        const match = reports.find((r) => r.step_id === active.step_id);
        const label = match?.ring_label || active.step_id;
        const elapsed = this._formatBakeAiElapsed(active.startedAt);
        const suffix = elapsed ? ` · ${elapsed}` : '';
        if (pillText) {
          pillText.textContent = `AI Deep-Dive running (${label}${suffix})`;
        }
        pill.title = `Tier 2 AI Rollout Deep-Dive is already running for monitor.${active.step_id} (${active.trigger || 'auto'}) — click to open Rollout Report`;
        pill.classList.remove('hidden');
      } else {
        pill.classList.add('hidden');
      }
    }
    const banner = document.getElementById('rolloutReportAiBanner');
    const bannerText = document.getElementById('rolloutReportAiBannerText');
    const aiBtn = document.getElementById('rolloutReportRunAiBtn');
    if (banner) {
      if (active) {
        const reports = Array.isArray(this.snapshot?.bake_reports) ? this.snapshot.bake_reports : [];
        const match = reports.find((r) => r.step_id === active.step_id);
        const label = match?.ring_label || active.step_id;
        const elapsed = this._formatBakeAiElapsed(active.startedAt);
        const suffix = elapsed ? ` (${elapsed} elapsed)` : '';
        if (bannerText) {
          bannerText.textContent = `Tier 2 Copilot AI Causal Deep-Dive & PR Attribution is already running for ${label}${suffix}… You can keep using the console while it finishes.`;
        }
        banner.classList.remove('hidden');
      } else {
        banner.classList.add('hidden');
      }
    }
    if (aiBtn) {
      if (active) {
        aiBtn.disabled = true;
        aiBtn.textContent = '✨ AI Deep-Dive Running…';
        aiBtn.title = `Already running for monitor.${active.step_id} — wait for it to finish before launching another run`;
      } else {
        aiBtn.disabled = false;
        aiBtn.textContent = '✨ Run AI Deep-Dive';
        aiBtn.title = 'Run Tier 2 AI Causal Deep-Dive & PR Attribution';
      }
    }
    if (active && !this._bakeAiElapsedTimer) {
      this._bakeAiElapsedTimer = setInterval(() => this._renderBakeAiRunningIndicator(), 15000);
    } else if (!active && this._bakeAiElapsedTimer) {
      clearInterval(this._bakeAiElapsedTimer);
      this._bakeAiElapsedTimer = null;
    }
  }

  _wireLiveRefresh() {
    const refreshIfStale = () => {
      if (this.isReleaseBusy() || this.initInProgress || this.setCcdInProgress || this._refreshInFlight) return;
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
      if (sseOpenedOnce && !this.isReleaseBusy() && !this.skillStreaming && !this.initInProgress && !this._refreshInFlight) {
        this.refreshIndex().catch(() => {});
      }
      sseOpenedOnce = true;
    };

    es.addEventListener('assets_updated', (e) => {
      if (this._reloadScheduled) return;
      let file = '';
      try {
        file = JSON.parse(e.data)?.file || '';
      } catch {}
      // Never force-reload unsolicited; surface a non-blocking Reload pill + Output Console log
      // so active AI conversations, open drawers, and report reading are never interrupted.
      this._setPendingAssetReload(file || 'assets');
    });

    es.addEventListener('action_state', (e) => {
      try {
        const payload = JSON.parse(e.data);
        if (payload?.release_id) {
          this._syncServerActiveAction(payload.release_id, payload.active_action || null);
        }
      } catch {}
    });

    es.addEventListener('bake_ai_triage_state', (e) => {
      try {
        const payload = JSON.parse(e.data);
        if (payload?.release_id) {
          this._syncBakeAiTriageState(payload.release_id, payload.active_bake_ai_triage || null);
        }
      } catch {}
    });

    es.addEventListener('snapshot', (e) => {
      try {
        this.els.releasesOfflineBanner.classList.add('hidden');
        const payload = JSON.parse(e.data);
        if (payload.scheduler) this.scheduler = payload.scheduler;
        if (payload.release_id && 'active_action' in payload) {
          this._syncServerActiveAction(payload.release_id, payload.active_action || null);
        }
        if (payload.release_id && 'active_bake_ai_triage' in payload) {
          this._syncBakeAiTriageState(payload.release_id, payload.active_bake_ai_triage || null);
        }
        if (payload.snapshot && payload.snapshot.release_id === this.activeReleaseId) {
          // Do not overwrite freshly mutating local state with a stale pre-action snapshot while runAction awaits completion
          if (!this.actionBusy) {
            this._applySnapshot(payload.snapshot, { preserveSelection: true });
          }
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
        if (payload.release_id && 'active_action' in payload) {
          this._syncServerActiveAction(payload.release_id, payload.active_action || null);
        }
        if (payload.release_id && 'active_bake_ai_triage' in payload) {
          this._syncBakeAiTriageState(payload.release_id, payload.active_bake_ai_triage || null);
        }
        if (payload.snapshot) {
          this._upsertSidebarSummaryFromSnapshot(payload.snapshot);
          saveCachedSnapshot(payload.snapshot).catch(() => {});
          if (payload.release_id === this.activeReleaseId) {
            this._applySnapshot(payload.snapshot, { preserveSelection: true });
          }
        } else if (!this.isReleaseBusy() && !this.skillStreaming) {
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
  }

  _handleOwnerAlert(alert) {
    if (!alert) return;
    const level = alert.kind === 'blocked' ? 'error' : 'warn';
    const title = String(alert.title || 'Owner Alert');
    const body = String(alert.body || '');
    this.appendOutputLog(level, 'alert', title, body);
  }

  async refreshIndex() {
    if (this._refreshInFlight) return;
    this._refreshInFlight = true;
    try {
      const data = await this.fetchJson('/api/releases');
      this.els.releasesOfflineBanner.classList.add('hidden');
      this.releases = Array.isArray(data.releases) ? data.releases : [];
      this.candidates = Array.isArray(data.candidates) ? data.candidates : [];
      this.hotfixDefaults = data.hotfix_defaults && typeof data.hotfix_defaults === 'object' ? data.hotfix_defaults : {};
      if (data.active_profile) this.activeProfile = data.active_profile;
      if (data.scheduler) this.scheduler = data.scheduler;
      await kvSet('releasesIndex', data);
      await pruneCachedSnapshots(this.releases.map((r) => r.release_id)).catch(() => {});

      this.renderSidebarList();
      this.renderHeader();

      const targetId =
        this.activeReleaseId && this.releases.some((r) => r.release_id === this.activeReleaseId)
          ? this.activeReleaseId
          : this.releases.find((r) => r.lifecycle_status !== 'error')?.release_id ||
            this.releases[0]?.release_id ||
            null;

      if (targetId) {
        await this.selectRelease(targetId, this.selectedKey);
      } else {
        this.activeReleaseId = null;
        this.snapshot = null;
        await kvSet('activeReleaseId', null).catch(() => {});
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
    const reqSeq = ++this._selectReleaseSeq;
    if (this._selectReleaseAbort) {
      try {
        this._selectReleaseAbort.abort();
      } catch {}
      this._selectReleaseAbort = null;
    }

    this.activeReleaseId = releaseId;
    await kvSet('activeReleaseId', releaseId);
    if (reqSeq !== this._selectReleaseSeq || this.activeReleaseId !== releaseId) return;
    this.renderSidebarList();

    // Paint any IndexedDB cached snapshot immediately on release switch (stale-while-revalidate)
    // so the main board switches instantaneously even if a background drain is running.
    let paintedFromCache = false;
    if (switchedRelease) {
      try {
        const cached = await getCachedSnapshot(releaseId);
        if (reqSeq !== this._selectReleaseSeq || this.activeReleaseId !== releaseId) return;
        if (cached && cached.release_id === releaseId) {
          paintedFromCache = true;
          this._applySnapshot(cached, { preserveSelection: false, preferredKey });
        }
      } catch {}
      this.connectSse();
    }

    const controller = new AbortController();
    this._selectReleaseAbort = controller;
    const timeoutId = setTimeout(() => controller.abort(), 30_000);

    try {
      const res = await this.fetchJson(`/api/releases/${encodeURIComponent(releaseId)}`, {
        signal: controller.signal,
      });
      if (reqSeq !== this._selectReleaseSeq || this.activeReleaseId !== releaseId) return;
      this.els.releasesOfflineBanner.classList.add('hidden');
      if (res.scheduler) this.scheduler = res.scheduler;
      if ('active_action' in res) {
        this._syncServerActiveAction(releaseId, res.active_action || null);
      }
      if ('active_bake_ai_triage' in res) {
        this._syncBakeAiTriageState(releaseId, res.active_bake_ai_triage || null);
      } else {
        this._renderBakeAiRunningIndicator();
      }
      if (res.snapshot && (!this.actionBusy || switchedRelease)) {
        await saveCachedSnapshot(res.snapshot);
        if (reqSeq !== this._selectReleaseSeq || this.activeReleaseId !== releaseId) return;
        this._applySnapshot(res.snapshot, {
          preserveSelection: !switchedRelease || paintedFromCache,
          preferredKey,
        });
      }
    } catch (err) {
      if (reqSeq !== this._selectReleaseSeq || this.activeReleaseId !== releaseId) return;
      if (err?.name === 'AbortError' && this._selectReleaseAbort !== controller) return;
      const isConnErr = this._isConnectionError(err);
      const cached = paintedFromCache ? this.snapshot : await getCachedSnapshot(releaseId);
      if (reqSeq !== this._selectReleaseSeq || this.activeReleaseId !== releaseId) return;
      if (cached && cached.release_id === releaseId) {
        if (isConnErr) {
          this.els.releasesOfflineBanner.classList.remove('hidden');
        } else {
          const reason = err?.name === 'AbortError' ? 'background drain busy' : (err?.message || 'worker busy');
          showToast(`Live refresh delayed (${reason}) — showing latest snapshot`, 'warn');
        }
        if (!paintedFromCache) {
          this._applySnapshot(cached, { preserveSelection: !switchedRelease, preferredKey });
        }
      } else {
        if (isConnErr) this.els.releasesOfflineBanner.classList.remove('hidden');
        showToast(`Could not load release ${releaseId}: ${err?.name === 'AbortError' ? 'request timed out' : err.message}`, 'danger');
      }
    } finally {
      clearTimeout(timeoutId);
      if (this._selectReleaseAbort === controller) {
        this._selectReleaseAbort = null;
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
    this.snapshot = snap;
    if (snap.active_profile) this.activeProfile = snap.active_profile;
    this._upsertSidebarSummaryFromSnapshot(snap);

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
    } else if (this.activeSubTab === 'rollout_report') {
      this.renderRolloutReportTab();
    }
  }

  setSubTab(tab) {
    if (tab === 'journal' || tab === 'activity') this.activeSubTab = 'activity';
    else if (tab === 'comms') this.activeSubTab = 'comms';
    else if (tab === 'rc_report') this.activeSubTab = 'rc_report';
    else if (tab === 'rollout_report') this.activeSubTab = 'rollout_report';
    else this.activeSubTab = 'board';
    this.renderEmptyVsBoard();
    this.renderHeader();
    if (this.activeSubTab === 'rc_report') {
      this.renderRcReportTab();
    } else if (this.activeSubTab === 'rollout_report') {
      this.renderRolloutReportTab();
    } else if (this.activeSubTab === 'comms') {
      this.renderCommunications();
    } else if (this.activeSubTab === 'activity') {
      this.renderActivityLog();
    }
    this._syncCopilotContextForActiveView();
  }

  renderEmptyVsBoard() {
    const hasRelease = Boolean(this.snapshot);
    const caps = this.snapshot?.capabilities || {};
    const hasRcReport = caps.has_rc_report !== false;
    const hasRolloutReport = caps.has_rollout_report !== false;

    if (this.activeSubTab === 'rc_report' && !hasRcReport) this.activeSubTab = 'board';
    if (this.activeSubTab === 'rollout_report' && !hasRolloutReport) this.activeSubTab = 'board';

    const isBoard = hasRelease && this.activeSubTab === 'board';
    const isRcReport = hasRelease && this.activeSubTab === 'rc_report' && hasRcReport;
    const isRolloutReport = hasRelease && this.activeSubTab === 'rollout_report' && hasRolloutReport;
    const isComms = hasRelease && this.activeSubTab === 'comms';
    const isActivity = hasRelease && this.activeSubTab === 'activity';

    this.els.subTabRcReportBtn?.classList.toggle('hidden', !hasRcReport);
    this.els.subTabRolloutReportBtn?.classList.toggle('hidden', !hasRolloutReport);

    this.els.releasesEmptyState.classList.toggle('hidden', hasRelease);
    this.els.topCardsStrip.classList.toggle('hidden', !isBoard);
    this.els.releaseSubTabs?.classList.toggle('hidden', !hasRelease);
    this.els.releaseSplitWorkspace.classList.toggle('hidden', !isBoard);
    this.els.rcReportPane?.classList.toggle('hidden', !isRcReport);
    this.els.rolloutReportPane?.classList.toggle('hidden', !isRolloutReport);
    this.els.commsPane?.classList.toggle('hidden', !isComms);
    this.els.drainJournalPane?.classList.toggle('hidden', !isActivity);

    const tabs = [
      [this.els.subTabBoardBtn, isBoard],
      [this.els.subTabRcReportBtn, isRcReport],
      [this.els.subTabRolloutReportBtn, isRolloutReport],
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
    if (this.els.rolloutReportCountBadge) {
      const bakeReports = Array.isArray(this.snapshot?.bake_reports) ? this.snapshot.bake_reports : [];
      const activeBake = bakeReports.find((r) => r.status === 'in_flight') || bakeReports[0];
      if (!activeBake) {
        this.els.rolloutReportCountBadge.textContent = '0';
      } else {
        const shortRing = String(activeBake.ring_label || '').replace(' Production', '').replace('100% ', '');
        const v = String(activeBake.verdict || 'healthy').toLowerCase();
        const tag =
          v === 'anomaly'
            ? `⚠ ${activeBake.anomaly_count || 1}`
            : v === 'degraded'
              ? `🔌 ${activeBake.degraded_count || 1}`
              : v === 'watch'
                ? '👀'
                : 'OK';
        this.els.rolloutReportCountBadge.textContent = `${shortRing} · ${tag}`;
      }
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

        const relKind = snapForRel?.release_kind || rel.release_kind || 'monthly';
        const relTargets = Array.isArray(snapForRel?.targets)
          ? snapForRel.targets
          : Array.isArray(rel.targets)
            ? rel.targets
            : ['sdk', 'authenticator'];
        const hotfixTag = this._formatHotfixBadge(relKind, relTargets);
        const scopeBadgeCls = relKind === 'hotfix' ? 'hotfix' : 'sched';
        const dateLabel = relKind === 'hotfix' ? `Date ${rel.ccd || 'TBD'}` : `CCD ${rel.ccd || 'TBD'}`;

        return `
          <div class="release-card ${isSelected ? 'selected' : ''}" data-select-release="${escapeHtml(rel.release_id)}">
            <div class="release-card-top">
              <span>${escapeHtml(rel.release_id)}</span>
              <span class="badge ${badgeCls}">${escapeHtml(badgeTxt)}</span>
            </div>
            ${hotfixTag ? `<div style="margin:3px 0 2px"><span class="badge ${scopeBadgeCls}">${escapeHtml(hotfixTag)}</span></div>` : ''}
            <div class="release-card-meta">
              ${escapeHtml(dateLabel)} · Owner: ${escapeHtml(ownerAlias)} (${done}/${total})
            </div>
            <div class="mini-bar">
              <span class="${pct >= 100 ? 'complete' : ''}" style="width:${Math.max(0, Math.min(100, pct))}%"></span>
            </div>
          </div>
        `;
      })
      .join('');
  }

  _formatHotfixBadge(releaseKind, targets) {
    const t = Array.isArray(targets) ? targets : ['sdk', 'authenticator'];
    const hasSdk = t.includes('sdk');
    const hasAuth = t.includes('authenticator');
    if (releaseKind === 'hotfix') {
      if (hasSdk && hasAuth) return '🔥 HOTFIX · SDK+Auth';
      if (hasSdk) return '🔥 HOTFIX · SDK';
      return '🔥 HOTFIX · Auth';
    }
    if (hasSdk && !hasAuth) return '📦 SDK ONLY';
    if (hasAuth && !hasSdk) return '📱 AUTH ONLY';
    return '';
  }

  _topCardById(id, snap = this.snapshot) {
    const tc = snap?.top_cards;
    if (Array.isArray(tc)) return tc.find((c) => c && c.id === id) || null;
    if (tc && typeof tc === 'object') return tc[id] || null;
    return null;
  }

  /* ---------------- Header & Top Cards Strip ---------------- */

  renderHeader() {
    const snap = this.snapshot;
    const hotfixTag = snap ? this._formatHotfixBadge(snap.release_kind, snap.targets) : '';
    this.els.releaseHeaderId.textContent = snap
      ? hotfixTag
        ? `${snap.release_id} · ${hotfixTag}`
        : snap.release_id
      : 'Releases';
    if (snap) {
      const cards = Array.isArray(snap.top_cards) ? snap.top_cards : [];
      const rcNum =
        cards.find((c) => c && c.rc_iteration != null)?.rc_iteration ??
        this._topCardById('orchestrator_pipeline', snap)?.rc_iteration ??
        this._topCardById('mrwp', snap)?.rc_iteration;
      const rcPart = rcNum != null ? ` · RC${rcNum}` : '';
      const playLiveTag = snap.halted && snap.halt_play_status?.still_live ? ' · 🚨 PLAY TRACK STILL LIVE' : '';
      const haltedSuffix = snap.halted ? ` · ⏸ HALTED (${snap.halt_reason || 'Paused'})${playLiveTag}` : '';
      const datePrefix = snap.release_kind === 'hotfix' ? 'Hotfix Date' : 'CCD';
      this.els.releaseCcdLabel.textContent = `${datePrefix} ${snap.ccd || 'TBD'}${rcPart} · ${snap.done}/${snap.total} (${snap.percent}%)${haltedSuffix}`;
    } else {
      this.els.releaseCcdLabel.textContent = 'No active release selected';
    }

    const isProd = String(this.activeProfile || 'test').toLowerCase() === 'prod';
    const liveWritesInTest = !isProd && Boolean(snap?.allow_prod_writes_in_test);
    this.els.profileBadgeBtn.className = `badge ${isProd ? 'prod' : liveWritesInTest ? 'warn' : 'test'}`;
    this.els.profileBadgeBtn.textContent = isProd
      ? '🟢 PROD PROFILE (Live Team Channels & DLs)'
      : liveWritesInTest
        ? '🧪 TEST PROFILE · ⚠ LIVE WRITES ON (Owner Emails + Prod ADO/Git)'
        : '🧪 TEST PROFILE (Owner Emails + Output Console)';
    this.els.profileBadgeBtn.title = isProd
      ? 'Scoped to this release only: emails, Teams announcements, and ADO/Git writes target PROD.'
      : liveWritesInTest
        ? 'Scoped to this release: emails/Teams route safely to you, AND allow_prod_writes_in_test: true is active in config/environment.local.yaml (live ADO/Git writes enabled).'
        : 'Scoped to this release only: emails & Teams route to you; un-sandboxed prod ADO/Git writes are blocked.';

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
      this.els.openAiDrawerBtn.classList.toggle('hidden', !snap);
      this._syncAiDrawerButton();
    }
    const releaseBusy = this.isReleaseBusy();
    if (this.els.commsFocusComposerBtn) {
      this.els.commsFocusComposerBtn.classList.toggle('hidden', !snap || !isCommsTab);
      this.els.commsFocusComposerBtn.disabled = !snap || releaseBusy;
    }

    this.els.drainReadyBtn.classList.toggle('hidden', !snap || isCommsTab || isRcReportTab);
    this.els.drainReadyBtn.textContent = isActivityTab ? '▶ Run Drain Now' : '▶ Drain Ready Steps';
    this.els.drainReadyBtn.disabled = !snap || releaseBusy || snap.halted;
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
      this.els.forceReverifyBtn.disabled = !showForceReverify || releaseBusy || Boolean(snap?.halted);
    }
    this.els.haltResumeBtn.disabled = !snap || releaseBusy;
    if (this.els.changeCcdBtn) {
      const now = new Date();
      const todayIso = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(
        now.getDate()
      ).padStart(2, '0')}`;
      const ccdItem = (snap?.entry_gate?.items || []).find((i) => i.id === 'ccd_confirmed');
      const canEditCcd = Boolean(
        snap &&
          snap.capabilities?.can_change_ccd !== false &&
          snap.release_kind !== 'hotfix' &&
          isBoardTab &&
          snap.lifecycle_status !== 'completed' &&
          snap.lifecycle_status !== 'complete' &&
          snap.lifecycle_status !== 'cancelled' &&
          (!snap.ccd || todayIso <= snap.ccd || snap.ccd_conflict || (ccdItem && !ccdItem.satisfied))
      );
      this.els.changeCcdBtn.classList.toggle('hidden', !canEditCcd);
      this.els.changeCcdBtn.disabled = !canEditCcd || releaseBusy;
    }
    if (snap?.halted) {
      this.els.haltResumeBtn.className = 'btn btn-success';
      this.els.haltResumeBtn.textContent = '▶ Resume';
      this.els.haltResumeBtn.title = 'Resume Release Console automation for this release';
    } else {
      this.els.haltResumeBtn.className = 'btn btn-danger';
      this.els.haltResumeBtn.textContent = '⏸ Halt';
      this.els.haltResumeBtn.title =
        'Pause Release Console automation ONLY (does NOT halt Google Play Console — halt in Play Console first for rollout emergencies)';
    }
  }

  renderTopCards() {
    const cards = Array.isArray(this.snapshot?.top_cards) ? this.snapshot.top_cards : [];
    if (!cards.length) {
      this.els.topCardsStrip.innerHTML = '';
      return;
    }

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
      const titleAttr = lane.title ? ` title="${escapeHtml(lane.title)}"` : '';
      if (lane.url) {
        return `<a class="${cls}" href="${escapeHtml(lane.url)}" target="_blank" rel="noopener noreferrer"${titleAttr}>${label}</a>`;
      }
      return `<span class="${cls}"${titleAttr}>${label}</span>`;
    };

    this.els.topCardsStrip.innerHTML = cards
      .map((card, idx) => {
        const num = idx + 1;
        const title = `${num}. ${escapeHtml(card.title || card.id || 'Card')}`;
        const rightChip = card.chip
          ? `<span class="mini-chip ${chipToneClass(card.chip.tone)}">${escapeHtml(card.chip.text || '')}</span>`
          : card.rc_iteration != null && card.kind === 'lanes'
            ? `<span class="mini-chip active">RC${escapeHtml(String(card.rc_iteration))}</span>`
            : '';

        if (card.kind === 'versions') {
          return `
            <div class="artifact-tile" data-card-id="${escapeHtml(card.id || '')}">
              <div class="artifact-label"><span>${title}</span>${rightChip}</div>
              <div class="artifact-sub" style="margin-top:4px;gap:4px">
                ${(card.items || [])
                  .map((it) => `<span class="mini-chip ver">${escapeHtml(it.name)} ${escapeHtml(it.version || '—')}</span>`)
                  .join('')}
              </div>
            </div>
          `;
        }

        if (card.kind === 'prs') {
          const items = Array.isArray(card.items) ? card.items : [];
          return `
            <div class="artifact-tile" data-card-id="${escapeHtml(card.id || '')}">
              <div class="artifact-label"><span>${title}</span>${rightChip}</div>
              <div class="artifact-sub pr-chips-grid" style="margin-top:5px;gap:4px">
                ${items.length > 0 ? items.map((pr) => renderLaneChip(pr)).join('') : `<span>${escapeHtml(card.sub || 'Awaiting PRs')}</span>`}
              </div>
            </div>
          `;
        }

        if (card.kind === 'rollout') {
          const ver = card.version || card.primary;
          const verUrl = card.version_url || card.url;
          const arts = Array.isArray(card.artifacts) ? card.artifacts : [];
          return `
            <div class="artifact-tile" data-card-id="${escapeHtml(card.id || '')}">
              <div class="artifact-label"><span>${title}</span>${rightChip}</div>
              ${ver ? `<div class="artifact-val">${renderPrimaryLink(ver, verUrl)}</div>` : ''}
              <div class="ring-dots">
                ${(card.rings || [])
                  .map((r) => `<span class="ring-pill ${escapeHtml(r.state || 'pending')}">${escapeHtml(r.label)}</span>`)
                  .join('')}
              </div>
              ${
                arts.length
                  ? `<div class="rollout-artifacts">${arts.map((a) => renderLaneChip({ ...a, label: `${a.label} ↗` })).join('')}</div>`
                  : ''
              }
            </div>
          `;
        }

        if (card.kind === 'lanes') {
          const lanes = Array.isArray(card.lanes) ? card.lanes : [];
          const hasPrimary = Boolean(card.primary);
          return `
            <div class="artifact-tile" data-card-id="${escapeHtml(card.id || '')}">
              <div class="artifact-label"><span>${title}</span>${rightChip}</div>
              ${hasPrimary ? `<div class="artifact-val">${renderPrimaryLink(card.primary, card.url)}</div>` : ''}
              <div class="artifact-sub" style="margin-top:${hasPrimary ? '4px' : '5px'};gap:4px">
                ${lanes.length > 0 ? lanes.map((ln) => renderLaneChip(ln)).join('') : `<span>${escapeHtml(card.sub || '')}</span>`}
              </div>
              ${lanes.length > 0 && card.sub && !hasPrimary ? `<div class="artifact-sub"><span>${escapeHtml(card.sub)}</span></div>` : ''}
            </div>
          `;
        }

        // Default: metric card
        return `
          <div class="artifact-tile" data-card-id="${escapeHtml(card.id || '')}">
            <div class="artifact-label"><span>${title}</span>${rightChip}</div>
            <div class="artifact-val">${renderPrimaryLink(card.primary, card.url)}</div>
            <div class="artifact-sub">
              <span>${escapeHtml(card.sub || '')}</span>
              ${card.rc_iteration != null ? `<span class="mini-chip ver">RC${escapeHtml(String(card.rc_iteration))}</span>` : ''}
            </div>
          </div>
        `;
      })
      .join('');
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
        <span class="legend-swatch"><span class="human-required-badge" aria-hidden="true">👤</span>Requires Human</span>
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
                      const needsHuman = it.verify === 'attest';
                      const isSettled = it.status === 'done' || it.status === 'pass' || it.status === 'attested' || it.status === 'skipped';
                      const humanBadge = needsHuman
                        ? `<span class="human-required-badge${isSettled ? ' done' : ''}" title="Requires human attestation" aria-label="Requires human attestation">👤</span>`
                        : '';
                      return `
                        <div class="step-row ${selected}" data-select-step="${escapeHtml(key)}">
                          <div class="step-icon">${statusIconHtml(it.status)}</div>
                          <div>
                            <div class="step-title">${humanBadge}${escapeHtml(it.name)}</div>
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
                        const isRunningNow = this._effectiveRunningStepKey() === key;
                        const rowIcon = isRunningNow
                          ? '<span class="btn-spinner" aria-label="Running step"></span>'
                          : statusIconHtml(st.status, st.raw_status);
                        const needsHuman = Boolean(
                          st.is_human || st.is_gate || st.requires_approval || st.auto_drainable === false
                        );
                        const humanTip = st.is_gate
                          ? 'Requires human approval decision'
                          : st.requires_approval
                            ? 'Requires human preview & approval'
                            : 'Requires human action or attestation';
                        const isSettled = st.status === 'done' || st.status === 'skipped';
                        const humanBadge = needsHuman
                          ? `<span class="human-required-badge${isSettled ? ' done' : ''}" title="${escapeHtml(humanTip)}" aria-label="${escapeHtml(humanTip)}">👤</span>`
                          : '';
                        return `
                          <div class="step-row ${selected}" data-select-step="${escapeHtml(key)}">
                            <div class="step-icon">${rowIcon}</div>
                            <div>
                              <div class="step-title">${humanBadge}${escapeHtml(st.name)}</div>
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

    this.els.boardPane.innerHTML = jumpBarHtml + legendHtml + octagonHtml + phasesHtml;
    this.els.boardPane.scrollTop = prevScrollTop;
  }

  _extractConsoleActions(rawText = '') {
    const allowed = new Set([
      'rerun_step',
      'retry_step',
      'complete_manually',
      'skip_step',
      'retry_failed_pipeline_stages',
      'verify_readiness',
      'queue_auth_ui_tests',
      'drain',
      'restart_worker',
      'sequence',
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

  _isConsoleActionSatisfied(action, msg, actIdx) {
    if (!action || action.type === 'open_url') return null;
    const rec = msg?.executedActions?.[actIdx];
    if (rec?.status === 'done') {
      return { done: true, label: rec.label || 'Executed' };
    }
    if (action.type === 'retry_step' && action.phase && action.step && this.snapshot?.phases) {
      const ph = this.snapshot.phases.find((p) => p.id === action.phase);
      const st = ph?.steps?.find((s) => s.id === action.step);
      if (st && (st.status === 'done' || st.status === 'skipped')) {
        return { done: true, label: 'Step Completed' };
      }
    }
    return null;
  }

  _isSensitiveUnblockAction(action) {
    if (!action || typeof action !== 'object') return false;
    const sensitiveTypes = new Set([
      'complete_manually',
      'skip_step',
      'retry_failed_pipeline_stages',
      'queue_auth_ui_tests',
    ]);
    if (action.requires_confirmation || action.irreversible || sensitiveTypes.has(action.type)) {
      return true;
    }
    if (action.type === 'sequence' && Array.isArray(action.steps)) {
      return action.steps.some((sub) => this._isSensitiveUnblockAction(sub));
    }
    return false;
  }

  async _runUnblockAction(action, { busyKey = null, msgIdx = null, actIdx = null } = {}) {
    const rid = this.activeReleaseId;
    if (!rid || !action) return;
    if (action.type === 'open_url' && action.url) {
      window.open(action.url, '_blank', 'noopener,noreferrer');
      return;
    }
    if (this._isSensitiveUnblockAction(action)) {
      const warnText =
        action.warning ||
        'This is a sensitive or external action that cannot be automatically undone once executed.';
      const details = [
        `⚠️ CONFIRM SENSITIVE ACTION`,
        '',
        `Action: ${action.label || action.type}`,
        action.description ? `What this does: ${action.description}` : '',
        '',
        `Warning: ${warnText}`,
        '',
        'Proceed and execute now?',
      ]
        .filter((line, i, arr) => !(line === '' && arr[i - 1] === ''))
        .join('\n');
      if (!window.confirm(details)) return;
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
      let targetStillBlocked = false;
      if (res?.ok === false) {
        const errMsg = res.error || res?.result?.summary || 'Remediation step reported an error';
        showToast(`❌ Action failed: ${errMsg}`, 'danger', 12000);
      } else {
        const snapPhases = res?.snapshot?.phases || [];
        if (action.phase && action.step) {
          const targetPh = snapPhases.find((p) => p.id === action.phase);
          const targetSt = targetPh?.steps?.find((s) => s.id === action.step);
          if (targetSt?.status === 'blocked') targetStillBlocked = true;
        }
        const blockedSteps = snapPhases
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

        if (!targetStillBlocked && msgIdx !== null && actIdx !== null) {
          const thread = this._getCopilotThread();
          const msg = thread?.messages?.[msgIdx];
          if (msg && typeof msg === 'object') {
            if (!msg.executedActions || typeof msg.executedActions !== 'object') {
              msg.executedActions = {};
            }
            msg.executedActions[actIdx] = {
              status: 'done',
              label: 'Executed',
              at: new Date().toISOString(),
            };
            this._persistCopilotThreads();
          }
        }
      }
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
      partner.status_label ||
      (partner.status === 'active'
        ? partner.template === 'authenticator'
          ? 'Active (Authenticator Rollout)'
          : 'Active (Phases 2–4 Heartbeat)'
        : partner.status === 'completed'
          ? 'Completed'
          : partner.status === 'paused'
            ? 'Paused'
            : 'Upcoming (Starts at Phase 2)');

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
                const realExecSteps = (r.executed_steps || []).filter(
                  (st) => !(st && typeof st === 'object' && String(st.to_status || '').toLowerCase() === 'pending')
                );
                const effStatus =
                  r.status === 'advanced_then_parked' && realExecSteps.length === 0 ? 'parked' : r.status;
                const statusLabels = {
                  advanced: 'Advanced',
                  advanced_then_parked: 'Advanced · Waiting',
                  parked: 'No Changes · Waiting',
                  complete: 'Complete',
                  halted: 'Halted',
                  cancelled: 'Cancelled',
                  interrupted: 'Interrupted',
                };
                const stText = statusLabels[effStatus] || effStatus || 'Unknown';
                const stTone =
                  effStatus === 'advanced' || effStatus === 'complete'
                    ? 'ok'
                    : effStatus === 'interrupted' || effStatus === 'error'
                      ? 'danger'
                      : r.waiting_blocked > 0
                        ? 'warn'
                        : effStatus === 'advanced_then_parked'
                          ? 'active'
                          : '';
                const dur =
                  typeof r.duration_ms === 'number'
                    ? r.duration_ms >= 1000
                      ? `${(r.duration_ms / 1000).toFixed(1)}s`
                      : `${r.duration_ms}ms`
                    : '';
                const prog =
                  r.entered_done != null && r.exited_done != null && r.phase_total != null
                    ? `${r.entered_done}→${r.exited_done}/${r.phase_total}`
                    : '—';
                const slotTime = r.expected_slot ? String(r.expected_slot).slice(11, 16) : '';
                const statusWordMap = {
                  in_flight: 'Active',
                  running: 'Running',
                  blocked: 'Blocked',
                  skipped: 'Skipped',
                  attested: 'Attested',
                };
                const execChips = realExecSteps.length
                  ? `<div style="display:flex;gap:4px;flex-wrap:wrap;margin-top:4px">${realExecSteps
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
                        const humanState = statusWordMap[toStatus] || toStatus;
                        const chipText = `${icon} ${escapeHtml(label)}${
                          !isDone && humanState ? ` (${escapeHtml(humanState)})` : ''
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
                const reasonLabels = {
                  paced_normal_cooldown: 'Cooldown Active',
                  immediate_new_hold: 'New Hold Detected',
                  no_actionable_hold: 'Running Cleanly',
                  escalation_cadence_due: 'Reminder Due',
                  interrupted: 'Superseded',
                  release_halted: 'Release Halted',
                  release_complete: 'Release Complete',
                  interactive_session: 'Interactive Session (In Console)',
                  no_email_needed: 'No Alert Needed',
                };
                const humanizeReason = (raw) => reasonLabels[raw] || String(raw || 'No Alert Needed').replace(/_/g, ' ');
                const emailParts = [];
                if (r.notification?.sent) {
                  emailParts.push(
                    `<div><span class="mini-chip ok">Owner Email Sent</span> <span class="journal-sub">${escapeHtml(
                      r.notification.subject || humanizeReason(r.notification.reason)
                    )}</span></div>`
                  );
                } else if (r.notification?.due) {
                  emailParts.push(
                    `<div><span class="mini-chip warn">Owner Email Due</span> <span class="journal-sub">${escapeHtml(
                      humanizeReason(r.notification.reason)
                    )}</span></div>`
                  );
                }
                if (r.partner_status?.sent) {
                  emailParts.push(
                    `<div><span class="mini-chip ok">Partner Email Sent</span> <span class="journal-sub">${escapeHtml(
                      r.partner_status.subject || humanizeReason(r.partner_status.reason)
                    )}</span></div>`
                  );
                }
                const emailCell = emailParts.length
                  ? emailParts.join('')
                  : `<span class="mini-chip">${escapeHtml(humanizeReason(r.notification?.reason))}</span>`;
                return `
                  <tr>
                    <td class="mono-cell">
                      ${escapeHtml(fmtTimestamp(r.started_at))}
                      <div class="journal-sub">${escapeHtml(dur)}</div>
                    </td>
                    <td>
                      <span class="mini-chip ${r.trigger === 'scheduled' ? 'active' : ''}">${escapeHtml(
                        r.trigger === 'scheduled' && slotTime
                          ? `2h Auto (${slotTime})`
                          : r.trigger === 'interactive'
                            ? 'Console Action'
                            : r.trigger === 'manual'
                              ? 'Manual Drain'
                              : r.trigger
                      )}</span>
                    </td>
                    <td><span class="mini-chip ${stTone}">${escapeHtml(stText)}</span></td>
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

    const isAuthPartnerTemplate = partner.template === 'authenticator';
    const isHotfixPreRollout = snap.release_kind === 'hotfix' && !partner.active && partner.status === 'upcoming';
    const composerHintHtml = isHotfixPreRollout
      ? 'Hotfix partner notifications are not needed until <strong>P3 (Authenticator Rollout Start)</strong>. Any note you save or update you send uses the <strong>Authenticator Rollout Status</strong> template.'
      : isAuthPartnerTemplate
        ? 'Add an optional personalized note from the Release Owner. Save it to include in the next automatic Authenticator Rollout update, or send a rollout status update right now using the <strong>Authenticator Rollout Status</strong> template.'
        : 'Add an optional personalized note from the Release Owner. Save it to include in the next automatic Partner Heartbeat, or send a Partner Status update right now using the unified status email template.';
    const saveNoteBtnLabel = isAuthPartnerTemplate
      ? '💾 Save Note for Next Rollout Update'
      : '💾 Save Note for Next Heartbeat';
    const savedNoteStatusHtml = savedNote
      ? `<span class="mini-chip ok">${isAuthPartnerTemplate ? 'Saved for next rollout update' : 'Saved for next heartbeat'}</span>`
      : isAuthPartnerTemplate
        ? 'No pending note queued for the next automatic rollout update.'
        : 'No pending note queued for the next automatic heartbeat.';

    const commsHtml = `
      <div class="card partner-composer-card" id="partnerComposerCard">
        <div class="card-title" style="color:var(--accent)">
          <span>✉️ Send Partner Update &amp; Owner Note</span>
          <span class="badge ${isTestProfile ? 'test' : 'prod'}">${escapeHtml(composerRecipientLabel)}</span>
        </div>
        <div style="font-size:12.5px;color:var(--text-secondary);margin-bottom:8px">
          ${composerHintHtml}
        </div>
        <textarea
          id="partnerOwnerNoteInput"
          class="partner-note-textarea"
          placeholder="${escapeHtml(
            isAuthPartnerTemplate
              ? 'Optional note for Authenticator rollout partners (e.g. hotfix targets login regression; monitoring Beta bake)...'
              : 'Optional note for partners (e.g. Bug Bash starts at 2 PM PT today; Broker 16.9.0 includes new flight checks)...'
          )}"
        >${escapeHtml(draftNote)}</textarea>
        <div class="partner-composer-actions">
          <div style="font-size:11.5px;color:var(--text-muted)">
            ${savedNoteStatusHtml}
          </div>
          <div class="partner-composer-btns">
            <button type="button" class="btn" data-partner-action="preview">👁 Preview Email</button>
            <button type="button" class="btn" data-partner-action="save-note">${saveNoteBtnLabel}</button>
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
            <span>📣 ${escapeHtml(partner.purpose || 'Partner Progress Email')}</span>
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
          <span>📜 Drain &amp; Activity Run Log (<code>drain-runs.jsonl</code>)</span>
          <span>${runs.length} run(s)</span>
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
    if (this.isReleaseBusy()) {
      this._setInspectorBusy(true, this._effectiveBusyLabel());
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
            status: m.streaming ? 'streaming' : m.status || 'done',
            contextLabel: m.contextLabel || '',
            modelId: m.modelId || '',
            mcpLabel: m.mcpLabel || '',
            tools: Array.isArray(m.tools) ? m.tools.slice(-8) : [],
          })),
        }));
      out[rid] = { activeId: bucket.activeId, threads: nonEmptyOrActive };
    }
    kvSet('copilotSessionsByRelease', out).catch(() => {});
  }

  _persistCopilotThreadsThrottled() {
    if (this._persistCopilotTimer) return;
    this._persistCopilotTimer = setTimeout(() => {
      this._persistCopilotTimer = null;
      this._persistCopilotThreads();
    }, 1500);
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

  _activeReportContext(sel = this._findSelection()) {
    const snap = this.snapshot;
    if (!snap) return null;
    const tab = this.activeSubTab || 'board';

    const bakeReports = Array.isArray(snap.bake_reports) ? snap.bake_reports : [];
    const selBakeStepId =
      sel?.kind === 'step' && sel.phase?.id === 'monitor' && String(sel.step?.id || '').startsWith('bake_')
        ? sel.step.id
        : null;
    if ((tab === 'rollout_report' && bakeReports.length) || selBakeStepId) {
      const targetStepId = tab === 'rollout_report' ? this.selectedRolloutStepId || selBakeStepId : selBakeStepId;
      const report =
        bakeReports.find((r) => r.step_id === targetStepId) ||
        (tab === 'rollout_report' ? bakeReports[0] : null);
      if (report) {
        const monPhase = (snap.phases || []).find((p) => p.id === 'monitor');
        const stepObj = (monPhase?.steps || []).find((s) => s.id === report.step_id) || null;
        return { kind: 'rollout', report, step: stepObj };
      }
    }

    const rcReports = Array.isArray(snap.rc_reports) ? snap.rc_reports : [];
    const selRcStep =
      sel?.kind === 'step' &&
      sel.phase?.id === 'build_verify' &&
      ['rc_report_generate', 'rc_report_notify', 'rc_report_gate'].includes(sel.step?.id);
    if ((tab === 'rc_report' || selRcStep) && rcReports.length) {
      const report =
        rcReports.find((r) => normalizeReportHref(r.url) === normalizeReportHref(this.selectedRcReportUrl)) ||
        rcReports[0];
      if (report) {
        const bvPhase = (snap.phases || []).find((p) => p.id === 'build_verify');
        const gateStep = (bvPhase?.steps || []).find((s) => s.id === 'rc_report_gate') || null;
        return { kind: 'rc', report, gateStep };
      }
    }

    return null;
  }

  _syncCopilotContextForActiveView(sel = this._findSelection()) {
    this._updateCopilotContextBadge(sel);
    if (this.els.acpDrawerInput) {
      const repCtx = this._activeReportContext(sel);
      if (repCtx?.kind === 'rollout') {
        this.els.acpDrawerInput.placeholder = `Ask about ${repCtx.report.ring_label} Rollout Report (anomalies, Play Vitals, Kusto, PRs)…`;
      } else if (repCtx?.kind === 'rc') {
        this.els.acpDrawerInput.placeholder = `Ask about ${repCtx.report.label || 'RC Verification Report'} (failures, owners, gate)…`;
      } else {
        this.els.acpDrawerInput.placeholder =
          'Ask anything about this release or step… (Enter to send, Shift+Enter for newline)';
      }
    }
    if (this.els.acpLog && !this._getCopilotThread().messages.length) {
      this._renderCopilotThread();
    }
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

      const orchCard = this._topCardById('orchestrator_pipeline', snap);
      const mrwpCard = this._topCardById('mrwp', snap);
      const authBuildCard = this._topCardById('auth_build_ecs', snap);
      const authUiCard = this._topCardById('auth_ui_testing', snap);
      const versCard = this._topCardById('sdk_versions', snap);
      const pipeParts = [];
      if (orchCard?.primary && orchCard.primary !== 'Not yet triggered') {
        pipeParts.push(`Orchestrator ${orchCard.primary} (${orchCard.chip?.text || ''})`);
      }
      for (const ln of mrwpCard?.lanes || []) {
        if (ln?.label) pipeParts.push(`MRWP ${ln.label}`);
      }
      if (authBuildCard?.primary && authBuildCard.primary !== '—') {
        pipeParts.push(`Auth Build ${authBuildCard.primary} (${authBuildCard.sub || ''})`);
      }
      if (authUiCard?.primary && authUiCard.primary !== '—') {
        pipeParts.push(`Auth UI ${authUiCard.primary}`);
      }
      if (pipeParts.length) lines.push(`Pipelines: ${pipeParts.join(' | ')}`);

      const versions = versCard?.items || snap.versions;
      if (Array.isArray(versions)) {
        const verParts = versions
          .filter((v) => (v?.version || v?.value) && (v.version || v.value) !== '—' && (v.version || v.value) !== 'TBD')
          .map((v) => `${v.name || v.label}=${v.version || v.value}`);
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

      const attention = (snap.phases || [])
        .flatMap((p) => (p.steps || []).map((s) => ({ key: s.key || `${p.id}.${s.id}`, status: s.status, note: s.note })))
        .filter((s) => ['blocked', 'running', 'in_flight', 'gate', 'ready'].includes(s.status));
      if (attention.length) {
        lines.push(
          `Active / Attention Steps: ${attention
            .slice(0, 8)
            .map((s) => `${s.key}=${s.status}${s.note ? ` (${String(s.note).slice(0, 80)})` : ''}`)
            .join(' ; ')}`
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

    const repCtx = this._activeReportContext(sel);
    if (repCtx?.kind === 'rollout' && repCtx.report) {
      const r = repCtx.report;
      const d = repCtx.step?.data && typeof repCtx.step.data === 'object' ? repCtx.step.data : {};
      badgeText = `📊 ${r.ring_label} (${r.verdict || 'healthy'}) · monitor.${r.step_id}`;
      contextKey += `|rollout:${r.step_id}|${r.verdict || ''}|${r.checked_at || ''}|${r.ai_triage?.generated_at || ''}`;
      lines.push('');
      lines.push(`Active Rollout Health Report: ${r.label || r.ring_label} (step monitor.${r.step_id})`);
      lines.push(
        `Ring Verdict: ${r.verdict || 'healthy'} | App: ${r.app_version || 'n/a'} vs Baseline: ${
          r.baseline_version || 'n/a'
        }${d.broker_version ? ` | Broker: ${d.broker_version}` : ''} | Bake: ${
          r.elapsed_business_days ?? '?'
        }/${r.required_business_days ?? 2} biz days${
          r.adoption_pct != null ? ` | Adoption: ${r.adoption_pct}%` : ''
        }${r.play_anr_pct != null ? ` | Play ANR: ${r.play_anr_pct}%` : ''}${
          r.play_crash_pct != null ? ` | Play Crash: ${r.play_crash_pct}%` : ''
        }`
      );
      const snapPath = r.snapshot_path || d.snapshot_path || '';
      const htmlPath = r.path || d.report_path || '';
      if (snapPath) {
        lines.push(
          `Full Rollout Snapshot JSON (read this file for full Play crash/ANR clusters, Kusto 13-MV & Broker tables, IcMs, and PR attributions): ${snapPath}`
        );
      }
      if (htmlPath) lines.push(`Rollout HTML Report: ${htmlPath}`);
      const anomalies = Array.isArray(d.anomalies) ? d.anomalies : [];
      if (anomalies.length) {
        lines.push(
          `Active Anomalies (${anomalies.length}): ${anomalies
            .slice(0, 6)
            .map((a) => `[${a.source || 'signal'}] ${a.title || a.code || ''}: ${String(a.detail || '').slice(0, 160)}`)
            .join(' ; ')}`
        );
      }
      const degraded = Array.isArray(d.degraded) ? d.degraded : [];
      if (degraded.length) {
        lines.push(
          `Degraded Signals (${degraded.length}): ${degraded
            .slice(0, 6)
            .map((g) => `[${g.source || g.key || 'signal'}] ${String(g.detail || '').slice(0, 140)}`)
            .join(' ; ')}`
        );
      }
      const warnings = Array.isArray(d.warnings) ? d.warnings : [];
      if (warnings.length) {
        lines.push(
          `Warnings (${warnings.length}): ${warnings
            .slice(0, 5)
            .map((w) => `[${w.source || 'signal'}] ${String(w.detail || '').slice(0, 140)}`)
            .join(' ; ')}`
        );
      }
      if (d.kusto_summary && typeof d.kusto_summary === 'object') {
        lines.push(`Kusto Summary: ${JSON.stringify(d.kusto_summary).slice(0, 400)}`);
      }
      const ai = r.ai_triage || d.ai_triage;
      if (ai && typeof ai === 'object') {
        lines.push(
          `Tier 2 AI Deep-Dive (${ai.verdict || 'n/a'} · ${ai.generated_at || ''}): ${String(ai.summary || '').slice(
            0,
            500
          )}`
        );
        if (Array.isArray(ai.recommended_actions) && ai.recommended_actions.length) {
          lines.push(
            `AI Recommended Actions: ${ai.recommended_actions
              .slice(0, 4)
              .map((x) => String(x).slice(0, 160))
              .join(' ; ')}`
          );
        }
      }
    } else if (repCtx?.kind === 'rc' && repCtx.report) {
      const r = repCtx.report;
      badgeText = `📄 ${r.label || `RC${r.rc ?? ''} Report`}`;
      contextKey += `|rc:${r.rc ?? ''}|${r.generated_at || ''}|${r.content_sha256 || ''}`;
      lines.push('');
      lines.push(`Active RC Verification Report: ${r.label || 'RC Verification Report'}`);
      if (r.subject) lines.push(`Subject: ${r.subject}`);
      if (r.path) lines.push(`RC HTML Report Path (read this file for full test-suite tables & failures): ${r.path}`);
      const diag = repCtx.gateStep?.data?.ai_diagnosis;
      if (diag && typeof diag === 'object' && diag.headline) {
        lines.push(
          `RC AI Failure Triage: ${diag.headline}${diag.summary ? ` — ${String(diag.summary).slice(0, 400)}` : ''}`
        );
      }
    }

    return {
      badgeText,
      contextKey,
      summary: lines.join('\n'),
    };
  }

  _computeAutoMcpsForSelection(sel = this._findSelection()) {
    const chosen = new Set();
    const repCtx = this._activeReportContext(sel);
    if (repCtx?.kind === 'rollout') {
      chosen.add('kusto');
      chosen.add('icm');
      chosen.add('ado');
    } else if (repCtx?.kind === 'rc') {
      chosen.add('ado');
      chosen.add('kusto');
    }
    if (!sel && chosen.size === 0) {
      return ['ado', 'icm'];
    }
    if (sel.kind === 'readiness') {
      const id = String(sel.item?.id || '').toLowerCase();
      if (/oncall|oce|icm|incident/.test(id)) {
        chosen.add('icm');
        chosen.add('workiq');
      } else if (/ccd|calendar|schedule|roster/.test(id)) {
        chosen.add('workiq');
        chosen.add('ado');
      } else {
        chosen.add('ado');
        chosen.add('icm');
      }
    } else if (sel.kind === 'step' && sel.step) {
      const p = String(sel.phase?.id || '').toLowerCase();
      const s = String(sel.step?.id || '').toLowerCase();
      const reqTools = Array.isArray(sel.step.required_tools) ? sel.step.required_tools : [];
      for (const raw of reqTools) {
        const t = String(raw || '').toLowerCase();
        if (t === 'az') chosen.add('ado');
        else if (t === 'kusto') chosen.add('kusto');
        else if (t === 'icm') chosen.add('icm');
        else if (t === 'workiq' || t === 'microsoft_teams') chosen.add('workiq');
      }
      if (p === 'monitor') {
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
      } else if (['ccd', 'finalize', 'rollout_start'].includes(p)) {
        chosen.add('ado');
      }
    }
    if (chosen.size === 0) {
      chosen.add('ado');
      chosen.add('icm');
    }
    return MCP_GROUPS.map((g) => g.id).filter((id) => chosen.has(id));
  }

  _renderMcpPillAndPopover(sel = this._findSelection()) {
    const pill = this.els.acpMcpPillBtn;
    const pop = this.els.acpMcpPopover;
    if (!pill) return;
    const autoIds = this._computeAutoMcpsForSelection(sel);
    const isManual = this.mcpMode === 'manual';
    const activeIds = isManual ? MCP_GROUPS.map((g) => g.id).filter((id) => this.manualMcps.has(id)) : autoIds;
    const shortList = activeIds.length ? activeIds.join(', ') : 'none';
    pill.textContent = isManual ? `🔌 Pin · ${shortList}` : `🔌 Auto · ${shortList}`;
    pill.classList.toggle('is-manual', isManual);
    pill.setAttribute('aria-expanded', String(this.mcpPopoverOpen));
    pill.title = isManual
      ? `Pinned MCP servers (${shortList}) — click to adjust or switch back to Smart Auto`
      : `Smart Auto MCP routing for current step (${shortList}) — click to inspect or override`;

    if (!pop) return;
    pop.classList.toggle('hidden', !this.mcpPopoverOpen);
    if (!this.mcpPopoverOpen) return;

    const optionsHtml = MCP_GROUPS.map((g) => {
      const checked = activeIds.includes(g.id);
      return `
        <label class="acp-mcp-option">
          <input type="checkbox" data-mcp-toggle-id="${escapeHtml(g.id)}" ${checked ? 'checked' : ''} />
          <span>
            <strong>${escapeHtml(g.label)}</strong>
            <span class="acp-mcp-option-sub">${escapeHtml(g.desc)}</span>
          </span>
        </label>
      `;
    }).join('');

    pop.innerHTML = `
      <div class="acp-mcp-mode-row">
        <button type="button" class="acp-mcp-mode-btn ${!isManual ? 'active' : ''}" data-mcp-mode="auto">✨ Smart Auto</button>
        <button type="button" class="acp-mcp-mode-btn ${isManual ? 'active' : ''}" data-mcp-mode="manual">🎛 Manual Pin</button>
      </div>
      <div class="toolbar-hint" style="margin-bottom:6px;font-size:11px">
        ${
          isManual
            ? 'Pinned MCP servers stay attached on every turn until you switch back to Smart Auto.'
            : `Auto-selected for this step (<code>${escapeHtml(shortList)}</code>) + prompt keywords. Unneeded MCPs stay off to save tokens &amp; context.`
        }
      </div>
      <div>${optionsHtml}</div>
    `;
  }

  _updateCopilotContextBadge(sel) {
    this._renderMcpPillAndPopover(sel);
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
        label: `🧭 Explain ${it?.id || 'Readiness Check'}`,
        sub: 'Inspect what this entry-gate check verifies and how to satisfy it.',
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
        label: `🩺 Diagnose ${step.id} Blocker`,
        sub: 'Pinpoint the root cause from live state & ADO logs and suggest a 1-click fix.',
        skill: 'release-helper',
        phase: phase.id,
        step: step.id,
        prompt: `Diagnose why release ${this.activeReleaseId} step ${stepKey} (${step.name}) is blocked and explain the exact next step — read-only, do not execute, drain, or send anything.`,
      };
    }
    return {
      label: `🔍 Explain ${step.id}`,
      sub: `Summarize ${step.name} status, inputs, and what happens next.`,
      skill: 'release-orchestrator',
      phase: phase.id,
      step: step.id,
      prompt: `Inspect and explain release ${this.activeReleaseId} step ${stepKey} (${step.name}) — read-only, do not execute, drain, or send anything.`,
    };
  }

  _renderCopilotQuickBar(sel = this._findSelection()) {
    if (!this.els.acpQuickBar) return;
    const rawReports =
      sel?.kind === 'step' && Array.isArray(sel.step?.data?.skill_reports)
        ? sel.step.data.skill_reports
        : [];

    // Keep unique, valid report links (newest first) and skip stray repo source paths like index.html
    const seenUrls = new Set();
    const validReports = [];
    for (let i = rawReports.length - 1; i >= 0 && validReports.length < 3; i -= 1) {
      const rep = rawReports[i];
      const href = normalizeReportHref(rep?.url);
      if (!href || seenUrls.has(href)) continue;
      let filename = '';
      if (href.startsWith('/api/releases/report?')) {
        try {
          const decoded = new URL(href, window.location.origin).searchParams.get('path') || '';
          const normPath = decoded.replace(/\\/g, '/').toLowerCase();
          if (normPath && !/(?:^|\/)(?:android-release-reports|android-oce-reports)\//.test(normPath)) {
            continue;
          }
          filename = decoded.replace(/\\/g, '/').split('/').pop() || '';
        } catch {}
      } else {
        filename = href.split('?')[0].split('/').pop() || '';
      }
      seenUrls.add(href);
      validReports.push({ rep, href, filename });
    }

    if (validReports.length === 0) {
      this.els.acpQuickBar.innerHTML = '';
      if (this.els.acpLog && !this._getCopilotThread().messages.length) {
        this._renderCopilotThread();
      }
      return;
    }

    this.els.acpQuickBar.innerHTML = `<div class="acp-saved-reports">
      ${validReports
        .map(({ rep, href, filename }) => {
          const label = filename || (rep.skill ? `/${rep.skill} report` : 'Saved AI Report');
          const tip = [rep.skill ? `/${rep.skill}` : null, rep.at || null].filter(Boolean).join(' · ');
          return `<a class="mini-chip" href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(
            tip
          )}">📄 ${escapeHtml(label)} ↗</a>`;
        })
        .join('')}
    </div>`;
    if (this.els.acpLog && !this._getCopilotThread().messages.length) {
      this._renderCopilotThread();
    }
  }

  _formatToolPillTitle(tool) {
    const raw = String(tool?.title || 'Running tool…').replace(/\s+/g, ' ').trim();
    if (!raw) return 'Running tool…';
    if (/^@['"]|\|\s*python\b|^python(?:\.exe)?\s+-c\b/i.test(raw)) {
      return 'Inline Python inspection';
    }
    if (/^(?:Set-Location|Get-ChildItem|Get-Content|Select-String|Invoke-RestMethod)\b/i.test(raw) && raw.length > 56) {
      const cmd = raw.split(/\s+/)[0];
      return `PowerShell · ${cmd}`;
    }
    return raw.length > 64 ? `${raw.slice(0, 61).trimEnd()}…` : raw;
  }

  _renderCopilotThread() {
    this._renderCopilotHistorySelect();
    if (!this.els.acpLog) return;
    const thread = this._getCopilotThread();
    if (!thread.messages.length) {
      const sel = this._findSelection();
      const repCtx = this._activeReportContext(sel);
      const qa = this._defaultQuickAction(sel);
      const auditPrompt = this.activeReleaseId
        ? `Audit the health of release ${this.activeReleaseId} across all phases, recent drains, checkpoints, and active/blocked/running steps. Flag only genuine blockers, stuck steps, or anomalies backed by live state/ADO evidence, and include 1-click console-action button(s) only when confident an allowlisted action resolves the root cause — read-only, do not execute or mutate state.`
        : '';
      const starterCards = [];
      if (repCtx?.kind === 'rollout' && repCtx.report) {
        const r = repCtx.report;
        const ring = r.ring_label || r.step_id;
        const cards = [
          {
            label: `🔍 Explain ${ring} Anomalies & Findings`,
            sub: 'Break down the report’s anomalies, warnings, and AI Deep-Dive findings (new vs pre-existing).',
            skill: 'release-monitoring-report',
            prompt: `Read the full ${ring} Rollout Report snapshot JSON in the attached context and explain every anomaly, warning, degraded signal, and Tier 2 AI finding clearly — separating net-new regressions from pre-existing issues — read-only.`,
          },
          {
            label: `🚦 Is ${ring} Safe to Promote or Should We Hold?`,
            sub: 'Weigh Play Vitals, Kusto 13-MV & Broker health, IcMs, and adoption for a go/no-go recommendation.',
            skill: 'release-monitoring-report',
            prompt: `Based on the ${ring} Rollout Report snapshot JSON in the attached context, give a concrete Promote vs Hold recommendation citing Play ANR/Crash rates, new error clusters, Kusto Authenticator/Broker deltas, active IcMs, and adoption — read-only.`,
          },
          {
            label: `📈 Deep-Dive Crash Clusters & Suspect PRs`,
            sub: 'Inspect the top Play crash/ANR clusters and suspect commits/PRs behind any regression.',
            skill: 'release-monitoring-report',
            prompt: `Read the ${ring} Rollout Report snapshot JSON in the attached context and walk through the top net-new Play crash/ANR clusters, stack causes, and any code/PR attributions — read-only.`,
          },
        ];
        for (const c of cards) {
          starterCards.push(`
            <button
              type="button"
              class="acp-starter-card"
              data-run-skill="${escapeHtml(c.skill)}"
              data-skill-phase="monitor"
              data-skill-step="${escapeHtml(r.step_id)}"
              data-skill-label="${escapeHtml(c.label)}"
              data-skill-prompt="${escapeHtml(c.prompt)}"
            >
              <strong>${escapeHtml(c.label)}</strong>
              <span>${escapeHtml(c.sub)}</span>
            </button>
          `);
        }
      } else if (repCtx?.kind === 'rc' && repCtx.report) {
        const r = repCtx.report;
        const lbl = r.label || 'RC Verification Report';
        const cards = [
          {
            label: `🔍 Explain ${lbl} Failures`,
            sub: 'Summarize failing MRWP/Auth suites, flaky vs deterministic blockers, and owners.',
            skill: 'release-helper',
            prompt: `Read the ${lbl} HTML file in the attached context and explain the failing test suites, likely root causes (infra flake vs code regression), and what needs attention before approving rc_report_gate — read-only.`,
          },
          {
            label: `🚦 Should We Approve rc_report_gate?`,
            sub: 'Check pass-rate gates across MRWP Local, MRWP ECS, and Authenticator ECS.',
            skill: 'release-orchestrator',
            prompt: `Review ${lbl} in the attached context and recommend whether rc_report_gate is safe to approve, needs a retry, or requires a cherry-pick — read-only.`,
          },
        ];
        for (const c of cards) {
          starterCards.push(`
            <button
              type="button"
              class="acp-starter-card"
              data-run-skill="${escapeHtml(c.skill)}"
              data-skill-phase="build_verify"
              data-skill-step="rc_report_gate"
              data-skill-label="${escapeHtml(c.label)}"
              data-skill-prompt="${escapeHtml(c.prompt)}"
            >
              <strong>${escapeHtml(c.label)}</strong>
              <span>${escapeHtml(c.sub)}</span>
            </button>
          `);
        }
      } else if (qa) {
        starterCards.push(`
          <button
            type="button"
            class="acp-starter-card"
            data-run-skill="${escapeHtml(qa.skill)}"
            data-skill-phase="${escapeHtml(qa.phase)}"
            data-skill-step="${escapeHtml(qa.step)}"
            data-skill-label="${escapeHtml(qa.label)}"
            data-skill-prompt="${escapeHtml(qa.prompt)}"
          >
            <strong>${escapeHtml(qa.label)}</strong>
            <span>${escapeHtml(qa.sub || '')}</span>
          </button>
        `);
      }
      if (this.activeReleaseId) {
        starterCards.push(`
          <button
            type="button"
            class="acp-starter-card"
            data-run-skill="release-orchestrator"
            data-skill-phase=""
            data-skill-step=""
            data-skill-label="🩺 Audit Whole Release"
            data-skill-prompt="${escapeHtml(auditPrompt)}"
          >
            <strong>🩺 Audit Whole Release</strong>
            <span>Scan all phases, checkpoints, and recent drains for blockers or anomalies.</span>
          </button>
        `);
      }
      this.els.acpLog.innerHTML = `
        <div class="acp-empty-state">
          <div>
            <div class="acp-empty-title">How can I help with ${escapeHtml(this.activeReleaseId || 'this release')}?</div>
            <div class="acp-empty-sub">Live step context &amp; relevant MCP tools attach automatically. Read-only unless you ask to execute.</div>
          </div>
          ${starterCards.length ? `<div class="acp-starter-grid">${starterCards.join('')}</div>` : ''}
        </div>
      `;
      return;
    }
    this.els.acpLog.innerHTML = thread.messages
      .map((msg, msgIdx) => {
        if (msg.role === 'user') {
          return `
            <div class="acp-turn acp-turn-user">
              ${msg.contextLabel ? `<div class="acp-user-ctx">${escapeHtml(msg.contextLabel)}</div>` : ''}
              <div class="acp-user-bubble">${escapeHtml(msg.text)}</div>
            </div>
          `;
        }
        const tools = Array.isArray(msg.tools) ? msg.tools : [];
        const fmtDur = (ms) => {
          const secs = Math.max(0, Math.floor((ms || 0) / 1000));
          if (secs < 60) return `${secs}s`;
          const m = Math.floor(secs / 60);
          const s = String(secs % 60).padStart(2, '0');
          return `${m}:${s}`;
        };
        let toolsHtml = '';
        if (msg.streaming) {
          const nowMs = Date.now();
          const turnStart = Number(msg.startedAt) || nowMs;
          const phaseLabel = msg.phaseLabel || (tools.length ? 'Running tool…' : 'Analyzing…');
          const thoughtRaw = String(msg.thoughtText || '').trim();
          const thoughtLines = thoughtRaw
            ? thoughtRaw
                .split(/\r?\n/)
                .map((l) => l.trim())
                .filter(Boolean)
            : [];
          const thoughtSnippet = thoughtLines.length
            ? thoughtLines.slice(-2).join(' ').slice(-220)
            : '';

          const hiddenCount = Math.max(0, tools.length - 6);
          const visibleTools = tools.slice(-6);
          const toolRowsHtml = visibleTools
            .map((t) => {
              const isDone = t.status === 'completed';
              const isFail = t.status === 'failed' || t.status === 'error';
              const icon = isDone
                ? '<span class="acp-act-ok">✔</span>'
                : isFail
                  ? '<span class="acp-act-err">✖</span>'
                  : '<span class="btn-spinner" aria-hidden="true"></span>';
              const fullTitle = String(t.rawTitle || t.title || 'Running tool…').trim();
              const shortTitle = this._formatToolPillTitle(t);
              const tStart = Number(t.startedAt) || turnStart;
              const tElapsed = isDone || isFail
                ? fmtDur((Number(t.finishedAt) || nowMs) - tStart)
                : fmtDur(nowMs - tStart);
              const durAttr = !isDone && !isFail ? ` data-acp-tool-start="${tStart}"` : '';
              const outSnippet = t.outputSnippet
                ? `<div class="acp-act-out">${escapeHtml(t.outputSnippet)}</div>`
                : '';
              return `
                <div class="acp-act-row ${isDone ? 'done' : isFail ? 'fail' : 'running'}" title="${escapeHtml(fullTitle)}">
                  <div class="acp-act-row-main">
                    ${icon}
                    <span class="acp-act-title">${escapeHtml(shortTitle)}</span>
                    <span class="acp-act-dur"${durAttr}>${escapeHtml(tElapsed)}</span>
                  </div>
                  ${outSnippet}
                </div>
              `;
            })
            .join('');

          toolsHtml = `
            <div class="acp-activity-panel">
              <div class="acp-activity-head">
                <span class="btn-spinner" aria-hidden="true"></span>
                <span class="acp-activity-phase">${escapeHtml(phaseLabel)}</span>
                ${
                  tools.length
                    ? `<span class="acp-activity-meta">${tools.length} step${tools.length === 1 ? '' : 's'}</span>`
                    : ''
                }
                <span class="acp-activity-timer" data-acp-turn-start="${turnStart}">${escapeHtml(
                  fmtDur(nowMs - turnStart)
                )}</span>
              </div>
              ${
                thoughtSnippet
                  ? `<div class="acp-thought-live">${escapeHtml(thoughtSnippet)}</div>`
                  : ''
              }
              ${
                visibleTools.length
                  ? `<div class="acp-act-list">
                      ${
                        hiddenCount > 0
                          ? `<div class="acp-act-earlier">… ${hiddenCount} earlier tool call${
                              hiddenCount === 1 ? '' : 's'
                            } completed</div>`
                          : ''
                      }
                      ${toolRowsHtml}
                    </div>`
                  : ''
              }
            </div>
          `;
        } else if (tools.length) {
          const chips = tools
            .map((t) => {
              const cls = t.status === 'completed' ? 'ok' : t.status === 'failed' ? 'danger' : 'active';
              const fullTitle = String(t.rawTitle || t.title || 'tool').trim();
              const shortTitle = this._formatToolPillTitle(t);
              const dur =
                t.startedAt && t.finishedAt ? ` (${fmtDur(t.finishedAt - t.startedAt)})` : '';
              return `<span class="mini-chip ${cls} acp-tool-chip" title="${escapeHtml(fullTitle)}">${escapeHtml(
                shortTitle + dur
              )}</span>`;
            })
            .join('');
          toolsHtml = `
            <details class="acp-tools-disclosure">
              <summary>⚡ Used ${tools.length} tool${tools.length === 1 ? '' : 's'} ▸</summary>
              <div class="acp-tools-list">${chips}</div>
            </details>
          `;
        }
        const extracted = !msg.streaming && msg.text
          ? this._extractConsoleActions(msg.text)
          : { cleanText: msg.text || '', actions: [] };
        const bodyHtml = extracted.cleanText ? renderMarkdown(extracted.cleanText) : '';
        const chatActionsHtml = extracted.actions.length
          ? `<div class="acp-action-cards">${extracted.actions
              .map((act, idx) => {
                const key = `chat-act-${msgIdx}-${idx}-${act.type}-${act.step || ''}`;
                const isBusy = this.unblockBusyId === key;
                const satisfied = !isBusy ? this._isConsoleActionSatisfied(act, msg, idx) : null;
                const encoded = escapeHtml(JSON.stringify(act));
                if (satisfied?.done) {
                  return `
                    <div class="acp-action-card done">
                      <div class="audit-what">
                        <strong>${escapeHtml(act.label || 'Action')}:</strong>
                        ${act.description ? escapeHtml(act.description) : 'Already completed.'}
                      </div>
                      <span class="mini-chip ok">✔ ${escapeHtml(satisfied.label)}</span>
                    </div>
                  `;
                }
                const isSensitive = this._isSensitiveUnblockAction(act);
                const warnLine = isSensitive
                  ? `<div class="toolbar-hint" style="color:var(--warning);margin-top:4px">⚠️ <strong>Sensitive / cannot be undone:</strong> ${escapeHtml(
                      act.warning || 'Requires your explicit confirmation before executing.'
                    )}</div>`
                  : '';
                return `
                  <div class="acp-action-card">
                    ${act.description ? `<div class="audit-what"><strong>What this does:</strong> ${escapeHtml(act.description)}</div>` : ''}
                    ${warnLine}
                    <button type="button" class="btn btn-sm ${isSensitive ? 'btn-warn' : 'btn-primary'} audit-unblock-btn"
                            data-chat-unblock="${encoded}"
                            data-chat-unblock-key="${escapeHtml(key)}"
                            data-chat-msg-idx="${msgIdx}"
                            data-chat-act-idx="${idx}"
                            ${isBusy ? 'disabled' : ''}>
                      ${isBusy ? '<span class="btn-spinner"></span> Running…' : `${isSensitive ? '⚠️ ' : '⚡ '}${escapeHtml(act.label || 'Run Action')}`}
                    </button>
                  </div>
                `;
              })
              .join('')}</div>`
          : '';
        const isInterrupted =
          !msg.streaming &&
          (msg.status === 'interrupted' || (!bodyHtml && !tools.length && msg.status !== 'done'));
        const interruptedHtml = isInterrupted
          ? `<div class="acp-interrupted-banner">⚠ Turn interrupted before completion (page reloaded or stream closed) — <strong>not running</strong>. Send a follow-up to continue.</div>`
          : '';
        const footParts = [];
        if (msg.modelId) footParts.push(escapeHtml(msg.modelId));
        if (msg.mcpLabel && msg.mcpLabel !== 'none') footParts.push(`mcp: ${escapeHtml(msg.mcpLabel)}`);
        if (!msg.streaming && msg.status === 'interrupted') footParts.push('interrupted');
        else if (!msg.streaming && msg.status === 'stopped') footParts.push('stopped');
        else if (!msg.streaming && msg.status === 'error') footParts.push('error');
        const footHtml =
          !msg.streaming && footParts.length
            ? `<div class="acp-assistant-foot">${footParts.join(' · ')}</div>`
            : '';
        return `
          <div class="acp-turn acp-turn-assistant">
            ${toolsHtml}
            <div>${bodyHtml}</div>
            ${interruptedHtml}
            ${chatActionsHtml}
            ${footHtml}
          </div>
        `;
      })
      .join('');
    this.els.acpLog.scrollTop = this.els.acpLog.scrollHeight;
  }

  _renderTaskGuideCard(
    know,
    { keyLabel = '', fallbackWhat = '', fallbackHow = '', isManualOrGate = false, collapsed = false } = {}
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
    const bodyHtml = `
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
    `;

    if (collapsed) {
      return `
        <details class="card guide-card guide-card-collapsed">
          <summary class="guide-card-summary">
            <span>📖 Reference SOP &amp; Happy-Path Guide</span>
            ${keyLabel ? `<span style="font-family:var(--font-mono);font-size:10.5px;color:var(--text-muted)">${escapeHtml(keyLabel)}</span>` : ''}
          </summary>
          <div style="margin-top:10px">${bodyHtml}</div>
        </details>
      `;
    }

    return `
      <div class="card guide-card">
        <div class="card-title">
          <span>📖 Task Guide &amp; Instructions</span>
          ${keyLabel ? `<span style="font-family:var(--font-mono);font-size:10.5px">${escapeHtml(keyLabel)}</span>` : ''}
        </div>
        ${bodyHtml}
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
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
          ${
            item && item.verify === 'auto'
              ? `<button type="button" class="btn btn-primary" data-gate-rerun="${escapeHtml(item.id)}">
                  ↻ Re-verify "${escapeHtml(item.name)}"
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
        </div>

        ${
          item && item.verify === 'attest'
            ? `
              <div style="margin-top:10px">
                <label class="field-label" for="readinessNoteInput">Verification / Attestation Note:</label>
                <div class="form-row" style="margin-top:4px">
                  <input
                    id="readinessNoteInput"
                    class="input"
                    placeholder="Verification note for ${escapeHtml(item.id)}..."
                  />
                  <button type="button" class="btn btn-success" data-gate-attest="${escapeHtml(item.id)}">
                    ${item.satisfied ? '↻ Re-attest' : '⬡ Attest'} "${escapeHtml(item.name)}"
                  </button>
                </div>
              </div>
            `
            : ''
        }

        <ul class="action-help-list">
          ${
            item && item.verify === 'attest'
              ? `<li><strong>${item.satisfied ? 'Re-attest' : 'Attest'} "${escapeHtml(item.name)}":</strong> Confirms this individual check after you have personally verified the steps in the Task Guide above.</li>`
              : item && item.verify === 'auto'
                ? `<li><strong>Re-verify "${escapeHtml(item.name)}":</strong> Re-checks only this item right now without re-running the other ${autoTotal - 1} automated checks.</li>`
                : `<li>Select a readiness check on the left to inspect or re-verify it.</li>`
          }
        </ul>

        ${
          item && !item.satisfied && item.verify === 'auto'
            ? `
              <details style="margin-top:12px;padding-top:8px;border-top:1px solid var(--border-subtle)">
                <summary style="cursor:pointer;font-size:11.5px;color:var(--text-muted);user-select:none">
                  Advanced: Waive or Override Check Manually
                </summary>
                <div class="form-row" style="margin-top:8px">
                  <input
                    id="readinessNoteInput"
                    class="input"
                    placeholder="Audit reason for ${escapeHtml(item.id)}..."
                  />
                  ${
                    item.opt_out || item.status === 'blocked'
                      ? `<button type="button" class="btn btn-sm" data-gate-resolve="${escapeHtml(
                          item.id
                        )}" data-resolve-mode="waived">Waive Item</button>`
                      : ''
                  }
                  <button type="button" class="btn btn-sm" data-gate-resolve="${escapeHtml(
                    item.id
                  )}" data-resolve-mode="manual">✓ Complete Manually</button>
                </div>
              </details>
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
      if (step.raw_status === 'running') {
        return 'Running — executing in background';
      }
      if (step.stall_info?.headline) {
        return step.stall_info.headline;
      }
      const pollMin = Number(step.data?.poll_in_min);
      return Number.isFinite(pollMin) && pollMin > 0
        ? `Waiting on external status — auto-polls every ${pollMin}m`
        : 'Waiting on external status — re-checked automatically by Auto-Drain';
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
      const isActivelyRunning = step.raw_status === 'running';
      const hasInterruptedExec = Boolean(
        step.execution?.id && step.write_command && !this.isReleaseBusy()
      );
      const stall = !hasInterruptedExec && !isActivelyRunning ? step.stall_info || null : null;
      if (stall) {
        const isStuck = stall.severity === 'stuck';
        const stepKey = step.key || `${phase.id}.${step.id}`;
        const firstLink = (Array.isArray(step.links) ? step.links : []).find((l) => l?.url && /^https?:\/\//i.test(l.url));
        const stuckCps = Array.isArray(stall.stuck_checkpoints) ? stall.stuck_checkpoints : [];
        const failedJobs = Array.isArray(stall.failed_jobs) ? stall.failed_jobs : [];
        const activeJobs = Array.isArray(stall.active_jobs) ? stall.active_jobs : [];
        const detailLines = [];
        if (stuckCps.length) {
          detailLines.push(
            `<li><strong>Stuck ADO Check(s):</strong> ${stuckCps
              .map((c) => `${escapeHtml(c.name || c.type || 'Checkpoint')} (${escapeHtml(String(c.waiting_minutes ?? 0))}m)`)
              .join(', ')}</li>`
          );
        }
        if (failedJobs.length) {
          detailLines.push(
            `<li><strong>Failed Job(s) in Running Build:</strong> ${failedJobs
              .map((j) => escapeHtml(j.name || 'Job'))
              .join(', ')}</li>`
          );
        }
        if (activeJobs.length) {
          detailLines.push(
            `<li><strong>Currently Running:</strong> ${activeJobs.slice(0, 4).map((j) => escapeHtml(j)).join(', ')}</li>`
          );
        }
        const aiStuckPrompt = `Pipeline step ${stepKey} (${step.name}) on release ${this.activeReleaseId} appears ${
          isStuck ? 'STUCK' : 'slow / has a failing job'
        }: ${stall.headline}. ${stall.detail || ''} Inspect the build timeline and logs (read-only) and tell me how to unblock it.`;
        return `
          <div class="card ${isStuck ? 'danger-card' : 'remed-card'}">
            <div class="card-title" style="color:${isStuck ? '#fca5a5' : 'var(--warning)'}">
              <span>${isStuck ? '🚨 Pipeline Appears Stuck' : '⚠️ Pipeline Needs Attention'}</span>
              <span class="mini-chip ${isStuck ? 'danger' : 'warn'}">Waiting ${escapeHtml(stall.waiting_display || '')}</span>
            </div>
            <div style="font-weight:650;margin-bottom:4px">${escapeHtml(stall.headline || '')}</div>
            <div style="font-size:12.5px;color:#e2e8f0;line-height:1.45">${escapeHtml(stall.detail || '')}</div>
            ${
              detailLines.length
                ? `<ul style="margin:8px 0 0 18px;padding:0;font-size:12px;color:#e2e8f0">${detailLines.join('')}</ul>`
                : ''
            }
            <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
              ${
                firstLink
                  ? `<a href="${escapeHtml(firstLink.url)}" target="_blank" rel="noopener noreferrer" class="btn btn-primary btn-sm">↗ Open Build in ADO</a>`
                  : ''
              }
              <button type="button" class="btn ${firstLink ? '' : 'btn-primary '}btn-sm" data-bake-retry="1">↻ Re-Check Pipeline Now</button>
              <button type="button" class="btn btn-ai btn-sm" data-run-skill="release-helper" data-skill-phase="${escapeHtml(phase.id)}" data-skill-step="${escapeHtml(step.id)}" data-skill-prompt="${escapeHtml(aiStuckPrompt)}">✨ Ask AI to Investigate</button>
            </div>
          </div>
        `;
      }
      const pollMin = Number(step.data?.poll_in_min);
      const cadenceNote = Number.isFinite(pollMin) && pollMin > 0 ? ` · every ${pollMin}m` : '';
      const heading = hasInterruptedExec
        ? '⚠️ Interrupted Write Execution — Ready to Resume'
        : isActivelyRunning
          ? '⟳ Running'
          : `⏳ Waiting on External Status (Auto-Polling${cadenceNote})`;
      const body = hasInterruptedExec
        ? 'An earlier write execution stopped before completing. Click below to safely reconcile any saved receipts and finish only the remaining work (no applied writes are replayed).'
        : isActivelyRunning
          ? 'This step is currently executing. Auto-Drain reconciles its status automatically on each pass.'
          : 'Not currently executing — waiting on external completion. Auto-Drain re-checks automatically on schedule, or click <strong>▶ Drain Ready Steps</strong> to check status immediately.';
      const resumeBtnHtml = hasInterruptedExec
        ? `<div style="margin-top:9px">
             <button type="button" class="btn btn-primary btn-sm" data-remed-retry-step="1">↻ Resume &amp; Reconcile Execution</button>
           </div>`
        : '';
      return `
        <div class="card transition-card ${hasInterruptedExec ? 'tone-gate' : 'tone-sched'}">
          <div class="card-title" style="color:${hasInterruptedExec ? 'var(--warning)' : 'var(--accent)'}">
            <span>${heading}</span>
            <span class="mini-chip ${hasInterruptedExec ? 'warn' : 'active'}">${escapeHtml(typeLabel)}</span>
          </div>
          <div style="font-size:12.5px;color:#e2e8f0;line-height:1.45">
            ${body}
          </div>
          ${resumeBtnHtml}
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

    const isBakeStep = phase.id === 'monitor' && String(step.id || '').startsWith('bake_');
    const bakeData = isBakeStep && step.data && typeof step.data === 'object' ? step.data : null;
    let bakeScorecardHtml = '';
    if (isBakeStep && bakeData && bakeData.checked_at) {
      const verdict = String(bakeData.verdict || 'healthy').toLowerCase();
      const vBadge =
        verdict === 'anomaly'
          ? '<span class="badge blocked">🚨 Anomaly</span>'
          : verdict === 'degraded'
            ? '<span class="badge warn">🔌 Degraded</span>'
            : verdict === 'watch'
              ? '<span class="badge warn">👀 Watch</span>'
              : '<span class="badge ok">✅ Healthy</span>';
      const play = bakeData.play_console || {};
      const adopt = bakeData.adoption || {};
      const icms = bakeData.icms || {};
      const ks = bakeData.kusto_summary || {};
      const anoms = Array.isArray(bakeData.anomalies) ? bakeData.anomalies : [];
      const degs = Array.isArray(bakeData.degraded) ? bakeData.degraded : [];
      const reportHref = normalizeReportHref(bakeData.report_url || '');
      const anomList = anoms.length
        ? `<div style="margin:8px 0;padding:8px 10px;border-radius:6px;background:rgba(239,68,68,0.12);border:1px solid rgba(239,68,68,0.4);font-size:12px">
             <b style="color:#fca5a5">Active Anomalies (${anoms.length}):</b>
             <ul style="margin:4px 0 0 16px;padding:0">${anoms
               .slice(0, 4)
               .map((a) => `<li><b>${escapeHtml(a.title || a.code || 'Anomaly')}</b>: ${escapeHtml(a.detail || '')}</li>`)
               .join('')}</ul>
           </div>`
        : '';
      const degSummaryForAi = degs
        .slice(0, 4)
        .map((d) => `${d.source || d.key || 'signal'}: ${d.detail || 'degraded'}`)
        .join('; ');
      const degAiPrompt = `Monitoring signal(s) on release ${this.activeReleaseId} step ${stepKey} (${step.name}) are degraded (${degSummaryForAi}). A retry did not resolve it — diagnose the root cause (VPN, az login, Key Vault / Play Console access, Kusto, or IcM connectivity) and tell me the exact steps or console action to unblock.`;
      const degList = degs.length
        ? `<div style="margin:8px 0;padding:8px 10px;border-radius:6px;background:rgba(249,115,22,0.12);border:1px solid rgba(249,115,22,0.4);font-size:12px">
             <b style="color:#fdba74">Degraded Signals (${degs.length}):</b>
             <ul style="margin:4px 0 0 16px;padding:0">${degs
               .slice(0, 4)
               .map((d) => `<li><b>${escapeHtml(d.source || d.key || 'signal')}</b>: ${escapeHtml(d.detail || '')}${d.hint ? ` <em>(${escapeHtml(d.hint)})</em>` : ''}</li>`)
               .join('')}</ul>
             <div style="margin-top:8px;padding-top:6px;border-top:1px solid rgba(249,115,22,0.28);color:#fed7aa">
               Try <strong>↻ Retry Bake Check</strong> first (verify MSFT VPN / <code>az login</code> if needed). If retrying doesn't clear the degradation, click <strong>✨ Ask AI to Unblock</strong> for AI-powered troubleshooting.
             </div>
           </div>`
        : '';
      const canRetryDegraded = degs.length > 0 && step.status !== 'done' && step.status !== 'skipped';
      bakeScorecardHtml = `
        <div class="card rc-report-banner">
          <div class="card-title" style="color:#7dd3fc">
            <span>📊 Live Bake Health Scorecard (Drain #${escapeHtml(String(bakeData.drain_count || 1))})</span>
            ${vBadge}
          </div>
          <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin-bottom:8px;font-size:12px">
            <div><span class="toolbar-hint">Bake Timer</span><div><b>${escapeHtml(String(bakeData.elapsed_business_days ?? 0))}/${escapeHtml(String(bakeData.required_business_days ?? 2))} biz days</b></div></div>
            <div><span class="toolbar-hint">${adopt.mode === 'fleet_share' ? 'Beta Fleet Share' : 'Adoption'}</span><div><b>${adopt.status === 'ok' ? `${escapeHtml(String(adopt.adoption_pct))}%` : '—'}</b>${adopt.status === 'ok' && adopt.fleet_share_pct != null && adopt.mode !== 'fleet_share' ? ` <span class="toolbar-hint">(${escapeHtml(String(adopt.fleet_share_pct))}% fleet)</span>` : ''}</div></div>
            <div><span class="toolbar-hint">Play ANR / Crash</span><div><b>${play.status === 'ok' ? `${escapeHtml(String(play.user_perceived_anr_rate_pct ?? '—'))}% / ${escapeHtml(String(play.user_perceived_crash_rate_pct ?? '—'))}%` : 'Degraded'}</b></div></div>
            <div><span class="toolbar-hint">Blocking IcMs</span><div><b>${icms.status === 'ok' ? escapeHtml(String((icms.blocking || []).length)) : 'Degraded'}</b></div></div>
            <div><span class="toolbar-hint">Kusto Auth / Broker</span><div><b>${ks.auth_status === 'ok' ? `${ks.auth_anomalies || 0} anom` : 'Degraded'} / ${ks.broker_status === 'ok' ? `${ks.broker_anomalies || 0} anom` : 'Degraded'}</b></div></div>
          </div>
          ${anomList}${degList}
          <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px">
            ${
              canRetryDegraded
                ? `<button type="button" class="btn btn-primary btn-sm" data-bake-retry="1">↻ Retry Bake Check</button>
                   <button type="button" class="btn btn-ai btn-sm" data-run-skill="release-orchestrator" data-skill-phase="${escapeHtml(phase.id)}" data-skill-step="${escapeHtml(step.id)}" data-skill-prompt="${escapeHtml(degAiPrompt)}">✨ Ask AI to Unblock</button>`
                : ''
            }
            <button type="button" class="btn ${canRetryDegraded ? '' : 'btn-primary '}btn-sm" data-open-rollout-report="${escapeHtml(step.id)}">📊 Open Full Rollout Report</button>
            ${
              reportHref
                ? `<a href="${escapeHtml(reportHref)}" target="_blank" rel="noopener noreferrer" class="btn btn-sm">↗ Open HTML in Tab</a>`
                : ''
            }
          </div>
        </div>
      `;
    }

    // Unified Action Required card (merges AI Diagnosis + 🛠 Remediation + inline 1-click actions)
    const diag = step.diagnosis;
    const hasRichDiag = Boolean(diag && diag.source !== 'ai_unavailable' && (diag.headline || diag.root_cause));
    const remed = step.remediation;
    const remedActions = Array.isArray(remed?.actions) ? remed.actions : [];
    const aiDiagnosePrompt = `Diagnose why release ${this.activeReleaseId} step ${stepKey} (${step.name}) is blocked and provide the exact recovery action — read-only, do not mutate state.`;

    const renderActionButton = (act) => {
      if (!act || !act.id) return '';
      if (act.id === 'open_link' && act.url) {
        return `<a class="btn btn-sm" href="${escapeHtml(act.url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(act.label || '↗ Open Link')}</a>`;
      }
      if (act.id === 'retry_step') {
        return `<button type="button" class="btn btn-primary btn-sm" data-remed-retry-step="1">${escapeHtml(act.label || '↻ Retry Step')}</button>`;
      }
      if (act.id === 'preview_write') {
        return `<button type="button" class="btn btn-primary btn-sm" data-step-preview-write="1">${escapeHtml(act.label || '👁 Preview Action Plan')}</button>`;
      }
      if (act.id === 'queue_auth_ui_tests') {
        return `<button type="button" class="btn btn-primary btn-sm" data-queue-auth-ui="1">${escapeHtml(act.label || '🚀 Queue Auth UI Tests (444678)')}</button>`;
      }
      if (act.id === 'set_ccd') {
        return `<button type="button" class="btn btn-primary btn-sm" data-open-set-ccd="1">${escapeHtml(act.label || '📅 Change CCD')}</button>`;
      }
      if (act.id === 'bind_chat') {
        return `<button type="button" class="btn btn-primary btn-sm" data-bind-chat-auto="1">${escapeHtml(act.label || '🔗 Verify Live Chat & Bind')}</button>`;
      }
      if (act.id === 'complete_manually') {
        return `<button type="button" class="btn btn-primary btn-sm" data-step-complete-manual="1">${escapeHtml(act.label || '✓ Mark Completed Manually')}</button>`;
      }
      if (act.id === 'diagnose_ai') {
        return `<button type="button" class="btn btn-ai btn-sm" data-run-skill="release-orchestrator" data-skill-phase="${escapeHtml(phase.id)}" data-skill-step="${escapeHtml(step.id)}" data-skill-prompt="${escapeHtml(aiDiagnosePrompt)}">${escapeHtml(act.label || '🩺 Diagnose with AI')}</button>`;
      }
      return '';
    };

    const formatInlineText = (raw) =>
      escapeHtml(String(raw || ''))
        .replace(/`([^`]+)`/g, '<code>$1</code>')
        .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');

    const inlineActionsHtml = remedActions.length
      ? `<div class="remed-actions">${remedActions.map(renderActionButton).filter(Boolean).join('')}</div>`
      : '';
    const isWaitingHold = Boolean(remed?.waiting);
    const cardHasAiCta = isWaitingHold || remedActions.some((a) => a && a.id === 'diagnose_ai');

    const manualOverrideDetailsHtml = (topRule = false) => `
      <details style="${
        topRule
          ? 'margin-top:10px;padding-top:8px;border-top:1px solid var(--border-subtle)'
          : 'margin-top:4px'
      }">
        <summary style="cursor:pointer;font-size:11.5px;color:var(--text-muted);user-select:none">
          Advanced: Manual Override / Skip Step
        </summary>
        <div class="form-row" style="margin-top:8px">
          <input id="ownerOverrideNoteInput" class="input" placeholder="Audit note / skip reason..." />
          <button type="button" class="btn btn-sm" data-step-complete-manual="1">✓ Mark Completed Manually</button>
          <button type="button" class="btn btn-sm" data-step-skip="1">⏭ Skip Step</button>
        </div>
      </details>
    `;

    const buildActionRequiredCard = (embedOverride = false) => {
      const overrideInside = embedOverride ? manualOverrideDetailsHtml(true) : '';
      if (hasRichDiag) {
        return `
          <div class="card danger-card">
            <div class="card-title" style="color:#fca5a5">
              <span>🩺 Action Required · Diagnosis (${escapeHtml(diag.source || 'deterministic')})</span>
              <span class="mini-chip danger">${escapeHtml(diag.failure_nature || diag.confidence || 'blocker')}</span>
            </div>
            <div style="font-weight:650;margin-bottom:4px">${formatInlineText(diag.headline || '')}</div>
            <div style="font-size:12.5px;color:#e2e8f0;margin-bottom:6px">${formatInlineText(diag.root_cause || '')}</div>
            ${
              Array.isArray(diag.evidence) && diag.evidence.length
                ? `<div class="preview-box" style="margin-top:6px">${diag.evidence
                    .map((b) => `• ${escapeHtml(b)}`)
                    .join('\n')}</div>`
                : ''
            }
            ${
              Array.isArray(diag.recommended_actions) && diag.recommended_actions.length
                ? `<ol class="remed-steps">${diag.recommended_actions
                    .map((a) => `<li>${formatInlineText(a)}</li>`)
                    .join('')}</ol>`
                : ''
            }
            ${inlineActionsHtml}
            ${overrideInside}
          </div>
        `;
      }
      if (remed && (remed.headline || remed.how_to_fix || (Array.isArray(remed.steps) && remed.steps.length))) {
        const remedSteps = Array.isArray(remed.steps) ? remed.steps.filter(Boolean) : [];
        const headline = remed.headline || remed.how_to_fix || '';
        const cardHeading = isWaitingHold ? '⏳ Waiting' : '🛠 Action Required';
        return `
          <div class="card remed-card">
            <div class="card-title" style="color:var(--warning)">
              <span>${cardHeading}${remed.system ? ` · ${formatInlineText(remed.system)}` : ''}</span>
            </div>
            ${headline ? `<div class="remed-headline">${formatInlineText(headline)}</div>` : ''}
            ${
              remedSteps.length
                ? `<ol class="remed-steps">${remedSteps.map((s) => `<li>${formatInlineText(s)}</li>`).join('')}</ol>`
                : ''
            }
            ${inlineActionsHtml}
            ${overrideInside}
          </div>
        `;
      }
      return '';
    };

    // Unified 4-Archetype Step Controls (approval_gate | checked_write | human_action | automated)
    const thresholdBlocked = Boolean(
      step.gate_view?.threshold_blocked ||
        (Array.isArray(step.gate_view?.below_threshold_legs) && step.gate_view.below_threshold_legs.length > 0)
    );
    const isCheckedWrite = step.step_type === 'checked_write';
    const isDistributeTests = step.write_command === 'distribute-tests';
    const isFinished = step.status === 'done' || step.status === 'skipped';
    const reqTools = Array.isArray(step.required_tools) ? step.required_tools : [];
    const isMeetingChatBinding = Boolean(
      step.is_human && !step.is_notification && reqTools.includes('microsoft_teams') && reqTools.includes('workiq')
    );
    const supportsManagerOverride =
      Boolean(step.write_command) &&
      Array.isArray(step.parameter_fields) &&
      step.parameter_fields.some((f) => f.name === 'manager_approved_by');
    const isFridayLocal = new Date().getDay() === 5;
    const previewNeedsManagerApproval = /friday|manager|bake/i.test(String(cachedPreview?.error || step.note || ''));
    const prevBakeNeedsOverride = (() => {
      if (phase.id !== 'monitor' || !supportsManagerOverride) return false;
      const idx = (phase.steps || []).findIndex((s) => s.id === step.id);
      const prevStep = idx > 0 ? phase.steps[idx - 1] : null;
      if (!prevStep || !String(prevStep.id || '').startsWith('bake_')) return false;
      const pData = prevStep.data && typeof prevStep.data === 'object' ? prevStep.data : {};
      return (
        prevStep.status === 'skipped' ||
        String(pData.verdict || '').toLowerCase() === 'anomaly' ||
        (Array.isArray(pData.anomalies) && pData.anomalies.length > 0)
      );
    })();
    const showFridayInput = supportsManagerOverride && (isFridayLocal || previewNeedsManagerApproval || prevBakeNeedsOverride);
    const showShareUrlInput =
      Boolean(step.write_command) &&
      Array.isArray(step.parameter_fields) &&
      step.parameter_fields.some((f) => f.name === 'share_url');

    const blockedAiCtaHtml =
      step.status === 'blocked' && !cardHasAiCta
        ? `
          <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;padding:9px 11px;margin-bottom:10px;border-radius:var(--radius-sm);border:1px solid rgba(129,140,248,0.42);background:rgba(49,46,129,0.24)">
            <div style="font-size:12px;color:#e0e7ff">
              <strong>Step is blocked.</strong> Let Copilot inspect live evidence, checkpoints, and ADO state to propose the exact fix.
            </div>
            <button
              type="button"
              class="btn btn-ai btn-sm"
              data-run-skill="release-orchestrator"
              data-skill-phase="${escapeHtml(phase.id)}"
              data-skill-step="${escapeHtml(step.id)}"
              data-skill-prompt="${escapeHtml(aiDiagnosePrompt)}"
            >🩺 Diagnose &amp; Fix with AI Assistance</button>
          </div>
        `
        : '';

    let specificControlsHtml = '';

    if (!isFinished) {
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

        const isExternalAdoGate = step.approval_command === 'approve-orchestrator-gate';
        const gatePreviewHtml = isExternalAdoGate && cachedPreview
          ? `<div class="preview-box" style="margin-top:8px">
              <div><strong>ADO Gate Target Preview</strong></div>
              <div style="font-size:12px;color:var(--text-secondary);margin-top:4px">
                Build <code>#${escapeHtml(String(cachedPreview.request?.build_id || cachedPreview.build_id || '—'))}</code> ·
                Stage <code>${escapeHtml(String(cachedPreview.request?.stage || cachedPreview.stage || step.id))}</code> ·
                Approval ID <code>${escapeHtml(String(cachedPreview.request?.approval_id || '—'))}</code>
              </div>
              ${reviewHash ? `<div style="font-size:11px;color:var(--text-muted);margin-top:4px">Review hash: <code>${escapeHtml(reviewHash.slice(0, 24))}…</code></div>` : ''}
            </div>`
          : '';

        specificControlsHtml = `
          <div>
            <div class="field-label">Approval Gate Decision</div>
            ${legsWarn}
            <input id="gateCommentInput" class="input" placeholder="Approval / denial audit comment..." value="Approved in Release Console" />
            ${
              thresholdBlocked
                ? `<label class="toggle-pill" style="margin-top:8px">
                    <input id="gateOverrideThresholdInput" type="checkbox" />
                    <span>Override &lt;90% suite threshold (<code>override_threshold</code>)</span>
                  </label>`
                : ''
            }
            ${gatePreviewHtml}
            <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px">
              ${
                isExternalAdoGate
                  ? `<button type="button" class="btn btn-primary" data-step-preview-gate="1">👁 Preview ADO Gate</button>`
                  : ''
              }
              <button type="button" class="btn btn-success" data-step-approve-gate="1" data-review-hash="${escapeHtml(
                reviewHash
              )}"${isExternalAdoGate && !reviewHash ? ' disabled title="Click Preview ADO Gate first to lock exact build & approval hash"' : ''}>
                ✓ Approve Gate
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
      } else if (isDistributeTests) {
        specificControlsHtml = this._renderDistributeTestsControlsHtml({
          phase,
          step,
          stepKey,
          cacheKey,
          cachedPreview,
          reviewHash,
        });
      } else if (isCheckedWrite) {
        const canExecuteWrite = Boolean(
          reviewHash && (!step.is_notification || (cachedPreview && cachedPreview.kind !== 'blocked' && !cachedPreview.error))
        );
        const previewBodyHtml = this._renderCheckedWritePreviewHtml(step, cachedPreview, reviewHash);

        specificControlsHtml = `
          <div>
            ${previewBodyHtml}
            ${
              showFridayInput
                ? `<div style="margin-top:8px">
                    <label class="field-label" for="writeManagerApprovedInput">Friday Deployment Guardrail — Approving Manager Email (<code>manager_approved_by</code>):</label>
                    <input id="writeManagerApprovedInput" class="input" placeholder="e.g. manager@microsoft.com" />
                  </div>`
                : ''
            }
            ${
              showShareUrlInput
                ? `<div style="margin-top:8px">
                    <label class="field-label" for="writeShareUrlInput">OneDrive Sharing Link (<code>share_url</code>) — leave blank on first Preview to auto-stage &amp; verify signed APKs locally:</label>
                    <input id="writeShareUrlInput" class="input" value="${escapeHtml(cachedPreview?.plan?.share_url || '')}" placeholder="https://1drv.ms/... (Anyone can view link)" />
                  </div>`
                : ''
            }
            <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:10px">
              <button type="button" class="btn ${canExecuteWrite ? '' : 'btn-primary'}" data-step-preview-write="1">
                ${step.is_notification ? '👁 Preview Message / Invite' : '👁 Preview Action Plan'}
              </button>
              <button type="button" class="btn btn-success" data-step-execute-write="1" data-review-hash="${escapeHtml(
                reviewHash
              )}" ${canExecuteWrite ? '' : 'disabled title="Preview first to review and unlock approval"'}>
                🚀 ${step.is_notification ? 'Approve &amp; Send' : 'Approve &amp; Execute'}
              </button>
            </div>
          </div>
        `;
      } else if (isMeetingChatBinding) {
        specificControlsHtml = `
          <div>
            <div class="field-label">Activate &amp; Bind Bug Bash Meeting Chat</div>
            <div class="toolbar-hint" style="margin-bottom:8px">
              <strong>Step 1:</strong> Open the Bug Bash event in <strong>Teams Calendar</strong> and click the <strong>💬 Chat</strong> button in the <strong>top-right corner</strong> (next to <strong>📹 Join</strong>; send a quick hello if needed so Teams unhides the thread).<br/>
              <strong>Step 2:</strong> Click below — MCP verifies the chat is live (<code>viewpoint.isHidden == false</code>) and binds its ID for progress updates.
            </div>
            <div style="display:flex;gap:8px;flex-wrap:wrap">
              <button type="button" class="btn btn-primary" data-bind-chat-auto="1">🔗 Verify Live Chat &amp; Bind via MCP</button>
            </div>
            <details style="margin-top:10px">
              <summary style="cursor:pointer;font-size:11.5px;color:var(--text-muted);user-select:none">
                Fallback: Paste Teams Meeting Chat Link Manually
              </summary>
              <div class="form-row" style="margin-top:6px">
                <input id="manualChatLinkInput" class="input" placeholder="https://teams.microsoft.com/l/message/19:meeting_..." />
                <button type="button" class="btn btn-sm btn-success" data-bind-chat-link="1">✓ Bind Pasted Link</button>
              </div>
            </details>
          </div>
        `;
      } else if (step.is_human) {
        specificControlsHtml = `
          <div>
            <label class="field-label" for="humanCompleteNoteInput">Confirmation / Sign-off Note:</label>
            <div class="form-row" style="margin-top:4px">
              <input id="humanCompleteNoteInput" class="input" placeholder="Record verification note or sign-off detail..." />
              <button type="button" class="btn btn-success" data-step-record-human="1">✓ Confirm Completed</button>
            </div>
          </div>
        `;
      } else if (step.is_notification && step.pollable && step.prerequisites_met) {
        const sentCount = Number(step.data?.posts_sent || 0);
        const sentText =
          sentCount > 0
            ? `${sentCount} update${sentCount === 1 ? '' : 's'} posted so far`
            : 'Initial update ready to post';
        specificControlsHtml = `
          <div>
            <div class="field-label">On-Demand Progress Update</div>
            <div class="toolbar-hint" style="margin-bottom:8px">
              ${escapeHtml(sentText)} · Synchronized with 2h Auto-Drain (09:00–18:00 PT, 3h cooldown between reminders; instant wrap-up when 0 remain), or click below to post live ADO progress immediately.
            </div>
            <button type="button" class="btn btn-primary" data-step-send-update-now="1">📤 Send Progress Update Now</button>
          </div>
        `;
      } else if (phase.id === 'build_verify' && step.id === 'auth_ecs_ui' && step.status === 'blocked') {
        specificControlsHtml = `
          <div>
            <div class="field-label">Queue Fresh Authenticator UI Tests (Pipeline 444678)</div>
            <div class="toolbar-hint" style="margin-bottom:8px">
              Queues 444678 on the working-release branch with <code>Resources → authenticatorBuild</code> automatically pinned to your exact RC APK.
            </div>
            <button type="button" class="btn btn-secondary btn-sm" data-queue-auth-ui="1">🚀 Queue Auth UI Tests (444678) for RC APK</button>
          </div>
        `;
      }
    }

    // Context-aware Task Guide & Instructions (`step.knowledge`): collapsed when blocked so recovery flows directly into Step Actions
    const isBlocked = step.status === 'blocked';
    const knowledgeHtml = this._renderTaskGuideCard(step.knowledge, {
      keyLabel: stepKey,
      isManualOrGate: Boolean(step.is_gate || step.is_human || !step.auto_drainable),
      collapsed: isBlocked,
    });
    const transitionHtml = this._renderStepTransitionCard(phase, step);

    // Scoped Repo Skill Co-Processors (`step.recommended_skills` + 7 core skills + saved `skill_reports`)
    const recSkills = Array.isArray(step.recommended_skills) ? step.recommended_skills : [];
    const recNames = new Set(recSkills.map((s) => s.skill));
    const additionalSkills = ALL_CO_PROCESSOR_SKILLS.filter((s) => !recNames.has(s.skill));
    const savedReports = Array.isArray(step.data?.skill_reports) ? step.data.skill_reports : [];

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

    const embedOverrideInActionCard = Boolean(
      isBlocked && !isFinished && !specificControlsHtml && !blockedAiCtaHtml && (hasRichDiag || remed)
    );
    const actionRequiredHtml = buildActionRequiredCard(embedOverrideInActionCard);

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
      ${bakeScorecardHtml}
      ${actionRequiredHtml}
      ${transitionHtml}
      ${evidenceCardHtml}
      ${isBlocked ? '' : knowledgeHtml}

      ${
        isFinished || embedOverrideInActionCard
          ? ''
          : `
            <div class="card">
              <div class="card-title">
                <span>Step Actions</span>
              </div>

              ${blockedAiCtaHtml}
              ${specificControlsHtml}

              ${
                !specificControlsHtml && !blockedAiCtaHtml && !isBlocked
                  ? `<div class="toolbar-hint" style="margin-bottom:6px">
                      This automated step runs hands-free via Auto-Drain (or <strong>▶ Drain Ready Steps</strong> once its prerequisites complete).
                    </div>`
                  : ''
              }

              ${manualOverrideDetailsHtml(Boolean(specificControlsHtml || blockedAiCtaHtml))}
            </div>
          `
      }
      ${isBlocked ? knowledgeHtml : ''}
    `;
  }

  _renderCheckedWritePreviewHtml(step, cachedPreview, reviewHash) {
    if (!cachedPreview) {
      return `
        <div class="toolbar-hint">
          Click <strong>${step.is_notification ? '👁 Preview Message / Invite' : '👁 Preview Action Plan'}</strong> to inspect the exact details before approving.
        </div>
      `;
    }
    if (cachedPreview.error || cachedPreview.kind === 'blocked') {
      return `<div class="inline-error">${escapeHtml(cachedPreview.error || cachedPreview.reason || 'Preview reported a blocker.')}</div>`;
    }

    const ns = cachedPreview.notification_summary;
    if (ns && typeof ns === 'object') {
      const recipHtml = Array.isArray(ns.recipients) && ns.recipients.length
        ? ns.recipients.map((r) => `<span class="mini-chip">${escapeHtml(r)}</span>`).join(' ')
        : '<span style="color:var(--text-muted)">Configured target</span>';
      const whenText = ns.start
        ? `${ns.start}${ns.end ? ` → ${ns.end}` : ''}${ns.timezone ? ` (${ns.timezone})` : ''}`
        : '';
      const bodyFrame = ns.html_body
        ? `<div class="email-preview-frame" style="margin-top:8px">${ns.html_body}</div>`
        : ns.text_body
          ? `<div class="preview-box" style="margin-top:8px">${escapeHtml(ns.text_body)}</div>`
          : '';
      return `
        <div class="dist-preview-card">
          <div class="kv-grid">
            ${ns.subject ? `<div class="kv-key">Subject</div><div class="kv-val"><strong>${escapeHtml(ns.subject)}</strong></div>` : ''}
            ${whenText ? `<div class="kv-key">Scheduled Window</div><div class="kv-val">${escapeHtml(whenText)}</div>` : ''}
            <div class="kv-key">Recipients</div>
            <div class="kv-val">${recipHtml}</div>
          </div>
          ${bodyFrame}
        </div>
      `;
    }

    const ws = cachedPreview.write_summary;
    if (ws && typeof ws === 'object') {
      const opsHtml = (ws.operations || [])
        .map(
          (op) => `
            <tr>
              <td class="mono-cell">${escapeHtml(op.kind)}</td>
              <td>${escapeHtml(op.detail || '—')}</td>
            </tr>
          `
        )
        .join('');
      const paramEntries = Object.entries(ws.parameters || {});
      const paramHtml = paramEntries.length
        ? `<div style="display:flex;gap:5px;flex-wrap:wrap;margin-bottom:6px">${paramEntries
            .map(([k, v]) => `<span class="mini-chip">${escapeHtml(k)}: ${escapeHtml(typeof v === 'object' ? JSON.stringify(v) : String(v))}</span>`)
            .join('')}</div>`
        : '';
      return `
        <div class="dist-preview-card">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px">
            <span class="field-label" style="margin:0;color:var(--accent)">Reviewed Action Plan (<code>${escapeHtml(ws.command)}</code>)</span>
            ${reviewHash ? `<span class="mini-chip ok">Hash verified</span>` : ''}
          </div>
          ${paramHtml}
          ${
            opsHtml
              ? `<table class="journal-table" style="margin-top:4px">
                  <thead><tr><th>Operation</th><th>Target / Stage</th></tr></thead>
                  <tbody>${opsHtml}</tbody>
                </table>`
              : '<div class="toolbar-hint">No external updates required.</div>'
          }
          ${
            reviewHash
              ? `<details style="margin-top:8px">
                  <summary style="cursor:pointer;font-size:11px;color:var(--text-muted);user-select:none">
                    Technical audit digest (<code>${escapeHtml(reviewHash.slice(0, 18))}…</code>)
                  </summary>
                  <div class="preview-box" style="margin-top:6px">${escapeHtml(JSON.stringify(cachedPreview.plan || cachedPreview, null, 2))}</div>
                </details>`
              : ''
          }
        </div>
      `;
    }

    return `<div class="preview-box">${escapeHtml(
      typeof cachedPreview === 'string' ? cachedPreview : JSON.stringify(cachedPreview, null, 2)
    )}</div>`;
  }

  async _loadDistributionParticipants(releaseId, { refresh = false } = {}) {
    if (!releaseId || this.distLoadingByRelease.has(releaseId)) return;
    this.distLoadingByRelease.add(releaseId);
    if (refresh) this.setOutputConsoleOpen(true);
    this.renderInspector();
    try {
      const res = await this.fetchJson(`/api/releases/${encodeURIComponent(releaseId)}/action`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ method: 'discover_distribution_participants', refresh }),
      });
      if (res?.ok && Array.isArray(res.candidates)) {
        const selectedUpns = new Set(res.candidates.filter((c) => c.selected).map((c) => c.upn));
        this.distParticipantsByRelease.set(releaseId, {
          ...res,
          selectedUpns,
          error: null,
        });
        if (refresh) {
          this.previewByStepKey.delete(`${releaseId}:bug_bash.distribute_tests`);
          showToast(`Refreshed ${res.candidates.length} candidates via WorkIQ & IcM MCP`);
        }
      } else {
        this.distParticipantsByRelease.set(releaseId, {
          ok: false,
          error: res?.error || 'Could not discover Bug Bash participants via MCP.',
          candidates: [],
          excluded_auto: [],
          selectedUpns: new Set(),
        });
      }
    } catch (err) {
      this.distParticipantsByRelease.set(releaseId, {
        ok: false,
        error: err?.message || String(err),
        candidates: [],
        excluded_auto: [],
        selectedUpns: new Set(),
      });
    } finally {
      this.distLoadingByRelease.delete(releaseId);
      if (this.activeReleaseId === releaseId) {
        this.renderInspector();
      }
    }
  }

  _currentDistributeOofUpns(releaseId) {
    const state = this.distParticipantsByRelease.get(releaseId);
    if (!state?.ok || !Array.isArray(state.candidates)) return null;
    const selected = state.selectedUpns || new Set();
    return state.candidates.filter((c) => !selected.has(c.upn)).map((c) => c.upn);
  }

  _renderDistributeTestsControlsHtml({ cacheKey, cachedPreview, reviewHash }) {
    const rid = this.activeReleaseId;
    const loading = Boolean(rid && this.distLoadingByRelease.has(rid));
    const state = rid ? this.distParticipantsByRelease.get(rid) : null;

    if (rid && !state && !loading && !this.isReleaseBusy(rid)) {
      setTimeout(() => this._loadDistributionParticipants(rid, { refresh: false }), 0);
    }

    if (loading && !state) {
      return `
        <div class="dist-panel">
          <div class="action-busy-bar" style="margin:0">
            <span class="btn-spinner" aria-hidden="true"></span>
            <span>Discovering team roster (WorkIQ MCP), primary on-call (IcM MCP), and calendar OOF hints…</span>
          </div>
        </div>
      `;
    }

    if (state && state.ok === false) {
      return `
        <div class="dist-panel">
          <div class="inline-error" style="margin-bottom:8px">${escapeHtml(state.error || 'Failed to discover participants')}</div>
          <button type="button" class="btn btn-primary btn-sm" data-dist-refresh="1" ${loading ? 'disabled' : ''}>
            ${loading ? '<span class="btn-spinner"></span> Retrying…' : '🔍 Retry Participant Discovery via MCP'}
          </button>
        </div>
      `;
    }

    const candidates = state?.candidates || [];
    const excludedAuto = state?.excluded_auto || [];
    const selectedSet = state?.selectedUpns || new Set();
    const activeCount = candidates.filter((c) => selectedSet.has(c.upn)).length;
    const oofCount = candidates.length - activeCount;
    const windowDate = state?.bug_bash_window?.date || '';

    const gridHtml = candidates
      .map((c) => {
        const isChecked = selectedSet.has(c.upn);
        const alias = String(c.upn || '').split('@')[0];
        let badgeHtml = '';
        if (c.calendar_oof && !isChecked) {
          badgeHtml = '<span class="mini-chip warn" title="Out of Office block detected on Outlook calendar">🏖 Calendar OOF</span>';
        } else if (c.calendar_oof && isChecked) {
          badgeHtml = '<span class="mini-chip active" title="Has Calendar OOF block, included by you">Included (Cal OOF)</span>';
        } else if (c.all_day_busy && isChecked) {
          badgeHtml = '<span class="mini-chip warn" title="Single Busy block covers full 9am–5pm PT workday on Outlook calendar (possible PTO saved as Busy)">📅 All-Day Busy</span>';
        } else if (c.all_day_busy && !isChecked) {
          badgeHtml = '<span class="mini-chip warn" title="Marked OOF (full-day Busy block on Outlook calendar)">📅 Marked OOF (All-Day Busy)</span>';
        } else if (!isChecked) {
          badgeHtml = '<span class="mini-chip">Marked OOF</span>';
        } else {
          badgeHtml = '<span class="mini-chip ok">Participating</span>';
        }
        return `
          <label class="dist-participant-row ${isChecked ? 'is-selected' : 'is-oof'}">
            <input type="checkbox" data-dist-toggle-upn="${escapeHtml(c.upn)}" ${isChecked ? 'checked' : ''} />
            <div class="dist-participant-info">
              <span class="dist-participant-name">${escapeHtml(c.name)}</span>
              <span class="dist-participant-upn">${escapeHtml(alias)}</span>
            </div>
            ${badgeHtml}
          </label>
        `;
      })
      .join('');

    const excludedHtml = excludedAuto.length
      ? `
        <div class="dist-excluded-box">
          <span class="dist-excluded-label">Excluded automatically:</span>
          ${excludedAuto
            .map(
              (ex) =>
                `<span class="mini-chip" title="${escapeHtml(ex.upn)}">${escapeHtml(ex.name)} · ${escapeHtml(
                  ex.reason
                )}</span>`
            )
            .join(' ')}
        </div>
      `
      : '';

    const hs = cachedPreview?.human_summary || null;
    const previewErr = cachedPreview?.error || (!reviewHash && cachedPreview ? 'Preview failed — check error details below.' : '');
    let previewSectionHtml = '';

    if (previewErr) {
      previewSectionHtml = `<div class="inline-error" style="margin-top:10px">${escapeHtml(previewErr)}</div>`;
    } else if (hs && reviewHash) {
      const rowsHtml = (hs.participants || [])
        .map(
          (p) => `
            <tr>
              <td><strong>${escapeHtml(p.name)}</strong> <span style="color:var(--text-muted);font-family:var(--font-mono);font-size:11px">${escapeHtml(
                String(p.upn || '').split('@')[0]
              )}</span></td>
              <td class="mono-cell" style="text-align:right">${escapeHtml(String(p.broker))}</td>
              <td class="mono-cell" style="text-align:right">${escapeHtml(String(p.auth))}</td>
              <td class="mono-cell" style="text-align:right"><strong>${escapeHtml(String(p.total))}</strong></td>
              <td class="mono-cell" style="text-align:right">${
                p.changed > 0
                  ? `<span class="mini-chip active">+${escapeHtml(String(p.changed))} reassigned</span>`
                  : '<span style="color:var(--text-muted)">unchanged</span>'
              }</td>
            </tr>
          `
        )
        .join('');

      const oofBanner =
        Array.isArray(hs.oof_confirmed) && hs.oof_confirmed.length > 0
          ? `<div class="toolbar-hint" style="margin-bottom:6px"><strong>Marked OOF (${hs.oof_confirmed.length}):</strong> ${hs.oof_confirmed
              .map((o) => escapeHtml(o.name))
              .join(', ')}</div>`
          : `<div class="toolbar-hint" style="margin-bottom:6px"><strong>Marked OOF:</strong> None (all ${
              (hs.participants || []).length
            } eligible engineers participating)</div>`;

      const blockedTriageIds = Array.isArray(hs.blocked_triage_ids) ? hs.blocked_triage_ids : [];
      const blockedTriageBanner = blockedTriageIds.length
        ? `<div class="toolbar-hint" style="margin-top:8px;padding:7px 10px;border-left:3px solid var(--text-muted);background:rgba(138,136,134,0.08);border-radius:4px">
            <strong>🚫 Blocked-Tagged Manual Cases (${blockedTriageIds.length} → Release Owner Review):</strong>
            Tagged <code>Blocked</code> in ADO (not automated) — kept out of team distribution so the Release Owner can confirm still blocked / mark N/A:
            ${blockedTriageIds.map((id) => `<code>#${escapeHtml(String(id))}</code>`).join(', ')}
          </div>`
        : '';

      const triageReassignments = Array.isArray(hs.triage_reassignments) ? hs.triage_reassignments : [];
      const triageReassignBanner = triageReassignments.length
        ? `<div class="toolbar-hint" style="margin-top:8px;padding:8px 10px;border-left:3px solid var(--warning);background:rgba(210,153,34,0.08);border-radius:4px">
            <strong>Automation Failure Reassignments (${triageReassignments.length}):</strong>
            If an automated test owner is not available (not on the current team roster, OOF, OCE, or excluded), it is reassigned to the Release Owner.
            <ul style="margin:4px 0 0 18px;padding:0">
              ${triageReassignments
                .map(
                  (r) =>
                    `<li><code>${escapeHtml(String(r.case_key || r.case_id || ''))}</code>: <s>${escapeHtml(
                      r.original_name || r.original_upn || ''
                    )}</s> → <strong>Release Owner</strong> (${escapeHtml(r.reason || 'unavailable')})</li>`
                )
                .join('')}
            </ul>
          </div>`
        : '';

      previewSectionHtml = `
        <div class="dist-preview-card">
          <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px">
            <span class="field-label" style="margin:0;color:var(--accent)">2. Proposed Workload Breakdown</span>
            <div style="display:flex;gap:5px;flex-wrap:wrap">
              <span class="mini-chip">Broker Manual: ${escapeHtml(String(hs.broker_manual_total))}</span>
              <span class="mini-chip">Auth Manual: ${escapeHtml(String(hs.auth_manual_total))}</span>
              <span class="mini-chip">Owner/Test Triage: ${escapeHtml(String(hs.triage_total))}</span>
              <span class="mini-chip ${hs.already_valid ? 'ok' : 'active'}">${
                hs.already_valid ? '✔ 0 ADO Updates Needed' : `${escapeHtml(String(hs.point_updates_count))} ADO Point Updates`
              }</span>
            </div>
          </div>
          ${oofBanner}
          <table class="journal-table" style="margin-top:6px">
            <thead>
              <tr>
                <th>Participant</th>
                <th style="text-align:right">Broker</th>
                <th style="text-align:right">Auth</th>
                <th style="text-align:right">Total Manual</th>
                <th style="text-align:right">Delta</th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
          ${blockedTriageBanner}
          ${triageReassignBanner}
          <details style="margin-top:8px">
            <summary style="cursor:pointer;font-size:11px;color:var(--text-muted);user-select:none">
              Technical audit digest (<code>${escapeHtml(reviewHash.slice(0, 18))}…</code>)
            </summary>
            <div class="preview-box" style="margin-top:6px">${escapeHtml(
              JSON.stringify({ review_hash: reviewHash, operations: cachedPreview?.plan?.operations || [] }, null, 2)
            )}</div>
          </details>
        </div>
      `;
    } else if (state?.stalePreviewNotice) {
      previewSectionHtml = `
        <div class="toolbar-hint" style="margin-top:8px;color:var(--warning)">
          Participant selection changed — click <strong>📋 Preview Assignment Plan</strong> to recompute the split before approving.
        </div>
      `;
    }

    return `
      <div class="dist-panel">
        <div class="dist-head">
          <div>
            <div class="field-label" style="margin:0">1. Select Available Bug Bash Participants</div>
            <div class="toolbar-hint">
              Roster: <code>${escapeHtml(state?.roster_group || 'androididentity@microsoft.com')}</code> (WorkIQ MCP)${
                windowDate ? ` · Calendar OOF checked for <strong>${escapeHtml(windowDate)}</strong>` : ''
              }
            </div>
          </div>
          <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap">
            <span class="mini-chip ok">${activeCount} Participating</span>
            ${oofCount > 0 ? `<span class="mini-chip warn">${oofCount} OOF</span>` : ''}
            <button type="button" class="btn btn-xs" data-dist-select-all="1" title="Include all candidate engineers">Select All</button>
            <button type="button" class="btn btn-xs" data-dist-refresh="1" ${loading ? 'disabled' : ''} title="Re-fetch group roster, IcM on-call, and calendar OOF via MCP">
              ${loading ? '<span class="btn-spinner"></span>' : '↻ Refresh via MCP'}
            </button>
          </div>
        </div>

        <div class="dist-participant-grid">${gridHtml}</div>
        ${excludedHtml}

        ${previewSectionHtml}

        <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:12px">
          <button
            type="button"
            class="btn ${reviewHash ? '' : 'btn-primary'}"
            data-step-preview-write="1"
            ${activeCount === 0 || loading ? 'disabled' : ''}
          >
            📋 Preview Assignment Plan (${activeCount} Participants)
          </button>
          <button
            type="button"
            class="btn btn-success"
            data-step-execute-write="1"
            data-review-hash="${escapeHtml(reviewHash)}"
            ${reviewHash && activeCount > 0 && !loading ? '' : 'disabled title="Preview the assignment plan first to enable approval"'}
          >
            🚀 Approve List &amp; Distribute Tests
          </button>
        </div>
      </div>
    `;
  }

  _hasWorkflowStep(phaseId, stepId) {
    const phases = Array.isArray(this.snapshot?.phases) ? this.snapshot.phases : [];
    const ph = phases.find((p) => p?.id === phaseId);
    return Boolean(ph && Array.isArray(ph.steps) && ph.steps.some((s) => s?.id === stepId));
  }

  _renderRcGateRecoveryHtml(step) {
    const hasAuthUi = this._hasWorkflowStep('build_verify', 'auth_ecs_ui');
    const hasAuthBuild = this._hasWorkflowStep('build_verify', 'auth_ecs');
    const hasMrwpEcs = this._hasWorkflowStep('build_verify', 'mrwp_ecs');
    const hasMrwpLocal = this._hasWorkflowStep('build_verify', 'mrwp_local');
    const hasOrchHealth = this._hasWorkflowStep('build_verify', 'orchestrator_health');
    const hasSdk = hasMrwpEcs || hasMrwpLocal || hasOrchHealth;
    const hasAuth = hasAuthUi || hasAuthBuild;
    const belowRaw = Array.isArray(step?.gate_view?.below_threshold_legs) ? step.gate_view.below_threshold_legs : [];
    const belowText = belowRaw
      .map((l) => (typeof l === 'string' ? l : l?.leg || l?.name || ''))
      .join(' | ')
      .toLowerCase();
    const authBlocked = hasAuthUi && (belowText.includes('authenticator') || belowText.includes('auth'));
    const ecsBlocked = hasMrwpEcs && belowText.includes('mrwp ecs');
    const localBlocked = hasMrwpLocal && belowText.includes('mrwp local');
    const anyBlocked = Boolean(step?.gate_view?.threshold_blocked || belowRaw.length > 0);
    const nature = String(step?.diagnosis?.failure_nature || '').toLowerCase();
    const authMissing = hasAuthUi && (belowText.includes('no result') || belowText.includes('missing'));
    const authUiRun = hasAuth ? this._topCardById('auth_ui_testing')?.primary || '' : '';

    const failingStepForRetry =
      authBlocked && !ecsBlocked && !localBlocked
        ? 'auth_ecs_ui'
        : ecsBlocked
          ? 'mrwp_ecs'
          : localBlocked
            ? 'mrwp_local'
            : null;
    const failingLegLabel =
      failingStepForRetry === 'auth_ecs_ui'
        ? `Authenticator UI ${authUiRun || '(444678)'}`
        : failingStepForRetry === 'mrwp_ecs'
          ? 'MRWP ECS (2519)'
          : failingStepForRetry === 'mrwp_local'
            ? 'MRWP Local (2519)'
            : '';

    const aiPrompt = `RC Quality Gate (build_verify.rc_report_gate) on release ${this.activeReleaseId} is below the 90% UI threshold (${
      belowRaw.join('; ') || 'sub-90% suite'
    }). Inspect the failing test logs and pipeline stages (read-only), tell me whether these are flaky infra issues or real code bugs, and recommend the exact next action (retry failed ADO stage, queue a fresh run, cherry-pick a fix, or approve with threshold override + draft audit justification).`;

    const candidateRefreshOptions = [
      {
        step: 'auth_ecs_ui',
        label: '🔄 Refresh Auth UI Status from ADO',
        reason: 'Re-reading latest Authenticator Firebase UI results after manual retry in ADO',
        effect: 'Read-only data refresh: re-reads the latest 444678 run from ADO and regenerates the RC report. Does NOT trigger or retry any pipeline.',
      },
      {
        step: 'mrwp_ecs',
        label: '🔄 Refresh MRWP ECS Status from ADO',
        reason: 'Re-reading latest MRWP ECS results after manual retry in ADO',
        effect: 'Read-only data refresh: re-reads the current MRWP ECS run and regenerates the RC report. Does NOT trigger a pipeline.',
      },
      {
        step: 'mrwp_local',
        label: '🔄 Refresh MRWP Local Status from ADO',
        reason: 'Re-reading latest MRWP Local results after manual retry in ADO',
        effect: 'Read-only data refresh: re-reads the current MRWP Local run and regenerates the RC report. Does NOT trigger a pipeline.',
      },
      {
        step: 'auth_ecs',
        label: '🩹 Code Patch — Re-open from Auth APK Build (auth_ecs)',
        reason: 'Authenticator code fix cherry-picked; re-opening from auth_ecs to pick up the new APK + UI run',
        effect: hasSdk
          ? 'Use after pushing an Authenticator code fix and starting a new 475778 build: re-opens auth_ecs → telemetry_verify + auth_ecs_ui → RC report while keeping MRWP ECS/Local intact.'
          : 'Use after pushing an Authenticator code fix and starting a new 475778 build: re-opens auth_ecs → telemetry_verify + auth_ecs_ui → RC report.',
      },
      {
        step: 'orchestrator_health',
        label: '🚀 New RC — Re-open Full Phase 2 (orchestrator_health)',
        reason: 'Broker/SDK code patch cherry-picked; re-opening full Phase 2 for RC(N+1)',
        effect: 'Use after cherry-picking a Broker/SDK fix and triggering RC(N+1) on Release Orchestrator: re-opens all of Phase 2 for full ECS/Local parity.',
      },
    ];
    const allRefreshOptions = candidateRefreshOptions.filter((opt) =>
      this._hasWorkflowStep('build_verify', opt.step)
    );

    const renderRefreshRow = (opt) => `
      <div style="padding:7px 9px;border:1px solid var(--border-subtle);border-radius:6px;background:rgba(15,23,42,0.35)">
        <button
          type="button"
          class="btn btn-sm"
          data-rc-recover-step="${escapeHtml(opt.step)}"
          data-rc-recover-reason="${escapeHtml(opt.reason)}"
        >${escapeHtml(opt.label)}</button>
        <div class="toolbar-hint" style="margin-top:4px">${escapeHtml(opt.effect)}</div>
      </div>
    `;

    const actionRows = [];
    if (anyBlocked) {
      actionRows.push(`
        <div style="padding:8px 10px;border:1px solid rgba(139,92,246,0.35);border-radius:6px;background:rgba(139,92,246,0.08)">
          <button
            type="button"
            class="btn btn-ai btn-sm"
            data-run-skill="release-helper"
            data-skill-phase="build_verify"
            data-skill-step="rc_report_gate"
            data-skill-prompt="${escapeHtml(aiPrompt)}"
          >✨ Ask AI to Diagnose &amp; Recommend Fix</button>
          <div class="toolbar-hint" style="margin-top:4px">
            <strong>Read-only AI investigation:</strong> Inspects the failing test logs to tell you whether failures are flaky Firebase/infra noise or real code bugs, and recommends whether to retry in ADO, cherry-pick a fix, or approve with override.
          </div>
        </div>
      `);

      if (failingStepForRetry && !(nature === 'deterministic_blocker' && !authMissing)) {
        actionRows.push(`
          <div style="padding:8px 10px;border:1px solid rgba(56,189,248,0.35);border-radius:6px;background:rgba(56,189,248,0.08)">
            <button
              type="button"
              class="btn btn-primary btn-sm"
              data-retry-ado-stage="${escapeHtml(failingStepForRetry)}"
            >↻ Retry Failed Stage in ADO (${escapeHtml(failingLegLabel)})</button>
            <div class="toolbar-hint" style="margin-top:4px">
              <strong>Runs in Azure DevOps (with confirmation):</strong> Re-triggers only the failed stage(s) on the existing ADO run without rebuilding APKs, then automatically puts <code>build_verify.${escapeHtml(failingStepForRetry)}</code> back into polling until results finish.
            </div>
          </div>
        `);
      }

      if (authBlocked) {
        actionRows.push(`
          <div style="padding:8px 10px;border:1px solid var(--border-subtle);border-radius:6px;background:rgba(15,23,42,0.35)">
            <button
              type="button"
              class="btn btn-sm"
              data-queue-auth-ui="1"
            >🚀 Queue New Auth UI Run (444678) for RC APK</button>
            <div class="toolbar-hint" style="margin-top:4px">
              <strong>Runs a brand-new pipeline in Azure DevOps (with confirmation):</strong> Queues a fresh pipeline 444678 run on your <code>working-release/*</code> branch with your exact RC APK pinned — use this if you pushed a test/YAML fix or want a clean full run.
            </div>
          </div>
        `);
      }
    }

    const headerNote =
      anyBlocked && authBlocked && hasSdk && !ecsBlocked && !localBlocked
        ? 'MRWP ECS & Local are ≥90%. Choose an action below to investigate or re-run the failing Authenticator UI tests:'
        : anyBlocked
          ? 'Choose an action below — each button states whether it runs a pipeline in ADO, asks AI (read-only), or only refreshes data:'
          : '';

    const primaryBlock = actionRows.length
      ? `
        <div style="margin-bottom:8px">
          <div class="field-label" style="color:#7dd3fc">Investigate &amp; Re-run Failed Tests</div>
          <div class="toolbar-hint" style="margin-bottom:8px">${escapeHtml(headerNote)}</div>
          <div style="display:flex;flex-direction:column;gap:8px">
            ${actionRows.join('')}
          </div>
        </div>
      `
      : '';

    const summaryLabel = anyBlocked
      ? 'Already retried manually in ADO? Refresh data / code patch options'
      : 'Refresh status from ADO or re-open Phase 2 for a code patch';

    return `
      <div style="margin-top:12px;padding-top:12px;border-top:1px solid var(--border-subtle)">
        ${primaryBlock}
        <details style="margin-top:8px">
          <summary style="cursor:pointer;font-size:12px;color:var(--text-secondary);user-select:none">
            ${escapeHtml(summaryLabel)}
          </summary>
          <div style="display:flex;flex-direction:column;gap:8px;margin-top:8px">
            ${allRefreshOptions.map(renderRefreshRow).join('')}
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
          <button id="rcReportAskAiBtn" type="button" class="btn btn-ai btn-sm" title="Open AI Assistance drawer with this RC Verification Report attached so you can ask follow-up questions">💬 Ask AI</button>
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
      <iframe id="rcReportTabFrame" class="rc-report-tab-frame" sandbox="allow-same-origin allow-popups allow-modals" title="${escapeHtml(
        picked.label || 'RC Verification Report'
      )}" src="${escapeHtml(iframeUrl)}"></iframe>
    `;
    const frame = document.getElementById('rcReportTabFrame');
    if (frame) {
      frame.addEventListener('load', () => this._applyDarkThemeToReportFrame(frame));
    }
  }

  renderRolloutReportTab() {
    const pane = this.els.rolloutReportPane;
    if (!pane) return;
    const reports = Array.isArray(this.snapshot?.bake_reports) ? this.snapshot.bake_reports : [];
    if (reports.length === 0) {
      const emptyKey = `empty:${this.activeReleaseId || ''}`;
      if (this._lastRolloutReportRenderKey === emptyKey && pane.querySelector('[data-rollout-jump-step]')) {
        return;
      }
      this._lastRolloutReportRenderKey = emptyKey;
      pane.innerHTML = `
        <div class="journal-pane">
          <div class="card">
            <div class="card-title"><span>📊 Phase 6 Rollout / Bake Health Report</span></div>
            <p style="margin:0 0 12px;color:var(--text-secondary);font-size:13px">
              No Phase 6 bake health report has been generated yet. Once <code>monitor.bake_beta</code>
              (or a Production ring bake) runs its first drain, the unified report (Google Play Console,
              all 13 Authenticator MVs, Host &amp; Fleet Broker MVs, IcM/Aria alerts, App Center, and
              drain-over-drain history) will appear here and refresh automatically on every 2h drain.
            </p>
            <button type="button" class="btn btn-primary btn-sm" data-rollout-jump-step="monitor.bake_beta">
              Go to Phase 6 · Beta Bake →
            </button>
          </div>
        </div>
      `;
      return;
    }

    const picked =
      reports.find((r) => r.step_id === this.selectedRolloutStepId) ||
      reports.find((r) => r.status === 'in_flight') ||
      reports[0];
    this.selectedRolloutStepId = picked.step_id;
    const targetUrl = normalizeReportHref(picked.url) || picked.url || '';
    const verToken = `${picked.checked_at || ''}:${picked.drain_count || 0}:${picked.ai_triage?.generated_at || ''}`;
    const sep = targetUrl.includes('?') ? '&' : '?';
    const iframeUrl = targetUrl
      ? `${targetUrl}${sep}_v=${encodeURIComponent(verToken)}`
      : '';

    const renderKey = JSON.stringify({
      release: this.activeReleaseId || '',
      step: picked.step_id,
      iframeUrl,
      verdict: picked.verdict,
      reports: reports.map((r) => [r.step_id, r.verdict, r.drain_count, r.checked_at]),
    });
    if (this._lastRolloutReportRenderKey === renderKey && document.getElementById('rolloutReportTabFrame')) {
      return;
    }
    this._lastRolloutReportRenderKey = renderKey;

    const selectHtml =
      reports.length > 1
        ? `<select id="rolloutReportTabSelect" class="input" style="width:auto;min-width:190px;padding:5px 10px;font-size:12.5px" aria-label="Select rollout ring report">
            ${reports
              .map((r) => {
                const sel = r.step_id === picked.step_id ? 'selected' : '';
                return `<option value="${escapeHtml(r.step_id)}" ${sel}>${escapeHtml(r.ring_label)} (${escapeHtml(r.verdict || 'healthy')})</option>`;
              })
              .join('')}
          </select>`
        : '';

    const metaParts = [];
    if (picked.app_version) metaParts.push(`v${picked.app_version}${picked.baseline_version ? ` vs ${picked.baseline_version}` : ''}`);
    if (picked.elapsed_business_days != null) metaParts.push(`Bake ${picked.elapsed_business_days}/${picked.required_business_days ?? 2}d`);
    if (picked.drain_count) metaParts.push(`Drain #${picked.drain_count}`);
    if (picked.checked_at) metaParts.push(`Updated ${formatDateTime(picked.checked_at)}`);

    pane.innerHTML = `
      <div class="rc-report-toolbar">
        <div class="rc-report-toolbar-meta">
          <div class="rc-report-toolbar-title">📊 ${escapeHtml(picked.label || 'Rollout Health Report')}</div>
          <div class="toolbar-hint">${escapeHtml(metaParts.join(' · ') || 'Updated automatically on every 2h drain')}</div>
        </div>
        <div class="rc-report-toolbar-actions">
          ${selectHtml}
          <button id="rolloutReportRefreshBtn" type="button" class="btn btn-sm" title="Run an immediate drain check to refresh all rollout signals">↻ Refresh Signals</button>
          <button id="rolloutReportRunAiBtn" type="button" class="btn btn-ai btn-sm" data-bake-step="${escapeHtml(picked.step_id)}" title="Run Tier 2 AI Causal Deep-Dive &amp; PR Attribution">✨ Run AI Deep-Dive</button>
          <button id="rolloutReportAskAiBtn" type="button" class="btn btn-ai btn-sm" data-bake-step="${escapeHtml(picked.step_id)}" title="Open AI Assistance drawer with this Rollout Health Report &amp; snapshot attached so you can ask follow-up questions">💬 Ask AI</button>
          ${
            targetUrl
              ? `<a href="${escapeHtml(targetUrl)}" target="_blank" rel="noopener noreferrer" class="btn btn-sm">↗ Open in Tab</a>`
              : ''
          }
          <button type="button" class="btn btn-sm" data-rollout-jump-step="monitor.${escapeHtml(picked.step_id)}">Inspect Step →</button>
        </div>
      </div>
      <div id="rolloutReportAiBanner" class="hidden" style="display:flex;align-items:center;gap:8px;padding:10px 18px;background:rgba(99,102,241,0.14);border-bottom:1px solid rgba(99,102,241,0.35);color:#e2e8f0;font-size:12.5px">
        <span class="btn-spinner" aria-hidden="true"></span>
        <span id="rolloutReportAiBannerText">Running Tier 2 Copilot AI Causal Deep-Dive &amp; PR Attribution for ${escapeHtml(picked.ring_label)}…</span>
      </div>
      ${
        iframeUrl
          ? `<iframe id="rolloutReportTabFrame" class="rc-report-tab-frame" sandbox="allow-same-origin allow-popups allow-modals" title="${escapeHtml(
              picked.label || 'Rollout Health Report'
            )}" src="${escapeHtml(iframeUrl)}"></iframe>`
          : '<div class="journal-pane"><div class="card"><p class="toolbar-hint">Click <b>↻ Refresh Signals</b> to generate the unified HTML report for this ring.</p></div></div>'
      }
    `;
    this._renderBakeAiRunningIndicator();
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
      'button[data-gate-rerun], button[data-gate-attest], button[data-gate-resolve], button[data-open-set-ccd], button[data-remed-retry-step], button[data-step-drain-now], button[data-rc-recover-step], button[data-queue-auth-ui], button[data-dist-refresh], button[data-dist-select-all], button[data-bind-chat-auto], button[data-bind-chat-link], button[data-step-send-update-now], button[data-step-approve-gate], button[data-step-deny-gate], button[data-step-preview-write], button[data-step-execute-write], button[data-step-record-human], button[data-step-complete-manual], button[data-step-skip], input[data-dist-toggle-upn], .inspector-scroll input.input, .inspector-scroll select.input, .inspector-scroll textarea.input';
    for (const el of container.querySelectorAll(actionSelector)) {
      el.disabled = Boolean(busy);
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

  appendOutputLog(level, source, message, detail = '') {
    if (!message) return;
    const normalized = ['ok', 'warn', 'error', 'info'].includes(level) ? level : 'info';
    this.operationLogs.push({
      at: new Date().toISOString(),
      level: normalized,
      source: source || 'console',
      message: String(message),
      detail: detail ? String(detail) : '',
    });
    if (this.operationLogs.length > 150) {
      this.operationLogs.splice(0, this.operationLogs.length - 150);
    }
    this.renderOutputConsole();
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
    if (!this.activeReleaseId) return null;
    if (this.isReleaseBusy()) {
      showToast(
        `${this._effectiveBusyLabel()} — please wait for the active console task to finish.`,
        'warn',
        3500
      );
      this.setOutputConsoleOpen(true);
      return null;
    }
    const targetReleaseId = this.activeReleaseId;
    const label = busyLabel || `Running ${method.replace(/_/g, ' ')}…`;
    if (
      [
        'rerun_step',
        'retry_step',
        'drain',
        'verify_readiness',
        'preview_write',
        'execute_write',
        'approve_gate',
        'bind_meeting_chat',
      ].includes(method)
    ) {
      this.setOutputConsoleOpen(true);
    }
    this.actionBusy = true;
    this.actionBusyLabel = label;
    this.runningStepKey = params?.phase && params?.step ? `${params.phase}.${params.step}` : null;
    this.renderHeader();
    if (this.runningStepKey) this.renderBoard();
    this._setInspectorBusy(true, label, triggerBtn);
    try {
      const res = await this.fetchJson(`/api/releases/${encodeURIComponent(targetReleaseId)}/action`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ method, ...params }),
      });

      if (method === 'execute_write' && res?.ok && params?.phase && params?.step) {
        this.previewByStepKey.delete(`${targetReleaseId}:${params.phase}.${params.step}`);
      }

      if (res.snapshot && targetReleaseId === this.activeReleaseId) {
        await saveCachedSnapshot(res.snapshot);
        this._applySnapshot(res.snapshot, { preserveSelection: true });
      }

      if (res.ok === false) {
        const msg =
          res.error ||
          res.result?.error ||
          res.result?.summary ||
          res.result?.message ||
          res.preview?.error ||
          `${method} reported an issue`;
        showToast(msg, 'danger');
      } else if (successToast) {
        showToast(successToast, 'ok');
      }
      return res;
    } catch (err) {
      if (err?.status === 409) {
        showToast(err.message || 'Another action is already running in the console — please wait.', 'warn', 4500);
      } else {
        showToast(`${method} failed: ${err.message}`, 'danger');
      }
      return null;
    } finally {
      const hadRunningStep = Boolean(this.runningStepKey);
      this.actionBusy = false;
      this.actionBusyLabel = '';
      this.runningStepKey = null;
      if (this.isReleaseBusy()) {
        this._setInspectorBusy(true, this._effectiveBusyLabel());
      } else {
        this._setInspectorBusy(false, '', triggerBtn);
      }
      this.renderHeader();
      if (hadRunningStep || this._effectiveRunningStepKey()) this.renderBoard();
    }
  }

  stopScopedSkill() {
    if (!this.skillStreaming) return;
    const sid = this.activeSkillSessionId;
    const rid = this.activeReleaseId;
    if (rid && sid) {
      fetch(`/api/releases/${encodeURIComponent(rid)}/skill-cancel`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ sessionId: sid }),
      }).catch(() => {});
    }
    if (this.skillAbortController) {
      this.skillAbortController.abort();
    }
  }

  async runScopedSkill({ skill = '', prompt = '', phase = '', step = '', displayLabel = '' }) {
    if (!this.els.acpLog || !this.els.acpDrawerSendBtn || !this.els.acpActiveSkill) {
      return;
    }
    this.openAiDrawer();
    if (!this.activeReleaseId || this.skillStreaming) return;
    this.skillStreaming = true;
    this._syncAiDrawerButton();
    const abortController = new AbortController();
    this.skillAbortController = abortController;
    this.els.acpDrawerSendBtn.classList.add('hidden');
    this.els.acpDrawerSendBtn.disabled = true;
    if (this.els.acpDrawerStopBtn) {
      this.els.acpDrawerStopBtn.classList.remove('hidden');
    }

    const thread = this._getCopilotThread();
    this.activeSkillSessionId = thread.sessionId || null;
    const sel = this._findSelection();
    const ctx = this._buildCopilotContext(sel);
    const shouldAttachContext = !thread.sessionId || thread.lastContextKey !== ctx.contextKey;
    const contextSummary = shouldAttachContext ? ctx.summary : '';
    const effectiveSkill = skill || (!thread.sessionId ? 'release-orchestrator' : '');
    const selectedModel = this.els.acpModelSelect?.value || null;
    const modelId = selectedModel && selectedModel !== 'auto' ? selectedModel : null;
    const stepRequiredTools =
      sel?.kind === 'step' && Array.isArray(sel.step?.required_tools) ? sel.step.required_tools : [];
    const manualMcpList = MCP_GROUPS.map((g) => g.id).filter((id) => this.manualMcps.has(id));

    const displayPrompt =
      String(displayLabel || '').trim() ||
      (skill ? `/${skill}${prompt ? ` ${prompt}` : ''}` : prompt);
    const label = effectiveSkill ? `/${effectiveSkill}` : 'Copilot';
    this._setAcpActiveStatus(`Running ${label}…`, { active: true });
    this.appendOutputLog('info', 'ai', `AI Assistant started (${label})`, displayPrompt.slice(0, 120));

    if (!thread.messages.length) {
      thread.title = (displayPrompt || prompt || 'Session').replace(/\s+/g, ' ').trim().slice(0, 48);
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
      status: 'streaming',
      tools: [],
      modelId: modelId || selectedModel || '',
      streaming: true,
      startedAt: Date.now(),
      phaseLabel: 'Starting session…',
      thoughtText: '',
    };
    thread.messages.push(assistantMsg);
    this._persistCopilotThreads();
    this._renderCopilotThread();

    const fmtElapsed = (ms) => {
      const secs = Math.max(0, Math.floor((ms || 0) / 1000));
      if (secs < 60) return `${secs}s`;
      return `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, '0')}`;
    };
    const tickTimer = setInterval(() => {
      const nowMs = Date.now();
      const logEl = this.els.acpLog;
      if (logEl) {
        for (const el of logEl.querySelectorAll('[data-acp-turn-start]')) {
          const s = Number(el.getAttribute('data-acp-turn-start'));
          if (Number.isFinite(s) && s > 0) el.textContent = fmtElapsed(nowMs - s);
        }
        for (const el of logEl.querySelectorAll('[data-acp-tool-start]')) {
          const s = Number(el.getAttribute('data-acp-tool-start'));
          if (Number.isFinite(s) && s > 0) el.textContent = fmtElapsed(nowMs - s);
        }
      }
      this._setAcpActiveStatus(
        `${assistantMsg.phaseLabel || 'Running…'} · ${fmtElapsed(nowMs - assistantMsg.startedAt)}`,
        { active: true }
      );
    }, 1000);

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
          mcpMode: this.mcpMode,
          manualMcps: this.mcpMode === 'manual' ? manualMcpList : undefined,
          requiredTools: stepRequiredTools,
        }),
        signal: abortController.signal,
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
            if (payload.sessionId) {
              thread.sessionId = payload.sessionId;
              this.activeSkillSessionId = payload.sessionId;
            }
            if (payload.modelId) assistantMsg.modelId = payload.modelId;
            if (Array.isArray(payload.mcpIds)) {
              assistantMsg.mcpLabel = payload.mcpIds.length ? payload.mcpIds.join(', ') : 'none';
            }
            assistantMsg.phaseLabel = 'Analyzing release context…';
            thread.lastContextKey = ctx.contextKey;
            this._persistCopilotThreadsThrottled();
            this._renderCopilotThread();
          } else if (evtName === 'session_switched' && payload.sessionId) {
            thread.sessionId = payload.sessionId;
            this.activeSkillSessionId = payload.sessionId;
            assistantMsg.phaseLabel = 'Switched to long-context session…';
            if (payload.modelId) {
              assistantMsg.modelId = payload.modelId;
              if (this.els.acpModelSelect) {
                this.els.acpModelSelect.value = payload.modelId;
              }
            }
            this._persistCopilotThreadsThrottled();
            this._renderCopilotThread();
          } else if (evtName === 'thought') {
            assistantMsg.phaseLabel = 'Analyzing…';
            assistantMsg.thoughtText = `${assistantMsg.thoughtText || ''}${payload.text || ''}`.slice(-1200);
            this._renderCopilotThread();
          } else if (evtName === 'chunk') {
            assistantMsg.phaseLabel = 'Writing response…';
            assistantMsg.text += payload.text || '';
            this._persistCopilotThreadsThrottled();
            this._renderCopilotThread();
          } else if (evtName === 'tool_call') {
            const nowMs = Date.now();
            assistantMsg.phaseLabel = `Running ${this._formatToolPillTitle({
              title: payload.title,
              rawTitle: payload.rawTitle,
            })}`;
            const existing = payload.toolCallId
              ? assistantMsg.tools.find((t) => t.id === payload.toolCallId)
              : null;
            if (existing) {
              if (payload.title) existing.title = payload.title;
              if (payload.rawTitle) existing.rawTitle = payload.rawTitle;
              if (payload.status) existing.status = payload.status;
            } else {
              assistantMsg.tools.push({
                id: payload.toolCallId || `tool-${nowMs}-${assistantMsg.tools.length}`,
                title: payload.title || 'tool',
                rawTitle: payload.rawTitle || payload.title || 'tool',
                kind: payload.kind || 'other',
                status: payload.status || 'running',
                startedAt: nowMs,
                finishedAt: null,
                outputSnippet: '',
              });
            }
            this._persistCopilotThreadsThrottled();
            this._renderCopilotThread();
          } else if (evtName === 'tool_call_update') {
            const found = assistantMsg.tools.find((t) => t.id === payload.toolCallId);
            if (found) {
              if (payload.title && (!found.title || found.title === 'Tool execution')) {
                found.title = payload.title;
              }
              if (payload.status) {
                found.status = payload.status;
                if (payload.status === 'completed' || payload.status === 'failed' || payload.status === 'error') {
                  found.finishedAt = Date.now();
                  assistantMsg.phaseLabel = 'Processing tool output…';
                }
              }
              if (payload.output) {
                const firstLine = String(payload.output)
                  .split(/\r?\n/)
                  .map((l) => l.trim())
                  .find(Boolean);
                if (firstLine) found.outputSnippet = firstLine.slice(0, 140);
              }
            }
            this._persistCopilotThreadsThrottled();
            this._renderCopilotThread();
          } else if (evtName === 'done') {
            assistantMsg.streaming = false;
            assistantMsg.status = 'done';
            assistantMsg.thoughtText = '';
            if (payload.reportUrl) {
              assistantMsg.text += `\n\n**[📄 Open Generated HTML Report](${window.location.origin}${payload.reportUrl})**`;
            }
            this._renderCopilotThread();
            if (payload.snapshot) {
              await saveCachedSnapshot(payload.snapshot);
              this._applySnapshot(payload.snapshot, { preserveSelection: true });
            }
            this._setAcpActiveStatus('Idle', { active: false });
            this.appendOutputLog('ok', 'ai', `AI Assistant finished (${label})`, fmtElapsed(Date.now() - assistantMsg.startedAt));
          } else if (evtName === 'error') {
            assistantMsg.streaming = false;
            assistantMsg.status = 'error';
            assistantMsg.thoughtText = '';
            assistantMsg.text += `\n\n> **Error:** ${payload.message || 'Copilot request failed'}`;
            this._renderCopilotThread();
            this._setAcpActiveStatus('Error', { active: true });
            this.appendOutputLog('error', 'ai', `AI Assistant failed (${label})`, payload.message || 'Copilot request failed');
          }
        }
      }
      // If the HTTP stream closed without emitting `done` or `error`, surface it explicitly.
      if (assistantMsg.status === 'streaming') {
        assistantMsg.streaming = false;
        assistantMsg.status = 'interrupted';
        assistantMsg.thoughtText = '';
        this._renderCopilotThread();
        this._setAcpActiveStatus('Interrupted', { active: true });
        this.appendOutputLog('warn', 'ai', `AI Assistant stream closed unexpectedly (${label})`);
      }
    } catch (err) {
      assistantMsg.streaming = false;
      assistantMsg.thoughtText = '';
      if (err?.name === 'AbortError' || abortController.signal.aborted) {
        assistantMsg.status = 'stopped';
        assistantMsg.text = assistantMsg.text
          ? `${assistantMsg.text}\n\n*(⏹ Stopped by user)*`
          : '*(⏹ Request stopped by user)*';
        this._setAcpActiveStatus('Stopped', { active: false });
        this.appendOutputLog('warn', 'ai', `AI Assistant stopped (${label})`);
      } else {
        assistantMsg.status = 'error';
        assistantMsg.text = `${assistantMsg.text ? `${assistantMsg.text}\n\n` : ''}> **Error:** ${err.message}`;
        this._setAcpActiveStatus('Error', { active: true });
        this.appendOutputLog('error', 'ai', `AI Assistant error (${label})`, err.message);
      }
      this._renderCopilotThread();
    } finally {
      clearInterval(tickTimer);
      if (this._persistCopilotTimer) {
        clearTimeout(this._persistCopilotTimer);
        this._persistCopilotTimer = null;
      }
      assistantMsg.streaming = false;
      if (assistantMsg.status === 'streaming') assistantMsg.status = 'interrupted';
      assistantMsg.thoughtText = '';
      thread.updatedAt = new Date().toISOString();
      this._persistCopilotThreads();
      this.skillStreaming = false;
      this._syncAiDrawerButton();
      if (this.skillAbortController === abortController) {
        this.skillAbortController = null;
      }
      this.activeSkillSessionId = null;
      this.els.acpDrawerSendBtn.disabled = false;
      this.els.acpDrawerSendBtn.classList.remove('hidden');
      if (this.els.acpDrawerStopBtn) {
        this.els.acpDrawerStopBtn.classList.add('hidden');
      }
    }
  }

  /* ---------------- New Release Modal ---------------- */

  _selectedHotfixTargets() {
    const out = [];
    if (this.els.hotfixTargetSdk?.checked) out.push('sdk');
    if (this.els.hotfixTargetAuth?.checked) out.push('authenticator');
    return out;
  }

  _defaultHotfixReleaseId(dateIso, targets) {
    const hasSdk = targets.includes('sdk');
    const hasAuth = targets.includes('authenticator');
    const suffix = hasSdk && hasAuth ? 'sdk-auth-hotfix' : hasSdk ? 'sdk-hotfix' : 'auth-hotfix';
    const d = /^\d{4}-\d{2}-\d{2}$/.test(String(dateIso || '').trim()) ? String(dateIso).trim() : 'YYYY-MM-DD';
    const base = `${d}-${suffix}`;
    if (d === 'YYYY-MM-DD') return base;
    const existing = new Set((this.releases || []).map((r) => r?.release_id).filter(Boolean));
    if (!existing.has(base)) return base;
    let n = 2;
    while (existing.has(`${base}-${n}`)) n += 1;
    return `${base}-${n}`;
  }

  _defaultMonthlyReleaseId(dateIso, targets) {
    const hasSdk = targets.includes('sdk');
    const hasAuth = targets.includes('authenticator');
    const d = /^\d{4}-\d{2}-\d{2}$/.test(String(dateIso || '').trim()) ? String(dateIso).trim() : 'YYYY-MM-DD';
    if (hasSdk && hasAuth) return d;
    const suffix = hasSdk ? 'sdk' : 'auth';
    const base = `${d}-${suffix}`;
    if (d === 'YYYY-MM-DD') return base;
    const existing = new Set((this.releases || []).map((r) => r?.release_id).filter(Boolean));
    if (!existing.has(base)) return base;
    let n = 2;
    while (existing.has(`${base}-${n}`)) n += 1;
    return `${base}-${n}`;
  }

  _syncNewReleaseModalMode() {
    const isHotfix = this.initKind === 'hotfix';
    const targets = this._selectedHotfixTargets();
    const hasSdk = targets.includes('sdk');
    const hasAuth = targets.includes('authenticator');

    if (this.els.newReleaseModalTitle) {
      this.els.newReleaseModalTitle.textContent = isHotfix
        ? 'Initialize Android Hotfix'
        : 'Initialize Android Release';
    }
    for (const btn of this.els.newReleaseModal?.querySelectorAll('[data-init-kind]') || []) {
      const active = btn.dataset.initKind === this.initKind;
      btn.classList.toggle('active', active);
      btn.setAttribute('aria-selected', String(active));
    }
    this.els.hotfixTargetsBox?.classList.remove('hidden');
    if (this.els.initTargetsLabel) {
      this.els.initTargetsLabel.textContent = isHotfix
        ? 'Hotfix Targets (select one or both):'
        : 'Release Scope (select SDK, Authenticator, or both — default: Both):';
    }
    if (this.els.initTargetSdkHint) {
      this.els.initTargetSdkHint.innerHTML = isHotfix
        ? 'Queues Engineering <code>#3033</code> (<code>hot-fix.yml</code>), tracks MRWP <code>HF-ECS</code>/<code>HF-Local</code>, manages all 3 ADO approval gates, opens/merges Freeze &amp; Integration PRs, and verifies Maven Central + GitHub releases.'
        : 'Runs CCD Pipeline <code>#3155</code> → Release Orchestrator <code>#2828</code> → MRWP <code>#2519</code> (ECS + Local), SDK Bug Bash, Maven Central + OneAuth PR, and GitHub release notes.';
    }
    if (this.els.initTargetAuthHint) {
      this.els.initTargetAuthHint.innerHTML = isHotfix
        ? 'Cuts <code>release/*</code> &amp; <code>working-release/*</code> from an existing <code>release/*</code> branch via ADO Git API, runs <code>475778</code> + <code>444678</code> UI tests, Freeze PR, and Play Store staged rollout.'
        : !hasSdk && hasAuth
          ? 'Cuts <code>working-release/*</code> from mainline <code>working</code> (no SDK <code>#3155</code>/<code>#2828</code>), runs OneLoc <code>#405133</code>, Auth RC <code>#475778</code> + UI <code>#444678</code>, Auth Bug Bash, Play Store rollout, and Partner Stores.'
          : 'Runs OneLoc <code>#405133</code>, Auth RC <code>#475778</code> + Firebase UI <code>#444678</code>, Auth Bug Bash, Freeze/Integration PRs, Play Store staged rollout, and Partner Stores.';
    }

    this.els.initCandidatesSection?.classList.toggle('hidden', isHotfix);
    this.els.initReconcileCcdRow?.classList.toggle('hidden', isHotfix || !hasSdk);
    // SDK-only hotfixes use version-based branches (no date needed); hide Hotfix Branch Date unless Monthly or Auth is selected.
    const showDateSection = !isHotfix || hasAuth;
    this.els.initCcdSection?.classList.toggle('hidden', !showDateSection);
    if (this.els.initCcdInput) {
      this.els.initCcdInput.required = Boolean(showDateSection);
    }
    this.els.hotfixSdkBox?.classList.toggle('hidden', !(isHotfix && hasSdk));
    this.els.hotfixBranchBox?.classList.toggle('hidden', !(isHotfix && hasAuth));

    if (isHotfix && hasSdk) {
      const trains = Array.isArray(this.hotfixDefaults?.sdk_release_trains)
        ? this.hotfixDefaults.sdk_release_trains
        : [];
      const trainSel = this.els.initSdkTrainSelect;
      if (trainSel) {
        const sig = trains.map((t) => `${t.id}:${t.common}:${t.msal}:${t.broker}`).join('|');
        if (trainSel.dataset.optionsSig !== sig) {
          const prev = trainSel.value;
          trainSel.innerHTML = trains.length
            ? trains
                .map((t) => `<option value="${escapeHtml(t.id)}">${escapeHtml(t.label)}</option>`)
                .join('')
            : `<option value="">Loading compatible SDK release trains…</option>`;
          trainSel.dataset.optionsSig = sig;
          if (prev && trains.some((t) => t.id === prev)) {
            trainSel.value = prev;
          } else if (trains[0]?.id) {
            trainSel.value = trains[0].id;
          }
        }
        trainSel.disabled = this.initInProgress || !trains.length;
      }
      const activeTrain = trains.find((t) => t.id === trainSel?.value) || trains[0] || null;
      const commonChecked = Boolean(this.els.initSdkCommonCheck?.checked);

      const compDefs = [
        ['common', 'Common', this.els.initSdkCommonCheck, this.els.initSdkCommonVersionLabel],
        ['msal', 'MSAL', this.els.initSdkMsalCheck, this.els.initSdkMsalVersionLabel],
        ['broker', 'Broker', this.els.initSdkBrokerCheck, this.els.initSdkBrokerVersionLabel],
      ];
      const patchedSummary = [];
      for (const [key, label, chk, verEl] of compDefs) {
        const baseVer = activeTrain?.[key] || null;
        const nextVer = activeTrain?.[`${key}_next`] || null;
        if (chk) {
          if (key !== 'common' && commonChecked) {
            chk.disabled = true;
          } else {
            chk.disabled = this.initInProgress || !baseVer;
            if (!baseVer) chk.checked = false;
          }
        }
        const willPatch = Boolean(baseVer) && (commonChecked || Boolean(chk?.checked));
        if (verEl) {
          if (!baseVer) {
            verEl.innerHTML = '<span style="color:var(--text-muted)">N/A on this train</span>';
          } else if (willPatch) {
            const cascadeBadge = key !== 'common' && commonChecked && !chk?.checked ? ' <em>(cascaded)</em>' : '';
            verEl.innerHTML = `<strong style="color:var(--text-primary)">${escapeHtml(baseVer)} → ${escapeHtml(nextVer || '?')}</strong>${cascadeBadge}`;
          } else {
            verEl.innerHTML = `${escapeHtml(baseVer)} <span style="color:var(--text-muted)">(skip)</span>`;
          }
        }
        if (willPatch) {
          patchedSummary.push(`${label} ${baseVer} → ${nextVer || '?'}`);
        }
      }

      this.els.hotfixSdkCascadeNote?.classList.toggle('hidden', !commonChecked);
      if (this.els.hotfixSdkLatestPreview) {
        const d = (this.els.initCcdInput?.value || this.hotfixDefaults?.date || '').trim();
        const customRid = (this.els.initSdkReleaseIdInput?.value || '').trim();
        const autoRid = customRid || this._defaultHotfixReleaseId(d, targets);
        const latestHtml = !activeTrain
          ? `<span class="mini-chip">Loading</span> Fetching compatible SDK release trains…`
          : activeTrain.is_latest
            ? `<span class="mini-chip ok">Latest release</span> <code>isLatestRelease=true</code>${
                patchedSummary.length ? ` · ${escapeHtml(patchedSummary.join(' · '))}` : ''
              }`
            : `<span class="mini-chip warn">Older release</span> <code>isLatestRelease=false</code> (MRWP prod vars untouched)${
                patchedSummary.length ? ` · ${escapeHtml(patchedSummary.join(' · '))}` : ''
              }`;
        const ridLine = !hasAuth ? `<div><strong>Release ID:</strong> <code>${escapeHtml(autoRid)}</code></div>` : '';
        this.els.hotfixSdkLatestPreview.innerHTML = `${ridLine}<div>${latestHtml}</div>`;
      }
    }

    const curCcd = (this.els.initCcdInput?.value || '').trim();
    const monthlyPreviewRid = !isHotfix ? this._defaultMonthlyReleaseId(curCcd, targets) : '';
    if (this.els.initCcdLabel) {
      this.els.initCcdLabel.textContent = isHotfix
        ? 'Hotfix Branch Date (YYYY-MM-DD, auto-filled to today)'
        : hasSdk && hasAuth
          ? 'Code Complete Day — CCD (YYYY-MM-DD, also used as Release ID)'
          : targets.length
            ? `Code Complete Day — CCD (YYYY-MM-DD → Release ID ${monthlyPreviewRid})`
            : 'Code Complete Day — CCD (YYYY-MM-DD)';
    }
    if (this.els.initCcdHint) {
      this.els.initCcdHint.textContent = isHotfix
        ? 'Owner and timezone are detected automatically. Pipeline 3155 (Monthly CCD Checker) is never modified for hotfixes.'
        : !hasSdk && hasAuth
          ? `Authenticator-only regular release (${monthlyPreviewRid}): cuts working-release/* from mainline working; SDK Pipeline 3155 is untouched.`
          : hasSdk && !hasAuth
            ? `SDK-only regular release (${monthlyPreviewRid}): runs SDK release & Bug Bash without Authenticator verification or Play Store rollout.`
            : 'Owner and timezone are detected automatically. Any date in the current month or a future month is allowed.';
    }
    if (this.els.initSourceBranchInput) {
      this.els.initSourceBranchInput.required = Boolean(isHotfix && hasAuth);
    }

    // Update inline matched-tag badge & live hotfix preview
    const srcVal = (this.els.initSourceBranchInput?.value || '').trim();
    const matchedEntry = this._findRecentBranchEntry(srcVal);
    if (this.els.initSourceBranchTagBadge) {
      if (isHotfix && hasAuth && matchedEntry?.tag) {
        this.els.initSourceBranchTagBadge.textContent = `🏷 ${matchedEntry.tag}`;
        this.els.initSourceBranchTagBadge.title = `Release tag on ${matchedEntry.branch}`;
        this.els.initSourceBranchTagBadge.classList.remove('hidden');
      } else {
        this.els.initSourceBranchTagBadge.textContent = '';
        this.els.initSourceBranchTagBadge.classList.add('hidden');
      }
    }
    if (isHotfix && hasAuth && this.els.hotfixBranchPreview) {
      const d = (this.els.initCcdInput?.value || '').trim();
      const token = /^\d{4}-\d{2}-\d{2}$/.test(d) ? d.replace(/-/g, '/') : 'YYYY/MM/DD';
      const customRid = hasSdk ? (this.els.initSdkReleaseIdInput?.value || '').trim() : '';
      const relId = customRid || this._defaultHotfixReleaseId(d, targets);
      const src = srcVal || '(auto-discover latest release/*)';
      const tagPart = matchedEntry?.tag
        ? ` <span class="mini-chip ok" style="font-family:var(--font-mono)">🏷 ${escapeHtml(matchedEntry.tag)}</span>`
        : '';
      this.els.hotfixBranchPreview.innerHTML =
        `<div><strong>Release ID:</strong> <code>${escapeHtml(relId)}</code></div>` +
        `<div><strong>Will cut from</strong> <code>${escapeHtml(src)}</code>${tagPart}: ` +
        `<code>release/${escapeHtml(token)}</code> &amp; <code>working-release/${escapeHtml(token)}</code></div>`;
    }

    if (this.els.newReleaseSubmitBtn && !this.initInProgress) {
      this.els.newReleaseSubmitBtn.disabled = targets.length === 0;
    }
  }

  _recentReleaseBranchEntries() {
    const raw = Array.isArray(this.hotfixDefaults?.recent_release_branches)
      ? this.hotfixDefaults.recent_release_branches
      : [];
    return raw
      .map((item) =>
        typeof item === 'string'
          ? { branch: item, tag: null }
          : { branch: String(item?.branch || ''), tag: item?.tag ? String(item.tag) : null }
      )
      .filter((item) => item.branch && item.branch !== 'working')
      .slice(0, 10);
  }

  _findRecentBranchEntry(branchName) {
    const key = String(branchName || '').trim();
    if (!key) return null;
    return this._recentReleaseBranchEntries().find((item) => item.branch === key) || null;
  }

  _renderSourceBranchMenu({ filterText = '' } = {}) {
    const menu = this.els.hotfixSourceBranchMenu;
    if (!menu) return;
    const all = this._recentReleaseBranchEntries();
    const curVal = (this.els.initSourceBranchInput?.value || '').trim();
    const q = String(filterText || '').trim().toLowerCase();
    const items = q
      ? all.filter(
          (item) =>
            item.branch.toLowerCase().includes(q) ||
            (item.tag && item.tag.toLowerCase().includes(q))
        )
      : all;
    if (!items.length) {
      menu.innerHTML = all.length
        ? `<div class="branch-combo-empty">No matching recent release/* branch — press Enter or keep typing any release/* branch name.</div>`
        : `<div class="branch-combo-empty">No recent release/* branches loaded yet — type a release/YYYY/MM/DD branch name.</div>`;
      return;
    }
    menu.innerHTML = items
      .map((item) => {
        const selected = item.branch === curVal;
        const tagHtml = item.tag
          ? `<span class="mini-chip ok" style="font-family:var(--font-mono)">🏷 ${escapeHtml(item.tag)}</span>`
          : `<span class="mini-chip">untagged</span>`;
        return `
          <button
            type="button"
            class="branch-combo-option ${selected ? 'selected' : ''}"
            role="option"
            aria-selected="${selected ? 'true' : 'false'}"
            data-pick-source-branch="${escapeHtml(item.branch)}"
          >
            <span class="branch-combo-name">${escapeHtml(item.branch)}</span>
            ${tagHtml}
          </button>
        `;
      })
      .join('');
  }

  _openSourceBranchMenu({ showAll = true } = {}) {
    const menu = this.els.hotfixSourceBranchMenu;
    if (!menu || this.initInProgress) return;
    const filterText = showAll ? '' : (this.els.initSourceBranchInput?.value || '').trim();
    this._renderSourceBranchMenu({ filterText });
    menu.classList.remove('hidden');
    this.els.initSourceBranchInput?.setAttribute('aria-expanded', 'true');
  }

  _closeSourceBranchMenu() {
    this.els.hotfixSourceBranchMenu?.classList.add('hidden');
    this.els.initSourceBranchInput?.setAttribute('aria-expanded', 'false');
  }

  _setInitKind(kind) {
    const prevKind = this.initKind;
    this.initKind = kind === 'hotfix' ? 'hotfix' : 'monthly';
    const now = new Date();
    const todayIso =
      this.hotfixDefaults?.date ||
      `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
    if (this.initKind === 'hotfix') {
      if (prevKind !== 'hotfix') {
        if (this.els.hotfixTargetSdk) this.els.hotfixTargetSdk.checked = false;
        if (this.els.hotfixTargetAuth) this.els.hotfixTargetAuth.checked = false;
      }
      this.els.initCcdInput.value = todayIso;
      if (this.els.initSourceBranchInput && !this.els.initSourceBranchInput.value.trim()) {
        this.els.initSourceBranchInput.value = this.hotfixDefaults?.source_branch || '';
      }
    } else {
      if (prevKind !== 'monthly') {
        if (this.els.hotfixTargetSdk) this.els.hotfixTargetSdk.checked = true;
        if (this.els.hotfixTargetAuth) this.els.hotfixTargetAuth.checked = true;
      }
      const allCands = this.candidates || [];
      const recIdx = Math.max(
        0,
        allCands.findIndex((c) => c.recommended)
      );
      const defaultCand = allCands[recIdx] || null;
      this.els.initCcdInput.value = defaultCand?.ccd || todayIso;
    }
    this._syncNewReleaseModalMode();
  }

  openNewReleaseModal() {
    this.els.initReleaseError.classList.add('hidden');
    this.els.initReleaseProgress.classList.add('hidden');
    if (this.els.initReconcileCcdCheck) this.els.initReconcileCcdCheck.checked = true;
    if (this.els.hotfixTargetSdk) this.els.hotfixTargetSdk.checked = true;
    if (this.els.hotfixTargetAuth) this.els.hotfixTargetAuth.checked = true;
    for (const el of [this.els.initSdkCommonCheck, this.els.initSdkMsalCheck, this.els.initSdkBrokerCheck]) {
      if (el) el.checked = false;
    }
    if (this.els.initSdkTrainSelect) {
      delete this.els.initSdkTrainSelect.dataset.optionsSig;
    }
    for (const el of [
      this.els.initSdkReleaseIdInput,
      this.els.initSdkRunIdInput,
      this.els.initSdkCommonOverride,
      this.els.initSdkMsalOverride,
      this.els.initSdkBrokerOverride,
    ]) {
      if (el) el.value = '';
    }
    if (this.els.initSourceBranchInput) {
      this.els.initSourceBranchInput.value = this.hotfixDefaults?.source_branch || '';
    }
    this._closeSourceBranchMenu();
    this._renderSourceBranchMenu({ filterText: '' });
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

    this.initKind = 'monthly';
    this._syncNewReleaseModalMode();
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
    const targets = Array.isArray(snap.targets) ? snap.targets : ['sdk', 'authenticator'];
    const touchesPipeline3155 =
      typeof snap.capabilities?.uses_pipeline_3155 === 'boolean'
        ? snap.capabilities.uses_pipeline_3155
        : targets.includes('sdk');
    this.els.setCcdError.classList.add('hidden');
    this.els.setCcdProgress.classList.add('hidden');
    this.els.setCcdDefaultCheck.checked = false;
    this.els.setCcdInput.disabled = false;
    if (this.els.setCcdPickerBtn) this.els.setCcdPickerBtn.disabled = false;
    this.els.setCcdInput.value = snap.ccd || '';
    this.els.setCcdReasonInput.value = snap.ccd_conflict
      ? `Reconcile pipeline 3155 override (${snap.ccd_conflict}) with planned CCD ${snap.ccd}`
      : 'Update Code Complete Day in Release Console';
    if (this.els.setCcdConfirmBtn) {
      this.els.setCcdConfirmBtn.textContent = touchesPipeline3155
        ? '✓ Confirm & Update Pipeline 3155'
        : '✓ Confirm & Update Local CCD';
    }

    const conflictHtml = snap.ccd_conflict
      ? ` · <strong style="color:var(--warning)">Pipeline 3155 override: ${escapeHtml(snap.ccd_conflict)}</strong>`
      : !touchesPipeline3155
        ? ` · <span style="color:var(--text-secondary)">Authenticator-only release — updates local CCD &amp; target branch name only (Pipeline 3155 untouched)</span>`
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
    const targets = Array.isArray(this.snapshot?.targets) ? this.snapshot.targets : ['sdk', 'authenticator'];
    const touchesPipeline3155 =
      typeof this.snapshot?.capabilities?.uses_pipeline_3155 === 'boolean'
        ? this.snapshot.capabilities.uses_pipeline_3155
        : targets.includes('sdk');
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
    this.els.setCcdProgressText.textContent = touchesPipeline3155
      ? 'Writing CCD override to ADO Pipeline 3155 and refreshing Entry Gate…'
      : 'Updating local CCD schedule and refreshing Entry Gate…';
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
        const errMsg = res.error || res.result?.message || res.result?.error || 'Failed to update CCD.';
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
      showToast(
        touchesPipeline3155
          ? `CCD updated to ${res.snapshot?.ccd || dateVal} on Pipeline 3155`
          : `CCD updated to ${res.snapshot?.ccd || dateVal} (local schedule)`
      );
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
      if (e.target === this.els.newReleaseModal) {
        this._closeSourceBranchMenu();
        this.closeNewReleaseModal();
        return;
      }
      if (this.els.sourceBranchCombo && !this.els.sourceBranchCombo.contains(e.target)) {
        this._closeSourceBranchMenu();
      }
      const kindBtn = e.target.closest?.('[data-init-kind]');
      if (kindBtn && !this.initInProgress) {
        this._closeSourceBranchMenu();
        this._setInitKind(kindBtn.dataset.initKind);
      }
    });
    this.els.hotfixTargetSdk?.addEventListener('change', () => this._syncNewReleaseModalMode());
    this.els.hotfixTargetAuth?.addEventListener('change', () => this._syncNewReleaseModalMode());
    this.els.initSourceBranchInput?.addEventListener('focus', () => {
      this._openSourceBranchMenu({ showAll: true });
    });
    this.els.initSourceBranchInput?.addEventListener('input', () => {
      this._syncNewReleaseModalMode();
      this._openSourceBranchMenu({ showAll: false });
    });
    this.els.initSourceBranchInput?.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        this._closeSourceBranchMenu();
      } else if (e.key === 'ArrowDown') {
        e.preventDefault();
        this._openSourceBranchMenu({ showAll: true });
      }
    });
    this.els.initSourceBranchToggleBtn?.addEventListener('click', (e) => {
      e.preventDefault();
      e.stopPropagation();
      if (this.els.hotfixSourceBranchMenu?.classList.contains('hidden')) {
        this._openSourceBranchMenu({ showAll: true });
        this.els.initSourceBranchInput?.focus();
      } else {
        this._closeSourceBranchMenu();
      }
    });
    this.els.hotfixSourceBranchMenu?.addEventListener('click', (e) => {
      const opt = e.target.closest?.('[data-pick-source-branch]');
      if (!opt || this.initInProgress) return;
      this.els.initSourceBranchInput.value = opt.dataset.pickSourceBranch || '';
      this._closeSourceBranchMenu();
      this._syncNewReleaseModalMode();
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
      this._syncNewReleaseModalMode();
    });

    this.els.initCcdInput.addEventListener('input', () => {
      const chosen = this.els.initCcdInput.value.trim();
      for (const el of this.els.releaseCandidatesGrid.querySelectorAll('.candidate-card')) {
        el.classList.toggle('selected', el.dataset.pickCcd === chosen);
      }
      this._syncNewReleaseModalMode();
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

    for (const chk of [this.els.initSdkCommonCheck, this.els.initSdkMsalCheck, this.els.initSdkBrokerCheck]) {
      chk?.addEventListener('change', () => this._syncNewReleaseModalMode());
    }
    this.els.initSdkTrainSelect?.addEventListener('change', () => this._syncNewReleaseModalMode());
    this.els.initSdkReleaseIdInput?.addEventListener('input', () => this._syncNewReleaseModalMode());

    this.els.newReleaseForm.addEventListener('submit', async (e) => {
      e.preventDefault();
      if (this.initInProgress) return;
      const isHotfix = this.initKind === 'hotfix';
      const targets = this._selectedHotfixTargets();
      if (targets.length === 0) {
        this.els.initReleaseError.textContent = isHotfix
          ? 'Select at least one hotfix target (SDK and/or Microsoft Authenticator).'
          : 'Select at least one release target (SDK Libraries and/or Microsoft Authenticator).';
        this.els.initReleaseError.classList.remove('hidden');
        return;
      }
      const hasHotfixSdk = isHotfix && targets.includes('sdk');
      const hasHotfixAuth = isHotfix && targets.includes('authenticator');
      const needsDateInput = !isHotfix || hasHotfixAuth;
      const now = new Date();
      const todayIso =
        this.hotfixDefaults?.date ||
        `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
      const ccd = needsDateInput ? this.els.initCcdInput.value.trim() : todayIso;
      if (!ccd) return;
      const trains = Array.isArray(this.hotfixDefaults?.sdk_release_trains)
        ? this.hotfixDefaults.sdk_release_trains
        : [];
      const activeTrain = trains.find((t) => t.id === this.els.initSdkTrainSelect?.value) || trains[0] || null;
      const commonChecked = Boolean(this.els.initSdkCommonCheck?.checked);
      const sdkCommon = hasHotfixSdk && commonChecked && activeTrain?.common ? activeTrain.common : 'skip';
      const sdkMsal = hasHotfixSdk && (commonChecked || this.els.initSdkMsalCheck?.checked) && activeTrain?.msal
        ? activeTrain.msal
        : 'skip';
      const sdkBroker = hasHotfixSdk && (commonChecked || this.els.initSdkBrokerCheck?.checked) && activeTrain?.broker
        ? activeTrain.broker
        : 'skip';
      const sdkRunId = hasHotfixSdk ? (this.els.initSdkRunIdInput?.value || '').trim() : '';
      const sdkCustomRid = hasHotfixSdk ? (this.els.initSdkReleaseIdInput?.value || '').trim() : '';
      const sdkCommonOverride = hasHotfixSdk ? (this.els.initSdkCommonOverride?.value || '').trim() : '';
      const sdkMsalOverride = hasHotfixSdk ? (this.els.initSdkMsalOverride?.value || '').trim() : '';
      const sdkBrokerOverride = hasHotfixSdk ? (this.els.initSdkBrokerOverride?.value || '').trim() : '';

      if (hasHotfixSdk && !sdkRunId && sdkCommon === 'skip' && sdkMsal === 'skip' && sdkBroker === 'skip') {
        this.els.initReleaseError.textContent =
          'Select at least one SDK component (Common, MSAL, or Broker) to patch, or attach an existing #3033 Run ID.';
        this.els.initReleaseError.classList.remove('hidden');
        return;
      }
      const sourceBranch = hasHotfixAuth
        ? (this.els.initSourceBranchInput?.value || '').trim()
        : '';
      if (hasHotfixAuth && sourceBranch.replace(/^refs\/heads\//, '') === 'working') {
        this.els.initReleaseError.textContent =
          'Hotfix releases cannot cut from mainline "working" — switch to Monthly Release and select Microsoft Authenticator only.';
        this.els.initReleaseError.classList.remove('hidden');
        return;
      }
      const isBothMonthly = !isHotfix && targets.includes('sdk') && targets.includes('authenticator');
      const releaseId = isHotfix
        ? (sdkCustomRid || undefined)
        : (isBothMonthly ? ccd : undefined);
      const previewReleaseId =
        releaseId ||
        (isHotfix ? this._defaultHotfixReleaseId(ccd, targets) : this._defaultMonthlyReleaseId(ccd, targets));

      let detectedTz;
      try {
        detectedTz = Intl.DateTimeFormat().resolvedOptions().timeZone || undefined;
      } catch {
        detectedTz = undefined;
      }

      this.initInProgress = true;
      const reconcileCcd = !isHotfix && targets.includes('sdk') && Boolean(this.els.initReconcileCcdCheck?.checked);
      this.els.initReleaseError.classList.add('hidden');
      this.els.initReleaseProgressText.textContent = isHotfix
        ? `Initializing hotfix ${previewReleaseId} and verifying Entry Gate checks…`
        : reconcileCcd
          ? `Initializing ${previewReleaseId}, reconciling Pipeline 3155, and running Entry Gate checks…`
          : `Initializing ${previewReleaseId} and running Entry Gate checks…`;
      this.els.initReleaseProgress.classList.remove('hidden');
      this.els.newReleaseSubmitBtn.disabled = true;
      this.els.newReleaseSubmitBtn.innerHTML = '<span class="spin-inline" aria-hidden="true">⟳</span> Initializing &amp; Verifying…';
      this.els.newReleaseCancelBtn.disabled = true;
      this.els.newReleaseCloseBtn.disabled = true;
      this.els.initCcdInput.disabled = true;
      if (this.els.initCcdPickerBtn) this.els.initCcdPickerBtn.disabled = true;
      if (this.els.initReconcileCcdCheck) this.els.initReconcileCcdCheck.disabled = true;
      if (this.els.initSourceBranchInput) this.els.initSourceBranchInput.disabled = true;
      if (this.els.initSourceBranchToggleBtn) this.els.initSourceBranchToggleBtn.disabled = true;
      this._closeSourceBranchMenu();
      if (this.els.hotfixTargetSdk) this.els.hotfixTargetSdk.disabled = true;
      if (this.els.hotfixTargetAuth) this.els.hotfixTargetAuth.disabled = true;

      try {
        const res = await this.fetchJson('/api/releases/init', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            release: releaseId,
            ccd,
            release_kind: isHotfix ? 'hotfix' : 'monthly',
            targets,
            source_branch: sourceBranch || undefined,
            broker_version: hasHotfixSdk ? sdkBroker : undefined,
            common_version: hasHotfixSdk ? sdkCommon : undefined,
            msal_version: hasHotfixSdk ? sdkMsal : undefined,
            sdk_run_id: hasHotfixSdk && sdkRunId ? sdkRunId : undefined,
            broker_override: hasHotfixSdk && sdkBrokerOverride ? sdkBrokerOverride : undefined,
            common_override: hasHotfixSdk && sdkCommonOverride ? sdkCommonOverride : undefined,
            msal_override: hasHotfixSdk && sdkMsalOverride ? sdkMsalOverride : undefined,
            timezone: detectedTz,
            reconcile_ccd: reconcileCcd,
          }),
        });
        const newId = res.snapshot?.release_id || res.result?.release_id || releaseId;
        this.initInProgress = false;
        this.closeNewReleaseModal();
        this.onSelectReleaseView?.();
        await this.refreshIndex();
        if (newId) await this.selectRelease(newId);
        const snapAfter = this.snapshot || res.snapshot;
        if (!isHotfix && res.reconcile_ccd && res.reconcile_ccd.ok === false) {
          const recErr = res.reconcile_ccd.error || res.reconcile_ccd.message || 'Pipeline 3155 update failed';
          this.selectedKey = 'gate:ccd_confirmed';
          this.renderBoard();
          this.renderInspector();
          this.openSetCcdModal();
          showToast(`Initialized ${newId}, but Pipeline 3155 reconciliation failed: ${recErr}`, 'error');
        } else if (!isHotfix && snapAfter?.ccd_conflict) {
          this.selectedKey = 'gate:ccd_confirmed';
          this.renderBoard();
          this.renderInspector();
          this.openSetCcdModal();
          showToast(
            `Initialized ${newId} — Pipeline 3155 override (${snapAfter.ccd_conflict}) differs from ${snapAfter.ccd}; please reconcile.`,
            'warning'
          );
        } else if (!isHotfix && res.reconcile_ccd?.ok) {
          showToast(`Initialized release ${newId} and reconciled Pipeline 3155 to ${snapAfter?.ccd || ccd}`);
        } else {
          showToast(`Initialized ${isHotfix ? 'hotfix' : 'release'} ${newId}`);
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
        if (this.els.initSourceBranchInput) this.els.initSourceBranchInput.disabled = false;
        if (this.els.initSourceBranchToggleBtn) this.els.initSourceBranchToggleBtn.disabled = false;
        if (this.els.hotfixTargetSdk) this.els.hotfixTargetSdk.disabled = false;
        if (this.els.hotfixTargetAuth) this.els.hotfixTargetAuth.disabled = false;
        this._syncNewReleaseModalMode();
      }
    });

    // Profile toggle (scoped per release; confirmation when switching to PROD)
    this.els.profileBadgeBtn.addEventListener('click', async () => {
      const isProd = String(this.activeProfile || 'test').toLowerCase() === 'prod';
      const target = isProd ? 'test' : 'prod';
      const relLabel = this.activeReleaseId ? `release ${this.activeReleaseId}` : 'default profile';
      if (target === 'prod') {
        const hasProgress = Number(this.snapshot?.done || 0) > 0;
        const progressWarn = hasProgress
          ? '\n\nNote: Steps already completed in TEST keep any [TEST] artifacts (cloned plans/wiki) unless you rerun those steps.'
          : '';
        const ok = window.confirm(
          `Switch ${relLabel} to PROD?\n\nOnly ${relLabel} will switch (other releases stay isolated). In PROD mode, emails and Teams announcements go to live engineering DLs and channels.${progressWarn}`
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
        this.previewByStepKey.clear();
        if (res.snapshot) {
          this._applySnapshot(res.snapshot, { preserveSelection: true });
        } else {
          this.renderHeader();
        }
        showToast(
          this.activeReleaseId
            ? `Switched ${this.activeReleaseId} profile to ${target.toUpperCase()}`
            : `Switched profile to ${target.toUpperCase()}`
        );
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

    // Drain Ready Steps
    this.els.drainReadyBtn.addEventListener('click', async () => {
      await this.runAction('drain', { deliver: true, trigger: 'interactive' }, 'Completed Python drain pass', {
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
      const promptMsg = isHalted
        ? 'Reason for resuming Release Console automation:'
        : 'NOTE: Halting here pauses Release Console automation ONLY — it does NOT halt Google Play Console.\nFor a live Play Store rollout emergency, halt in Google Play Console first.\n\nReason for halting release:';
      const reason = window.prompt(
        promptMsg,
        isHalted ? 'Resumed by release owner in Release Console' : 'Paused by release owner in Release Console'
      );
      if (reason === null) return;
      const res = await this.runAction(verb, { reason }, isHalted ? 'Release resumed' : 'Release halted');
      if (verb === 'halt' && res?.snapshot?.halt_play_warning) {
        showToast(`🚨 ${res.snapshot.halt_play_warning}`, 'danger', 16000);
      }
    });

    // Sub-tab switcher: Release Board vs Drain Journal & Emails
    this.els.releaseSubTabs?.addEventListener('click', (e) => {
      const btn = e.target.closest('[data-release-subtab]');
      if (btn) {
        this.setSubTab(btn.dataset.releaseSubtab);
        return;
      }
      const aiPill = e.target.closest('#bakeAiRunningPill');
      if (aiPill) {
        const active = this.activeReleaseId
          ? this.activeBakeAiTriageByRelease.get(this.activeReleaseId)
          : null;
        if (active?.step_id) {
          this.selectedRolloutStepId = active.step_id;
        }
        this.setSubTab('rollout_report');
        this.setOutputConsoleOpen(true);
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
                  { note: noteText, preview: false, review_hash: p.review_hash },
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

    // Right Inspector checkbox delegation (Bug Bash participant toggles)
    this.els.inspectorContent.addEventListener('change', (e) => {
      const toggle = e.target.closest('input[data-dist-toggle-upn]');
      if (!toggle || !this.activeReleaseId) return;
      if (this.isReleaseBusy()) {
        e.preventDefault();
        this.renderInspector();
        return;
      }
      const upn = toggle.dataset.distToggleUpn;
      const dState = this.distParticipantsByRelease.get(this.activeReleaseId);
      if (!dState?.ok || !upn) return;
      if (!dState.selectedUpns) dState.selectedUpns = new Set();
      if (toggle.checked) dState.selectedUpns.add(upn);
      else dState.selectedUpns.delete(upn);
      const cacheKey = `${this.activeReleaseId}:bug_bash.distribute_tests`;
      if (this.previewByStepKey.delete(cacheKey)) {
        dState.stalePreviewNotice = true;
      }
      this.renderInspector();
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
          displayLabel: skillBtn.dataset.skillLabel || skillBtn.textContent.trim(),
        });
        return;
      }

      if (sel.kind !== 'step') return;
      const { phase, step } = sel;
      const stepKey = step.key || `${phase.id}.${step.id}`;
      const cacheKey = `${this.activeReleaseId}:${stepKey}`;

      // Retry degraded bake check directly from the Live Bake Health Scorecard (single re-poll, no duplicate drain)
      const bakeRetryBtn = e.target.closest('[data-bake-retry]');
      if (bakeRetryBtn) {
        this.setOutputConsoleOpen(true);
        await this.runAction(
          'retry_step',
          { phase: phase.id, step: step.id, auto_drain: false },
          `Retried bake health check (${stepKey})`,
          { triggerBtn: bakeRetryBtn, busyLabel: `Retrying ${stepKey} signals…` }
        );
        return;
      }

      // Retry / resume step directly from unified Action Required or Interrupted Execution card
      const remedRetryBtn = e.target.closest('[data-remed-retry-step]');
      if (remedRetryBtn) {
        this.setOutputConsoleOpen(true);
        if (step.write_command && !step.execution?.id) {
          await this.runAction(
            'rerun_step',
            {
              phase: phase.id,
              step: step.id,
              reason: 'Retried from Release Console Action Required card',
              auto_drain: true,
            },
            `Retried ${stepKey}`,
            { triggerBtn: remedRetryBtn, busyLabel: `Retrying ${stepKey}…` }
          );
        } else {
          await this.runAction(
            'retry_step',
            { phase: phase.id, step: step.id, auto_drain: true },
            step.execution?.id ? `Resumed ${stepKey}` : `Retried ${stepKey}`,
            { triggerBtn: remedRetryBtn, busyLabel: step.execution?.id ? `Resuming & reconciling ${stepKey}…` : `Retrying ${stepKey}…` }
          );
        }
        return;
      }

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

      // Retry failed ADO stage(s) directly on an existing build, then reopen step for polling
      const retryStageBtn = e.target.closest('[data-retry-ado-stage]');
      if (retryStageBtn) {
        const targetStep = retryStageBtn.dataset.retryAdoStage;
        const prev = await this.fetchJson(`/api/releases/${encodeURIComponent(this.activeReleaseId)}/action`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ method: 'retry_failed_pipeline_stages', step: targetStep, confirm: false }),
        }).catch((err) => ({ ok: false, error: err?.message || String(err) }));
        if (!prev?.ok || !prev?.preview) {
          showToast(prev?.error || 'Could not inspect failed ADO stages to retry', 'danger', 5000);
          return;
        }
        const { label, build_id, stages, review_hash } = prev.preview;
        const stageNames = (stages || []).map((s) => `• ${s.name} (${s.result || 'failed'})`).join('\n');
        const confirmed = window.confirm(
          `Retry failed stage(s) on ${label} #${build_id} in Azure DevOps?\n\n` +
            `Stages to retry:\n${stageNames}\n\n` +
            `This triggers the retry directly in Azure DevOps (no APK rebuild) and sets build_verify.${targetStep} back to Waiting until the retried stage finishes.`
        );
        if (!confirmed) return;
        await this.runAction(
          'retry_failed_pipeline_stages',
          { step: targetStep, confirm: true, review_hash },
          `Retried failed stage(s) on ${label} #${build_id}`,
          { triggerBtn: retryStageBtn, busyLabel: `Retrying failed stage(s) on #${build_id}…` }
        );
        this.selectedKey = `build_verify.${targetStep}`;
        this.renderBoard();
        this.renderInspector();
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
        const { pipeline_def, branch, apk_build_id, apk_build_number, review_hash } = prev.preview;
        const confirmed = window.confirm(
          `Queue Authenticator Post-Build UI Tests (pipeline ${pipeline_def})?\n\n` +
            `Branch: ${branch}\n` +
            `Pinned RC APK: ${apk_build_number} (build #${apk_build_id})\n\n` +
            `This ensures ADO tests your exact RC APK instead of defaulting to the working branch APK.`
        );
        if (!confirmed) return;
        await this.runAction(
          'queue_auth_ui_tests',
          { confirm: true, review_hash },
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

      // Participant Discovery & Checkbox Controls for bug_bash.distribute_tests
      if (e.target.closest('[data-dist-refresh]') && this.activeReleaseId) {
        await this._loadDistributionParticipants(this.activeReleaseId, { refresh: true });
        return;
      }

      if (e.target.closest('[data-dist-select-all]') && this.activeReleaseId) {
        const dState = this.distParticipantsByRelease.get(this.activeReleaseId);
        if (dState?.ok && Array.isArray(dState.candidates)) {
          dState.selectedUpns = new Set(dState.candidates.map((c) => c.upn));
          const hadPrev = this.previewByStepKey.delete(cacheKey);
          dState.stalePreviewNotice = hadPrev;
          this.renderInspector();
        }
        return;
      }

      // Preview Write
      const previewWriteBtn = e.target.closest('[data-step-preview-write]');
      if (previewWriteBtn) {
        const isDist = phase.id === 'bug_bash' && step.id === 'distribute_tests';
        const oofUpns = isDist ? this._currentDistributeOofUpns(this.activeReleaseId) : null;
        const dState = isDist ? this.distParticipantsByRelease.get(this.activeReleaseId) : null;
        if (dState) dState.stalePreviewNotice = false;
        const oof = document.getElementById('writeOofInput')?.value?.trim() || undefined;
        const managerApprovedBy = document.getElementById('writeManagerApprovedInput')?.value?.trim() || undefined;
        const shareUrl = document.getElementById('writeShareUrlInput')?.value?.trim() || undefined;
        this.setOutputConsoleOpen(true);
        const res = await this.runAction(
          'preview_write',
          {
            phase: phase.id,
            step: step.id,
            ...(Array.isArray(oofUpns) ? { oof_upns: oofUpns } : { oof }),
            ...(dState?.oce_upn ? { oce: dState.oce_upn } : {}),
            manager_approved_by: managerApprovedBy,
            ...(shareUrl ? { share_url: shareUrl } : {}),
          },
          isDist ? 'Computed Bug Bash test distribution preview' : 'Exact write preview prepared',
          {
            triggerBtn: previewWriteBtn,
            busyLabel: isDist ? 'Reading live ADO test points & computing split…' : 'Preparing write preview…',
          }
        );
        if (res?.preview) {
          this.previewByStepKey.set(cacheKey, res.preview);
          this.renderInspector();
        }
        return;
      }

      // Execute Write
      const execWriteBtn = e.target.closest('[data-step-execute-write]');
      if (execWriteBtn) {
        const isDist = phase.id === 'bug_bash' && step.id === 'distribute_tests';
        const oofUpns = isDist ? this._currentDistributeOofUpns(this.activeReleaseId) : null;
        const dState = isDist ? this.distParticipantsByRelease.get(this.activeReleaseId) : null;
        const oof = document.getElementById('writeOofInput')?.value?.trim() || undefined;
        const managerApprovedBy = document.getElementById('writeManagerApprovedInput')?.value?.trim() || undefined;
        const shareUrl = document.getElementById('writeShareUrlInput')?.value?.trim() || undefined;
        const reviewHash = execWriteBtn.dataset.reviewHash || undefined;
        const res = await this.runAction(
          'execute_write',
          {
            phase: phase.id,
            step: step.id,
            review_hash: reviewHash,
            ...(Array.isArray(oofUpns) ? { oof_upns: oofUpns } : { oof }),
            ...(dState?.oce_upn ? { oce: dState.oce_upn } : {}),
            manager_approved_by: managerApprovedBy,
            ...(shareUrl ? { share_url: shareUrl } : {}),
          },
          isDist ? 'Approved participant list & distributed Bug Bash tests in ADO!' : `Executed ${stepKey}`,
          {
            triggerBtn: execWriteBtn,
            busyLabel: isDist ? 'Updating Current Testers in ADO Test Plans…' : `Executing ${step.id}…`,
          }
        );
        if (res?.ok) {
          this.previewByStepKey.delete(cacheKey);
          this.renderInspector();
        }
        return;
      }

      // Bind Bug Bash Meeting Chat (auto via MCP or pasted Teams link)
      const bindChatAutoBtn = e.target.closest('[data-bind-chat-auto]');
      if (bindChatAutoBtn) {
        this.setOutputConsoleOpen(true);
        await this.runAction(
          'bind_meeting_chat',
          {},
          'Bound Bug Bash meeting chat via MCP & drained ready steps',
          { triggerBtn: bindChatAutoBtn, busyLabel: 'Resolving meeting chat via WorkIQ & Teams MCP…' }
        );
        return;
      }

      const bindChatLinkBtn = e.target.closest('[data-bind-chat-link]');
      if (bindChatLinkBtn) {
        const chatLink = document.getElementById('manualChatLinkInput')?.value?.trim() || '';
        if (!chatLink) {
          showToast('Paste the Teams meeting chat link first.', 'warn');
          return;
        }
        this.setOutputConsoleOpen(true);
        await this.runAction(
          'bind_meeting_chat',
          { chat_link: chatLink, reason: 'Confirmed Bug Bash meeting chat link in Release Console' },
          'Bound pasted Bug Bash meeting chat link & drained ready steps',
          { triggerBtn: bindChatLinkBtn, busyLabel: 'Validating & binding meeting chat link…' }
        );
        return;
      }

      // Record Human Action Completed
      const recordHumanBtn = e.target.closest('[data-step-record-human]');
      if (recordHumanBtn) {
        const note =
          document.getElementById('humanCompleteNoteInput')?.value?.trim() || 'Completed in Release Console';
        await this.runAction(
          'complete_manually',
          { phase: phase.id, step: step.id, note },
          `Recorded ${stepKey} done`,
          { triggerBtn: recordHumanBtn, busyLabel: 'Recording completion…' }
        );
        return;
      }

      const sendUpdateNowBtn = e.target.closest('[data-step-send-update-now]');
      if (sendUpdateNowBtn) {
        this.setOutputConsoleOpen(true);
        await this.runAction(
          'execute_write',
          { phase: phase.id, step: step.id, params: { force: 'true' }, auto_drain: false },
          'Posted live Bug Bash progress update to Teams chat',
          { triggerBtn: sendUpdateNowBtn, busyLabel: 'Reading live ADO test outcomes & posting update…' }
        );
        return;
      }

      // Universal Mark Completed Manually (Advanced Escape Hatch)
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
    if (this.els.acpDrawerInput && this.els.acpDrawerForm) {
      const resizeTextarea = () => {
        const ta = this.els.acpDrawerInput;
        ta.style.height = 'auto';
        ta.style.height = `${Math.min(132, Math.max(24, ta.scrollHeight))}px`;
      };
      this.els.acpDrawerInput.addEventListener('input', resizeTextarea);
      this.els.acpDrawerInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' && !e.shiftKey) {
          e.preventDefault();
          this.els.acpDrawerForm.requestSubmit();
        }
      });
    }

    if (this.els.acpDrawerForm) {
      this.els.acpDrawerForm.addEventListener('submit', async (e) => {
        e.preventDefault();
        const raw = this.els.acpDrawerInput.value.trim();
        if (!raw || this.skillStreaming) return;
        this.els.acpDrawerInput.value = '';
        this.els.acpDrawerInput.style.height = 'auto';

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

    if (this.els.acpDrawerStopBtn) {
      this.els.acpDrawerStopBtn.addEventListener('click', () => {
        this.stopScopedSkill();
      });
    }

    if (this.els.acpMcpPillBtn && this.els.acpMcpPopover) {
      this.els.acpMcpPillBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        this.mcpPopoverOpen = !this.mcpPopoverOpen;
        this._renderMcpPillAndPopover();
      });

      this.els.acpMcpPopover.addEventListener('click', (e) => {
        e.stopPropagation();
        const modeBtn = e.target.closest('[data-mcp-mode]');
        if (modeBtn) {
          const nextMode = modeBtn.dataset.mcpMode === 'manual' ? 'manual' : 'auto';
          if (nextMode === 'manual' && this.mcpMode === 'auto') {
            this.manualMcps = new Set(this._computeAutoMcpsForSelection());
            localStorage.setItem('releaseConsoleManualMcps', JSON.stringify(Array.from(this.manualMcps)));
          }
          this.mcpMode = nextMode;
          localStorage.setItem('releaseConsoleMcpMode', this.mcpMode);
          this._renderMcpPillAndPopover();
        }
      });

      this.els.acpMcpPopover.addEventListener('change', (e) => {
        const cb = e.target.closest('input[data-mcp-toggle-id]');
        if (!cb) return;
        const id = cb.dataset.mcpToggleId;
        if (this.mcpMode === 'auto') {
          this.manualMcps = new Set(this._computeAutoMcpsForSelection());
          this.mcpMode = 'manual';
          localStorage.setItem('releaseConsoleMcpMode', 'manual');
        }
        if (cb.checked) this.manualMcps.add(id);
        else this.manualMcps.delete(id);
        localStorage.setItem('releaseConsoleManualMcps', JSON.stringify(Array.from(this.manualMcps)));
        this._renderMcpPillAndPopover();
      });

      document.addEventListener('click', () => {
        if (this.mcpPopoverOpen) {
          this.mcpPopoverOpen = false;
          this._renderMcpPillAndPopover();
        }
      });
    }

    if (this.els.assetsUpdatedBtn) {
      this.els.assetsUpdatedBtn.addEventListener('click', () => {
        this._triggerControlledReload();
      });
    }

    window.addEventListener('beforeunload', (e) => {
      if (this.skillStreaming) {
        e.preventDefault();
        e.returnValue = '';
      }
    });

    if (this.els.openAiDrawerBtn) {
      this.els.openAiDrawerBtn.addEventListener('click', () => {
        if (this.aiDrawerOpen) this.closeAiDrawer();
        else {
          this._syncCopilotContextForActiveView();
          this.openAiDrawer({ focusInput: true });
        }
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
          displayLabel: skillBtn.dataset.skillLabel || skillBtn.textContent.trim(),
        });
      });
    }

    if (this.els.acpLog) {
      this.els.acpLog.addEventListener('click', async (e) => {
        const starterBtn = e.target.closest('[data-run-skill]');
        if (starterBtn) {
          await this.runScopedSkill({
            skill: starterBtn.dataset.runSkill,
            phase: starterBtn.dataset.skillPhase,
            step: starterBtn.dataset.skillStep,
            prompt: starterBtn.dataset.skillPrompt,
            displayLabel: starterBtn.dataset.skillLabel || starterBtn.textContent.trim(),
          });
          return;
        }
        const btn = e.target.closest('[data-chat-unblock]');
        if (!btn) return;
        e.preventDefault();
        try {
          const action = JSON.parse(btn.dataset.chatUnblock || 'null');
          const key = btn.dataset.chatUnblockKey || 'chat-unblock';
          const msgIdx = btn.dataset.chatMsgIdx != null ? Number(btn.dataset.chatMsgIdx) : null;
          const actIdx = btn.dataset.chatActIdx != null ? Number(btn.dataset.chatActIdx) : null;
          if (action) this._runUnblockAction(action, { busyKey: key, msgIdx, actIdx });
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
        if (this.skillStreaming) this.stopScopedSkill();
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
        this._setAcpActiveStatus('Idle', { active: false });
        this._persistCopilotThreads();
        this._renderCopilotThread();
      });
    }

    if (this.els.rcReportPane) {
      this.els.rcReportPane.addEventListener('change', (e) => {
        if (e.target && e.target.id === 'rcReportTabSelect') {
          this.selectedRcReportUrl = e.target.value;
          this.renderRcReportTab();
          this._syncCopilotContextForActiveView();
        }
      });
      this.els.rcReportPane.addEventListener('click', async (e) => {
        const askBtn = e.target.closest('#rcReportAskAiBtn');
        if (askBtn && this.activeReleaseId) {
          this.selectedKey = 'build_verify.rc_report_gate';
          this._syncCopilotContextForActiveView();
          this.openAiDrawer({ focusInput: true });
          return;
        }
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

    if (this.els.rolloutReportPane) {
      this.els.rolloutReportPane.addEventListener('change', (e) => {
        if (e.target && e.target.id === 'rolloutReportTabSelect') {
          this.selectedRolloutStepId = e.target.value;
          this.renderRolloutReportTab();
          this._syncCopilotContextForActiveView();
        }
      });
      this.els.rolloutReportPane.addEventListener('click', async (e) => {
        const askBtn = e.target.closest('#rolloutReportAskAiBtn');
        if (askBtn && this.activeReleaseId) {
          const stepId = askBtn.dataset.bakeStep || this.selectedRolloutStepId || '';
          if (stepId) {
            this.selectedRolloutStepId = stepId;
            this.selectedKey = `monitor.${stepId}`;
          }
          this._syncCopilotContextForActiveView();
          this.openAiDrawer({ focusInput: true });
          return;
        }
        const refreshBtn = e.target.closest('#rolloutReportRefreshBtn');
        if (refreshBtn && this.activeReleaseId && !this.actionBusy) {
          this.setOutputConsoleOpen(true);
          await this.runAction(
            'drain',
            { deliver: true, trigger: 'interactive' },
            'Refreshed rollout health signals',
            { triggerBtn: refreshBtn, busyLabel: 'Refreshing rollout signals…' }
          );
          this.renderRolloutReportTab();
          return;
        }
        const aiBtn = e.target.closest('#rolloutReportRunAiBtn');
        if (aiBtn && this.activeReleaseId) {
          const existing = this.activeBakeAiTriageByRelease.get(this.activeReleaseId);
          if (existing) {
            showToast(
              `Tier 2 AI Rollout Deep-Dive is already running for monitor.${existing.step_id}`,
              'info'
            );
            this._renderBakeAiRunningIndicator();
            return;
          }
          const stepId = aiBtn.dataset.bakeStep || this.selectedRolloutStepId || '';
          const rid = this.activeReleaseId;
          this.setOutputConsoleOpen(true);
          this._syncBakeAiTriageState(rid, {
            step_id: stepId || 'bake_beta',
            trigger: 'manual',
            startedAt: new Date().toISOString(),
          });
          try {
            const res = await this.fetchJson(
              `/api/releases/${encodeURIComponent(rid)}/triage-bake-report`,
              { method: 'POST', body: JSON.stringify({ step: stepId }) }
            );
            if (res?.snapshot && rid === this.activeReleaseId) {
              this._applySnapshot(res.snapshot, { preserveSelection: true });
            }
            showToast('Tier 2 AI Rollout Deep-Dive updated the Rollout Health Report');
          } catch (err) {
            if (err?.status === 409) {
              showToast(err?.message || 'Tier 2 AI Rollout Deep-Dive is already running', 'info');
            } else {
              showToast(`AI Rollout Deep-Dive failed: ${err?.message || err}`, 'error');
              this._syncBakeAiTriageState(rid, null);
            }
          } finally {
            this._renderBakeAiRunningIndicator();
            this.renderRolloutReportTab();
          }
          return;
        }
        const jumpBtn = e.target.closest('[data-rollout-jump-step]');
        if (jumpBtn && this.snapshot) {
          const key = jumpBtn.dataset.rolloutJumpStep;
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

    if (this.els.inspectorContent) {
      this.els.inspectorContent.addEventListener('click', (e) => {
        const openBakeBtn = e.target.closest('[data-open-rollout-report]');
        if (openBakeBtn) {
          this.selectedRolloutStepId = openBakeBtn.dataset.openRolloutReport || '';
          this.setSubTab('rollout_report');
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
