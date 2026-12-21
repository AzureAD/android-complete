---
name: support-wiki-tsg-author
description: Help engineers obtain Support Wiki access, find canonical troubleshooting guides, draft new TSGs or update existing docs, prepare or create Azure DevOps documentation PRs, and identify reviewers or approval contacts. Use for requests such as "get Support Wiki access", "find the support TSG", "write or update a troubleshooting guide", "create a Support Wiki PR", or "who should I ping for approval". Not for automatically granting access, publishing, or merging changes.
---

<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# Support Wiki TSG Author

## Route the request

Handle only the requested stages; do not turn an access or find-only question
into a draft. Automate read-only discovery and session-local drafts. Require
explicit confirmation for branch creation, commits, pushes, PR creation or
updates, reviewer changes, notifications, PR abandonment, and branch deletion.
Never grant access, submit an access request for someone else, merge, enable
auto-complete, or bypass policy.

**Default for drafting requests:** Any request to write, draft, add, or update
support content runs as a preview without further instruction from the caller.
Draft the change locally, then return the [preview handoff](#return-an-honest-handoff)
and stop. Do not create a branch, commit, push, open or update a PR, add
reviewers, or notify anyone. Write only after the caller explicitly asks to
create the PR and confirms the previewed operations. Treat "create a PR"
without confirmation as permission to preview, not to write.

Route Android Authenticator and Broker product content to `Supportability/AzureAD`,
not `SupportWikiDocumentation` (the platform guidance hub). Start with the
[Android Auth content map](references/android-auth-content-map.md), then verify the
live destination.

1. **Access:** Read [access and repository](references/access-and-repository.md).
   Resolve the correct organization and authentication context before checking
   access. Return the access path and justification when access is missing.
2. **Find:** Read [authoring and validation](references/authoring-and-validation.md).
   Inspect repository guidance and search for the canonical document. Return
   the verified document link/path; do not edit for a find-only request.
3. **Create or update:** Before drafting, if the current session is not already
   using a Gemini model, briefly suggest switching to a Gemini model via `/model`
   and explicitly explain why — Gemini models tend to produce cleaner, clearer,
   and more human-readable support documentation — then ask whether to switch
   first or continue with the current model; skip this prompt if already on a
   Gemini model. For new or changed troubleshooting
   guidance, apply the
   [incident evidence gate](references/authoring-and-validation.md#collect-incident-evidence-before-drafting)
   before drafting: collect the IcM discussion (or sanitized investigation and
   mitigation summary) and ask upfront whether there are any other details the
   caller wants included before drafting. Wait for the caller's response if
   either is still needed. Explain the target selection before editing. Draft
   in the session workspace until repository changes are confirmed. Prefer a
   short, scoped section in the canonical page over a duplicate guide. Then
   prepare the PR preview from step 4 without writing to the repository.
   Use the [offline edit helper](scripts/prepare_ado_wiki_edit.py) for small,
   single-page API edits. Use a checkout for broader searches, multi-file or
   attachment changes, navigation changes, or repository-local validation.
4. **PR or approval:** Read [PR and approval](references/pull-request-and-approval.md).
   Discover the real target branch, policies, and owners read-only. Preview the
   exact changes and operations. Execute only after an explicit PR request and
   confirmation, then read back mutation results. Write only to the approved
   source branch, never the default or target branch.

## Author the support document

Use the target repository's instructions and templates first; otherwise adapt
the [short TSG template](assets/support-tsg-template.md). Keep the guide concise,
evidence-based, and actionable for a support engineer. Separate observations,
possible causes, and confirmed diagnosis. Include a safe next action for each
outcome, including inconclusive evidence. For log-driven or multi-IcM guides,
default to a scannable **Log Error / Signature → Owner / Likely Cause → Targeted
Mitigation / Next Step** lookup table. Always include an explicit **When NOT to
escalate (IcM deflection)** boundary alongside escalation criteria. When
updating a canonical page, check for an existing `ICM Path` or `Escalation`
section and add a brief cross-link to the new triage/deflection section so
support engineers hit the gate before filing an IcM.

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
   and draft/ready status (default to **Draft PR with 0 reviewers attached**
   unless the caller explicitly requests Ready-for-Review or asks to add
   specific optional SMEs).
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
validation. Name the required reviewers and recommended contacts with their
evidence and roles; distinguish reviewers already assigned from people merely
suggested. Report unresolved evidence or access gaps.

If blocked, stop the blocked operation. If the incident evidence gate is met,
offer session-local drafting from available approved sources, but do not claim
repository search, policy checks, reviewer assignment, publication, or access
succeeded.
