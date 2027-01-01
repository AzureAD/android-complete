---
description: Implement an Android Auth PBI, bug fix, or spec in an isolated git worktree with local verification, independent review, and PR publication.
---

Run the native **`sf-code`** Dynamic Workflow via `run_dynamic_workflow` (`name: "sf-code"`).

1. Extract structured `args` from the user's request:
   - `pbiId`: ADO PBI number if supplied (for example `3859763`)
   - `repository`: target repo alias (`common`, `msal`, `broker`, `adal`, `authenticator`, or `android-complete`)
   - `specPath`: workspace-relative path to a Markdown design or spec file, if supplied
   - `prompt`: direct task instructions or supplemental guidance
   - `publishMode`: `"draft"` (default), `"ready"`, `"pause"` (pauses before pushing), or `"local-only"`
   - `verifyTasks` / `testFilter` / `skipLocalVerify`: optional local Gradle overrides
2. Omit `limits` unless the user explicitly asked for a ceiling.
3. Wait for the workflow completion notification, then report the branch, worktree path, verification summary, review verdict, and PR URL (if published).
