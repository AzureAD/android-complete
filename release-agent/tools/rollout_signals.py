# Copyright (c) Microsoft Corporation. All rights reserved.
"""Lightweight, non-redundant Phase-6 rollout gate signals (Kusto adoption % + active IcMs).

Intentionally does NOT duplicate `release-monitoring-report`'s deep-dive Kusto/App Center
analysis. Instead, it provides the two Phase-5.2 checklist gates that the skill does not
evaluate on its own:
  1. Ring Eligible-Pool Adoption % (Kusto MV `Entra_MFA_Push_Notification_And_CheckForAuth_MV_V1`
     via `az` bearer token -> REST `/v2/rest/query`).
  2. Active Release IcM Scan (Agency `icm` MCP `search_incidents` for Sev 0-2 or version-attributed
     active/mitigating incidents on team 78848).
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from typing import Any, Callable
import urllib.error
import urllib.request

from orchestrator import agency_mcp
from tools.coordinates import coords

# Fast, high-volume Authenticator MV recommended by `release-monitoring-report/assets/queries/README.md`
# as the cheap alternative to scanning raw `union *`.
ADOPTION_MV = "Entra_MFA_Push_Notification_And_CheckForAuth_MV_V1"
_SAFE_VERSION_RE = re.compile(r"^[0-9A-Za-z._-]+$")


def _kusto_rest_query(
    cluster_uri: str,
    database: str,
    kql: str,
    *,
    timeout: int = 60,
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
            timeout=25,
            encoding="utf-8",
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return (False, [], f"failed to acquire Kusto token: {exc}")
    token = (tok.stdout or "").strip()
    if tok.returncode != 0 or not token:
        return (False, [], "AUTH: could not acquire Kusto token (run `az login`)")

    req = urllib.request.Request(
        f"{cluster}/v2/rest/query",
        data=json.dumps({"db": database, "csl": kql}).encode("utf-8"),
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
        return (False, [], f"Kusto HTTP {exc.code}")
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


def _agency_or_rest_kusto_query(
    cluster_uri: str,
    database: str,
    kql: str,
    *,
    timeout: int = 60,
) -> tuple[bool, list[dict[str, Any]], str]:
    """Execute one read-only KQL query via Copilot Agency (`agency.exe mcp kusto`) primary,
    falling back to `az` bearer-token REST only if `agency.exe` is unavailable."""
    try:
        rows = agency_mcp.query_kusto(cluster_uri, database, kql, timeout=timeout)
        return (True, rows, "")
    except agency_mcp.AgencyTransportUnavailableError:
        return _kusto_rest_query(cluster_uri, database, kql, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        return (False, [], str(exc))


def query_adoption_ratio(
    app_version: str,
    ring_pct: float,
    *,
    cluster_uri: str | None = None,
    database: str | None = None,
    days: int = 7,
    timeout: int = 60,
    query_fn: Callable[..., tuple[bool, list[dict[str, Any]], str]] = _agency_or_rest_kusto_query,
) -> dict[str, Any]:
    """Compute eligible-pool adoption % for `app_version` at `ring_pct` (e.g. 5, 25, 50).

    Formula from Combined-Release-Checklist Phase 5.2:
        eligible_pool = fleet_devices * (ring_pct / 100)
        adoption_pct  = 100 * version_devices / eligible_pool
    """
    ver = str(app_version or "").strip()
    if not ver or not _SAFE_VERSION_RE.match(ver):
        return {"status": "unavailable", "detail": f"invalid app version: {app_version!r}"}
    cluster = cluster_uri or coords.monitoring("adx_cluster")
    db = database or coords.monitoring("adx_database")
    kql = (
        f"{ADOPTION_MV}\n"
        f"| where EventDate >= ago({max(1, int(days))}d)\n"
        f"| where isnotempty(AppVersion)\n"
        f"| summarize\n"
        f"    FleetDevices = sum(NotificationInitiatedDCount),\n"
        f'    VersionDevices = sumif(NotificationInitiatedDCount, AppVersion == "{ver}")\n'
    )
    ok, rows, detail = query_fn(cluster, db, kql, timeout=timeout)
    if not ok:
        return {"status": "unavailable", "detail": detail}
    row = rows[0] if rows else {}
    fleet = int(row.get("FleetDevices") or 0)
    version_devs = int(row.get("VersionDevices") or 0)
    eligible = fleet * (float(ring_pct) / 100.0)
    adoption_pct = round(100.0 * version_devs / eligible, 1) if eligible > 0 else 0.0
    return {
        "status": "ok",
        "app_version": ver,
        "ring_pct": float(ring_pct),
        "version_devices": version_devs,
        "fleet_devices": fleet,
        "eligible_pool": int(round(eligible)),
        "adoption_pct": adoption_pct,
        "window_days": max(1, int(days)),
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
    mcp_caller: agency_mcp.MCPCaller | None = None,
) -> dict[str, Any]:
    """Check for active/mitigating Sev 0-2 or version-attributed IcMs on the Android Shield team."""
    owning_team = int(team_id or coords.monitoring("icm_team_id"))
    caller = mcp_caller or agency_mcp.call_mcp_tool
    args = {
        "incidentAdvancedSearchRequest": {
            "owningTeamId": owning_team,
            "states": ["Active", "Mitigating"],
            "severity": ["0", "1", "2", "3"],
            "top": 25,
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
        if sev <= 2 or version_match:
            iid = inc.get("id") or inc.get("Id") or inc.get("incidentId")
            blocking.append({
                "id": str(iid) if iid is not None else "",
                "severity": sev,
                "state": str(inc.get("status") or inc.get("state") or inc.get("State") or "Active"),
                "title": title[:160],
                "reason": (f"Sev{sev}" if sev <= 2 else f"mentions {app_version or broker_version}"),
                "url": f"https://portal.microsofticm.com/imp/v5/incidents/details/{iid}/summary" if iid else "",
            })
        else:
            other += 1

    return {
        "status": "ok",
        "team_id": owning_team,
        "blocking": blocking,
        "other_active_count": other,
    }
