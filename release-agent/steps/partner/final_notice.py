# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `partner.final_notice` — automatically send the closing Microsoft Authenticator
Release Completion email once all Play Production & Partner Store approvals are confirmed."""
from __future__ import annotations

from types import SimpleNamespace

from orchestrator.outcomes import Blocked, NeedsSkill
from orchestrator.step_context import MISSING, StepContext, thaw

ID = "final_notice"
KIND = "auto_notify"
NAME = "Send closing Authenticator release completion email"
REQUIRED_TOOLS = ("workiq",)


class _ContextStateView:
    """Read-only adapter exposing `StepContext` fields to `auth_rollout_email.compose()`."""

    def __init__(self, context: StepContext):
        self._ctx = context
        rel = context.release
        self.release_id = rel.release_id
        self.target_month = rel.target_month
        self.timezone = rel.timezone
        self.owner_email = rel.owner_email
        self.owner_name = rel.owner_name
        self.versions = thaw(getattr(rel, "versions", None) or {})
        self.pipeline_runs = thaw(context.evidence.pipeline_runs or {})

    def get_step(self, phase: str, step: str):
        try:
            rec = self._ctx.evidence.step(phase, step)
            return SimpleNamespace(
                status=rec.status,
                completed_at=rec.completed_at,
                note=rec.note,
                links=list(rec.links or ()),
                data=thaw(rec.data or {}),
            )
        except Exception:  # noqa: BLE001
            return SimpleNamespace(status="pending", completed_at=None, note="", links=[], data={})


def build(context: StepContext):
    from orchestrator import auth_rollout_email as ARE, schedule

    try:
        to_list, cc_list, prefix, _, _ = ARE.resolve_auth_rollout_targets(
            owner_email=context.release.owner_email
        )
    except ValueError as exc:
        return Blocked(f"final_notice: {exc}")

    override = context.input("send_to", MISSING)
    if override is not MISSING and override:
        to_list = [str(override).strip()]
        cc_list = []

    if not to_list:
        return Blocked("final_notice: no recipients configured for `emails.auth_rollout` in environment.yaml.")

    tz = schedule.get_tz(getattr(context.release, "timezone", None))
    now_dt = context.clock.now()
    now_local = now_dt.astimezone(tz) if (tz and now_dt.tzinfo) else now_dt

    composed = ARE.compose(
        _ContextStateView(context),
        to=to_list,
        cc=cc_list,
        subject_prefix=prefix,
        tz=tz,
        now_local=now_local,
        final_closing=True,
    )
    payload: dict = {
        "to": composed["to"],
        "subject": composed["subject"],
        "body": composed["html"],
        "isHtml": True,
    }
    if composed["cc"]:
        payload["cc"] = composed["cc"]

    return NeedsSkill(
        tool="workiq_send_email",
        payload=payload,
        record_as=ID,
        summary=f"Send closing Authenticator release email to {', '.join(composed['to'])}",
        note="Closing Authenticator release completion email delivered.",
        outbound=True,
        notification={"completion": {"note": "Closing Authenticator release completion email delivered."}},
    )


KNOWLEDGE = {
    "summary": "Automatically send the final Authenticator release completion email once all partner stores are approved.",
    "what": (
        "Terminal Phase-7 step that triggers automatically right after you confirm `partner.approvals`. "
        "Renders the full 8-row Release Progression HTML card showing Google Play Production and Partner "
        "Stores (Samsung, China, Intune AOSP) complete, emails `MAuthenticatorRel@microsoft.com` (CC "
        "`windevxeng@microsoft.com` in Prod; `@owner` with `[TEST]` prefix in Test), and unlocks Phase 8 cleanup.\n"
    ),
    "who": "Sent automatically by Release Console via Copilot Agency Mail MCP.\n",
    "where": [
        "Prod Profile: `To: MAuthenticatorRel@microsoft.com`, `Cc: windevxeng@microsoft.com`",
        "Test Profile: `To: @owner` with `[TEST] ` subject prefix",
    ],
    "how": (
        "No action needed once `partner.approvals` is marked complete. If email delivery is blocked, "
        "send the closing release progression email manually from the **📣 Communications** tab and click "
        "**Mark Complete**.\n"
    ),
    "links": [
        {"name": "AOSPManagement nGMS Feed", "url": "https://msazure.visualstudio.com/DefaultCollection/One/_artifacts/feed/AOSPManagement"},
    ],
}
