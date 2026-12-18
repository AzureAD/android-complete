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
    SDK_HOTFIX = "sdk_hotfix"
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
    PipelineSlot.SDK_HOTFIX: PipelineLaneSpec(PipelineSlot.SDK_HOTFIX),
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


def resolve_release_versions(
    state_versions: Mapping | None,
    pipeline_runs: Mapping | None,
) -> dict[str, str | None]:
    """Single canonical projection for release SDK & Authenticator versions/branch.

    Resolves:
      - `broker`, `msal`, `common`: `state.versions` (canonical) with `orchestrator.versions` fallback.
      - `authenticator_version`: `final_auth.authenticator_version` -> RC `auth.build.build_number`
        (actual APK build number, e.g. `6.2612.8206-rc195385195`) -> `auth.build.version` fallback.
      - `authenticator_branch`: `state.versions["authenticator"]` -> RC `auth.build.branch`.
    """
    sv = state_versions if isinstance(state_versions, Mapping) else {}
    pr = pipeline_runs if isinstance(pipeline_runs, Mapping) else {}
    orch_run = pr.get("orchestrator") if isinstance(pr.get("orchestrator"), Mapping) else {}
    orch_versions = orch_run.get("versions") if isinstance(orch_run.get("versions"), Mapping) else {}
    final_auth = pr.get("final_auth") if isinstance(pr.get("final_auth"), Mapping) else {}
    rcs = pr.get("rcs") if isinstance(pr.get("rcs"), list) else []
    rc = rcs[-1] if rcs and isinstance(rcs[-1], Mapping) else {}
    auth_lane = rc.get("auth") if isinstance(rc.get("auth"), Mapping) else {}
    auth_build = auth_lane.get("build") if isinstance(auth_lane.get("build"), Mapping) else auth_lane

    return {
        "broker": str(sv.get("broker") or orch_versions.get("Broker") or "").strip() or None,
        "msal": str(sv.get("msal") or orch_versions.get("Msal") or "").strip() or None,
        "common": str(sv.get("common") or orch_versions.get("Common") or "").strip() or None,
        "authenticator_version": (
            str(
                final_auth.get("authenticator_version")
                or auth_build.get("build_number")
                or auth_build.get("version")
                or ""
            ).strip()
            or None
        ),
        "authenticator_branch": (
            str(sv.get("authenticator") or auth_build.get("branch") or "").strip()
            or None
        ),
    }
