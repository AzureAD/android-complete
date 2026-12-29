"""Step: `beta_play_store` — owner-approved 100% Beta Play Store stage start."""
from __future__ import annotations

from dataclasses import dataclass

from orchestrator.outcomes import Blocked
from orchestrator.step_context import StepContext
from steps.rollout_start import release_stage
from tools import pipelines as P

ID = "beta_play_store"
KIND = "approval_write"
NAME = 'Start 100% Beta - Play Store (release-owner approval)'
REQUIRED_TOOLS = ('az',)
WRITE_COMMAND = "start-beta-play-store"
STAGE_ID = P.AUTH_BETA_STAGE_ID
STAGE_NAME = P.AUTH_BETA_STAGE_NAME
AUTOMATION_LABEL = "beta-play-store"
PREVIOUS_STEP_ID = "upload_whats_new"
PREVIOUS_LABEL = "Upload What's New"

stage_started = release_stage.stage_started
stage_failed = release_stage.stage_failed

# Product policy: the authenticated release owner attests that this named manager
# approved the Friday exception. There is intentionally no separate manager login
# or durable two-party receipt.

@dataclass(frozen=True)
class BuildParameters:
    manager_approved_by: str | None = None

PARAMETERS = {"build": BuildParameters}

def resolve_target(context: StepContext):
    return release_stage.resolve_pinned_target(
        context,
        stage_name=STAGE_NAME,
        stage_id=STAGE_ID,
        previous_step_id=PREVIOUS_STEP_ID,
        previous_label=PREVIOUS_LABEL,
        require_pin_in_resolve=True,
        for_step_id=ID,
    )

def manager_approval(
    context: StepContext,
    value: str | None,
    *,
    now=None,
) -> str | None:
    approver = str(value or "").strip()
    if (now or context.clock.now()).weekday() == 4:
        if not approver:
            raise ValueError(
                "A release cannot start on Friday. Keep this step held, or obtain manager "
                "approval and attest to Release Orchestrator who approved the Friday override.")
        return approver
    if approver:
        raise ValueError("Manager override evidence is accepted only for a Friday start.")
    return None

def build(context: StepContext[BuildParameters]):
    try:
        approver = manager_approval(
            context, context.parameters.manager_approved_by)
    except ValueError as exc:
        return Blocked(f"{ID}: {exc}")
    command_args = (
        f' --manager-approved-by "{approver}"' if approver else "")
    return release_stage.build_pinned_stage_action(
        context,
        step_id=ID,
        write_command=WRITE_COMMAND,
        stage_name=STAGE_NAME,
        stage_id=STAGE_ID,
        label=AUTOMATION_LABEL,
        previous_step_id=PREVIOUS_STEP_ID,
        previous_label=PREVIOUS_LABEL,
        auto_approve=False,
        command_args=command_args,
        review_context={
            "release_owner_approval_required": True,
            "start_date": context.clock.now().date().isoformat(),
            "manager_approved_by": approver,
        },
    )

def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    return release_stage.stage_remediation_hint(
        STAGE_NAME, STAGE_ID, reason, connector_error=connector_error, owner_approved=True
    )


KNOWLEDGE = {'summary': 'Start 100% Beta - Play Store with release-owner approval.',
 'what': 'Locates the matching Android Build Release run in msazure/One pipeline 397224 and '
         'prepares the exact `100% Beta - Play Store` stage start. Unlike the earlier Phase-5 '
         'stage starts, this write is never automation-approved: the release owner must review '
         'and approve its exact build, stage and review hash.\n',
 'who': 'Release Owner — review the exact build/stage preview and click **Approve & Execute** below. '
        'Friday starts are blocked by default unless you record explicit manager approval.\n',
 'where': ['pipeline: msazure/One Android Build Release definition 397224',
           'stage: 100% Beta - Play Store'],
 'how': 'Click **Preview** to verify the pinned Android Build Release (397224) run and `100% Beta - '
        'Play Store` stage, then click **Approve & Execute** (Monday–Thursday). On Friday, keep the '
        'release held unless you have explicit manager approval — if approved, enter the manager\'s '
        'alias in the Manager Approval field before previewing and executing. If Release Console '
        'cannot trigger the stage, start `100% Beta - Play Store` manually in Azure DevOps and mark '
        'this step completed.\n',
 'consequences': 'A real WRITE to Azure DevOps starts the 100% Beta - Play Store stage. The '
                 'reviewed plan binds the owner-local start date and any Friday manager '
                 'override evidence.\n',
 'faqs': [{'q': 'Can I start this stage on Friday?',
           'a': 'Not by default. Keep the release held; only proceed after explicit manager '
                'approval, with the manager identity bound into the reviewed request.'}]}
