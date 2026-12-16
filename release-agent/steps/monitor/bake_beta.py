# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `bake_beta` — monitor 100% Beta bake (2 business days + health pulse)."""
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

ID = "bake_beta"
KIND = "auto_step"
NAME = "Monitor 100% Beta bake (2 biz days)"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "read_only"
LONG_RUNNING_IN_FLIGHT = True
RECHECK_WHEN_BLOCKED = True
EVIDENCE = (OwnStepData(),)
PARAMETERS = BAKE_PARAMETERS
EVICT_DATA_KEYS = BAKE_EVICT_DATA_KEYS
evict_artifacts = make_bake_evict_artifacts(ID)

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


KNOWLEDGE = make_bake_knowledge(
    ring_label="100% Beta",
    stage_id=STAGE_ID,
    play_track="beta",
    next_step_label="prod_5_play_store",
    adoption_rule="informational Beta fleet share (no % gate)",
)
