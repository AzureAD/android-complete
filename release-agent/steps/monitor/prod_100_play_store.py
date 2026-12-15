# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `prod_100_play_store` — owner-approved 100% Production Play Store stage start."""
from __future__ import annotations

from steps.monitor._ring_promote import BuildParameters, make_prod_promote_step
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


KNOWLEDGE = {
    "summary": "Promote to 100% Production (`Progress_Prod_100`) with release-owner approval.",
    "what": (
        "Promotes the pinned `AndroidBuildRelease` (397224) release from 50% to 100% Production after "
        "`bake_prod_50` clears 2 business days and >=15% adoption. Completing `Progress_Prod_100` "
        "automatically triggers `Publish_To_nGMS` in `AndroidRelease.yml`. Allowed on Fridays.\n"
    ),
    "who": "Release Owner — review the bake scorecard and stage preview, then click **Approve & Execute**.\n",
    "where": [
        "Pipeline: msazure/One AndroidBuildRelease (def 397224)",
        "Stage: 100% Production - Play Store (`Progress_Prod_100` → auto-triggers `Publish_To_nGMS`)",
    ],
    "how": (
        "Optionally run `/release-monitoring-report` from AI Assistance. Click **Preview** to verify the "
        "pinned `397224` build and bake scorecard, then click **Approve & Execute**.\n"
    ),
}
