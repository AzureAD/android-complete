# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `bake_beta` — monitor 100% Beta bake (2 business days + health pulse)."""
from __future__ import annotations

from orchestrator.authority import OwnStepData
from orchestrator.step_context import StepContext
from steps.monitor._ring_bake import BAKE_PARAMETERS, bake_remediation_hint, build_ring_bake
from tools import pipelines as P

ID = "bake_beta"
KIND = "auto_step"
NAME = "Monitor 100% Beta bake (2 biz days)"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "read_only"
LONG_RUNNING_IN_FLIGHT = True
RECHECK_WHEN_BLOCKED = True
EVIDENCE = (OwnStepData(),)
PARAMETERS = BAKE_PARAMETERS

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


def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    return bake_remediation_hint(STAGE_NAME, STAGE_ID, reason, connector_error=connector_error)


KNOWLEDGE = {
    "summary": "Monitor 100% Beta bake for 2 business days with active IcM and Play Console health checks.",
    "what": (
        "Verifies `Progress_Beta_100` completed on `AndroidBuildRelease` (397224), tracks 2 business days "
        "of bake time in the release owner's timezone, checks active Sev 0–2 / release-attributed IcMs and "
        "Google Play vitals/review state, and unlocks `prod_5_play_store` when clear.\n"
    ),
    "who": "Automated by Release Console (Auto-Drain) — immediately holds and alerts the release owner on any blocking IcM, Play rejection, or ANR spike.\n",
    "where": [
        "Pipeline: msazure/One AndroidBuildRelease (def 397224, stage `Progress_Beta_100`)",
        "Signals: IcM (team 78848) + Google Play Console (`beta` track vitals/review; requires MSFT VPN)",
    ],
    "how": (
        "No action needed while baking cleanly. If held due to an IcM, Google Play ANR spike, or store "
        "rejection, open the linked incident or Play Console (or run `/release-monitoring-report` from AI "
        "Assistance), halt the rollout in Play Console if customer-impacting, and click **Retry Step** once cleared.\n"
    ),
}
