"""Step: `final_reminder` — the CCD-day final code-complete reminder EMAIL (Phase 1, P1-1).

The morning-of Code Complete Day reminder to the Android distribution list: "code
complete is TODAY; anything after this needs the hotfix cherry-pick process + EM
approval." It's the `update` variant of the same notice template Phase 0's `notice`
uses (which sends the CCD-7 `initial` variant a week earlier).

Sending email needs the WorkIQ MCP the engine can't reach, so this is an `external`
step: `build()` resolves the email deterministically and returns a
NeedsSkill(workiq_send_email) for the skill to send. Target recipients come from
`config/environment.yaml` (`@owner` in `test`, full DLs in `prod`).
"""
from __future__ import annotations
from dataclasses import dataclass

from orchestrator.step_context import StepContext

from orchestrator.outcomes import NeedsSkill, Blocked
from orchestrator import notifications as notif, schedule, status_email as SE
from steps.lib import templating as T
from steps.lib.context import release_ctx, resolve_recipients

ID = "final_reminder"
KIND = "external"
NAME = 'CCD final code-complete reminder (email)'
REQUIRED_TOOLS = ('workiq',)
REQUIRES_APPROVAL = False
NOTIFICATION = True

@dataclass(frozen=True)
class BuildParameters:
    variant: str | None = None

PARAMETERS = {"build": BuildParameters}

CONFIG = {
    "template": "templates/early-code-complete-notice.md",
    "variant": "update",                     # CCD-day reminder ("Today")
}

def _resolve_dl(context) -> list[str]:
    try:
        return context.services.assets.status_recipients()
    except ValueError as exc:
        if "was not supplied" not in str(exc):
            raise
        return notif.partner_recipients()

def build(context: StepContext[BuildParameters]):
    """Resolve the CCD-day reminder into a NeedsSkill(workiq_send_email) using the unified card."""
    variant = context.parameters.variant
    if not context.release.ccd:
        return Blocked("no CCD set for this release")
    ccd = schedule.parse_date(context.release.ccd)
    if ccd is None:
        return Blocked("invalid CCD for this release")

    cfg = CONFIG
    variant = variant or context.input("variant") or cfg.get("variant", "update")
    if not isinstance(variant, str):
        return Blocked("final reminder variant must be text")
    parsed = T.select_template(context.services.assets.template(cfg.get("template")), variant)
    if isinstance(parsed, dict) and "error" in parsed:
        return Blocked(parsed["error"])
    subject_tpl, body_tpl = parsed

    ctx = release_ctx(context)
    is_update = variant.casefold() == "update"
    today = is_update and context.clock.now().date() == ccd
    subject = T.fill(subject_tpl, ctx)
    body = T.fill(body_tpl, ctx)
    if not today:
        subject = subject.replace(" (Today)", f" ({ctx['ccd_date']})" if is_update else "")
        body = body.replace("**Today**", f"**{ctx['ccd_long']}**")

    live_dl = _resolve_dl(context)
    recipients, rnote, prefix = resolve_recipients(context, live_dl, group_key="partner_status")
    stage_mode = "ccd" if is_update else "preflight"
    composed = SE.compose(
        context.release,
        [],
        recipients,
        stage=stage_mode,
        ccd_today=today,
        ccd_long=ctx["ccd_long"],
    )
    subject_out = f"{prefix}{subject}" if prefix and not subject.startswith("[TEST") else subject
    note_prefix = "[test-redirect] " if prefix else ""

    return NeedsSkill(
        tool="workiq_send_email",
        payload={
            "to": recipients,
            "subject": subject_out,
            "body": composed["html"],
            "isHtml": True,
            "_plain_body": body,
        },
        record_as=ID,
        summary=f"Email the CCD-day code-complete reminder to {len(recipients)} recipient(s) ({rnote})",
        note=f"{note_prefix}sent to {', '.join(recipients) if recipients else '(no recipients)'}",
        outbound=True,
    )

KNOWLEDGE = {'summary': 'Email the Android DL that code complete is TODAY (Code Complete Day).',
 'what': 'Sends the Code Complete Day reminder email to the partner SDK release distribution list '
         'confirming that code complete is today and that any post-cutoff check-ins require the '
         'hotfix cherry-pick process plus EM approval.\n',
 'who': 'Sent automatically by Release Console on Code Complete Day (redirected only to your email in Test Profile).\n',
 'how': 'If delivery is blocked, send the Code Complete Day reminder manually to '
        'authsdkrelease@microsoft.com and androididentity@microsoft.com noting that code complete is today '
        'and post-CCD changes require cherry-pick approval, then mark this step completed manually.\n',
 'faqs': [{'q': 'How is this different from the Phase 0 notice?',
           'a': 'Phase 0 sends the early CCD-7 heads-up; Phase 1 sends the CCD-day "Code Complete is Today" reminder.'}]}
