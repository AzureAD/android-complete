# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `sdk_hotfix_publish.release_prs_merged` — verify ALL SDK hotfix Freeze + Integration PRs are merged."""
from __future__ import annotations

from collections.abc import Mapping

from orchestrator.authority import OwnStepData
from orchestrator.evidence import StepData
from orchestrator.outcomes import Blocked, Done, InProgress
from orchestrator.step_context import MISSING, StepContext, thaw
from steps.finalize import integ_prs as I
from steps.lib import sdk_hotfix_helpers as H
from tools import pipelines as P, prs as PR

ID = "release_prs_merged"
KIND = "auto_step"
NAME = "Verify all SDK hotfix PRs (Freeze + Integration) are merged"
REQUIRED_TOOLS = ("gh",)
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True
EVIDENCE = (OwnStepData(),)


def _check_pr_state(repo_key: str, head: str, base: str, pr_number: int | None) -> tuple[bool, str, str]:
    cfg = I.CONFIG[repo_key]
    ok, data, detail = PR.gh_pr_merge_state(cfg["gh_repo"], head, base, number=pr_number)
    if not ok or not isinstance(data, Mapping):
        return (False, "error", detail or "could not query PR state")
    state = str(data.get("state") or "").upper()
    return (True, state or "OPEN", "")


def build(context: StepContext):
    versions = H.patched_sdk_versions(context)
    if not versions:
        return Blocked(
            "release_prs_merged: no patched SDK versions found in `state.versions`."
        )

    prs_data = thaw(context.evidence.step("sdk_hotfix_publish", "release_prs").data) or {}
    recorded_prs = prs_data.get("prs") if isinstance(prs_data.get("prs"), list) else []

    inj_prs = context.input("prs", MISSING)
    if inj_prs is not MISSING and isinstance(inj_prs, list):
        recorded_prs = thaw(inj_prs)

    if not recorded_prs:
        return Blocked(
            "release_prs_merged: no SDK hotfix PRs recorded yet — run `sdk_hotfix_publish.release_prs` first."
        )

    inj_states = context.input("pr_states", MISSING)
    injected_map = thaw(inj_states) if (inj_states is not MISSING and isinstance(inj_states, Mapping)) else None

    statuses = []
    links = []
    merged_count = 0
    open_list = []
    closed_unmerged = []
    errors = []

    for entry in recorded_prs:
        if not isinstance(entry, Mapping):
            continue
        repo_key = str(entry.get("repo") or "").strip().lower()
        kind = str(entry.get("kind") or "pr").strip().lower()
        num = entry.get("number")
        url = str(entry.get("url") or "").strip()
        label = f"{repo_key} {kind} #{num}"
        if url:
            links.append({"name": label, "url": url})

        key_id = f"{repo_key}:{kind}"
        head_br = str(entry.get("head") or "")
        base_br = str(entry.get("base") or "")
        if injected_map is not None and (key_id in injected_map or str(num) in injected_map):
            st = str(injected_map.get(key_id) or injected_map.get(str(num)) or "OPEN").upper()
            ok = True
            det = ""
        elif repo_key in I.CONFIG and (str(num or "").isdigit() or (head_br and base_br)):
            ok, st, det = _check_pr_state(repo_key, head_br, base_br, int(num) if str(num or "").isdigit() else None)
        else:
            ok, st, det = False, "error", f"invalid PR entry ({label})"

        statuses.append({
            "repo": repo_key,
            "kind": kind,
            "number": num,
            "url": url,
            "state": st,
        })
        if not ok:
            errors.append(f"{label} ({det})")
        elif st == "MERGED":
            merged_count += 1
        elif st == "CLOSED":
            closed_unmerged.append(label)
        else:
            open_list.append(label)

    step_data = {
        "prs": statuses,
        "merged": merged_count,
        "total": len(statuses),
    }
    updates = (StepData(step_data),)

    if errors:
        return Blocked(
            f"release_prs_merged: could not check PR state for {', '.join(errors)}.",
            links=links,
            updates=updates,
        )
    if closed_unmerged:
        return Blocked(
            f"release_prs_merged: PR(s) closed without merging: {', '.join(closed_unmerged)}. "
            "Re-open or rerun `sdk_hotfix_publish.release_prs` so all Freeze and Integration PRs merge cleanly.",
            links=links,
            updates=updates,
        )
    if open_list:
        return InProgress(
            f"Waiting for all SDK hotfix PRs to merge ({merged_count}/{len(statuses)} merged; "
            f"still open: {', '.join(open_list)}). Both Freeze and Integration PRs must merge before Stage 10 approval.",
            links=links,
            updates=updates,
        )

    return Done(
        f"All {merged_count}/{len(statuses)} SDK hotfix PRs (Freeze + Integration) are merged. "
        "Ready to approve Stage 10 (`PublishGitHubReleaseNotes`).",
        links=links,
        updates=updates,
    )


KNOWLEDGE = {
    "summary": "Verify every SDK hotfix Freeze PR (`working/release/{v} → release/{v}`) and Integration PR (`release-integration/{v} → dev`) is merged.",
    "what": (
        "Polls GitHub / MSFT GHE until ALL Freeze and Integration PRs created by `release_prs` are merged. "
        "Stage 10 (`PublishGitHubReleaseNotes`) enforces `git diff --quiet origin/working/release/{v} origin/release/{v}`, "
        "and merging Integration PRs here ensures hotfix commits are folded back into `dev` with no dangling PRs.\n"
    ),
    "who": "Automated by Release Console (`auto_step`); engineers review & merge PRs on GitHub/GHE.\n",
}
