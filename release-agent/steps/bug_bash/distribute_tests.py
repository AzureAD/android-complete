"""Step: `distribute_tests` - validate manual bug-bash assignments (Phase 3, bug_bash).

ADO release test-point Current Tester is the ownership source of truth, never case AssignedTo.
This step READS those values, checks eligibility, workload balance and owner triage,
and reports only needed corrections. Previewing saves nothing. An authorized execution
retains its reviewed allocation, OOF/OCE selections and verified operation receipts so
continuation can apply only the unchanged approved remainder. Assignments remain live
ADO facts; a saved plan is authorization, not proof that its changes succeeded.

Eligible = roster DL minus always-excluded people, the release owner, the current primary
on-call engineer (OCE), and people the owner explicitly says are OOF for this Bug Bash.
The OCE team comes from readiness.yaml (the same source as the entry gate); the skill
resolves its primary through ICM and supplies the verified UPN. Owner = state.owner_email.
Resolve the OCE before showing availability candidates. OOF comes ONLY from the owner's
answer; repeat the reviewed selection flags on execute, or reuse existing step.data.oof.
Never infer availability from calendars, presence or automatic OOF detection.

The manual set combines the Broker 'Manual Tests (Android Broker)' subtree and the
Authenticator Manual Tests category (the curated query for historical layouts).
Monthly investigations never become manual work, including after resolution.
Auth cases automated by this release are excluded
using ui_test_status's completed result API, NOT raw Phase-2 projections or the shared
cross-platform 'Automated' tag. Passed automated cases need no manual assignment;
applied automated failures and Blocked-tagged cases are separate owner-triage work,
not part of the balanced manual workload. The owner is excluded from manual work,
not triage. Corrections align selected plan testers too, without changing outcomes/tags.

Depends on clone_plans_broker (release plan), clone_plans_auth (release suite), and
ui_test_status (a valid completed fill result for the current release/RC/targets).
Missing/stale dependencies block; there is no fallback to a master plan or an empty
automated-case set.

build() is the engine entry point: Done only when live ADO is valid, otherwise Blocked
or a read-only NeedsSkill request for missing connector evidence.
inspect_distribution() also returns the transient report for the CLI. After reviewing
the exact corrections, use `distribute-tests --apply --review-hash <hash> --approved-by <reviewer>
--release <id>` with the same availability flags. CLI previews never save evidence.
Apply rereads ADO, checks reviewed point Testers, and validates read-back.
Partial failures require inspecting the remaining live corrections, not replay/rollback.
The exact roster DL must be read through the installed WorkIQ structured entity connector.
Pass --roster-file (step-action: --param roster_file=<path>) containing {observations: [...]}
with a fresh release-owner-bound envelope for the exact mail lookup and every actual member
page. Their sources and typed identities are reviewed and revalidated before tester writes.

Step defaults (`step_defaults` / offline scenarios):
  oce            : verified primary on-call UPN to exclude (skill normally uses ICM).
  roster         : team roster [{name, upn}] (offline connector substitute).
  broker_cases   : Broker selection [{id}] (skip ADO case selection).
  auth_cases     : Authenticator selection [{id, tags}] (skip ADO selection).
  auth_automated : automated auth case IDs [..] (offline completed-result substitute).
  auth_failed    : applied failed auth IDs for triage, used with auth_automated.
  point_sets     : [{prefix: 'B' or 'A', plan_id, suite_id,
                   points: [{id, case_id, config_id, tester_id, tester_upn}]}]
                   (skip live plan-tester reads). tester_id is an ADO identity ID.
  fail           : force a Blocked result with this detail.

Case-selection inputs alone do NOT supply current ownership or plan testers: supply
point_sets for fully offline validation. These input keys do not
stub apply writes. Tests must stub the writers explicitly and still confirm OOF via
build(..., oof=[]), inspect_distribution(..., oof=[...]) or the CLI availability flags.
"""
from __future__ import annotations
from dataclasses import dataclass

from orchestrator.step_context import StepContext, thaw

from orchestrator.outcomes import Done, Blocked, NeedsSkill
from orchestrator.evidence import StepData
from orchestrator.step_context import MISSING
from tools import distribution as D, testplans as T
from steps.bug_bash.ui_results import completed_result, is_auth_only, is_sdk_only

from orchestrator.authority import OwnStepData

EVIDENCE = (OwnStepData(),)
ID = "distribute_tests"
KIND = "approval_write"
NAME = 'Distribute bug-bash tests across the team'
REQUIRED_TOOLS = ('az', 'workiq')
REPEATABLE = True
WRITE_PRECONDITION = 'command'
WRITE_COMMAND = "distribute-tests"

def point_work_key(group, point):
    """A shared case's manual and failure points can have different Current Testers."""
    return point["work_key"] if "work_key" in point else f"{group['prefix']}:{point['case_id']}"

def _broker_plan_id(context):
    """The release's cloned Broker plan ID, or None; never fall back to the master."""
    return (context.evidence.step("bug_bash", "clone_plans_broker").data or {}).get("plan_id")

def _fill_input(context):
    """Completed-fill owner API; missing/partial evidence is never an empty automated set."""
    injected = context.input("auth_automated", MISSING)
    if injected is not MISSING:
        ids = sorted({int(i) for i in injected or []})
        return ids, {"offline_automated_ids": ids}
    result = completed_result(context)
    return result["auth"]["automated_case_ids"], {"id": result["id"], "binding": result["binding"]}

def _roster(context, cfg, roster_file=None):
    roster = context.input("roster", MISSING) if not roster_file else MISSING
    observation = None
    if roster is MISSING:
        if roster_file:
            try:
                observation = context.services.assets.json_file(roster_file)
            except (OSError, ValueError) as exc:
                raise ValueError(f"Cannot read roster observation: {exc}") from None
        ok, roster, detail = context.services.identities.resolve_roster(
            cfg["roster_group"], owner=context.release.owner_email, roster_observation=observation)
        if not ok:
            raise ValueError(f"Couldn't resolve roster '{cfg['roster_group']}' ({detail}).")
        source = {"group_mail": cfg["roster_group"], "observations": observation["observations"],
                  "members": roster}
    else:
        source = {"source": "offline-input", "members": roster}
    return D.canonical_roster(roster), source

def _oce(context, data):
    oce = data.get("oce", context.input("oce", None))
    if (not isinstance(oce, str) or oce.strip().count("@") != 1
            or any(c.isspace() for c in oce.strip()) or not all(oce.strip().split("@"))):
        team_id, _ = context.services.assets.oncall_team()
        raise ValueError(f"Resolve the current primary on-call engineer (ICM team {team_id}) and pass "
                         "--oce <verified-upn> before showing availability choices or distributing tests.")
    return oce.strip().casefold()

def _auth_cases(context):
    cases = context.input("auth_cases", MISSING)
    if cases is MISSING:
        if is_sdk_only(context):
            return []
        result = completed_result(context)
        target = result["auth"]["target"]
        ok, cases, detail = context.services.testplans.auth_bugbash_cases(
            **({"target": target} if target.get("layout") else {}))
        if not ok:
            raise ValueError(f"Couldn't read Authenticator bug-bash cases: {detail}")
    return cases

def _triage_availability_reason(
    upn: str,
    *,
    default_owner: str,
    roster_upns: set[str] | None = None,
    always_excluded: set[str] | None = None,
    oce: str | None = None,
    oof: set[str] | None = None,
) -> str | None:
    """Return why an automated test owner cannot triage this Bug Bash, or None if available."""
    norm = D._identity(upn)
    if not norm or norm == default_owner:
        return None
    if always_excluded and norm in always_excluded:
        return "excluded"
    if oce and norm == oce:
        return "OCE"
    if oof and norm in oof:
        return "OOF"
    if roster_upns is not None and norm not in roster_upns:
        return "not on current team roster"
    return None


def _owner_triage(
    context,
    cases,
    cfg,
    *,
    roster_upns: set[str] | None = None,
    always_excluded: set[str] | None = None,
    oce: str | None = None,
    oof: set[str] | None = None,
):
    result = None if context.input("auth_automated", MISSING) is not MISSING else completed_result(context)
    failed = context.input("auth_failed", []) if result is None else result["auth"]["failed_case_ids"]
    ui_step = context.evidence.step("bug_bash", "ui_test_status") if result is not None else None
    ui_data = (ui_step.data or {}) if ui_step else {}
    default_owner = context.release.owner_email.strip().casefold()

    def _assigned_with_availability(mapping, cid):
        raw = (mapping or {}).get(str(cid))
        orig = raw.strip().casefold() if isinstance(raw, str) and raw.strip() else ""
        if not orig:
            return default_owner, None, None
        reason = _triage_availability_reason(
            orig,
            default_owner=default_owner,
            roster_upns=roster_upns,
            always_excluded=always_excluded,
            oce=oce,
            oof=oof,
        )
        if reason:
            return default_owner, orig, reason
        return orig, None, None

    auth_assigned = (ui_data.get("auth") or {}).get("assigned_testers")
    broker_assigned = (ui_data.get("broker") or {}).get("assigned_testers")
    monthly_assigned = ui_data.get("monthly_assigned_testers")

    blocked_tags = {t.casefold() for t in cfg["authenticator"]["triage_tags"]}
    triage = {}
    for case in cases:
        reasons = []
        if (blocked_tags & {t.casefold() for t in case.get("tags", [])}
                and (result is None or not result["auth"]["target"].get("layout")
                     or int(case["id"]) not in result["auth"]["automated_case_ids"])):
            reasons.append("blocked")
        if int(case["id"]) in failed:
            reasons.append("failed_automation")
        if reasons:
            if "failed_automation" in reasons and "blocked" not in reasons:
                assignee, orig, reason = _assigned_with_availability(auth_assigned, case["id"])
            else:
                assignee, orig, reason = default_owner, None, None
            entry = {"assignee": assignee, "reasons": reasons}
            if orig and reason:
                entry["original_assignee"] = orig
                entry["reassigned_reason"] = reason
            triage[f"A:{case['id']}"] = entry
    if result is not None:
        if "monthly" in result:
            for group in _monthly_groups(context, result):
                for point in group["points"]:
                    if point.get("outcome", "").casefold() not in ("passed", "notapplicable"):
                        assignee, orig, reason = _assigned_with_availability(monthly_assigned, point["case_id"])
                        entry = {"assignee": assignee, "reasons": ["monthly_investigation"]}
                        if orig and reason:
                            entry["original_assignee"] = orig
                            entry["reassigned_reason"] = reason
                        triage[f"A:{point['case_id']}"] = entry
        for cid in result["broker"]["failed_case_ids"]:
            assignee, orig, reason = _assigned_with_availability(broker_assigned, cid)
            entry = {"assignee": assignee, "reasons": ["failed_automation"]}
            if orig and reason:
                entry["original_assignee"] = orig
                entry["reassigned_reason"] = reason
            triage[f"B:{cid}"] = entry
    return dict(sorted(triage.items()))

def _monthly_groups(context, completed):
    record = completed["monthly"]["target"]
    if not record["bindings"]:
        return []
    sid = record["suite_id"]
    ok, groups, detail = context.services.testplans.read_point_testers(
        record["plan_id"], sid, sorted({b["case_id"] for b in record["bindings"]}), include_outcomes=True)
    if not ok:
        raise ValueError("Monthly live Testers unavailable: " + detail)
    expected = {str(b["point_id"]): b for b in record["bindings"]}
    seen = set()
    for group in groups:
        if group["suite_id"] != sid or group["plan_id"] != record["plan_id"]:
            raise ValueError("Monthly live point destination changed")
        for p in group["points"]:
            b = expected.get(str(p["id"]))
            if (not b or str(p["id"]) in seen or str(p["case_id"]) != str(b["case_id"])
                    or str(p["config_id"]) != str(b["config_id"])):
                raise ValueError("Monthly live point/case/configuration changed")
            seen.add(str(p["id"]))
    if seen != set(expected):
        raise ValueError("Monthly owned points missing from live target")
    return groups

def _point_sets(context, selected, cfg, broker_manual_ids, triage):
    injected = context.input("point_sets", MISSING)
    if injected is not MISSING:
        return injected
    completed = completed_result(context)
    auth_only = is_auth_only(context)
    sdk_only = is_sdk_only(context)
    bp = None if auth_only else _broker_plan_id(context)
    destinations = []
    if not auth_only:
        ok, root, detail = context.services.testplans.find_suite_id_by_name(bp, cfg["broker"]["suite_name"])
        if not ok or not root:
            raise ValueError(detail or "Broker manual suite not found")
        destinations.append(("B", bp, root))
    auth_target = (completed.get("auth") or {}).get("target")
    if not sdk_only:
        auth_suite = (context.evidence.step("bug_bash", "clone_plans_auth").data or {}).get("suite_id")
        if not auth_suite:
            raise ValueError("Authenticator release suite missing; refresh the owning clone step")
        if auth_target and auth_target.get("layout"):
            destinations.extend([("A", T.AUTH_PLAN, auth_target["manual_suite_id"]),
                                 ("A", T.AUTH_PLAN, auth_target["suite_id"])])
        else:
            destinations.append(("A", T.AUTH_PLAN, auth_suite))
    groups = []
    for prefix, pid, sid in destinations:
        ids = [key[2:] for key in selected if key.startswith(prefix + ":")
               and (prefix != "B" or key[2:] in broker_manual_ids)]
        if prefix == "A" and auth_target.get("layout"):
            ids = [cid for cid in ids if (int(cid) in completed["auth"]["automated_case_ids"])
                  == (sid == auth_target["suite_id"])
                  and int(cid) not in {b["case_id"] for b in auth_target.get("monthly", {}).get("bindings", [])}]
        ok, rows, detail = context.services.testplans.read_point_testers(pid, sid, ids)
        if not ok:
            raise ValueError(detail)
        if prefix == "A":
            if auth_target.get("layout") and any(
                    str(row["suite_id"]) != str(sid) or str(row["plan_id"]) != str(T.AUTH_PLAN)
                    for row in rows):
                raise ValueError("Authenticator categories gained an unexpected nested point target")
            result = completed["auth"]
            expected_auth = {str(p["point_id"]): p for p in result["applied_points"]
                             if p["outcome"] == "Failed"}
            failure_only = {key[2:] for key, value in triage.items()
                            if key.startswith("A:") and value["reasons"] == ["failed_automation"]}
            found = set()
            filtered = []
            for group in rows:
                points = []
                for point in group["points"]:
                    pid = str(point["id"])
                    if point["case_id"] in failure_only and pid not in expected_auth:
                        continue
                    if pid in expected_auth:
                        if (pid in found or str(point["case_id"]) != str(expected_auth[pid]["case_id"])
                                or auth_target.get("layout")
                                and str(point["config_id"]) != str(expected_auth[pid]["config_id"])):
                            raise ValueError("Applied Auth failure point case/configuration identity changed")
                        found.add(pid)
                    points.append(point)
                if points:
                    filtered.append({**group, "points": points})
            if (not auth_target.get("layout") or sid == auth_target["suite_id"]) and found != set(expected_auth):
                raise ValueError("Applied Auth failure points missing from the release suite")
            rows = filtered
        groups.extend({**row, "prefix": prefix} for row in rows)
    result = completed["broker"]
    expected = {str(p["point_id"]): p for p in result["applied_points"] if p["outcome"] == "Failed"}
    by_suite = {}
    for point in expected.values():
        sid = point["suite_id"] if result.get("mapping_version") in (3, 4) else result["target"]["suite_id"]
        by_suite.setdefault(sid, []).append(point)
    found = set()
    for sid, failures in sorted(by_suite.items()):
        ok, rows, detail = context.services.testplans.read_point_testers(
            bp, sid, sorted({p["case_id"] for p in failures}))
        if not ok:
            raise ValueError(detail)
        for group in rows:
            if str(group["plan_id"]) != str(bp) or str(group["suite_id"]) != str(sid):
                raise ValueError("Applied Broker failure point plan/suite identity changed")
            points = []
            for point in group["points"]:
                pid = str(point["id"])
                if pid not in expected:
                    continue
                if (pid in found or str(point["case_id"]) != str(expected[pid]["case_id"])
                        or str(point["config_id"]) != str(expected[pid]["config_id"])
                        or (result.get("mapping_version") in (3, 4)
                            and str(expected[pid]["suite_id"]) != str(sid))):
                    raise ValueError("Applied Broker failure point case/configuration changed")
                found.add(pid)
                points.append(point)
            if points:
                groups.append({**group, "prefix": "B", "workload": "triage", "points": points})
    if found != set(expected):
        raise ValueError("Applied Broker failure points missing from the release suites")
    if "monthly" in completed:
        for group in _monthly_groups(context, completed):
            points = [p for p in group["points"] if f"A:{p['case_id']}" in selected
                      and p.get("outcome", "").casefold() not in ("passed", "notapplicable")]
            if points:
                groups.append({**group, "prefix": "A", "workload": "triage", "points": points})
    return groups

def inspect_distribution(context, *, oof=None, oce=None, roster_file=None):
    """Return an outcome and a transient report; persist only availability/workflow data."""
    data = thaw(context.evidence.step("bug_bash", ID).data or {})
    data.pop("plan", None)
    data.pop("oof_candidates", None)
    if oof is not None:
        data.pop("oof", None)
    if oce is not None:
        data["oce"] = oce.strip()
    report = {}
    try:
        _inspect(context, report, oof, data, roster_file)
        note = (f"Live ADO Current Tester: {report['broker_total']} Broker + {report['auth_total']} Auth manual cases, "
                f"{len(report['eligible'])} eligible testers; {len(report['owner_triage'])} owner-triage cases.")
        outcome = (Done(note + " Assignments and plan testers are valid.") if report["valid"] else
                   Blocked(note + f" {len(report['case_changes'])} case and {len(report['point_changes'])} "
                           "point-tester corrections need review. Run distribute-tests --json; "
                           "apply only the reviewed corrections with --apply --review-hash <hash> "
                           "--approved-by <reviewer>, repeating the preview's availability flags."))
    except D.ConnectorObservationRequired as exc:
        report.update(error=str(exc), connector_reads=exc.requests,
                      followup="Supply --roster-file <path> (step-action: --param roster_file=<path>) "
                               "and repeat the availability flags; do not record completion.")
        outcome = NeedsSkill(
            tool=exc.tool,
            payload={**exc.arguments, "_connector_reads": exc.requests,
                     "_followup": report["followup"]},
            summary="Gather the exact complete roster through the installed M365 connector",
            note=str(exc))
    except ValueError as exc:
        outcome = Blocked(f"distribute_tests: {exc}")
        report["error"] = outcome.reason
    outcome.updates = (StepData(data),)
    return outcome, report

def _inspect(context, report, oof, data, roster_file=None):
    fail = context.input("fail", MISSING)
    if fail is not MISSING:
        raise ValueError(str(fail))
    cfg = context.services.assets.distribution_config()
    owner = context.release.owner_email
    if not owner:
        raise ValueError("release owner missing; resolve the owner before showing availability choices.")
    oce = _oce(context, data)
    roster, roster_source = _roster(context, cfg, roster_file)
    candidates = set(D.eligible_testers(
        [m["upn"] for m in roster], cfg.get("always_excluded", []), owner=owner, oce=oce))
    report["candidates"] = [m for m in roster if m["upn"] in candidates]
    if not candidates:
        raise ValueError("no eligible testers after owner, on-call and configured exclusions.")
    if oof is not None:
        data["oof"] = D.confirm_oof(oof, roster, owner, context.release.release_id,
                                  now=context.clock.utc(), ccd=context.release.ccd)
    confirmation = data.get("oof")
    excluded = D.validate_oof(confirmation, roster, owner, context.release.release_id,
                              ccd=context.release.ccd)
    eligible = D.eligible_testers(
        [m["upn"] for m in roster], cfg.get("always_excluded", []), owner=owner, oce=oce, oof=excluded)
    if not eligible:
        raise ValueError("no eligible testers after owner-confirmed OOF exclusions.")
    automated, fill = _fill_input(context)
    auth_only = is_auth_only(context)
    sdk_only = is_sdk_only(context)
    destination_names = D.release_target_names(
        {} if auth_only else context.evidence.step("bug_bash", "clone_plans_broker").data,
        {} if sdk_only else context.evidence.step("bug_bash", "clone_plans_auth").data)
    if context.input("auth_automated", MISSING) is MISSING:
        context.services.testplans.validate_release_targets(
            context.release.release_id, context.release.ccd, fill["binding"],
            expected_names=destination_names)
    bcases = context.input("broker_cases", MISSING)
    if bcases is MISSING:
        if auth_only:
            bcases = []
        else:
            bp = _broker_plan_id(context)
            if not bp:
                raise ValueError("the Broker test plan hasn't been cloned yet (clone_plans_broker).")
            ok, sid, detail = context.services.testplans.find_suite_id_by_name(bp, cfg["broker"]["suite_name"])
            if not ok or not sid:
                raise ValueError(detail or "Broker manual suite not found")
            ok, bcases, detail = context.services.testplans.broker_manual_cases(bp, sid)
            if not ok:
                raise ValueError(f"couldn't read Broker manual tests: {detail}")
    acases = _auth_cases(context)
    roster_upns = {D._identity(m["upn"]) for m in roster if m.get("upn")}
    roster_names = {D._identity(m["upn"]): m.get("name") or m["upn"] for m in roster if m.get("upn")}
    always_excluded_set = {D._identity(x) for x in (cfg.get("always_excluded") or []) if x}
    oce_norm = D._identity(oce) if oce else None
    oof_set = {D._identity(x) for x in (excluded or []) if x}
    triage = _owner_triage(
        context,
        acases,
        cfg,
        roster_upns=roster_upns,
        always_excluded=always_excluded_set,
        oce=oce_norm,
        oof=oof_set,
    )
    triage_reassignments = {}
    blocked_triage_ids = []
    for key, row in triage.items():
        parts = key.split(":")
        cid = parts[1] if len(parts) > 1 else key
        reasons = row.get("reasons") or []
        if "blocked" in reasons and "failed_automation" not in reasons:
            blocked_triage_ids.append(cid)
        orig = row.get("original_assignee")
        reason = row.get("reassigned_reason")
        if orig and reason:
            orig_label = roster_names.get(orig) or orig.split("@", 1)[0]
            triage_reassignments[cid] = {
                "case_key": key,
                "original_upn": orig,
                "original_name": orig_label,
                "assigned_upn": row["assignee"],
                "reason": reason,
            }
    blocked_triage_ids = sorted(set(blocked_triage_ids))
    if triage_reassignments:
        data["triage_reassignments"] = triage_reassignments
    else:
        data.pop("triage_reassignments", None)
    if blocked_triage_ids:
        data["blocked_triage_ids"] = blocked_triage_ids
    else:
        data.pop("blocked_triage_ids", None)
    monthly = ((fill.get("binding") or {}).get("auth") or {}).get("monthly") or {}
    monthly_ids = {b["case_id"] for b in monthly.get("bindings", [])}
    manual_auth = [c for c in acases if int(c["id"]) not in set(automated) | monthly_ids
                   and f"A:{c['id']}" not in triage]
    manual_broker = list(bcases)
    keys = sorted([f"B:{c['id']}" for c in manual_broker] + [f"A:{c['id']}" for c in manual_auth])
    if len(keys) != len(set(keys)):
        raise ValueError("Duplicate cases in ADO selection; resolve before distributing.")
    selected = sorted(set(keys) | set(triage))
    groups = sorted(
        [{**g, "points": sorted(g["points"], key=lambda p: str(p["id"]))}
         for g in _point_sets(context, selected, cfg, {str(c["id"]) for c in bcases}, triage)],
        key=lambda g: (g["prefix"], str(g["plan_id"]), str(g["suite_id"])))
    collisions = set(keys) & set(triage)
    if collisions:
        for group in groups:
            if group.get("workload") == "triage":
                for point in group["points"]:
                    key = f"{group['prefix']}:{point['case_id']}"
                    if key in collisions:
                        point["work_key"] = key + ":triage"
        triage = {key + ":triage" if key in collisions else key: value
                  for key, value in triage.items()}
        selected = sorted(set(keys) | set(triage))
    observed, seen, identities = {key: [] for key in selected}, set(), {}
    for group in groups:
        if group.get("prefix") not in ("B", "A"):
            raise ValueError("Unexpected product in release point data.")
        for point in group["points"]:
            key = point_work_key(group, point)
            if key not in observed:
                raise ValueError("Unexpected case in live point-tester data.")
            point_key = (str(group["plan_id"]), str(group["suite_id"]), str(point["id"]))
            if point_key in seen:
                raise ValueError("Duplicate release test point.")
            seen.add(point_key)
            upn = D._identity(point.get("tester_upn")) or None
            if bool(upn) != bool(point.get("tester_id")):
                raise ValueError(f"Unresolved release-point Current Tester for {key}.")
            if upn:
                if upn in identities and identities[upn] != point["tester_id"]:
                    raise ValueError(f"Conflicting ADO identities for {upn}")
                identities[upn] = point["tester_id"]
            observed[key].append((upn, point.get("tester_id")))
    if any(not rows for rows in observed.values()):
        raise ValueError("Selected cases are missing from the release plans; refresh the owning clone step.")
    current = {}
    for key, rows in observed.items():
        unique = set(rows)
        upn, identity = next(iter(unique)) if len(unique) == 1 else (None, None)
        current[key] = {"assignee": upn, "identity_id": identity}
    result = D.distribute([{"id": key, "assignee": current[key]["assignee"]} for key in keys], eligible)
    targets = {**result["assignments"], **{key: row["assignee"] for key, row in triage.items()}}
    case_changes = [{"case": key, "from": current[key]["assignee"], "to": target,
                     "reason": (
                         f"{', '.join(triage[key]['reasons'])} ({triage[key]['original_assignee']} "
                         f"{triage[key]['reassigned_reason']} -> release owner)"
                         if key in triage and triage[key].get("original_assignee")
                         else (", ".join(triage[key]["reasons"]) if key in triage else "eligibility/workload balance")
                     )}
                    for key, target in targets.items()
                    if D._identity(current[key]["assignee"]) != D._identity(target)]
    point_changes = []
    for group in groups:
        for point in group["points"]:
            key = point_work_key(group, point)
            if D._identity(point.get("tester_upn")) != D._identity(targets[key]):
                point_changes.append({"case": key, "plan_id": group["plan_id"], "suite_id": group["suite_id"],
                                      "point_id": point["id"], "from": point["tester_id"], "to": targets[key]})
    report.update(
        eligible=eligible, owner_excluded=owner, oce_excluded=oce,
        assignment_field="Current Tester",
        oof_excluded=[m for m in roster if m["upn"] in excluded],
        broker_total=len(manual_broker), auth_total=len(manual_auth),
        auth_excluded_automated=sum(int(c["id"]) in automated for c in acases),
        owner_triage=triage,
        triage_reassignments=triage_reassignments,
        blocked_triage_ids=blocked_triage_ids,
        current_counts={upn: sum(D._identity(current[key]["assignee"]) == upn for key in keys) for upn in eligible},
        proposed_counts=result["counts"], case_changes=case_changes, point_changes=point_changes,
        valid=not case_changes and not point_changes,
        _current=current, _targets=targets, _point_sets=groups)
    # Semantic availability, not the observation clock, belongs in the write review.
    inputs = D.review_inputs(roster, cfg.get("always_excluded"), owner, oce, confirmation)
    inputs["roster_source"] = roster_source
    inputs["oof"].pop("confirmed_at", None)
    report["_review"] = {
        "destination_names": destination_names,
        "inputs": inputs, "configuration": cfg, "ccd": context.release.ccd,
        "provider": {"org": D.ORG, "project": D.PROJECT},
        "broker_plan": _broker_plan_id(context), "auth_plan": T.AUTH_PLAN,
        "auth_suite": context.evidence.step("bug_bash", "clone_plans_auth").data.get("suite_id"),
        "fill": fill, "current": {
            key: {"assignee": D._identity(row["assignee"]), "identity_id": row["identity_id"]}
            for key, row in current.items()},
        "targets": targets, "points": groups,
        "triage_reassignments": triage_reassignments,
        "blocked_triage_ids": blocked_triage_ids,
    }

@dataclass(frozen=True)
class BuildParameters:
    oof: tuple[str, ...] | None = None
    oce: str | None = None
    roster_file: str | None = None

PARAMETERS = {"build": BuildParameters}

def build(context: StepContext[BuildParameters]):
    oof = list(context.parameters.oof) if context.parameters.oof is not None else None
    oce = context.parameters.oce
    return inspect_distribution(context, oof=oof, oce=oce, roster_file=context.parameters.roster_file)[0]

KNOWLEDGE = {'summary': 'Validate live Current Tester distribution and apply only reviewed point '
            'corrections.',
 'what': "Combines the two manual test sets — Broker ('Manual Tests (Android Broker)' subtree) "
         '+ Authenticator (actual Manual Tests category points for new layouts; the curated '
         'ReleaseBugBash query for historical layouts) — and checks that live ADO assignments '
         'are eligible and evenly balanced, with matching plan testers. Proposes corrections '
         'only for mismatches, preserving current assignments where possible. It never '
         'silently redistributes or replays a saved assignment map. The Authenticator set '
         "EXCLUDES cases already automated by this release's auth ECS UI-test run — read from "
         "ui_test_status's completed result through its public accessor, NOT from the "
         "cross-platform 'Automated' tag. Cases with a configured triage tag (Blocked) remain "
         'explicit owner-triage work, not silently discarded or treated as runnable. Applied '
         'automated failures stay in triage assigned to their test owner from ui_test_status '
         'when that owner is on the current team roster and available; if the automated test '
         'owner is unavailable (not on the current team roster, OOF, primary OCE, or excluded), '
         'the failure is reassigned to the release owner with the original owner struck through '
         'for visibility. The remaining manual cases are '
         'evenly distributed; triage is not counted in the manual workload. Eligible = the '
         "roster DL 'androididentity@microsoft.com' MINUS the always-excluded people (jialh, "
         'moghosh, veenasoman), the release owner, the current on-call engineer (OCE), and '
         'anybody the owner says is OOF for this Bug Bash. Ownership and corrections use this '
         "release's plan/suite test-point Current Tester. Shared test-case Assigned To "
         '(System.AssignedTo), other copies and historical releases are not changed. Manual '
         'Broker points and failed investigation points remain independent even when they '
         'reference the same shared case. Monthly investigations are never balanced as manual '
         'work, including after their points are resolved.\n',
 'who': 'Release Owner reviews the MCP-discovered team participant checklist (with live '
        'IcM on-call exclusion and Outlook Calendar OOF suggestions), previews the proposed '
        'workload table, and clicks **Approve List & Distribute Tests** in Release Console.\n',
 'how': '1. Review the **Team Participants & Availability** checklist discovered automatically '
        'via WorkIQ MCP (`androididentity@microsoft.com`), IcM MCP (primary OCE excluded), and '
        'Outlook Calendar OOF hints — check/uncheck anyone to confirm the final participant list.\n'
        '2. Click **📋 Preview Assignment Plan** to inspect the exact per-engineer Broker & '
        'Authenticator manual test counts and ADO point updates.\n'
        '3. Click **🚀 Approve List & Distribute Tests** to apply only the reviewed Current Tester '
        'updates in Azure DevOps.\n',
 'links': [{'name': 'Broker test-plans doc',
            'url': 'https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android/android-auth-libraries/releases/internal-release-checklist/test-plans'},
           {'name': 'How to make a test suite for bug bash (IDWiki 33580)',
            'url': 'https://identitydivision.visualstudio.com/IdentityWiki/_wiki/wikis/IdentityWiki.wiki/33580/How-to-make-test-suite-for-bug-bash-'}],
 'faqs': [{'q': 'What happens when someone changes assignments directly in ADO?',
           'a': 'ADO is authoritative. Validate current release-point Testers against '
                'eligibility, balance and triage. Valid manual changes remain untouched. '
                'Mismatches need exact approval, never an internal assignment replay. Keep the '
                'authorization digest, not an assignment map.'},
          {'q': "How is 'even' decided when counts don't divide evenly?",
           'a': 'target = total ÷ eligible; the remainder people (those with the most default '
                'tests) get one extra, so heavy-default folks keep their preference.'},
          {'q': 'Does applying it change the master plan?',
           'a': 'No. Corrections change only Current Tester on the reviewed release '
                'plan/suite/test points, not shared test-case Assigned To (System.AssignedTo), '
                'other copies, outcomes or historical assignments.'},
          {'q': 'What if one Broker case is both manual work and an automated failure?',
           'a': 'The workload scopes remain independent. Keep its manual points in '
                'eligible-tester balancing and only its acknowledged failure points in owner '
                'triage. A triage correction must not change Current Tester on the manual copy '
                'or an untracked configuration.'},
          {'q': 'Who is excluded?',
           'a': 'Always: jialh (Jia Le He), moghosh (Moumita Ghosh), veenasoman (Veena Soman). '
                'The release owner and resolved primary OCE are also removed before showing '
                'availability choices. Missing OCE means no candidate list until the orchestrator '
                'resolves it. Owner-confirmed OOF removes additional eligible people per '
                'release; Shahzaib is not a permanent exclusion. Nobody is OOF must be '
                'explicitly confirmed too.'},
          {'q': 'How do we know which Authenticator cases are automated vs manual?',
           'a': "From ui_test_status's completed result API: its recorded automated case IDs "
                'are excluded, without reading raw Phase-2 evidence, reprojecting or '
                'refetching. Missing/partial/stale receipts block, never yield an empty set. '
                'Preview/apply recheck the receipt ID plus release/RC, ECS/Local builds, Auth '
                'APK/test builds and both plan/suite identities. A new fill invalidates the '
                'preview even with identical source IDs. Refresh the owning clone/verification '
                'steps and rerun ui_test_status when needed; historical state is not '
                'migrated.'}]}
