"""Step: `final_status_email` — send the CLOSING partner status email (Phase 4, finalize).

External step: `build()` composes the closing email (the Phase-4-complete snapshot) and returns
NeedsSkill(workiq_send_email); Python's Agency MCP delivery (`deliver-step` / `next --deliver`)
sends it silently and records completion.

Step defaults (`step_defaults` / offline scenarios):
  send_to : explicit recipient override (normally controlled by `emails.partner_status` in `config/environment.yaml`).
"""
from __future__ import annotations

from orchestrator.step_context import StepContext

from orchestrator.outcomes import NeedsSkill, Blocked
from orchestrator.step_context import MISSING

STATUS_EMAIL = True
ID = "final_status_email"
KIND = "external"
NAME = 'Send the closing partner status email'
REQUIRED_TOOLS = ('workiq',)
REQUIRES_APPROVAL = False
NOTIFICATION = True

def _sdk_changelogs(context) -> dict[str, list[dict]]:
    from orchestrator import status_email as SE

    injected = context.input("changelogs", MISSING)
    return SE.load_sdk_changelogs(
        getattr(context.release, "versions", None) or {},
        injected=injected if injected is not MISSING else None,
        repo_reader=context.services.repositories.repo_change_list,
        broker_reader=context.services.repositories.broker_change_list,
    )

def build(context: StepContext):
    from orchestrator import environment as env
    from steps.lib.context import resolve_recipients

    override = context.input("send_to", MISSING)
    if override is not MISSING and override:
        try:
            recipients, _rnote, prefix = resolve_recipients(context, None, group_key="partner_status")
        except ValueError as exc:
            return Blocked(f"final_status_email: {exc}")
    elif env.active_profile_name() != "prod":
        try:
            recipients, _rnote, prefix = resolve_recipients(context, None, group_key="partner_status")
        except ValueError as exc:
            return Blocked(f"final_status_email: {exc}")
    else:
        live_dl = context.services.assets.status_recipients()
        recipients, _rnote, prefix = resolve_recipients(context, live_dl, group_key="partner_status")
    if not recipients:
        return Blocked("final_status_email: no status-email recipients configured "
                       "(config/environment.yaml profiles.<active>.emails.partner_status).")

    changelogs = _sdk_changelogs(context)
    res = context.services.assets.status_email(
        recipients,
        changes=changelogs.get("broker") or [],
        changelogs=changelogs,
        stage="final",
    )
    subject = f"{prefix}{res['subject']}"
    month_year = res["model"].get("month_year", "")
    return NeedsSkill(
        tool="workiq_send_email",
        payload={
            "to": recipients,
            "subject": subject,
            "body": res["html"],
            "isHtml": True,
        },
        record_as=ID,
        summary=f"Send the CLOSING {month_year} status email to "
                f"{len(recipients)} recipient(s)",
        note="final status email (Phase 4 complete)",
        outbound=True,
        notification={"completion": {"note": "Closing partner status email delivered."}},
    )

KNOWLEDGE = {'summary': 'Send the closing partner status email when Phase 4 completes.',
 'what': 'Terminal Phase-4 step that sends the Phase-4-complete partner status email '
         'summarizing finalized versions, Maven publishing, and rollout readiness.\n',
 'who': 'Sent automatically by Release Console once the release announcement is posted '
        '(redirected only to your email in Test Profile; full partner DLs in Prod Profile).\n',
 'where': ['Recipients: authsdkrelease@microsoft.com, androididentity@microsoft.com (Prod Profile) '
           'or Release Owner only (Test Profile).'],
 'how': 'If delivery is blocked, send the closing release status email manually to '
        'authsdkrelease@microsoft.com and androididentity@microsoft.com with the final Common, MSAL, '
        'and Broker versions and Maven Central links, then mark this step completed manually.\n',
 'faqs': [{'q': 'How are recipients controlled between rehearsal and launch?',
           'a': 'Switch between TEST and PROD using the profile badge in the Release Console header.'}]}
