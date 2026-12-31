---
name: support-wiki-tsg-author
description: Help engineers obtain Support Wiki access, find canonical troubleshooting guides across both the Support Wiki (Supportability/AzureAD) and Engineering Hub / Engineering Wiki (EngHub backed by IdentityDivision/IdentityWiki), audit recent on-call (OCE) IcMs for TSG gaps, draft new TSGs or update existing docs, and prepare or create confirmation-gated Azure DevOps documentation PRs. Use for requests such as "get Support Wiki access", "find the support TSG", "find the engineering TSG", "end-of-shift TSG audit", "suggest TSG edits from my on-call shift", "write or update a troubleshooting guide", "update EngHub", "update IdentityWiki", or "create a Support Wiki PR". Not for automatically granting access, publishing directly, or merging changes.
---

<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# Support Wiki TSG Author

## Route the request

Handle only the requested stages; do not turn an access or find-only question
into a draft. Automate read-only discovery and session-local drafts. Require
explicit confirmation for branch creation, commits, pushes, PR creation or
updates, reviewer changes, notifications, PR abandonment, and branch deletion.
Never grant access, submit an access request for someone else, push directly to
the target branch, call `wiki_upsert_page` to bypass PR review, merge, enable
auto-complete, or bypass policy.

**Default for drafting requests:** Any request to write, draft, add, or update
support or engineering TSG content runs as a preview without further
instruction from the caller. Draft the change locally, then return the
[preview handoff](#return-an-honest-handoff) and stop. Do not create a branch,
commit, push, open or update a PR, add reviewers, or notify anyone. Write only
after the caller explicitly asks to create the PR and confirms the previewed
operations. Treat "create a PR" without confirmation as permission to preview,
not to write.

Route content by audience and always **search both wikis read-only** during
discovery to avoid drift:

- **Support Wiki (`Supportability/AzureAD`, target `master`):** CSS /
  support-facing actionable troubleshooting steps and IcM deflection (not
  `SupportWikiDocumentation`, which is the platform guidance hub).
- **Engineering Wiki / EngHub (`IdentityDivision/IdentityWiki` →
  `IdentityWiki.wiki`, target `wikiMaster`, auto-mirrored to `eng.ms`):**
  deeper technical reasoning, architecture/code/flight context, internal Kusto
  queries, and OCE runbooks. **EngHub and IDWiki share this exact same backing
  Git repository** — never fetch `https://eng.ms/...` over HTTP (it redirects to
  sign-in) and never ask the user for an EngHub Edit/source link. Instead, map
  the EngHub URL prefix to its parent folder in `IdentityWiki.wiki`
  (`wikiMaster`), list that folder via Git API (`repo_file` `list_directory` or
  `az rest`), match the lowercase EngHub slug **case-insensitively** to the
  exact-case `.md` Git path, and read it directly (see the
  [content map](references/android-auth-content-map.md)). Search all existing
  Android Auth hubs, place **any new engineering doc under
  `/IdentityWiki/Teams/DevEx-Android/` regardless of product**, and use the
  **EngHub (`eng.ms`) URL** for reader-facing links.

Start with the [Android Auth content map](references/android-auth-content-map.md),
then verify the live destination(s).

1. **Access:** Read [access and repository](references/access-and-repository.md).
   Resolve the correct organization and authentication context before checking
   access. Return the access path and justification when access is missing.
2. **Find:** Read [authoring and validation](references/authoring-and-validation.md).
   Inspect repository guidance and search **both** the Support Wiki and the
   Engineering Wiki for canonical documents. Return the verified document
   links/paths; do not edit for a find-only request.
3. **Create or update:** For new or changed troubleshooting guidance, apply the
   [incident evidence gate](references/authoring-and-validation.md#collect-incident-evidence-before-drafting)
   before drafting: collect the IcM discussion (or sanitized investigation and
   mitigation summary) and ask upfront whether there are any other details the
   caller wants included before drafting. Wait for the caller's response if
   either is still needed. Explain the target selection (Support Wiki,
   Engineering Wiki, or both) before editing. Draft in the session workspace
   until repository changes are confirmed. Prefer a short, scoped section in
   the canonical page over a duplicate guide. Then prepare the PR preview from
   step 4 without writing to the repository.
   Use the [offline edit helper](scripts/prepare_ado_wiki_edit.py) for small,
   single-page API edits. Use a checkout for broader searches, multi-file or
   attachment changes, navigation/new-page `.order` changes, or
   repository-local validation.
4. **PR or approval:** Read [PR and approval](references/pull-request-and-approval.md).
   Discover the real target branch (`master` for `Supportability/AzureAD`,
   `wikiMaster` for `IdentityDivision/IdentityWiki`), policies, and owners
   read-only. Preview the exact changes and operations. Execute only after an
   explicit PR request and confirmation, then read back mutation results. Write
   only to the approved source branch, never the default or target branch.
5. **End-of-shift TSG audit:** Read [end-of-shift audit](references/end-of-shift-audit.md).
   Ask once upfront for the **on-call alias in scope** and **shift time period**
   if not already supplied (audit-only — never ask for shift scope during
   single-IcM drafting in step 3), run the quick read-only **preflight check**
   (Kusto `IcmDataWarehouse`, IcM MCP, Support Wiki, EngHub), then discover IcMs
   the OCE (or team queue) touched over the shift window — including
   **transferred-away and reassigned IcMs** via `IcmDataWarehouse`
   (`icmcluster.kusto.windows.net`), disclosing the 90-day pre-window
   owner/team lookback coverage limit even when preflight succeeds — read their
   discussions, compare verified
   root causes, mitigations, and **IcM intake / pre-IcM filing checklist
   misses** (e.g., unusable screen recordings without Screen Capture enabled,
   missing logs/Incident IDs, missing MDM/device context) against canonical
   pages in **both** the Support Wiki and Engineering Wiki / EngHub — running
   a lightweight **staleness / flight-drift check** on any touched TSG pages
   against local code — and return
   a **read-only** ranked shortlist of suggested edits. Do not draft or write
   until the OCE selects which item(s) to draft, then hand off into step 3
   reusing the already-collected IcM evidence.

## Author the support document

Use the target repository's instructions and templates first; otherwise adapt
the [short TSG template](assets/support-tsg-template.md). Avoid maintaining two
copies of the same guidance across wikis:

- **Support Wiki:** Keep the guide concise, constructive, evidence-based,
  customer-safe, and actionable for a support engineer — lead with helpful next
  steps rather than scolding "don't" language (see
  [Tone and phrasing](references/authoring-and-validation.md#tone-and-phrasing)).
  Separate observations, possible causes, and confirmed diagnosis. Include a
  safe next action for each outcome, including inconclusive evidence. For
  log-driven or multi-IcM guides, default to a scannable **Log Error / Signature
  → Owner / Likely Cause → Targeted Mitigation / Next Step** lookup table.
  Always include an explicit **When NOT to escalate (IcM deflection)** boundary
  alongside escalation criteria. When updating a canonical page, check for an
  existing `ICM Path` or `Escalation` section and add a brief cross-link to the
  new triage/deflection section so support engineers hit the gate before filing
  an IcM.
- **Engineering Wiki:** Hold deeper technical reasoning, root-cause internals,
  Kusto queries, code/flight pointers, and OCE runbooks rather than repeating
  CSS triage steps. Do not copy internal-only engineering details into the
  Support Wiki.
- **Cross-linking:** When companion Support Wiki and Engineering Wiki pages
  exist, link them to each other and include an explicit note on the link that
  **support engineers should follow the steps in the Support Wiki if in doubt**.

Use current source and approved documentation to verify technical claims.
Invoke applicable research or incident skills when their task warrants it;
do not manufacture an incident or launch a workflow just to write a guide.
Keep customer-specific evidence in approved case storage, never in the skill,
committed examples, PR text, or exported package.

## Return an honest handoff

Once the drafting prerequisites are met, return this preview without being asked:

1. **Target:** verified page link and Git path, why it was chosen, and whether
   this updates an existing page or creates a new one.
2. **Draft:** session-local file path and a short summary of the change.
3. **Proposed diff:** a scoped unified diff against the pinned base commit.
4. **Proposed PR:** title, description, target branch, proposed source branch,
   and draft/ready status (keep draft and reviewer defaults independent: default
   to **Draft** unless Ready-for-Review is explicitly requested, and default to
   **0 reviewers attached** unless specific optional SMEs are explicitly
   requested).
5. **Reviewers:** a table of **suggested optional** reviewers based on team
   subject matter experts (citing the evidence for each), plus any visible
   repository policy notes or access/routing fallbacks. Only suggest SME
   reviewers — never mark or add reviewers as required. If no required-reviewer
   policy is visible, say that rather than "none."
6. **Not verified:** technical claims, links, policies, reviewers, access, or
   publishing behavior that could not be confirmed, and why.
7. **Next step:** state that no remote change was made and what the caller can
   say to create the PR.

After confirmed writes, report the verified PR URL, changed paths, and
validation. Name any visible repository policy notes and suggested optional SME
contacts with their evidence and roles; distinguish reviewers already assigned
(if explicitly requested) from people merely suggested. Report unresolved
evidence or access gaps.

If blocked, stop the blocked operation. If the incident evidence gate is met,
offer session-local drafting from available approved sources, but do not claim
repository search, policy checks, reviewer assignment, publication, or access
succeeded.
