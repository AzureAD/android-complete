# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `sdk_hotfix_prep.branch_setup` — poll #3033 Stages 1-3 and record resolved hotfix SDK versions."""
from __future__ import annotations

from collections.abc import Mapping

from orchestrator.authority import OwnStepData, PipelineScope, PipelineSlot, VersionEvidence
from orchestrator.evidence import PipelineEvidence, ReleaseVersions, StepData
from orchestrator.outcomes import Blocked, Done, InProgress
from orchestrator.step_context import MISSING, StepContext, thaw
from steps.lib import sdk_hotfix_helpers as H
from tools import pipelines as P

ID = "branch_setup"
KIND = "auto_step"
NAME = "Monitor Stages 1-3 (Version Resolution, Validation & Branch Setup)"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True
PIPELINE = "sdk_hotfix"
EVIDENCE = (
    OwnStepData(),
    PipelineScope(PipelineSlot.SDK_HOTFIX),
    VersionEvidence(keys=("common", "msal", "broker")),
)


def build(context: StepContext):
    run_id = H.pinned_sdk_run_id(context)
    if not run_id:
        return Blocked(
            "branch_setup: no SDK Hotfix #3033 run ID pinned — complete `sdk_hotfix_prep.trigger_pipeline` first."
        )

    inj_build = context.input("build", MISSING)
    inj_stages = context.input("stages", MISSING)
    if inj_build is not MISSING:
        build_info = thaw(inj_build) or {"id": run_id}
    else:
        ok_b, build_info, b_detail = P.find_sdk_hotfix_run(run_id)
        if not ok_b or not build_info:
            return Blocked(
                f"branch_setup: couldn't read SDK Hotfix #{run_id} ({b_detail or 'not found'}).",
                links=H.sdk_hotfix_links(run_id),
            )

    if inj_stages is not MISSING and isinstance(inj_stages, Mapping):
        stage_map = {k: dict(v) for k, v in thaw(inj_stages).items()}
    else:
        ok_tl, recs, tl_detail = P.get_timeline(P.ENGINEERING_ORG, P.ENGINEERING_PROJECT, run_id)
        if not ok_tl:
            return Blocked(
                f"branch_setup: couldn't read timeline for SDK Hotfix #{run_id} ({tl_detail}).",
                links=H.sdk_hotfix_links(run_id),
            )
        stage_map = {}
        for r in (recs or []):
            if r.get("type") != "Stage":
                continue
            sid = r.get("identifier") or P.SDK_HOTFIX_LABEL_TO_STAGE_ID.get(r.get("name") or "") or r.get("name")
            if sid:
                stage_map[sid] = {
                    "state": r.get("state"),
                    "result": r.get("result"),
                    "name": r.get("name") or P.SDK_HOTFIX_STAGE_LABELS.get(sid, sid),
                }

    versions = P.extract_sdk_hotfix_versions(build_info)
    links = H.sdk_hotfix_links(run_id) + H.working_branch_links(versions)

    failed = []
    pending = []
    for sid in P.SDK_HOTFIX_PREP_STAGE_IDS:
        info = stage_map.get(sid) or {}
        st = str(info.get("state") or "").lower()
        res = str(info.get("result") or "").lower()
        label = P.SDK_HOTFIX_STAGE_LABELS.get(sid, sid)
        if st == "completed":
            if res not in ("succeeded", "succeededwithissues"):
                failed.append(f"{label} ({res or 'failed'})")
        else:
            pending.append(f"{label} ({st or 'pending'})")

    step_data = {
        "run_id": run_id,
        "url": P.sdk_hotfix_build_url(run_id),
        "stages": {sid: stage_map.get(sid) for sid in P.SDK_HOTFIX_PREP_STAGE_IDS},
        "versions": versions,
    }
    runs = dict(thaw(context.evidence.pipeline_runs) or {})
    runs["sdk_hotfix"] = {
        "run_id": run_id,
        "url": P.sdk_hotfix_build_url(run_id),
        "def_id": P.SDK_HOTFIX_DEF,
        "versions": versions,
        "stage": "BranchSetup" if not pending and not failed else (pending[0] if pending else failed[0]),
    }
    updates = [
        StepData(step_data),
        PipelineEvidence(runs),
    ]
    if versions:
        updates.append(ReleaseVersions(versions))

    if failed:
        return Blocked(
            f"SDK Hotfix #{run_id} failed during setup: {', '.join(failed)}. "
            "Inspect the build logs (common causes: base tag missing, pre-existing hotfix branch, or incompatible Common version).",
            links=links,
            updates=tuple(updates),
        )
    if pending:
        return InProgress(
            f"SDK Hotfix #{run_id} running Stages 1-3 — waiting on: {', '.join(pending)}.",
            links=links,
            updates=tuple(updates),
        )
    if not versions:
        return Blocked(
            f"SDK Hotfix #{run_id} completed Stages 1-3, but no `Hotfix*Version-*` tags were found on the build.",
            links=links,
            updates=tuple(updates),
        )

    ver_summary = ", ".join(f"{k}={versions[k]}" for k in P.SDK_COMPONENT_ORDER if k in versions)
    return Done(
        f"SDK Hotfix #{run_id} Stages 1-3 succeeded — created `release/*` and `working/release/*` branches ({ver_summary}). "
        "Pipeline is now paused before Stage 4 (`TriggerRCTesting`) awaiting your hotfix commits.",
        links=links,
        updates=tuple(updates),
    )


KNOWLEDGE = {
    "summary": "Track #3033 Stages 1-3 (Version Resolution, Validation, Branch Setup) and record hotfix versions.",
    "what": (
        "Polls `VersionResolution`, `ValidateBranchesAndLibraries`, and `BranchSetup` on the pinned `#3033` "
        "build, parses `Hotfix{Common,Msal,Broker}Version-<v>` build tags into `state.versions`, and links "
        "each created `working/release/{ver}` branch.\n"
    ),
    "who": "Automated by Release Console (`auto_step`).\n",
}
