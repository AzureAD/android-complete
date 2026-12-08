"""Email the rich HTML RC verification report directly from captured Phase-2 evidence.

Composes the RC verification report directly from captured Phase-2 pipeline evidence without
any SharePoint upload step. Confirmed delivery stores report_lineage and gate_preconditions
in this step's data; quality recommendations never auto-approve or veto the human gate.
"""
from __future__ import annotations

from orchestrator.delivery import fingerprint
from orchestrator.outcomes import NeedsSkill, Blocked
from orchestrator.step_context import StepContext
from steps.build_verify import rc_report as R, _rc_report_rendering as H

ID = "rc_report_notify"
KIND = "external"
NAME = 'Send RC verification report to release owner'
REQUIRED_TOOLS = ('workiq',)
REQUIRES_APPROVAL = False
NOTIFICATION = True


def _auth_summary(model: dict, auth: dict) -> str:
    summary = H.auth_leg_summary(model, auth)
    label = "pass" if auth.get("verdict") == "clean" else "hold"
    worst = summary["worst"]
    detail = f"{worst[1]:.1f}% lowest-suite pass" if worst and worst[1] is not None else summary["headline"]
    return f"{label} ({detail})"


def build(context: StepContext):
    to = context.release.owner_email
    if not to:
        return Blocked("rc_report_notify: no release owner email on record.")
    try:
        composed = R.compose_full_rc_report(context)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        return Blocked(f"rc_report_notify: could not summarize the RC report ({exc}).")

    subject = composed["subject"]
    email_html = composed["email_html"]
    lineage = composed["lineage"]
    matches = composed["matches"]
    links = list(composed["links"])
    rc_num = composed["rc"]
    rc_label = f"RC{rc_num}" if rc_num is not None else "RC"

    # Reuse report file from rc_report_generate if present, otherwise persist a local copy too
    gen_step = context.evidence.step("build_verify", "rc_report_generate")
    gen_data = (gen_step.data or {}) if gen_step else {}
    report_path = gen_data.get("report_path") if gen_data.get("rc") == rc_num else None
    report_url = gen_data.get("report_url") if gen_data.get("rc") == rc_num else None
    if not report_path:
        try:
            report_path, report_url = R.write_rc_report_file(
                context.release.release_id, rc_num, composed["standalone_html"]
            )
        except OSError:
            report_path, report_url = None, None
    if report_url:
        links = [{"name": f"View {rc_label} Verification Report", "url": report_url}, *links]

    step_data = {"report_lineage": lineage, "gate_preconditions": matches, "rc": rc_num}
    if report_path:
        step_data["report_path"] = report_path
    if report_url:
        step_data["report_url"] = report_url

    completion = {
        "kind": "step",
        "record_as": ID,
        "status": "pass",
        "note": f"HTML RC verification report emailed to {to}",
        "links": links,
        "data": step_data,
    }
    return NeedsSkill(
        tool="workiq_send_email",
        payload={
            "to": [to],
            "subject": subject,
            "body": email_html,
            "isHtml": True,
        },
        record_as=ID,
        summary=f"Email the full HTML RC verification report to {to}",
        note=completion["note"],
        outbound=True,
        notification={
            "checkpoint": fingerprint({"lineage": lineage}),
            "state_matches": matches,
            "completion": completion,
        },
    )

def evict_evidence(state) -> None:
    from steps.build_verify._common import prune_empty_rc_tail
    pr = getattr(state, "pipeline_runs", None)
    rcs = pr.get("rcs") if isinstance(pr, dict) else None
    if isinstance(rcs, list) and rcs and isinstance(rcs[-1], dict):
        rcs[-1].pop("ui_evidence", None)
        prune_empty_rc_tail(state)


KNOWLEDGE = {'summary': 'Email the full HTML RC verification report to the release owner.',
 'what': 'This step emails the consolidated HTML RC verification report (MRWP ECS, MRWP Local, '
         'Authenticator ECS, Kusto telemetry summary, failure triage, and direct pipeline run '
         'links) to the release owner right after telemetry_verify completes.\n',
 'who': 'Sent automatically by Release Console to the release owner via email (personal summary, not a broad team post).\n',
 'where': ["The release owner's Outlook mailbox."],
 'how': 'If delivery is blocked, review the MRWP ECS, MRWP Local, Authenticator ECS, and Telemetry '
        'results directly from the Phase 2 cards in Release Console, then click **Rerun Step** or '
        'mark this step completed manually to proceed to the RC Quality Gate.\n',
 'faqs': [{'q': 'Who receives it?', 'a': 'The release owner on record, via Outlook email.'},
          {'q': 'Does sending the report approve the RC quality gate?',
           'a': 'No. It only confirms delivery of the RC report. The next step, '
                'build_verify.rc_report_gate, remains a separate owner decision.'}]}
