# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `sdk_hotfix_rc.approve_rc_testing` — approve Gate 1 (`TriggerRCTesting`) on SDK Hotfix #3033."""
from __future__ import annotations

from orchestrator.authority import WriteOperation
from orchestrator.step_context import StepContext
from steps.finalize._orchestrator_gate import ApprovalParameters, GATE_PARAMETERS
from steps.lib import sdk_hotfix_helpers as H
from tools import pipelines as P

WRITES = (WriteOperation.SUBMIT_PIPELINE_APPROVAL,)
ID = "approve_rc_testing"
KIND = "approval_gate"
NAME = "Approve Stage 4 ('Trigger RC Testing')"
REQUIRED_TOOLS = ("az",)
STAGE_ID = P.SDK_HOTFIX_RC_STAGE_ID
STAGE = P.SDK_HOTFIX_STAGE_LABELS[STAGE_ID]
APPROVAL_COMMAND = "approve-orchestrator-gate"
CONFIG = dict(H.SDK_HOTFIX_GATE_CONFIG)
CONSEQUENCES = (
    "generates changelog entries, stamps RC version suffixes on `working/release/*` branches, "
    "and triggers MRWP (#2519) ECS and Local validation pipelines (`HF<N>-ECS` & `HF<N>-Local`)"
)
PARAMETERS = dict(GATE_PARAMETERS)


def build(context: StepContext):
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
        default_comment="Approved via Release Orchestrator (release-agent sdk_hotfix_rc.approve_rc_testing).",
    )


def submit_approval(context: StepContext) -> tuple[bool, str]:
    return context.approval.submit()


def reconcile_approval(context: StepContext) -> tuple[bool, str]:
    return H.reconcile_sdk_gate(context, stage_label=STAGE)


KNOWLEDGE = {
    "summary": "Submit the `Android Auth Client` environment approval on #3033 Stage 4 (`TriggerRCTesting`).",
    "what": (
        "Unparks Stage 4 (`TriggerRCTesting`) on the pinned SDK Hotfix `#3033` build once hotfix commits are "
        "pushed to `working/release/{ver}`. Approving updates RC tags and triggers both MRWP `#2519` validation "
        "runs (`HF<N>-ECS` and `HF<N>-Local`).\n"
    ),
    "who": "Release Owner — preview the parked `#3033` Stage 4 gate and click **Approve** (or **Deny** to hold).\n",
    "consequences": f"Approving {CONSEQUENCES}.\n",
}
