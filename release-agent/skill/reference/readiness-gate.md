# Mandatory Readiness Entry Gate — exhaustive, non-blocking execution

> **User asks ABOUT a gate item** ("what does `build_access` check?", "why do I need a YubiKey?", "how do I get Play Console access?", "what if I'm on-call?"): run `gate-info --item <id>` and answer from `config/knowledge.yaml` — never guess.

Every item in `config/readiness.yaml` is **mandatory**. Each item is a standalone execution unit declaring `depends_on` (`[]` = runs immediately) and `required_tools`.
Use `checklist --release <id> --attest-prompt --json` to inspect the queue. **If any `[auto]` check fails because a required tool or connector is missing or misconfigured, fail ONLY that specific check with its explicit reason and continue executing every remaining runnable `[auto]` check.** Never halt early on a single check failure!

No blanket write authority follows from readiness. Every owning write step needs its own exact preview, required review, host consent, durable attempt, and receipt. Do not send test messages, create probe invitations, upload test files, broaden permissions, or switch accounts to manufacture a readiness pass.

## Mandatory `[auto]` and `[attest]` items

- **Mandatory `[auto]` checks (Scout evaluates ALL 8 before returning control):**
  - `build_access` (`required_tools: [az]`, Python verifier via `verify`) — Release build definitions `#2828` and `#397224` accessible.
  - `mcp_servers` (`required_tools: []`, Python verifier via `verify`) — Copilot Agency CLI (`agency.exe --version`) installed and healthy (host-agnostic; no `~/.scout` file dependency).
  - `m365_access` (`required_tools: [workiq]`, Python verifier via `verify`) — Profile/calendar, configured roster (all member pages), and Teams membership verified directly in Python via Copilot Agency (`agency.exe mcp workiq`).
  - `adx_access` (`required_tools: [kusto]`, Python verifier via `verify`) — ADX release telemetry cluster verified directly in Python via Copilot Agency (`agency.exe mcp kusto`).
  - `oncall_now` (`required_tools: [icm]`, Python verifier via `verify`) — Release owner verified not currently **primary** Android on-call (`teamIds: [78848]`) directly in Python via Copilot Agency (`agency.exe mcp icm`).
  - `play_console_api` (`required_tools: [az]`, Python verifier via `verify`) — Azure Key Vault remote RS256 signing (`mobilebuildvault`) + live read-only Google Play Console APIs (`androidpublisher/v3` + `playdeveloperreporting/v1beta1`) verified for `com.azure.authenticator`.
  - `ccd_confirmed` (`required_tools: [az]`, `check-ccd`) — Code Complete Date is valid and reconciled with pipeline `3155`.
  - `teams_notify` (`required_tools: [scout_teams_relay]`, `m_relay_status`) — Scout Teams relay & bot reachability checked (`opt_out: true` allows `degraded` email-only fallback).
- **Mandatory `[attest]` items (release owner explicitly confirms):**
  - `play_console_access` (browser UI sign-in for Policy status, What's New, and manual halts), `oncall_window` (`CCD-7` → `CCD+14`), `saw_ame`, `yubikey`.

## Step-by-step entry gate execution (run immediately after `init`)

1. **Run Python `[auto]` verifiers (`build_access`, `mcp_servers`, `m365_access`, `adx_access`, `oncall_now`, and `play_console_api`):**
   - On initial start, run `python -m orchestrator.cli verify --release <id> --pending-only` (all M365, Kusto, and IcM checks execute directly in Python via Copilot Agency `agency.exe mcp workiq|kusto|icm` with zero Scout MCP tool popups). **When retrying after an owner repair, run `python -m orchestrator.cli verify --release <id>` WITHOUT `--pending-only`** so previously failed items (`status == "fail"`) are actually re-evaluated! Mid-release continuation supports `override-oncall` if the owner rotates onto primary on-call after the release has started.
2. **Exhaust ALL remaining `pending_auto_checks` from `checklist --release <id> --attest-prompt --json` (do NOT halt on failure):**
   - **`ccd_confirmed` (`az`):** Run `python -m orchestrator.cli check-ccd --release <id> --json`:
     - `match` → `record-check --release <id> --item ccd_confirmed --status pass --detail "CCD <ccd> reconciled with pipeline"` (note if `compressed: true`).
     - `past` / `conflict` / `unreadable` → record `--status fail` (or `needs_input` when awaiting an owner choice between pipeline override vs custom date) with the exact reason, **and continue running the remaining `[auto]` checks first**!
   - **`teams_notify` (`m_relay_status`):** Check `m_relay_status`. If connected/reachable → `pass`; if disconnected or unavailable → record `degraded` (`"Teams relay unavailable — proceeding with email-only fallback"`) or `fail` with the exact reason, and **continue**.
3. **Present comprehensive results & prompt once ALL runnable checks are exhausted:**
   - Run `python -m orchestrator.cli checklist --release <id> --attest-prompt --handoff --json`.
   - `ready:false` while `continue_automatically:true` (exit code `2`) means runnable `[auto]` checks still remain — finish them first without retrying `failed_auto_checks`.
   - Once all runnable `[auto]` checks have finished, **paste `display_markdown` verbatim as live Markdown** before prompting so the user sees every check's result (`PASS` / `FAIL`) and specific failure reason.
   - If any `[auto]` check failed due to a missing/broken tool, present an `m_ask_user` card alongside the outstanding attestations allowing the owner to **Fix & retry failed check(s)**, **Complete manually (`complete-readiness-manually`)**, **Skip/waive failed check (`skip-readiness --reason ...`)**, and **Confirm human `[attest]` items (`sign --item ...`)**.
   - **Integrated 7 AM–7 PM `release-drainer` setup starting at Entry Gate:** Whenever `drainer_setup` is returned on `init` or `checklist` (no registry entry yet for `release-drainer`), check `m_list_automations` (reuse existing ID if `<id> · Release-wide — release drainer` is already present, else call `m_create_automation` once with `drainer_setup.provider_spec`), and record with `python -m orchestrator.cli automation record-setup --release <id> --slug release-drainer --id <id> --json` (or `--skipped "<reason>"` if `m_create_automation` is unavailable — non-blocking!).
   - Immediately run `python -m orchestrator.cli next --release <id> --deliver --json` **ONCE** (never in a loop — it drains all Phase 0 Python checks AND delivers `requires_approval: false` preflight notifications directly in Python via Agency MCP), then execute any remaining `work_dispatch.pending_work` items (such as `preflight.lockdown`)!

## Structured connector reads

Discover actual tools and use the supported canonical-to-exposed mapping. Directory/roster reads use structured WorkIQ fetch via Agency MCP (`agency.exe mcp workiq`) or the selected profile's verified native CLI:

```powershell
python -m orchestrator.cli workiq-read --scout-root <profile> --account <owner> --entity-url '<exact Graph-relative URL>'
```

The adapter verifies the launcher/wrapper and keeps arguments literal. Reuse its fresh discovery descriptor with `--route-file <temporary-route.json>` for subsequent pages; a changed launcher or stale observation requires rediscovery.

The agent, not the owner, constructs temporary observation envelopes: `{version:1, tool, arguments, account, observed_at, result}`. Bind the exact requested account/resource, complete every pagination page, and preserve provider errors. Tool discovery/help is not access proof; WorkIQ Ask/people search is never roster or identity evidence; never acquire raw Graph tokens or switch transports after denial. Keep private responses outside the repository and delete temporary files when done.

## Unified state-driven hybrid model

Readiness and workflow progression never block on background Scout automations. The optional `release-drainer` (`07:00–19:00` every 2h) shares the exact same `.state.lock` and durable claim-before-IO state machine as chat sessions and can be disabled or deleted at any time without affecting the workflow.

