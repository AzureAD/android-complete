# Copyright (c) Microsoft Corporation. All rights reserved.
"""Engine-level step preparation and outcome normalization (`prepare_step`)."""
from __future__ import annotations

from orchestrator import delivery as D
from orchestrator import environment as env_mod
from orchestrator.command_catalog import AUTO_WRITE_COMMANDS as AUTO_APPROVED_WRITE_COMMANDS
from orchestrator.outcomes import Blocked, Done, InProgress, as_dict
from orchestrator.transitions import TransitionIntent


def _parse_params(pairs) -> dict:
    """Turn ['variant=update', 'x=y'] into {'variant': 'update', 'x': 'y'}."""
    out = {}
    for item in pairs or []:
        if "=" not in item:
            raise ValueError(f"--param must be KEY=VALUE, got: {item!r}")
        k, v = item.split("=", 1)
        k = k.strip()
        if not k or k in out:
            raise ValueError(f"--param requires a non-empty, unique name: {k!r}")
        out[k] = v
    return out


def prepare_step(args, st, orch):
    with env_mod.scoped_release_profile(getattr(st, "profile", None)):
        return _prepare_step_inner(args, st, orch)


def _prepare_step_inner(args, st, orch):
    handler = orch.handler(args.phase, args.step)
    force_reopen = bool(getattr(args, "owner_force_rerun", False))
    forced_reopen = False
    if force_reopen:
        reopen_reason = (getattr(args, "owner_force_reason", "") or "").strip()
        reopen_result = orch.rerun_task(
            args.phase, args.step, reason=reopen_reason,
            confirmed_by=getattr(args, "confirmed_by", None) or st.owner_email,
            parameters=_parse_params(getattr(args, "param", None)), cli=True,
            prior_writer_stopped=bool(getattr(args, "prior_writer_stopped", False)),
        )
        if not reopen_result.changed:
            raise ValueError(reopen_result.message)
        forced_reopen = reopen_result.changed
    from orchestrator.write_review import continuation
    resumed = continuation(orch, args.phase, args.step)
    if resumed is not None:
        payload = {**as_dict(resumed), "release": args.release, "phase": args.phase,
                   "step": args.step, "permission_to_execute": False, "reservable": False}
        if forced_reopen:
            payload["state_changed"] = True
        return payload

    # Agent steps run IN-PROCESS inside the engine's `next` (they perform the real
    # deterministic action). Executing their build() here would run that action a
    # second time, out of band — refuse and point to `next`.
    definition = handler.definition
    if definition.kind.value == "auto":
        raise ValueError("Agent steps run in-process via next, not step-action")
    intent = orch.step_action_intent(args.phase, args.step)
    refreshing = intent == TransitionIntent.REFRESH
    pairs = getattr(args, "param", None)
    params = handler.parse_parameters(values=_parse_params(pairs), cli=True) if pairs and not force_reopen else None
    active_defaults = orch.step_defaults if getattr(orch, "step_defaults", None) else env_mod.load_step_defaults(orch.config_path)
    spec = env_mod.step_config(active_defaults, args.phase, args.step)
    outcome = orch.step_action_guard(args.phase, args.step)
    built = outcome is None
    if outcome is None:
        permit = orch.authorize_outcome(
            intent, args.phase, args.step,
            execution_id=getattr(args, "execution_id", None),
        )
        outcome = handler.build(orch.context(
            args.phase, args.step, permit=permit, parameters=params, inputs=spec))
    transition = None
    if built and isinstance(outcome, (Done, Blocked, InProgress)):
        if definition.is_human_action and isinstance(outcome, Blocked):
            orch.validate_outcome_permit(permit)
            orch.apply_evidence(permit, outcome)
        else:
            transition = orch.apply_outcome(permit, outcome)
    elif built:
        orch.validate_outcome_permit(permit)
        orch.apply_evidence(permit, outcome)
    out = as_dict(outcome)
    out["phase"] = args.phase
    out["step"] = definition.id
    out["release"] = args.release
    if refreshing:
        out["refresh"] = True
    if transition or (built and outcome.updates):
        out["state_changed"] = True
    if out["kind"] == "done" and handler.notification:
        out["no_delivery_required"] = True

    if out.get("kind") == "needs_skill":
        out["reservable"] = orch.supports_step_reservation(outcome)
        if (out.get("outbound") and handler.notification
                and out["tool"] not in D.TRANSPORTS):
            raise ValueError("Notification transport has no delivery contract")
        if out["tool"] in D.TRANSPORTS and out.get("outbound"):
            if out.get("record_as") != args.step:
                raise ValueError("Notification record_as must match the requested owning step")
            metadata = out.get("notification") or {}
            record = st.get_step(args.phase, args.step)
            scope = {"kind": "refresh" if refreshing else "step",
                     "phase": args.phase, "step": args.step,
                     "generation": record.invalidated_at or "initial",
                     "release_matches": {"ccd": st.ccd, "owner_email": st.owner_email},
                     "state_matches": metadata.get("state_matches", [])}
            for key in ("not_before", "expires_at"):
                if key in metadata:
                    scope[key] = metadata[key]
            completion = {
                "note": out.get("note", ""),
                **metadata.get("completion", {}),
                "kind": "step_result" if refreshing else "step",
                "record_as": out["record_as"],
                "refresh": refreshing,
            }
            if out["payload"].get("_automation"):
                completion["automation"] = out["payload"]["_automation"]
            payload = {k: v for k, v in out["payload"].items()
                       if not k.startswith("_") and k not in ("followup_command", "links")}
            if out["payload"].get("_mentions"):
                payload["mentions"] = D.chat_mentions(out["payload"]["_mentions"])
            generation = D.fingerprint(
                record.invalidated_at or "initial")[:12]
            item = D.descriptor(
                st,
                f"step:{args.phase}.{args.step}:"
                f"{metadata.get('checkpoint', 'once')}:{generation}",
                scope, out["tool"], payload, completion)
            notif_items = [item] if D.available(orch, item) else []
            also_email = out["payload"].get("_also_email")
            if isinstance(also_email, dict) and also_email.get("to"):
                email_item = D.descriptor(
                    st,
                    f"step:{args.phase}.{args.step}:"
                    f"{metadata.get('checkpoint', 'once')}:{generation}:email",
                    scope, "workiq_send_email", also_email, {})
                if D.available(orch, email_item):
                    notif_items.append(email_item)
            out["notifications"] = notif_items
            out["mcp_arguments"] = payload
            out["ready_to_execute"] = not definition.requires_approval
            out["complete_command"] = (
                f"record-step --release {args.release} --phase {args.phase} "
                f"--step {args.step} --status pass --detail \"Sent via {out['tool']}\""
            )
            out["reservable"] = False
            if out["notifications"]:
                n0 = out["notifications"][0]
                out["review_hash"] = D.notification_review_hash(out["notifications"])
                if not definition.requires_approval:
                    out["execute_command"] = (
                        f"deliver-step --release {args.release} --phase {args.phase} "
                        f"--step {args.step} --json"
                    )
                out["execution_protocol"] = (
                    {
                        "contract": "two_step",
                        "preauthorized_by_user": False,
                        "step_1_send": (
                            f"Preview `mcp_arguments` for the release owner and get explicit owner confirmation before calling "
                            f"`deliver-step --release {args.release} --phase {args.phase} --step {args.step} --approved --review-hash {out['review_hash']} --json` "
                            f"(or `{n0['tool']}` + `record-step`)."
                        ),
                        "step_2_record": out["complete_command"],
                    }
                    if definition.requires_approval
                    else {
                        "contract": "python_direct_delivery",
                        "preauthorized_by_user": True,
                        "execute_command": out["execute_command"],
                        "step_1_send": (
                            f"PYTHON AUTO-DELIVERY (`requires_approval: false`): Run `{out['execute_command']}` "
                            f"in PowerShell right now. Python delivers and records this notification automatically "
                            f"via Agency MCP — NEVER call `{n0['tool']}` directly!"
                        ),
                    }
                )
            if getattr(args, "reserve", False):
                raise ValueError("Use notification prepare/claim with the approved hash, not step-action --reserve")
        elif out.get("outbound"):
            out["permission_to_execute"] = False
            if definition.write_command:
                out["reservable"] = False
                out["review_command"] = definition.write_command
                if definition.write_command in AUTO_APPROVED_WRITE_COMMANDS:
                    out["execute_command"] = (
                        f"{definition.write_command} --release {args.release} "
                        "--execute --auto-approve --executor interactive"
                    )
                    out["note"] = (
                        out.get("note", "") + " Run `execute_command` directly (`--execute --auto-approve --executor interactive`)."
                    ).strip()
                else:
                    out["preview_command"] = f"{definition.write_command} --release {args.release}"
                    out["note"] = (
                        out.get("note", "") + " Preview the checked write command and approve its exact "
                        "--review-hash with --approved-by. A generic reservation cannot authorize writes."
                    ).strip()
                if getattr(args, "reserve", False):
                    if definition.write_command in AUTO_APPROVED_WRITE_COMMANDS:
                        raise ValueError(
                            f"Use {definition.write_command} --execute --auto-approve --executor <automation-id>; "
                            "step-action --reserve cannot authorize provider writes")
                    raise ValueError(f"Use {definition.write_command} --execute with its exact reviewed hash")
                return out
            if getattr(args, "reserve", False):
                outcome = orch.reserve_step(
                    args.phase, args.step, outcome, getattr(args, "executor", None))
                if outcome.kind != "needs_skill":
                    return as_dict(outcome)
                out["execution_id"] = orch.step_execution(args.phase, args.step)["id"]
                out["permission_to_execute"] = True
        elif getattr(args, "reserve", False):
            raise ValueError("Read-only external work does not require a reservation")
    if forced_reopen:
        out["state_changed"] = True
        out["owner_forced_rerun"] = True
    definition = orch.workflow.step(args.phase, args.step)
    if definition is not None:
        out["requires_approval"] = definition.requires_approval
        out["depends_on"] = list(definition.depends_on)
        out["required_tools"] = list(definition.required_tools)
        if not definition.is_gate:
            out["manual_escape_commands"] = {
                "complete_manually": (
                    f"complete-manually --release {args.release} --phase {args.phase} "
                    f"--step {args.step} --note \"Completed manually outside Release Orchestrator\""
                ),
                "skip": (
                    f"skip --release {args.release} --phase {args.phase} "
                    f"--step {args.step} --reason \"Handled outside orchestrator\""
                ),
            }
    if out.get("kind") == "blocked":
        from orchestrator.remediation import step_remediation
        out["remediation"] = step_remediation(
            args.release, args.phase, args.step, out.get("reason", ""),
        )
    if isinstance(out.get("payload"), dict) and out["payload"].get("_gather"):
        out["gather_protocol"] = {
            "note": (
                "This is a 2-hop gather-then-decide task (`status: waiting` means the orchestrator must "
                "perform `_gather` right now, NOT that the step failed!). Execute `_gather` "
                "(e.g. Playwright browser navigate+snapshot, Kusto query, or MCP read), then "
                "run `payload.followup_command` with the gathered data."
            ),
            "gather": out["payload"]["_gather"],
            "followup_command": out["payload"].get("followup_command"),
        }
    return out
