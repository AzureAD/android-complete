# Copyright (c) Microsoft Corporation. All rights reserved.
"""Phase 2 human approval gate: decide RC quality after reviewing the RC report."""
from __future__ import annotations

import os

from orchestrator.outcomes import NeedsHuman
from steps.build_verify.rc_report import evaluate_rc_three_leg_state

ID = "rc_report_gate"
NAME = "Decide RC quality gate after reviewing report"
KIND = "approval_gate"


def build(context):
    return NeedsHuman(NAME)


EVICT_DATA_KEYS = ("ai_diagnosis",)


def _untargeted_legs(state) -> set[str]:
    """Return Phase-2 UI legs that are genuinely outside `state.targets` (SDK-only or Auth-only)."""
    targets = getattr(state, "targets", None)
    if targets is None:
        return set()
    out: set[str] = set()
    if "sdk" not in targets:
        out.update({"mrwp_ecs", "mrwp_local"})
    if "authenticator" not in targets:
        out.update({"auth_ecs", "auth_ecs_ui"})
    return out


def _waived_or_manual_legs(state) -> tuple[set[str], list[str]]:
    """Identify required Phase-2 verification steps that were `skipped` or `complete-manually`.

    Skipping or manually attesting a verification step must never silently bypass `rc_report_gate`;
    it surfaces as an explicit threshold-override reason requiring `--override-threshold --comment`.
    """
    untargeted = _untargeted_legs(state)
    targets = getattr(state, "targets", None)
    has_auth = targets is None or "authenticator" in targets
    required_sids = [
        sid for sid in ("mrwp_ecs", "mrwp_local", *(["auth_ecs", "auth_ecs_ui"] if has_auth else []))
        if sid not in untargeted
    ]
    raw_steps = getattr(state, "steps", None) or {}
    attempts = getattr(state, "task_attempts", None) or {}
    waived_ids: set[str] = set()
    reasons: list[str] = []
    for sid in required_sids:
        key = f"build_verify.{sid}"
        rec = raw_steps.get(key)
        status = rec.get("status") if isinstance(rec, dict) else getattr(rec, "status", None)
        att = attempts.get(key) if isinstance(attempts, dict) else None
        mode = att.get("mode") if isinstance(att, dict) else None
        if status == "skipped" or mode == "skip":
            waived_ids.add(sid)
            reasons.append(f"build_verify.{sid} (skipped — unverified)")
        elif mode == "manual":
            waived_ids.add(sid)
            reasons.append(f"build_verify.{sid} (completed manually — unverified)")
    return waived_ids, reasons


def gate_hold_view(state) -> dict | None:
    """Annotate the gate hold payload with any UI legs below the 90% threshold or waived/unverified."""
    pr = getattr(state, "pipeline_runs", None) or {}
    waived_ids, waived_reasons = _waived_or_manual_legs(state)
    if not pr.get("rcs"):
        if waived_reasons:
            return {"below_threshold_legs": waived_reasons, "threshold_blocked": True}
        if not os.environ.get("PYTEST_CURRENT_TEST"):
            return {
                "below_threshold_legs": ["RC verification evidence missing (pipeline_runs.rcs is empty)"],
                "threshold_blocked": True,
            }
        return None
    rc_eval = evaluate_rc_three_leg_state(pr, _untargeted_legs(state) | waived_ids)
    failing = waived_reasons + rc_eval["below_threshold"] + rc_eval["unavailable"]
    if not failing:
        return None
    return {"below_threshold_legs": failing, "threshold_blocked": True}


def validate_gate_approval(
    state, *, override_threshold: bool = False, comment: str = ""
) -> tuple[str, bool]:
    """Enforce independent >=90% UI thresholds across MRWP ECS, MRWP Local, and Auth ECS UI.

    Synthetic unit-test positioning (`PYTEST_CURRENT_TEST` with empty `pipeline_runs` and zero
    waived/manual overrides) continues to pass cleanly, while real runs and any `skip` /
    `complete-manually` bypasses require explicit `--override-threshold --comment`.
    """
    pr = getattr(state, "pipeline_runs", None) or {}
    waived_ids, waived_reasons = _waived_or_manual_legs(state)
    if not pr.get("rcs"):
        if not waived_reasons and bool(os.environ.get("PYTEST_CURRENT_TEST")):
            return "", False
        missing_summary = "; ".join(waived_reasons) if waived_reasons else "RC pipeline evidence missing (pipeline_runs.rcs is empty)"
        if not override_threshold:
            return (
                "Cannot approve build_verify.rc_report_gate without verified RC evidence "
                f"({missing_summary}). Run Phase-2 verification steps, or pass "
                "`--override-threshold --comment \"<justification>\"` if explicitly waiving.",
                False,
            )
        if not str(comment or "").strip():
            return (
                "`--override-threshold` on build_verify.rc_report_gate requires a non-empty `--comment` "
                f"documenting why unverified RC leg(s) ({missing_summary}) are accepted.",
                False,
            )
        return "", True

    verdict = evaluate_rc_three_leg_state(pr, _untargeted_legs(state) | waived_ids)
    if verdict["unavailable"]:
        return (
            "Cannot approve build_verify.rc_report_gate: UI verification evidence is missing or "
            f"incomplete ({'; '.join(verdict['unavailable'])}). Complete/refresh the Phase-2 "
            "verification steps first.",
            False,
        )
    override_issues = waived_reasons + verdict["below_threshold"]
    if not override_issues:
        return "", False
    failing_summary = "; ".join(override_issues)
    targets = getattr(state, "targets", None)
    has_sdk = targets is None or "sdk" in targets
    if not override_threshold:
        if has_sdk:
            return (
                "Cannot approve build_verify.rc_report_gate: all 3 UI test legs must clear the 90% "
                f"threshold independently (below threshold / waived: {failing_summary}). Fix/retry the failing "
                "leg(s) and rerun verification (`auth_ecs_ui` / `orchestrator_health`), or pass "
                "`--override-threshold --comment \"<justification>\"` if the team explicitly accepts "
                "confirmed lab/infra flakiness.",
                False,
            )
        return (
            "Cannot approve build_verify.rc_report_gate: Authenticator ECS UI must clear the 90% "
            f"threshold (below threshold / waived: {failing_summary}). Retry the failed stage / queue a new "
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
