# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `sdk_hotfix_publish.verify_publication` — verify Stage 10 GitHub releases + Maven Central for patched SDKs."""
from __future__ import annotations

from collections.abc import Mapping

from orchestrator.authority import OwnStepData
from orchestrator.evidence import StepData
from orchestrator.outcomes import Blocked, Done, InProgress
from orchestrator.step_context import MISSING, StepContext, thaw
from steps.lib import sdk_hotfix_helpers as H
from tools import maven as M, pipelines as P

ID = "verify_publication"
KIND = "auto_step"
NAME = "Verify GitHub releases & Maven Central publication"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True
PIPELINE = "sdk_hotfix"
EVIDENCE = (OwnStepData(),)

# Maven Central artifacts keyed by which patched SDK component triggers them.
# Broker is internal-only (Azure Artifacts), so Broker-only hotfixes skip Maven Central automatically.
_MAVEN_BY_COMPONENT = {
    "common": [("common4j", "Common4j"), ("common", "Common")],
    "msal": [("msal", "MSAL")],
}


def build(context: StepContext):
    run_id = H.pinned_sdk_run_id(context)
    if not run_id:
        return Blocked(
            "verify_publication: no SDK Hotfix #3033 run ID pinned — complete `sdk_hotfix_prep.trigger_pipeline` first."
        )
    versions = H.patched_sdk_versions(context)
    if not versions:
        return Blocked("verify_publication: no patched SDK versions found in `state.versions`.")

    links = H.sdk_hotfix_links(run_id)

    # 1. Verify Stage 10 (PublishGitHubReleaseNotes) completed successfully.
    ok_st, notes_stage, st_detail = H.sdk_stage_state(context, P.SDK_HOTFIX_NOTES_STAGE_ID)
    if not ok_st:
        return Blocked(
            f"verify_publication: couldn't read Stage 10 (`PublishGitHubReleaseNotes`) state ({st_detail}).",
            links=links,
        )
    st_state = str((notes_stage or {}).get("state") or "").lower()
    st_result = str((notes_stage or {}).get("result") or "").lower()
    if st_state != "completed":
        return InProgress(
            f"Waiting for SDK Hotfix #{run_id} Stage 10 (`PublishGitHubReleaseNotes`) to complete (state: {st_state or 'pending'})…",
            links=links,
            updates=(StepData({"run_id": run_id, "notes_stage": notes_stage, "versions": versions}),),
        )
    if st_result not in ("succeeded", "succeededwithissues"):
        return Blocked(
            f"SDK Hotfix #{run_id} Stage 10 (`PublishGitHubReleaseNotes`) finished with result '{st_result or 'failed'}'. "
            "Inspect logs (e.g. ensure `working/release/*` matches `release/*`) and retry Stage 10.",
            links=links,
            updates=(StepData({"run_id": run_id, "notes_stage": notes_stage, "versions": versions}),),
        )

    # 2. Verify Maven Central publication ONLY for patched Maven components (Common -> common4j+common, MSAL -> msal).
    maven_targets: list[tuple[str, str, str]] = []
    for comp in ("common", "msal"):
        if comp in versions:
            for artifact_key, label in _MAVEN_BY_COMPONENT[comp]:
                maven_targets.append((artifact_key, versions[comp], label))

    inj_results = context.input("results", MISSING)
    injected_map = thaw(inj_results) if (inj_results is not MISSING and isinstance(inj_results, Mapping)) else None

    published, pending, errors = [], [], []
    for key, ver, label in maven_targets:
        links.append({"name": f"{label} {ver} on Maven Central", "url": M.pom_url(key, ver).rsplit("/", 1)[0] + "/"})
        if injected_map is not None and key in injected_map:
            val = str(injected_map[key]).lower()
            ok, is_pub, det = (val != "error", val == "published", f"injected {val}")
        else:
            ok, is_pub, det = context.services.assets.is_published(key, ver)
        tag = f"{label} {ver}"
        if not ok:
            errors.append(f"{tag} ({det})")
        elif is_pub:
            published.append(tag)
        else:
            pending.append(tag)

    step_data = {
        "run_id": run_id,
        "notes_stage": notes_stage,
        "versions": versions,
        "maven_published": published,
        "maven_pending": pending,
    }
    updates = (StepData(step_data),)

    if errors:
        return Blocked(
            f"verify_publication: could not check Maven Central for {', '.join(errors)}.",
            links=links,
            updates=updates,
        )
    if pending:
        return InProgress(
            f"Stage 10 (`PublishGitHubReleaseNotes`) succeeded; waiting for Maven Central propagation: {', '.join(pending)}…",
            links=links,
            updates=updates,
        )

    ver_str = ", ".join(f"{k}={versions[k]}" for k in P.SDK_COMPONENT_ORDER if k in versions)
    if maven_targets:
        return Done(
            f"SDK Hotfix #{run_id} fully published & verified ({ver_str}): GitHub releases published and Maven Central live ({', '.join(published)}).",
            links=links,
            updates=updates,
        )
    return Done(
        f"SDK Hotfix #{run_id} fully published & verified ({ver_str}): internal Azure Artifacts & GitHub release published (Broker-only hotfix; Maven Central N/A).",
        links=links,
        updates=updates,
    )


KNOWLEDGE = {
    "summary": "Confirm #3033 Stage 10 (`PublishGitHubReleaseNotes`) succeeded and verify Maven Central for patched Common/MSAL artifacts.",
    "what": (
        "Checks Stage 10 completion on `#3033` and verifies Maven Central availability for whichever Maven artifacts "
        "were patched (`common4j` + `common` when Common was patched; `msal` when MSAL was patched). Broker-only "
        "hotfixes automatically skip Maven Central checks. When both `sdk` and `authenticator` are targeted, "
        "completing this step unlocks Authenticator `hotfix_prep`.\n"
    ),
    "who": "Automated by Release Console (`auto_step`).\n",
}
