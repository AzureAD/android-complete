"""Pipeline-write commands (real production changes to ADO pipeline 3155):
set-ccd and skip-release. Both are gated (preview → --confirm) and audited.
Also `check-ccd` (read-only) — reconcile the release CCD with the pipeline override
for the entry gate."""
from __future__ import annotations
import json as _json

from orchestrator import ccd_check
from orchestrator import schedule
from orchestrator import cli_common as C
from tools import checks


def cmd_check_ccd(args):
    """Read-only CCD validation for the entry gate. Answers the complete
    "is this CCD good?" question — temporally viable AND reconciled with the
    pipeline. Classifies (priority order):

        unset      — no CCD on the release (release id isn't YYYY-MM)
        past       — CCD is before today: INVALID, can't code-complete in the past (BLOCK)
        conflict   — pipeline override is an in-month date that DIFFERS from the CCD (BLOCK)
        unreadable — couldn't read the pipeline (transient / auth) — attest fallback
        match      — CCD is future-dated and agrees with the pipeline

    Regardless of status (once a CCD is set) it also emits the calendar picture —
    days_to_ccd, phase0_open, runway_days, compressed — so the gate can WARN when
    Phase 0's normal CCD-7 window is squeezed (compressed) without blocking.

    Prints JSON. `verify` also runs this check automatically for `ccd_confirmed`."""
    st = C.load_state(args.runs_root, args.release)
    res = ccd_check.evaluate_ccd(st, as_of=C.parse_as_of(args))
    if st.ccd and C.ccd_source().get("pipeline_id") and res.get("status") != "unreadable":
        C.save_state(st, args.runs_root, args.release)

    out = {k: v for k, v in res.items() if k not in ("message", "checks", "state_changed")}
    if getattr(args, "json", False):
        print(_json.dumps(out))
        return 0
    print(res["message"])
    return 0


def cmd_set_ccd(args):
    """Change the Code Complete Date. Writes the pipeline override (real change) —
    requires --confirm and a --reason. Without --confirm, previews the write."""
    st, orch = C.load_orch(args.runs_root, args.release, args.config)
    scope = st.scope
    if not scope.can_change_ccd:
        print(f"set-ccd is only supported for regular releases (release '{args.release}' is {scope.release_kind}).")
        return 1
    uses_3155 = scope.uses_pipeline_3155
    src = C.ccd_source() if uses_3155 else {}
    if uses_3155 and not src.get("pipeline_id"):
        print("No CCD source configured (config/schedule.yaml).")
        return 1
    if not (args.reason and args.reason.strip()):
        print("A --reason is required (audited).")
        return 1

    if args.default:
        new_ccd, source, value = schedule.default_ccd(args.release), "default", ""
        what = f"clear the override → default {new_ccd.isoformat()} (2nd Wednesday)"
    else:
        d = schedule.parse_date(args.date)
        if not d:
            print(f"Bad --date '{args.date}' (expected YYYY-MM-DD).")
            return 1
        ry, rm = schedule.parse_release_month(args.release)
        if (d.year, d.month) != (ry, rm):
            print(f"CCD {d.isoformat()} is not in release month {args.release}. The pipeline "
                  f"override is month-scoped, so a different month wouldn't apply. "
                  f"Use the release id for that month instead.")
            return 1
        new_ccd, source, value = d, "manual", d.isoformat()
        what = f"set CCD override → {value}"

    if not args.confirm:
        if uses_3155:
            print(f"[preview] Would {what} on pipeline {src['pipeline_id']} "
                  f"({src['override_variable']}).\n  Re-run with --confirm to write it. Reason: {args.reason.strip()}")
        else:
            print(f"[preview] Would update Authenticator-only release CCD → {new_ccd.isoformat()} ({source}); "
                  f"SDK Pipeline 3155 is untouched.\n  Re-run with --confirm to apply. Reason: {args.reason.strip()}")
        return 0

    if uses_3155:
        with C.global_resource_lock(args.runs_root):
            res = C.write_ccd_var(src, value)
        if not res.ok:
            print(f"Failed to write pipeline variable: {res.detail}")
            return 1
        detail_msg = res.detail
    else:
        detail_msg = "Authenticator-only release: updated local CCD (Pipeline 3155 untouched)."
    st.ccd = new_ccd.isoformat()
    st.ccd_source = source
    st.ccd_conflict = None            # the date is now settled — clear any conflict
    st.target_month = schedule.default_target_month(args.release, st.ccd)
    # Re-bind an already-verified m365_access record so shifting CCD does not un-sign readiness.
    m365_rec = st.readiness_items.get("m365_access")
    if isinstance(m365_rec, dict) and m365_rec.get("status") == "pass" and m365_rec.get("capability_binding"):
        from orchestrator import m365_capabilities as M
        m365_rec["capability_binding"] = M.binding(st)
    # Refresh ccd_confirmed readiness status now that pipeline 3155 matches st.ccd.
    today_d = schedule.today()
    via = schedule.ccd_viability(new_ccd, today_d)
    manual_cur = source == "manual" and (new_ccd.year, new_ccd.month) == (today_d.year, today_d.month)
    if uses_3155 and (not via.get("past") or manual_cur):
        when = schedule.humanize_delta(via.get("days_to_ccd", 0))
        warn = (
            f"  ⚠ Phase 0 is compressed: only {via.get('runway_days')} of the normal "
            f"{via.get('normal_window', 7)} prep days remain."
            if via.get("compressed")
            else ""
        )
        st.readiness_items["ccd_confirmed"] = {
            "status": "pass",
            "message": f"CCD {st.ccd} ({when}) is reconciled with pipeline {src['pipeline_id']}.{warn}",
            "at": schedule.utc_now_iso(),
            "checks": [
                {"name": "CCD date", "ok": True, "detail": f"{st.ccd} ({source}, {when})"},
                {
                    "name": f"Pipeline {src['pipeline_id']} override",
                    "ok": True,
                    "detail": f"override={value}" if value else "no override (matches default)",
                },
            ],
        }
    C.save_state(st, args.runs_root, args.release)
    C.elog(args.runs_root, args.release).log(
        "ccd_changed", value=value or "(default)", source=source, driver=args.reason.strip())
    opens = schedule.anchor_date(new_ccd, "CCD-7").isoformat()
    # The CCD-day automations are cron-pinned to the CCD — a moved CCD makes them stale.
    # Tell the skill to re-sync so the live schedules follow the new date.
    sync_note = ""
    try:
        from orchestrator.registry import AutomationRegistry
        sd = [e for e in AutomationRegistry(args.runs_root).list(release=args.release)
              if e.get("kind") == "step-driving"]
        if sd:
            sync_note = ("\n  ⚠ CCD-day automations are pinned to the CCD — run "
                         f"`automation sync --release {args.release} --json` to inspect "
                         "any schedule drift for the new date.")
    except Exception:
        pass
    pipe_note = "pipeline updated" if uses_3155 else "local schedule updated"
    C.emit(args.runs_root, args.release,
           f"✅ CCD set to **{st.ccd}** ({source}); {pipe_note}. "
           f"Phase 0 opens {opens} (CCD-7).\n  {detail_msg}{sync_note}", kind="ccd")
    return 0


def cmd_skip_release(args):
    """Suppress the release by setting the pipeline 'skipRelease' switch (real change)."""
    st, orch = C.load_orch(args.runs_root, args.release, args.config)
    src = C.ccd_source()
    if not (args.reason and args.reason.strip()):
        print("A --reason is required (audited).")
        return 1
    clearing = bool(getattr(args, "clear", False))
    value = "" if clearing else "skipped"
    verb = "clear" if clearing else "set"
    if not args.confirm:
        print(f"[preview] Would {verb} '{src.get('skip_variable')}' on pipeline "
              f"{src.get('pipeline_id')}.\n  Re-run with --confirm. Reason: {args.reason.strip()}")
        return 0
    with C.global_resource_lock(args.runs_root):
        res = checks.set_pipeline_variable(
            src["org"], src["project"], src["pipeline_id"], src["skip_variable"], value)
    if not res.ok:
        print(f"Failed to write pipeline variable: {res.detail}")
        return 1
    transition = (
        orch.reactivate(args.reason)
        if clearing
        else orch.cancel(args.reason)
    )
    st = orch.state
    C.save_state(st, args.runs_root, args.release)
    C.elog(args.runs_root, args.release).log(
        "release_skip_cleared" if clearing else "release_skip_set", driver=args.reason.strip())
    msg = ("✅ Release un-skipped — pipeline will trigger normally."
           if clearing else
           "🛑 Release marked SKIP in the pipeline — the monthly trigger is suppressed until cleared.")
    if clearing:
        msg += (" Re-provision the release's automations from `automation plan` "
                "before continuing.")
    C.emit(args.runs_root, args.release, msg + f"\n  {res.detail}", kind="skip_release")
    return 0


def cmd_retrigger_rc(args):
    """Re-run Stage `Trigger RC Testing` (`TriggerRC`) on the Release Orchestrator to cut `RC<N+1>`
    across BOTH `ECS` and `Local` (plus Authenticator) with strict RC-number parity.

    Without `--confirm`, inspects the live Release Orchestrator timeline + Phase 2 blocker state and
    prints a read-only preview. With `--confirm`, refuses if `Remove RC Tags` already completed or if
    unresolved deterministic blockers remain on Phase 2 legs (unless `--acknowledge-sibling-blockers`),
    calls ADO `PATCH .../stages/TriggerRC` (`forceRetryAllJobs=true`), and starts a fresh audited
    `orchestrator_health` attempt so downstream MRWP/Authenticator steps automatically track `RC<N+1>`.
    """
    from orchestrator import diagnosis as DIAG, write_review as W
    from tools import pipelines as P

    as_json = bool(getattr(args, "json", False))

    def _out(payload: dict, text: str, code: int) -> int:
        print(_json.dumps(payload) if as_json else text)
        return code

    rid = C.resolve_release_id(args.runs_root, getattr(args, "release", None))
    if not rid:
        return _out({"error": "No active release found."}, "No active release found.", 1)
    st, orch = C.load_orch(args.runs_root, rid, args.config)

    pr = st.pipeline_runs or {}
    pinned_orch_id = (
        getattr(args, "orchestrator_run_id", None)
        or (pr.get("orchestrator") or {}).get("run_id")
        or (pr.get("checker") or {}).get("orchestrator_run_id")
    )
    ok, info, detail = P.read_orchestrator_rc_stage(
        P.ENGINEERING_ORG,
        P.ENGINEERING_PROJECT,
        st.release_id,
        ccd=st.ccd,
        pinned_run_id=pinned_orch_id,
    )
    if not ok or not info:
        err = detail or f"No Release Orchestrator run found for {rid}."
        return _out({"error": err, "release": rid}, f"⛔ Cannot inspect Release Orchestrator for {rid}: {err}", 1)

    if info.get("park_completed"):
        err = (
            f"Stage '{P.ORCH_PARK_STAGE}' has already completed on Release Orchestrator #{info['build_id']}; "
            "cannot re-trigger RC testing after RC tags have been removed."
        )
        return _out({"error": err, "release": rid, "orchestrator": info}, f"⛔ {err}", 1)

    if info.get("stage_state") in ("inProgress", "notStarted"):
        err = (
            f"Stage '{info['stage_name']}' (attempt {info.get('attempt')}) is already running on "
            f"Release Orchestrator #{info['build_id']} ({info['build_url']})."
        )
        return _out({"error": err, "release": rid, "orchestrator": info}, f"⏳ {err}", 1)

    rc_plan = DIAG.synthesize_rc_recovery_plan(st)
    det_legs = list((rc_plan or {}).get("deterministic_legs") or [])
    cur_rc = info["current_rc"]
    next_rc = info["next_rc"]
    parity_note = (
        f"Retrying '{info['stage_name']}' ({info['stage_id']}) on Release Orchestrator #{info['build_id']} "
        f"increments $(System.JobAttempt) to RC{next_rc}, updates Common/MSAL/Broker/Authenticator branches "
        f"to RC{next_rc}, and queues BOTH RC{next_rc}-ECS and RC{next_rc}-Local together so RC numbers never diverge."
    )
    blocker_warning = (
        f"Unresolved deterministic blocker(s) detected on {', '.join(det_legs)}. "
        f"Resolve those blocker(s) BEFORE triggering RC{next_rc} so RC{next_rc} does not fail on the same issue "
        "and burn an RC number."
        if det_legs else None
    )

    expected_hash = W.digest({
        "command": "retrigger-rc",
        "release": rid,
        "orchestrator_build_id": str(info["build_id"]),
        "stage_id": str(info["stage_id"]),
        "current_rc": cur_rc,
        "next_rc": next_rc,
    })

    if not getattr(args, "confirm", False):
        ack_flag = " --acknowledge-sibling-blockers" if det_legs else ""
        reason_hint = (getattr(args, "reason", "") or "").strip() or f"Trigger RC{next_rc} across ECS and Local"
        confirm_cmd = (
            f"python -m orchestrator.cli retrigger-rc --release {rid} "
            f"--reason \"{reason_hint}\" --review-hash {expected_hash}{ack_flag} --confirm"
        )
        payload = {
            "preview": True,
            "permission_to_execute": False,
            "review_hash": expected_hash,
            "release": rid,
            "orchestrator_build_id": info["build_id"],
            "orchestrator_url": info["build_url"],
            "stage_id": info["stage_id"],
            "stage_name": info["stage_name"],
            "current_rc": cur_rc,
            "next_rc": next_rc,
            "parity_note": parity_note,
            "unresolved_deterministic_blockers": det_legs,
            "warning": blocker_warning,
            "confirm_command": confirm_cmd,
        }
        warn_txt = f"\n  ⚠ {blocker_warning}" if blocker_warning else ""
        txt = (
            f"[preview] Would retry stage '{info['stage_name']}' ({info['stage_id']}) on Release Orchestrator "
            f"#{info['build_id']} ({info['build_url']}) to advance RC{cur_rc} -> RC{next_rc} (ECS + Local parity).\n"
            f"  • {parity_note}{warn_txt}\n"
            f"  Re-run to execute: {confirm_cmd}"
        )
        return _out(payload, txt, 0)

    if st.halt or st.cancellation:
        err = "Release is halted or cancelled; resume before re-triggering RC testing."
        return _out({"error": err, "permission_to_execute": False}, f"⛔ {err}", 1)
    provided_hash = str(getattr(args, "review_hash", None) or "").strip()
    if provided_hash and provided_hash != expected_hash:
        err = "retrigger-rc review hash is stale; re-run preview before confirming."
        return _out({"error": err, "permission_to_execute": False}, f"⛔ {err}", 1)

    reason = (getattr(args, "reason", "") or "").strip()
    if not reason:
        return _out(
            {"error": "A --reason is required when executing --confirm (audited)."},
            "A --reason is required when executing --confirm (audited).",
            1,
        )
    if det_legs and not getattr(args, "acknowledge_sibling_blockers", False):
        err = (
            f"Refusing to trigger RC{next_rc} while deterministic blocker(s) remain on {', '.join(det_legs)}. "
            "Resolve those blocker(s) first, then pass --acknowledge-sibling-blockers with --confirm once fixed."
        )
        return _out(
            {"error": err, "unresolved_deterministic_blockers": det_legs, "next_rc": next_rc},
            f"⛔ {err}",
            1,
        )

    ok_w, detail_w = P.retry_orchestrator_rc_stage(
        P.ENGINEERING_ORG,
        P.ENGINEERING_PROJECT,
        info["build_id"],
        info["stage_id"],
    )
    if not ok_w:
        return _out(
            {"error": f"Failed to retry '{info['stage_name']}' on #{info['build_id']}: {detail_w}"},
            f"⛔ Failed to retry '{info['stage_name']}' on #{info['build_id']}: {detail_w}",
            1,
        )

    actor = st.owner_email or "owner"
    orch.rerun_task(
        "build_verify",
        "orchestrator_health",
        reason=f"RC{cur_rc}->RC{next_rc} re-triggered ({reason})",
        confirmed_by=actor,
        parameters={"run_id": str(info["build_id"])},
    )
    step_act = orch.run_task("build_verify", "orchestrator_health")
    C.save_state(orch.state, args.runs_root, rid)
    C.elog(args.runs_root, rid).log(
        "rc_retriggered",
        from_rc=cur_rc,
        to_rc=next_rc,
        orchestrator_build_id=info["build_id"],
        stage_id=info["stage_id"],
        driver=reason,
    )
    payload = {
        "triggered": True,
        "release": rid,
        "orchestrator_build_id": info["build_id"],
        "orchestrator_url": info["build_url"],
        "stage_id": info["stage_id"],
        "stage_name": info["stage_name"],
        "previous_rc": cur_rc,
        "target_rc": next_rc,
        "orchestrator_health_outcome": step_act.kind,
        "detail": detail_w,
    }
    msg = (
        f"✅ Triggered **RC{next_rc}** (ECS + Local parity) via `{info['stage_name']}` on "
        f"Release Orchestrator #{info['build_id']} ({info['build_url']}).\n"
        f"  • Reset downstream Phase 2 steps (`mrwp_ecs`, `mrwp_local`, `auth_ecs`, `auth_ecs_ui`, `telemetry_verify`) "
        f"to track RC{next_rc} automatically ({detail_w})."
    )
    if not as_json:
        C.emit(args.runs_root, rid, msg, kind="retrigger_rc")
        return 0
    print(_json.dumps(payload))
    return 0


def register(sub):
    cc = sub.add_parser("check-ccd", help="Validate the release CCD — past/reconciled/compressed (read-only; for the entry gate)")
    cc.add_argument("--release", required=True)
    cc.add_argument("--as-of", dest="as_of", default="", help="Simulated clock YYYY-MM-DD (default: today)")
    cc.add_argument("--json", action="store_true", help="Emit {ccd,override,ccd_conflict,status,days_to_ccd,runway_days,compressed,...}")
    cc.set_defaults(func=cmd_check_ccd)

    sc = sub.add_parser("set-ccd", help="Change the Code Complete Date (writes pipeline override; --confirm)")
    sc.add_argument("--release", required=True)
    sc.add_argument("--date", default="", help="New CCD (YYYY-MM-DD), must be in the release month")
    sc.add_argument("--default", action="store_true", help="Clear the override → 2nd-Wednesday default")
    sc.add_argument("--reason", default="", help="Why (audited — required)")
    sc.add_argument("--confirm", action="store_true", help="Actually write to the pipeline (else preview)")
    sc.set_defaults(func=cmd_set_ccd)

    sr = sub.add_parser("skip-release", help="Suppress/cancel the release via the pipeline switch (--confirm)")
    sr.add_argument("--release", required=True)
    sr.add_argument("--clear", action="store_true", help="Clear the skip (re-enable the release)")
    sr.add_argument("--reason", default="", help="Why (audited — required)")
    sr.add_argument("--confirm", action="store_true", help="Actually write to the pipeline (else preview)")
    sr.set_defaults(func=cmd_skip_release)

    rr = sub.add_parser(
        "retrigger-rc",
        help="Re-run 'Trigger RC Testing' on the Release Orchestrator to cut RC<N+1> across ECS + Local with parity (--confirm)",
    )
    rr.add_argument("--release", default=None, help="Release ID (defaults to active release)")
    rr.add_argument("--orchestrator-run-id", default=None, help="Optional explicit Release Orchestrator build ID override")
    rr.add_argument("--reason", default="", help="Why RC<N+1> is being triggered (required with --confirm)")
    rr.add_argument(
        "--acknowledge-sibling-blockers",
        action="store_true",
        help="Confirm any previously diagnosed deterministic sibling blockers have been resolved externally",
    )
    rr.add_argument("--review-hash", default=None, help="Optional exact sha256 digest from retrigger-rc preview")
    rr.add_argument("--confirm", action="store_true", help="Execute the stage retry in ADO (omit for read-only preview)")
    rr.add_argument("--json", action="store_true", help="Emit structured JSON output")
    rr.set_defaults(func=cmd_retrigger_rc)
