"""Bug-bash progress + scheduling helpers for Phase 3 (bug_bash) — the periodic-update
poster (`bugbash_updates`).

Two concerns:
  * scheduling — is_working_time(now): weekday, not a US holiday, 09:00–18:00 local. The
    poster uses the interval in config/automations.yaml inside this window
    (America/Los_Angeles), skipping weekends and hardcoded US federal holidays.
  * progress — gather_progress(...): read the live test-point outcomes from BOTH the Broker
    manual subtree plus applied Broker UI failure points and the Authenticator bug-bash suite, excluding
    automation-only Auth cases using the completed fill's classification. Grouped
    by each release point's live Tester, never the shared case AssignedTo.
    render_update(...) turns that into the
    Teams message HTML + the @mention list (mention owners with remaining tests; name-only
    for owners who finished all).

All ADO reads go through tools.pipelines / tools.distribution helpers (bearer token).
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from html import escape
from urllib.parse import quote
from uuid import UUID

from tools import m365
from tools.schedule import is_business_day, is_holiday, us_holidays
from tools import pipelines as P
from tools import testplans as T
from tools import distribution as D

ORG = T.ORG
PROJECT = T.PROJECT

WORK_START_HOUR = 9        # 09:00 local — first post of the day / window open
WORK_END_HOUR = 18         # 18:00 local — stop for the day


def is_working_time(now: datetime) -> bool:
    """True if `now` (local) is a weekday, not a US holiday, and within 09:00–18:00."""
    d = now.date()
    if now.weekday() >= 5 or is_holiday(d):
        return False
    return WORK_START_HOUR <= now.hour < WORK_END_HOUR


# ----------------------------------------------------------------- progress

# Per-CASE verdict from its point outcomes (a case may have several points/configs).
_DONE_OUTCOMES = {"passed", "failed", "blocked", "notapplicable"}


def _case_state(outcomes):
    """Aggregate a case's point outcomes (lowercased) into one display state key:
    failed > blocked > passed > na > notrun (any not-yet-run point => notrun)."""
    o = {str(x).lower() for x in outcomes}
    if not o or (o - _DONE_OUTCOMES):          # any unspecified/ready/none -> not run yet
        if "failed" in o:
            return "failed"                     # a fail already recorded still shows red
        return "notrun"
    if "failed" in o:
        return "failed"
    if "blocked" in o:
        return "blocked"
    if o <= {"notapplicable"}:
        return "na"
    return "passed"


_STATE_ICON = {"passed": "✅", "failed": "❌", "blocked": "⛔", "na": "➖", "notrun": "⬜"}
_STATE_WORD = {"passed": "Passed", "failed": "Failed", "blocked": "Blocked",
               "na": "N/A", "notrun": "Not run"}


def _points_of_suite(plan_id, suite_id, timeout=90):
    """(ok, [{point_id, case_id, config_id, name, outcome}], detail) for ONE suite."""
    url = (f"{ORG}/{PROJECT}/_apis/testplan/Plans/{plan_id}/Suites/{suite_id}"
           f"/TestPoint?api-version=7.1")
    ok, items, d = P._ado_rest_get_all(url, timeout)
    if not ok:
        return (False, None, d)
    if not isinstance(items, list):
        return False, None, "Malformed release test-point response"
    seen = set()
    out = []
    for pt in items:
        if not isinstance(pt, dict):
            return False, None, "Malformed release test point"
        if any(pt.get(key) is not None and not isinstance(pt[key], dict)
               for key in ("testCaseReference", "results", "configuration")):
            return False, None, "Malformed release test-point fields"
        tc = pt.get("testCaseReference") or {}
        res = pt.get("results") or {}
        ids = (pt.get("id"), tc.get("id"), (pt.get("configuration") or {}).get("id"))
        if any(not str(v).isascii() or not str(v).isdigit() or int(v) <= 0 for v in ids):
            return False, None, "Invalid release test-point identity"
        if str(pt["id"]) in seen:
            return False, None, "Duplicate release test-point identity"
        seen.add(str(pt["id"]))
        try:
            tester = D.point_tester(pt.get("tester"))
        except ValueError as exc:
            return False, None, str(exc)
        raw_disp = (pt.get("tester") or {}).get("displayName") if isinstance(pt.get("tester"), dict) else None
        tester_name = (
            raw_disp.strip()
            if isinstance(raw_disp, str) and raw_disp.strip() and "@" not in raw_disp
            else None
        )
        out.append({"point_id": str(pt.get("id")), "case_id": str(tc.get("id")),
                    "config_id": str((pt.get("configuration") or {}).get("id")), "name": tc.get("name"),
                    "outcome": res.get("outcome") or pt.get("outcome") or "unspecified",
                    "tester_upn": tester["upn"], "tester_id": tester["id"],
                    "tester_name": tester_name})
    return (True, out, "")


def _broker_points(broker_plan_id, suite_name, timeout=90):
    """Points across the Broker 'Manual Tests (Android Broker)' subtree of the plan."""
    okr, root, d = D.find_suite_id_by_name(broker_plan_id, suite_name, timeout)
    if not okr or not root:
        return (False, None, d or f"'{suite_name}' suite not found in plan {broker_plan_id}")
    ok, subtree, d = D._suite_subtree(broker_plan_id, root, timeout)
    if not ok:
        return (False, None, d)
    pts = []
    for sid in subtree:
        okp, sp, dp = _points_of_suite(broker_plan_id, sid, timeout)
        if not okp:
            return (False, None, dp)
        pts += sp
    return (True, pts, "")


def _broker_ui_triage_points(broker_plan_id, result, timeout):
    """Read only the fill's originally failed points, preserving their case/config identity."""
    if isinstance(result, dict) and result.get("mapping_version") in (3, 4):
        from tools.broker_scenarios import validate_scenario_points
        if not isinstance(result.get("target"), dict) or str(result["target"].get("plan_id")) != str(broker_plan_id):
            return False, None, "Scenario progress destination changed"
        try:
            validate_scenario_points(result, complete=True)
        except ValueError as exc:
            return False, None, str(exc)
        collected = []
        for sid in result["suite_targets"]:
            points = [p for p in result["applied_points"] if p["suite_id"] == sid]
            partial = {"target": {"plan_id": broker_plan_id, "suite_id": sid},
                       "applied_points": points, "failed_case_ids": sorted({
                           p["case_id"] for p in points if p["outcome"] == "Failed"})}
            ok, rows, detail = _broker_ui_triage_points(broker_plan_id, partial, timeout)
            if not ok:
                return False, None, detail
            collected.extend(rows)
        if {int(p["case_id"]) for p in collected} != set(result["failed_case_ids"]):
            return False, None, "Scenario failed cases do not match retained failure receipts"
        return True, collected, ""
    if (not isinstance(result, dict) or not isinstance(result.get("target"), dict)
            or str(result["target"].get("plan_id")) != str(broker_plan_id)
            or not result["target"].get("suite_id")
            or not isinstance(result.get("failed_case_ids"), list)
            or not isinstance(result.get("applied_points"), list)):
        return False, None, "Missing/mismatched completed Broker UI triage evidence"
    expected = {}
    for point in result["applied_points"]:
        if not isinstance(point, dict):
            return False, None, "Malformed applied Broker UI point"
        if point.get("outcome") != "Failed":
            continue
        pid = str(point.get("point_id"))
        if pid in expected or any(not str(point.get(k)).isdigit() or int(point[k]) <= 0
                                  for k in ("point_id", "case_id", "config_id")):
            return False, None, "Invalid/duplicate applied Broker failure point"
        expected[pid] = (str(point["case_id"]), str(point["config_id"]))
    if {cid for cid, _ in expected.values()} != {str(cid) for cid in result["failed_case_ids"]}:
        return False, None, "Broker failed cases have no matching applied failure points"
    if not expected:
        return True, [], ""
    ok, rows, detail = _points_of_suite(broker_plan_id, result["target"]["suite_id"], timeout)
    if not ok:
        return False, None, detail
    found = {}
    for row in rows:
        pid = row["point_id"]
        if pid not in expected:
            continue
        if pid in found or (row["case_id"], row["config_id"]) != expected[pid]:
            return False, None, "Broker triage point case/configuration changed; refresh the owning fill"
        found[pid] = row
    if set(found) != set(expected):
        return False, None, "Applied Broker triage points missing from the release suite; refresh the owning fill"
    return True, list(found.values()), ""


def gather_progress(broker_plan_id, broker_suite_name, auth_plan_id, auth_suite_id,
                    timeout=90, auto_failed_ids=None, *, auth_automated_ids, broker_ui_result,
                    auth_ui_result=None, monthly_result=None):
    """(ok, progress, detail). Reads live test points from the Broker manual subtree +
    the Auth bug-bash suite, groups cases by their release-point Tester, and computes a
    per-owner + overall breakdown of manual work and retained failure triage for BOTH apps.

    `auth_automated_ids` is the completed fill's automated-case classification, also
    used by distribution. Exclude those Auth cases unless they are applied failures
    requiring triage. Never infer automation from a Passed outcome or a shared tag:
    real manual passes must count, and ownership/outcomes still come from live ADO.

    `auto_failed_ids` are the Authenticator cases written Failed by `ui_test_status`;
    actual owners come from live assignments — they're flagged per-test as
    `auto_failed` so the update can show them as 'triage', distinct from manual tests the
    owner still needs to RUN. They still count as remaining (a failure needs resolution).

    `broker_ui_result` comes from the same completed fill's broker record. Only its
    originally failed points enter triage; successful automation and untouched configurations
    never inflate the workload. Multiple failed configurations count as one case, resolved
    only when all tracked failures have live Passed/N/A outcomes. Ownership is read live.

    progress = {
      total, done, remaining, auto_failed_remaining, auto_failed_remaining_by_product,
      auth_excluded_automated,
      owners: { upn: {name, total, done, remaining,
                      tests: [{id, name, url, state, products, auto_failed}]} },
      unassigned: <count of cases with unassigned release points> }
    """
    if auth_automated_ids is None:
        return False, None, "Missing completed-fill automated-case classification; no progress prepared"
    automated = {str(i) for i in auth_automated_ids}
    auto_failed = {str(i) for i in (auto_failed_ids or [])}
    if not auto_failed <= automated:
        return False, None, "Applied Auth failures are missing from the automated-case classification"
    auth_expected = {}
    auth_target = (auth_ui_result or {}).get("target") or {}
    category = "layout" in auth_target
    if category:
        from tools import auth_partition as A
        try:
            A.validate_target(auth_target)
            if (auth_target["plan_id"] != int(auth_plan_id)
                    or auth_target["parent_suite_id"] != int(auth_suite_id)
                    or set(auth_target["classification"]["mapped_case_ids"]) !=
                       {int(cid) for cid in auth_automated_ids}):
                raise ValueError("Authenticator progress category binding changed")
        except (ValueError, TypeError) as exc:
            return False, None, str(exc)
    if auto_failed:
        if (not isinstance(auth_ui_result, dict)
                or not category and auth_ui_result.get("target") != {
                    "plan_id": int(auth_plan_id), "suite_id": int(auth_suite_id)}
                or not isinstance(auth_ui_result.get("applied_points"), list)):
            return False, None, "Missing/mismatched completed Auth failure-point evidence"
        for point in auth_ui_result["applied_points"]:
            if point.get("outcome") == "Failed":
                pid, cid = str(point.get("point_id")), str(point.get("case_id"))
                if pid in auth_expected or not pid.isascii() or not pid.isdigit() or int(pid) <= 0:
                    return False, None, "Invalid/duplicate applied Auth failure point"
                auth_expected[pid] = (cid, str(point.get("config_id"))) if category else cid
        if {v[0] if category else v for v in auth_expected.values()} != auto_failed:
            return False, None, "Auth failed cases have no matching applied failure points"
    if broker_plan_id is None:
        ui_points = []
        bpts = []
    else:
        ok_ui, ui_points, detail = _broker_ui_triage_points(broker_plan_id, broker_ui_result, timeout)
        if not ok_ui:
            return False, None, f"broker UI triage: {detail}"
        okb, bpts, db = _broker_points(broker_plan_id, broker_suite_name, timeout)
        if not okb:
            return (False, None, f"broker: {db}")
    if auth_plan_id is None or auth_suite_id is None:
        apts = []
    elif category:
        oka, apts, da = _points_of_suite(auth_plan_id, auth_target["manual_suite_id"], timeout)
        if not oka:
            return False, None, f"auth manual: {da}"
        ok_auto, auto_points, detail = _points_of_suite(auth_plan_id, auth_target["suite_id"], timeout)
        if not ok_auto:
            return False, None, f"auth automated: {detail}"
        if (any(str(p["case_id"]) in automated for p in apts)
                or any(str(p["case_id"]) not in automated for p in auto_points)
                or {p["point_id"] for p in apts} & {p["point_id"] for p in auto_points}):
            return False, None, "Authenticator points no longer match the category partition"
        apts = [*apts, *auto_points]
    else:
        oka, apts, da = _points_of_suite(auth_plan_id, auth_suite_id, timeout)
        if not oka:
            return (False, None, f"auth: {da}")

    found = {}
    for pt in apts:
        pid = str(pt.get("point_id"))
        if pid in auth_expected:
            identity = (str(pt["case_id"]), str(pt.get("config_id"))) if category else str(pt["case_id"])
            if pid in found or identity != auth_expected[pid]:
                return False, None, "Auth failure point case identity changed; refresh the owning fill"
            found[pid] = pt
    if set(found) != set(auth_expected):
        return False, None, "Applied Auth failure points missing from the release suite; refresh the owning fill"
    excluded = {pt["case_id"] for pt in apts if pt["case_id"] in automated - auto_failed}
    apts = [pt for pt in apts if pt["case_id"] not in automated
            or str(pt.get("point_id")) in auth_expected]
    auth_triage = {pt["case_id"] for pt in apts if pt["case_id"] in auto_failed}
    if auth_triage != auto_failed:
        return False, None, "Applied Auth failure cases missing from the release suite; refresh the owning fill"
    broker_triage = {pt["case_id"] for pt in ui_points}
    monthly_points, monthly_ids = [], set()
    if "monthly" in auth_target:
        from tools import auth_monthly as M
        try:
            record = auth_target["monthly"]
            M.validate_fill(monthly_result or {}, record, (monthly_result or {}).get("source") or {})
            if record["suite_id"]:
                ok, monthly_points, detail = _points_of_suite(auth_plan_id, record["suite_id"], timeout)
                if not ok:
                    raise ValueError(detail)
                expected = {(str(b["point_id"]), str(b["case_id"]), str(b["config_id"]))
                            for b in record["bindings"]}
                if {(p["point_id"], p["case_id"], p["config_id"]) for p in monthly_points} != expected:
                    raise ValueError("Monthly progress point identities changed")
                monthly_ids = {p["case_id"] for p in monthly_points}
                if monthly_ids & (automated | {p["case_id"] for p in apts}):
                    raise ValueError("Monthly investigations leaked into curated progress")
        except (ValueError, KeyError, TypeError) as exc:
            return False, None, str(exc)
    # Product comes from the source plan, not the case title or automation classification.
    cases, owner_cases, triage_outcomes = {}, {}, {}
    for product, points, failure_ids in (("Broker", bpts, set()), ("Authenticator", apts, auth_triage),
                                        ("Broker", ui_points, broker_triage),
                                        ("Authenticator", monthly_points, monthly_ids)):
        for pt in points:
            cid = pt["case_id"]
            c = cases.setdefault(cid, {"name": pt.get("name"), "outcomes": [], "products": set()})
            c["outcomes"].append(pt.get("outcome"))
            c["products"].add(product)
            if "tester_upn" not in pt:
                return False, None, "Release-point Tester observation missing; no case-owner fallback"
            upn = D._identity(pt["tester_upn"]) or None
            owned = owner_cases.setdefault((upn, cid), {
                "name": pt.get("name"), "tester_name": pt.get("tester_name"),
                "outcomes": [], "products": set(), "auto_products": set()})
            if not owned.get("tester_name") and pt.get("tester_name"):
                owned["tester_name"] = pt.get("tester_name")
            owned["outcomes"].append(pt.get("outcome"))
            owned["products"].add(product)
            if cid in failure_ids:
                owned["auto_products"].add(product)
                triage_outcomes.setdefault((product, cid), []).append(pt.get("outcome"))

    owners, unassigned = {}, 0
    total = done = auto_failed_remaining = 0
    remaining_by_product = {"Broker": 0, "Authenticator": 0}
    for cid, c in cases.items():
        total += 1
        state = _case_state(c["outcomes"])
        is_done = state in ("passed", "na")     # only clean-pass / N-A count as done;
        if is_done:                              # failed + blocked + notrun are "remaining"
            done += 1
        pending_products = [product for (product, case), outcomes in triage_outcomes.items()
                            if case == cid and _case_state(outcomes) not in ("passed", "na")]
        if pending_products:
            auto_failed_remaining += 1
            for product in pending_products:
                remaining_by_product[product] += 1
    for (upn, cid), c in owner_cases.items():
        state = _case_state(c["outcomes"])
        is_done = state in ("passed", "na")
        products = sorted(c["auto_products"])
        af = bool(products)
        if not upn:
            unassigned += 1
            continue
        o = owners.setdefault(upn, {"name": c.get("tester_name") or upn, "total": 0, "done": 0, "remaining": 0,
                                    "tests": []})
        if o["name"] == upn and c.get("tester_name"):
            o["name"] = c["tester_name"]
        o["total"] += 1
        o["done"] += 1 if is_done else 0
        o["remaining"] += 0 if is_done else 1
        o["tests"].append({"id": cid, "name": c.get("name") or f"Test {cid}",
                           "url": f"{ORG}/{PROJECT}/_workitems/edit/{cid}", "state": state,
                           "products": sorted(c["products"]),
                           "auto_failed": af, "auto_products": products,
                           **({"investigation_kind": "monthly"} if cid in monthly_ids else {})})

    return (True, {"total": total, "done": done, "remaining": total - done,
                   "auto_failed_remaining": auto_failed_remaining,
                   "auto_failed_remaining_by_product": remaining_by_product,
                   "auth_excluded_automated": len(excluded),
                   "owners": owners, "unassigned": unassigned}, "")


# ----------------------------------------------------------------- render

def all_complete(progress) -> bool:
    return (bool(progress) and (progress.get("total", 0) > 0 or progress.get("auth_excluded_automated", 0) > 0)
            and progress.get("remaining") == 0)


def mention_read_request(chat_id, owner):
    return m365.observation_request("microsoft_teams-ListChatMembers", {"chatId": chat_id}, owner)


def _mention_members(chat_id, observation, owner):
    if not isinstance(observation, dict):
        raise ValueError("Member observation requires an owner-bound M365 envelope; bare JSON is not fresh evidence")
    tool = observation.get("tool")
    if tool not in {"workiq_get_chat", "microsoft_teams-ListChatMembers"}:
        raise ValueError("Member observation must use workiq_get_chat or microsoft_teams-ListChatMembers")
    result = m365.validate_observation(
        observation, tool=tool, arguments={"chatId": chat_id}, owner=owner)
    if isinstance(result, dict):
        if (any(result.get(key) for key in (
                "@odata.nextLink", "members@odata.nextLink", "nextLink",
                "nextSkipToken", "hasMoreResults", "isPartial", "truncated"))
                or result.get("complete") is False):
            raise ValueError("Member observation must contain complete, unpaginated members for this meeting")
        if tool == "workiq_get_chat":
            if result.get("id") != chat_id or result.get("chatType") != "meeting":
                raise ValueError("Member observation must describe this meeting")
        elif result.get("chatId", chat_id) != chat_id:
            raise ValueError("Member observation belongs to another chat")
        members = (result.get("members") if tool == "workiq_get_chat" else
                   result.get("members", result.get("value")))
        if "@odata.count" in result and (
                not isinstance(members, list) or type(result["@odata.count"]) is not int
                or result["@odata.count"] != len(members)):
            raise ValueError("Incomplete meeting member count")
    else:
        members = result if tool == "microsoft_teams-ListChatMembers" else None
    if not isinstance(members, list):
        raise ValueError("Member observation must contain actual complete structured members")
    ids, emails = set(), set()
    for member in members:
        if not isinstance(member, dict):
            raise ValueError("Malformed meeting-member identity")
        try:
            identity = str(UUID(member["userId"]))
        except (KeyError, ValueError, TypeError, AttributeError):
            raise ValueError("Meeting members require real userId values, not membership IDs") from None
        email = member.get("email")
        if email == "":
            email = None
        if (email is not None and not D._mail_identity(email)
                or not isinstance(member.get("displayName"), str)
                or not member["displayName"].strip() or "@" in member["displayName"]):
            raise ValueError("Missing meeting-member displayName/email; obtain explicit directory evidence")
        if identity in ids or email is not None and email.casefold() in emails:
            raise ValueError("Ambiguous/duplicate meeting identity")
        ids.add(identity)
        if email is not None:
            emails.add(email.casefold())
    return members


def mention_directory_path(upn):
    if not D._mail_identity(upn):
        raise ValueError("Pending tester requires an exact directory UPN")
    return f"/users/{quote(upn, safe='')}?$select=id,displayName,userPrincipalName,mail"


def _mention_directory(owners, members, observation, owner):
    supplied = observation.get("directory_observations", [])
    if not isinstance(supplied, list):
        raise ValueError("directory_observations must be a list of fresh owner-bound envelopes")
    requested = {mention_directory_path(upn): upn for upn in owners}
    member_ids = {str(UUID(member["userId"])) for member in members}
    found = {}
    for envelope in supplied:
        if not isinstance(envelope, dict):
            raise ValueError("Directory evidence requires an owner-bound M365 envelope")
        args = envelope.get("arguments")
        paths = args.get("entityUrls") if isinstance(args, dict) else None
        if (not isinstance(paths, list) or len(paths) != 1
                or not isinstance(paths[0], str) or paths[0] not in requested):
            raise ValueError("Directory evidence must match an exact pending tester UPN request")
        path = paths[0]
        upn = requested[path]
        if upn in found:
            raise ValueError("Duplicate directory evidence for pending tester")
        user = m365.validate_observation(
            envelope, tool="workiq.fetch", arguments={"entityUrls": [path]}, owner=owner)
        if (not isinstance(user, dict) or not D._mail_identity(user.get("userPrincipalName"))
                or D._identity(user["userPrincipalName"]) != D._identity(upn)
                or not isinstance(user.get("displayName"), str) or not user["displayName"].strip()
                or user.get("mail") is not None and not D._mail_identity(user["mail"])
                or any(user.get(key) for key in (
                    "@odata.nextLink", "nextLink", "hasMoreResults", "isPartial", "truncated"))
                or user.get("complete") is False):
            raise ValueError("Directory evidence returned an incomplete/different pending tester")
        try:
            identity = str(UUID(user["id"]))
        except (KeyError, ValueError, TypeError, AttributeError):
            raise ValueError("Directory evidence requires the real directory user GUID") from None
        if identity not in member_ids:
            raise ValueError("Directory user is not a verified member of this meeting")
        member = next(row for row in members if str(UUID(row["userId"])) == identity)
        if (member.get("email") and user.get("mail")
                and D._identity(member["email"]) not in {
                    D._identity(user["mail"]), D._identity(user["userPrincipalName"])}):
            raise ValueError("Conflicting directory mail and meeting-member identity")
        found[upn] = identity
    return found


def resolve_mention_people(chat_id, owners, timeout=90, *, member_observation=None, owner=None):
    """Use exact-chat connector evidence only; no Graph token/directory fallback."""
    if member_observation is None:
        if not any(row["remaining"] for row in owners.values()):
            return True, {upn: {"name": row["name"]} for upn, row in owners.items()}, ""
        return False, None, (
            f"Gather complete members of this meeting ({chat_id}) using "
            "microsoft_teams-ListChatMembers or workiq_get_chat. Save a fresh owner-bound M365 "
            "observation envelope and supply --members-file <path> "
            "(step-action: --param members_file=<path>). No notification is prepared.")
    try:
        members = _mention_members(chat_id, member_observation, owner)
        directory = _mention_directory(owners, members, member_observation, owner)
    except ValueError as exc:
        return False, None, str(exc)
    people, missing = {}, []
    for upn in sorted(owners):
        matches = [m for m in members if isinstance(m, dict)
                   and str(m.get("email") or "").casefold() == upn.casefold()]
        if len(matches) > 1:
            return False, None, f"Ambiguous meeting identity for {upn}"
        person = matches[0] if matches else None
        identity = directory.get(upn)
        if identity and person and identity != str(UUID(person["userId"])):
            return False, None, f"Conflicting member/directory evidence for {upn}; no notification prepared"
        if identity and person is None:
            person = next(member for member in members if str(UUID(member["userId"])) == identity)
        if person and person.get("displayName") and person.get("userId"):
            people[upn] = {"id": person["userId"], "name": person["displayName"]}
            continue
        if not owners[upn]["remaining"]:
            # Completed former owners aren't tagged; never invent a mention for them.
            people[upn] = {"name": owners[upn]["name"]}
            continue
        missing.append({"entityUrls": [mention_directory_path(upn)]})
    if missing:
        raise D.ConnectorObservationRequired(
            "Read exact pending tester UPNs using the discovered structured WorkIQ fetch route "
            "(exposed MCP or verified native CLI). Append fresh owner-bound envelopes as "
            "directory_observations on the members-file envelope; match their GUIDs to actual "
            "meeting members. Never guess mappings or omit mentions.",
            tool="workiq.fetch", arguments=missing[0], owner=owner,
            additional_requests=[m365.observation_request("workiq.fetch", args, owner)
                                 for args in missing[1:]])
    return True, people, ""


def render_update(
    progress,
    month_year,
    plan_links,
    people=None,
    *,
    mention_pending=True,
    triage_reassignments=None,
    blocked_triage_ids=None,
):
    """(html, mentions) for the Teams chat update.

    Splits work into two dedicated sections (`🧪 Manual Test Pass` and
    `🔬 Automation Failure Triage`) so `(Automation triage)` is never repeated
    on individual test rows, and deduplicates `@mention` tags so each engineer
    with pending items across both sections is mentioned at most once.
    Uses pure semantic `<div>` / `<ul>` blocks (zero `<table>` elements) so
    Teams renders clean selectable text and clickable links.
    """
    people = people or {}

    def disp(upn, fallback):
        return (people.get(upn) or {}).get("name") or fallback

    total, done = progress.get("total", 0), progress.get("done", 0)
    remaining_total = progress.get("remaining", max(0, total - done))
    pct = round(done * 100.0 / total) if total else 0
    owners = progress.get("owners") or {}
    mentions = []
    mentioned_upns: set[str] = set()
    _ORDER = {"failed": 0, "blocked": 1, "notrun": 2, "passed": 3, "na": 4}

    def _owner_tag(upn: str, fallback_name: str, has_remaining: bool) -> str:
        who = disp(upn, fallback_name)
        if not has_remaining or not mention_pending or upn.casefold() in mentioned_upns:
            return f"<b>{escape(who)}</b>"
        mi = len(mentions)
        person = people.get(upn) or {}
        try:
            identity = str(UUID(person["id"]))
        except (ValueError, KeyError, TypeError, AttributeError):
            raise ValueError(f"Missing verified Teams user ID for {upn}; no progress message prepared") from None
        if not isinstance(person.get("name"), str) or not person["name"].strip() or "@" in person["name"]:
            raise ValueError(f"Missing Teams display name for {upn}; no progress message prepared")
        mentioned_upns.add(upn.casefold())
        mentions.append({
            "id": mi,
            "mentionText": who,
            "mentioned": {"user": {"id": identity, "displayName": who, "userIdentityType": "aadUser"}},
        })
        return f'<b><at id="{mi}">{escape(who)}</at></b>'

    reassigned_map = triage_reassignments if isinstance(triage_reassignments, dict) else {}

    def _render_test_row(t: dict) -> str:
        products = t.get("products")
        if (
            not isinstance(products, list)
            or not products
            or any(p not in ("Broker", "Authenticator") for p in products)
        ):
            raise ValueError(f"Missing/invalid source product for test {t['id']}; gather fresh progress")
        badge = " / ".join(dict.fromkeys(products))
        icon = _STATE_ICON.get(t["state"], "⬜")
        reassign_html = ""
        if t.get("auto_failed"):
            info = reassigned_map.get(str(t["id"]))
            if isinstance(info, dict) and (info.get("original_name") or info.get("original_upn")):
                orig_label = str(info.get("original_name") or info.get("original_upn"))
                reason = str(info.get("reason") or "unavailable")
                reassign_html = (
                    f' <span style="color:#605e5c;font-size:12px;">'
                    f'— <s>{escape(orig_label)}</s> ({escape(reason)} → Release Owner)</span>'
                )
        return (
            f'<li>{icon} <b>[{escape(badge)}]</b> '
            f'<a href="{escape(t["url"], quote=True)}">'
            f'{escape(str(t["id"]))}</a> — {escape(t["name"])}{reassign_html}</li>'
        )

    blocked_set = {str(cid) for cid in (blocked_triage_ids or [])}

    def _collect_section_entries(*, kind: str) -> tuple[list[dict], int, int]:
        entries = []
        sec_total = sec_done = 0
        for upn, o in owners.items():
            tests = o.get("tests") or []
            if kind == "triage":
                subset = [t for t in tests if bool(t.get("auto_failed"))]
            elif kind == "blocked_review":
                subset = [t for t in tests if not bool(t.get("auto_failed")) and str(t.get("id")) in blocked_set]
            else:
                subset = [t for t in tests if not bool(t.get("auto_failed")) and str(t.get("id")) not in blocked_set]
            if not subset:
                continue
            s_tot = len(subset)
            s_done = sum(1 for t in subset if t.get("state") in ("passed", "na"))
            s_rem = s_tot - s_done
            sec_total += s_tot
            sec_done += s_done
            sorted_tests = sorted(
                subset,
                key=lambda t: (t.get("state") in ("passed", "na"), _ORDER.get(t.get("state"), 2), str(t.get("id"))),
            )
            entries.append({
                "upn": upn,
                "fallback_name": o.get("name") or upn,
                "total": s_tot,
                "done": s_done,
                "remaining": s_rem,
                "tests": sorted_tests,
            })
        entries.sort(
            key=lambda e: (
                e["remaining"] == 0,
                -e["remaining"],
                disp(e["upn"], e["fallback_name"]).lower(),
                e["upn"].casefold(),
            )
        )
        return entries, sec_done, sec_total

    def _render_owner_blocks(entries: list[dict], *, verb_done: str = "done") -> str:
        blocks = []
        for e in entries:
            tag_html = _owner_tag(e["upn"], e["fallback_name"], e["remaining"] > 0)
            if e["remaining"] == 0:
                noun = "test" if e["total"] == 1 else "tests"
                heading = (
                    f'{tag_html} — {e["done"]}/{e["total"]} {verb_done}, <b>0 remaining</b> '
                    f'<span style="color:#107c10;">(all {e["total"]} {noun} completed ✅)</span>'
                )
            else:
                heading = f'{tag_html} — {e["done"]}/{e["total"]} {verb_done}, <b>{e["remaining"]} remaining</b>'
            items = "".join(_render_test_row(t) for t in e["tests"])
            blocks.append(
                f'<div style="margin:8px 0 10px;">{heading}'
                f'<ul style="margin:4px 0 0;padding-left:20px;">{items}</ul></div>'
            )
        return "".join(blocks)

    manual_entries, m_done, m_total = _collect_section_entries(kind="manual")
    triage_entries, t_done, t_total = _collect_section_entries(kind="triage")
    blocked_entries, b_done, b_total = _collect_section_entries(kind="blocked_review")
    m_rem = m_total - m_done
    t_rem = t_total - t_done
    b_rem = b_total - b_done

    # Render Manual section first, then Automation Failure Triage, then Blocked-Tagged Owner Review
    sections_html = []
    if manual_entries:
        manual_blocks = _render_owner_blocks(manual_entries, verb_done="done")
        sections_html.append(
            f'<div style="border-left:4px solid #0f6cbd;padding:2px 0 2px 14px;margin:14px 0 18px;">'
            f'<div style="font-size:15px;font-weight:700;color:#0f6cbd;margin:0 0 2px;">'
            f'🧪 Manual Test Pass &nbsp;·&nbsp; {m_done}/{m_total} done ({m_rem} remaining)</div>'
            f'<div style="font-size:12.5px;color:#605e5c;margin:0 0 8px;">'
            f'Execute assigned cases on test devices and mark <b>Passed / Failed / Blocked</b> in the ADO Execute tab.</div>'
            f'{manual_blocks}'
            f'</div>'
        )

    if triage_entries:
        by_product = progress.get("auto_failed_remaining_by_product") or {}
        prod_bits = [
            f"{escape(prod)}: {cnt} remaining"
            for prod, cnt in by_product.items()
            if cnt
        ]
        prod_suffix = f" ({' · '.join(prod_bits)})" if prod_bits else ""
        triage_border = "#107c10" if t_rem == 0 else "#a4262c"
        triage_blocks = _render_owner_blocks(triage_entries, verb_done="resolved")
        sections_html.append(
            f'<div style="border-left:4px solid {triage_border};padding:2px 0 2px 14px;margin:14px 0 10px;">'
            f'<div style="font-size:15px;font-weight:700;color:{triage_border};margin:0 0 2px;">'
            f'🔬 Automation Failure Triage &nbsp;·&nbsp; {t_done}/{t_total} resolved ({t_rem} remaining){prod_suffix}</div>'
            f'<div style="font-size:12.5px;color:#605e5c;margin:0 0 8px;">'
            f'Investigate RC pipeline failure logs — if a test case is <b>flaky</b>, it must be fixed '
            f'to prevent it from failing again; in the meantime, <b>execute the test manually on a device</b> '
            f'so this Bug Bash can proceed (mark <b>Passed / Failed</b> in ADO). '
            f'If it is a product regression, file &amp; link a bug. '
            f'<i>(If an automated test owner is not available — not on the current team, OOF, OCE, or excluded — '
            f'it is reassigned to the Release Owner.)</i></div>'
            f'{triage_blocks}'
            f'</div>'
        )

    if blocked_entries:
        blocked_border = "#107c10" if b_rem == 0 else "#8a8886"
        blocked_blocks = _render_owner_blocks(blocked_entries, verb_done="reviewed")
        sections_html.append(
            f'<div style="border-left:4px solid {blocked_border};padding:2px 0 2px 14px;margin:14px 0 10px;">'
            f'<div style="font-size:15px;font-weight:700;color:{blocked_border};margin:0 0 2px;">'
            f'🚫 Blocked-Tagged Cases (Release Owner Review) &nbsp;·&nbsp; {b_done}/{b_total} reviewed ({b_rem} remaining)</div>'
            f'<div style="font-size:12.5px;color:#605e5c;margin:0 0 8px;">'
            f'Manual cases tagged <b>Blocked</b> in ADO (not automated) — confirm still blocked and mark '
            f'<b>N/A</b> in ADO, or remove the <code>Blocked</code> tag if runnable.</div>'
            f'{blocked_blocks}'
            f'</div>'
        )

    links = " &nbsp;·&nbsp; ".join(
        f'<a href="{escape(l["url"], quote=True)}" style="color:#0f6cbd;font-weight:600;text-decoration:underline;">'
        f'{escape(l["name"])}</a>'
        for l in (plan_links or [])
    )
    legend = " &nbsp;·&nbsp; ".join(
        f"{_STATE_ICON[state]} {_STATE_WORD[state]}"
        for state in ("passed", "na", "failed", "blocked", "notrun")
    )

    split_pills = []
    if m_total:
        split_pills.append(f"🧪 Manual: <b>{m_done}/{m_total}</b>")
    if t_total:
        split_pills.append(f"🔬 Automation Triage: <b>{t_done}/{t_total}</b>")
    if b_total:
        split_pills.append(f"🚫 Blocked Review: <b>{b_done}/{b_total}</b>")
    split_line = (
        f'<div style="font-size:12.5px;color:#323130;margin-top:4px;">'
        f'{" &nbsp;&middot;&nbsp; ".join(split_pills)}</div>'
        if len(split_pills) > 1
        else ""
    )

    bar_color = "#107c10" if remaining_total == 0 and total > 0 else "#0f6cbd"
    progress_bar = (
        f'<div style="background-color:#e1dfdd;border-radius:999px;height:7px;width:100%;max-width:420px;'
        f'overflow:hidden;margin:7px 0 5px;">'
        f'<div style="background-color:{bar_color};height:7px;width:{max(pct, 2 if done else 0)}%;"></div>'
        f'</div>'
    )

    links_row = (
        f'<div style="font-size:12.5px;color:#605e5c;margin:8px 0 4px;">{links}</div>'
        if links
        else ""
    )

    html = (
        f'<div style="font-family:\'Segoe UI\',Arial,sans-serif;font-size:14px;color:#201f1e;line-height:1.5;">'
        f'<div style="background-color:#f3f9ff;border:1px solid #cfe4fa;border-radius:6px;padding:12px 16px;margin:0 0 12px;">'
        f'<div style="font-size:16px;font-weight:700;color:#0f548c;">🐞 {escape(month_year)} Bug Bash — Progress Update</div>'
        f'<div style="font-size:13.5px;margin-top:3px;">'
        f'<b>{done}/{total} tests done ({pct}%)</b> &nbsp;·&nbsp; <b>{remaining_total} remaining</b></div>'
        f'{progress_bar}'
        f'{split_line}'
        f'<div style="font-size:12px;color:#605e5c;margin-top:4px;">'
        f'Mark outcomes in ADO and surface failures or logs in this Teams thread.</div>'
        f'{links_row}'
        f'<div style="font-size:12px;color:#605e5c;margin-top:4px;">{legend}</div>'
        f'</div>'
        f'{"".join(sections_html)}'
        f'</div>'
    )
    return html, mentions
