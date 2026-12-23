"""Shared Phase-4 Release Orchestrator gate and payload-version helpers.

Preparation may discover a pending gate, but freezes its entire provider target
before core authorizes the one writer invocation. Recovery only reads that target:
neither a newer release run nor a completed stage can prove this approval succeeded.
In directly injected unit contexts, approval_state accepts the same exact-id/status/
owner payload as the read port, including None for missing evidence; it never enables
a write. Production rejects nonempty gate `step_defaults` for every approval lifecycle hook.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from orchestrator.approvals import ApprovalRequest
from orchestrator.outcomes import Blocked
from orchestrator.step_context import MISSING
from tools import pipelines as P

GATE_CONFIG = {
    "org": P.ENGINEERING_ORG,
    "project": P.ENGINEERING_PROJECT,
    "pipeline_ref": ("https://identitydivision.visualstudio.com/Engineering/_git/"
                     "AuthClientAndroidPipelines?path=/production/monthly-release/"
                     "release-orchestrator.yml"),
}

@dataclass(frozen=True)
class ApprovalParameters:
    comment: str = ""

GATE_PARAMETERS = {"prepare_approval": ApprovalParameters}

def _pinned_orchestrator_id(context):
    orch = (getattr(context.evidence, "pipeline_runs", None) or {}).get("orchestrator") or {}
    return orch.get("run_id")


def pending_approval(context, config: Mapping = GATE_CONFIG):
    injected = context.input("approval", MISSING)
    if injected is not MISSING:
        return True, injected, ""
    finder = context.services.pipelines.find_orchestrator_pending_approval
    try:
        return finder(
            config["org"], config["project"], context.release.release_id,
            ccd=context.release.ccd, pinned_run_id=_pinned_orchestrator_id(context),
        )
    except TypeError:
        return finder(config["org"], config["project"], context.release.release_id)


def stage_state(context, stage: str, config: Mapping = GATE_CONFIG):
    injected = context.input("stage_state", MISSING)
    if injected is not MISSING:
        return True, injected, ""
    reader = context.services.pipelines.orchestrator_stage_state
    try:
        return reader(
            config["org"], config["project"], context.release.release_id, stage,
            ccd=context.release.ccd, pinned_run_id=_pinned_orchestrator_id(context),
        )
    except TypeError:
        return reader(config["org"], config["project"], context.release.release_id, stage)

def gate_links(info=None, config: Mapping = GATE_CONFIG) -> list[dict]:
    links = [{"name": "Release Orchestrator YAML", "url": config["pipeline_ref"]}]
    if info and info.get("build_url"):
        links.insert(0, {"name": f"Orchestrator build {info['build_id']}", "url": info["build_url"]})
    return links

def payload_versions(context) -> dict:
    """Resolve release payload versions (`versions` input override, else `context.release.versions`)."""
    injected = context.input("versions", MISSING)
    if injected is not MISSING and injected:
        return dict(injected)
    return dict(getattr(context.release, "versions", {}) or {})

def approval_matches_stage(info: Mapping, expected_stage_id: str, expected_stage_label: str) -> bool:
    """Match an approval checkpoint by canonical YAML `stage_id` when present, falling back
    to `stage` only for synthetic/injected test fixtures without `stage_id`."""
    if not isinstance(info, Mapping):
        return False
    raw_id = info.get("stage_id")
    if isinstance(raw_id, str) and raw_id.strip():
        return raw_id.strip() == expected_stage_id
    actual = info.get("stage")
    return actual in (expected_stage_id, expected_stage_label)

def prepare_expected_approval(
    context,
    *,
    pending: Callable,
    config: dict,
    expected_stage: str,
    expected_stage_id: str | None = None,
    comment: str,
    default_comment: str,
) -> ApprovalRequest | Blocked:
    """Freeze only an identified pending approval for this exact stage; never submit."""
    if str(context.input("submit", "")).lower() == "skip":
        return Blocked(
            "submit='skip' cannot authorize an external approval or fabricate a receipt. "
            "Remove gate `step_defaults` for production; inject fake provider ports for offline tests."
        )
    ok, info, detail = pending(context)
    if not ok:
        return Blocked(
            f"Couldn't locate the orchestrator approval ({detail}). "
            "Inspect the ADO gate and retry preparation once its identity is visible."
        )
    if not info:
        return Blocked(
            f"No identifiable pending approval for '{expected_stage}'. Inspect the ADO gate "
            "and retry once it is parked. Stage completion alone cannot identify an approval."
        )
    if not isinstance(info, Mapping):
        return Blocked("Malformed pending approval data; inspect the ADO gate before retrying.")
    stage_id = expected_stage_id or P.ORCH_LABEL_TO_STAGE_ID.get(expected_stage, expected_stage)
    if not approval_matches_stage(info, stage_id, expected_stage):
        actual_stage = info.get("stage") or info.get("stage_id")
        return Blocked(
            f"The orchestrator is parked at '{actual_stage}', not '{expected_stage}' — "
            "NOT approving. Resolve that gate first."
        )
    build_id, approval_id = info.get("build_id"), info.get("approval_id")
    if (type(build_id) is not int or build_id <= 0
            or not isinstance(approval_id, str) or not approval_id.strip()
            or approval_id != approval_id.strip()):
        return Blocked(
            "Pending approval has no valid build/approval identity. "
            "Inspect the ADO gate; no approval id will be fabricated."
        )
    try:
        return ApprovalRequest(
            org=config["org"], project=config["project"], build_id=build_id,
            stage=expected_stage, approval_id=approval_id, comment=comment or default_comment,
        )
    except (TypeError, ValueError) as error:
        return Blocked(f"Invalid approval request ({error}); correct the gate inputs and retry.")

def reconcile_expected_approval(context, *, expected_stage: str) -> tuple[bool, str]:
    """Confirm only approved evidence for the frozen approval and its exact build.

    Pending, rejected, canceled, missing, unknown, or malformed evidence retains
    the hold. This hook has no submit path, even if a caller supplies a writer.
    """
    approval_context = context.approval
    if approval_context is None:
        return False, "No frozen approval request is available; retain the gate hold."
    request = approval_context.request
    if request.stage != expected_stage:
        return False, f"Frozen approval targets '{request.stage}', not '{expected_stage}'; retain the hold."
    injected = context.input("approval_state", MISSING)
    if injected is MISSING:
        ok, approval, detail = context.services.pipelines.get_pipeline_approval(
            request.org, request.project, request.approval_id,
        )
    else:
        ok, approval, detail = True, injected, ""
    if not ok:
        return False, f"Cannot verify approval {request.approval_id} ({detail}); retain the hold."
    if not isinstance(approval, Mapping):
        return False, f"Approval {request.approval_id} is missing or malformed; retain the hold."
    if approval.get("id") != request.approval_id:
        return False, f"Approval identity does not match {request.approval_id}; retain the hold."
    owner_build = P.approval_owner_build_id(approval)
    if owner_build != request.build_id:
        return (
            False,
            f"Approval {request.approval_id} owner build is {owner_build!r}, "
            f"not {request.build_id}; retain the hold.",
        )
    status = approval.get("status")
    if status != "approved":
        return False, f"Approval {request.approval_id} status is {status!r}, not 'approved'; retain the hold."
    return (
        True,
        f"Confirmed approval {request.approval_id} for '{request.stage}' "
        f"on Release Orchestrator build {request.build_id} is approved.",
    )
