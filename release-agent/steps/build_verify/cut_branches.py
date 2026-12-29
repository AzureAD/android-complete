# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `build_verify.cut_branches` — cut `working-release/YYYY/MM/DD` from mainline `working` via ADO Git Refs API."""
from __future__ import annotations

from orchestrator.authority import OwnStepData, VersionEvidence, WriteOperation
from orchestrator.step_context import StepContext
from steps.lib import auth_branch_rc as AB

ID = "cut_branches"
KIND = "auto_step"
NAME = "Cut working-release branch from mainline working (ADO Git API)"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "transactional"
EFFECT_RECOVERY = "frozen"
EVIDENCE = (OwnStepData(), VersionEvidence(keys=("authenticator",)))
WRITES = (WriteOperation.CREATE_AUTH_BRANCH_REFS,)

POLICY = AB.BranchCutPolicy(
    default_phase="build_verify",
    defer_release_branch=True,
    fixed_source_branch="working",
    branch_kind_label="release",
    ccd_remediation=True,
)


def prepare_effect(context: StepContext):
    return AB.prepare_branch_cut(context, POLICY)


def execute(context: StepContext):
    return AB.apply_branch_cut(context, POLICY)


def reconcile(context: StepContext):
    return AB.apply_branch_cut(context, POLICY)


def build(context: StepContext):
    if context.effect is None:
        raise ValueError("Cutting Authenticator release branch requires an authorized effect context")
    return execute(context)


def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    return AB.branch_cut_remediation(reason, POLICY, connector_error=connector_error)


KNOWLEDGE = {
    "summary": "Create `working-release/YYYY/MM/DD` from mainline `working` via ADO Git Refs API for Authenticator-only regular releases.",
    "what": (
        "Resolves the exact tip commit SHA of mainline `working` in `msazure/One` "
        "`AD-MFA-phonefactor-phoneApp-android` and creates `working-release/<CCD>` atomically using "
        "ADO Git Refs compare-and-swap (`oldObjectId = 0000...`), deferring `release/<CCD>` until "
        "`finalize.cut_ri_branch` after RC and Bug Bash validation pass.\n"
    ),
    "who": "Automated by Release Console (transactional `auto_step`, completes in <1s).\n",
    "where": [
        f"Authenticator repository: {AB.auth_repo_web_url()}",
    ],
    "how": (
        "Blocks immediately if either `working-release/<CCD>` or `release/<CCD>` already exists outside "
        "this run's own recovery checkpoint.\n"
    ),
    "faqs": [
        {
            "q": "Why defer cutting `release/YYYY/MM/DD` until Phase 4 (`finalize`)?",
            "a": "Deferring `release/*` lets RC and Bug Bash run on `working-release/*` without prematurely "
                 "triggering Play Store GA builds (`#355246`), and avoids unnecessary zero-diff Freeze/RI PRs "
                 "when no post-CCD cherry-picks are needed.",
        },
    ],
}
