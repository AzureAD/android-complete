# Copyright (c) Microsoft Corporation. All rights reserved.
"""Shared Phase-6 ring bake monitoring builder (`bake_beta`, `bake_prod_5`, `bake_prod_25`,
`bake_prod_50`, `bake_prod_100`).

Each `bake_*` step is an automated read-only (`agent`, `LONG_RUNNING_IN_FLIGHT = True`,
`RECHECK_WHEN_BLOCKED = True`) gate that:
  1. Verifies the current ring's canonical YAML stage on pinned pipeline 397224 completed
     with `succeeded` and anchors the 2-business-day bake timer to `stage_finish_time`
     (converted to the release owner's timezone).
  2. Evaluates non-redundant rollout health signals on every drain tick:
     - Active Release IcM check (team 78848): any active Sev 0-2 or version-attributed IcM
       immediately transitions the step to `Blocked` (HOLD) with emergency halt instructions
       without waiting for the 2-business-day timer.
     - Google Play Console API (`tools/play_console.py`): checks track review status
       (`NOT_APPROVED` -> immediate HOLD) and user-perceived ANR rate (`>= 0.47%` -> immediate
       HOLD) via Azure Key Vault remote RS256 signing (`mobilebuildvault`).
     - Ring Eligible-Pool Adoption % (Kusto MV via `tools/rollout_signals.py`): for Prod 5%
       (>= 20%), Prod 25% (>= 15%), and Prod 50% (>= 15%), holds in `InProgress` after 2
       business days if adoption is still below threshold (`wait_in_flight`; owner can
       override with `complete-manually`).
"""
from __future__ import annotations

from typing import Any

from orchestrator import schedule
from orchestrator.evidence import StepData
from orchestrator.outcomes import Blocked, Done, InProgress
from orchestrator.step_context import MISSING, StepContext
from steps.rollout_start import release_stage
from tools import play_console as PC
from tools import rollout_signals as RS
from tools.coordinates import coords

POLL_STAGE_RUNNING_MIN = 10
POLL_BAKE_MIN = 120


def _monitoring_links(run_url: str | None, stage_name: str) -> list[dict[str, str]]:
    links: list[dict[str, str]] = []
    if run_url:
        links.append({"name": f"{stage_name} run", "url": run_url})
    for label, key in (
        ("Google Play Console", "play_console"),
        ("App Center Crashes", "appcenter_crashes"),
        ("ADX Auth Dashboard", "adx_auth_dashboard"),
        ("ADX Broker Dashboard", "adx_broker_dashboard"),
    ):
        try:
            url = coords.link(key)
        except KeyError:
            url = None
        if url:
            links.append({"name": label, "url": url})
    return links


def _app_version(context: StepContext) -> str | None:
    final = (context.evidence.pipeline_runs or {}).get("final_auth") or {}
    ver = str(final.get("authenticator_version") or "").strip()
    return ver or None


def _broker_version(context: StepContext) -> str | None:
    versions = getattr(context.release, "versions", None) or {}
    ver = str(versions.get("broker") or "").strip()
    return ver or None


def _anchor_start_date(context: StepContext, info: dict[str, Any], previous_step_ref: tuple[str, str]):
    """Resolve the owner-local date when the ring started baking."""
    tz = schedule.get_tz(getattr(context.release, "timezone", None))
    for raw in (info.get("stage_finish_time"), info.get("stage_start_time")):
        dt = schedule.parse_iso_utc(raw)
        if dt is not None:
            return (dt.astimezone(tz) if tz else dt).date(), str(raw)
    try:
        prev = context.evidence.step(previous_step_ref[0], previous_step_ref[1])
        dt = schedule.parse_iso_utc(prev.completed_at)
        if dt is not None:
            return (dt.astimezone(tz) if tz else dt).date(), str(prev.completed_at)
    except Exception:  # noqa: BLE001
        pass
    now = context.clock.now()
    local_now = now.astimezone(tz) if (tz and now.tzinfo) else now
    return local_now.date(), local_now.isoformat()


def _agency_or_rest_kusto_query(
    cluster_uri: str,
    database: str,
    kql: str,
    *,
    timeout: int = 60,
) -> tuple[bool, list[dict[str, Any]], str]:
    """Execute one read-only KQL query via Copilot Agency primary, falling back to `az` REST."""
    from orchestrator import agency_mcp
    try:
        rows = agency_mcp.query_kusto(cluster_uri, database, kql, timeout=timeout)
        return (True, rows, "")
    except agency_mcp.AgencyTransportUnavailableError:
        return RS._kusto_rest_query(cluster_uri, database, kql, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return (False, [], str(exc))


def _eval_icms(context: StepContext, app_ver: str | None, broker_ver: str | None) -> dict[str, Any]:
    injected = context.input("icms", MISSING)
    if injected is not MISSING and isinstance(injected, dict):
        return dict(injected)
    from orchestrator import agency_mcp
    return RS.query_active_release_icms(
        app_ver, broker_version=broker_ver, mcp_caller=agency_mcp.call_mcp_tool
    )


def _eval_play(context: StepContext, track: str, app_ver: str | None) -> dict[str, Any]:
    injected = context.input("play", MISSING)
    if injected is not MISSING and isinstance(injected, dict):
        return dict(injected)
    return PC.collect_play_signals(track, version_name=app_ver)


def _eval_adoption(
    context: StepContext,
    app_ver: str | None,
    ring_pct: float | None,
) -> dict[str, Any] | None:
    if ring_pct is None:
        return None
    injected = context.input("adoption", MISSING)
    if injected is not MISSING and isinstance(injected, dict):
        return dict(injected)
    if not app_ver:
        return {"status": "unavailable", "detail": "Authenticator version not recorded in pipeline_runs.final_auth"}
    return RS.query_adoption_ratio(app_ver, ring_pct, query_fn=_agency_or_rest_kusto_query)


def _format_pulse_summary(
    *,
    elapsed_days: int,
    required_days: int,
    adoption: dict[str, Any] | None,
    min_adoption_pct: float | None,
    icms: dict[str, Any],
    play: dict[str, Any],
) -> str:
    parts = [f"bake {elapsed_days}/{required_days} biz day(s)"]
    if adoption and adoption.get("status") == "ok":
        pct = adoption.get("adoption_pct")
        if min_adoption_pct is not None:
            parts.append(f"adoption {pct}%/{min_adoption_pct:.0f}% eligible pool")
        else:
            parts.append(f"adoption {pct}% eligible pool")
    elif min_adoption_pct is not None and adoption:
        parts.append(f"adoption unavailable ({adoption.get('detail') or 'Kusto'})")
    if icms.get("status") == "ok":
        parts.append(f"{len(icms.get('blocking') or ())} blocking IcM(s)")
    else:
        parts.append("IcM check unavailable")
    p_status = play.get("status")
    if p_status == "ok":
        st = play.get("lifecycle_state") or "unknown"
        anr = play.get("user_perceived_anr_rate_pct")
        anr_txt = f", ANR {anr}%" if anr is not None else ""
        parts.append(f"Play: {st}{anr_txt}")
    elif p_status in ("not_configured", "permission_pending", "error"):
        parts.append("Play: unavailable (check VPN / Key Vault access)")
    return " · ".join(parts)


def build_ring_bake(
    context: StepContext,
    *,
    step_id: str,
    stage_id: str,
    stage_name: str,
    previous_step: tuple[str, str],
    previous_label: str,
    play_track: str,
    ring_pct: float | None = None,
    min_adoption_pct: float | None = None,
    required_biz_days: int | None = None,
):
    fail = context.input("fail", MISSING)
    if fail is not MISSING:
        return Blocked(f"{step_id}: {fail}")

    req_days = int(
        required_biz_days
        if required_biz_days is not None
        else coords.monitoring("bake_business_days")
    )
    ok, info, detail = release_stage.resolve_pinned_target(
        context,
        stage_name=stage_name,
        stage_id=stage_id,
        previous_step_id=previous_step,
        previous_label=previous_label,
        for_step_id=step_id,
    )
    if not ok:
        hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
        return Blocked(f"{step_id}: couldn't inspect pipeline 397224 ({detail}){hint}.")
    if not info:
        return Blocked(
            f"{step_id}: couldn't locate pipeline-397224 stage '{stage_id}' ({detail})."
        )

    build_id = info.get("build_id")
    state = str(info.get("stage_state") or "").lower()
    result = str(info.get("stage_result") or "").lower()
    links = _monitoring_links(info.get("url"), stage_name)
    app_ver = _app_version(context)
    broker_ver = _broker_version(context)

    if state != "completed":
        step_update = StepData({
            "checked_at": context.clock.iso(),
            "build_id": str(build_id) if build_id is not None else None,
            "stage_id": stage_id,
            "stage_state": info.get("stage_state"),
            "stage_result": info.get("stage_result"),
        })
        return InProgress(
            f"{step_id}: '{stage_name}' ({stage_id}) on build {build_id} is "
            f"{info.get('stage_state') or 'in progress'} — waiting for pipeline stage to finish "
            "before starting the 2-business-day bake timer.",
            poll_in_min=POLL_STAGE_RUNNING_MIN,
            links=links,
            updates=(step_update,),
        )

    if result not in ("succeeded", "succeededwithissues"):
        step_update = StepData({
            "checked_at": context.clock.iso(),
            "build_id": str(build_id) if build_id is not None else None,
            "stage_id": stage_id,
            "stage_state": info.get("stage_state"),
            "stage_result": info.get("stage_result"),
        })
        return Blocked(
            f"{step_id}: '{stage_name}' ({stage_id}) finished with result={info.get('stage_result')!r} "
            f"on build {build_id}. Fix or re-run the stage in pipeline 397224.",
            links=links,
            updates=(step_update,),
        )

    tz = schedule.get_tz(getattr(context.release, "timezone", None))
    now_dt = context.clock.now()
    local_today = (now_dt.astimezone(tz) if (tz and now_dt.tzinfo) else now_dt).date()
    start_date, start_iso = _anchor_start_date(context, info, previous_step)
    elapsed_days = max(0, schedule.business_days_until(start_date, local_today))

    icms = _eval_icms(context, app_ver, broker_ver)
    play = _eval_play(context, play_track, app_ver)
    adoption = _eval_adoption(context, app_ver, ring_pct)

    scorecard = {
        "checked_at": context.clock.iso(),
        "build_id": str(build_id) if build_id is not None else None,
        "stage_id": stage_id,
        "stage_name": stage_name,
        "app_version": app_ver,
        "bake_started_at": start_iso,
        "bake_start_date": start_date.isoformat(),
        "elapsed_business_days": elapsed_days,
        "required_business_days": req_days,
        "ring_pct": ring_pct,
        "min_adoption_pct": min_adoption_pct,
        "adoption": adoption,
        "icms": icms,
        "play_console": play,
    }
    step_update = StepData(scorecard)
    pulse = _format_pulse_summary(
        elapsed_days=elapsed_days,
        required_days=req_days,
        adoption=adoption,
        min_adoption_pct=min_adoption_pct,
        icms=icms,
        play=play,
    )

    # --- Early HOLD checks (fire immediately even before 2 business days elapse) ---
    blocking_icms = icms.get("blocking") or []
    if blocking_icms:
        icm_links = [
            {"name": f"IcM #{c.get('id')} (Sev{c.get('severity')})", "url": str(c["url"])}
            for c in blocking_icms[:5]
            if c.get("url")
        ]
        sample = "; ".join(
            f"IcM #{c.get('id')} (Sev{c.get('severity')}): {c.get('title')}"
            for c in blocking_icms[:3]
        )
        return Blocked(
            f"{step_id}: HOLD — {len(blocking_icms)} active blocking IcM(s) detected during "
            f"{stage_name} bake ({sample}). Evaluate halting the rollout in Google Play Console "
            "and run `/release-monitoring-report` before widening.",
            links=[*icm_links, *links],
            updates=(step_update,),
        )

    anr_limit = float(coords.monitoring("anr_bad_behavior_pct"))
    if play.get("status") == "ok":
        if play.get("lifecycle_state") == "RELEASE_LIFECYCLE_STATE_NOT_APPROVED":
            return Blocked(
                f"{step_id}: HOLD — Google Play Console rejected '{play.get('release_name') or app_ver}' "
                f"on track '{play_track}' (RELEASE_LIFECYCLE_STATE_NOT_APPROVED). Inspect Play Console.",
                links=links,
                updates=(step_update,),
            )
        anr = play.get("user_perceived_anr_rate_pct")
        if anr is not None and float(anr) >= anr_limit:
            return Blocked(
                f"{step_id}: HOLD — Play Console user-perceived ANR rate is {anr}% "
                f"(>= {anr_limit}% bad-behavior threshold). Evaluate halting in Play Console "
                "and run `/release-monitoring-report`.",
                links=links,
                updates=(step_update,),
            )

    # --- Bake duration gate ---
    if elapsed_days < req_days:
        return InProgress(
            f"{step_id}: {stage_name} baking ({pulse}).",
            poll_in_min=POLL_BAKE_MIN,
            links=links,
            updates=(step_update,),
        )

    # --- Eligible-pool adoption % gate (wait_in_flight policy) ---
    if min_adoption_pct is not None and adoption and adoption.get("status") == "ok":
        cur_pct = float(adoption.get("adoption_pct") or 0.0)
        if cur_pct < float(min_adoption_pct):
            return InProgress(
                f"{step_id}: 2-business-day bake met, waiting for eligible-pool adoption "
                f"({cur_pct}% < {min_adoption_pct:.0f}% target; {pulse}). "
                "Keep waiting or override via **Mark Complete** if approved.",
                poll_in_min=POLL_BAKE_MIN,
                links=links,
                updates=(step_update,),
            )

    return Done(
        f"{stage_name} bake gate cleared ({pulse}). Run `/release-monitoring-report` for a "
        "full Kusto + App Center deep-dive before approving the next ring.",
        links=links,
        updates=(step_update,),
    )


def bake_remediation_hint(
    stage_name: str,
    stage_id: str,
    reason: str,
    *,
    connector_error: bool = False,
):
    from orchestrator.remediation import RemediationSpec

    if connector_error:
        return None
    low = (reason or "").lower()
    if "active blocking icm" in low:
        return RemediationSpec(
            category="domain_blocker",
            system=f"Rollout Health HOLD — {stage_name}",
            headline="Active Sev 0–2 or release-attributed IcM detected during bake.",
            steps=(
                "Open the linked IcM incident(s) and assess customer impact (run `/release-monitoring-report` from AI Assistance if needed).",
                "Halt the rollout in Google Play Console if customer-impacting, or click **Retry Step** once the IcM is mitigated/resolved.",
            ),
            recommended_actions=("open_link", "diagnose_ai", "retry_step"),
        )
    if "not_approved" in low or "anr rate" in low:
        return RemediationSpec(
            category="domain_blocker",
            system=f"Google Play Console HOLD — {stage_name}",
            headline="Google Play Console flagged a store rejection or ANR spike during bake.",
            steps=(
                "Open **Google Play Console** via the link below to inspect the track review status or ANR vitals.",
                "Run `/release-monitoring-report` from AI Assistance, halt rollout if customer-impacting, and click **Retry Step** once cleared.",
            ),
            recommended_actions=("open_link", "diagnose_ai", "retry_step"),
        )
    if "finished with result=" in low:
        return RemediationSpec(
            category="pipeline_stage_failed",
            system=f"AndroidBuildRelease (397224) — {stage_name}",
            headline=f"Stage `{stage_id}` failed on the pinned pipeline-397224 run.",
            steps=(
                f"Open the linked `AndroidBuildRelease` (397224) run and inspect `{stage_name}` logs.",
                "Fix or retry the failed stage in Azure DevOps, then click **Retry Step**.",
            ),
            recommended_actions=("open_link", "retry_step", "diagnose_ai"),
        )
    return RemediationSpec(
        category="domain_blocker",
        system=f"Rollout Monitoring — {stage_name}",
        headline=f"Could not evaluate the {stage_name} bake gate.",
        steps=(
            "Check Azure DevOps (`msazure/One` pipeline 397224) and MSFT VPN connectivity.",
            "Click **Retry Step** once resolved (or run **Diagnose with AI**).",
        ),
        recommended_actions=("open_link", "retry_step", "diagnose_ai"),
    )
