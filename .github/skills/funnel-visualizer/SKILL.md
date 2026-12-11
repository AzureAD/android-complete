---
name: funnel-visualizer
description: Create evidence-based UX funnel visuals in the approved Android Authenticator passkey-report style, with summary cards, ordered progression bars, outcome distributions and explicit button presses. Use for requests such as "visualize this funnel", "make a funnel graphic", "plot journey progression", "create another visual like the passkey one", or "make an email-ready telemetry visual". Produce local SVG, PNG and self-contained HTML; add PDF when requested.
---
<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# Funnel Visualizer

Create quantitative visuals, not generated illustrations. Reuse the layout in
[assets/funnel-template.svg](assets/funnel-template.svg). Treat every bundled
number as synthetic: never mix it with a production result.

## Workflow

### 1. Establish the question and evidence

- Identify the flow, entry point, completion goal, time window, app versions and
  measurement unit. Reuse these from the conversation when already established.
- For new telemetry, use the `kusto-analyst` skill and configured query tools;
  discover the correct app/database/table instead of assuming Broker telemetry
  represents Authenticator. For unknown event semantics, use `codebase-researcher`.
- Read [references/data-contract.md](references/data-contract.md) before shaping
  aggregates. Save the exact query and aggregate JSON with the output.
- Keep generated visuals, production aggregates, queries and report packages
  outside the repository. Use a session artifact directory or a dedicated
  user-home output folder. Do not send customer data to an image service.
- Render a synthetic example only when requested or when demonstrating the
  template; mark it visibly. Do not silently substitute synthetic data if a
  production query fails.

### 2. Establish valid progression

- Deduplicate identities before counting; define the journey/attempt boundary.
- Require each later stage's preceding evidence in order within the same
  journey and attempt. Do not connect unrelated aggregate event counts into
  a funnel. Document retries, truncated histories and exclusions.
- Count devices exactly if showing exact device totals. Label approximate
  distinct counts as estimates. Never relabel reporting devices as people.
- Keep device reach and journey completion separate. Compute each percentage
  against its own named denominator; do not copy rounded percentages forward.
- Require non-increasing stage counts for both units. Investigate violations;
  never clamp counts or reorder stages merely to make the chart look correct.
- Make final outcomes mutually exclusive and exhaustive, including unresolved
  outcomes. Verify they sum to the entry-journey denominator.

### 3. Compose the visual

Preserve the following visual hierarchy while replacing the example content:

1. **Title and scope:** name the precise scenario, optional/embedded versus
   standalone scope, window/time basis and version/cohort.
2. **Three summary cards:** entry reporting devices, devices reaching the
   selected goal, and goal completion across recorded journeys. Derive values
   from the same aggregate data used in the chart.
3. **Ordered progression:** center horizontal accent bars inside equal-width
   tracks. Scale widths by device reach relative to entry devices. Put stage
   labels/details at left, device counts/entry percentages at right, and
   journey counts/entry percentages beneath each bar.
4. **Final recorded outcomes:** show a stacked strip and a labeled legend with
   exact journey totals and percentages. Retain tiny categories in the legend
   even when their strip segments are hard to see.
5. **Explicit button presses:** name actual UI controls and count the devices
   or actions observed. State whether categories overlap. Do not substitute
   operation milestones for button presses, infer a button press from a
   successful operation, or assume every path needs the same button.
6. **Interpretation notes:** distinguish optional skips, reuse, explicit exits,
   unresolved departures and technical failures; identify exclusions.

Use the bundled 1440-by-1620 SVG as the five-stage baseline. Keep its pale
background, white rounded panels, purple accent, navy labels and muted notes.
Use blue for another flow when useful; keep meaning consistent across charts.
Increase canvas/panel height for additional stages or longer notes. Do not
shrink text until unreadable or hide overflow. Omit an unavailable action panel
or label its coverage gap; never fabricate the missing interaction counts.

### 4. Render locally

- Create an output-specific copy of the SVG using the verified aggregates;
  update every repeated count, percentage, bar width and note consistently.
  Use [assets/example-aggregates.json](assets/example-aggregates.json) to
  understand the data shape, not as production defaults.
- Create a self-contained HTML preview with the SVG inline and a responsive
  container. Preserve the SVG `viewBox`; use an accessible title/description.
- Export a PNG with a local Edge/Chrome headless browser at the SVG's native
  dimensions and device scale factor 1. Use a dedicated temporary browser
  profile, a bounded timeout, and disable first-run UI and scrollbars. Verify
  browser exit status and the actual PNG dimensions before reporting success.
- For a requested PDF, embed the SVG rather than a screenshot, print locally
  without browser headers/footers, and retain legible chart labels. For a
  report, place the visual before secondary comparison tables unless asked
  otherwise.
- For an email draft, embed the PNG with a CID or provide the PNG separately;
  keep the HTML preview self-contained. Do not send email or publish artifacts.
  Preserve the original when asked for another version.

### 5. Verify the exact deliverable

- Reconcile all cards, bars, legends, action labels and narrative to the
  saved aggregates, using the checks in the data-contract reference.
- Inspect SVG text bounds using local browser `getBBox()` and
  `getComputedTextLength()`; check each text element against its
  `data-max-width` and the canvas. Fix overlaps and clipping rather than
  suppressing validation errors.
- Inspect the rendered PNG. For PDF, check page count, extracted required
  text, text/image placement and rendered pages. Do not claim a visual was
  inspected based only on a successful export.
- Keep technical query details in the aggregate/query artifacts when a user
  wants a concise email. Preserve meaning-critical caveats in the graphic or
  adjacent text; shorten them rather than making stronger unsupported claims.
- Return links to the requested artifacts with a brief description of their
  scope. Do not claim rates or ordering were verified unless actually checked.

## Interpretation guardrails

- Do not equate no app return with cancellation or abandonment. Browser
  completion can require a separate AuthUx / MySign-Ins integration contract.
  Establish that behavior for each flow; do not generalize Entra evidence to MSA.
- Separate a button decision from the accepted response and final journey goal.
  An operation marked successful may include denial, reuse or a skipped write.
- Do not label lifecycle teardown as explicit user cancellation without
  Back/Cancel/Dismiss evidence.
- Do not infer that 0% recorded expiry means nobody ignored a notification.
  UI-started spans exclude unopened notifications; receipt-started spans may
  have different coverage. A combined "ignored / other" category includes
  unknown outcomes and must not be described as purely non-interaction.
- State that rollout completion is not complete telemetry capture when relevant.
  Never invent causal trends from one snapshot or rank flows with incomparable
  boundaries as if their rates measured the same population.
