---
description: Inspect an ADO Feature's live state across ADO, AuthLibrariesApiReview, and code PRs, then drive the next Software Factory v2 workflow.
---

Act as the thin Software Factory v2 coordinator for the requested ADO Feature:

1. Call `sf_feature` with the numeric `featureId` (and `sf_status` to check any local runs on this DevBox).
   - `sf_feature` derives the exact stage live from ADO, linked `AuthLibrariesApiReview` Design PRs, child PBIs, and linked code PRs, so teammate handoffs work cleanly with zero local lock state.
2. Present a concise status summary:
   - Current stage (`needs-design`, `design-in-review`, `needs-plan`, `ready-to-code`, `watching-prs`, or `complete`)
   - Linked Design PR(s), child PBIs (highlighting dependency-ready items and assignees), and open code PR(s)
   - Recommended next command (`sf-design`, `sf-plan`, `sf-code`, `sf-watch`, or `sf-retire` for mechanical flight retirements)
3. If the user asked to proceed immediately (or confirms the recommended step), invoke the corresponding native Dynamic Workflow via `run_dynamic_workflow`. Never auto-merge PRs or skip human approval gates.
