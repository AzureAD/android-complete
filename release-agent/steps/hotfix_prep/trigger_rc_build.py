# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `hotfix_prep.trigger_rc_build` — verify hotfix commits exist on `working-release/*` and queue def 475778."""
from __future__ import annotations

from orchestrator.step_context import StepContext
from steps.lib import auth_branch_rc as AB

ID = "trigger_rc_build"
KIND = "auto_write"
NAME = "Trigger Authenticator RC build & UI test suite"
REQUIRED_TOOLS = ("az",)
REPEATABLE = True
WRITE_COMMAND = "trigger-auth-rc-build"

POLICY = AB.RcTriggerPolicy(
    default_phase="hotfix_prep",
    require_ahead_of_release=True,
    cut_step_label="hotfix_prep.cut_branches",
)


def inspect_plan(context: StepContext) -> tuple[bool, dict | None, str, list[dict]]:
    return AB.inspect_rc_trigger_plan(context, POLICY)


def build(context: StepContext):
    return AB.build_rc_trigger(context, POLICY, write_command=WRITE_COMMAND, step_id=ID)


def evict_evidence(state) -> None:
    AB.evict_rc_ui_evidence(state)


def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    return AB.rc_trigger_remediation(reason, POLICY, connector_error=connector_error)


KNOWLEDGE = {
    "summary": "Verify hotfix commits landed on `working-release/*` and queue Authenticator RC build (`#475778`) with pinned GA SDKs.",
    "what": (
        "Compares the tip SHA of `working-release/YYYY/MM/DD` against `release/YYYY/MM/DD` to guarantee "
        "hotfix commits exist, then queues `msazure/One` pipeline `475778` (`AndroidBuildBroker1ES`) with "
        "`buildType=ReleaseCandidate` and `adAccountsVersion/commonVersion/msalVersion=Default` (using "
        "the GA SDK versions pinned in `PhoneFactor/gradle.properties`). Completing `475778` automatically "
        "triggers post-build Firebase UI tests (`#444678`).\n"
    ),
    "who": "Automated by Release Console (`auto_write` via `trigger-auth-rc-build`).\n",
    "where": [
        f"Authenticator RC Build: {AB.auth_pipeline_url('auth_build')}",
        f"Authenticator Post-Build UI Tests: {AB.auth_pipeline_url('auth_test')}",
    ],
    "how": (
        "Runs automatically after `commit_changes` is marked done. To push an additional hotfix commit and "
        "run RC2, rerun this step — downstream `build_verify` steps invalidate automatically.\n"
    ),
    "faqs": [
        {
            "q": "Why are `adAccountsVersion`, `commonVersion`, and `msalVersion` passed as `Default`?",
            "a": "Per `AuthLibraryVersionOverride.yml`, `Default` preserves the GA SDK versions already pinned "
                 "in `PhoneFactor/gradle.properties`, enables screen recording, stamps `BuildType-ReleaseCandidate`, "
                 "and triggers pipeline `444678` automatically on completion.",
        },
    ],
}
