<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# End-of-shift OCE TSG audit

Use this mode when an on-call engineer (OCE) is wrapping up their shift and
wants ranked, evidence-based suggestions for Support Wiki and/or Engineering
Wiki (EngHub) TSG edits based on the IcMs they handled.

This stage is **strictly read-only**: do not draft files, create branches, or
open PRs during the audit. Return the ranked shortlist and wait for the OCE to
pick which item(s) to draft.

## 1. Resolve scope without unnecessary prompts

- **Time window:** Default to a **rolling 7-day window** ending at the current
  UTC timestamp (matching `oncall-weekly-telemetry-report`). Do not ask for
  dates unless the caller explicitly asks for a different range.
- **Incident scope:** Default to IcMs assigned to the caller (`assignedTo`).
  If the caller's alias is not already known from context (e.g., `m365-user`
  `GetMyDetails` or `icm-get_my_icm_context`), resolve it read-only; if still
  unknown, ask once for their alias or an Android Auth owning team ID. Support
  an optional team-queue audit (`owningTeamId`) or explicit IcM ID list when
  requested.

## 2. Pull and filter shift IcMs (including transferred-away & reassigned IcMs)

**Important:** `icm-search_incidents` only returns IcMs *currently* assigned to
the OCE or team, so it misses transferred-away IcMs — which are often the
highest-value CSS deflection TSG candidates.

1. **Primary discovery (Kusto `IcmDataWarehouse` — catches transfers and
   reassignments):** Query `https://icmcluster.kusto.windows.net` database
   `IcmDataWarehouse` using the `kusto` MCP tool. Both `Incidents` (append-only
   ownership/state history) and `IncidentDescriptions` (`ChangedBy`) capture
   IcMs that touched the OCE or team during the shift even after transfer:

   ```kql
   let alias = "<oce-alias>";
   let window = 7d;
   let byHistory = Incidents
   | where ModifiedDate >= ago(window)
   | where OwningContactAlias =~ alias or MitigatedBy =~ alias or ResolvedBy =~ alias
   | summarize TouchedAt = max(ModifiedDate), TeamsWhileTouched = make_set(OwningTeamName, 5) by IncidentId;
   let byComment = IncidentDescriptions
   | where Date >= ago(window)
   | where ChangedBy =~ alias
   | summarize TouchedAt = max(Date) by IncidentId;
   let touched = union byHistory, byComment
   | summarize TouchedAt = max(TouchedAt) by IncidentId;
   let currentState = Incidents
   | where IncidentId in (touched)
   | summarize arg_max(ModifiedDate, OwningContactAlias, OwningTeamName, Status, IsNoise, Title, IncidentType) by IncidentId;
   touched
   | join kind=inner currentState on IncidentId
   | where IsNoise == 0
   | extend OwnershipDisposition = case(
       OwningContactAlias =~ alias, "Still assigned",
       isempty(OwningContactAlias), strcat("Transferred / unassigned (", OwningTeamName, ")"),
       strcat("Transferred / reassigned (", OwningTeamName, " / ", OwningContactAlias, ")")
     )
   | project IncidentId, Title, IncidentType, Status, OwnershipDisposition, TouchedAt
   | order by TouchedAt desc
   ```

   For a **team-queue audit** instead of a single OCE, replace `byHistory` with
   `where OwningTeamId == <teamId>` (or `OwningTeamName == "<Tenant\\Team>"`)
   on `Incidents` during the window — that catches every IcM that entered the
   team's queue, even if transferred out before individual assignment.
2. **Fallback (only if `icmcluster` Kusto is unavailable):** Fall back to
   `icm-search_incidents` for `assignedTo` / `owningTeamId` in the window, and
   explicitly note under **Not verified** that transferred-away and reassigned
   IcMs could not be included without `IcmDataWarehouse` access.
3. Prioritize **Transferred / reassigned** (especially CSS-deflectable
   transfers), **Mitigated**, and **Resolved** incidents (`CustomerReported`
   and recurring `LiveSite`), plus `Active` incidents that already have a
   confirmed diagnosis or workaround.
4. Exclude noise (`IsNoise != 0` / `isNoise == true`), synthetic test alerts,
   and pure duplicate/correlated child incidents (note recurrence count on the
   parent cluster instead of analyzing the same issue twice).

## 3. Extract verified learnings from discussions

**Note on CRI redaction:** `IcmDataWarehouse` redacts `IncidentDescriptions.Text`
(`** REDACTED **`) on customer-reported incidents (CRIs). Use `IcmDataWarehouse`
to discover the complete `IncidentId` list (including transfers), then call
`icm-get_incident_discussion_entries` (sequentially or in small batches of 2–3
to avoid resetting the `icm` MCP session) to read the actual discussions. An
incident title or summary alone is not enough.

For each candidate IcM, extract:

- **Symptom & log signatures:** Exact error codes, broker/MSAL log strings,
  device/MDM conditions (e.g., COPE/COBO, SDM, Broker switching, Passkey).
- **Root cause status:** Confirmed diagnosis vs. unverified hypothesis.
- **Mitigation / routing outcome:** Verified workaround/mitigation, or whether
  the IcM was transferred/deflected to another team (e.g., Intune, eSTS, 1P
  calling app) and why.
- **Knowledge gap signal:** Did CSS escalate something they could have
  deflected or resolved with better Support Wiki guidance? Or did the OCE have
  to rediscover an internal Kusto query, flight, or code path missing from
  EngHub?
- **IcM intake / filing checklist friction:** Did the OCE have to bounce the
  IcM back to CSS or the customer for missing, incomplete, or unusable intake
  artifacts? Look for recurring intake misses such as:
  - A screen recording where Authenticator screens were blacked/blocked out
    because **Screen Capture** was not enabled in Authenticator Settings
    (forcing a retake).
  - Missing Authenticator/Company Portal Incident ID, correlation ID, or logs
    captured *after* account deletion (which wipes local Authenticator logs).
  - Missing device model, Android OS/patch level, app versions, or MDM
    enrollment mode (COPE/COBO/BYOD/SDM).
  - Missing Android bug report (`adb bugreport`) when hardware Keystore /
    StrongBox attestation fails.

Cluster multiple IcMs that share the same root cause, error signature, or
intake miss into a single candidate recommendation and cite all IcM IDs in the
cluster.

## 4. Check existing TSGs across both wikis

Using the [Android Auth content map](android-auth-content-map.md), inspect the
relevant canonical pages read-only in **both**:

- **Support Wiki (`Supportability/AzureAD`, `master`)**
- **Engineering Wiki / EngHub (`IdentityDivision/IdentityWiki` →
  `IdentityWiki.wiki`, `wikiMaster`)** — remember: never fetch `eng.ms` over
  HTTP; resolve files via `IdentityWiki.wiki` Git APIs.

Classify each IcM or cluster into one of five dispositions:

| Disposition | Criteria | Target |
|---|---|---|
| **Support Wiki TSG edit** | CSS-deflectable transfer, missing `Log Error / Signature → Owner / Likely Cause → Next Step` row, missing `When NOT to escalate` boundary, or outdated customer-facing steps | Canonical topic page in `Supportability/AzureAD` |
| **Support Wiki IcM intake / filing checklist edit** | OCE had to request missing/unusable artifacts or clarify basic prerequisites before investigating (e.g., enabling Authenticator **Screen Capture** before recording a repro video, capturing Incident ID before deleting accounts, providing MDM mode/OS patch level) | Pre-IcM checklist / `Recommendations from PG before IcM` / `ICM Path` / log-collection section in `Supportability/AzureAD` (e.g., `Microsoft-Authenticator-App.md`, `OneAuth-MSAL/Android.md`, or `Device-Registration-and-Authentication-on-Android.md`) |
| **EngHub edit** | Missing internal Kusto query, flight/code pointer, architecture nuance, or OCE runbook — or outdated engineering doc | Existing `IdentityWiki.wiki` page, or **new doc under `/IdentityWiki/Teams/DevEx-Android/` regardless of product** |
| **Both (split, no duplication)** | Actionable CSS triage/deflection or intake checklist belongs in Support Wiki while deeper technical reasoning/Kusto belongs in EngHub | Both wikis, cross-linked with *"Support engineers should follow the steps in the Support Wiki if in doubt."* |
| **Skip (no TSG change)** | One-off product bug already fixed, transient infra blip, unverified hypothesis with no validated mitigation, or already accurately documented | None (list briefly under Skipped) |

Rank recommendations by **Priority**:
- **High:** Recurring IcMs (2+ hits in the shift), high-toil CSS deflections,
  or actively wrong/conflicting existing TSG steps.
- **Medium:** Single clear IcM with a validated mitigation/deflection or a
  reusable Kusto/code-path lookup that will save the next OCE time.
- **Low:** Minor polish, missing cross-link, or legacy doc migration candidate.

## 5. Return the read-only audit report

Return a concise, scannable report with:

1. **Shift window & scope:** Alias/team, exact UTC range, total IcMs scanned,
   count recommended, count skipped.
2. **Recommended TSG edits (ranked table):**
   Columns: `#`, `Priority`, `IcM(s)`, `Target Wiki & Page` (use `eng.ms` URL
   for EngHub and ADO wiki link for Support Wiki, plus exact Git path),
   `Gap Type`, `Proposed Edit (1–2 lines)`, and `Mitigation Verified?`.
3. **Skipped IcMs:** One-line reason per skipped IcM or category so the OCE can
   override if something actually deserves a TSG.
4. **Not verified:** Any wiki access gap (e.g., `Supportability/AzureAD` not
   checked due to missing `az` auth), unread IcM discussion, or unconfirmed
   claim.
5. **Next step:** State explicitly that **no drafts or remote changes were
   made**, and prompt: *"Reply with the item number(s) you'd like to draft
   (e.g., `Draft #1 and #3`) to generate PR previews."*

## 6. Seamless handoff into drafting

When the OCE picks one or more items from the audit report:

- **Reuse the IcM discussions already read** in Step 3 so the
  [incident evidence gate](authoring-and-validation.md#collect-incident-evidence-before-drafting)
  is already satisfied for those IcMs.
- Still ask **once** before drafting whether the OCE has any extra caveats,
  prerequisites, escalation contacts, or tone notes to include (and confirm any
  item where `Mitigation Verified?` was `Partial` or `No`).
- Follow Stage 3 (`Create or update`) and Stage 4 (`PR or approval`) of
  `SKILL.md` normally — preview-first, zero remote writes without explicit
  confirmation, and **never** include customer tenant IDs, UPNs, emails, or raw
  customer logs in any draft or PR text.
