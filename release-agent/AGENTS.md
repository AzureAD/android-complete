# Release Agent — Architecture & Cross-Session Sync Brief

> **Purpose:** Single source of truth reflecting all changes landed across parallel development forks on `pedroro/scout2`. Read this file first in any existing or newly forked chat session to align your mental model with the current codebase on disk.

---

## 1. Current Project Status & Live Integrations

- **Production-Ready v2 Engine (`8 phases`, `64 steps`, `100%` `config/knowledge.yaml` SOP coverage):**
  - Phases `0`–`6` (`preflight`, `ccd`, `build_verify`, `bug_bash`, `finalize`, `rollout_start`, `monitor`) have full provider-backed automation, owner-approved checked writes, and `rerun` / `skip` / `complete-manually` controls. Phase `7` (`partner`) has curated EngHub runbook coverage (`config/knowledge.yaml` + `skill/reference/phases/partner.md`) and a documented Tier 1 / Tier 2 automation roadmap (Section 4).
  - **Uniform `--json` CLI surface** across all commands, packaged in `release-agent/pyproject.toml` and gated in CI via `.github/workflows/release-agent-ci.yml` (`python -m pytest --validation-suite=full -q`).
- **Google Play Console Read-Only API is LIVE (`OSGS #65536890` Completed):**
  - `tools/play_console.py` signs short-lived Google OAuth2 JWTs remotely inside Azure Key Vault (`mobilebuildvault` / `GooglePlay-ReleaseMonitor-ReadOnly-SA`, non-secret coordinates in `config/coordinates.yaml` → `monitoring.play_console_kv`) via `az login` with **zero private keys on disk**.
  - Verified live `200 OK` against both `androidpublisher/v3` (`tracks/{alpha,beta,production}/releases`) and `playdeveloperreporting/v1beta1` (`anrRateMetricSet` & `crashRateMetricSet`).
  - **Freshness boundary invariant:** Google Play Developer Reporting evaluates `DAILY` `timelineSpec.endTime` in `America/Los_Angeles` (`freshnessInfo.latestEndTime`); `fetch_vitals_rates` defaults to Pacific date and auto-clamps to Google's reported freshness date on `HTTP 400` lag.
- **Host-Agnostic Entry Gate (`config/readiness.yaml` — `8 [auto]` + `4 [attest]` = `12` mandatory items):**
  - **7 Python `[auto]` verifiers (`verify`):** `build_access` (`az`), `mcp_servers` (`agency.exe --version`, zero `~/.scout` file dependency), `m365_access` (`agency mcp workiq`), `teams_notify` (`agency mcp teams` `GetUserPresence`, `opt_out: true` email-only fallback), `adx_access` (`agency mcp kusto`), `oncall_now` (`agency mcp icm` team `78848`), and `play_console_api` (Key Vault RS256 sign + live Play Publisher & Vitals check).
  - **1 CLI `[auto]` check:** `ccd_confirmed` (`check-ccd` vs pipeline `3155` — pure Python CLI, zero Scout tool dependency).
  - **4 human `[attest]` items:** `play_console_access` (browser dashboard sign-in for Policy status, What's New, and manual halts), `oncall_window` (`CCD-7` → `CCD+14`), `saw_ame`, and `yubikey`.

---

## 2. Retired Concepts (Do NOT Reintroduce)

The following legacy mechanisms were **permanently removed** in clean-slate refactors:
- **No `mocks.local.yaml` or `sim.py`:** Replaced completely by profile-based target routing in `config/environment.yaml` (`test` vs `prod` profiles).
- **No SharePoint RC report uploads (`publish-rc-report` / `sharepoint.rc_reports`) or Scout-bot relay detours (`awaiting_scout_bot` / `scout_bot_cta` / `m_relay_status`):** Purged completely; RC reports (`build_verify.rc_report_notify`) and scheduled drain CTAs deliver both Teams DMs (`SendMessageToSelf` / `SendMessageToUser`) and HTML emails directly in Python via Copilot Agency MCP.
- **No workflow revision lock (`revision.py` / `workflow-adopt`):** Editing step modules or `phases.yaml` no longer freezes active runs behind hash-adoption ceremonies.
- **No `execution_mode` split (`interactive` vs `unattended` / `set-mode`):** Unified into a single state-driven hybrid model serialized via `<runs-root>/<release>/.state.lock` and pre-IO claims (`delivery.claim` / `write_review.authorize`).
- **No `morning-step-drain`, `push-reminders`, or dedicated CCD crons:** Consolidated into a single release-wide automation (`release-drainer`, running `07:00-19:00/2h` via `drain --deliver`).
- **All external M365, Kusto, and IcM operations run via Copilot Agency directly from Python (`orchestrator/agency_mcp.py`):** Outbound notifications (`mail`, `teams`, `calendar`), M365 Graph reads (`workiq`), ADX telemetry queries (`kusto` — Entry Gate `adx_access`, Phase 2 `telemetry_verify`, Phase 6 `rollout_signals`), and IcM lookups (`icm` — Entry Gate `oncall_now`, Phase 3 `distribute-tests --auto-roster/--auto-oce`, Phase 6 `rollout_signals`) all talk directly to `agency.exe mcp <server>` over persistent stdio JSON-RPC pipes without Scout LLM tool popups.
- **No `node-runner.exe` wrapper or primary `workiq.cmd` CLI reads:** `orchestrator/structured_fetch.py` uses a persistent `agency.exe mcp workiq` (`AgencyMcpSession`) stdio pipe as primary and falls back to `node.exe + workiq-wrapper.cjs + workiq.exe` only if `agency.exe` is unavailable.
- **No `hotfix` or `close` phases:** Removed from `config/phases.yaml`; the release concludes cleanly after Phase 6 (`monitor`) and Phase 7 (`partner`).
- **No `reopen`, `rc-retriggered`, or `activate` CLI commands:** Unified onto a single owner/agent CLI command (`rerun --release <id> --phase <p> --step <s> --reason "..." [--param k=v]`), which invalidates declared downstream consumers and evicts stale cached `pipeline_runs`, `versions`, and `broker_test_plan` evidence automatically.

---

## 3. Core Engine & Configuration Contracts

### Single-Source Step Modules (`steps/<phase>/<step>.py`)
- `config/phases.yaml` defines **only** workflow topology (`id`, `depends_on`, phase `available` anchors, and inline `name`/`kind` for pure YAML `human_action`/`approval_gate` steps).
- Every Python-backed step module co-locates its own `ID`, `NAME`, `KIND`, `REQUIRED_TOOLS`, `REQUIRES_APPROVAL`, `AVAILABLE`, `EFFECT_MODE`, `WRITE_COMMAND`, and `KNOWLEDGE`. `orchestrator/workflow.py` hydrates these fields automatically at compile time.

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

### Inline Tool Output Budget (`< 20 KB`)
- Keep `skill/SKILL.md` `<= 17.5 KB` and `status --details --handoff --json` `< 20 KB` (enforced in `tests/test_contract.py`) so Copilot CLI never offloads `m_get_skill` or `display_markdown` to temp files or wraps tables in ```` ```markdown ```` fences.
- After editing `skill/`, always sync Scout via `pwsh -ExecutionPolicy Bypass -File setup\bootstrap.ps1 -SkillOnly`.

---

## 4. Current Phase & Step Topology (`config/phases.yaml`)

| Phase | Anchor | Steps & Key Dependencies |
|---|---|---|
| **0. `preflight`** | `CCD-7` | `notice`, `flight_reminder`, `lockdown` (CCOA browser SSO scrape), `breaking`, `cg`, `oneauth_access`, `cron` (Calendar Checker def **`3155`**), `vitals` (`confirm_reminders` removed). |
| **1. `ccd`** | `CCD` | `final_reminder`, `pr_reminder` (2-point Code Reviews message; localization cutoff point removed), `localization` (def `405133`), `localization_pr` (tracks PR merge; depends on `localization`). |
| **2. `build_verify`** | `CCD+1` | `checker_fired` (`3155`) → `orchestrator_health` (`2828`) → `mrwp_ecs` & `mrwp_local` (`2519`); `auth_ecs` (`475778` APK build, depends on `mrwp_ecs`) unlocks `telemetry_verify` (ADX) and `auth_ecs_ui` (`444678` Firebase UI tests, `stage_completion` + `pass-any` across `Attempt N` runs) → `rc_report_notify` → `rc_report_gate` (enforces separate `>=90%` across all 3 UI legs; `--override-threshold --comment` required to accept confirmed lab flake). |
| **3. `bug_bash`** | after P2 | `clone_plans_broker`, `clone_plans_auth` → `ui_test_status` → `distribute_tests` → `send_invite` → `activate_chat` → `bugbash_updates` & `notify_native_auth` → `native_auth_signoff` → `bugbash_complete` (`ui_failures` removed). |
| **4. `finalize`** | after P3 | `remove_rc_tags_gate` → `orchestrator_finalization` → `integ_prs` → `integ_prs_merged` → `publish_notes_gate` (`verify_release_notes`), `verify_pub`, `oneauth_common_pr` → `release_announcement` → `final_status_email`. |
| **5. `rollout_start`** | after P4 | `identify_auth_build` (def `475778`, depends on `finalize.integ_prs_merged`) → `tag_authenticator`, `wiki_payload`, `signoff_start` (def `397224`) → `upload_alpha` → `verify_alpha_uploaded` → `upload_whats_new` → `beta_play_store` (owner-approved; Friday requires `--manager-approved-by`). |
| **6. `monitor`** | after P5 | Alternating 2-business-day automated ring bakes and owner-approved Play Store promotions (`397224`): `bake_beta` → `prod_5_play_store` → `bake_prod_5` (`>=20%` adoption) → `prod_25_play_store` → `bake_prod_25` (`>=15%`) → `prod_50_play_store` → `bake_prod_50` (`>=15%`) → `prod_100_play_store` → `bake_prod_100`.<br>• **Bake signals (`steps/monitor/_ring_bake.py`):** (1) ADO stage finish time + 2-business-day clock, (2) IcM team `78848` Sev 0–2 / version-attributed incident check, (3) Live Google Play Console API (`tools/play_console.py` via `mobilebuildvault` remote RS256 signing) for review status + ANR `< 0.47%`, (4) Kusto MV adoption % (`tools/rollout_signals.py`).<br>• **Friday rule (`_ring_promote.py`):** Promotions below 25% (`prod_5`, `prod_25`) require `--manager-approved-by` on Fridays; `prod_50` and `prod_100` are allowed on Fridays. |
| **7. `partner`** | after P6 | `china`, `samsung`, `ngms`, `teams_dev` → `approvals` → `review_times` (human actions today; final phase of the release). |

---

## 5. Phase 7 (`partner`) Next-Wave Automation Roadmap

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

## 6. Active Rehearsal Snapshot (`2026-12` on Disk)

- **State location:** `C:\repos\android-complete\.release-runs\2026-12\release-state.json` (`active_profile: test`, owner `pedroro@microsoft.com`).
- **Current position:** Phase 2 `build_verify` (`8/9` steps done), holding at `build_verify.rc_report_gate` (`threshold_blocked: true`).
  - `mrwp_ecs` (`#1716069`) & `mrwp_local` (`#1716070`): both `>= 90%` UI+Stress.
  - `auth_ecs` (`#193115754`) & `auth_ecs_ui` (`#193129143`): captured with `Monthly UI Tests` at `97.9%` (`424/433` ✅) and `UIAutomator E2E Tests` at `22.2%` (`6/27` 🔴 — 21 `LabApiException: FAILED_TO_GET_SECRET_FROM_LAB` Key Vault `Unauthorized` lab failures).
  - `rc_report_notify`: delivered directly via Agency MCP (`Teams` + HTML email).
- **Next options in new chat:** Retry def `444678` in ADO once lab Key Vault access is restored and run `rerun --release 2026-12 --phase build_verify --step auth_ecs_ui --reason "..."`, or test explicit threshold override via `approve --release 2026-12 --override-threshold --comment "..." --json`.

---

## 7. Quick Verification Commands

```powershell
Set-Location C:\repos\android-complete\release-agent
python -m orchestrator.cli environment
python -m pytest tests/test_contract.py tests/test_build_verify.py tests/test_status_email.py -q --tb=short
# Reserve full/core suites (~7m) for pre-PR or CI checks:
python -m pytest tests --validation-suite=core -q
```
