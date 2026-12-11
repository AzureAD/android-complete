# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `bake_prod_50` — monitor 50% Production bake (2 business days + >=15% eligible-pool adoption)."""
from __future__ import annotations

from orchestrator.authority import OwnStepData
from orchestrator.step_context import StepContext
from steps.monitor._ring_bake import build_ring_bake
from tools import pipelines as P
from tools.coordinates import coords

ID = "bake_prod_50"
KIND = "auto_step"
NAME = "Monitor 50% Production bake (2 biz days + >=15% adoption)"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "read_only"
LONG_RUNNING_IN_FLIGHT = True
RECHECK_WHEN_BLOCKED = True
EVIDENCE = (OwnStepData(),)

STAGE_ID = P.AUTH_PROD_50_STAGE_ID
STAGE_NAME = P.AUTH_PROD_50_STAGE_NAME
RING_PCT = 50.0
MIN_ADOPTION_PCT = float(coords.monitoring("adoption_gates")["prod_50"])


def build(context: StepContext):
    return build_ring_bake(
        context,
        step_id=ID,
        stage_id=STAGE_ID,
        stage_name=STAGE_NAME,
        previous_step=("monitor", "prod_50_play_store"),
        previous_label="50% Production - Play Store",
        play_track="production",
        ring_pct=RING_PCT,
        min_adoption_pct=MIN_ADOPTION_PCT,
    )


KNOWLEDGE = {
    "summary": "Monitor 50% Production bake for 2 business days and >=15% eligible-pool adoption.",
    "what": (
        "Verifies `Progress_Prod_50` completed on pipeline 397224, tracks 2 business days of bake time "
        "and >=15% eligible-pool adoption in Kusto, checks active IcMs and Google Play vitals/review state, "
        "and unlocks `prod_100_play_store`.\n"
    ),
}
