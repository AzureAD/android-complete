"""Read live ADO distribution and execute only a checked, transient correction plan."""
from __future__ import annotations

import json
from copy import deepcopy

from orchestrator import cli_common as C, environment as env_mod, write_review as W
from orchestrator import write_review as revision
from orchestrator.outcomes import Blocked, Done
from orchestrator.step_context import thaw
from steps.bug_bash import distribute_tests as S
from tools import distribution as D, testplans as T
from tools.progress_log import emit_progress


class DistributionReviewError(ValueError):
    def __init__(self, report):
        super().__init__(report["error"])
        self.report = {key: value for key, value in report.items() if not key.startswith("_")}


def _inspect(args, orch, *, parameters=None, permit=None):
    roster_file = getattr(args, "roster_file", None)
    temp_roster = None
    if not roster_file and getattr(args, "auto_roster", False) and orch.state.owner_email:
        import os
        import tempfile
        from orchestrator import m365_capabilities as M
        bundle = M.fetch_live_roster_bundle(orch.state.owner_email)
        fd, temp_roster = tempfile.mkstemp(prefix="release-roster-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(bundle, fh)
        roster_file = temp_roster
    resolved_oce = getattr(args, "oce", None)
    if not resolved_oce and (getattr(args, "auto_oce", False) or getattr(args, "auto_roster", False)):
        team_id, _ = D.oncall_team()
        if team_id:
            from orchestrator import agency_mcp as A
            oc_info = A.inspect_icm_oncall(int(team_id))
            resolved_oce = oc_info.get("primary_upn")
    try:
        if parameters is None:
            parameters = {
                "oof": [] if args.no_oof else args.oof,
                "oce": resolved_oce,
                "roster_file": roster_file,
            }
        else:
            merged = dict(parameters)
            if not merged.get("roster_file") and roster_file:
                merged["roster_file"] = roster_file
            if not merged.get("oce") and resolved_oce:
                merged["oce"] = resolved_oce
            parameters = merged
        active_defaults = orch.step_defaults if getattr(orch, "step_defaults", None) else env_mod.load_step_defaults(orch.config_path)
        context = orch.context(
            "bug_bash", S.ID, parameters=parameters,
            permit=permit,
            inputs=env_mod.step_config(active_defaults, "bug_bash", S.ID))
        return S.inspect_distribution(
            context, oof=(list(context.parameters.oof) if context.parameters.oof is not None else None),
            oce=context.parameters.oce, roster_file=context.parameters.roster_file)
    finally:
        if temp_roster:
            try:
                import os
                os.remove(temp_roster)
            except OSError:
                pass


def plan_distribution(args, orch):
    """No evidence application: preview cannot save availability or assignments."""
    execution = orch.step_execution("bug_bash", S.ID)
    if execution.get("write_progress"):
        progress = W.validate_progress(execution["write_progress"])
        original = (progress.get("context") or {}).get("plan")
        if not isinstance(original, dict) or revision.digest(original) != progress["scope"]:
            raise ValueError("Distribution continuation requires its original approved operation scope")
        return _remaining_plan(args, orch, original)
    _, report = _inspect(args, orch)
    if "error" in report:
        raise DistributionReviewError(report)
    provider = report["_review"]["provider"]
    identities = {}
    for change in report["point_changes"]:
        upn = change["to"]
        if upn in identities:
            continue
        observed = {row["identity_id"] for row in report["_current"].values()
                    if D._identity(row["assignee"]) == upn and row.get("identity_id")}
        if len(observed) > 1:
            raise ValueError(f"Conflicting ADO identities for {upn}")
        identities[upn] = (next(iter(observed)) if observed else
                           D.resolve_tester_identity(upn, org=provider["org"]))
    operations = []
    for group in report["_point_sets"]:
        if not any(c["plan_id"] == group["plan_id"] and c["suite_id"] == group["suite_id"]
                   for c in report["point_changes"]):
            continue
        assignments = {str(p["case_id"]): report["_targets"][S.point_work_key(group, p)]
                       for p in group["points"]}
        case_identities, updates = {}, {}
        for point in group["points"]:
            key = str(point["case_id"])
            upn = assignments[key]
            identity = identities.get(upn) or report["_current"][S.point_work_key(group, point)]["identity_id"]
            if not identity:
                raise ValueError(f"Missing reviewed tester identity for {upn}")
            case_identities[key] = identity
            if point["tester_id"] != identity:
                updates.setdefault(identity, []).append(int(point["id"]))
        operations.append(W.WriteOperation(
            "align_point_testers", {**provider, "plan_id": group["plan_id"], "suite_id": group["suite_id"]},
            {"assignments": assignments, "identities": case_identities,
             "updates": [{"tester_id": key, "point_ids": sorted(value)}
                         for key, value in sorted(updates.items())]},
            {"testers": {str(p["id"]): p["tester_id"] for p in group["points"]},
             "points": {str(p["id"]): {
                 "case_id": str(p["case_id"]), "config_id": str(p["config_id"]),
                 **({"outcome": p["outcome"]} if "outcome" in p else {})}
                        for p in group["points"]}}))
    return W.WritePlan(
        S.WRITE_COMMAND,
        {"oof": [m["upn"] for m in report["oof_excluded"]], "oce": report["oce_excluded"],
         "roster_file": getattr(args, "roster_file", None)},
        tuple(operations), report["_review"])


def _input_contract(review):
    result = {key: deepcopy(thaw(value)) for key, value in review.items()
              if key not in ("current", "points", "targets")}
    source = result.get("inputs", {}).get("roster_source")
    if isinstance(source, dict):
        result["inputs"]["roster_source"] = {
            key: source[key] for key in ("group_mail", "members") if key in source}
    return result


def _remaining_plan(args, orch, original):
    parameters = deepcopy(original["parameters"])
    if getattr(args, "roster_file", None):
        parameters["roster_file"] = args.roster_file
    requested = [] if args.no_oof else args.oof
    if requested is not None and sorted(D._identity(upn) for upn in requested) != sorted(parameters["oof"]):
        raise ValueError("Availability changed; keep the original attempt and review a new allocation explicitly")
    if args.oce and D._identity(args.oce) != parameters["oce"]:
        raise ValueError("Primary on-call selection changed from the approved distribution")
    _, report = _inspect(args, orch, parameters=parameters)
    if "error" in report:
        raise DistributionReviewError(report)
    if _input_contract(report["_review"]) != _input_contract(original["preconditions"]):
        raise ValueError("Distribution business inputs changed; original operation remains owned")
    groups = {(group["plan_id"], group["suite_id"]): group for group in report["_point_sets"]}
    operations = []
    for saved in original["operations"]:
        target, content = saved["target"], deepcopy(saved["content"])
        group = groups.get((target["plan_id"], target["suite_id"]))
        if group is None:
            raise ValueError("An approved distribution target is missing")
        points = {str(point["id"]): point for point in group["points"]}
        current, updates = {}, {}
        for pid, identity in saved["preconditions"]["points"].items():
            point = points.get(pid)
            if point is None or any(
                    str(point[key]) != str(identity[field])
                    for field, key in (("case_id", "case_id"), ("config_id", "config_id"))
            ) or "outcome" in identity and point.get("outcome") != identity["outcome"]:
                raise ValueError("Approved point identity/configuration/outcome changed")
            tester = point["tester_id"]
            desired = content["identities"][str(point["case_id"])]
            current[pid] = tester
            if tester == desired:
                continue
            if tester != saved["preconditions"]["testers"][pid]:
                raise ValueError("A point Tester changed outside the approved operation; owner review required")
            updates.setdefault(desired, []).append(int(pid))
        if updates:
            content["updates"] = [{"tester_id": key, "point_ids": sorted(ids)}
                                  for key, ids in sorted(updates.items())]
            operations.append(W.WriteOperation(saved["kind"], target, content, {
                "testers": current, "points": saved["preconditions"]["points"]}))
    return W.WritePlan(S.WRITE_COMMAND, parameters, tuple(operations), report["_review"])


def _reconcile_distribution(operation):
    descriptor = operation["descriptor"]
    target = descriptor["target"]
    expected = target["points"]
    url = (f"{target['org']}/{target['project']}/_apis/test/Plans/"
           f"{target['plan_id']}/Suites/{target['suite_id']}/points?api-version=5.0")
    ok, points, detail = D.P._ado_rest_get_all(url, 90)
    if not ok:
        raise ValueError(f"Distribution readback unavailable: {detail}")
    if error := T._point_validation_error(points, require_config=True):
        raise ValueError(error)
    actual = {}
    for point in points:
        pid = str(point["id"])
        if pid not in expected:
            continue
        actual[pid] = {
            "case_id": str(point["testCase"]["id"]),
            "config_id": str(point["configuration"]["id"]),
            "tester_id": D._point_tester_id(point),
            **({"outcome": point.get("outcome") or "Unspecified"}
               if "outcome" in expected[pid] else {}),
        }
    if actual != expected or revision.digest(actual) != descriptor["expected"]:
        raise ValueError("Distribution result is unknown or changed; no attempted update will be repeated")
    return {"target": {key: target[key] for key in ("org", "project", "plan_id", "suite_id")},
            "points_sha256": revision.digest(actual)}


def _validate_roster(plan):
    path = plan.parameters.get("roster_file")
    if path:
        try:
            with open(path, encoding="utf-8-sig") as stream:
                observation = json.load(stream)
        except (OSError, ValueError) as exc:
            raise ValueError(f"Cannot revalidate roster observation: {exc}") from None
        expected = thaw(plan.preconditions["inputs"]["roster_source"])
        members, _ = D.roster_observed(expected["group_mail"], observation,
                                       plan.preconditions["inputs"]["owner"])
        current = {"group_mail": expected["group_mail"],
                   "observations": observation["observations"], "members": members}
        if current != expected:
            raise ValueError("Roster source/membership changed after review; no further writes")


def _apply(authorization):
    def validate():
        authorization.validate()
        _validate_roster(authorization.plan)
        review = authorization.plan.preconditions
        if review["fill"].get("binding"):
            D.validate_release_targets(
                review["fill"]["binding"]["release"], review["ccd"], thaw(review["fill"]["binding"]),
                org=review["provider"]["org"], project=review["provider"]["project"],
                expected_names=thaw(review.get("destination_names")))
    total_ops = len(authorization.plan.operations)
    for idx, operation in enumerate(authorization.plan.operations, start=1):
        validate()
        target, content, before = (operation.target, operation.content, operation.preconditions)
        if operation.kind == "align_point_testers":
            pts_count = len(before.get("points") or {})
            emit_progress(
                f"Updating ADO Current Testers for suite {target['suite_id']} in plan {target['plan_id']} "
                f"({idx}/{total_ops}, {pts_count} test point{'s' if pts_count != 1 else ''})…"
            )
            progress = getattr(authorization, "progress", None)
            if progress is not None:
                expected = {
                    pid: {**thaw(identity),
                          "tester_id": content["identities"][str(identity["case_id"])]}
                    for pid, identity in before["points"].items()}
                descriptor = {"kind": "distribution.align_points",
                              "target": {**thaw(target), "points": expected},
                              "expected": revision.digest(expected),
                              "before": revision.digest(before["testers"])}
                key = progress.attempt(revision.digest(descriptor), descriptor)
            ok, detail = D.sync_point_testers(
                target["plan_id"], target["suite_id"], thaw(content["assignments"]),
                expected_testers={int(k): v for k, v in before["testers"].items()},
                org=target["org"], project=target["project"], validate=validate,
                expected_identities=thaw(content["identities"]),
                reviewed_updates=thaw(content["updates"]), expected_points=thaw(before["points"]))
        else:
            raise ValueError(f"Unknown distribution operation: {operation.kind}")
        if not ok:
            raise ValueError(detail or "ADO write result unknown")
        if progress is not None:
            progress.acknowledge(key)


def cmd_distribute_tests(args):
    _, orch = C.load_orch(args.runs_root, args.release, args.config)
    try:
        if getattr(args, "manual_completion", None):
            if args.apply or args.validate:
                raise ValueError("Manual completion is result-only; do not combine it with apply/validate")
            if args.no_oof or args.oof is not None or args.oce or args.roster_file:
                raise ValueError("Manual completion covers the entire original distribution; omit new availability/path selectors")
            progress = W.VerifiedProgress(orch, "bug_bash", S.ID, None, _reconcile_distribution)
            result = W.record_recovery(args, progress)
            C.save_state(orch.state, args.runs_root, args.release)
            print(json.dumps({**result, "status": "done", "verification": "owner_attested",
                              "permission_to_execute": False, "permission_to_send": False}))
            return 0
        if not args.apply:
            plan = plan_distribution(args, orch)
            print(json.dumps(W.preview(orch, "bug_bash", S.ID, plan), indent=2))
            return int(args.validate and bool(plan.operations))
        execution = orch.step_execution("bug_bash", S.ID)
        original = ((execution.get("write_progress") or {}).get("context") or {}).get("plan")
        if original is None:
            original = plan_distribution(args, orch).as_dict()
        progress = W.VerifiedProgress(
            orch, "bug_bash", S.ID, original, _reconcile_distribution,
            context={"plan": original})
        if progress.existing:
            if not args.review_hash:
                args.review_hash = progress.value["reviews"][-1]["hash"]
            if not args.approved_by:
                args.approved_by = progress.value["policy"]["reviewer"]
        authorization = W.authorize(
            args, orch, "bug_bash", S.ID, lambda: plan_distribution(args, orch),
            progress=progress, resume_approved=True)
    except DistributionReviewError as exc:
        print(json.dumps({**exc.report, "permission_to_execute": False}))
        return 1
    except ValueError as exc:
        print(json.dumps({"error": str(exc), "permission_to_execute": False}))
        return 1

    try:
        selection, _ = _inspect(args, orch, parameters=thaw(authorization.plan.parameters),
                                permit=authorization._permit)
        orch.apply_evidence(authorization._permit, selection)
        orch.state.checkpoint()
        _apply(authorization)
        progress.finish()
        emit_progress("Verifying final ADO Current Tester assignments across all Bug Bash suites…")
        authorization.validate()
        _validate_roster(authorization.plan)
        outcome, report = _inspect(args, orch, parameters=thaw(authorization.plan.parameters))
        current_review = report.get("_review", {})
        before = thaw(authorization.plan.preconditions)
        if any(current_review.get(key) != before[key] for key in (
                "provider", "inputs", "configuration", "broker_plan", "auth_plan",
                "auth_suite", "fill", "ccd", "destination_names")):
            raise ValueError("Distribution inputs/targets changed before final validation.")
        if not isinstance(outcome, Done):
            raise ValueError(outcome.reason)
        # Availability is the only saved selection; the final read owns completion.
        orch.settle_execution(
            "bug_bash", S.ID, authorization.execution_id, outcome,
            data=thaw(outcome.updates[0].values))
        C.save_state(orch.state, args.runs_root, args.release)
        print(json.dumps({"valid": True, "note": outcome.note}))
        return 0
    except (ValueError, TypeError, KeyError, OSError) as exc:
        note = (f"Distribution stopped: {exc}. Earlier writes may have succeeded; inspect live "
                "ADO and resolve the owned execution before another attempt.")
        orch.settle_execution("bug_bash", S.ID, authorization.execution_id, Blocked(note))
        C.save_state(orch.state, args.runs_root, args.release)
        print(json.dumps({"error": note}))
        return 2


def register(sub):
    p = sub.add_parser("distribute-tests", help="Preview/apply checked live ADO Current Tester corrections")
    p.add_argument("--release", required=True)
    p.add_argument("--oce", default=None, help="Verified primary on-call UPN")
    p.add_argument("--roster-file", help="Fresh owner-bound exact group/member observations from verified structured WorkIQ fetch")
    p.add_argument("--auto-roster", action="store_true",
                   help="Fetch the configured distribution roster (and primary OCE when --oce is omitted) directly in Python via Copilot Agency")
    p.add_argument("--auto-oce", action="store_true",
                   help="Resolve the current primary on-call engineer directly in Python via Copilot Agency (`agency mcp icm`)")
    choice = p.add_mutually_exclusive_group()
    choice.add_argument("--oof", action="append", metavar="UPN", help="Owner-confirmed OOF tester")
    choice.add_argument("--no-oof", action="store_true", help="Confirm nobody is OOF")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--apply", "--execute", dest="apply", action="store_true")
    mode.add_argument("--validate", action="store_true", help="Read only; nonzero if corrections remain")
    p.add_argument("--json", action="store_true")
    p.add_argument("--manual-completion", help="Owner attests all remaining original distribution work is complete; evidence URL")
    p.add_argument("--confirmed-by", help="Configured release owner explicitly confirming completion and stopped writer")
    p.add_argument("--recovery-reason", help="Owner explanation; manual completion never claims provider verification")
    W.add_arguments(p)
    p.set_defaults(func=cmd_distribute_tests)


# ----------------------------------------------------------------- Console MCP participant discovery & human summary

def _roster_cache_path(runs_root: str, release: str) -> str:
    import os
    return os.path.join(runs_root, release, "roster-observation.json")


def _oce_cache_path(runs_root: str, release: str) -> str:
    import os
    return os.path.join(runs_root, release, "oce-observation.json")


def ensure_cached_roster_and_oce(
    runs_root: str,
    release: str,
    owner: str,
    *,
    refresh: bool = False,
    explicit_oce: str | None = None,
    max_age_seconds: int = 660,
    roster_fetcher=None,
    oce_fetcher=None,
) -> tuple[str, list[dict], str, dict]:
    """Ensure a fresh (<11 min) owner-bound WorkIQ roster file and IcM primary OCE for Console calls.

    Returns `(roster_file_path, canonical_members, oce_upn, oce_meta)`.
    """
    from datetime import datetime, timezone
    import os
    from orchestrator import m365, m365_capabilities as M
    from tools.progress_log import emit_progress

    cfg = D.load_config()
    group_mail = cfg["roster_group"]
    r_path = _roster_cache_path(runs_root, release)
    os.makedirs(os.path.dirname(r_path), exist_ok=True)

    members = None
    if not refresh and os.path.isfile(r_path):
        try:
            with open(r_path, encoding="utf-8") as fh:
                cached_bundle = json.load(fh)
            obs_list = cached_bundle.get("observations") if isinstance(cached_bundle, dict) else None
            if isinstance(obs_list, list) and obs_list:
                for env in obs_list:
                    m365.validate_freshness(env.get("observed_at"), max_age_seconds=max_age_seconds)
                raw_members, _ = D.roster_observed(group_mail, cached_bundle, owner)
                members = D.canonical_roster(raw_members)
        except Exception:
            members = None

    if members is None:
        emit_progress(f"Fetching team roster ({group_mail}) via WorkIQ MCP…")
        fetch_fn = roster_fetcher or M.fetch_live_roster_bundle
        bundle = fetch_fn(owner, group_mail)
        raw_members, _ = D.roster_observed(group_mail, bundle, owner)
        members = D.canonical_roster(raw_members)
        tmp_path = r_path + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(bundle, fh, ensure_ascii=False)
        os.replace(tmp_path, r_path)

    team_id, team_name = D.oncall_team()
    o_path = _oce_cache_path(runs_root, release)
    oce_meta: dict = {"team_id": team_id, "team_name": team_name or ""}
    oce_upn = str(explicit_oce or "").strip().casefold() or None

    if not oce_upn and not refresh and os.path.isfile(o_path):
        try:
            with open(o_path, encoding="utf-8") as fh:
                cached_oce = json.load(fh)
            m365.validate_freshness(cached_oce.get("observed_at"), max_age_seconds=max_age_seconds)
            if cached_oce.get("primary_upn"):
                oce_upn = str(cached_oce["primary_upn"]).strip().casefold()
                oce_meta.update(cached_oce)
        except Exception:
            oce_upn = None

    if not oce_upn:
        if not team_id:
            raise ValueError("On-call team ID is not configured in readiness.yaml")
        emit_progress(f"Resolving primary on-call engineer ({team_name or f'IcM #{team_id}'}) via IcM MCP…")
        if oce_fetcher is not None:
            oc_info = oce_fetcher(int(team_id), owner)
        else:
            from orchestrator import agency_mcp as A
            oc_info = A.inspect_icm_oncall(int(team_id), owner)
        oce_upn = str(oc_info.get("primary_upn") or "").strip().casefold()
        if not oce_upn or "@" not in oce_upn:
            raise ValueError(f"IcM team {team_id} did not return a verified primary on-call UPN")
        oce_meta = {
            "observed_at": datetime.now(timezone.utc).isoformat(),
            "team_id": team_id,
            "team_name": team_name or "",
            "primary_upn": oce_upn,
            "primary_alias": oc_info.get("primary_alias") or oce_upn.split("@", 1)[0],
        }
        tmp_oce = o_path + ".tmp"
        with open(tmp_oce, "w", encoding="utf-8") as fh:
            json.dump(oce_meta, fh, ensure_ascii=False)
        os.replace(tmp_oce, o_path)

    return r_path, members, oce_upn, oce_meta


def _parse_graph_utc(dt_obj: dict | None):
    """Parse a Graph `{dateTime, timeZone}` dict into an aware UTC datetime (or None)."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    if not isinstance(dt_obj, dict):
        return None
    raw = str(dt_obj.get("dateTime") or "").strip()
    if not raw:
        return None
    # Trim fractional seconds beyond 6 digits (Graph emits 7 digits: .0000000)
    if "." in raw:
        head, tail = raw.split(".", 1)
        frac = "".join(ch for ch in tail if ch.isdigit())[:6]
        raw = f"{head}.{frac}" if frac else head
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        tz_name = str(dt_obj.get("timeZone") or "UTC").strip()
        if tz_name.upper() == "UTC":
            dt = dt.replace(tzinfo=timezone.utc)
        else:
            try:
                dt = dt.replace(tzinfo=ZoneInfo(tz_name)).astimezone(timezone.utc)
            except Exception:
                dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _probe_calendar_oof(
    candidate_upns: list[str], *, ccd: str | None = None, schedule_caller=None
) -> tuple[set[str], set[str], dict, bool]:
    """Best-effort read-only WorkIQ `/me/calendar/getSchedule` probe to highlight engineers
    with Out-of-Office blocks (`oof_upns`) or single-event full-workday Busy blocks
    (`all_day_busy_upns`) on the Bug Bash business day. Never mutates state or forces OOF."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    from tools import invite as I
    from tools.progress_log import emit_progress

    tz = ZoneInfo(I.SCHEDULING_TIMEZONE)
    now_pt = datetime.now(timezone.utc).astimezone(tz).replace(tzinfo=None)
    bb_start, _bb_end, _note = I.schedule_bugbash(now_pt)
    day_str = bb_start.strftime("%Y-%m-%d")
    workday_start_utc = datetime(bb_start.year, bb_start.month, bb_start.day, 9, 0, tzinfo=tz).astimezone(timezone.utc)
    workday_end_utc = datetime(bb_start.year, bb_start.month, bb_start.day, 17, 0, tzinfo=tz).astimezone(timezone.utc)
    window_info = {
        "date": day_str,
        "start": f"{day_str}T09:00:00",
        "end": f"{day_str}T17:00:00",
        "timezone": "Pacific Standard Time",
    }
    if not candidate_upns:
        return set(), set(), window_info, True

    try:
        emit_progress(f"Checking Outlook calendar OOF hints for {len(candidate_upns)} candidates ({day_str}) via WorkIQ MCP…")
        payload = {
            "actionUrl": "/me/calendar/getSchedule",
            "jsonBody": {
                "schedules": list(candidate_upns),
                "startTime": {"dateTime": window_info["start"], "timeZone": window_info["timezone"]},
                "endTime": {"dateTime": window_info["end"], "timeZone": window_info["timezone"]},
                "availabilityViewInterval": 60,
            },
        }
        if schedule_caller is not None:
            raw = schedule_caller(payload)
        else:
            from orchestrator import agency_mcp as A
            raw = A.get_shared_session("workiq").call("do_action", payload, timeout=90)
        sc = raw.get("structuredContent") if isinstance(raw, dict) else None
        data = (sc.get("data") if isinstance(sc, dict) else None) or (raw.get("data") if isinstance(raw, dict) else None)
        entries = data.get("value") if isinstance(data, dict) and isinstance(data.get("value"), list) else []
        oof_upns: set[str] = set()
        all_day_busy_upns: set[str] = set()
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            sid = D._identity(entry.get("scheduleId"))
            if not sid:
                continue
            av = str(entry.get("availabilityView") or "")
            if "3" in av:
                oof_upns.add(sid)
                continue
            for si in (entry.get("scheduleItems") or []):
                if not isinstance(si, dict) or str(si.get("status") or "").lower() != "busy":
                    continue
                s_utc = _parse_graph_utc(si.get("start"))
                e_utc = _parse_graph_utc(si.get("end"))
                if s_utc and e_utc and s_utc <= workday_start_utc and e_utc >= workday_end_utc:
                    all_day_busy_upns.add(sid)
                    break
        return oof_upns, all_day_busy_upns, window_info, True
    except Exception:
        return set(), set(), window_info, False


def discover_participants_for_console(
    runs_root: str,
    release: str,
    config_path: str,
    *,
    refresh: bool = False,
    roster_fetcher=None,
    oce_fetcher=None,
    schedule_caller=None,
) -> dict:
    """Discover roster members (WorkIQ MCP), primary OCE (IcM MCP), and calendar OOF hints
    so the release owner can review and approve the final Bug Bash participant list in UI."""
    st, _orch = C.load_orch(runs_root, release, config_path)
    owner = str(st.owner_email or "").strip()
    if not owner:
        return {"ok": False, "error": "Release owner email is not set on this release."}

    cfg = D.load_config()
    _, members, oce_upn, oce_meta = ensure_cached_roster_and_oce(
        runs_root,
        release,
        owner,
        refresh=refresh,
        roster_fetcher=roster_fetcher,
        oce_fetcher=oce_fetcher,
    )

    owner_norm = D._identity(owner)
    oce_norm = D._identity(oce_upn)
    always_set = {D._identity(x) for x in (cfg.get("always_excluded") or [])}

    candidates_raw: list[dict] = []
    excluded_auto: list[dict] = []
    seen_oce = False

    for m in members:
        upn = D._identity(m.get("upn"))
        name = str(m.get("name") or upn).strip()
        reasons: list[str] = []
        if upn == owner_norm:
            reasons.append("Release Owner")
        if upn == oce_norm:
            reasons.append(f"Primary On-Call ({oce_meta.get('team_name') or 'IcM'})")
            seen_oce = True
        if upn in always_set:
            reasons.append("Configured Exclusion")
        if reasons:
            excluded_auto.append({"name": name, "upn": upn, "reason": " · ".join(reasons)})
        else:
            candidates_raw.append({"name": name, "upn": upn})

    if oce_norm and not seen_oce:
        excluded_auto.append({
            "name": oce_meta.get("primary_alias") or oce_norm,
            "upn": oce_norm,
            "reason": f"Primary On-Call ({oce_meta.get('team_name') or 'IcM'})",
        })

    cal_oof_set, all_day_busy_set, window_info, cal_checked = _probe_calendar_oof(
        [c["upn"] for c in candidates_raw],
        ccd=st.ccd,
        schedule_caller=schedule_caller,
    )

    step_data = st.get_step("bug_bash", S.ID).data or {}
    saved_oof_obj = step_data.get("oof") if isinstance(step_data, dict) else None
    has_saved_oof = isinstance(saved_oof_obj, dict) and isinstance(saved_oof_obj.get("upns"), list)
    saved_oof_set = {D._identity(u) for u in (saved_oof_obj.get("upns") or [])} if has_saved_oof else set()

    candidates = []
    for c in candidates_raw:
        upn = c["upn"]
        is_cal_oof = upn in cal_oof_set
        is_all_day_busy = upn in all_day_busy_set
        selected = (upn not in saved_oof_set) if has_saved_oof else (not is_cal_oof)
        candidates.append({
            "name": c["name"],
            "upn": upn,
            "calendar_oof": is_cal_oof,
            "all_day_busy": is_all_day_busy,
            "selected": selected,
        })

    return {
        "ok": True,
        "roster_group": cfg["roster_group"],
        "oce_upn": oce_norm,
        "oce_team": oce_meta.get("team_name") or "",
        "bug_bash_window": window_info,
        "calendar_oof_checked": cal_checked,
        "has_saved_oof": has_saved_oof,
        "candidates": candidates,
        "excluded_auto": excluded_auto,
    }


def build_human_preview_summary(preview_obj: dict) -> dict | None:
    """Build a structured, human-readable participant workload breakdown from a WritePlan preview."""
    plan = preview_obj.get("plan") if isinstance(preview_obj, dict) else None
    pre = plan.get("preconditions") if isinstance(plan, dict) else None
    if not isinstance(plan, dict) or not isinstance(pre, dict):
        return None
    targets = pre.get("targets") if isinstance(pre.get("targets"), dict) else {}
    current = pre.get("current") if isinstance(pre.get("current"), dict) else {}
    inputs = pre.get("inputs") if isinstance(pre.get("inputs"), dict) else {}
    roster_members = ((inputs.get("roster_source") or {}).get("members") or []) if isinstance(inputs.get("roster_source"), dict) else []
    name_by_upn = {
        D._identity(m.get("upn")): str(m.get("name") or m.get("upn")).strip()
        for m in roster_members
        if isinstance(m, dict) and m.get("upn")
    }
    oof_upns = [D._identity(u) for u in ((inputs.get("oof") or {}).get("upns") or [])]
    always_ex = {D._identity(u) for u in (inputs.get("always_excluded") or [])}
    owner_upn = D._identity(inputs.get("owner"))
    oce_upn = D._identity(inputs.get("oce"))
    roster_all = [D._identity(u) for u in (inputs.get("roster") or [])]
    eligible = [
        u for u in roster_all
        if u and u not in always_ex and u not in set(oof_upns) and u not in {owner_upn, oce_upn}
    ]
    elig_set = set(eligible)

    per_user: dict[str, dict] = {
        u: {"name": name_by_upn.get(u, u), "upn": u, "broker": 0, "auth": 0, "total": 0, "changed": 0}
        for u in eligible
    }
    broker_manual = 0
    auth_manual = 0
    triage_cases = 0

    # Identify triage keys vs manual balanced keys:
    # Any key ending in `:triage` OR assigned to a non-eligible owner (e.g. release owner / OCE)
    # or explicitly marked as workload=='triage' in preconditions.points.
    triage_keys: set[str] = set()
    auth_groups = [g for g in (pre.get("points") or []) if isinstance(g, dict) and g.get("prefix") == "A"]
    auth_suite_str = str(pre.get("auth_suite") or "")
    for group in (pre.get("points") or []):
        if not isinstance(group, dict):
            continue
        is_auth_failure_group = (
            group.get("prefix") == "A"
            and len(auth_groups) > 1
            and auth_suite_str
            and str(group.get("suite_id")) == auth_suite_str
        )
        if group.get("workload") == "triage" or is_auth_failure_group:
            for pt in (group.get("points") or []):
                if isinstance(pt, dict):
                    wk = pt.get("work_key") or f"{group.get('prefix')}:{pt.get('case_id')}"
                    triage_keys.add(wk)

    for key, assignee_raw in targets.items():
        assignee = D._identity(assignee_raw)
        is_triage = key.endswith(":triage") or key in triage_keys or assignee not in elig_set
        if is_triage:
            triage_cases += 1
            continue
        if key.startswith("B:"):
            broker_manual += 1
            per_user[assignee]["broker"] += 1
        elif key.startswith("A:"):
            auth_manual += 1
            per_user[assignee]["auth"] += 1
        per_user[assignee]["total"] += 1
        prev_assignee = D._identity((current.get(key) or {}).get("assignee"))
        if prev_assignee != assignee:
            per_user[assignee]["changed"] += 1

    point_updates = 0
    for op in (plan.get("operations") or []):
        if isinstance(op, dict):
            for upd in ((op.get("content") or {}).get("updates") or []):
                if isinstance(upd, dict):
                    point_updates += len(upd.get("point_ids") or [])

    triage_reassignments = pre.get("triage_reassignments") or {}
    blocked_triage_ids = [str(cid) for cid in (pre.get("blocked_triage_ids") or [])]
    return {
        "broker_manual_total": broker_manual,
        "auth_manual_total": auth_manual,
        "manual_total": broker_manual + auth_manual,
        "triage_total": triage_cases,
        "blocked_triage_ids": sorted(set(blocked_triage_ids)),
        "triage_reassignments": [
            {"case_id": cid, **row}
            for cid, row in sorted(triage_reassignments.items())
            if isinstance(row, dict)
        ],
        "point_updates_count": point_updates,
        "already_valid": point_updates == 0,
        "participants": sorted(per_user.values(), key=lambda r: (r["name"].lower(), r["upn"])),
        "oof_confirmed": [{"name": name_by_upn.get(u, u), "upn": u} for u in oof_upns],
        "oce_excluded": {"name": name_by_upn.get(oce_upn, oce_upn), "upn": oce_upn} if oce_upn else None,
    }

