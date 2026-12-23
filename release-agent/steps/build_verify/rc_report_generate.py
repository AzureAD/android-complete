# Copyright (c) Microsoft Corporation. All rights reserved.
"""Generate and persist the self-contained HTML RC verification report for in-app Console review.

Runs automatically once Phase-2 build/UI/telemetry evidence is captured, decoupled from email
delivery (`rc_report_notify`) so an Outlook/WorkIQ outage never blocks the release owner from
inspecting the report in the Release Console and deciding `rc_report_gate`.
"""
from __future__ import annotations

from datetime import datetime, timezone

from orchestrator.authority import OwnStepData
from orchestrator.evidence import StepData
from orchestrator.outcomes import Blocked, Done
from orchestrator.step_context import StepContext
from steps.build_verify import rc_report as R

EVIDENCE = (OwnStepData(),)
ID = "rc_report_generate"
KIND = "auto_step"
NAME = "Generate RC verification report"
REQUIRED_TOOLS = ()
EFFECT_MODE = "read_only"


def build(context: StepContext):
    try:
        composed = R.compose_full_rc_report(context)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        return Blocked(f"rc_report_generate: could not compose the RC report ({exc}).")

    rc_num = composed["rc"]
    try:
        abs_path, report_url = R.write_rc_report_file(
            context.release.release_id,
            rc_num,
            composed["standalone_html"],
        )
    except OSError as exc:
        return Blocked(f"rc_report_generate: could not save RC report HTML ({exc}).")

    rc_label = f"RC{rc_num}" if rc_num is not None else "RC"
    generated_at = datetime.now(timezone.utc).isoformat()
    report_link = {"name": f"View {rc_label} Verification Report", "url": report_url}
    links = [report_link, *composed["links"]]

    # Preserve per-RC report history in step data so Console modal can switch between RC1/RC2/...
    phase_id, _, step_id = (context.step_key or f"build_verify.{ID}").partition(".")
    prev_step = context.evidence.step(phase_id, step_id)
    prev_list = list(((prev_step.data or {}).get("rc_reports") or [])) if prev_step else []
    entry = {
        "rc": rc_num,
        "label": f"{rc_label} Verification Report",
        "subject": composed["subject"],
        "path": abs_path,
        "url": report_url,
        "generated_at": generated_at,
        "content_sha256": composed["lineage"]["content_sha256"],
    }
    rc_reports = [r for r in prev_list if isinstance(r, dict) and r.get("rc") != rc_num]
    rc_reports.insert(0, entry)

    failure_owners = {}
    for item in ((composed.get("model") or {}).get("ui_evidence") or {}).get("failures") or []:
        if not isinstance(item, dict):
            continue
        cid = item.get("case_id")
        owner = item.get("owner")
        if cid and isinstance(owner, dict) and (owner.get("email") or owner.get("name")):
            failure_owners[str(cid)] = {
                "name": str(owner.get("name") or "").strip(),
                "email": str(owner.get("email") or "").strip(),
            }

    return Done(
        f"{rc_label} verification report generated and ready in Release Console",
        links=links,
        updates=(StepData({
            "rc": rc_num,
            "subject": composed["subject"],
            "report_path": abs_path,
            "report_url": report_url,
            "generated_at": generated_at,
            "report_lineage": composed["lineage"],
            "gate_preconditions": composed["matches"],
            "rc_reports": rc_reports,
            "failure_owners": failure_owners,
        }),),
    )


def evict_evidence(state) -> None:
    from steps.build_verify._common import prune_empty_rc_tail
    pr = getattr(state, "pipeline_runs", None)
    rcs = pr.get("rcs") if isinstance(pr, dict) else None
    if isinstance(rcs, list) and rcs and isinstance(rcs[-1], dict):
        rcs[-1].pop("ui_evidence", None)
        prune_empty_rc_tail(state)


KNOWLEDGE = {
    "summary": "Generate and save the consolidated HTML RC verification report for in-app review.",
    "what": (
        "Composes the consolidated HTML RC verification report (MRWP ECS, MRWP Local, "
        "Authenticator ECS, Kusto telemetry summary, failure triage, and direct pipeline run "
        "links) and saves it locally so you can inspect it directly inside Release Console.\n"
    ),
    "who": "Generated automatically by Release Console once all Phase 2 checks and telemetry complete.\n",
    "where": ["In-app RC Verification Report viewer in Release Console (saved under ~/android-release-reports/)."],
    "how": (
        "Click **View RC Report** on this step or on the RC Quality Gate to inspect the full HTML report "
        "inside Release Console (including an RC switcher if multiple RCs were run). "
        "Email delivery is handled separately by `rc_report_notify` so an email outage never blocks review.\n"
    ),
    "faqs": [
        {
            "q": "Why is this separate from `rc_report_notify`?",
            "a": "Generating the HTML report is 100% local and deterministic. Separating it from email "
                 "delivery means you can always review the RC report in Release Console and decide "
                 "`rc_report_gate` even if Outlook/WorkIQ delivery is unavailable.",
        },
        {
            "q": "Where are generated RC reports stored?",
            "a": "Saved under `~/android-release-reports/<release_id>-rc<N>-verification-report.html` "
                 "(outside the git repo) and served safely inside Release Console.",
        },
    ],
}
