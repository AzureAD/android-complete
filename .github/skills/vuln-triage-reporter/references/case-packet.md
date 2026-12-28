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
| `case` | `icm_id`, `msrc_case_id`, `msrc_case_guid`, `msrc_submission_id`, `severity`, `filed_tier`, `created`, `due`, `owning_team`, `assignee_id`, `linked_icms`, `parent_msrc_case_id` | `icm_id`, `severity`, `filed_tier`, `created`, `owning_team`; `msrc_case_id` for IcM intake | IcM |
| `submission` | `claims[]` (`id` per researcher sub-claim), `affected_version`, `poc_source_available`, `bundle_ref`, `discussion_entry_id` | `claims`, `affected_version`; for IcM intake, `bundle_ref` plus a passing `materials.json` | MSRC bundle intake ([msrc-bundle-intake.md](msrc-bundle-intake.md)) |
| `product` | `track` (`authenticator` \| `broker`; broker = Broker/Common/MSAL), `components[]`, `entry_point`, `repos[]` (`name`, `branch`, `shipped_version`) | `track`, `components`, `repos` | Submission + code |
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

## Read-only IcM intake

1. Call IcM MCP `get_incident_details_by_id` for the supplied IcM ID. If the read fails or is denied,
   stop with that access blocker; do not create a packet from the title or summary. From a successful
   read, pass a metadata-only JSON object to the builder on stdin. Keep the MCP field names:
   `id`, `severity`, `createdDate`, `owningTeamName`, `owningTeamId`, `assignedTo`, and the
   `customFields` entry with `Name` = `MsrcCaseDetails`. Keep `StringValue` JSON-encoded; within it
   retain only `CaseNumber`, `CaseId`, `SubmissionNumber`, `ResolveBy` and `ParentCaseNumber` if
   present. Do not persist the raw
   tool response, discussion text, aliases, submission, or vulnerability details. An already verified
   discussion entry can be referenced by its opaque ID using `--discussion-entry-id`.
2. The on-call engineer downloads the bundle from the IcM's MSRC tab (Repro & Proof of Concept) to
   `$VULN_TRIAGE_WORKSPACE/msrc/<window>/_intake/<icm-id>/bundle.zip`, where `<window>` is the shift
   containing the IcM creation date, and nowhere else. Browsers save to Downloads by default: save
   straight to this path or move the file at once. The builder records a shift-relative reference only. It does not
   download, open, extract, or execute the bundle.
3. Pipe the metadata-only JSON to `python scripts/build_case_packet.py <icm-id>` (optionally
   `--date YYYY-MM-DD` to pick a different shift or if IcM creation metadata is missing or invalid). The builder writes
   `packets/<icm-id>.json` outside Git and returns the path, readiness result, outstanding asks, and
   on-call handoff owner. `BLOCKED` (exit 2) still leaves a packet; invalid, mismatched, or unreadable
   input is an error (exit 1). The builder does not overwrite an existing packet.
4. Run `python scripts/check_materials.py <packet.json>` **before any investigation**. It opens the
   bundle and compares the submission's leading case fields with `MsrcCaseDetails`. A related case
   mentioned in the report body is not a match. If those fields are missing, the on-call engineer
   must verify the bundle in the MSRC tab before rerunning with `--confirm-case`; that flag cannot
   override conflicting metadata. Each run clears stale output and publishes a fresh
   `_intake/<icm-id>/materials/` only after successful validation and bounded extraction
   (only allowlisted UTF-8 text/source is published; unknown and binary files stay archived).
   It records the checked case identifiers, bundle SHA-256, and hashes of published files in the
   private `_intake/<icm-id>/materials.json` on success. Store the documented ZIP password templates
   from the MSRC tab once in the private
   `$VULN_TRIAGE_WORKSPACE/config/bundle-passwords.json` (a JSON list; `{case}` becomes the MSRC
   case number). Run the script in a terminal to allow one prompt if the templates do not open an
   encrypted entry. Unencrypted entries do not prompt. Never pass the password as an
   argument or type it into a recorded command, and never commit the templates. The check also looks
   recursively for byte-identical copies in download folders (`~/Downloads`, or
   `VULN_TRIAGE_DOWNLOAD_DIRS`) without following links. It blocks while copies remain or a candidate
   cannot be verified. `--remove-strays` deletes only verified matches.

   **Ask for the password once per case.** The materials check shares its extraction limit across the
   outer ZIP and the inner ZIPs it opens, so investigators and reviewers read the validated
   `_intake/<icm-id>/materials/` and normally do not need to
   reopen the bundle. If a later step needs something that stayed inside the ZIP, rerun the materials
   check once with the broader need instead of prompting again ad hoc. Never run, install or sideload
   the PoC or any other executable.

The initial packet is not a complete investigation input. IcM severity is not the filed tier,
MSRC parent case IDs are not linked IcM IDs, and `ResolveBy` is kept as supplied because the
source may not include a time zone. The reported product is not a verified repo route. Add
independently verified submission and other readiness inputs to the existing packet as they become
available. If the bundle arrived later, record its shift-relative path in `submission.bundle_ref`
after confirming the handoff. Then rerun the readiness checker below. For IcM intake packets,
`READY` requires the MSRC case number, a matching bundle reference, and a `MATERIALS_OK`
`materials.json` for the same case identifiers, ZIP bytes, and exact published file manifest.
Changing any of those requires a new materials check.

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
