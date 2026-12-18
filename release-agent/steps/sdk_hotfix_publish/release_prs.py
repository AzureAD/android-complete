# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `sdk_hotfix_publish.release_prs` — open Freeze & Integration PRs for patched SDK repos."""
from __future__ import annotations

from orchestrator.outcomes import Blocked, NeedsSkill
from orchestrator.step_context import StepContext
from steps.lib import sdk_hotfix_helpers as H
from tools import pipelines as P

ID = "release_prs"
KIND = "auto_write"
NAME = "Open SDK hotfix Freeze & Integration PRs"
REQUIRED_TOOLS = ("gh",)
REPEATABLE = True
WRITE_COMMAND = "create-sdk-hotfix-prs"


def build(context: StepContext):
    versions = H.patched_sdk_versions(context)
    if not versions:
        return Blocked(
            "release_prs: no patched SDK versions found in `state.versions` (`common`/`msal`/`broker`). "
            "Complete `sdk_hotfix_prep.branch_setup` first."
        )

    rid = context.release.release_id
    repos = [k for k in P.SDK_COMPONENT_ORDER if k in versions]
    pr_desc = ", ".join(
        f"{k} v{versions[k]} (`working/release/{versions[k]} → release/{versions[k]}` & "
        f"`release-integration/{versions[k]} → dev`)"
        for k in repos
    )
    return NeedsSkill(
        tool=WRITE_COMMAND,
        payload={
            "release": rid,
            "repos": repos,
            "versions": versions,
            "followup_command": (
                f"{WRITE_COMMAND} --release {rid} --execute --auto-approve "
                "--executor sdk-hotfix-pr-automation"
            ),
        },
        record_as=ID,
        summary=f"Open Freeze + Integration PRs for patched SDK repo(s): {', '.join(repos)}",
        note=(
            f"Opens both Freeze PRs (`working/release/<v> → release/<v>`) and Integration PRs "
            f"(`release-integration/<v> → dev`) for: {pr_desc}. Skipped components are untouched."
        ),
        outbound=True,
    )


KNOWLEDGE = {
    "summary": "Create Freeze (`working/release/{v} → release/{v}`) and Integration (`release-integration/{v} → dev`) PRs for patched SDK repos.",
    "what": (
        "Uses the reviewed Git write-plan engine scoped strictly to the patched SDK component(s) in "
        "`state.versions` (`common`, `msal`, `broker`) to open both Freeze PRs and Integration PRs.\n"
    ),
    "who": "Automated by Release Console (`auto_write` via `create-sdk-hotfix-prs`).\n",
}
