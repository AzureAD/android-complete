"""Step: `publish_notes_gate` — auto-approve & monitor 'Publish GitHub Release Notes' (Phase 4).

Once `integ_prs_merged` confirms all 8 Freeze and Release-Integration PRs are merged, this
automated idempotent step submits the ADO pipeline approval on the Release Orchestrator's
`PublishGitHubReleaseNotes` stage and monitors it until completion (publishing the GitHub
release notes for Broker, MSAL, and Common).
"""
from __future__ import annotations

from collections.abc import Mapping

from orchestrator.authority import WriteOperation
from orchestrator.outcomes import Blocked, Done, InProgress
from orchestrator.step_context import StepContext
from steps.finalize._orchestrator_gate import (
    GATE_CONFIG,
    approval_matches_stage,
    gate_links,
    pending_approval,
    stage_state,
)
from tools.pipelines import ORCH_NOTES_STAGE_ID

WRITES = (WriteOperation.SUBMIT_PIPELINE_APPROVAL,)
ID = "publish_notes_gate"
KIND = "auto_step"
NAME = "Publish GitHub release notes (auto-approve orchestrator stage)"
REQUIRED_TOOLS = ("az",)
EFFECT_MODE = "idempotent"
EFFECT_RECOVERY = "frozen"
RECHECK_WHEN_BLOCKED = True

STAGE_ID = ORCH_NOTES_STAGE_ID
STAGE = "Publish GitHub Release Notes"
CONFIG = dict(GATE_CONFIG)
POLL_IN_MIN = 15
DEFAULT_COMMENT = (
    "Approved automatically via Release Orchestrator (release-agent publish_notes_gate) "
    "after all release PRs merged."
)


def _pending(context):
    return pending_approval(context, CONFIG)


def _stage_state(context):
    return stage_state(context, STAGE_ID, CONFIG)


def _links(info=None):
    return gate_links(info, CONFIG)


def prepare_effect(context: StepContext):
    execution = context.evidence.step("finalize", ID).execution or {}
    if isinstance(execution.get("effect_input"), dict):
        return dict(execution["effect_input"])
    return {
        "release": context.release.release_id,
        "org": CONFIG["org"],
        "project": CONFIG["project"],
        "stage_id": STAGE_ID,
        "comment": DEFAULT_COMMENT,
    }


def execute(context: StepContext):
    target = context.effect.execution["effect_input"]

    # 1. Check stage state first: if already completed, settle immediately (idempotent).
    oks, ss, ds = _stage_state(context)
    if not oks:
        return Blocked(
            f"publish_notes_gate: couldn't read the '{STAGE}' stage state ({ds}). "
            "Check Azure DevOps connectivity and retry.",
            links=_links(),
        )
    if isinstance(ss, Mapping):
        st_state = str(ss.get("state") or "").lower()
        st_result = str(ss.get("result") or "").lower()
        if st_state == "completed":
            if st_result in ("succeeded", "succeededwithissues"):
                return Done(
                    f"'{STAGE}' completed for {context.release.release_id} — GitHub release notes "
                    "are published for Broker, MSAL, and Common.",
                    links=_links(),
                )
            return Blocked(
                f"publish_notes_gate: '{STAGE}' completed with result={ss.get('result')!r}. "
                "Investigate and retry the stage in Azure DevOps before continuing.",
                links=_links(),
            )

    # 2. Inspect pending approval checkpoint on the Release Orchestrator run.
    ok, info, detail = _pending(context)
    if not ok:
        return Blocked(
            f"publish_notes_gate: couldn't read the orchestrator approval ({detail}). "
            "Inspect the Release Orchestrator run and retry.",
            links=_links(),
        )
    if isinstance(info, Mapping) and approval_matches_stage(info, STAGE_ID, STAGE):
        build_id, approval_id = info.get("build_id"), info.get("approval_id")
        if (
            type(build_id) is not int or build_id <= 0
            or not isinstance(approval_id, str) or not approval_id.strip()
            or approval_id != approval_id.strip()
        ):
            return Blocked(
                f"publish_notes_gate: pending approval for '{STAGE}' has no valid build/approval identity.",
                links=_links(info),
            )
        from orchestrator import environment as env_mod
        if not env_mod.allow_prod_writes_in_test():
            prof_name = env_mod.active_profile_name()
            return Blocked(
                f"publish_notes_gate: active_profile is '{prof_name}' — refusing to auto-approve "
                f"production Release Orchestrator stage '{STAGE}' (build {build_id}). Switch to "
                "`prod` profile (or set `allow_prod_writes_in_test: true` in `environment.local.yaml`).",
                links=_links(info),
            )
        sub_ok, sub_detail = context.effect.services.submit_pipeline_approval(
            target["org"], target["project"], approval_id, target["comment"],
        )
        if not sub_ok:
            return Blocked(
                f"publish_notes_gate: failed to submit ADO approval {approval_id} on build {build_id} "
                f"({sub_detail}). Approve '{STAGE}' in Azure DevOps or retry.",
                links=_links(info),
            )
        return InProgress(
            f"Submitted ADO approval {approval_id} for '{STAGE}' on build {build_id}; "
            "waiting for GitHub release notes to finish publishing.",
            links=_links(info),
            poll_in_min=POLL_IN_MIN,
        )
    if isinstance(info, Mapping):
        return Blocked(
            f"The Release Orchestrator is parked at '{info.get('stage')}', not '{STAGE}' — "
            "refusing to auto-approve another stage. Resolve that gate first.",
            links=_links(info),
        )

    st_state = str((ss or {}).get("state") or "") if isinstance(ss, Mapping) else ""
    if st_state.lower() == "inprogress":
        return InProgress(
            f"'{STAGE}' is running in Azure DevOps; waiting for GitHub release notes to finish.",
            links=_links(),
            poll_in_min=POLL_IN_MIN,
        )
    return InProgress(
        f"Waiting for Release Orchestrator to park at '{STAGE}' "
        f"(stage state: {st_state or 'not reached'}). Re-checking automatically.",
        links=_links(),
        poll_in_min=POLL_IN_MIN,
    )


def build(context: StepContext):
    if context.effect is None:
        raise ValueError("Publishing release notes requires an authorized effect context")
    return execute(context)


def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    from orchestrator.remediation import RemediationSpec

    if connector_error:
        return None
    low = (reason or "").lower()
    if "completed with result=" in low:
        return RemediationSpec(
            category="pipeline_stage_failed",
            system="Release Orchestrator — Publish GitHub Release Notes",
            headline="The ADO `PublishGitHubReleaseNotes` stage failed or was skipped.",
            steps=(
                "Open the linked Release Orchestrator run in Azure DevOps and inspect the failed job under `Publish GitHub Release Notes`.",
                "Verify all Freeze PRs (`working/release/<v>` → `release/<v>`) are merged, retry the stage in ADO, and click **Retry Step**.",
            ),
            recommended_actions=("open_link", "retry_step", "diagnose_ai"),
        )
    return RemediationSpec(
        category="domain_blocker",
        system="Release Orchestrator — Publish GitHub Release Notes",
        headline="Could not auto-approve or verify the `PublishGitHubReleaseNotes` stage.",
        steps=(
            "Open the linked Release Orchestrator run in Azure DevOps to inspect the `Publish GitHub Release Notes` checkpoint.",
            "Approve or resolve the stage in ADO (or run **Diagnose with AI**), then click **Retry Step**.",
        ),
        recommended_actions=("open_link", "retry_step", "diagnose_ai"),
    )


KNOWLEDGE = {
    "summary": "Auto-approve the orchestrator's 'Publish GitHub Release Notes' stage once all PRs merge and wait for it to finish.",
    "what": (
        "Runs automatically after `integ_prs_merged` confirms all 8 Freeze and Release-Integration "
        "PRs are merged. It submits the Azure DevOps approval on the Release Orchestrator's (def 2828) "
        "`PublishGitHubReleaseNotes` stage and monitors that stage until it succeeds (publishing GitHub "
        "release notes for Broker, MSAL, and Common). Refuses to approve any other parked stage.\n"
    ),
    "who": "Automated by Release Console (Auto-Drain) — no manual gate click needed once PRs are merged.",
    "how": (
        "No action needed on the happy path — once all 8 PRs merge, Auto-Drain automatically approves "
        "`Publish GitHub Release Notes` and polls until the stage completes. If the stage fails or cannot "
        "be approved via `az`, open the Release Orchestrator run in Azure DevOps, approve/retry the stage, "
        "and click **Retry Step**.\n"
    ),
    "consequences": (
        "Submits the ADO approval for `PublishGitHubReleaseNotes`, which publishes the GitHub release "
        "notes for Broker, MSAL, and Common.\n"
    ),
    "links": [
        {
            "name": "Release Orchestrator pipeline YAML",
            "url": "https://identitydivision.visualstudio.com/Engineering/_git/AuthClientAndroidPipelines?path=/production/monthly-release/release-orchestrator.yml",
        }
    ],
}
