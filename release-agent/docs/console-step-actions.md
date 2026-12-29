# Release Console — Button Actions by Step

Generated directly from `orchestrator/board_view.py` + `console/public/releases.js` rules for review.

## Legend
- **Primary Actions**: Context-sensitive buttons shown at the top of the **Readiness Actions** / **Step Actions** card based on step metadata.
- **Universal Step Overrides**: Every workflow step (Phases 0–7) also shows **Rerun Step** (plus any dynamic parameter inputs listed), **Mark Completed Manually**, and **Skip Step**.
- **AI Assistance**: Recommended skill button(s) highlighted for that item/step (all 8 core skills remain available as compact chips on workflow steps).

---

## Entry Gate (`readiness` — 12 items)

Every Entry Gate item always shows **Verify All Auto Checks** and **Verify Pending Only**.

| Item ID | Label | Type (`verify`) | `opt_out` | Item-Specific Buttons (when unsatisfied) | AI Assistance |
|---|---|---|---|---|---|
| `build_access` | Build definitions accessible | `auto` | `false` | Waive Item *(only if blocked/failed)*, Complete Manually | `/release-orchestrator` |
| `ccd_confirmed` | CCD reconciled with pipeline | `auto` | `false` | Waive Item *(only if blocked/failed)*, Complete Manually | `/release-orchestrator` |
| `mcp_servers` | Copilot Agency MCP runtime | `auto` | `false` | Waive Item *(only if blocked/failed)*, Complete Manually | `/release-orchestrator` |
| `m365_access` | M365 connector capabilities | `auto` | `false` | Waive Item *(only if blocked/failed)*, Complete Manually | `/release-orchestrator` |
| `teams_notify` | Teams notifications (Agency MCP) | `auto` | `true` | Waive Item, Complete Manually | `/release-orchestrator` |
| `adx_access` | ADX release dashboard | `auto` | `false` | Waive Item *(only if blocked/failed)*, Complete Manually | `/release-orchestrator` |
| `oncall_now` | Not on-call now | `auto` | `false` | Waive Item *(only if blocked/failed)*, Complete Manually | `/release-orchestrator` |
| `play_console_api` | Play Console API | `auto` | `false` | Waive Item *(only if blocked/failed)*, Complete Manually | `/release-orchestrator` |
| `play_console_access` | Play Console access | `attest` | `false` | Attest `play_console_access`, Waive Item *(only if blocked/failed)*, Complete Manually | `/release-orchestrator` |
| `oncall_window` | Free during release window | `attest` | `false` | Attest `oncall_window`, Waive Item *(only if blocked/failed)*, Complete Manually | `/release-orchestrator` |
| `saw_ame` | SAW + AME | `attest` | `false` | Attest `saw_ame`, Waive Item *(only if blocked/failed)*, Complete Manually | `/release-orchestrator` |
| `yubikey` | YubiKey in hand | `attest` | `false` | Attest `yubikey`, Waive Item *(only if blocked/failed)*, Complete Manually | `/release-orchestrator` |

---

## Hotfix-Only Phases (`release_kind: "hotfix"`, composed via `orchestrator/workflow_composer.py`)

### `sdk_hotfix_prep` (`SDK Hotfix Setup & Branches` · 3 steps, when `sdk` target selected)

| Step | Kind | Flags / Command | Primary Actions | Rerun Params | Recommended AI Skills |
|---|---|---|---|---|---|
| `sdk_hotfix_prep.trigger_pipeline` (Trigger SDK Hotfix pipeline (Engineering #3033)) | `auto_write` | `trigger-sdk-hotfix`, `repeatable` | Run Step (queues `#3033` or attaches existing `--sdk-run-id`) | `run_id` | `/release-helper` |
| `sdk_hotfix_prep.branch_setup` (Monitor Stages 1-3 (Version Resolution, Validation & Branch Setup)) | `auto_step` | `read_only`, `recheck_when_blocked` | *(automatic — records `Hotfix*Version-*` tags)* | — | `/release-helper` |
| `sdk_hotfix_prep.commit_changes` (Push SDK hotfix commits to working/release/* branches) | `human_action` | `is_human` | Record Completed | — | — |

### `sdk_hotfix_rc` (`SDK Hotfix RC Validation` · 4 steps, when `sdk` target selected)

| Step | Kind | Flags / Command | Primary Actions | Rerun Params | Recommended AI Skills |
|---|---|---|---|---|---|
| `sdk_hotfix_rc.approve_rc_testing` (Approve Stage 4 ('Trigger RC Testing')) | `approval_gate` | `approve-orchestrator-gate` | Preview / Approve / Deny Gate 1 on `#3033` | — | `/release-helper` |
| `sdk_hotfix_rc.mrwp_ecs` (Monitor MRWP HF-ECS validation (#2519)) | `auto_step` | `read_only`, `recheck_when_blocked` | *(automatic — tracks `HF<N>-ECS`)* | — | `/release-helper` |
| `sdk_hotfix_rc.mrwp_local` (Monitor MRWP HF-Local validation (#2519)) | `auto_step` | `read_only`, `recheck_when_blocked` | *(automatic — tracks `HF<N>-Local`)* | — | `/release-helper` |
| `sdk_hotfix_rc.rc_gate` (Review SDK Hotfix RC validation (ECS + Local)) | `approval_gate` | `is_gate` | Approve / Deny RC Gate | — | `/release-helper` |

### `sdk_hotfix_publish` (`SDK Hotfix Publish & PRs` · 6 steps, when `sdk` target selected)

| Step | Kind | Flags / Command | Primary Actions | Rerun Params | Recommended AI Skills |
|---|---|---|---|---|---|
| `sdk_hotfix_publish.approve_publish` (Approve Stage 5 ('Remove RC' & Publish)) | `approval_gate` | `approve-orchestrator-gate` | Preview / Approve / Deny Gate 2 on `#3033` | — | `/release-helper` |
| `sdk_hotfix_publish.publish_and_branches` (Monitor Stages 5-9 (Publish Internal, Maven Central & Integration Branches)) | `auto_step` | `read_only`, `recheck_when_blocked` | *(automatic)* | — | `/release-helper` |
| `sdk_hotfix_publish.release_prs` (Open SDK hotfix Freeze & Integration PRs) | `auto_write` | `create-sdk-hotfix-prs`, `repeatable` | Run Step (opens Freeze + Integration PRs for patched SDK repos) | — | — |
| `sdk_hotfix_publish.release_prs_merged` (Verify all SDK hotfix PRs (Freeze + Integration) are merged) | `auto_step` | `read_only`, `recheck_when_blocked` | *(automatic — requires ALL Freeze & Integration PRs merged)* | — | — |
| `sdk_hotfix_publish.approve_release_notes` (Approve Stage 10 ('Publish GitHub Release Notes')) | `approval_gate` | `approve-orchestrator-gate` | Preview / Approve / Deny Gate 3 on `#3033` | — | `/release-helper` |
| `sdk_hotfix_publish.verify_publication` (Verify GitHub releases & Maven Central publication) | `auto_step` | `read_only`, `recheck_when_blocked` | *(automatic — verifies Stage 10 + Maven Central for patched Maven libs)* | — | `/release-helper` |

### `hotfix_prep` (`Hotfix Branch Setup & RC Trigger` · 3 steps for Auth-only, 4 steps when combined with `sdk`)

| Step | Kind | Flags / Command | Primary Actions | Rerun Params | Recommended AI Skills |
|---|---|---|---|---|---|
| `hotfix_prep.cut_branches` (Cut release & working-release branches (ADO Git API)) | `auto_step` | transactional (`CREATE_AUTH_BRANCH_REFS`) | *(automatic — blocks with branch links on pre-existing collision)* | — | — |
| `hotfix_prep.update_sdk_versions` *(combined `sdk` + `authenticator` only)* | `auto_write` | `update-auth-sdk-versions`, `repeatable` | Run Step (updates patched `broker_*Version` entries in `PhoneFactor/gradle.properties` on `working-release/*`) | — | — |
| `hotfix_prep.commit_changes` (Commit hotfix changes to working-release branch) | `human_action` | `is_human` | Record Completed | — | — |
| `hotfix_prep.trigger_rc_build` (Trigger Authenticator RC build & UI test suite) | `auto_write` | `trigger-auth-rc-build` | Preview Exact Write, Confirm & Execute | — | — |

### `finalize.cut_ri_branch` (added before `finalize.integ_prs` in Authenticator Hotfix & Authenticator-only Regular Release)

| Step | Kind | Flags / Command | Primary Actions | Rerun Params | Recommended AI Skills |
|---|---|---|---|---|---|
| `finalize.cut_ri_branch` (Cut release-integration branch (ADO Git API)) | `auto_step` | transactional (`CREATE_AUTH_BRANCH_REFS`) | *(automatic — cuts `release/*` + optional `release-integration/*` in Auth-only regular releases; cuts `release-integration/*` in Auth hotfixes)* | — | `/release-helper` |

---

## Phase 0 — `preflight` (Pre-flight & Code Complete · 8 steps)

| Step | Kind | Flags / Command | Primary Actions | Rerun Params | Recommended AI Skills |
|---|---|---|---|---|---|
| `preflight.notice` (Send early release notice) | `external` | `notification` | *(automatic — no primary action button; universal overrides only)* | `variant` | — |
| `preflight.flight_reminder` (Send feature-owner reminders (flights · strings · flag-freeze)) | `external` | `notification` | *(automatic — no primary action button; universal overrides only)* | — | — |
| `preflight.lockdown` (Detect lockdown/holiday overlap) | `external` | — | *(automatic — no primary action button; universal overrides only)* | — | — |
| `preflight.breaking` (Detect BREAKING-OneAuth + draft comms) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | — | — |
| `preflight.cg` (Report critical CG alerts) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | — | — |
| `preflight.oneauth_access` (Verify OneAuth write access (create a probe branch)) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | — | — |
| `preflight.cron` (Verify Calendar Checker scheduled) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | — | — |
| `preflight.vitals` (Confirm Play Console vitals & policy status reviewed) | `attestation` | `is_human` | Record Completed | — | — |

---

## Phase 1 — `ccd` (Code Complete Day · 4 steps)

| Step | Kind | Flags / Command | Primary Actions | Rerun Params | Recommended AI Skills |
|---|---|---|---|---|---|
| `ccd.final_reminder` (CCD final code-complete reminder (email)) | `external` | `notification` | *(automatic — no primary action button; universal overrides only)* | `variant` | `/release-helper` |
| `ccd.pr_reminder` (Remind Code Reviews chat of the CCD PR-merge deadline) | `external` | `notification` | *(automatic — no primary action button; universal overrides only)* | — | `/release-helper` |
| `ccd.localization` (Trigger localization pipeline (OneLoc)) | `external` | `launch-localization` | Preview Exact Write, Confirm & Execute | — | `/release-helper` |
| `ccd.localization_pr` (Verify localization PR & merge status) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | `build_id`, `pr_id` | `/release-helper` |

---

## Phase 2 — `build_verify` (RC Builds & Quality Verification · 10 steps Combined, 7 SDK-only, 8 Auth-only)

| Step | Kind | Flags / Command | Primary Actions | Rerun Params | Recommended AI Skills |
|---|---|---|---|---|---|
| `build_verify.cut_branches` *(Auth-only Regular Release)* | `auto_step` | transactional (`CREATE_AUTH_BRANCH_REFS`) | *(automatic — cuts `working-release/YYYY/MM/DD` from `working`, deferring `release/*` to `finalize.cut_ri_branch`)* | — | `/release-helper` |
| `build_verify.trigger_rc_build` *(Auth-only Regular Release)* | `auto_write` | `trigger-auth-rc-build`, `repeatable` | Run Step (queues `#475778` with `Default` pinned GA SDKs) | — | `/release-helper` |
| `build_verify.checker_fired` (Verify Code Complete Checker fired the release) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | `run_id` | `/release-helper` |
| `build_verify.orchestrator_health` (Verify Release Orchestrator health (parked at Remove RC Tags)) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | `run_id` | `/release-helper` |
| `build_verify.mrwp_ecs` (Verify MRWP (ECS) ran to completion + tests) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | `run_id`, `rc` | `/release-helper`, `/codebase-researcher` |
| `build_verify.mrwp_local` (Verify MRWP (Local) ran to completion + tests) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | `run_id`, `rc` | `/release-helper`, `/codebase-researcher` |
| `build_verify.auth_ecs` (Verify Authenticator ECS APK build) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | `build_id` | `/release-helper`, `/codebase-researcher` |
| `build_verify.auth_ecs_ui` (Verify Authenticator ECS UI tests) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | `test_build_id` | `/release-helper`, `/codebase-researcher` |
| `build_verify.telemetry_verify` (Verify telemetry in Kusto) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | `version` | `/kusto-analyst` |
| `build_verify.rc_report_notify` (Send RC verification report to release owner) | `external` | `notification` | *(automatic — no primary action button; universal overrides only)* | — | `/release-helper` |
| `build_verify.rc_report_gate` (Decide RC quality gate after reviewing report) | `approval_gate` | `is_gate`, `requires_approval` | Approve Gate, Deny Gate, Override `<90%` checkbox *(when threshold blocked)* | — | `/release-helper`, `/codebase-researcher` |

---

## Phase 3 — `bug_bash` (Bug Bash & Manual Testing · 9 steps)

| Step | Kind | Flags / Command | Primary Actions | Rerun Params | Recommended AI Skills |
|---|---|---|---|---|---|
| `bug_bash.clone_plans_broker` (Build Broker test plan (manual suites + failure triage by flight/category)) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | `name` | `/test-planner`, `/pbi-creator` |
| `bug_bash.clone_plans_auth` (Create Authenticator bug-bash test suite) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | `layout`, `name` | `/test-planner`, `/pbi-creator` |
| `bug_bash.ui_test_status` (Fill current-RC automation results and failure triage) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | — | `/test-planner`, `/pbi-creator` |
| `bug_bash.distribute_tests` (Distribute bug-bash tests across the team) | `external` | `distribute-tests`, `requires_approval` | Preview Exact Write, Confirm & Execute, OOF aliases input | `oof`, `oce`, `roster_file` | `/test-planner`, `/pbi-creator` |
| `bug_bash.send_invite` (Schedule Bug Bash + send Teams invite) | `external` | `notification` | *(automatic — no primary action button; universal overrides only)* | — | `/test-planner`, `/pbi-creator` |
| `bug_bash.activate_chat` (Activate the Bug Bash meeting chat + store its id) | `human_action` | — | Record Completed | — | `/test-planner`, `/pbi-creator` |
| `bug_bash.bugbash_updates` (Post bug-bash progress updates (active until marked complete)) | `external` | `notification` | Send Progress Update Now, Mark Complete | `members_file`, `force` | `/test-planner`, `/pbi-creator` |
| `bug_bash.notify_native_auth` (Notify the Native Auth release engineer) | `external` | `notification` | *(automatic — no primary action button; universal overrides only)* | `engineer`, `engineer_source` | `/test-planner`, `/pbi-creator` |
| `bug_bash.native_auth_signoff` (Native Auth team sign-off (attest)) | `human_attest` | `is_human` | Attest & Complete | — | `/test-planner`, `/pbi-creator` |

---

## Phase 4 — `finalize` (Finalize & Publish SDKs (MSAL, Common, Broker) · 9 steps)

| Step | Kind | Flags / Command | Primary Actions | Rerun Params | Recommended AI Skills |
|---|---|---|---|---|---|
| `finalize.remove_rc_tags_gate` (Approve 'Remove RC Tags' gate) | `approval_gate` | `is_gate`, `approve-orchestrator-gate`, `requires_approval` | Preview Exact Gate, Approve Gate, Deny Gate | — | `/release-helper` |
| `finalize.orchestrator_finalization` (Monitor Release Orchestrator to 'Publish GitHub Release Notes') | `auto` | — | *(automatic — no primary action button; universal overrides only)* | — | `/release-helper` |
| `finalize.integ_prs` (Auto-create integration PRs) | `external` | `create-integration-prs` | Preview Exact Write, Confirm & Execute | — | `/release-helper` |
| `finalize.integ_prs_merged` (Verify freeze & release-integration PRs merged) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | — | `/release-helper` |
| `finalize.publish_notes_gate` (Publish GitHub release notes (auto-approve orchestrator stage)) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | — | `/release-helper` |
| `finalize.verify_pub` (Verify Maven Central publication (Common4j + Common + MSAL)) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | — | `/release-helper` |
| `finalize.oneauth_common_pr` (Ingest published Common into OneAuth (PR to dev)) | `external` | `create-oneauth-common-pr` | Preview Exact Write, Confirm & Execute | — | `/release-helper` |
| `finalize.release_announcement` (Announce the release in the 'General' Teams channel) | `external` | `notification` | *(automatic — no primary action button; universal overrides only)* | — | `/release-helper` |
| `finalize.final_status_email` (Send the closing partner status email) | `external` | `notification` | *(automatic — no primary action button; universal overrides only)* | — | `/release-helper` |

---

## Phase 5 — `rollout_start` (Authenticator Rollout Start · 8 steps)

| Step | Kind | Flags / Command | Primary Actions | Rerun Params | Recommended AI Skills |
|---|---|---|---|---|---|
| `rollout_start.identify_auth_build` (Identify final Authenticator build) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | `build_id` | — |
| `rollout_start.tag_authenticator` (Tag the Authenticator release commit) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | — | — |
| `rollout_start.wiki_payload` (Create/update the release payload wiki page) | `external` | `create-payload-wiki` | Preview Exact Write, Confirm & Execute | — | — |
| `rollout_start.signoff_start` (Start Release Sign Off) | `external` | `start-release-signoff` | Preview Exact Write, Confirm & Execute | — | — |
| `rollout_start.upload_alpha` (Start Upload Alpha - Google Play) | `external` | `start-upload-alpha` | Preview Exact Write, Confirm & Execute | — | — |
| `rollout_start.verify_alpha_uploaded` (Verify Alpha APK upload succeeded) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | — | — |
| `rollout_start.upload_whats_new` (Start Upload What's New) | `external` | `start-upload-whats-new` | Preview Exact Write, Confirm & Execute | — | — |
| `rollout_start.beta_play_store` (Start 100% Beta - Play Store (release-owner approval)) | `external` | `start-beta-play-store`, `requires_approval` | Preview Exact Write, Confirm & Execute, Friday manager approval input | `manager_approved_by` | `/release-monitoring-report` |

---

## Phase 6 — `monitor` (Monitoring & Ring Advancement · 9 steps)

| Step | Kind | Flags / Command | Primary Actions | Rerun Params | Recommended AI Skills |
|---|---|---|---|---|---|
| `monitor.bake_beta` (Monitor 100% Beta bake (2 biz days)) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | — | `/kusto-analyst`, `/incident-investigator` |
| `monitor.prod_5_play_store` (Promote to 5% Production - Play Store (owner approval)) | `external` | `start-prod-5-play-store`, `requires_approval` | Preview Exact Write, Confirm & Execute, Friday manager approval input | `manager_approved_by` | `/release-monitoring-report`, `/kusto-analyst`, `/incident-investigator` |
| `monitor.bake_prod_5` (Monitor 5% Production bake (2 biz days + >=20% adoption)) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | — | `/kusto-analyst`, `/incident-investigator` |
| `monitor.prod_25_play_store` (Promote to 25% Production - Play Store (owner approval)) | `external` | `start-prod-25-play-store`, `requires_approval` | Preview Exact Write, Confirm & Execute, Friday manager approval input | `manager_approved_by` | `/release-monitoring-report`, `/kusto-analyst`, `/incident-investigator` |
| `monitor.bake_prod_25` (Monitor 25% Production bake (2 biz days + >=15% adoption)) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | — | `/kusto-analyst`, `/incident-investigator` |
| `monitor.prod_50_play_store` (Promote to 50% Production - Play Store (owner approval)) | `external` | `start-prod-50-play-store`, `requires_approval` | Preview Exact Write, Confirm & Execute, Friday manager approval input | `manager_approved_by` | `/release-monitoring-report`, `/kusto-analyst`, `/incident-investigator` |
| `monitor.bake_prod_50` (Monitor 50% Production bake (2 biz days + >=15% adoption)) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | — | `/kusto-analyst`, `/incident-investigator` |
| `monitor.prod_100_play_store` (Promote to 100% Production - Play Store (owner approval)) | `external` | `start-prod-100-play-store`, `requires_approval` | Preview Exact Write, Confirm & Execute, Friday manager approval input | `manager_approved_by` | `/release-monitoring-report`, `/kusto-analyst`, `/incident-investigator` |
| `monitor.bake_prod_100` (Monitor 100% Production bake (2 biz days)) | `auto` | — | *(automatic — no primary action button; universal overrides only)* | — | `/kusto-analyst`, `/incident-investigator` |

---

## Phase 7 — `partner` (Partner Stores · 6 steps)

| Step | Kind | Flags / Command | Primary Actions | Rerun Params | Recommended AI Skills |
|---|---|---|---|---|---|
| `partner.china` (China publish flow) | `approval_write` | `send-china-store-email` | Stage APKs / Preview & Send Email | — | — |
| `partner.samsung` (Samsung portal upload) | `human_attest` | `is_attest` | Record Attestation | — | — |
| `partner.ngms` (Verify nGMS upload) | `auto_step` | — | Run Now | — | — |
| `partner.teams_dev` (Teams Devices announcement) | `auto_notify` | `outbound` | Run Now | — | — |
| `partner.approvals` (Track partner approvals) | `human_attest` | `is_attest` | Record Attestation | — | — |
| `partner.final_notice` (Send release closing email) | `auto_notify` | `outbound` | Run Now | — | — |
