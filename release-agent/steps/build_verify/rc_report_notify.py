"""Post the RC verification summary and pipeline links directly from captured evidence.

Composes the RC summary directly from captured Phase-2 pipeline evidence without any
SharePoint upload step. Confirmed delivery stores report_lineage and gate_preconditions
in this step's data; quality recommendations never auto-approve or veto the human gate.
"""
from __future__ import annotations

from orchestrator.delivery import fingerprint
from orchestrator.outcomes import NeedsSkill, Blocked
from orchestrator.step_context import StepContext
from steps.build_verify import rc_report as R, _rc_report_rendering as H

ID = "rc_report_notify"
KIND = "scout"
NAME = 'Post RC verification report summary to Teams'
REQUIRED_TOOLS = ('microsoft_teams', 'workiq')
REQUIRES_APPROVAL = False
NOTIFICATION = True


def _auth_summary(model: dict, auth: dict) -> str:
    summary = H.auth_leg_summary(model, auth)
    label = "pass" if auth.get("verdict") == "clean" else "hold"
    worst = summary["worst"]
    detail = f"{worst[1]:.1f}% lowest-suite pass" if worst and worst[1] is not None else summary["headline"]
    return f"{label} ({detail})"


def build(context: StepContext):
    from html import escape
    to = context.release.owner_email
    if not to:
        return Blocked("rc_report_notify: no release owner email on record.")
    try:
        subject, html, _, model = R.rc_email(context)
        lineage = R.report_lineage(context, html)
        auth = R.auth_report_gate(model)
        ecs, local = (H.mrwp_leg_summary(model, provider) for provider in ("ECS", "Local"))
        links = R.rc_run_links(model)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        return Blocked(f"rc_report_notify: could not summarize the RC report ({exc}).")

    tv_step = context.evidence.step("build_verify", "telemetry_verify")
    tv_data = tv_step.data or {}
    if tv_data.get("version") and tv_data.get("rows") is not None:
        tv_line = f"Telemetry (Kusto): {tv_data['rows']} row(s) for APK {tv_data['version']}"
    elif tv_step.note:
        tv_line = f"Telemetry (Kusto): {tv_step.note}"
    else:
        tv_line = ""

    matches = list(lineage["source_matches"])
    runs_text = "\n".join(f"- [{item['name']}]({item['url']})" for item in links)

    # Embed stored AI diagnosis (or deterministic test-cluster brief) when RC suites have failures.
    diag_md = ""
    diag_html = ""
    gate_step = context.evidence.step("build_verify", "rc_report_gate")
    stored_diag = (gate_step.data or {}).get("ai_diagnosis") if gate_step else None
    if isinstance(stored_diag, dict) and stored_diag.get("headline"):
        from orchestrator import diagnosis as DIAG
        md_lines = DIAG.format_diagnosis_markdown(stored_diag, indent="")
        if md_lines:
            diag_md = "\n".join(md_lines) + "\n\n"
        diag_html = DIAG.format_diagnosis_html(stored_diag, title_prefix="RC Test Failure Triage")
    else:
        failures = ((model.get("ui_evidence") or {}).get("failures")) or []
        if failures:
            from types import SimpleNamespace
            from orchestrator import diagnosis as DIAG
            try:
                clusters = DIAG.collect_rc_test_clusters(
                    "",
                    context.release.release_id,
                    SimpleNamespace(pipeline_runs=context.evidence.pipeline_runs),
                )
                if clusters["total_failed_tests"] > 0:
                    det = DIAG.build_deterministic_brief({
                        "step": "build_verify.rc_report_gate",
                        "diagnosis_kind": "rc_test_failures",
                        "test_clusters": clusters,
                    })
                    md_lines = DIAG.format_diagnosis_markdown(det, indent="")
                    if md_lines:
                        diag_md = "\n".join(md_lines) + "\n\n"
                    diag_html = DIAG.format_diagnosis_html(det, title_prefix="RC Test Failure Triage")
            except Exception:
                pass

    message = (
        f"**Release {context.release.release_id} - RC verification summary**\n\n"
        f"Summary: MRWP ECS: {ecs['headline']}; MRWP Local: {local['headline']}; "
        f"Authenticator ECS: {_auth_summary(model, auth)}.\n"
        + (f"{tv_line}\n" if tv_line else "")
        + "\n"
        + diag_md
        + (f"Pipeline runs:\n{runs_text}\n\n" if runs_text else "")
        + "Full HTML RC verification report has also been emailed to you. "
        + "Review the results and decide `rc_report_gate` (`approve` or `deny`)."
    )
    tv_html = (
        f"<p style=\"font-family:Segoe UI,Arial,sans-serif;font-size:13px;color:#344054;\">"
        f"<b>{escape(tv_line)}</b></p>"
        if tv_line else ""
    )
    email_html = html + tv_html + diag_html
    completion = {
        "kind": "step",
        "record_as": ID,
        "status": "pass",
        "note": f"RC verification summary + HTML report sent to {to}",
        "links": links,
        "data": {"report_lineage": lineage, "gate_preconditions": matches},
    }
    return NeedsSkill(
        tool="m_send_teams_message",
        payload={
            "message": message,
            "_also_email": {
                "to": [to],
                "subject": subject,
                "body": email_html,
                "isHtml": True,
            },
        },
        record_as=ID,
        summary=f"Post the RC verification summary to Teams and email the full HTML report ({to})",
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


KNOWLEDGE = {'summary': 'Send the RC verification summary to Teams and email the full HTML RC report '
            'to the release owner.',
 'what': 'This step sends a concise Teams summary DM to the release owner with the '
         'consolidated RC verification summary (MRWP ECS, MRWP Local, and Authenticator ECS) '
         'plus direct pipeline run links, and emails the full HTML RC report directly after '
         'telemetry_verify completes.\n',
 'who': 'Python delivers both the Teams DM and HTML email directly via Copilot Agency MCP '
        'to state.owner_email. It is a personal owner notification, not a broad team post.\n',
 'where': ["The release owner's Teams self-chat / DM and mailbox."],
 'how': 'Run deliver-step --release <id> --phase build_verify --step rc_report_notify --json '
        '(or next --release <id> --deliver --json) so Python delivers both notifications '
        'silently via Copilot Agency MCP and records completion.\n',
 'faqs': [{'q': 'Why is the Teams message short?',
           'a': 'The Teams message gives the high-level gate status, failure clusters, and direct '
                'pipeline run links while the companion email carries the full HTML table.'},
          {'q': 'Who receives it?', 'a': 'The release owner on record, via Teams + Outlook email.'},
          {'q': 'Does posting the summary approve the RC quality gate?',
           'a': 'No. It only confirms delivery of the RC summary. The next step, '
                'build_verify.rc_report_gate, remains a separate owner decision.'}]}
