# Investigation Completeness (one-go mode)

A one-go run must reach a verdict for every claim, or prove it has exhausted every source of evidence
and hand back one precise next step. "Low confidence" is never a reason to stop. The run records this in
the case packet's `investigation` group, and `scripts/check_case_packet.py --closure` enforces it.

## The evidence ladder

Every rung ends in one status: `done` (with an evidence `ref`), `not-applicable` (with a `reason`), or
`unavailable` (with a `reason` naming what was tried and who controls access). A rung is not done until
its output was **read**, not just located.

| Rung | What it covers |
|---|---|
| `bundle` | Every entry in the submission bundle, read in memory. Text, logs, source and results; never extract to disk or run the PoC. |
| `shipped_client_code` | Our Android code at the versions the current release actually ships (the shipped pin map), not only `dev`. |
| `service_source` | Service code that could decide the claim (for example eSTS for tokens, consent, redirect or code exchange). Required whenever the claim touches a service contract. |
| `documented_contract` | Our docs and public API contract: what we promise to callers. |
| `standards` | Relevant specifications and platform rules (for example RFC 8252, Android intent and permission rules). |
| `history` | Prior cases, pattern category and our earlier fixes ([vulnerability-patterns.md](vulnerability-patterns.md)). |
| `telemetry` | A read-only query that confirms runtime behaviour, where a signal exists. |
| `own_check` | A check we build ourselves against shipped code: a unit test, a trace, a static proof. Never the researcher's PoC binary. |
| `challenger` | The independent second pass that tries to refute the first ([challenger-prompt.md](challenger-prompt.md)). |

Work the rungs that could change the answer first. A run may only hand back when every rung has a
status.

## Verdict per claim

| Verdict | Meaning |
|---|---|
| `vulnerable` | A security boundary is crossed on shipped code. |
| `not-vulnerable` | Shown that no security boundary is crossed. |
| `likely-not` | The evidence points to no boundary crossed, but one named fact is unconfirmed. |
| `undetermined` | The evidence does not support either answer. |

Each claim records `confidence` (`high`, `medium`, `low`), `deciding_evidence` (a reference), and
`would_change` (the single fact that would change the verdict) unless confidence is high.

The verdict is not the disposition. A `vulnerable` claim already fixed since filing is still
`vulnerable`; real behaviour below the security bar is `not-vulnerable` with a separate reliability
follow-up. When every claim is `undetermined`, the case state must be `blocked`.

## Next step when a claim stays open

A claim that is `undetermined`, or `likely-not` with low confidence, needs a `next_step` with every field:

- `fact`: the one fact that would settle it;
- `system`: where that fact lives;
- `owner`: who can provide it;
- `question`: the exact question to send, ready to paste;
- `if_yes` and `if_no`: the verdict that follows from each answer.

## Explainer pack

So nobody has to ask follow-up questions before sharing the result, every closure includes:

- `summary`: at most five plain lines, suitable to forward to a manager;
- `terms`: plain-language definitions of every protocol or product term used (may be empty);
- `attack_walkthrough`: the attack step by step, or why no step works.

## Packet shape

```json
"investigation": {
  "rungs": {"bundle": {"status": "done", "ref": "_intake/notes.md#bundle"}, "...": {}},
  "claims": {"C1": {"verdict": "likely-not", "confidence": "low", "deciding_evidence": "report.html#c1",
                    "would_change": "...", "next_step": {"fact": "...", "system": "...", "owner": "...",
                    "question": "...", "if_yes": "...", "if_no": "..."}}},
  "explainer": {"summary": ["..."], "terms": [{"term": "...", "meaning": "..."}],
                "attack_walkthrough": "..."}
}
```
