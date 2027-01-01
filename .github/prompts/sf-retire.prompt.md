---
description: Fast-path mechanical flight retirement in Software Factory v2 (short retirement note, fail-closed exception guard, isolated worktree removal, verification, independent review, and PR).
---

Run the native `sf-retire` Dynamic Workflow for a mechanical flight removal:

1. Extract structured arguments from the user's request (`flight` or `flights`, `repository`, `featureId`, `pbiId`, `prompt`, `publishMode`, `requireNoteApproval`, `skipLocalVerify`).
2. Invoke `run_dynamic_workflow` with `name: "sf-retire"` and the extracted `args`. Do not invent workflow limit overrides unless the user explicitly requested a ceiling.
3. Mechanical guard rules enforced automatically by `sf-retire`:
   - Preserves currently-enabled (`ON`) behavior and deletes only the flight switch and OFF-only dead code/tests.
   - Fails closed (`full-design-required`) and redirects to `/sf-design` if the change alters an API/IPC contract, changes behavior beyond removing the switch, introduces a replacement switch, deletes an independent fallback, or leaves unresolved material decisions.
   - For cross-repo flights (e.g. defined in `common` and read in `broker`), retires call-site repositories first and defers definition removal until call-site PRs merge.
   - Pauses for human review/approval of `retirement-note.md` before mutating code. Never auto-merge PRs.
