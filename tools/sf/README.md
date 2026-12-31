<!-- Copyright (c) Microsoft Corporation. All rights reserved. Licensed under the MIT License. -->

# Software Factory v2 (`sf`)

Lightweight, Dynamic-Workflow-native Software Factory for Android Auth (`common`, `msal`, `broker`, `adal`, `authenticator`).

> **Side-by-side rollout:** Software Factory v1 (`tools/software-factory/`) remains untouched during team burn-in. v2 uses `.factory/` and `%LOCALAPPDATA%\SoftwareFactoryV2\sf.sqlite` so both stacks coexist without colliding.

## Design Principles

- **100% native Copilot Dynamic Workflows** (zero custom orchestration/locking framework around them).
- **Real `git worktree` isolation + native Copilot tools** (never edits your live repo checkouts; zero custom file-reader sandboxes).
- **Plain Markdown artifacts on disk + tiny native-schema verdict JSON** (zero JSON-wrapped Markdown repair parsers).
- **Native external systems as source of truth** (ADO Features/PBIs, `AuthLibrariesApiReview` PRs, and GitHub/GHE/ADO PRs) + **one small local SQLite run-index** (`node:sqlite`). Any teammate on a fresh DevBox can inspect or pick up any feature immediately with zero lock files.
- **Deterministic local Gradle/detekt/test verification before AI code review** (JDK 17+ validated), with clean fail-forward to CI on infra/timeout issues.
- **Zero runtime npm dependencies for core workflows & CLI** (runs directly on Node.js 24+). The optional Electron + React desktop dashboard lives isolated in `tools/sf/dashboard-app/`.

## Workflows & Commands

| Command | Dynamic Workflow | Purpose |
|---|---|---|
| `/sf <feature-id>` | *(coordinator)* | Inspect live ADO Feature + linked Design PR + child PBIs + code PRs (zero-lock teammate handoff) and drive the next workflow. Supports `stack` (open stacked Draft PRs across same-repo PBIs and `common` -> `broker`/`msal`/`adal` submodule-pinned PRs), `restack` (rebase & retarget stacked PRs or bump `common` submodule), and `autopilot [--stack]` (full PR-to-next-PBI lifecycle tracking via `sf_feature_pulse` + `sf_restack_pr` + `sf_sync_submodule`; `autopilot off` to stop). |
| `/sf-design` | `sf-design` | Research repos -> write plain `design.md` + `review-brief.md` -> independent review with surgical edits -> open `AuthLibrariesApiReview` PR linked on the ADO Feature. |
| `/sf-plan` | `sf-plan` | Read *any* design (file, `AuthLibrariesApiReview` PR, or ADO Feature) -> vertical PBI slicing + deterministic DAG validation -> independent review -> gated ADO child PBI creation. |
| `/sf-code` | `sf-code` | Implement a PBI, bug fix, or spec in `.factory/worktrees/<repo>/...`, run local Gradle verification first, pass independent review, and open a PR (or pause / stay `local-only`). |
| `/sf-watch` | `sf-watch` | Watch **any** GitHub, GHE, or ADO PR (Factory-created or manual), repair actionable CI or review findings in an isolated worktree, and hand off when ready for human merge. |
| `/sf-retire` | `sf-retire` | **Fast-path mechanical flight retirement:** author a concise retirement note, enforce fail-closed exception checks (redirecting non-mechanical changes to `/sf-design`), pause for human note approval, delete the flag + OFF-only dead code in an isolated worktree (call-site repos retired before definition repo), verify locally, pass independent review, and open a PR. |
| `/sf-status` | *(status)* | List recent `sf-*` runs or inspect one run's events. |
| `/sf-dashboard` | *(desktop UI)* | Launch the Software Factory v2 Electron Desktop Dashboard (or `-Web` browser mode on `http://127.0.0.1:4318`). |

## Desktop Dashboard & CLI

```powershell
# Launch the standalone Electron + React Desktop Dashboard (auto-installs UI deps on first run)
pwsh -File .\scripts\sf-v2-dashboard.ps1

# Browser mode (same React UI without Electron) or restart an existing instance:
pwsh -File .\scripts\sf-v2-dashboard.ps1 -Web
pwsh -File .\scripts\sf-v2-dashboard.ps1 -Restart

# Zero-dependency CLI commands:
node tools\sf\cli.ts status
node tools\sf\cli.ts feature 3755243
node tools\sf\cli.ts runs --workflow sf-code --json
node tools\sf\cli.ts show <run-id>
node tools\sf\cli.ts snapshot
node tools\sf\cli.ts clean-worktrees            # dry-run
node tools\sf\cli.ts clean-worktrees --force    # remove managed worktrees
```

**Dashboard highlights:**
- **Home Overview:** Runs needing attention, unblocked Ready-to-Code PBIs with 1-click `/sf-code` copy, active PRs, and recent local runs.
- **Unified Features:** Merges live ADO features (tagged `software-factory` under `Engineering\Auth Client`) and local runs by `AB#` ID, with `Mine | Team | Local | Done` filters, live PR lifecycle pills (`Approved · Ready to merge`, `human comments`, `CI running`, `Merged`), and inline `AB#` pinning.
- **Stage Explorers:** Sticky-TOC Design reader, interactive SVG Plan Dependency DAG, collapsible Code Diff viewer, independent Review Rounds, and split-pane **Agent Transcripts** with per-specialist AI credit attribution.
- **Read-Only Ask Copilot Q&A:** Docked Q&A drawer scoped to the active feature, run, PBI, or review round.
- **Desktop features:** Frameless Dark Slate & Soft Light themes, Focus Reader mode (`[`), resizable split panes, 0-credit background PR lifecycle polling + native OS notifications (human comments, approval ready to merge, merged PRs), and **Open in VS Code / Artifacts Folder** buttons.

## Configuration, Area Paths & Role-Pinned Models

- `tools/sf/lessons/android-auth-lessons.md` is injected into `sf-design`, `sf-plan`, and `sf-code` (toggle off with `useLessons: false` for blind evals).
- Override settings via environment variables, `.github/sf.config.json`, or personal gitignored `.github/developer-local.json`:
  - `SF_ADO_AREA_PATH`: Defaults to `Engineering\Auth Client`. Supports `;`-separated area paths (e.g., `Engineering\Auth Client\Broker\Android; Engineering\Auth Client\Android Authenticator App`) or `*` to disable area-path filtering.
  - `SF_ADO_ORG_URL` / `SF_ADO_PROJECT`: Defaults to `https://dev.azure.com/IdentityDivision` / `Engineering`.
  - `SF_HOME`: Defaults to `%LOCALAPPDATA%\SoftwareFactoryV2`.
  - `SF_MODEL_{DESIGNER,PLANNER,BUILDER,REVIEWER,OBSERVER}` and `SF_REASONING_{DESIGNER,PLANNER,BUILDER,REVIEWER,OBSERVER}`.

## Tests & Validation

```powershell
# Core, workflow, ADO REST, and dashboard server tests (zero npm dependencies)
node --test tools\sf\tests\*.test.ts

# Desktop app typecheck & production build
Push-Location tools\sf\dashboard-app
npm run typecheck
npm run build
Pop-Location
```
