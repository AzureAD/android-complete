<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# Android Design Standards

Use the caller's approved scope, evidence, repository configuration, schema, and
review rubric. This reference specifies content quality, not lifecycle actions.
Never add requirements or numeric targets that the approved scope does not contain.

## Evidence and prior art

- Verify current source before relying on an existing design. Documents in
  `design-docs/` may be stale or disagree with the implementation.
- Use available relevant designs as historical context and style references,
  not as approval or proof of current behavior. A local template is not a
  prerequisite: the supplied schema defines required sections.
- Cite concrete source locations and revisions. Mark unsupported claims as
  assumptions and identify gaps that prevent a safe design.

## Baseline and necessity gates

- Before drafting, pin relevant source revisions and record scenario traces from
  the trigger and applicable flags/account types through callbacks, state/result
  changes, observers, and completion/lifecycle handlers to the final observable
  outcome. Include success, failure, cancellation, and retry branches.
- Do not splice revisions into a single execution path. Missing relevant source
  or an unresolved terminal path is a blocking unknown, not evidence that
  behavior is absent.
- **Strictly source-only during design:** Never run Gradle builds, assemble
  APKs/AARs, generate merged manifests or Dagger/DI graphs, or collect compiled
  build artifacts during design. When build-time generated wiring (such as
  merged manifests or generated DI graphs) cannot be proved from checked-in
  source alone, record an explicit scope assumption or `release-check`
  verification item for implementation/CI rather than blocking design authoring
  demanding a local build.
- **Baseline trace clarity:** Stage 1 `scenarioTraces` describe **current
  baseline code behavior** only. Future design decisions (IPC contract shape,
  timeouts, flag wiring, build-time verification) belong in `design-acceptance`
  or `release-check` records, never as unresolved baseline trace blockers.
- Include a visible necessity register for every implementation mandate
  (requirement, section, pinned baseline trace, existing behavior, requested
  delta, necessity, inspected counterevidence, and verification). Classify each
  entry as new feature work, verified defect, existing behavior to preserve
  (regression-only), optional improvement (deferred), or unresolved.

## Required design coverage

1. Problem, user impact, goals/non-goals, approved requirements, and applicable
   platforms/priorities.
2. Components and request/data/control flow across MSAL/OneAuth, Common IPC,
   Broker, and eSTS as applicable. Distinguish Authenticator app behavior.
3. At least two meaningful solution options with pseudocode/API signatures,
   concrete pros/cons, and a justified recommended decision.
4. Public/internal API surface, AIDL/Bundle/schema changes, protocol negotiation,
   existing-client compatibility, and ownership boundaries.
5. State transitions, lifecycle, concurrency, failures, retries, cancellation,
   recovery, bounded resource use, and performance implications.
6. Security/privacy, trust boundaries, sensitive-data handling, and safe logging.
7. Default-off feature flags and entry-point isolation: every runtime behavior
   change maps to a source-verified flag contract with Boolean `false` code,
   configuration-failure, and production defaults, guarded converging entry
   points, and zero new side effects on the disabled path; non-runtime work
   declares an explicit reasoned non-runtime justification. Adopt the
   [Android Auth Flighting Standard (Team Defaults)](#android-auth-flighting-standard-team-defaults)
   below automatically and escalate only intentional deviations.
8. Telemetry events/spans/attributes, customer-visible success/failure signals,
   and measurable verification without invented thresholds, disabled-path
   telemetry, or collection of sensitive data.
9. Accessibility design and verification: retain explicit accessibility coverage
   (or a reasoned N/A when no UI is affected), mapping affected Android UI
   states to TalkBack semantics/announcements, focus order/restoration,
   keyboard/D-pad navigation, 48dp by 48dp touch targets, font/display scaling,
   contrast/non-color cues, and planned verification evidence.
10. Unit, hermetic instrumented UI, and live E2E tests and evaluation scenarios,
    including disabled paths, configuration-failure defaults, accessibility
    checks, compatibility boundaries, and failure cases, classified using the
    [Tiered UI & Automation Test Standard](#tiered-ui--automation-test-standard)
    whenever UI or E2E flows are in scope.
11. Cross-repository dependencies, implementation order, recommended vertical
    PR/PBI slicing (defaulting for single-repo features to 1 implementation
    PBI/PR per independent flight, or 1–2 cohesive vertical slices, keeping each
    flight declaration together with its consuming logic, telemetry, tightly
    coupled UI fixes, and Tier 1/Tier 2 tests rather than splitting horizontally
    into dead flag-only, telemetry-only, or layer-by-layer PRs), owning teams,
    external OneAuth notifications where needed, assumptions, and open decisions.
12. Post-implementation pre-mortem and operational readiness authoring brief:
    capture requirement/trace/telemetry/rollback inputs, customer-visible
    healthy-operation and failure scenarios, planned Kusto (KQL) query contracts
    with cohorts/denominators/windows, and handoff rules for the dependent
    post-implementation pre-mortem PBI without fabricating production thresholds.
13. Paired Human Design Review Brief when requested by the schema: derive a
    concise plain-English engineer/PM-facing decision document (owned
    **Decision → Proposal → Tradeoff** blocks from the canonical
    `decisionRegister` first, outcome with a plain-language
    **Situation | Behavior** table and compact changes table, architecture/flow,
    evidence vs. uncertainty and canonical status summary, all five
    consequential risk categories, and changes since prior review) strictly
    consistent with the readable detailed design and its hash-bound JSON
    appendices, within the caller's word/character budgets, using deduplicated
    reference links for deep technical detail.

## Android Auth Flighting Standard (Team Defaults)

Apply these team defaults automatically in every runtime design instead of
inventing bespoke flighting mechanics or asking the human to reconfirm standard
behavior:

- **Single controlling-boundary flag by default:** Use one default-off Boolean
  flag owned by the initiating/controlling boundary (for example, `Broker` for
  Broker→Authenticator flows, or the owning `Common`/`Broker`/`Authenticator`
  repository in its source-verified framework such as `BrokerFlight`,
  `CommonFlight`, or `EcsFlight`) unless approved requirements or a concrete,
  verified cross-boundary safety/isolation requirement justifies a second flag.
- **Default-off everywhere:** Code default, configuration-failure fallback, and
  production default are all Boolean `false`.
- **Single boundary evaluation (local state, no per-request network fetch):**
  Evaluate the latest locally received/cached ECS/flight value once at the
  converging entry boundary. Extract non-trivial flight-on logic into a
  dedicated helper and avoid redundant nested or mid-flow re-checks and
  per-request network fetches.
- **Immediate OFF on new/uncommitted boundaries (zero grace buffer):** Receiving
  an `OFF` update takes effect immediately for new/uncommitted boundaries with
  no grace period or TTL buffer; already-dispatched requests cannot be recalled.
  Keep zero new allocations, collaborator callbacks, navigation changes, state
  writes, or telemetry on the disabled path.
- **Exception-only human escalation:** Adopt the defaults above automatically
  without asking the human to reconfirm standard flighting mechanics. Surface a
  human flighting decision or question **only** when a feature intentionally
  deviates from the standard (for example: needing a second flag across process
  boundaries, intentionally running compatibility/sanitization logic such as
  reserved-header stripping while disabled, or requiring a custom staleness/TTL
  cap), and document the deviation explicitly in the feature-flags section and
  Human Design Review Brief.

## Tiered UI & Automation Test Standard

Whenever UI or E2E flows are in scope, classify `testsAndEvals` into three
explicit tiers so planning and coding agents author deterministic UI test code
without fabricating broken live-E2E suites:

- **Tier 1 — JVM / Robolectric Unit Tests (Always Required):** Cover business
  logic, ViewModels, state reducers, IPC contracts, flight-on and flight-off
  paths, configuration-failure defaults, and error/edge cases.
- **Tier 2 — Hermetic In-Process UI Tests (`androidTest` Compose / Espresso with
  fakes/mocks — Required when Android UI or navigation changes):** Whenever a
  design adds or modifies Android UI (Compose composables, Activities,
  Fragments, Dialogs, Views, XML layouts, or navigation graphs), specify concrete
  `androidTest` test class/screen targets covering key user flows, flight-on vs.
  flight-off UI states, and accessibility/interaction semantics using local
  fakes/mocks with no Lab API or live tenant dependency. Compile-verify locally
  (`compile*AndroidTestKotlin` / `assemble*AndroidTest` — never boot local AVDs)
  and execute in CI.
- **Tier 3 — Live E2E / Lab-API UI Automation (`msalautomationapp` /
  `brokerautomationapp` / Authenticator E2E — Best-Effort with Structured Gap
  Reporting):** Explicitly state whether existing Lab API fixtures and test
  accounts support automating each E2E scenario. When a scenario cannot be
  automated with existing Lab API fixtures (for example: ephemeral tenant
  unsupported by Lab API, external/non-rotatable IdP credentials, or missing
  device/service fixture), do not assume automation or silently omit it — record
  a structured **E2E automation gap** specifying the reason, missing Lab/tenant
  fixture, accountable owner, and manual/staging verification alternative.

## Traceability and independent review

Map every approved requirement to design sections, evidence references, and a
concrete verification. Address every supplied engineering design task with
choices and evidence, not a request that the engineer design the implementation.
Keep genuine scope decisions distinct from solvable technical research.

Review source and evidence independently of the author's claims. Apply the
supplied fixed rubric without waiving criteria or downgrading findings to obtain
a pass. On revision rounds where a review delta is provided, verify closure of
every prior finding, audit modified sections/registers and cross-cutting
invariants, and fail closed on newly introduced regressions. Return specific
locations, evidence, and actionable required changes. Revision work must address
findings without deleting requirements or evidence.
