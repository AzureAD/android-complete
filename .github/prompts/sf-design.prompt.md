---
description: Research Android Auth repos, author plain-Markdown design.md + review-brief.md, pass independent review, and publish an AuthLibrariesApiReview PR.
---

Run the native **`sf-design`** Dynamic Workflow via `run_dynamic_workflow` (`name: "sf-design"`).

1. Extract structured `args` from the user's request:
   - `featureId`: ADO Feature ID if supplied (loads requirements and links the Design PR on the Feature)
   - `requirementsPath`: workspace path to a Markdown requirements doc, if supplied
   - `prompt`: direct requirements or extra focus instructions
   - `repositories`: optional target repo aliases (`["authenticator"]`, `["common", "broker"]`, etc.)
   - `designDirName`: optional folder name inside `AuthLibrariesApiReview` (default `[Android] <Title>`)
   - `publishMode`: `"draft"` (default), `"pr"`, `"pause"` (pauses before opening PR), or `"local-only"`
2. Omit `limits` unless the user explicitly requested a ceiling.
3. Wait for workflow completion, then share the `design.md` and `review-brief.md` paths, review verdict, open decisions, and `AuthLibrariesApiReview` PR URL (if published).
