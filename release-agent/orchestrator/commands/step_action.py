"""Generic dispatcher for co-located step modules (`step-action`).

This is the ONE command the skill calls to resolve any migrated step into its
uniform outcome. It replaces the old per-step `prepare-X` commands: instead of a
bespoke `prepare-notice`, `prepare-flight-reminder`, … the skill runs

    python -m orchestrator.cli step-action --release <id> --phase preflight --step notice

The command resolves the workflow's validated handler, calls its bound `build(context)`
(validating `--param k=v` against its module-owned build parameter model),
and prints the outcome as JSON. The skill reads `kind` and reacts uniformly:

    done         → already complete, nothing to run.
    blocked      → surface `reason` to the owner.
    needs_human  → show `prompt` (attestation or reminder).
    needs_skill  → run `tool` with `payload`, then `record-step --step <record_as>`.

Adding an external step is now: write ONE module under steps/<phase>/ (auto-discovered)
— no CLI command, no registry, no skill-reference edits.
"""
from __future__ import annotations
from dataclasses import MISSING, asdict
import json as _json

from orchestrator import cli_common as C, delivery as D
from orchestrator import environment as env_mod
from orchestrator import knowledge as kb
from orchestrator.handlers import HandlerCatalog
from orchestrator.outcomes import Blocked, Done, InProgress, as_dict
from orchestrator.step_context import thaw
from orchestrator.step_runner import (
    AUTO_APPROVED_WRITE_COMMANDS,
    _parse_params,
    prepare_step,
)
from orchestrator.transitions import TransitionIntent
from orchestrator.workflow import WorkflowDefinition
import steps


def cmd_step_action(args):
    try:
        st, orch = C.load_orch(args.runs_root, args.release, args.config)
        out = prepare_step(args, st, orch)
        if out.get("execution_id") or out.get("state_changed"):
            C.save_state(st, args.runs_root, args.release)
        out.update(C.guided_followup(orch))
        out["status"] = {
            "done": "done", "blocked": "failed", "in_progress": "waiting",
            "needs_human": "needs_input", "needs_skill": "waiting",
        }[out["kind"]]
        print(_json.dumps(out, indent=2))
        return 0
    except ValueError as exc:
        print(_json.dumps({"status": "failed", "error": str(exc), "permission_to_execute": False}, indent=2))
        return 1


def cmd_task(args):
    state, orch = C.load_orch(args.runs_root, args.release, args.config)
    handler = orch.handler(args.phase, args.step)
    definition = handler.definition
    rerun = getattr(args, "rerun", False) or args.cmd == "rerun"
    if rerun:
        if args.retry:
            raise ValueError("--retry reconciles the same attempt; do not combine it with --rerun")
        transition = orch.rerun_task(
            args.phase, args.step, reason=args.reason or "",
            confirmed_by=args.confirmed_by or state.owner_email,
            parameters=_parse_params(args.param), cli=True,
            prior_writer_stopped=args.prior_writer_stopped,
        )
        if not transition.changed:
            raise ValueError(transition.message)
        state.touch_owner_interaction()
        C.save_state(state, args.runs_root, args.release)
        C.elog(args.runs_root, args.release).log(
            "task_rerun", phase=args.phase, step=args.step, driver=args.reason)
        args.param = []
    if definition.kind.value != "auto":
        return cmd_step_action(args)
    parameters = (handler.parse_parameters(
        handler.task_parameter_role, values=_parse_params(args.param), cli=True) if args.param else None)
    action = orch.run_task(
        args.phase, args.step, retry=args.retry, parameters=parameters,
        force_poll=bool(args.retry),
    )
    C.save_state(state, args.runs_root, args.release)
    C.log_actions(C.elog(args.runs_root, args.release), [action], state=state)
    status = ("done" if action.kind == "ran" else "waiting"
              if action.kind in ("waiting", "scheduled", "in_flight") else "failed")
    print(_json.dumps({
        "status": status, "summary": action.message,
        "phase": args.phase, "step": args.step,
        "attempt_id": (state.task_attempts.get(definition.key) or {}).get("id"),
        "links": state.get_step(args.phase, args.step).links,
        **C.guided_followup(orch),
    }, indent=2))
    return 1 if status == "failed" else 0


def cmd_step_info(args):
    """Answer a user's question about a step from the knowledge base — what it does,
    where to look, how to resolve it, links, FAQs. Consult this before answering
    step questions so the info is accurate (not guessed)."""
    k = kb.get_knowledge(args.phase, args.step)
    if getattr(args, "json", False):
        handler = _handler_info(args.config, args.phase, args.step)
        print(_json.dumps({"phase": args.phase, "step": args.step, "knowledge": k,
                           "owner_controls": handler}))
        return 0
    controls = _handler_info(args.config, args.phase, args.step)
    if not k:
        print(f"No knowledge entry yet for {args.phase}.{args.step}. "
              f"Add KNOWLEDGE = {{...}} to steps/{args.phase}/{args.step}.py (or config/knowledge.yaml for YAML-only steps).")
    else:
        print(kb.render_knowledge(args.phase, args.step, k))
    print("Requires approval: " + ("true (human confirmation before execution)" if controls["approval_required"]
                                   else "false (runs automatically)"))
    print("Owner controls: rerun" + (", skip, complete-manually" if controls["skip"]
                                    else "; approval gates still require their genuine decision"))
    print("Public task inputs: " + (", ".join(item["name"] for item in controls["parameters"]) or "(none)"))
    return 0


def _handler_info(config_path, phase, step):
    import yaml
    with open(config_path, "r", encoding="utf-8") as fh:
        workflow = WorkflowDefinition.compile(yaml.safe_load(fh))
    handler = HandlerCatalog.compile(workflow, steps.get_step).get(phase, step)
    schema = handler.parameters[handler.task_parameter_role]
    return {
        "rerun": True, "skip": not handler.definition.is_gate,
        "complete_manually": not handler.definition.is_gate,
        "approval_required": handler.definition.requires_approval,
        "depends_on": list(handler.definition.depends_on),
        "required_tools": list(handler.definition.required_tools),
        "parameters": [
            {"name": item.name, "type": str(item.annotation),
             "required": item.default is MISSING,
             **({"default": thaw(item.default)} if item.default is not MISSING else {})}
            for item in schema.fields
        ],
        "input_role": handler.task_parameter_role.value,
        "commands": {"rerun": "rerun", "skip": "skip", "complete_manually": "complete-manually"},
        "manual_outputs": "Owner-attested context only; provider bindings use the owning adoption/readback command.",
    }

def cmd_task_history(args):
    state, orch = C.load_orch(args.runs_root, args.release, args.config)
    key = state.key(args.phase, args.step)
    attempt = state.task_attempts.get(key)
    if not attempt and key not in orch.workflow.step_by_key:
        raise ValueError(f"No such task in this release: {key}")
    record = state.get_step(args.phase, args.step)
    if args.details:
        payload = {"attempt": attempt, "step": asdict(record)}
    else:
        def brief(value):
            if not value:
                return None
            result = value.get("result")
            return {
                **{name: item for name, item in value.items() if name not in ("history", "result")},
                "result": ({name: result[name] for name in ("verification", "machine_verified", "links")}
                           if result else None),
            }
        payload = {
            "attempt": brief(attempt),
            "step": {"status": record.status, "note": record.note, "links": record.links},
            "history": [
                {"attempt": brief(entry.get("attempt")), "at": entry["at"],
                 "status": entry["step"]["status"], "note": entry["step"]["note"],
                 "links": entry["step"]["links"], "writer_stopped": entry["writer_stopped"],
                 "unsettled_notifications": entry["notifications"],
                 "execution_id": (entry["step"].get("execution") or {}).get("id")}
                for entry in (attempt or {}).get("history", [])
            ],
        }
    print(_json.dumps({"release": args.release, "phase": args.phase, "step": args.step, **payload,
                       "permission_to_execute": False, "permission_to_send": False}))
    return 0


def cmd_gate_info(args):
    """Answer a user's question about an ENTRY-GATE readiness item from the knowledge
    base — what it verifies, who resolves it, where to look, how to satisfy/clear it,
    links, FAQs. Gate items live under the `readiness.<id>` key. Consult this before
    answering gate questions so the info is accurate (not guessed)."""
    k = kb.get_knowledge("readiness", args.item)
    if getattr(args, "json", False):
        print(_json.dumps({"item": args.item, "knowledge": k}))
        return 0
    if not k:
        print(f"No knowledge entry yet for readiness.{args.item}. "
              f"Add one to config/knowledge.yaml under 'readiness.{args.item}'.")
        return 0
    print(kb.render_knowledge("readiness", args.item, k))
    return 0


def register(sub):
    task = sub.add_parser("task", aliases=["rerun"], help="Run one task; rerun starts a fresh, audited attempt")
    task.add_argument("--release", required=True)
    task.add_argument("--phase", required=True)
    task.add_argument("--step", required=True)
    task.add_argument("--param", action="append", default=[])
    task.add_argument("--execution-id")
    task.add_argument("--retry", action="store_true", help="Explicitly retry this task after repair")
    task.add_argument("--rerun", action="store_true", help="Start a fresh attempt, retaining prior inputs/results")
    task.add_argument("--reason", help="Owner's reason for a new attempt (required for rerun)")
    task.add_argument("--confirmed-by", help="Confirming release owner; defaults to the configured owner")
    task.add_argument("--prior-writer-stopped", action="store_true",
                      help="Owner confirms the previous runner stopped; uncertain results remain in history")
    task.set_defaults(func=cmd_task)

    history = sub.add_parser("task-history", help="Inspect owner requests and preserved attempt results")
    history.add_argument("--release", required=True)
    history.add_argument("--phase", required=True)
    history.add_argument("--step", required=True)
    history.add_argument("--details", action="store_true", help="Include original outputs and receipts")
    history.set_defaults(func=cmd_task_history)

    sp = sub.add_parser(
        "step-action",
        help="Resolve a migrated step into its uniform outcome JSON "
             "(done|blocked|needs_human|needs_skill)")
    sp.add_argument("--release", required=True)
    sp.add_argument("--phase", default="preflight")
    sp.add_argument("--step", required=True)
    sp.add_argument("--param", action="append", default=[],
                    help="Optional KEY=VALUE passed to the step's build() "
                         "(e.g. --param variant=update). Repeatable.")
    sp.add_argument("--reserve", action="store_true", help="Reserve standard record-step work after approval")
    sp.add_argument("--executor", help="Automation/session identifier for the reservation")
    sp.add_argument("--execution-id", help="Exact active execution ID when polling reserved work")
    sp.add_argument("--owner-force-rerun", action="store_true",
                    help="Owner override: force-reopen the step before resolving action output")
    sp.add_argument("--owner-force-reason", default="",
                    help="Audit reason recorded when --owner-force-rerun is used")
    sp.add_argument("--confirmed-by")
    sp.add_argument("--prior-writer-stopped", action="store_true")
    sp.set_defaults(func=cmd_step_action)

    si = sub.add_parser(
        "step-info",
        help="Show a step's knowledge (what it does, where to look, how to resolve, links, FAQs)")
    si.add_argument("--phase", default="preflight")
    si.add_argument("--step", required=True)
    si.add_argument("--json", action="store_true", help="Emit the knowledge as JSON")
    si.set_defaults(func=cmd_step_info)

    gi = sub.add_parser(
        "gate-info",
        help="Show an entry-gate readiness item's knowledge (what it verifies, who resolves it, how to clear it, links, FAQs)")
    gi.add_argument("--item", required=True, help="Readiness item id, e.g. build_access, oncall_now, yubikey")
    gi.add_argument("--json", action="store_true", help="Emit the knowledge as JSON")
    gi.set_defaults(func=cmd_gate_info)
