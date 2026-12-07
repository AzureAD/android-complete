"""Host-agnostic Agency CLI & M365 infrastructure preflight contract tests."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest
import yaml

from orchestrator import cli, cli_common as C, infra, m365_capabilities as M


ROOT = Path(__file__).resolve().parents[1]


def inventory():
    return {
        "version": 1,
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "available_tools": {tool: tool for tool in M.REQUIRED_TOOLS},
    }


@pytest.fixture
def setup_manifest(tmp_path, monkeypatch):
    monkeypatch.delenv("RELEASE_AGENT_AGENCY_EXE", raising=False)
    monkeypatch.delenv("RELEASE_AGENT_AGENCY_PATH", raising=False)
    fake_agency = tmp_path / "agency.exe"
    fake_agency.write_bytes(b"MZ")
    monkeypatch.setattr(infra, "_shell_ok", lambda cmd: cmd == [str(fake_agency), "--version"])
    req = {
        "requirements": [{"id": "agency-cli", "name": "Agency CLI"}],
        "mcp_servers": [{
            "id": "teams",
            "name": "Teams MCP",
            "launcher": "agency",
            "args": ["mcp", "teams"],
            "readiness_tools": ["GetChat", "ListChatMembers"],
            "tools": ["GetChat", "ListChatMembers"],
        }],
        "m365_connectors": {"calendar_mail_files": "Agency Mail/WorkIQ", "teams": "Agency Teams"},
    }
    path = tmp_path / "requirements.yaml"
    path.write_text(yaml.safe_dump(req), encoding="utf-8")
    monkeypatch.setattr(C, "REQUIREMENTS_CONFIG", str(path))
    monkeypatch.setattr(C, "DEFAULT_RUNS_ROOT", str(tmp_path / "runs"))
    return path, fake_agency, req


def test_agency_runtime_satisfies_infra_without_claiming_authenticated_access(setup_manifest):
    path, fake_agency, _ = setup_manifest
    report = infra.run(str(path), agency_path=str(fake_agency))
    assert report["infrastructure_ok"] and report["ok"]
    assert report["setup_status"] == "ready"
    assert report["mcp_servers"][0]["status"] == "present"
    checks = report["m365_connectors"]
    assert checks["status"] == "agency_ready"
    assert checks["read_probes_required"] is True
    assert checks["permission_to_send"] is False
    assert "not authenticated access proof" in checks["detail"]


def test_fresh_tool_inventory_validates_cleanly_and_preserves_zero_send_permission(setup_manifest):
    path, fake_agency, _ = setup_manifest
    tools = inventory()
    report = infra.run(str(path), tool_inventory=tools, agency_path=str(fake_agency))
    assert report["ok"] and report["setup_status"] == "ready"
    checks = report["m365_connectors"]
    assert checks["status"] == "tools_available"
    assert not checks["missing_tools"]
    assert checks["read_probes_required"] is True
    assert checks["permission_to_send"] is False


@pytest.mark.parametrize("change", [
    "version", "missing_time", "naive", "stale", "future",
    "missing_tools", "non_mapping", "invalid_name",
])
def test_invalid_inventory_raises_value_error(setup_manifest, change):
    path, fake_agency, _ = setup_manifest
    tools = inventory()
    if change == "version":
        tools["version"] = True
    elif change == "missing_time":
        tools.pop("observed_at")
    elif change == "naive":
        tools["observed_at"] = "2026-10-20T12:00:00"
    elif change in ("stale", "future"):
        delta = timedelta(minutes=-16 if change == "stale" else 1)
        tools["observed_at"] = (datetime.now(timezone.utc) + delta).isoformat()
    elif change == "missing_tools":
        tools.pop("available_tools")
    elif change == "non_mapping":
        tools["available_tools"] = list(M.REQUIRED_TOOLS)
    elif change == "invalid_name":
        tools["available_tools"]["workiq_get_my_profile"] = {}
    with pytest.raises(ValueError):
        infra.run(str(path), tool_inventory=tools, agency_path=str(fake_agency))


def test_manifest_without_m365_section_validates_requirements_and_mcps(setup_manifest):
    path, fake_agency, req = setup_manifest
    req.pop("m365_connectors")
    path.write_text(yaml.safe_dump(req), encoding="utf-8")
    report = infra.run(str(path), agency_path=str(fake_agency))
    assert report["ok"] and report["m365_connectors"] is None
    assert report["setup_status"] == "ready"


@pytest.mark.parametrize("section", [None, {}, {"hosted_endpoint": "http://example.test/mcp"}])
def test_malformed_connector_declaration_is_not_ignored(setup_manifest, section):
    _, _, req = setup_manifest
    req["m365_connectors"] = section
    with pytest.raises(ValueError):
        infra.check_m365_connectors(req)


@pytest.mark.parametrize("content", [None, "{bad json", "null", "[]"])
def test_infra_cli_rejects_bad_inventory_files(setup_manifest, tmp_path, capsys, content):
    _, fake_agency, _ = setup_manifest
    bad_path = tmp_path / "bad.json"
    if content is not None:
        bad_path.write_text(content, encoding="utf-8")
    assert cli.main(["infra", "--agency-path", str(fake_agency), "--tools-file", str(bad_path), "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert not result["ok"] and result["error"]


@pytest.mark.parametrize("tool,integration", [
    ("workiq_get_my_profile", "Microsoft 365 calendar/mail/files"),
    ("microsoft_teams-GetChat", "Microsoft Teams"),
    ("playwright-browser_snapshot", "Browser"),
])
def test_missing_tool_in_inventory_reports_specific_missing_integration(
    setup_manifest, tmp_path, capsys, tool, integration
):
    _, fake_agency, _ = setup_manifest
    tools = inventory()
    tools["available_tools"].pop(tool)
    inv_path = tmp_path / "tools.json"
    inv_path.write_text(json.dumps(tools), encoding="utf-8")
    assert cli.main(["infra", "--agency-path", str(fake_agency), "--tools-file", str(inv_path)]) == 1
    output = capsys.readouterr().out
    assert "ACTION NEEDED" in output and integration in output
    assert "Setup needs attention" in output


def test_missing_cli_requirement_blocks_setup(setup_manifest, monkeypatch):
    path, fake_agency, _ = setup_manifest
    monkeypatch.setattr(infra, "check_requirements", lambda *a, **kw: [
        {"id": "python", "name": "Python", "ok": False, "install": "Install Python"}
    ])
    report = infra.run(str(path), agency_path=str(fake_agency))
    assert report["setup_status"] == "blocked" and not report["infrastructure_ok"]
    assert report["next_action"] == "Fix the reported installation items, then rerun setup."


def test_machine_setup_does_not_discover_lock_or_adopt_an_existing_release(
    setup_manifest, monkeypatch, capsys
):
    _, fake_agency, _ = setup_manifest
    monkeypatch.setattr(C, "effective_release", lambda *a: pytest.fail("setup bound to an existing release"))
    monkeypatch.setattr(C, "load_orch", lambda *a: pytest.fail("setup loaded a release's pinned workflow"))
    assert cli.main(["infra", "--agency-path", str(fake_agency), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_repo_manifest_declares_enforced_connector_contract():
    req = infra.load_requirements(str(ROOT / "config" / "requirements.yaml"))
    checks = infra.check_m365_connectors(req)
    assert checks["status"] == "agency_missing"
    assert "workiq.fetch" in checks["required_tools"]
    assert not any(server["id"] == "workiq" for server in req["mcp_servers"])


@pytest.mark.parametrize("source", ["explicit", "environment", "path", "default"])
def test_agency_launcher_discovery_accepts_user_specific_locations(tmp_path, monkeypatch, source):
    launcher = tmp_path / "tools in a different folder" / "agency.exe"
    launcher.parent.mkdir()
    launcher.write_bytes(b"test launcher metadata")
    monkeypatch.delenv("RELEASE_AGENT_AGENCY_EXE", raising=False)
    monkeypatch.delenv("RELEASE_AGENT_AGENCY_PATH", raising=False)
    monkeypatch.setattr(infra.shutil, "which", lambda _: str(launcher) if source == "path" else None)
    if source == "environment":
        monkeypatch.setenv("RELEASE_AGENT_AGENCY_PATH", str(launcher))
    req = {"mcp_servers": [{"launcher": "agency", "command": str(launcher)}]} if source == "default" else {}
    assert infra.resolve_agency_path(
        req, preferred=str(launcher) if source == "explicit" else None
    ) == str(launcher)


def test_explicit_bad_agency_path_does_not_fall_back_to_another_install(tmp_path, monkeypatch):
    launcher = tmp_path / "agency.exe"
    launcher.write_bytes(b"test")
    monkeypatch.setattr(infra.shutil, "which", lambda _: str(launcher))
    assert infra.resolve_agency_path({}, preferred=str(tmp_path / "missing.exe")) is None


def test_missing_agency_launcher_is_reported_as_path_request(tmp_path, monkeypatch):
    monkeypatch.delenv("RELEASE_AGENT_AGENCY_EXE", raising=False)
    monkeypatch.delenv("RELEASE_AGENT_AGENCY_PATH", raising=False)
    monkeypatch.setattr(infra.shutil, "which", lambda _: None)
    monkeypatch.setattr(infra, "expand", lambda s: str(tmp_path / "missing-default-agency.exe") if "APPDATA" in (s or "") else s)
    path = tmp_path / "requirements.yaml"
    path.write_text(yaml.safe_dump({
        "mcp_servers": [{"id": "teams", "launcher": "agency", "tools": ["GetChat"]}],
    }), encoding="utf-8")
    report = infra.run(str(path))
    assert not report["ok"] and report["path_requests"][0]["flag"] == "--agency-path"
    assert report["mcp_servers"][0]["status"] == "launcher_missing"


def test_existing_file_that_fails_agency_version_is_provider_missing(tmp_path, monkeypatch):
    launcher = tmp_path / "broken-agency.exe"
    launcher.write_bytes(b"not executable")
    monkeypatch.setattr(infra, "_shell_ok", lambda *a: False)
    result = infra.check_mcp_servers(
        {"mcp_servers": [{"id": "teams", "launcher": "agency", "tools": ["GetChat"]}]},
        agency_path=str(launcher),
    )
    assert result[0]["status"] == "provider_missing"
