# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `bake_prod_100` — monitor 100% Production bake (2 business days) before Partner Stores."""
from __future__ import annotations

from orchestrator.authority import OwnStepData
from orchestrator.step_context import StepContext
from steps.monitor._ring_bake import (
    BAKE_EVICT_DATA_KEYS,
    BAKE_PARAMETERS,
    bake_remediation_hint,
    build_ring_bake,
    make_bake_evict_artifacts,
    make_bake_knowledge,
)
from tools import pipelines as P

ID = "bake_prod_100"
KIND = "auto_step"
NAME = "Monitor 100% Production bake (2 biz days)"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "read_only"
LONG_RUNNING_IN_FLIGHT = True
RECHECK_WHEN_BLOCKED = True
EVIDENCE = (OwnStepData(),)
PARAMETERS = BAKE_PARAMETERS
EVICT_DATA_KEYS = BAKE_EVICT_DATA_KEYS
evict_artifacts = make_bake_evict_artifacts(ID)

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


def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    return bake_remediation_hint(STAGE_NAME, STAGE_ID, reason, connector_error=connector_error)


KNOWLEDGE = make_bake_knowledge(
    ring_label="100% Production",
    stage_id=STAGE_ID,
    play_track="production",
    next_step_label="Phase 7 (Partner Stores)",
    adoption_rule="informational 100% fleet adoption",
)
