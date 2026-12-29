# Android Release Console — Engineer Onboarding & First Release Guide

> **Fastest way to set up your machine (1 prompt):**
> Open Copilot Chat in `android-complete` and say:
>
> ```text
> /release-orchestrator set up my machine for a release
> ```
>
> Copilot will automatically audit your CLIs, install missing tools, sync the pinned Python `.venv`, register the Windows auto-start & 2-hour wake-drain tasks, help you select `PROD` vs `TEST`, and launch the Release Console — pausing only when browser sign-in (`az login`, `gh auth login`, or Agency) is needed.

---

## Manual Setup Steps (Fallback / Reference)

### 1. Install Prerequisites (One-Time on Corporate Windows PC)

```powershell
# Python 3.12 (required >= 3.10)
winget install Python.Python.3.12

# Node.js LTS (required >= 20; zero runtime npm packages)
winget install OpenJS.NodeJS.LTS

# Azure CLI + Azure DevOps extension
winget install Microsoft.AzureCLI
az extension add --name azure-devops

# GitHub CLI
winget install GitHub.cli
```

- **Copilot Agency CLI (`agency.exe`)**: Install from <https://aka.ms/agency> (powers Teams, Mail, Calendar/WorkIQ, IcM, Kusto, and AI triage).

### 2. Sign In to Required Accounts

```powershell
# Azure / Azure DevOps (Entra corporate account)
az login

# GitHub.com (MSAL / Common / android-complete) AND GitHub Enterprise (Broker)
gh auth login --hostname github.com
gh auth login --hostname msft.ghe.com

# Verify Agency CLI & Entra WAM SSO
agency --version
```

### 3. Provision Hermetic Environment & Launch Console

From your `android-complete` checkout (pull latest first):

```powershell
cd C:\repos\android-complete\release-agent

# Verifies CLIs, creates pinned .venv (requirements.lock), and registers logon + 2h wake-drain tasks
powershell -ExecutionPolicy Bypass -File .\setup\verify-env.ps1

# Start the Release Console PWA on http://localhost:4317
.\start-console.cmd
```

*(In Edge or Chrome, click **Install App** in the address bar to pin the Console as a standalone desktop app.)*

### 4. Pre-Launch Configuration Checklist

1. **Switch Profile to `PROD` *before* creating a real release:**
   - Toggle the header badge in the Release Console to **`PROD`** (or run `python -m orchestrator.cli set-profile --profile prod`).
   - Confirm no stale machine-local `release-agent\config\environment.local.yaml` exists.
   - *(Each release locks its profile when created. `TEST` redirects Teams/Mail to self and prefixes ADO plans with `[TEST] `.)*
2. **Check team exclusions** in [`config/distribution.yaml`](../config/distribution.yaml) (`roster_group` and `always_excluded`).
3. **Spot-check prod recipients** in [`config/environment.yaml`](../config/environment.yaml) under `profiles.prod`.

### 5. Running the Release

1. Click **New Release** in the Console (confirm the header shows **`PROD`**).
2. Run the **`⬡ Entry Gate`** at the top of the board — it verifies access to all 8 production ADO pipelines (`#3155`, `#2828`, `#2519`, `#475778`, `#444678`, `#355246`, `#397224`, `#3033`), Key Vault signing access, IcM on-call lookup, and collects the **`👤`** human attestations before Phase 0 starts.
3. Watch for the **`👤`** badge on steps requiring human action or approval; automated steps advance on the 2-hour **Auto-Drain** schedule (`07:00–19:00` PT).
4. **For unattended 2-hour drains:** keep the laptop **plugged into AC power**, **locked** (not shut down, hibernated, or signed out), and on **corporate VPN**.

### 6. Phase 8 Post-Release Cleanup

When your monthly release rotation completes, remove the local Windows scheduled tasks:

```powershell
cd C:\repos\android-complete\release-agent
powershell -ExecutionPolicy Bypass -File .\setup\uninstall-autostart.ps1 -StopServer
```
