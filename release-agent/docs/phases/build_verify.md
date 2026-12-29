# Build and RC verification

Normal phase progression opens at CCD+1. The declared capture dependencies are:
`checker_fired` → `orchestrator_health` → (`mrwp_ecs` and `mrwp_local` in parallel);
`auth_ecs` (APK build `475778`, depends on `mrwp_ecs`) unlocks both `telemetry_verify` and
`auth_ecs_ui` (post-build Firebase UI tests `444678`);
`rc_report_notify` depends on `[mrwp_ecs, mrwp_local, auth_ecs, auth_ecs_ui, telemetry_verify]`; and
`rc_report_gate` depends on `[rc_report_notify]`.
Use the returned task/continuation rather than discovering later stages from memory.

An in-progress build is waiting, not an aborted pipeline. A completed run with
unexecuted required stages (`stage_completion` on `mrwp_ecs`, `mrwp_local`, and `auth_ecs_ui`)
is a real collection failure (`Blocked`). Actual evaluated test failures are captured as report data
using `distinct_tests_pass_any` across retry attempts (`Attempt 1`, `Attempt 2`, ...).

## Capture one operation

`task --release <id> --phase build_verify --step <id>` runs that read-only capture
when its business inputs are available. To re-read UI test retries without invalidating
`auth_ecs` or `telemetry_verify`, run `rerun --release <id> --phase build_verify --step auth_ecs_ui --reason "..."`
(optionally `--param test_build_id=<id>`).

## Telemetry (`telemetry_verify`)

`telemetry_verify` runs automatically in-process (`kind: auto`) via Copilot Agency
(`agency.exe mcp kusto`) right after `auth_ecs` (without waiting for `auth_ecs_ui`), using the
captured current Authenticator APK version (`loadaccountsoperations | where AppInfo_Version == "<ver>" | count`).
Positive row count completes the step; zero/failed evidence blocks for owner attention
(and automatically re-checks on subsequent `release-drainer` ticks).

## RC summary notification (`rc_report_notify`)

Once `mrwp_ecs`, `mrwp_local`, `auth_ecs`, `auth_ecs_ui`, and `telemetry_verify` finish, run
`next --release <id> --deliver --json` so Python delivers the RC summary to Teams and emails
the full HTML RC report directly via Agency MCP.

## Separate 3-leg `>=90%` quality gate (`rc_report_gate`)

All three UI test legs are reported and gated **separately** against the `>=90%` bar:
1. **MRWP ECS** (`UI+Stress >= 90%`, `distinct_tests_pass_any`)
2. **MRWP Local** (`UI+Stress >= 90%`, `distinct_tests_pass_any`)
3. **Authenticator ECS UI** (both `UIAutomator E2E Tests >= 90%` and `Monthly UI Tests >= 90%`, `distinct_tests_pass_any`)

Standard `approve --release <id>` at `rc_report_gate` is **rejected** if any of the three legs is below `90%`. Only if the team confirms lab/infra flakiness after reviewing failing tests and Kusto telemetry may the owner explicitly pass:
`approve --release <id> --override-threshold --comment "<why>" --json`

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


