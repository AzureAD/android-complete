# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `build_verify.trigger_rc_build` — queue Authenticator RC build (`#475778`) on `working-release/*`."""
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
    default_phase="build_verify",
    require_ahead_of_release=False,
    cut_step_label="build_verify.cut_branches",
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
    "summary": "Queue Authenticator RC build (`#475778`) on `working-release/YYYY/MM/DD` with pinned GA SDKs.",
    "what": (
        "Queues `msazure/One` pipeline `475778` (`AndroidBuildBroker1ES`) on `working-release/YYYY/MM/DD` "
        "with `buildType=ReleaseCandidate` and `adAccountsVersion/commonVersion/msalVersion=Default` (using "
        "the GA SDK versions pinned in `PhoneFactor/gradle.properties`). Completing `475778` automatically "
        "triggers post-build Firebase UI tests (`#444678`).\n"
    ),
    "who": "Automated by Release Console (`auto_write` via `trigger-auth-rc-build`).\n",
    "where": [
        f"Authenticator RC Build: {AB.auth_pipeline_url('auth_build')}",
        f"Authenticator Post-Build UI Tests: {AB.auth_pipeline_url('auth_test')}",
    ],
    "how": (
        "Runs automatically after `cut_branches` completes. If you cherry-pick a post-CCD fix onto "
        "`working-release/*` during RC or Bug Bash, rerun this step to build a fresh RC.\n"
    ),
}
