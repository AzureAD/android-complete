# DevDesignDoc — Markdown-First Feature Design Workflow

`DevDesignDoc` (`design-feature`) is a read-only, Markdown-first dynamic workflow that produces an evidence-backed engineering design and executive human-review brief, ending at an explicit human approval gate.

## Stages

1. **Validate Stage 0** (`validateStage0`)
   - Verifies an approved Stage 0 revision (`title`, `revision`, `approval` bound to `revision`, unique `requirements`, empty `blockingUnknowns`, optional `designTasks`) and pinned `sourceManifest` commits.
   - Fails closed (`recommendation: "Blocked"`, `verdict: "NO-GO"`) if Stage 0 or continuation inputs are invalid.

2. **Stage 1 — Repository Evidence (`Repository evidence`)**
   - Researcher inspects configured/pinned repositories (`software_factory_sources` + native reads) and returns `evidenceMarkdown` (grounded with `repo:path:lines` references) plus tiny metadata (`status: "verified" | "blocked"`, `summary`, `verifiedRepos`, `blockingReason`).
   - Forgivingly accepts JSON or plain Markdown with an optional trailing JSON metadata block.
   - Fails closed only on `status === "blocked"` or empty `evidenceMarkdown`. No schema-repair loops.
   - Skipped when `continuation.evidence` supplies a verified prior evidence snapshot.

3. **Stage 2 — Design Author (`Design author` / `Design revision`)**
   - Reads Stage 0 requirements, `designTasks`, and `evidenceMarkdown` to produce:
     - `designMarkdown`: full engineering design in clean Markdown (recommended readable headings: *Problem & Goals*, *Architecture & Data Flow*, *Component / Repository Changes*, *Contracts & Compatibility*, *Error Handling & Edge Cases*, *Telemetry & Feature Flags*, *Rollout & Testing Plan*, *Risks & Open Questions* — guidance, not a hard-fail schema).
     - `briefMarkdown`: concise executive human-review brief (~1–2 pages) with **no** hard word-count or character-count rejection.
     - Tiny metadata: `title`, `summary`, `targetRepos`, `assumptions`, `openDecisions`, `blockingUnknowns`, `featureFlags` (optional).
   - Forgivingly accepts JSON or Markdown with optional trailing metadata JSON. Fails closed only if `designMarkdown` is empty. No metadata-repair loops.
   - When `continuation.design` is supplied, invokes `Design revision` to revise the prior draft directly.

4. **Stage 3 — Independent Design Review (`Independent design reviewer`, max 2 fix rounds)**
   - A fresh independent reviewer reads `designMarkdown`, `briefMarkdown`, Stage 0 requirements/`designTasks`, and `evidenceMarkdown`.
   - Returns `{ verdict: "GO" | "REVISE" | "NO-GO", summary, findings, reviewMarkdown }` (forgivingly accepts `pass: boolean`, plain-string findings, or Markdown verdicts).
   - When blocking findings exist (or verdict is `REVISE` / `NO-GO`) and `round < 2`, invokes `Design revision` to address engineering findings directly.
   - Ends at `"Ready for human review"` (`verdict: "GO"`, `humanApproval: "pending"`) on approval, or `"Needs clarification"` (`verdict: "NO-GO"`) if blocking findings remain after 2 fix rounds.

## Output Packet Shape

```json
{
  "recommendation": "Ready for human review",
  "verdict": "GO",
  "humanApproval": "pending",
  "summary": "...",
  "reasons": [],
  "fixIterations": 0,
  "reviews": [],
  "stage0": { "title": "...", "revision": "...", "approval": {} },
  "sourceManifest": [{ "repository": "common", "revision": "<sha>" }],
  "evidence": {
    "status": "verified",
    "summary": "...",
    "summaryMarkdown": "...",
    "verifiedRepos": ["common"],
    "blockingReason": ""
  },
  "design": {
    "title": "...",
    "summary": "...",
    "markdown": "...",
    "briefMarkdown": "...",
    "targetRepos": ["common"],
    "assumptions": [],
    "openDecisions": [],
    "blockingUnknowns": [],
    "featureFlags": []
  },
  "pairedDocuments": {
    "detailedDesignMarkdown": "...",
    "humanReviewBriefMarkdown": "..."
  }
}
```

## Verification

```powershell
node --test .github\extensions\DevDesignDoc\workflow.test.mjs
```
