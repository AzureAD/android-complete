# Preflight tasks

Preflight is a parallel phase. A whole-release `next` runs eligible fresh automatic
work once; a scoped `task` runs only the requested operation. Do not retry a failed
CG/access check or send unrelated notices because the owner asked for status.

## Checks and human facts

- `breaking`, `cg`, and `cron` are read-only automatic checks. Use `task --phase
  preflight --step <id>` to inspect one. A failed check gives its actual repair;
  retry only after repair or an explicit retry request.
- `oneauth_access` is an engine-owned effect with durable recovery. Never clear
  its ownership or probe through a different identity after denial.
- `vitals` records the owner's actual Play Console vitals and policy portal review.
- `record-fact` accepts explicit human confirmations independently of positional
  order. The relevant source binding still determines applicability. Unverified
  claims remain visibly unverified; gates do not advance implicitly.

## Notices and feature reminders (Direct Python Delivery — Zero Prompts)

1. Run `python -m orchestrator.cli next --release <id> --deliver --json` (or `deliver-step --release <id> --phase preflight --step notice --json` and `deliver-step --release <id> --phase preflight --step flight_reminder --json`).
2. **When `requires_approval: false` (default):** Python sends both notifications silently via Agency MCP (`mail` / `teams`), resolves targets from `config/environment.yaml` (`test` -> `@owner` / `self`; `prod` -> live DLs / chats), and records exact delivery receipts + step completion in one atomic CLI call. **NEVER call `workiq_send_email`, `workiq_send_chat_message`, or `Release Console`, and NEVER wrap `next` in a PowerShell `for`/`while` loop!** (Only preview + ask via `Release Console` if `requires_approval: true` in `config/phases.yaml`.)

## Lockdown (`preflight.lockdown`)

1. Fully automated (`KIND = "agent"`, `EFFECT_MODE = "read_only"`, `REQUIRED_TOOLS = ("az",)`): queries the Change Manager CCOA REST API (`GET https://prod.change-manager.msidentity.com/api/ccoa?org=idna&status=active`) directly via `az account get-access-token` (`api://a9ab5c28-52e5-4a36-861c-2f4f46bdc9aa`).
2. **Requires MSFT VPN (or corporate network) + `az login`:** off-VPN calls fail with token timeout, `AUTH`, network error, or `HTTP 401`/`403`. Connect to MSFT VPN and click **Re-run** (or run `rerun --release <id> --phase preflight --step lockdown --reason "..."`).
3. Deterministically evaluates active/upcoming `Production`-environment lockdowns against the rollout window `CCD .. CCD+14` (ended lockdowns and Banner-only advisories are ignored). If an overlap exists, the step blocks so the owner can shift CCD (`set-ccd`) or confirm an approved exception.

## Handoff

Record a supplied result immediately, then follow `work_dispatch` by default to
exhaust eligible agent work. Before asking the owner or handing off a wait, use
`status --details --handoff --json` and print its full status table.
Only explicit one-task/status-only requests remain scoped.
Honor host consent and preserve held/owned operations. A no-progress check returns
a clear repair/wait instead of another queue loop.

