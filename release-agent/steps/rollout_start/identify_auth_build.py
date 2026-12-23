"""Identify and link the 3 final Authenticator release artifacts (Phase 5, rollout_start):

  1. Merged Authenticator Freeze PR (`working-release/YYYY/MM/DD` -> `release/YYYY/MM/DD`),
  2. Official `AndroidBuild-1ES` (pipeline 355246) CI build for that exact merge commit,
  3. Auto-triggered `AndroidBuildRelease` (pipeline 397224) run linked via `resourcePipelineRunID`.

Stays `InProgress` (auto-polling) until all 3 linked artifacts exist and match end-to-end.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from orchestrator.authority import PipelineScope, PipelineSlot
from orchestrator.evidence import PipelineEvidence
from orchestrator.outcomes import Blocked, Done, InProgress
from orchestrator.step_context import MISSING, StepContext, thaw
from tools.pipelines import AUTH_RELEASE_APP_DEF, auth_build_url, auth_signoff_def

ID = "identify_auth_build"
KIND = "auto_step"
NAME = "Identify final Authenticator build & release run"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True
PIPELINE = "auth_release_app"
EVIDENCE = (PipelineScope(PipelineSlot.FINAL_AUTH),)
POLL_IN_MIN = 15


@dataclass(frozen=True)
class BuildParameters:
    build_id: str | None = None
    release_run_id: str | None = None


PARAMETERS = {"build": BuildParameters}


def _branch(context: StepContext):
    return (getattr(context.release, "versions", None) or {}).get("authenticator")


def _recorded_freeze_pr(context: StepContext) -> tuple[str | None, str | None]:
    """Read the Authenticator Freeze PR receipt (`working-release/* -> release/*`) from `finalize.integ_prs`."""
    try:
        integ = context.evidence.step("finalize", "integ_prs")
        data = thaw(integ.data) if integ and integ.data else {}
    except Exception:  # noqa: BLE001
        return None, None
    ops = (data.get("last_write_progress") or {}).get("operations")
    items = list(ops.values()) if isinstance(ops, Mapping) else (list(ops) if isinstance(ops, list) else [])
    for op in items:
        if not isinstance(op, Mapping):
            continue
        desc = op.get("descriptor") if isinstance(op.get("descriptor"), Mapping) else op
        if desc.get("kind") not in ("integration.create", "integration.reuse"):
            continue
        target = desc.get("target") or {}
        if str(target.get("key") or target.get("repo") or "").lower() != "authenticator":
            continue
        if not str(target.get("head") or "").startswith("working-release/"):
            continue
        receipt = op.get("receipt") or {}
        pr_id = receipt.get("id")
        pr_url = str(receipt.get("url") or op.get("candidate") or "").strip() or None
        if pr_id:
            return str(pr_id), pr_url
    return None, None


def _resolve_freeze_pr(context: StepContext, branch: str | None, *, build_only_injected: bool):
    injected = context.input("freeze_pr", MISSING)
    if injected is not MISSING:
        return True, injected, ""
    if build_only_injected:
        return True, None, ""
    finder = getattr(context.services.pipelines, "find_auth_freeze_pr", None)
    if not callable(finder) or not branch:
        return True, None, ""
    rec_pr_id, _ = _recorded_freeze_pr(context)
    try:
        return finder(branch, pr_id=rec_pr_id)
    except TypeError:
        return finder(branch)


def _resolve_build_info(context: StepContext, branch: str | None, *, merge_commit: str | None, merged_at: str | None = None):
    param_bid = getattr(context.parameters, "build_id", None)
    injected = context.input("build", MISSING)
    if param_bid is None and injected is not MISSING:
        return True, injected, ""
    if not branch and param_bid is None:
        return False, None, "no Authenticator release branch on state.versions"
    finder = context.services.pipelines.find_final_auth_build
    if param_bid is not None:
        return finder(branch or "", build_id=param_bid)
    if merge_commit:
        try:
            return finder(branch, commit=merge_commit, merged_at=merged_at)
        except TypeError:
            try:
                return finder(branch, commit=merge_commit)
            except TypeError:
                return finder(branch)
    return finder(branch)


def _resolve_release_run(context: StepContext, branch: str | None, auth_build_id, *, build_only_injected: bool):
    param_rel_id = getattr(context.parameters, "release_run_id", None)
    injected = context.input("release_run", MISSING)
    if param_rel_id is None and injected is not MISSING:
        return True, injected, ""
    if build_only_injected:
        return True, None, ""
    if not branch and param_rel_id is None:
        return True, None, ""
    finder = context.services.pipelines.find_auth_signoff_run
    kwargs = {"final_auth_build_id": auth_build_id}
    if param_rel_id is not None:
        kwargs["build_id"] = param_rel_id
    else:
        kwargs["require_resource_match"] = True
    try:
        return finder(branch or "", **kwargs)
    except TypeError:
        kwargs.pop("require_resource_match", None)
        return finder(branch or "", **kwargs)


def build(context: StepContext):
    branch = _branch(context)
    param_bid = getattr(context.parameters, "build_id", None)
    param_rel_id = getattr(context.parameters, "release_run_id", None)
    build_only_injected = (
        param_bid is None
        and param_rel_id is None
        and context.input("build", MISSING) is not MISSING
        and context.input("freeze_pr", MISSING) is MISSING
        and context.input("release_run", MISSING) is MISSING
    )

    links: list[dict[str, str]] = []

    # Artifact 1: Merged Authenticator Freeze PR (`working-release/* -> release/*`),
    # or direct release-branch cut commit (when released from mainline `working`).
    # Skip when the release owner explicitly pinned `build_id` via step rerun parameters.
    pr_info = None
    merge_commit = None
    merged_at = None
    direct_release_commit = None
    try:
        cut_ri = context.evidence.step("finalize", "cut_ri_branch")
        cut_ri_data = thaw(cut_ri.data) if cut_ri and cut_ri.data else {}
    except Exception:  # noqa: BLE001
        cut_ri_data = {}
    if isinstance(cut_ri_data, Mapping) and cut_ri_data.get("direct_release_branch"):
        direct_release_commit = str(cut_ri_data.get("release_commit") or "").strip() or None

    if param_bid is None and direct_release_commit:
        merge_commit = direct_release_commit
    elif param_bid is None:
        ok_pr, pr_info, pr_detail = _resolve_freeze_pr(context, branch, build_only_injected=build_only_injected)
        if not ok_pr:
            return Blocked(
                f"identify_auth_build: could not inspect Authenticator Freeze PR ({pr_detail}). "
                "Check Azure DevOps connectivity and retry."
            )
        if isinstance(pr_info, Mapping):
            pr_id = pr_info.get("pr_id")
            pr_url = str(pr_info.get("url") or "").strip()
            pr_status = str(pr_info.get("status") or "").lower()
            if pr_url:
                links.append({"name": f"Authenticator Freeze PR #{pr_id}" if pr_id else "Authenticator Freeze PR", "url": pr_url})
            if pr_status and pr_status != "merged":
                return InProgress(
                    f"identify_auth_build: [1/3] waiting for Authenticator Freeze PR #{pr_id} "
                    f"(status: {pr_status}) to merge into {branch or 'the release branch'} before "
                    f"AndroidBuild-1ES ({AUTH_RELEASE_APP_DEF}) runs.",
                    poll_in_min=POLL_IN_MIN,
                    links=links,
                )
            merge_commit = str(pr_info.get("merge_commit") or "").strip() or None
            merged_at = str(pr_info.get("closed_at") or "").strip() or None

    # Artifact 2: Official `AndroidBuild-1ES` (def 355246) CI run for the merged Freeze commit
    ok_b, info, detail = _resolve_build_info(context, branch, merge_commit=merge_commit, merged_at=merged_at)
    if not ok_b:
        return Blocked(
            "identify_auth_build: could not inspect final Authenticator build "
            f"for {branch or 'the release branch'} in pipeline {AUTH_RELEASE_APP_DEF} ({detail}). "
            "Investigate the release branch/build; the release digest will notify the owner "
            "by email and Release Console.",
            links=links,
        )
    if isinstance(info, Mapping) and info.get("commit_mismatch"):
        nbid = info.get("build_id")
        nsha = str(info.get("commit") or "")[:10]
        esha = str(info.get("expected_commit") or merge_commit or "")[:10]
        nver = info.get("version") or info.get("build_number") or ""
        if nbid:
            links.append({
                "name": f"Newer AndroidBuild-1ES #{nbid}" + (f" ({nver})" if nver else ""),
                "url": auth_build_url(nbid),
            })
        return Blocked(
            f"identify_auth_build: AndroidBuild-1ES ({AUTH_RELEASE_APP_DEF}) build #{nbid} "
            f"ran on {branch or 'the release branch'} after the Freeze PR merged, but its commit "
            f"({nsha or 'unknown'}) differs from the Freeze PR merge commit ({esha or 'unknown'}) — "
            "likely due to `batch: True` or an extra post-freeze commit on the release branch. "
            f"Verify the extra commit(s) are intended; if so, rerun this step with `build_id={nbid}`.",
            links=links,
        )
    if not info:
        if direct_release_commit:
            return InProgress(
                f"identify_auth_build: [1/3] Release branch `{branch}` cut directly at {direct_release_commit[:10]}; "
                f"[2/3] waiting for AndroidBuild-1ES ({AUTH_RELEASE_APP_DEF}) CI build to start on "
                f"{branch or 'the release branch'}.",
                poll_in_min=POLL_IN_MIN,
                links=links,
            )
        if isinstance(pr_info, Mapping):
            sha_note = f" (commit {merge_commit[:10]})" if merge_commit else ""
            return InProgress(
                f"identify_auth_build: [1/3] Freeze PR #{pr_info.get('pr_id')} merged{sha_note}; "
                f"[2/3] waiting for AndroidBuild-1ES ({AUTH_RELEASE_APP_DEF}) CI build to start on "
                f"{branch or 'the release branch'}.",
                poll_in_min=POLL_IN_MIN,
                links=links,
            )
        return Blocked(
            "identify_auth_build: no final Authenticator build found for "
            f"{branch or 'the release branch'} in pipeline {AUTH_RELEASE_APP_DEF} ({detail}). "
            "Investigate the release branch/build; the release digest will notify the owner "
            "by email and Release Console.",
            links=links,
        )

    bid = info.get("build_id")
    ver = info.get("version")
    bnum = info.get("build_number")
    if bid:
        b_label = f"AndroidBuild-1ES #{bid}" + (f" ({ver})" if ver else (f" ({bnum})" if bnum else ""))
        links.append({"name": b_label, "url": auth_build_url(bid)})

    signoff_def = auth_signoff_def()
    if str(info.get("status") or "").lower() != "completed":
        return InProgress(
            f"identify_auth_build: [2/3] AndroidBuild-1ES ({AUTH_RELEASE_APP_DEF}) build #{bid} is "
            f"{info.get('status') or 'not completed'}; waiting for it to finish and trigger "
            f"AndroidBuildRelease ({signoff_def}).",
            poll_in_min=POLL_IN_MIN,
            links=links,
        )
    if str(info.get("result") or "").lower() not in ("succeeded", "partiallysucceeded"):
        return Blocked(
            f"identify_auth_build: AndroidBuild-1ES ({AUTH_RELEASE_APP_DEF}) build #{bid} completed "
            f"with result={info.get('result') or 'unknown'}; investigate before rollout.",
            links=links,
        )
    if not bid or not ver or not info.get("commit"):
        return Blocked(
            "identify_auth_build: final Authenticator build evidence is incomplete "
            "(need build_id, numeric app version tag, and commit).",
            links=links,
        )

    # Artifact 3: Auto-triggered `AndroidBuildRelease` (def 397224, or test-profile sandbox) linked to Artifact 2
    ok_rel, rel_info, rel_detail = _resolve_release_run(
        context, branch, bid, build_only_injected=build_only_injected
    )
    if not ok_rel:
        return Blocked(
            f"identify_auth_build: could not inspect AndroidBuildRelease ({signoff_def}) "
            f"linked to build #{bid} ({rel_detail}).",
            links=links,
        )
    if not build_only_injected and not rel_info:
        return InProgress(
            f"identify_auth_build: [2/3] AndroidBuild-1ES ({AUTH_RELEASE_APP_DEF}) build #{bid} "
            f"({ver}) succeeded; [3/3] waiting for auto-triggered AndroidBuildRelease "
            f"({signoff_def}) run linked to build #{bid}.",
            poll_in_min=POLL_IN_MIN,
            links=links,
        )

    rel_id = None
    rel_url = None
    if isinstance(rel_info, Mapping):
        rel_id = rel_info.get("build_id")
        rel_url = str(rel_info.get("url") or (auth_build_url(rel_id) if rel_id else "")).strip() or None
        if rel_id and rel_url:
            links.append({"name": f"AndroidBuildRelease #{rel_id}", "url": rel_url})
        rel_status = str(rel_info.get("status") or "").lower()
        rel_result = str(rel_info.get("result") or "").lower()
        if rel_status == "completed" and rel_result in ("failed", "canceled"):
            return Blocked(
                f"identify_auth_build: linked AndroidBuildRelease ({signoff_def}) run #{rel_id} "
                f"completed with result={rel_info.get('result')}; investigate before rollout.",
                links=links,
            )

    runs = thaw(context.evidence.pipeline_runs)
    final_auth = dict(runs.get("final_auth") or {})
    final_auth.update(
        authenticator_build_id=str(bid),
        authenticator_version=str(ver),
        authenticator_commit=str(info["commit"]),
        authenticator_build_number=str(bnum or ""),
        authenticator_resolved_at=context.clock.iso(),
    )
    if isinstance(pr_info, Mapping) and pr_info.get("pr_id"):
        final_auth["freeze_pr_id"] = str(pr_info["pr_id"])
        if pr_info.get("url"):
            final_auth["freeze_pr_url"] = str(pr_info["url"])
    if rel_id:
        final_auth["release_pipeline_run_id"] = str(rel_id)
        if rel_url:
            final_auth["release_pipeline_run_url"] = rel_url
    runs["final_auth"] = final_auth

    parts = [f"AndroidBuild-1ES #{bid} ({ver})"]
    if isinstance(pr_info, Mapping) and pr_info.get("pr_id"):
        parts.insert(0, f"Freeze PR #{pr_info['pr_id']}")
    if rel_id:
        parts.append(f"AndroidBuildRelease #{rel_id}")
    return Done(
        f"Linked all release artifacts on {branch}: {' → '.join(parts)}.",
        links=links,
        updates=(PipelineEvidence(runs),),
    )


def evict_evidence(state) -> None:
    pr = getattr(state, "pipeline_runs", None)
    if isinstance(pr, dict):
        pr.pop("final_auth", None)


def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    from orchestrator.remediation import RemediationSpec

    if connector_error:
        return None
    low = (reason or "").lower()
    if "completed with result=" in low:
        return RemediationSpec(
            category="pipeline_stage_failed",
            system="Authenticator Release Build / Pipeline (355246 / 397224)",
            headline="The official Authenticator release build or linked AndroidBuildRelease run failed.",
            steps=(
                "Open the linked Azure DevOps build to inspect the failure.",
                "Fix or retry the failed build in `msazure/One`, then click **Retry Step**.",
            ),
            recommended_actions=("open_link", "retry_step", "diagnose_ai"),
        )
    return RemediationSpec(
        category="domain_blocker",
        system="Authenticator Release Artifact Chain (Freeze PR → 355246 → 397224)",
        headline="Could not resolve all 3 linked Authenticator release artifacts.",
        steps=(
            "Confirm the Authenticator Freeze PR merged into `release/YYYY/MM/DD`, `AndroidBuild-1ES` (355246) ran for that commit, and `AndroidBuildRelease` (397224) is linked via `resourcePipelineRunID`.",
            "Click **Retry Step** once available (or run **Diagnose with AI**).",
        ),
        recommended_actions=("open_link", "retry_step", "diagnose_ai"),
    )


KNOWLEDGE = {
    "summary": "Link and verify all 3 Authenticator release artifacts: Freeze PR → AndroidBuild-1ES (355246) → AndroidBuildRelease (397224).",
    "what": (
        "Tracks the exact 3-artifact Play Store release chain on `state.versions.authenticator` "
        "(`release/YYYY/MM/DD`) and stays waiting (`in_flight`) until all 3 linked artifacts exist:\n"
        "1. **Authenticator Freeze PR** (`working-release/YYYY/MM/DD` → `release/YYYY/MM/DD`) merged (captures exact merge commit).\n"
        "2. **Official `AndroidBuild-1ES` (pipeline 355246)** CI build for that merge commit (ignores PR-validation builds; captures build ID and numeric app version tag `6.YYYY.xxxx`).\n"
        "3. **Auto-triggered `AndroidBuildRelease` (pipeline 397224)** run linked via `resourcePipelineRunID=<355246 build ID>` (ignoring any stale `individualCI` run).\n"
    ),
    "who": "Automated by Release Console (Auto-Drain) — polls automatically every 15m until all 3 linked artifacts are ready.",
    "where": [
        "Build pipeline: msazure/One AndroidBuild-1ES (def 355246)",
        "Release pipeline: msazure/One AndroidBuildRelease (def 397224)",
        "Branch: state.versions.authenticator ('release/YYYY/MM/DD')",
    ],
    "how": (
        "No action needed while the Freeze PR is merging or `AndroidBuild-1ES` (355246) / "
        "`AndroidBuildRelease` (397224) are still running — Auto-Drain polls until all 3 artifacts "
        "are linked, then unlocks `tag_authenticator`, `wiki_payload`, and `signoff_start` pinned "
        "to the exact verified `397224` run. If a build fails, fix/retry it in `msazure/One` and "
        "click **Retry Step**.\n"
    ),
}
