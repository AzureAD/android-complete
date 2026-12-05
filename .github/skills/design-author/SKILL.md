---
name: design-author
description: Start or continue Software Factory's guarded Android feature design. Use for "design this feature", "create a design spec", "write a design doc", or preparing a feature for design review.
---

<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# Software Factory Design

Follow `.github/agents/software-factory.agent.md`. Software Factory is the single
feature lifecycle; this skill is an entry point, not a phase coordinator.

1. Read the actual host capabilities and resolve the stable feature ID, or save
   the new brief with `software_factory_create_feature`.
2. Review requirements and engineering design tasks. Save chosen criteria and
   explicitly publish via `publish_feature` (exact keys: `kind`, `featureId`,
   `target`, optional `approve`, `startDesign`, `limits` — no `expectedRevision`
   or `requestId`). If the user has not already supplied an ADO Feature ID, ask
   **one single-field `ask_user` string question** (never split into two
   properties such as a radio selector plus a separate `existing_feature_id`
   field, because `ask_user` paginates each property onto its own screen) with
   `oneOf: [{ const: "create_new", title: "Create a new ADO Feature (Recommended)" }]`
   and `default: "create_new"`, so the user can either click to create a new ADO
   Feature (`target: { create: true }`) or enter an existing numeric ADO Feature
   ID (`target: { workItemId, ... }`) in `ask_user`'s custom-answer input on that
   same screen. When publishing a design-ready draft, **default to `approve: true,
   startDesign: true`** on `publish_feature` (unless the user explicitly asked to
   only publish without approving or starting design) so Factory immediately
   presents ONE combined confirmation card (`"Publish, approve scope, and start
   design?"`) instead of back-to-back `publish_feature` -> `approve_requirements`
   -> `start_workflow` cards; **never ask a separate `"Publish, approve scope, and
   start design in one step?"` Yes/No question via `ask_user`** (the combined
   confirmation card itself lets the user confirm, request changes, or decline).
   Only if the user explicitly asked for publish-only should you publish first and
   separately request approval with the requirements approval tool.
3. If design was not started via combined `publish_feature`, preview
   `start_workflow` with `workflow: "design"` and obtain the separate execution
   confirmation. Continue only through the owning native run.
4. The design run ends before approval. Present its saved ADO-backed artifact and
   genuine design approval gate. Approval allows a separate planning run, not resume.

Never manually launch a research/design agent, write a local spec as the canonical
artifact, open an ADO design PR, or infer approval from chat. Report missing host
capabilities instead of falling back to another orchestrator.

**No self-mutation during feature runs:** NEVER edit Software Factory source files
(`tools/software-factory/**`, `.github/extensions/SoftwareFactory/**`,
`.github/extensions/DevDesignDoc/**`, or `.github/agents/software-factory.agent.md`)
to work around Factory errors, tool denials, or schema rejections during a feature
run. Stop and report the exact error code and blocker so Software Factory can be
fixed in its own dedicated change.

The workflow's workers use [design standards](references/design-standards.md).
Those standards are domain guidance, not an alternative execution workflow.

## Mandatory Design Contracts

Software Factory's design workflow enforces these required Android-complete
contracts alongside `references/design-standards.md`:

### Human design approval surface

For the Android-complete Dev Design Dynamic Workflow, generate and publish a
separate plain-English **Human Design Review Brief** alongside the authoritative
detailed design for the same revision. Use the
[paired-document contract](../../extensions/DevDesignDoc/README.md#primary-human-design-review-brief-and-paired-publication):
decisions needed first as crisp **Decision → Proposal → Tradeoff** blocks,
customer outcome with a plain-language **Situation | Behavior** table
(`behaviorSummary`) and compact scannable changes table linked to `#change-<id>`,
plain-language architecture/flow, evidence versus assumptions, canonical
decision/status summary, and consequential risks/safeguards with accountable
owners. Keep raw class/file paths, SHA hashes, and exhaustive registers in
`detailed-design.md` via deduplicated reference links. The brief is the primary
human approval surface; reviewers drill into linked detail rather than reading
the entire spec. Preserve the full specification and existing gates.

Use the workflow's [authoritative decision/status register](../../extensions/DevDesignDoc/README.md#one-authoritative-decisionstatus-register)
instead of independent status lists or brief decision flags. Give every record a
stable ID, category, owner, state, requirement/support links and resolution provenance.
Missing requirements and unresolved baseline facts block drafting; pending design
acceptance blocks planning, not drafting/review; later runtime/release checks block
their later gate. Both document summaries must derive from these same records.
Never resolve human acceptance or release checks through an AI recommendation.
Successful independent review means **Ready for human review**, with human approval
pending and planning not yet authorized; only a genuine separately recorded
exact-revision human approval can establish approval for planning. No UI is involved.

Independently check consistency/completeness; target ten minutes within the complete
rendered 1,800-word/16,000-character target (hard ceiling 2,200 words / 20,000 characters) without silently omitting critical
information. Render detailed registers as readable tables rather than duplicate
machine JSON dumps. Publish both Markdown artifacts and all hash-bound design/evidence
appendices together in their original relative layout; preserve their exact bytes
and bind human approval to the complete paired revision. Regenerate/re-review after edits and highlight
changes since the verified prior human review; never reuse stale approval.
Design approval is not rollout permission. This human brief is distinct from the
design-time pre-mortem authoring brief and the later post-implementation pre-mortem.

### Required default-off feature flags

Every runtime feature, including small and single-repo features, needs the
[default-off contract](../feature-planner/references/pbi-template.md#required-default-off-feature-contract)
and must follow the **Android Auth Flighting Standard (Team Defaults)** in
[design-standards.md](references/design-standards.md#android-auth-flighting-standard-team-defaults):

- **Single controlling-boundary flag by default:** Use one default-off Boolean
  flag owned by the initiating/controlling boundary (e.g., `Broker` for
  Broker→Authenticator flows, in its source-verified framework such as
  `BrokerFlight`, `CommonFlight`, or `EcsFlight`) unless a concrete
  cross-boundary safety/isolation requirement justifies a second flag.
- **Default-off everywhere:** Code default, configuration-failure fallback, and
  production default are all Boolean `false`.
- **Single boundary evaluation (local state, no per-request network fetch):**
  Evaluate the latest locally received/cached ECS/flight value once at the
  converging entry boundary. Extract non-trivial flight-on logic into a
  dedicated helper and avoid redundant nested/mid-flow re-checks or per-request
  network fetches.
- **Immediate OFF on new/uncommitted boundaries (zero grace buffer):** Receiving
  an `OFF` update takes effect immediately for new/uncommitted boundaries with
  no grace period or TTL buffer (already-dispatched requests cannot be recalled),
  with zero new allocations, callbacks, navigation changes, state writes, or
  telemetry on the disabled path.
- **Exception-only human escalation:** Apply these team defaults automatically
  without asking the human to reconfirm standard flighting mechanics. Only raise
  a human flighting decision/question when a feature intentionally deviates from
  the standard (for example: needing a second flag across process boundaries,
  intentionally running compatibility/sanitization logic such as reserved-header
  stripping while disabled, or requiring a custom staleness/TTL cap), and
  document the deviation explicitly in **Feature flags and isolation** and the
  **Human Design Review Brief**.

Retain a **Feature flags and isolation** section: source-verified owning framework,
flag key/owner, Boolean `false` code/configuration-failure/production defaults,
all guarded entry points, zero new off-path side effects, override/cache behavior,
approved enabled E2E cohort, rollback including active attempts, and owned
verification. Map each runtime change to its flag(s); documentation,
regression-only, or deferred work needs an explicit no-runtime-impact reason.
Carry the contract into coding PBI acceptance criteria. Do not invent APIs or
inspect/change live production configuration; design approval is not code
verification or activation permission.

### Required pre-mortem and PBI linkage

For every Android-complete feature, including non-runtime features, add a
**Pre-mortem and operational readiness** section containing a design-time authoring
brief, not the pre-mortem draft. Capture feature-specific requirements/source
evidence, known risks, telemetry/rollback inputs, open gaps, and proposed owners
for the later authoring PBI. Follow the content and acceptance contract in
[Required Feature Pre-mortem PBI](../feature-planner/references/pbi-template.md#required-feature-pre-mortem-pbi):
plan coverage of failure scenarios/customer impact; prevention/detection/response;
monitoring signals and later KQL drafts with contracts, cohorts, denominators, and
coverage gaps; monitoring owner/cadence/stop criteria; rollback including active
attempts; and validation and release prerequisites with owners.

Seed **Healthy operation and failure detection** with feature-specific customer
completion and known measurement inputs. Inline the linked contract's requirement
for post-implementation happy-path/failure scenarios and actual scenario-mapped
Kusto drafts: eligibility/exposure, attempts/completions, cancellation/abandonment,
latency, denominators/cohorts, missing telemetry, and owned investigation/stop/
rollback actions. API success or absence of errors alone does not establish
customer success; preserve coverage gaps and per-measure non-runtime applicability
with alternative verification.

Include a **Pre-mortem child PBI** field (`Pending feature planning` before
backlog creation, or the existing AB# ID and durable URL when available) and record
**Pre-mortem artifact: Pending implementation completion and PBI dispatch**.
Feature planning includes (or reuses) a dedicated child PBI dependent on all
feature implementation PBIs. Only after all feature implementation is complete may
that PBI be dispatched for agent drafting against implemented, pinned sources,
followed by named human review before release/production enablement. Agent
completion or design approval is not pre-mortem authoring/review acceptance.
Separate document review from query validation (against an approved enabled E2E
test cohort) and release approval.

### Accessibility design (required)

Retain an **Accessibility design** section in every spec, including when an
external template lacks it. For new or changed Authenticator UI, map the stable
requirement IDs from `docs/Templates/requirements-template.md` section 3.6 and
section 4 to concrete design decisions. For features without affected
Authenticator UI, retain the section and mark it N/A with a reason.

Use Authenticator's `.github/skills/android-ui-development/SKILL.md` and
`.github/skills/android-ui-development/references/accessibility.md` in the owning
checkout as mandatory baselines. Record missing access as an evidence gap.
Resolve only ambiguous feature-specific behavior with the owner; do not reconfirm
established standards as optional choices or invent missing requirements.

Cover TalkBack (localized names, roles, states, headings, dynamic values,
nonduplicated semantics, reading order, focus placement/announcements/restoration),
Keyboard/D-pad reachability and visible focus from entry without touch, text
scaling/reflow across font/display sizes, short viewports, landscape, and
light/dark themes, at least 48dp by 48dp touch targets for every interactive
control, and contrast/non-color cues across applicable loading, error, success,
cancellation, Back/Close, handoff/return, retry/re-entry, and rotation states
(including feature-on/off paths). Cite inspected revisions for reused components
and include a **Testing strategy** verification matrix referenced from **Rollout
plan**. Missing applicable design coverage blocks readiness; planned runtime
evidence remains explicitly `Unverified` during design, and design approval never
establishes runtime accessibility acceptance or rollout approval.

### Tiered UI & automation test strategy

Whenever UI or E2E flows are in scope, structure **Testing strategy** (`testsAndEvals`)
into three explicit tiers (aligned with `references/design-standards.md`):

1. **Tier 1 — JVM / Robolectric Unit Tests (Mandatory):** Business logic, ViewModels,
   state reducers, IPC contracts, flight-on + flight-off paths, configuration-failure
   defaults, and failure/edge cases.
2. **Tier 2 — Hermetic In-Process UI Tests (`androidTest` Compose / Espresso with
   fakes/mocks — Mandatory for UI/navigation changes):** Concrete `androidTest` test
   class/screen targets for any added or modified Android UI (Compose composables,
   Activities, Fragments, Dialogs, Views, XML layouts, or navigation graphs) covering
   key user flows, flight-on vs. flight-off UI states, and accessibility/interaction
   semantics using local fakes/mocks (no Lab API / live tenant dependency; compile-verified
   locally via `compile*AndroidTestKotlin` / `assemble*AndroidTest` and run in CI).
3. **Tier 3 — Live E2E / Lab-API UI Automation (`msalautomationapp` /
   `brokerautomationapp` / Authenticator E2E — Best-Effort with Structured Gap Reporting):**
   Explicitly declare whether existing Lab API fixtures and test accounts support
   automating each E2E scenario. When ephemeral tenants, external/non-rotatable IdP
   credentials, or missing fixtures prevent automated E2E, do not silently omit it or
   assume automation — record a structured **E2E automation gap** (reason, missing
   Lab/tenant fixture, owner, and manual/staging verification alternative).
