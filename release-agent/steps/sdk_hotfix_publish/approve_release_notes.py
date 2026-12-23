# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `sdk_hotfix_publish.approve_release_notes` — approve Gate 3 (`PublishGitHubReleaseNotes`) on #3033."""
from __future__ import annotations

from orchestrator.authority import WriteOperation
from orchestrator.step_context import StepContext
from steps.finalize._orchestrator_gate import ApprovalParameters, GATE_PARAMETERS
from steps.lib import sdk_hotfix_helpers as H
from tools import pipelines as P

WRITES = (WriteOperation.SUBMIT_PIPELINE_APPROVAL,)
ID = "approve_release_notes"
KIND = "approval_gate"
NAME = "Approve Stage 10 ('Publish GitHub Release Notes')"
REQUIRED_TOOLS = ("az",)
STAGE_ID = P.SDK_HOTFIX_NOTES_STAGE_ID
STAGE = P.SDK_HOTFIX_STAGE_LABELS[STAGE_ID]
APPROVAL_COMMAND = "approve-orchestrator-gate"
CONFIG = dict(H.SDK_HOTFIX_GATE_CONFIG)
CONSEQUENCES = (
    "verifies `working/release/{v}` matches `release/{v}` and publishes GitHub / GHE releases "
    "(`v<version>`) with generated changelog notes for each patched SDK repo"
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
        default_comment="Approved via Release Orchestrator (release-agent sdk_hotfix_publish.approve_release_notes).",
    )


def submit_approval(context: StepContext) -> tuple[bool, str]:
    return context.approval.submit()


def reconcile_approval(context: StepContext) -> tuple[bool, str]:
    return H.reconcile_sdk_gate(context, stage_label=STAGE)


KNOWLEDGE = {
    "summary": "Approve Gate 3 (`PublishGitHubReleaseNotes`) on #3033 after all Freeze & Integration PRs are merged.",
    "what": (
        "Submits the `Android Auth Client` environment approval on `#3033` Stage 10 (`PublishGitHubReleaseNotes`). "
        "Unlocked only after `release_prs_merged` confirms all Freeze (`working/release/{v} → release/{v}`) and "
        "Integration (`release-integration/{v} → dev`) PRs are merged.\n"
    ),
    "who": "Release Owner — preview the parked Stage 10 gate and click **Approve**.\n",
    "consequences": f"Approving {CONSEQUENCES}.\n",
}
