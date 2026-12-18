# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `sdk_hotfix_prep.commit_changes` — human action to push hotfix commits to `working/release/{ver}`."""
from __future__ import annotations

from orchestrator.outcomes import NeedsHuman
from orchestrator.step_context import StepContext
from steps.lib import sdk_hotfix_helpers as H
from tools import pipelines as P

ID = "commit_changes"
KIND = "human_action"
NAME = "Push SDK hotfix commits to working/release/* branches"
REQUIRED_TOOLS = ()


def build(context: StepContext):
    versions = H.patched_sdk_versions(context)
    if versions:
        branch_list = ", ".join(
            f"{k}: `working/release/{versions[k]}`" for k in P.SDK_COMPONENT_ORDER if k in versions
        )
    else:
        branch_list = "`working/release/<hotfix-version>` for each patched SDK repo"
    return NeedsHuman(
        f"Cherry-pick / merge your hotfix fix(es) onto {branch_list} "
        "(do NOT push directly to `release/*`), then mark this step Done to unlock Stage 4 (`TriggerRCTesting`) approval."
    )


KNOWLEDGE = {
    "summary": "Push or merge your SDK hotfix commits to `working/release/{version}` before approving Stage 4 RC testing.",
    "what": (
        "Stage 3 (`BranchSetup`) created `working/release/{ver}` and `release/{ver}` for each patched SDK "
        "component and paused before Stage 4 (`TriggerRCTesting`). Land your fix commits onto "
        "`working/release/{ver}` (and keep `release/{ver}` untouched — Freeze PRs merge into `release/{ver}` "
        "after Stage 9).\n"
    ),
    "who": "Release Owner / Hotfix Engineer — push or merge commits onto `working/release/{ver}`, then click **Mark Done**.\n",
}
