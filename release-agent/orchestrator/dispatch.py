"""Read-only host dispatch and handoff policy for every workflow phase."""
from __future__ import annotations

from orchestrator.release_contract import DispatchAction, LifecycleStatus


def _held_resume_command(release: str, step, execution: dict | None) -> str:
    execution = execution or {}
    if step.kind.value == "auto":
        return f"task --release {release} --phase {step.phase_id} --step {step.id} --retry"
    execution_id = execution.get("id")
    if not execution_id:
        return f"step-action --release {release} --phase {step.phase_id} --step {step.id}"
    return (
        f"step-action --release {release} --phase {step.phase_id} --step {step.id} "
        f"--execution-id {execution_id}"
    )


def phase_plan(orch, selection, readiness):
    release = orch.state.release_id
    base = {
        "phase": selection.frontier.id if selection.frontier else None,
        "as_of": orch.as_of.isoformat(),
        "pending_work": [], "held_work": [], "deferred_work": [],
        "handoff_command": f"status --release {release} --details --handoff --json --no-pipeline-check",
        "permission_to_execute": False, "permission_to_send": False,
    }
    if selection.suspension in (
        LifecycleStatus.HALTED.value,
        LifecycleStatus.CANCELLED.value,
        "denied",
    ):
        return {**base, "next_action": DispatchAction.RESOLVE_RELEASE_HOLD.value, "continue_automatically": False,
                "may_return_to_user": True,
                "instruction": f"Release hold ({selection.suspension}); no new phase work is authorized."}
    if not readiness["signed"]:
        plan = readiness["dispatch"]
        return {**base, "next_action": DispatchAction.READINESS.value, "readiness_dispatch": plan,
                "continue_automatically": plan["continue_automatically"],
                "may_return_to_user": plan["may_return_to_user"], "instruction": plan["instruction"]}
    pending, held, seen = [], [], set()
    for candidate in selection.runnable:
        step = candidate.step
        record = selection.step(step.phase_id, step.id)
        if record.status != "pending" or record.reserved or candidate.recovery:
            continue
        pending.append({
            "key": step.key, "phase": step.phase_id, "step": step.id,
            "name": step.name, "kind": "engine",
            "depends_on": list(step.depends_on),
            "required_tools": list(step.required_tools),
            "command": f"next --release {release} --pending-only --json",
            "instruction": "Run pending engine work once; do not retry recorded failures or poll in-flight work in a tight loop.",
        })
        seen.add(step.key)
    for sid in selection.scout_pending:
        step = selection.frontier.step(sid)
        record = selection.step(step.phase_id, sid)
        continuation = bool(orch.step_execution(step.phase_id, sid).get("write_progress"))
        if step.key in seen or ((record.status != "pending" or record.reserved) and not continuation):
            continue
        handler = orch.handler(step.phase_id, sid)
        is_notification = bool(handler.notification)
        auto_deliver_cmd = (
            f"deliver-step --release {release} --phase {step.phase_id} --step {sid} --json"
            if is_notification and not step.requires_approval
            else f"step-action --release {release} --phase {step.phase_id} --step {sid}"
        )
        pending.append({
            "key": step.key, "phase": step.phase_id, "step": sid,
            "name": step.name, "kind": "scout",
            "requires_approval": step.requires_approval,
            "outbound_notification": is_notification,
            "depends_on": list(step.depends_on),
            "required_tools": list(step.required_tools),
            "command": auto_deliver_cmd,
            "fail_command": f"fail-step --release {release} --phase {step.phase_id} --step {sid} --reason <specific-failure-reason>",
            "write_command": step.write_command,
            "continuation": continuation,
            "instruction": (
                "This step requires explicit human approval (`requires_approval: true`): exhaust all "
                "other runnable steps that do not require approval first, preview the exact payload/plan, "
                "then hold ONLY this step with `--hold-step` and prompt the owner to approve before executing."
                if step.requires_approval else (
                    "PYTHON AUTO-DELIVERY (`requires_approval: false`): Run `command` (`deliver-step ... --json`) "
                    "or `next --release " + release + " --deliver --json` directly in PowerShell. Python sends "
                    "silently via Agency MCP and records completion — NEVER call `workiq_send_*` or `m_ask_user`!"
                    if is_notification else
                    "SILENT AUTOMATED TASK (`requires_approval: false`): Execute silently (`step-action` -> "
                    "gather/execute -> followup/record command). Do NOT call `m_ask_user` and do NOT pause!"
                )
            ),
        })
    # Order: engine steps -> non-send Scout gather/write steps (e.g. lockdown) -> outbound notifications -> requires_approval:true
    pending.sort(key=lambda item: (
        1 if item.get("kind") == "scout" else 0,
        1 if item.get("requires_approval") else 0,
        1 if item.get("outbound_notification") else 0,
    ))
    if selection.frontier:
        for item in selection.steps:
            step = item.definition
            if step.phase_id != selection.frontier.id or item.complete or not item.prerequisites_met:
                continue
            if item.status in ("blocked", "running", "in_flight") or item.reserved:
                execution = orch.step_execution(step.phase_id, step.id)
                pollable = bool(item.status == "in_flight" and (step.pollable or step.kind.value == "auto"))
                held.append({
                    "key": step.key, "phase": step.phase_id, "step": step.id,
                    "status": item.status, "owned": item.reserved,
                    "pollable": pollable,
                    "execution_id": execution.get("id") if execution else None,
                    "resume_command": _held_resume_command(release, step, execution),
                    "instruction": (
                        "In-flight async work: reconcile once via `resume_command` (never trigger a duplicate run)."
                        if pollable else
                        "Preserve ownership and use the owning recovery/poll/input protocol; no automatic replay."
                    ),
                })
    action = (
        DispatchAction.RUN_PHASE_WORK.value if pending else
        DispatchAction.RESOLVE_PHASE_HOLD.value if held else
        DispatchAction.COMPLETE.value if selection.frontier is None else
        DispatchAction.SCHEDULED.value if selection.status == LifecycleStatus.SCHEDULED.value
        else DispatchAction.OWNER_OR_WAIT.value
    )
    return {
        **base, "pending_work": pending, "held_work": held,
        "next_action": action, "continue_automatically": bool(pending),
        "may_return_to_user": not pending,
        "instruction": (
            "Scout must exhaust every eligible independent task before returning or asking for an owner decision. "
            "A sibling block or pending gate is not a dispatch veto. Execute the queue, re-read status after each "
            "result, and discover newly eligible work. Do not retry blocked/unknown actions or bypass consent."
            if pending else
            "No unattempted phase work is executable. Preserve real holds, ownership, dependencies and scheduling; "
            "present the actual owner decision or wait, not a claim that unfinished work succeeded."),
    }


def handoff_plan(plan, holds):
    """Transient host-reported input boundaries, never completion or provider proof."""
    if holds and plan["next_action"] != DispatchAction.RUN_PHASE_WORK.value:
        raise ValueError("--hold-step only applies to currently queued phase tasks")
    reasons = {}
    queued = {item["key"]: item for item in plan["pending_work"]}
    for value in holds or ():
        key, sep, reason = value.partition("=")
        if (not sep or key not in queued or queued[key]["kind"] != "scout"
                or key in reasons or not reason.strip()):
            raise ValueError("--hold-step requires a unique queued Scout key=actual input/consent/recovery reason")
        reasons[key] = reason.strip()
    if not reasons:
        return plan
    remaining = [item for item in plan["pending_work"] if item["key"] not in reasons]
    deferred = [{**queued[key], "reason": reason, "verification": "host_reported_not_provider_verified"}
                for key, reason in reasons.items()]
    return {
        **plan, "pending_work": remaining, "deferred_work": deferred,
        "next_action": (
            DispatchAction.RUN_PHASE_WORK.value
            if remaining
            else DispatchAction.RESOLVE_HOST_INPUT.value
        ),
        "continue_automatically": bool(remaining), "may_return_to_user": not remaining,
        "instruction": plan["instruction"] if remaining else
        "Independent work is exhausted. Show these exact host-reported input/consent/recovery needs. "
        "Deferred tasks remain incomplete; this handoff grants no write, send, retry or approval permission.",
    }


def owner_prompt_payload(report: dict) -> dict | None:
    """Structured owner prompt derived from a status snapshot."""
    plan = report.get("work_dispatch") or {}
    if plan.get("pending_work") or not plan.get("may_return_to_user", True):
        return None
    if plan.get("deferred_work"):
        return None
    import steps as steps_pkg

    def _is_long_running(held_item: dict) -> bool:
        mod = steps_pkg.get_step(held_item.get("phase") or "", held_item.get("step") or "")
        return bool(
            held_item.get("status") == "in_flight"
            and not held_item.get("owned")
            and mod is not None
            and getattr(mod, "LONG_RUNNING_IN_FLIGHT", False)
        )

    long_running_held = [h for h in (plan.get("held_work") or []) if _is_long_running(h)]
    non_blocked_held = [
        h for h in (plan.get("held_work") or [])
        if (h.get("status") != "blocked" or h.get("owned")) and not _is_long_running(h)
    ]
    if non_blocked_held:
        return None
    if plan.get("next_action") not in (
        DispatchAction.OWNER_OR_WAIT.value,
        DispatchAction.RESOLVE_PHASE_HOLD.value,
    ):
        return None

    gate = report.get("gate")
    if gate and gate.get("kind") != "denied":
        below_legs = list(gate.get("below_threshold_legs") or [])
        if gate.get("phase") == "build_verify" and gate.get("step") == "rc_report_gate" and below_legs:
            return {
                "ready": True,
                "kind": "gate_decision",
                "phase": gate.get("phase"),
                "step": gate.get("step"),
                "resume_on_resolve": True,
                "threshold_blocked": True,
                "below_threshold_legs": below_legs,
                "question": (
                    f"RC quality gate '{gate.get('step_name')}' for release {report.get('release_id')} is "
                    f"ON HOLD — below 90% threshold: {'; '.join(below_legs)}. "
                    "Standard approval is blocked until all 3 UI legs clear >=90%."
                ),
                "answers": [
                    {
                        "title": "Keep on hold & investigate / rerun failing UI leg",
                        "description": "Investigate failing tests, retry in ADO, and rerun verification (`auth_ecs_ui` or `orchestrator_health`).",
                        "action": "hold",
                    },
                    {
                        "title": "Override <90% threshold & approve (requires justification)",
                        "description": "Accept confirmed lab/infra flakiness via `approve --override-threshold --comment \"<why>\"`.",
                        "action": "approve --override-threshold",
                    },
                    {
                        "title": "Deny gate",
                        "description": "Reject this RC and keep the release on hold.",
                        "action": "deny",
                    },
                ],
                "recommendedIndex": 0,
            }
        return {
            "ready": True,
            "kind": "gate_decision",
            "phase": gate.get("phase"),
            "step": gate.get("step"),
            "resume_on_resolve": True,
            "question": (
                f"Decide gate '{gate.get('step_name')}' for release {report.get('release_id')}."
            ),
            "answers": [
                {
                    "title": "Approve gate",
                    "description": "Approve this gate and continue automatic progression.",
                    "action": "approve",
                },
                {
                    "title": "Deny gate",
                    "description": "Stop progression and keep the release on hold.",
                    "action": "deny",
                },
                {
                    "title": "Keep on hold",
                    "description": "Leave this gate unchanged for now.",
                    "action": "hold",
                },
            ],
            "recommendedIndex": 2,
        }

    action = report.get("action")
    if not action:
        if len(long_running_held) == 1:
            lr = long_running_held[0]
            rid = report.get("release_id")
            lr_row = next(
                (s for s in (report.get("current_steps") or []) if s.get("id") == lr.get("step")),
                {},
            )
            lr_name = lr_row.get("name") or lr.get("key")
            lr_note = " ".join(str(lr_row.get("note") or "Active recurring step").split())
            return {
                "ready": True,
                "kind": "active_recurring_step",
                "phase": lr.get("phase"),
                "step": lr.get("step"),
                "resume_on_resolve": True,
                "question": (
                    f"'{lr_name}' is active on release {rid} ({lr_note}). "
                    "It posts periodic updates automatically until all tests pass or you mark it complete."
                ),
                "answers": [
                    {
                        "title": "Mark complete (stop updates & unlock gate)",
                        "description": "Close periodic updates (`complete-manually` / `done`) and continue to the Bug Bash sign-off gate.",
                        "action": "complete-manually",
                    },
                    {
                        "title": "Post an immediate update now",
                        "description": "Send a fresh progress update right now (`deliver-step --param force=true`).",
                        "action": "deliver-now",
                    },
                    {
                        "title": "Keep active (continue periodic updates)",
                        "description": "Leave running; `release-drainer` will continue posting working-hour updates.",
                        "action": "hold",
                    },
                ],
                "recommendedIndex": 2,
            }
        return None
    if action.get("reason") == "blocked":
        rid = report.get("release_id")
        step_id = action.get("step")
        step_row = next(
            (s for s in (report.get("current_steps") or []) if s.get("id") == step_id),
            {},
        )
        step_note = " ".join(str(step_row.get("note") or "").split())
        low_note = step_note.lower()
        is_ccoa_overlap = (
            step_id == "lockdown"
            and "ccoa" in low_note
            and "overlap" in low_note
        )
        if is_ccoa_overlap:
            from orchestrator.remediation import CCOA_URL
            return {
                "ready": True,
                "kind": "blocked_step",
                "phase": action.get("phase"),
                "step": step_id,
                "resume_on_resolve": True,
                "question": (
                    f"CCOA freeze overlap on release {rid}: {step_note} "
                    f"Please check the CCOA schedule ({CCOA_URL}) before choosing how to proceed:"
                ),
                "answers": [
                    {
                        "title": "Re-check CCOA schedule (retry)",
                        "description": "Re-scrape CCOA dates after updating CCD or if the CCOA schedule changed.",
                        "action": "retry",
                    },
                    {
                        "title": "Shift CCD outside lockdown (set new date)",
                        "description": "Pick a new Code Complete Date outside the CCOA freeze (set-ccd) and re-verify.",
                        "action": "rerun",
                    },
                    {
                        "title": "Checked CCOA dates — rollout avoids freeze",
                        "description": "Confirm you reviewed CCOA dates and verified production rollout stages will not deploy during the freeze.",
                        "action": "complete-manually",
                    },
                    {
                        "title": "Waive — approved CCOA lockdown exception",
                        "description": "Only after checking CCOA dates: waive with your approved CCOA exception / justification (do not skip blindly).",
                        "action": "override",
                    },
                    {
                        "title": "Keep blocked while checking CCOA dates",
                        "description": "Leave held while you inspect the CCOA schedule and coordinate release/rollout timing.",
                        "action": "hold",
                    },
                ],
                "recommendedIndex": 4,
            }
        if step_id == "activate_chat":
            return {
                "ready": True,
                "kind": "blocked_step",
                "phase": action.get("phase"),
                "step": step_id,
                "resume_on_resolve": True,
                "question": (
                    f"Bug Bash chat activation on release {rid} ({step_note or 'automatic lookup unavailable'}). "
                    "To activate manually: 1) Open the Bug Bash invite in Outlook/Teams Calendar and click "
                    "'Chat with participants' (send a quick message if needed). 2) Click '...' -> 'Copy link' "
                    "on the chat/message. How would you like to proceed?"
                ),
                "answers": [
                    {
                        "title": "Share Teams chat link (manual activation)",
                        "description": "Paste the copied Teams meeting-chat link so Scout extracts & binds the chat ID (`record-bugbash-chat --chat-link`).",
                        "action": "provide-chat-link",
                    },
                    {
                        "title": "Retry automatic chat lookup",
                        "description": "Re-check via native WorkIQ / Teams connectors after opening the meeting chat.",
                        "action": "retry",
                    },
                    {
                        "title": "Post updates manually instead",
                        "description": "Skip automated chat binding (`skip`) and generate read-only updates via `bugbash-progress`.",
                        "action": "override",
                    },
                    {
                        "title": "Keep blocked for now",
                        "description": "Leave `activate_chat` on hold while you open Teams.",
                        "action": "hold",
                    },
                ],
                "recommendedIndex": 0,
            }
        if action.get("phase") == "build_verify" and step_id in ("mrwp_ecs", "mrwp_local"):
            from orchestrator import diagnosis as DIAG
            rc_ctx = DIAG.resolve_rc_context(report)
            cur_rc = rc_ctx["current_rc"]
            next_rc = rc_ctx["next_rc"]
            synth = DIAG.synthesize_rc_recovery_plan(
                report,
                [
                    {
                        "step": f"build_verify.{s.get('id')}",
                        "name": s.get("name"),
                        "reason": s.get("note") or "",
                        "diagnosis": s.get("ai_diagnosis"),
                    }
                    for s in (report.get("current_steps") or [])
                    if s.get("state") == "blocked"
                ],
            )
            det_warn = (
                f" Resolve deterministic sibling blocker(s) first so RC{next_rc} does not fail again."
                if (synth or {}).get("has_deterministic_blocker")
                else ""
            )
            primary_url = next(
                (str(lnk["url"]).strip() for lnk in (step_row.get("links") or []) if lnk.get("url")),
                "",
            )
            short_note = step_note.split("→")[0].strip()
            note_with_link = (
                f"{short_note} ({primary_url})"
                if (short_note and primary_url and primary_url not in short_note)
                else (short_note or primary_url)
            )
            return {
                "ready": True,
                "kind": "blocked_step",
                "phase": "build_verify",
                "step": step_id,
                "resume_on_resolve": True,
                "question": (
                    f"Blocked step '{action.get('step_name')}' on release {rid}: {note_with_link}.{det_warn} "
                    f"Choose a parity-safe recovery (never queue a single-leg MRWP build with a mismatched RC number):"
                ),
                "answers": [
                    {
                        "title": f"Re-trigger RC{next_rc} (ECS + Local parity)",
                        "description": (
                            f"Preview & retry Stage 'Trigger RC Testing' (`retrigger-rc --release {rid}`) to run "
                            f"BOTH RC{next_rc}-ECS and RC{next_rc}-Local together (use after confirming flakiness and resolving deterministic blockers)."
                        ),
                        "action": "retrigger-rc",
                    },
                    {
                        "title": f"Fixed — re-check existing RC{cur_rc}",
                        "description": (
                            f"Re-check existing RC{cur_rc} runs (`task --retry`) after an in-place 'Retry stage' in ADO "
                            f"(only when zero branch/config commits changed so both legs stay on RC{cur_rc})."
                        ),
                        "action": "retry",
                    },
                    {
                        "title": "Completed manually",
                        "description": "Record owner-attested completion and continue remaining steps automatically.",
                        "action": "complete-manually",
                    },
                    {
                        "title": "Waive / Override",
                        "description": "Skip this step (`waived`) with an audited reason.",
                        "action": "override",
                    },
                    {
                        "title": "Keep blocked while investigating",
                        "description": "Leave held while you investigate logs or fix sibling blockers.",
                        "action": "hold",
                    },
                ],
                "recommendedIndex": 4 if (synth or {}).get("has_deterministic_blocker") else 0,
            }
        primary_url = next(
            (str(lnk["url"]).strip() for lnk in (step_row.get("links") or []) if lnk.get("url")),
            "",
        )
        note_with_link = (
            f"{step_note} ({primary_url})"
            if (step_note and primary_url and primary_url not in step_note)
            else (step_note or primary_url)
        )
        question = (
            f"Blocked step '{action.get('step_name')}' on release {rid}: {note_with_link} — how should Scout proceed?"
            if note_with_link
            else f"How should Scout handle blocked step '{action.get('step_name')}' for release {rid}?"
        )
        return {
            "ready": True,
            "kind": "blocked_step",
            "phase": action.get("phase"),
            "step": step_id,
            "resume_on_resolve": True,
            "question": question,
            "answers": [
                {
                    "title": "Fixed — retry",
                    "description": "Recheck/reconcile the same attempt after a real fix and continue automatically.",
                    "action": "retry",
                },
                {
                    "title": "New attempt / inputs",
                    "description": "Start a new audited attempt (keeping prior results) and continue automatically.",
                    "action": "rerun",
                },
                {
                    "title": "Completed manually",
                    "description": "Record owner-attested completion and continue remaining steps automatically.",
                    "action": "complete-manually",
                },
                {
                    "title": "Override (skip with reason)",
                    "description": "Verify the underlying finding first, then waive with an explicit owner reason and continue automatically.",
                    "action": "override",
                },
                {
                    "title": "Keep blocked",
                    "description": "Leave this blocked hold in place.",
                    "action": "hold",
                },
            ],
            "recommendedIndex": 4,
        }
    if action.get("execution"):
        return None
    step_prompt = str(action.get("prompt") or "").strip()
    question = (
        f"{action.get('step_name')} (release {report.get('release_id')}):\n{step_prompt}"
        if step_prompt
        else f"Did you complete '{action.get('step_name')}' for release {report.get('release_id')}?"
    )
    payload = {
        "ready": True,
        "kind": "owner_action",
        "phase": action.get("phase"),
        "step": action.get("step"),
        "resume_on_resolve": True,
        "question": question,
        "answers": [
            {
                "title": "Completed",
                "description": "Record completion and continue remaining release steps automatically.",
                "action": "done",
            },
            {
                "title": "Not yet",
                "description": "Keep this owner action on hold.",
                "action": "hold",
            },
            {
                "title": "Skip (waive)",
                "description": "Waive this step with your reason and continue remaining steps automatically.",
                "action": "skip",
            },
            {
                "title": "Need help",
                "description": "Show guidance for this step before deciding.",
                "action": "help",
            },
        ],
        "recommendedIndex": 1,
    }
    if step_prompt:
        payload["prompt"] = step_prompt
    return payload


def decorate_handoff_contract(report: dict) -> dict:
    """Attach machine-readable handoff cues to a status snapshot."""
    plan = report.get("work_dispatch") or {}
    report["progression_policy"] = "automatic_until_input_or_wait"
    report["handoff_ready"] = bool(plan.get("may_return_to_user"))
    report["must_continue_automatic_work"] = not report["handoff_ready"]
    report["display_before_prompt"] = report["handoff_ready"]
    owner_prompt = owner_prompt_payload(report)
    if owner_prompt:
        owner_prompt["display_before_prompt"] = True
        report["owner_prompt"] = owner_prompt
        report["prompt_instruction"] = (
            "MANDATORY NEXT TOOL CALL: After pasting `display_markdown` raw in your reply, "
            "call `m_ask_user` immediately in this same turn using `owner_prompt.question` and "
            "`owner_prompt.answers` — NEVER end the turn without `m_ask_user` when `owner_prompt.ready` is true!"
        )
    else:
        report.pop("owner_prompt", None)
        report.pop("prompt_instruction", None)
    if report["handoff_ready"]:
        from orchestrator.render import status_view
        report["display_markdown"] = status_view(report)
        report["render_instruction"] = (
            "Emit display_markdown directly as raw live Markdown in your reply "
            "(starting directly with ## or ###) — NEVER wrap it in ```markdown or ``` code fences!"
        )
    else:
        report.pop("display_markdown", None)
        report.pop("render_instruction", None)
    return report
