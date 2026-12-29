# Copyright (c) Microsoft Corporation. All rights reserved.
"""Warm JSON-RPC stdio worker + single-shot JSON API for `release-agent/console`.

Provides a fast, zero-LLM-token control plane for the local-first Release Console PWA:
  * Single-shot: `python -m orchestrator.cli console-rpc --op snapshot --release 2026-12`
  * Persistent stdio: `python -m orchestrator.cli console-rpc --stdio`

All mutating operations acquire the release file lock (`C.state_lock`) and return
structured JSON alongside an up-to-date `board_snapshot` when applicable.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
from typing import Any

from orchestrator import automations as auto_plan
from orchestrator import board_view
from orchestrator import cli_common as C
from orchestrator import discovery
from orchestrator import drain as drain_mod
from orchestrator import environment as env_mod
from orchestrator import schedule


def _invoke_cli_json(argv: list[str]) -> tuple[int, dict[str, Any]]:
    """Run an internal CLI verb in-process while capturing stdout/stderr safely."""
    from orchestrator import cli as cli_mod

    out_buf = io.StringIO()
    err_buf = io.StringIO()
    with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
        try:
            code = int(cli_mod.main(argv) or 0)
        except SystemExit as exc:
            code = int(exc.code) if isinstance(exc.code, int) else 1
    raw = out_buf.getvalue().strip()
    err_txt = err_buf.getvalue().strip()
    parsed: dict[str, Any] = {}
    if raw:
        try:
            val = json.loads(raw)
            parsed = val if isinstance(val, dict) else {"result": val}
        except json.JSONDecodeError:
            parsed = {"message": raw}
    if err_txt and "error" not in parsed:
        parsed["stderr"] = err_txt
    if code != 0 and "error" not in parsed:
        parsed["error"] = parsed.get("summary") or parsed.get("message") or err_txt or f"Command exited with {code}"
    return code, parsed


def _has_ready_auto_work(runs_root: str, config_path: str, release: str) -> bool:
    """Return True only if the frontier phase currently has pending `auto_*` steps ready to drain."""
    st, orch = C.load_orch(runs_root, release, config_path)
    if st.halt or st.cancellation or not orch.gate.signed:
        return False
    selection = orch.scheduling()
    if not selection.frontier or not selection.phase(selection.frontier.id).due:
        return False
    for s_ready in selection.steps:
        step = s_ready.definition
        if (
            step.phase_id == selection.frontier.id
            and not s_ready.complete
            and s_ready.prerequisites_met
            and s_ready.time_ready
            and step.family == "auto"
            and st.get_step(step.phase_id, step.id).status == "pending"
        ):
            return True
    return False


def _run_drain_with_finalize(
    base_flags: list[str],
    release: str,
    *,
    deliver: bool = True,
    scheduled: bool = False,
) -> tuple[int, dict[str, Any]]:
    trigger_val = "scheduled" if scheduled else "interactive"
    argv = [*base_flags, "drain", "--release", release, "--trigger", trigger_val, "--json"]
    if deliver:
        argv.append("--deliver")
    if scheduled:
        argv.insert(0, "--scheduled")
    code, out = _invoke_cli_json(argv)
    if code == 0 and isinstance(out, dict) and out.get("status") == "awaiting_host_work" and out.get("run_id"):
        fin_argv = [
            *base_flags, "drain", "--release", release,
            "--trigger", trigger_val,
            "--finalize-run", str(out["run_id"]), "--json",
        ]
        if deliver:
            fin_argv.append("--deliver")
        if scheduled:
            fin_argv.insert(0, "--scheduled")
        fin_code, fin_out = _invoke_cli_json(fin_argv)
        if fin_code == 0 and isinstance(fin_out, dict):
            out = fin_out
        code = fin_code
    return code, out


def _extract_notification_summary(out: dict) -> dict | None:
    """Extract a clean, generic human-readable summary from any `step-action` notification payload."""
    if not isinstance(out, dict):
        return None
    payload = out.get("payload") if isinstance(out.get("payload"), dict) else {}
    delivery_obj = out.get("delivery") if isinstance(out.get("delivery"), dict) else {}
    desc = delivery_obj.get("descriptor") if isinstance(delivery_obj.get("descriptor"), dict) else {}
    eff_payload = desc.get("payload") if isinstance(desc.get("payload"), dict) else payload
    if not eff_payload and not out.get("summary"):
        return None
    raw_recips = (
        eff_payload.get("attendees")
        or eff_payload.get("to")
        or ([eff_payload["chatId"]] if eff_payload.get("chatId") else [])
    )
    recips = [str(r) for r in raw_recips] if isinstance(raw_recips, list) else ([str(raw_recips)] if raw_recips else [])
    body = str(eff_payload.get("body") or eff_payload.get("content") or "")
    is_html = "<div" in body or "<p" in body or "<table" in body or "<br" in body or "<ul" in body
    return {
        "tool": str(desc.get("tool") or out.get("tool") or ""),
        "subject": str(eff_payload.get("subject") or eff_payload.get("title") or out.get("summary") or ""),
        "recipients": recips,
        "start": str(eff_payload.get("start") or ""),
        "end": str(eff_payload.get("end") or ""),
        "timezone": str(eff_payload.get("time_zone") or eff_payload.get("timeZone") or ""),
        "html_body": body if is_html else "",
        "text_body": "" if is_html else body,
        "summary": str(out.get("summary") or out.get("note") or ""),
    }


def _extract_write_summary(out: dict) -> dict | None:
    """Extract a clean, generic human-readable summary from any `WritePlan` preview envelope."""
    plan = out.get("plan") if isinstance(out, dict) and isinstance(out.get("plan"), dict) else None
    if not plan:
        return None
    ops_out = []
    for op in (plan.get("operations") or []):
        if not isinstance(op, dict):
            continue
        target = op.get("target") if isinstance(op.get("target"), dict) else {}
        content = op.get("content") if isinstance(op.get("content"), dict) else {}
        label_parts = []
        for k in ("stage_name", "stage", "repo", "repository", "path", "plan_id", "build_id", "run_id"):
            val = content.get(k) if content.get(k) is not None else target.get(k)
            if val is not None and str(val).strip():
                label_parts.append(f"{k}={val}")
        ops_out.append({
            "kind": str(op.get("kind") or "operation"),
            "detail": " · ".join(label_parts) if label_parts else ", ".join(f"{k}={v}" for k, v in list(target.items())[:4]),
        })
    params = plan.get("parameters") if isinstance(plan.get("parameters"), dict) else {}
    return {
        "command": str(plan.get("command") or ""),
        "operations_count": len(ops_out),
        "operations": ops_out,
        "parameters": {k: v for k, v in params.items() if v not in (None, "", [], {}) and k != "roster_file"},
    }


def _gate_is_signed(runs_root: str, config_path: str, release: str) -> bool:
    try:
        _, orch = C.load_orch(runs_root, release, config_path)
        return bool(orch.gate.signed)
    except Exception:  # noqa: BLE001
        return False


def _refresh_rc_report_html_in_place(runs_root: str, release: str, config_path: str) -> None:
    """Re-render and persist the RC HTML report in-place after AI triage without invalidating rc_report_gate."""
    from orchestrator import diagnosis as diag_mod
    from steps.build_verify import rc_report as R

    try:
        with C.state_lock(runs_root, release):
            st, orch = C.load_orch(runs_root, release, config_path)
            gen_rec = st.get_step("build_verify", "rc_report_generate")
            if gen_rec.status != "done":
                return
            ctx = orch.context("build_verify", "rc_report_generate")
            composed = R.compose_full_rc_report(ctx)
            rc_num = composed["rc"]
            abs_path, report_url = R.write_rc_report_file(
                st.release_id, rc_num, composed["standalone_html"]
            )
            diag_mod.record_rc_report_artifact(
                runs_root,
                release,
                config_path,
                rc_num=rc_num,
                subject=composed["subject"],
                report_path=abs_path,
                report_url=report_url,
                lineage=composed["lineage"],
            )
    except Exception as exc:
        try:
            sys.stderr.write(f"[progress:warn] Could not refresh RC HTML report in-place: {exc}\n")
            sys.stderr.flush()
        except Exception:
            pass


_HOTFIX_BRANCH_CACHE: dict[str, Any] = {"ts": 0.0, "branches": []}
_HOTFIX_SDK_VERSIONS_CACHE: dict[str, Any] = {"ts": 0.0, "patchable": {}, "trains": []}


def _hotfix_defaults() -> dict[str, Any]:
    """Best-effort hotfix form defaults (today's date + recent Authenticator release/* branches)."""
    import time as _time
    from tools import pipelines as P

    today_iso = schedule.now_local(schedule.get_tz(schedule.detect_local_tz())).date().isoformat()
    branches: list[dict[str, Any]] = []
    fn = P.list_auth_release_branches
    is_live_under_pytest = (
        bool(os.environ.get("PYTEST_CURRENT_TEST"))
        and getattr(fn, "__module__", "") == "tools.pipelines.auth_app"
    )
    if not is_live_under_pytest:
        now_t = _time.monotonic()
        if now_t - float(_HOTFIX_BRANCH_CACHE.get("ts") or 0.0) < 300.0 and _HOTFIX_BRANCH_CACHE.get("branches"):
            branches = list(_HOTFIX_BRANCH_CACHE["branches"])
        else:
            try:
                ok, found, _ = fn(top=10, timeout=25)
                if ok and isinstance(found, list):
                    branches = [dict(item) for item in found if isinstance(item, dict) and item.get("branch")]
                    if not os.environ.get("PYTEST_CURRENT_TEST"):
                        _HOTFIX_BRANCH_CACHE["ts"] = now_t
                        _HOTFIX_BRANCH_CACHE["branches"] = list(branches)
            except Exception:  # noqa: BLE001
                branches = []
    preferred = next((b for b in branches if b.get("tag")), branches[0] if branches else None)
    source_branch = str(preferred["branch"]) if preferred else ""
    recent_items = [
        {
            "branch": str(b["branch"]),
            "tag": str(b["tag"]) if b.get("tag") else None,
            "commit": str(b.get("commit") or ""),
            "url": str(b.get("url") or ""),
        }
        for b in branches[:10]
    ]
    sdk_trains: list[dict[str, Any]] = []
    latest_sdk: dict[str, str | None] = {}
    try:
        now_t2 = _time.monotonic()
        use_live_feed = not bool(os.environ.get("PYTEST_CURRENT_TEST"))
        if (
            use_live_feed
            and now_t2 - float(_HOTFIX_SDK_VERSIONS_CACHE.get("ts") or 0.0) < 300.0
            and _HOTFIX_SDK_VERSIONS_CACHE.get("trains")
        ):
            sdk_trains = list(_HOTFIX_SDK_VERSIONS_CACHE["trains"])
        else:
            sdk_trains = P.discover_sdk_release_trains(include_live_feed=use_live_feed)
            if use_live_feed and sdk_trains:
                _HOTFIX_SDK_VERSIONS_CACHE["ts"] = now_t2
                _HOTFIX_SDK_VERSIONS_CACHE["trains"] = list(sdk_trains)
        if sdk_trains:
            top = sdk_trains[0]
            latest_sdk = {"common": top.get("common"), "msal": top.get("msal"), "broker": top.get("broker")}
    except Exception:  # noqa: BLE001
        try:
            latest_sdk = P.discover_latest_sdk_versions()
        except Exception:  # noqa: BLE001
            latest_sdk = {}
    return {
        "date": today_iso,
        "source_branch": source_branch,
        "recent_release_branches": recent_items,
        "latest_sdk_versions": latest_sdk,
        "sdk_release_trains": sdk_trains,
    }


def _probe_play_halt_status(st) -> dict[str, Any] | None:
    """When halting an Authenticator release with an active Play Store rollout, check live track status."""
    from tools import play_console as PC
    from tools.coordinates import coords

    targets = getattr(st, "targets", None) or ["sdk", "authenticator"]
    if "authenticator" not in targets:
        return None
    prod_started = any(
        st.get_step("monitor", sid).status in ("done", "in_flight")
        for sid in ("prod_5_play_store", "prod_25_play_store", "prod_50_play_store", "prod_100_play_store")
    )
    beta_started = st.get_step("rollout_start", "beta_play_store").status in ("done", "in_flight")
    if not prod_started and not beta_started:
        return None
    track = "production" if prod_started else "beta"
    app_ver = str(((st.pipeline_runs or {}).get("final_auth") or {}).get("authenticator_version") or "").strip() or None
    play_url = coords.link("play_console")
    fn = PC.collect_play_signals
    is_unmocked_pytest = (
        bool(os.environ.get("PYTEST_CURRENT_TEST"))
        and getattr(fn, "__module__", "") == "tools.play_console"
    )
    if is_unmocked_pytest:
        return None
    try:
        sig = fn(track, version_name=app_ver)
    except Exception as exc:  # noqa: BLE001
        sig = {"status": "error", "detail": str(exc)}
    status = str(sig.get("status") or "unavailable")
    lifecycle = str(sig.get("lifecycle_state") or "").strip()
    still_live = bool(status == "ok" and lifecycle.upper() not in ("HALTED", "DRAFT", ""))
    unverified = status != "ok"
    return {
        "track": track,
        "app_version": app_ver,
        "status": status,
        "lifecycle_state": lifecycle or None,
        "still_live": still_live,
        "unverified": unverified,
        "play_console_url": play_url,
        "checked_at": schedule.utc_now_iso(),
    }


def _load_snapshot(runs_root: str, config_path: str, release: str) -> dict[str, Any]:
    """Read-only snapshot builder using lock-free atomic reads of `release-state.json`.

    Safe without `.state.lock` because `ReleaseState.save` writes via a unique temp file
    plus `os.replace`. Retries briefly on transient Windows `PermissionError` during replace.
    """
    import time as _time

    delay = 0.02
    for attempt in range(4):
        try:
            _, orch = C.load_orch(runs_root, release, config_path)
            snap = board_view.build_board_snapshot(orch, runs_root=runs_root, config_path=config_path)
            snap["recent_drains"] = drain_mod.read_drain_runs(runs_root, release, limit=5)
            return snap
        except (PermissionError, json.JSONDecodeError):
            if attempt == 3:
                raise
            _time.sleep(delay)
            delay *= 2
    raise RuntimeError(f"Unable to read snapshot for release {release!r}")


def handle_rpc(
    method: str,
    params: dict[str, Any] | None,
    *,
    runs_root: str,
    config_path: str,
) -> dict[str, Any]:
    """Dispatch a single Console RPC operation and return a JSON-serializable dict."""
    p = dict(params or {})
    base_flags = ["--runs-root", runs_root, "--config", config_path]

    if method == "ping":
        return {"ok": True, "service": "release-console-rpc"}

    if method == "list_releases":
        entries = discovery.scan_releases(runs_root) if hasattr(discovery, "scan_releases") else []
        if not entries and os.path.isdir(runs_root):
            for name in sorted(os.listdir(runs_root), reverse=True):
                sp = C.state_path(runs_root, name)
                if os.path.isfile(sp):
                    try:
                        snap = _load_snapshot(runs_root, config_path, name)
                        entries.append({
                            "release_id": snap["release_id"],
                            "release_kind": snap.get("release_kind", "monthly"),
                            "targets": list(snap.get("targets") or ["sdk", "authenticator"]),
                            "profile": snap.get("active_profile", "test"),
                            "ccd": snap["ccd"],
                            "owner_email": snap["owner_email"],
                            "lifecycle_status": snap["lifecycle_status"],
                            "percent": snap["percent"],
                            "done": snap["done"],
                            "total": snap["total"],
                            "updated_at": snap["updated_at"],
                        })
                    except Exception as exc:  # noqa: BLE001
                        entries.append({"release_id": name, "lifecycle_status": "error", "error": str(exc)})
        prof_name, prof = env_mod.load_profile(config_path)
        all_candidates = schedule.preview_releases(None, 3)
        rec_idx = next((i for i, c in enumerate(all_candidates) if c.get("recommended")), 0)
        candidates = all_candidates[rec_idx : rec_idx + 2]
        slots = [f"{h:02d}:{m:02d}" for h, m in auto_plan.daily_window_slots("07:00-19:00/2h")]
        hotfix_defaults = _hotfix_defaults()
        return {
            "ok": True,
            "active_profile": prof_name,
            "profile_summary": {
                "subject_prefix": (prof.get("emails") or {}).get("subject_prefix", ""),
                "teams_mode": "self" if prof_name != "prod" else "live",
                "allow_prod_writes_in_test": env_mod.allow_prod_writes_in_test(config_path, "test"),
            },
            "schedule_window": "07:00-19:00/2h",
            "schedule_slots": slots,
            "releases": entries,
            "candidates": candidates,
            "hotfix_defaults": hotfix_defaults,
        }

    if method == "set_profile":
        profile = str(p.get("profile") or "").strip().lower()
        rel = str(p.get("release") or C.effective_release(runs_root, None) or "").strip()
        sp_argv = [*base_flags, "set-profile", "--profile", profile, "--json"]
        if rel and os.path.isfile(C.state_path(runs_root, rel)):
            sp_argv.extend(["--release", rel])
        code, out = _invoke_cli_json(sp_argv)
        if code != 0:
            return {"ok": False, **out}
        snap = _load_snapshot(runs_root, config_path, rel) if rel and os.path.isfile(C.state_path(runs_root, rel)) else None
        return {"ok": True, "result": out, "snapshot": snap}

    if method == "init_release":
        from orchestrator import workflow_composer as _wc

        argv = [*base_flags, "init", "--json"]
        release_kind = str(p.get("release_kind") or p.get("kind") or "monthly").strip().lower()
        argv.extend(["--kind", release_kind])
        if p.get("profile"):
            argv.extend(["--profile", str(p["profile"]).strip().lower()])
        raw_targets = p.get("targets")
        target_list: list[str] = []
        if isinstance(raw_targets, (list, tuple)):
            for t in raw_targets:
                ts = str(t or "").strip().lower()
                if ts:
                    target_list.append(ts)
                    argv.extend(["--target", ts])
        try:
            init_scope = _wc.ReleaseScope(
                release_kind=release_kind,
                targets=tuple(_wc.normalize_targets(target_list or None, release_kind=release_kind)),
            )
        except ValueError:
            init_scope = None
        ccd_val = str(p.get("ccd") or p.get("date") or "").strip()
        explicit_rel = str(p.get("release") or "").strip()
        is_both_monthly = bool(init_scope and init_scope.is_monthly and init_scope.is_combined)
        rel_val = explicit_rel or (ccd_val if is_both_monthly else "")
        if rel_val:
            argv.extend(["--release", rel_val])
        if ccd_val:
            argv.extend(["--ccd", ccd_val])
        source_branch = str(p.get("source_branch") or "").strip()
        if source_branch:
            argv.extend(["--source-branch", source_branch])
        for arg_flag, key in (
            ("--broker-version", "broker_version"),
            ("--common-version", "common_version"),
            ("--msal-version", "msal_version"),
            ("--sdk-run-id", "sdk_run_id"),
            ("--broker-override", "broker_override"),
            ("--common-override", "common_override"),
            ("--msal-override", "msal_override"),
        ):
            val = str(p.get(key) or "").strip()
            if val:
                argv.extend([arg_flag, val])
        if p.get("is_latest_release") is False:
            argv.append("--not-latest-release")
        elif p.get("is_latest_release") is True:
            argv.append("--is-latest-release")
        if p.get("owner_email"):
            argv.extend(["--owner-email", str(p["owner_email"]).strip()])
        if p.get("timezone"):
            argv.extend(["--timezone", str(p["timezone"]).strip()])
        code, out = _invoke_cli_json(argv)
        if code != 0:
            return {"ok": False, **out}
        rid = out.get("release_id") or rel_val
        reconcile_out = None
        if (
            init_scope is not None
            and init_scope.uses_pipeline_3155
            and p.get("reconcile_ccd")
            and rid
            and (out.get("ccd_conflict") or out.get("ccd_source") == "manual")
        ):
            reconcile_argv = [
                *base_flags,
                "set-ccd",
                "--release",
                str(rid),
                "--reason",
                f"Reconcile Pipeline 3155 override with initialized CCD {out.get('ccd') or ccd_val}",
                "--confirm",
            ]
            if out.get("ccd_source") == "default":
                reconcile_argv.append("--default")
            else:
                reconcile_argv.extend(["--date", str(out.get("ccd") or ccd_val)])
            rec_code, rec_res = _invoke_cli_json(reconcile_argv)
            reconcile_out = {"ok": rec_code == 0, **(rec_res if isinstance(rec_res, dict) else {"raw": str(rec_res)})}
            if rec_code != 0:
                try:
                    C.elog(runs_root, str(rid)).log(
                        "ccd_reconcile_failed",
                        ccd=str(out.get("ccd") or ccd_val),
                        error=str(reconcile_out.get("error") or reconcile_out.get("message") or ""),
                    )
                except Exception:
                    pass
        if p.get("auto_verify", True) and rid:
            _invoke_cli_json([*base_flags, "verify", "--release", str(rid), "--pending-only"])
        snap = _load_snapshot(runs_root, config_path, str(rid)) if rid else None
        resp = {"ok": True, "result": out, "snapshot": snap}
        if reconcile_out is not None:
            resp["reconcile_ccd"] = reconcile_out
        return resp

    release = str(p.get("release") or C.effective_release(runs_root, None) or "").strip()
    if not release:
        return {"ok": False, "error": "A `release` ID is required."}

    if method == "snapshot":
        if not os.path.isfile(C.state_path(runs_root, release)):
            return {"ok": False, "error": f"Release '{release}' not found."}
        return {"ok": True, "snapshot": _load_snapshot(runs_root, config_path, release)}

    if method == "verify_readiness":
        argv = [*base_flags, "verify", "--release", release]
        items = p.get("items") or ([p["item"]] if p.get("item") else [])
        for it in items:
            argv.extend(["--item", str(it)])
        if p.get("pending_only"):
            argv.append("--pending-only")
        code, out = _invoke_cli_json(argv)
        return {"ok": code == 0, "result": out, "snapshot": _load_snapshot(runs_root, config_path, release)}

    if method == "attest_readiness":
        items = p.get("items") or ([p["item"]] if p.get("item") else [])
        argv = [*base_flags, "sign", "--release", release]
        for it in items:
            argv.extend(["--item", str(it)])
        if p.get("note"):
            argv.extend(["--note", str(p["note"])])
        code, out = _invoke_cli_json(argv)
        if code == 0 and p.get("auto_drain", True) and _gate_is_signed(runs_root, config_path, release):
            _run_drain_with_finalize(base_flags, release, deliver=True, scheduled=False)
        return {"ok": code == 0, "result": out, "snapshot": _load_snapshot(runs_root, config_path, release)}

    if method == "resolve_readiness_item":
        item = str(p.get("item") or "").strip()
        mode = str(p.get("mode") or "manual").strip()
        verb = "waive-readiness" if mode == "waived" else "complete-readiness-manually"
        flag = "--reason" if mode == "waived" else "--note"
        reason = str(p.get("reason") or p.get("note") or "Confirmed manually in Release Console")
        code, out = _invoke_cli_json([*base_flags, verb, "--release", release, "--item", item, flag, reason])
        if code == 0 and p.get("auto_drain", True) and _gate_is_signed(runs_root, config_path, release):
            _run_drain_with_finalize(base_flags, release, deliver=True, scheduled=False)
        return {"ok": code == 0, "result": out, "snapshot": _load_snapshot(runs_root, config_path, release)}

    if method == "set_ccd":
        use_default = bool(p.get("default"))
        date_val = str(p.get("date") or "").strip()
        reason = str(p.get("reason") or "Reconciled CCD in Release Console").strip()
        confirm = bool(p.get("confirm"))
        argv = [*base_flags, "set-ccd", "--release", release, "--reason", reason]
        if use_default:
            argv.append("--default")
        elif date_val:
            argv.extend(["--date", date_val])
        else:
            return {"ok": False, "error": "Provide `date` (YYYY-MM-DD) or `default: true`."}
        if confirm:
            argv.append("--confirm")
        code, out = _invoke_cli_json(argv)
        return {
            "ok": code == 0,
            "preview": not confirm,
            "result": out,
            "snapshot": _load_snapshot(runs_root, config_path, release),
        }

    if method == "drain":
        deliver = bool(p.get("deliver", True))
        scheduled = p.get("trigger") == "scheduled"
        trigger_val = "scheduled" if scheduled else "interactive"
        auto_finalize = bool(p.get("auto_finalize", True))
        if auto_finalize:
            code, out = _run_drain_with_finalize(base_flags, release, deliver=deliver, scheduled=scheduled)
        else:
            argv = [*base_flags, "drain", "--release", release, "--trigger", trigger_val, "--json"]
            if deliver:
                argv.append("--deliver")
            if scheduled:
                argv.insert(0, "--scheduled")
            code, out = _invoke_cli_json(argv)
        return {"ok": code == 0, "result": out, "snapshot": _load_snapshot(runs_root, config_path, release)}

    if method == "diagnose_step":
        from orchestrator import diagnosis as DIAG, knowledge as know_mod
        phase = str(p.get("phase") or "").strip()
        step = str(p.get("step") or "").strip()
        if not phase or not step:
            return {"ok": False, "error": "diagnose_step requires `phase` and `step`."}
        with C.state_lock(runs_root, release):
            st, orch = C.load_orch(runs_root, release, config_path)
        ev = DIAG.collect_step_evidence(
            orch,
            runs_root,
            config_path,
            phase,
            step,
            fetch_live_logs=bool(p.get("fetch_live_logs", True)),
        )
        # Extract direct log links from raw build evidence and remove deterministic_brief so AI reasons from raw evidence + knowledge
        direct_links: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        for b in (ev.get("builds") or []):
            for cb in (b.get("child_builds") or []):
                for ct in (cb.get("failed_tasks") or []):
                    u = ct.get("task_log_url")
                    if u and u not in seen_urls:
                        seen_urls.add(u)
                        direct_links.append({"name": f"{cb.get('label', 'Child build')} #{cb.get('build_id')} — {ct.get('task_name')} log", "url": u})
            for t in (b.get("failed_tasks") or []):
                if t.get("is_consequence"):
                    continue
                u = t.get("task_log_url")
                if u and u not in seen_urls:
                    seen_urls.add(u)
                    direct_links.append({"name": f"{b.get('label', 'Build')} — {t.get('task_name')} log", "url": u})
        ev.pop("deterministic_brief", None)
        ev["direct_links"] = direct_links[:6]
        ev["step_knowledge"] = know_mod.get_knowledge(phase, step) or {}
        if ev.get("diagnosis_kind") == "rc_test_failures":
            ev["doc_links"] = list(DIAG.RC_TRIAGE_DOC_LINKS)

        # Include full current phase status so AI sees sibling steps, RC status, and overall release posture
        phase_def = orch.workflow.phase(phase)
        phase_steps = []
        if phase_def:
            for sdef in phase_def.steps:
                srec = st.get_step(phase, sdef.id)
                phase_steps.append({
                    "step": sdef.key,
                    "name": sdef.name,
                    "status": srec.status,
                    "note": (srec.note or "")[:240],
                })
        ev["release_context"] = {
            "release_id": st.release_id,
            "ccd": st.ccd,
            "target_month": st.target_month,
            "versions": dict(st.versions or {}),
            "active_phase": phase,
            "phase_steps": phase_steps,
        }
        ev["pipeline_knowledge"] = {
            "mrwp_completion_rule": "MRWP passes if every stage executed (even with red/yellow test stages). It blocks ONLY when a stage aborts and leaves downstream stages pending/skipped/canceled.",
            "consequence_stages": "Aria Telemetry Traffic Validation fails automatically whenever upstream stages were skipped; always treat it as a secondary consequence, never the root cause.",
            "retry_vs_new_rc": "Click 'Retry stage' in ADO first for transient/flaky/late-stage failures (Gradle exit code -1, daemon kills, gitVersion/checkout flakes, 1ES VM/network/OOM blips, Generate Test Apps, Broker APKs, UI/Stress tests) when zero code commits changed — this keeps both ECS and Local on the same RC. Only re-run Stage 'Trigger RC Testing' on Release Orchestrator in ADO to advance to RC(N+1) when branch/code/version commits changed or immutable -rc<N>-* packages already collided (409 Conflict). Never queue a standalone single-leg MRWP run.",
            "known_blockers": {
                "artifacts_5000_limit": "HTTP 400 'more than the supported number of non-deleted versions (5000 versions)' means Azure Artifacts (IdentityDivision/AndroidADAL and/or office/OneAuth) exceeded 5,000 versions for the package. Fix by soft-deleting old -1ESdev/-dev versions in AndroidADAL (and coordinating with OneAuth feed owner if needed), then clicking Retry stage.",
                "oneauth_child_build": "Stage 'OneAuthTestApp and Unit Tests' downloads an artifact from a cross-org child build in office/OneAuth. Always cite the child build ID and its actual failing Gradle/Maven error.",
                "permissions_401_403": "401/403/Access Denied indicates a PAT, Key Vault secret, or feed permission issue; fix permissions then click Retry stage.",
            },
        }
        return {"ok": True, "evidence": ev}

    if method == "record_diagnosis":
        from orchestrator import diagnosis as DIAG
        phase = str(p.get("phase") or "").strip()
        step = str(p.get("step") or "").strip()
        if not phase or not step:
            return {"ok": False, "error": "record_diagnosis requires `phase` and `step`."}
        try:
            saved = DIAG.record_step_diagnosis(
                runs_root,
                release,
                config_path,
                phase_id=phase,
                step_id=step,
                signature=str(p.get("signature") or ""),
                headline=str(p.get("headline") or ""),
                root_cause=str(p.get("root_cause") or ""),
                confidence=str(p.get("confidence") or "medium"),
                evidence_bullets=list(p.get("evidence") or []),
                recommended_actions=list(p.get("recommended_actions") or []),
                links=list(p.get("links") or []),
                sections=p.get("sections") if isinstance(p.get("sections"), dict) else None,
                doc_links=list(p.get("doc_links") or []) or None,
                failure_nature=str(p.get("failure_nature") or ""),
                source=str(p.get("source") or "ai"),
            )
            if phase == "build_verify" and step in ("rc_report_gate", "rc_report_notify", "rc_report_generate"):
                _refresh_rc_report_html_in_place(runs_root, release, config_path)
            return {
                "ok": True,
                "diagnosis": saved,
                "snapshot": _load_snapshot(runs_root, config_path, release),
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}

    if method == "get_bake_snapshot":
        step = str(p.get("step") or "").strip()
        if not step:
            return {"ok": False, "error": "get_bake_snapshot requires `step` (e.g. bake_beta)."}
        from steps.monitor import _bake_report as BR
        snap_data = BR.read_snapshot(release, step)
        history = BR.read_history(release, step, limit=25)
        with C.state_lock(runs_root, release):
            st_cur, _ = C.load_orch(runs_root, release, config_path)
            rec = st_cur.get_step("monitor", step)
            step_data = dict(rec.data or {}) if isinstance(rec.data, dict) else {}
        return {
            "ok": bool(snap_data or step_data),
            "step": step,
            "bake_snapshot": snap_data or step_data,
            "history": history,
            "release_context": {
                "release_id": release,
                "owner_email": st_cur.owner_email,
                "versions": dict(st_cur.versions or {}),
            },
        }

    if method == "record_bake_ai_triage":
        step = str(p.get("step") or "").strip()
        if not step:
            return {"ok": False, "error": "record_bake_ai_triage requires `step`."}
        from orchestrator import diagnosis as DIAG
        from steps.monitor import _bake_report as BR

        with C.state_lock(runs_root, release):
            ai_record = DIAG.record_bake_ai_triage(
                runs_root,
                release,
                config_path,
                step_id=step,
                verdict=str(p.get("verdict") or "WATCH"),
                summary=str(p.get("summary") or ""),
                causal_findings=list(p.get("causal_findings") or []),
                code_attributions=list(p.get("code_attributions") or []),
                suspect_prs=list(p.get("suspect_prs") or []),
                recommended_actions=list(p.get("recommended_actions") or []),
                source=str(p.get("source") or "ai"),
                trigger=str(p.get("trigger") or "manual"),
                alert_signature=p.get("alert_signature"),
                error=p.get("error"),
            )
            updated = BR.update_report_with_ai_triage(release, step, ai_record)
            if updated:
                DIAG.record_bake_ai_triage(
                    runs_root,
                    release,
                    config_path,
                    step_id=step,
                    verdict=ai_record["verdict"],
                    summary=ai_record["summary"],
                    causal_findings=ai_record["causal_findings"],
                    code_attributions=ai_record["code_attributions"],
                    suspect_prs=ai_record["suspect_prs"],
                    recommended_actions=ai_record["recommended_actions"],
                    source=ai_record["source"],
                    trigger=ai_record["trigger"],
                    alert_signature=ai_record.get("alert_signature"),
                    error=ai_record.get("error"),
                    report_path=updated["report_path"],
                    report_url=updated["report_url"],
                )
        return {
            "ok": True,
            "ai_triage": ai_record,
            "snapshot": _load_snapshot(runs_root, config_path, release),
        }

    if method == "finalize_drain":
        run_id = str(p.get("run_id") or "").strip()
        if not run_id:
            return {"ok": False, "error": "finalize_drain requires `run_id`."}
        deliver = bool(p.get("deliver", True))
        scheduled = p.get("trigger") == "scheduled"
        trigger_val = "scheduled" if scheduled else "interactive"
        fin_argv = [
            *base_flags, "drain", "--release", release,
            "--trigger", trigger_val, "--finalize-run", run_id, "--json",
        ]
        if deliver:
            fin_argv.append("--deliver")
        if scheduled:
            fin_argv.insert(0, "--scheduled")
        code, out = _invoke_cli_json(fin_argv)
        return {"ok": code == 0, "result": out, "snapshot": _load_snapshot(runs_root, config_path, release)}

    if method == "approve_gate":
        phase = str(p.get("phase") or "").strip()
        step = str(p.get("step") or "").strip()
        comment = str(p.get("comment") or "Approved in Release Console")
        # Check whether this gate uses `approve-orchestrator-gate`
        with C.state_lock(runs_root, release):
            st_cur, orch = C.load_orch(runs_root, release, config_path)
            s_def = orch.workflow.step(phase, step) if (phase and step) else None
            approval_cmd = s_def.approval_command if s_def else None
            owner_email = str(st_cur.owner_email or "").strip()

        if approval_cmd == "approve-orchestrator-gate":
            if p.get("preview"):
                code, out = _invoke_cli_json([
                    *base_flags, "approve-orchestrator-gate", "--release", release,
                    "--phase", phase, "--step", step, "--comment", comment, "--preview",
                ])
                return {"ok": code == 0, "preview": out, "snapshot": _load_snapshot(runs_root, config_path, release)}
            r_hash = str(p.get("review_hash") or "").strip()
            if not r_hash:
                return {
                    "ok": False,
                    "error": (
                        "Orchestrator gate approval requires a previewed review_hash. "
                        "Preview the ADO gate first, verify the target build and stage, then approve."
                    ),
                    "snapshot": _load_snapshot(runs_root, config_path, release),
                }
            gate_argv = [
                *base_flags, "approve-orchestrator-gate", "--release", release,
                "--phase", phase, "--step", step, "--comment", comment, "--review-hash", r_hash,
            ]
            if owner_email:
                gate_argv.extend(["--approved-by", owner_email])
            code, out = _invoke_cli_json(gate_argv)
            if code == 0 and p.get("auto_drain", True):
                _run_drain_with_finalize(base_flags, release, deliver=True, scheduled=False)
            err_msg = out.get("error") if isinstance(out, dict) and code != 0 else None
            return {
                "ok": code == 0,
                **({"error": err_msg} if err_msg else {}),
                "result": out,
                "snapshot": _load_snapshot(runs_root, config_path, release),
            }

        argv = [*base_flags, "approve", "--release", release, "--comment", comment, "--json"]
        if p.get("override_threshold"):
            argv.append("--override-threshold")
        code, out = _invoke_cli_json(argv)
        if code == 0 and p.get("auto_drain", True):
            _run_drain_with_finalize(base_flags, release, deliver=True, scheduled=False)
        return {"ok": code == 0, "result": out, "snapshot": _load_snapshot(runs_root, config_path, release)}

    if method == "deny_gate":
        comment = str(p.get("comment") or "Denied in Release Console")
        code, out = _invoke_cli_json([*base_flags, "deny", "--release", release, "--comment", comment, "--json"])
        return {"ok": code == 0, "result": out, "snapshot": _load_snapshot(runs_root, config_path, release)}

    if method == "discover_distribution_participants":
        from orchestrator.commands import distribute as dist_cmd

        try:
            res = dist_cmd.discover_participants_for_console(
                runs_root,
                release,
                config_path,
                refresh=bool(p.get("refresh")),
            )
            return res
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    if method == "bind_meeting_chat":
        from tools.progress_log import emit_progress

        with C.state_lock(runs_root, release):
            st_cur, _ = C.load_orch(runs_root, release, config_path)
            owner_email = str(st_cur.owner_email or "").strip()
        chat_link = str(p.get("chat_link") or "").strip()
        reason = str(p.get("reason") or "Confirmed Bug Bash meeting chat link in Release Console").strip()

        if chat_link:
            emit_progress("Validating pasted Teams meeting chat link…")
            code_p, prev = _invoke_cli_json([
                *base_flags, "record-bugbash-chat", "--release", release,
                "--chat-link", chat_link,
            ])
            if code_p != 0 or not isinstance(prev, dict) or not prev.get("review_hash"):
                err_msg = (prev.get("error") or prev.get("raw")) if isinstance(prev, dict) else "Invalid Teams meeting chat link"
                return {"ok": False, "error": err_msg, "snapshot": _load_snapshot(runs_root, config_path, release)}
            code, out = _invoke_cli_json([
                *base_flags, "record-bugbash-chat", "--release", release,
                "--chat-link", chat_link,
                "--confirm-activated",
                "--review-hash", str(prev["review_hash"]),
                "--approved-by", owner_email,
                "--reason", reason,
            ])
        else:
            emit_progress("Resolving Bug Bash meeting chat via WorkIQ & Teams MCP…")
            code, out = _invoke_cli_json([
                *base_flags, "record-bugbash-chat", "--release", release, "--auto",
            ])

        if code == 0 and p.get("auto_drain", True):
            _run_drain_with_finalize(base_flags, release, deliver=True, scheduled=False)
        err_msg = None
        if code != 0 and isinstance(out, dict):
            err_msg = out.get("error") or out.get("next") or out.get("raw")
        return {
            "ok": code == 0,
            **({"error": err_msg} if err_msg else {}),
            "result": out,
            "snapshot": _load_snapshot(runs_root, config_path, release),
        }

    if method == "preview_write":
        phase = str(p.get("phase") or "").strip()
        step = str(p.get("step") or "").strip()
        with C.state_lock(runs_root, release):
            st_cur, orch = C.load_orch(runs_root, release, config_path)
            s_def = orch.workflow.step(phase, step)
            handler = orch.handlers.get(phase, step)
            write_cmd = s_def.write_command if s_def else None
            is_notif = bool(handler.notification)
            owner_email = str(st_cur.owner_email or "").strip()
        if is_notif:
            argv = [*base_flags, "step-action", "--release", release, "--phase", phase, "--step", step]
            for k, v in (p.get("params") or {}).items():
                if v is not None and str(v).strip() != "":
                    argv.extend(["--param", f"{k}={v}"])
            code, out = _invoke_cli_json(argv)
            if code == 0 and isinstance(out, dict):
                notif_sum = _extract_notification_summary(out)
                if notif_sum is not None:
                    out["notification_summary"] = notif_sum
            err_msg = (out.get("error") or out.get("reason")) if isinstance(out, dict) and (code != 0 or out.get("kind") == "blocked") else None
            return {
                "ok": code == 0 and (not isinstance(out, dict) or out.get("kind") != "blocked"),
                **({"error": err_msg} if err_msg else {}),
                "preview": out,
                "snapshot": _load_snapshot(runs_root, config_path, release),
            }
        if write_cmd:
            if write_cmd == "distribute-tests":
                from orchestrator.commands import distribute as dist_cmd
                from tools.progress_log import emit_progress

                try:
                    r_path, _members, oce_upn, _oce_meta = dist_cmd.ensure_cached_roster_and_oce(
                        runs_root, release, owner_email, explicit_oce=p.get("oce")
                    )
                except Exception as exc:
                    return {"ok": False, "error": str(exc), "snapshot": _load_snapshot(runs_root, config_path, release)}

                raw_oof = p.get("oof_upns")
                if isinstance(raw_oof, list):
                    oof_list = [str(u).strip() for u in raw_oof if str(u).strip()]
                elif p.get("oof"):
                    oof_list = [u.strip() for u in str(p["oof"]).split(",") if u.strip()]
                else:
                    oof_list = []

                emit_progress("Reading live ADO manual & failure-triage test points to preview distribution…")
                argv = [
                    *base_flags, "distribute-tests", "--release", release,
                    "--roster-file", r_path,
                    "--oce", oce_upn,
                    "--json",
                ]
                if oof_list:
                    for u in oof_list:
                        argv.extend(["--oof", u])
                else:
                    argv.append("--no-oof")
                code, out = _invoke_cli_json(argv)
                if code == 0 and isinstance(out, dict):
                    human = dist_cmd.build_human_preview_summary(out)
                    if human is not None:
                        out["human_summary"] = human
            else:
                # Every EXTERNAL_WRITE_COMMANDS verb previews cleanly when `--execute` is omitted.
                argv = [*base_flags, write_cmd, "--release", release]
                if p.get("manager_approved_by"):
                    argv.extend(["--manager-approved-by", str(p["manager_approved_by"]).strip()])
                share_url = str(p.get("share_url") or (p.get("params") or {}).get("share_url") or "").strip()
                if share_url:
                    argv.extend(["--share-url", share_url])
                code, out = _invoke_cli_json(argv)
                if code == 0 and isinstance(out, dict):
                    w_sum = _extract_write_summary(out)
                    if w_sum is not None:
                        out["write_summary"] = w_sum
            err_msg = out.get("error") if isinstance(out, dict) and code != 0 else None
            return {
                "ok": code == 0,
                **({"error": err_msg} if err_msg else {}),
                "preview": out,
                "snapshot": _load_snapshot(runs_root, config_path, release),
            }
        return {"ok": False, "error": f"Step {phase}.{step} has no previewable write command."}

    if method == "execute_write":
        phase = str(p.get("phase") or "").strip()
        step = str(p.get("step") or "").strip()
        with C.state_lock(runs_root, release):
            st_cur, orch = C.load_orch(runs_root, release, config_path)
            s_def = orch.workflow.step(phase, step)
            handler = orch.handlers.get(phase, step)
            write_cmd = s_def.write_command if s_def else None
            req_approval = bool(s_def.requires_approval) if s_def else True
            is_notif = bool(handler.notification)
            owner_email = str(st_cur.owner_email or "").strip()
        if is_notif:
            from tools.progress_log import emit_progress
            r_hash = str(p.get("review_hash") or "").strip()
            if req_approval and not r_hash:
                return {
                    "ok": False,
                    "error": (
                        f"Notification step {phase}.{step} requires previewing first "
                        "(missing review_hash). Click Preview, verify recipients and body, then send."
                    ),
                    "snapshot": _load_snapshot(runs_root, config_path, release),
                }
            emit_progress(f"Reading live test outcomes & delivering {phase}.{step} notification via Agency MCP…")
            argv = [*base_flags, "deliver-step", "--release", release, "--phase", phase, "--step", step, "--json"]
            if req_approval:
                argv.append("--approved")
            if r_hash:
                argv.extend(["--review-hash", r_hash])
            for k, v in (p.get("params") or {}).items():
                if v is not None and str(v).strip() != "":
                    argv.extend(["--param", f"{k}={v}"])
            code, out = _invoke_cli_json(argv)
            if code == 0 and p.get("auto_drain", True):
                _run_drain_with_finalize(base_flags, release, deliver=True, scheduled=False)
            err_msg = (out.get("error") or out.get("summary")) if isinstance(out, dict) and code != 0 else None
            return {
                "ok": code == 0,
                **({"error": err_msg} if err_msg else {}),
                "result": out,
                "snapshot": _load_snapshot(runs_root, config_path, release),
            }
        if write_cmd:
            r_hash = str(p.get("review_hash") or "").strip()
            if write_cmd == "distribute-tests":
                from orchestrator.commands import distribute as dist_cmd
                from tools.progress_log import emit_progress

                try:
                    r_path, _members, oce_upn, _oce_meta = dist_cmd.ensure_cached_roster_and_oce(
                        runs_root, release, owner_email, explicit_oce=p.get("oce")
                    )
                except Exception as exc:
                    return {"ok": False, "error": str(exc), "snapshot": _load_snapshot(runs_root, config_path, release)}

                raw_oof = p.get("oof_upns")
                if isinstance(raw_oof, list):
                    oof_list = [str(u).strip() for u in raw_oof if str(u).strip()]
                elif p.get("oof"):
                    oof_list = [u.strip() for u in str(p["oof"]).split(",") if u.strip()]
                else:
                    oof_list = []

                emit_progress("Applying approved Current Tester assignments across Broker & Authenticator suites…")
                argv = [
                    *base_flags, "distribute-tests", "--release", release,
                    "--roster-file", r_path,
                    "--oce", oce_upn,
                    "--execute",
                    "--approved-by", owner_email,
                    "--json",
                ]
                if oof_list:
                    for u in oof_list:
                        argv.extend(["--oof", u])
                else:
                    argv.append("--no-oof")
                if r_hash:
                    argv.extend(["--review-hash", r_hash])
            else:
                argv = [*base_flags, write_cmd, "--release", release, "--execute"]
                if req_approval:
                    if r_hash:
                        argv.extend(["--review-hash", r_hash])
                    if owner_email:
                        argv.extend(["--approved-by", owner_email])
                else:
                    argv.extend(["--auto-approve", "--executor", "release-console"])
                if p.get("manager_approved_by"):
                    argv.extend(["--manager-approved-by", str(p["manager_approved_by"]).strip()])
                share_url = str(p.get("share_url") or (p.get("params") or {}).get("share_url") or "").strip()
                if share_url:
                    argv.extend(["--share-url", share_url])
            code, out = _invoke_cli_json(argv)
            if code == 0 and p.get("auto_drain", True):
                _run_drain_with_finalize(base_flags, release, deliver=True, scheduled=False)
            err_msg = out.get("error") if isinstance(out, dict) and code != 0 else None
            return {
                "ok": code == 0,
                **({"error": err_msg} if err_msg else {}),
                "result": out,
                "snapshot": _load_snapshot(runs_root, config_path, release),
            }
        return {"ok": False, "error": f"Step {phase}.{step} has no executable write command."}

    if method == "queue_auth_ui_tests":
        from orchestrator import write_review as W
        from tools import pipelines as P

        with C.state_lock(runs_root, release):
            st, orch = C.load_orch(runs_root, release, config_path)
            if st.halt or st.cancellation:
                return {
                    "ok": False,
                    "error": "Release is halted or cancelled; resume before queueing pipeline 444678.",
                }
            if not orch.gate.signed:
                return {
                    "ok": False,
                    "error": "Entry Gate is not signed; cannot queue pipeline 444678.",
                }
            rcs = (st.pipeline_runs or {}).get("rcs") or []
            cur = rcs[-1] if rcs and isinstance(rcs[-1], dict) else {}
            auth_build = ((cur.get("auth") or {}).get("build") or {}) if isinstance(cur.get("auth"), dict) else {}
            apk_build_id = str(auth_build.get("run_id") or "").strip()
            apk_build_number = str(auth_build.get("build_number") or "").strip()
            auth_branch = str((st.versions or {}).get("authenticator") or "").strip()
            ref = P._auth_build_ref(auth_branch)
            if not ref or not apk_build_id or not apk_build_number:
                return {
                    "ok": False,
                    "error": (
                        "Missing Authenticator RC APK build metadata "
                        f"(branch={ref or 'missing'}, apk_build_id={apk_build_id or 'missing'}, "
                        f"build_number={apk_build_number or 'missing'}). Run auth_ecs first."
                    ),
                }
            expected_hash = W.digest({
                "command": "queue_auth_ui_tests",
                "release": release,
                "pipeline_def": P.AUTH_TEST_DEF,
                "branch": ref,
                "apk_build_id": apk_build_id,
                "apk_build_number": apk_build_number,
            })
            if not p.get("confirm", False):
                return {
                    "ok": True,
                    "preview": {
                        "pipeline_def": P.AUTH_TEST_DEF,
                        "branch": ref,
                        "apk_build_id": apk_build_id,
                        "apk_build_number": apk_build_number,
                        "review_hash": expected_hash,
                    },
                }
            provided_hash = str(p.get("review_hash") or "").strip()
            if not provided_hash or provided_hash != expected_hash:
                return {
                    "ok": False,
                    "error": (
                        "Queueing pipeline 444678 requires the exact previewed review_hash. "
                        "Preview the RC branch and APK build again before confirming."
                    ),
                }
            selection = orch.scheduling()
            ui_ready = selection.find_step("build_verify", "auth_ecs_ui")
            if ui_ready is None or not ui_ready.prerequisites_met:
                return {
                    "ok": False,
                    "error": "Cannot queue pipeline 444678: waiting on prerequisites (build_verify.auth_ecs must complete first).",
                }
            from orchestrator.outcomes import InProgress
            from orchestrator.transitions import TransitionIntent

            # Pre-validate state reset & execution authorization BEFORE mutating Azure DevOps
            # so a blocked/owned downstream step never leaves an unrecorded build running in ADO.
            provisional_reason = f"Queue Authenticator Post-Build UI Tests on {ref} for RC APK {apk_build_number} (#{apk_build_id})."
            rerun_res = orch.rerun_task(
                "build_verify",
                "auth_ecs_ui",
                reason=provisional_reason,
                confirmed_by=st.owner_email or "release-console",
                parameters={},
            )
            if not rerun_res.changed:
                return {
                    "ok": False,
                    "error": f"Cannot reset build_verify.auth_ecs_ui before queueing #{P.AUTH_TEST_DEF}: {rerun_res.message}",
                }
            try:
                permit = orch.authorize_outcome(TransitionIntent.EXECUTE, "build_verify", "auth_ecs_ui")
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}

            ok, info, detail = P.queue_auth_ui_tests(
                auth_branch, apk_build_number, apk_build_id=apk_build_id
            )
            if not ok:
                return {"ok": False, "error": f"Could not queue pipeline {P.AUTH_TEST_DEF}: {detail}"}

            note = (
                f"Queued Authenticator Post-Build UI Tests #{info['run_id']} on {info['branch']} "
                f"for RC APK {info['apk_build_number']} (#{apk_build_id})."
            )
            links = [
                {"name": "Authenticator ECS build", "url": f"{P.AUTH_ORG.rstrip('/')}/{P.AUTH_PROJECT}/_build/results?buildId={apk_build_id}"},
                {"name": f"Authenticator ECS UI tests #{info['run_id']}", "url": info["url"]},
            ]
            orch.apply_outcome(permit, InProgress(note, links=links))
            C.save_state(st, runs_root, release)
            C.elog(runs_root, release).log(
                "auth_ui_tests_queued",
                phase="build_verify",
                step="auth_ecs_ui",
                run_id=str(info["run_id"]),
                apk_build_id=apk_build_id,
                review_hash=expected_hash,
            )
        return {
            "ok": True,
            "result": info,
            "snapshot": _load_snapshot(runs_root, config_path, release),
        }

    if method == "retry_failed_pipeline_stages":
        from orchestrator import write_review as W
        from tools import pipelines as P
        from tools.coordinates import coords

        target_step = str(p.get("step") or "").strip()
        if target_step not in ("auth_ecs_ui", "auth_ecs", "mrwp_ecs", "mrwp_local"):
            return {
                "ok": False,
                "error": f"Unsupported pipeline step for stage retry: {target_step!r}",
            }
        with C.state_lock(runs_root, release):
            st, orch = C.load_orch(runs_root, release, config_path)
            if st.halt or st.cancellation:
                return {
                    "ok": False,
                    "error": "Release is halted or cancelled; resume before retrying ADO pipeline stages.",
                }
            if not orch.gate.signed:
                return {
                    "ok": False,
                    "error": "Entry Gate is not signed; cannot retry ADO pipeline stages.",
                }
            if orch.workflow.step("build_verify", target_step) is None:
                return {
                    "ok": False,
                    "error": f"Step build_verify.{target_step} does not exist in this release workflow.",
                }
            rcs = (st.pipeline_runs or {}).get("rcs") or []
            cur = rcs[-1] if rcs and isinstance(rcs[-1], dict) else {}
            if target_step == "auth_ecs_ui":
                org, proj = P.AUTH_ORG, P.AUTH_PROJECT
                build_id = str((((cur.get("auth") or {}).get("test") or {}).get("run_id")) or "").strip()
                label = "Authenticator Post-Build UI Tests (444678)"
            elif target_step == "auth_ecs":
                org, proj = P.AUTH_ORG, P.AUTH_PROJECT
                build_id = str((((cur.get("auth") or {}).get("build") or {}).get("run_id")) or "").strip()
                label = "Authenticator ECS APK Build (475778)"
            elif target_step == "mrwp_ecs":
                org = coords.org_url("engineering")
                proj = coords.project("engineering")
                build_id = str(((cur.get("ecs") or {}).get("run_id")) or "").strip()
                label = "MRWP ECS (2519)"
            else:
                org = coords.org_url("engineering")
                proj = coords.project("engineering")
                build_id = str(((cur.get("local") or {}).get("run_id")) or "").strip()
                label = "MRWP Local (2519)"

            if not build_id.isdigit():
                return {
                    "ok": False,
                    "error": f"No recorded ADO build ID found for build_verify.{target_step}.",
                }
            ok_st, failed_stages, det_st = P.find_failed_stages(org, proj, build_id)
            if not ok_st:
                return {
                    "ok": False,
                    "error": f"Could not inspect stages for {label} #{build_id}: {det_st}",
                }
            if not failed_stages:
                return {
                    "ok": False,
                    "error": (
                        f"No failed/canceled stages found on {label} #{build_id}. "
                        "Use 'Queue New Auth UI Run (444678)' if you need a fresh full run."
                    ),
                }
            stage_ids = [s["identifier"] for s in failed_stages]
            build_url = f"{org.rstrip('/')}/{proj}/_build/results?buildId={build_id}&view=results"
            expected_hash = W.digest({
                "command": "retry_failed_pipeline_stages",
                "release": release,
                "step": target_step,
                "build_id": build_id,
                "stages": stage_ids,
            })
            if not p.get("confirm", False):
                return {
                    "ok": True,
                    "preview": {
                        "step": target_step,
                        "label": label,
                        "build_id": build_id,
                        "build_url": build_url,
                        "stages": failed_stages,
                        "review_hash": expected_hash,
                    },
                }
            provided_hash = str(p.get("review_hash") or "").strip()
            if not provided_hash or provided_hash != expected_hash:
                return {
                    "ok": False,
                    "error": (
                        "Retrying failed ADO stages requires the exact previewed review_hash. "
                        "Preview again before confirming."
                    ),
                }
            from orchestrator.outcomes import InProgress
            from orchestrator.transitions import TransitionIntent

            # Pre-validate state reset & authorization BEFORE retrying any ADO stage.
            planned_names = ", ".join(s["name"] for s in failed_stages)
            provisional_note = (
                f"Retried failed ADO stage(s) on {label} #{build_id}: {planned_names}. "
                "Auto-Drain will capture the updated results when the retried stage completes."
            )
            rerun_res = orch.rerun_task(
                "build_verify",
                target_step,
                reason=provisional_note,
                confirmed_by=st.owner_email or "release-console",
                parameters={},
            )
            if not rerun_res.changed:
                return {
                    "ok": False,
                    "error": f"Cannot reopen build_verify.{target_step} before retrying #{build_id}: {rerun_res.message}",
                }
            try:
                permit = orch.authorize_outcome(TransitionIntent.EXECUTE, "build_verify", target_step)
            except ValueError as exc:
                return {"ok": False, "error": str(exc)}

            links = [{"name": f"{label} #{build_id}", "url": build_url}]
            retried = []
            for stg in failed_stages:
                ok_r, det_r = P.retry_build_stage(org, proj, build_id, stg["identifier"])
                if not ok_r:
                    if retried:
                        partial_note = (
                            f"Partially retried stage(s) on {label} #{build_id} ({', '.join(retried)}); "
                            f"failed on '{stg['name']}': {det_r}"
                        )
                        orch.apply_outcome(permit, InProgress(partial_note, links=links))
                        C.save_state(st, runs_root, release)
                        C.elog(runs_root, release).log(
                            "pipeline_stages_retry_partial",
                            phase="build_verify",
                            step=target_step,
                            build_id=build_id,
                            retried_stages=retried,
                            failed_stage=stg["name"],
                            review_hash=expected_hash,
                        )
                    return {
                        "ok": False,
                        "error": f"Failed to retry stage '{stg['name']}' on #{build_id}: {det_r}",
                        **({"retried_stages": retried} if retried else {}),
                    }
                retried.append(stg["name"])

            stage_list_txt = ", ".join(retried)
            note = (
                f"Retried failed ADO stage(s) on {label} #{build_id}: {stage_list_txt}. "
                "Auto-Drain will capture the updated results when the retried stage completes."
            )
            orch.apply_outcome(permit, InProgress(note, links=links))
            C.save_state(st, runs_root, release)
            C.elog(runs_root, release).log(
                "pipeline_stages_retried",
                phase="build_verify",
                step=target_step,
                build_id=build_id,
                retried_stages=retried,
                review_hash=expected_hash,
            )
        return {
            "ok": True,
            "result": {"build_id": build_id, "build_url": build_url, "retried_stages": retried},
            "snapshot": _load_snapshot(runs_root, config_path, release),
        }

    if method == "rerun_step":
        phase = str(p.get("phase") or "").strip()
        step = str(p.get("step") or "").strip()
        reason = str(p.get("reason") or "Re-run requested from Release Console").strip()
        explicit_params = {
            k: v for k, v in (p.get("params") or {}).items()
            if v not in (None, "") and str(v).strip() != ""
        }
        argv = [
            *base_flags, "rerun", "--release", release,
            "--phase", phase, "--step", step, "--reason", reason,
        ]
        if bool(p.get("prior_writer_stopped")):
            argv.append("--prior-writer-stopped")
        for k, v in explicit_params.items():
            argv.extend(["--param", f"{k}={v}"])
        code, out = _invoke_cli_json(argv)
        if code == 0 and p.get("auto_drain", True):
            _run_drain_with_finalize(base_flags, release, deliver=True, scheduled=False)
        return {"ok": code == 0, "result": out, "snapshot": _load_snapshot(runs_root, config_path, release)}

    if method == "retry_step":
        from orchestrator.step_runner import AUTO_APPROVED_WRITE_COMMANDS

        phase = str(p.get("phase") or "").strip()
        step = str(p.get("step") or "").strip()
        _, orch_chk = C.load_orch(runs_root, release, config_path)
        s_def = orch_chk.workflow.step(phase, step) if (phase and step) else None
        is_auto_notify = bool(
            s_def is not None
            and not s_def.requires_approval
            and orch_chk.handler(phase, step).notification
        )
        if (
            s_def is not None
            and s_def.write_command
            and not s_def.requires_approval
            and s_def.write_command in AUTO_APPROVED_WRITE_COMMANDS
        ):
            argv = [
                *base_flags, s_def.write_command, "--release", release,
                "--execute", "--auto-approve", "--executor", "release-drainer",
            ]
        elif is_auto_notify:
            argv = [
                *base_flags, "deliver-step", "--release", release,
                "--phase", phase, "--step", step, "--json",
            ]
        else:
            argv = [
                *base_flags, "task", "--release", release,
                "--phase", phase, "--step", step, "--retry",
            ]
        code, out = _invoke_cli_json(argv)
        if code != 0 and s_def is not None and s_def.write_command in AUTO_APPROVED_WRITE_COMMANDS:
            with C.state_lock(runs_root, release):
                st_err, orch_err = C.load_orch(runs_root, release, config_path)
                rec_err = st_err.get_step(phase, step)
                exec_err = orch_err.step_execution(phase, step)
                err_msg = str(out.get("error") or out.get("message") or f"{s_def.write_command} failed (exit {code})").strip()
                if rec_err.status == "in_flight" and exec_err:
                    act = orch_err.record_external_step(phase, step, "attention", err_msg, execution_id=exec_err.get("id"))
                    C.save_state(st_err, runs_root, release)
                    C.log_actions(C.elog(runs_root, release), [act], state=st_err)
                elif rec_err.status == "pending" and not exec_err:
                    act = orch_err.fail_step(phase, step, err_msg)
                    C.save_state(st_err, runs_root, release)
                    C.log_actions(C.elog(runs_root, release), [act], state=st_err)
        if code == 0 and p.get("auto_drain", True):
            _run_drain_with_finalize(base_flags, release, deliver=True, scheduled=False)
        return {"ok": code == 0, "result": out, "snapshot": _load_snapshot(runs_root, config_path, release)}

    if method == "skip_step":
        phase = str(p.get("phase") or "").strip()
        step = str(p.get("step") or "").strip()
        reason = str(p.get("reason") or "Skipped by release owner in Release Console").strip()
        code, out = _invoke_cli_json([
            *base_flags, "skip", "--release", release,
            "--phase", phase, "--step", step, "--reason", reason, "--json",
        ])
        if code == 0 and p.get("auto_drain", True) and _has_ready_auto_work(runs_root, config_path, release):
            _run_drain_with_finalize(base_flags, release, deliver=True, scheduled=False)
        return {"ok": code == 0, "result": out, "snapshot": _load_snapshot(runs_root, config_path, release)}

    if method == "complete_manually":
        phase = str(p.get("phase") or "").strip()
        step = str(p.get("step") or "").strip()
        note = str(p.get("note") or "Completed manually in Release Console").strip()
        with C.state_lock(runs_root, release):
            _, orch = C.load_orch(runs_root, release, config_path)
            s_def = orch.workflow.step(phase, step)
            is_human = bool(s_def and (s_def.is_human_action or s_def.kind.value == "attestation"))
        if is_human:
            argv = [*base_flags, "done", "--release", release, "--phase", phase, "--step", step, "--note", note, "--json"]
        else:
            argv = [*base_flags, "complete-manually", "--release", release, "--phase", phase, "--step", step, "--note", note]
            for url in (p.get("links") or []):
                if isinstance(url, str) and url.strip():
                    argv.extend(["--evidence", url.strip()])
        code, out = _invoke_cli_json(argv)
        if code == 0 and p.get("auto_drain", True) and _has_ready_auto_work(runs_root, config_path, release):
            _run_drain_with_finalize(base_flags, release, deliver=True, scheduled=False)
        return {"ok": code == 0, "result": out, "snapshot": _load_snapshot(runs_root, config_path, release)}

    if method in ("halt", "resume"):
        reason = str(p.get("reason") or f"{method.title()} from Release Console").strip()
        code, out = _invoke_cli_json([*base_flags, method, "--release", release, "--reason", reason, "--json"])
        if code == 0 and method == "halt":
            with C.state_lock(runs_root, release):
                st_h, orch_h = C.load_orch(runs_root, release, config_path)
                if isinstance(st_h.halt, dict):
                    play_st = _probe_play_halt_status(st_h)
                    if play_st is not None and orch_h.annotate_halt(play_status=play_st).changed:
                        C.save_state(st_h, runs_root, release)
        return {"ok": code == 0, "result": out, "snapshot": _load_snapshot(runs_root, config_path, release)}

    if method == "save_partner_note":
        from orchestrator import status_email as SE

        note_text = str(p.get("note") or "").strip()[:2000]
        with C.state_lock(runs_root, release):
            st, orch = C.load_orch(runs_root, release, config_path)
            sel = orch.scheduling()
            frontier_id = sel.frontier.id if sel.frontier else None
            tracker_key = (
                "auth_rollout_status"
                if SE.uses_auth_rollout_template(st, frontier_id)
                else "partner_status"
            )
            dt_all = dict(st.drain_tracker or {})
            ps = dict(dt_all.get(tracker_key) or {})
            ps["pending_owner_note"] = note_text
            dt_all[tracker_key] = ps
            st.drain_tracker = dt_all
            C.save_state(st, runs_root, release)
        return {
            "ok": True,
            "result": {"pending_owner_note": note_text},
            "snapshot": _load_snapshot(runs_root, config_path, release),
        }

    if method == "send_partner_update":
        from orchestrator import status_email as SE

        note_text = p.get("note")
        preview_only = bool(p.get("preview"))
        r_hash = str(p.get("review_hash") or "").strip() or None
        with C.state_lock(runs_root, release):
            _, orch = C.load_orch(runs_root, release, config_path)
            out = SE.send_partner_update_now(
                orch,
                runs_root=runs_root,
                config_path=config_path,
                owner_note="" if note_text is None else str(note_text),
                preview_only=preview_only,
                review_hash=r_hash,
            )
        return {
            **out,
            "snapshot": _load_snapshot(runs_root, config_path, release),
        }

    if method == "record_skill_report":
        phase = str(p.get("phase") or "").strip()
        step = str(p.get("step") or "").strip()
        skill_name = str(p.get("skill") or "").strip()
        summary = str(p.get("summary") or "").strip()
        report_url = str(p.get("url") or "").strip()
        with C.state_lock(runs_root, release):
            st, orch = C.load_orch(runs_root, release, config_path)
            rec = st.get_step(phase, step)
            reports = list((rec.data or {}).get("skill_reports") or [])
            if report_url:
                reports = [r for r in reports if not (isinstance(r, dict) and str(r.get("url") or "").strip() == report_url)]
            reports.append({
                "skill": skill_name,
                "summary": summary[:2000],
                "url": report_url or None,
                "at": schedule.utc_now_iso(),
            })
            links = [{"name": f"/{skill_name} report", "url": report_url}] if report_url else None
            orch.annotate_step(phase, step, data={"skill_reports": reports[-10:]}, links=links)
            C.save_state(st, runs_root, release)
        return {"ok": True, "snapshot": _load_snapshot(runs_root, config_path, release)}

    if method == "execute_unblock":
        from orchestrator import health_audit as HA

        action = HA.sanitize_unblock_action(p.get("action"))
        if not action:
            return {"ok": False, "error": "Unsupported or invalid unblock action"}
        kind = action["type"]
        if kind == "sequence":
            notes: list[str] = []
            last_res: dict[str, Any] = {"ok": True}
            for sub in action["steps"]:
                sub_res = handle_rpc(
                    "execute_unblock",
                    {"release": release, "action": sub, "auto_drain": False},
                    runs_root=runs_root,
                    config_path=config_path,
                )
                last_res = sub_res if isinstance(sub_res, dict) else {"ok": False, "error": str(sub_res)}
                notes.append(f"{sub.get('label') or sub['type']}: {'OK' if last_res.get('ok', True) else last_res.get('error', 'failed')}")
                if last_res.get("ok") is False:
                    last_res["notes"] = notes
                    return last_res
            last_res["notes"] = notes
            return last_res
        if kind == "rerun_step":
            rerun_payload: dict[str, Any] = {
                "release": release,
                "phase": action["phase"],
                "step": action["step"],
                "reason": action.get("reason") or "Unblocked via AI Assistance",
                "prior_writer_stopped": bool(action.get("prior_writer_stopped")),
                "auto_drain": bool(action.get("auto_drain", p.get("auto_drain", True))),
            }
            if action.get("params"):
                rerun_payload["params"] = dict(action["params"])
            res = handle_rpc(
                "rerun_step",
                rerun_payload,
                runs_root=runs_root,
                config_path=config_path,
            )
        elif kind == "retry_step":
            res = handle_rpc(
                "retry_step",
                {
                    "release": release,
                    "phase": action["phase"],
                    "step": action["step"],
                    "auto_drain": bool(action.get("auto_drain", p.get("auto_drain", True))),
                },
                runs_root=runs_root,
                config_path=config_path,
            )
        elif kind == "complete_manually":
            res = handle_rpc(
                "complete_manually",
                {
                    "release": release,
                    "phase": action["phase"],
                    "step": action["step"],
                    "note": action.get("note") or "Completed manually via AI Assistance",
                },
                runs_root=runs_root,
                config_path=config_path,
            )
            if res.get("ok") is not False and bool(action.get("auto_drain", p.get("auto_drain", True))):
                res = handle_rpc(
                    "drain",
                    {"release": release, "deliver": True},
                    runs_root=runs_root,
                    config_path=config_path,
                )
        elif kind == "skip_step":
            res = handle_rpc(
                "skip_step",
                {
                    "release": release,
                    "phase": action["phase"],
                    "step": action["step"],
                    "reason": action.get("reason") or "Skipped via AI Assistance",
                },
                runs_root=runs_root,
                config_path=config_path,
            )
            if res.get("ok") is not False and bool(action.get("auto_drain", p.get("auto_drain", True))):
                res = handle_rpc(
                    "drain",
                    {"release": release, "deliver": True},
                    runs_root=runs_root,
                    config_path=config_path,
                )
        elif kind == "retry_failed_pipeline_stages":
            base_params = {
                "release": release,
                "phase": action["phase"],
                "step": action["step"],
            }
            prev = handle_rpc(
                "retry_failed_pipeline_stages",
                {**base_params, "confirm": False},
                runs_root=runs_root,
                config_path=config_path,
            )
            review_hash = (prev.get("preview") or {}).get("review_hash") if isinstance(prev, dict) else None
            if prev.get("ok") and review_hash:
                res = handle_rpc(
                    "retry_failed_pipeline_stages",
                    {**base_params, "confirm": True, "review_hash": review_hash},
                    runs_root=runs_root,
                    config_path=config_path,
                )
            else:
                res = prev
        elif kind == "verify_readiness":
            verify_params: dict[str, Any] = {"release": release}
            if action.get("item"):
                verify_params["item"] = action["item"]
            res = handle_rpc(
                "verify_readiness",
                verify_params,
                runs_root=runs_root,
                config_path=config_path,
            )
        elif kind == "queue_auth_ui_tests":
            prev = handle_rpc(
                "queue_auth_ui_tests",
                {"release": release, "confirm": False},
                runs_root=runs_root,
                config_path=config_path,
            )
            review_hash = (prev.get("preview") or {}).get("review_hash") if isinstance(prev, dict) else None
            if prev.get("ok") and review_hash:
                res = handle_rpc(
                    "queue_auth_ui_tests",
                    {"release": release, "confirm": True, "review_hash": review_hash},
                    runs_root=runs_root,
                    config_path=config_path,
                )
            else:
                res = prev
        elif kind == "drain":
            res = handle_rpc(
                "drain",
                {"release": release, "deliver": True},
                runs_root=runs_root,
                config_path=config_path,
            )
        else:
            return {"ok": False, "error": f"Action {kind!r} is client-only and cannot be executed server-side"}
        return res

    return {"ok": False, "error": f"Unknown console RPC method: {method!r}"}


def cmd_console_rpc(args) -> int:
    runs_root = args.runs_root
    config_path = args.config
    if getattr(args, "stdio", False):
        for raw_line in sys.stdin:
            line = raw_line.strip()
            if not line:
                continue
            req_id = None
            try:
                req = json.loads(line)
                req_id = req.get("id")
                method = str(req.get("method") or "")
                params = req.get("params") if isinstance(req.get("params"), dict) else {}
                result = handle_rpc(method, params, runs_root=runs_root, config_path=config_path)
                resp = {"jsonrpc": "2.0", "id": req_id, "result": result}
            except Exception as exc:  # noqa: BLE001
                resp = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(exc)}}
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
        return 0

    params = json.loads(args.params) if getattr(args, "params", None) else {}
    if getattr(args, "release", None):
        params.setdefault("release", args.release)
    out = handle_rpc(args.op, params, runs_root=runs_root, config_path=config_path)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if out.get("ok") else 1


def register(sub) -> None:
    sp = sub.add_parser("console-rpc", help="JSON-RPC stdio / single-shot bridge for Release Console PWA")
    sp.add_argument("--stdio", action="store_true", help="Run persistent newline-delimited JSON-RPC loop on stdio")
    sp.add_argument("--op", default="ping", help="Single-shot operation name")
    sp.add_argument("--release", default=None, help="Target release ID")
    sp.add_argument("--params", default=None, help="JSON object string of operation parameters")
    sp.set_defaults(func=cmd_console_rpc)
