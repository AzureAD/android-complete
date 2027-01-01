---
description: Launch the Software Factory v2 Desktop Dashboard (Electron + React) or loopback web view.
---

Launch the Software Factory v2 Dashboard for this workspace:

1. Run `pwsh -File .\scripts\sf-v2-dashboard.ps1` to open the standalone Electron desktop app (first launch installs UI dependencies and builds the React bundle automatically). Pass `-Web` to open the same React UI in a browser tab instead, or `-Restart` to replace an older instance.
2. Remind the user that workflows are launched from Copilot Chat (`/sf`, `/sf-design`, `/sf-plan`, `/sf-code`, `/sf-watch`) while the Dashboard provides live ADO/PR visibility, rendered designs/plans/diffs, subagent transcripts, AI credit analytics, and read-only Ask Copilot Q&A.
