"""Infrastructure preflight command: check CLIs and verify Agency MCP runtime.
Named infra_cmd to avoid clashing with the orchestrator.infra module."""
from __future__ import annotations
import json as _json

from orchestrator import infra
from orchestrator import cli_common as C


def cmd_infra(args):
    """Infrastructure preflight: verify CLI/Python dependencies and Agency CLI MCP runtime."""
    try:
        inventory = None
        if getattr(args, "tools_file", None):
            with open(args.tools_file, encoding="utf-8-sig") as stream:
                inventory = _json.load(stream)
            if not isinstance(inventory, dict):
                raise ValueError("--tools-file must contain a version-1 loaded-tool inventory object")
        report = infra.run(
            C.REQUIREMENTS_CONFIG,
            tool_inventory=inventory,
            agency_path=getattr(args, "agency_path", None),
        )
    except (OSError, ValueError) as exc:
        if getattr(args, "json", False):
            print(_json.dumps({"ok": False, "error": str(exc)}))
        else:
            print(f"Infrastructure preflight failed: {exc}")
        return 1
    if getattr(args, "json", False):
        print(_json.dumps(report, indent=2))
        return 0 if report["ok"] else 1
    print("Infrastructure preflight")
    for request in report["path_requests"]:
        print(f"  [PATH REQUIRED] {request['question']} Supply {request['flag']}.")
    print("  CLIs / host:")
    for r in report["requirements"]:
        mark = "OK" if r["ok"] else "MISSING"
        print(f"    [{mark}] {r['name']}")
        if not r["ok"] and r["install"]:
            print(f"        install: {r['install']}")
    print("  Agency MCP servers:")
    if not report["mcp_servers"]:
        print("    (none required)")
    for m in report["mcp_servers"]:
        label = {
            "present": "OK",
            "provider_missing": "PROVIDER MISSING",
            "launcher_missing": "LAUNCHER MISSING",
            "capabilities_missing": "CAPABILITIES MISSING",
        }.get(m["status"], m["status"].upper())
        print(f"    [{label}] {m['name']} — {m['detail']}")
    connectors = report["m365_connectors"]
    if connectors is not None:
        label = {
            "agency_ready": "AGENCY READY",
            "agency_missing": "ACTION NEEDED",
            "missing_tools": "ACTION NEEDED",
            "tools_available": "TOOLS AVAILABLE",
        }.get(connectors["status"], connectors["status"].upper())
        print(f"  Microsoft 365: [{label}] {connectors['detail']}")
    if not report["ok"]:
        print("\n  Setup needs attention. No release has been started by this check.")
    else:
        print("\n  Setup prerequisites OK. Release-specific readiness checks are still required.")
    print(f"  {report['next_action']}")
    return 0 if report["ok"] else 1


def register(sub):
    inf = sub.add_parser("infra", help="Infrastructure preflight: check CLIs and verify Agency MCP runtime")
    inf.add_argument("--tools-file", help="Optional fresh version-1 observed_at/available_tools inventory")
    inf.add_argument("--agency-path", help="Agency executable; otherwise discover PATH and manifest defaults")
    inf.add_argument("--json", action="store_true")
    inf.set_defaults(func=cmd_infra)
