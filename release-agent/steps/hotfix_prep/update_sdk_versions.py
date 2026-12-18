# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `hotfix_prep.update_sdk_versions` — update patched SDK versions in Authenticator `PhoneFactor/gradle.properties`."""
from __future__ import annotations

from collections.abc import Mapping

from orchestrator.authority import OwnStepData
from orchestrator.outcomes import Blocked, Done, NeedsSkill
from orchestrator.evidence import StepData
from orchestrator.step_context import MISSING, StepContext
from steps.lib import sdk_hotfix_helpers as H
from tools import pipelines as P

ID = "update_sdk_versions"
KIND = "auto_write"
NAME = "Update Authenticator PhoneFactor/gradle.properties with hotfix SDK versions"
REQUIRED_TOOLS = ("az",)
REPEATABLE = True
WRITE_COMMAND = "update-auth-sdk-versions"
EVIDENCE = (OwnStepData(),)


def inspect_plan(context: StepContext) -> tuple[bool, dict | None, str, list[dict]]:
    """Inspect `working-release/*` tip + `PhoneFactor/gradle.properties` and compute minimal SDK version diff."""
    release_branch = str((getattr(context.release, "versions", None) or {}).get("authenticator") or "").strip()
    if not release_branch:
        return (
            False,
            None,
            "update_sdk_versions: missing `state.versions.authenticator` — complete `hotfix_prep.cut_branches` first.",
            [],
        )
    working_branch = release_branch if release_branch.startswith("working-") else f"working-{release_branch}"
    sdk_versions = H.patched_sdk_versions(context)
    if not sdk_versions:
        return (
            False,
            None,
            "update_sdk_versions: no patched SDK versions found in `state.versions` (`common`/`msal`/`broker`). "
            "Complete the SDK hotfix phases first.",
            [{"name": working_branch, "url": P.auth_branch_url(working_branch)}],
        )

    links = [{"name": working_branch, "url": P.auth_branch_url(working_branch)}]

    inj_sha = context.input("working_commit", MISSING)
    inj_content = context.input("gradle_properties", MISSING)
    if inj_sha is not MISSING:
        working_sha = str(inj_sha or "").strip()
    else:
        fn = context.services.repositories.inspect_auth_branch_refs or P.inspect_auth_branch_refs
        ok_ref, refs, ref_detail = fn([working_branch])
        if not ok_ref:
            hint = " — run `az login`" if str(ref_detail).startswith("AUTH") else ""
            return (False, None, f"update_sdk_versions: could not inspect '{working_branch}' ({ref_detail}){hint}.", links)
        working_sha = str((refs or {}).get(working_branch) or "").strip()
    if not working_sha:
        return (False, None, f"update_sdk_versions: working branch '{working_branch}' does not exist.", links)

    if inj_content is not MISSING:
        current_text = str(inj_content)
    else:
        ok_g, current_text, g_detail = P.read_auth_gradle_properties(working_branch)
        if not ok_g or current_text is None:
            return (
                False,
                None,
                f"update_sdk_versions: could not read PhoneFactor/gradle.properties on '{working_branch}' ({g_detail}).",
                links,
            )

    try:
        updated_text, changed = P.rewrite_auth_gradle_properties(current_text, sdk_versions)
    except ValueError as exc:
        return (False, None, f"update_sdk_versions: {exc}", links)

    current_versions = P.parse_auth_gradle_sdk_versions(current_text)
    parts = [f"{k}={sdk_versions[k]}" for k in P.SDK_COMPONENT_ORDER if k in changed]
    commit_msg = f"Update hotfix SDK versions in PhoneFactor/gradle.properties ({', '.join(parts)})" if parts else ""
    plan = {
        "release_branch": release_branch,
        "working_branch": working_branch,
        "working_commit": working_sha,
        "sdk_versions": sdk_versions,
        "current_versions": current_versions,
        "changed": {k: {"from": old_v, "to": new_v} for k, (old_v, new_v) in changed.items()},
        "already_up_to_date": not bool(changed),
        "updated_content": updated_text,
        "commit_message": commit_msg,
    }
    return (True, plan, "", links)


def build(context: StepContext):
    ok, plan, detail, links = inspect_plan(context)
    if not ok or not plan:
        return Blocked(detail, links=links)

    if plan["already_up_to_date"]:
        summary_vers = ", ".join(f"{k}={plan['sdk_versions'][k]}" for k in P.SDK_COMPONENT_ORDER if k in plan["sdk_versions"])
        return Done(
            f"`PhoneFactor/gradle.properties` on `{plan['working_branch']}` already matches hotfix SDK version(s) ({summary_vers}).",
            links=links,
            updates=(StepData({
                "working_branch": plan["working_branch"],
                "working_commit": plan["working_commit"],
                "sdk_versions": plan["sdk_versions"],
                "changed": {},
            }),),
        )

    rid = context.release.release_id
    diffs = ", ".join(
        f"{k}: {plan['changed'][k]['from']} → {plan['changed'][k]['to']}"
        for k in P.SDK_COMPONENT_ORDER
        if k in plan["changed"]
    )
    return NeedsSkill(
        tool=WRITE_COMMAND,
        payload={
            "release": rid,
            "plan": {k: v for k, v in plan.items() if k != "updated_content"},
            "followup_command": (
                f"{WRITE_COMMAND} --release {rid} --execute --auto-approve "
                "--executor auth-hotfix-sdk-bump"
            ),
        },
        record_as=ID,
        summary=f"Update `PhoneFactor/gradle.properties` on `{plan['working_branch']}` ({diffs})",
        note=(
            f"Pushes a single atomic commit to `{plan['working_branch']}` updating only the patched SDK "
            f"properties ({diffs}); unpatched libraries remain at their existing versions."
        ),
        outbound=True,
    )


KNOWLEDGE = {
    "summary": "Update `PhoneFactor/gradle.properties` on `working-release/YYYY/MM/DD` to pin the newly published hotfix SDK version(s).",
    "what": (
        "Included automatically when a hotfix targets BOTH **SDK** and **Authenticator**. Reads "
        "`PhoneFactor/gradle.properties` on `working-release/YYYY/MM/DD`, updates ONLY the patched "
        "`broker_adAccountsVersion`, `broker_commonVersion`, and/or `broker_msalVersion` entries, and pushes "
        "one atomic commit via the ADO Git Pushes API (with compare-and-swap `oldObjectId` protection).\n"
    ),
    "who": "Automated by Release Console (`auto_write` via `update-auth-sdk-versions`).\n",
    "where": [
        "Authenticator repository: https://msazure.visualstudio.com/One/_git/AD-MFA-phonefactor-phoneApp-android?path=/PhoneFactor/gradle.properties",
    ],
}
