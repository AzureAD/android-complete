# Copyright (c) Microsoft Corporation. All rights reserved.
"""Pure read-only client for the Change Manager CCOA (No-Fly Zones) REST API.

Endpoint: GET https://prod.change-manager.msidentity.com/api/ccoa?org=idna&status=all
Auth:     Microsoft Entra ID bearer token via `az account get-access-token`
          for resource `api://a9ab5c28-52e5-4a36-861c-2f4f46bdc9aa`.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import urllib.error
import urllib.request
from typing import Any

CCOA_API_URL = "https://prod.change-manager.msidentity.com/api/ccoa?org=idna&status=active"
CCOA_RESOURCE = "api://a9ab5c28-52e5-4a36-861c-2f4f46bdc9aa"


def _az_token(resource: str = CCOA_RESOURCE, timeout: int = 60) -> tuple[bool, str | None, str]:
    az = shutil.which("az")
    if az is None:
        return (False, None, "az CLI not found (required for Change Manager CCOA API)")
    try:
        tok = subprocess.run(
            [az, "account", "get-access-token", "--resource", resource, "--query", "accessToken", "-o", "tsv"],
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return (
            False,
            None,
            f"failed to acquire Change Manager token: {exc} — ensure you are connected to MSFT VPN and signed in via `az login`",
        )
    token = (tok.stdout or "").strip()
    if tok.returncode != 0 or not token:
        err = (tok.stderr or "").strip()
        return (
            False,
            None,
            f"AUTH: could not get Change Manager token (ensure MSFT VPN is connected and run `az login`): {err}".rstrip(": "),
        )
    return (True, token, "")


def _iso_date_prefix(value: Any) -> str:
    text = str(value or "").strip()
    return text[:10] if len(text) >= 10 else text


def normalize_api_periods(raw: Any) -> list[dict[str, str]]:
    """Normalize Change Manager `/api/ccoa` JSON rows into `{name, environment, start, end}`."""
    if not isinstance(raw, list):
        raise ValueError("Change Manager CCOA API response must be a JSON array")
    out: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        env = str(item.get("environment") or item.get("category") or "").strip()
        start = _iso_date_prefix(item.get("start") or item.get("startDateUtc"))
        end = _iso_date_prefix(item.get("end") or item.get("endDateUtc"))
        if name and env and start and end:
            out.append({"name": name, "environment": env, "start": start, "end": end})
    return out


def fetch_ccoa_periods(
    *,
    url: str = CCOA_API_URL,
    resource: str = CCOA_RESOURCE,
    timeout: int = 60,
) -> tuple[bool, list[dict[str, str]] | None, str]:
    """Fetch CCOA lockdown periods from Change Manager REST API.

    Returns `(ok, normalized_periods, detail)`.
    """
    ok, token, detail = _az_token(resource=resource, timeout=timeout)
    if not ok or not token:
        return (False, None, detail)

    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return (
                False,
                None,
                f"Change Manager CCOA API returned HTTP {exc.code} — ensure you are connected to MSFT VPN and signed in via `az login`",
            )
        return (False, None, f"Change Manager CCOA API returned HTTP {exc.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return (
            False,
            None,
            f"Change Manager CCOA API network error: {exc} — ensure you are connected to MSFT VPN",
        )

    try:
        parsed = json.loads(body)
        periods = normalize_api_periods(parsed)
    except (ValueError, json.JSONDecodeError) as exc:
        return (False, None, f"Change Manager CCOA API returned malformed JSON: {exc}")
    return (True, periods, "")
