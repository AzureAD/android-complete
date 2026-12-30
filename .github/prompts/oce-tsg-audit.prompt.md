---
description: "Audit your recent on-call (OCE) IcMs and get ranked Support Wiki & EngHub TSG edit suggestions"
---

<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

Use the `support-wiki-tsg-author` skill in **End-of-shift TSG audit** mode
(`.github/skills/support-wiki-tsg-author/references/end-of-shift-audit.md`).

- If the caller supplied an **explicit list of IcM IDs**, skip alias/window
  confirmation and `IcmDataWarehouse` discovery — run preflight and audit
  **only** those IDs.
- Otherwise, if the caller did not already provide **both** the **on-call alias
  in scope** (or owning team queue) and the **shift time period** (start/end
  dates or a rolling window such as 7 days), ask once upfront for both before
  querying.
- Run the quick read-only **preflight check** (Kusto `IcmDataWarehouse`, IcM
  MCP, `Supportability/AzureAD` via `az`, and `IdentityWiki.wiki`) and surface
  exact fix steps for any missing auth/connectivity before proceeding.
- Unless auditing an explicit IcM ID list, query
  `https://icmcluster.kusto.windows.net` (`IcmDataWarehouse`: `Incidents` and
  `IncidentDescriptions`) first so **transferred-away and reassigned IcMs** are
  included alongside still-assigned ones; fall back to `icm-search_incidents`
  only if Kusto is unavailable (and disclose the gap).
- Read IcM discussions (`icm-get_incident_discussion_entries`, since
  `IcmDataWarehouse` redacts CRI text) and compare verified root causes, log
  signatures, mitigations, and **IcM intake / pre-IcM filing checklist misses**
  (e.g., blacked-out screen recordings without Authenticator Screen Capture
  enabled, missing Incident IDs/logs, missing device/MDM context) against
  canonical pages in **both** the Support Wiki (`Supportability/AzureAD`) and
  Engineering Hub (`IdentityDivision/IdentityWiki` → `IdentityWiki.wiki`,
  `wikiMaster`; never web-fetch `eng.ms`).
- For each touched TSG page, run a lightweight **staleness / flight-drift
  check** against local `android-complete` code (`CommonFlight`/`BrokerFlight`,
  superseded workarounds, log signatures, and setting labels) and flag outdated
  guidance.
- Return a **read-only** ranked shortlist of recommended TSG edits (Support
  Wiki, EngHub, or split across both without duplication), a brief list of
  skipped IcMs, and any unverified gaps.
- Do **not** draft files, create branches, or open PRs until the engineer
  selects which item number(s) to draft.
