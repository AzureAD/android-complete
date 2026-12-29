# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `partner.ngms` — auto-verify `Publish_To_nGMS` stage on pipeline 397224 and the
SemVer-normalized `com.azure.authenticator` package in `msazure/One` `AOSPManagement` feed."""
from __future__ import annotations

from orchestrator.authority import OwnStepData
from orchestrator.evidence import StepData
from orchestrator.outcomes import Blocked, Done, InProgress
from orchestrator.step_context import MISSING, StepContext
from steps.rollout_start import release_stage
from tools import pipelines as P
from tools.coordinates import coords

ID = "ngms"
KIND = "auto_step"
NAME = "Verify nGMS upload (Publish_To_nGMS + AOSPManagement feed)"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True
EVIDENCE = (OwnStepData(),)

STAGE_ID = P.AUTH_NGMS_STAGE_ID
STAGE_NAME = P.AUTH_NGMS_STAGE_NAME
POLL_STAGE_MIN = 10
POLL_FEED_MIN = 5


def _app_version(context: StepContext) -> str | None:
    final = (context.evidence.pipeline_runs or {}).get("final_auth") or {}
    ver = str(final.get("authenticator_version") or "").strip()
    return ver or None


def _eval_feed(context: StepContext, app_ver: str | None) -> tuple[bool, dict | None, str]:
    injected = context.input("feed", MISSING)
    if injected is not MISSING and isinstance(injected, dict):
        return (True, dict(injected), "")
    return P.check_aosp_ngms_package(app_ver)


def build(context: StepContext):
    fail = context.input("fail", MISSING)
    if fail is not MISSING:
        return Blocked(f"ngms: {fail}")

    ok, info, detail = release_stage.resolve_pinned_target(
        context,
        stage_name=STAGE_NAME,
        stage_id=STAGE_ID,
        previous_step_id=("monitor", "prod_100_play_store"),
        previous_label="100% Production - Play Store",
        for_step_id=ID,
    )
    if not ok:
        hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
        return Blocked(f"ngms: couldn't inspect pipeline 397224 ({detail}){hint}.")
    if not info:
        return Blocked(f"ngms: couldn't locate stage '{STAGE_ID}' on pinned pipeline-397224 run ({detail}).")

    build_id = info.get("build_id")
    run_url = info.get("url")
    feed_url = coords.link("aosp_management_feed")
    links = [
        *([{"name": f"{STAGE_NAME} run", "url": run_url}] if run_url else []),
        {"name": "AOSPManagement nGMS Feed", "url": feed_url},
    ]

    st_state = str(info.get("stage_state") or "").lower()
    st_result = str(info.get("stage_result") or "").lower()
    if st_state != "completed":
        return InProgress(
            f"ngms: '{STAGE_NAME}' ({STAGE_ID}) on build {build_id} is "
            f"{info.get('stage_state') or 'in progress'} — waiting for automatic post-100% nGMS publish.",
            poll_in_min=POLL_STAGE_MIN,
            links=links,
            updates=(StepData({
                "checked_at": context.clock.iso(),
                "build_id": str(build_id) if build_id is not None else None,
                "stage_state": info.get("stage_state"),
                "stage_result": info.get("stage_result"),
            }),),
        )

    if st_result not in ("succeeded", "succeededwithissues"):
        return Blocked(
            f"ngms: '{STAGE_NAME}' ({STAGE_ID}) finished with result={info.get('stage_result')!r} "
            f"on build {build_id}. Retry the stage in Azure DevOps pipeline 397224.",
            links=links,
            updates=(StepData({
                "checked_at": context.clock.iso(),
                "build_id": str(build_id) if build_id is not None else None,
                "stage_state": info.get("stage_state"),
                "stage_result": info.get("stage_result"),
            }),),
        )

    app_ver = _app_version(context)
    semver = P.normalize_ngms_semver(app_ver)
    ok_feed, feed_info, feed_err = _eval_feed(context, app_ver)
    if not ok_feed or not isinstance(feed_info, dict):
        return Blocked(
            f"ngms: stage '{STAGE_NAME}' succeeded on build {build_id}, but could not query "
            f"`AOSPManagement` feed ({feed_err}). Check `az login` and retry.",
            links=links,
        )

    if not feed_info.get("published"):
        avail = ", ".join(feed_info.get("available_versions") or ()) or "none"
        return InProgress(
            f"ngms: stage '{STAGE_NAME}' succeeded, waiting for `com.azure.authenticator` "
            f"version `{semver}` to appear in `AOSPManagement` feed (latest visible: {avail}).",
            poll_in_min=POLL_FEED_MIN,
            links=links,
            updates=(StepData({
                "checked_at": context.clock.iso(),
                "build_id": str(build_id) if build_id is not None else None,
                "app_version": app_ver,
                "ngms_semver": semver,
                "feed_published": False,
            }),),
        )

    return Done(
        f"Verified `Publish_To_nGMS` succeeded on build {build_id} and `com.azure.authenticator` "
        f"`{semver}` is live in the `AOSPManagement` feed.",
        links=links,
        updates=(StepData({
            "checked_at": context.clock.iso(),
            "build_id": str(build_id) if build_id is not None else None,
            "stage_id": STAGE_ID,
            "stage_finish_time": info.get("stage_finish_time"),
            "app_version": app_ver,
            "ngms_semver": semver,
            "feed_name": feed_info.get("feed_name") or "AOSPManagement",
            "feed_url": feed_url,
            "feed_published": True,
        }),),
    )


def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    from orchestrator.remediation import RemediationSpec

    if connector_error:
        return None
    low = (reason or "").lower()
    if "finished with result=" in low:
        return RemediationSpec(
            category="pipeline_stage_failed",
            system="AndroidBuildRelease (397224) — Publish to nGMS",
            headline="Stage `Publish_To_nGMS` failed on the pinned pipeline-397224 run.",
            steps=(
                "Open the linked `AndroidBuildRelease` (397224) run and inspect the `Publish to nGMS` logs.",
                "Retry the stage in Azure DevOps, then click **Retry Step**.",
            ),
            recommended_actions=("open_link", "retry_step", "diagnose_ai"),
        )
    return RemediationSpec(
        category="domain_blocker",
        system="AOSPManagement Artifact Feed (msazure/One)",
        headline="Could not verify `com.azure.authenticator` in the `AOSPManagement` feed.",
        steps=(
            "Ensure `az login` has access to `msazure/One` and open the `AOSPManagement` feed link.",
            "Click **Retry Step** once resolved (or **Mark Complete** if verified manually).",
        ),
        recommended_actions=("open_link", "retry_step"),
    )


KNOWLEDGE = {
    "summary": "Automatically verify `Publish_To_nGMS` succeeded and `com.azure.authenticator` is live in `AOSPManagement`.",
    "what": (
        "Checks the `Publish_To_nGMS` stage on the pinned `AndroidBuildRelease` (397224) run "
        "(auto-triggered after `Progress_Prod_100`) and verifies the SemVer-normalized "
        "`com.azure.authenticator` Universal Package exists in the `msazure/One` `AOSPManagement` feed. "
        "Unlocks `partner.teams_dev` once verified.\n"
    ),
    "who": "Automated by Release Console (Auto-Drain).\n",
    "where": [
        "Pipeline: `msazure/One` `AndroidBuildRelease` (def `397224`, stage `Publish_To_nGMS`)",
        "Feed: `msazure/One` `AOSPManagement` (`com.azure.authenticator`)",
    ],
    "how": (
        "No action needed if `Publish_To_nGMS` succeeds cleanly. If the stage fails in Azure DevOps, "
        "inspect the stage logs, retry `Publish_To_nGMS`, and click **Retry Step**.\n"
    ),
    "links": [
        {"name": "AOSPManagement nGMS Feed", "url": coords.link("aosp_management_feed")},
    ],
}
