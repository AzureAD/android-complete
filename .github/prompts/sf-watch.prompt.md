---
description: Watch any Android Auth GitHub, GHE, or ADO pull request, repair actionable CI/review findings in an isolated worktree, and hand off when ready for human merge.
---

Run the native **`sf-watch`** Dynamic Workflow via `run_dynamic_workflow` (`name: "sf-watch"`).

1. Extract structured `args` from the user's request:
   - `prUrl` (required): full GitHub, GHE, or Azure DevOps pull request URL
   - `repository`: optional local repo alias if not auto-matched from the URL
   - `waitForCi`: `true` if the user wants polling between checks (default `false`)
   - `pushRepairs`: `true` (default) to push verified fixes, or `false` to leave fixes committed locally in the worktree
   - `maxIterations`: optional iteration bound (default `3`)
2. Omit `limits` unless the user explicitly asked for a ceiling.
3. Never merge or approve a PR automatically. Report the final verdict (`ready`, `waiting-for-ci`, `needs-owner-decision`, or `repaired-local`), head SHA, and summary.
