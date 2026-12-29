# Release Agent — Architecture & Cross-Session Sync Brief

> **Purpose:** Single source of truth reflecting all changes landed across parallel development forks on `pedroro/scout2`. Read this file first in any existing or newly forked chat session to align your mental model with the current codebase on disk.

---

## 1. Current Project Status & Live Integrations

- **Production-Ready v2 Engine + Co-located Release Console PWA (`9 phases P0–P8`, `64 steps`, `100%` SOP coverage across `config/knowledge.yaml` + co-located step-module `KNOWLEDGE`, zero Scout dependencies):**
  - Phases `0`–`7` (`preflight`, `ccd`, `build_verify`, `bug_bash`, `finalize`, `rollout_start`, `monitor`, `partner`) have provider-backed automation, owner-approved checked writes, co-located 2-part Task Guides, and `rerun` / `skip` / `complete-manually` controls. Phase `7` (`partner`) automates `ngms` (`auto_step`), `teams_dev` (`auto_notify`), `final_notice` (`auto_notify`), and `china` (`approval_write` + local APK staging via `tools/china_drop.py`), with `samsung` and `approvals` as co-located `human_attest` steps (`review_times` retired). Phase `8` (`cleanup`) tears down local Windows scheduled tasks (`setup/uninstall-autostart.ps1`).
  - **Local-First Release Console PWA (`release-agent/console/`, `start-console.cmd`, `:4317`):** Zero-npm-dependency Node 22 server + IndexedDB PWA connected to a warm Python `console-rpc --stdio` worker (`orchestrator/commands/console_rpc.py` + `orchestrator/board_view.py`), organized into **5 purpose-built tabs** (Board, RC Report, Rollout Report, Communications, Activity Log — capability-gated per release kind) with a context-aware top header:
    1. **`📋 Release Board`:** Dynamic `top_cards: list[dict]` telemetry/pipeline/version/rollout strip (8 cards for Monthly, 6 for Authenticator Hotfix, 4 for SDK Hotfix, 8 for combined SDK+Auth Hotfix), Octagonal `⬡ Entry Gate`, sticky quick-jump phase bar (`⬡ Gate`, `P0–PN`), full-height Step Inspector (human-first Task Guide + inline `monitor.bake_*` health scorecard + Completion Details with clickable `Depends On` chips + plain-language `Readiness Actions` / `Step Actions`), header **`📅 Change CCD`** (monthly only) & inline `ccd_confirmed` **`📅 Reconcile / Set CCD (Pipeline 3155)`** modal, **Initialize Android Release / Hotfix** modal (segmented Monthly vs. Hotfix toggle, target checkboxes for SDK and Authenticator, SDK base-version selector with automatic Common cascade callout + `isLatestRelease` + optional `#3033` run attach/overrides, live branch preview + source branch datalist, auto-detected owner & timezone, loading spinner), and a full-height slide-over **`✨ AI Assistance`** drawer (multi-turn per-release IndexedDB sessions, model picker, automatic full release-run context injection, `/release-orchestrator` on Entry Gate + all 8 core repo skills).
    2. **`📄 RC Report`:** In-app viewer for self-contained HTML RC verification reports (`steps/build_verify/rc_report_generate.py`, hidden when `capabilities.has_rc_report` is false).
    3. **`📊 Rollout Report`:** Live per-drain self-contained HTML Rollout Health Report (`steps/monitor/_bake_report.py`, persisted under `~/android-release-reports/`, hidden when `capabilities.has_rollout_report` is false) with ring switcher (`Beta`, `5%`, `25%`, `50%`, `100%`), version/baseline header, Play vitals & `errorIssues` tables, 30-day 13-MV Authenticator scorecard, 14-day Host/Fleet Broker MVs & error movers, IcM/Aria list, and **🔬 CODE ATTRIBUTION** cards populated automatically (daily + on new anomaly) or on demand via **`✨ Run AI Deep-Dive`** (`POST /api/releases/:id/triage-bake-report`).
    4. **`📣 Communications`:** Phase-aware on-demand **Send Partner Update & Owner Note** composer (`save_partner_note` / `send_partner_update` RPCs — automatically selects SDK `status_email.py` for Monthly Phases 0–4 vs. Authenticator `auth_rollout_email.py` for Monthly Phases 5–8, all hotfix runs, and post-P4 `[HALTED]` runs; hotfix automatic partner notifications remain inactive until `rollout_start` / P3; preview-before-send in `PROD`), Partner Progress & Owner Alert forecasts projected from `state.notification_deliveries` via declarative prefix classification (`delivery.classify_audience`), Audience-filtered Sent Messages (`Partner`, `Owner`, `Team`, `Calendar`) with `CC:` display, and Upcoming Workflow Notifications (`_COMM_STEP_SPECS` in `board_view.py`).
    5. **`📜 Activity Log`:** 2-Hour Auto-Drain schedule & today's slots, `drain-runs.jsonl` history (with automatic Copilot/Agency **AI Root-Cause Triage** in `release-bridge.mjs` via `drain(auto_finalize=false)` → `diagnose_step` → `acp-bridge.mjs` read-only synthesis → `record_diagnosis` → `finalize_drain`; AI failures explicitly record `source: "ai_unavailable"` with the error reason rather than silently substituting a deterministic brief), and Completed Steps Ledger (`Release Console (automated)` vs `Release Owner`).
- **Modular Block Assembly for Regular & Hotfix Releases (`SCHEMA_VERSION = 6`, `orchestrator/workflow_composer.py`):**
  - Releases are parameterized at `init` by `release_kind` (`"monthly"` | `"hotfix"`) and `targets` (non-empty canonically ordered subset of `["sdk", "authenticator"]`; defaults to `["sdk", "authenticator"]` for `"monthly"` and `["authenticator"]` for `"hotfix"`), plus `hotfix: {source_branch, branch_date}` for hotfixes (which strictly require an existing `release/*` branch and reject mainline `working`).
  - **Regular Releases (`release_kind="monthly"`):**
    - **Combined (`targets=["sdk", "authenticator"]` — default):** Full 12-item Entry Gate, 8 top cards, and 9 phases (`P0 preflight` → `P8 cleanup`, 64 steps), Release ID `<YYYY-MM-DD>` (or `<YYYY-MM>`).
    - **SDK-Only Regular Release (`targets=["sdk"]`):** 9-item Entry Gate (`#3155`, `#2828`, `#2519`; omits Auth/Play Console checks), 5 top cards, Release ID `<YYYY-MM-DD>-sdk`, and 6 phases (`P0 preflight` → `P1 ccd` → `P2 build_verify` [MRWP ECS/Local only] → `P3 bug_bash` [Broker/Native Auth only] → `P4 finalize` [6 SDK PRs + OneAuth PR, no Authenticator PRs] → `P5 cleanup`).
    - **Authenticator-Only Regular Release (`targets=["authenticator"]`):** 11-item Entry Gate (`#475778`, `#444678`, `#355246`, `#397224`, `#405133`; omits `ccd_confirmed`, never touches SDK Pipeline `3155`/`2828`), 7 top cards, Release ID `<YYYY-MM-DD>-auth`, and 9 phases (`P0 preflight` → `P1 ccd` [with OneLoc `#405133`] → `P2 build_verify` [`cut_branches` cuts `working-release/*` from `working`, deferring `release/*` until freeze; `trigger_rc_build` queues `#475778`] → `P3 bug_bash` [Authenticator-only] → `P4 finalize` [`cut_ri_branch` cuts `release/*` directly + `release-integration/*` only when RC cherry-picks diverged from `working`] → `P5 rollout_start` → `P6 monitor` → `P7 partner` → `P8 cleanup`).
  - **Authenticator Hotfix (`hotfix` + `targets=["authenticator"]`):** 9-item Entry Gate (`build_access` on `msazure/One` `#475778`, `#444678`, `#355246`, `#397224`; omits `ccd_confirmed`, `oncall_now`, `oncall_window`; never touches SDK Pipeline `3155`) + 7 phases (`P0 hotfix_prep` → `P1 build_verify` → `P2 finalize` → `P3 rollout_start` → `P4 monitor` → `P5 partner` → `P6 cleanup`). `hotfix_prep.cut_branches` and `finalize.cut_ri_branch` cut `release/*`, `working-release/*`, and `release-integration/*` directly from an existing `release/*` branch via ADO Git Refs CAS (`oldObjectId = "0"*40`) in `<1s` with strict pre-existing branch collision blocking; `hotfix_prep.trigger_rc_build` (`trigger-auth-rc-build`) verifies `working-release/*` is ahead of `release/*` and queues `475778` (`buildType=ReleaseCandidate`, `Default` pinned GA SDKs), auto-triggering `444678` Firebase UI tests.
  - **SDK Hotfix (`hotfix` + `targets=["sdk"]` or `["sdk", "authenticator"]`):** Full end-to-end orchestration of `IdentityDivision/Engineering` `#3033` (`AuthClientAndroidPipelines/production/hot-fix/hot-fix.yml`) across 3 phases: `sdk_hotfix_prep` (`trigger_pipeline` via `trigger-sdk-hotfix`, `branch_setup`, `commit_changes`) → `sdk_hotfix_rc` (`approve_rc_testing` Gate 1, `mrwp_ecs` & `mrwp_local` tracking `HF<N>-ECS`/`HF<N>-Local` on `#2519`, `rc_gate`) → `sdk_hotfix_publish` (`approve_publish` Gate 2, `publish_and_branches` Stages 5–9, `release_prs` via `create-sdk-hotfix-prs`, `release_prs_merged` requiring ALL Freeze + Integration PRs merged, `approve_release_notes` Gate 3, `verify_publication` Stage 10 + Maven Central scoped to patched Maven libs). When both `sdk` and `authenticator` are selected, Authenticator `hotfix_prep` unlocks after `sdk_hotfix_publish.verify_publication` and includes `hotfix_prep.update_sdk_versions` (`update-auth-sdk-versions`) to atomically bump only the patched `broker_*Version` entries in `PhoneFactor/gradle.properties` on `working-release/*` before `commit_changes` / `trigger_rc_build`. No OneAuth PR is created for SDK hotfixes.
  - **Live Watchers & Locked-PC Auto-Start (`setup/verify-env.ps1`, `setup/install-autostart.ps1`, `setup/wake-drain.ps1`, `setup/keep-awake-ac.ps1`, `setup/uninstall-autostart.ps1`):** `release-bridge.mjs` watches `.release-runs/`, `config/`, `steps/`, `orchestrator/`, and `console/public/` over SSE for live UI updates. One-time setup registers `AndroidReleaseConsole-AutoStart` (At Logon) and `AndroidReleaseConsole-WakeDrain` (`07:00–19:00/2h` -> `POST /api/releases/scheduler/tick`). While Auto-Drain is enabled on Windows, `release-bridge.mjs` runs `setup/keep-awake-ac.ps1` (`SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` on AC power only; released on battery/pause) so Modern Standby (`S0`) does not suspend the scheduler while the screen is locked.
  - **Hermetic Native Packaging & CI:** Pinned in `release-agent/.python-version` (`3.12`), `requirements.lock` / `requirements-dev.lock`, `setup/verify-env.ps1`, and `release-agent/pyproject.toml`, gated in CI via `.github/workflows/release-agent-ci.yml` (both `pytest --validation-suite=full` and `node --test`).
- **Google Play Console Read-Only API is LIVE (`OSGS #65536890` Completed):**
  - `tools/play_console.py` signs short-lived Google OAuth2 JWTs remotely inside Azure Key Vault (`mobilebuildvault` / `GooglePlay-ReleaseMonitor-ReadOnly-SA`, non-secret coordinates in `config/coordinates.yaml` → `monitoring.play_console_kv`) via `az login` with **zero private keys on disk**. **Requires MSFT VPN / corporate network** (`mobilebuildvault` is network-restricted and returns `HTTP 401` when off-VPN).
  - Verified live `200 OK` against `androidpublisher/v3` (`tracks/{alpha,beta,production}/releases`, best-effort `reviews`) and `playdeveloperreporting/v1beta1` (`anrRateMetricSet`, `crashRateMetricSet`, `slowStartRateMetricSet`, `slowRenderingRateMetricSet`, `errorIssues:search`).
  - **Cross-track baseline & true historical `NEW` detection:** Beta vitals fall back to the `production` track for baseline comparison (overridable via `rerun --param baseline_version=...`). Because Google scopes `errorIssues:search` `firstAppVersion` to the requested `versionCode` filter, `fetch_error_issues` cross-references an unfiltered historical `errorIssues:search` query (plus baseline version codes) so perennial issues are never falsely tagged `NEW`.
  - **Freshness boundary invariant:** Google Play Developer Reporting evaluates `DAILY` `timelineSpec.endTime` in `America/Los_Angeles` (`freshnessInfo.latestEndTime`); `fetch_vitals_rates` defaults to Pacific date and auto-clamps to Google's reported freshness date on `HTTP 400` lag.
- **Host-Agnostic Entry Gate (`config/readiness.yaml` — `8 [auto]` + `4 [attest]` = `12` mandatory items):**
  - **8 Python `[auto]` verifiers (`verify`):** `build_access` (`az`), `ccd_confirmed` (reconciles release CCD vs pipeline `3155` override and temporal viability), `mcp_servers` (`agency.exe --version`, zero `~/.scout` file dependency), `m365_access` (`agency mcp workiq`), `teams_notify` (`agency mcp teams` `GetUserPresence`, `opt_out: true` email-only fallback), `adx_access` (`agency mcp kusto`), `oncall_now` (`agency mcp icm` team `78848`), and `play_console_api` (Key Vault RS256 sign + live Play Publisher & Vitals check).
  - **4 human `[attest]` items:** `play_console_access` (browser dashboard sign-in for Policy status, What's New, and manual halts), `oncall_window` (`CCD-7` → `CCD+14`), `saw_ame`, and `yubikey`.

---

## 2. Retired Concepts (Do NOT Reintroduce)

The following legacy mechanisms were **permanently removed** in clean-slate refactors:
- **No `mocks.local.yaml` or `sim.py`:** Replaced completely by profile-based target routing in `config/environment.yaml` (`test` vs `prod` profiles).
- **No SharePoint RC report uploads (`publish-rc-report` / `sharepoint.rc_reports`) or Scout-bot relay detours (`awaiting_scout_bot` / `scout_bot_cta` / `m_relay_status`):** Purged completely; `build_verify.rc_report_generate` persists self-contained HTML RC reports to `~/android-release-reports/<release_id>-rc<N>-verification-report.html` (surfaced via `snapshot.rc_reports` and the in-app `#rcReportModal` viewer with RC switcher, Print/PDF, and Gate jump), while `build_verify.rc_report_notify` emails the owner directly in Python via Copilot Agency MCP. `build_verify.rc_report_gate` depends on `rc_report_generate` so an email outage never blocks the RC quality gate.
- **No workflow revision lock (`revision.py` / `workflow-adopt`):** Editing step modules or `phases.yaml` no longer freezes active runs behind hash-adoption ceremonies.
- **No `execution_mode` split (`interactive` vs `unattended` / `set-mode`):** Unified into a single state-driven hybrid model serialized via `<runs-root>/<release>/.state.lock` and pre-IO claims (`delivery.claim` / `write_review.authorize`).
- **No `morning-step-drain`, `push-reminders`, or dedicated CCD crons:** Consolidated into a single release-wide automation (`release-drainer`, running `07:00-19:00/2h` via `drain --deliver`).
- **All external M365, Kusto, and IcM operations run via Copilot Agency directly from Python (`orchestrator/agency_mcp.py`):** Outbound notifications (`mail`, `teams`, `calendar`), M365 Graph reads (`workiq`), ADX telemetry queries (`kusto` — Entry Gate `adx_access`, Phase 2 `telemetry_verify`, Phase 6 `rollout_signals`), and IcM lookups (`icm` — Entry Gate `oncall_now`, Phase 3 `distribute-tests --auto-roster/--auto-oce`, Phase 6 `rollout_signals`) all talk directly to `agency.exe mcp <server>` over persistent stdio JSON-RPC pipes without Scout LLM tool popups.
- **All Scout dependencies retired completely:** `KIND = "scout"`, `scout_pending`, `record_scout_step`, `m_send_teams_message` / `scout_bot`, `~/.scout` config/wrappers, `setup/bootstrap.ps1`, and per-turn chat Markdown status tables are permanently retired. Step modules use `KIND = "external"`, owner alerts deliver via Email (`agency.exe mcp mail`) + Console Web Notifications, and Agency Teams MCP is used strictly for workflow team/channel posts (redirected to `SendMessageToSelf` in `test` profile).
- **No `node-runner.exe` wrapper or `workiq.cmd` CLI reads:** `orchestrator/structured_fetch.py` uses a persistent `agency.exe mcp workiq` (`AgencyMcpSession`) stdio pipe exclusively.
- **No `hotfix` or `close` phases:** Removed from `config/phases.yaml`; the release concludes cleanly after Phase 6 (`monitor`) and Phase 7 (`partner`).
- **No `reopen`, `rc-retriggered`, or `activate` CLI commands:** Unified onto a single owner/agent CLI command (`rerun --release <id> --phase <p> --step <s> --reason "..." [--param k=v]`), which invalidates declared downstream consumers and evicts stale cached `pipeline_runs`, `versions`, and `broker_test_plan` evidence automatically.

---

## 3. System Architecture & Layer Boundaries

```mermaid
flowchart TB
    subgraph UI["Release Console PWA (release-agent/console/, :4317)"]
        PWA["public/ (index.html, releases.js, app.js, styles.css, db.js)<br/>4 Tabs: Board · Rollout Report · Communications · Activity Log"]
        NODE["src/server.mjs (Node 22, zero npm deps)<br/>HTTP/SSE API · /triage-bake-report · 07:00–19:00/2h Scheduler · fs.watch"]
        BRIDGE["src/release-bridge.mjs & src/acp-bridge.mjs<br/>Warm stdio JSON-RPC pipe + Tier 2 Bake AI Code Attribution + ACP /skills"]
        PWA <--> NODE
        NODE <--> BRIDGE
    end

    subgraph CMD["CLI & RPC Entrypoints (orchestrator/cli.py + orchestrator/commands/)"]
        RPC["console_rpc.py (console-rpc --stdio)"]
        CLICMD["CLI subcommands (command_catalog.py)<br/>(drain, status, rerun, approve, send-china-store-email, set-ccd, ...)"]
    end

    subgraph CORE["Deterministic Engine (orchestrator/)"]
        ENGINE["engine.py (Orchestrator) · workflow.py · handlers.py<br/>CSafeLoader + SHA-256/stat workflow & handler caches"]
        PROJ["projection.py (StateProjection, zero-deepcopy step_complete)<br/>transitions.py · authority.py · effects.py · invariants.py"]
        GATE["readiness.py (ReadinessGate) · ccd_check.py · m365_capabilities.py"]
        BOARD["board_view.py (build_board_snapshot)<br/>Pure read-only UI projection + _COMM_STEP_SPECS + bake_reports"]
        KNOW["knowledge.py (get_knowledge) · environment.py · schedule.py"]
        SAFE["write_review.py · delivery.py · locking.py · state.py<br/>drain.py · diagnosis.py · status_email.py · auth_rollout_email.py · agency_mcp.py"]
    end

    subgraph DOMAIN["Step Modules & Verifiers"]
        STEPS["steps/&lt;phase&gt;/&lt;step&gt;.py (64 steps across P0–P8)<br/>monitor/_ring_bake.py + _bake_report.py · steps/partner/*"]
        PHASES["phases/readiness_verifiers.py<br/>8 Python [auto] Entry Gate verifiers"]
    end

    subgraph TOOLS["Pure Provider & Domain Tools (tools/ & tools/pipelines/)"]
        TMOD["pipelines/* · play_console.py · rollout_signals.py · china_drop.py<br/>distribution.py · git_review.py · oneauth.py · prs.py · testplans.py · coordinates.py"]
    end

    subgraph DATA["Config & Persisted State"]
        CFG["config/ (11 YAML files)<br/>phases · readiness · knowledge · coordinates · environment<br/>notifications · distribution · automations · schedule · announcement_cc · requirements"]
        STATE[".release-runs/&lt;release&gt;/<br/>release-state.json · .state.lock · drain-runs.jsonl · _automations.json"]
    end

    subgraph EXT["External Providers"]
        PROVIDERS["az CLI (ADO REST + Key Vault RS256) · gh CLI · git<br/>agency.exe mcp (mail, teams, workiq, kusto, icm) · Google Play API"]
    end

    BRIDGE <--> RPC
    RPC --> BOARD
    RPC --> ENGINE
    CLICMD --> ENGINE
    ENGINE --> PROJ
    ENGINE --> GATE
    ENGINE --> SAFE
    BOARD --> KNOW
    BOARD --> ENGINE
    ENGINE --> STEPS
    GATE --> PHASES
    STEPS --> TMOD
    PHASES --> TMOD
    ENGINE --> CFG
    KNOW --> CFG
    TMOD --> CFG
    SAFE <--> STATE
    SAFE --> PROVIDERS
    TMOD --> PROVIDERS
```

### Strict Layer Import Rules (Enforced by `tests/test_architecture.py`)
- **`tools/`** is the bottom layer: **never** imports `steps` or `orchestrator`.
- **`orchestrator/`** (core): **never** imports `orchestrator.commands` or `steps.<submodule>` directly (resolves step modules dynamically via `steps.get_step` / `HandlerResolver`).
- **`orchestrator/board_view.py`**: pure read-only projection over `Orchestrator`, `ReadinessGate`, `evidence_store`, and `knowledge` — never mutates state or calls provider writes.
- **Zero circular dependencies** across `orchestrator`, `orchestrator.commands`, `steps`, `phases`, and `tools`.

---

## 4. Reusable APIs, Existing Data & Console Contracts (Do NOT Reinvent)

Before writing new helpers or loaders, reuse these existing canonical entrypoints:

| Need | Canonical API / Source | Important Notes / Gotchas |
|---|---|---|
| **Step & Readiness Runbooks / Instructions / FAQs** | `orchestrator.knowledge.get_knowledge(phase_id, step_id)` + `config/knowledge.yaml` | Covers **all 12 `readiness.<id>` items** and **all 64 `<phase>.<step>` steps** (YAML base + co-located step-module `KNOWLEDGE` overlay; `monitor.*` and `partner.*` guides live on their Python modules). **There is NO `load_knowledge()` function** — always call `get_knowledge(phase_id, step_id)`. |
| **CCD Validation & Pipeline 3155 Reconciliation** | `orchestrator.ccd_check.evaluate_ccd(state)` + `cmd_set_ccd` / `set_ccd` RPC | Shared by `check-ccd` CLI and `verify_ccd_confirmed`. `set-ccd --confirm` updates pipeline `3155`, clears `ccd_conflict`, re-binds `m365_access`, and marks `ccd_confirmed` as `pass`. `init` accepts `YYYY-MM-DD` (CCD as Release ID) as well as `YYYY-MM`. |
| **Console Board Snapshot** | `orchestrator.board_view.build_board_snapshot(orch, runs_root=..., config_path=...)` | Hydrates unified `top_cards: list[dict]` (driven by `workflow_composer.ReleaseScope`), `release_kind`, `targets`, `hotfix`, `capabilities` (`has_rc_report`, `has_rollout_report`, `can_change_ccd`, `uses_pipeline_3155`), `entry_gate` (`auto_done/total`, `attest_done/total`, `verified_at`, `required_tools`, `window`, merged `links`, `knowledge`; maps `fail`/`blocked`/`declined`/`unable`/`needs_input` → `blocked`), and all `phases[].steps[]` (`knowledge`, `diagnosis`, `remediation`, `parameter_fields`, `recommended_skills`). Full button matrix in `docs/console-step-actions.md`. |
| **Static Coordinates (ADO orgs, defs, Teams chats, Key Vault)** | `tools.coordinates.coords` + `config/coordinates.yaml` | Single source for pipeline IDs (`3155`, `2828`, `2519`, `475778`, `444678`, `397224`, `405133`), Teams chats, and `monitoring.play_console_kv`. See `docs/pipeline-interconnection.md` for the full SDK-libs ↔ Authenticator pipeline flow diagram and handshake contracts. |
| **Distribution / Roster Config** | `tools.distribution.load_config()` + `config/distribution.yaml` | Cached by `(abs_path, mtime_ns, size)` with `yaml.CSafeLoader`. Do not open `distribution.yaml` manually. |
| **Environment Profile Routing (`test` vs `prod`)** | `orchestrator.environment` + `config/environment.yaml` | Controls recipients, `[TEST] ` prefixes, Teams `"self"` redirect, and `step_defaults` (always `{}` in `prod`). |
| **Copilot Agency MCP Calls** | `orchestrator.agency_mcp.AgencyMcpSession` | Persistent stdio JSON-RPC pipe to `agency.exe mcp <mail\|teams\|workiq\|kusto\|icm>`. |
| **Checked Writes & Delivery Claims** | `orchestrator.write_review` & `orchestrator.delivery` | Pre-IO hash-bound preview/execute (`review_hash`), `.state.lock` fencing, and idempotent notification receipts. |
| **Hot-Path Engine Performance** | `orchestrator/engine.py`, `orchestrator/handlers.py`, `orchestrator/projection.py` | `engine.py` caches compiled `(normalized_tpl, workflow)` by `(sha256, id(resolver))` using `yaml.CSafeLoader`; `handlers.py` caches `StepHandler` per step keyed by module callable IDs + `CONFIG["fire_at_local"]` (monkeypatch-safe); `projection.py` reads raw step `status` directly in `step_complete()` without `deepcopy()`. |
| **Release Console UX Invariants** | `console/public/releases.js`, `console/public/app.js` & `console/public/styles.css` | (1) **Never add a bulk "Attest All" button** — each manual readiness attestation must be confirmed individually. (2) Use plain user-facing headers (**`Readiness Actions`**, **`Step Actions`**, **`✨ AI Assistance`** — no internal jargon like `0 LLM Tokens` or `Warm ACP`). (3) Surface **📖 Task Guide & Instructions** upfront above Actions for both readiness checks and workflow steps. (4) **Offline banner accuracy:** `fetchJson` attaches `err.status` and `_isConnectionError()` only shows `#releasesOfflineBanner` on true network / `502` / `503` failures (never on busy/timed-out Python RPCs), focus refreshes skip when busy/in-flight, and successful fetches/SSE events clear the banner. (5) After editing Python `board_view.py` / `console_rpc.py`, restart the warm worker (`POST /api/bridge/restart` or `start-console.cmd`); `console/public/` edits auto-reload via SSE `assets_updated`. |

---

## 5. Core Engine & Configuration Contracts

### Single-Source Step Modules (`steps/<phase>/<step>.py`)
- `config/phases.yaml` defines **only** workflow topology (`id`, `depends_on`, phase `available` anchors, and inline `name`/`kind` for pure YAML `human_action`/`approval_gate` steps).
- Every Python-backed step module co-locates its own `ID`, `NAME`, `KIND`, `REQUIRED_TOOLS`, `AVAILABLE`, `EFFECT_MODE`, `WRITE_COMMAND`, and `KNOWLEDGE`. `KIND` uses three explicit kinship prefixes (`auto_*`, `human_*`, `approval_*`) so any agent or engineer immediately knows the execution contract:
  - **`auto_*` (runs automatically in `drain`, zero human wait):** `"auto_step"` (in-process Python), `"auto_write"` (`AUTO_WRITE_COMMANDS`), `"auto_notify"` (outbound email/Teams/calendar notifications — implies `notification=True` with no separate boolean).
  - **`human_*` (human performs or attests):** `"human_action"`, `"human_attest"`.
  - **`approval_*` (pauses for explicit owner sign-off):** `"approval_write"` (`CHECKED_WRITE_COMMANDS`), `"approval_gate"`.
  There are no `REQUIRES_APPROVAL`, `REQUIRES_OWNER_APPROVAL`, or `NOTIFICATION` booleans on step modules.

### Environment Profiles (`config/environment.yaml` + `orchestrator/environment.py`)
- Controls all outbound recipients, Teams targets, artifact naming prefixes, and optional local `step_defaults`:
  - **`active_profile: test` (safe default):** Prefixes subjects/plans/suites/wiki pages with `[TEST] `, redirects emails to `@owner`, routes Teams messages to `"self"` (`48:notes`), and disables `@`-mentions (`announcement_cc_mode: "off"`). Tracked `step_defaults` is `{}` so test runs always perform live build discovery and use dynamic release/CCD `[TEST] ` plan & suite names (never stale/cached builds).
  - **`active_profile: prod`:** Targets live distribution lists (`authsdkrelease@microsoft.com`, `androididentity@microsoft.com`), production Teams chats/channels, and real `@`-mentions, and strictly ignores any `step_defaults` even if `config/environment.local.yaml` exists.
- One-off build pins (`run_id` / `build_id` / `test_build_id`) or custom plan/suite names (`name`) can be passed cleanly at runtime via `rerun --param key=value` across Phase 2/3/5 (`checker_fired`, `orchestrator_health`, `mrwp_ecs`, `mrwp_local`, `auth_ecs`, `auth_ecs_ui`, `clone_plans_broker`, `clone_plans_auth`, `identify_auth_build`).
- Inspect or switch via CLI:
  - `python -m orchestrator.cli environment [--release <id>] [--json]`
  - `python -m orchestrator.cli set-profile --profile test|prod`
- Precedence: `RELEASE_AGENT_PROFILE` env var → optional gitignored `config/environment.local.yaml` → `config/environment.yaml`.

### Unified Release Drainer, Bake Monitoring & AI Triage (`orchestrator/drain.py`, `orchestrator/diagnosis.py`, `steps/monitor/`)
- **`drain` / `drain-log` / `ack-hold`:** Runs every 2 hours (`07:00-19:00/2h` via `release-drainer` in `config/automations.yaml`) or on demand, executing ready steps, reconciling in-flight pipelines, logging structured records to `drain-runs.jsonl`, and sending paced email CTAs + Console Web Notifications when human attention is needed.
- **Unified Phase 6 Rollout Monitoring (`steps/monitor/_ring_bake.py` & `_bake_report.py`):** Every drain refreshes all signals in parallel (Play Console track review/vitals/historically cross-referenced `errorIssues`/reviews, 30-day 13-MV Authenticator scorecard, 14-day Host-Scoped & Fleet Broker MVs/latency/error movers, IcM/Aria 78848, optional App Center), persists a per-ring HTML Rollout Health Report + JSONL history under `~/android-release-reports/`, keeps `bake_*` `in_flight` on anomalies or degraded signals (refusing Day-2 auto-complete), and delivers **owner-only** anomaly / degraded-VPN alerts directly inside the unified `[🔵 Action Needed]` owner CTA thread (`evaluate_risk_and_cta`, firing immediately whenever a new anomaly signature appears even `<24h` after the previous owner email; partner HOLD emails stay manual).
- **Tier 2 Bake AI Code Attribution (`console/src/release-bridge.mjs` → `diagnosis.record_bake_ai_triage`):** Runs automatically once per business day + immediately on new anomalies (`_pending_bake_ai_targets`) and on demand via `POST /api/releases/:id/triage-bake-report` (`bakeAiTimeoutMs = 0`, `server.requestTimeout = 0`). Applies `/release-monitoring-report` P1–P10 Kusto drills + `find-suspect-prs.ps1` / `git log` over `authenticator/`, `broker/`, and `common/` to render structured **🔬 CODE ATTRIBUTION** cards (`ORIGINATOR`, `MECHANISM`, `RELEASE RANGE`, confidence-badged `LIKELY PRS`, `NEXT STEP`).
- **`diagnose` / `record-diagnosis` / `retrigger-rc`:** Extracts deterministic ADO timeline/log + child-build failure evidence, classifies `transient_infra` vs `deterministic_blocker`, synthesizes cross-leg **RC-parity-safe** recovery guidance (resolve deterministic sibling blockers first; never queue standalone single-leg MRWP runs that cause RC-number disparity), and supports 1-command checked `retrigger-rc --release <id> [--confirm]` (`PATCH .../stages/TriggerRC` with `forceRetryAllJobs=true` so both `RC<N+1>-ECS` and `RC<N+1>-Local` advance in lockstep).

### Unified Communications Architecture (`status_email.py`, `auth_rollout_email.py`, `delivery.py`, `agency_mcp.py`, `board_view.py`)
- **Two phase-scoped partner email engines:** `status_email.py` (`config/notifications.yaml`) covers Phases 0–4 SDK touchpoints (`preflight.notice`, `ccd.final_reminder`, 24h heartbeats, `finalize.final_status_email`), while `auth_rollout_email.py` covers Phases 5–8 Authenticator rollout progression (`MAuthenticatorRel@` / CC `windevxeng@`), including `final_closing=True` (`partner.final_notice`) and automatic red `[HALTED]` banner/subject when `state.halt` is active. On-demand **Send Partner Update Now** (`status_email.send_partner_update_now`) automatically routes to `auth_rollout_email` for Phases 5–8 and post-P4 halted runs (using `allow_when_halted=True` in `delivery.scope_reason`).
- **Declarative audience & routing fences:** `delivery.classify_audience` uses `_PARTNER_EMAIL_PREFIXES` (`partner-status:`, `auth-rollout:`, `partner-china-email:`) and `_OWNER_ALERT_PREFIXES` (`drain-cta:`, `bake-owner-alert:`); `agency_mcp.send_notification` dynamically reads all `teams:` keys from `config/coordinates.yaml` for `test`-profile `"self"` redirection; and `board_view.py` projects all upcoming workflow notifications from a single declarative `_COMM_STEP_SPECS` map.

### Layer & Output Contracts
- `tests/test_architecture.py` enforces strict zero-leak layer direction (`orchestrator` never imports `orchestrator.commands` or `steps.<submodule>`; `tools` never imports `steps` or `orchestrator`; zero cross-layer cycles).
- Keep `status --details --handoff --json` `< 20 KB` (enforced in `tests/test_contract.py`).

---

## 6. Current Phase & Step Topology (`config/phases.yaml`)

| Phase | Anchor | Steps & Key Dependencies |
|---|---|---|
| **0. `preflight`** | `CCD-7` | `notice`, `flight_reminder`, `lockdown` (Change Manager CCOA REST API via `az login`; requires **MSFT VPN**), `breaking`, `cg`, `oneauth_access`, `cron` (Calendar Checker def **`3155`**), `vitals` (`confirm_reminders` removed). |
| **1. `ccd`** | `CCD` | `final_reminder`, `pr_reminder` (2-point Code Reviews message; localization cutoff point removed), `localization` (def `405133`), `localization_pr` (tracks PR merge; depends on `localization`). |
| **2. `build_verify`** | `CCD+1` | `checker_fired` (`3155`) → `orchestrator_health` (`2828`) → `mrwp_ecs` & `mrwp_local` (`2519`); `auth_ecs` (`475778` APK build, depends on `mrwp_ecs`) unlocks `telemetry_verify` (ADX) and `auth_ecs_ui` (`444678` Firebase UI tests, `stage_completion` + `pass-any` across `Attempt N` runs) → `rc_report_generate` (persists standalone HTML report for in-app Console modal) → `rc_report_notify` (emails owner) & `rc_report_gate` (depends on `rc_report_generate`; enforces separate `>=90%` across all 3 UI legs; `--override-threshold --comment` required to accept confirmed lab flake). |
| **3. `bug_bash`** | after P2 | `clone_plans_broker`, `clone_plans_auth` → `ui_test_status` → `distribute_tests` → `send_invite` → `activate_chat` → `bugbash_updates` & `notify_native_auth` → `native_auth_signoff` (consolidates directly into `finalize.remove_rc_tags_gate`). |
| **4. `finalize`** | after P3 | `remove_rc_tags_gate` → `orchestrator_finalization` → `verify_pub`, `integ_prs`, `oneauth_common_pr` → `integ_prs_merged` → `publish_notes_gate` *(auto)* → `release_announcement` → `final_status_email`. |
| **5. `rollout_start`** | after P4 | `identify_auth_build` (def `475778`, depends on `finalize.integ_prs_merged`) → `tag_authenticator`, `wiki_payload`, `signoff_start` (def `397224`) → `upload_alpha` → `verify_alpha_uploaded` → `upload_whats_new` → `beta_play_store` (owner-approved; Friday requires `--manager-approved-by`). |
| **6. `monitor`** | after P5 | Alternating 2-business-day automated ring bakes and owner-approved Play Store promotions (`397224`): `bake_beta` (informational 7d Beta Fleet Share) → `prod_5_play_store` → `bake_prod_5` (`>=20%` adoption) → `prod_25_play_store` → `bake_prod_25` (`>=15%`) → `prod_50_play_store` → `bake_prod_50` (`>=15%`) → `prod_100_play_store` → `bake_prod_100`.<br>• **Bake signals (`steps/monitor/_ring_bake.py` & `_bake_report.py`):** (1) ADO stage finish time + 2-business-day clock, (2) Live Google Play Console API (`tools/play_console.py` via `mobilebuildvault` RS256) for review status, ANR `< 0.47%`, Crash `< 1.09%`, slow start, slow rendering, historically cross-referenced `errorIssues` with tiered `NEW` impact gating (`>=50` users + `>=0.05%` or `>=5,000` users), and reviews, (3) 30-day event-count 13-MV Authenticator scorecard + 14-day Host-Scoped & Fleet Broker MVs/latency/error movers + adoption (`tools/rollout_signals.py`), (4) IcM/Aria team `78848` check, (5) optional App Center `newcrashes`, plus `BakeParameters(baseline_version)` override and stay-`in_flight` verdict gating with owner-only alerts + Tier 2 AI Code Attribution.<br>• **Friday rule (`_ring_promote.py`):** Promotions below 25% (`prod_5`, `prod_25`) require `--manager-approved-by` on Fridays; `prod_50` and `prod_100` are allowed on Fridays. |
| **7. `partner`** | after P6 | `china` (`approval_write` — stages/verifies 5 signed APKs from `355246` via `tools/china_drop.py` + `send-china-store-email` checked write to CodeNGo), `samsung` (`human_attest` — 64-bit `arm64-v8a` manual upload with 2-part SAW/AME guide), `ngms` (`auto_step` — verifies `Publish_To_nGMS` + `AOSPManagement` SemVer package) → `teams_dev` (`auto_notify` — posts `[AOSP] Authenticator App Release` to Teams Devices channel) → `approvals` (`human_attest` — confirms Samsung `For Sale` & CodeNGo reply) → `final_notice` (`auto_notify` — closing 8-row `auth_rollout_email` to `MAuthenticatorRel@`, CC `windevxeng@`). (`review_times` removed.) |
| **8. `cleanup`** | after P7 | Local Windows scheduled-task teardown (`setup/uninstall-autostart.ps1`; depends on `partner.final_notice`). |

---

## 7. Phase 7 (`partner`) Automation Status & Remaining Upgrades

- **Shipped (`steps/partner/` + `tools/china_drop.py` + `orchestrator/commands/china_cmd.py`):**
  - `partner.ngms` (`auto_step`): Auto-verifies `Publish_To_nGMS` stage on `397224` + SemVer-normalized `com.azure.authenticator` package in `msazure/One` `AOSPManagement` feed (`tools/pipelines/auth_app.py`).
  - `partner.teams_dev` (`auto_notify`): Auto-posts `[AOSP] Authenticator App Release` + `N+1` build link to the Teams Devices channel via `agency.exe mcp teams` (`test` → `"self"`).
  - `partner.final_notice` (`auto_notify`): Auto-sends the closing 8-row Release Progression email (`auth_rollout_email.py`, `final_closing=True`, To `MAuthenticatorRel@microsoft.com`, CC `windevxeng@microsoft.com`).
  - `partner.china` (`approval_write` — Option A): Downloads & SHA-256-verifies all 5 signed APKs from `AndroidBuild-1ES` (`355246`) into `~/android-release-drops/`, provides a 2-part SAW/AME OneDrive upload guide, accepts `share_url`, and executes checked-write `send-china-store-email` to CodeNGo.
  - `partner.samsung` & `partner.approvals` (`human_attest`): Co-located modules with 2-part SAW/AME/JIT (`aka.ms/jitaccess` + verified `how-to-access-secrets-in-keyvault`) credential & execution guides.
  - `partner.review_times`: Removed from `config/phases.yaml`.
- **Remaining Tier 2 Upgrades (Require external org/pipeline support):**
  - `partner.samsung`: Live read-only probe proved a Service Account under Manager Account `SAMGRAuthenticator@microsoft.com` (`Microsoft Authenticator`) receives `403` on `Microsoft Corporation`'s app (`contentId=000004494165`). Requested central Microsoft publishing pipeline / org-level Galaxy Store API guidance from MAP Support in **`OSGS #66319936`**.
  - `partner.china` (Option B): Add `Stage_China_Drop` stage in `AndroidRelease.yml` uploading the signed APK zip to Azure Blob Storage (90-day lifecycle) and minting a 14-day read-only User-Delegation SAS URL, retiring manual consumer OneDrive (`authapp@outlook.com`) uploads.

---

## 8. Active Rehearsal Snapshot (`2026-12-07` on Disk)

- **State location:** `C:\repos\android-complete\.release-runs\2026-12-07\release-state.json` (`active_profile: test`, owner `pedroro@microsoft.com`, `ccd: 2026-12-07`, `ccd_conflict: null`).
- **Current position:** **`48/64` steps done (`75%`)**, `lifecycle_status: running`:
  - **Entry Gate:** `12/12 signed off` (all 8 Python auto verifiers + 4 human attestations).
  - **Phases 0–5 (`preflight`, `ccd`, `build_verify`, `bug_bash`, `finalize`, `rollout_start`):** All complete (`48/48` steps; pinned live production Authenticator `6.2611.7583` / `AndroidBuild-1ES #190967730` / `AndroidBuildRelease #196562345` for live Phase 6 monitoring verification).
  - **Phase 6 (`monitor`):** Holding `in_flight` on **`monitor.bake_beta`** (`verdict: anomaly`), generating the live HTML Rollout Health Report in the `📊 Rollout Report` tab with Tier 2 AI Code Attribution cards.
  - **Phases 7–8 (`partner`, `cleanup`):** Pending (`0/6`, `0/1`) behind Phase 6 completion.

---

## 9. Quick Verification & Test Performance

```powershell
Set-Location C:\repos\android-complete\release-agent
python -m orchestrator.cli environment

# Fast targeted run (~5–15s):
python -m pytest tests/test_contract.py tests/test_architecture.py tests/test_console_rpc.py -q --tb=short
python -m pytest tests/test_monitor.py tests/test_partner.py tests/test_core.py -q --tb=short

# Core suite in parallel via pytest-xdist:
python -m pytest tests --validation-suite=core -n auto -q

# Full CI suite in parallel:
python -m pytest --validation-suite=full -n auto -q

# Zero-dependency Node 22 Console tests (~4s for 22 tests):
Set-Location C:\repos\android-complete\release-agent\console
node --test test/*.test.mjs
```

### Test Suite Architecture Notes
- **Parallel-safe (`pytest-xdist` pinned in `requirements-dev.lock` & CI `.github/workflows/release-agent-ci.yml`):** Always use `monkeypatch` (never unguarded module mutations) and `tmp_path` for filesystem tests.
- **Session-scoped Git templates:** `tests/test_oneauth_merge_review.py` (`_oneauth_template`) and `tests/test_git_write_review.py` (`_checkout_template`) build real local Git fixtures once per worker and clone them per test via `shutil.copytree` (rewriting `.git/config` remote URLs with Windows-escaped backslashes), avoiding ~1,100+ redundant `git.exe` setup launches.
- **Keep `status --details --handoff --json` `< 20 KB`** (enforced in `tests/test_contract.py`).

---

## 10. Deferred Enhancements / Backlog Notes

- **`partner.samsung` API / Central Pipeline (`OSGS #66319936`):** Follow up on MAP Support's reply regarding central Microsoft Samsung Galaxy Store publishing or `Microsoft Corporation` Developer API access (or add local `arm64-v8a` APK staging helper if Samsung stays portal-manual).
- **`partner.china` Blob SAS Automation:** Add `Stage_China_Drop` in `AndroidRelease.yml` to replace manual consumer OneDrive (`authapp@outlook.com`) link generation.
- **Console Step Actions Audit:** Review `docs/console-step-actions.md` against real rehearsal runs to confirm every step's primary buttons, dynamic rerun parameters, and recommended AI skills match owner expectations.
