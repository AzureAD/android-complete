# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `bake_prod_100` — monitor 100% Production bake (2 business days) before Partner Stores."""
from __future__ import annotations

from orchestrator.authority import OwnStepData
from orchestrator.step_context import StepContext
from steps.monitor._ring_bake import build_ring_bake
from tools import pipelines as P

ID = "bake_prod_100"
KIND = "auto_step"
NAME = "Monitor 100% Production bake (2 biz days)"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "read_only"
LONG_RUNNING_IN_FLIGHT = True
RECHECK_WHEN_BLOCKED = True
EVIDENCE = (OwnStepData(),)

STAGE_ID = P.AUTH_PROD_100_STAGE_ID
STAGE_NAME = P.AUTH_PROD_100_STAGE_NAME
RING_PCT = 100.0


def build(context: StepContext):
    return build_ring_bake(
        context,
        step_id=ID,
        stage_id=STAGE_ID,
        stage_name=STAGE_NAME,
        previous_step=("monitor", "prod_100_play_store"),
        previous_label="100% Production - Play Store",
        play_track="production",
        ring_pct=RING_PCT,
    )


KNOWLEDGE = {
    "summary": "Monitor 100% Production bake for 2 business days before unlocking Phase 7 (Partner Stores).",
    "what": (
        "Verifies `Progress_Prod_100` completed on pipeline 397224, tracks 2 business days at 100% "
        "with clean IcM and Play Console health signals, and unlocks Phase 7 (`partner`) and `close`.\n"
    ),
}
