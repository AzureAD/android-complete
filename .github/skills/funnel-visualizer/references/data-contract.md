<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->
# Aggregate contract and checks

Use `assets/example-aggregates.json` as a synthetic schema example. Keep the
real aggregate file and its query outside the repository.

## Required fields

| Field | Meaning |
|---|---|
| `title`, `subtitle` | Exact scenario and coverage, not an umbrella flow name |
| `source` | Production versus synthetic; window start/end, UTC/time basis, versions, snapshot/cutoff and query artifact |
| `population` | Entry definitions, units, deduplication and attempt-boundary rule |
| `devices`, `journeys` | Entry denominators |
| `goal_stage_index` | Zero-based stage whose reach populates the goal cards |
| `goal_outcome_key` | Outcome whose journey count populates the goal-completion card |
| `stages` | Ordered labels, qualifying evidence, device and journey counts |
| `outcomes` | Exclusive journey outcome keys, labels, counts and colors |
| `actions` | Explicit button labels and observed device counts |
| `notes` | Coverage gaps, action overlap, exclusions and interpretation |

`goal_outcome_key` and `goal_stage_index` must describe the same goal. Do not
use a stage that combines new creation and reuse to advertise new creation.
Add exclusions/structural-check counts to the real aggregate when available.
If primary registration success is distinct from optional setup success, keep
that as a separately named metric rather than merging their outcomes.

## Numeric checks

- Require non-negative integer counts (reject booleans and fractional counts).
  Require positive entry denominators for percentage-based visuals.
- Require first-stage counts equal to entry counts, and each later stage's
  counts no greater than the preceding stage's counts.
- Require reporting-device counts no greater than journey counts at each
  stage when each journey belongs to one reporting device. Otherwise document
  why the population model differs.
- Require unique outcome keys, a valid goal index/key, and an outcome sum
  exactly equal to entry journeys.
- Require goal-stage journeys equal to goal-outcome journeys only when that
  equivalence is established by the journey contract; reconcile mismatches.
- Require per-button device counts no greater than entry devices if buttons
  are restricted to this same cohort. Do not sum overlapping button reach.
- Keep zero denominators visibly "not available" or omit the percentage with
  an explanation. Never manufacture a 0% completion figure.

## Display calculations

For each stage:

- Device entry percentage = `100 * stage.devices / devices`.
- Journey entry percentage = `100 * stage.journeys / journeys`.
- Track width = `574` in the baseline SVG.
- Bar width = `574 * stage.devices / devices`.
- Centered bar x = `550 + (574 - bar_width) / 2`.

For each outcome:

- Outcome percentage = `100 * outcome.journeys / journeys`.
- Segment width = `1308 * outcome.journeys / journeys`.
- Segment x = `66 + sum(previous segment widths)`.

Use unrounded counts for geometry. Round only displayed percentages; use
`<0.1%` (or `<0.01%` for a two-decimal table) for tiny nonzero values instead
of displaying them as zero. Include a rounding note when totals need it.
Do not give a zero-count segment a fabricated minimum width.

## Evidence checks that aggregates cannot prove

Confirm these in the saved query or source before saying the funnel is valid:
ordered same-journey/same-attempt progression, correct entry evidence,
unobserved-entry handling, retry boundaries, exact versus approximate distinct
counts, missing/truncated histories, outcome precedence, and event versus
ingestion-time scope. A monotone list of numbers alone proves none of these.

Do not map absence to intent. A successful external browser journey without
app return, background/lifecycle teardown and explicit cancellation can look
similar without appropriate cross-surface evidence. State unknowns as unknowns.
