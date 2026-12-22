# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `sdk_hotfix_rc.rc_gate` — human gate reviewing MRWP HF-ECS + HF-Local before Stage 5 publish."""
from __future__ import annotations

import os

from orchestrator.outcomes import NeedsHuman
from orchestrator.step_context import StepContext, thaw
from steps.lib import sdk_hotfix_helpers as H
from tools.coordinates import coords

ID = "rc_gate"
KIND = "approval_gate"
NAME = "Review SDK Hotfix RC validation (ECS + Local)"
REQUIRED_TOOLS = ()


def _evaluate_sdk_rc_issues(state) -> list[str]:
    threshold = float(coords.gate("rc_ui_pass_pct"))
    raw_steps = getattr(state, "steps", None) or {}
    attempts = getattr(state, "task_attempts", None) or {}
    issues: list[str] = []
    any_data = False
    for sid, label in (("mrwp_ecs", "HF-ECS"), ("mrwp_local", "HF-Local")):
        key = f"sdk_hotfix_rc.{sid}"
        rec = raw_steps.get(key)
        status = rec.get("status") if isinstance(rec, dict) else getattr(rec, "status", None)
        data = (rec.get("data") if isinstance(rec, dict) else getattr(rec, "data", None)) or {}
        att = attempts.get(key) if isinstance(attempts, dict) else None
        mode = att.get("mode") if isinstance(att, dict) else None
        if status == "skipped" or mode == "skip":
            issues.append(f"{label} (skipped — unverified)")
            continue
        if mode == "manual":
            issues.append(f"{label} (completed manually — unverified)")
            continue
        if isinstance(data, dict) and data:
            any_data = True
            res = str(data.get("result") or "").strip().lower()
            if res and res not in ("succeeded", "succeededwithissues"):
                issues.append(f"{label} build result={data.get('result')}")
            ts = data.get("test_summary") if isinstance(data.get("test_summary"), dict) else {}
            pct = ts.get("pass_rate_pct")
            if isinstance(pct, (int, float)) and not isinstance(pct, bool) and float(pct) < threshold:
                issues.append(f"{label} pass rate {float(pct):.1f}% < {threshold:.1f}%")
    if not any_data and not issues and not os.environ.get("PYTEST_CURRENT_TEST"):
        issues.append("SDK Hotfix MRWP evidence missing on mrwp_ecs / mrwp_local")
    return issues


def gate_hold_view(state) -> dict | None:
    issues = _evaluate_sdk_rc_issues(state)
    if not issues:
        return None
    return {"below_threshold_legs": issues, "threshold_blocked": True}


def validate_gate_approval(
    state, *, override_threshold: bool = False, comment: str = ""
) -> tuple[str, bool]:
    issues = _evaluate_sdk_rc_issues(state)
    if not issues:
        return "", False
    summary = "; ".join(issues)
    if not override_threshold:
        return (
            "Cannot approve sdk_hotfix_rc.rc_gate: both HF-ECS and HF-Local must pass >=90% "
            f"with verified MRWP evidence ({summary}). Fix/retry Stage 4 (`TriggerRCTesting`) on #3033, "
            "or pass `--override-threshold --comment \"<justification>\"` to accept confirmed lab flake.",
            False,
        )
    if not str(comment or "").strip():
        return (
            "`--override-threshold` on sdk_hotfix_rc.rc_gate requires a non-empty `--comment` "
            f"documenting why ({summary}) is accepted.",
            False,
        )
    return "", True


def build(context: StepContext):
    run_id = H.pinned_sdk_run_id(context)
    ecs = thaw(context.evidence.step("sdk_hotfix_rc", "mrwp_ecs").data) or {}
    loc = thaw(context.evidence.step("sdk_hotfix_rc", "mrwp_local").data) or {}

    def _fmt(label: str, d: dict) -> str:
        bid = d.get("build_id")
        res = d.get("result") or d.get("status") or "unknown"
        ts = d.get("test_summary") if isinstance(d.get("test_summary"), dict) else {}
        pct = ts.get("pass_rate_pct")
        rate = f" ({ts.get('passed')}/{ts.get('total')}, {pct:.1f}%)" if isinstance(pct, (int, float)) else ""
        return f"{label}: #{bid or '?'} {res}{rate}"

    summary = f"{_fmt('HF-ECS', ecs)}; {_fmt('HF-Local', loc)}"
    return NeedsHuman(
        f"SDK Hotfix #{run_id or '?'} RC validation summary — {summary}. "
        "Approve to unlock Stage 5 (`RemoveRC`) & publishing, or deny to hold and re-run Stage 4 (`TriggerRCTesting`) after fixing issues.",
        attest=False,
    )


KNOWLEDGE = {
    "summary": "Review MRWP HF-ECS and HF-Local test outcomes before proceeding to Stage 5 publishing.",
    "what": (
        "Human go/no-go gate between SDK Hotfix RC testing (`#2519` ECS + Local) and Stage 5 (`RemoveRC`). "
        "If issues were found, push fixes to `working/release/*` and re-run Stage 4 on `#3033` (which "
        "auto-increments to `HF2`).\n"
    ),
    "who": "Release Owner — click **Approve** to proceed to Stage 5 publishing, or **Deny** to hold.\n",
}
