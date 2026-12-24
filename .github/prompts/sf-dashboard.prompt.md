---
description: Launch the lightweight Software Factory v2 Team Dashboard on 127.0.0.1.
---

Launch the Software Factory v2 Team Dashboard for this workspace:

1. Run `node tools\sf\cli.ts dashboard --port 4318` (detached if the user wants it to stay open after this turn) or check if `http://127.0.0.1:4318/api/health` is already live.
2. Share the exact loopback URL (`http://127.0.0.1:4318`) and remind the user that workflows are launched from Copilot Chat (`/sf`, `/sf-design`, `/sf-plan`, `/sf-code`, `/sf-watch`) while the Dashboard provides live visibility, rendered Markdown docs, and one-click copy commands.
