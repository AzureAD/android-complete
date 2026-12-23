---
name: release-orchestrator
description: "Inspect, steer, set up, or troubleshoot monthly Android Auth & Authenticator releases (Phases 0–8) via the Release Orchestrator Python engine and Release Console PWA (`release-agent/`). Use when asked to set up or onboard a machine for a release, install/start the Release Console, check release status, drain ready steps, inspect Phase 6 rollout health / AI code attribution, rerun/skip steps, or coordinate with repo skills (`/release-monitoring-report`, `/incident-investigator`, `/release-helper`, `/pbi-creator`)."
---

# Android Release Orchestrator (`/release-orchestrator`)

## Architecture Overview

Monthly Android releases (`Phases 0–8`, 64 steps) are driven by the deterministic Python engine in `release-agent/` paired with the local-first **Release Console PWA** in `release-agent/console/` (`http://localhost:4317`):

- **Primary UI (No Chat Status Tables):** Launch `release-agent\start-console.cmd` (or `node release-agent/console/src/server.mjs`) to open the persistent **Releases Mission Control** board (`http://localhost:4317`) with 4 tabs:
  - **`📋 Release Board`:** Top 6 telemetry/pipeline/version/rollout cards, Octagonal `⬡ Entry Gate`, state-colored `P0–P8` phases, upfront Task Guides, inline `monitor.bake_*` health scorecard, 1-click gate/preview approvals, dynamic `rerun` forms, Web Notifications, and native `07:00–19:00/2h` auto-drain scheduler.
  - **`📊 Rollout Report`:** Live per-drain HTML Rollout Health Report (`monitor.bake_*` — Google Play vitals/historically cross-referenced `errorIssues`/reviews, 30d 13-MV Authenticator scorecard, 14d Host/Fleet Broker MVs & movers, IcM/Aria `78848`) + **🔬 CODE ATTRIBUTION** cards via automatic/on-demand **`✨ Run AI Deep-Dive`** (`POST /api/releases/:id/triage-bake-report`).
  - **`📣 Communications`:** Phase-aware **Send Partner Update Now** (SDK `status_email.py` for P0–P4; Authenticator `auth_rollout_email.py` for P5–P8 & post-P4 `[HALTED]` runs), audience-filtered sent ledger, and upcoming workflow notifications.
  - **`📜 Activity Log`:** Auto-drain schedule, `drain-runs.jsonl` + AI failure triage, and completed steps ledger.
- **Zero-LLM Control Plane (`console-rpc`):** Routine actions (`snapshot`, `drain`, `verify_readiness`, `attest_readiness`, `approve_gate`, `preview_write`, `execute_write`, `rerun_step`, `skip_step`, `complete_manually`, `set_ccd`, `send_partner_update`, `get_bake_snapshot`, `record_bake_ai_triage`) execute deterministically in Python via `python -m orchestrator.cli console-rpc`.
- **Direct Copilot Agency MCP (`orchestrator/agency_mcp.py`):** Email CTAs & owner alerts (`mail`), workflow Teams posts (`teams`, `test` → `"self"`), M365 Graph reads (`workiq`), ADX telemetry (`kusto`), and on-call/incident checks (`icm`) run directly in Python over `agency.exe mcp <server>`.

## CLI Quick Reference (Run from `release-agent/`)

```powershell
# Launch the local-first Release Console PWA (auto-provisions pinned .venv if missing)
.\start-console.cmd

# Inspect board snapshot or list releases as JSON (release ID is CCD YYYY-MM-DD or YYYY-MM)
python -m orchestrator.cli console-rpc --op list_releases
python -m orchestrator.cli console-rpc --op snapshot --release <YYYY-MM-DD>

# Advance all eligible automated steps & silent notifications
python -m orchestrator.cli drain --release <YYYY-MM-DD> --deliver --json

# Rerun any step with new parameters (evicts stale downstream evidence automatically)
python -m orchestrator.cli rerun --release <YYYY-MM-DD> --phase <phase> --step <step> --reason "<why>" --param key=value --json
```

## Chat & Co-Processor Guidelines

1. **Do NOT print repetitive full-release Markdown status tables in chat** — the Release Console board renders live state continuously via SSE. Keep chat responses concise and focused on the specific step, blocker, or investigation requested.
2. **Compose with Specialist Repo Skills:**
   - Pipeline/YAML or RC build failure (`Phase 2` / `Phase 4`) → invoke `/release-helper` and `/codebase-researcher`.
   - Bug Bash bug filing or suite inspection (`Phase 3`) → invoke `/pbi-creator` or `/test-planner`.
   - Staged rollout ring bake (`Phase 6` `Beta → 5% → 25% → 50% → 100%`) → inspect the Console's **`📊 Rollout Report`** tab & **`✨ Run AI Deep-Dive`** first; invoke `/release-monitoring-report` for standalone ad-hoc version comparisons.
   - Active IcM hold during ring bake (`Phase 6`) → invoke `/incident-investigator` or `/aria-alert-investigator`.
3. Read `release-agent/AGENTS.md`, `release-agent/docs/ONBOARDING.md`, and `release-agent/docs/phases/*.md` for detailed phase contracts and SOPs.

## Teammate Onboarding & First-Time Machine Setup Playbook

When a developer asks to **set up `release-agent`**, **onboard for a release**, or **prepare their machine for a release**, execute these steps interactively (automating every non-interactive check/install and pausing only when browser sign-in or profile confirmation is required):

1. **Audit prerequisites in one check:**
   - Verify `python --version` (`>= 3.10`, prefer `3.12`), `node --version` (`>= 20`), `az --version` + `az extension list` (`azure-devops` installed), `gh auth status` (both `github.com` and `msft.ghe.com`), and `agency --version` (`%APPDATA%\agency\CurrentVersion\agency.exe`).
2. **Install missing CLIs (with user confirmation if installing packages):**
   - Python: `winget install Python.Python.3.12`
   - Node.js: `winget install OpenJS.NodeJS.LTS`
   - Azure CLI: `winget install Microsoft.AzureCLI` then `az extension add --name azure-devops`
   - GitHub CLI: `winget install GitHub.cli`
   - Copilot Agency CLI: direct user to `https://aka.ms/agency` (corporate installer).
3. **Verify sign-ins (pause only for whichever auth is missing):**
   - Azure / ADO: `az account show` → if missing, have user run `az login`.
   - GitHub + GHE: `gh auth status` → if missing, have user run `gh auth login --hostname github.com` and/or `gh auth login --hostname msft.ghe.com`.
   - Agency Entra WAM/SSO: confirm `agency --version` succeeds.
4. **Provision hermetic `.venv` & Windows auto-start / 2h wake-drain tasks:**
   - Run from `release-agent/`:
     ```powershell
     powershell -ExecutionPolicy Bypass -File .\setup\verify-env.ps1
     ```
   - Confirm all checks report `[OK]` (`.venv` synced from `requirements.lock`, `AndroidReleaseConsole-AutoStart` + `AndroidReleaseConsole-WakeDrain` registered, AC wake timers enabled).
5. **Confirm profile (`TEST` vs `PROD`) & config sanity BEFORE creating a release:**
   - Check `release-agent/config/environment.yaml` (`active_profile`) and warn if a machine-local `release-agent/config/environment.local.yaml` exists.
   - Ask the user whether they are starting a **real production release (`prod`)** or a **dry run (`test`)**. Because each release locks its `profile` at creation time, run `python -m orchestrator.cli set-profile --profile prod` (or `test`) *before* creating the release.
   - Remind them to glance at `release-agent/config/distribution.yaml` (`always_excluded`) if team membership changed.
6. **Launch & verify the Release Console:**
   - Start `release-agent\start-console.cmd` (or verify `http://localhost:4317` is listening).
   - Guide the user to: (a) verify the header badge shows **`PROD`** (for a real release), (b) click **New Release**, (c) run the **`⬡ Entry Gate`** (verifies all 8 ADO build definitions, Key Vault signer, IcM on-call, and `👤` human attestations), and (d) keep the laptop plugged into **AC power**, **locked** (not hibernated/shut down), and on corporate VPN for 2h auto-drains.
   - Mention Phase 8 cleanup: `powershell -ExecutionPolicy Bypass -File .\setup\uninstall-autostart.ps1 -StopServer`.

