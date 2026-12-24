# Software Factory v2 (`sf`)

Lightweight, Dynamic-Workflow-native Software Factory for Android Auth (`common`, `msal`, `broker`, `adal`, `authenticator`).

## Design Principles

- **100% native Copilot Dynamic Workflows** (zero custom orchestration/locking framework around them).
- **Real `git worktree` isolation + native Copilot tools** (never edits your live repo checkouts; zero custom file-reader sandboxes).
- **Plain Markdown artifacts on disk + tiny native-schema verdict JSON** (zero JSON-wrapped Markdown repair parsers).
- **Native external systems as source of truth** (ADO Features/PBIs, `AuthLibrariesApiReview` PRs, and GitHub/GHE/ADO PRs) + **one small local SQLite run-index** (`node:sqlite`).
- **Deterministic local Gradle/detekt/test verification before AI code review**, with clean fail-forward to CI on infra/timeout issues.
- **Zero runtime npm dependencies** (runs directly on Node.js 24+).

## Phase 1 Workflows & Commands

| Command | Dynamic Workflow | Purpose |
|---|---|---|
| `/sf-code` | `sf-code` | Implement a PBI, bug fix, or spec in `.factory/worktrees/<repo>/...`, run local Gradle verification first, pass independent review, and open a PR (or pause / stay local-only). |
| `/sf-watch` | `sf-watch` | Watch **any** GitHub, GHE, or ADO PR (Factory-created or manual), repair actionable CI or review findings in an isolated worktree, and hand off when ready for human merge. |
| `/sf-status` | *(status)* | List recent `sf-*` runs or inspect one run's events. |

## CLI

```powershell
node tools\sf\cli.ts status
node tools\sf\cli.ts runs --workflow sf-code --json
node tools\sf\cli.ts show <run-id>
node tools\sf\cli.ts snapshot
node tools\sf\cli.ts clean-worktrees
```

## Role-Pinned Models (Optional)

Override per-role model or reasoning effort via `.github/sf.config.json`, `.github/developer-local.json`, or environment variables:
- `SF_MODEL_BUILDER`, `SF_MODEL_REVIEWER`, `SF_MODEL_OBSERVER`
- `SF_REASONING_BUILDER`, `SF_REASONING_REVIEWER`, `SF_REASONING_OBSERVER`

## Tests

```powershell
node --test tools\sf\tests\*.test.ts
```
