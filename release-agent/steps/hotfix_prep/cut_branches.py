# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `hotfix_prep.cut_branches` — cut `release/YYYY/MM/DD` & `working-release/YYYY/MM/DD` via ADO Git Refs API."""
from __future__ import annotations

import re

from orchestrator.authority import OwnStepData, VersionEvidence, WriteOperation
from orchestrator.evidence import ReleaseVersions, StepData
from orchestrator.outcomes import Blocked, Done
from orchestrator.step_context import MISSING, StepContext, thaw
from tools import pipelines as P
from tools.coordinates import coords

ID = "cut_branches"
KIND = "auto_step"
NAME = "Cut release & working-release branches (ADO Git API)"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "transactional"
EFFECT_RECOVERY = "frozen"
EVIDENCE = (OwnStepData(), VersionEvidence(keys=("authenticator",)))
WRITES = (WriteOperation.CREATE_AUTH_BRANCH_REFS,)

_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_REPO = coords.repo("authenticator")


def _branch_token(branch_date: str | None) -> str | None:
    s = str(branch_date or "").strip()
    m = _DATE_RE.fullmatch(s)
    if not m:
        return None
    return f"{m.group(1)}/{m.group(2)}/{m.group(3)}"


def prepare_effect(context: StepContext):
    phase_id, _, step_id = (context.step_key or f"hotfix_prep.{ID}").partition(".")
    execution = context.evidence.step(phase_id, step_id).execution or {}
    if isinstance(execution.get("effect_input"), dict):
        return dict(execution["effect_input"])

    fail = context.input("fail", MISSING)
    if fail is not MISSING:
        return Blocked(f"cut_branches: {fail}")

    hf = getattr(context.release, "hotfix", None) or {}
    source_branch = str(hf.get("source_branch") or "").strip()
    if source_branch.startswith("refs/heads/"):
        source_branch = source_branch[len("refs/heads/"):]
    if not source_branch:
        return Blocked(
            "cut_branches: missing `hotfix.source_branch` on release state — "
            "re-initialize the hotfix with `--source-branch <release/YYYY/MM/DD>`."
        )

    branch_date = str(hf.get("branch_date") or getattr(context.release, "ccd", None) or "").strip()
    token = _branch_token(branch_date)
    if not token:
        return Blocked(
            f"cut_branches: invalid hotfix branch_date {branch_date!r} (expected YYYY-MM-DD)."
        )

    release_branch = f"release/{token}"
    working_branch = f"working-release/{token}"
    if source_branch in (release_branch, working_branch):
        return Blocked(
            f"cut_branches: source_branch '{source_branch}' matches the target hotfix branch — "
            "pick an earlier release branch or a different branch date."
        )

    defer_release_branch = source_branch == "working"
    dry_run = str(context.input("dry_run", "")).lower() in ("1", "true", "yes")
    return {
        "release": context.release.release_id,
        "source_branch": source_branch,
        "branch_date": branch_date,
        "release_branch": release_branch,
        "working_branch": working_branch,
        "defer_release_branch": defer_release_branch,
        "dry_run": dry_run,
    }


def _inspect_refs(context: StepContext, branches: list[str]) -> tuple[bool, dict[str, str | None], str]:
    inj_commit = context.input("source_commit", MISSING)
    inj_existing = context.input("existing_branches", MISSING)
    if inj_commit is not MISSING or inj_existing is not MISSING:
        existing = dict(inj_existing) if isinstance(inj_existing, dict) else {}
        out: dict[str, str | None] = {}
        for idx, b in enumerate(branches):
            if b in existing:
                out[b] = existing[b]
            elif idx == 0 and inj_commit is not MISSING:
                out[b] = str(inj_commit) if inj_commit else None
            else:
                out[b] = None
        return (True, out, "")
    fn = context.services.repositories.inspect_auth_branch_refs or P.inspect_auth_branch_refs
    return fn(branches)


def _apply_branch_cut(context: StepContext):
    execution = context.effect.execution
    op_key = str(execution.get("operation_key") or "")
    target = thaw(execution.get("effect_input")) or {}
    source_branch = str(target["source_branch"])
    release_branch = str(target["release_branch"])
    working_branch = str(target["working_branch"])
    defer_release_branch = bool(target.get("defer_release_branch") or source_branch == "working")
    dry_run = bool(target.get("dry_run"))

    phase_id, _, step_id = (context.step_key or f"hotfix_prep.{ID}").partition(".")
    step_data = thaw(context.evidence.step(phase_id, step_id).data) or {}
    creation = step_data.get("creation") if isinstance(step_data.get("creation"), dict) else {}
    recovering_own = bool(creation and creation.get("operation_key") == op_key)

    ok, refs, detail = _inspect_refs(context, [source_branch, release_branch, working_branch])
    if not ok:
        hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
        return Blocked(f"cut_branches: could not inspect Authenticator branch refs ({detail}){hint}.")

    source_sha = refs.get(source_branch)
    if not source_sha:
        return Blocked(
            f"cut_branches: source branch '{source_branch}' does not exist in {_REPO['name']}."
        )

    existing_rel = refs.get(release_branch)
    existing_wrk = refs.get(working_branch)

    # Strict pre-existing branch collision guard: NEVER silently reuse a branch we did not create.
    if not recovering_own and (existing_rel or existing_wrk):
        conflicts = []
        conflict_links = []
        if existing_rel:
            conflicts.append(f"`{release_branch}` (at {existing_rel[:8]})")
            conflict_links.append({"name": release_branch, "url": P.auth_branch_url(release_branch)})
        if existing_wrk:
            conflicts.append(f"`{working_branch}` (at {existing_wrk[:8]})")
            conflict_links.append({"name": working_branch, "url": P.auth_branch_url(working_branch)})
        return Blocked(
            f"cut_branches: target hotfix branch(es) already exist in {_REPO['name']}: "
            f"{', '.join(conflicts)}. Refusing to overwrite or silently reuse pre-existing branches — "
            "verify whether another release/hotfix already owns this date or pick a different branch date.",
            links=conflict_links,
        )

    links = (
        [
            {"name": working_branch, "url": P.auth_branch_url(working_branch)},
            {"name": f"Source ({source_branch})", "url": P.auth_branch_url(source_branch, commit=source_sha)},
        ]
        if defer_release_branch
        else [
            {"name": release_branch, "url": P.auth_branch_url(release_branch)},
            {"name": working_branch, "url": P.auth_branch_url(working_branch)},
            {"name": f"Source ({source_branch})", "url": P.auth_branch_url(source_branch, commit=source_sha)},
        ]
    )

    if dry_run:
        new_data = {
            **step_data,
            "source_branch": source_branch,
            "source_commit": source_sha,
            "release_branch": release_branch,
            "working_branch": working_branch,
            "defer_release_branch": defer_release_branch,
            "dry_run": True,
        }
        note = (
            f"[dry-run] Would cut `{working_branch}` from `{source_branch}` ({source_sha[:8]}); "
            f"`{release_branch}` will be cut after RC validation passes."
            if defer_release_branch
            else f"[dry-run] Would cut `{release_branch}` and `{working_branch}` from `{source_branch}` "
            f"({source_sha[:8]})."
        )
        return Done(
            note,
            links=links,
            updates=(
                ReleaseVersions({"authenticator": release_branch}),
                StepData(new_data),
            ),
        )

    # Check if we are recovering our own mid-flight creation checkpoint.
    expected_sha = str(creation.get("source_commit") or source_sha).lower() if recovering_own else source_sha.lower()
    branch_pairs = ((working_branch, existing_wrk),) if defer_release_branch else (
        (release_branch, existing_rel),
        (working_branch, existing_wrk),
    )
    to_create: list[str] = []
    for br, cur_sha in branch_pairs:
        if cur_sha:
            if cur_sha.lower() != expected_sha:
                return Blocked(
                    f"cut_branches: during recovery, `{br}` points to {cur_sha[:8]} instead of "
                    f"expected source commit {expected_sha[:8]}. Resolve manually before proceeding.",
                    links=links,
                )
        else:
            to_create.append(br)

    if to_create:
        from orchestrator import environment as env_mod
        if not env_mod.allow_prod_writes_in_test():
            prof_name = env_mod.active_profile_name()
            return Blocked(
                f"cut_branches: active_profile is '{prof_name}' — refusing to create production "
                f"hotfix branches `{', '.join(to_create)}` in {_REPO['name']}. Switch to `prod` "
                "profile, set step `dry_run: true`, or set `allow_prod_writes_in_test: true` in "
                "`environment.local.yaml`.",
                links=links,
            )

        context.effect.commit.commit(StepData({
            **step_data,
            "creation": {
                "operation_key": op_key,
                "status": "creating",
                "source_branch": source_branch,
                "source_commit": expected_sha,
                "branches": list(to_create),
            },
            "source_branch": source_branch,
            "source_commit": expected_sha,
            "release_branch": release_branch,
            "working_branch": working_branch,
        }))

        ok_create, _res, create_detail = context.effect.services.create_auth_branch_refs(
            to_create, expected_sha
        )
        if not ok_create:
            return Blocked(
                f"cut_branches: failed to create branch ref(s) `{', '.join(to_create)}` at "
                f"{expected_sha[:8]} ({create_detail}).",
                links=links,
            )

    created_branches = [working_branch] if defer_release_branch else [release_branch, working_branch]
    final_data = {
        **step_data,
        "creation": {
            "operation_key": op_key,
            "status": "created",
            "source_branch": source_branch,
            "source_commit": expected_sha,
            "branches": created_branches,
        },
        "source_branch": source_branch,
        "source_commit": expected_sha,
        "release_branch": release_branch,
        "working_branch": working_branch,
        "defer_release_branch": defer_release_branch,
    }
    done_note = (
        f"Cut `{working_branch}` from `{source_branch}` ({expected_sha[:8]}); "
        f"`{release_branch}` will be cut at freeze after RC validation passes."
        if defer_release_branch
        else f"Cut `{release_branch}` and `{working_branch}` from `{source_branch}` ({expected_sha[:8]})."
    )
    return Done(
        done_note,
        links=links,
        updates=(
            ReleaseVersions({"authenticator": release_branch}),
            StepData(final_data),
        ),
    )


def execute(context: StepContext):
    return _apply_branch_cut(context)


def reconcile(context: StepContext):
    return _apply_branch_cut(context)


def build(context: StepContext):
    if context.effect is None:
        raise ValueError("Cutting hotfix branches requires an authorized effect context")
    return execute(context)


def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    from orchestrator.remediation import RemediationSpec

    if connector_error:
        return None
    low = str(reason or "").lower()
    if "already exist" in low:
        return RemediationSpec(
            category="domain_blocker",
            system="Authenticator Git Repository (msazure/One)",
            headline="Target hotfix branch(es) already exist — refusing to overwrite.",
            steps=(
                "Open the linked branch(es) in Azure DevOps to confirm whether another release or hotfix already uses that date.",
                "If another release owns that date, initialize a new hotfix with a distinct date; do not overwrite existing release branches.",
            ),
            recommended_actions=("open_link",),
        )
    return RemediationSpec(
        category="domain_blocker",
        system="Authenticator Git Repository (msazure/One)",
        headline="Could not cut hotfix branches via ADO Git Refs API.",
        steps=(
            "Verify `az login` has write access to `msazure/One` `AD-MFA-phonefactor-phoneApp-android` and that `source_branch` exists.",
            "In `test` profile, set `dry_run: true` or switch to `prod` profile before creating live branches.",
        ),
        recommended_actions=("retry_step",),
    )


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
        "Authenticator repository: https://msazure.visualstudio.com/One/_git/AD-MFA-phonefactor-phoneApp-android",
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
