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
    dry_run = str(context.input("dry_run", "")).lower() in ("1", "true", "yes")
    return {
        "release": context.release.release_id,
        "release_branch": release_branch,
        "working_branch": working_branch,
        "ri_branch": ri_branch,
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
    working_branch = str(target["working_branch"])
    ri_branch = str(target["ri_branch"])
    dry_run = bool(target.get("dry_run"))

    phase_id, _, step_id = (context.step_key or f"finalize.{ID}").partition(".")
    step_data = thaw(context.evidence.step(phase_id, step_id).data) or {}
    creation = step_data.get("creation") if isinstance(step_data.get("creation"), dict) else {}
    recovering_own = bool(creation and creation.get("operation_key") == op_key)

    ok, refs, detail = _inspect_refs(context, [working_branch, ri_branch])
    if not ok:
        hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
        return Blocked(f"cut_ri_branch: could not inspect Authenticator branch refs ({detail}){hint}.")

    working_sha = refs.get(working_branch)
    if not working_sha:
        return Blocked(f"cut_ri_branch: working branch '{working_branch}' does not exist in {_REPO['name']}.")

    existing_ri = refs.get(ri_branch)
    if not recovering_own and existing_ri:
        return Blocked(
            f"cut_ri_branch: integration branch `{ri_branch}` already exists in {_REPO['name']} "
            f"(at {existing_ri[:8]}). Refusing to overwrite or silently reuse a pre-existing RI branch.",
            links=[{"name": ri_branch, "url": P.auth_branch_url(ri_branch)}],
        )

    links = [
        {"name": ri_branch, "url": P.auth_branch_url(ri_branch)},
        {"name": working_branch, "url": P.auth_branch_url(working_branch, commit=working_sha)},
    ]

    if dry_run:
        return Done(
            f"[dry-run] Would cut `{ri_branch}` from `{working_branch}` ({working_sha[:8]}).",
            links=links,
            updates=(StepData({
                **step_data,
                "working_branch": working_branch,
                "working_commit": working_sha,
                "ri_branch": ri_branch,
                "dry_run": True,
            }),),
        )

    expected_sha = str(creation.get("working_commit") or working_sha).lower() if recovering_own else working_sha.lower()
    if existing_ri:
        if existing_ri.lower() != expected_sha:
            return Blocked(
                f"cut_ri_branch: during recovery, `{ri_branch}` points to {existing_ri[:8]} instead of "
                f"expected commit {expected_sha[:8]}. Resolve manually before proceeding.",
                links=links,
            )
    else:
        from orchestrator import environment as env_mod
        if not env_mod.allow_prod_writes_in_test():
            prof_name = env_mod.active_profile_name()
            return Blocked(
                f"cut_ri_branch: active_profile is '{prof_name}' — refusing to create production "
                f"RI branch `{ri_branch}` in {_REPO['name']}. Switch to `prod` profile, set step "
                "`dry_run: true`, or set `allow_prod_writes_in_test: true` in `environment.local.yaml`.",
                links=links,
            )

        context.effect.commit.commit(StepData({
            **step_data,
            "creation": {
                "operation_key": op_key,
                "status": "creating",
                "working_branch": working_branch,
                "working_commit": expected_sha,
                "branches": [ri_branch],
            },
            "working_branch": working_branch,
            "working_commit": expected_sha,
            "ri_branch": ri_branch,
        }))

        ok_create, _res, create_detail = context.effect.services.create_auth_branch_refs(
            [ri_branch], expected_sha
        )
        if not ok_create:
            return Blocked(
                f"cut_ri_branch: failed to create `{ri_branch}` at {expected_sha[:8]} ({create_detail}).",
                links=links,
            )

    return Done(
        f"Cut `{ri_branch}` from `{working_branch}` ({expected_sha[:8]}).",
        links=links,
        updates=(StepData({
            **step_data,
            "creation": {
                "operation_key": op_key,
                "status": "created",
                "working_branch": working_branch,
                "working_commit": expected_sha,
                "branches": [ri_branch],
            },
            "working_branch": working_branch,
            "working_commit": expected_sha,
            "ri_branch": ri_branch,
        }),),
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
