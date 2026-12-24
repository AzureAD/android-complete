# Software Factory v2 (`sf`)

Lightweight, Dynamic-Workflow-native Software Factory for Android Auth (`common`, `msal`, `broker`, `adal`, `authenticator`).

## Design Principles

- **100% native Copilot Dynamic Workflows** (zero custom orchestration/locking framework around them).
- **Real `git worktree` isolation + native Copilot tools** (never edits your live repo checkouts; zero custom file-reader sandboxes).
- **Plain Markdown artifacts on disk + tiny native-schema verdict JSON** (zero JSON-wrapped Markdown repair parsers).
- **Native external systems as source of truth** (ADO Features/PBIs, `AuthLibrariesApiReview` PRs, and GitHub/GHE/ADO PRs) + **one small local SQLite run-index** (`node:sqlite`).
- **Deterministic local Gradle/detekt/test verification before AI code review**, with clean fail-forward to CI on infra/timeout issues.
- **Zero runtime npm dependencies** (runs directly on Node.js 24+).

## Workflows & Commands

| Command | Dynamic Workflow | Purpose |
|---|---|---|
| `/sf <feature-id>` | *(coordinator)* | Inspect live ADO Feature + linked Design PR + child PBIs + code PRs (zero-lock teammate handoff) and drive the next workflow. |
| `/sf-design` | `sf-design` | Research repos -> write plain `design.md` + `review-brief.md` -> independent review with surgical edits -> open `AuthLibrariesApiReview` PR linked on the ADO Feature. |
| `/sf-plan` | `sf-plan` | Read *any* design (file, `AuthLibrariesApiReview` PR, or ADO Feature) -> vertical PBI slicing + deterministic DAG validation -> independent review -> gated ADO child PBI creation. |
| `/sf-code` | `sf-code` | Implement a PBI, bug fix, or spec in `.factory/worktrees/<repo>/...`, run local Gradle verification first, pass independent review, and open a PR (or pause / stay local-only). |
| `/sf-watch` | `sf-watch` | Watch **any** GitHub, GHE, or ADO PR (Factory-created or manual), repair actionable CI or review findings in an isolated worktree, and hand off when ready for human merge. |
| `/sf-status` | *(status)* | List recent `sf-*` runs or inspect one run's events. |
| `/sf-dashboard` | *(local UI)* | Launch the zero-dependency Team Software Factory Dashboard (`http://127.0.0.1:4318`). |

## Team Dashboard & CLI

```powershell
pwsh -File .\scripts\sf-v2-dashboard.ps1
# or directly:
node tools\sf\cli.ts dashboard --open
node tools\sf\cli.ts status
node tools\sf\cli.ts feature 3755243
node tools\sf\cli.ts runs --workflow sf-code --json
node tools\sf\cli.ts show <run-id>
node tools\sf\cli.ts snapshot
node tools\sf\cli.ts clean-worktrees
```

## Offline Lessons & Role-Pinned Models

- `tools/sf/lessons/android-auth-lessons.md` is injected into `sf-design`, `sf-plan`, and `sf-code` (toggle off with `useLessons: false` for blind evals).
- Override per-role model or reasoning effort via `.github/sf.config.json`, `.github/developer-local.json`, or env vars:
  `SF_MODEL_{DESIGNER,PLANNER,BUILDER,REVIEWER,OBSERVER}`, `SF_REASONING_{DESIGNER,PLANNER,BUILDER,REVIEWER,OBSERVER}`.

## Tests

```powershell
node --test tools\sf\tests\*.test.ts
```
