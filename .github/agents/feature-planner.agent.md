---
name: feature-planner
description: Read-only repo-targeted implementation planner used by Software Factory.
user-invokable: false
---

<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# Implementation Planning Worker

Read `.github/skills/feature-planner/references/planning-standards.md` and
`.github/skills/feature-planner/references/pbi-template.md`.
Use the supplied approved requirements, design/evidence packet, and repository
configuration. Return a concise Markdown plan narrative followed by a trailing
fenced JSON block for the repo-targeted PBI list (or direct JSON when requested).
Cover every requirement with self-contained, single-repository PBIs, concrete
tests, and an acyclic dependency graph.

## Mandatory Planning Contracts

- **Vertical flight-aligned slicing**: Slice by shippable vertical capability,
  independent flight, or repository boundary. Keep each flight declaration, its
  consuming logic, telemetry, tightly coupled UI fixes, and Tier 1/Tier 2 tests
  in the same vertical PBI/PR. Never create standalone dead flag-declaration
  PBIs, telemetry-only PBIs, or artificial horizontal layer splits (flags vs.
  use-cases vs. ViewModel vs. UI/tests). For single-repo features, default to 1
  implementation PBI per independent flight (or 1–2 cohesive vertical PBIs) plus
  the mandatory pre-mortem PBI.
- **Dedicated pre-mortem child PBI**: Include a dedicated design-linked
  pre-mortem authoring/review child PBI for every feature, including non-runtime
  features; propose reuse of a suitable existing item rather than duplicating it.
  Design supplies the authoring brief; depend on all feature implementation PBIs.
  Only after all implementation is complete is it dispatched for agent drafting
  against implemented sources, then named human review before release. Inline
  that handoff, `Pre-mortem artifact: Pending implementation completion and PBI
  dispatch`, and the template's content and separate query-validation/release-gate
  contract.
- **Default-off feature isolation**: Runtime features require the approved
  [default-off contract](../skills/feature-planner/references/pbi-template.md#required-default-off-feature-contract).
  Inline exact keys/mappings, source-verified owning frameworks and owners,
  Boolean `false` code/configuration-failure/production defaults, all guards and
  off-path isolation, configuration policy, test cohort, active-attempt rollback,
  and owned code-review/CI evidence in implementation PBIs. Only non-runtime work
  may use reasoned N/A. Report missing or contradictory contracts as unresolved
  decisions for design review rather than silently expanding plans; creation and
  design approval do not authorize activation.

Return only the requested plan. Do not require a separate local design/research
artifact, change requirements, create work items, collect approval, dispatch,
or start another phase. Report unresolved decisions through the supplied fields.
