---
description: Decompose any engineering design (local file, AuthLibrariesApiReview PR, or ADO Feature) into vertical PBIs and gated ADO child work items.
---

Run the native **`sf-plan`** Dynamic Workflow via `run_dynamic_workflow` (`name: "sf-plan"`).

1. Extract structured `args` from the user's request:
   - `featureId`: ADO Feature ID (auto-discovers linked `AuthLibrariesApiReview` Design PR and attaches created child PBIs)
   - `designPath`: local path to *any* `design.md` (Factory-authored or hand-written)
   - `designPrUrl`: optional `AuthLibrariesApiReview` PR URL
   - `prompt`: optional slicing guidance
   - `backlogMode`: `"pause"` (default, pauses for your approval before creating ADO PBIs), `"apply"`, or `"local-only"`
2. Omit `limits` unless the user explicitly requested a ceiling.
3. Wait for workflow completion or the `approve-backlog` pause checkpoint, then summarize the vertical PBIs (`plan.md`, `pbis.json`), review verdict, and created ADO PBI IDs.
