# Release Agent — Architecture & Cross-Session Sync Brief

> **Purpose:** Single source of truth reflecting all changes landed across parallel development forks on `pedroro/scout2`. Read this file first in any existing or newly forked chat session to align your mental model with the current codebase on disk.

---

## 1. Current Project Status & Live Integrations

- **Production-Ready v2 Engine + Co-located Release Console PWA (`9 phases P0–P8`, `65 steps`, `100%` `config/knowledge.yaml` SOP coverage, zero Scout dependencies):**
  - Phases `0`–`6` (`preflight`, `ccd`, `build_verify`, `bug_bash`, `finalize`, `rollout_start`, `monitor`) have full provider-backed automation, owner-approved checked writes, and `rerun` / `skip` / `complete-manually` controls. Phase `7` (`partner`) has curated EngHub runbook coverage (`config/knowledge.yaml` + `docs/phases/partner.md`), and Phase `8` (`cleanup`) tears down local Windows scheduled tasks (`setup/uninstall-autostart.ps1`).
  - **Local-First Release Console PWA (`release-agent/console/`, `start-console.cmd`, `:4317`):** Zero-npm-dependency Node 22 server + IndexedDB PWA connected to a warm Python `console-rpc --stdio` worker (`orchestrator/commands/console_rpc.py` + `orchestrator/board_view.py`), organized into **3 purpose-built tabs** with a context-aware top header:
    1. **`📋 Release Board`:** Top 6 telemetry/pipeline/version/rollout cards, Octagonal `⬡ Entry Gate`, sticky quick-jump phase bar (`⬡ Gate`, `P0–P8`), full-height Step Inspector (human-first Task Guide + Completion Details with clickable `Depends On` chips + plain-language `Readiness Actions` / `Step Actions`), header **`📅 Change CCD`** & inline `ccd_confirmed` **`📅 Reconcile / Set CCD (Pipeline 3155)`** modal, streamlined 2-candidate **Initialize Monthly Android Release** modal (CCD-as-Release-ID `YYYY-MM-DD` text + `📅` picker, auto-detected owner & timezone, loading spinner), and a full-height slide-over **`✨ AI Assistance`** drawer (multi-turn per-release IndexedDB sessions, model picker, automatic full release-run context injection, `/release-orchestrator` on Entry Gate + all 8 core repo skills).
    2. **`📣 Communications`:** On-demand **Send Partner Update & Owner Note** composer (`save_partner_note` / `send_partner_update` RPCs, preview-before-send in `PROD`, unified `status_email.compose(owner_note=...)` card), Partner Progress & Owner Alert forecasts projected from the single `state.notification_deliveries` ledger (`delivery.classify_audience`), Audience-filtered Sent Messages (`Partner`, `Owner`, `Team`, `Calendar`), and Upcoming Workflow Notifications.
    3. **`📜 Activity Log`:** 2-Hour Auto-Drain schedule & today's slots, `drain-runs.jsonl` history (with automatic Copilot/Agency **AI Root-Cause Triage** in `release-bridge.mjs` via `drain(auto_finalize=false)` → `diagnose_step` → `acp-bridge.mjs` read-only synthesis → `record_diagnosis` → `finalize_drain`; AI failures explicitly record `source: "ai_unavailable"` with the error reason rather than silently substituting a deterministic brief), and Completed Steps Ledger (`Release Console (automated)` vs `Release Owner`).
  - **Live Watchers & Locked-PC Auto-Start (`setup/verify-env.ps1`, `setup/install-autostart.ps1`, `setup/wake-drain.ps1`, `setup/keep-awake-ac.ps1`, `setup/uninstall-autostart.ps1`):** `release-bridge.mjs` watches `.release-runs/`, `config/`, `steps/`, `orchestrator/`, and `console/public/` over SSE for live UI updates. One-time setup registers `AndroidReleaseConsole-AutoStart` (At Logon) and `AndroidReleaseConsole-WakeDrain` (`07:00–19:00/2h` -> `POST /api/releases/scheduler/tick`). While Auto-Drain is enabled on Windows, `release-bridge.mjs` runs `setup/keep-awake-ac.ps1` (`SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` on AC power only; released on battery/pause) so Modern Standby (`S0`) does not suspend the scheduler while the screen is locked.
  - **Hermetic Native Packaging & CI:** Pinned in `release-agent/.python-version` (`3.12`), `requirements.lock` / `requirements-dev.lock`, `setup/verify-env.ps1`, and `release-agent/pyproject.toml`, gated in CI via `.github/workflows/release-agent-ci.yml` (both `pytest --validation-suite=full` and `node --test`).
- **Google Play Console Read-Only API is LIVE (`OSGS #65536890` Completed):**
  - `tools/play_console.py` signs short-lived Google OAuth2 JWTs remotely inside Azure Key Vault (`mobilebuildvault` / `GooglePlay-ReleaseMonitor-ReadOnly-SA`, non-secret coordinates in `config/coordinates.yaml` → `monitoring.play_console_kv`) via `az login` with **zero private keys on disk**. **Requires MSFT VPN / corporate network** (`mobilebuildvault` is network-restricted and returns `HTTP 401` when off-VPN).
  - Verified live `200 OK` against both `androidpublisher/v3` (`tracks/{alpha,beta,production}/releases`) and `playdeveloperreporting/v1beta1` (`anrRateMetricSet` & `crashRateMetricSet`).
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
        PWA["public/ (index.html, releases.js, app.js, styles.css, db.js)<br/>Top 6 Cards · ⬡ Entry Gate · P0–P8 Board · Upfront Task Guides · SSE"]
        NODE["src/server.mjs (Node 22, zero npm deps)<br/>HTTP/SSE API · Native 07:00–19:00/2h Scheduler · fs.watch"]
        BRIDGE["src/release-bridge.mjs & src/acp-bridge.mjs<br/>Warm stdio JSON-RPC pipe + Scoped ACP /skill co-processors"]
        PWA <--> NODE
        NODE <--> BRIDGE
    end

    subgraph CMD["CLI & RPC Entrypoints (orchestrator/cli.py + orchestrator/commands/)"]
        RPC["console_rpc.py (console-rpc --stdio)"]
        CLICMD["32 CLI subcommands<br/>(drain, status, rerun, approve, distribute, set-ccd, ...)"]
    end

    subgraph CORE["Deterministic Engine (orchestrator/)"]
        ENGINE["engine.py (Orchestrator) · workflow.py · handlers.py<br/>CSafeLoader + SHA-256/stat workflow & handler caches"]
        PROJ["projection.py (StateProjection, zero-deepcopy step_complete)<br/>transitions.py · authority.py · effects.py · invariants.py"]
        GATE["readiness.py (ReadinessGate) · ccd_check.py · m365_capabilities.py"]
        BOARD["board_view.py (build_board_snapshot)<br/>Pure read-only UI projection + get_knowledge() hydration"]
        KNOW["knowledge.py (get_knowledge) · environment.py · schedule.py"]
        SAFE["write_review.py · delivery.py · locking.py · state.py<br/>drain.py · diagnosis.py · status_email.py · agency_mcp.py"]
    end

    subgraph DOMAIN["Step Modules & Verifiers"]
        STEPS["steps/&lt;phase&gt;/&lt;step&gt;.py (65 steps across P0–P8)<br/>Co-located ID/KIND/PARAMETERS/WRITES/KNOWLEDGE"]
        PHASES["phases/readiness_verifiers.py<br/>8 Python [auto] Entry Gate verifiers"]
    end

    subgraph TOOLS["Pure Provider & Domain Tools (tools/ & tools/pipelines/)"]
        TMOD["pipelines/* · play_console.py · distribution.py · git_review.py<br/>oneauth.py · prs.py · testplans.py · rollout_signals.py · coordinates.py"]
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
| **Step & Readiness Runbooks / Instructions / FAQs** | `orchestrator.knowledge.get_knowledge(phase_id, step_id)` + `config/knowledge.yaml` | Covers **all 12 `readiness.<id>` items** and **all 66 `<phase>.<step>` steps** (YAML base + step-module `KNOWLEDGE` overlay). **There is NO `load_knowledge()` function** — always call `get_knowledge(phase_id, step_id)`. |
| **CCD Validation & Pipeline 3155 Reconciliation** | `orchestrator.ccd_check.evaluate_ccd(state)` + `cmd_set_ccd` / `set_ccd` RPC | Shared by `check-ccd` CLI and `verify_ccd_confirmed`. `set-ccd --confirm` updates pipeline `3155`, clears `ccd_conflict`, re-binds `m365_access`, and marks `ccd_confirmed` as `pass`. `init` accepts `YYYY-MM-DD` (CCD as Release ID) as well as `YYYY-MM`. |
| **Console Board Snapshot** | `orchestrator.board_view.build_board_snapshot(orch, runs_root=..., config_path=...)` | Hydrates top 6 cards, `entry_gate` (`auto_done/total`, `attest_done/total`, `verified_at`, `required_tools`, `window`, merged `links`, `knowledge`; maps `fail`/`blocked`/`declined`/`unable`/`needs_input` → `blocked`), and all `phases[].steps[]` (`knowledge`, `diagnosis`, `remediation`, `parameter_fields`, `recommended_skills`). Full button matrix in `docs/console-step-actions.md`. |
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

### Unified Release Drainer & Failure Triage (`orchestrator/drain.py` & `orchestrator/diagnosis.py`)
- **`drain` / `drain-log` / `ack-hold`:** Runs every 2 hours (`07:00-19:00/2h` via `release-drainer` in `config/automations.yaml`) or on demand, executing ready steps, reconciling in-flight pipelines, logging structured records to `drain-runs.jsonl`, and sending paced Scout-bot + email CTAs when human attention is needed.
- **`diagnose` / `record-diagnosis` / `retrigger-rc`:** Extracts deterministic ADO timeline/log + child-build failure evidence, classifies `transient_infra` vs `deterministic_blocker`, synthesizes cross-leg **RC-parity-safe** recovery guidance (resolve deterministic sibling blockers first; never queue standalone single-leg MRWP runs that cause RC-number disparity), and supports 1-command checked `retrigger-rc --release <id> [--confirm]` (`PATCH .../stages/TriggerRC` with `forceRetryAllJobs=true` so both `RC<N+1>-ECS` and `RC<N+1>-Local` advance in lockstep).

### Unified Partner Status Emails (`config/notifications.yaml` + `orchestrator/status_email.py`)
- One unified template/channel config drives all 5 partner SDK email touchpoints: Phase 0 `preflight.notice`, Phase 1 `ccd.final_reminder`, 24h status heartbeats across `build_verify` / `bug_bash` / `finalize`, and `finalize.final_status_email`.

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
| **4. `finalize`** | after P3 | `remove_rc_tags_gate` → `orchestrator_finalization` → (`integ_prs` → `integ_prs_merged` → `publish_notes_gate` → `verify_release_notes`), `verify_pub`, `oneauth_common_pr` → `release_announcement` → `final_status_email`. |
| **5. `rollout_start`** | after P4 | `identify_auth_build` (def `475778`, depends on `finalize.integ_prs_merged`) → `tag_authenticator`, `wiki_payload`, `signoff_start` (def `397224`) → `upload_alpha` → `verify_alpha_uploaded` → `upload_whats_new` → `beta_play_store` (owner-approved; Friday requires `--manager-approved-by`). |
| **6. `monitor`** | after P5 | Alternating 2-business-day automated ring bakes and owner-approved Play Store promotions (`397224`): `bake_beta` → `prod_5_play_store` → `bake_prod_5` (`>=20%` adoption) → `prod_25_play_store` → `bake_prod_25` (`>=15%`) → `prod_50_play_store` → `bake_prod_50` (`>=15%`) → `prod_100_play_store` → `bake_prod_100`.<br>• **Bake signals (`steps/monitor/_ring_bake.py`):** (1) ADO stage finish time + 2-business-day clock, (2) IcM team `78848` Sev 0–2 / version-attributed incident check, (3) Live Google Play Console API (`tools/play_console.py` via `mobilebuildvault` remote RS256 signing) for review status + ANR `< 0.47%`, (4) Kusto MV adoption % (`tools/rollout_signals.py`).<br>• **Friday rule (`_ring_promote.py`):** Promotions below 25% (`prod_5`, `prod_25`) require `--manager-approved-by` on Fridays; `prod_50` and `prod_100` are allowed on Fridays. |
| **7. `partner`** | after P6 | `china`, `samsung`, `ngms`, `teams_dev` → `approvals` → `review_times` (human actions today). |
| **8. `cleanup`** | after P7 | Local Windows scheduled-task teardown (`setup/uninstall-autostart.ps1`; final phase of the release). |

---

## 7. Phase 7 (`partner`) Next-Wave Automation Roadmap

All 6 Phase 7 SOPs have been audited against `authenticator/.pipelines/AndroidRelease.yml` (`397224`) for future automation:
- **Tier 1 (No new external infra needed):**
  - `partner.ngms`: Auto-verify `Publish_To_nGMS` stage on `397224` + SemVer-normalized `com.azure.authenticator` package in `msazure/One` `AOSPManagement` feed via `az` REST.
  - `partner.teams_dev`: Auto-compose & post `[AOSP] Authenticator App Release` + `N+1` build link to Teams Devices channel (`19:1c4033319ad246399756e4ea90a726ca@thread.tacv2`) via `agency.exe mcp teams`.
  - `partner.approvals` *(email)*: Auto-render the final Release Progression HTML email (`To: MAuthenticatorRel@microsoft.com`, `Cc: windevxeng@microsoft.com`) from `release-state.json` timestamps + `agency.exe mcp mail`.
  - `partner.review_times`: Auto-measure Alpha Play review duration (`play_approved_at - Upload_To_Alpha_GPS finish_time`) via `tools/play_console.py` and open a PR updating `table-of-google-play-console-review-times.md` in `IdentityWiki`.
- **Tier 2 (Requires small pipeline/cloud additions in `AndroidRelease.yml`):**
  - `partner.samsung`: Add `Publish_To_Samsung` stage using Samsung Galaxy Store Developer API (`devapi.samsungapps.com`) with Key Vault RS256 service-account JWT (eliminates shared `SAMGRAuthenticator@microsoft.com` 2FA login) + `release-agent` `FOR_SALE` poller.
  - `partner.china`: Add `Stage_China_Drop` stage uploading `MicrosoftAuthenticatorAndroid` zip to Azure Blob Storage (90-day lifecycle rule) and minting a 14-day read-only User-Delegation SAS URL for CodeNGo (`jason@codengo.com`, `ray@codengo.com`, `jt@codengo.com`), retiring the manual `authapp@outlook.com` consumer OneDrive flow.

---

## 8. Active Rehearsal Snapshot (`2026-12-07` on Disk)

- **State location:** `C:\repos\android-complete\.release-runs\2026-12-07\release-state.json` (`active_profile: test`, owner `pedroro@microsoft.com`, `ccd: 2026-12-07` manual, `ccd_conflict: null`).
- **Current position:** **`21/66` steps done (`32%`)**, `lifecycle_status: holding_gate`:
  - **Entry Gate:** `12/12 signed off` (all 8 Python auto verifiers including `ccd_confirmed` + 4 human attestations).
  - **Phase 0 (`preflight`):** `8/8` completed.
  - **Phase 1 (`ccd`):** `4/4` completed.
  - **Phase 2 (`build_verify`):** `9/10` done, holding at **`build_verify.rc_report_gate`** (RC versions: `Broker`/`MSAL`/`Common` `0.045.3325`, `Auth App` `0.045.3325-rc2-ecs`).
  - **Phase 3 (`bug_bash`)** is `next` (`0/10`) and unlocks once `build_verify.rc_report_gate` is approved.
- **Next options in new chat:** Review the RC verification report in the Console (`#rcReportModal`) and approve `build_verify.rc_report_gate` (or test `--override-threshold` if needed) to advance into Phase 3 (`bug_bash`).

---

## 9. Quick Verification & Test Performance

```powershell
Set-Location C:\repos\android-complete\release-agent
python -m orchestrator.cli environment

# Fast targeted run (~5–15s):
python -m pytest tests/test_contract.py tests/test_architecture.py tests/test_console_rpc.py -q --tb=short

# Core suite in parallel via pytest-xdist (~55s for 2,356 tests; down from ~7m serial):
python -m pytest tests --validation-suite=core -n auto -q

# Full CI suite (3,540 tests in parallel):
python -m pytest --validation-suite=full -n auto -q

# Zero-dependency Node 22 Console tests (~3.3s for 14 tests):
Set-Location C:\repos\android-complete\release-agent\console
node --test test/*.test.mjs
```

### Test Suite Architecture Notes
- **Parallel-safe (`pytest-xdist` pinned in `requirements-dev.lock` & CI `.github/workflows/release-agent-ci.yml`):** Always use `monkeypatch` (never unguarded module mutations) and `tmp_path` for filesystem tests.
- **Session-scoped Git templates:** `tests/test_oneauth_merge_review.py` (`_oneauth_template`) and `tests/test_git_write_review.py` (`_checkout_template`) build real local Git fixtures once per worker and clone them per test via `shutil.copytree` (rewriting `.git/config` remote URLs with Windows-escaped backslashes), avoiding ~1,100+ redundant `git.exe` setup launches.
- **Keep `status --details --handoff --json` `< 20 KB`** (enforced in `tests/test_contract.py`).

---

## 10. Deferred Enhancements / Backlog Notes

- **Phase 7 (`partner`) Automation:** Implement Tier 1 (`ngms`, `teams_dev`, `approvals`, `review_times`) and Tier 2 (`samsung`, `china`) items detailed in Section 7.
- **Console Step Actions Audit:** Review `docs/console-step-actions.md` against real rehearsal runs to confirm every step's primary buttons, dynamic rerun parameters, and recommended AI skills match owner expectations.
