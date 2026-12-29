<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# Pull request and approval

## Discover before preparing writes

Verify the organization, repository identity, actual target branch, applicable
instructions, PR template, policies, validation requirements, and content-area
owners. Resolve the target branch tip and pin reads to that exact commit. Check
for an existing source branch and PR before preparing writes. Never use a
personal draft as authority for the target branch or publishing behavior.

Discover the tools available for this organization. Do not assume an ADO MCP
connection scoped to another organization can create this PR. Use documented
authenticated operations, not invented tool arguments or a hard-coded token.

Choose the edit method:

- **API:** For a small edit to one existing Markdown page, use an authenticated
  connection or `az` with the `azure-devops` extension and the explicit target
  organization (`--organization https://dev.azure.com/Supportability` for
  `Supportability/AzureAD` targeting `master`, or
  `--organization https://dev.azure.com/IdentityDivision` for
  `IdentityDivision/IdentityWiki` repo `IdentityWiki.wiki` targeting
  `wikiMaster`). No clone is required. Although `IdentityWiki.wiki` is a
  `ProjectWiki`, use a Git branch + Draft PR targeting `wikiMaster` — never
  call `wiki_upsert_page` to bypass PR review.
- **Checkout:** Prefer for multi-file, attachment, or navigation / `.order`
  changes, new pages, broad searches, or checks requiring a checkout. Reuse an
  appropriate existing one; otherwise confirm the clone destination and prefer a
  shallow sparse clone (`git clone --depth 1 --filter=blob:none --sparse`) since
  both `Supportability/AzureAD` and `IdentityWiki.wiki` are large repositories.
  Inspect dirty state, preserve unrelated work, and stage only approved files.

## Prepare a single-page API edit offline

1. Get the Git item metadata at the pinned base commit. Download the blob by
   object ID as raw bytes (Git Blobs Get with `application/octet-stream`, e.g.
   `az devops invoke` with `--accept-media-type` and `--out-file`). Preserve the
   literal Git path. Do not copy wiki-rendered or JSON-decoded content.
2. Save an operations JSON array in the session workspace. For example:
   `[{"old":"## Logs\n\n","new":"## Logs\n\nSee the log collection guide.\n\n","count":1}]`.
   Operations run in order; each count applies to the result of the preceding
   operation. Use exact anchors and positive counts. Use LF in operations for
   uniformly LF/CRLF/CR sources; the helper matches the original convention.
   For mixed endings specify exact separators in both strings; otherwise prefer
   a checkout and verify byte preservation.
3. Use [prepare_ado_wiki_edit.py](../scripts/prepare_ado_wiki_edit.py) with
   `--source-blob`, `--source-oid`, `--path`, `--base-commit`, `--source-ref`
   (a `refs/heads/docs/...` branch), `--operations`, `--commit-message` (UTF-8
   file, including required trailers), and `--output-dir` (a new session directory).
   Inspect `edit.diff` and `manifest.json`; validate the Markdown and links.
   `push.json` uses base64 so the API can preserve bytes even for UTF-16 pages.
   Keep the raw blob and payload in approved session storage, not in Git or a
   skill package. A helper result is not authorization to send the payload.

## Determine whom to ping

Only **suggest** reviewers based on subject matter experts (SMEs) on the team;
**never** mark or add reviewers as required when creating or updating a PR
(any reviewer added at the caller's explicit request must be added as optional
only). Use this order and cite the source URL/path or policy for each
suggestion:

1. Subject matter experts on the team for the topic (e.g., Android Auth /
   Authenticator / Broker / FIDO2 engineers or CSS SMEs identified from page
   metadata, recent comparable merged PRs, or team ownership).
2. Page/repository author-contributor metadata, ownership templates, and
   document-area ownership. Being an author is not proof of approval authority.
3. Reviewers on recent comparable merged documentation PRs, as optional
   candidates only: previous review does not itself grant authority or establish
   a requirement.
4. Repository contribution guidance and branch policies (read-only awareness).
   Report any visible policy requirements honestly, but do not treat or add
   suggested SMEs as required reviewers.
5. For `Supportability/AzureAD` only: current Support Wiki service Dev/PM
   owners for access or ownership routing. Use previously listed `DYOUNG` /
   `RAYRING` fallback contacts only if current metadata cannot identify someone
   more specific; disclose this limitation. (For `IdentityDivision/IdentityWiki`,
   suggest optional Android Auth / DevEx / Authenticator team SMEs instead.)

Distinguish optional technical SME review from repository policy checks and
from access approval. Do not promise that an access owner can approve or merge
a content PR. Resolve identities unambiguously before adding optional reviewers
on explicit caller request; ask when ambiguous. If policies are inaccessible,
report unknown requirements rather than "none". If the query returns only
status policies or no required-reviewer policy, report that no
required-reviewer policy was found in that query, not that no approval is
needed. A draft can show no PR policy evaluations yet.

For approval-only requests, inspect the existing PR's target, changed paths,
assigned reviewers, votes, and outstanding policies. Give a role/evidence-based
contact recommendation without changing the PR.

## Preview and obtain explicit confirmation

Present the exact proposed operations with:

- organization/repository, verified target, pinned base commit, and proposed source branch;
- files and substantive diff, validation results, and unresolved SME questions;
- commit message, PR title/description, supplied work-item links;
- draft/ready status, reviewer identities, and why each is recommended.

Obtain explicit confirmation before applying the draft to the repository,
creating a branch, committing, pushing, creating/updating a PR, adding reviewers,
or sending a notification. Keep draft status and reviewer selection independent:
default PR creation to **Draft (`--draft true` / `isDraft=true`)** unless the
caller explicitly requests Ready-for-Review, and default to **0 reviewers
attached** (listing suggested optional team SMEs in the handoff message instead)
unless the caller explicitly asks to add specific optional SMEs (adding an
optional SME keeps the PR in Draft unless Ready-for-Review was also explicitly
requested). One confirmation may authorize the clearly enumerated batch; do not
ask repeatedly for the same unchanged approved operations. Material scope,
identity, target, or content changes require renewed confirmation.

Drafting requests are prepare-only by default, even when the caller does not
say so. They end with the session-local draft/patch, proposed PR text, reviewer
table, and unverified items described in the skill's preview handoff, not
remote writes. Never commit or publish customer case data.

## Execute and verify only confirmed operations

Use a scoped documentation branch, never `master`, `wikiMaster`, or the
target/default ref, and never call `wiki_upsert_page` to publish directly to
`wikiMaster`. Follow the owning repository's commit requirements and trailers.
Preserve unrelated work; do not reset, force-push, or bulk-stage the worktree.
Recheck the target tip and source ref before writing. If the approved base
changed, refresh and re-preview the edit before proceeding.

For API work, create only the confirmed source ref at the pinned base (e.g.
`az repos ref create`). Verify the ref creation succeeded and points to that
commit. Submit the reviewed payload through Git Pushes Create (`az devops invoke
--area git --resource pushes --http-method POST --api-version 7.1 --in-file`
with the payload path, explicit organization, and `project`/`repositoryId` route
parameters), using the exact source ref and `oldObjectId` as a compare-and-swap
guard. Check the returned
ref/commit, changed file blobs (exclude directory tree entries), and committed
page blob ID against the manifest before opening a PR. Never reuse the payload against a different ref or base. For a checkout, prefer
a clean worktree; if reusing an existing checkout, verify that the full
`git diff --cached` matches only the approved preview before committing (so
pre-staged unrelated changes are never committed), verify the outgoing commit
diff against the pinned base before pushing, then push only the confirmed source
branch and verify its remote tip.

Before creating a PR, check for an existing PR for the source/target pair.
After a timeout or ambiguous write, read back the branch/commit/PR state before
retrying to avoid duplicate PRs. Stop on permission errors; do not bypass them.

Read back the resulting PR URL, `isDraft` status, source/target, changed paths,
work-item links, reviewer assignments, and applicable checks. Report not-yet-run
or pending checks honestly. Never enable auto-complete, merge, bypass policies,
cast an approval, or claim the article is published because the PR exists or
merged.

Record the target ref before and after the operation and confirm no submitted
ref update targeted it. If the target advanced independently, report that rather
than claiming it was unchanged. For `az repos pr create`, pass the explicit
organization, project, repository, source, target, and `--draft true` (unless
Ready-for-Review was explicitly requested); do not enable auto-complete.

## Close a demo PR

Label a demo PR as draft and "Demo only - do not merge". On a confirmed close
request, verify the PR identity and status, abandon it (e.g.
`az repos pr update --status abandoned`), and read back `abandoned`, not
`completed`. Do not reopen an abandoned demo.

Leave the source branch by default. Offer deletion separately; only delete on
explicit confirmation after verifying the exact remote ref and tip are still the
demo's, the branch is not protected/default/target, and no active PR uses it.
Use an expected-tip guard for deletion and verify the ref is gone. Stop if the
branch moved or is shared; do not force cleanup or delete another ref.

## Return the approval handoff

Provide the PR URL, validation status, and a compact contact table:

| Contact | Role and reason | Evidence | State |
|---|---|---|---|
| Verified identity/group | Optional content SME, visible policy note, or access/owner-routing fallback | Policy/path/service link | Suggested, assigned (optional), or unresolved |

Draft a short message with the PR link, requested review, summary, and remaining
question. Do not send it without confirmation. Explain any separate publishing
step only if verified from repository guidance; otherwise label it unknown.
