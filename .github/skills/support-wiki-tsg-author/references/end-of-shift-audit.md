<!-- Copyright (c) Microsoft Corporation. All rights reserved. -->

# End-of-shift OCE TSG audit

Use this mode when an on-call engineer (OCE) is wrapping up their shift and
wants ranked, evidence-based suggestions for Support Wiki and/or Engineering
Wiki (EngHub) TSG edits based on the IcMs they handled.

This stage is **strictly read-only**: do not draft files, create branches, or
open PRs during the audit. Return the ranked shortlist and wait for the OCE to
pick which item(s) to draft.

**Scope isolation:** Steps 1–2 below apply **only** to End-of-shift TSG audit
mode (Stage 5). Never ask for an on-call alias or shift window when the user is
running a single-IcM TSG draft/update, access check, document lookup, or PR
preview (Stages 1–4).

## 1. Confirm on-call alias and shift time period

Unless the caller already provided **both** an alias/team queue **and** a shift
time period in their prompt — or supplied an **explicit IcM ID list** (which
skips both this prompt and Step 3 discovery) — ask **once** upfront in a single
short prompt for:

- **On-call alias in scope** (e.g., `melissaahn`, or an owning team queue if
  auditing the whole team — pre-fill/suggest the current user's alias if known
  from context).
- **Shift time period** (e.g., specific start/end dates such as `Dec 15–Dec 22`,
  or `rolling 7 days` as the quick default).

If the caller already supplied both (for example,
`/oce-tsg-audit for melissaahn, Dec 15–Dec 22` or
`/oce-tsg-audit for melissaahn over the last 7 days`), skip the prompt and run
immediately.

## 2. Run a quick read-only preflight check

Before pulling IcMs or inspecting wikis, verify the four read-only dependencies
so new OCEs get immediate, actionable fix instructions instead of mid-run
surprises:

| Dependency | Read-only probe | If unavailable |
|---|---|---|
| **Kusto (`IcmDataWarehouse`)** | `Incidents \| take 1` on `https://icmcluster.kusto.windows.net` DB `IcmDataWarehouse` | Disclose that transferred-away/reassigned IcMs may be missed and fall back to `icm-search_incidents` |
| **IcM MCP** | `icm-get_my_icm_context` (or single-ID `icm-get_incident_details_by_id`) | Tell the OCE to reconnect/restart the `icm` MCP server — CRI discussions are redacted in `IcmDataWarehouse` and require IcM MCP |
| **Support Wiki (`Supportability/AzureAD`)** | `az rest --method get --resource 499b84ac-1321-427f-aa17-267ca6975798 --url "https://dev.azure.com/Supportability/AzureAD/_apis/git/repositories/AzureAD?api-version=7.1"` | Show `az login` (if unauthenticated) or the Support Wiki entitlement path in [access and repository](access-and-repository.md) (if 403); mark Support Wiki checks as unverified |
| **Engineering Wiki (`IdentityWiki.wiki`)** | `repo_file` (`list_directory`) or `az rest` GET on `IdentityWiki.wiki` (`wikiMaster`) | Show `az login` or `mcp-ado-identitydivision` reconnect guidance; mark EngHub checks as unverified |

If all four pass, proceed without extra chatter (just include a 1-line preflight
summary in the final audit report). If any dependency fails, surface the exact
remediation and either continue in degraded mode (disclosing what couldn't be
verified) or stop if both Kusto and IcM MCP are unreachable.

## 3. Pull and filter shift IcMs (including transferred-away & reassigned IcMs)

**Explicit IcM ID list:** If the caller supplied an explicit list of IcM IDs,
skip discovery below and audit **only** those IDs — go straight to Step 4 after
preflight.

**Important:** `icm-search_incidents` only returns IcMs *currently* assigned to
the OCE or team, so it misses transferred-away IcMs — which are often the
highest-value CSS deflection TSG candidates.

1. **Primary discovery (Kusto `IcmDataWarehouse` — catches transfers and
   reassignments):** Query `https://icmcluster.kusto.windows.net` database
   `IcmDataWarehouse` using the `kusto` MCP tool. Both `Incidents` (append-only
   ownership/state history) and `IncidentDescriptions` (`ChangedBy`) capture
   IcMs that touched the OCE or team during the shift even after transfer. Set
   `startTime` and `endTime` from the confirmed shift window (e.g., `ago(7d)`
   to `now()`, or explicit UTC `datetime(...)` bounds):

   ```kql
   let alias = "<oce-alias>";
   let startTime = ago(7d); // or datetime(2026-12-15T00:00:00Z)
   let endTime = now();     // or datetime(2026-12-22T23:59:59Z)
   let byOwnership = Incidents
   | where ModifiedDate between (startTime .. endTime)
   | where OwningContactAlias =~ alias
   | summarize TouchedAt = max(ModifiedDate) by IncidentId;
   let preCandidates = Incidents
   | where ModifiedDate between (startTime - 90d .. startTime)
   | where OwningContactAlias =~ alias
   | distinct IncidentId;
   let preWindowOwned = Incidents
   | where IncidentId in (preCandidates) and ModifiedDate < startTime
   | summarize arg_max(ModifiedDate, PreOwner = OwningContactAlias, PreStatus = Status) by IncidentId
   | where PreOwner =~ alias;
   let byPreWindowTransition = Incidents
   | where IncidentId in ((preWindowOwned | project IncidentId)) and ModifiedDate between (startTime .. endTime)
   | join kind=inner preWindowOwned on IncidentId
   | where OwningContactAlias !~ alias or Status != PreStatus
   | summarize TouchedAt = min(ModifiedDate) by IncidentId;
   let byMitigated = Incidents
   | where MitigateDate between (startTime .. endTime)
   | where MitigatedBy =~ alias
   | summarize TouchedAt = max(MitigateDate) by IncidentId;
   let byResolved = Incidents
   | where ResolveDate between (startTime .. endTime)
   | where ResolvedBy =~ alias
   | summarize TouchedAt = max(ResolveDate) by IncidentId;
   let byComment = IncidentDescriptions
   | where Date between (startTime .. endTime)
   | where ChangedBy =~ alias
   | summarize TouchedAt = max(Date) by IncidentId;
   let touched = union byOwnership, byPreWindowTransition, byMitigated, byResolved, byComment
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

   *(Why `MitigatedBy`/`ResolvedBy` and `byPreWindowTransition` are split out:
   `Incidents` is an append-only snapshot table where `MitigatedBy`/`ResolvedBy`
   persist on later snapshots, so bounding them by `MitigateDate`/`ResolveDate`
   avoids pulling in older IcMs merely updated by someone else during the shift.
   `byPreWindowTransition` catches carryover IcMs already owned by the OCE
   entering the shift whose owner or status changed during the shift — e.g., a
   transfer away without a comment. It uses the first qualifying transition so
   later receiving-team updates do not advance the OCE's touch time; the final
   union still takes the latest independently verified scoped touch.)*

   **Coverage limit:** Both queries intentionally use an owner/team-scoped
   90-day pre-window lookback. A carryover whose last scoped snapshot is older
   than that can be missed when its only in-window update transfers it away.
   Always disclose this limit under **Not verified**, even when Kusto preflight
   succeeds; successful access does not establish complete shift coverage.

   For a **team-queue audit** instead of a single OCE, use this complete
   team-mode query (which retains `OwningTeamId` in `currentState` so
   still-owned team incidents are not misclassified as transferred, and catches
   pre-window carryover incidents whose team or status changed during the
   shift):

   ```kql
   let teamId = <numeric-team-id>; // long
   let startTime = ago(7d);        // or datetime(2026-12-15T00:00:00Z)
   let endTime = now();            // or datetime(2026-12-22T23:59:59Z)
   let byTeamInWindow = Incidents
   | where ModifiedDate between (startTime .. endTime)
   | where OwningTeamId == teamId
   | summarize TouchedAt = max(ModifiedDate) by IncidentId;
   let preCandidates = Incidents
   | where ModifiedDate between (startTime - 90d .. startTime)
   | where OwningTeamId == teamId
   | distinct IncidentId;
   let preWindowOwned = Incidents
   | where IncidentId in (preCandidates) and ModifiedDate < startTime
   | summarize arg_max(ModifiedDate, PreTeamId = OwningTeamId, PreStatus = Status) by IncidentId
   | where PreTeamId == teamId;
   let byPreWindowTransition = Incidents
   | where IncidentId in ((preWindowOwned | project IncidentId)) and ModifiedDate between (startTime .. endTime)
   | join kind=inner preWindowOwned on IncidentId
   | where OwningTeamId != teamId or Status != PreStatus
   | summarize TouchedAt = min(ModifiedDate) by IncidentId;
   let touched = union byTeamInWindow, byPreWindowTransition
   | summarize TouchedAt = max(TouchedAt) by IncidentId;
   let currentState = Incidents
   | where IncidentId in (touched)
   | summarize arg_max(ModifiedDate, OwningTeamId, OwningTeamName, OwningContactAlias, Status, IsNoise, Title, IncidentType) by IncidentId;
   touched
   | join kind=inner currentState on IncidentId
   | where IsNoise == 0
   | extend OwnershipDisposition = case(
       OwningTeamId == teamId, strcat("Still in team queue (", iff(isempty(OwningContactAlias), "unassigned", OwningContactAlias), ")"),
       strcat("Transferred out of team (", OwningTeamName, ")")
     )
   | project IncidentId, Title, IncidentType, Status, OwnershipDisposition, TouchedAt
   | order by TouchedAt desc
   ```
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

## 4. Extract verified learnings from discussions

**Note on CRI redaction:** `IcmDataWarehouse` redacts `IncidentDescriptions.Text`
(`** REDACTED **`) on customer-reported incidents (CRIs). Use `IcmDataWarehouse`
to discover candidate `IncidentId`s (including transfers within the documented
coverage limits), then call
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

## 5. Check existing TSGs across both wikis

Using the [Android Auth content map](android-auth-content-map.md), inspect the
relevant canonical pages read-only in **both**:

- **Support Wiki (`Supportability/AzureAD`, `master`)**
- **Engineering Wiki / EngHub (`IdentityDivision/IdentityWiki` →
  `IdentityWiki.wiki`, `wikiMaster`)** — remember: never fetch `eng.ms` over
  HTTP; resolve files via `IdentityWiki.wiki` Git APIs.

### Lightweight staleness / flight-drift check

For each Support Wiki or EngHub page already inspected for the shift's IcMs, do
a quick code-grounded check against the local `android-complete` checkouts
(`common/`, `broker/`, `msal/`, and `authenticator/` if present), clearly
distinguishing **verified drift** from **suspected drift**:

- **Flights / kill-switches:** Check any flight names mentioned on the page
  against `CommonFlight` / `BrokerFlight` (or the relevant flight enum).
  Distinguish three states:
  - **Removed from local HEAD** → **suspected drift** until removal is verified
    for the page's supported customer releases (older shipped versions may still
    read the flight).
  - **Default-enabled** (compile-time default is `true`, still present in code)
    → **suspected drift only**, because Broker's
    `EcsFlightsProvider.getBooleanValue()` reads cached ECS values before
    falling back to compile-time defaults, so default-enabled flights remain
    overridable at runtime.
  - **Fully rolled out / retired across supported versions** → **verified
    drift** only once confirmed against effective ECS configuration and
    applicable released versions, not local source alone.
- **Workarounds & bug fixes:** Local source (`HEAD`) does not establish which
  fixes have shipped to the supported customer releases covered by the guide.
  Treat a local fix as **suspected drift** until verified against applicable
  released versions.
- **Log signatures, setting labels, & IcM paths:** Flag log messages, UI
  setting names, or routing paths that no longer match current source (noting
  whether older supported releases may still emit the legacy string).

Keep this check scoped to pages touched by the shift's IcMs unless the OCE
explicitly asks for a broader sweep of `android-auth-content-map.md`.

Classify each IcM, cluster, or staleness finding into one of six dispositions:

| Disposition | Criteria | Target |
|---|---|---|
| **Support Wiki TSG edit** | CSS-deflectable transfer, missing `Log Error / Signature → Owner / Likely Cause → Next Step` row, missing `When NOT to escalate` boundary, or outdated customer-facing steps | Canonical topic page in `Supportability/AzureAD` |
| **Support Wiki IcM intake / filing checklist edit** | OCE had to request missing/unusable artifacts or clarify basic prerequisites before investigating (e.g., enabling Authenticator **Screen Capture** before recording a repro video, capturing Incident ID before deleting accounts, providing MDM mode/OS patch level) | Pre-IcM checklist / `Recommendations from PG before IcM` / `ICM Path` / log-collection section in `Supportability/AzureAD` (e.g., `Microsoft-Authenticator-App.md`, `OneAuth-MSAL/Android.md`, or `Device-Registration-and-Authentication-on-Android.md`) |
| **EngHub edit** | Missing internal Kusto query, flight/code pointer, architecture nuance, or OCE runbook — or outdated engineering doc | Existing `IdentityWiki.wiki` page, or **new doc under `/IdentityWiki/Teams/DevEx-Android/` regardless of product** |
| **Both (split, no duplication)** | Actionable CSS triage/deflection or intake checklist belongs in Support Wiki while deeper technical reasoning/Kusto belongs in EngHub | Both wikis, cross-linked with *"Support engineers should follow the steps in the Support Wiki if in doubt."* |
| **Stale / drift cleanup** | Touched page has a confirmed mismatch against supported releases/ECS or broken paths (**verified drift**), or references a locally removed/default-enabled flight or local-only fix (**suspected drift** — verify effective ECS config and supported customer releases before removing guidance) | Affected canonical page in `Supportability/AzureAD` and/or `IdentityWiki.wiki` |
| **Skip (no TSG change)** | One-off product bug already fixed, transient infra blip, unverified hypothesis with no validated mitigation, or already accurately documented | None (list briefly under Skipped) |

Rank recommendations by **Priority**:
- **High:** Recurring IcMs (2+ hits in the shift), high-toil CSS deflections,
  or actively wrong/conflicting existing TSG steps (including misleading stale
  flight/workaround guidance).
- **Medium:** Single clear IcM with a validated mitigation/deflection, a
  reusable Kusto/code-path lookup that will save the next OCE time, or a
  non-blocking stale reference verified against code.
- **Low:** Minor polish, missing cross-link, or legacy doc migration candidate.

## 6. Return the read-only audit report

Return a concise, scannable report with:

1. **Shift window, scope & preflight:** Alias/team, exact UTC range, 1-line
   preflight status (Kusto / IcM MCP / Support Wiki / EngHub), total IcMs
   scanned, count recommended, count skipped.
2. **Recommended TSG edits (ranked table):**
   Columns: `#`, `Priority`, `IcM(s)`, `Target Wiki & Page` (use `eng.ms` URL
   for EngHub and ADO wiki link for Support Wiki, plus exact Git path),
   `Gap Type`, `Proposed Edit (1–2 lines)`, and `Mitigation Verified?`.
3. **Skipped IcMs:** One-line reason per skipped IcM or category so the OCE can
   override if something actually deserves a TSG.
4. **Not verified:** Any wiki access gap (e.g., `Supportability/AzureAD` not
   checked due to missing `az` auth), unread IcM discussion, or unconfirmed
   claim. For discovery-based audits, always include the 90-day pre-window
   owner/team lookback limit: carryovers with older scoped snapshots can be
   missed if their only in-window update transfers them away, even when Kusto
   preflight succeeds. Explicit-ID audits skip discovery and this lookback limit.
5. **Next step:** State explicitly that **no drafts or remote changes were
   made**, and prompt: *"Reply with the item number(s) you'd like to draft
   (e.g., `Draft #1 and #3`) to generate PR previews."*

## 7. Seamless handoff into drafting

When the OCE picks one or more items from the audit report:

- **Reuse the IcM discussions already read** in Step 4 so the
  [incident evidence gate](authoring-and-validation.md#collect-incident-evidence-before-drafting)
  is already satisfied for those IcMs.
- Still ask **once** before drafting whether the OCE has any extra caveats,
  prerequisites, escalation contacts, or tone notes to include (and confirm any
  item where `Mitigation Verified?` was `Partial` or `No`).
- Follow Stage 3 (`Create or update`) and Stage 4 (`PR or approval`) of
  `SKILL.md` normally — preview-first, zero remote writes without explicit
  confirmation, and **never** include customer tenant IDs, UPNs, emails, or raw
  customer logs in any draft or PR text.
