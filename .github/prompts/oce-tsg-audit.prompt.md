---
description: "Audit your recent on-call (OCE) IcMs and get ranked Support Wiki & EngHub TSG edit suggestions"
---

<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

Use the `support-wiki-tsg-author` skill in **End-of-shift TSG audit** mode
(`.github/skills/support-wiki-tsg-author/references/end-of-shift-audit.md`).

- Default to a rolling **7-day window** ending now and the current engineer's
  assigned IcMs unless a different alias, owning team ID, date range, or
  explicit IcM list was supplied.
- Read IcM discussions (`icm-get_incident_discussion_entries`) and compare
  verified root causes, log signatures, and mitigations against canonical pages
  in **both** the Support Wiki (`Supportability/AzureAD`) and Engineering Hub
  (`IdentityDivision/IdentityWiki` → `IdentityWiki.wiki`, `wikiMaster`; never
  web-fetch `eng.ms`).
- Return a **read-only** ranked shortlist of recommended TSG edits (Support
  Wiki, EngHub, or split across both without duplication), a brief list of
  skipped IcMs, and any unverified gaps.
- Do **not** draft files, create branches, or open PRs until the engineer
  selects which item number(s) to draft.
