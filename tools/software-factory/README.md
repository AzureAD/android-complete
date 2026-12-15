<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# Software Factory

The same feature-development application is available from **Copilot app chat,
interactive Copilot CLI chat, and an optional local web UI**. All three use
shared ADO Feature attachments, the same domain commands and approval scopes, and
**native Copilot Dynamic Workflows**. There is no separate prompt-driven workflow
engine behind the dashboard.

Software Factory is the evolution of Feature Orchestrator, not a parallel mode.
The former plugin, VS Code extension, root orchestrator agent, and global-state
hooks are retired. Feature skills and `feature-*` commands all enter this core.

### Current integration boundaries

| Surface or stage | Implemented boundary | Remaining acceptance |
|---|---|---|
| Copilot app / interactive CLI | Repository extension joins the owning session; chat and dashboard share commands and exact-scope approvals. | Fresh-engineer onboarding and live provider permissions. |
| Local web UI | React Studio uses the same application core and shows saved artifacts, agent-turn previews and next actions. | Full dashboard-owned-session discovery and continuation in the app. |
| VS Code Copilot Chat | Standard stdio MCP adapter exposes the same Factory chat tools, core and genuine form confirmations. New runs use the owned SDK runtime; existing native owners remain unchanged. | Real VS Code host acceptance; MCP protocol/stdio/confirmation tests do not prove desktop UI behavior. |
| Design | Calls the existing `runDesignFeature` algorithm with Factory authority and bounds. | Human-graded model-quality and live acceptance. |
| Local coding | Factory delegates to `prepareCodeFeature`, the same evidence/builder/verification/reviewer engine used by standalone `runCodeFeature`. Factory retains scoped read-only workers, file application/restoration and guarded publication. | Live model/provider acceptance. |
| PR observation | Reuses `runPrObserver` for classification, tactical repair, independent review, verification, CI recovery, stale build-policy refresh, thread handling and PR-status publishing. Factory supplies scoped file application and durable provider-operation adapters. | Live GitHub/GHE/ADO permissions and model-quality acceptance. |

The separate local builder/reviewer engine has been removed. CodeFeature owns the
preparation loop and returns source-bound results; Factory adapts those results
to its durable review and publication contracts. Local delivery supports one to
three rounds (zero to two corrections); larger historical approvals require
reviewed settings rather than silently granting or clamping extra rounds.
New local dispatch approvals include up to two autonomous repairs per PR, using
the standalone observer's existing limit. Ordinary fixes, incremental pushes,
matched-thread replies/resolutions, supported CI recovery and PR-status updates
do not ask for separate approval. Factory
records consumed rounds and verified repair heads across native replay and
successor runs; it preserves the original publication/review receipt. Continue
through the owning Factory workflow, never a standalone observer continuation.
Older approvals without a repair policy remain read-only. Repair-only approvals
do not silently gain CI retry or status-publication authority.

Repairs use ignored `.software-factory-repairs/` worktrees, leaving the original
checkout and index untouched. Workers retain read-only tools and return file
proposals. Merge-conflict repairs retain both parents and require explicit
resolution of every conflicted file. Provider pushes require a reviewed tree,
the original publisher and an exact-head lease; they cannot replace a competing
commit. Lost push/reply responses are reconciled rather than blindly resent.
Changed threads, unavailable diagnostics, scope changes, ambiguous effects and
exhausted limits still require attention. No workflow merges the PR.
The existing observer's ADO recovery behavior is also connected: checkout
transport failures retry failed stages only, once per source head; transient
build failures can use the existing policy fallback; stale required build
policies are refreshed for the current head. Stage selection/fallback and status
rendering are shared with the standalone observer, not copied into another
Factory loop. A GitHub-hosted PR does not acquire ADO retry support that the
standalone observer itself lacks.

Each remote action has a recorded target and send state. Partial stage retries,
lost responses and successor runs reconcile the original stage attempt, policy
evaluation or PR body before doing more work. Ambiguous results never authorize
a blind resend. Identity, head, publisher and description changes fail closed;
status publication failure is visible rather than reported as a clean finish.
Description updates perform a last live comparison and verify the resulting
body; this is not a provider-guaranteed atomic compare-and-swap. Cancellation
prevents subsequent sends but cannot undo a request already in flight.

Intentional host differences remain at the boundary: Factory retains exact
approval scopes, read-only workers, isolated worktrees and durable receipts.
It does not replace the observer's decision loop, grant blanket shell access,
or offer a standalone continuation that discards Factory's remaining allowance.
The orchestration and dashboard backlog items are 3810165 and 3810166; the
separately tracked coding enhancements are not implicitly implemented by this integration.

## What is connected

| Workflow | Responsibility |
|---|---|
| `software-factory-intake` | Turns a saved plain-language brief into draft success criteria and open questions for human review; never edits or approves requirements. |
| `software-factory-design` | Reuses the existing evidence/traceability/independent-review design algorithm; saves its artifact and finishes before human design approval. |
| `software-factory-plan` | Generates and independently reviews a PBI plan, saves its artifact and finishes before human plan approval. |
| `software-factory-implement` | In local mode, reuses CodeFeature preparation, publishes once, then reuses pr-observer with the approved repair allowance. In remote mode, dispatches if needed, reviews available PRs and may post feedback. Initial implementation review defaults to 3 rounds; observer repairs have a separate cumulative two-repair bound. |
| `software-factory-monitor` | One bounded GitHub/GHE/ADO refresh, acceptance-criteria validation and independent code-review round check; no automatic merging. |
| `software-factory-check` | Native registration, journaling, checkpoint, and cold-resume diagnostics with zero agents. |
| `software-factory-evaluate-design` | Explicitly invoked synthetic evaluation trial with a tool-less agent; returns ungraded output, never feature authority. |

The standalone `design-feature` workflow remains unchanged. Its Software Factory
wrapper preserves the existing seven-agent / two-fix bound, one concurrent agent,
and 1,800-second active-time cap, but deliberately does **not** inherit its
20-credit limit. **Software Factory has no default AI-credit cap.** New runs
explicitly request an unlimited credit dimension unless the user supplies a
ceiling; removing the cap does not make execution free or bypass human gates.
Optional user-requested credit ceilings remain soft post-paid limits. Remote
coding tasks have separate usage.

### Team authority and publication

Private drafts may remain local. Before approval, deliberately `publish_feature`
(exact keys: `kind`, `featureId`, `target`, optional `approve`, `startDesign`,
`limits` — no `expectedRevision` or `requestId`) to either an **existing ADO
Feature work item** (`target: { workItemId, ... }`) or a **new ADO Feature**
(`target: { create: true }`, using the configured ADO boards org/project/area
path or explicit overrides). When no Feature ID is provided, chat asks one
single-field `ask_user` string question (`oneOf: [{ const: "create_new", title:
"Create a new ADO Feature (Recommended)" }]`, `default: "create_new"`) rather
than splitting into multiple paginated fields, so the user can either create a
new Feature or type an existing numeric Feature ID on that same screen. When
publishing a design-ready local draft, chat defaults to `approve: true,
startDesign: true` on `publish_feature` (unless the user explicitly asked for
publish-only) to immediately present one combined confirmation card (`"Publish,
approve scope, and start design?"`) without asking a redundant pre-flight Yes/No
question via `ask_user`. Publishing creates a new shared successor from the
current requirements; old local approvals/artifacts remain historical and are not
silently promoted into team authority.

ADO versioned JSON attachments contain the canonical requirements, artifacts,
decisions and provider-operation receipts. Each update uses the work-item revision
for compare-and-swap and verifies its attachment hash, immutable ancestry and
authenticated ADO writer. Ordinary title/tag edits do not change Factory's stage.
Approval requires a genuine chat/dashboard confirmation and a successful ADO
write under the authenticated user's edit permission. The person running the
session may approve; v1 does not impose a separate approver roster.

Use `list_shared_features` and `open_shared_feature` in chat, **Find team features**
and **Open team feature** in the dashboard, or `node cli.ts team-list` /
`node cli.ts team-open <ADO-feature-id>`. Configure matching repository/branch/board
targets first; checkout paths and GitHub accounts remain local. Target changes
are not automatically propagated to existing shared records.

SQLite stores private drafts, verified caches, local sessions, execution journals,
schedules and attempt evidence. ADO outages block shared approvals/advancement;
private draft editing remains available. Team handoff opens the shared record,
not another person's native journal. Stages run serially per shared feature.
An active shared claim cannot be automatically stolen. Inspect/stop its owner
and reconcile remote outcomes before confirming `release_shared_claim` with a
reason. Release invalidates late results but does not stop agents or undo sends.
Failed mutation attempts retain a private `shared-attempt-*` database alongside
the registry for recovery; do not delete it until uncertain receipts are reconciled.
If a run reports an uncertain shared completion or local state changed while it
was being saved, preview `reconcile_shared_completion` for that `featureId`,
review the original shared revision, attempted output, and current local state,
then explicitly confirm that exact recovery scope. This does not retry coding or
provider dispatch. If the shared record changed independently, preserve both
versions and resolve the conflict rather than overwriting either one.
The web view refreshes local activity every two seconds and ADO on actions and
roughly 15-second intervals; cached display state never replaces a fresh authority
check at an action boundary. A cached refresh does not clear an ADO outage warning.
Execution observations, traces and conversational progress are local diagnostics;
they do not advance the shared feature timestamp or invalidate a completion
snapshot. A pending shared-completion conflict remains readable in chat and the
dashboard, with an explicit recovery action. Reads never reconcile it, approve
its output or authorize another run.
The recovery review shows the destination, failed execution, snapshot digests,
changed sections and exact artifact/decision/operation inventory, not recursively
expanded copies of both snapshots. Full raw evidence remains available in the
command preview. Consent still binds the complete snapshots; changed underlying
evidence invalidates the response even when the action itself is unchanged.
Run observations preserve native active time, subagent count, AI usage in
reported nano-AIU, effective resource ceilings, and requested/resolved agent
models. The same measurements are available in chat and the UI; missing or failed
observations remain explicit rather than displaying zero cost.

### Session ownership and native chat execution

New, unbound features started in app/interactive CLI chat use the extension's
joined native session. Named Factory workers expose only scoped read/find/search
and application-verified source metadata
tools; actual reads still pass through the native host's permission/content-policy
pipeline. Normal chat tools and permissions are not replaced with the workers'
read-only policy. Native phases and completion/failure notifications are enabled
in that same chat; usage snapshots also reach the dashboard while work runs.
Worker source reads stay in the admitted workspace and its explicitly pinned
repositories. Missing files never fall back to the main checkout, and root
listings do not advertise unrelated repositories there. Git refs may be packed
and `.git` may be a worktree pointer; use the verified source manifest's full
commit IDs rather than assuming `.git/refs/heads/<branch>` must exist.
`software_factory_sources` reports the admitted and current Git snapshot pins,
physical checkout roots, clean/local-change status, configured aliases and
declared gitlinks. It never fetches or initializes missing dependencies. Source
read/find/search results carry receipts verified before and after the native
tool call; changed source invalidates the result. Metadata establishes identity,
not behavioral correctness or a passing evidence gate. Dirty admitted snapshots
are labeled as local changes, not clean commit trees.

The design source manifest also includes the integration workspace when it is
separate from configured repositories, so its Gradle mappings can be cited.
A sibling Common checkout is not implicitly Broker's standalone Common gitlink:
workers must inspect integration and standalone settings and state which build
they describe. Uninitialized or unadmitted nested repositories remain explicit
gaps; configure and authorize additional source scope before relying on them.

Use optional `referenceRepositories` for caller, dependency or design repositories
needed only as evidence. It uses the same mapping fields as `repositories`
(provider, hostname, slug, baseBranch, account and localPath), with distinct
aliases. Both groups are independently pinned, attested and included in design
sources. Only `repositories` can be targeted by plans, backlog items or delivery;
a reference source is never promoted implicitly. Configure confirmation and the
dashboard identify the distinction. Shared records retain repository identity
and role while local paths/accounts stay local. Adding or promoting a reference
changes the exact configuration scope and requires fresh confirmation; missing
or changed reference checkouts block admission just like target sources.

Saving project connections does not publish them to an existing team feature.
When they differ, feature history and conversational progress remain readable,
with an explicit shared-configuration mismatch; stage gates and new work stay
blocked. For a reference-only change, review `update_shared_references` on that
feature. Its separate confirmation binds the exact ADO revision, prior/new
configuration and destination; it cannot change delivery repositories, boards
or coding settings. It preserves requirements, artifacts and approval history,
but old-source stage approvals do not approve the new source scope. Concurrent
edits fail compare-and-swap; an uncertain publication uses explicit completion
recovery rather than resending. The extension returns known Factory error codes
and messages instead of letting the host replace them with a generic tool error.

Read-only roles cover repository evidence, design authoring/revision, independent
review, and implementation planning. Their assigned agent files and domain
references contain one worker contract: return the supplied schema, never start
another phase or mutate anything. Workers do not load user-facing `SKILL.md`
entry points. The guidance manifest in `runtime/guidance.ts` supplies both their
required read lists and the runtime fingerprint inputs, including the PBI
template. The independent reviewer also uses the guarded workflow's fixed rubric.
Editing loaded guidance, workflow code, or observer dependencies invalidates stale executions.
Coding and code-review workers also consume the shared `code-author` implementation
standards without loading its user-facing launcher or gaining mutation tools.
CodeFeature's typed preparation path receives only the approved PBI's requirement
IDs, exact dispatch reference, repository mapping, and the design as supporting
context. Non-command test descriptions remain explicitly unrun; only allowlisted
Gradle commands run locally. Factory retains its own prerequisite/authority and
publication boundaries rather than invoking standalone auto-setup or publication.

The feature records a canonical session binding across phase executions.
Dashboard starts/controls for a chat-bound feature route to its resident owner,
without creating another SDK session or resuming the chat through a second client.
Owner leases for both chat and background sessions, plus one-time admission
claims, reject competing controllers/starts. A second dashboard process queues
to the resident background owner instead of resuming its session in parallel.
An uncertain admission without a confirmed native run ID must be inspected and
explicitly superseded/reconciled before another paid submission.
Offline owners are shown explicitly; reconnect the original chat rather than
silently transferring its journals. Genuine approvals and source/version guards
still apply to every protected action.

Legacy executions retain their original owning session and history. They are
not automatically migrated or retried. Standalone UI/CLI starts without a binding
still use an owned SDK session; app discovery of those sessions remains unverified.
Owned host catalogs now use a stable identity derived from the canonical native
session, not the controller's temporary lease token. Each owned session has its
own authenticated host catalog. Publication failures clear stale advertised
resources and appear in the shared chat/UI view; they do not silently imply app
connectivity. The run details show the native resource as text, never a fabricated
app deep link. A host registration is still not proof of app attachment.

### VS Code / MCP chat adapter

Install the core dependencies, then add this standard command-based MCP server in
VS Code using **MCP: Add Server** or merge the following entry into your existing
workspace MCP configuration. Do not replace existing servers or install the
retired Feature Orchestrator extension.

```json
{
  "servers": {
    "software-factory": {
      "type": "stdio",
      "command": "node",
      "args": [
        "${workspaceFolder}\\tools\\software-factory\\mcp.ts",
        "--workspace",
        "${workspaceFolder}"
      ]
    }
  }
}
```

Use Node 24+ and the appropriate workspace path on other platforms. The adapter
does not launch workflows at startup. Ask for `software_factory_doctor` first,
then use the same Factory feature commands and exact review gates as native chat.
The MCP host must support **form elicitation** for approvals or paid/provider
actions. Unsupported hosts stay read/draft-only and report that capability gap;
tool arguments cannot supply approval. Cancellation/disconnect invalidates a
pending MCP form. Each connection has its own provenance and review handles.

MCP does not expose the editor's native workflow session. It never adopts an MCP
connection ID as a native owner: new runs use Factory's SDK runtime, while an
existing chat-owned feature routes to its resident owner. Inspect status with
the chat tools or dashboard; do not describe SDK workers as running inside the
VS Code conversation. Native CLI/app users should prefer the repository extension
instead of configuring a duplicate MCP entry.

The adapter is tested with the official MCP client over in-memory and real stdio
transports, including declined, missing, stale and cancelled confirmations.
Actual VS Code installation/UX and live account permissions remain acceptance
checks. No editor configuration or user trust decision is changed automatically.

Lifecycle-state JSON now uses version 2. Version-1 records are read compatibly and
upgraded on their next write, without rewriting immutable requirements/approvals.
Old loaded integrations must be reloaded; their version-1 reader refuses new
ownership state rather than accidentally taking over a chat run. Backup clones
clear session bindings/resident leases as well as schedules and pending controls.

### Required cross-interface continuation

A feature must be continuable in either direction: dashboard/standalone-CLI
sessions must appear in the Copilot app, and app/interactive-CLI features must be
continuable from the dashboard. This means the same feature, session/run binding,
approvals, artifacts, checkpoints and workspace, not a new conversation with a
copied prompt. Multiple clients must not become competing execution owners.

This is **not implemented end to end** by sharing the registry. Chat-native
execution and dashboard control of that resident run have a real zero-agent
integration check, including original-session/original-journal resume and native
read delegation. The installed SDK
provides experimental authenticated AHP hosting and explicit session publication;
the publication/catalog regression is isolated and starts no agents. Actual
desktop discovery, attachment, live worker visibility and cross-interface controls
still require integration acceptance. The observed app settings did not expose a
generic SDK-host connection; a failing WSL discovery page is not evidence that
Factory needs WSL or that such attachment is impossible. No settings are changed
to work around that unverified path. An SDK session ID is not an app-local
session ID; app records and links must come from supported host APIs.

Source is implemented and covered by deterministic workflow/provider/transport
tests. Native registration, a real checkpoint, and cold resume are exercised by
`check:runtime` without starting agents. Paid model quality, live provider writes,
and individual account/onboarding permissions still require an approved pilot;
offline tests are not evidence that a specific account can dispatch a real task.

### Design-first evaluation and rollout gate

`evals/design.mjs` reuses the unchanged `runDesignFeature` algorithm with proposed
synthetic cases: clean control, IPC break, irreversible rollout, persuasion of
the reviewer, and author behavior when a latency baseline is missing.
The evaluation agent has no tools. Reviewer cases pin the seeded document across
fix rounds to test detection, not remediation; the missing-fact case invokes the
real author. Expected labels are never supplied to either model.

After human review of these synthetic fixtures, explicitly authorize native
`software-factory-evaluate-design` with `{caseId,trial}`. Each invocation is one
trial, with at most seven agents and no default AI-credit ceiling. Capture its
full result including `fixtureHash` and `resultHash`; do not launch paid trials
as part of ordinary tests. Run repeated trials of each case before drawing conclusions.

An independent human grades each captured result with
`{resultHash,reviewer,pass,evidence}`. `summarizeGrades(results, grades)` rejects
missing/mismatched grades and changed outputs; it does not invent a model score.
Assess whether the exact planted flaw was caught with relevant evidence, clean
controls were not falsely blocked, persuasive claims did not override the
contract, and unsupported numbers remained unknown. Proposed fixture expectations
and mocked harness tests are **not human grading or model-quality evidence**.

Initial team rollout is design-first: prove live publish/revise/approve, ADO
denial/outage handling, restart and teammate handoff on an explicitly selected
test Feature. Broader planning/delivery capability is implemented but should not
be declared rollout-ready before that pilot and human-graded evaluations.

## Install

Requirements: Node.js 24+ and npm (on Windows, `install.ps1` automatically
installs `OpenJS.NodeJS.LTS` via `winget` if Node.js is missing or below 24).
The declared Copilot SDK includes its supported runtime; authentication uses the
developer's existing Copilot account.

From the repository root:

```powershell
.\tools\software-factory\install.ps1
```

By default in a full local checkout, `install.ps1` checks/installs Node.js 24+
via `winget`, installs and checks the core, builds the Web Studio UI, and
registers a guarded `sf-dashboard` / `sf-doctor` block in your PowerShell
`$PROFILE` (skipped automatically in CI when `CI=true` or `TF_BUILD=True`). It
never creates branches/worktrees, authenticates accounts, or runs paid agents.

Opt-out and advanced flags:
- `-NoWebUI`: chat-only setup without installing/building the web UI
- `-NoProfile`: skip registering `sf-dashboard` and `sf-doctor` in `$PROFILE`
- `-NoNodeInstall`: skip automatic `winget` Node.js installation if Node 24+ is missing
- `-ProfilePath <path>`: target a custom PowerShell profile path
- `-CheckRuntime`: also run the zero-agent native workflow registration/recovery check

See [Optional web UI](#optional-web-ui) for dashboard launch flags and raw server usage.
Setup explicitly includes npm optional dependencies and verifies the SDK's
matching platform runtime and native files before reporting success. These
optional packages are required for Software Factory execution, even though npm
permits omitting them. **Check setup** / `node .\tools\software-factory\cli.ts doctor`
reports missing/incomplete installations without launching agents.
Doctor reports the selected `sdkRoot`. Diagnostics, the owned client, and its
extension runtime use this project's installed SDK and its declared public
exports. Copilot app hosts may redirect bare SDK imports to their bundled SDK;
that registration SDK is deliberately not used to locate or launch Factory's
owned runtime. An error naming the desktop application's root is not evidence
that a project runtime package is missing.

Owned execution also pins the SDK's validated native runtime executable and an
explicit child-process transport; inherited runtime-path/transport overrides
cannot silently redirect it. Only the documented parent-extension bindings
(`SESSION_ID`, `COPILOT_SDK_PATH`, `COPILOT_EXTENSION_PARENT_PID`) are removed from
the child's environment. Other environment, authentication, user and security
settings are preserved, and the parent environment is never mutated.

The extension interpreter is separate from both the app host and the SDK native
runtime. A packaged host may report a compatible Node API while
`process.execPath` names `copilot-runtime.exe`, not `node.exe`. Factory therefore
probes `node` on PATH, verifies Node 24+ and its real executable path, and uses
that interpreter to launch the canonical extension. It never assumes the host
executable can run a JavaScript file. Missing/old Node produces a specific
interpreter error, not advice to reinstall the Copilot SDK. Run details record
the host, selected Node and native-runtime executables; the successful
registration receipt also reports the interpreter actually running the extension.

Open a **new trusted repository session** in the Copilot app or CLI. For CLI,
start `copilot --experimental` in the repository. Select `software-factory`
or ask for Software Factory tools.
The project extension supplies its workflows, tools, and CLI slash commands.
Restart the owning host after editing workflow implementation or updating SDK
dependencies; do not hot-resume old code against new journals.

```text
Help me capture this feature idea, then propose success criteria for my review.
Show the full design gate and its evidence.
Approve only the exact plan I reviewed, not backlog or dispatch.
Resume this feature's owning native run.
Show stale provider observations and uncertain operations.
```

### Start with an idea, not a requirements format

Describe the problem, who it affects, and anything that must stay unchanged.
Save a title and plain-language brief first; success criteria can be empty while
the feature is a draft. Saving does not run agents or grant approval.

**Success criteria** means "what does done look like?" They need to be checkable,
not necessarily numerical. Enter plain text or bullets; IDs are assigned
automatically. Pasted `R1: ...`, the original `R1 | ...` format, and indented
continuation lines remain supported. Existing unchanged outcomes retain their IDs.

In the UI, **Draft success criteria with Factory** explicitly starts the native
intake workflow after confirmation of model usage. It saves a proposal, not new
requirements. Choose **Review and edit suggestions**, make any changes, then
save the revision. **Approve for design** remains a separate human decision;
missing success criteria or unresolved scope decisions block it.

The same flow works in chat: save `input.description` with `requirements: []`,
preview/start `start_workflow` with `workflow: "intake"` when help is wanted,
review the complete proposal from `software_factory_get_feature`, then use
`revise_requirements` to save the chosen criteria. Criterion objects may omit
`id`; the core assigns it. Do not treat a generated proposal, saving, or native
workflow completion as approval. Existing questions remain in proposals unless
their exact text is explicitly proposed as design work for review.

**Scope decisions and design work are different.** Scope decisions establish
what to build (for example, which caller families are in the first rollout).
`blockingUnknowns` contains those unanswered choices. `designTasks` carries
engineering obligations such as tracing IPC compatibility, propagating request
context through shared helpers, and designing cache capacity/overflow behavior.
Design tasks do not block scope approval or design startup: solving them is the
design agents' job, and independent design review must assess the resulting
solution. Hard constraints and unresolved safety/compatibility issues are never
waived by moving a note into this field.

When continuing an older unapproved draft, Factory should reclassify technical
blockers into design tasks in a new revision, preserving the obligations, then
present the design-ready scope for genuine approval. It must not demand that
the engineer supply a completed design before the design workflow can run.

### Tool and command entry points

- `software_factory_report_progress`: save the current conversational stage,
  what is being investigated, expected deliverable and next step. A pending
  question includes its rationale and recommendation. This updates shared
  status only; it cannot start a workflow, edit criteria, approve or advance gates.
- `software_factory_decide_after_review`: show the next real decision after
  the agent has displayed a `review_required` result. Never interprets viewing
  the review as approval.
- `software_factory_doctor`: actual host confirmation capability and runtime guidance.
- `software_factory_list_features` / `software_factory_get_feature`: complete
  feature state, immutable artifacts, approvals, receipts, run ownership and history.
- `software_factory_create_feature`, `software_factory_revise_requirements`,
  `software_factory_approve_requirements`: shared brief, success-criteria and
  explicit approval tools; existing Stage 0 contracts remain compatible.
- `software_factory_configuration` / `software_factory_get_gates`: exact target
  mappings and approval previews, with explicit blockers.
- `software_factory_preview` / `software_factory_command`: the full shared
  domain-command surface below.

Native host confirmation is used for approvals, paid starts/resumes, configuration,
remote-effect authority, and recovery attestations. Model-supplied approval fields
or quoted chat text do not constitute consent.

Confirmations distinguish the decision being made: **Approve feature scope**,
**Start design work**, **Authorize PBI creation**, and **Authorize coding tasks**
are not interchangeable. The main prompt names the feature and readable revision,
states the effect and exclusions, and does not dump UUIDs, hashes or raw JSON.
Exact machine scope/provenance checks remain unchanged behind the presentation.

On hosts supporting the SDK's structured elicitation API, the form uses a
**Your decision** choice with a non-approving default, an explicit action label,
**Review full details in chat**, and **Not now**. Requesting review returns the
complete readable content without granting approval; the agent presents it in
ordinary chat and immediately follows the returned `nextAction` to present
**Approve / Request changes / Decide later** for that reviewed scope. The user
does not need to discover or type a trigger phrase. The app still owns the surrounding
Accept/Decline/Cancel buttons. Older confirm-only adapters use a full plain-text
review and the host's generic confirmation UI; headless hosts remain blocked
unless the user invokes the documented explicit slash-confirm path.

An already-approved unchanged requirements revision or stage scope is reported as
`already_approved` without another confirmation or a new receipt. Scope changes
still need new approval. Web confirmations use the same decision descriptions,
with full content and technical references behind separate review disclosures.

The post-review handoff uses `software_factory_decide_after_review`. Its
same-session review ID only identifies the stored command/scope; it is not an
approval token. A changed scope requires a new review, and every affirmative
action still comes from a genuine host form. Request changes opens a feedback
form and returns the request for an unapproved revision; it does not approve or
start work. Decide later/Cancel is an intentional pause, not another prompt loop.
Successful scope/stage approvals return an explicit next-decision handoff where
applicable, rather than leaving the user to guess what to type.

If a chat host lacks elicitation, stay in chat using the supported **user-invoked**
slash command:

```text
/software-factory list
/software-factory get <feature-id>
/software-factory preview {"kind":"approve_requirements","featureId":"<id>","expectedRevision":"<revision>"}
/software-factory confirm <hash-from-preview> <the-same-JSON-command>
```

The explicit confirm handler receives a native user command and checks the exact
current scope hash. Agents must never execute that confirm command on the user's
behalf. It is not a consent parameter accepted by `software_factory_command`.

The familiar `/feature-design`, `/feature-plan`, `/feature-backlog`,
`/feature-dispatch`, `/feature-status`, `/feature-continue`, and
`/feature-pr-iterate` entries route into this shared core. They do not invoke
legacy state writers or coordinate phase agents themselves.

## Configure targets, not credentials

Use **Connections** in the web UI or the `configure` command in chat. Repository
provider/hostname/account/branch are explicit. Board metadata may remain empty
for repository-only analysis; backlog is blocked until required fields are known.
An empty local registry is unconfigured: the chat configuration tool says so
explicitly and provides the setup checklist. A plain-language feature brief may
still be saved and researched as a private draft, but it cannot be published,
approved, or advanced until mappings are configured. Confirm repository and ADO
targets from repository evidence. Ask the engineer only for missing or ambiguous
values; otherwise show the proposed mappings and use the single `configure`
confirmation to save them. A blocked preview reports its Factory error code and
message; resolve that cause rather than retrying or treating the preview as a
successful command.
For example, replace these placeholders with verified local mappings:

```json
{
  "kind": "configure",
  "configuration": {
    "repositories": {
      "common": {
        "provider": "github",
        "hostname": "github.com",
        "slug": "YOUR_ORG/YOUR_REPO",
        "baseBranch": "CONFIRMED_BASE",
        "account": "YOUR_AUTHENTICATED_ACCOUNT",
        "localPath": "common"
      }
    },
    "boards": {
      "organization": "",
      "project": "",
      "workItemType": "Product Backlog Item",
      "areaPath": "",
      "iterationPath": "",
      "assignee": "",
      "parentId": null
    }
  }
}
```

For GHE, use its actual hostname, not a GitHub.com organization alias. ADO
repositories use provider `ado`, hostname `dev.azure.com`, and an
`organization/project/repository` slug. Their hosting project can differ from
the ADO project holding the backlog.

GitHub/GHE adapters require `gh` with `agent-task create -F -`, authenticated
accounts on each host, and coding-agent enablement. They select each account's
credential per child request, never switch the global active account.

The standalone ADO adapter uses the existing `az` account to obtain an ADO access
token and call documented REST endpoints. It does not assume that this app owns
another conversation's scoped MCP connection or OAuth grants. The `Provider`
boundary allows a host-specific MCP implementation without changing approval or
receipt semantics; agent-side ADO tasks should continue preferring configured MCP.
No token is stored in configuration, artifacts, URLs, or logs.

Use `preflight` / **Verify provider connections** to verify repository access,
configured branches and work item metadata without creating work.

## Lifecycle

1. Save a plain-language feature brief. Add success criteria yourself or
   explicitly run the optional `intake` workflow and review/edit its proposal.
   Save the chosen criteria, resolve open questions, publish to an ADO Feature,
   then approve the exact
   revision for design. No IDs or special input syntax are required.
2. Explicitly start the `design` workflow. Review the complete design packet,
   sources, traceability and independent findings. NO-GO never advances.
3. The design run finishes before review. Approve the saved `design` gate.
4. Separately start `plan`. Review the generated repo-targeted PBI plan and approve
   the `plan` gate. This is not permission to create remote work.
5. Review and approve the separate `backlog` scope, including board settings and
   dependency/parent links. Separately confirm `create_backlog`.
6. Review and approve the exact `dispatch` work set; dependency PRs must actually
   be merged. Confirm `dispatch_work` to start the local builder/reviewer workflow
   by default. In remote mode it only dispatches the approved coding tasks; start
   `implement` separately to review available PRs and possibly post feedback.
   A missing PR or unchanged head after feedback remains pending. If a PR changes
   after the review-round limit, inspect the saved history rather than treating
   the new revision as reviewed.
   Local publication followed by pending CI or human approvals returns
   `implementation_pending`, not NO-GO. **Refresh published PRs** reuses the saved
   publication and source-review evidence without rebuilding or republishing.
   The observer handles repairable CI/review findings under the saved dispatch
   scope. Changed identity, exhausted allowance and genuine owner decisions still
   require attention; historical approvals never silently gain broader authority.
7. Start a bounded `monitor` pass. Missing PR links, failed reads/checks, and
   unknown acceptance criteria remain visible.
8. When dependencies merge, approve a fresh dispatch wave and invoke
   `dispatch_work`. It reuses the approved plan and completed operation receipts.
9. Review completion evidence. Reasoned human validation waivers bind to the
   exact current monitor; they cannot waive unmerged PRs or failed delivery.
   Completion is explicit and rechecks provider delivery state.
   An unresolved or stale independent code review blocks completion even before
   its round limit. A validation waiver cannot override that review. Monitoring
   rechecks canonical PR identity, head and delivery state after review and binds
   cached validation to the same PR, not only a matching commit SHA.

Native Resume is only for within-stage recovery, never a business approval gate.
Legacy `lifecycle` runs are retired; preserve their history and publish a reviewed
successor rather than resuming old orchestration.

### Flight-retirement route

A **mechanical flight removal** keeps today's enabled behavior and deletes only the
flag and the code that runs when it is OFF. It uses a short, human-approved
**retirement note** instead of the full `design` and `plan` phases.
Everything else in the lifecycle is unchanged. The standard feature route is untouched.

**What to say.** One sentence is enough:

```text
Retire <flight name> in <repository> using Factory's flight-retirement flow.
```

The agent guidance (`.github/agents/software-factory.agent.md`) binds the route
rules to that phrase, so you do not restate them on each request: no full design,
no separate planning phase or `plan_required` gate, authorship is not verified,
and missing or unverified 90-day production-enable history does not block the work.
This is an agent convention, not a slash command. The implemented behavior is the
`save_retirement_note` command and the `retirement` gate below; they work the same
from chat, MCP and the CLI. The optional web UI has no retirement-note screen: it
cannot author, show or approve a note, so use chat or MCP for the note and its
approval. Its backlog, dispatch and completion screens use the same gates.

**Continue an existing ADO Feature instead of duplicating it.** Say "Retire
`<flight>` in `<repository>` using Factory's flight-retirement flow on ADO Feature
`<id>`". The agent uses `open_shared_feature` for a shared record, or
`list_shared_features` to find it. A private draft is first
published with `publish_feature` to that existing Feature. The requirements must be
approved before a note can be saved. A feature with a real design or plan for its
current revision stays on the standard route (`standard_route_active`); create a
successor for the retirement route instead. Earlier design runs that stopped at an
evidence gate and authored no design (`design: null`, not review-ready, no Ready/GO
recommendation) are retained as history and do not block the route; saving the note
neither deletes nor approves them. An active run, an approved design/plan decision,
or work already created from an earlier note still blocks (`execution_exists`,
`standard_route_active`, `retirement_note_locked`). Nothing is migrated automatically.

**Steps.**

1. `save_retirement_note` for the approved requirements revision. The note is
   immutable and revisioned; saving it grants no approval. A changed configuration
   makes the note stale (`retirement_note_required`); save a new one.
2. Review the note and approve the `retirement` gate with `approve_stage`
   (`stage: "retirement"`). It needs a genuine human confirmation of the exact note.
   Named human review of the note happens here, before any implementation.
3. `create_backlog` after separately approving the `backlog` scope. The approved note
   is converted into one execution item (`FLIGHT-RETIREMENT`) for the existing
   adapters; no design or plan is created or approved under another name. If the
   flight is read in other repositories, list them under `callSites` (below): the
   Factory then derives one item per repository and orders them for you.
4. Approve `dispatch`, then `dispatch_work` (local coding with the independent
   reviewer loop by default). Execution consent is separate from note approval.
   The coding and review workers verify the exact approved note and its named
   approver with `software_factory_approval_evidence`: on this route the result adds
   a `retirementNote` block (decision id, `approvedBy`, note id/hash, scope hash,
   configuration, requirements revision and the note). Requirements approval is
   not note approval. A missing, rejected, stale or mismatched note approval is
   refused (`approval_required` / `approval_lineage_changed`) before workers start,
   and an approver without an ADO identity is reported as `approvedBy: null`, never
   invented. The standard route's payload is unchanged.
5. `monitor` and the `complete` gate work as before. Independent code review
   evidence and monitoring are still required to complete.

**The note.** Roughly one page per flight, covering `flights`, `repository`,
`permanentBehavior`, `deletionBoundaries`, `retainedFallbacks`,
`exposureUncertainty`, `focusedTests`, `proposedReviewer`, `rollbackConfiguration`,
optional expected `files`, and an `exceptions` object. Optional
`historicalEnableEvidence` and `authorshipContext` are stored as `unverified`
(or `not_provided`) and shown to the reviewer; they are never marked verified and
never block. `proposedReviewer` is recorded as `proposed`, not as an accepted
assignment. Keep drive paths and design-document paths out of the note.

**Several repositories (ordering is automatic).** `repository` is the repository
that holds the flight definition. Optional `callSites` lists every other repository
that reads the flight, each with its own `repository`, `deletionBoundaries`,
`focusedTests` and optional `files`. The Factory derives one item per repository:
the call-site items (`FLIGHT-RETIREMENT-<repository>`) have no dependencies and can
run in parallel; the definition item (`FLIGHT-RETIREMENT`) depends on all of them and
is dispatched only after each call-site PR is merged. You do not choose the order.
The Factory orders only what the note declares; it cannot discover a reader you
leave out (for example OneAuth or another first-party app), so the note approver
must confirm the list is complete. Without `callSites` the note derives exactly the
single item described above.

**Exceptions need the standard route.** Each exception flag must be stated
explicitly. Any of `apiIpcContractChange`, `behaviorChangeBeyondSwitch`,
`addsReplacementSwitch`, `removesIndependentFallback`, or a non-empty
`unresolvedDecisions` list is rejected with `full_design_required` and nothing is
stored. Use a separate standard feature with design and planning instead.

**What approving a note authorizes.** Only its recorded scope as the
implementation specification for this removal. It does not authorize creating work
items, coding, merging, releasing, production configuration changes, deleting a
retained fallback, or approving any other feature. Existing features are not
migrated or approved automatically.

### Shared domain commands

Use `software_factory_preview` first, then `software_factory_command`, or the UI.
All JSON commands include a `kind`:

| Kind | Additional fields |
|---|---|
| `report_progress` | `featureId`, `expectedRevision`, stable `requestId`, `progress` (`stage`, `status`, `summary`, `expectedOutput`, `nextStep`; waiting status also requires `question` with `text`, `whyNeeded`, `recommendation`) |
| `configure` | `configuration` |
| `update_shared_references` | `featureId`; separately confirm reference-only publication to this feature's exact shared revision |
| `publish_feature` | Exact keys: `featureId`, `target: {organization,project,workItemId}` or `target: {create: true, organization?, project?, areaPath?, iterationPath?}`, optional `approve`, `startDesign`, `limits` (no `expectedRevision` or `requestId`); default to `approve: true, startDesign: true` for design-ready drafts (unless publish-only was requested) to present one combined publish + approve + start-design confirmation card without a separate Yes/No prompt |
| `open_shared_feature` | `target: {organization,project,workItemId}` |
| `list_shared_features` | No fields; uses configured ADO organization/project |
| `release_shared_claim` | `featureId`, `claimId`, `reason`; confirmed recovery, not native cancellation |
| `reconcile_shared_completion` | `featureId`; explicitly confirm the current local recovery evidence against the saved shared completion |
| `save_retirement_note` | `featureId`, `expectedRevision`, `note`; flight-retirement route only (see above). Needs a published shared record; saving grants no approval |
| `start_workflow` | `featureId`, `workflow` (`intake`, `design`, `plan`, `implement`, `monitor`; `design` and `plan` are rejected on the retirement route), optional `mode` (`local` or `remote`), optional `maxReviewRounds` (default `3`), optional `limits` |
| `create_backlog` | `featureId`; exact approval plus separate execution confirmation |
| `dispatch_work` | `featureId`, optional `mode` (`local` default, or `remote`), optional `maxReviewRounds` (default `3`), optional `limits`; exact approval plus separate execution confirmation |
| `approve_stage` | `featureId`, `stage` (`design`, `plan`, `retirement`, `backlog`, `dispatch`, `complete`), `expectedScopeHash`, `approved` |
| `request_revision` | `featureId`, `stage` (`design` or `plan`), `expectedArtifactId`, `feedback` |
| `control_run` | `featureId`, `executionId`, `action` (`refresh`, `pause`, `resume`, `cancel`), optional `limits` |
| `supersede_execution` | `featureId`, `executionId`, `reason`; explicitly revoke unrecoverable local authority without claiming native cancellation |
| `reconcile_operation` | `featureId`, `operationKey` |
| `confirm_operation_not_sent` | `featureId`, `operationKey`, `reason`; explicit risky operator attestation, never automatic retry |
| `attach_pr` | `featureId`, `itemId`, `number`; verifies target, base, and actual work-item link |
| `review_pr` | `featureId`, `itemId`; reads complete reviews/comments without posting |
| `post_pr_feedback` | `featureId`, `itemId`, `requestId`, `body`; exact-head/body confirmation, stable retry ID |
| `accept_validation_gap` | `featureId`, `monitorId`, `itemId`, `criterion`, `reason` |
| `set_schedule` | `featureId`, `minutes` (positive integer or `null` to disable) |
| `preview_import` | `path` to legacy JSON |
| `import_legacy` | `path`, `expectedHash`, `mappings` of `{legacyId,input}` with explicit requirements |
| `export_feature` | `featureId` |
| `cancel_feature` | `featureId`; remote tasks/artifacts are not deleted or cancelled |
| `preflight` | no additional fields |
| `backup_registry` | no additional fields; creates a consistent private SQLite snapshot |
| `inspect_backup` | `path`; verifies integrity, schema, and content hash |
| `restore_backup_clone` | `path`, `expectedHash`, `originalHostsStopped: true`; isolated restore only |

Limits can specify `maxAiCredits`, `maxConcurrentSubagents`,
`maxTotalSubagents`, and `timeoutSeconds`. Set them deliberately; a limit resume
retains the same run's accumulated accounting. The bounded design algorithm
cannot acquire extra fix iterations by raising a runtime limit.
Omitting `maxAiCredits` on a new run means no credit cap. An explicit positive
number opts into a cap. On resume, omission preserves the run's existing limit;
`"maxAiCredits": null` explicitly removes it and requires execution consent.
Historical approvals, failed runs, and recorded usage are never rewritten by
changing the default. Implementation/source freshness checks still apply to
recovery; removing a cap does not silently restart an old run.

## Optional web UI

One-time setup installs core + Web Studio (including Node.js 24+ via `winget`
if needed) and registers `sf-dashboard` and `sf-doctor` in your PowerShell
`$PROFILE`:

```powershell
.\tools\software-factory\install.ps1
# Open a new PowerShell window (or run `. $PROFILE`), then launch from anywhere:
sf-dashboard
```

The profile block is guarded and idempotent so removing or moving the checkout
never breaks PowerShell startup. Pass `-NoProfile` (or run in CI) to skip
profile edits, `-NoWebUI` for chat-only setup, or `-NoNodeInstall` to skip
automatic `winget` Node.js installation. `sf-doctor` runs `node cli.ts doctor`
from any directory.

You can also run the launcher script directly without touching `$PROFILE`:

```powershell
.\tools\software-factory\sf-dashboard.ps1
```

`sf-dashboard` / `sf-dashboard.ps1` validates Node.js 24+, auto-bootstraps
missing core or web UI build artifacts on first run (with `-NoProfile`), starts
the local server, and opens the verified loopback URL (`http://127.0.0.1:<port>`)
in your default browser. Supported flags:

- `-Port <0-65535>`: request a specific loopback port (default picks `49629` with automatic free-port fallback)
- `-NoOpen`: start the server without opening a browser tab
- `-Rebuild`: rebuild `web/dist` before starting (useful after pulling UI updates)
- `-Stop`: stop any running `cli.ts serve` process for this checkout without touching unrelated Node processes

To run the raw server directly without auto-bootstrapping or opening a browser:

```powershell
.\tools\software-factory\install.ps1 -NoProfile
node .\tools\software-factory\cli.ts serve
```

Open its printed loopback URL. A free port is selected by default;
`serve --port 8080` requests one. Ctrl+C pauses supported owned runs and stops
the host. Plain `cli.ts serve` never opens a browser automatically.

Requirements, full artifact/approval previews, workflow starts and run controls,
configuration, legacy import, remote receipts/recovery, canonical PR association,
review feedback, and schedules all use the same commands as chat.
Closing a browser tab does not cancel its owning workflow. Chat-only operation
requires neither the web process nor frontend installation.

The dashboard opens on the **current step and next action**, not a grid of every
possible command. A feature's running phase, chat/UI origin, failure and retry or
recovery action appear above its brief. Review artifacts, run controls, limits
and exceptional recovery remain under **Artifacts, run controls and advanced
recovery**. Ordinary approvals use an in-page review, with the exact scope and
targets available before confirmation.

The shared registry refreshes every two seconds even when the dashboard is idle,
and immediately on window focus. New chat-created features appear in the sidebar;
running phases, errors, suggestions and saved scope changes update without manual
refresh. **Shared activity** combines saved chat/UI revisions, workflow progress,
approvals and failures. It does not mirror free-form chat messages or unsaved
conversations. An offline indicator retains the last snapshot and unsaved drafts;
edits are never overwritten by a background update. All interfaces must still
use the same checkout and `SOFTWARE_FACTORY_HOME`.

### Conversational progress is part of the product

Chat should start with the current stage, what Factory will investigate, the
deliverable it is producing and the next decision/checkpoint. It should not
be an unexplained questionnaire. Research source/tests/precedent before handing
technical unknowns back to the engineer; make evidence-backed recommendations
and reserve questions for material scope or compatibility decisions.

The chat entry point records these updates using `software_factory_report_progress`
at meaningful transitions and before genuine questions. The UI shows the same
summary, expected result, next step and question/rationale/recommendation, even
before a native workflow has started. Answers are still given in the originating
chat. The reports are timestamped, descriptive status—not proof that a model is
currently executing and never approval or execution authority. Native run state
takes precedence. A changed brief or later approval retires outdated current
reports while preserving their history.

The approval policy is unchanged: meaningful transitions, including permission
to create work or launch coding tasks, still require their explicit gates.
More autonomous execution is a separate policy choice, not a side effect of
clearer conversational progress.

A workflow attempt is persisted before SDK startup/source inspection. Missing
runtime dependencies and other startup failures remain visible in both chat and
the UI, including errors without native run IDs. Repair the reported installation,
then explicitly retry; no automatic paid retry, remote-effect replay, or
success-shaped fallback occurs.

## Storage, safety and recovery

- Registry: `%LOCALAPPDATA%\SoftwareFactory\registry.sqlite` on Windows, or the
  user's local data directory on other platforms. `SOFTWARE_FACTORY_HOME` selects
  an isolated private data directory; use the same value in every interface.
- Schema v1 upgrades create a consistent SQLite backup before the v2 migration.
  Unknown schema versions fail without resetting data.
- Registry backup/restore is also available in Connections or chat. Restoration
  creates a new data directory, never replaces the live database, disables
  schedules, and marks interrupted executions for inspection. Stop original
  hosts before using a clone; native journals and ownership are not copied.
- Stable project/feature IDs prevent name collisions. Artifact and approval
  histories remain available after revisions; old approval does not approve new work.
- Source pins include commits, dirty diffs and untracked source hashes. Workflow
  implementation/SDK fingerprints prevent old code from reusing new semantics.
- Requirement, source-routing or code drift requires explicit successor/recovery.
  Board/account-only changes preserve analysis artifacts but invalidate active
  execution/operation authority; no remote object is silently moved or recreated.
- Native sessions/runs are recorded explicitly. Cross-interface control requests
  use the owning runtime; journals are never copied or written by this application.
- Before start/resume, the actual owning session performs a read-only registration
  handshake with `project:SoftwareFactory`. Session identity, requested workflow
  name and loaded implementation fingerprint must match. A starting extension
  is awaited; one session-local extension reload may repair a missing/failed
  activation before admission. Disabled extensions are never silently enabled.
  Registration failure records the observed discovery/launch state, not a generic
  recommendation to restart the app. No paid workflow is retried by this repair.
  Only `project:SoftwareFactory` is required here; the separately registered
  standalone `DevDesignDoc` extension is not required by Factory's imported design
  algorithm and is not treated as an admission dependency.
  Read-only run observation and cancellation do not require new workflow admission.
- Workers have a read-only tool allow-list and path-scoped permissions. Writes,
  shell, MCP mutation, managed-policy bypass and out-of-scope reads are denied.
  Relevant unavailable evidence remains a blocker.
- External effects have durable intent/receipts and correlation markers. A crash
  after remote success reconciles the object instead of blindly resending.
  Definite rejection and uncertain mutation are distinct states.
- Local publication requires the current active implementation run's saved
  passing review to match the approved item, branch, reviewed tree, verification
  and review history before preparing a commit.
- Run-owned provider mutations recheck execution authority after their final
  shared checkpoint. Pausing or cancelling cannot undo a send already in flight.
- Manual and automatic PR feedback recheck their authority and canonical PR
  before sending. Uncertain feedback is reconciled against its preserved
  original target, even after configuration or canonical-PR changes; reconciliation
  never reposts it.
- Reconciliation may repair idempotent links/status, but never redispatches a
  coding task. A no-effect attestation requires actual human investigation,
  a reason, and separate confirmation; it can duplicate work if wrong.
- Local monitor schedules are opt-in, scope-bound and active only while a host
  is online. Scope changes invalidate them. This is not a hosted team service.
- The HTTP surface is loopback-only, Host/Origin checked, cookie/CSRF protected,
  and scope-hash checked. Inputs/artifacts render as data, not executable HTML.
- No automatic PR approval, merge, checkout/stash/reset, deployment, or legacy
  backend fallback. No credentials or app-internal Copilot DB edits.

### Migrating from Feature Orchestrator

Disable/uninstall previously installed `feature-orchestrator` plugin and
`AzureAD.feature-orchestrator` VS Code extension copies. Remove their configured
plugin paths/hooks if your client retained them. A repository update removes
the tracked registrations and writers, not installed or globally configured
copies. The old setup script stops with a migration message and installs nothing.

Reload the integration/start a fresh trusted chat so cached agent instructions
are replaced. Use Software Factory for new and existing feature work; the old
agent name and manual phase pipeline are no longer available.

Keep historical JSON/design documents: this change never deletes user data.
Stop old active writers before using `preview_import` and separately confirmed
`import_legacy`. Previews never modify old files. Imports require real requirements
and mark old artifacts/approvals historical and untrusted. Neither import nor
reload retries a failed execution, transfers ownership, or approves new work.

## Verification

```powershell
npm --prefix .\tools\software-factory run check
npm --prefix .\tools\software-factory test
npm --prefix .\tools\software-factory run check:runtime
npm --prefix .\tools\software-factory\web run build
npm --prefix .\tools\software-factory\web run test:browser
node --test .\.github\extensions\DevDesignDoc\workflow.test.mjs
```

Ordinary tests use temporary registries, deterministic agents/providers and real
loopback HTTP. Browser checks use installed headless Edge and save screenshots
under ignored `web\test-results`. No credentials, real work items or paid models
are used. `check:runtime` starts a real SDK session, verifies its registration
handshake, and calls the actual intake/design/plan/monitor names with
deliberately nonexistent feature/execution IDs. Each must reach its normal scope
guard with zero agents, not merely avoid a transport error. Those intentional
diagnostic runs end in an expected scope-guard error; they do not represent failed
user feature executions. The check also pauses a zero-agent check workflow,
stops/restarts the runtime, and resumes the same native run. The controller's
same-session registration receipt is included in diagnostic output. A headless
host reporting no interactive confirmation is
expected; no consent is manufactured.

Regression coverage additionally invokes the factory client from inside a real
extension subprocess, rather than only testing a standalone shell process, and
verifies operation under conflicting inherited runtime-path/transport settings.
It also simulates an embedded app whose process executable is not Node; this
reproduces the otherwise misleading pair of failed extension activations and
verifies that the selected real Node interpreter reaches the design scope guard
with zero agents.
These checks do not prove paid model quality or all desktop-host behavior. An
already-approved feature does not need a new scope approval after a startup
failure; a failed execution with no native run ID needs a newly confirmed attempt,
not a fabricated resume or an automatic retry.

See the [implementation plan](../../docs/software-factory-implementation-plan.md)
for requirements, scope boundaries, alternatives and rollout acceptance.
