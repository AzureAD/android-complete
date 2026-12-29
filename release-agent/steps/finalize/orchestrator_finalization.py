"""Monitor final orchestration and capture the final MRWP identity."""
from __future__ import annotations

from datetime import timedelta

from orchestrator.outcomes import Blocked, Done, InProgress
from orchestrator.authority import OwnStepData, PipelineScope, PipelineSlot
from orchestrator.evidence import PipelineEvidence, StepData
from orchestrator.step_context import StepContext, thaw
from orchestrator.step_context import MISSING
from tools import pipelines as P

ID = "orchestrator_finalization"
KIND = "auto_step"
NAME = "Monitor Release Orchestrator to 'Publish GitHub Release Notes'"
REQUIRED_TOOLS = ('az',)
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True
PIPELINE = "orchestrator"
EVIDENCE = (OwnStepData(), PipelineScope(PipelineSlot.FINAL))

STAGE_ID = "PublishGitHubReleaseNotes"
STAGE_NAME = "Publish GitHub Release Notes"
POLL_INTERVAL_MIN = 120
ESCALATE_AFTER_HOURS = 8

def _stage_status(context):
    injected = context.input("stage", MISSING)
    if injected is not MISSING:
        value = str(injected).lower()
        if value in ("ready", "completed", "succeeded", "true"):
            final = context.input("final", MISSING)
            if not isinstance(final, dict):
                return "wait", "injected ready stage has no final output tags", {}
            required = ("mrwp_run_id",)
            missing = [key for key in required if not final.get(key)]
            if missing:
                return "wait", f"injected final output is missing {', '.join(missing)}", {}
            return "ready", f"injected stage={injected}", {
                "orchestrator_run_id": str(final.get("orchestrator_run_id") or "test"),
                **{key: str(final[key]) for key in required},
            }
        if value in ("failed", "canceled", "cancelled"):
            return "failed", f"injected stage={injected}", {}
        return "wait", f"injected stage={injected}", {}

    reader = context.services.pipelines.orchestrator_finalization_status
    pinned = ((context.evidence.pipeline_runs or {}).get("orchestrator") or {}).get("run_id")
    try:
        ok, status, detail = reader(
            P.ENGINEERING_ORG,
            P.ENGINEERING_PROJECT,
            context.release.release_id,
            STAGE_ID,
            ccd=context.release.ccd,
            pinned_run_id=pinned,
        )
    except TypeError:
        ok, status, detail = reader(
            P.ENGINEERING_ORG,
            P.ENGINEERING_PROJECT,
            context.release.release_id,
            STAGE_ID,
        )
    if not ok:
        return "unknown", detail, {}
    status = status or {}
    return status.get("status", "wait"), detail, status

def _poll_due(context):
    if getattr(context, "force_poll", False):
        return True
    from orchestrator import schedule
    record = context.evidence.step("finalize", ID)
    if record.status != "in_flight":
        return True
    last = schedule.parse_iso_utc(record.data.get("last_polled_at"))
    return last is None or context.clock.utc() >= last + timedelta(minutes=POLL_INTERVAL_MIN)

def build(context: StepContext):
    if not _poll_due(context):
        return InProgress(
            context.evidence.step("finalize", ID).note
            or f"Waiting for the next {POLL_INTERVAL_MIN // 60}-hour orchestrator poll.",
            poll_in_min=POLL_INTERVAL_MIN,
        )

    status, detail, final = _stage_status(context)
    data = thaw(context.evidence.step("finalize", ID).data)
    data["last_polled_at"] = context.clock.iso()
    orch_run_id = (final or {}).get("orchestrator_run_id") or ((context.evidence.pipeline_runs.get("orchestrator") or {}).get("run_id"))
    mrwp_run_id = (final or {}).get("mrwp_run_id")
    if orch_run_id:
        data["run_id"] = str(orch_run_id)
    if mrwp_run_id:
        data["mrwp_run_id"] = str(mrwp_run_id)
    links = []
    if str(orch_run_id or "").isdigit():
        links.append({
            "name": f"Release Orchestrator #{orch_run_id}",
            "url": f"{P.ENGINEERING_ORG.rstrip('/')}/{P.ENGINEERING_PROJECT}/_build/results?buildId={orch_run_id}",
        })
    if str(mrwp_run_id or "").isdigit():
        links.append({
            "name": f"Final1 MRWP #{mrwp_run_id}",
            "url": f"{P.ENGINEERING_ORG.rstrip('/')}/{P.ENGINEERING_PROJECT}/_build/results?buildId={mrwp_run_id}",
        })
    step_update = StepData(data)
    if status == "failed":
        return Blocked(
            f"orchestrator_finalization: final Release Orchestrator processing failed "
            f"({detail}). Investigate the orchestrator before creating integration PRs.",
            links=links,
            updates=(step_update,),
        )
    if status != "ready":
        return InProgress(
            f"orchestrator_finalization: waiting for the Release Orchestrator to park at "
            f"'{STAGE_NAME}' with final build tags ({detail}).",
            poll_in_min=POLL_INTERVAL_MIN,
            links=links,
            updates=(step_update,),
        )
    runs = thaw(context.evidence.pipeline_runs)
    runs["final"] = {
        "orchestrator_run_id": final["orchestrator_run_id"],
        "mrwp_run_id": final["mrwp_run_id"],
        "resolved_at": context.clock.iso(),
    }
    return Done(
        f"Release Orchestrator is parked at '{STAGE_NAME}'; captured final MRWP "
        f"{final['mrwp_run_id']}.",
        links=links,
        updates=(step_update, PipelineEvidence(runs)),
    )

def evict_evidence(state) -> None:
    pr = getattr(state, "pipeline_runs", None)
    if isinstance(pr, dict):
        pr.pop("final", None)


def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    from orchestrator.remediation import RemediationSpec

    if connector_error:
        return None
    low = (reason or "").lower()
    if "final mrwp" in low:
        return RemediationSpec(
            category="pipeline_stage_failed",
            system="Final1 MRWP Validation Build",
            headline="The orchestrator reached the release-notes gate, but the Final1 MRWP validation run failed.",
            steps=(
                "Open the linked Final1 MRWP build in Azure DevOps to inspect the failing stage or test suite.",
                "Retry the failed stage in ADO (or run Diagnose with AI to check whether it is transient infra flake).",
                "Click Retry Step once Final1 MRWP passes.",
            ),
            recommended_actions=("open_link", "retry_step", "diagnose_ai"),
        )
    return RemediationSpec(
        category="pipeline_stage_failed",
        system="Release Orchestrator (Finalization)",
        headline="The Release Orchestrator failed or skipped a stage before parking at 'Publish GitHub Release Notes'.",
        steps=(
            "Open the linked Release Orchestrator run in Azure DevOps and check `PublishInternal` / `CreateReleaseIntegrationBranches` / `PublishGitHubReleaseNotes`.",
            "Fix and retry the failed stage in Azure DevOps.",
            "Click Retry Step to re-poll live orchestrator state immediately.",
        ),
        recommended_actions=("open_link", "retry_step", "diagnose_ai"),
    )


KNOWLEDGE = {'summary': 'Monitor final orchestration until the Publish GitHub Release Notes gate.',
 'what': "After 'Remove RC Tags', this read-only step follows the Release Orchestrator through "
         'final MRWP generation and release-integration branch creation until it parks at '
         "'Publish GitHub Release Notes'. It resolves Final1 from the orchestrator tags and "
         'verifies the returned build ID and configured MRWP pipeline definition before '
         'accepting final success. Authenticator build/version capture happens later in '
         'rollout_start.identify_auth_build.\n',
 'trigger': 'Runs after `remove_rc_tags_gate`. Scheduled `release-drainer` passes reconcile '
            'this step every 2 hours (interactive drains and explicit retries check ADO '
            'immediately) and bind to the stable YAML stage identifier '
            "`PublishGitHubReleaseNotes`, whose display name is 'Publish GitHub Release "
            "Notes'.\n",
 'who': 'Automated by Release Console (Auto-Drain) — read-only Azure Pipelines checks.',
 'how': 'While the target stage or Final1 build tag is not ready, the step stays in a waiting '
        'state and polls every 2 hours during scheduled Auto-Drain (clicking **▶ Drain Ready '
        'Steps** or **Retry Step** checks live ADO immediately). After 8 hours it alerts the '
        'release owner once and keeps polling. A failed orchestrator stage or Final1 MRWP '
        'blocks Phase 4 for investigation.\n',
 'consequences': 'It stores state.pipeline_runs.final with orchestrator_run_id, mrwp_run_id, '
                 'and resolved_at. Authenticator build/version capture happens later in Phase '
                 '5 (`rollout_start.identify_auth_build`). It cannot approve the pipeline, '
                 'create branches, modify repositories or open PRs.\n'}
