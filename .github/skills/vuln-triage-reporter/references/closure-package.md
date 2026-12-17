# Closure Package (one-go mode)

The closure package is the **case page**: the last deliverable of a one-go run, and the page a human
acts on. It fits on about one screen. Detail lives behind links, never repeated on the page. The run
**does not** update or resolve the IcM, and does not submit MSRC forms; a human reviews the package and
closes the case. Write it to `$VULN_TRIAGE_WORKSPACE/msrc/<window>/closure/<icm>.md` (or `.html`),
never to the repo.

Produce it only after `check_case_packet.py <packet> --closure` reports COMPLETE. A `blocked` run
produces the **Blocked hand-off** section only.

## Three layers, one reader each

| Layer | Reader | Holds |
|---|---|---|
| Case page (this template) | Engineer acting on the case | What's reported, decision, actions, claims, Plan of Action draft |
| Agent spec (`agent-specs/<icm>.agent.md`) | Coding agent | Files to change, acceptance criteria, gates, constraints, test plan |
| Evidence appendix (finding report) | Reviewer, auditor | Code citations, exploit narrative, both passes, search log, scope contract |

The case page links to the other two and never copies from them. Timing and effort go to the run record,
not the page.

## Template (in this order)

```markdown
# <Short title, 2–5 words>
IcM <id> | <component> | MSRC filed <tier>, Sev <n> | Prior case <id, if any>

**What's reported:** <one or two plain sentences: who could do what to whom, through which entry point>

| Decision | Severity | Confidence | Release |
|---|---|---|---|
| <Fix / No fix / Duplicate / Blocked> — <state, e.g. PR in review> | <ours> — <kept as filed / raised / lowered> | <level> — <where it is high or low> | <version or "no date"> — <shipped / not shipped / unverified> |

**Our answer:** <2–3 sentences: the decision and the one reason that drives it>

## Needs action
| Action | Detail | Owner |
|---|---|---|
| <verb first> | <one line> | <role or person> |

## Claims
| # | Claim (short, plain) | Result |
|---|---|---|
| 1 | <≤12 words> | <Confirmed / Partly true / Overstated / Not true / Not run / Not traced> |

## Plan of Action draft   (collapsed by default)
One block per MSRC tab field, each ready to paste: Ownership, Fix Plan, Fix Tracking, Affected Software.
A field whose meaning isn't documented says **needs human confirmation**.

## Open questions   (collapsed)
- <question> — owner <role>; <effect if answered>

## Why we decided this   (collapsed, at most 3 bullets)
- <reachability, existing controls, severity driver>

Links: Fix spec for agents | Full evidence
```

## Blocked hand-off

```markdown
# Blocked — IcM <id>
**What's reported:** <same rule as above>
**Missing:** <exact input>   **Who can supply it:** <owner>
**Done so far:** <link to partial evidence>
**Resume with:** <the single command or step to re-run once the input exists>
```

## Writing rules

- **What's reported** comes first and is plain language: the capability claimed, the actor, and the
  entry point, for example "a locally installed app can crash the sign-in screen by launching one of its
  activities directly". No repro steps, payloads, PoC code, parameter values or file:line citations;
  those stay in the evidence appendix.
- Lead every section with its conclusion. No narrative of how the run went.
- Confidence is one level plus where it is high or low, never a paragraph.
- Every action and open question names an owner. Unknown owner is itself an action.
- Claims use the fixed result tags above; one evidence link per claim lives in the appendix.
- If MSRC form semantics are not documented for a field, write **needs human confirmation**. Never guess
  impact or affected-software values.
- A status shown elsewhere (for example "Fixed" on a portal) is not evidence of a shipped fix; cite the
  release that contains it or say unverified.
