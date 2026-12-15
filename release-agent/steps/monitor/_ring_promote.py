# Copyright (c) Microsoft Corporation. All rights reserved.
"""Shared Phase-6 owner-approved Production Play Store stage promoter (`prod_5_play_store`,
`prod_25_play_store`, `prod_50_play_store`, `prod_100_play_store`)."""
from __future__ import annotations

from dataclasses import dataclass

from orchestrator.outcomes import Blocked
from orchestrator.step_context import StepContext
from steps.rollout_start import release_stage
from tools.coordinates import coords


@dataclass(frozen=True)
class BuildParameters:
    manager_approved_by: str | None = None


def check_friday_policy(
    context: StepContext,
    value: str | None,
    *,
    allow_friday: bool,
    now=None,
) -> str | None:
    """Enforce Phase-5.2 Friday progression policy.

    - `allow_friday=False` (`prod_5`, `prod_25`): Friday starts require manager approval
      via `--manager-approved-by`.
    - `allow_friday=True` (`prod_50`, `prod_100`): progression is allowed on Fridays once
      the release has already reached 25%.
    """
    approver = str(value or "").strip()
    if allow_friday:
        return approver or None
    if (now or context.clock.now()).weekday() == 4:
        if not approver:
            raise ValueError(
                "Release progression below 25% cannot start on Friday. Keep this step held, "
                "or obtain manager approval and attest to Release Orchestrator who approved the Friday override."
            )
        return approver
    if approver:
        raise ValueError("Manager override evidence is accepted only for a Friday start.")
    return None


def _bake_scorecard(context: StepContext, bake_step_id: str) -> dict:
    try:
        rec = context.evidence.step("monitor", bake_step_id)
        data = rec.data if isinstance(rec.data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}
    if not data:
        return {}
    adoption = data.get("adoption") or {}
    icms = data.get("icms") or {}
    play = data.get("play_console") or {}
    return {
        "verdict": data.get("verdict"),
        "bake_business_days": (
            f"{data.get('elapsed_business_days')}/{data.get('required_business_days')}"
            if data.get("elapsed_business_days") is not None else None
        ),
        "adoption_pct": adoption.get("adoption_pct") if adoption.get("status") == "ok" else None,
        "min_adoption_pct": data.get("min_adoption_pct"),
        "blocking_icms": len(icms.get("blocking") or ()) if icms.get("status") == "ok" else None,
        "play_console_status": play.get("lifecycle_state") or play.get("status"),
        "play_anr_pct": play.get("user_perceived_anr_rate_pct"),
        "play_crash_pct": play.get("user_perceived_crash_rate_pct"),
        "anomalies": len(data.get("anomalies") or ()),
        "degraded_signals": len(data.get("degraded") or ()),
        "rollout_report_url": data.get("report_url"),
    }


def make_prod_promote_step(
    *,
    step_id: str,
    write_command: str,
    stage_id: str,
    stage_name: str,
    automation_label: str,
    previous_bake_step: str,
    previous_label: str,
    allow_friday: bool,
    extra_notes: str = "",
):
    """Return `(resolve_target, manager_approval, build)` for a Phase-6 Prod promotion step."""
    prev_ref = ("monitor", previous_bake_step)

    def _resolve(context: StepContext):
        return release_stage.resolve_pinned_target(
            context,
            stage_name=stage_name,
            stage_id=stage_id,
            previous_step_id=prev_ref,
            previous_label=previous_label,
            require_pin_in_resolve=True,
            for_step_id=step_id,
        )

    def _manager_approval(context: StepContext, value: str | None, *, now=None) -> str | None:
        return check_friday_policy(context, value, allow_friday=allow_friday, now=now)

    def _build(context: StepContext[BuildParameters]):
        try:
            approver = _manager_approval(context, context.parameters.manager_approved_by)
        except ValueError as exc:
            return Blocked(f"{step_id}: {exc}")
        command_args = f' --manager-approved-by "{approver}"' if approver else ""
        scorecard = _bake_scorecard(context, previous_bake_step)
        review_ctx = {
            "release_owner_approval_required": True,
            "allow_friday": allow_friday,
            "start_date": context.clock.now().date().isoformat(),
            "manager_approved_by": approver,
            "bake_scorecard": scorecard,
            "monitoring_links": {
                "play_console": coords.link("play_console"),
                "play_console_vitals": coords.link("play_console_vitals"),
                "appcenter_crashes": coords.link("appcenter_crashes"),
                "adx_auth_dashboard": coords.link("adx_auth_dashboard"),
                "adx_broker_dashboard": coords.link("adx_broker_dashboard"),
            },
            "deep_dive_hint": (
                "Optional: run `/release-monitoring-report` for a full Kusto + App Center "
                "version-over-version HTML health report before approving."
            ),
        }
        if extra_notes:
            review_ctx["notes"] = extra_notes
        return release_stage.build_pinned_stage_action(
            context,
            step_id=step_id,
            write_command=write_command,
            stage_name=stage_name,
            stage_id=stage_id,
            label=automation_label,
            previous_step_id=prev_ref,
            previous_label=previous_label,
            auto_approve=False,
            command_args=command_args,
            review_context=review_ctx,
        )

    return _resolve, _manager_approval, _build
