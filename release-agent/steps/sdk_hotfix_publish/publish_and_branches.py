# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `sdk_hotfix_publish.publish_and_branches` — monitor #3033 Stages 5-9 until ready for PR creation."""
from __future__ import annotations

from collections.abc import Mapping

from orchestrator.evidence import PipelineEvidence, StepData
from orchestrator.outcomes import Blocked, Done, InProgress
from orchestrator.step_context import MISSING, StepContext, thaw
from steps.lib import sdk_hotfix_helpers as H
from tools import pipelines as P

ID = "publish_and_branches"
KIND = "auto_step"
NAME = "Monitor Stages 5-9 (Publish Internal, Maven Central & Integration Branches)"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True

# Stages that may legitimately complete with result 'skipped' depending on parameters
# (e.g. isLatestRelease=false skips UpdatePipelineVariables; Broker-only skips Maven jobs).
_SKIPPABLE_STAGES = frozenset({"PublishToMavenCentral", "UpdatePipelineVariables"})


def build(context: StepContext):
    run_id = H.pinned_sdk_run_id(context)
    if not run_id:
        return Blocked(
            "publish_and_branches: no SDK Hotfix #3033 run ID pinned — complete `sdk_hotfix_prep.trigger_pipeline` first."
        )

    inj_stages = context.input("stages", MISSING)
    if inj_stages is not MISSING and isinstance(inj_stages, Mapping):
        stage_map = {k: dict(v) for k, v in thaw(inj_stages).items()}
        timeline_health = None
    else:
        ok_tl, recs, tl_detail = P.get_timeline(P.ENGINEERING_ORG, P.ENGINEERING_PROJECT, run_id)
        if not ok_tl:
            return Blocked(
                f"publish_and_branches: couldn't read timeline for SDK Hotfix #{run_id} ({tl_detail}).",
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
        timeline_health = P.inspect_in_flight_timeline(recs or [])

    failed = []
    pending = []
    done_stages = []
    for sid in P.SDK_HOTFIX_PUBLISH_STAGE_IDS:
        info = stage_map.get(sid) or {}
        st = str(info.get("state") or "").lower()
        res = str(info.get("result") or "").lower()
        label = P.SDK_HOTFIX_STAGE_LABELS.get(sid, sid)
        if st == "completed":
            if res in ("succeeded", "succeededwithissues") or (res == "skipped" and sid in _SKIPPABLE_STAGES):
                done_stages.append(f"{label} ({res})")
            else:
                failed.append(f"{label} ({res or 'failed'})")
        else:
            pending.append(f"{label} ({st or 'pending'})")

    links = H.sdk_hotfix_links(run_id)
    step_data = {
        "run_id": run_id,
        "url": P.sdk_hotfix_build_url(run_id),
        "stages": {sid: stage_map.get(sid) for sid in P.SDK_HOTFIX_PUBLISH_STAGE_IDS},
    }
    if timeline_health:
        step_data["timeline_health"] = timeline_health

    updates = (
        StepData(step_data),
        PipelineEvidence({
            "sdk_hotfix": {
                "run_id": run_id,
                "url": P.sdk_hotfix_build_url(run_id),
                "def_id": P.SDK_HOTFIX_DEF,
                "stage": pending[0] if pending else (failed[0] if failed else "CreateBranchesForAutomatedPRs"),
            }
        }),
    )

    if failed:
        return Blocked(
            f"SDK Hotfix #{run_id} failed during publishing/branching: {', '.join(failed)}. "
            "Retry detection in #3033 automatically skips already-published packages if you rerun the failed stage.",
            links=links,
            updates=updates,
        )
    if pending:
        return InProgress(
            f"SDK Hotfix #{run_id} running Stages 5-9 — waiting on: {', '.join(pending)}.",
            links=links,
            updates=updates,
        )

    return Done(
        f"SDK Hotfix #{run_id} Stages 5-9 succeeded ({', '.join(done_stages)}). "
        "Ready to open Freeze (`working/release/* → release/*`) and Integration (`release-integration/* → dev`) PRs.",
        links=links,
        updates=updates,
    )


KNOWLEDGE = {
    "summary": "Track #3033 Stages 5-9 (RemoveRC, PublishInternal, PublishToMavenCentral, UpdatePipelineVariables, CreateBranchesForAutomatedPRs).",
    "what": (
        "Monitors publishing and integration-branch creation on `#3033`. Once Stage 9 (`CreateBranchesForAutomatedPRs`) "
        "finishes, unlocks `release_prs` to open both Freeze and Integration PRs for all patched SDK repos.\n"
    ),
    "who": "Automated by Release Console (`auto_step`).\n",
}
