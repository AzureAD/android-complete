# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `bake_beta` — monitor 100% Beta bake (2 business days + health pulse)."""
from __future__ import annotations

from orchestrator.authority import OwnStepData
from orchestrator.step_context import StepContext
from steps.monitor._ring_bake import build_ring_bake
from tools import pipelines as P

ID = "bake_beta"
KIND = "auto_step"
NAME = "Monitor 100% Beta bake (2 biz days)"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "read_only"
LONG_RUNNING_IN_FLIGHT = True
RECHECK_WHEN_BLOCKED = True
EVIDENCE = (OwnStepData(),)

STAGE_ID = P.AUTH_BETA_STAGE_ID
STAGE_NAME = P.AUTH_BETA_STAGE_NAME


def build(context: StepContext):
    return build_ring_bake(
        context,
        step_id=ID,
        stage_id=STAGE_ID,
        stage_name=STAGE_NAME,
        previous_step=("rollout_start", "beta_play_store"),
        previous_label="100% Beta - Play Store",
        play_track="beta",
    )


KNOWLEDGE = {
    "summary": "Monitor 100% Beta bake for 2 business days with active IcM and Play Console health checks.",
    "what": (
        "Verifies `Progress_Beta_100` completed on pipeline 397224, tracks 2 business days of bake time "
        "in the release owner's timezone, checks active Sev 0-2 / release-attributed IcMs and Google Play "
        "vitals/review state, and unlocks `prod_5_play_store` when clear.\n"
    ),
    "who": "Checked automatically by Release Console during Auto-Drain. Immediately holds and alerts the release owner if a blocking IcM or Google Play ANR/rejection is detected.\n",
    "how": (
        "If held due to an IcM, Google Play ANR spike, or store rejection: investigate the linked "
        "IcM or Play Console vitals (you can also run `/release-monitoring-report` from AI Assistance), "
        "halt rollout in Google Play Console if customer-impacting, or click **Rerun Step** once resolved.\n"
    ),
}
