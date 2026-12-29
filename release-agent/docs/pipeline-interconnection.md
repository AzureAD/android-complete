# Android Auth SDK & Authenticator — Pipeline Interconnection Map (Internal Agent Reference)

> **Purpose:** Single architectural reference for AI agents and engineers describing how the **Android Auth SDK library pipelines** (`IdentityDivision/Engineering`, `office/OneAuth`) interconnect with the **Microsoft Authenticator app pipelines** (`msazure/One`), including trigger edges, build-tag handshakes, version contracts, and code coupling points in `release-agent/`. Update this file whenever pipeline definitions or flow paths change.

---

## 1. End-to-End Pipeline Interconnection Graph

```mermaid
flowchart TB
    subgraph ENG["IdentityDivision / Engineering (SDK Libraries Spine)"]
        P3155["3155 · Code Complete Calendar Checker<br/>(Cron on CCD / override date)"]
        P2828["2828 · Release Orchestrator<br/>Tags: AuthenticatorBranch, RC&lt;N&gt;-ECS, RC&lt;N&gt;-Local<br/>Parks at: 'Remove RC Tags' approval gate"]
        P2519_ECS["2519 · MRWP (ECS)<br/>Unit · Instrumented · Native Auth E2E · UI Automation<br/>Publishes: &lt;sdk&gt;-rc&lt;N&gt;-ecs packages"]
        P2519_LOC["2519 · MRWP (Local)<br/>Unit · Instrumented · Native Auth E2E · UI Automation<br/>Publishes: &lt;sdk&gt;-rc&lt;N&gt;-local packages"]
        P2828_FIN["2828 · Finalize Stage (after 'Remove RC Tags')<br/>Publishes GA SDKs (Common, MSAL, Broker)<br/>Opens integration PRs"]
    end

    subgraph ONEAUTH["office / OneAuth"]
        OA_BUILD["OneAuth Child Build<br/>(Consumes RC SDK packages during MRWP)"]
        OA_PR["OneAuth Common Integration PR<br/>(Phase 4: oneauth_common_pr)"]
    end

    subgraph ONE["msazure / One (Microsoft Authenticator App)"]
        P405133["405133 · OneLocBuild<br/>(Phase 1 Localization PR)"]
        P475778_RC["475778 · AndroidBuildBroker1ES (RC Build)<br/>Branch: working-release/YYYY/MM/DD<br/>BuildNumber: 6.YYMM.NNNN-rc&lt;buildId&gt;<br/>Tag: AdAccounts-&lt;v&gt;-rc&lt;N&gt;-ecs_Common-..._Msal-..."]
        P444678["444678 · Authenticator Post-Build UI Tests<br/>Stage 1: Run app-module UI automation (Monthly UI)<br/>Stage 2: Run standalone UIAutomator E2E tests"]
        P475778_GA["475778 · AndroidBuildBroker1ES (GA Build)<br/>Triggered after Phase-4 integration PRs merge"]
        P397224["397224 · Android Build Release<br/>Sign Off → Alpha → Beta → 5% → 25% → 50% → 100%<br/>+ Partner stages (nGMS, etc.)"]
    end

    subgraph MON["Verification & Rollout Signals"]
        ADX["ADX / Kusto<br/>loadaccountsoperations (AppInfo_Version)"]
        GATE["Release Agent Phase-2 RC Report &amp; Gate<br/>3 independent >=90% UI legs + 3-section AI Triage"]
        PLAY["Google Play Console API + IcM 78848<br/>(Phase 6 Ring Bakes: ANR &lt; 0.47%, Adoption %)"]
    end

    P3155 -- "Triggers on CCD" --> P2828
    P2828 -- "Stage: Trigger RC Testing<br/>(Lockstep RC&lt;N&gt; parity)" --> P2519_ECS
    P2828 -- "Stage: Trigger RC Testing<br/>(Lockstep RC&lt;N&gt; parity)" --> P2519_LOC

    P2519_ECS -. "Child build" .-> OA_BUILD
    P2519_LOC -. "Child build" .-> OA_BUILD

    P2519_ECS -- "Publishes -rc&lt;N&gt;-ecs SDKs;<br/>triggers RC Auth APK build" --> P475778_RC
    P475778_RC -- "Completion trigger<br/>(passes RC APK)" --> P444678
    P475778_RC -- "AppInfo_Version = prefix of buildNumber" --> ADX

    P2519_ECS --> GATE
    P2519_LOC --> GATE
    P444678 --> GATE
    ADX --> GATE

    GATE -- "Phase 3 Bug Bash complete →<br/>Phase 4 approve 'Remove RC Tags'" --> P2828_FIN
    P2828_FIN -- "SDK GA versions" --> OA_PR
    P2828_FIN -- "Integration PRs merged<br/>into Authenticator release branch" --> P475778_GA
    P405133 -. "Localization PR merged<br/>into release branch" .-> P475778_GA
    P475778_GA -- "GA APK buildId" --> P397224
    P397224 <--> PLAY
```

---

## 2. Pipeline Inventory & Cross-Org Handshake Contracts

All static IDs live in `release-agent/config/coordinates.yaml`. Contract strings (tag keys, stage names, version patterns) live in the code modules listed below.

| Pipeline | Def ID | ADO Org / Project | Triggered By | Handshake / Traceability Contract | `release-agent/` Consumers |
|---|---|---|---|---|---|
| **Code Complete Calendar Checker** | `3155` | `IdentityDivision/Engineering` | Scheduled cron (or CCD override via `set-ccd`) | Job `Trigger Monthly Release` succeeds on CCD | `tools/pipelines/orchestrator.py`, `steps/build_verify/checker_fired.py`, `orchestrator/ccd_check.py` |
| **Release Orchestrator** | `2828` | `IdentityDivision/Engineering` | Pipeline `3155` | Self-tags `AuthenticatorBranch=release/YYYY/MM/DD`, `RC<N>-ECS=<buildId>`, `RC<N>-Local=<buildId>`; parks at stage `Remove RC Tags` | `tools/pipelines/orchestrator.py`, `steps/build_verify/orchestrator_health.py`, `steps/finalize/orchestrator_finalization.py` |
| **MRWP (ECS & Local)** | `2519` | `IdentityDivision/Engineering` | `2828` stage `Trigger RC Testing` (runs twice in lockstep: ECS + Local) | Test run titles classified into 4 categories (`unit`, `instrumented`, `native_auth_e2e`, `ui`) via `classify_test_run`; ECS leg publishes `-rc<N>-ecs` packages consumed by `475778` | `tools/pipelines/tests_results.py`, `tools/pipelines/test_evidence.py`, `steps/build_verify/_mrwp.py` |
| **OneLocBuild Localization** | `405133` | `msazure/One` | Phase 1 `ccd.localization` | Opens localization PR into Authenticator repo | `tools/localization.py`, `steps/ccd/localization.py`, `steps/ccd/localization_pr.py` |
| **AndroidBuildBroker1ES (Auth RC & GA Build)** | `475778` | `msazure/One` | **RC:** MRWP ECS (`2519`)<br/>**GA:** Phase 4 merged integration PRs | `buildNumber` format: `<AppVersion>-rc<buildId>` (e.g. `6.2612.8206-rc195385195`); build tag `AdAccounts-<sdkVer>-rc<N>-ecs_Common-..._Msal-...` links RC APK back to exact MRWP ECS SDK version | `tools/pipelines/auth_app.py`, `steps/build_verify/auth_ecs.py`, `steps/build_verify/telemetry_verify.py`, `steps/rollout_start/identify_auth_build.py`, `orchestrator/board_view.py` |
| **Authenticator Post-Build UI Tests** | `444678` | `msazure/One` | Completion trigger from `475778` | Two independent gated Firebase suites (`Firebase Test Lab - UIAutomator E2E Tests`, `Firebase Test Lab - Monthly UI Tests`); both must clear `>=90%` independently | `tools/pipelines/auth_evidence.py`, `steps/build_verify/auth_ecs_ui.py` |
| **Android Build Release** | `397224` | `msazure/One` | Phase 5 `rollout_start.signoff_start` (consumes GA `475778` build) | Staged Play Store promotion (`Upload_To_Alpha_GPS` → `Beta` → `5%` → `25%` → `50%` → `100%`) + `Publish_To_nGMS` | `steps/rollout_start/*`, `steps/monitor/_ring_bake.py`, `steps/monitor/_ring_promote.py` |

---

## 3. Version & Tag Relationships (Do Not Confuse)

1. **SDK Library Versions (`Common`, `MSAL`, `Broker`):** e.g. `0.045.3325` (RC packages suffixed `-rc<N>-ecs` / `-rc<N>-local`).
2. **Authenticator APK Build Number (`475778` `buildNumber`):** e.g. `6.2612.8206-rc195385195`.
   - `AppInfo_Version` in ADX Kusto (`loadaccountsoperations`) is the prefix before `-rc`: `6.2612.8206`.
   - Top Card **3. Auth Build (ECS)** and RC Report must display `build_number` (`6.2612.8206-rc195385195`), **never** the Broker SDK tag (`0.045.3325-rc2-ecs`).
3. **UI Test Case Ownership (Cross-Org):**
   - Both Broker MRWP UI tests (`test_<caseId>_...` in `IdentityDivision/Engineering`) and Authenticator UI tests (`test_<caseId>_...` in `msazure/One`) store their Test Case work items and `System.AssignedTo` owners in **`IdentityDivision/Engineering`**.

---

## 4. Recovery & Reopen Topology (When Connecting New Flows)

When modifying or rewiring Phase-2 flows, preserve these recovery boundaries:

- **Flaky / Infra failure in Authenticator UI (`444678`):** Retry failed stage(s) on the existing `444678` run (same `475778` APK) → reopen from `build_verify.auth_ecs_ui` only (MRWP and `auth_ecs` stay intact).
- **Flaky / Infra failure in MRWP (`2519`):** Retry failed stage(s) on the existing `2519` run (keeps RC number) → reopen `mrwp_ecs` or `mrwp_local`. **Never** queue a standalone single-leg `2519` run for a new RC (causes ECS/Local RC-number disparity).
- **Authenticator-only code patch:** Cherry-pick into Authenticator release branch → new `475778` APK + `444678` UI run → reopen from `build_verify.auth_ecs` (MRWP stays intact).
- **Broker / MSAL / Common code patch:** Cherry-pick into SDK release branch → re-run stage `Trigger RC Testing` on `2828` (`retrigger-rc`) so `RC<N+1>-ECS` and `RC<N+1>-Local` advance in lockstep → reopen from `build_verify.orchestrator_health` (cascades cleanly through `mrwp_ecs`, `mrwp_local`, `auth_ecs`, `telemetry_verify`, `auth_ecs_ui`, and the RC report).

---

## 5. Checklist When Future Pipeline Flows Change

If SDK library pipelines or Authenticator pipelines are refactored, consolidated, or split:
1. Update pipeline IDs / orgs in `release-agent/config/coordinates.yaml`.
2. Update build discovery & tag/branch parsing in `tools/pipelines/orchestrator.py` (SDK spine) and `tools/pipelines/auth_app.py` (Authenticator).
3. Update `testRunTitle` category regexes in `tools/pipelines/tests_results.py` (`classify_test_run`) if MRWP test run titles change.
4. Update step dependencies in `release-agent/config/phases.yaml` and recovery/triage targets in `orchestrator/diagnosis.py`.
5. Update **this diagram (`docs/pipeline-interconnection.md`)** so future agent sessions stay aligned.
