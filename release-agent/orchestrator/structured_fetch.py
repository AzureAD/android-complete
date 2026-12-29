"""Structured WorkIQ reads via Copilot Agency MCP (`agency.exe mcp workiq`)."""
from __future__ import annotations

from datetime import datetime, timezone
import os
import re
from urllib.parse import urlsplit

from . import m365


FETCH_TOOL = "workiq.fetch"
FETCH_ALIASES = {FETCH_TOOL, "workiq-fetch", "workiq:fetch", "mcp__workiq__fetch"}


class WorkIqEulaRequiredError(ValueError):
    """Raised when WorkIQ rejects a read because `workiq accept-eula` has not been recorded."""


def _is_eula_prompt(text: str) -> bool:
    low = (text or "").lower()
    return "accept-eula" in low or "end user license" in low


def route(available, discovered=None, *, now=None):
    """Resolve the active structured `workiq.fetch` route from loaded MCP tools or Agency CLI."""
    actual = available.get(FETCH_TOOL) if isinstance(available, dict) else None
    if (
        isinstance(actual, str)
        and re.fullmatch(r"[\w.:-]+", actual)
        and (
            actual in FETCH_ALIASES
            or re.split(r"[-_:.]+", actual.casefold())[-2:] == ["workiq", "fetch"]
        )
    ):
        return {"kind": "mcp", "tool": actual}
    if discovered is None:
        return None
    if not isinstance(discovered, dict):
        raise ValueError("Structured fetch discovery must be an object")
    if discovered.get("status") in ("missing", "unsupported"):
        return None
    if discovered.get("status") == "available" and discovered.get("kind") == "agency_mcp":
        exe = discovered.get("agency_exe")
        if not isinstance(exe, str) or not os.path.isabs(exe) or not os.path.isfile(exe):
            raise ValueError("Agency WorkIQ MCP route requires a real agency executable")
        m365.validate_freshness(discovered.get("observed_at"), now=now)
        return discovered
    raise ValueError("Structured fetch requires an available Agency WorkIQ MCP route")


def request(paths, owner):
    return m365.fetch_request(paths, owner)


def discover_agency(*, agency_exe=None):
    """Discover Agency CLI (`agency.exe mcp workiq`) as the sole structured M365 reader."""
    from . import agency_mcp

    try:
        exe = agency_mcp.resolve_agency_exe(agency_exe)
    except agency_mcp.AgencyTransportUnavailableError as exc:
        return {"status": "missing", "detail": str(exc)}
    return {
        "status": "available",
        "kind": "agency_mcp",
        "server": "workiq",
        "agency_exe": os.path.abspath(exe),
        "observed_at": datetime.now(timezone.utc).isoformat(),
    }


def read(
    owner: str,
    path: str,
    *,
    discovered: dict | None = None,
    agency_exe: str | None = None,
    fetch_callable=None,
) -> dict:
    """Execute one exact Graph-relative M365 read via `agency.exe mcp workiq`."""
    from . import agency_mcp

    if (
        not isinstance(owner, str)
        or owner != owner.strip()
        or owner.count("@") != 1
        or not all(owner.split("@"))
        or any(char.isspace() for char in owner)
    ):
        raise ValueError("WorkIQ reads require the verified account address")
    parsed = urlsplit(path)
    if (
        not path.startswith("/")
        or path.startswith("//")
        or parsed.scheme
        or parsed.netloc
        or parsed.fragment
        or any(char in path for char in "\r\n")
    ):
        raise ValueError("WorkIQ requires an exact Graph-relative entity URL")

    if discovered is not None:
        selected = route({}, discovered)
        if selected is None:
            raise ValueError("Saved Agency WorkIQ route is unavailable; rediscover agency.exe")
        if agency_exe is not None and os.path.abspath(agency_exe) != selected["agency_exe"]:
            raise ValueError("Saved Agency WorkIQ route differs from requested --agency-path")
    else:
        selected = discover_agency(agency_exe=agency_exe)
        if selected.get("status") != "available":
            raise agency_mcp.AgencyTransportUnavailableError(selected["detail"])

    caller = fetch_callable or agency_mcp.fetch_workiq_entity
    try:
        value = caller(path, owner, agency_exe=selected["agency_exe"])
    except ValueError as exc:
        if _is_eula_prompt(str(exc)):
            raise WorkIqEulaRequiredError(
                "WorkIQ EULA is not accepted; run 'workiq accept-eula' and retry."
            ) from exc
        raise

    envelope = {
        "version": 1,
        "tool": FETCH_TOOL,
        "arguments": {"entityUrls": [path]},
        "account": owner,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "result": value,
        "structured_fetch": selected,
    }
    m365.validate_observation(envelope, tool=FETCH_TOOL, arguments=envelope["arguments"], owner=owner)
    return envelope
