# Build and RC verification

Normal phase progression opens at CCD+1. The declared capture dependencies are:
`checker_fired` → `orchestrator_health` → (`mrwp_ecs` and `mrwp_local` in parallel);
`auth_ecs` depends on `mrwp_ecs`; `telemetry_verify` depends on `auth_ecs`;
`rc_report_notify` depends on `[mrwp_ecs, mrwp_local, auth_ecs, telemetry_verify]`; and
`rc_report_gate` depends on `[telemetry_verify, rc_report_notify]`.
Use the returned task/continuation rather than discovering later stages from memory.

An in-progress build is waiting, not an aborted pipeline. A completed run with
unexecuted required stages is a real collection failure. Actual evaluated test
failures are report data; report publication is not a quality approval.

## Capture one operation

`task --release <id> --phase build_verify --step <id>` runs that read-only capture
when its business inputs are available. It does not execute sibling tasks.
Retain exact run IDs, RC identity, source links, and complete mapped test evidence.
Never replace missing source data with a previous RC's successful result.

## Telemetry (`telemetry_verify`)

`telemetry_verify` runs automatically in-process (`kind: auto`) via Copilot Agency
(`agency.exe mcp kusto`) right after `auth_ecs`, using the captured current Authenticator
APK version (`loadaccountsoperations | where AppInfo_Version == "<ver>" | count`).
Positive row count completes the step; zero/failed evidence blocks for owner attention
(and automatically re-checks on subsequent `release-drainer` ticks).

## RC summary notification (`rc_report_notify`)

Once `auth_ecs` finishes, run `deliver-step --release <id> --phase build_verify --step rc_report_notify --json` (or `next --release <id> --deliver --json`) so Python delivers the RC summary directly via Agency MCP and records completion with no SharePoint upload or confirmation prompt.

## Quality remains a human gate

`rc_report_gate` is a distinct human approve/deny decision after current report
delivery and the independent telemetry prerequisite. Reporting does not approve it,
waive missing evidence, remove RC tags, or authorize publication.

A new RC invalidates its real business consumers. An unchanged readback or cosmetic
report/communication refresh does not erase unrelated completed work.
Leave genuine waits/failures explicit and stop no-progress retries.

## Parity-safe RC recovery (`retrigger-rc` vs in-place stage retry)

ECS, Local, and Authenticator **must always share the exact same `RC<N>` iteration number** (`auth_ecs` rejects mismatched RC numbers). Never queue a standalone single-provider MRWP (`2519`) or Authenticator (`475778`) run.

1. **Resolve deterministic blockers across all legs FIRST:** If one MRWP leg hit a transient 1ES/infra flake (e.g. `git init` exit `-1073741502`) while the sibling leg hit a deterministic blocker (e.g. missing SDK/env var or compile failure), fix the deterministic blocker **before** triggering `RC<N+1>` so you do not burn an RC iteration.
2. **Re-run `RC<N+1>` with full ECS + Local parity (`retrigger-rc`):**
   - Preview: `python -m orchestrator.cli retrigger-rc --release <id> --json`
   - Execute (after owner confirmation): `python -m orchestrator.cli retrigger-rc --release <id> --reason "<why>" [--acknowledge-sibling-blockers] --confirm --json`
   - Retries Stage `Trigger RC Testing` (`TriggerRC`, `forceRetryAllJobs=true`) on the Release Orchestrator (`2828`), incrementing `$(System.JobAttempt)` (`RC1 -> RC2`), updating `Common`/`MSAL`/`Broker`/`Authenticator` branches, queueing **both** `RC<N+1>-ECS` and `RC<N+1>-Local` together, and resetting downstream Phase 2 steps automatically.
3. **When in-place stage retry (`RC<N>`) is valid:** Only click **Retry stage** inside an existing `RC<N>` MRWP run when **zero** branch/submodule/version commits changed and no `-rc<N>-*` feed packages collided, so both legs remain on `RC<N>`.

