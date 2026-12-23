# Android Release Agent & Mission Control Console

Deterministic monthly & hotfix release orchestrator (`Phases 0–8`, 64 steps) for Android Auth SDKs (`Common`, `MSAL`, `Broker`) and Microsoft Authenticator, paired with a zero-dependency local-first **Release Console PWA** (`release-agent/console/`).

**State standard:** state schema **6**. Runs are stored outside the repo tree in `C:\repos\android-complete\.release-runs\<release>\release-state.json` (gitignored).

---

## Quick Start (One-Time Corporate Windows Setup)

> **New release owner?** See [docs/ONBOARDING.md](docs/ONBOARDING.md) — or just open Copilot Chat in `android-complete` and run `/release-orchestrator set up my machine for a release` to automate prerequisite checks, installs, `.venv` sync, `PROD`/`TEST` setup, and Console launch.

No Docker or Scout installation is required. Dependencies are pinned in `requirements.lock` (Python `3.12`) and the Console PWA uses pure Node.js `>= 20` built-ins (`0` runtime npm packages) so behavior is identical across every corporate machine while preserving native Windows WAM/SSO access to `agency.exe`, `az`, and `gh`.

```powershell
cd C:\repos\android-complete\release-agent

# 1. One-time setup: verify CLIs, sync pinned .venv, and register auto-start + locked-PC wake-drain tasks
powershell -ExecutionPolicy Bypass -File .\setup\verify-env.ps1

# 2. Launch the Release Console PWA on http://localhost:4317 (after this, it auto-starts at logon)
.\start-console.cmd
```

In Edge or Chrome, click **Install App** in the header to install the Console as a standalone desktop app.

### Automatic Daily Launch & Locked-PC Execution

Running `.\setup\verify-env.ps1` (or `.\start-console.cmd` for the first time) automatically invokes `.\setup\install-autostart.ps1`, which configures:

1. **`AndroidReleaseConsole-AutoStart`** *(At Logon)* — starts `http://localhost:4317/` silently in the background whenever you sign into Windows, so you never have to run `start-console.cmd` each morning.
2. **`AndroidReleaseConsole-WakeDrain`** *(Daily `07:00, 09:00, 11:00, 13:00, 15:00, 17:00, 19:00`, `WakeToRun = True`)* — runs `.\setup\wake-drain.ps1`, waking the PC from Modern Standby, ensuring `:4317` is running, and triggering `POST /api/releases/scheduler/tick` (logged to `..\.release-runs\autostart.log`).
3. **AC-Only Keep-Awake (`setup\keep-awake-ac.ps1`)** — on Windows 11 Modern Standby (`S0`) laptops, `server.mjs` automatically holds `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` while Auto-Drain is enabled and the laptop is plugged into AC power (display still turns off and locks normally; automatically released on battery or when Auto-Drain is paused).

**Requirements for locked-PC runs:** keep the laptop **plugged in (AC power)**, **locked** (not shut down, hibernated, or signed out), and signed into corporate VPN / `az login` / Agency.

### Phase 8 Cleanup (After Your Release Finishes)

When your monthly release rotation is complete (Phase 8 `cleanup.remove_local_autostart`), unregister both scheduled tasks from your machine:

```powershell
powershell -ExecutionPolicy Bypass -File .\setup\uninstall-autostart.ps1
# Optional: also stop the running local Console daemon on port 4317
powershell -ExecutionPolicy Bypass -File .\setup\uninstall-autostart.ps1 -StopServer
```

> Pass `-SkipAutoStart` to `.\setup\verify-env.ps1` if you only want to sync `.venv` without registering scheduled tasks.

---

## Architecture Highlights

1. **Persistent Release Mission Control (`release-agent/console/`):**
   - Replaces chat-printed Markdown status tables with a live SSE-driven split-pane board:
     - **Top 6 Telemetry & Pipeline Cards:** (1) Release Orchestrator Pipeline, (2) MRWP (`Local` & `ECS`) + Current Version `v(N)`, (3) Authenticator Build (`ECS`), (4) Authenticator UI Testing, (5) SDK & App Versions (`Broker`, `MSAL`, `Common`, `Auth App`), and (6) Play Store Rollout (`Beta → 5% → 25% → 50% → 100%`).
     - **Octagonal `⬡ Entry Gate`:** Day-0 environment, permission, and Key Vault signer readiness checks directly above `P0`.
     - **Color-Coded Phases `P0–P7`:** Emerald green (`Completed`), Sky cyan (`Current`), Warm amber (`Next`), and Slate (`Upcoming`).
     - **Zero-LLM Deterministic Controls:** 1-click `Approve Gate`, `Preview & Execute Write` (`review_hash`-fenced), `Skip`, `Complete Manually`, `TEST` vs `PROD` profile toggle, and dynamic `Rerun` parameter forms execute in `<100ms` via a warm Python `console-rpc --stdio` worker.
2. **Scoped Repo Skill Co-Processors (via Warm `agency copilot --acp`):**
   - Each step surfaces context-bound buttons that launch existing `.github/skills/*` (`/release-monitoring-report`, `/incident-investigator`, `/release-helper`, `/codebase-researcher`, `/kusto-analyst`, `/test-planner`, `/pbi-creator`) in isolated ACP sessions pre-populated with exact build IDs & versions, saving generated report links back onto the step.
3. **Native Scheduler & Direct Copilot Agency MCP (`orchestrator/agency_mcp.py`):**
   - The Console's built-in scheduler (`07:00–19:00/2h`, persisted in `.release-runs/console-scheduler.json`) runs deterministic Python `drain --deliver` ticks.
   - Owner alerts deliver via **Email** (`agency.exe mcp mail`) + **Console Web Notifications**. Agency **Teams MCP** is used strictly for workflow team/channel posts (automatically redirected to `SendMessageToSelf` under the default `test` profile).

See [AGENTS.md](AGENTS.md) and [docs/phases/](docs/phases/) for complete architecture and phase-by-phase runbook documentation.

---

## CLI Reference (Run from `release-agent/`)

| Intent | Command | Scope |
|---|---|---|
| Console JSON-RPC bridge | `console-rpc --stdio` or `console-rpc --op snapshot --release <id>` | Warm stdio / single-shot JSON API backing the Console PWA |
| Inspect status | `status [--details] [--json]` | Read local release status |
| Inspect / switch profile | `environment` / `set-profile --profile test\|prod` | View or switch `test` (safe pre-launch) vs `prod` targets |
| Execute one task | `task --phase <p> --step <s> [--retry]` | Run or reconcile the selected step |
| Start a fresh attempt | `rerun --phase <p> --step <s> --reason "<why>" [--param key=value]` | Evict stale downstream evidence and re-run with new inputs |
| Complete outside the tool | `complete-manually --phase <p> --step <s> --note "<what was done>"` | Owner-attested completion of any non-gate task |
| Waive a task | `skip --phase <p> --step <s> --reason "<why>" --json` | Waive any non-gate task with audit trail |
| Scheduled / manual drain | `drain [--deliver] [--json]` / `drain-log` | Advance ready steps, reconcile in-flight runs, and send owner email CTAs |
| Failure diagnosis | `diagnose [--phase <p> --step <s>]` | Extract pipeline/step failure evidence and RC-parity-safe triage |
| Inspect state version | `inspect-state --release <id> --json` | Inspect metadata without loading executable state |
`task --retry` can explicitly recheck a completed read-only operation. Identical
business facts preserve downstream work and frozen evidence; a real change
invalidates only declared consumers. This never repeats completed external effects.

## Owner controls at any workflow point

Every configured step supports an explicit new attempt. Every **non-gate** step
can also be skipped or recorded as manually completed, including blocked tasks
and tasks outside the current phase. The atomic operation does not drain siblings;
the default guided conversation then continues newly eligible work, including
affected consumers after a rerun, unless you explicitly requested only that step.
Approval gates still require their genuine decision or provider approval receipt;
skip/manual completion cannot substitute for approval.

```powershell
python -m orchestrator.cli step-info --phase bug_bash --step clone_plans_broker --json
python -m orchestrator.cli rerun --release 2026-12 --phase bug_bash --step clone_plans_broker --reason "Build a separately named plan" --param "name=December Broker - second pass"
python -m orchestrator.cli complete-manually --release 2026-12 --phase monitor --step bake_beta --note "Reviewed this release's crash report manually" --evidence https://example.test/release-review/123
python -m orchestrator.cli skip --release 2026-12 --phase partner --step samsung --reason "Not applicable to this release" --json
python -m orchestrator.cli task-history --release 2026-12 --phase bug_bash --step clone_plans_broker
```

`task --rerun` is equivalent to `rerun`. `step-info --json` lists the selected
step's typed public inputs; steps without configurable inputs accept no `--param`.
Effectful tasks accept **prepare** inputs, then freeze them before executing.
Omitted inputs reuse the previous attempt's selected values; provide only changes.
Internal scenario `step_defaults` such as `clone_id`, `fail`, or synthetic provider responses are not
public inputs. Broker `name` names the **test plan**, not its individual suites.
Authenticator creation exposes `name` for its release parent **suite**, plus `layout`.

A new attempt retains the previous state, frozen inputs/receipts, relevant resource
binding, pipeline snapshots and invalidated dependent results. It receives fresh
ownership and any required new write/send review. A differently named Broker plan
starts with a fresh binding; the original plan is neither renamed nor deleted.
`--retry` instead reconciles/rechecks the **same** attempt and cannot change its
frozen write inputs.

Explicit reruns ignore unrelated phase/frontier timing, not required readiness,
business prerequisites, halt/cancellation or genuine approvals. Conditional work
must be activated first. Active downstream effects/approvals must be settled before
their source can change.

Owner controls default `--confirmed-by` to the configured release owner and require
an explicit reason/note. If the previous runner or notification remains owned or
uncertain, obtain the owner's stopped-runner confirmation and add
`--prior-writer-stopped`. This archives uncertainty; it does **not** certify that
the old write succeeded or failed. Late results cannot complete the new attempt.
`rerun --prior-writer-stopped` and `step-action --owner-force-rerun` use this same audited
path, not an unchecked ownership reset.

Manual completion is `owner_attested`; a skip is `waived`. Neither is a provider
receipt. Optional `--result-file` accepts `{"outputs": {...}, "links": [...]}` as
owner context, not executable state or machine evidence. When later automation
needs a provider-bound plan/event/build identity, use the owning bind/adoption or
readback command; do not promote raw owner outputs into verified evidence.
The conversation adapter gathers these details rather than asking owners to
construct JSON or operate engine state.

## Record facts when they arrive

```powershell
python -m orchestrator.cli record-fact --release 2026-12 --phase bug_bash --step native_auth_signoff --note "Owner received the release-specific Native Auth sign-off" --json
```

A sign-off can be recorded while unrelated UI review remains pending. It is bound
to the relevant release, plan, engineer, and notification evidence. It does not
complete UI review or approve bug bash. If source evidence is missing, the engine
retains an **unverified owner claim** and states what still needs verification.
It does not pretend a claim is verified completion.

`done` is an alias for fact recording. `done`, `approve`, and `skip` record their
own operation; they do not automatically execute sibling tasks.

## Accept owner-completed results

Automatic receipts and owner-selected results are separate paths. A selected
artifact need not have the original automatic filename/bytes; its provenance and
applicability remain explicit.

### Existing Bug Bash invitation

```powershell
python -m orchestrator.cli adopt-bugbash-invite --release 2026-12 --result-file <event-observations.json> --confirmed-by owner@example.test --reason "Use my existing release invitation"
```

The result identifies the release, CCD, exact event ID, and owner-bound profile/event
observations. The command verifies organizer, complete typed attendees, times, and
the Teams meeting URL. Chat binding consumes that selected event without fabricating
an engine calendar-send receipt. No new invitation or message is sent.

Do not ask owners to construct observation JSON, operate hashes, or reset ownership.
The conversation adapter gathers actual tool results and asks only for the real choice
or stopped-writer confirmation.

## Preserve partial successes

`distribute-tests` retains its approved operation scope and OOF/OCE selections in
the owning verified-progress record. On restart it:

1. Reconciles attempted provider operations against exact release points.
2. Preserves verified applied changes.
3. Validates business inputs and original target identities.
4. Executes only still-needed approved corrections.
5. Rechecks receipts and live validity before completion.

Unchanged remaining work can reuse the original approval. A material source/selection
change needs explicit review; an ambiguous outcome remains held, not replayed.
If the owner completed all remaining original work outside the tool, the same
command accepts result-only `--manual-completion <evidence-url> --confirmed-by
<owner> --recovery-reason "<stopped-writer and completion confirmation>"`, without
provider reads. Uncertain attempts remain in history and the result is owner-attested,
not machine-verified.
The regression suite exercises interruption after 13 of 45 changes, including lost
readback, and proves the remaining 32 are applied without repeating those 13.

Integration/OneAuth writers retain their existing checked compound continuation and
owner-confirmed manual recovery options. Different adapters have different proof
requirements. The generic owner controls above are separate from provider-verified
continuation and never turn an uncertain operation into a verified success.

## Invalidate business consumers, not positional successors

[The workflow](config/phases.yaml) declares `depends_on` using a local ID or
qualified `phase.step`. These are business prerequisites and invalidation edges.
Sequential phase order remains scheduling order, not an implicit data dependency.

Reopening an assignment does not erase unrelated invitations, sign-offs, or later
work. Communications bind stable plan/RC identities, not mutable UI counts.
Changing actual RC/plan identity invalidates its real consumers.
Gate decisions are retained with invalidation metadata rather than deleted.

## Mandatory readiness & step-level tool validation

Every item in [readiness](config/readiness.yaml) and every step in [phases](config/phases.yaml)
is mandatory (`required: false` optional steps are deprecated and removed). Each step declares an
explicit `depends_on` list (`[]` = no prerequisites, runs immediately) and `required_tools`.
If a step fails because a required tool or connector is missing or misconfigured, only that
specific step fails with its explicit reason while all other independent and satisfied-dependency
steps continue executing to completion.

`sign` records only the explicitly named human confirmations; it does not probe
integrations. Use `verify` for requested automatic verification. A successful setup
or read is never blanket permission to write.

Physical readiness, on-call policy, relevant source identity, actual scheduling,
halt/cancellation, and human release gates remain enforced. No generic "continue"
message approves quality, publication, Remove RC Tags, or Beta Play Store start.

## Optional background accelerator (`release-drainer`)

```powershell
python -m orchestrator.cli automation plan --release 2026-12 --json
python -m orchestrator.cli automation obligations --release 2026-12 --json
python -m orchestrator.cli drain --release 2026-12 --deliver
```

Automations in `config/automations.yaml` act purely as non-blocking convenience
accelerators rather than hard dependencies:
- **`release-drainer`** runs every 2 hours during the workday (`07:00-19:00/2h`) to
  execute and drain eligible non-blocking steps (`drain --deliver`), reconcile
  in-flight async pipelines and ring bakes, append structured audit entries to
  `drain-runs.jsonl`, and send paced Scout-bot + email calls-to-action when human
  input is needed.
- Disabling or deleting any automation in Scout never blocks readiness, `status`,
  or manual progression, and background runs never auto-resurrect deleted workers.
- Chat sessions and `--scheduled` background runs serialize through
  `<runs-root>/<release>/.state.lock` and durable pre-IO claims (`D.claim` /
  `write_review.authorize`), preventing race conditions or duplicate execution.

## Environment profiles (`test` vs `prod`) and connector routing

Outbound communications and artifact prefixes are controlled by
[config/environment.yaml](config/environment.yaml) (`active_profile: test` by
default for safe pre-launch rehearsals; switch to `prod` with
`python -m orchestrator.cli set-profile --profile prod` when launching live).

Structured M365 Graph reads (`m365_access`, roster expansion, `workiq-read`) use
persistent Agency MCP (`agency.exe mcp workiq`) first and fall back to the verified
local WorkIQ CLI wrapper only if Agency is unavailable, preserving `shell=False`,
literal URLs, exact owner/resource binding, JSON validation, and explicit denial.

State contains compact facts/receipts. Immutable RC evidence lives under
`evidence\rc<N>`; bulky step, recovery, execution, resource, and delivery bodies
use content-addressed `evidence\records` files. Loading verifies hashes and identity
before hydrating original values. Missing/tampered evidence fails explicitly, with
no automatic provider refetch. Keep the whole release bundle together.

## Honest implementation coverage

Provider-backed operations exist through Phase 6 (`monitor` ring bakes and
Play Store stage promotions). Remaining Phase 7 (`partner`) human operations
record explicit owner-attested completion (`done` / `record-fact` /
`complete-manually`) when work is performed.

Progress distinguishes verified, owner-attested, waived, and manual-only coverage.
Checklist traversal is not proof of rollout or partner-store delivery.

## Extending and validating

- Add a co-located handler and [workflow entry](config/phases.yaml). Reuse typed
  outcomes, evidence authority, checked write ports, and explicit dependencies.
- `manual_result: true` enables only a domain-verified adoption path; it is not a
  generic completion bypass.
- Keep secrets/private observations outside source control. Use configured targets,
  not hardcoded recipients or identities.
- Update the [skill](skill/SKILL.md) and its focused references with public behavior.
  Older audit records in [docs](docs) are historical, not the current interaction contract.

```powershell
python -m pytest tests\test_phase3_human_contracts.py tests\test_rc_report_delivery.py tests\test_ado_write_review.py tests\test_structured_fetch.py -q
python -m pytest tests --validation-suite=core -q
python -m pytest tests --validation-suite=full -q
```

The existing harness blocks real provider/network calls. Use synthetic fixtures,
not the live release, for interruption, adoption, and replay tests. Setup/install
remains an explicit separate task through the existing bootstrap.
