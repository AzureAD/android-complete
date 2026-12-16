# Closure Package (one-go mode)

The closure package is the **last deliverable of a one-go run**: one short, private page a human can
act on in minutes. The run **does not** update or resolve the IcM, and does not submit MSRC forms; a
human reviews the package and closes the case. Write it to
`$VULN_TRIAGE_WORKSPACE/msrc/<window>/closure/<icm>.md`, never to the repo.

Produce it only after `check_case_packet.py <packet> --closure` reports COMPLETE. A `blocked` run
produces the **Blocked hand-off** section only.

## Template

```markdown
# Closure package — IcM <id>

**Decision:** <Fix | No fix | Duplicate of IcM <id> | Blocked>
**Track / components:** <Authenticator | Broker track> / <components>
**Confidence:** <High | Medium | Low> — <one line why>
**Analyzed at:** <repo>@<sha> (one line per repo)
**Shipping state:** <in current release | not shipped | unverified>

## Why (3–5 bullets)
- <decision driver, each with an evidence link>

## Claims
| Claim | Outcome | Evidence |
|---|---|---|
| C1 | <fix / no-fix / duplicate / out-of-scope> | <link> |

## Deliverables
- Fix PR(s): <link per repo, draft, flag ON/OFF verified>   (Fix only)
- Duplicate proof: canonical IcM <id>, same root cause verified at <sha>   (Duplicate only)
- Full report: <path to finding report>

## Suggested MSRC/IcM updates (human submits)
| Field | Suggested value | Basis |
|---|---|---|
| <form field> | <value> | <evidence or "needs human confirmation"> |

## Unverified / for the reviewer
- <anything the checker warned about, stated plainly>

## Human actions
1. Review and merge the PR(s) (Fix), or confirm the rationale (No fix / Duplicate).
2. Submit the suggested MSRC/IcM updates.
3. Resolve the IcM.
```

## Blocked hand-off

```markdown
# Blocked — IcM <id>
**Missing:** <exact input>   **Who can supply it:** <owner>
**Done so far:** <link to partial evidence>
**Resume with:** <the single command or step to re-run once the input exists>
```

## Writing rules

- Lead with the decision. No narrative of how the run went.
- One evidence link per claim; do not paste vulnerability details from the submission.
- If MSRC form semantics are not documented for a field, write **needs human confirmation**. Never guess
  impact or affected-software values.
- A status shown elsewhere (for example "Fixed" on a portal) is not evidence of a shipped fix; cite the
  release that contains it or say unverified.
