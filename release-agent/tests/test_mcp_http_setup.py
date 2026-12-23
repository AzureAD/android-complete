"""HTTP and Agency MCP manifest validation without touching any dotfile config."""
from copy import deepcopy
import json

import pytest
import yaml

from orchestrator import cli, cli_common as C, infra


ENDPOINT = "https://connector.example.test/mcp"
HTTP_SERVER = {
    "id": "example_http",
    "name": "Example HTTP MCP",
    "type": "http",
    "url": ENDPOINT,
    "tools": [],
}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    fake_agency = tmp_path / "agency.exe"
    fake_agency.write_bytes(b"MZ")
    monkeypatch.setattr(infra, "_shell_ok", lambda cmd: cmd == [str(fake_agency), "--version"])
    manifest = {
        "requirements": [{"id": "agency-cli", "name": "Agency CLI"}],
        "mcp_servers": [deepcopy(HTTP_SERVER)],
        "m365_connectors": {"calendar_mail_files": "Agency Mail/WorkIQ", "teams": "Agency Teams"},
    }
    path = tmp_path / "requirements.yaml"
    path.write_text(yaml.safe_dump(manifest), encoding="utf-8")
    monkeypatch.setattr(C, "REQUIREMENTS_CONFIG", str(path))
    monkeypatch.setattr(C, "DEFAULT_RUNS_ROOT", str(tmp_path / "runs"))
    return fake_agency, path, manifest


def test_http_endpoint_validates_purely_in_memory(setup, tmp_path):
    fake_agency, _, req = setup
    result = infra.check_mcp_servers(req, agency_path=str(fake_agency))
    assert result[0]["status"] == "present"
    assert result[0]["transport"] == "http"
    assert result[0]["url"] == ENDPOINT


@pytest.mark.parametrize("url", [
    "http://workiq.example/mcp",
    "https://user:secret@workiq.example/mcp",
    "https://workiq.example/mcp?access_token=secret",
    "https://workiq.example/mcp#fragment",
    None,
])
def test_invalid_http_manifest_rejects_insecure_or_credential_bearing_urls(setup, url):
    fake_agency, _, req = setup
    req["mcp_servers"][0]["url"] = url
    with pytest.raises(ValueError, match="credential-free HTTPS"):
        infra.check_mcp_servers(req, agency_path=str(fake_agency))


def test_infra_cli_validates_agency_and_http_without_release_dispatch(setup, monkeypatch, capsys):
    fake_agency, _, _ = setup
    monkeypatch.setattr(C, "effective_release", lambda *a: pytest.fail("release discovery"))
    monkeypatch.setattr(C, "load_orch", lambda *a: pytest.fail("release loaded"))
    result = cli.main(["infra", "--agency-path", str(fake_agency), "--json"])
    report = json.loads(capsys.readouterr().out)
    assert result == 0 and report["ok"] is True
    assert report["mcp_servers"][0]["status"] == "present"
    assert report["m365_connectors"]["status"] == "agency_ready"
    assert not (fake_agency.parent / "runs").exists()


def test_repo_requires_fetch_capability_via_agency_without_hosted_workiq():
    req = infra.load_requirements(C.REQUIREMENTS_CONFIG)
    assert not any(server["id"] == "workiq" for server in req["mcp_servers"])
    assert "hosted_endpoint" not in req["m365_connectors"]
    assert "workiq.fetch" in infra.check_m365_connectors(req)["required_tools"]
