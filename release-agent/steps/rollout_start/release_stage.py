"""Shared Phase-5 Authenticator release-pipeline stage launcher helpers."""
from __future__ import annotations

import re

from orchestrator.outcomes import Blocked, Done, NeedsSkill
from orchestrator.step_context import StepContext
from orchestrator.step_context import MISSING
from tools import pipelines as P

def final_auth_build_id(context: StepContext):
    final = (context.evidence.pipeline_runs or {}).get("final_auth") or {}
    return final.get("authenticator_build_id")


def final_auth_release_run_id(context: StepContext):
    final = (context.evidence.pipeline_runs or {}).get("final_auth") or {}
    val = final.get("release_pipeline_run_id")
    return str(val) if val and str(val).isdigit() else None

def resolve_target(context: StepContext, *, stage_name: str, stage_id: str | None = None, pinned_build_id=None):
    injected = context.input("run", MISSING)
    if injected is not MISSING and injected:
        return (True, dict(injected), "")
    branch = (getattr(context.release, "versions", None) or {}).get("authenticator")
    if not branch:
        return (False, None, "no Authenticator release branch on record (state.versions.authenticator)")
    return context.services.pipelines.find_auth_signoff_run(
        branch,
        final_auth_build_id=final_auth_build_id(context),
        build_id=pinned_build_id,
        stage_name=stage_id or stage_name,
    )

_PRIOR_STAGE_FALLBACKS = {
    "upload_alpha": (("rollout_start", "signoff_start"),),
    "verify_alpha_uploaded": (("rollout_start", "upload_alpha"), ("rollout_start", "signoff_start")),
    "upload_whats_new": (
        ("rollout_start", "verify_alpha_uploaded"),
        ("rollout_start", "upload_alpha"),
        ("rollout_start", "signoff_start"),
    ),
    "beta_play_store": (
        ("rollout_start", "upload_whats_new"),
        ("rollout_start", "verify_alpha_uploaded"),
        ("rollout_start", "upload_alpha"),
        ("rollout_start", "signoff_start"),
    ),
    "bake_beta": (
        ("rollout_start", "beta_play_store"),
        ("rollout_start", "upload_whats_new"),
        ("rollout_start", "signoff_start"),
    ),
    "prod_5_play_store": (
        ("monitor", "bake_beta"),
        ("rollout_start", "beta_play_store"),
        ("rollout_start", "signoff_start"),
    ),
    "bake_prod_5": (
        ("monitor", "prod_5_play_store"),
        ("monitor", "bake_beta"),
        ("rollout_start", "beta_play_store"),
    ),
    "prod_25_play_store": (
        ("monitor", "bake_prod_5"),
        ("monitor", "prod_5_play_store"),
        ("rollout_start", "beta_play_store"),
    ),
    "bake_prod_25": (
        ("monitor", "prod_25_play_store"),
        ("monitor", "bake_prod_5"),
        ("rollout_start", "beta_play_store"),
    ),
    "prod_50_play_store": (
        ("monitor", "bake_prod_25"),
        ("monitor", "prod_25_play_store"),
        ("rollout_start", "beta_play_store"),
    ),
    "bake_prod_50": (
        ("monitor", "prod_50_play_store"),
        ("monitor", "bake_prod_25"),
        ("rollout_start", "beta_play_store"),
    ),
    "prod_100_play_store": (
        ("monitor", "bake_prod_50"),
        ("monitor", "prod_50_play_store"),
        ("rollout_start", "beta_play_store"),
    ),
    "bake_prod_100": (
        ("monitor", "prod_100_play_store"),
        ("monitor", "bake_prod_50"),
        ("rollout_start", "beta_play_store"),
    ),
}


def _step_ref(item, default_phase: str = "rollout_start"):
    if isinstance(item, tuple) and len(item) == 2:
        return item[0], item[1]
    if isinstance(item, str) and "." in item:
        p, _, s = item.partition(".")
        return p, s
    return default_phase, item


def completed_stage_build_id(
    context: StepContext,
    step_id: str | tuple[str, str],
    *,
    fallback_step_ids: tuple = (),
    default_phase: str = "rollout_start",
):
    """Read the already-durable pipeline-397224 build identity from a prerequisite's link or data."""
    candidates = (step_id, *fallback_step_ids)
    seen = set()
    for raw in candidates:
        if not raw:
            continue
        pid, sid = _step_ref(raw, default_phase)
        if not sid or (pid, sid) in seen:
            continue
        seen.add((pid, sid))
        try:
            record = context.evidence.step(pid, sid)
        except Exception:  # noqa: BLE001
            continue
        for link in record.links or ():
            match = re.search(r"[?&]buildId=(\d+)(?:&|$)", str(link.get("url") or ""))
            if match:
                return match.group(1)
        data = record.data if isinstance(record.data, dict) else {}
        if data.get("build_id") and str(data["build_id"]).isdigit():
            return str(data["build_id"])
    return None

def stage_started(info: dict) -> bool:
    return P.signoff_stage_started(info)

def stage_failed(info: dict) -> bool:
    return P.signoff_stage_failed(info)

def resolve_pinned_target(
    context: StepContext,
    *,
    stage_name: str,
    stage_id: str | None = None,
    previous_step_id: str | None = None,
    previous_label: str | None = None,
    require_pin_in_resolve: bool = False,
    for_step_id: str | None = None,
):
    fallbacks = _PRIOR_STAGE_FALLBACKS.get(for_step_id or "", ())
    pinned = (
        completed_stage_build_id(context, previous_step_id, fallback_step_ids=fallbacks)
        if previous_step_id else final_auth_release_run_id(context)
    )
    if require_pin_in_resolve and pinned is None and context.input("run", MISSING) is MISSING:
        return False, None, f"completed {previous_label} evidence has no pipeline-397224 build identity"
    return resolve_target(context, stage_name=stage_name, stage_id=stage_id, pinned_build_id=pinned)

def build_pinned_stage_action(
    context: StepContext,
    *,
    step_id: str,
    write_command: str,
    stage_name: str,
    stage_id: str | None = None,
    label: str,
    previous_step_id: str | None = None,
    previous_label: str | None = None,
    auto_approve: bool = True,
    command_args: str = "",
    review_context: dict | None = None,
):
    fallbacks = _PRIOR_STAGE_FALLBACKS.get(step_id, ())
    pinned = (
        completed_stage_build_id(context, previous_step_id, fallback_step_ids=fallbacks)
        if previous_step_id else final_auth_release_run_id(context)
    )
    if previous_step_id and pinned is None and context.input("run", MISSING) is MISSING:
        return Blocked(
            f"{step_id}: completed {previous_label} evidence has no pipeline-397224 build identity.")
    return build_stage_action(
        context,
        step_id=step_id,
        write_command=write_command,
        stage_name=stage_name,
        stage_id=stage_id,
        label=label,
        auto_approve=auto_approve,
        command_args=command_args,
        review_context=review_context,
        pinned_build_id=pinned,
    )

def make_chained_stage_step(
    *,
    step_id: str,
    write_command: str,
    stage_name: str,
    stage_id: str | None = None,
    label: str,
    previous_step_id: str,
    previous_label: str,
):
    """Bind `(resolve_target, build)` for an automated stage launcher pinned to a prior stage's build."""
    def _resolve(context: StepContext):
        return resolve_pinned_target(
            context,
            stage_name=stage_name,
            stage_id=stage_id,
            previous_step_id=previous_step_id,
            for_step_id=step_id,
        )

    def _build(context: StepContext):
        return build_pinned_stage_action(
            context,
            step_id=step_id,
            write_command=write_command,
            stage_name=stage_name,
            stage_id=stage_id,
            label=label,
            previous_step_id=previous_step_id,
            previous_label=previous_label,
        )

    return _resolve, _build

def build_stage_action(
    context: StepContext,
    *,
    step_id: str,
    write_command: str,
    stage_name: str,
    stage_id: str | None = None,
    label: str,
    auto_approve: bool = True,
    command_args: str = "",
    review_context: dict | None = None,
    pinned_build_id=None,
):
    fail = context.input("fail", MISSING)
    if fail is not MISSING:
        return Blocked(f"{step_id}: {fail}")

    ok, info, detail = resolve_target(
        context, stage_name=stage_name, stage_id=stage_id, pinned_build_id=pinned_build_id)
    if not ok:
        hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
        return Blocked(f"{step_id}: couldn't inspect pipeline 397224 ({detail}){hint}.")
    if not info:
        return Blocked(
            f"{step_id}: couldn't locate the Android Build Release run/stage for this "
            f"release ({detail}). The release owner must investigate pipeline 397224.")
    if stage_failed(info):
        return Blocked(
            f"{step_id}: {stage_name} already ran but did not pass "
            f"(result {info.get('stage_result') or 'unknown'}) on build {info.get('build_id')}.")
    if stage_started(info):
        return Done(
            note=f"{stage_name} already started on Authenticator release build {info.get('build_id')}.",
            links=([{"name": f"{stage_name} run", "url": info["url"]}]
                   if info.get("url") else []),
        )

    build_id = info.get("build_id")
    summary = f"Start '{stage_name}' on Authenticator release build {build_id} (pipeline 397224)."
    followup = f"{write_command} --release {context.release.release_id}{command_args}"
    if auto_approve:
        followup += f" --execute --auto-approve --executor {label}-automation"
        instructions = (
            "Run the checked command with --execute --auto-approve. It recomputes the "
            "pipeline-397224 target, checkpoints the current plan hash, starts exactly the "
            f"{stage_name} stage, then verifies the stage is queued/running.")
    else:
        instructions = (
            "Preview the checked command and show its exact target and review hash to the "
            "release owner. Execute only after that owner approves, repeating the same "
            "arguments with --execute, --review-hash, and --approved-by set to the release "
            "owner's email. The command verifies owner identity before starting the stage.")
    reviewed_plan = {
        "build_id": build_id,
        "build_number": info.get("build_number"),
        "stage": stage_name,
        "stage_id": stage_id or info.get("stage_ref") or stage_name,
        "stage_state": info.get("stage_state"),
        "match_basis": info.get("match_basis"),
        "url": info.get("url"),
        **(review_context or {}),
    }
    return NeedsSkill(
        tool=write_command,
        payload={
            "release": context.release.release_id,
            "plan": reviewed_plan,
            "followup_command": followup,
            "execution_instructions": instructions,
        },
        record_as=step_id,
        summary=summary,
        note=summary,
        outbound=True,
    )


def stage_remediation_hint(
    stage_name: str,
    stage_id: str,
    reason: str,
    *,
    connector_error: bool = False,
    owner_approved: bool = False,
):
    from orchestrator.remediation import RemediationSpec

    if connector_error:
        return None
    low = (reason or "").lower()
    if "friday" in low:
        return RemediationSpec(
            category="policy_hold",
            system=f"AndroidBuildRelease (397224) — {stage_name}",
            headline=f"{stage_name} is held on Friday by release policy.",
            steps=(
                "Wait until Monday–Thursday to start this rollout ring.",
                "Or obtain manager approval, enter the manager's alias in the **Manager Approval** field, and click **Preview & Approve**.",
            ),
            recommended_actions=("preview_write",),
        )
    if "did not pass" in low or "failed" in low:
        return RemediationSpec(
            category="pipeline_stage_failed",
            system=f"AndroidBuildRelease (397224) — {stage_name}",
            headline=f"Stage `{stage_id}` failed on the pinned pipeline-397224 run.",
            steps=(
                f"Open the linked `AndroidBuildRelease` (397224) run and inspect the `{stage_name}` stage logs.",
                "Fix or retry the failed stage in Azure DevOps, then click **Retry Step** (or **Mark Complete** if already succeeded).",
            ),
            recommended_actions=("open_link", "retry_step", "diagnose_ai"),
        )
    return RemediationSpec(
        category="domain_blocker",
        system=f"AndroidBuildRelease (397224) — {stage_name}",
        headline=f"Could not start or verify stage `{stage_id}` on pipeline 397224.",
        steps=(
            f"Open the linked `AndroidBuildRelease` (397224) run in `msazure/One` and check stage `{stage_name}`.",
            "Click **Retry Step** once resolved" + (" (or **Preview & Approve** when ready)." if owner_approved else "."),
        ),
        recommended_actions=("open_link", "preview_write" if owner_approved else "retry_step", "diagnose_ai"),
    )
