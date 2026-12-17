# Copyright (c) Microsoft Corporation. All rights reserved.
"""Shared Phase-6 ring bake monitoring builder (`bake_beta`, `bake_prod_5`, `bake_prod_25`,
`bake_prod_50`, `bake_prod_100`).

Each `bake_*` step is an automated read-only (`auto_step`, `LONG_RUNNING_IN_FLIGHT = True`,
`RECHECK_WHEN_BLOCKED = True`) stabilization monitor that runs on every drain tick:
  1. Verifies the current ring's canonical YAML stage on pinned pipeline 397224 completed
     with `succeeded` and anchors the 2-business-day bake timer to `stage_finish_time`
     (in the release owner's timezone).
  2. Collects unified rollout health signals in parallel:
     - Google Play Console API (`tools/play_console.py` via Key Vault RS256): track review
       state, ANR (<0.47%), Crash (<1.09%), startup/rendering vitals, top ANR/Crash
       `errorIssues` (tagging net-new clusters), and best-effort store reviews.
     - Active Release IcMs + Aria alerts (team 78848 via Agency `icm` MCP).
     - Kusto Eligible-Pool Adoption % + Full Authenticator (13 MVs) & Broker (host-scoped
       `com.azure.authenticator` + fleet reliability/latency/error-movers) vs. baseline.
     - Optional App Center crash rate & net-new Java crash signatures (when local token exists).
  3. Stays `InProgress` (`in_flight`) while bake time or adoption threshold are still unmet,
     with a structured `verdict` (`healthy | watch | degraded | anomaly`), `anomalies[]`,
     `warnings[]`, and `degraded[]`, regenerating the owner's unified HTML Rollout Health
     Report on every drain. Once bake time + adoption threshold are satisfied:
     - Transitions to `Done` when both `anomalies` and `degraded` are empty.
     - Transitions to `Blocked` when `anomalies` or `degraded` remain, surfacing the
       decision point on the Release Board and via owner alerts while continuing to re-check
       on subsequent drains (`RECHECK_WHEN_BLOCKED = True`; owner can override via **Mark Complete**).
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import hashlib
import json
from typing import Any

from orchestrator import schedule
from orchestrator.evidence import StepData
from orchestrator.outcomes import Blocked, Done, InProgress
from orchestrator.step_context import MISSING, StepContext, thaw
from steps.monitor import _bake_report as BR
from steps.rollout_start import release_stage
from tools import play_console as PC
from tools import rollout_signals as RS
from tools.coordinates import coords

POLL_STAGE_RUNNING_MIN = 10
POLL_BAKE_MIN = 120


@dataclass(frozen=True)
class BakeParameters:
    baseline_version: str | None = None


BAKE_PARAMETERS = {"build": BakeParameters}

BAKE_EVICT_DATA_KEYS: tuple[str, ...] = (
    "checked_at", "build_id", "stage_id", "stage_name", "stage_state", "stage_result",
    "app_version", "baseline_version", "baseline_source", "baseline_override", "broker_version",
    "bake_started_at", "bake_start_date", "elapsed_business_days", "required_business_days",
    "ring_pct", "min_adoption_pct", "verdict", "alert_signature",
    "anomalies", "warnings", "degraded", "adoption", "icms", "play_console",
    "kusto_summary", "appcenter_summary", "report_path", "report_url", "snapshot_path",
    "drain_count", "ai_triage", "in_flight_since", "poll_in_min",
)


def make_bake_evict_artifacts(step_id: str):
    """Return an `evict_artifacts(release_id)` hook clearing persisted bake files on rerun/invalidation."""
    def _evict(release_id: str) -> None:
        if release_id:
            BR.clear_bake_artifacts(release_id, step_id)
    return _evict


def _monitoring_links(
    run_url: str | None,
    stage_name: str,
    *,
    report_url: str | None = None,
) -> list[dict[str, str]]:
    links: list[dict[str, str]] = []
    if report_url:
        links.append({"name": "View Rollout Health Report", "url": report_url})
    if run_url:
        links.append({"name": f"{stage_name} run", "url": run_url})
    for label, key in (
        ("Google Play Console", "play_console"),
        ("Play Console Reviews", "play_console_reviews"),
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
    timeout: int = 180,
) -> tuple[bool, list[dict[str, Any]], str]:
    """Execute one read-only KQL query via Copilot Agency primary, falling back to `az` REST
    when the Agency MCP transport is unavailable, times out, or exits unexpectedly."""
    from orchestrator import agency_mcp

    def _attempt() -> tuple[bool, list[dict[str, Any]], str]:
        try:
            rows = agency_mcp.query_kusto(cluster_uri, database, kql, timeout=timeout)
            return (True, rows, "")
        except agency_mcp.AgencyTransportUnavailableError:
            return RS._kusto_rest_query(cluster_uri, database, kql, timeout=timeout)
        except Exception as exc:  # noqa: BLE001
            msg = str(exc)
            low = msg.lower()
            if "timed out" in low or "timeout" in low or "exited unexpectedly" in low:
                ok_rest, rows_rest, det_rest = RS._kusto_rest_query(
                    cluster_uri, database, kql, timeout=timeout
                )
                if ok_rest:
                    return (True, rows_rest, "")
                return (False, [], det_rest or msg)
            return (False, [], msg)

    return RS.run_kusto_with_retry(_attempt)


def _retry_once_on_degraded(fn, *, non_retryable_statuses: tuple[str, ...] = ()) -> dict[str, Any]:
    """Run a monitoring connector once and automatically retry once if it returns a degraded status."""
    import os as _os
    import time as _time

    res = fn()
    if (
        isinstance(res, dict)
        and res.get("status") != "ok"
        and res.get("status") not in non_retryable_statuses
    ):
        if not _os.environ.get("PYTEST_CURRENT_TEST"):
            _time.sleep(1.5)
        res = fn()
    return res


def _eval_icms(context: StepContext, app_ver: str | None, broker_ver: str | None) -> dict[str, Any]:
    injected = context.input("icms", MISSING)
    if injected is not MISSING and isinstance(injected, dict):
        return thaw(injected)
    from orchestrator import agency_mcp
    return _retry_once_on_degraded(
        lambda: RS.query_active_release_icms(
            app_ver, broker_version=broker_ver, mcp_caller=agency_mcp.call_mcp_tool
        )
    )


def _eval_play(
    context: StepContext,
    track: str,
    app_ver: str | None,
    baseline_ver: str | None,
) -> dict[str, Any]:
    injected = context.input("play", MISSING)
    if injected is not MISSING and isinstance(injected, dict):
        return thaw(injected)
    return _retry_once_on_degraded(
        lambda: PC.collect_play_signals(
            track, version_name=app_ver, baseline_version_name=baseline_ver
        ),
        non_retryable_statuses=("unconfigured", "permission_pending"),
    )


def _eval_adoption(
    context: StepContext,
    app_ver: str | None,
    ring_pct: float | None,
    baseline_info: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    injected = context.input("adoption", MISSING)
    if injected is not MISSING and isinstance(injected, dict):
        return thaw(injected)
    if ring_pct is None:
        # Beta is an opt-in channel (no Prod eligible-pool % gate): show informational 7d fleet share.
        if context.input("baseline", MISSING) is not MISSING and isinstance(baseline_info, dict):
            v_devs = int(baseline_info.get("version_devices") or 0)
            b_devs = int(baseline_info.get("baseline_devices") or 0)
            fleet = v_devs + b_devs
            if fleet > 0:
                return {
                    "status": "ok",
                    "mode": "fleet_share",
                    "app_version": app_ver,
                    "ring_pct": 100.0,
                    "version_devices": v_devs,
                    "fleet_devices": fleet,
                    "eligible_pool": fleet,
                    "adoption_pct": round(100.0 * v_devs / fleet, 1),
                    "window_days": int(baseline_info.get("window_days") or 7),
                }
            return None
        if not app_ver:
            return None
        res = RS.query_adoption_ratio(app_ver, 100.0, query_fn=_agency_or_rest_kusto_query)
        res["mode"] = "fleet_share"
        return res
    if not app_ver:
        return {"status": "unavailable", "detail": "Authenticator version not recorded in pipeline_runs.final_auth"}
    res = RS.query_adoption_ratio(app_ver, ring_pct, query_fn=_agency_or_rest_kusto_query)
    res["mode"] = "eligible_pool"
    return res


def _eval_baseline(context: StepContext, app_ver: str | None) -> dict[str, Any]:
    injected = context.input("baseline", MISSING)
    if injected is not MISSING and isinstance(injected, dict):
        return thaw(injected)
    if not app_ver:
        return {"status": "unavailable", "detail": "Authenticator version not recorded"}
    return RS.resolve_auth_baseline_versions(app_ver, query_fn=_agency_or_rest_kusto_query)


def _eval_auth_health(
    context: StepContext,
    app_ver: str | None,
    baseline_ver: str | None,
) -> dict[str, Any]:
    injected = context.input("auth_health", MISSING)
    if injected is not MISSING and isinstance(injected, dict):
        return thaw(injected)
    if not app_ver:
        return {"status": "unavailable", "detail": "Authenticator version not recorded"}
    return RS.query_authenticator_health(
        app_ver,
        baseline_ver,
        now_utc=context.clock.now(),
        query_fn=_agency_or_rest_kusto_query,
    )


def _eval_broker_health(
    context: StepContext,
    app_ver: str | None,
    baseline_ver: str | None,
    broker_ver: str | None,
) -> dict[str, Any]:
    injected = context.input("broker_health", MISSING)
    if injected is not MISSING and isinstance(injected, dict):
        return thaw(injected)
    if not app_ver:
        return {"status": "unavailable", "detail": "Authenticator version not recorded"}
    return RS.query_broker_health(
        app_ver,
        baseline_ver,
        broker_version=broker_ver,
        now_utc=context.clock.now(),
        query_fn=_agency_or_rest_kusto_query,
    )


def _reconcile_adoption_with_play_track(
    adoption: dict[str, Any] | None,
    play: dict[str, Any] | None,
    *,
    play_track: str,
    configured_ring_pct: float | None,
) -> dict[str, Any] | None:
    """Reconcile Kusto adoption with Play Console's live track rollout percentage.

    Prevents absurd >100% ratios (e.g. 1777.6%) when a version is already at a higher
    Play rollout fraction (such as 100% PUBLISHED) than the step's nominal `ring_pct`,
    and caps `adoption_pct` at 100.0% while preserving `fleet_share_pct` and `raw_adoption_pct`.
    """
    if not isinstance(adoption, dict) or adoption.get("status") != "ok":
        return adoption
    if adoption.get("mode") == "fleet_share" or configured_ring_pct is None:
        return adoption

    fleet = int(adoption.get("fleet_devices") or 0)
    version_devs = int(adoption.get("version_devices") or 0)
    if fleet <= 0:
        return adoption

    out = dict(adoption)
    fleet_share_pct = round(100.0 * version_devs / fleet, 2)
    out.setdefault("fleet_share_pct", fleet_share_pct)
    out.setdefault("configured_ring_pct", float(configured_ring_pct))

    effective_ring = float(configured_ring_pct)
    cur_raw = out.get("raw_adoption_pct")
    if cur_raw is None:
        if out.get("adoption_pct") is not None:
            cur_raw = float(out["adoption_pct"])
        else:
            eligible_nom = fleet * (effective_ring / 100.0)
            cur_raw = round(100.0 * version_devs / eligible_nom, 1) if eligible_nom > 0 else 0.0
        out["raw_adoption_pct"] = cur_raw

    play_ring: float | None = None
    if play_track == "production" and isinstance(play, dict) and play.get("status") == "ok":
        uf = play.get("user_fraction_pct")
        if uf is not None:
            try:
                uf_val = float(uf)
                if uf_val > 0:
                    play_ring = uf_val
            except (TypeError, ValueError):
                pass
        elif (
            play.get("lifecycle_state") == "RELEASE_LIFECYCLE_STATE_PUBLISHED"
            and float(cur_raw) > 100.0
        ):
            # Only infer 100% track when observed fleet share actually exceeds the nominal ring
            # (prevents shrinking a genuine 5% rollout if Play omits `userFraction`).
            play_ring = 100.0

    if play_ring is not None and play_ring > effective_ring:
        effective_ring = play_ring
        out["play_track_ring_pct"] = play_ring
        out["effective_ring_pct"] = effective_ring
        eligible = fleet * (effective_ring / 100.0)
        raw_pct = round(100.0 * version_devs / eligible, 1) if eligible > 0 else 0.0
        out["eligible_pool"] = int(round(eligible))
        out["raw_adoption_pct"] = raw_pct
        out["adoption_pct"] = min(100.0, raw_pct)
    else:
        if out.get("adoption_pct") is not None:
            out["adoption_pct"] = min(100.0, float(out["adoption_pct"]))
    return out


def _eval_appcenter(
    context: StepContext,
    app_ver: str | None,
    baseline_ver: str | None,
    baseline_info: dict[str, Any],
) -> dict[str, Any]:
    injected = context.input("appcenter", MISSING)
    if injected is not MISSING and isinstance(injected, dict):
        return thaw(injected)
    if not app_ver:
        return {"status": "not_configured", "detail": "Authenticator version not recorded"}
    return RS.query_appcenter_crashes(
        app_ver,
        baseline_ver,
        prior_versions=list(baseline_info.get("prior_versions") or ()),
        current_devices=baseline_info.get("version_devices"),
        baseline_devices=baseline_info.get("baseline_devices"),
    )


def _evaluate_signals(
    *,
    stage_name: str,
    play_track: str,
    app_ver: str | None,
    min_adoption_pct: float | None,
    adoption: dict[str, Any] | None,
    icms: dict[str, Any],
    play: dict[str, Any],
    auth_health: dict[str, Any],
    broker_health: dict[str, Any],
    appcenter: dict[str, Any],
    baseline_info: dict[str, Any] | None = None,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Classify all unified signals into `(verdict, anomalies, warnings, degraded)`."""
    anomalies: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    degraded: list[dict[str, Any]] = []

    # 1. IcMs & Aria health alerts
    if icms.get("status") == "ok":
        for inc in icms.get("blocking") or ():
            if not isinstance(inc, dict):
                continue
            iid = str(inc.get("id") or "")
            sev = inc.get("severity")
            aria_prefix = "Aria " if inc.get("is_aria_alert") else ""
            anomalies.append({
                "code": f"icm:{iid or 'blocking'}",
                "source": "icm",
                "title": f"{aria_prefix}IcM #{iid} (Sev{sev})",
                "detail": str(inc.get("title") or inc.get("reason") or "Active blocking incident"),
                "url": str(inc.get("url") or ""),
            })
    else:
        degraded.append({
            "key": "icms",
            "source": "icm",
            "detail": str(icms.get("detail") or "IcM MCP unavailable"),
            "hint": "Check Copilot Agency `icm` MCP connectivity.",
        })

    # 2. Google Play Console (Review, ANR, Crash, ErrorIssues, Reviews)
    anr_limit = float(coords.monitoring("anr_bad_behavior_pct"))
    crash_limit = float(coords.monitoring("crash_bad_behavior_pct"))
    if play.get("status") == "ok":
        if play.get("lifecycle_state") == "RELEASE_LIFECYCLE_STATE_NOT_APPROVED":
            anomalies.append({
                "code": "play_not_approved",
                "source": "play_console",
                "title": f"Play Store rejected release on '{play_track}'",
                "detail": f"'{play.get('release_name') or app_ver}' is RELEASE_LIFECYCLE_STATE_NOT_APPROVED.",
                "url": coords.link("play_console"),
            })
        anr = play.get("user_perceived_anr_rate_pct")
        if anr is not None and float(anr) >= anr_limit:
            anomalies.append({
                "code": "play_anr_high",
                "source": "play_console",
                "title": f"Play ANR rate {anr}% >= {anr_limit}%",
                "detail": f"User-perceived ANR rate ({anr}%) breached Google Play bad-behavior threshold ({anr_limit}%).",
                "url": coords.link("play_console_vitals"),
            })
        crash = play.get("user_perceived_crash_rate_pct")
        base_crash = play.get("baseline_crash_rate_pct")
        if crash is not None and float(crash) >= crash_limit:
            anomalies.append({
                "code": "play_crash_high",
                "source": "play_console",
                "title": f"Play Crash rate {crash}% >= {crash_limit}%",
                "detail": f"User-perceived crash rate ({crash}%) breached Google Play bad-behavior threshold ({crash_limit}%).",
                "url": coords.link("play_console_vitals"),
            })
        elif (
            crash is not None
            and base_crash is not None
            and float(base_crash) > 0
            and float(crash) >= 0.30
            and float(crash) >= float(base_crash) * 1.5
        ):
            anomalies.append({
                "code": "play_crash_vs_baseline",
                "source": "play_console",
                "title": f"Play Crash rate {crash}% vs {base_crash}% baseline",
                "detail": f"User-perceived crash rate ({crash}%) is >=1.5x prior track baseline ({base_crash}%).",
                "url": coords.link("play_console_vitals"),
            })
        new_issue_objs = [
            iss
            for iss in (*(play.get("top_crash_issues") or ()), *(play.get("top_anr_issues") or ()))
            if isinstance(iss, dict) and iss.get("is_new_in_version")
        ]
        if new_issue_objs:
            min_users = int(coords.monitoring("play_new_issue_min_users"))
            impact_thr = float(coords.monitoring("play_new_issue_impact_pct"))
            abs_users = int(coords.monitoring("play_new_issue_abs_users"))
            denom = (
                play.get("distinct_users")
                or ((broker_health.get("host_scoped") or {}).get("current_devices") if broker_health.get("status") == "ok" else None)
                or ((adoption or {}).get("version_devices") if (adoption and adoption.get("status") == "ok") else None)
            )
            denom_int = int(denom) if (denom is not None and int(denom) > 0) else None
            watch_new_count = 0
            for idx, iss in enumerate(new_issue_objs):
                d_users = int(iss.get("distinct_users") or 0)
                impact_pct = round(100.0 * d_users / denom_int, 4) if denom_int else None
                iss["impact_pct"] = impact_pct
                is_high_impact = (
                    d_users >= abs_users
                    or (d_users >= min_users and impact_pct is not None and impact_pct >= impact_thr)
                )
                iss["severity_tier"] = "anomaly" if is_high_impact else "watch"
                if is_high_impact:
                    itype = "ANR" if "ANR" in str(iss.get("type") or "").upper() or "NOT_RESPONDING" in str(iss.get("type") or "").upper() else "CRASH"
                    cause_short = str(iss.get("cause") or iss.get("location") or "Unknown cluster")[:90]
                    pct_txt = f" ({impact_pct:.3f}% of active users)" if impact_pct is not None else ""
                    anomalies.append({
                        "code": f"play_new_issue:{itype.lower()}:{idx}:{cause_short[:40]}",
                        "source": "play_console",
                        "title": f"New Play {itype}: {cause_short} ({d_users:,} users)",
                        "detail": (
                            f"Net-new {itype} first seen in VC {iss.get('first_version_code')} affecting "
                            f"{d_users:,} users{pct_txt} ({int(iss.get('error_report_count') or 0):,} reports)."
                        ),
                        "url": str(iss.get("issue_uri") or coords.link("play_console_vitals")),
                    })
                else:
                    watch_new_count += 1
            if watch_new_count > 0:
                warnings.append({
                    "code": "play_new_error_issues",
                    "source": "play_console",
                    "detail": f"{watch_new_count} lower-impact net-new Play ANR/Crash cluster(s) below anomaly threshold (review in Rollout Report).",
                })
        else:
            new_issues = int(play.get("new_issue_count") or 0)
            if new_issues > 0:
                warnings.append({
                    "code": "play_new_error_issues",
                    "source": "play_console",
                    "detail": f"{new_issues} net-new Play ANR/Crash errorIssues cluster(s) introduced in this build.",
                })
        revs = play.get("reviews") if isinstance(play.get("reviews"), dict) else {}
        if revs.get("status") == "ok" and int(revs.get("low_star_count") or 0) >= 5:
            warnings.append({
                "code": "play_low_star_reviews",
                "source": "play_console",
                "detail": f"{revs.get('low_star_count')} recent 1–2★ Play Store reviews matched this version.",
            })
        # Fail closed on partial Play Console sub-API failures so Day-2 never auto-completes unverified.
        vitals_st = play.get("vitals_status")
        if vitals_st not in (None, "ok"):
            degraded.append({
                "key": "play_console_vitals",
                "source": "play_console",
                "detail": f"Play Developer Reporting Vitals failed ({vitals_st})",
                "hint": "Verify Play Developer Reporting API access & MSFT VPN before advancing.",
                "error_kind": "vpn_or_auth" if "permission" in str(vitals_st).lower() or "403" in str(vitals_st) else "unavailable",
            })
        track_st = play.get("track_status")
        if track_st not in (None, "ok"):
            degraded.append({
                "key": "play_console_track",
                "source": "play_console",
                "detail": f"Play Publisher track status failed ({track_st})",
                "hint": "Verify Play Publisher API access & MSFT VPN before advancing.",
                "error_kind": "unavailable",
            })
        if play.get("version_matched") is False:
            degraded.append({
                "key": "play_console_version_mismatch",
                "source": "play_console",
                "detail": f"Release '{app_ver}' was not matched on Google Play '{play_track}' track.",
                "hint": "Confirm the release has published to this Play track before relying on vitals.",
                "error_kind": "track_mismatch",
            })
        err_iss_st = play.get("error_issues_status")
        if err_iss_st not in (None, "ok"):
            degraded.append({
                "key": "play_console_error_issues",
                "source": "play_console",
                "detail": f"Play errorIssues:search partially failed ({err_iss_st})",
                "hint": "Retry signal refresh so net-new ANR/Crash clusters are checked.",
                "error_kind": "unavailable",
            })
    else:
        err_kind = str(play.get("error_kind") or "")
        hint = (
            "Connect to MSFT VPN and run `az login` (Key Vault `mobilebuildvault` is corpnet-restricted)."
            if err_kind == "vpn_or_auth" or "vpn" in str(play.get("detail") or "").lower()
            else "Check Google Play Console API / Key Vault configuration."
        )
        degraded.append({
            "key": "play_console",
            "source": "play_console",
            "detail": str(play.get("detail") or f"Play Console status={play.get('status')}"),
            "hint": hint,
            "error_kind": err_kind or "unavailable",
        })

    baseline_err = (
        str(baseline_info.get("detail") or "").strip()
        if isinstance(baseline_info, dict) and baseline_info.get("status") != "ok"
        else ""
    )

    # 3. Kusto Eligible-Pool Adoption % (required on Prod rings with adoption gate)
    if min_adoption_pct is not None and adoption is not None and adoption.get("status") != "ok":
        raw_adopt_err = str(adoption.get("detail") or "Kusto adoption MV unavailable")
        degraded.append({
            "key": "kusto_adoption",
            "source": "kusto",
            "detail": RS.summarize_kusto_error(raw_adopt_err),
            "hint": RS.kusto_error_hint(raw_adopt_err),
        })

    # 4. Kusto Authenticator 13-Scenario Health
    if auth_health.get("status") == "ok":
        for sc in auth_health.get("scenarios") or ():
            if not isinstance(sc, dict):
                continue
            v = sc.get("verdict")
            name = str(sc.get("scenario") or "")
            if v == "anomaly":
                anomalies.append({
                    "code": f"kusto_auth:{name}",
                    "source": "kusto_auth",
                    "title": f"Authenticator {name} regressed ({sc.get('delta_pp')} pp)",
                    "detail": (
                        f"{name} {sc.get('metric')}: {sc.get('current_pct')}% vs "
                        f"{sc.get('baseline_pct')}% baseline (vol {sc.get('current_volume')})."
                    ),
                    "url": coords.link("adx_auth_dashboard"),
                })
            elif v == "watch":
                warnings.append({
                    "code": f"kusto_auth_watch:{name}",
                    "source": "kusto_auth",
                    "detail": f"Authenticator {name}: {sc.get('current_pct')}% vs {sc.get('baseline_pct')}% ({sc.get('delta_pp')} pp).",
                })
        if auth_health.get("partial_error"):
            raw_part = str(auth_health["partial_error"])
            degraded.append({
                "key": "kusto_auth_partial",
                "source": "kusto",
                "detail": f"Authenticator Kusto MV query partially failed ({RS.summarize_kusto_error(raw_part)})",
                "hint": RS.kusto_error_hint(raw_part),
            })
    else:
        raw_auth_err = str(auth_health.get("detail") or "Authenticator Kusto MVs unavailable")
        if "no baseline" in raw_auth_err.lower() and baseline_err:
            detail_txt = f"Baseline lookup failed: {RS.summarize_kusto_error(baseline_err)}"
            hint_src = baseline_err
        else:
            detail_txt = RS.summarize_kusto_error(raw_auth_err)
            hint_src = raw_auth_err
        degraded.append({
            "key": "kusto_auth_health",
            "source": "kusto",
            "detail": detail_txt,
            "hint": RS.kusto_error_hint(hint_src),
        })

    # 5. Kusto Broker Health (host-scoped to com.azure.authenticator)
    if broker_health.get("status") == "ok":
        hs = broker_health.get("host_scoped") or {}
        for kpi in hs.get("kpis") or ():
            if not isinstance(kpi, dict):
                continue
            v = kpi.get("verdict")
            lbl = str(kpi.get("label") or kpi.get("metric") or "")
            if v == "anomaly":
                anomalies.append({
                    "code": f"kusto_broker:{kpi.get('metric')}",
                    "source": "kusto_broker",
                    "title": f"Broker ({lbl}) regressed ({kpi.get('delta_pp')} pp)",
                    "detail": (
                        f"{lbl} inside Authenticator: {kpi.get('current_pct')}% vs "
                        f"{kpi.get('baseline_pct')}% baseline ({kpi.get('current_volume')} devices)."
                    ),
                    "url": coords.link("adx_broker_dashboard"),
                })
            elif v == "watch":
                warnings.append({
                    "code": f"kusto_broker_watch:{kpi.get('metric')}",
                    "source": "kusto_broker",
                    "detail": f"Broker {lbl}: {kpi.get('current_pct')}% vs {kpi.get('baseline_pct')}% ({kpi.get('delta_pp')} pp).",
                })
        if broker_health.get("partial_error"):
            raw_bpart = str(broker_health["partial_error"])
            degraded.append({
                "key": "kusto_broker_partial",
                "source": "kusto",
                "detail": f"Broker Kusto MV query partially failed ({RS.summarize_kusto_error(raw_bpart)})",
                "hint": RS.kusto_error_hint(raw_bpart),
            })
    else:
        raw_broker_err = str(broker_health.get("detail") or "Broker Kusto MVs unavailable")
        if "no baseline" in raw_broker_err.lower() and baseline_err:
            detail_txt = f"Broker host check skipped (baseline lookup failed: {RS.summarize_kusto_error(baseline_err)})"
            hint_src = baseline_err
        else:
            detail_txt = RS.summarize_kusto_error(raw_broker_err)
            hint_src = raw_broker_err
        degraded.append({
            "key": "kusto_broker_health",
            "source": "kusto",
            "detail": detail_txt,
            "hint": RS.kusto_error_hint(hint_src),
        })

    # 6. Optional App Center Crashes (never degrades if `not_configured`)
    ac_ratio_limit = float(coords.monitoring("appcenter_crash_rate_anomaly_ratio"))
    if appcenter.get("status") == "ok":
        ratio = appcenter.get("rate_ratio")
        cur_cnt = int(appcenter.get("current_crashes") or 0)
        if ratio is not None and float(ratio) >= ac_ratio_limit and cur_cnt >= 25:
            anomalies.append({
                "code": "appcenter_crash_spike",
                "source": "appcenter",
                "title": f"App Center crash rate {ratio}x baseline",
                "detail": (
                    f"{appcenter.get('current_per_1k')}/1k devices vs "
                    f"{appcenter.get('baseline_per_1k')}/1k baseline ({cur_cnt} crashes)."
                ),
                "url": coords.link("appcenter_crashes"),
            })
        new_java = int(appcenter.get("new_java_crash_count") or 0)
        if new_java > 0:
            warnings.append({
                "code": "appcenter_new_java_crashes",
                "source": "appcenter",
                "detail": f"{new_java} net-new Java crash signature(s) in App Center vs. prior releases.",
            })

    if anomalies:
        verdict = "anomaly"
    elif degraded:
        verdict = "degraded"
    elif warnings:
        verdict = "watch"
    else:
        verdict = "healthy"
    return verdict, anomalies, warnings, degraded


def _alert_signature(step_id: str, anomalies: list[dict[str, Any]], degraded: list[dict[str, Any]]) -> str | None:
    if not anomalies and not degraded:
        return None
    canonical = {
        "step_id": step_id,
        "anomalies": sorted(str(a.get("code") or "") for a in anomalies),
        "degraded": sorted(str(d.get("key") or "") for d in degraded),
    }
    digest = hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()
    return f"sha256:{digest[:16]}"


def _format_pulse_summary(
    *,
    elapsed_days: int,
    required_days: int,
    adoption: dict[str, Any] | None,
    min_adoption_pct: float | None,
    icms: dict[str, Any],
    play: dict[str, Any],
    verdict: str,
    anomalies: list[dict[str, Any]],
    degraded: list[dict[str, Any]],
) -> str:
    parts = [f"bake {elapsed_days}/{required_days} biz day(s)"]
    if adoption and adoption.get("status") == "ok":
        pct = adoption.get("adoption_pct")
        if adoption.get("mode") == "fleet_share":
            parts.append(f"fleet share {pct}%")
        elif min_adoption_pct is not None:
            parts.append(f"adoption {pct}%/{min_adoption_pct:.0f}%")
        else:
            parts.append(f"adoption {pct}%")
    elif min_adoption_pct is not None and adoption:
        parts.append("adoption degraded")
    if icms.get("status") == "ok":
        parts.append(f"{len(icms.get('blocking') or ())} blocking IcM(s)")
    else:
        parts.append("IcM degraded")
    if play.get("status") == "ok":
        st = str(play.get("lifecycle_state") or "unknown").replace("RELEASE_LIFECYCLE_STATE_", "")
        anr = play.get("user_perceived_anr_rate_pct")
        cr = play.get("user_perceived_crash_rate_pct")
        bits = [st]
        if anr is not None:
            bits.append(f"ANR {anr}%")
        if cr is not None:
            bits.append(f"Crash {cr}%")
        parts.append("Play: " + ", ".join(bits))
    else:
        parts.append("Play: degraded (check VPN)")
    if anomalies:
        parts.append(f"⚠ {len(anomalies)} anomaly(ies)")
    elif degraded:
        parts.append(f"🔌 {len(degraded)} degraded")
    elif verdict == "watch":
        parts.append("👀 watch")
    return " · ".join(parts)


def _compact_play_summary(play: dict[str, Any]) -> dict[str, Any]:
    """Compact Play summary for `release-state.json` (full lists live in the snapshot/HTML)."""
    keys = (
        "status", "error_kind", "track", "track_status", "version_matched",
        "release_name", "lifecycle_state",
        "user_fraction_pct", "freshness_end_date", "anr_rate_pct",
        "user_perceived_anr_rate_pct", "crash_rate_pct", "user_perceived_crash_rate_pct",
        "baseline_anr_rate_pct", "baseline_crash_rate_pct", "slow_start_rate_pct",
        "new_issue_count", "vitals_status", "error_issues_status", "detail",
    )
    out = {k: play[k] for k in keys if k in play}
    revs = play.get("reviews")
    if isinstance(revs, dict):
        out["reviews_summary"] = {
            k: revs.get(k) for k in ("status", "version_matched", "low_star_count", "avg_rating")
        }
    return out


def _compact_kusto_summary(auth_health: dict[str, Any], broker_health: dict[str, Any]) -> dict[str, Any]:
    hs = broker_health.get("host_scoped") if isinstance(broker_health.get("host_scoped"), dict) else {}
    return {
        "auth_status": auth_health.get("status"),
        "auth_baseline": auth_health.get("baseline_version"),
        "auth_scenario_count": len(auth_health.get("scenarios") or ()),
        "auth_anomalies": int(auth_health.get("anomaly_count") or 0),
        "auth_watches": int(auth_health.get("watch_count") or 0),
        "broker_status": broker_health.get("status"),
        "broker_host_devices": hs.get("current_devices"),
        "broker_anomalies": int(broker_health.get("anomaly_count") or 0),
        "broker_watches": int(broker_health.get("watch_count") or 0),
    }


def _compact_appcenter_summary(appcenter: dict[str, Any]) -> dict[str, Any]:
    return {
        k: appcenter.get(k)
        for k in (
            "status", "current_crashes", "baseline_crashes",
            "current_per_1k", "baseline_per_1k", "rate_ratio",
            "new_java_crash_count", "detail",
        )
        if k in appcenter
    }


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
    run_url = info.get("url")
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
            links=_monitoring_links(run_url, stage_name),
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
            links=_monitoring_links(run_url, stage_name),
            updates=(step_update,),
        )

    tz = schedule.get_tz(getattr(context.release, "timezone", None))
    now_dt = context.clock.now()
    local_today = (now_dt.astimezone(tz) if (tz and now_dt.tzinfo) else now_dt).date()
    start_date, start_iso = _anchor_start_date(context, info, previous_step)
    elapsed_days = max(0, schedule.business_days_until(start_date, local_today))

    # Preserve prior step data (including any pinned `baseline_override` or Tier 2 `ai_triage`)
    prev_rec = context.evidence.step("monitor", step_id)
    prev_data = (prev_rec.data if (prev_rec and isinstance(prev_rec.data, dict)) else {}) or {}
    prior_ai = prev_data.get("ai_triage") if isinstance(prev_data.get("ai_triage"), dict) else None

    param_base = str(getattr(context.parameters, "baseline_version", None) or "").strip() or None
    pinned_base = param_base or (str(prev_data.get("baseline_override") or "").strip() or None)
    if pinned_base and not RS._SAFE_VERSION_RE.match(pinned_base):
        return Blocked(f"{step_id}: invalid baseline_version parameter {pinned_base!r}.")

    # Resolve baseline version (fast single MV query, or injected in tests; manual override wins).
    # On transient Kusto failure (e.g. 503 ServerBusy), fall back to the previously resolved
    # baseline for this same app_version so Broker Kusto and Play baseline deltas stay intact.
    prev_base_raw = str(prev_data.get("baseline_version") or "").strip()
    cached_base = (
        prev_base_raw
        if (
            app_ver
            and prev_data.get("app_version") == app_ver
            and prev_base_raw
            and RS._SAFE_VERSION_RE.match(prev_base_raw)
        )
        else None
    )
    baseline_info = _eval_baseline(context, app_ver)
    resolved_base = str(baseline_info.get("baseline_version") or "").strip() or None
    if pinned_base:
        baseline_ver = pinned_base
        baseline_source = "manual_override"
    elif resolved_base:
        baseline_ver = resolved_base
        baseline_source = "auto_kusto"
    elif cached_base:
        baseline_ver = cached_base
        baseline_source = "cached_prior_drain"
    else:
        baseline_ver = None
        baseline_source = "auto_kusto"

    # Collect independent monitoring sources concurrently
    with ThreadPoolExecutor(max_workers=5) as pool:
        f_icms = pool.submit(_eval_icms, context, app_ver, broker_ver)
        f_play = pool.submit(_eval_play, context, play_track, app_ver, baseline_ver)
        f_adopt = pool.submit(_eval_adoption, context, app_ver, ring_pct, baseline_info)
        f_auth = pool.submit(_eval_auth_health, context, app_ver, baseline_ver)
        f_broker = pool.submit(_eval_broker_health, context, app_ver, baseline_ver, broker_ver)
        icms = f_icms.result()
        play = f_play.result()
        adoption = _reconcile_adoption_with_play_track(
            f_adopt.result(),
            play,
            play_track=play_track,
            configured_ring_pct=ring_pct,
        )
        auth_health = f_auth.result()
        broker_health = f_broker.result()

    appcenter = _eval_appcenter(context, app_ver, baseline_ver, baseline_info)

    verdict, anomalies, warnings, degraded = _evaluate_signals(
        stage_name=stage_name,
        play_track=play_track,
        app_ver=app_ver,
        min_adoption_pct=min_adoption_pct,
        adoption=adoption,
        icms=icms,
        play=play,
        auth_health=auth_health,
        broker_health=broker_health,
        appcenter=appcenter,
        baseline_info=baseline_info,
    )
    alert_sig = _alert_signature(step_id, anomalies, degraded)

    full_snapshot = {
        "release_id": context.release.release_id,
        "step_id": step_id,
        "checked_at": context.clock.iso(),
        "build_id": str(build_id) if build_id is not None else None,
        "stage_id": stage_id,
        "stage_name": stage_name,
        "stage_run_url": run_url,
        "app_version": app_ver,
        "baseline_version": baseline_ver,
        "baseline_source": baseline_source,
        **({"baseline_override": pinned_base} if pinned_base else {}),
        "broker_version": broker_ver,
        "bake_started_at": start_iso,
        "bake_start_date": start_date.isoformat(),
        "elapsed_business_days": elapsed_days,
        "required_business_days": req_days,
        "ring_pct": ring_pct,
        "min_adoption_pct": min_adoption_pct,
        "verdict": verdict,
        "alert_signature": alert_sig,
        "anomalies": anomalies,
        "warnings": warnings,
        "degraded": degraded,
        "adoption": adoption,
        "icms": icms,
        "play_console": play,
        "auth_health": auth_health,
        "broker_health": broker_health,
        "appcenter": appcenter,
        **({"ai_triage": prior_ai} if prior_ai else {}),
    }

    report_meta = {}
    try:
        report_meta = BR.persist_bake_report(
            context.release.release_id,
            step_id,
            full_snapshot,
            append_history=True,
        )
    except OSError:
        report_meta = {}

    links = _monitoring_links(run_url, stage_name, report_url=report_meta.get("report_url"))
    if anomalies:
        icm_links = [
            {"name": str(a.get("title") or a.get("code") or "Anomaly"), "url": str(a["url"])}
            for a in anomalies[:4]
            if a.get("url") and str(a["url"]).startswith("http")
        ]
        if icm_links:
            links = [*icm_links, *links]

    compact_scorecard = {
        "checked_at": context.clock.iso(),
        "build_id": str(build_id) if build_id is not None else None,
        "stage_id": stage_id,
        "stage_name": stage_name,
        "app_version": app_ver,
        "baseline_version": baseline_ver,
        "baseline_source": baseline_source,
        **({"baseline_override": pinned_base} if pinned_base else {}),
        "broker_version": broker_ver,
        "bake_started_at": start_iso,
        "bake_start_date": start_date.isoformat(),
        "elapsed_business_days": elapsed_days,
        "required_business_days": req_days,
        "ring_pct": ring_pct,
        "min_adoption_pct": min_adoption_pct,
        "verdict": verdict,
        "alert_signature": alert_sig,
        "anomalies": anomalies[:8],
        "warnings": warnings[:8],
        "degraded": degraded[:6],
        "adoption": adoption,
        "icms": {
            "status": icms.get("status"),
            "team_id": icms.get("team_id"),
            "blocking": (icms.get("blocking") or [])[:5],
            "aria_alert_count": int(icms.get("aria_alert_count") or 0),
            "other_active_count": int(icms.get("other_active_count") or 0),
            **({"detail": icms["detail"]} if icms.get("detail") else {}),
        },
        "play_console": _compact_play_summary(play),
        "kusto_summary": _compact_kusto_summary(auth_health, broker_health),
        "appcenter_summary": _compact_appcenter_summary(appcenter),
        "report_path": report_meta.get("report_path"),
        "report_url": report_meta.get("report_url"),
        "snapshot_path": report_meta.get("snapshot_path"),
        "drain_count": report_meta.get("history_count", int(prev_data.get("drain_count") or 0) + 1),
        **({"ai_triage": prior_ai} if prior_ai else {}),
    }
    step_update = StepData(compact_scorecard)
    pulse = _format_pulse_summary(
        elapsed_days=elapsed_days,
        required_days=req_days,
        adoption=adoption,
        min_adoption_pct=min_adoption_pct,
        icms=icms,
        play=play,
        verdict=verdict,
        anomalies=anomalies,
        degraded=degraded,
    )

    # --- Stay `InProgress` while bake window/adoption are unmet; return `Blocked` once met & held ---
    adoption_met = True
    if min_adoption_pct is not None:
        if adoption and adoption.get("status") == "ok":
            adoption_met = float(adoption.get("adoption_pct") or 0.0) >= float(min_adoption_pct)
        else:
            adoption_met = False

    if anomalies:
        sample = "; ".join(f"{a.get('title') or a.get('code')}" for a in anomalies[:3])
        if elapsed_days >= req_days and adoption_met:
            return Blocked(
                f"{step_id}: Bake window met, but auto-completion is HELD by {len(anomalies)} active "
                f"anomaly(ies) ({sample}; {pulse}). Resolve or override via **Mark Complete**.",
                links=links,
                updates=(step_update,),
            )
        return InProgress(
            f"{step_id}: {stage_name} baking with {len(anomalies)} anomaly(ies) flagged "
            f"({sample}; {pulse}). Inspect Rollout Report or halt in Play Console if customer-impacting.",
            poll_in_min=POLL_BAKE_MIN,
            links=links,
            updates=(step_update,),
        )

    if degraded:
        deg_names = ", ".join(str(d.get("source") or d.get("key") or "signal") for d in degraded[:4])
        if elapsed_days >= req_days and adoption_met:
            return Blocked(
                f"{step_id}: Bake window met, but auto-completion is HELD because {len(degraded)} "
                f"signal(s) are degraded ({deg_names}; {pulse}). Check MSFT VPN / `az login` and retry, "
                "or override via **Mark Complete**.",
                links=links,
                updates=(step_update,),
            )
        return InProgress(
            f"{step_id}: {stage_name} baking with degraded signal(s) ({deg_names}; {pulse}). "
            "Check MSFT VPN / connectivity so all monitoring signals report cleanly.",
            poll_in_min=POLL_BAKE_MIN,
            links=links,
            updates=(step_update,),
        )

    if elapsed_days < req_days:
        return InProgress(
            f"{step_id}: {stage_name} baking ({pulse}).",
            poll_in_min=POLL_BAKE_MIN,
            links=links,
            updates=(step_update,),
        )

    if not adoption_met:
        cur_pct = float((adoption or {}).get("adoption_pct") or 0.0)
        return InProgress(
            f"{step_id}: 2-business-day bake met, waiting for eligible-pool adoption "
            f"({cur_pct}% < {min_adoption_pct:.0f}% target; {pulse}). "
            "Keep waiting or override via **Mark Complete** if approved.",
            poll_in_min=POLL_BAKE_MIN,
            links=links,
            updates=(step_update,),
        )

    return Done(
        f"{stage_name} bake gate cleared ({pulse}). Review the Rollout Health Report "
        "(or run `/release-monitoring-report`) before approving the next ring.",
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

    low = (reason or "").lower()
    # Match explicit `build_ring_bake` hold envelopes before `connector_error` so anomaly titles
    # (e.g. HTTP 401/403 spikes) or degraded-signal advice mentioning `az login` are not misclassified
    # as local CLI authentication failures.
    if "active anomaly" in low or "auto-completion is held by" in low:
        return RemediationSpec(
            category="rollout_signal_hold",
            system=f"Rollout Health HOLD — {stage_name}",
            headline=f"{stage_name} bake window met, but auto-completion is held by active rollout anomaly(ies).",
            steps=(
                "Open the Rollout Health Report or linked anomaly below (or click **Diagnose with AI**) to assess customer impact.",
                "If customer-impacting, halt the rollout in Google Play Console immediately.",
                "If confirmed safe, known, or unrelated, click **✓ Mark Completed Manually** below with an audit note to advance (retrying will re-block while the anomaly remains active).",
            ),
            recommended_actions=("open_link", "complete_manually", "diagnose_ai"),
        )
    if "signal(s) are degraded" in low or "signals are degraded" in low:
        return RemediationSpec(
            category="rollout_signal_hold",
            system=f"Rollout Monitoring Degraded — {stage_name}",
            headline=f"{stage_name} bake window met, but one or more monitoring signals are degraded.",
            steps=(
                "Check MSFT VPN, `az login`, and Agency MCP sign-in (`kusto`, `icm`, Google Play Console), then click **Retry Step** to re-poll live signals.",
                "If retrying does not clear the degradation, click **Diagnose with AI** (AI Assistance) to troubleshoot and unblock — or click **✓ Mark Completed Manually** if rollout health was verified externally.",
            ),
            recommended_actions=("open_link", "retry_step", "diagnose_ai", "complete_manually"),
        )
    if connector_error:
        return None
    if "invalid baseline_version" in low:
        return RemediationSpec(
            category="domain_blocker",
            system=f"Rollout Monitoring — {stage_name}",
            headline="Invalid `baseline_version` parameter provided.",
            steps=(
                "Re-run this step with a valid dotted version (e.g. `6.2608.5000`), or leave `baseline_version` empty to auto-detect.",
            ),
            recommended_actions=("diagnose_ai",),
        )
    if "active blocking icm" in low:
        return RemediationSpec(
            category="domain_blocker",
            system=f"Rollout Health HOLD — {stage_name}",
            headline="Active Sev 0–2 or release-attributed IcM detected during bake.",
            steps=(
                "Open the linked IcM incident(s) and assess customer impact (run `/release-monitoring-report` from AI Assistance if needed).",
                "Halt the rollout in Google Play Console if customer-impacting, click **Retry Step** once the IcM is mitigated/resolved, or click **✓ Mark Completed Manually** if confirmed unrelated.",
            ),
            recommended_actions=("open_link", "diagnose_ai", "retry_step", "complete_manually"),
        )
    if "anr rate" in low:
        return RemediationSpec(
            category="rollout_signal_hold",
            system=f"Google Play Console HOLD — {stage_name}",
            headline="Google Play Console flagged an ANR spike during bake.",
            steps=(
                "Open **Google Play Console** via the link below to inspect ANR vitals (or run `/release-monitoring-report` from AI Assistance).",
                "Halt the rollout in Google Play Console if customer-impacting, or click **✓ Mark Completed Manually** with an audit note if confirmed safe/unrelated.",
            ),
            recommended_actions=("open_link", "complete_manually", "diagnose_ai"),
        )
    if "not_approved" in low:
        return RemediationSpec(
            category="domain_blocker",
            system=f"Google Play Console HOLD — {stage_name}",
            headline="Google Play Console flagged a store rejection during bake.",
            steps=(
                "Open **Google Play Console** via the link below to inspect the track review status and resolve the rejection.",
                "Click **Retry Step** once the release is approved in Play Console.",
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


_HALT_HOTFIX_LINKS: tuple[dict[str, str], ...] = (
    {
        "name": "Auth App Hotfix & Deployment Troubleshooting Guide",
        "url": "https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/microsoft-authenticator/microsoft-authenticator/android/onboarding-to-android-and-authenticator/authappdeploymenttroubleshooting",
    },
    {
        "name": "Broker Libraries Cherry-Pick / Hotfix Guide",
        "url": "https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android/android-auth-libraries/releases/internal-release-checklist/cherry-pick-process-for-broker-libraries",
    },
)


def make_bake_knowledge(
    *,
    ring_label: str,
    stage_id: str,
    play_track: str,
    next_step_label: str,
    adoption_rule: str,
) -> dict[str, Any]:
    """Build aligned Task Guide, FAQs, and Halt/Hotfix SOPs for a Phase-6 `monitor.bake_*` step."""
    return {
        "summary": (
            f"Monitor {ring_label} bake for 2 business days ({adoption_rule}) using unified Play Console, "
            "Kusto (13 Auth + Broker MVs), IcM/Aria, and optional App Center signals."
        ),
        "what": (
            f"Verifies `{stage_id}` succeeded on `AndroidBuildRelease` (397224) and keeps this step "
            f"**In Progress (`in_flight`)** on every 2-hour Auto-Drain (`07:00–19:00` local) until all "
            f"bake conditions clear (2 business days + {adoption_rule} + zero active anomalies + zero "
            f"degraded required signals), then unlocks `{next_step_label}`.\n\n"
            "Every drain refreshes the live **📊 Rollout Report** tab with:\n"
            "- **Google Play Console (Key Vault API, requires MSFT VPN):** track review (`NOT_APPROVED`), "
            "user-perceived ANR (`< 0.47%`), Crash (`< 1.09%` & baseline ratio), slow-start/render, top ANR/Crash "
            "`errorIssues` (true historical `First VC`, tiered `NEW · Anomaly` vs `NEW · Watch`), and 1–2★ Play reviews.\n"
            "- **Kusto Telemetry (14d vs. baseline, `≥ 500` device floor):** Adoption / Beta Fleet Share, all 13 "
            "Authenticator MV scenarios, and Broker health (Host-Scoped `com.azure.authenticator` + Fleet & P50–P99 latency).\n"
            "- **IcM & Aria Alerts (team `78848`):** Active/Mitigating Sev `0–2` or version-attributed Sev `3`.\n"
            "- **App Center Crashes (optional):** Crashes/1k devices + net-new Java crash signatures when "
            "`~/.android-release-reports/appcenter.token` is configured.\n"
            "- **Tier 2 AI Causal Deep-Dive:** Runs automatically once per business day and immediately on any "
            "new anomaly (plus on-demand via **✨ Run AI Deep-Dive**).\n"
        ),
        "who": (
            "Automated by Release Console (Auto-Drain every 2h). Anomalies and degraded signals (e.g., off-VPN "
            "Key Vault `401`) email **only the release owner** (deduplicated). Partner-facing HOLD emails are "
            "never auto-sent — send manually from **📣 Communications** if you halt.\n"
        ),
        "where": [
            f"Release Console: **📊 Rollout Report** sub-tab (auto-updated HTML under `~/android-release-reports/`)",
            f"Pipeline: `msazure/One` `AndroidBuildRelease` (def `397224`, stage `{stage_id}`)",
            f"Google Play Console (`{play_track}` track via Key Vault RS256 — requires MSFT VPN)",
            "Kusto ADX (`Authenticator` 13 MVs + `ad-accounts-android-otel` Broker MVs), IcM (`78848`), App Center (optional)",
        ],
        "how": (
            "**Normal bake:** Open the **📊 Rollout Report** tab to monitor trends or click **↻ Refresh Signals** / "
            "**✨ Run AI Deep-Dive** anytime. Once 2 business days + adoption pass with zero anomalies/degraded signals, "
            "the step completes automatically.\n\n"
            "**If an Anomaly or Degraded signal fires:**\n"
            "1. Open **📊 Rollout Report** (or run `/release-monitoring-report` from **✨ AI Assistance** for deep OS/OEM/span/PR triage).\n"
            "2. If degraded due to Key Vault `401`, connect to **MSFT VPN** and run `az login`, then click **↻ Refresh Signals**.\n"
            "3. If confirmed benign/external and approved by the team, you may override via **Mark Complete**.\n\n"
            "**🚨 Emergency Halt Procedure (you have unilateral authority — halt first, notify after):**\n"
            "1. **Halt in Google Play Console** *(required — the Console header `⏸ Halt` button ONLY pauses local automation and does NOT stop Play Store)*: "
            "open Google Play Console → *Production* (or *Beta*) → *Releases* → active release → **Halt rollout**. "
            "*(Halting stops new installs but does not roll back already-installed devices; promote the previous stable version to 100% if rollback is needed.)*\n"
            "2. Click **⏸ Halt** in Release Console's top header to freeze Auto-Drain and notifications.\n"
            "3. **Notify within 30 minutes:** post in **Android Core Team** Teams chat (version, reason, crash signature, rollout %), "
            "send `[HALTED] Auth App v<version> — <reason>` to `MAuthenticatorRel@microsoft.com` (CC `windevxeng@microsoft.com`) "
            "from **📣 Communications**, and alert On-Call (IcM `78848`) & your team lead/EM.\n\n"
            "**🔥 Hotfix Procedure (P0/P1 release regressions or customer blockers with an IcM only):**\n"
            "- **Auth App hotfix:** cherry-pick the fix onto the `AD-MFA-phonefactor-phoneApp-android` release/hotfix branch, "
            "queue `AndroidBuild-1ES` (`355246`) → auto-triggers a new `AndroidBuildRelease` (`397224`) run → **Rerun** "
            "`rollout_start.identify_auth_build` with `build_id=<new_355246_id>` to re-pin the hotfix and roll out Alpha → Beta → Prod.\n"
            "- **Broker / MSAL / Common hotfix:** follow the Broker Libraries Cherry-Pick Guide, publish the patched SDK, "
            "and ingest it into the Auth App release/hotfix branch before rebuilding `355246`.\n"
        ),
        "links": [
            *_HALT_HOTFIX_LINKS,
            {"name": "Google Play Console Dashboard", "url": coords.link("play_console")},
            {"name": "App Center Crashes", "url": coords.link("appcenter_crashes")},
            {"name": "Crash Tracking Parent Feature (AB#3380391)", "url": coords.link("crash_parent_feature")},
        ],
        "faqs": [
            {
                "q": "Does the top header `⏸ Halt` button halt the Google Play Store rollout?",
                "a": "No. Our Google Play API service account is strictly read-only. The header `⏸ Halt` button pauses local Release Console automation and emails only — you must click **Halt rollout** directly in the Google Play Console web UI to stop new installs.",
            },
            {
                "q": "Why did this step stay `In Progress` instead of `Done` after 2 business days?",
                "a": "Auto-completion is held whenever eligible-pool adoption is below target, an active Anomaly exists, or a required signal is Degraded (for example, Play Console Key Vault `401` while off MSFT VPN). Resolve the issue and click **↻ Refresh Signals**, or use **Mark Complete** if approved.",
            },
            {
                "q": "How do I enable App Center Crashes in the Rollout Report?",
                "a": "Run `pwsh -File .github/skills/release-monitoring-report/assets/scripts/preflight-appcenter.ps1 -Setup` once in a terminal to store a Read-only App Center User API token in `~/.android-release-reports/appcenter.token`, then click **↻ Refresh Signals**.",
            },
            {
                "q": "How do I compare against a specific baseline version instead of the auto-resolved one?",
                "a": "Click **Rerun Step** and pass `baseline_version=<e.g. 6.2611.7583>`. The override persists across subsequent 2-hour drains for this ring.",
            },
            {
                "q": "Who gets emailed when an anomaly or VPN issue is detected?",
                "a": "Only the release owner (`owner_email`), deduplicated per alert signature (with a morning reminder if still unresolved and a Cleared notice when recovered). Partner-facing HOLD updates to `MAuthenticatorRel@microsoft.com` are never auto-sent.",
            },
        ],
    }
