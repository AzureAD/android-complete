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
        branch_links = H.working_branch_links(versions)
        url_by_prefix = {
            lnk["name"].split(" ", 1)[0].lower(): lnk["url"]
            for lnk in branch_links
        }
        branch_list = ", ".join(
            f"{k}: `working/release/{versions[k]}`"
            + (f" ({url_by_prefix[k]})" if k in url_by_prefix else "")
            for k in P.SDK_COMPONENT_ORDER
            if k in versions
        )
    else:
        branch_list = "`working/release/<hotfix-version>` for each patched SDK repo"
    common_note = (
        " Patch **Common first** if MSAL/Broker changes depend on it."
        if "common" in versions
        else ""
    )
    return NeedsHuman(
        f"1. Open & merge your hotfix PR(s) into {branch_list} (do **NOT** push directly to `release/*`, and do **NOT** edit version numbers — Stage 4 handles RC tags & changelogs automatically).{common_note} "
        "2. Confirm every hotfix commit is pushed and CI checks pass on `working/release/*`. "
        "3. Click **Mark Done** to unlock Stage 4 (`TriggerRCTesting`) approval on `#3033`."
    )


KNOWLEDGE = {
    "summary": "Merge your SDK hotfix PR(s) into `working/release/{version}` before approving Stage 4 (`TriggerRCTesting`) on `#3033`.",
    "what": (
        "Pipeline `#3033` Stages 1–3 (`BranchSetup`) created `release/{ver}` and `working/release/{ver}` "
        "for every patched SDK component and paused before Stage 4 (`TriggerRCTesting`). Your hotfix code "
        "must land on `working/release/{ver}` before Stage 4 runs RC builds and MRWP validation (`HF1-ECS` & `HF1-Local`).\n"
    ),
    "who": "Release Owner / Hotfix Engineer — merge the hotfix PR(s) into `working/release/{ver}`, then click **Mark Done**.\n",
    "where": [
        "Common repo: https://github.com/AzureAD/microsoft-authentication-library-common-for-android",
        "MSAL repo: https://github.com/AzureAD/microsoft-authentication-library-for-android",
        "Broker repo (MSFT GHE): https://msft.ghe.com/security/ad-accounts-for-android",
        f"Hot-fix User Guide: {P.SDK_HOTFIX_GUIDE_URL}",
    ],
    "how": (
        "1. **Check out or target `working/release/{ver}`** in each patched repo (linked on `sdk_hotfix_prep.branch_setup`).\n"
        "2. **Land your fix via PR** (cherry-pick or commit) into `working/release/{ver}` — add a changelog PR label (`patch` / `minor` / `no-changelog`) so Stage 4's changelog generator captures the entry automatically.\n"
        "3. **If Common is patched:** merge the Common fix first so any dependent MSAL/Broker fixes can compile against it.\n"
        "4. **Do NOT push directly to `release/{ver}`** and **do NOT manually edit version files or `-RC` suffixes** — Stage 4 handles RC tagging, and Freeze PRs (`working/release/{ver} → release/{ver}`) are opened after Stage 9.\n"
        "5. Once all hotfix PRs are merged into `working/release/{ver}`, click **Mark Done** here to unlock `sdk_hotfix_rc.approve_rc_testing` (Gate 1).\n"
    ),
    "faqs": [
        {
            "q": "What if I discover another bug during MRWP RC testing later?",
            "a": "Merge the additional fix into `working/release/{ver}` and re-run Stage 4 (`TriggerRCTesting`) on `#3033` — it automatically increments to `HF2`.",
        },
        {
            "q": "Do I need to merge my fix into `dev` right now?",
            "a": "No — Stage 9 (`CreateBranchesForAutomatedPRs`) creates `release-integration/{ver}` and `sdk_hotfix_publish.release_prs` opens the Integration PR (`release-integration/{ver} → dev`) automatically after publishing.",
        },
    ],
}
