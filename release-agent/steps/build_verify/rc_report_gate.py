# Copyright (c) Microsoft Corporation. All rights reserved.
"""Phase 2 human approval gate: decide RC quality after reviewing the RC report."""
from __future__ import annotations

from orchestrator.outcomes import NeedsHuman
from steps.build_verify.rc_report import evaluate_rc_three_leg_state

ID = "rc_report_gate"
NAME = "Decide RC quality gate after reviewing report"
KIND = "approval_gate"


def build(context):
    return NeedsHuman(NAME)


EVICT_DATA_KEYS = ("ai_diagnosis",)


def _skipped_legs(state) -> set[str]:
    skipped: set[str] = set()
    targets = getattr(state, "targets", None)
    if targets is not None and "sdk" not in targets:
        skipped.update({"mrwp_ecs", "mrwp_local"})
    raw_steps = getattr(state, "steps", None) or {}
    for sid in ("mrwp_ecs", "mrwp_local", "auth_ecs", "auth_ecs_ui"):
        rec = raw_steps.get(f"build_verify.{sid}")
        status = rec.get("status") if isinstance(rec, dict) else getattr(rec, "status", None)
        if status == "skipped":
            skipped.add(sid)
    return skipped


def gate_hold_view(state) -> dict | None:
    """Annotate the gate hold payload with any UI legs below the 90% threshold."""
    pr = getattr(state, "pipeline_runs", None) or {}
    if not pr.get("rcs"):
        return None
    rc_eval = evaluate_rc_three_leg_state(pr, _skipped_legs(state))
    failing = rc_eval["below_threshold"] + rc_eval["unavailable"]
    if not failing:
        return None
    return {"below_threshold_legs": failing}


def validate_gate_approval(
    state, *, override_threshold: bool = False, comment: str = ""
) -> tuple[str, bool]:
    """Enforce independent >=90% UI thresholds across MRWP ECS, MRWP Local, and Auth ECS UI.

    When tests bypass Phase-2 execution (e.g., synthetic positioning via `StepState(status='done')`
    with empty `pipeline_runs`), do not block synthetic workflow tests that never captured RC runs.
    Whenever `pipeline_runs['rcs']` exists, all 3 non-skipped legs must clear >=90% unless
    `override_threshold=True` with a non-empty `comment`.
    """
    pr = getattr(state, "pipeline_runs", None) or {}
    if not pr.get("rcs"):
        return "", False
    verdict = evaluate_rc_three_leg_state(pr, _skipped_legs(state))
    if verdict["unavailable"]:
        return (
            "Cannot approve build_verify.rc_report_gate: UI verification evidence is missing or "
            f"incomplete ({'; '.join(verdict['unavailable'])}). Complete/refresh the Phase-2 "
            "verification steps first.",
            False,
        )
    if not verdict["below_threshold"]:
        return "", False
    failing_summary = "; ".join(verdict["below_threshold"])
    targets = getattr(state, "targets", None)
    has_sdk = targets is None or "sdk" in targets
    if not override_threshold:
        if has_sdk:
            return (
                "Cannot approve build_verify.rc_report_gate: all 3 UI test legs must clear the 90% "
                f"threshold independently (below threshold: {failing_summary}). Fix/retry the failing "
                "leg(s) and rerun verification (`auth_ecs_ui` / `orchestrator_health`), or pass "
                "`--override-threshold --comment \"<justification>\"` if the team explicitly accepts "
                "confirmed lab/infra flakiness.",
                False,
            )
        return (
            "Cannot approve build_verify.rc_report_gate: Authenticator ECS UI must clear the 90% "
            f"threshold (below threshold: {failing_summary}). Retry the failed stage / queue a new "
            "444678 run, or pass `--override-threshold --comment \"<justification>\"` if the team "
            "explicitly accepts confirmed lab/infra flakiness.",
            False,
        )
    if not str(comment or "").strip():
        return (
            "`--override-threshold` on build_verify.rc_report_gate requires a non-empty `--comment` "
            f"documenting why the sub-90% leg(s) ({failing_summary}) are accepted.",
            False,
        )
    return "", True


def gate_prompt(report: dict, gate: dict) -> dict | None:
    """Custom owner prompt when one or more UI legs are below the 90% threshold."""
    below_legs = list(gate.get("below_threshold_legs") or [])
    if not below_legs:
        return None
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
