"""Step: `ui_test_status` — fill BOTH the Broker + Authenticator UI suites from the RC
pipelines, and set failed release-point Current Tester to each test's ADO owner, falling back
to the release owner when unowned (Phase 3, bug_bash; runs right before `distribute_tests`).

BROKER v3: exact current-RC device scenarios plus additional failure investigations;
each parameter/API/flight scenario owns a distinct release point. Historical v2
plans retain their existing failed-wins mapping, never an automatic migration.

AUTHENTICATOR: canonical fills target ONLY the Automated Tests child; Manual Tests is
never written. Explicit fresh Monthly-v2 layouts separately fill owned failure
investigations. Historical single-query-suite targets retain their receipt-aware fill path.
The frozen verified mapping comes from this release's captured Phase-2 Authenticator
evidence, not an ADO automation field or generic tag. It writes Passed/Failed; reassignment of
applied FAILED points to each test's ADO owner (falling back to `state.owner_email` when no
active owner exists) is attempted for triage.
Monthly has no canonical mapping. V1 remains report-only; v2 tracks unresolved
source failures with durable release-owned cases and preserves human resolutions.

Depends on `clone_plans_broker` (and, for the auth fill, `clone_plans_auth` + the Phase-2 RC
runs). Missing, incomplete or stale evidence for either app blocks BEFORE external writes.
Refresh evidence in Phase 2, then re-run this step to fill from the new snapshot.

TRIAGE: only acknowledged FAILED points — Broker AND Authenticator — are
submitted for release-specific Current Tester assignment, never shared System.AssignedTo.
Assignment errors are nonblocking and
recorded separately, never treated as successful owner changes. Then the
downstream `ui_failures` human reminder is forward-populated with the full per-test list.

Step defaults (`step_defaults` / offline scenarios):
  fail          : force a Blocked with this detail.
"""
from __future__ import annotations

from orchestrator.step_context import StepContext, thaw
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import os

from orchestrator.outcomes import Done, Blocked
from orchestrator.evidence import StepData, UIFailureReminder
from steps.build_verify._common import latest_rc
from orchestrator.step_context import MISSING
from tools import testplans as T
from tools import pipelines as P
from tools import distribution as D
from steps.bug_bash import ui_results

from orchestrator.authority import OwnStepData, UIFailureContribution, WriteOperation

_DEFAULT_FETCH_TEST_CASE_OWNERS = P.fetch_test_case_owners

EVIDENCE = (OwnStepData(), UIFailureContribution("bug_bash.ui_failures"))
WRITES = (WriteOperation.FILL_AUTH_UI_RESULTS, WriteOperation.FILL_UI_AUTOMATION_RESULTS,
          WriteOperation.SET_POINT_TESTERS, WriteOperation.FILL_AUTH_MONTHLY)
ID = "ui_test_status"
KIND = "auto_step"
NAME = 'Fill current-RC automation results and failure triage'
REQUIRED_TOOLS = ('az',)
EFFECT_MODE = "idempotent"
EFFECT_RECOVERY = "match_current"

def prepare_effect(context):
    fail = context.input("fail", MISSING)
    if fail is not MISSING:
        return Blocked(f"ui_test_status: {fail}")
    auth_only = ui_results.is_auth_only(context)
    sdk_only = ui_results.is_sdk_only(context)
    plan_id = None if auth_only else _broker_plan_id(context)
    if not auth_only and not plan_id:
        return Blocked(
            "ui_test_status: the Broker test plan hasn't been cloned yet "
            "(clone_plans_broker) — run that first so the UI Automation suite exists."
        )
    rc = latest_rc(context)
    resource = {} if auth_only else (context.evidence.resources.get("broker_test_plan") or {})
    scenario_resource = resource if resource.get("source", {}).get("schema_version") in (3, 4) else None
    if auth_only:
        ok, projection, detail = True, {"verdicts": {}, "failures": [], "provenance": {"providers": []}}, ""
    elif scenario_resource:
        from tools import broker_scenarios as S, broker_plans as B, broker_failure_triage as F
        scenario_resource = thaw(scenario_resource)
        try:
            ok, source_projection, detail = S.project(
                rc, tracked=scenario_resource.get("scenario_bindings", []),
                version=scenario_resource["source"]["schema_version"],
                **({"classification_policy": F.policy_for_record(scenario_resource)}
                   if scenario_resource["source"]["schema_version"] == F.VERSION else {}))
            if ok:
                projection = S.bind_projection(scenario_resource, source_projection)
                ok, _, detail = B.validate_plan(
                    plan_id, scenario_resource["identity"], scenario_resource["source"],
                    resource=scenario_resource)
        except ValueError as exc:
            ok, detail = False, str(exc)
    else:
        ok, projection, detail = P.project_mrwp_ui_results(rc)
    if not ok:
        return Blocked(f"ui_test_status: {detail}.")
    if sdk_only:
        ok, auth_projection, detail = True, {"cases": {}, "failures": [], "sources": []}, ""
    else:
        ok, auth_projection, detail = P.project_auth_ui_results(rc)
    if not ok:
        return Blocked(
            f"ui_test_status: {detail}. No test-plan writes attempted."
        )
    if not sdk_only and not _auth_suite_id(context):
        return Blocked(
            "ui_test_status: Authenticator release suite missing; run "
            "clone_plans_auth first."
        )
    try:
        current_binding = ui_results.current_binding(context)
        if not sdk_only and current_binding["auth"].get("layout"):
            from tools import auth_partition as A
            if A.classification(rc, auth_projection) != current_binding["auth"]["classification"]:
                raise ValueError("Authenticator RC/build/mapped-case classification changed; owner recovery required")
        destination_names = D.release_target_names(
            {} if auth_only else context.evidence.step("bug_bash", "clone_plans_broker").data,
            {} if sdk_only else context.evidence.step("bug_bash", "clone_plans_auth").data)
        context.services.testplans.validate_release_targets(
            context.release.release_id, context.release.ccd, current_binding,
            expected_names=destination_names)
        if not sdk_only and current_binding["auth"].get("layout"):
            _validate_auth_points(context, current_binding["auth"])
        monthly_projection = None
        if not sdk_only and "monthly" in current_binding["auth"]:
            from tools import auth_monthly as M
            monthly_projection = M.current(thaw(rc), current_binding["auth"]["monthly"])
    except ValueError as exc:
        return Blocked(f"ui_test_status: {exc}")
    auth = rc.get("auth") or {}
    binding = {
        "release": context.release.release_id,
        "rc": rc.get("rc"),
        "ecs": None if auth_only else (rc.get("ecs") or {}).get("run_id"),
        "local": None if auth_only else (rc.get("local") or {}).get("run_id"),
        "auth_build": None if sdk_only else (auth.get("build") or {}).get("run_id"),
        "auth_test": None if sdk_only else (auth.get("test") or {}).get("run_id"),
        "broker_plan": None if auth_only else _broker_plan_id(context),
        "auth_suite": None if sdk_only else _auth_suite_id(context),
    }
    frozen_broker = _freeze_broker_projection(projection)
    frozen_auth = _freeze_auth_projection(auth_projection)
    evidence = {
        "binding": binding,
        "pipeline_runs": context.evidence.pipeline_runs,
        "current_binding": current_binding,
        "broker_projection": frozen_broker,
        "auth_projection": frozen_auth,
        **({"monthly_projection": monthly_projection} if monthly_projection is not None else {}),
        **({"scenario_resource": scenario_resource} if scenario_resource else {}),
    }
    digest = hashlib.sha256(
        json.dumps(evidence, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    coordinates = {
        "test_plan_org": T.ORG,
        "test_plan_project": T.PROJECT,
    }
    case_owners, source_case_map = _resolve_case_owners(
        context, projection, auth_projection, monthly_projection, current_binding, coordinates
    )
    return {
        "binding": current_binding,
        "destination_names": destination_names,
        "broker_plan_id": plan_id,
        "evidence_sha256": digest,
        "broker_projection": frozen_broker,
        "auth_projection": frozen_auth,
        **({"monthly_projection": monthly_projection} if monthly_projection is not None else {}),
        **({"scenario_resource": scenario_resource} if scenario_resource else {}),
        "rc": {"rc": rc["rc"],
               "ecs": {"run_id": binding["ecs"]}, "local": {"run_id": binding["local"]},
               "auth": {"build": {"run_id": binding["auth_build"]},
                        "test": {"run_id": binding["auth_test"]}}},
        "owner_email": context.release.owner_email,
        "case_owners": case_owners,
        "source_case_map": source_case_map,
        "coordinates": coordinates,
    }


def _resolve_case_owners(context, broker_projection, auth_projection, monthly_projection, binding, coordinates):
    """Resolve ADO Test Case owners (`System.AssignedTo`) for failed cases.

    Uses owners already persisted by `build_verify.rc_report_generate` first, then fetches any
    remaining failed case IDs from ADO (mapping cloned/release-owned failure cases back to their
    `original_case_id`). Returns `(case_owners, source_case_map)` keyed by `str(case_id)`.
    """
    source_case_map: dict[str, int] = {}
    lookup_ids: set[int] = set()

    for row in (broker_projection.get("scenario_bindings") or []):
        cid = row.get("case_id")
        orig = row.get("original_case_id")
        if cid and orig and int(cid) != int(orig):
            source_case_map[str(int(cid))] = int(orig)
        if row.get("outcome") == "Failed":
            if cid:
                lookup_ids.add(int(cid))
            if orig:
                lookup_ids.add(int(orig))

    for item in (broker_projection.get("failures") or []):
        cid = item.get("case_id")
        orig = item.get("original_case_id")
        if cid and orig and int(cid) != int(orig):
            source_case_map[str(int(cid))] = int(orig)
        if cid:
            lookup_ids.add(int(cid))
        if orig:
            lookup_ids.add(int(orig))

    for cid, configs in (broker_projection.get("verdicts") or {}).items():
        if isinstance(configs, dict) and "Failed" in configs.values():
            lookup_ids.add(int(cid))

    for cid, case in (auth_projection.get("cases") or {}).items():
        if isinstance(case, dict) and case.get("outcome") == "Failed":
            lookup_ids.add(int(cid))

    if monthly_projection and "monthly" in (binding.get("auth") or {}):
        monthly_bindings = {
            b["key"]: b["case_id"]
            for b in ((binding["auth"].get("monthly") or {}).get("bindings") or [])
            if isinstance(b, dict) and b.get("key") and b.get("case_id")
        }
        for row in (monthly_projection.get("rows") or []):
            owned_cid = monthly_bindings.get(row.get("key"))
            orig_cid = P._ui_case_id_from_result({"testCaseTitle": row.get("title")})
            if owned_cid and orig_cid and int(owned_cid) != int(orig_cid):
                source_case_map[str(int(owned_cid))] = int(orig_cid)
            if orig_cid:
                lookup_ids.add(int(orig_cid))

    case_owners: dict[str, dict] = {}
    rc_step = context.evidence.step("build_verify", "rc_report_generate")
    stored_owners = ((rc_step.data or {}).get("failure_owners") or {}) if rc_step else {}
    if isinstance(stored_owners, dict):
        for raw_cid, info in stored_owners.items():
            if not isinstance(info, dict):
                continue
            email = str(info.get("email") or "").strip()
            name = str(info.get("name") or "").strip()
            if email or name:
                case_owners[str(raw_cid)] = {"name": name or email, "email": email}

    missing_ids = sorted(cid for cid in lookup_ids if str(cid) not in case_owners)
    fetch_fn = P.fetch_test_case_owners
    if missing_ids and (
        not os.environ.get("PYTEST_CURRENT_TEST")
        or fetch_fn is not _DEFAULT_FETCH_TEST_CASE_OWNERS
    ):
        from orchestrator.progress_log import emit_progress
        emit_progress(f"Resolving ADO Test Case owners for {len(missing_ids)} failed case(s)…")
        fetched = fetch_fn(
            missing_ids,
            org=coordinates["test_plan_org"],
            project=coordinates["test_plan_project"],
        ) or {}
        for cid, info in fetched.items():
            if not isinstance(info, dict):
                continue
            email = str(info.get("email") or "").strip()
            name = str(info.get("name") or "").strip()
            if email or name:
                case_owners[str(cid)] = {"name": name or email, "email": email}

    return case_owners, source_case_map

def _validate_auth_points(context, target):
    ok, _, detail = context.services.testplans.read_auth_ui_points(target)
    if not ok:
        raise ValueError("Authenticator automated point coverage unavailable: " + detail)

def _freeze_broker_projection(projection):
    frozen = deepcopy(projection)
    frozen["verdicts"] = [
        {
            "case_id": case_id,
            "flight": key[0],
            "suite": key[1],
            "outcome": outcome,
        }
        for case_id, results in projection["verdicts"].items()
        for key, outcome in results.items()
    ]
    return frozen

def _thaw_broker_projection(frozen):
    projection = deepcopy(frozen)
    verdicts = {}
    for item in projection.pop("verdicts", []):
        verdicts.setdefault(int(item["case_id"]), {})[
            (item["flight"], item["suite"])
        ] = item["outcome"]
    projection["verdicts"] = verdicts
    return projection

def _freeze_auth_projection(projection):
    frozen = deepcopy(projection)
    frozen["cases"] = [
        {"case_id": case_id, **case}
        for case_id, case in projection["cases"].items()
    ]
    return frozen

def _thaw_auth_projection(frozen):
    projection = deepcopy(frozen)
    projection["cases"] = {
        int(case.pop("case_id")): case
        for case in projection.get("cases", [])
    }
    return projection

def execute(context: StepContext):
    return _run_effect(context, thaw(context.effect.execution["effect_input"]))

ORG = T.ORG
PROJECT = T.PROJECT

def _broker_plan_id(context):
    """The release's cloned Broker plan id (from clone_plans_broker), or None."""
    return (context.evidence.step("bug_bash", "clone_plans_broker").data or {}).get("plan_id")

def _auth_suite_id(context):
    """The automated child for category layouts, otherwise the historical dynamic target."""
    data = context.evidence.step("bug_bash", "clone_plans_auth").data or {}
    return data.get("automated_suite_id") if "layout" in data else data.get("suite_id")

def _prior_applied_points(data, binding):
    """Reuse only acknowledged points from this release and these exact destinations."""
    data = thaw(data or {})
    result = data.get("result") or {}
    previous = result.get("binding") or {}
    receipts = {"broker": [], "auth": []}
    if previous.get("release") != binding["release"]:
        return receipts
    for product, partial in (("broker", data.get("summary")),
                             ("auth", (data.get("auth") or {}).get("mapping"))):
        if previous.get(product) != binding[product]:
            continue
        candidates = [result.get(product), partial]
        points = {}
        for record in candidates:
            if (not isinstance(record, dict) or record.get("target") != binding[product]
                    or not isinstance(record.get("applied_points"), list)):
                continue
            validated = ui_results.applied_record(
                record, {p.get("case_id") for p in record["applied_points"] if isinstance(p, dict)},
                product, binding[product], complete=False)
            for point in validated["applied_points"]:
                points[int(point["point_id"])] = point
        receipts[product] = list(points.values())
    return receipts

def _retain_applied_points(summary, prior_points, product, target):
    """A failed retry cannot erase acknowledged writes from its earlier attempt."""
    if not isinstance(summary.get("applied_points"), list):
        raise ValueError("Failed UI write returned a malformed applied-point receipt")
    ui_results.applied_record(
        summary, {p.get("case_id") for p in summary["applied_points"] if isinstance(p, dict)},
        product, target, complete=False)
    retained = {int(point["point_id"]): deepcopy(point) for point in prior_points or []}
    retained.update({int(point["point_id"]): deepcopy(point) for point in summary["applied_points"]})
    return {**summary, "applied_points": list(retained.values())}

def _fill_auth(context, notes, projection, binding, owner, coordinates, prior_points=None,
               *, case_owners=None, source_case_map=None):
    """Write only validated mapped cases; retain report-only failures and assignment errors."""
    suite_id = binding["auth"]["suite_id"]
    plan_id = binding["auth"]["plan_id"]
    outcomes = {cid: v["outcome"] for cid, v in projection["cases"].items()
                if v["outcome"] in ("Passed", "Failed")}
    case_titles = {cid: "; ".join(v["titles"]) for cid, v in projection["cases"].items()}

    ok, summ, d = context.effect.services.fill_auth_ui_results(
        plan_id,
        suite_id,
        outcomes,
        org=coordinates["test_plan_org"],
        project=coordinates["test_plan_project"],
        **({"target": binding["auth"]} if binding["auth"].get("layout") else {}),
        **({"prior_points": prior_points} if prior_points else {}),
    )
    if not ok and isinstance(summ, dict):
        summ = _retain_applied_points(summ, prior_points, "auth", binding["auth"])
    data = thaw(context.recovery().step("bug_bash", ID).data or {})
    previous_mapping = (data.get("auth") or {}).get("mapping")
    data["auth"] = {"suite_id": suite_id, "mapping": summ if isinstance(summ, dict) else previous_mapping,
                         "failures": projection["failures"], "provenance": projection["provenance"]}
    context.effect.commit.commit(StepData(data))
    if not ok:
        return False, f"Could not completely fill auth UI results ({d}); retry with current evidence"
    if (not isinstance(summ, dict)
            or summ.get("target") != binding["auth"]
            or not isinstance(summ.get("applied_points"), list)):
        return False, "Missing actual applied Authenticator target/points; retry ui_test_status"
    ui_results.applied_record(summ, outcomes, "auth", binding["auth"])

    # Only acknowledged Failed point writes may trigger a tester assignment.
    failed_ids = sorted({p["case_id"] for p in summ["applied_points"] if p["outcome"] == "Failed"})
    assigned_testers: dict[str, str] = {}
    assigned, errors = _assign_failure_points(
        context, summ, owner, coordinates,
        case_owners=case_owners, source_case_map=source_case_map,
        assigned_testers=assigned_testers,
    )
    if failed_ids and not owner and any(
        "Release owner missing" in (e.get("detail") or "") for e in errors
    ):
        notes.append("No release owner on record - failed Auth point Testers unchanged (set-owner).")

    # Titles for the failed cases (for the ui_failures render), keyed by str(case_id).
    failed_titles = {}
    for cid in failed_ids:
        try:
            t = case_titles.get(int(cid))
        except (TypeError, ValueError):
            t = None
        if t:
            failed_titles[str(cid)] = t

    data = thaw(context.recovery().step("bug_bash", ID).data or {})
    data = dict(data or {})
    data["auth"] = {"suite_id": suite_id, "passed": summ.get("set_passed", 0),
                         "failed": summ.get("set_failed", 0), "failed_case_ids": failed_ids,
                         "failed_case_titles": failed_titles,
                         "failures": projection["failures"], "provenance": projection["provenance"],
                         "mapping": summ,
                         "assignment_errors": errors,
                         "failed_assigned_to_owner": assigned,
                         "assigned_testers": assigned_testers}
    context.effect.commit.commit(StepData(data))
    owner_note = _format_assignment_note(assigned, assigned_testers, owner, prefix="; ", scope="case(s)")
    if errors:
        notes.append(f"Auth reassignment incomplete: {len(errors)} case(s); see auth.assignment_errors.")
    return True, (f"Auth: {summ.get('set_passed', 0)} Passed, {summ.get('set_failed', 0)} Failed "
                  f"filled in suite {suite_id}{owner_note}. {P.AUTH_MAPPING_NOTE}")


def _target_tester_for_case(cid, release_owner, case_owners=None, source_case_map=None):
    """Return `(upn, from_test_owner)` for a failed case ID.

    Prefers the ADO Test Case owner (`System.AssignedTo` email) from the RC report/ADO lookup
    (resolving cloned/release-owned failure cases via `source_case_map`), falling back to
    `release_owner` when the test has no owner email.
    """
    owners = case_owners or {}
    orig_cid = (source_case_map or {}).get(str(cid))
    info = (owners.get(str(orig_cid)) if orig_cid is not None else None) or owners.get(str(cid))
    test_owner = str((info or {}).get("email") or "").strip() if isinstance(info, dict) else ""
    if test_owner:
        return test_owner, True
    return (release_owner or "").strip(), False


def _format_assignment_note(assigned, assigned_testers, release_owner, *, prefix="", scope="case(s)"):
    if not assigned:
        return ""
    release_norm = (release_owner or "").strip().casefold()
    testers = assigned_testers or {}
    fallback_count = sum(1 for u in testers.values() if release_norm and u.casefold() == release_norm)
    owner_count = len(testers) - fallback_count
    if owner_count == 0 and release_owner:
        return f"{prefix}{assigned} failed {scope} assigned to owner {release_owner}"
    if fallback_count == 0:
        return f"{prefix}{assigned} failed {scope} assigned to their test owner(s)"
    return (f"{prefix}{assigned} failed {scope} assigned "
            f"({owner_count} to test owner, {fallback_count} to release owner {release_owner})")


def _assign_failure_points(context, summary, owner, coordinates, *, case_owners=None,
                           source_case_map=None, assigned_testers=None):
    """Set Current Tester on this release's acknowledged failed test points.

    Assigns each failed case to its ADO test owner (from the RC report / Test Case
    `System.AssignedTo`), falling back to the release owner when no active test owner exists.
    """
    failed = [p for p in summary["applied_points"] if p["outcome"] == "Failed"]
    errors = []
    recorded = assigned_testers if isinstance(assigned_testers, dict) else {}
    if not failed:
        return 0, errors
    groups = sorted({(p.get("suite_id", summary["target"].get("suite_id")), p["case_id"]) for p in failed})
    for sid, cid in groups:
        selected = [p for p in failed if p["case_id"] == cid
                    and p.get("suite_id", summary["target"].get("suite_id")) == sid]
        points = [p["point_id"] for p in selected]
        expected_points = {
            str(p["point_id"]): {key: p[key] for key in ("case_id", "config_id") if key in p}
            for p in selected
        }
        target_upn, from_test_owner = _target_tester_for_case(cid, owner, case_owners, source_case_map)
        if not target_upn:
            errors.append({"case_id": cid, "detail": "Release owner missing; point Tester unchanged"})
            continue
        assigned_upn = target_upn
        try:
            ok, detail = context.effect.services.set_point_testers(
                summary["target"]["plan_id"], sid, points, target_upn,
                expected_points=expected_points,
                org=coordinates["test_plan_org"],
                project=coordinates["test_plan_project"],
            )
        except ValueError as exc:
            # Test owner may be inactive/unresolvable in ADO; fall back to release owner.
            if from_test_owner and owner and target_upn.casefold() != owner.strip().casefold():
                assigned_upn = owner.strip()
                ok, detail = context.effect.services.set_point_testers(
                    summary["target"]["plan_id"], sid, points, assigned_upn,
                    expected_points=expected_points,
                    org=coordinates["test_plan_org"],
                    project=coordinates["test_plan_project"],
                )
            elif from_test_owner:
                ok, detail = False, str(exc)
            else:
                raise
        if ok:
            recorded[str(cid)] = assigned_upn.strip().casefold()
            from orchestrator.progress_log import emit_progress
            emit_progress(f"Assigned failed case #{cid} ({len(points)} point(s)) -> {assigned_upn}", level="ok")
        else:
            errors.append({"case_id": cid, "point_ids": points, "detail": detail,
                           **({"suite_id": sid} if summary.get("mapping_version") in (3, 4) else {})})
    failed_cids = {e["case_id"] for e in errors}
    for cid in failed_cids:
        recorded.pop(str(cid), None)
    return len({cid for _, cid in groups} - failed_cids), errors

def _reassign_broker_failures(context, summary, notes, owner, coordinates, *, case_owners=None, source_case_map=None):
    """Record release-point Tester triage results, separate from outcome-fill success."""
    ids = sorted({p["case_id"] for p in summary["applied_points"] if p["outcome"] == "Failed"})
    assigned_testers: dict[str, str] = {}
    assigned, errors = _assign_failure_points(
        context, summary, owner, coordinates,
        case_owners=case_owners, source_case_map=source_case_map,
        assigned_testers=assigned_testers,
    )
    data = thaw(context.recovery().step("bug_bash", ID).data or {})
    data = dict(data or {})
    data["broker"] = {"failed_case_ids": ids, "failed_assigned_to_owner": assigned,
                           "assignment_errors": errors,
                           "assigned_testers": assigned_testers}
    context.effect.commit.commit(StepData(data))
    if errors:
        notes.append(f"Broker reassignment incomplete: {len(errors)} case(s) failed; "
                     "see broker.assignment_errors and retry.")
    return assigned, assigned_testers

def _replace_failure_reminder(context, note, links, broker_count, failed_ids):
    """Replace only this producer's note prefix/links/data, never human status or notes.
    No-op when the optional `ui_failures` reminder step is omitted from `phases.yaml`."""
    auth = context.recovery().step("bug_bash", ID).data.get("auth") or {}
    try:
        context.effect.commit.commit(UIFailureReminder(
            note, tuple(links), broker_count, tuple(failed_ids), tuple(auth.get("failures") or ()),
            gate_preconditions=ui_results.reminder_preconditions(context)))
    except ValueError as exc:
        if "Unauthorized cross-step producer evidence" not in str(exc):
            raise

def _surface_ui_failures(context, rc, failures, coordinates, *, case_owners=None):
    """Forward-populate the downstream `ui_failures` HUMAN-review reminder with the combined
    Phase-2 UI failure list — BOTH the Broker MRWP UI suites AND the Authenticator ECS failed
    cases — so the engineer sees everything in one place when the engine holds at that step.

    `ui_failures` is a bare human reminder (no module), so it can't compute anything itself;
    this producer step (which just filled both suites and knows the auth failures) writes the
    reminder's note + links. The note is a rich, step-8-style markdown block: an emoji header, a
    bold summary line, then EVERY failing UI test listed individually (never collapsed to a
    per-suite stat) — Broker MRWP and Authenticator ECS alike — each flagged 🔬 as an
    investigation the RELEASE OWNER owns, with an inline link to its ADO test case. Only sets
    note/links/data — never status — so the step stays a pending human hold. No failures
    anywhere -> clears the stale generated reminder, preserving human work."""
    links = []

    def _eng_run_url(rid):
        return (
            f"{coordinates['test_plan_org']}/"
            f"{coordinates['test_plan_project']}/_build/results?buildId={rid}"
        )

    def _case_url(cid):
        return (
            f"{coordinates['test_plan_org']}/"
            f"{coordinates['test_plan_project']}/_workitems/edit/{cid}"
        )

    # Broker MRWP UI failures — every failing test, GROUPED by provider (ECS/Local) then by
    # bucket (suite name, e.g. 'PROD MSAL - RC Broker (API 32)'). Preserves discovery order.
    #   broker = { "ECS": {suite_name: [{title, case_id}, …]}, "Local": {…} }
    from collections import OrderedDict
    broker = OrderedDict()
    broker_count = len(failures)
    for test in failures:
        buckets = broker.setdefault(test["flight"], OrderedDict())
        buckets.setdefault(test["suite"], []).append(test)
    for prov, label in (("ecs", "ECS"), ("local", "Local")):
        prov_id = (rc.get(prov) or {}).get("run_id")
        if prov_id:
            links.append({"name": f"MRWP {label} run", "url": _eng_run_url(prov_id)})

    # Authenticator ECS failures — the failed automated case ids from the fill.
    astep = (context.recovery().step("bug_bash", ID).data or {}).get("auth") or {}
    failed_ids = astep.get("failed_case_ids") or []
    auth_failures = astep.get("failures") or []
    auth = rc.get("auth") or {}

    if not broker_count and not auth_failures:
        _replace_failure_reminder(context, "", [], 0, [])
        return

    # ---- build the step-8-style markdown note ----
    from orchestrator import schedule
    month_year = schedule.target_month_label(context.release)
    owner = context.release.owner_email or "the release owner"
    scope = "automation" if any(t.get("category") for t in failures) else "UI"
    title = f"\U0001f9ea {month_year + ' ' if month_year else ''}Bug Bash \u2014 {scope} failures to investigate"

    total = broker_count + len(auth_failures)
    summary = (f"**{total} failing {scope} test(s)** across Broker MRWP + Authenticator ECS \u2014 "
               f"for {owner} to investigate (flake vs real bug). "
               "See UI result-fill details for assignment status; unmapped tests have no case link.")
    lines = [title, summary]

    owners = case_owners or {}

    def _owner_suffix(cid, orig_cid=None):
        info = (owners.get(str(orig_cid)) if orig_cid else None) or (owners.get(str(cid)) if cid else None)
        name = str((info or {}).get("name") or "").strip() if isinstance(info, dict) else ""
        return f" (Owner: {name})" if name else ""

    def _mark(cid, text, orig_cid=None):
        """A 🔬 investigate line — links the case when we could parse its id."""
        suffix = _owner_suffix(cid, orig_cid)
        if cid:
            return f"- \U0001f52c [{cid}]({_case_url(cid)}) \u2014 {text}{suffix}"
        return f"- \U0001f52c {text}{suffix}"

    if broker_count:
        lines.append(f"**Broker (MRWP)** \u2014 {broker_count} failing test(s):")
        # separate by provider (ECS / Local), then by bucket (suite name)
        for label, buckets in broker.items():
            prov_n = sum(len(v) for v in buckets.values())
            lines.append(f"**{label}** \u2014 {prov_n} failing:")
            for suite, tests in buckets.items():
                lines.append(f"_{suite}_ ({len(tests)}):")
                for t in tests:
                    original = (f" (original case {t['original_case_id']})"
                                if t.get("original_case_id") and t.get("original_case_id") != t.get("case_id") else "")
                    lines.append(_mark(t["case_id"], f"[{t['category']}] {t['title']}{original}"
                                       if t.get("category") else t["title"],
                                       orig_cid=t.get("original_case_id")))
                    for link in t.get("links", []):
                        lines.append(f"  [Source {link['run_id']}/{link['result_id']}]({link['url']})")
                        links.append({"name": f"Test {link['run_id']}/{link['result_id']}", "url": link["url"]})

    if auth_failures:
        lines.append(f"**Authenticator (ECS)** \u2014 {len(auth_failures)} failing distinct test(s):")
        lines.append(P.AUTH_MAPPING_NOTE)
        for failure in auth_failures:
            lines.append(_mark(failure["case_id"],
                               f"[{failure['suite']}; {failure['status']}] {failure['title']}"))
            for link in failure["links"]:
                lines.append(f"  [Source {link['run_id']}/{link['result_id']}]({link['url']})")
                links.append({"name": f"Test {link['run_id']}/{link['result_id']}", "url": link["url"]})
        for key, name in (("build", "Authenticator ECS build"), ("test", "Authenticator ECS UI tests")):
            rid = (auth.get(key) or {}).get("run_id")
            if rid:
                links.append({"name": name,
                              "url": f"https://msazure.visualstudio.com/One/_build/results?buildId={rid}"})

    lines.append("\u25b6 Once you've investigated and re-run all of these, just let me know and "
                 "I'll mark this step complete for you.")

    note = "\n".join(lines)
    _replace_failure_reminder(context, note, links, broker_count, failed_ids)

def build(context: StepContext):
    """Invalidate durably before work; publish only after both required fills succeeded."""
    if context.effect is None:
        raise ValueError("UI publication requires an authorized effect context")
    return execute(context)

def _run_effect(context, prepared):
    """Apply only the validated, frozen desired-state snapshot for this execution."""

    data = thaw(context.recovery().step("bug_bash", ID).data or {})
    data = dict(data or {})
    acknowledged = _prior_applied_points(data, prepared["binding"])
    prior = prepared.get("prior_points") or {}
    prepared = {**prepared, "prior_points": {
        product: list({int(p["point_id"]): p for p in
                       [*prior.get(product, []), *acknowledged[product]]}.values())
        for product in ("broker", "auth")}}
    # Keep existing receipt slots durable across the reset, including a crash before
    # either writer returns. They must not alter the frozen effect operation key.
    for product in ("broker", "auth"):
        points = prepared["prior_points"][product]
        if not points:
            continue
        receipt = {"target": prepared["binding"][product], "applied_points": points}
        if product == "broker":
            data["summary"] = {**(data.get("summary") or {}), **receipt}
        else:
            auth = data.setdefault("auth", {})
            auth["mapping"] = {**(auth.get("mapping") or {}), **receipt}
    for key in ("broker", "provenance", "fill_status"):
        data.pop(key, None)
    data["result"] = {"id": context.new_id(), "status": "incomplete", "stage": "validation",
                      "binding": prepared["binding"]}
    data["fill_status"] = "incomplete"
    context.effect.commit.commit(StepData(data))
    # A missing persistence capability must prevent even the first provider write.
    try:
        outcome = _apply_prepared(context, prepared)
        if isinstance(outcome, Done):
            data = thaw(context.recovery().step("bug_bash", ID).data or {})
            result = data["result"]
            products_to_verify = tuple(
                item
                for item in (
                    (("broker", data["summary"]) if result["binding"].get("broker") is not None else None),
                    (("auth", data["auth"]["mapping"]) if result["binding"].get("auth") is not None else None),
                )
                if item is not None
            )
            if result["binding"].get("broker") is None:
                result["broker"] = {"automated_case_ids": [], "failed_case_ids": [], "applied_points": [], "target": None}
            if result["binding"].get("auth") is None:
                result["auth"] = {"automated_case_ids": [], "failed_case_ids": [], "applied_points": [], "target": None}
            for product, summary in products_to_verify:
                if summary.get("target") != result["binding"][product] or not isinstance(
                        summary.get("applied_points"), list):
                    raise ValueError(f"Missing actual applied {product} target/points; retry ui_test_status")
                result[product] = ui_results.applied_record(
                    summary, result[product]["automated_case_ids"], product, result["binding"][product])
            if result["binding"] != prepared["binding"]:
                raise ValueError("UI fill result changed its frozen execution binding")
            result.update(status="complete", stage="complete")
            data["fill_status"] = "complete"
            context.effect.commit.commit(StepData(data))
            ui_results.completed_result(replace(context, evidence=context.recovery()))
        else:
            data = thaw(context.recovery().step("bug_bash", ID).data or {})
            data["result"]["error"] = outcome.reason
            context.effect.commit.commit(StepData(data))
    except (ValueError, OSError) as exc:
        data = thaw(context.recovery().step("bug_bash", ID).data or {})
        data["result"].update(status="incomplete", error=str(exc))
        data["fill_status"] = "incomplete"
        context.effect.commit.commit(StepData(data))
        outcome = Blocked(f"ui_test_status: {exc}. Results may be partially applied; retry this step.")
    return outcome

def _apply_prepared(context, prepared):
    binding = prepared["binding"]
    plan_id = prepared["broker_plan_id"]
    rc = prepared["rc"]
    projection = _thaw_broker_projection(prepared["broker_projection"])
    auth_projection = _thaw_auth_projection(prepared["auth_projection"])
    owner = prepared["owner_email"]
    coordinates = prepared["coordinates"]
    if ui_results.current_binding(context) != binding:
        return Blocked("UI execution binding changed; no test-plan writes attempted")
    sdk_only = binding.get("auth") is None
    if not sdk_only and binding["auth"].get("layout"):
        from tools import auth_partition as A
        if A.current(context, thaw(context.evidence.step("bug_bash", "clone_plans_auth").data)) != binding["auth"]:
            return Blocked("Authenticator execution classification changed; no test-plan writes attempted")
        _validate_auth_points(context, binding["auth"])
    if not sdk_only and "monthly" in binding["auth"]:
        from tools import auth_monthly as M, broker_scenarios as S
        monthly = M.current(thaw(latest_rc(context)), binding["auth"]["monthly"])
        if (monthly != prepared.get("monthly_projection")
                or S.digest(monthly) != binding.get("monthly_source_sha256")):
            return Blocked("Monthly execution source changed; no test-plan writes attempted")
        M.validate_live(binding["auth"]["monthly"])
        owned = {r["title"]: next(b["case_id"] for b in binding["auth"]["monthly"]["bindings"]
                                 if b["key"] == r["key"]) for r in monthly["rows"]}
        for item in [*auth_projection["sources"], *auth_projection["failures"]]:
            if item["suite"] == P.MONTHLY_REPORT_ONLY and item["title"] in owned:
                item.update(case_id=owned[item["title"]], status="owned_monthly_investigation")
    context.services.testplans.validate_release_targets(
        context.release.release_id, context.release.ccd, binding,
        org=coordinates["test_plan_org"], project=coordinates["test_plan_project"],
        expected_names=prepared.get("destination_names"))

    data = thaw(context.recovery().step("bug_bash", ID).data or {})
    data = dict(data or {})
    data["plan_id"] = plan_id
    data["provenance"] = projection["provenance"]
    data["result"].update(
        binding=binding, stage="broker_write",
        broker={"automated_case_ids": sorted({r["case_id"] for r in projection["scenario_bindings"]})
                if projection.get("scenario_bindings") else sorted(projection["verdicts"])},
        auth={"automated_case_ids": [] if sdk_only else (
              binding["auth"]["classification"]["mapped_case_ids"]
              if binding["auth"].get("layout") else sorted(
                  cid for cid, case in auth_projection["cases"].items()
                  if case["outcome"] in ("Passed", "Failed")))},
        investigations={"broker": projection["failures"], "auth": auth_projection["failures"],
                        "unmapped_broker": [s for p in projection["provenance"]["providers"]
                                            for s in p["skipped_mapping"]],
                        "report_only_or_unmapped_auth": [s for s in auth_projection["sources"]
                                                        if s["status"] != "mapped"]})
    context.effect.commit.commit(StepData(data))
    from orchestrator.progress_log import emit_progress
    auth_only = binding.get("broker") is None
    if auth_only:
        summ = {"target": None, "applied_points": [], "passed": 0, "failed": 0, "na": 0}
        data["summary"] = summ
        data["result"]["stage"] = "auth_write"
        context.effect.commit.commit(StepData(data))
    else:
        emit_progress(f"Filling Broker UI automation results in plan {plan_id}…")
        ok, summ, d = context.effect.services.fill_ui_automation_results(
            plan_id,
            projection["verdicts"],
            **({"automation_target": binding["broker"]} if binding["broker"].get("layout") else
               {"suite_id": binding["broker"]["suite_id"]}),
            org=coordinates["test_plan_org"],
            project=coordinates["test_plan_project"],
            **({"prior_points": prepared["prior_points"]["broker"]}
               if prepared["prior_points"]["broker"] else {}),
            **({"scenario_resource": prepared["scenario_resource"],
                "scenario_bindings": projection["scenario_bindings"]}
               if prepared.get("scenario_resource") else {}),
        )
        if not ok and isinstance(summ, dict):
            summ = _retain_applied_points(
                summ, prepared["prior_points"]["broker"], "broker", binding["broker"])
        if isinstance(summ, dict):
            data["summary"] = summ
        data["result"]["stage"] = "auth_write" if ok else "broker_write"
        context.effect.commit.commit(StepData(data))
        if not ok:
            return Blocked(f"ui_test_status: couldn't completely fill the UI Automation results ({d}). "
                           "Some points may already have changed; retry with current evidence.")
        if (not isinstance(summ, dict) or summ.get("target") != binding["broker"]
                or not isinstance(summ.get("applied_points"), list)):
            return Blocked("Missing actual applied Broker target/points; retry ui_test_status")
        ui_results.applied_record(summ, data["result"]["broker"]["automated_case_ids"], "broker", binding["broker"])

    # Fill Authenticator from captured evidence, then triage acknowledged failure points.
    notes = []
    skipped = sum(len(p["skipped_mapping"]) for p in projection["provenance"]["providers"])
    if skipped:
        notes.append(f"{skipped} source test(s) skipped mapping; see provenance for exact titles/reasons.")
    untouched = len(summ.get("untouched_points") or [])
    unmatched = len(summ.get("unmatched_verdicts") or [])
    if untouched or unmatched:
        notes.append(f"{untouched} plan point(s) left untouched; {unmatched} projected verdict(s) "
                     "had no matching plan point; see summary mapping diagnostics.")
    # Retain acknowledged Auth points until the writer returns its next receipt.
    case_owners = prepared.get("case_owners") or {}
    source_case_map = prepared.get("source_case_map") or {}
    if sdk_only:
        auth_note = ""
        data = thaw(context.recovery().step("bug_bash", ID).data or {})
        data["auth"] = {
            "mapping": {"target": None, "applied_points": []},
            "failed_case_ids": [],
            "failures": [],
            "failed_assigned_to_owner": 0,
            "assignment_errors": [],
            "assigned_testers": {},
        }
        context.effect.commit.commit(StepData(data))
    else:
        emit_progress("Filling Authenticator UI automation results…")
        ok, auth_note = _fill_auth(
            context, notes, auth_projection, binding, owner, coordinates, prepared["prior_points"]["auth"],
            case_owners=case_owners, source_case_map=source_case_map,
        )
        if not ok:
            return Blocked(f"ui_test_status: {auth_note}. Broker results may already have changed.")
        if "monthly" in binding["auth"]:
            from tools import auth_monthly as M
            previous = thaw(context.recovery().step("bug_bash", ID).data.get("monthly") or {})
            ok, monthly_summary, detail = context.effect.services.fill_auth_monthly(
                binding["auth"]["monthly"], prepared["monthly_projection"], previous)
            data = thaw(context.recovery().step("bug_bash", ID).data)
            data["monthly"] = monthly_summary
            context.effect.commit.commit(StepData(data))
            if not ok:
                return Blocked("Monthly fill incomplete: " + detail)
            M.validate_fill(monthly_summary, binding["auth"]["monthly"], prepared["monthly_projection"])
            monthly_testers: dict[str, str] = {}
            monthly_assigned, monthly_errors = _assign_failure_points(
                context, monthly_summary, owner, coordinates,
                case_owners=case_owners, source_case_map=source_case_map,
                assigned_testers=monthly_testers,
            )
            data["result"]["monthly"] = monthly_summary
            data["monthly_assignment_errors"] = monthly_errors
            data["monthly_failed_assigned_to_owner"] = monthly_assigned
            data["monthly_assigned_testers"] = monthly_testers
            context.effect.commit.commit(StepData(data))
            if monthly_errors:
                notes.append(f"Monthly owner assignment incomplete: {len(monthly_errors)} case(s).")

    # Triage only acknowledged failed Broker points in this release's exact UI suite.
    if auth_only:
        broker_assigned, broker_testers = 0, {}
        data = thaw(context.recovery().step("bug_bash", ID).data or {})
        data["broker"] = {"failed_case_ids": [], "failed_assigned_to_owner": 0, "assignment_errors": [], "assigned_testers": {}}
        context.effect.commit.commit(StepData(data))
    else:
        broker_assigned, broker_testers = _reassign_broker_failures(
            context, summ, notes, owner, coordinates,
            case_owners=case_owners, source_case_map=source_case_map,
        )

    # Forward-populate the downstream `ui_failures` human-review reminder with the combined
    # Broker + Authenticator Phase-2 UI failure list (it has no module of its own).
    _surface_ui_failures(context, rc, projection["failures"], coordinates, case_owners=case_owners)

    p, f, na = summ.get("set_passed", 0), summ.get("set_failed", 0), summ.get("set_not_applicable", 0)
    tail = (f" {auth_note}." if auth_note else "")
    broker_assign_note = _format_assignment_note(
        broker_assigned, broker_testers, owner, prefix=" ", scope="Broker UI case(s)"
    )
    if broker_assign_note:
        tail += broker_assign_note + "."
    if notes:
        tail += " " + " ".join(notes)
    links = [{
        "name": f"Broker UI Automation (plan {plan_id})",
        "url": T.plan_web_url(
            plan_id,
            org=coordinates["test_plan_org"],
            project=coordinates["test_plan_project"],
        ),
    }]
    astep = (context.recovery().step("bug_bash", ID).data or {}).get("auth") or {}
    if astep.get("suite_id"):
        links.append({"name": f"Authenticator results (suite {astep['suite_id']})",
                      "url": T.plan_web_url(
                          binding["auth"]["plan_id"],
                          astep["suite_id"],
                          org=coordinates["test_plan_org"],
                          project=coordinates["test_plan_project"],
                      )})
    if "monthly" in binding["auth"]:
        from tools import auth_monthly as M
        links.extend(M.links(binding["auth"]["monthly"]))
    return Done(
        f"Filled UI Automation results in Broker plan {plan_id}: {p + f + na} test points "
        f"({p} Passed, {f} Failed, {na} N/A) across {summ.get('cases_touched', 0)} cases."
        f"{tail}",
        links=links)

KNOWLEDGE = {'summary': 'Fill both current release layouts, set failed-point Current Tester and publish '
            'complete result receipts.',
 'what': "Fills the release's UI-automation results from Phase-2's captured runs — for BOTH "
         'apps. (1) BROKER: new source-v4 plans fill ONLY reconciled current-RC failure '
         'investigations, grouped by flight/category with Stress Tests separate from UI '
         'Automation. Both manual suites remain unchanged. Historical source versions retain '
         'their original mapping. Uses the reconciled current-RC source evidence also '
         'displayed by rc_report '
         '(state.pipeline_runs.rcs[-1].ecs/local.tests.suites[].test_results), without '
         'refetching pipeline results or reevaluating retries. Routing encodes the FULL '
         'MSAL/Broker combination: PROD MSAL + RC Broker -> ECS292/Local328; RC MSAL + PROD '
         'Broker -> ECS294/Local344; RC MSAL + RC Broker (including LTW and mapped Stress) -> '
         'ECS293/Local330. BrokerHost explicitly rolls up into PROD MSAL + RC Broker, matching '
         'the master subtree. Distinct exact titles, parameters and API suites stay separate '
         'in the report. If several map to one plan point, any Failed verdict wins; otherwise '
         'any Passed wins over NA, and NA-only evidence sets NotApplicable. Historical RCs '
         "never contribute. (2) AUTHENTICATOR: reads this release's frozen auth ECS post-build "
         'UI-test evidence (rcs[-1].auth.test, captured by auth_ecs) and fills ONLY the '
         "Automated Tests child for new Authenticator layouts, using the clone's frozen Phase "
         '2 mapping and exact child target. Manual Tests is never filled. Historical single '
         'dynamic suites keep their original target. Passed->Passed and Failed->Failed; mapped '
         'NA-only cases stay in the automated category without an invented result or a manual '
         'assignment. Only cases actually written Failed are submitted for tester '
         "assignment through Current Tester on this release's exact test points — to each "
         "test's ADO owner (System.AssignedTo from the RC report/ADO), falling back to the "
         "release owner when a test has no active owner — never modifying shared "
         'test-case Assigned To (System.AssignedTo). This keeps other copies and historical '
         'releases unchanged. Assignment errors are nonblocking, explicitly recorded, and '
         'never claimed as successful reassignment. Both source projections are validated '
         'before any external write; no alternate Phase-3 Authenticator refetch or best-effort '
         'evidence skip is allowed.\n',
 'who': 'Automated by Release Console (Auto-Drain) — runs right before `distribute_tests`.',
 'how': "New failure-only plans use the clone's frozen scenario bindings and typed "
        'plan-root/flight/category suite IDs, not a fake UI-suite ID. Singleton UI references '
        'and owned Stress/collision/no-ID cases preserve exact scenario identity and source '
        'links. Missing target points or new RC/build/failure identities block before writes. '
        'Historical matrix plans retain the existing title-based case-id extractor and '
        'explicit combination mapping; --preview-ui-repair is only their reviewed repair path. '
        'Old LTW outcomes at 294/344 are NEVER auto-cleared: equal outcomes are not ownership; '
        'cleanup needs provenance receipts, match-before-write and later exact approval. For '
        'Authenticator, E2E carries canonical case ids; Monthly intentionally has no canonical '
        'map. Layout v1 keeps Monthly coverage report-only; Monthly-v2 layouts own distinct '
        'unresolved failure investigations. P3S3 alone fills their bound points, attempts '
        'failed-point Current Tester assignment, preserves manual resolutions/history, and '
        'publishes the complete source-bound receipt required by '
        'distribution/progress/invitations. Include ALL failures in the owner reminder/report. '
        'Before ANY external mutation, both MRWP snapshots must be complete, have count_basis '
        'distinct_tests_pass_any and build_id matching their MRWP run_id, and contain valid '
        'complete reconciled test/attempt evidence. Missing/stale evidence blocks: refresh '
        'Phase-2 verification, never fall back to raw counts or historical runs. Plan points '
        'without matching evidence are untouched, including manual points. Stores compact '
        'current-RC/build provenance and mapping diagnostics; reports partial writes '
        'explicitly. Re-runs replace/clear generated ui_failures content from the same current '
        'verdicts without changing human completion, notes or unrelated data. Exact-title '
        'retry Passed wins first; different scenarios mapped to the same case use Failed-wins. '
        'Source executions, distinct tests and case points have separate denominators. The '
        'independent aggregate gate is unchanged. This step durably invalidates any old result '
        'BEFORE a new attempt, then checkpoints partial write diagnostics. Only after BOTH '
        'required fills succeed does it publish data.result: actual applied target/point '
        'references, automated and applied-failed case IDs, report-only/ unmapped '
        'investigations, and minimal source/target binding. Consumers use the small '
        'ui_results.completed_result API, not diagnostic summary fields or raw evidence. '
        'Missing, partial or stale results require supported owner refresh, never '
        'fallback/migration. clone_plans_broker records the source-versioned validated '
        'destination: typed automation hierarchy for v4, UI suite ID only for historical '
        'matrix/v3. Refresh that owning step if its destination is missing; never silently '
        'migrate it or invent a UI-suite ID. New Authenticator categories must contain the '
        'entire frozen mapped-case set, including NA-only cases, and no unmapped or duplicate '
        'case/configuration points. Check live coverage during preparation and again before '
        'Broker writes; the Authenticator writer also rechecks. Missing coverage blocks the '
        'combined step, not a successful partial fill.\n',
 'faqs': [{'q': 'A test failed for one config but passed for another — what gets written?',
           'a': 'Per full combination AND flight. Never treat RC MSAL + RC Broker as RC MSAL + '
                'PROD Broker. Distinct API/device/parameterized tests stay separate as '
                'evidence and use Failed-wins only at their explicitly mapped case/config '
                'point.'},
          {'q': 'Should Monthly UI Tests get test-plan cases?',
           'a': 'Never fabricate canonical Monthly mappings. Layout v1 keeps Monthly coverage '
                'report-only; auth-manual-automated-monthly-v2 clones add distinct '
                'unresolved-failure investigations only, never initial pass/NA/recovered cases '
                'or an empty folder. P3S3 owns fills and preserves manual resolutions/history. '
                'The source-execution gate stays independent of Broker.'},
          {'q': 'What happens to a Firebase E2E test that FAILED?',
           'a': 'A matching point is written Failed and its Current Tester is set to the '
                "test's ADO owner (System.AssignedTo from the RC report/ADO), falling back to "
                'the release owner when the test has no active owner. New category layouts '
                'block before either product is written if any frozen mapped case is missing; '
                'historical layouts retain their existing diagnostics. Passed automated cases '
                'are marked Passed; both passed and failed automated case IDs are excluded '
                'from the manual split. Assignment errors remain visible and do not imply '
                'owner changes.'},
          {'q': 'Do assignments change Assigned To or Current Tester?',
           'a': 'Current Tester on the exact release plan/suite/test point. The legacy Test '
                'Point API returns this as point.assignedTo and accepts tester in the PATCH '
                "body; it is not the work item's System.AssignedTo. Shared Assigned To, other "
                'release copies and history are not modified.'},
          {'q': 'What does a test that failed then passed get?',
           'a': 'Passed only for retries of that exact title within the same normalized suite '
                'and current build. A failed sibling parameter/API suite mapping to the same '
                'point still makes the point Failed. Earlier RC successes or failures are '
                'irrelevant; recovered titles are not reassigned.'},
          {'q': 'What outcome do skipped / not-run tests get?',
           'a': 'Explicit NA-only evidence becomes NotApplicable. No matching evidence leaves '
                'the point untouched and is diagnosed; it is not silently converted to '
                'NotApplicable.'}]}
