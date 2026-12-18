# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `sdk_hotfix_rc.rc_gate` — human gate reviewing MRWP HF-ECS + HF-Local before Stage 5 publish."""
from __future__ import annotations

from orchestrator.outcomes import NeedsHuman
from orchestrator.step_context import StepContext, thaw
from steps.lib import sdk_hotfix_helpers as H

ID = "rc_gate"
KIND = "approval_gate"
NAME = "Review SDK Hotfix RC validation (ECS + Local)"
REQUIRED_TOOLS = ()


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
