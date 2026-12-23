"""Infrastructure preflight — verify CLI/Python dependencies, Agency CLI (`agency.exe`),
and declared MCP server & M365 connector contracts cleanly without touching any host
dotfile configuration on disk.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
from urllib.parse import urlsplit

import yaml


def expand(s: str) -> str:
    """Expand %VARS% / $VARS and ~ in a path string."""
    return os.path.expanduser(os.path.expandvars(s or ""))


def load_requirements(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def _shell_ok(cmd, timeout: int = 30) -> bool:
    """True if the shell command exits 0. Used for CLI + provider checks."""
    if not cmd:
        return False
    try:
        r = subprocess.run(cmd, shell=isinstance(cmd, str), capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0
    except (subprocess.TimeoutExpired, OSError):
        return False


def resolve_agency_path(req=None, preferred=None):
    """Locate `agency.exe` from an explicit path, environment variable, PATH, or manifest defaults."""
    selected = (
        preferred
        if preferred is not None
        else (os.environ.get("RELEASE_AGENT_AGENCY_EXE") or os.environ.get("RELEASE_AGENT_AGENCY_PATH"))
    )
    if selected:
        path = os.path.abspath(expand(selected))
        return path if os.path.isfile(path) else None
    candidates = [shutil.which("agency"), shutil.which("agency.exe")]
    candidates.extend(
        m.get("command")
        for m in (req or {}).get("mcp_servers", [])
        if isinstance(m, dict) and m.get("launcher") == "agency"
    )
    candidates.append(r"%APPDATA%\agency\CurrentVersion\agency.exe")
    for candidate in candidates:
        if candidate:
            path = os.path.abspath(expand(candidate))
            if os.path.isfile(path):
                return path
    return None


def check_requirements(req: dict, *, agency_path=None) -> list:
    """Return [{id,name,ok,install}] for each shell-checkable requirement."""
    out = []
    for r in req.get("requirements", []):
        if r.get("id") == "agency-cli":
            ok = bool(agency_path) and _shell_ok([agency_path, "--version"])
        else:
            ok = _shell_ok(r.get("check", ""))
        out.append({
            "id": r.get("id", ""),
            "name": r.get("name", r.get("id", "?")),
            "ok": ok,
            "install": r.get("install", ""),
        })
    return out


def build_mcp_server_args(server: dict, req: dict) -> list[str]:
    """Expand static `args` plus any `known_services_from` cluster list."""
    args = list(server.get("args", []) or [])
    ks_from = server.get("known_services_from")
    if ks_from:
        clusters = req.get(ks_from, []) or []
        known = [
            {
                "service_uri": c.get("service_uri"),
                "default_database": c.get("default_database"),
                "description": c.get("description", ""),
            }
            for c in clusters
            if isinstance(c, dict) and c.get("service_uri")
        ]
        if known:
            args += ["--known-services", json.dumps(known)]
    return args


def check_mcp_servers(req: dict, *, agency_path=None) -> list:
    """Verify declared MCP server launchers and tool allowlists without writing host files.

    Returns `[{id, name, transport, status, detail, ...}]` where `status` is one of:
      `present` | `provider_missing` | `launcher_missing` | `capabilities_missing`
    """
    servers = req.get("mcp_servers", [])
    if not servers:
        return []
    agency = resolve_agency_path(req, preferred=agency_path)
    agency_version_ok: bool | None = None
    results = []

    for m in servers:
        server_id = m.get("id")
        name = m.get("name", server_id)
        transport = m.get("type", "command")
        rec = {"id": server_id, "name": name, "transport": transport}

        if transport == "http":
            url = m.get("url")
            parsed = urlsplit(url) if isinstance(url, str) else None
            if (
                parsed is None
                or parsed.scheme != "https"
                or not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(f"HTTP MCP {server_id} requires a credential-free HTTPS endpoint")
            results.append({
                **rec,
                "url": url,
                "status": "present",
                "detail": "Credential-free HTTPS MCP endpoint validated.",
            })
            continue

        if transport != "command":
            raise ValueError(f"Unsupported setup MCP transport: {transport}")

        required_tools = set(m.get("readiness_tools") or [])
        configured_tools = m.get("tools")
        if required_tools and (
            not isinstance(configured_tools, list)
            or any(not isinstance(t, str) or not t for t in configured_tools)
            or not required_tools.issubset(configured_tools)
        ):
            results.append({
                **rec,
                "status": "capabilities_missing",
                "detail": "Required readiness_tools are missing from the server tools allowlist.",
            })
            continue

        if m.get("launcher") == "agency":
            if agency is None:
                results.append({
                    **rec,
                    "status": "launcher_missing",
                    "detail": "Agency CLI executable not found; install https://aka.ms/agency or pass --agency-path.",
                })
                continue
            if agency_version_ok is None:
                agency_version_ok = _shell_ok([agency, "--version"])
            if not agency_version_ok:
                results.append({
                    **rec,
                    "status": "provider_missing",
                    "detail": f"Selected Agency executable failed `--version`: {agency}",
                })
                continue
            args = build_mcp_server_args(m, req)
            results.append({
                **rec,
                "command": agency,
                "args": args,
                "tools": list(m.get("tools", []) or []),
                "status": "present",
                "detail": f"Ready via Agency CLI ({agency})",
            })
            continue

        cmd = expand(m.get("command", ""))
        resolved_cmd = cmd if (cmd and os.path.isfile(cmd)) else (shutil.which(cmd) if cmd else None)
        provider_ok = _shell_ok(m.get("provider", "")) if m.get("provider") else bool(resolved_cmd)
        if not provider_ok and not resolved_cmd:
            results.append({
                **rec,
                "status": "provider_missing",
                "detail": m.get("note", "provider/launcher not found"),
            })
            continue
        if not resolved_cmd:
            results.append({
                **rec,
                "status": "launcher_missing",
                "detail": f"launcher not found at {cmd or '(unset)'}",
            })
            continue
        args = build_mcp_server_args(m, req)
        results.append({
            **rec,
            "command": resolved_cmd,
            "args": args,
            "tools": list(m.get("tools", []) or []),
            "status": "present",
            "detail": f"Ready ({resolved_cmd})",
        })

    return results


def check_m365_connectors(req: dict, tool_inventory=None, *, now=None, structured_fetch=None):
    if "m365_connectors" not in req:
        return None
    from . import m365, m365_capabilities, structured_fetch as F

    config = req["m365_connectors"]
    if (
        not isinstance(config, dict)
        or any(
            not isinstance(config.get(key), str) or not config[key].strip()
            for key in ("calendar_mail_files", "teams")
        )
    ):
        raise ValueError("m365_connectors must declare calendar/mail/files and Teams integrations")

    base = {
        "required_tools": list(m365_capabilities.REQUIRED_TOOLS),
        "missing_tools": [],
        "structured_fetch": structured_fetch,
        "read_probes_required": True,
        "permission_to_send": False,
    }
    if tool_inventory is None:
        if isinstance(structured_fetch, dict) and structured_fetch.get("status") == "available":
            return {
                **base,
                "status": "agency_ready",
                "detail": (
                    "Agency CLI M365 runtime available (`agency.exe mcp workiq`). "
                    "This is not authenticated access proof: release entry runs live owner/roster/chat "
                    "read probes, and write authorization is checked per step."
                ),
                "next_action": "Setup prerequisites are ready. Open Release Console or run `init` to start a release.",
            }
        return {
            **base,
            "status": "agency_missing",
            "missing_tools": [F.FETCH_TOOL],
            "detail": "Agency CLI M365 runtime is unavailable; install Agency CLI or supply --agency-path.",
            "next_action": "Install Agency CLI (https://aka.ms/agency) or pass --agency-path, then rerun `infra`.",
        }

    if (
        not isinstance(tool_inventory, dict)
        or type(tool_inventory.get("version")) is not int
        or tool_inventory["version"] != 1
    ):
        raise ValueError("M365 setup requires a version-1 loaded-tool inventory")
    m365.validate_freshness(tool_inventory.get("observed_at"), now=now)
    missing = m365_capabilities.missing_tools(
        tool_inventory.get("available_tools"),
        structured_fetch=structured_fetch or tool_inventory.get("structured_fetch"),
        now=now,
    )
    resolved_fetch = (
        F.route(
            tool_inventory["available_tools"],
            structured_fetch or tool_inventory.get("structured_fetch"),
            now=now,
        )
        or structured_fetch
    )
    if missing:
        integrations = []
        for label, needed in (
            ("WorkIQ structured fetch (`agency mcp workiq`)", lambda tool: tool == "workiq.fetch"),
            ("Microsoft 365 calendar/mail/files", lambda tool: tool.startswith("workiq_")),
            ("Microsoft Teams", lambda tool: tool.startswith("microsoft_teams-")),
            ("Browser", lambda tool: tool.startswith("playwright-")),
        ):
            if any(needed(tool) for tool in missing):
                integrations.append(label)
        return {
            **base,
            "status": "missing_tools",
            "missing_tools": missing,
            "structured_fetch": resolved_fetch,
            "detail": "Required tools are missing: " + ", ".join(integrations) + ".",
            "next_action": "Enable or reconnect the missing M365/Teams/Browser integrations, then rerun `infra`.",
        }
    return {
        **base,
        "status": "tools_available",
        "structured_fetch": resolved_fetch,
        "detail": (
            "Required tools were observed. This is not authenticated access proof: "
            "release entry still requires fresh owner/target-bound m365-capabilities reads. "
            "Send access and authorization are checked at each owning write step."
        ),
        "next_action": "Setup prerequisites are ready. Open Release Console or run `init` to start a release.",
    }


def run(req_path: str, *, tool_inventory=None, agency_path=None) -> dict:
    """Run full host-agnostic infrastructure preflight and return a structured report."""
    from . import structured_fetch as F

    req = load_requirements(req_path)
    needs_agency = (
        any(r.get("id") == "agency-cli" for r in req.get("requirements", []))
        or any(m.get("launcher") == "agency" for m in req.get("mcp_servers", []))
        or "m365_connectors" in req
    )
    agency = resolve_agency_path(req, preferred=agency_path) if needs_agency else None
    agency_ok = bool(agency) and _shell_ok([agency, "--version"])
    fetch = (
        F.discover_agency(agency_exe=agency)
        if ("m365_connectors" in req and agency_ok)
        else ({"status": "missing", "detail": "Agency CLI unavailable"} if "m365_connectors" in req else None)
    )
    connectors = check_m365_connectors(req, tool_inventory, structured_fetch=fetch)
    reqs = check_requirements(req, agency_path=agency)
    mcps = check_mcp_servers(req, agency_path=agency_path)
    infrastructure_ok = all(r["ok"] for r in reqs) and all(m["status"] == "present" for m in mcps)
    ok = infrastructure_ok and (
        connectors is None or connectors["status"] in ("agency_ready", "tools_available")
    )
    if not infrastructure_ok:
        setup_status = "blocked"
        next_action = "Fix the reported installation items, then rerun setup."
    else:
        setup_status = "ready" if ok else "blocked"
        next_action = (
            connectors["next_action"]
            if connectors
            else "Setup prerequisites are ready. Open Release Console or run `init` to start a release."
        )
    path_requests = []
    if needs_agency and agency is None:
        path_requests.append({
            "id": "agency_path",
            "flag": "--agency-path",
            "question": "Where is the Agency CLI executable installed on this machine?",
        })
    return {
        "requirements": reqs,
        "mcp_servers": mcps,
        "m365_connectors": connectors,
        "infrastructure_ok": infrastructure_ok,
        "setup_status": setup_status,
        "next_action": next_action,
        "ok": ok,
        "agency_path": agency,
        "path_requests": path_requests,
    }
