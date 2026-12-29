# Copyright (c) Microsoft Corporation. All rights reserved.
"""Shared, policy-driven Authenticator branch-cut & RC-trigger helpers.

Used by both `hotfix_prep.{cut_branches,trigger_rc_build}` (hotfix releases from
an existing `release/*` branch) and `build_verify.{cut_branches,trigger_rc_build}`
(Authenticator-only regular releases from mainline `working` with deferred
`release/*` creation).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from orchestrator.evidence import ReleaseVersions, StepData
from orchestrator.outcomes import Blocked, Done, NeedsSkill
from orchestrator.step_context import MISSING, StepContext, thaw
from tools import pipelines as P
from tools.coordinates import coords

_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_REPO = coords.repo("authenticator")


def auth_repo_web_url() -> str:
    org = _REPO["org"].rstrip("/")
    return f"{org}/{_REPO['project']}/_git/{_REPO['name']}"


def auth_pipeline_url(pipeline_key: str) -> str:
    p = coords.pipeline(pipeline_key)
    org = p["org"].rstrip("/")
    return f"{org}/{p['project']}/_build?definitionId={p['def']}"


def branch_token(branch_date: str | None) -> str | None:
    s = str(branch_date or "").strip()
    m = _DATE_RE.fullmatch(s)
    if not m:
        return None
    return f"{m.group(1)}/{m.group(2)}/{m.group(3)}"


def _step_coords(context: StepContext, default_phase: str, step_id: str) -> tuple[str, str]:
    phase_id, _, sid = (context.step_key or f"{default_phase}.{step_id}").partition(".")
    return phase_id or default_phase, sid or step_id


@dataclass(frozen=True)
class BranchCutPolicy:
    """Declarative behavior policy for an Authenticator `cut_branches` step."""
    default_phase: str
    defer_release_branch: bool
    fixed_source_branch: str | None
    branch_kind_label: str
    ccd_remediation: bool = False


@dataclass(frozen=True)
class RcTriggerPolicy:
    """Declarative behavior policy for an Authenticator `trigger_rc_build` step."""
    default_phase: str
    require_ahead_of_release: bool
    cut_step_label: str
    executor: str = "auth-hotfix-rc-automation"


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


def prepare_branch_cut(context: StepContext, policy: BranchCutPolicy):
    phase_id, step_id = _step_coords(context, policy.default_phase, "cut_branches")
    execution = context.evidence.step(phase_id, step_id).execution or {}
    if isinstance(execution.get("effect_input"), dict):
        return dict(execution["effect_input"])

    fail = context.input("fail", MISSING)
    if fail is not MISSING:
        return Blocked(f"cut_branches: {fail}")

    if policy.fixed_source_branch:
        source_branch = policy.fixed_source_branch
        branch_date = str(getattr(context.release, "ccd", None) or "").strip()
        token = branch_token(branch_date)
        if not token:
            return Blocked(
                f"cut_branches: invalid or missing Code Complete Date {branch_date!r} (expected YYYY-MM-DD)."
            )
    else:
        hf = getattr(context.release, "hotfix", None) or {}
        source_branch = str(hf.get("source_branch") or "").strip().removeprefix("refs/heads/")
        if not source_branch:
            return Blocked(
                "cut_branches: missing `hotfix.source_branch` on release state — "
                "re-initialize the hotfix with `--source-branch <release/YYYY/MM/DD>`."
            )
        if source_branch == "working":
            return Blocked(
                "cut_branches: hotfix releases cannot cut from mainline 'working' — "
                "initialize a regular release targeting 'authenticator' instead."
            )
        branch_date = str(hf.get("branch_date") or getattr(context.release, "ccd", None) or "").strip()
        token = branch_token(branch_date)
        if not token:
            return Blocked(
                f"cut_branches: invalid hotfix branch_date {branch_date!r} (expected YYYY-MM-DD)."
            )

    release_branch = f"release/{token}"
    working_branch = f"working-release/{token}"
    if source_branch in (release_branch, working_branch):
        return Blocked(
            f"cut_branches: source_branch '{source_branch}' matches the target {policy.branch_kind_label} "
            "branch — pick an earlier release branch or a different branch date."
        )

    dry_run = str(context.input("dry_run", "")).lower() in ("1", "true", "yes")
    effect_input = {
        "release": context.release.release_id,
        "source_branch": source_branch,
        "branch_date": branch_date,
        "release_branch": release_branch,
        "working_branch": working_branch,
        "dry_run": dry_run,
    }
    if policy.defer_release_branch:
        effect_input["defer_release_branch"] = True
    return effect_input


def apply_branch_cut(context: StepContext, policy: BranchCutPolicy):
    execution = context.effect.execution
    op_key = str(execution.get("operation_key") or "")
    target = thaw(execution.get("effect_input")) or {}
    source_branch = str(target.get("source_branch") or policy.fixed_source_branch or "")
    release_branch = str(target["release_branch"])
    working_branch = str(target["working_branch"])
    defer_release = bool(target.get("defer_release_branch", policy.defer_release_branch))
    dry_run = bool(target.get("dry_run"))

    phase_id, step_id = _step_coords(context, policy.default_phase, "cut_branches")
    step_data = thaw(context.evidence.step(phase_id, step_id).data) or {}
    creation = step_data.get("creation") if isinstance(step_data.get("creation"), dict) else {}
    recovering_own = bool(creation and creation.get("operation_key") == op_key)

    ok, refs, detail = _inspect_refs(context, [source_branch, release_branch, working_branch])
    if not ok:
        hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
        return Blocked(f"cut_branches: could not inspect Authenticator branch refs ({detail}){hint}.")

    source_sha = refs.get(source_branch)
    if not source_sha:
        src_desc = "mainline branch" if policy.fixed_source_branch else "source branch"
        return Blocked(
            f"cut_branches: {src_desc} '{source_branch}' does not exist in {_REPO['name']}."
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
        hint_suffix = (
            "verify whether another release already owns this CCD or change CCD."
            if policy.ccd_remediation
            else "verify whether another release/hotfix already owns this date or pick a different branch date."
        )
        return Blocked(
            f"cut_branches: target {policy.branch_kind_label} branch(es) already exist in {_REPO['name']}: "
            f"{', '.join(conflicts)}. Refusing to overwrite or silently reuse pre-existing branches — "
            f"{hint_suffix}",
            links=conflict_links,
        )

    target_branches = (
        [(working_branch, existing_wrk)]
        if defer_release
        else [(release_branch, existing_rel), (working_branch, existing_wrk)]
    )
    links = [{"name": br, "url": P.auth_branch_url(br)} for br, _ in target_branches] + [
        {"name": f"Source ({source_branch})", "url": P.auth_branch_url(source_branch, commit=source_sha)},
    ]

    if dry_run:
        new_data = {
            **step_data,
            "source_branch": source_branch,
            "source_commit": source_sha,
            "release_branch": release_branch,
            "working_branch": working_branch,
            "dry_run": True,
        }
        if defer_release:
            new_data["defer_release_branch"] = True
            note = (
                f"[dry-run] Would cut `{working_branch}` from `{source_branch}` ({source_sha[:8]}); "
                f"`{release_branch}` will be cut after RC & Bug Bash validation passes."
            )
        else:
            note = (
                f"[dry-run] Would cut `{release_branch}` and `{working_branch}` from `{source_branch}` "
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

    expected_sha = (
        str(creation.get("source_commit") or source_sha).lower()
        if recovering_own
        else source_sha.lower()
    )
    to_create: list[str] = []
    for br, cur_sha in target_branches:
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
                f"{policy.branch_kind_label} branch(es) `{', '.join(to_create)}` in {_REPO['name']}. "
                "Switch to `prod` profile, set step `dry_run: true`, or set "
                "`allow_prod_writes_in_test: true` in `environment.local.yaml`.",
                links=links,
            )

        checkpoint_data = {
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
        }
        if defer_release:
            checkpoint_data["defer_release_branch"] = True
        context.effect.commit.commit(StepData(checkpoint_data))

        ok_create, _res, create_detail = context.effect.services.create_auth_branch_refs(
            to_create, expected_sha
        )
        if not ok_create:
            return Blocked(
                f"cut_branches: failed to create branch ref(s) `{', '.join(to_create)}` at "
                f"{expected_sha[:8]} ({create_detail}).",
                links=links,
            )

    created_names = [br for br, _ in target_branches]
    final_data = {
        **step_data,
        "creation": {
            "operation_key": op_key,
            "status": "created",
            "source_branch": source_branch,
            "source_commit": expected_sha,
            "branches": created_names,
        },
        "source_branch": source_branch,
        "source_commit": expected_sha,
        "release_branch": release_branch,
        "working_branch": working_branch,
    }
    if defer_release:
        final_data["defer_release_branch"] = True
        done_note = (
            f"Cut `{working_branch}` from `{source_branch}` ({expected_sha[:8]}); "
            f"`{release_branch}` will be cut at freeze after RC & Bug Bash validation passes."
        )
    else:
        done_note = f"Cut `{release_branch}` and `{working_branch}` from `{source_branch}` ({expected_sha[:8]})."
    return Done(
        done_note,
        links=links,
        updates=(
            ReleaseVersions({"authenticator": release_branch}),
            StepData(final_data),
        ),
    )


def branch_cut_remediation(reason: str, policy: BranchCutPolicy, *, connector_error: bool = False):
    from orchestrator.remediation import RemediationSpec

    if connector_error:
        return None
    low = str(reason or "").lower()
    if "already exist" in low:
        if policy.ccd_remediation:
            return RemediationSpec(
                category="domain_blocker",
                system=f"Authenticator Git Repository ({_REPO['project']})",
                headline="Target release branch(es) already exist — refusing to overwrite.",
                steps=(
                    "Open the linked branch(es) in Azure DevOps to confirm whether another release already uses this CCD.",
                    "If another release owns that date, update CCD (`Change CCD`) or initialize with a distinct date.",
                ),
                recommended_actions=("open_link", "set_ccd"),
            )
        return RemediationSpec(
            category="domain_blocker",
            system=f"Authenticator Git Repository ({_REPO['project']})",
            headline="Target hotfix branch(es) already exist — refusing to overwrite.",
            steps=(
                "Open the linked branch(es) in Azure DevOps to confirm whether another release or hotfix already uses that date.",
                "If another release owns that date, initialize a new hotfix with a distinct date; do not overwrite existing release branches.",
            ),
            recommended_actions=("open_link",),
        )
    return RemediationSpec(
        category="domain_blocker",
        system=f"Authenticator Git Repository ({_REPO['project']})",
        headline=f"Could not cut {policy.branch_kind_label} branch(es) via ADO Git Refs API.",
        steps=(
            f"Verify `az login` has write access to `{_REPO['project']}` `{_REPO['name']}`.",
            "In `test` profile, set `dry_run: true` or switch to `prod` profile before creating live branches.",
        ),
        recommended_actions=("retry_step",),
    )


def inspect_rc_trigger_plan(
    context: StepContext,
    policy: RcTriggerPolicy,
) -> tuple[bool, dict | None, str, list[dict]]:
    """Inspect `working-release/*` (and `release/*` when required) and resolve `#475778` template params."""
    release_branch = str((getattr(context.release, "versions", None) or {}).get("authenticator") or "").strip()
    if not release_branch:
        return (
            False,
            None,
            "trigger_rc_build: no Authenticator release branch in `state.versions.authenticator` — "
            f"complete `{policy.cut_step_label}` first.",
            [],
        )
    working_branch = release_branch if release_branch.startswith("working-") else f"working-{release_branch}"
    links = [{"name": working_branch, "url": P.auth_branch_url(working_branch)}]
    if policy.require_ahead_of_release:
        links.append({"name": release_branch, "url": P.auth_branch_url(release_branch)})

    inj_rel = context.input("release_commit", MISSING)
    inj_wrk = context.input("working_commit", MISSING)
    injected_refs = inj_rel is not MISSING or inj_wrk is not MISSING
    if injected_refs:
        release_sha = None if inj_rel is MISSING else (str(inj_rel).strip() or None)
        working_sha = None if inj_wrk is MISSING else (str(inj_wrk).strip() or None)
    else:
        fn = context.services.repositories.inspect_auth_branch_refs or P.inspect_auth_branch_refs
        to_inspect = [release_branch, working_branch] if policy.require_ahead_of_release else [working_branch]
        ok, refs, detail = fn(to_inspect)
        if not ok:
            hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
            return (
                False,
                None,
                f"trigger_rc_build: could not inspect Authenticator branch refs ({detail}){hint}.",
                links,
            )
        release_sha = (refs or {}).get(release_branch) if policy.require_ahead_of_release else None
        working_sha = (refs or {}).get(working_branch)

    if policy.require_ahead_of_release and not release_sha:
        return (False, None, f"trigger_rc_build: release branch '{release_branch}' does not exist.", links)
    if not working_sha:
        return (False, None, f"trigger_rc_build: working branch '{working_branch}' does not exist.", links)
    if policy.require_ahead_of_release and working_sha.lower() == str(release_sha).lower():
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
            return (False, None, f"trigger_rc_build: {tp_detail}", links)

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


def build_rc_trigger(context: StepContext, policy: RcTriggerPolicy, *, write_command: str, step_id: str):
    ok, plan, detail, links = inspect_rc_trigger_plan(context, policy)
    if not ok or not plan:
        return Blocked(detail, links=links)

    rid = context.release.release_id
    if policy.require_ahead_of_release and plan.get("release_commit"):
        note = (
            f"`{plan['working_branch']}` ({plan['working_commit'][:8]}) is ahead of "
            f"`{plan['release_branch']}` ({plan['release_commit'][:8]}); ready to queue "
            f"def {P.AUTH_BUILD_DEF} (buildType=ReleaseCandidate, Default pinned GA SDKs)."
        )
    else:
        note = (
            f"Ready to queue def {P.AUTH_BUILD_DEF} on `{plan['working_branch']}` "
            f"({plan['working_commit'][:8]}, buildType=ReleaseCandidate, Default pinned GA SDKs)."
        )
    return NeedsSkill(
        tool=write_command,
        payload={
            "release": rid,
            "plan": plan,
            "followup_command": (
                f"{write_command} --release {rid} --execute --auto-approve "
                f"--executor {policy.executor}"
            ),
        },
        record_as=step_id,
        summary=(
            f"Queue Authenticator RC build (def {P.AUTH_BUILD_DEF}) on `{plan['working_branch']}` "
            f"at {plan['working_commit'][:8]}"
        ),
        note=note,
        outbound=True,
    )


def evict_rc_ui_evidence(state) -> None:
    """Clear previous RC UI evidence when re-triggering a fresh Authenticator RC build."""
    pr = getattr(state, "pipeline_runs", None)
    if isinstance(pr, dict):
        rcs = pr.get("rcs")
        if isinstance(rcs, list) and rcs and isinstance(rcs[-1], dict):
            rcs[-1].pop("ui_evidence", None)


def rc_trigger_remediation(reason: str, policy: RcTriggerPolicy, *, connector_error: bool = False):
    from orchestrator.remediation import RemediationSpec

    if connector_error:
        return None
    low = str(reason or "").lower()
    if policy.require_ahead_of_release and "no new commits ahead" in low:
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
    p = coords.pipeline("auth_build")
    return RemediationSpec(
        category="domain_blocker",
        system=f"Azure Pipelines ({p['project']} #{p['def']})",
        headline="Could not queue Authenticator RC build.",
        steps=(
            f"Verify `az login` has queue permission on `{p['project']}` pipeline `{p['def']}` (`AndroidBuildBroker1ES`).",
            "Retry the step after refreshing authentication.",
        ),
        recommended_actions=("retry_step",),
    )
