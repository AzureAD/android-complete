# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `hotfix_prep.commit_changes` — human action to land hotfix commits on `working-release/YYYY/MM/DD`."""
from __future__ import annotations

from orchestrator.outcomes import NeedsHuman
from orchestrator.step_context import StepContext

ID = "commit_changes"
KIND = "human_action"
NAME = "Commit hotfix changes to working-release branch"
REQUIRED_TOOLS = ()


def build(context: StepContext):
    rel_branch = (getattr(context.release, "versions", None) or {}).get("authenticator") or "release/YYYY/MM/DD"
    working_branch = rel_branch if rel_branch.startswith("working-") else f"working-{rel_branch}"
    targets = list(getattr(context.release, "targets", None) or ())
    hf = getattr(context.release, "hotfix", None) or {}
    source_branch = str(hf.get("source_branch") or "").strip().removeprefix("refs/heads/")
    if source_branch == "working":
        return NeedsHuman(
            f"`{working_branch}` was cut from mainline `working`. Land any release-only tweaks onto "
            f"`{working_branch}` if needed, or mark this step done immediately to trigger RC validation "
            f"(`{rel_branch}` will be cut automatically after RC validation passes)."
        )
    if "sdk" in targets:
        return NeedsHuman(
            f"Hotfix SDK versions are already updated in `PhoneFactor/gradle.properties` on `{working_branch}`. "
            f"Land/merge any additional Authenticator code fixes onto `{working_branch}` (do NOT push directly to `{rel_branch}`), "
            "or mark this step done immediately to trigger the RC build."
        )
    return NeedsHuman(
        f"Land and merge your hotfix PR/commits onto `{working_branch}` (do NOT push directly to `{rel_branch}`), "
        "then mark this step done to trigger the RC build."
    )


KNOWLEDGE = {
    "summary": "Cherry-pick or merge the hotfix PR onto `working-release/YYYY/MM/DD` before triggering RC verification.",
    "what": (
        "Land the hotfix commit(s) onto `working-release/YYYY/MM/DD` in `msazure/One` "
        "`AD-MFA-phonefactor-phoneApp-android` so the RC build (`475778`) and post-build Firebase UI tests "
        "(`444678`) validate the patched APK before freezing.\n"
    ),
    "who": "Release Owner / Hotfix Engineer — merge the hotfix PR into `working-release/YYYY/MM/DD`, then click **Mark Done**.\n",
    "where": [
        "Authenticator repository: https://msazure.visualstudio.com/One/_git/AD-MFA-phonefactor-phoneApp-android",
    ],
    "how": (
        "1. Cherry-pick or open a PR targeting `working-release/YYYY/MM/DD` (and ensure the same fix is merged/targeted to `working` so mainline stays in sync).\n"
        "2. Do **NOT** push directly to `release/YYYY/MM/DD` — `finalize.integ_prs` opens the Freeze PR (`working-release/* → release/*`) after RC tests pass, which triggers the official Play Store release build (`355246` → `397224`).\n"
        "3. Once your commit(s) are on `working-release/YYYY/MM/DD`, click **Mark Done** to proceed to `trigger_rc_build`.\n"
    ),
    "faqs": [
        {
            "q": "What happens if I mark this done before pushing any commits?",
            "a": "`trigger_rc_build` compares `working-release/*` tip SHA against `release/*` tip SHA and blocks "
                 "if they are identical, preventing an unpatched RC build from being queued.",
        },
    ],
}
