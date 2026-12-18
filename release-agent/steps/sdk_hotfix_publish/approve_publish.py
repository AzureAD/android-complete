# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `sdk_hotfix_publish.approve_publish` — approve Gate 2 (`RemoveRC`) on SDK Hotfix #3033."""
from __future__ import annotations

from orchestrator.authority import WriteOperation
from orchestrator.outcomes import Blocked
from orchestrator.step_context import StepContext, thaw
from steps.finalize._orchestrator_gate import ApprovalParameters, GATE_PARAMETERS
from steps.lib import sdk_hotfix_helpers as H
from tools import pipelines as P

WRITES = (WriteOperation.SUBMIT_PIPELINE_APPROVAL,)
ID = "approve_publish"
KIND = "approval_gate"
NAME = "Approve Stage 5 ('Remove RC' & Publish)"
REQUIRED_TOOLS = ("az",)
STAGE_ID = P.SDK_HOTFIX_REMOVE_RC_STAGE_ID
STAGE = P.SDK_HOTFIX_STAGE_LABELS[STAGE_ID]
APPROVAL_COMMAND = "approve-orchestrator-gate"
CONFIG = dict(H.SDK_HOTFIX_GATE_CONFIG)
CONSEQUENCES = (
    "removes RC suffixes, publishes internal Azure Artifacts packages, publishes patched Maven "
    "libraries (Common4j/Common/MSAL) to Maven Central, updates MRWP prod variables (when "
    "`isLatestRelease=true`), and creates `release-integration/*` branches"
)
PARAMETERS = dict(GATE_PARAMETERS)


def build(context: StepContext):
    # Per hot-fix-pipeline-user-guide.md Step 5: never approve Stage 5 while MRWP runs are still in-flight.
    for mrwp_step in ("mrwp_ecs", "mrwp_local"):
        rec = thaw(context.evidence.step("sdk_hotfix_rc", mrwp_step).data) or {}
        st = str(rec.get("status") or "").lower()
        if st and st != "completed":
            return Blocked(
                f"approve_publish: MRWP step `{mrwp_step}` (#{rec.get('build_id') or '?'}) is still '{st}'. "
                "Wait for all MRWP stages to finish before approving Stage 5 (`RemoveRC`).",
                links=H.sdk_hotfix_links(H.pinned_sdk_run_id(context)),
            )
    return H.build_sdk_gate(
        context,
        step_id=ID,
        stage_id=STAGE_ID,
        stage_label=STAGE,
        consequences=CONSEQUENCES,
    )


def prepare_approval(context: StepContext[ApprovalParameters]):
    return H.prepare_sdk_gate(
        context,
        stage_id=STAGE_ID,
        stage_label=STAGE,
        default_comment="Approved via Release Orchestrator (release-agent sdk_hotfix_publish.approve_publish).",
    )


def submit_approval(context: StepContext) -> tuple[bool, str]:
    return context.approval.submit()


def reconcile_approval(context: StepContext) -> tuple[bool, str]:
    return H.reconcile_sdk_gate(context, stage_label=STAGE)


KNOWLEDGE = {
    "summary": "Approve Gate 2 (`RemoveRC`) on SDK Hotfix #3033 to publish internal + Maven Central packages and create integration branches.",
    "what": (
        "Submits the `Android Auth Client` environment approval on `#3033` Stage 5 (`RemoveRC`). "
        "Verifies MRWP ECS/Local runs are not still in-flight before unlocking publishing.\n"
    ),
    "who": "Release Owner — preview the parked Stage 5 gate and click **Approve** to publish, or **Deny** to hold.\n",
    "consequences": f"Approving {CONSEQUENCES} — a real, externally-visible publish.\n",
}
