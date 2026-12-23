<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# Authoring and validation

## Find the canonical target

1. Establish audience, symptom, affected product/versions, scenario boundaries,
   and whether the request is find-only, create, or update.
2. Inspect applicable repository instructions, README/CONTRIBUTING guidance,
   templates, indexes/navigation, metadata requirements, and validation commands.
3. Use the [Android Auth content map](android-auth-content-map.md) for starting
   points and **search both** `Supportability/AzureAD` and
   `IdentityDivision/IdentityWiki` read-only for product names, aliases,
   symptom/error wording, and related TSG links to avoid drift. Read the
   candidate pages and nearby parent/index pages, not just snippets.
4. Follow migration notices and redirects — noting that the IDWiki → EngHub
   migration banner on `IdentityWiki.wiki` pages points to the **EngHub view of
   the exact same `IdentityWiki.wiki` Git repository** (auto-synced from
   `wikiMaster` every 4 hours), so do not ask for an EngHub Edit/source link.
   Distinguish CSS-facing Support Wiki content (`Supportability/AzureAD`) from
   internal Engineering Wiki / EngHub material
   (`IdentityDivision/IdentityWiki` → `eng.ms`); one site's authoring redirect
   does not establish another site's publishing policy.
5. Prefer updating a canonical guide. For a new guide, verify its destination
   and any required navigation/index or `.order` entry from repository
   evidence. For **any new Engineering Wiki / EngHub document**, place it under
   `/IdentityWiki/Teams/DevEx-Android/` (e.g.,
   `/IdentityWiki/Teams/DevEx-Android/Troubleshooting-Guides/...`) regardless
   of product, and use its EngHub (`eng.ms`) URL for reader-facing links.
   Explain the chosen path(s) and update-vs-create decision before editing.

If there are competing plausible canonical targets, resolve the ambiguity with
the engineer or owner before repository edits. Search failure or missing access
is not proof that no guide exists.

## Collect incident evidence before drafting

For new or changed troubleshooting guidance, require evidence of both how the
issue was investigated and what mitigation or escalation was validated. Skip
this gate for access, find-only, and editorial-only requests. Reuse sufficient
evidence already provided in the current request or conversation.

- Ask for one or more IcM IDs or links whose discussions directly document the
  investigation and mitigation, **or** a sanitized summary covering both. When
  multiple IcMs are provided, synthesize recurring log error signatures and
  mitigations across them. Ask for the checks performed, what the results
  established, and the mitigation that worked, how it was verified, and its
  prerequisites. If no mitigation was validated, ask for that to be stated
  explicitly and for the verified escalation instead.
- In the same upfront prompt (or before drafting if incident evidence was
  already supplied), ask whether there are any other details the caller wants
  included — such as prerequisites, escalation contacts, caveats, cross-links,
  or audience/tone notes.
- For an IcM, read the discussion through authorized tooling. An incident title
  or summary alone is not enough. If access fails or the discussion is missing
  either part, ask the caller to supply just the missing facts in sanitized form.
- Wait for the evidence and caller input before producing the draft or PR
  preview. Do not invent missing steps or present a proposed mitigation as
  proven. Do not ask for raw customer logs or identifiers in chat.

## Build an evidence-backed draft

- **Avoid duplicating content across wikis — split by audience and cross-link:**
  - Put **deeper technical reasoning** (root-cause internals, architecture,
    code/flight pointers, internal Kusto queries, and OCE runbooks) in the
    **Engineering Wiki** (`IdentityDivision/IdentityWiki`).
  - Put **actionable, customer-safe CSS troubleshooting steps** (log-error
    lookup tables, safe mitigations, and IcM deflection) in the **Support
    Wiki** (`Supportability/AzureAD`).
  - Cross-link the companion pages to each other rather than maintaining two
    copies, and include an explicit note on the link that **support engineers
    should follow the steps in the Support Wiki if in doubt**.
  - Never copy internal-only engineering details (internal Kusto queries,
    source-code internals, flight names/overrides, or unredacted IcM links)
    into the Support Wiki.
- Read current approved references and relevant source across affected modules.
  Record source links/revisions and supported versions in working notes or the
  PR where appropriate; do not bury the support guide in code-level detail.
- Verify log strings, UI labels, commands, prerequisites, and version/flight
  differences against evidence. Do not generalize one incident into product-wide
  behavior.
- Separate what a signal proves from what it merely suggests. Treat absent logs
  as an evidence gap, not proof an operation never occurred.
- Order steps as collect -> inspect -> classify -> act. Specify exact button
  presses or commands where needed, expected results, and what to do otherwise.
- For log-driven or multi-IcM guides, default to a scannable **Log Error /
  Signature → Owner / Likely Cause → Targeted Mitigation / Next Step** lookup
  table (grouping duplicate signatures and clearly distinguishing OS/OEM,
  configuration, and product-owned causes).
- Include confirmed, ruled-out, and inconclusive outcomes as applicable. Route
  each to a verified safe next action or owner with an escalation package.
- Include an explicit **When NOT to escalate (IcM deflection)** gate alongside
  escalation criteria (for example, deflecting isolated single-user /
  single-device OS/OEM or configuration issues vs. escalating multi-user,
  multi-device, or confirmed product regressions).
- When updating an existing canonical page, check whether it already has an
  `ICM Path` or `Escalation` section (or closely related troubleshooting
  section) and add a brief cross-link pointing to the new triage/deflection
  section so support engineers see it before filing an IcM.
- Keep initial triage non-destructive. Do not recommend clearing app data,
  reinstalling, unregistering, deleting device records, or resetting a device
  without verified scenario-specific guidance, prerequisites, impact warnings,
  and required approval.
- Preserve unrelated valid content when updating. Do not copy entire internal
  incident threads or duplicate a long engineering design.

Use the bundled template only when no target-specific template supersedes it.
Aim for a short actionable guide, not an arbitrary word count at the expense of
essential diagnostic branches.

## Tone and phrasing

Write in a constructive, collaborative, solution-oriented tone aimed at helping
support engineers resolve cases quickly:

- **Lead with what to do**, not what to avoid. Frame prerequisites and
  escalation boundaries as helpful next steps rather than scolding or defensive
  "don't" rules (reserve strict warnings for destructive actions or privacy
  constraints).
- **Keep deflection helpful.** When a case should not be escalated to PG, state
  the clear alternative path (what to check, which team owns it, or what to
  share with the customer) rather than stopping at "do not file an IcM."
- **Use plain, direct language.** Prefer concise active voice over blame-y or
  jargon-heavy phrasing.

Examples:
- *Prefer:* "Before recording a repro video, enable **Screen capture** in
  Authenticator Settings and restart the app so the flow is clearly visible."
  *Avoid:* "Do not submit videos where the screen is blacked out."
- *Prefer:* "For isolated single-device OEM/Keystore failures, share the device
  troubleshooting steps below instead of escalating to PG. Escalate when you
  see multi-user or multi-device impact with logs attached."
  *Avoid:* "Do not escalate single-device issues to PG—this is not our bug."

## Protect evidence

Keep actual tenant/user/device identifiers, correlation IDs, customer logs,
screenshots, and case details in approved case storage. In repository content,
use clearly synthetic examples or descriptive placeholders such as
`<incident-time-utc>` and `<correlation-id>`. Document which fields support must
collect without including real values.

Redact tokens, credentials, personal identifiers, sensitive URLs, and hidden
image/file metadata. Check drafts, filenames, examples, linked assets, commits,
and PR text. Do not move confidential material into a public repository or
distributable skill. Use audience-approved links rather than exposing restricted
incident details.

## Validate before repository writes

Check all of the following:

- Canonical target, repository template/metadata, terminology, and navigation
  agree with current repository guidance and nearby documents.
- Headings, tables, code fences, relative paths/anchors, and required index or
  `.order` entries are valid. For new pages in `IdentityWiki.wiki`, verify
  hyphen-encoded filenames (no spaces) so ADO Wiki does not flag them as
  non-conformant. Resolve cross-page and cross-wiki links against live wiki
  metadata and verify the destination, anchor, and the "follow the Support Wiki
  if in doubt" note when linking between Support Wiki and Engineering Wiki. For
  checkout-based work, run applicable existing documentation lint/link/build
  checks.
- Sources support each diagnostic or remediation claim, with scope/version
  caveats and unresolved SME questions called out.
- Steps state expected outcomes and escalation requirements, including missing
  evidence, timestamps/time zone, versions, and approved log references.
- No unfinished TODOs, drafting instructions, or accidental template fields
  remain. Keep intentional diagnostic placeholders clearly labeled.
- No real customer evidence, secrets, or inappropriate internal-only material
  is included in the proposed destination or PR.
- Diff is scoped. For API edits, verify exact raw source bytes against the Git
  blob ID; use the offline helper to preserve encoding, BOM, and line endings.
  Verify the committed blob against the helper manifest after pushing. Do not
  round-trip the original through a default text decoder or JSON `content`.
- For checkout-based work, run `git diff --check` and inspect staged changes,
  including encoding and Git attributes that may normalize line endings.

Report exact checks and any inaccessible links, missing tools, or outstanding
technical review. Do not claim successful validation or publication from a draft.
