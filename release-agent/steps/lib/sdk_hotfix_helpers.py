# Copyright (c) Microsoft Corporation. All rights reserved.
"""Shared read/gate/MRWP helpers for `steps/sdk_hotfix_*` (IdentityDivision/Engineering #3033)."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from orchestrator.outcomes import Blocked, Done, InProgress, NeedsHuman
from orchestrator.evidence import StepData
from orchestrator.step_context import MISSING, StepContext, thaw
from steps.finalize._orchestrator_gate import (
    approval_matches_stage,
    prepare_expected_approval,
    reconcile_expected_approval,
)
from tools import pipelines as P

SDK_HOTFIX_GATE_CONFIG = {
    "org": P.ENGINEERING_ORG,
    "project": P.ENGINEERING_PROJECT,
    "pipeline_ref": P.SDK_HOTFIX_PIPELINE_YAML_URL,
}

_REPO_META = {
    "common": {
        "label": "Common",
        "web": "https://github.com/AzureAD/microsoft-authentication-library-common-for-android",
        "gh_repo": "AzureAD/microsoft-authentication-library-common-for-android",
    },
    "msal": {
        "label": "MSAL",
        "web": "https://github.com/AzureAD/microsoft-authentication-library-for-android",
        "gh_repo": "AzureAD/microsoft-authentication-library-for-android",
    },
    "broker": {
        "label": "Broker",
        "web": "https://msft.ghe.com/security/ad-accounts-for-android",
        "gh_repo": "msft.ghe.com/security/ad-accounts-for-android",
    },
}


def pinned_sdk_run_id(context: StepContext) -> str | None:
    """Resolve the pinned #3033 build ID from input override, step data, pipeline_runs, or state.hotfix."""
    inj = context.input("run_id", MISSING)
    if inj is not MISSING and str(inj or "").strip():
        return str(inj).strip()
    prep_data = thaw(context.evidence.step("sdk_hotfix_prep", "trigger_pipeline").data) or {}
    if prep_data.get("run_id"):
        return str(prep_data["run_id"]).strip()
    pr = thaw(getattr(context.evidence, "pipeline_runs", None)) or {}
    sdk_pr = pr.get("sdk_hotfix") if isinstance(pr, Mapping) else None
    if isinstance(sdk_pr, Mapping) and sdk_pr.get("run_id"):
        return str(sdk_pr["run_id"]).strip()
    hf = getattr(context.release, "hotfix", None) or {}
    if isinstance(hf, Mapping) and hf.get("sdk_hotfix_run_id"):
        return str(hf["sdk_hotfix_run_id"]).strip()
    return None


def patched_sdk_versions(context: StepContext) -> dict[str, str]:
    """Return `{repo_key: version}` for ONLY the patched SDK components (common/msal/broker)."""
    inj = context.input("versions", MISSING)
    src = inj if (inj is not MISSING and isinstance(inj, Mapping)) else (getattr(context.release, "versions", None) or {})
    out: dict[str, str] = {}
    for key in P.SDK_COMPONENT_ORDER:
        val = str(src.get(key) or "").strip()
        if val and val.lower() != "skip":
            out[key] = val
    return out


def sdk_hotfix_links(run_id: str | int | None = None) -> list[dict[str, str]]:
    links: list[dict[str, str]] = []
    if run_id:
        links.append({"name": f"SDK Hotfix #{run_id}", "url": P.sdk_hotfix_build_url(run_id)})
    links.append({"name": "Hot-fix Pipeline YAML", "url": P.SDK_HOTFIX_PIPELINE_YAML_URL})
    return links


def working_branch_links(versions: Mapping[str, str]) -> list[dict[str, str]]:
    links: list[dict[str, str]] = []
    for key in P.SDK_COMPONENT_ORDER:
        ver = versions.get(key)
        if not ver:
            continue
        meta = _REPO_META[key]
        links.append({
            "name": f"{meta['label']} working/release/{ver}",
            "url": f"{meta['web']}/tree/working/release/{ver}",
        })
    return links


def pending_sdk_approval(context: StepContext) -> tuple[bool, dict | None, str]:
    inj = context.input("approval", MISSING)
    if inj is not MISSING:
        return (True, thaw(inj), "")
    rid = pinned_sdk_run_id(context)
    if not rid:
        return (True, None, "no SDK hotfix run_id pinned yet")
    return P.find_sdk_hotfix_pending_approval(rid)


def sdk_stage_state(context: StepContext, stage_id: str) -> tuple[bool, dict | None, str]:
    inj = context.input("stage_state", MISSING)
    if inj is not MISSING:
        return (True, thaw(inj), "")
    rid = pinned_sdk_run_id(context)
    if not rid:
        return (True, None, "no SDK hotfix run_id pinned yet")
    return P.sdk_hotfix_stage_state(rid, stage_id)


def build_sdk_gate(
    context: StepContext,
    *,
    step_id: str,
    stage_id: str,
    stage_label: str,
    consequences: str,
) -> Done | Blocked | NeedsHuman:
    """Shared read-only gate check for the 3 `Android Auth Client` gates on #3033."""
    run_id = pinned_sdk_run_id(context)
    links = sdk_hotfix_links(run_id)
    approval_ok, info, approval_detail = pending_sdk_approval(context)
    if approval_ok and info and approval_matches_stage(info, stage_id, stage_label):
        return NeedsHuman(
            f"SDK Hotfix build #{info['build_id']} is parked at '{stage_label}'. "
            f"APPROVING submits the ADO environment approval (`Android Auth Client`), after which "
            f"pipeline #3033 automatically {consequences}. Approve to proceed, or deny to hold.",
            attest=False,
        )
    if approval_ok and info:
        return NeedsHuman(
            f"SDK Hotfix build #{info['build_id']} is parked at '{info.get('stage')}', not '{stage_label}'. "
            f"This gate only approves '{stage_label}' and will not submit another stage.",
            attest=False,
        )

    stage_ok, st_info, stage_detail = sdk_stage_state(context, stage_id)
    if not stage_ok:
        return NeedsHuman(
            f"{step_id}: couldn't read approval ({approval_detail or 'none'}) or '{stage_label}' stage "
            f"({stage_detail}). Inspect SDK Hotfix #{run_id or '?'} and retry.",
            attest=False,
        )
    if st_info and str(st_info.get("state") or "").lower() == "completed":
        result = str(st_info.get("result") or "").lower()
        if result in ("succeeded", "succeededwithissues"):
            return Done(
                f"'{stage_label}' already completed successfully on SDK Hotfix #{st_info.get('build_id') or run_id}.",
                links=links,
            )
        return Blocked(
            f"'{stage_label}' completed with result {st_info.get('result')!r} on SDK Hotfix "
            f"#{st_info.get('build_id') or run_id}; investigate before continuing.",
            links=links,
        )
    if not approval_ok:
        return NeedsHuman(
            f"{step_id}: couldn't read pending approval ({approval_detail}). Inspect SDK Hotfix #{run_id or '?'} and retry.",
            attest=False,
        )
    st_label = str((st_info or {}).get("state") or "not reached")
    return NeedsHuman(
        f"'{stage_label}' gate is not parked yet on SDK Hotfix #{run_id or '?'} (stage state: {st_label}). "
        "Retry once pipeline #3033 reaches this approval.",
        attest=False,
    )


def prepare_sdk_gate(
    context: StepContext,
    *,
    stage_id: str,
    stage_label: str,
    default_comment: str,
):
    return prepare_expected_approval(
        context,
        pending=pending_sdk_approval,
        config=SDK_HOTFIX_GATE_CONFIG,
        expected_stage=stage_label,
        expected_stage_id=stage_id,
        comment=context.parameters.comment,
        default_comment=default_comment,
    )


def reconcile_sdk_gate(context: StepContext, *, stage_label: str):
    return reconcile_expected_approval(context, expected_stage=stage_label)


def check_sdk_mrwp_provider(context: StepContext, provider: str) -> Done | Blocked | InProgress:
    """Poll `HF<N>-ECS` or `HF<N>-Local` MRWP (def 2519) triggered by #3033 Stage 4."""
    prov = "ECS" if provider.upper() == "ECS" else "Local"
    step_id = f"mrwp_{prov.lower()}"
    run_id = pinned_sdk_run_id(context)
    if not run_id:
        return Blocked(f"{step_id}: no SDK Hotfix #3033 build ID pinned — complete `sdk_hotfix_prep.trigger_pipeline` first.")

    inj_build = context.input("mrwp_build", MISSING)
    inj_summary = context.input("test_summary", MISSING)
    if inj_build is not MISSING:
        mrwp_id = str((inj_build or {}).get("id") or "injected")
        rc_num = (inj_build or {}).get("rc") or 1
        status_info = dict(inj_build) if isinstance(inj_build, Mapping) else {}
        mrwp_url = f"{P.ENGINEERING_ORG.rstrip('/')}/{P.ENGINEERING_PROJECT}/_build/results?buildId={mrwp_id}&view=results"
        ok_b, b_detail = True, ""
    else:
        ok_h, hf_build, h_detail = P.find_sdk_hotfix_run(run_id)
        if not ok_h or not hf_build:
            return Blocked(f"{step_id}: couldn't read SDK Hotfix #{run_id} ({h_detail or 'not found'}).")
        ok_m, m_ids, m_detail, _src = P.sdk_hotfix_mrwp_run_ids(hf_build)
        if not ok_m:
            return Blocked(f"{step_id}: couldn't resolve MRWP {prov} build ID ({m_detail}).", links=sdk_hotfix_links(run_id))
        if not m_ids or not m_ids.get(prov):
            return InProgress(
                f"Waiting for SDK Hotfix #{run_id} Stage 4 (`TriggerRCTesting`) to trigger MRWP {prov} (def {P.MRWP_DEF})…",
                links=sdk_hotfix_links(run_id),
                updates=(StepData({"sdk_hotfix_run_id": run_id, "provider": prov}),),
            )
        mrwp_id = str(m_ids[prov])
        rc_num = m_ids.get("rc") or 1
        mrwp_url = f"{P.ENGINEERING_ORG.rstrip('/')}/{P.ENGINEERING_PROJECT}/_build/results?buildId={mrwp_id}&view=results"
        ok_b, status_info, b_detail = P.get_build_status(P.ENGINEERING_ORG, P.ENGINEERING_PROJECT, mrwp_id)
        if not ok_b or not status_info:
            return Blocked(
                f"{step_id}: couldn't read MRWP {prov} #{mrwp_id} status ({b_detail}).",
                links=[{"name": f"MRWP {prov} #{mrwp_id}", "url": mrwp_url}, *sdk_hotfix_links(run_id)],
            )

    links = [
        {"name": f"MRWP HF{rc_num}-{prov} #{mrwp_id}", "url": mrwp_url},
        *sdk_hotfix_links(run_id),
    ]
    status = str(status_info.get("status") or "").lower()
    result = str(status_info.get("result") or "").lower()
    step_payload: dict[str, Any] = {
        "sdk_hotfix_run_id": run_id,
        "provider": prov,
        "build_id": mrwp_id,
        "url": mrwp_url,
        "rc": rc_num,
        "status": status,
        "result": result,
    }

    if status != "completed":
        # Inspect timeline for stuck ADO checkpoints / already-failed jobs when live.
        if inj_build is MISSING:
            ok_tl, recs, _ = P.get_timeline(P.ENGINEERING_ORG, P.ENGINEERING_PROJECT, mrwp_id)
            if ok_tl and recs:
                step_payload["timeline_health"] = P.inspect_in_flight_timeline(recs)
        return InProgress(
            f"MRWP HF{rc_num}-{prov} (#{mrwp_id}) is {status or 'inProgress'}…",
            links=links,
            updates=(StepData(step_payload),),
        )

    # Fetch test summary (injected or live)
    if inj_summary is not MISSING:
        ts_ok, ts_info = True, thaw(inj_summary)
    else:
        ts_ok, ts_info, _ = P.get_test_summary(P.ENGINEERING_ORG, P.ENGINEERING_PROJECT, mrwp_id)
    if ts_ok and isinstance(ts_info, Mapping):
        step_payload["test_summary"] = dict(ts_info)
        passed = ts_info.get("passed")
        total = ts_info.get("total")
        pct = ts_info.get("pass_rate_pct")
        rate_str = f" ({passed}/{total}, {pct:.1f}%)" if isinstance(pct, (int, float)) else ""
    else:
        rate_str = ""

    if result in ("succeeded", "succeededwithissues"):
        return Done(
            f"MRWP HF{rc_num}-{prov} (#{mrwp_id}) completed: {result}{rate_str}.",
            links=links,
            updates=(StepData(step_payload),),
        )
    return Blocked(
        f"MRWP HF{rc_num}-{prov} (#{mrwp_id}) completed with result '{result or 'failed'}'{rate_str}. "
        "Inspect failures; if fixes are pushed to `working/release/*`, re-run Stage 4 (`TriggerRCTesting`) on #3033.",
        links=links,
        updates=(StepData(step_payload),),
    )
