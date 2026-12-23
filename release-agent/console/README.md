# Agency Console — Android Release Mission Control

A zero-dependency, **local-first PWA** co-located inside `release-agent/console/` for orchestrating monthly Android releases (`Phases 0–7`), running scoped repository skills via a warm **Agency + Copilot CLI ACP** bridge, and inspecting **Agency MCP** servers.

## Quick Start

```powershell
cd C:\repos\android-complete\release-agent\console
npm start
```

Or double-click `start.cmd` to start the local daemon and open `http://localhost:4317`.

## Run Tests

```powershell
cd C:\repos\android-complete\release-agent\console
npm test
```

## Architecture

- **Warm Python Release Bridge (`src/release-bridge.mjs`)**: Keeps a persistent `python -m orchestrator.cli console-rpc --stdio` worker alive in `release-agent/` for sub-200ms zero-LLM-token board snapshots, readiness checks, drains, gate approvals, write previews/executions, and step overrides.
- **Live `.release-runs/` Watcher & Web Notifications**: Watches `.release-runs/` with debounced `fs.watch`, streams `release_updated` and `owner_alert` SSE events on `/api/releases/events`, and triggers browser Web Notifications + in-app toasts whenever any step transitions to `blocked` or `gate`.
- **Persistent Auto-Drain Scheduler**: Stores schedule state in `.release-runs/console-scheduler.json` (`07:00-19:00/2h` slots: `07:00, 09:00, 11:00, 13:00, 15:00, 17:00, 19:00`) and automatically runs scheduled drains for active non-halted releases.
- **Scoped ACP Repo Skill Co-Processors (`src/acp-bridge.mjs`)**: Spawns clean, context-isolated ACP sessions for `/release-monitoring-report`, `/incident-investigator`, `/release-helper`, `/codebase-researcher`, `/kusto-analyst`, `/test-planner`, and `/pbi-creator`, streaming live findings into the Step Inspector drawer and recording generated report links onto `release-state.json`.
- **Unified Tabs (`Releases | Chats | Skills | MCPs`)**: Full multi-turn Copilot chat backed by IndexedDB (`public/db.js`), `.github/skills/` & `.github/agents/` browser (`src/skills.mjs`), and live `agency.toml` MCP health inspector (`src/mcp-inspector.mjs`).
