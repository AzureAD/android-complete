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


def state_bake_override_reason(state, bake_step_id: str | None) -> str | None:
    """Return a non-empty reason when `monitor.<bake_step_id>` was waived/manual, incomplete, or anomalous."""
    if not bake_step_id or state is None:
        return None
    key = f"monitor.{bake_step_id}"
    raw_steps = getattr(state, "steps", None) or {}
    rec = raw_steps.get(key)
    status = rec.get("status") if isinstance(rec, dict) else getattr(rec, "status", None)
    data = (rec.get("data") if isinstance(rec, dict) else getattr(rec, "data", None)) or {}
    attempts = getattr(state, "task_attempts", None) or {}
    att = attempts.get(key) if isinstance(attempts, dict) else None
    mode = att.get("mode") if isinstance(att, dict) else None
    if status == "skipped" or mode == "skip":
        return f"prerequisite {key} was skipped without completing its bake"
    if mode == "manual":
        return f"prerequisite {key} was marked completed manually"
    if isinstance(data, dict) and data:
        anoms = data.get("anomalies") or []
        if (isinstance(anoms, (list, tuple)) and len(anoms) > 0) or str(data.get("verdict") or "").lower() == "anomaly":
            return f"prerequisite {key} recorded active rollout anomalies"
        elapsed = data.get("elapsed_business_days")
        req = data.get("required_business_days")
        if (
            isinstance(elapsed, (int, float))
            and not isinstance(elapsed, bool)
            and isinstance(req, (int, float))
            and not isinstance(req, bool)
            and elapsed < req
        ):
            return f"prerequisite {key} elapsed {elapsed}/{req} required business days"
    return None


def _context_bake_override_reason(context: StepContext, bake_step_id: str | None) -> str | None:
    if not bake_step_id:
        return None
    try:
        rec = context.evidence.step("monitor", bake_step_id)
    except Exception:  # noqa: BLE001
        return None
    status = getattr(rec, "status", None)
    if status == "skipped":
        return f"prerequisite monitor.{bake_step_id} was skipped without completing its bake"
    if str(getattr(rec, "note", "") or "").startswith("Owner-attested manual completion"):
        return f"prerequisite monitor.{bake_step_id} was marked completed manually"
    data = rec.data if isinstance(getattr(rec, "data", None), dict) else {}
    if data:
        anoms = data.get("anomalies") or []
        if (isinstance(anoms, (list, tuple)) and len(anoms) > 0) or str(data.get("verdict") or "").lower() == "anomaly":
            return f"prerequisite monitor.{bake_step_id} recorded active rollout anomalies"
        elapsed = data.get("elapsed_business_days")
        req = data.get("required_business_days")
        if (
            isinstance(elapsed, (int, float))
            and not isinstance(elapsed, bool)
            and isinstance(req, (int, float))
            and not isinstance(req, bool)
            and elapsed < req
        ):
            return f"prerequisite monitor.{bake_step_id} elapsed {elapsed}/{req} required business days"
    return None


def check_friday_policy(
    context: StepContext,
    value: str | None,
    *,
    allow_friday: bool,
    previous_bake_step: str | None = None,
    now=None,
) -> str | None:
    """Enforce Phase-5.2 Friday progression policy AND clean-bake prerequisite policy.

    - `allow_friday=False` (`prod_5`, `prod_25`): Friday starts require manager approval
      via `--manager-approved-by`.
    - `allow_friday=True` (`prod_50`, `prod_100`): progression is allowed on Fridays once
      the release has already reached 25%.
    - Any ring promotion whose prerequisite `monitor.<previous_bake_step>` was skipped,
      completed manually, or recorded active anomalies requires `--manager-approved-by`.
    """
    approver = str(value or "").strip()
    bake_issue = _context_bake_override_reason(context, previous_bake_step)
    is_friday = (now or context.clock.now()).weekday() == 4
    needs_friday_override = (not allow_friday) and is_friday

    if bake_issue and not approver:
        raise ValueError(
            f"Cannot promote to the next production ring because {bake_issue}. "
            "Resolve the bake issue first, or obtain manager approval and supply --manager-approved-by <approver>."
        )
    if needs_friday_override and not approver:
        raise ValueError(
            "Release progression below 25% cannot start on Friday. Keep this step held, "
            "or obtain manager approval and attest to Release Orchestrator who approved the Friday override."
        )
    if approver and not bake_issue and not needs_friday_override and not allow_friday:
        raise ValueError("Manager override evidence is accepted only for a Friday start or bake-anomaly/waiver override.")
    return approver or None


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
        return check_friday_policy(
            context,
            value,
            allow_friday=allow_friday,
            previous_bake_step=previous_bake_step,
            now=now,
        )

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


def make_promote_knowledge(
    *,
    ring_label: str,
    stage_id: str,
    prev_bake_step: str,
    prereq_summary: str,
    allow_friday: bool,
    extra_note: str = "",
) -> dict[str, Any]:
    """Build aligned Task Guide & Halt/Hotfix references for Phase-6 `prod_*_play_store` steps."""
    friday_rule = (
        "Allowed on Fridays (release is already ≥ 25%)."
        if allow_friday
        else "Monday–Thursday by default; Friday promotions below 25% require recording an approving manager's alias in **Manager Approval**."
    )
    extra_line = f" {extra_note}" if extra_note else ""
    return {
        "summary": f"Promote to {ring_label} (`{stage_id}`) with release-owner approval.",
        "what": (
            f"Promotes the pinned `AndroidBuildRelease` (397224) release to **{ring_label}** in Google Play "
            f"after `{prev_bake_step}` clears {prereq_summary}.{extra_line} {friday_rule}\n"
        ),
        "who": f"Release Owner — verify the **📊 Rollout Report** and stage preview, then click **Approve & Execute**. {friday_rule}\n",
        "where": [
            f"Pipeline: `msazure/One` `AndroidBuildRelease` (def `397224`, stage `{stage_id}`)",
            "Pre-advancement check: **📊 Rollout Report** sub-tab (Play Vitals, 13 Auth MVs, Broker MVs, IcMs, App Center)",
        ],
        "how": (
            "**Pre-advancement checklist (verify all before approving):**\n"
            f"1. Open **📊 Rollout Report** to confirm `{prev_bake_step}` met 2 business days, adoption target, "
            "clean crash/ANR rates vs. baseline, and zero release-attributed IcMs (optionally click **✨ Run AI Deep-Dive** "
            "or run `/release-monitoring-report` from **✨ AI Assistance**).\n"
            "2. Confirm no hotfix evaluation or halt is in progress.\n"
            "3. Click **Preview** to verify the pinned `397224` build and embedded bake scorecard, then click **Approve & Execute**.\n\n"
            "**Need to halt or hotfix instead?** Do **not** promote — halt the active rollout directly in **Google Play Console** "
            "(*Releases → Halt rollout*), click **⏸ Halt** in Release Console's top header, notify **Android Core Team** + "
            "`MAuthenticatorRel@microsoft.com` (`[HALTED]`) within 30 minutes, and follow the Hotfix Guide to cherry-pick & rebuild `355246`.\n"
        ),
        "links": [
            {
                "name": "Auth App Hotfix & Deployment Troubleshooting Guide",
                "url": "https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/microsoft-authenticator/microsoft-authenticator/android/onboarding-to-android-and-authenticator/authappdeploymenttroubleshooting",
            },
            {
                "name": "Broker Libraries Cherry-Pick / Hotfix Guide",
                "url": "https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android/android-auth-libraries/releases/internal-release-checklist/cherry-pick-process-for-broker-libraries",
            },
            {"name": "Google Play Console Dashboard", "url": coords.link("play_console")},
        ],
        "faqs": [
            {
                "q": "Can I promote on a Friday?",
                "a": (
                    "Yes — promotions at 50% and 100% are allowed on Fridays because the release has already stabilized at ≥25%."
                    if allow_friday
                    else "Not without manager approval. Starting or promoting below 25% on Friday requires entering the approving manager's alias in **Manager Approval**."
                ),
            },
            {
                "q": "What if a P0/P1 regression appears right before or after promoting?",
                "a": "Halt immediately in Google Play Console (halt first, notify after), pause Release Console via the header `⏸ Halt` button, notify Android Core Team + `MAuthenticatorRel@microsoft.com` within 30 minutes, and follow the Hotfix Guide to rebuild `355246` and re-pin `rollout_start.identify_auth_build`.",
            },
        ],
    }
