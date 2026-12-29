# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `hotfix_prep.cut_branches` — cut `release/YYYY/MM/DD` & `working-release/YYYY/MM/DD` via ADO Git Refs API."""
from __future__ import annotations

from orchestrator.authority import OwnStepData, VersionEvidence, WriteOperation
from orchestrator.step_context import StepContext
from steps.lib import auth_branch_rc as AB

ID = "cut_branches"
KIND = "auto_step"
NAME = "Cut release & working-release branches (ADO Git API)"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "transactional"
EFFECT_RECOVERY = "frozen"
EVIDENCE = (OwnStepData(), VersionEvidence(keys=("authenticator",)))
WRITES = (WriteOperation.CREATE_AUTH_BRANCH_REFS,)

POLICY = AB.BranchCutPolicy(
    default_phase="hotfix_prep",
    defer_release_branch=False,
    fixed_source_branch=None,
    branch_kind_label="hotfix",
    ccd_remediation=False,
)


def prepare_effect(context: StepContext):
    return AB.prepare_branch_cut(context, POLICY)


def execute(context: StepContext):
    return AB.apply_branch_cut(context, POLICY)


def reconcile(context: StepContext):
    return AB.apply_branch_cut(context, POLICY)


def build(context: StepContext):
    if context.effect is None:
        raise ValueError("Cutting hotfix branches requires an authorized effect context")
    return execute(context)


def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    return AB.branch_cut_remediation(reason, POLICY, connector_error=connector_error)


KNOWLEDGE = {
    "summary": "Create `release/YYYY/MM/DD` and `working-release/YYYY/MM/DD` directly from the source release branch via ADO Git Refs API.",
    "what": (
        "Resolves the exact commit SHA of the chosen `source_branch` (typically the latest production "
        "`release/YYYY/MM/DD` branch in `msazure/One` `AD-MFA-phonefactor-phoneApp-android`) and creates "
        "both `release/<hotfix-date>` and `working-release/<hotfix-date>` atomically using ADO Git Refs "
        "compare-and-swap (`oldObjectId = 0000...`). Records `state.versions.authenticator = release/<hotfix-date>`.\n"
    ),
    "who": "Automated by Release Console (transactional `auto_step`, completes in <1s with zero pipeline queue wait).\n",
    "where": [
        f"Authenticator repository: {AB.auth_repo_web_url()}",
    ],
    "how": (
        "If either target branch already exists (not created by this run's own recovery checkpoint), the step "
        "immediately blocks and links the pre-existing branch(es) so an existing release is never overwritten.\n"
    ),
    "faqs": [
        {
            "q": "Why cut both `release/*` and `working-release/*` at the same source commit?",
            "a": "Hotfix commits land on `working-release/*` first so `trigger_rc_build` can verify new commits "
                 "exist ahead of `release/*` and run full RC + Firebase UI testing before the Freeze PR merges "
                 "`working-release/*` into `release/*` to trigger Play Store production builds.",
        },
    ],
}
