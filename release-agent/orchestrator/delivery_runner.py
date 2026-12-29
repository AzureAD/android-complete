# Copyright (c) Microsoft Corporation. All rights reserved.
"""Engine-level notification delivery runner (offer -> claim -> send -> finish)."""
from __future__ import annotations

from types import SimpleNamespace

from orchestrator import cli_common as C, delivery as D, environment as env_mod
from orchestrator.agency_mcp import (
    AgencyAmbiguousDeliveryError,
    MCPCaller,
    call_mcp_tool,
    send_notification,
)
from orchestrator.step_runner import prepare_step


def finish(orch, notification_id):
    record = orch.state.notification_deliveries[notification_id]
    D.validate_record(orch, record)
    if D.is_progress_receipt(record):
        return False
    if record["status"] != "sent":
        raise ValueError("Completion requires a confirmed successful delivery")
    if record.get("completion"):
        return False
    D.require_receipt(record)
    item, st = record["descriptor"], orch.state
    scope, completion = item["scope"], item["completion"]
    reason = D.scope_reason(orch, scope, acknowledgement=True)
    if reason.startswith("invalid release state:"):
        raise ValueError(reason)
    if reason in ("release suspended or unsigned",
                  "owner timezone unavailable; repair configuration or tzdata"):
        return False
    if reason:
        record["completion"] = {"status": "suppressed", "reason": reason, "at": D.now_iso()}
        return True
    sent_at = record["attempts"][-1]["acknowledged_at"]
    kind = completion.get("kind")
    if kind in ("step", "step_result", "step_data"):
        pid = scope["phase"]
        sid = completion["record_as"] if kind == "step" else scope["step"]
        step = st.get_step(pid, sid)
        refreshing_result = kind == "step_result" and bool(completion.get("refresh"))
        if refreshing_result or step.status not in ("done", "skipped"):
            if kind in ("step", "step_result"):
                execution_id = (
                    record["attempts"][-1]["id"]
                    if kind == "step"
                    else completion.get("execution_id")
                )
                orch.record_external_step(pid, sid, completion.get("status", "pass"),
                                          completion.get("note", "Notification delivered"),
                                          execution_id=execution_id,
                                          refresh=bool(completion.get("refresh")))
                step = st.get_step(pid, sid)
            data = dict(completion.get("data", {}))
            for key in completion.get("stamp", []):
                if key not in step.data:
                    data[key] = sent_at
            orch.annotate_step(
                pid,
                sid,
                data=data,
                links=completion.get("links") if "links" in completion else None,
                by="external" if kind in ("step", "step_result") else None,
            )
        elif kind == "step_data" and scope["kind"] == "phase" and step.status == "done":
            # A recurring phase-owned worker can outlive its initial trigger step.
            data = dict(completion.get("data", {}))
            for key in completion.get("stamp", []):
                if key not in step.data:
                    data[key] = sent_at
            orch.annotate_step(
                pid,
                sid,
                data=data,
                links=completion.get("links") if "links" in completion else None,
            )
    if completion.get("checkpoint"):
        transition = orch.record_notification_evidence(notification_id)
        if transition.kind != "annotated":
            raise ValueError(transition.message)
    record["completion"] = {"status": "applied", "at": D.now_iso()}
    return True


def _prod_created_meeting_chat_ids(st, config_path: str | None = None) -> set[str]:
    """Identify bound Bug Bash meeting chat IDs whose invite included production DLs,
    so a `prod`-originated meeting chat is never posted to under `test` profile."""
    from orchestrator import environment as env

    raw = env.load_raw_environment(config_path)
    prod_invite_dls = {
        str(a).strip().casefold()
        for a in (((raw.get("profiles") or {}).get("prod") or {}).get("emails") or {}).get("bug_bash_invite") or ()
        if a
    }
    if not prod_invite_dls:
        return set()
    has_prod_invite = False
    for rec in (st.notification_deliveries or {}).values():
        if not isinstance(rec, dict):
            continue
        desc = rec.get("descriptor") if isinstance(rec.get("descriptor"), dict) else {}
        if desc.get("tool") != "workiq_create_event":
            continue
        attendees = ((desc.get("payload") or {}).get("attendees") or ())
        if any(str(a).strip().casefold() in prod_invite_dls for a in attendees):
            has_prod_invite = True
            break
    if not has_prod_invite:
        return set()
    chat_data = st.get_step("bug_bash", "activate_chat").data or {}
    cid = str(chat_data.get("chat_id") or "").strip()
    return {cid} if cid else set()


def deliver_descriptor_items(
    runs_root: str,
    release: str,
    config: str,
    items: list[dict],
    *,
    executor: str = "engine-agency-mcp",
    mcp_caller: MCPCaller | None = None,
    as_of=None,
) -> list[dict]:
    """Durably offer, claim-before-IO, send via Agency MCP, and finalize notification descriptors."""
    if not items:
        return []
    st_pre = C.load_state(runs_root, release)
    with env_mod.scoped_release_profile(getattr(st_pre, "profile", None)):
        return _deliver_descriptor_items_inner(
            runs_root, release, config, items,
            executor=executor, mcp_caller=mcp_caller, as_of=as_of,
        )


def _deliver_descriptor_items_inner(
    runs_root: str,
    release: str,
    config: str,
    items: list[dict],
    *,
    executor: str = "engine-agency-mcp",
    mcp_caller: MCPCaller | None = None,
    as_of=None,
) -> list[dict]:
    if mcp_caller is None:
        mcp_caller = call_mcp_tool
    results: list[dict] = []
    if not items:
        return results
    st, orch = C.load_orch(runs_root, release, config, as_of)
    blocked_meetings = _prod_created_meeting_chat_ids(st, config)
    for item in items:
        D.offer(orch, item)
        try:
            claimed = D.claim(orch, item["id"], item["hash"], executor)
        except ValueError as exc:
            results.append({
                "status": "skipped",
                "notification_id": item["id"],
                "reason": str(exc),
            })
            continue
        C.save_state(st, runs_root, release)
        if claimed.get("status") == "already_sent":
            results.append({"status": "already_sent", "notification_id": item["id"]})
            continue
        tool_name = claimed["tool"]
        try:
            sent_info = send_notification(
                tool_name,
                claimed["payload"],
                owner_email=st.owner_email,
                mcp_caller=mcp_caller,
                blocked_meeting_chat_ids=blocked_meetings,
            )
        except AgencyAmbiguousDeliveryError as exc:
            err_text = str(exc).strip() or exc.__class__.__name__
            D.result(
                orch,
                item["id"],
                claimed["execution_id"],
                "uncertain",
                f"Agency MCP outcome uncertain after dispatch (fenced against resend): {err_text}",
            )
            C.save_state(st, runs_root, release)
            results.append({
                "status": "uncertain",
                "notification_id": item["id"],
                "tool": tool_name,
                "error": err_text,
            })
            continue
        except Exception as exc:
            err_text = str(exc).strip() or exc.__class__.__name__
            D.result(
                orch,
                item["id"],
                claimed["execution_id"],
                "not_sent",
                f"Agency MCP transport failed before confirmation: {err_text}",
            )
            C.save_state(st, runs_root, release)
            results.append({
                "status": "failed",
                "notification_id": item["id"],
                "tool": tool_name,
                "error": err_text,
            })
            continue

        via = f"agency:{sent_info['server']}.{sent_info['mcp_tool']}"
        resp_obj = sent_info.get("response") if isinstance(sent_info.get("response"), dict) else {}
        if tool_name in D.EXACT_PAYLOAD_RECEIPT_TOOLS:
            receipt = D.exact_payload_receipt(claimed, {"via": via, **resp_obj})
        else:
            receipt = {"via": via, **resp_obj}
        evidence = f"Delivered silently via {via}"
        D.result(orch, item["id"], claimed["execution_id"], "sent", evidence, receipt=receipt)
        C.save_state(st, runs_root, release)
        finish(orch, item["id"])
        D.prune_progress(orch)
        C.save_state(st, runs_root, release)
        results.append({
            "status": "done",
            "notification_id": item["id"],
            "tool": tool_name,
            "via": via,
            "target": claimed.get("target"),
        })
    return results


def _auto_resolve_gather_params(
    st,
    orch,
    phase: str,
    step: str,
    *,
    mcp_caller: MCPCaller,
) -> tuple[list[str] | None, str | None]:
    """Delegate optional two-stage notification gather resolution to the owning step module."""
    if mcp_caller is not call_mcp_tool or not getattr(st, "owner_email", None):
        return None, None
    import steps as steps_pkg
    mod = steps_pkg.get_step(phase, step)
    resolver = getattr(mod, "auto_resolve_gather_params", None) if mod is not None else None
    if callable(resolver):
        return resolver(st, orch, mcp_caller)
    return None, None


def deliver_one_step(
    runs_root: str,
    release: str,
    config: str,
    phase: str,
    step: str,
    *,
    approved: bool = False,
    review_hash: str | None = None,
    param: list[str] | None = None,
    executor: str = "engine-agency-mcp",
    mcp_caller: MCPCaller | None = None,
) -> dict:
    """Prepare, claim, send via Agency MCP, and finalize a single notification step."""
    st_pre = C.load_state(runs_root, release)
    with env_mod.scoped_release_profile(getattr(st_pre, "profile", None)):
        return _deliver_one_step_inner(
            runs_root, release, config, phase, step,
            approved=approved, review_hash=review_hash, param=param,
            executor=executor, mcp_caller=mcp_caller,
        )


def _deliver_one_step_inner(
    runs_root: str,
    release: str,
    config: str,
    phase: str,
    step: str,
    *,
    approved: bool = False,
    review_hash: str | None = None,
    param: list[str] | None = None,
    executor: str = "engine-agency-mcp",
    mcp_caller: MCPCaller | None = None,
) -> dict:
    if mcp_caller is None:
        mcp_caller = call_mcp_tool
    st, orch = C.load_orch(runs_root, release, config)
    definition = orch.workflow.step(phase, step)
    if definition is None:
        raise ValueError(f"Unknown workflow step: {phase}.{step}")
    handler = orch.handler(phase, step)
    if not handler.notification:
        raise ValueError(f"Step {phase}.{step} is not a notification step")
    clean_hash = str(review_hash or "").strip()
    if definition.requires_approval:
        if not approved:
            raise ValueError(
                f"Step {phase}.{step} requires explicit owner approval; preview first and pass --approved --review-hash <sha256:...>."
            )
        if not clean_hash.startswith("sha256:") or len(clean_hash) != 71:
            raise ValueError(
                f"Step {phase}.{step} requires an exact --review-hash from preview before sending."
            )
    elif clean_hash and (not clean_hash.startswith("sha256:") or len(clean_hash) != 71):
        raise ValueError(f"Invalid notification --review-hash {clean_hash!r}; expected sha256:<64-hex>.")

    record_before = st.get_step(phase, step)
    if record_before.status in ("done", "skipped"):
        return {
            "status": "already_done",
            "release": release,
            "phase": phase,
            "step": step,
            "step_status": record_before.status,
            "note": record_before.note,
        }

    prep_args = SimpleNamespace(
        runs_root=runs_root,
        release=release,
        config=config,
        phase=phase,
        step=step,
        param=param,
        execution_id=None,
        reserve=False,
        owner_force_rerun=False,
        owner_force_reason="",
        confirmed_by=st.owner_email,
        prior_writer_stopped=False,
    )
    out = prepare_step(prep_args, st, orch)
    if out.get("state_changed"):
        C.save_state(st, runs_root, release)

    if out.get("kind") == "done" and out.get("no_delivery_required"):
        C.save_state(st, runs_root, release)
        C.elog(runs_root, release).log(
            "step_recorded", phase=phase, step=step, status="pass",
            driver=out.get("summary") or "no delivery required",
        )
        return {
            "status": "done",
            "release": release,
            "phase": phase,
            "step": step,
            "no_delivery_required": True,
            "summary": out.get("summary") or out.get("note") or "No delivery required",
        }

    if out.get("kind") == "in_progress":
        C.save_state(st, runs_root, release)
        return {
            "status": "in_flight",
            "release": release,
            "phase": phase,
            "step": step,
            "summary": out.get("note") or "Step remains active (in-flight)",
        }

    if out.get("kind") == "blocked":
        C.save_state(st, runs_root, release)
        return {
            "status": "blocked",
            "release": release,
            "phase": phase,
            "step": step,
            "summary": out.get("summary") or out.get("reason") or "Step blocked",
        }

    items = out.get("notifications") or []
    has_gather_param = any(
        not str(entry).strip().lower().startswith("force=")
        for entry in (param or [])
    )
    if not items and not has_gather_param:
        auto_params, tmp_cleanup = _auto_resolve_gather_params(
            st, orch, phase, step, mcp_caller=mcp_caller
        )
        if auto_params:
            try:
                st, orch = C.load_orch(runs_root, release, config)
                prep_args.param = [*(param or []), *auto_params]
                out = prepare_step(prep_args, st, orch)
                if out.get("state_changed"):
                    C.save_state(st, runs_root, release)
                items = out.get("notifications") or []
            finally:
                if tmp_cleanup:
                    try:
                        import os
                        os.remove(tmp_cleanup)
                    except OSError:
                        pass

    if not items:
        return {
            "status": "needs_gather",
            "release": release,
            "phase": phase,
            "step": step,
            "summary": out.get("summary") or "Step requires gather inputs before sending",
        }

    actual_hash = D.notification_review_hash(items)
    if clean_hash and clean_hash != actual_hash:
        raise ValueError(
            f"Notification review_hash for {phase}.{step} is stale "
            "(payload, recipients, or profile changed after preview); preview again before sending."
        )

    item = items[0]
    D.offer(orch, item)
    claimed = D.claim(orch, item["id"], item["hash"], executor)
    C.save_state(st, runs_root, release)
    if claimed.get("status") == "already_sent":
        companion_deliveries = []
        if len(items) > 1:
            companion_deliveries = deliver_descriptor_items(
                runs_root,
                release,
                config,
                items[1:],
                executor=executor,
                mcp_caller=mcp_caller,
            )
            st, orch = C.load_orch(runs_root, release, config)
        finish(orch, item["id"])
        D.prune_progress(orch)
        C.save_state(st, runs_root, release)
        return {
            "status": "already_sent",
            "release": release,
            "phase": phase,
            "step": step,
            "notification_id": item["id"],
            **({"companion_deliveries": companion_deliveries} if companion_deliveries else {}),
        }

    tool_name = claimed["tool"]
    connector = "agency_mcp"
    blocked_meetings = _prod_created_meeting_chat_ids(st, config)
    try:
        sent_info = send_notification(
            tool_name,
            claimed["payload"],
            owner_email=st.owner_email,
            mcp_caller=mcp_caller,
            blocked_meeting_chat_ids=blocked_meetings,
        )
    except AgencyAmbiguousDeliveryError as exc:
        err_text = str(exc).strip() or exc.__class__.__name__
        D.result(
            orch,
            item["id"],
            claimed["execution_id"],
            "uncertain",
            f"Agency MCP outcome uncertain after dispatch (fenced against resend): {err_text}",
        )
        C.save_state(st, runs_root, release)
        C.elog(runs_root, release).log(
            "step_failed", phase=phase, step=step, tool=connector, detail=f"uncertain: {err_text}"
        )
        return {
            "status": "uncertain",
            "release": release,
            "phase": phase,
            "step": step,
            "tool": tool_name,
            "notification_id": item["id"],
            "error": (
                f"Agency MCP outcome uncertain after dispatch ({err_text}); "
                "delivery is fenced against automatic resend until owner review."
            ),
        }
    except Exception as exc:
        err_text = str(exc).strip() or exc.__class__.__name__
        D.result(
            orch,
            item["id"],
            claimed["execution_id"],
            "not_sent",
            f"Agency MCP transport failed: {err_text}",
        )
        act = orch.fail_step(phase, step, err_text, tool=connector)
        C.save_state(st, runs_root, release)
        C.elog(runs_root, release).log(
            "step_failed", phase=phase, step=step, tool=connector, detail=err_text
        )
        return {
            "status": "failed",
            "release": release,
            "phase": phase,
            "step": step,
            "tool": tool_name,
            "error": act.message,
        }

    via = f"agency:{sent_info['server']}.{sent_info['mcp_tool']}"
    resp_obj = sent_info.get("response") if isinstance(sent_info.get("response"), dict) else {}
    if tool_name in D.EXACT_PAYLOAD_RECEIPT_TOOLS:
        receipt = D.exact_payload_receipt(claimed, {"via": via, **resp_obj})
    else:
        receipt = {"via": via, **resp_obj}

    evidence = f"Delivered silently via {via}"
    D.result(orch, item["id"], claimed["execution_id"], "sent", evidence, receipt=receipt)
    C.save_state(st, runs_root, release)
    companion_deliveries = []
    if len(items) > 1:
        companion_deliveries = deliver_descriptor_items(
            runs_root,
            release,
            config,
            items[1:],
            executor=executor,
            mcp_caller=mcp_caller,
        )
        st, orch = C.load_orch(runs_root, release, config)
    finish(orch, item["id"])
    D.prune_progress(orch)
    C.save_state(st, runs_root, release)
    C.elog(runs_root, release).log(
        "notification_delivered",
        phase=phase,
        step=step,
        tool=tool_name,
        via=via,
        target=claimed.get("target"),
    )
    return {
        "status": "done",
        "release": release,
        "phase": phase,
        "step": step,
        "tool": tool_name,
        "via": via,
        "target": claimed.get("target"),
        "notification_id": item["id"],
        **({"companion_deliveries": companion_deliveries} if companion_deliveries else {}),
        "summary": out.get("note") or out.get("summary") or evidence,
    }


def drain_auto_notifications(
    runs_root: str,
    release: str,
    config: str,
    *,
    executor: str = "engine-agency-mcp",
    mcp_caller: MCPCaller | None = None,
    defer_rc_report_for_ai_diagnosis: bool = False,
) -> list[dict]:
    """Deliver all currently eligible `requires_approval: false` notification steps."""
    if mcp_caller is None:
        mcp_caller = call_mcp_tool
    delivered: list[dict] = []
    attempted: set[str] = set()
    while True:
        st, orch = C.load_orch(runs_root, release, config)
        if not orch.gate.checklist().get("signed"):
            break
        selection = orch.scheduling()
        if not selection.frontier:
            break
        progressed = False
        candidate_ids = list(selection.external_pending)
        for s_ready in selection.steps:
            s_def = s_ready.definition
            if (
                s_def.phase_id == selection.frontier.id
                and s_def.id not in candidate_ids
                and s_def.pollable
                and not s_def.requires_approval
                and s_ready.status == "in_flight"
                and not s_ready.reserved
                and s_ready.prerequisites_met
                and s_ready.time_ready
            ):
                candidate_ids.append(s_def.id)
        for sid in candidate_ids:
            step_def = selection.frontier.step(sid)
            if step_def is None or step_def.key in attempted or step_def.requires_approval:
                continue
            record = selection.step(step_def.phase_id, sid)
            if record.reserved or record.status not in ("pending", "in_flight"):
                continue
            handler = orch.handler(step_def.phase_id, sid)
            if not handler.notification:
                continue
            if defer_rc_report_for_ai_diagnosis and step_def.key == "build_verify.rc_report_notify":
                from orchestrator import diagnosis as DIAG
                if any(
                    t.get("step") == "build_verify.rc_report_gate"
                    for t in DIAG.pending_diagnosis_targets(orch, runs_root, config)
                ):
                    continue
            attempted.add(step_def.key)
            res = deliver_one_step(
                runs_root,
                release,
                config,
                step_def.phase_id,
                sid,
                approved=False,
                executor=executor,
                mcp_caller=mcp_caller,
            )
            delivered.append(res)
            if res.get("status") in ("done", "failed", "blocked"):
                progressed = True

        # Deliver any step-owned sidecar notifications declared via `pending_notifications(context)`
        # (e.g. one-time Code Reviews Teams PR-review post on `finalize.integ_prs_merged`).
        import steps as steps_pkg
        st, orch = C.load_orch(runs_root, release, config)
        selection = orch.scheduling()
        if selection.frontier and selection.phase(selection.frontier.id).due:
            for s_ready in selection.steps:
                s_def = s_ready.definition
                if (
                    s_def.phase_id != selection.frontier.id
                    or s_ready.complete
                    or not s_ready.prerequisites_met
                    or not s_ready.time_ready
                ):
                    continue
                mod = steps_pkg.get_step(s_def.phase_id, s_def.id)
                sidecar_fn = getattr(mod, "pending_notifications", None) if mod is not None else None
                if not callable(sidecar_fn):
                    continue
                sidecar_key = f"sidecar:{s_def.key}"
                if sidecar_key in attempted:
                    continue
                attempted.add(sidecar_key)
                raw_specs = sidecar_fn(orch.context(s_def.phase_id, s_def.id)) or []
                descriptors = []
                for spec in raw_specs:
                    if not isinstance(spec, dict) or not spec.get("id") or not spec.get("tool"):
                        continue
                    scope = {
                        "kind": "step",
                        "phase": s_def.phase_id,
                        "step": s_def.id,
                    }
                    if spec.get("until_flag"):
                        scope["until_flag"] = spec["until_flag"]
                    completion = {"kind": "step_data"}
                    if spec.get("stamp"):
                        completion["stamp"] = list(spec["stamp"])
                    desc = D.descriptor(
                        st,
                        str(spec["id"]),
                        scope,
                        str(spec["tool"]),
                        dict(spec.get("payload") or {}),
                        completion,
                    )
                    if D.available(orch, desc):
                        descriptors.append(desc)
                if descriptors:
                    res_list = deliver_descriptor_items(
                        runs_root,
                        release,
                        config,
                        descriptors,
                        executor=executor,
                        mcp_caller=mcp_caller,
                    )
                    delivered.extend(res_list)
                    if any(r.get("status") == "done" for r in res_list):
                        progressed = True
        if not progressed:
            break
    return delivered
