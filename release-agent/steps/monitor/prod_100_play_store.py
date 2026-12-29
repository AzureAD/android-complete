# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `prod_100_play_store` — owner-approved 100% Production Play Store stage start."""
from __future__ import annotations

from steps.monitor._ring_promote import BuildParameters, make_prod_promote_step, make_promote_knowledge
from steps.rollout_start import release_stage
from tools import pipelines as P

PHASE = "monitor"
ID = "prod_100_play_store"
KIND = "approval_write"
NAME = "Promote to 100% Production - Play Store (owner approval)"
REQUIRED_TOOLS = ("az",)
ALLOW_FRIDAY = True
WRITE_COMMAND = "start-prod-100-play-store"
STAGE_ID = P.AUTH_PROD_100_STAGE_ID
STAGE_NAME = P.AUTH_PROD_100_STAGE_NAME
AUTOMATION_LABEL = "prod-100-play-store"
PREVIOUS_STEP_ID = "bake_prod_50"
PREVIOUS_LABEL = "Monitor 50% Production bake"

stage_started = release_stage.stage_started
stage_failed = release_stage.stage_failed
PARAMETERS = {"build": BuildParameters}

resolve_target, manager_approval, build = make_prod_promote_step(
    step_id=ID,
    write_command=WRITE_COMMAND,
    stage_id=STAGE_ID,
    stage_name=STAGE_NAME,
    automation_label=AUTOMATION_LABEL,
    previous_bake_step=PREVIOUS_STEP_ID,
    previous_label=PREVIOUS_LABEL,
    allow_friday=ALLOW_FRIDAY,
    extra_notes="Completing Progress_Prod_100 automatically triggers Publish_To_nGMS in AndroidRelease.yml.",
)

def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    return release_stage.stage_remediation_hint(
        STAGE_NAME, STAGE_ID, reason, connector_error=connector_error, owner_approved=True
    )


KNOWLEDGE = make_promote_knowledge(
    ring_label="100% Production",
    stage_id=STAGE_ID,
    prev_bake_step=PREVIOUS_STEP_ID,
    prereq_summary="2 business days and >=15% eligible-pool adoption at 50% Production",
    allow_friday=ALLOW_FRIDAY,
    extra_note="Completing `Progress_Prod_100` automatically triggers `Publish_To_nGMS` in `AndroidRelease.yml`.",
)
