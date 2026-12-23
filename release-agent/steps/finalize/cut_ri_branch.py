# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `finalize.cut_ri_branch` — cut `release-integration/YYYY/MM/DD` at `working-release/*` tip via ADO Git Refs API."""
from __future__ import annotations

from orchestrator.authority import OwnStepData, WriteOperation
from orchestrator.evidence import StepData
from orchestrator.outcomes import Blocked, Done
from orchestrator.step_context import MISSING, StepContext, thaw
from tools import pipelines as P
from tools.coordinates import coords

ID = "cut_ri_branch"
KIND = "auto_step"
NAME = "Cut release-integration branch (ADO Git API)"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "transactional"
EFFECT_RECOVERY = "frozen"
EVIDENCE = (OwnStepData(),)
WRITES = (WriteOperation.CREATE_AUTH_BRANCH_REFS,)

_REPO = coords.repo("authenticator")


def prepare_effect(context: StepContext):
    phase_id, _, step_id = (context.step_key or f"finalize.{ID}").partition(".")
    execution = context.evidence.step(phase_id, step_id).execution or {}
    if isinstance(execution.get("effect_input"), dict):
        return dict(execution["effect_input"])

    fail = context.input("fail", MISSING)
    if fail is not MISSING:
        return Blocked(f"cut_ri_branch: {fail}")

    release_branch = str((getattr(context.release, "versions", None) or {}).get("authenticator") or "").strip()
    if release_branch.startswith("refs/heads/"):
        release_branch = release_branch[len("refs/heads/"):]
    if not release_branch.startswith("release/"):
        return Blocked(
            f"cut_ri_branch: missing or invalid Authenticator release branch {release_branch!r} in `state.versions.authenticator`."
        )
    token = release_branch[len("release/"):]
    working_branch = f"working-release/{token}"
    ri_branch = f"release-integration/{token}"
    hf = getattr(context.release, "hotfix", None) or {}
    source_branch = str(hf.get("source_branch") or "").strip().removeprefix("refs/heads/")
    try:
        cut_data = thaw(context.evidence.step("hotfix_prep", "cut_branches").data) or {}
    except Exception:  # noqa: BLE001
        cut_data = {}
    direct_release_branch = bool(cut_data.get("defer_release_branch") or source_branch == "working")
    source_commit = str(cut_data.get("source_commit") or "").strip().lower() or None
    dry_run = str(context.input("dry_run", "")).lower() in ("1", "true", "yes")
    return {
        "release": context.release.release_id,
        "release_branch": release_branch,
        "working_branch": working_branch,
        "ri_branch": ri_branch,
        "direct_release_branch": direct_release_branch,
        "source_commit": source_commit,
        "dry_run": dry_run,
    }


def _inspect_refs(context: StepContext, branches: list[str]) -> tuple[bool, dict[str, str | None], str]:
    inj_working = context.input("working_commit", MISSING)
    inj_existing = context.input("existing_branches", MISSING)
    if inj_working is not MISSING or inj_existing is not MISSING:
        existing = dict(inj_existing) if isinstance(inj_existing, dict) else {}
        out: dict[str, str | None] = {}
        for idx, b in enumerate(branches):
            if b in existing:
                out[b] = existing[b]
            elif idx == 0 and inj_working is not MISSING:
                out[b] = str(inj_working) if inj_working else None
            else:
                out[b] = None
        return (True, out, "")
    fn = context.services.repositories.inspect_auth_branch_refs or P.inspect_auth_branch_refs
    return fn(branches)


def _apply_branch_cut(context: StepContext):
    execution = context.effect.execution
    op_key = str(execution.get("operation_key") or "")
    target = thaw(execution.get("effect_input")) or {}
    release_branch = str(target.get("release_branch") or "")
    working_branch = str(target["working_branch"])
    ri_branch = str(target["ri_branch"])
    direct_release_branch = bool(target.get("direct_release_branch"))
    source_commit = str(target.get("source_commit") or "").strip().lower() or None
    dry_run = bool(target.get("dry_run"))

    phase_id, _, step_id = (context.step_key or f"finalize.{ID}").partition(".")
    step_data = thaw(context.evidence.step(phase_id, step_id).data) or {}
    creation = step_data.get("creation") if isinstance(step_data.get("creation"), dict) else {}
    recovering_own = bool(creation and creation.get("operation_key") == op_key)

    refs_to_inspect = [working_branch, release_branch, ri_branch] if direct_release_branch else [working_branch, ri_branch]
    ok, refs, detail = _inspect_refs(context, refs_to_inspect)
    if not ok:
        hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
        return Blocked(f"cut_ri_branch: could not inspect Authenticator branch refs ({detail}){hint}.")

    working_sha = refs.get(working_branch)
    if not working_sha:
        return Blocked(f"cut_ri_branch: working branch '{working_branch}' does not exist in {_REPO['name']}.")

    integration_needed = (
        True
        if not direct_release_branch
        else (not source_commit or working_sha.lower() != source_commit)
    )
    desired_branches = (
        ([release_branch, ri_branch] if integration_needed else [release_branch])
        if direct_release_branch
        else [ri_branch]
    )

    existing_conflicts = []
    conflict_links = []
    for br in desired_branches:
        cur = refs.get(br)
        if not recovering_own and cur:
            existing_conflicts.append(f"`{br}` (at {cur[:8]})")
            conflict_links.append({"name": br, "url": P.auth_branch_url(br)})
    if existing_conflicts:
        return Blocked(
            f"cut_ri_branch: target branch(es) already exist in {_REPO['name']}: "
            f"{', '.join(existing_conflicts)}. Refusing to overwrite or silently reuse pre-existing branches.",
            links=conflict_links,
        )

    links = [{"name": br, "url": P.auth_branch_url(br)} for br in desired_branches] + [
        {"name": working_branch, "url": P.auth_branch_url(working_branch, commit=working_sha)},
    ]

    if dry_run:
        dry_data = {
            **step_data,
            "working_branch": working_branch,
            "working_commit": working_sha,
            "ri_branch": ri_branch if integration_needed else None,
            "dry_run": True,
        }
        if direct_release_branch:
            dry_data.update({
                "direct_release_branch": True,
                "release_branch": release_branch,
                "release_commit": working_sha,
                "integration_needed": integration_needed,
            })
        return Done(
            f"[dry-run] Would cut {', '.join(f'`{b}`' for b in desired_branches)} "
            f"from `{working_branch}` ({working_sha[:8]}).",
            links=links,
            updates=(StepData(dry_data),),
        )

    expected_sha = str(creation.get("working_commit") or working_sha).lower() if recovering_own else working_sha.lower()
    to_create: list[str] = []
    for br in desired_branches:
        cur = refs.get(br)
        if cur:
            if cur.lower() != expected_sha:
                return Blocked(
                    f"cut_ri_branch: during recovery, `{br}` points to {cur[:8]} instead of "
                    f"expected commit {expected_sha[:8]}. Resolve manually before proceeding.",
                    links=links,
                )
        else:
            to_create.append(br)

    if to_create:
        from orchestrator import environment as env_mod
        if not env_mod.allow_prod_writes_in_test():
            prof_name = env_mod.active_profile_name()
            return Blocked(
                f"cut_ri_branch: active_profile is '{prof_name}' — refusing to create production "
                f"branch(es) `{', '.join(to_create)}` in {_REPO['name']}. Switch to `prod` profile, set step "
                "`dry_run: true`, or set `allow_prod_writes_in_test: true` in `environment.local.yaml`.",
                links=links,
            )

        pre_data = {
            **step_data,
            "creation": {
                "operation_key": op_key,
                "status": "creating",
                "working_branch": working_branch,
                "working_commit": expected_sha,
                "branches": list(to_create),
            },
            "working_branch": working_branch,
            "working_commit": expected_sha,
            "ri_branch": ri_branch if integration_needed else None,
        }
        if direct_release_branch:
            pre_data.update({
                "direct_release_branch": True,
                "release_branch": release_branch,
                "release_commit": expected_sha,
                "integration_needed": integration_needed,
            })
        context.effect.commit.commit(StepData(pre_data))

        ok_create, _res, create_detail = context.effect.services.create_auth_branch_refs(
            to_create, expected_sha
        )
        if not ok_create:
            return Blocked(
                f"cut_ri_branch: failed to create `{', '.join(to_create)}` at {expected_sha[:8]} ({create_detail}).",
                links=links,
            )

    final_data = {
        **step_data,
        "creation": {
            "operation_key": op_key,
            "status": "created",
            "working_branch": working_branch,
            "working_commit": expected_sha,
            "branches": list(desired_branches),
        },
        "working_branch": working_branch,
        "working_commit": expected_sha,
        "ri_branch": ri_branch if integration_needed else None,
    }
    if direct_release_branch:
        final_data.update({
            "direct_release_branch": True,
            "release_branch": release_branch,
            "release_commit": expected_sha,
            "integration_needed": integration_needed,
        })
    return Done(
        f"Cut {', '.join(f'`{b}`' for b in desired_branches)} from `{working_branch}` ({expected_sha[:8]}).",
        links=links,
        updates=(StepData(final_data),),
    )


def execute(context: StepContext):
    return _apply_branch_cut(context)


def reconcile(context: StepContext):
    return _apply_branch_cut(context)


def build(context: StepContext):
    if context.effect is None:
        raise ValueError("Cutting release-integration branch requires an authorized effect context")
    return execute(context)


KNOWLEDGE = {
    "summary": "Create `release-integration/YYYY/MM/DD` at `working-release/YYYY/MM/DD` tip via ADO Git Refs API.",
    "what": (
        "Cuts the Authenticator release-integration branch (`release-integration/YYYY/MM/DD`) directly from "
        "the verified `working-release/YYYY/MM/DD` tip commit using ADO Git Refs compare-and-swap "
        "(`oldObjectId = 0000...`), unlocking `finalize.integ_prs` to open both the Freeze PR "
        "(`working-release/* → release/*`) and the Integration PR (`release-integration/* → working`).\n"
    ),
    "who": "Automated by Release Console (`auto_step`, completes in <1s).\n",
    "where": [
        "Authenticator repository: https://msazure.visualstudio.com/One/_git/AD-MFA-phonefactor-phoneApp-android",
    ],
    "how": (
        "If `release-integration/YYYY/MM/DD` already exists outside this run's own recovery checkpoint, "
        "the step blocks and links the existing branch so nothing is silently overwritten.\n"
    ),
    "faqs": [
        {
            "q": "Why cut `release-integration/*` right after `rc_report_gate`?",
            "a": "In monthly releases the SDK Release Orchestrator cuts `release-integration/*`; in an "
                 "Authenticator-only hotfix there is no SDK orchestrator run, so cutting it via ADO Git "
                 "Refs lets `finalize.integ_prs` open both PRs identically.",
        },
    ],
}
