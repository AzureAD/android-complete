# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `prod_5_play_store` — owner-approved 5% Production Play Store stage start."""
from __future__ import annotations

from steps.monitor._ring_promote import BuildParameters, make_prod_promote_step
from steps.rollout_start import release_stage
from tools import pipelines as P

PHASE = "monitor"
ID = "prod_5_play_store"
KIND = "external"
NAME = "Promote to 5% Production - Play Store (owner approval)"
REQUIRED_TOOLS = ("az",)
REQUIRES_APPROVAL = True
REQUIRES_OWNER_APPROVAL = True
ALLOW_FRIDAY = False
WRITE_COMMAND = "start-prod-5-play-store"
STAGE_ID = P.AUTH_PROD_5_STAGE_ID
STAGE_NAME = P.AUTH_PROD_5_STAGE_NAME
AUTOMATION_LABEL = "prod-5-play-store"
PREVIOUS_STEP_ID = "bake_beta"
PREVIOUS_LABEL = "Monitor 100% Beta bake"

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
)

KNOWLEDGE = {
    "summary": "Start `Progress_Prod_5` (5% Production - Play Store) with release-owner approval.",
    "what": (
        "Promotes the pinned pipeline-397224 release from Beta to 5% Production in Google Play Store "
        "after `bake_beta` clears 2 business days with clean health signals.\n"
    ),
    "who": (
        "Requires release-owner approval (`--approved-by <state.owner_email>`). Friday starts are "
        "blocked by default unless the release owner attests manager approval via `--manager-approved-by`.\n"
    ),
}
