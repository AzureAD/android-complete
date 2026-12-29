"""Release lifecycle + manual overrides: init, list, status, next, approve, deny,
done, skip, complete-manually, halt, resume."""
from __future__ import annotations
import json as _json
import os
import re as _re

from orchestrator.state import ReleaseState
from orchestrator import discovery, render, schedule, workflow_composer
from orchestrator import cli_common as C
from orchestrator.dispatch import decorate_handoff_contract
from tools import checks, pipelines as P

_SAFE_RELEASE_SLUG = _re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _default_release_id(runs_root: str, scope: workflow_composer.ReleaseScope, anchor_iso: str) -> str:
    """Build a collision-free default release ID from `ReleaseScope.default_release_id_base`."""
    base = scope.default_release_id_base(anchor_iso)
    if scope.is_monthly and scope.is_combined:
        return base
    if not os.path.exists(C.state_path(runs_root, base)):
        return base
    n = 2
    while os.path.exists(C.state_path(runs_root, f"{base}-{n}")):
        n += 1
    return f"{base}-{n}"


def _default_hotfix_release_id(runs_root: str, date_iso: str, targets: list[str]) -> str:
    return _default_release_id(
        runs_root,
        workflow_composer.ReleaseScope(release_kind="hotfix", targets=tuple(targets)),
        date_iso,
    )


def _default_monthly_release_id(runs_root: str, base_iso: str, targets: list[str]) -> str:
    return _default_release_id(
        runs_root,
        workflow_composer.ReleaseScope(release_kind="monthly", targets=tuple(targets)),
        base_iso,
    )


def cmd_init(args):
    release_kind = str(getattr(args, "kind", None) or "monthly").strip().lower()
    raw_targets = getattr(args, "targets", None)
    try:
        targets = workflow_composer.normalize_targets(raw_targets, release_kind=release_kind)
    except ValueError as exc:
        if getattr(args, "json", False):
            print(_json.dumps({"initialized": False, "release_id": getattr(args, "release", None),
                               "error": str(exc)}, indent=2))
        else:
            print(str(exc))
        return 1

    explicit_ccd = getattr(args, "ccd", None) or getattr(args, "date", None)
    chosen_ccd = None
    source_branch = None

    if release_kind == "hotfix":
        tz_hint = getattr(args, "timezone", None) or schedule.detect_local_tz()
        if explicit_ccd:
            chosen_ccd = schedule.parse_date(str(explicit_ccd).strip())
            if chosen_ccd is None:
                err = f"Invalid hotfix date {explicit_ccd!r}; expected YYYY-MM-DD."
                if getattr(args, "json", False):
                    print(_json.dumps({"initialized": False, "release_id": getattr(args, "release", None),
                                       "error": err}, indent=2))
                else:
                    print(err)
                return 1
        else:
            as_of = C.parse_as_of(args)
            chosen_ccd = as_of or schedule.now_local(schedule.get_tz(tz_hint)).date()
        if not getattr(args, "release", None):
            args.release = _default_hotfix_release_id(args.runs_root, chosen_ccd.isoformat(), targets)
        elif not _SAFE_RELEASE_SLUG.fullmatch(str(args.release)):
            msg = f"Invalid release id {args.release!r}; expected letters, digits, '.', '_' or '-'."
            if getattr(args, "json", False):
                print(_json.dumps({"initialized": False, "release_id": args.release, "error": msg}, indent=2))
            else:
                print(msg)
            return 1
        if "authenticator" in targets:
            sb = str(getattr(args, "source_branch", None) or "").strip()
            if sb.startswith("refs/heads/"):
                sb = sb[len("refs/heads/"):]
            if sb == "working":
                err = (
                    "Authenticator hotfix cannot use mainline branch 'working' — "
                    "initialize a regular release (`--kind monthly --target authenticator`) instead."
                )
                if getattr(args, "json", False):
                    print(_json.dumps({"initialized": False, "release_id": args.release, "error": err}, indent=2))
                else:
                    print(err)
                return 1
            if not sb:
                ok_b, branches, det_b = P.list_auth_release_branches(top=5, timeout=15)
                if ok_b and branches:
                    sb = str(branches[0].get("branch") or "").strip()
                else:
                    err = (
                        "Authenticator hotfix requires `--source-branch <release/YYYY/MM/DD>` "
                        f"(auto-discovery failed: {det_b or 'no release/* branches found'})."
                    )
                    if getattr(args, "json", False):
                        print(_json.dumps({"initialized": False, "release_id": args.release, "error": err}, indent=2))
                    else:
                        print(err)
                    return 1
            else:
                inspect_fn = P.inspect_auth_branch_refs
                is_live_pytest = (
                    bool(os.environ.get("PYTEST_CURRENT_TEST"))
                    and getattr(inspect_fn, "__module__", "") == "tools.pipelines.auth_app"
                )
                if not is_live_pytest:
                    ok_ref, refs, det_ref = inspect_fn([sb])
                    if not ok_ref:
                        err = f"Could not verify Authenticator source branch `{sb}` ({det_ref})."
                    elif not (refs or {}).get(sb):
                        err = (
                            f"Authenticator source branch `{sb}` does not exist in "
                            "AD-MFA-phonefactor-phoneApp-android. Pick an existing `release/*` branch."
                        )
                    else:
                        err = ""
                    if err:
                        if getattr(args, "json", False):
                            print(_json.dumps({"initialized": False, "release_id": args.release, "error": err}, indent=2))
                        else:
                            print(err)
                        return 1
            source_branch = sb
        sdk_hotfix_meta = None
        if "sdk" in targets:
            try:
                sdk_comps = P.normalize_sdk_component_inputs(
                    broker_version=getattr(args, "broker_version", None),
                    common_version=getattr(args, "common_version", None),
                    msal_version=getattr(args, "msal_version", None),
                )
            except ValueError as exc:
                if getattr(args, "json", False):
                    print(_json.dumps({"initialized": False, "release_id": args.release, "error": str(exc)}, indent=2))
                else:
                    print(str(exc))
                return 1
            sdk_overrides = {
                k: str(getattr(args, f"{k}_override", None) or "").strip()
                for k in ("broker", "common", "msal")
                if str(getattr(args, f"{k}_override", None) or "").strip()
            }
            raw_run_id = str(getattr(args, "sdk_run_id", None) or "").strip()
            if raw_run_id and not raw_run_id.isdigit():
                err = f"Invalid --sdk-run-id {raw_run_id!r}; expected a numeric ADO build ID."
                if getattr(args, "json", False):
                    print(_json.dumps({"initialized": False, "release_id": args.release, "error": err}, indent=2))
                else:
                    print(err)
                return 1
            if not raw_run_id and all(v == "skip" for v in sdk_comps.values()):
                err = (
                    "SDK hotfix requires at least one base version (--common-version, --msal-version, or "
                    "--broker-version), or an existing --sdk-run-id."
                )
                if getattr(args, "json", False):
                    print(_json.dumps({"initialized": False, "release_id": args.release, "error": err}, indent=2))
                else:
                    print(err)
                return 1
            # Fail fast if any specified SDK base release tag does not exist on GitHub/GHE.
            if not raw_run_id and any(v != "skip" for v in sdk_comps.values()):
                tag_fn = P.check_sdk_base_tag_exists
                is_live_pytest = (
                    bool(os.environ.get("PYTEST_CURRENT_TEST"))
                    and getattr(tag_fn, "__module__", "") == "tools.pipelines.sdk_hotfix"
                )
                if not is_live_pytest:
                    tags_ok, tag_errors = P.validate_sdk_base_versions_exist(
                        sdk_comps, check_fn=tag_fn, version_overrides=sdk_overrides
                    )
                    if not tags_ok:
                        err = " ".join(tag_errors)
                        if getattr(args, "json", False):
                            print(_json.dumps({"initialized": False, "release_id": args.release, "error": err}, indent=2))
                        else:
                            print(err)
                        return 1
            if getattr(args, "not_latest_release", False):
                is_latest = False
                is_latest_reason = "Explicitly set to older release (--not-latest-release)"
            elif getattr(args, "is_latest_release", False):
                is_latest = True
                is_latest_reason = "Explicitly set to latest release (--is-latest-release)"
            else:
                is_latest, is_latest_reason = P.infer_is_latest_release(sdk_comps)
            sdk_hotfix_meta = {
                "sdk_components": sdk_comps,
                "is_latest_release": is_latest,
                "is_latest_reason": is_latest_reason,
                **({"sdk_version_overrides": sdk_overrides} if sdk_overrides else {}),
                **({"sdk_hotfix_run_id": raw_run_id, "sdk_hotfix_attached_at_init": True} if raw_run_id else {}),
            }
    else:
        if explicit_ccd:
            as_of = C.parse_as_of(args) or schedule.today()
            chosen_ccd, err = schedule.validate_custom_release_date(explicit_ccd, as_of=as_of)
            if err:
                if getattr(args, "json", False):
                    print(_json.dumps({"initialized": False, "release_id": getattr(args, "release", None),
                                       "error": err}, indent=2))
                else:
                    print(err)
                return 1
            expected_month_rid = f"{chosen_ccd.year:04d}-{chosen_ccd.month:02d}"
            expected_date_rid = chosen_ccd.isoformat()
            if not getattr(args, "release", None):
                args.release = (
                    expected_month_rid
                    if targets == ["sdk", "authenticator"]
                    else _default_monthly_release_id(args.runs_root, expected_date_rid, targets)
                )
            else:
                rel_str = str(args.release).strip()
                valid_exact = rel_str in (expected_month_rid, expected_date_rid)
                valid_single_target = (
                    targets != ["sdk", "authenticator"]
                    and bool(_SAFE_RELEASE_SLUG.fullmatch(rel_str))
                    and (
                        rel_str.startswith(f"{expected_date_rid}-")
                        or rel_str.startswith(f"{expected_month_rid}-")
                    )
                )
                if not (valid_exact or valid_single_target):
                    msg = (f"Release id '{args.release}' does not match elected release date {expected_date_rid} "
                           f"(expected --release {expected_date_rid} or {expected_month_rid}).")
                    if getattr(args, "json", False):
                        print(_json.dumps({"initialized": False, "release_id": args.release, "error": msg}, indent=2))
                    else:
                        print(msg)
                    return 1
        elif not getattr(args, "release", None):
            msg = "Provide --release <YYYY-MM> or --ccd <YYYY-MM-DD>."
            if getattr(args, "json", False):
                print(_json.dumps({"initialized": False, "release_id": None, "error": msg}, indent=2))
            else:
                print(msg)
            return 1

    from orchestrator import environment as env_mod
    raw_prof = getattr(args, "profile", None)
    try:
        chosen_profile = (
            env_mod.validate_profile_name(raw_prof, config_path=args.config)
            if raw_prof
            else env_mod.active_profile_name(args.config)
        )
    except ValueError as exc:
        if getattr(args, "json", False):
            print(_json.dumps({"initialized": False, "release_id": getattr(args, "release", None),
                               "error": str(exc)}, indent=2))
        else:
            print(str(exc))
        return 1

    sp = C.state_path(args.runs_root, args.release)
    if os.path.exists(sp):
        message = f"Release {args.release} already exists at {sp}; initialization never replaces release history."
        if getattr(args, "json", False):
            print(_json.dumps({"initialized": False, "release_id": args.release,
                               "state_path": sp, "error": message}, indent=2))
        else:
            print(message)
        return 1
    st = ReleaseState(
        release_id=args.release,
        release_kind=release_kind,
        targets=list(targets),
        profile=chosen_profile,
    )

    # Release owner (the engineer running this release) — release metadata.
    # Priority: explicit --owner-email (skill can pass the richer profile) then
    # the signed-in az user. Never hardcoded.
    st.owner_email = (getattr(args, "owner_email", None) or checks.current_az_user())
    st.owner_name = getattr(args, "owner_name", None) or None
    owner_note = "" if st.owner_email else "  (couldn't resolve owner — set with set-owner)"

    # Capture the owner's timezone NOW (at init, on their interactive machine) and
    # persist it — so later headless automation runs, which may execute in a UTC process
    # context, still evaluate due-ness + fire_at_local on the OWNER's clock. Priority:
    # explicit --timezone, else auto-detect the local IANA zone; falls back to the
    # config/schedule.yaml default when neither is available.
    st.timezone = (getattr(args, "timezone", None) or schedule.detect_local_tz())
    tz_note = "" if st.timezone else "  (couldn't detect — using default)"

    elected, conflict, note = None, None, ""
    if release_kind == "hotfix":
        # Hotfix releases NEVER touch SDK Pipeline 3155 (Code Complete Calendar Checker).
        elected = chosen_ccd
        st.ccd = chosen_ccd.isoformat()
        st.ccd_source = "manual"
        st.ccd_conflict = None
        if "authenticator" in targets:
            st.hotfix = {
                "source_branch": source_branch,
                "branch_date": chosen_ccd.isoformat(),
            }
        else:
            st.hotfix = {}
        if sdk_hotfix_meta:
            st.hotfix.update(sdk_hotfix_meta)
    else:
        # CCD is canonically the 2nd Wednesday unless an explicit --ccd was elected at init.
        # Only SDK-targeted releases read/reconcile Pipeline 3155 (Code Complete Calendar Checker).
        has_sdk = "sdk" in targets
        src = C.ccd_source() if has_sdk else {}
        override = None
        if has_sdk and src.get("pipeline_id"):
            ok, val, detail = checks.read_pipeline_variable(
                src["org"], src["project"], src["pipeline_id"], src["override_variable"])
            if ok:
                override = val
            else:
                note = f"  (couldn't read pipeline override: {detail})"
        try:
            default_wed = schedule.default_ccd(args.release)
            elected = chosen_ccd or default_wed
            st.ccd = elected.isoformat()
            st.ccd_source = "default" if elected == default_wed else "manual"
            conflict = schedule.pipeline_conflict(args.release, override, st.ccd) if has_sdk else None
            st.ccd_conflict = conflict.isoformat() if conflict else None
        except (ValueError, IndexError):
            elected, conflict = None, None
            note = "  (release id isn't YYYY-MM — CCD not set; use set-ccd)"
    # Release label directly matches the calendar month of the elected release date (no +1 offset).
    st.target_month = schedule.default_target_month(args.release, st.ccd)
    from orchestrator.engine import Orchestrator
    # Load configured step_defaults (empty in shipped test & prod; populated only if local overrides exist).
    orch = Orchestrator(args.config, st)
    st.save(sp)
    C.bind_automation_registry(orch, args.runs_root)

    C.elog(args.runs_root, args.release).log(
        "release_started", forced=bool(args.force),
        release_kind=st.release_kind, targets=list(st.targets),
        profile=st.profile,
        ccd=st.ccd, ccd_source=st.ccd_source, ccd_conflict=st.ccd_conflict,
        owner=st.owner_email, timezone=st.timezone)
    checklist_command = f"checklist --release {args.release} --attest-prompt --json"
    initialized_report = orch.status_report()
    if getattr(args, "json", False):
        from orchestrator.commands.automation import drainer_setup_hint
        drainer_hint = drainer_setup_hint(args.runs_root, args.release, args.config, st)
        followup = C.guided_followup(orch, initialized_report)
        compact_wd = dict(followup.get("work_dispatch") or {})
        compact_wd.pop("readiness_dispatch", None)
        followup["work_dispatch"] = compact_wd
        init_payload = {
            "status": "done", "summary": "Release context initialized; no phase work or approval has run.",
            "initialized": True, "release_id": st.release_id, "state_path": sp,
            "release_kind": st.release_kind,
            "targets": list(st.targets),
            "hotfix": st.hotfix,
            "active_profile": initialized_report.get("active_profile"),
            "step_defaults_keys": initialized_report.get("step_defaults_keys", []),
            "owner_email": st.owner_email, "owner_name": st.owner_name,
            "timezone": st.timezone or schedule.DEFAULT_TZ,
            "ccd": st.ccd, "ccd_source": st.ccd_source, "ccd_conflict": st.ccd_conflict,
            "target_month": st.target_month,
            "target_month_label": schedule.target_month_label(st),
            "phase0_open": (
                None if release_kind == "hotfix"
                else (schedule.anchor_date(elected, "CCD-7").isoformat() if elected else None)
            ),
            "readiness_signed": orch.gate.signed,
            "readiness_dispatch": orch.gate.checklist()["dispatch"],
            "next_action": initialized_report["work_dispatch"]["next_action"],
            "checklist_command": checklist_command,
            **followup,
        }
        if drainer_hint is not None:
            init_payload["drainer_setup"] = drainer_hint
        print(_json.dumps(init_payload, indent=2))
        return 0
    owner_line = f"  Owner: {st.owner_name + ' ' if st.owner_name else ''}{st.owner_email or '(unresolved)'}{owner_note}"
    tz_line = f"  Timezone: {st.timezone or schedule.DEFAULT_TZ}{tz_note}"
    if st.ccd:
        opens = schedule.anchor_date(elected, "CCD-7").isoformat()
        tm_label = schedule.target_month_label(st)
        ccd_desc = "2nd Wednesday" if st.ccd_source == "default" else "custom date"
        lines = [f"Initialized release {args.release}.", f"  state: {sp}", owner_line, tz_line,
                 f"  Code Complete Date: {st.ccd} ({ccd_desc}){note}",
                 f"  Release label: {tm_label or '(unresolved)'} release "
                 f"(matches calendar month of elected release date)",
                 f"  Phase 0 (Pre-flight) opens {opens} (CCD-7). Scheduled phase work waits until then."]
        if conflict:
            lines.append(f"  ⚠ Pipeline override is {conflict.isoformat()}, which differs from "
                         f"{st.ccd}. Confirm which is the real CCD before proceeding.")
        print("\n".join(lines))
    else:
        print(f"Initialized release {args.release}.\n  state: {sp}\n{owner_line}\n{tz_line}\n{note}")
    print(
        f"  Next required readiness: `{checklist_command}`. "
        "No phase work or release approval has run.")
    print(render.work_followup(initialized_report["work_dispatch"]))
    return 0


def cmd_list(args):
    """List discovered releases (none/one/many). --json for the skill."""
    res = discovery.resolve(
        args.runs_root, getattr(args, "release", None), args.config)
    if args.json:
        print(_json.dumps(res, indent=2))
        return 0
    all_ = res["all"]
    if res["resolution"] == "none":
        if getattr(args, "release", None):
            print(f"No release '{args.release}' found. Start one with:  init --release {args.release}")
        else:
            print("No active release on this machine. Start one with:  init --release <YYYY-MM>")
        return 0
    print(f"Found {len(all_)} release(s):")
    for r in all_:
        mark = "->" if r is res["release"] else "  "
        print(f"  {mark} {r['release_id']}  [{r['status']}]  updated {r['updated_at']}")
    if res["resolution"] == "ambiguous":
        print(f"\nMultiple releases found — assuming most recent: {res['release']['release_id']} "
              f"(confirm before acting).")
    return 0


def _compact_cli_report(report: dict) -> dict:
    """Slim duplicate/static fields from CLI JSON snapshots (`status --json`, `next --json`)
    and keep multi-line output comfortably below 20 KB inline tool limits."""
    out = dict(report)
    out.pop("active_phase", None)
    if not out.get("blocked"):
        out.pop("blocked_message", None)
    if out.get("readiness_signed") and isinstance(out.get("readiness"), dict):
        r = out["readiness"]
        out["readiness"] = {
            "signed": True,
            "signed_at": r.get("signed_at"),
            "blocked": r.get("blocked", False),
            "blocked_items": r.get("blocked_items", []),
            "all_satisfied": r.get("all_satisfied", True),
            "dispatch": r.get("dispatch"),
        }
    return out


def cmd_status(args):
    st, orch = C.load_orch(args.runs_root, args.release, args.config, C.parse_as_of(args))
    rep = orch.status_report()
    holds = getattr(args, "hold_step", None)
    if holds and not getattr(args, "handoff", False):
        raise ValueError("--hold-step requires --handoff; it never completes or changes a step")
    if getattr(args, "handoff", False):
        from orchestrator.dispatch import handoff_plan
        rep["work_dispatch"] = handoff_plan(rep["work_dispatch"], holds)
    rep = decorate_handoff_contract(rep)
    code = 2 if getattr(args, "handoff", False) and not rep["work_dispatch"]["may_return_to_user"] else 0
    if getattr(args, "json", False):
        print(_json.dumps(_compact_cli_report(rep), indent=2))
        return code
    display = render.status_view(rep) if getattr(args, "details", False) else render.status_brief(rep)
    print(display)
    return code


def cmd_next(args):
    as_of = C.parse_as_of(args)
    st, orch = C.load_orch(args.runs_root, args.release, args.config, as_of)
    pending_only = getattr(args, "pending_only", True)
    actions = orch.run_until_gate(pending_only=pending_only)
    C.save_state(st, args.runs_root, args.release)   # persist BEFORE any display
    C.log_actions(C.elog(args.runs_root, args.release), actions, state=st)
    delivered = []
    if getattr(args, "deliver", False) and as_of is None:
        from orchestrator.commands.deliver_cmd import drain_auto_notifications

        while True:
            batch = drain_auto_notifications(args.runs_root, args.release, args.config)
            delivered.extend(batch)
            st, orch = C.load_orch(args.runs_root, args.release, args.config)
            if not any(item.get("status") == "done" for item in batch):
                break
            more = orch.run_until_gate(pending_only=pending_only)
            if more:
                actions.extend(more)
                C.save_state(st, args.runs_root, args.release)
                C.log_actions(C.elog(args.runs_root, args.release), more, state=st)
            else:
                break
    if getattr(args, "json", False):
        # Advance, then emit the same report as `status --json` (carries external_pending) so a
        # caller can advance + read the pending external steps in ONE call.
        report = _compact_cli_report(decorate_handoff_contract(orch.status_report()))
        if delivered:
            report["delivered_notifications"] = delivered
        print(_json.dumps(report, indent=2))
        return 0
    C.emit(args.runs_root, args.release, C.advance_block(actions, orch), kind="advance",
           log_text=C.advance_log_summary(actions))
    return 0


def cmd_approve(args):
    st, orch = C.load_orch(args.runs_root, args.release, args.config, C.parse_as_of(args))
    selection = orch.scheduling()
    hold = selection.focus_hold
    if hold and hold.kind == "gate":
        definition = selection.step(hold.phase_id, hold.step_id).definition
        approval_command = definition.approval_command if definition else None
        if approval_command:
            msg = (
                f"Gate {hold.phase_id}/{hold.step_id} requires external approval; "
                "ask the AI agent to perform the approval flow."
            )
            if getattr(args, "json", False):
                print(_json.dumps({"status": "needs_input", "summary": msg,
                                   "approval_command": approval_command,
                                   "permission_to_execute": False, "permission_to_send": False}, indent=2))
            else:
                print(msg)
            return 1
    act = orch.approve_gate(
        args.comment or "",
        override_threshold=bool(getattr(args, "override_threshold", False)),
    )
    if act.kind == "idle":
        if getattr(args, "json", False):
            print(_json.dumps({"status": "needs_input", "summary": act.message,
                               "permission_to_execute": False, "permission_to_send": False}, indent=2))
        else:
            print(act.message)
        return 1
    st.touch_owner_interaction()
    C.save_state(st, args.runs_root, args.release)
    el = C.elog(args.runs_root, args.release)
    el.log("gate_approved", phase=act.phase, step=act.step, driver=args.comment or None)
    if getattr(args, "json", False):
        print(_json.dumps({"status": "done", "summary": act.message, "approved": True,
                           "phase": act.phase, "step": act.step,
                           "permission_to_execute": False, "permission_to_send": False,
                           **C.guided_followup(orch)}, indent=2))
    else:
        C.emit(args.runs_root, args.release, act.message, kind="approval")
    return 0


def cmd_deny(args):
    st, orch = C.load_orch(args.runs_root, args.release, args.config, C.parse_as_of(args))
    act = orch.deny_gate(args.comment or "")
    if act.kind != "idle":
        st.touch_owner_interaction()
        C.elog(args.runs_root, args.release).log(
            "gate_denied", phase=act.phase, step=act.step, driver=args.comment or None)
    C.save_state(st, args.runs_root, args.release)
    if getattr(args, "json", False):
        if act.kind == "idle":
            print(_json.dumps({"status": "needs_input", "summary": act.message,
                               "permission_to_execute": False, "permission_to_send": False}, indent=2))
            return 1
        print(_json.dumps({"status": "done", "summary": act.message, "denied": True,
                           "phase": act.phase, "step": act.step,
                           "permission_to_execute": False, "permission_to_send": False,
                           **C.guided_followup(orch)}, indent=2))
        return 0
    C.emit(args.runs_root, args.release,
           f"  {act.message}\n\n" + render.status_view(orch.status_report()), kind="deny",
           log_text=act.message)
    return 0


def cmd_done(args):
    """Record one human result without starting unrelated work."""
    st, orch = C.load_orch(args.runs_root, args.release, args.config, C.parse_as_of(args))
    act = orch.complete_step(getattr(args, "phase", None), getattr(args, "step", None), args.note or "")
    if act.kind not in ("ran", "recorded"):
        msg = act.message
        if "done is only for human non-gate actions" in msg and getattr(args, "phase", None) and getattr(args, "step", None):
            msg += (
                f" To mark an automated/external step completed manually, run: "
                f"`complete-manually --release {args.release} --phase {args.phase} "
                f"--step {args.step} --note \"{args.note or 'Completed manually'}\"` "
                f"(or `skip --release {args.release} --phase {args.phase} --step {args.step} --reason \"...\"`)."
            )
        if getattr(args, "json", False):
            print(_json.dumps({"status": "failed", "summary": msg,
                               "permission_to_execute": False}))
        else:
            print(msg)
        return 1
    st.touch_owner_interaction()
    el = C.elog(args.runs_root, args.release)
    el.log("fact_recorded" if act.kind == "recorded" else "reminder_done",
           phase=act.phase, step=act.step, driver=args.note or None)
    C.save_state(st, args.runs_root, args.release)
    if getattr(args, "json", False):
        print(_json.dumps({"status": "needs_input" if act.kind == "recorded" else "done",
                           "summary": act.message, "recorded": True,
                           "phase": act.phase, "step": act.step,
                           "verification": "unverified" if act.kind == "recorded" else "owner_attested",
                           "permission_to_execute": False,
                           **C.guided_followup(orch)}, indent=2))
    else:
        C.emit(args.runs_root, args.release, act.message, kind="record_result")
    return 0


def cmd_skip(args):
    st, orch = C.load_orch(args.runs_root, args.release, args.config)
    act = orch.skip_step(
        args.phase, args.step, args.reason or "",
        confirmed_by=getattr(args, "confirmed_by", None) or st.owner_email,
        prior_writer_stopped=True,
    )
    if act.kind == "idle":            # rejected (no reason / bad step) — nothing changed
        if getattr(args, "json", False):
            print(_json.dumps({"status": "needs_input", "summary": act.message,
                               "permission_to_execute": False, "permission_to_send": False}, indent=2))
        else:
            print(act.message)
        return 1
    st.touch_owner_interaction()
    el = C.elog(args.runs_root, args.release)
    el.log("step_skipped", phase=args.phase, step=args.step, driver=args.reason)
    C.save_state(st, args.runs_root, args.release)
    if getattr(args, "json", False):
        print(_json.dumps({"status": "done", "summary": act.message, "verification": "waived",
                           "permission_to_execute": False, "permission_to_send": False,
                           **C.guided_followup(orch)}, indent=2))
    else:
        C.emit(args.runs_root, args.release, act.message, kind="override")
    return 0


def cmd_complete_manually(args):
    st, orch = C.load_orch(args.runs_root, args.release, args.config)
    result = {}
    if args.result_file:
        with open(args.result_file, encoding="utf-8") as fh:
            result = _json.load(fh)
    if not isinstance(result, dict) or set(result) - {"outputs", "links"}:
        raise ValueError("Manual result file accepts only outputs and links; these are not provider receipts")
    if not isinstance(result.get("links", []), list):
        raise ValueError("Manual result links must be a list")
    links = result.get("links", []) + [
        {"name": "Owner-attested manual result", "url": url} for url in args.evidence]
    transition = orch.complete_manually(
        args.phase, args.step, note=args.note, confirmed_by=args.confirmed_by or st.owner_email,
        links=links, outputs=result.get("outputs", {}),
        prior_writer_stopped=True,
    )
    if not transition.changed:
        raise ValueError(transition.message)
    st.touch_owner_interaction()
    C.save_state(st, args.runs_root, args.release)
    C.elog(args.runs_root, args.release).log(
        "task_completed_manually", phase=args.phase, step=args.step, driver=args.note)
    print(_json.dumps({"status": "done", "summary": transition.message,
                       "verification": "owner_attested", "machine_verified": False,
                       "phase": args.phase, "step": args.step, "links": links,
                       "permission_to_execute": False, "permission_to_send": False,
                       **C.guided_followup(orch)}, indent=2))
    return 0


def cmd_halt(args):
    st, orch = C.load_orch(args.runs_root, args.release, args.config)
    act = orch.halt(args.reason or "")
    if act.kind == "idle":
        if getattr(args, "json", False):
            print(_json.dumps({"status": "needs_input", "summary": act.message,
                               "permission_to_execute": False, "permission_to_send": False}, indent=2))
        else:
            print(act.message)
        return 1
    C.save_state(st, args.runs_root, args.release)
    C.elog(args.runs_root, args.release).log("release_halted", driver=args.reason)
    if getattr(args, "json", False):
        print(_json.dumps({"status": "done", "summary": act.message, "halted": True,
                           "reason": args.reason,
                           "permission_to_execute": False, "permission_to_send": False,
                           **C.guided_followup(orch)}, indent=2))
        return 0
    C.emit(args.runs_root, args.release, act.message, kind="override")
    return 0


def cmd_resume(args):
    st, orch = C.load_orch(args.runs_root, args.release, args.config, C.parse_as_of(args))
    was_halted = bool(st.halt)
    act = orch.resume(args.reason or "")
    if not was_halted:
        if getattr(args, "json", False):
            print(_json.dumps({"status": "needs_input", "summary": act.message,
                               "permission_to_execute": False, "permission_to_send": False}, indent=2))
            return 1
    if not getattr(args, "no_pipeline_check", False):
        C.refresh_conflict(st)
    C.save_state(st, args.runs_root, args.release)
    C.elog(args.runs_root, args.release).log("release_resumed", driver=args.reason or None)
    if getattr(args, "json", False):
        print(_json.dumps({"status": "done", "summary": act.message, "halted": False,
                           "ccd_conflict": st.ccd_conflict,
                           "permission_to_execute": False, "permission_to_send": False,
                           **C.guided_followup(orch)}, indent=2))
        return 0
    tail = ""
    if st.ccd_conflict:
        tail = (f"\n  ⚠ Pipeline override {st.ccd_conflict} differs from CCD {st.ccd} — "
                f"confirm which is correct (see status).")
    C.emit(args.runs_root, args.release,
           act.message + tail + "\n\n" + render.status_view(orch.status_report()), kind="override")
    return 0


def register(sub):
    inspect = sub.add_parser("inspect-state", help="Inspect state/version metadata without loading or advancing it")
    inspect.add_argument("--release", required=True)
    inspect.add_argument("--json", action="store_true")
    inspect.set_defaults(func=cmd_inspect_state)

    i = sub.add_parser("init", help="Start a new release run")
    i.add_argument("--release", required=False, default=None,
                   help="Release ID (YYYY-MM / YYYY-MM-DD for monthly, or YYYY-MM-DD-hotfix / slug for hotfix)")
    i.add_argument("--kind", choices=("monthly", "hotfix"), default="monthly",
                   help="Release kind: 'monthly' (default) or 'hotfix'")
    i.add_argument("--target", action="append", dest="targets", choices=("sdk", "authenticator"), default=None,
                   help="Release target (repeatable): 'sdk' and/or 'authenticator'")
    i.add_argument("--source-branch", dest="source_branch", default=None,
                   help="Source Authenticator release branch for hotfix (e.g. release/2026/11/11; auto-discovered if omitted)")
    i.add_argument("--broker-version", dest="broker_version", default="skip",
                   help="SDK hotfix base Broker version to patch (e.g. 16.8.0 or 'skip')")
    i.add_argument("--common-version", dest="common_version", default="skip",
                   help="SDK hotfix base Common version to patch (non-'skip' cascades to Broker and MSAL)")
    i.add_argument("--msal-version", dest="msal_version", default="skip",
                   help="SDK hotfix base MSAL version to patch (e.g. 8.7.0 or 'skip')")
    i.add_argument("--is-latest-release", dest="is_latest_release", action="store_true",
                   help="Force isLatestRelease=true on #3033 (auto-detected from changelogs by default)")
    i.add_argument("--not-latest-release", dest="not_latest_release", action="store_true",
                   help="Force isLatestRelease=false on #3033 (auto-detected from changelogs by default)")
    i.add_argument("--sdk-run-id", dest="sdk_run_id", default=None,
                   help="Attach an already-queued Engineering #3033 SDK hotfix build ID instead of queueing a new run")
    i.add_argument("--broker-override", dest="broker_override", default=None,
                   help="Optional broker.hotfix.version override variable for #3033")
    i.add_argument("--common-override", dest="common_override", default=None,
                   help="Optional common.hotfix.version override variable for #3033")
    i.add_argument("--msal-override", dest="msal_override", default=None,
                   help="Optional msal.hotfix.version override variable for #3033")
    i.add_argument("--ccd", default=None,
                   help="Elected release/Code Complete Date as YYYY-MM-DD (default: 2nd Wednesday for monthly; today for hotfix)")
    i.add_argument("--date", default=None,
                   help="Alias for --ccd when initializing a hotfix (YYYY-MM-DD)")
    i.add_argument("--as-of", dest="as_of", default="",
                   help="Simulated clock YYYY-MM-DD for date validation (default: today)")
    i.add_argument("--json", action="store_true",
                   help="Print initialization metadata and the immediate readiness handoff as JSON")
    i.add_argument("--force", action="store_true")
    i.add_argument("--profile", default=None,
                   help="Per-release delivery/artifact profile ('test' or 'prod'; defaults to active_profile in environment.yaml)")
    i.add_argument("--owner-email", default=None, help="Release owner email (default: signed-in az user)")
    i.add_argument("--owner-name", default=None, help="Release owner display name (optional)")
    i.add_argument("--timezone", default=None,
                   help="Owner IANA timezone (default: auto-detected from this machine, e.g. America/Los_Angeles)")
    i.set_defaults(func=cmd_init)

    l = sub.add_parser("list", help="Discover releases (none/one/many)")
    l.add_argument("--release", required=False, default=None)
    l.add_argument("--json", action="store_true")
    l.set_defaults(func=cmd_list)

    s = sub.add_parser("status", help="Show the run-state brief")
    s.add_argument("--release", required=True)
    s.add_argument("--as-of", default=None, help="Simulated clock (YYYY-MM-DD); default today")
    s.add_argument("--json", action="store_true")
    s.add_argument("--details", action="store_true", help="Show the full phase map and checklist")
    s.add_argument("--handoff", action="store_true",
                   help="Refuse returning to the owner (exit 2) while independent work remains executable")
    s.add_argument("--hold-step", action="append",
                   help="With --handoff only: queued phase.step=actual input/consent/recovery reason; no state changes or permission")
    s.add_argument("--no-pipeline-check", action="store_true",
                   help="Skip re-reading the pipeline to detect CCD drift (faster/offline).")
    s.set_defaults(func=cmd_status)

    n = sub.add_parser("next", help="Advance until the next gate / completion")
    n.add_argument("--release", required=True)
    n.add_argument("--as-of", default=None, help="Simulated clock (YYYY-MM-DD); default today")
    n.add_argument("--json", action="store_true",
                   help="After advancing, print the status report as JSON (carries external_pending).")
    n.add_argument("--pending-only", action="store_true",
                   help="Drain fresh work without automatically retrying failed, owned or in-flight steps")
    n.add_argument("--retry", action="store_false", dest="pending_only",
                   help="Explicitly retry failed reads and reconcile in-flight operations once")
    n.add_argument("--deliver", action="store_true",
                   help="Also deliver all eligible requires_approval=false notifications in Python via Agency MCP")
    n.set_defaults(pending_only=True)
    n.set_defaults(func=cmd_next)

    a = sub.add_parser("approve", help="Approve the current holding gate, continue")
    a.add_argument("--release", required=True)
    a.add_argument("--as-of", default=None, help="Simulated clock (YYYY-MM-DD); default today")
    a.add_argument("--comment", default="")
    a.add_argument(
        "--override-threshold",
        action="store_true",
        help="Explicitly override a sub-90%% UI leg at build_verify.rc_report_gate (requires --comment)",
    )
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_approve)

    d = sub.add_parser("deny", help="Deny the current holding gate")
    d.add_argument("--release", required=True)
    d.add_argument("--as-of", default=None, help="Simulated clock (YYYY-MM-DD); default today")
    d.add_argument("--comment", default="")
    d.add_argument("--json", action="store_true")
    d.set_defaults(func=cmd_deny)

    dn = sub.add_parser("done", aliases=["record-fact"],
                       help="Record a human or manual-only result without advancing other work")
    dn.add_argument("--release", required=True)
    dn.add_argument("--as-of", default=None, help="Simulated clock (YYYY-MM-DD); default today")
    dn.add_argument("--phase", default=None, help="Defaults to the current holding step")
    dn.add_argument("--step", default=None)
    dn.add_argument("--note", default="", help="Optional note (audited)")
    dn.add_argument("--json", action="store_true")
    dn.set_defaults(func=cmd_done)

    # ---- manual overrides ----
    sk = sub.add_parser("skip", help="Waive any non-gate task, including blocked/out-of-order work")
    sk.add_argument("--release", required=True)
    sk.add_argument("--phase", required=True)
    sk.add_argument("--step", required=True)
    sk.add_argument("--reason", required=True, help="Why (audit — required)")
    sk.add_argument("--confirmed-by", help="Confirming release owner; defaults to the configured owner")
    sk.add_argument("--prior-writer-stopped", action="store_true")
    sk.add_argument("--json", action="store_true")
    sk.set_defaults(func=cmd_skip)

    manual = sub.add_parser("complete-manually", help="Record owner-attested completion of any non-gate task")
    manual.add_argument("--release", required=True)
    manual.add_argument("--phase", required=True)
    manual.add_argument("--step", required=True)
    manual.add_argument("--note", required=True, help="What the owner completed and its release applicability")
    manual.add_argument("--confirmed-by", help="Confirming release owner; defaults to the configured owner")
    manual.add_argument("--evidence", action="append", default=[], help="Credential-free HTTPS evidence URL")
    manual.add_argument("--result-file", help="Optional owner-provided outputs and links JSON")
    manual.add_argument("--prior-writer-stopped", action="store_true")
    manual.add_argument("--json", action="store_true")
    manual.set_defaults(func=cmd_complete_manually)

    ht = sub.add_parser("halt", help="Emergency hold — nothing advances until resume (reason REQUIRED)")
    ht.add_argument("--release", required=True)
    ht.add_argument("--reason", required=True, help="Why (audit — required)")
    ht.add_argument("--json", action="store_true")
    ht.set_defaults(func=cmd_halt)

    rs = sub.add_parser("resume", help="Clear an emergency halt")
    rs.add_argument("--release", required=True)
    rs.add_argument("--as-of", default=None, help="Simulated clock (YYYY-MM-DD); default today")
    rs.add_argument("--no-pipeline-check", action="store_true", help="Skip CCD-drift check")
    rs.add_argument("--reason", default="", help="Why (optional)")
    rs.add_argument("--json", action="store_true")
    rs.set_defaults(func=cmd_resume)


def cmd_inspect_state(args):
    from orchestrator.state import SCHEMA_VERSION

    with open(C.state_path(args.runs_root, args.release), encoding="utf-8-sig") as stream:
        data = _json.load(stream)
    if not isinstance(data, dict):
        raise ValueError("Release state must be a JSON object")
    supported = data.get("schema_version") == SCHEMA_VERSION
    print(_json.dumps({
        "status": "done" if supported else "needs_input",
        "release_id": data.get("release_id"), "schema_version": data.get("schema_version"),
        "supported": supported,
        "required_schema": SCHEMA_VERSION,
        "step_count": len(data["steps"]) if isinstance(data.get("steps"), dict) else None,
        "permission_to_execute": False, "permission_to_send": False,
        "summary": ("Metadata inspected; no state or provider changes."
                    if supported else "Unsupported run. This standard does not migrate old releases; retain the original bundle."),
    }, indent=2))
    return 0
