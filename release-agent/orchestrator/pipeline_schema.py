# Copyright (c) Microsoft Corporation. All rights reserved.
"""Single source of truth for `pipeline_runs` slots, RC lanes, and summary schemas.

Adding or modifying a pipeline lane/slot happens here once; `authority.py`,
`context_boundary.py`, and `evidence_store.py` derive their behavior from these
declarative specs instead of duplicating per-lane conditionals.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from types import MappingProxyType
from typing import Mapping


class PipelineSlot(str, Enum):
    CHECKER = "checker"
    ORCHESTRATOR = "orchestrator"
    FINAL = "final"
    FINAL_AUTH = "final_auth"
    ECS = "ecs"
    LOCAL = "local"
    AUTH = "auth"
    AUTH_UI = "auth_ui"

    @property
    def spec(self) -> "PipelineLaneSpec":
        return PIPELINE_LANE_SPECS[self]

    @property
    def rc_lane(self) -> bool:
        return self.spec.rc_lane


@dataclass(frozen=True)
class PipelineLaneSpec:
    slot: PipelineSlot
    rc_lane: bool = False
    rc_key: str | None = None
    artifact_prefix: str | None = None
    requires_existing_rc: bool = False
    mutable_subkeys: tuple[str, ...] = ()
    summary_kind: str | None = None  # "mrwp" | "auth" | None


PIPELINE_LANE_SPECS: Mapping[PipelineSlot, PipelineLaneSpec] = MappingProxyType({
    PipelineSlot.CHECKER: PipelineLaneSpec(PipelineSlot.CHECKER),
    PipelineSlot.ORCHESTRATOR: PipelineLaneSpec(PipelineSlot.ORCHESTRATOR),
    PipelineSlot.FINAL: PipelineLaneSpec(PipelineSlot.FINAL),
    PipelineSlot.FINAL_AUTH: PipelineLaneSpec(PipelineSlot.FINAL_AUTH),
    PipelineSlot.ECS: PipelineLaneSpec(
        PipelineSlot.ECS,
        rc_lane=True,
        rc_key="ecs",
        artifact_prefix="mrwp-ecs",
        summary_kind="mrwp",
    ),
    PipelineSlot.LOCAL: PipelineLaneSpec(
        PipelineSlot.LOCAL,
        rc_lane=True,
        rc_key="local",
        artifact_prefix="mrwp-local",
        summary_kind="mrwp",
    ),
    PipelineSlot.AUTH: PipelineLaneSpec(
        PipelineSlot.AUTH,
        rc_lane=True,
        rc_key="auth",
        artifact_prefix="auth-ecs",
        summary_kind="auth",
    ),
    PipelineSlot.AUTH_UI: PipelineLaneSpec(
        PipelineSlot.AUTH_UI,
        rc_lane=True,
        rc_key="auth",
        requires_existing_rc=True,
        mutable_subkeys=("test", "verdict", "resolved_at"),
        summary_kind="auth",
    ),
})

RC_ARTIFACT_LANES: Mapping[str, str] = MappingProxyType({
    spec.rc_key: spec.artifact_prefix
    for spec in PIPELINE_LANE_SPECS.values()
    if spec.rc_key and spec.artifact_prefix
})

RC_SUMMARY_KIND_BY_LANE: Mapping[str, str] = MappingProxyType({
    spec.rc_key: spec.summary_kind
    for spec in PIPELINE_LANE_SPECS.values()
    if spec.rc_key and spec.summary_kind
})

MRWP_COUNT_FIELDS = ("total", "passed", "failed", "na", "count_basis", "build_id", "result_entries")
MRWP_SNAPSHOT_FIELDS = (
    "run_id", "id_source", "complete", "ran", "total", "resolved_at",
    "error", "tests_error", "failed_suites_error",
)
MRWP_STAGE_LIST_FIELDS = ("failed_stages", "yellow_stages", "never_ran")

AUTH_SNAPSHOT_FIELDS = ("build", "verdict", "resolved_at", "error")
AUTH_TEST_FIELDS = (
    "run_id", "apk_build_id", "complete", "ran", "total",
    "failed_stages", "yellow_stages", "never_ran", "error",
)
AUTH_SUITE_FIELDS = ("present", "total", "passed", "failed", "pct", "count_basis", "result_entries")
