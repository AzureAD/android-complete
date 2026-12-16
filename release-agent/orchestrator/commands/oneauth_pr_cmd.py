"""Checked OneAuth ingestion: exact edits only; unreviewable merges are held."""
from __future__ import annotations

import json

from orchestrator import cli_common as C, write_review as W
from steps.finalize._git_write_plans import oneauth_plan, execute_oneauth, oneauth_progress
from steps.finalize import oneauth_common_pr as S
from tools import oneauth as OA


def cmd_create_oneauth_common_pr(args):
    _, orch = C.load_orch(args.runs_root, args.release, args.config, C.parse_as_of(args))
    progress = None
    step_inputs = W.step_defaults(orch, "finalize", S.ID)

    def planner():
        return oneauth_plan(orch.context("finalize", S.ID, inputs=step_inputs), args, progress=progress)

    authorization = None
    try:
        progress = (W.VerifiedProgress(orch, "finalize", S.ID, None, None)
                    if getattr(args, "manual_completion", None) is not None else
                    oneauth_progress(orch, orch.context("finalize", S.ID, inputs=step_inputs), args))
        recovered = W.record_recovery(args, progress)
        if recovered is not None:
            print(json.dumps(recovered, indent=2))
            return 0
        if not args.execute:
            progress.prepare()
            print(json.dumps(W.preview(orch, "finalize", S.ID, planner()), indent=2))
            return 0
        authorization = None
        max_attempts = 2 if getattr(args, "auto_approve", False) else 1
        for attempt in range(max_attempts):
            try:
                authorization = W.authorize(
                    args, orch, "finalize", S.ID, planner,
                    auto_approved_by="oneauth-common-automation", progress=progress)
                summary = execute_oneauth(authorization)
                break
            except ValueError as drift_exc:
                # If OneAuth `dev` moved during auto-approved planning BEFORE `W.authorize`
                # checkpointed a live execution, cleanly re-plan once against the new tip.
                has_ops = bool(progress and isinstance(progress.value, dict) and progress.value.get("operations"))
                if (
                    attempt + 1 < max_attempts
                    and authorization is None
                    and "branch changed after review" in str(drift_exc).lower()
                    and not has_ops
                ):
                    continue
                raise
    except Exception as exc:
        summary = f"oneauth_common_pr: {exc}"
        if authorization is not None:
            summary += " Verified work is retained. Rerun this same checked command to reconcile and continue; unknown outcomes stay held."
        print(json.dumps({"error": summary, "permission_to_execute": False,
                          "recovery": W.recovery_guidance()}))
        if authorization is None:
            return 1
        W.record_step_write(orch, args, "finalize", S.ID, "attention", summary,
                            execution_id=authorization.execution_id)
        return 2
    W.record_step_write(orch, args, "finalize", S.ID, "pass", summary,
                        execution_id=authorization.execution_id)
    print(summary)
    return 0


def register(sub):
    p = sub.add_parser(
        "create-oneauth-common-pr",
        help="Review exact OneAuth edits/PR; execute only an approved review hash")
    p.add_argument("--release", required=True)
    p.add_argument("--as-of", default=None, help="Simulated clock (YYYY-MM-DD); default today")
    p.add_argument("--execute", action="store_true", help="Execute the approved, checked write plan")
    W.add_auto_approve_argument(
        p,
        help_text="OneAuth Common automation only: compute/checkpoint the current plan "
                  "without human approval, then execute through the normal fenced write path")
    W.add_arguments(p)
    W.add_recovery_arguments(p)
    OA.add_review_arguments(p)
    p.set_defaults(func=cmd_create_oneauth_common_pr)
