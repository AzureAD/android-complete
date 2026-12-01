# Release Agent — Architecture & Cross-Session Sync Brief

> **Purpose:** Single source of truth reflecting all changes landed across parallel development forks on `pedroro/scout2`. Read this file first in any existing or newly forked chat session to align your mental model with the current codebase on disk.

---

## 1. Retired Concepts (Do NOT Reintroduce)

The following legacy mechanisms were **permanently removed** in clean-slate refactors:
- **No `mocks.local.yaml` or `sim.py`:** Replaced completely by profile-based target routing in `config/environment.yaml` (`test` vs `prod` profiles).
- **No workflow revision lock (`revision.py` / `workflow-adopt`):** Editing step modules or `phases.yaml` no longer freezes active runs behind hash-adoption ceremonies.
- **No `execution_mode` split (`interactive` vs `unattended` / `set-mode`):** Unified into a single state-driven hybrid model serialized via `<runs-root>/<release>/.state.lock` and pre-IO claims (`delivery.claim` / `write_review.authorize`).
- **No `morning-step-drain`, `push-reminders`, or dedicated CCD crons:** Consolidated into a single release-wide automation (`release-drainer`, running `07:00-19:00/2h` via `drain --deliver`).
- **All external M365, Kusto, and IcM operations run via Copilot Agency directly from Python (`orchestrator/agency_mcp.py`):** Outbound notifications (`mail`, `teams`, `calendar`), M365 Graph reads (`workiq`), ADX telemetry queries (`kusto` — Entry Gate `adx_access`, Phase 2 `telemetry_verify`, Phase 6 `rollout_signals`), and IcM lookups (`icm` — Entry Gate `oncall_now`, Phase 3 `distribute-tests --auto-roster/--auto-oce`, Phase 6 `rollout_signals`) all talk directly to `agency.exe mcp <server>` over persistent stdio JSON-RPC pipes without Scout LLM tool popups.
- **No `node-runner.exe` wrapper or primary `workiq.cmd` CLI reads:** `orchestrator/structured_fetch.py` uses a persistent `agency.exe mcp workiq` (`AgencyMcpSession`) stdio pipe as primary and falls back to `node.exe + workiq-wrapper.cjs + workiq.exe` only if `agency.exe` is unavailable.
- **No `hotfix` or `close` phases:** Removed from `config/phases.yaml`; the release concludes cleanly after Phase 6 (`monitor`) and Phase 7 (`partner`).
- **No `reopen`, `rc-retriggered`, or `activate` CLI commands:** Unified onto a single owner/agent CLI command (`rerun --release <id> --phase <p> --step <s> --reason "..." [--param k=v]`), which invalidates declared downstream consumers and evicts stale cached `pipeline_runs`, `versions`, and `broker_test_plan` evidence automatically.

---

## 2. Core Engine & Configuration Contracts

### Single-Source Step Modules (`steps/<phase>/<step>.py`)
- `config/phases.yaml` defines **only** workflow topology (`id`, `depends_on`, phase `available` anchors, and inline `name`/`kind` for pure YAML `human_action`/`approval_gate` steps).
- Every Python-backed step module co-locates its own `ID`, `NAME`, `KIND`, `REQUIRED_TOOLS`, `REQUIRES_APPROVAL`, `AVAILABLE`, `EFFECT_MODE`, `WRITE_COMMAND`, and `KNOWLEDGE`. `orchestrator/workflow.py` hydrates these fields automatically at compile time.

### Environment Profiles (`config/environment.yaml` + `orchestrator/environment.py`)
- Controls all outbound recipients, Teams targets, artifact naming prefixes, and optional local `step_defaults`:
  - **`active_profile: test` (safe default):** Prefixes subjects/plans/suites/wiki pages with `[TEST] `, redirects emails to `@owner`, routes Teams messages to `"self"` (`48:notes`), and disables `@`-mentions (`announcement_cc_mode: "off"`). Tracked `step_defaults` is `{}` so test runs always perform live build discovery and use dynamic release/CCD `[TEST] ` plan & suite names (never stale/cached builds).
  - **`active_profile: prod`:** Targets live distribution lists (`authsdkrelease@microsoft.com`, `androididentity@microsoft.com`), production Teams chats/channels, and real `@`-mentions, and strictly ignores any `step_defaults` even if `config/environment.local.yaml` exists.
- One-off build pins (`run_id` / `build_id`) or custom plan/suite names (`name`) can be passed cleanly at runtime via `rerun --param key=value` across Phase 2/3/5 (`checker_fired`, `orchestrator_health`, `mrwp_ecs`, `mrwp_local`, `auth_ecs`, `clone_plans_broker`, `clone_plans_auth`, `identify_auth_build`).
- Inspect or switch via CLI:
  - `python -m orchestrator.cli environment [--release <id>] [--json]`
  - `python -m orchestrator.cli set-profile --profile test|prod`
- Precedence: `RELEASE_AGENT_PROFILE` env var → optional gitignored `config/environment.local.yaml` → `config/environment.yaml`.

### Unified Release Drainer & Failure Triage (`orchestrator/drain.py` & `orchestrator/diagnosis.py`)
- **`drain` / `drain-log` / `ack-hold`:** Runs every 2 hours (`07:00-19:00/2h` via `release-drainer` in `config/automations.yaml`) or on demand, executing ready steps, reconciling in-flight pipelines, logging structured records to `drain-runs.jsonl`, and sending paced Scout-bot + email CTAs when human attention is needed.
- **`diagnose` / `record-diagnosis`:** Extracts deterministic ADO timeline/log failure evidence before surfacing alerts and persists structured root-cause triage (`headline`, `root_cause`, `confidence`, `recommended_actions`).

### Unified Partner Status Emails (`config/notifications.yaml` + `orchestrator/status_email.py`)
- One unified template/channel config drives all 5 partner SDK email touchpoints: Phase 0 `preflight.notice`, Phase 1 `ccd.final_reminder`, 24h status heartbeats across `build_verify` / `bug_bash` / `finalize`, and `finalize.final_status_email`.

### Inline Tool Output Budget (`< 20 KB`)
- Keep `skill/SKILL.md` `<= 17.5 KB` and `status --details --handoff --json` `< 20 KB` (enforced in `tests/test_contract.py`) so Copilot CLI never offloads `m_get_skill` or `display_markdown` to temp files or wraps tables in ```` ```markdown ```` fences.
- After editing `skill/`, always sync Scout via `pwsh -ExecutionPolicy Bypass -File setup\bootstrap.ps1 -SkillOnly`.

---

## 3. Current Phase & Step Topology (`config/phases.yaml`)

| Phase | Anchor | Steps & Key Dependencies |
|---|---|---|
| **0. `preflight`** | `CCD-7` | `notice`, `flight_reminder`, `lockdown` (CCOA browser SSO scrape), `breaking`, `cg`, `oneauth_access`, `cron` (Calendar Checker def **`3155`**), `vitals` (`confirm_reminders` removed). |
| **1. `ccd`** | `CCD` | `final_reminder`, `pr_reminder` (2-point Code Reviews message; localization cutoff point removed), `localization` (def `405133`), `localization_pr` (tracks PR merge; depends on `localization`). |
| **2. `build_verify`** | `CCD+1` | `checker_fired` (`3155`) → `orchestrator_health` (`2828`) → `mrwp_ecs` & `mrwp_local` (`2519`) → `auth_ecs` (`475778`/`444678`, depends on `mrwp_ecs`) → `telemetry_verify` (ADX) → `rc_report_notify` → `rc_report_gate`. |
| **3. `bug_bash`** | after P2 | `clone_plans_broker`, `clone_plans_auth` → `ui_test_status` → `distribute_tests` → `send_invite` → `activate_chat` → `bugbash_updates` & `notify_native_auth` → `native_auth_signoff` → `bugbash_complete` (`ui_failures` removed). |
| **4. `finalize`** | after P3 | `remove_rc_tags_gate` → `orchestrator_finalization` → `integ_prs` → `integ_prs_merged` → `publish_notes_gate` (`verify_release_notes`), `verify_pub`, `oneauth_common_pr` → `release_announcement` → `final_status_email`. |
| **5. `rollout_start`** | after P4 | `identify_auth_build` (def `475778`, depends on `finalize.integ_prs_merged`) → `tag_authenticator`, `wiki_payload`, `signoff_start` (def `397224`) → `upload_alpha` → `verify_alpha_uploaded` → `upload_whats_new` → `beta_play_store` (owner-approved; Friday requires `--manager-approved-by`). |
| **6. `monitor`** | after P5 | Alternating 2-business-day automated ring bakes and owner-approved Play Store promotions (`397224`): `bake_beta` → `prod_5_play_store` → `bake_prod_5` (`>=20%` adoption) → `prod_25_play_store` → `bake_prod_25` (`>=15%`) → `prod_50_play_store` → `bake_prod_50` (`>=15%`) → `prod_100_play_store` → `bake_prod_100`.<br>• **Bake signals (`steps/monitor/_ring_bake.py`):** (1) ADO stage finish time + 2-business-day clock, (2) IcM team `78848` Sev 0–2 / version-attributed incident check, (3) Google Play Console API (`tools/play_console.py` with Azure Key Vault remote JWT signing) for review status + ANR `< 0.47%`, (4) Kusto MV adoption % (`tools/rollout_signals.py`).<br>• **Friday rule (`_ring_promote.py`):** Promotions below 25% (`prod_5`, `prod_25`) require `--manager-approved-by` on Fridays; `prod_50` and `prod_100` are allowed on Fridays. |
| **7. `partner`** | after P6 | `china`, `samsung`, `ngms`, `teams_dev` → `approvals` → `review_times` (human actions; final phase of the release). |

---

## 4. Quick Verification Commands

```powershell
Set-Location C:\repos\android-complete\release-agent
python -m orchestrator.cli environment
python -m pytest tests/test_contract.py tests/test_workflow_projection.py tests/test_monitor.py -q --tb=short
python -m pytest tests --validation-suite=core -q
```
