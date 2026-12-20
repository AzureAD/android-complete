# Case Packet (one-go mode)

A **case packet** is the single private JSON record a one-go run builds for one MSRC IcM. It gathers
everything the run needs **before** analysis, then records the evidence for the run's terminal state.
It lives in the private workspace (`$VULN_TRIAGE_WORKSPACE/msrc/<window>/packets/<icm>.json`), never in
the repo. `scripts/check_case_packet.py` is the gate.

> The packet holds **references** to evidence (paths, links, commit SHAs), not copied vulnerability
> content. Restricted case material stays in its approved system or the private `_intake/` folder.

## Why

Today the run discovers missing inputs mid-investigation (an unextracted bundle, a stale checkout, an
unknown shipping state, an unclear claim split) and stops to ask. One-go mode front-loads every input:
if something required is missing, the run ends **Blocked** with one precise list of asks, instead of
asking piecemeal.

## Groups and fields

| Group | Fields | Required for readiness | Source |
|---|---|---|---|
| `case` | `icm_id`, `msrc_case_id`, `severity`, `filed_tier`, `created`, `due`, `owning_team`, `linked_icms` | `icm_id`, `severity`, `filed_tier`, `created`, `owning_team` | IcM |
| `submission` | `claims[]` (`id` per researcher sub-claim), `affected_version`, `poc_source_available`, `bundle_ref` | `claims`, `affected_version` | MSRC bundle intake ([msrc-bundle-intake.md](msrc-bundle-intake.md)) |
| `product` | `track` (`authenticator` \| `broker`; broker = Broker/Common/MSAL), `components[]`, `entry_point`, `repos[]` (`name`, `branch`, `shipped_version`, `shipped_tag`, `shipped_sha`), `shipped` (`release_ref`, `libraries`) | `track`, `components`, `repos` | Submission + code |
| `code_state` | `preflight` (`PASS`/`FAIL`), `repos[]` (`name`, `head_sha`, `remote_ok`, `pins_consistent`) | `preflight` = PASS; `repos` non-empty, each with `head_sha` and `remote_ok` = `pins_consistent` = true | `scripts/preflight.py` |
| `shipping` | `in_current_release` (true/false/null), `fixed_in_version`, `evidence_ref` | warn if unknown | Release branches/tags |
| `history` | `searched`, `candidates[]` (`icm_id`, `similarity`, `proven_same_root_cause`, `evidence_ref`) | `searched` = true | Step 1.5, historical inventory |
| `controls` | `reviewed`, `notes_ref` | – | Code + flight config |
| `closure_rules` | `documented`, `form_fields_ref` | warn if not documented | MSRC guidance (open) |
| `tracking` | `parent_feature`, `work_item`, `existing_prs[]` | warn if no `work_item` (required at closure for `fix`) | ADO |
| `ownership` | `pr_reviewers[]`, `escalation_contact` | `escalation_contact` | Team config |
| `summary` | `reported` (plain, no repro steps), `answer`, `actions[]` (`action`, `owner`) | closure check only | The run; feeds the case page |
| `disposition` | see below | closure check only | The run |

A **multi-component** case is one packet with several `components`; roll-ups count it once.

## Routing and code state

`scripts/route_case.py <packet> --text <materials dir> --track <authenticator|broker>` fills `product`
and `code_state` from evidence instead of by hand:

- **Routing.** Every fully qualified class or package named in the submission is looked up in the
  tracked main source (`.java`, `.kt`, `.aidl`) of the top-level checkouts: an exact class first, then
  the longest package prefix owned by exactly one repo. Matches set `components` and `repos`; each
  lookup is kept in `product.routing` with its path. Identifiers that match nothing (often the
  researcher's own PoC package) or several repos are listed as `unresolved`; nothing routed = BLOCKED.
- **Track** comes from the IcM's product and is never inferred from code. Authenticator ships Broker,
  Common and MSAL as libraries pinned in `PhoneFactor/gradle.properties`; a fix in those repos reaches
  users only through that pin. Pass `--release-ref <Authenticator release tag>` to read the pins at the
  release under review: `product.shipped` then records each library's version, release tag (`v<version>`)
  and commit, and every routed repo gets `shipped_version`, `shipped_tag` and `shipped_sha`. Review the
  code at `shipped_sha`, not at the checkout's branch head. A pin with no matching tag in our checkout is
  BLOCKED with an ask. Without `--release-ref` the working tree's pins are recorded, unresolved tags are
  left as null, and the result is a lead only.
- **Code state.** `code_state.preflight` is the `preflight.py` result (`--skip-fetch`, or a saved
  `--preflight-json`); each routed repo records `head_sha`, `branch`, `remote_ok` (origin is the
  canonical repo) and `pins_consistent` (nested checkouts the repo builds against match its gitlinks).

Existing `components`/`repos` are kept unless `--refresh` is given. Run it in a dedicated checkout on
each repo's default branch: a shared checkout parked on feature branches routes correctly but its
freshness check fails, by design. For a dedicated triage checkout, set `VULN_TRIAGE_SOURCE_ROOT` to its
root once per session so every `preflight.py` and `route_case.py` call uses it; both default to
`C:\src\android-complete` otherwise, and preflight reports the root it checked. `--release-ref` works on
either track (Broker-track cases still reach Authenticator users through its pins), and the
Authenticator remote is accepted in both its `msazure.visualstudio.com` and `dev.azure.com` forms.

## Terminal states (`disposition.state`)

| State | Required evidence (`--closure`) | Counts as |
|---|---|---|
| `fix` | every claim has an outcome; `evidence_refs`; at least one claim `fix`; `tracking.work_item`; each PR has `url`, `tests_passed`, `flight_on_off_verified`, `safety_sweep_passed` all true | Disposition + PR |
| `no-fix` | every claim has an outcome; `evidence_refs`; `rationale_ref`; at least one claim `no-fix` or `out-of-scope` | Disposition only |
| `duplicate` | every claim has an outcome; `evidence_refs`; at least one claim `duplicate`; duplicate proof (below) | Disposition only |
| `blocked` | `missing_input`, `owner`, `partial_evidence_ref` | Neither; the case **stays open** |

**Duplicate proof**, required whenever the state is `duplicate` **or any claim's outcome is
`duplicate`**: `canonical_icm` that is a `history.candidates[]` entry with `proven_same_root_cause` =
true, and `verified_at_sha`.

Rules the checker enforces:

- **Similarity is not proof.** A duplicate needs the same root cause shown on current code.
- **Blocked is not a resolution.** It is a precise hand-off, never counted as closed.
- **Every sub-claim gets an outcome.** Claim ids are unique strings, and every non-blocked closure has
  at least one claim. Multi-part submissions may mix outcomes (claim outcomes are
  `fix`, `no-fix`, `duplicate`, `out-of-scope`); the case state is the run's overall decision. If any
  claim needs a fix, the case can only end `fix` or `blocked`.
- No-fix and duplicate resolutions are never counted toward PR targets.
- Every closure needs `summary.reported`; non-blocked closures also need `summary.answer`, and every
  `summary.actions[]` entry needs an owner. These feed the case page ([closure-package.md](closure-package.md)).

## Running the gate

```powershell
python scripts/check_case_packet.py <packet.json>            # READY (0) or BLOCKED (2) + asks
python scripts/check_case_packet.py <packet.json> --closure  # COMPLETE (0) or INCOMPLETE (2) + asks
```

Warnings (unknown shipping state, undocumented closure rules, no PoC source, no work item yet) do not
block readiness, but the closure package must surface them as unverified. A malformed packet (wrong JSON
types) returns asks, not a crash.

After a COMPLETE closure check, fill the closure package from [closure-package.md](closure-package.md).
