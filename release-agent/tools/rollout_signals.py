# Copyright (c) Microsoft Corporation. All rights reserved.
"""Unified Phase-6 rollout monitoring signals (Kusto Adoption + Full Authenticator & Broker
version-over-version MVs + Active IcM/Aria Scan + Optional App Center Crashes).

Bottom-layer provider module (`tools/`): never imports `orchestrator` or `steps`.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import re
import shutil
import subprocess
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

from tools.coordinates import coords

# Fast, high-volume Authenticator MV recommended by `release-monitoring-report/assets/queries/README.md`
# as the cheap alternative to scanning raw `union *`.
ADOPTION_MV = "Entra_MFA_Push_Notification_And_CheckForAuth_MV_V1"
APPCENTER_BASE = "https://api.appcenter.ms/v0.1"
DEFAULT_APPCENTER_TOKEN_REL = os.path.join(".android-release-reports", "appcenter.token")
_SAFE_VERSION_RE = re.compile(r"^[0-9A-Za-z._-]+$")
_NATIVE_FRAME_RE = re.compile(r"(0x[0-9a-fA-F]+|\.so\b|lib[a-z0-9_]+\.so)", re.IGNORECASE)


def _kusto_window_dates(days: int, now_utc: datetime | None = None) -> tuple[str, str]:
    end_dt = (now_utc or datetime.now(timezone.utc)).date()
    start_dt = end_dt - timedelta(days=max(1, int(days)))
    return start_dt.isoformat(), end_dt.isoformat()


def _safe_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        f = float(val)
        return f if (f == f) else None  # guard NaN
    except (TypeError, ValueError):
        return None


def _safe_int(val: Any) -> int:
    try:
        return int(float(val or 0))
    except (TypeError, ValueError):
        return 0


def classify_delta(
    delta_pp: float | None,
    *,
    lower_is_better: bool = False,
    volume: int | None = None,
    volume_floor: int | None = None,
    watch_pp: float | None = None,
    anomaly_pp: float | None = None,
) -> str:
    """Classify a percentage-point delta (`current - baseline`) with volume-floor guard.

    Returns one of: `'ok' | 'improved' | 'watch' | 'anomaly' | 'low_volume' | 'no_data'`.
    """
    if delta_pp is None:
        return "no_data"
    v_floor = int(volume_floor if volume_floor is not None else coords.monitoring("kusto_volume_floor"))
    w_thr = float(watch_pp if watch_pp is not None else coords.monitoring("kusto_watch_pp"))
    a_thr = float(anomaly_pp if anomaly_pp is not None else coords.monitoring("kusto_anomaly_pp"))
    if volume is not None and volume < v_floor:
        return "low_volume"
    bad_delta = delta_pp if lower_is_better else -delta_pp
    if bad_delta >= a_thr:
        return "anomaly"
    if bad_delta >= w_thr:
        return "watch"
    if (-bad_delta) >= w_thr:
        return "improved"
    return "ok"


_TRANSIENT_KUSTO_RE = re.compile(
    r"(?:serverbusy|@permanent\"?\s*:\s*false|partial query failure|kustodatastreamexception|"
    r"internal service error|too many requests|service unavailable|temporarily unavailable|"
    r"timed\s*out|timeout|throttl|http\s*(?:429|502|503|504|520)|\brest\(\s*(?:429|502|503|504)\b|"
    r"@failurecode\"?\s*:\s*(?:503|520))",
    re.IGNORECASE,
)


def is_transient_kusto_error(detail: str) -> bool:
    """Return True when a Kusto failure string reflects transient cluster/storage throttling or timeout."""
    return bool(_TRANSIENT_KUSTO_RE.search(str(detail or "")))


def summarize_kusto_error(detail: str, *, max_len: int = 220) -> str:
    """Compress verbose Kusto JSON error payloads into a concise, readable summary."""
    txt = str(detail or "").strip()
    if not txt:
        return "Kusto query unavailable"
    low = txt.lower()
    if "serverbusy" in low or "rest(503" in low:
        cluster_m = re.search(r'"serviceAlias"\s*:\s*"([^"]+)"', txt)
        alias = f" on {cluster_m.group(1)}" if cluster_m else ""
        return f"Kusto transient 503 ServerBusy{alias} (Azure storage throttling)"
    msg_m = re.search(r'"@message"\s*:\s*"((?:\\.|[^"\\])+)"', txt)
    if msg_m:
        cleaned = msg_m.group(1).replace('\\"', '"').replace("\\n", " ").strip()
        return cleaned[:max_len]
    return txt[:max_len]


def kusto_error_hint(detail: str) -> str:
    """Return an accurate remediation hint distinguishing timeouts / 503s from auth issues."""
    low = str(detail or "").lower()
    if "timed out" in low or "timeout" in low:
        return "Kusto query timed out waiting for ADX/MCP response — retry refresh; no action needed on `az login`."
    if is_transient_kusto_error(detail):
        return "Transient Azure Kusto server/storage throttling (503 ServerBusy) — retry refresh; no action needed on `az login` or MCP."
    return "Check Copilot Agency `kusto` MCP or run `az login`."


def run_kusto_with_retry(
    attempt_fn: Callable[[], tuple[bool, list[dict[str, Any]], str]],
    *,
    max_attempts: int = 3,
    base_delay: float = 1.5,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> tuple[bool, list[dict[str, Any]], str]:
    """Retry a Kusto query helper briefly only on transient server/storage errors."""
    attempts = max(1, int(max_attempts))
    last: tuple[bool, list[dict[str, Any]], str] = (False, [], "Kusto query failed")
    for idx in range(attempts):
        ok, rows, detail = attempt_fn()
        last = (ok, rows, detail)
        if ok or idx + 1 >= attempts or not is_transient_kusto_error(detail):
            return last
        delay = float(base_delay) * (2 ** idx)
        if delay > 0:
            sleep_fn(delay)
    return last


def _kusto_rest_query(
    cluster_uri: str,
    database: str,
    kql: str,
    *,
    timeout: int = 180,
) -> tuple[bool, list[dict[str, Any]], str]:
    """Execute one read-only KQL query against `cluster_uri` using the local `az` Entra token."""
    az = shutil.which("az")
    if not az:
        return (False, [], "az CLI not found")
    cluster = cluster_uri.rstrip("/")
    try:
        tok = subprocess.run(
            [az, "account", "get-access-token", "--resource", cluster, "--query", "accessToken", "-o", "tsv"],
            capture_output=True,
            text=True,
            timeout=45,
            encoding="utf-8",
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return (False, [], f"failed to acquire Kusto token: {exc}")
    token = (tok.stdout or "").strip()
    if tok.returncode != 0 or not token:
        return (False, [], "AUTH: could not acquire Kusto token (run `az login`)")

    payload = json.dumps({"db": database, "csl": kql}).encode("utf-8")

    def _once() -> tuple[bool, list[dict[str, Any]], str]:
        req = urllib.request.Request(
            f"{cluster}/v2/rest/query",
            data=payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                frames = json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            body_snippet = ""
            try:
                body_snippet = exc.read().decode("utf-8", "replace")[:300]
            except Exception:  # noqa: BLE001
                pass
            suffix = f": {body_snippet}" if body_snippet else ""
            return (False, [], f"Kusto HTTP {exc.code}{suffix}")
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            return (False, [], f"Kusto query failed: {exc}")

        primary = next(
            (
                f for f in (frames if isinstance(frames, list) else [])
                if isinstance(f, dict) and f.get("FrameType") == "DataTable" and f.get("TableKind") == "PrimaryResult"
            ),
            None,
        )
        if not primary:
            return (False, [], "Kusto response contained no PrimaryResult table")
        cols = [c.get("ColumnName") for c in (primary.get("Columns") or []) if isinstance(c, dict)]
        rows = [
            {cols[i]: row[i] for i in range(min(len(cols), len(row)))}
            for row in (primary.get("Rows") or [])
            if isinstance(row, list)
        ]
        return (True, rows, "")

    return run_kusto_with_retry(_once)


def query_adoption_ratio(
    app_version: str,
    ring_pct: float,
    *,
    cluster_uri: str | None = None,
    database: str | None = None,
    days: int = 7,
    timeout: int = 180,
    query_fn: Callable[..., tuple[bool, list[dict[str, Any]], str]] = _kusto_rest_query,
) -> dict[str, Any]:
    """Compute eligible-pool adoption % for `app_version` at `ring_pct` (e.g. 5, 25, 50).

    Uses the latest complete UTC day (`EventDate < startofday(now())`) from the past `days`
    lookback so `VersionDevices` / `FleetDevices` are true single-day DAU (avoiding both
    7-day device-day double-counting and 7x dilution on Day-1/Day-2 rollouts).

    Formula:
        fleet_share_pct = 100 * version_devices / fleet_devices
        eligible_pool   = fleet_devices * (ring_pct / 100)
        adoption_pct    = min(100.0, 100 * version_devices / eligible_pool)
    """
    ver = str(app_version or "").strip()
    if not ver or not _SAFE_VERSION_RE.match(ver):
        return {"status": "unavailable", "detail": f"invalid app version: {app_version!r}"}
    cluster = cluster_uri or coords.monitoring("adx_cluster")
    db = database or coords.monitoring("adx_database")
    lookback = max(1, int(days))
    kql = (
        f"{ADOPTION_MV}\n"
        f"| where EventDate >= ago({lookback}d) and EventDate < startofday(now())\n"
        f"| where isnotempty(AppVersion)\n"
        f"| summarize\n"
        f"    FleetDevices = sum(NotificationInitiatedDCount),\n"
        f'    VersionDevices = sumif(NotificationInitiatedDCount, AppVersion == "{ver}")\n'
        f"    by Day = startofday(EventDate)\n"
        f"| where FleetDevices > 0\n"
        f"| top 1 by Day desc\n"
        f'| project FleetDevices, VersionDevices, SampleDate = format_datetime(Day, "yyyy-MM-dd")\n'
    )
    ok, rows, detail = query_fn(cluster, db, kql, timeout=timeout)
    if not ok:
        return {"status": "unavailable", "detail": detail}
    row = rows[0] if rows else {}
    fleet = int(row.get("FleetDevices") or 0)
    version_devs = int(row.get("VersionDevices") or 0)
    sample_date = str(row.get("SampleDate") or "").strip() or None
    eligible = fleet * (float(ring_pct) / 100.0)
    fleet_share_pct = round(100.0 * version_devs / fleet, 2) if fleet > 0 else 0.0
    raw_adoption_pct = round(100.0 * version_devs / eligible, 1) if eligible > 0 else 0.0
    adoption_pct = min(100.0, raw_adoption_pct)
    return {
        "status": "ok",
        "app_version": ver,
        "ring_pct": float(ring_pct),
        "version_devices": version_devs,
        "fleet_devices": fleet,
        "fleet_share_pct": fleet_share_pct,
        "eligible_pool": int(round(eligible)),
        "raw_adoption_pct": raw_adoption_pct,
        "adoption_pct": adoption_pct,
        "sample_date": sample_date,
        "metric_basis": "latest_complete_day_dau",
        "window_days": 1,
    }


def _extract_incidents(payload: Any) -> list[dict[str, Any]]:
    """Normalize Agency IcM `search_incidents` payloads across dict/JSON-string shapes."""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return []
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if isinstance(payload, dict):
        for key in ("items", "incidents", "value", "results"):
            val = payload.get(key)
            if isinstance(val, list):
                return [item for item in val if isinstance(item, dict)]
        if "text" in payload and isinstance(payload["text"], str):
            return _extract_incidents(payload["text"])
    return []


def query_active_release_icms(
    app_version: str | None = None,
    *,
    broker_version: str | None = None,
    team_id: int | None = None,
    mcp_caller: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Check for active/mitigating Sev 0-2 or version-attributed IcMs on the Android Shield team."""
    owning_team = int(team_id or coords.monitoring("icm_team_id"))
    if mcp_caller is None:
        return {
            "status": "unavailable",
            "team_id": owning_team,
            "blocking": [],
            "other_active_count": 0,
            "detail": "ICM MCP unavailable: no mcp_caller supplied",
        }
    caller = mcp_caller
    args = {
        "incidentAdvancedSearchRequest": {
            "owningTeamId": owning_team,
            "states": ["Active", "Mitigating"],
            "severity": ["0", "1", "2", "3"],
            "top": 100,
        }
    }
    try:
        raw = caller("icm", "search_incidents", args)
    except Exception as exc:  # noqa: BLE001
        return {
            "status": "unavailable",
            "team_id": owning_team,
            "blocking": [],
            "other_active_count": 0,
            "detail": f"ICM MCP unavailable: {exc}",
        }

    incidents = _extract_incidents(raw)
    if len(incidents) >= 100:
        # Guard against a high-volume Sev 3 queue truncating Sev 0-2 incidents.
        try:
            sev02_raw = caller(
                "icm",
                "search_incidents",
                {
                    "incidentAdvancedSearchRequest": {
                        "owningTeamId": owning_team,
                        "states": ["Active", "Mitigating"],
                        "severity": ["0", "1", "2"],
                        "top": 50,
                    }
                },
            )
            seen_ids = {
                str(i.get("id") or i.get("Id") or i.get("incidentId") or "")
                for i in incidents
            }
            for extra in _extract_incidents(sev02_raw):
                eid = str(extra.get("id") or extra.get("Id") or extra.get("incidentId") or "")
                if not eid or eid not in seen_ids:
                    incidents.append(extra)
                    if eid:
                        seen_ids.add(eid)
        except Exception:  # noqa: BLE001
            pass
    needles = [str(v).strip().casefold() for v in (app_version, broker_version) if v and str(v).strip()]
    blocking: list[dict[str, Any]] = []
    other = 0
    for inc in incidents:
        sev_raw = inc.get("severity", inc.get("Severity"))
        try:
            sev = int(sev_raw)
        except (TypeError, ValueError):
            sev = 3
        title = str(inc.get("title") or inc.get("Title") or "").strip()
        summary = str(inc.get("summary") or inc.get("Summary") or inc.get("keywords") or "").strip()
        haystack = f"{title} {summary}".casefold()
        version_match = any(n in haystack for n in needles)
        is_aria = title.casefold().startswith("aria detected")
        if sev <= 2 or version_match:
            iid = inc.get("id") or inc.get("Id") or inc.get("incidentId")
            blocking.append({
                "id": str(iid) if iid is not None else "",
                "severity": sev,
                "state": str(inc.get("status") or inc.get("state") or inc.get("State") or "Active"),
                "title": title[:160],
                "is_aria_alert": is_aria,
                "reason": (
                    ("Aria " if is_aria else "")
                    + (f"Sev{sev}" if sev <= 2 else f"mentions {app_version or broker_version}")
                ),
                "url": f"https://portal.microsofticm.com/imp/v5/incidents/details/{iid}/summary" if iid else "",
            })
        else:
            other += 1

    return {
        "status": "ok",
        "team_id": owning_team,
        "blocking": blocking,
        "aria_alert_count": sum(1 for c in blocking if c.get("is_aria_alert")),
        "other_active_count": other,
    }


def resolve_auth_baseline_versions(
    app_version: str,
    *,
    cluster_uri: str | None = None,
    database: str | None = None,
    days: int | None = None,
    timeout: int = 180,
    query_fn: Callable[..., tuple[bool, list[dict[str, Any]], str]] = _kusto_rest_query,
) -> dict[str, Any]:
    """Auto-resolve the highest-volume prior Authenticator `AppVersion`s via the fast MFA MV."""
    ver = str(app_version or "").strip()
    if not ver or not _SAFE_VERSION_RE.match(ver):
        return {"status": "unavailable", "detail": f"invalid app version: {app_version!r}"}
    win_days = max(1, int(days if days is not None else coords.monitoring("auth_kusto_window_days")))
    cluster = cluster_uri or coords.monitoring("adx_cluster")
    db = database or coords.monitoring("adx_database")
    kql = (
        f"{ADOPTION_MV}\n"
        f"| where EventDate >= ago({win_days}d)\n"
        f"| where isnotempty(AppVersion)\n"
        f"| summarize Devices = sum(NotificationInitiatedDCount) by AppVersion\n"
        f"| where Devices > 50\n"
        f"| order by Devices desc\n"
        f"| take 12\n"
    )
    ok, rows, detail = query_fn(cluster, db, kql, timeout=timeout)
    if not ok:
        return {"status": "unavailable", "detail": detail}
    cur_devs = 0
    priors: list[dict[str, Any]] = []
    for row in rows:
        v = str(row.get("AppVersion") or "").strip()
        devs = _safe_int(row.get("Devices"))
        if not v:
            continue
        if v == ver:
            cur_devs = devs
        elif _SAFE_VERSION_RE.match(v):
            priors.append({"version": v, "devices": devs})
    baseline = priors[0]["version"] if priors else None
    baseline_devs = priors[0]["devices"] if priors else 0
    return {
        "status": "ok",
        "app_version": ver,
        "version_devices": cur_devs,
        "baseline_version": baseline,
        "baseline_devices": baseline_devs,
        "prior_versions": [p["version"] for p in priors[:4]],
        "window_days": win_days,
    }


# Canonical 9 single-MV Registration / Authentication scenarios (event-count basis matching ADX dashboard & release-monitoring-report).
_AUTH_OUTCOME_SCENARIOS: tuple[tuple[str, str, str, str, str], ...] = (
    ("Passkey WebAuthN Reg", "Passkey_WebAuthN_Registration_MV_V1", "Initiated", "Succeeded", "Failed"),
    ("Passkey InApp Reg", "Passkey_InApp_Registration_MV_V1", "Initiated", "Succeeded", "Failed"),
    ("Passkey WebAuthN Auth", "Passkey_WebAuthN_Authentication_MV_V1", "Initiated", "Succeeded", "Failed"),
    ("Entra MFA Reg (QR)", "Entra_MFA_Registration_QR_Code_Flow_MV_V1", "Initiated", "Succeeded", "Failed"),
    (
        "Entra MFA Reg (No-QR)",
        "(union Entra_MFA_Registration_Manual_Flow_MV_V1, Entra_MFA_Registration_Non_QR_Code_Flow_MV_V1)",
        "Initiated",
        "Succeeded",
        "Failed",
    ),
    ("Entra PSI Reg", "Entra_PSI_Registration_MV_V1", "Initiated", "Succeeded", "Failed"),
    (
        "Entra PSI PN-Reg",
        "Entra_PSI_Push_Notification_Registration_MV_V1",
        "RegistrationStarted",
        "RegistrationSucceeded",
        "RegistrationFailed",
    ),
    ("MSA NGC Reg", "Entra_MSA_NGC_Registration_MV_V1", "Initiated", "Succeeded", "Failed"),
    ("MSA SA Reg", "Entra_MSA_SA_Registration_MV_V1", "Initiated", "Succeeded", "Failed"),
)

# Canonical 4 Push-Notification + CheckForAuth families (two-table join + reacted split, event-count basis).
_AUTH_PN_FAMILIES: tuple[tuple[str, str, str, str, str, str], ...] = (
    (
        "Entra MFA PN+CFA",
        "Entra_MFA_Push_Notification_And_CheckForAuth_MV_V1",
        "NotificationInitiated",
        "Entra_MFA_Push_Notification_And_CheckForAuth_Results_MV_V1",
        "RequestTimeInitiated",
        "",
    ),
    (
        "Entra PSI PN+CFA",
        "Entra_PSI_Push_Notification_And_CheckForAuth_MV_V1",
        "NotificationInitiated",
        "Entra_PSI_Push_Notification_And_CheckForAuth_Results_MV_V1",
        "RequestTimeInitiated",
        "",
    ),
    (
        "MSA NGC PN+CFA",
        "Entra_MSA_Push_Notification_And_CheckForAuth_MV_V1",
        "NotificationReceivedInitiated",
        "Entra_MSA_Push_Notification_And_CheckForAuth_Results_MV_V1",
        "SessionTimeInitiated",
        '| where IsNGC == "true"',
    ),
    (
        "MSA SA PN+CFA",
        "Entra_MSA_Push_Notification_And_CheckForAuth_MV_V1",
        "NotificationReceivedInitiated",
        "Entra_MSA_Push_Notification_And_CheckForAuth_Results_MV_V1",
        "SessionTimeInitiated",
        '| where IsNGC == "false"',
    ),
)


def _build_auth_outcomes_kql(first_ver: str, second_ver: str, start_d: str, end_d: str) -> str:
    parts: list[str] = []
    for label, src, init_col, suc_col, fail_col in _AUTH_OUTCOME_SCENARIOS:
        parts.append(
            f'({src}\n'
            f'  | where EventDate >= startofday(datetime({start_d})) and EventDate <= endofday(datetime({end_d}))\n'
            f'  | where AppVersion in ("{first_ver}", "{second_ver}")\n'
            f'  | summarize Initiated = sum({init_col}), Succeeded = sum({suc_col}), Failed = sum({fail_col}) by AppVersion\n'
            f'  | extend Scenario = "{label}")'
        )
    body = "\n| union\n".join(parts)
    return (
        f"{body}\n"
        "| extend SuccessRate = round(case(Initiated > 0, 100.0 * todouble(Succeeded) / todouble(Initiated), 0.0), 2),\n"
        "         FailureRate = round(case(Initiated > 0, 100.0 * todouble(Failed)    / todouble(Initiated), 0.0), 2)\n"
        "| project Scenario, AppVersion, Initiated, Succeeded, Failed, SuccessRate, FailureRate\n"
    )


def _build_auth_pn_kql(first_ver: str, second_ver: str, start_d: str, end_d: str) -> str:
    let_blocks: list[str] = []
    union_names: list[str] = []
    for idx, (label, init_mv, init_col, res_mv, res_col, filt) in enumerate(_AUTH_PN_FAMILIES):
        i_name = f"i{idx}"
        r_name = f"r{idx}"
        j_name = f"j{idx}"
        flt_line = f"  {filt}\n" if filt else ""
        let_blocks.append(
            f"let {i_name} = {init_mv}\n"
            f"{flt_line}"
            f"  | where EventDate >= startofday(datetime({start_d})) and EventDate <= endofday(datetime({end_d}))\n"
            f'  | where AppVersion in ("{first_ver}", "{second_ver}")\n'
            f"  | summarize Initiated = sum({init_col}) by AppVersion;"
        )
        let_blocks.append(
            f"let {r_name} = {res_mv}\n"
            f"{flt_line}"
            f"  | where EventDate >= startofday(datetime({start_d})) and EventDate <= endofday(datetime({end_d}))\n"
            f'  | where AppVersion in ("{first_ver}", "{second_ver}")\n'
            f'  | where FinalResult in ("Approved", "Denied", "Error")\n'
            f"  | summarize Approved = sumif({res_col}, FinalResult == \"Approved\"),\n"
            f"              Denied   = sumif({res_col}, FinalResult == \"Denied\"),\n"
            f"              Error    = sumif({res_col}, FinalResult == \"Error\") by AppVersion;"
        )
        let_blocks.append(
            f"let {j_name} = {i_name}\n"
            f"  | join kind=leftouter {r_name} on AppVersion\n"
            f"  | extend Approved = coalesce(Approved, 0), Denied = coalesce(Denied, 0), Error = coalesce(Error, 0)\n"
            f"  | extend Completed = Approved + Denied, Reacted = Approved + Denied + Error\n"
            f"  | extend CompletionRate = round(case(Initiated > 0, 100.0 * todouble(Completed) / todouble(Initiated), 0.0), 2),\n"
            f"           ErrorRate = round(case(Reacted > 0, 100.0 * todouble(Error) / todouble(Reacted), 0.0), 2),\n"
            f"           ApprovedRate = round(case(Reacted > 0, 100.0 * todouble(Approved) / todouble(Reacted), 0.0), 2),\n"
            f'           Scenario = "{label}"\n'
            f"  | project Scenario, AppVersion, Initiated, Completed, Approved, Denied, Error, CompletionRate, ErrorRate, ApprovedRate;"
        )
        union_names.append(j_name)
    return "\n".join(let_blocks) + "\nunion " + ", ".join(union_names) + "\n"


def query_authenticator_health(
    app_version: str,
    baseline_version: str | None,
    *,
    cluster_uri: str | None = None,
    database: str | None = None,
    days: int | None = None,
    now_utc: datetime | None = None,
    timeout: int = 180,
    query_fn: Callable[..., tuple[bool, list[dict[str, Any]], str]] = _kusto_rest_query,
) -> dict[str, Any]:
    """Query all 13 Authenticator MV scenarios (9 Reg/Auth + 4 PN+CFA w/ reacted split) vs baseline."""
    ver = str(app_version or "").strip()
    base = str(baseline_version or "").strip()
    if not ver or not _SAFE_VERSION_RE.match(ver):
        return {"status": "unavailable", "detail": f"invalid app version: {app_version!r}"}
    if not base or not _SAFE_VERSION_RE.match(base):
        return {"status": "unavailable", "detail": "no baseline Authenticator version resolved"}
    win_days = max(1, int(days if days is not None else coords.monitoring("auth_kusto_window_days")))
    start_d, end_d = _kusto_window_dates(win_days, now_utc)
    cluster = cluster_uri or coords.monitoring("adx_cluster")
    db = database or coords.monitoring("adx_database")

    ok_out, rows_out, err_out = query_fn(
        cluster, db, _build_auth_outcomes_kql(ver, base, start_d, end_d), timeout=timeout
    )
    ok_pn, rows_pn, err_pn = query_fn(
        cluster, db, _build_auth_pn_kql(ver, base, start_d, end_d), timeout=timeout
    )
    if not ok_out and not ok_pn:
        return {"status": "unavailable", "detail": f"Auth outcomes ({err_out}); PN+CFA ({err_pn})"}

    def _pair_rows(rows: list[dict[str, Any]]) -> dict[str, dict[str, dict[str, Any]]]:
        grouped: dict[str, dict[str, dict[str, Any]]] = {}
        for r in rows:
            sc = str(r.get("Scenario") or "").strip()
            av = str(r.get("AppVersion") or "").strip()
            if sc and av:
                grouped.setdefault(sc, {})[av] = r
        return grouped

    out_map = _pair_rows(rows_out if ok_out else [])
    pn_map = _pair_rows(rows_pn if ok_pn else [])
    scenarios: list[dict[str, Any]] = []

    for label, *_ in _AUTH_OUTCOME_SCENARIOS:
        pair = out_map.get(label) or {}
        c_row = pair.get(ver) or {}
        b_row = pair.get(base) or {}
        c_rate = _safe_float(c_row.get("SuccessRate"))
        b_rate = _safe_float(b_row.get("SuccessRate"))
        delta = round(c_rate - b_rate, 2) if (c_rate is not None and b_rate is not None) else None
        c_vol = _safe_int(c_row.get("Initiated"))
        b_vol = _safe_int(b_row.get("Initiated"))
        scenarios.append({
            "scenario": label,
            "family": "outcome",
            "metric": "SuccessRate",
            "current_pct": c_rate,
            "baseline_pct": b_rate,
            "delta_pp": delta,
            "current_volume": c_vol,
            "baseline_volume": b_vol,
            "failure_rate_pct": _safe_float(c_row.get("FailureRate")),
            "baseline_failure_rate_pct": _safe_float(b_row.get("FailureRate")),
            "verdict": classify_delta(delta, lower_is_better=False, volume=c_vol),
        })

    for label, *_ in _AUTH_PN_FAMILIES:
        pair = pn_map.get(label) or {}
        c_row = pair.get(ver) or {}
        b_row = pair.get(base) or {}
        c_rate = _safe_float(c_row.get("CompletionRate"))
        b_rate = _safe_float(b_row.get("CompletionRate"))
        delta = round(c_rate - b_rate, 2) if (c_rate is not None and b_rate is not None) else None
        c_err = _safe_float(c_row.get("ErrorRate"))
        b_err = _safe_float(b_row.get("ErrorRate"))
        err_delta = round(c_err - b_err, 2) if (c_err is not None and b_err is not None) else None
        c_vol = _safe_int(c_row.get("Initiated"))
        b_vol = _safe_int(b_row.get("Initiated"))
        v_comp = classify_delta(delta, lower_is_better=False, volume=c_vol)
        v_err = classify_delta(err_delta, lower_is_better=True, volume=c_vol)
        rank = {"anomaly": 3, "watch": 2, "low_volume": 1, "ok": 0, "improved": 0, "no_data": 0}
        combined = v_err if rank.get(v_err, 0) > rank.get(v_comp, 0) else v_comp
        scenarios.append({
            "scenario": label,
            "family": "pn_cfa",
            "metric": "CompletionRate",
            "current_pct": c_rate,
            "baseline_pct": b_rate,
            "delta_pp": delta,
            "current_volume": c_vol,
            "baseline_volume": b_vol,
            "error_rate_pct": c_err,
            "baseline_error_rate_pct": b_err,
            "error_delta_pp": err_delta,
            "approved_rate_pct": _safe_float(c_row.get("ApprovedRate")),
            "verdict": combined,
        })

    anomalies = [s for s in scenarios if s["verdict"] == "anomaly"]
    watches = [s for s in scenarios if s["verdict"] == "watch"]
    partial_err = "; ".join(e for ok_flag, e in ((ok_out, err_out), (ok_pn, err_pn)) if not ok_flag and e)
    return {
        "status": "ok",
        "app_version": ver,
        "baseline_version": base,
        "window_days": win_days,
        "scenarios": scenarios,
        "anomaly_count": len(anomalies),
        "watch_count": len(watches),
        **({"partial_error": partial_err} if partial_err else {}),
    }


def resolve_broker_baseline_version(
    broker_version: str,
    *,
    cluster_uri: str | None = None,
    database: str | None = None,
    days: int | None = None,
    now_utc: datetime | None = None,
    timeout: int = 180,
    query_fn: Callable[..., tuple[bool, list[dict[str, Any]], str]] = _kusto_rest_query,
) -> dict[str, Any]:
    """Resolve the highest-volume prior `broker_version` from `BrokerAdoptionStatsUpdated`."""
    bver = str(broker_version or "").strip()
    if not bver or not _SAFE_VERSION_RE.match(bver):
        return {"status": "unavailable", "detail": f"invalid broker version: {broker_version!r}"}
    win_days = max(1, int(days if days is not None else coords.monitoring("kusto_window_days")))
    start_d, end_d = _kusto_window_dates(win_days, now_utc)
    cluster = cluster_uri or coords.monitoring("broker_adx_cluster")
    db = database or coords.monitoring("broker_adx_database")
    kql = (
        "materialized_view('BrokerAdoptionStatsUpdated')\n"
        f"| where EventInfo_Time between (datetime({start_d}) .. datetime({end_d}))\n"
        "| summarize Devices = dcount_hll(hll_merge(countDevicesHll)) by broker_version\n"
        "| where Devices > 50\n"
        "| order by Devices desc\n"
        "| take 10\n"
    )
    ok, rows, detail = query_fn(cluster, db, kql, timeout=timeout)
    if not ok:
        return {"status": "unavailable", "detail": detail}
    baseline = None
    cur_devs = 0
    base_devs = 0
    for row in rows:
        v = str(row.get("broker_version") or "").strip()
        devs = _safe_int(row.get("Devices"))
        if not v:
            continue
        if v == bver:
            cur_devs = devs
        elif baseline is None and _SAFE_VERSION_RE.match(v):
            baseline = v
            base_devs = devs
    return {
        "status": "ok",
        "broker_version": bver,
        "version_devices": cur_devs,
        "baseline_version": baseline,
        "baseline_devices": base_devs,
    }


def query_broker_health(
    app_version: str,
    baseline_app_version: str | None,
    *,
    broker_version: str | None = None,
    baseline_broker_version: str | None = None,
    package_name: str | None = None,
    cluster_uri: str | None = None,
    database: str | None = None,
    days: int | None = None,
    now_utc: datetime | None = None,
    timeout: int = 180,
    query_fn: Callable[..., tuple[bool, list[dict[str, Any]], str]] = _kusto_rest_query,
) -> dict[str, Any]:
    """Query Broker health both host-scoped (`com.azure.authenticator` by `AppInfo_Version`)
    and fleet-wide (`broker_version`: reliability, error rate, P50-P99 latency, top error movers)."""
    ver = str(app_version or "").strip()
    base = str(baseline_app_version or "").strip()
    if not ver or not _SAFE_VERSION_RE.match(ver):
        return {"status": "unavailable", "detail": f"invalid app version: {app_version!r}"}
    if not base or not _SAFE_VERSION_RE.match(base):
        return {"status": "unavailable", "detail": "no baseline app version resolved for host-scoped Broker check"}

    pkg = package_name or coords.monitoring("package_name")
    win_days = max(1, int(days if days is not None else coords.monitoring("kusto_window_days")))
    start_d, end_d = _kusto_window_dates(win_days, now_utc)
    cluster = cluster_uri or coords.monitoring("broker_adx_cluster")
    db = database or coords.monitoring("broker_adx_database")

    # 1) Host-scoped headline (`broker-by-host-app.kql`)
    host_kql = (
        f'let pkg = "{pkg}";\n'
        f'let vers = dynamic(["{ver}", "{base}"]);\n'
        f"let s = datetime({start_d}); let e = datetime({end_d});\n"
        "let total = materialized_view('BrokerAdoptionStatsUpdated')\n"
        "  | where EventInfo_Time between (s .. e) | where active_broker_package_name == pkg | where AppInfo_Version in (vers)\n"
        "  | summarize totalDev = dcount_hll(hll_merge(countDevicesHll)) by AppInfo_Version;\n"
        "let errored = materialized_view('ErrorStatsMetrics')\n"
        "  | where EventInfo_Time between (s .. e) | where active_broker_package_name == pkg | where AppInfo_Version in (vers)\n"
        '  | where isnotempty(error_code) and tolower(error_code) != "success"\n'
        "  | summarize errDev = dcount_hll(hll_merge(countDevicesHll)) by AppInfo_Version;\n"
        "let s_all = materialized_view('SilentAuthStatsAllRequestsMetrics')\n"
        "  | where EventInfo_Time between (s .. e) | where active_broker_package_name == pkg | where AppInfo_Version in (vers)\n"
        "  | summarize sAllReq = sum(countRequests), sAllDev = dcount_hll(hll_merge(countDevicesHll)) by AppInfo_Version;\n"
        "let s_ok = materialized_view('SilentAuthStatsRequestsWithoutExpectedErrorMetrics')\n"
        "  | where EventInfo_Time between (s .. e) | where active_broker_package_name == pkg | where AppInfo_Version in (vers)\n"
        "  | summarize sOkReq = sum(countRequests), sOkDev = dcount_hll(hll_merge(countDevicesHll)) by AppInfo_Version;\n"
        "let i_all = materialized_view('InteractiveAuthStatsAllRequestsMetrics')\n"
        "  | where EventInfo_Time between (s .. e) | where active_broker_package_name == pkg | where AppInfo_Version in (vers)\n"
        "  | summarize iAllReq = sum(countRequests), iAllDev = dcount_hll(hll_merge(countDevicesHll)) by AppInfo_Version;\n"
        "let i_ok = materialized_view('InteractiveAuthStatsRequestsWithoutExpectedErrorMetrics')\n"
        "  | where EventInfo_Time between (s .. e) | where active_broker_package_name == pkg | where AppInfo_Version in (vers)\n"
        "  | summarize iOkReq = sum(countRequests), iOkDev = dcount_hll(hll_merge(countDevicesHll)) by AppInfo_Version;\n"
        "total\n"
        "| join kind=leftouter errored on AppInfo_Version\n"
        "| join kind=leftouter s_all on AppInfo_Version | join kind=leftouter s_ok on AppInfo_Version\n"
        "| join kind=leftouter i_all on AppInfo_Version | join kind=leftouter i_ok on AppInfo_Version\n"
        "| extend errDev = coalesce(errDev, 0), sAllReq = coalesce(sAllReq, 0), sOkReq = coalesce(sOkReq, 0),\n"
        "         sAllDev = coalesce(sAllDev, 0), sOkDev = coalesce(sOkDev, 0),\n"
        "         iAllReq = coalesce(iAllReq, 0), iOkReq = coalesce(iOkReq, 0),\n"
        "         iAllDev = coalesce(iAllDev, 0), iOkDev = coalesce(iOkDev, 0)\n"
        "| project AppInfo_Version, TotalDevices = totalDev, DevicesWithError = errDev,\n"
        "    DeviceErrorRate = case(totalDev > 0, round(100.0 * todouble(errDev) / todouble(totalDev), 3), real(null)),\n"
        "    SilentReqReliability = case(sAllReq > 0, round(100.0 * todouble(sOkReq) / todouble(sAllReq), 3), real(null)),\n"
        "    SilentDevReliability = case(sAllDev > 0, round(100.0 * todouble(sOkDev) / todouble(sAllDev), 3), real(null)),\n"
        "    InteractiveReqReliability = case(iAllReq > 0, round(100.0 * todouble(iOkReq) / todouble(iAllReq), 3), real(null)),\n"
        "    InteractiveDevReliability = case(iAllDev > 0, round(100.0 * todouble(iOkDev) / todouble(iAllDev), 3), real(null))\n"
    )
    ok_host, host_rows, err_host = query_fn(cluster, db, host_kql, timeout=timeout)
    if not ok_host:
        return {"status": "unavailable", "detail": f"Broker host query failed: {err_host}"}

    by_ver = {str(r.get("AppInfo_Version") or "").strip(): r for r in host_rows}
    c_host = by_ver.get(ver) or {}
    b_host = by_ver.get(base) or {}
    host_vol = _safe_int(c_host.get("TotalDevices"))
    host_base_vol = _safe_int(b_host.get("TotalDevices"))

    def _build_kpi(col: str, label: str, *, lower_is_better: bool) -> dict[str, Any]:
        cv = _safe_float(c_host.get(col))
        bv = _safe_float(b_host.get(col))
        d = round(cv - bv, 3) if (cv is not None and bv is not None) else None
        return {
            "metric": col,
            "label": label,
            "current_pct": cv,
            "baseline_pct": bv,
            "delta_pp": d,
            "lower_is_better": lower_is_better,
            "current_volume": host_vol,
            "baseline_volume": host_base_vol,
            "verdict": classify_delta(d, lower_is_better=lower_is_better, volume=host_vol),
        }

    host_kpis = [
        _build_kpi("DeviceErrorRate", "Device Error Rate", lower_is_better=True),
        _build_kpi("SilentDevReliability", "Silent Reliability (Device)", lower_is_better=False),
        _build_kpi("SilentReqReliability", "Silent Reliability (Request)", lower_is_better=False),
        _build_kpi("InteractiveDevReliability", "Interactive Reliability (Device)", lower_is_better=False),
        _build_kpi("InteractiveReqReliability", "Interactive Reliability (Request)", lower_is_better=False),
    ]

    # 2) Host-scoped top error-code movers (`broker-top-errors-by-host-app.kql`)
    movers_kql = (
        f'let pkg = "{pkg}";\n'
        f'let firstVer = "{ver}"; let secondVer = "{base}";\n'
        "let win = materialized_view('ErrorStatsMetrics')\n"
        f"  | where EventInfo_Time between (datetime({start_d}) .. datetime({end_d}))\n"
        "  | where active_broker_package_name == pkg\n"
        "  | where AppInfo_Version in (firstVer, secondVer);\n"
        "let firstTotalDev  = toscalar(win | where AppInfo_Version == firstVer  | summarize dcount_hll(hll_merge(countDevicesHll)));\n"
        "let secondTotalDev = toscalar(win | where AppInfo_Version == secondVer | summarize dcount_hll(hll_merge(countDevicesHll)));\n"
        "win\n"
        '| where isnotempty(error_code) and tolower(error_code) != "success"\n'
        "| summarize devs = dcount_hll(hll_merge(countDevicesHll)), reqs = sum(countOverall) by AppInfo_Version, error_code\n"
        "| summarize firstDevs  = sumif(devs, AppInfo_Version == firstVer),\n"
        "            secondDevs = sumif(devs, AppInfo_Version == secondVer),\n"
        "            firstReqs  = sumif(reqs, AppInfo_Version == firstVer),\n"
        "            secondReqs = sumif(reqs, AppInfo_Version == secondVer) by error_code\n"
        "| extend firstShare  = round(case(firstTotalDev > 0, 100.0 * firstDevs / firstTotalDev, 0.0), 4),\n"
        "         secondShare = round(case(secondTotalDev > 0, 100.0 * secondDevs / secondTotalDev, 0.0), 4)\n"
        "| extend shareDeltaPp = round(firstShare - secondShare, 4)\n"
        "| project error_code, firstDevs, secondDevs, firstReqs, secondReqs, firstShare, secondShare, shareDeltaPp\n"
        "| order by shareDeltaPp desc\n"
        "| take 10\n"
    )
    ok_mov, mov_rows, err_mov = query_fn(cluster, db, movers_kql, timeout=timeout)
    partial_errors: list[str] = []
    if not ok_mov:
        partial_errors.append(f"error movers ({err_mov or 'query failed'})")
    top_movers = [
        {
            "error_code": str(r.get("error_code") or ""),
            "current_devices": _safe_int(r.get("firstDevs")),
            "baseline_devices": _safe_int(r.get("secondDevs")),
            "current_share_pct": _safe_float(r.get("firstShare")),
            "baseline_share_pct": _safe_float(r.get("secondShare")),
            "delta_pp": _safe_float(r.get("shareDeltaPp")),
        }
        for r in (mov_rows if ok_mov else [])
        if r.get("error_code")
    ]

    # 3) Optional Fleet-wide Broker reliability + latency (when broker_version + baseline exist)
    fleet_out: dict[str, Any] | None = None
    bver = str(broker_version or "").strip()
    bbase = str(baseline_broker_version or "").strip()
    if bver and _SAFE_VERSION_RE.match(bver) and not bbase:
        res_b = resolve_broker_baseline_version(
            bver, cluster_uri=cluster, database=db, days=win_days, now_utc=now_utc, timeout=timeout, query_fn=query_fn
        )
        if res_b.get("status") == "ok":
            bbase = str(res_b.get("baseline_version") or "").strip()

    if bver and bbase and _SAFE_VERSION_RE.match(bver) and _SAFE_VERSION_RE.match(bbase):
        fleet_kql = (
            f'let vers = dynamic(["{bver}", "{bbase}"]);\n'
            f"let s = datetime({start_d}); let e = datetime({end_d});\n"
            "let total = materialized_view('BrokerAdoptionStatsUpdated')\n"
            "  | where EventInfo_Time between (s .. e) | where broker_version in (vers)\n"
            "  | summarize totalDev = dcount_hll(hll_merge(countDevicesHll)) by broker_version;\n"
            "let errored = materialized_view('ErrorStatsMetrics')\n"
            "  | where EventInfo_Time between (s .. e) | where broker_version in (vers)\n"
            '  | where isnotempty(error_code) and tolower(error_code) != "success"\n'
            "  | summarize errDev = dcount_hll(hll_merge(countDevicesHll)) by broker_version;\n"
            "let s_all = materialized_view('SilentAuthStatsAllRequestsMetrics')\n"
            "  | where EventInfo_Time between (s .. e) | where broker_version in (vers)\n"
            "  | summarize sAllReq = sum(countRequests), sAllDev = dcount_hll(hll_merge(countDevicesHll)) by broker_version;\n"
            "let s_ok = materialized_view('SilentAuthStatsRequestsWithoutExpectedErrorMetrics')\n"
            "  | where EventInfo_Time between (s .. e) | where broker_version in (vers)\n"
            "  | summarize sOkReq = sum(countRequests), sOkDev = dcount_hll(hll_merge(countDevicesHll)) by broker_version;\n"
            "let i_all = materialized_view('InteractiveAuthStatsAllRequestsMetrics')\n"
            "  | where EventInfo_Time between (s .. e) | where broker_version in (vers)\n"
            "  | summarize iAllReq = sum(countRequests), iAllDev = dcount_hll(hll_merge(countDevicesHll)) by broker_version;\n"
            "let i_ok = materialized_view('InteractiveAuthStatsRequestsWithoutExpectedErrorMetrics')\n"
            "  | where EventInfo_Time between (s .. e) | where broker_version in (vers)\n"
            "  | summarize iOkReq = sum(countRequests), iOkDev = dcount_hll(hll_merge(countDevicesHll)) by broker_version;\n"
            "total\n"
            "| join kind=leftouter errored on broker_version\n"
            "| join kind=leftouter s_all on broker_version | join kind=leftouter s_ok on broker_version\n"
            "| join kind=leftouter i_all on broker_version | join kind=leftouter i_ok on broker_version\n"
            "| extend errDev = coalesce(errDev, 0), sAllDev = coalesce(sAllDev, 0), sOkDev = coalesce(sOkDev, 0),\n"
            "         iAllDev = coalesce(iAllDev, 0), iOkDev = coalesce(iOkDev, 0)\n"
            "| project broker_version, TotalDevices = totalDev,\n"
            "    DeviceErrorRate = case(totalDev > 0, round(100.0 * todouble(errDev) / todouble(totalDev), 3), real(null)),\n"
            "    SilentDevReliability = case(sAllDev > 0, round(100.0 * todouble(sOkDev) / todouble(sAllDev), 3), real(null)),\n"
            "    InteractiveDevReliability = case(iAllDev > 0, round(100.0 * todouble(iOkDev) / todouble(iAllDev), 3), real(null))\n"
        )
        lat_kql = (
            f'let vers = dynamic(["{bver}", "{bbase}"]);\n'
            "materialized_view('PerfStatsUpdated')\n"
            f"| where EventInfo_Time between (datetime({start_d}) .. datetime({end_d}))\n"
            "| where broker_version in (vers)\n"
            "| summarize LatencyValues = percentiles_array_tdigest(tdigest_merge(responseTimeTDigest), 50, 75, 90, 95, 99) by broker_version\n"
            "| extend LatencyLabels = dynamic(['P50','P75','P90','P95','P99'])\n"
            "| mv-expand LatencyLabels to typeof(string), LatencyMs = LatencyValues to typeof(long)\n"
            "| project broker_version, Percentile = LatencyLabels, LatencyMs\n"
        )
        ok_fl, fl_rows, err_fl = query_fn(cluster, db, fleet_kql, timeout=timeout)
        ok_lt, lt_rows, err_lt = query_fn(cluster, db, lat_kql, timeout=timeout)
        if not ok_fl:
            partial_errors.append(f"fleet reliability ({err_fl or 'query failed'})")
        if not ok_lt:
            partial_errors.append(f"fleet latency ({err_lt or 'query failed'})")
        if ok_fl or ok_lt:
            fl_by = {str(r.get("broker_version") or "").strip(): r for r in (fl_rows if ok_fl else [])}
            cf = fl_by.get(bver) or {}
            bf = fl_by.get(bbase) or {}
            f_vol = _safe_int(cf.get("TotalDevices"))
            f_kpis = []
            for col, lbl, low_b in (
                ("DeviceErrorRate", "Fleet Device Error Rate", True),
                ("SilentDevReliability", "Fleet Silent Reliability", False),
                ("InteractiveDevReliability", "Fleet Interactive Reliability", False),
            ):
                cv = _safe_float(cf.get(col))
                bv = _safe_float(bf.get(col))
                d = round(cv - bv, 3) if (cv is not None and bv is not None) else None
                f_kpis.append({
                    "metric": col,
                    "label": lbl,
                    "current_pct": cv,
                    "baseline_pct": bv,
                    "delta_pp": d,
                    "lower_is_better": low_b,
                    "current_volume": f_vol,
                    "verdict": classify_delta(d, lower_is_better=low_b, volume=f_vol),
                })
            lat_map: dict[str, dict[str, int]] = {}
            for r in (lt_rows if ok_lt else []):
                p = str(r.get("Percentile") or "").strip()
                v = str(r.get("broker_version") or "").strip()
                if p and v:
                    lat_map.setdefault(p, {})[v] = _safe_int(r.get("LatencyMs"))
            latency = [
                {
                    "percentile": p,
                    "current_ms": (lat_map.get(p) or {}).get(bver),
                    "baseline_ms": (lat_map.get(p) or {}).get(bbase),
                    "delta_ms": (
                        (lat_map[p][bver] - lat_map[p][bbase])
                        if (p in lat_map and bver in lat_map[p] and bbase in lat_map[p])
                        else None
                    ),
                }
                for p in ("P50", "P75", "P90", "P95", "P99")
                if p in lat_map
            ]
            fleet_out = {
                "broker_version": bver,
                "baseline_version": bbase,
                "current_devices": f_vol,
                "baseline_devices": _safe_int(bf.get("TotalDevices")),
                "kpis": f_kpis,
                "latency": latency,
            }

    anomalies = [k for k in host_kpis if k["verdict"] == "anomaly"]
    watches = [k for k in host_kpis if k["verdict"] == "watch"]
    partial_err = "; ".join(partial_errors)
    return {
        "status": "ok",
        "package_name": pkg,
        "app_version": ver,
        "baseline_version": base,
        "window_days": win_days,
        "host_scoped": {
            "current_devices": host_vol,
            "baseline_devices": host_base_vol,
            "kpis": host_kpis,
            "top_error_movers": top_movers,
        },
        "fleet": fleet_out,
        "anomaly_count": len(anomalies),
        "watch_count": len(watches),
        **({"partial_error": partial_err} if partial_err else {}),
    }


def resolve_appcenter_token(token_path: str | None = None) -> str | None:
    """Resolve optional local App Center read-only API token without ever echoing it."""
    if token_path and os.path.isfile(os.path.expanduser(token_path)):
        try:
            with open(os.path.expanduser(token_path), "r", encoding="utf-8") as fh:
                tok = fh.read().strip()
            return tok or None
        except OSError:
            return None
    env_tok = (os.environ.get("APPCENTER_API_TOKEN") or "").strip()
    if env_tok:
        return env_tok
    default_p = os.path.join(os.path.expanduser("~"), DEFAULT_APPCENTER_TOKEN_REL)
    if os.path.isfile(default_p):
        try:
            with open(default_p, "r", encoding="utf-8") as fh:
                tok = fh.read().strip()
            return tok or None
        except OSError:
            return None
    return None


def _appcenter_http_json(url: str, token: str, *, timeout: int = 45) -> tuple[int, Any, str]:
    req = urllib.request.Request(
        url,
        headers={"X-API-Token": token, "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return (resp.status, json.loads(raw) if raw.strip() else {}, "")
    except urllib.error.HTTPError as exc:
        return (exc.code, None, f"HTTP {exc.code}")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return (0, None, str(exc))


def _crash_signature(group: dict[str, Any]) -> str:
    exc = str(group.get("exceptionType") or "").strip()
    frame = str(group.get("codeRaw") or group.get("exceptionMethod") or group.get("exceptionClassName") or "").strip()
    return f"{exc} | {frame}".strip(" |")


def query_appcenter_crashes(
    app_version: str,
    baseline_version: str | None = None,
    *,
    prior_versions: list[str] | None = None,
    current_devices: int | None = None,
    baseline_devices: int | None = None,
    days: int | None = None,
    token_path: str | None = None,
    timeout: int = 45,
    http_fn: Callable[[str, str], tuple[int, Any, str]] | None = None,
) -> dict[str, Any]:
    """Best-effort App Center crash rate & net-new signature scan (silent `not_configured` if no token)."""
    ver = str(app_version or "").strip()
    if not ver:
        return {"status": "not_configured", "detail": "no app version"}
    token = resolve_appcenter_token(token_path)
    if not token:
        return {"status": "not_configured", "detail": "no local App Center token (~/.android-release-reports/appcenter.token)"}

    org = coords.monitoring("appcenter_org")
    app = coords.monitoring("appcenter_app")
    win_days = max(1, int(days if days is not None else coords.monitoring("kusto_window_days")))
    start_iso = (datetime.now(timezone.utc) - timedelta(days=win_days)).strftime("%Y-%m-%dT00:00:00Z")
    fetcher = http_fn or (lambda u, t: _appcenter_http_json(u, t, timeout=timeout))

    def _fetch_groups(v: str, *, max_pages: int = 3) -> tuple[bool, list[dict[str, Any]], str]:
        qs = urllib.parse.urlencode({
            "version": v,
            "start": start_iso,
            "errorType": "unhandledError",
            "order": "desc",
            "orderby": "count",
            "$top": "100",
        })
        url = f"{APPCENTER_BASE}/apps/{org}/{app}/errors/errorGroups?{qs}"
        groups: list[dict[str, Any]] = []
        pages = 0
        while url and pages < max_pages:
            code, body, detail = fetcher(url, token)
            if code != 200 or not isinstance(body, dict):
                return (False, [], detail or f"HTTP {code}")
            for g in body.get("errorGroups") or ():
                if not isinstance(g, dict):
                    continue
                if g.get("hidden") or str(g.get("state") or "").lower() == "ignored":
                    continue
                groups.append(g)
            nxt = body.get("nextLink")
            if nxt:
                nxt_str = str(nxt).strip()
                if nxt_str.startswith("/"):
                    url = f"https://api.appcenter.ms{nxt_str}"
                else:
                    parsed = urllib.parse.urlparse(nxt_str)
                    if parsed.scheme == "https" and parsed.netloc.lower() == "api.appcenter.ms":
                        url = nxt_str
                    else:
                        return (False, [], f"Refusing untrusted App Center nextLink host: {parsed.netloc or nxt_str[:80]}")
            else:
                url = ""
            pages += 1
        return (True, groups, "")

    ok_cur, cur_groups, err_cur = _fetch_groups(ver)
    if not ok_cur:
        return {"status": "error", "detail": f"App Center query failed: {err_cur}"}

    base = str(baseline_version or "").strip()
    base_groups: list[dict[str, Any]] = []
    if base and base != ver:
        ok_b, bg, _ = _fetch_groups(base)
        if ok_b:
            base_groups = bg

    prior_sigs: set[str] = {_crash_signature(g) for g in base_groups if _crash_signature(g)}
    for pv in (prior_versions or ())[:3]:
        pv_s = str(pv or "").strip()
        if pv_s and pv_s not in (ver, base):
            ok_p, pg, _ = _fetch_groups(pv_s, max_pages=2)
            if ok_p:
                prior_sigs.update(_crash_signature(g) for g in pg if _crash_signature(g))

    cur_total = sum(_safe_int(g.get("count")) for g in cur_groups)
    base_total = sum(_safe_int(g.get("count")) for g in base_groups)
    cur_per_1k = (
        round(1000.0 * cur_total / current_devices, 3)
        if (current_devices and current_devices > 0)
        else None
    )
    base_per_1k = (
        round(1000.0 * base_total / baseline_devices, 3)
        if (baseline_devices and baseline_devices > 0 and base_groups)
        else None
    )
    ratio = (
        round(cur_per_1k / base_per_1k, 2)
        if (cur_per_1k is not None and base_per_1k is not None and base_per_1k > 0)
        else None
    )

    new_crashes: list[dict[str, Any]] = []
    for g in cur_groups:
        sig = _crash_signature(g)
        cnt = _safe_int(g.get("count"))
        if not sig or sig in prior_sigs or cnt < 5:
            continue
        is_native = bool(_NATIVE_FRAME_RE.search(sig))
        new_crashes.append({
            "signature": sig[:180],
            "count": cnt,
            "devices": _safe_int(g.get("deviceCount")),
            "message": str(g.get("exceptionMessage") or "")[:160],
            "is_native": is_native,
            "group_id": str(g.get("errorGroupId") or ""),
        })
    new_crashes.sort(key=lambda x: x["count"], reverse=True)

    return {
        "status": "ok",
        "app_version": ver,
        "baseline_version": base or None,
        "window_days": win_days,
        "current_crashes": cur_total,
        "baseline_crashes": base_total if base_groups else None,
        "current_per_1k": cur_per_1k,
        "baseline_per_1k": base_per_1k,
        "rate_ratio": ratio,
        "new_crashes": new_crashes[:10],
        "new_java_crash_count": sum(1 for c in new_crashes if not c["is_native"]),
    }

