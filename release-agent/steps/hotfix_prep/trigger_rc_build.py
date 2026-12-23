# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `hotfix_prep.trigger_rc_build` — verify hotfix commits exist on `working-release/*` and queue def 475778."""
from __future__ import annotations

from orchestrator.outcomes import Blocked, NeedsSkill
from orchestrator.step_context import MISSING, StepContext
from tools import pipelines as P

ID = "trigger_rc_build"
KIND = "auto_write"
NAME = "Trigger Authenticator RC build & UI test suite"
REQUIRED_TOOLS = ("az",)
REPEATABLE = True
WRITE_COMMAND = "trigger-auth-rc-build"


def inspect_plan(context: StepContext) -> tuple[bool, dict | None, str, list[dict]]:
    """Inspect branch refs and verify `working-release/*` is ahead of `release/*`."""
    release_branch = str((getattr(context.release, "versions", None) or {}).get("authenticator") or "").strip()
    if not release_branch:
        return (
            False,
            None,
            "trigger_rc_build: no Authenticator release branch in `state.versions.authenticator` — "
            "complete `hotfix_prep.cut_branches` first.",
            [],
        )
    working_branch = release_branch if release_branch.startswith("working-") else f"working-{release_branch}"
    links = [
        {"name": working_branch, "url": P.auth_branch_url(working_branch)},
        {"name": release_branch, "url": P.auth_branch_url(release_branch)},
    ]

    inj_rel = context.input("release_commit", MISSING)
    inj_wrk = context.input("working_commit", MISSING)
    injected_refs = inj_rel is not MISSING or inj_wrk is not MISSING
    if injected_refs:
        release_sha = None if inj_rel is MISSING else (str(inj_rel).strip() or None)
        working_sha = None if inj_wrk is MISSING else (str(inj_wrk).strip() or None)
    else:
        fn = context.services.repositories.inspect_auth_branch_refs or P.inspect_auth_branch_refs
        ok, refs, detail = fn([release_branch, working_branch])
        if not ok:
            hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
            return (
                False,
                None,
                f"trigger_rc_build: could not inspect Authenticator branch refs ({detail}){hint}.",
                links,
            )
        release_sha = refs.get(release_branch)
        working_sha = refs.get(working_branch)

    hf = getattr(context.release, "hotfix", None) or {}
    source_branch = str(hf.get("source_branch") or "").strip().removeprefix("refs/heads/")
    defer_release_branch = source_branch == "working"

    if not working_sha:
        return (False, None, f"trigger_rc_build: working branch '{working_branch}' does not exist.", links)
    if not defer_release_branch:
        if not release_sha:
            return (False, None, f"trigger_rc_build: release branch '{release_branch}' does not exist.", links)
        if working_sha.lower() == release_sha.lower():
            return (
                False,
                None,
                f"trigger_rc_build: '{working_branch}' has no new commits ahead of '{release_branch}' "
                f"(both at {working_sha[:8]}). Commit/merge your hotfix changes to '{working_branch}' "
                "first, then click Retry Step.",
                links,
            )

    inj_tp = context.input("template_parameters", MISSING)
    yaml_meta = None
    if inj_tp is not MISSING and isinstance(inj_tp, dict):
        template_params = {str(k): str(v) for k, v in inj_tp.items()}
    elif injected_refs:
        template_params = {
            "buildType": "ReleaseCandidate",
            "adAccountsVersion": "Default",
            "commonVersion": "Default",
            "msalVersion": "Default",
        }
    else:
        resolver = (
            getattr(context.services.pipelines, "resolve_auth_rc_template_parameters", None)
            or P.resolve_auth_rc_template_parameters
        )
        ok_tp, template_params, tp_detail, yaml_meta = resolver(working_sha, version_type="commit")
        if not ok_tp or not template_params:
            return (
                False,
                None,
                f"trigger_rc_build: {tp_detail}",
                links,
            )

    plan = {
        "release_branch": release_branch,
        "working_branch": working_branch,
        "release_commit": release_sha,
        "working_commit": working_sha,
        "pipeline_id": P.AUTH_BUILD_DEF,
        "template_parameters": template_params,
    }
    if yaml_meta:
        plan["yaml_contract"] = yaml_meta
    return (True, plan, "", links)


def build(context: StepContext):
    ok, plan, detail, links = inspect_plan(context)
    if not ok or not plan:
        return Blocked(detail, links=links)

    rid = context.release.release_id
    return NeedsSkill(
        tool=WRITE_COMMAND,
        payload={
            "release": rid,
            "plan": plan,
            "followup_command": (
                f"{WRITE_COMMAND} --release {rid} --execute --auto-approve "
                "--executor auth-hotfix-rc-automation"
            ),
        },
        record_as=ID,
        summary=(
            f"Queue Authenticator RC build (def {P.AUTH_BUILD_DEF}) on `{plan['working_branch']}` "
            f"at {plan['working_commit'][:8]}"
        ),
        note=(
            f"`{plan['working_branch']}` ({plan['working_commit'][:8]}) is ahead of "
            f"`{plan['release_branch']}` ({plan['release_commit'][:8]}); ready to queue "
            f"def {P.AUTH_BUILD_DEF} (buildType=ReleaseCandidate, Default pinned GA SDKs)."
        ),
        outbound=True,
    )


def evict_evidence(state) -> None:
    """Clear previous RC build/UI/report evidence when re-triggering a fresh hotfix RC."""
    pr = getattr(state, "pipeline_runs", None)
    if isinstance(pr, dict):
        rcs = pr.get("rcs")
        if isinstance(rcs, list) and rcs and isinstance(rcs[-1], dict):
            rcs[-1].pop("ui_evidence", None)


def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    from orchestrator.remediation import RemediationSpec

    if connector_error:
        return None
    low = str(reason or "").lower()
    if "no new commits ahead" in low:
        return RemediationSpec(
            category="domain_blocker",
            system="Authenticator Hotfix Branch",
            headline="No new commits found on `working-release/*` yet.",
            steps=(
                "Push or merge your hotfix commit(s) onto `working-release/YYYY/MM/DD`.",
                "Click **Retry Step** once the branch tip advances ahead of `release/YYYY/MM/DD`.",
            ),
            recommended_actions=("open_link", "retry_step"),
        )
    return RemediationSpec(
        category="domain_blocker",
        system="Azure Pipelines (msazure/One #475778)",
        headline="Could not queue Authenticator RC build.",
        steps=(
            "Verify `az login` has queue permission on `msazure/One` pipeline `475778` (`AndroidBuildBroker1ES`).",
            "Retry the step after refreshing authentication.",
        ),
        recommended_actions=("retry_step",),
    )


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
        "Authenticator RC Build (def 475778): https://msazure.visualstudio.com/One/_build?definitionId=475778",
        "Authenticator Post-Build UI Tests (def 444678): https://msazure.visualstudio.com/One/_build?definitionId=444678",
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
