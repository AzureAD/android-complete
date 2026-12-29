"""Agency MCP structured WorkIQ fetch discovery, validation, and exact read handoffs."""
from datetime import datetime, timedelta, timezone
import json

import pytest

from orchestrator import agency_mcp, cli, cli_common as C, m365_capabilities as M, structured_fetch as F
from tests.test_m365_capabilities import evidence, state


@pytest.fixture
def fake_agency(tmp_path, monkeypatch):
    binary = tmp_path / "agency.exe"
    binary.write_bytes(b"MZ-test-agency")
    monkeypatch.setattr(agency_mcp, "resolve_agency_exe", lambda explicit=None: (
        str(binary) if explicit in (None, str(binary)) else (_ for _ in ()).throw(
            agency_mcp.AgencyTransportUnavailableError("explicit agency missing"))
    ))
    return binary


def test_discover_agency_returns_verified_agency_mcp_route(fake_agency):
    discovered = F.discover_agency()
    assert discovered["status"] == "available"
    assert discovered["kind"] == "agency_mcp"
    assert discovered["server"] == "workiq"
    assert discovered["agency_exe"] == str(fake_agency)
    assert F.route({}, discovered) == discovered


def test_explicit_missing_agency_path_fails_cleanly_without_fallback(fake_agency, tmp_path):
    missing = tmp_path / "missing-agency.exe"
    result = F.discover_agency(agency_exe=str(missing))
    assert result["status"] == "missing"
    assert F.route({}, result) is None


@pytest.mark.parametrize("alias", sorted(F.FETCH_ALIASES))
def test_actual_mcp_alias_needs_no_cli_or_custom_registration(alias):
    assert F.route({F.FETCH_TOOL: alias}) == {"kind": "mcp", "tool": alias}


@pytest.mark.parametrize("alias", ["Agency--workiq-fetch", "workiq_fetch", "mcp__agency__workiq_fetch"])
def test_supported_host_names_use_the_actual_exposed_fetch_handle(alias):
    assert F.route({F.FETCH_TOOL: alias}) == {"kind": "mcp", "tool": alias}


def test_read_executes_via_agency_workiq_with_injection_seam(fake_agency):
    calls = []

    def fake_fetch(path, owner, *, agency_exe=None, **_kw):
        calls.append((path, owner, agency_exe))
        return {"value": [{"id": "g1"}]}

    url = "/groups?$filter=mail%20eq%20%27o%27%27brien%40example.test%27&$top=100"
    res = F.read("owner@example.test", url, fetch_callable=fake_fetch)
    assert res["result"] == {"value": [{"id": "g1"}]}
    assert res["arguments"] == {"entityUrls": [url]}
    assert res["structured_fetch"]["kind"] == "agency_mcp"
    assert calls == [(url, "owner@example.test", str(fake_agency))]


def test_cli_pagination_reuses_verified_agency_route_and_rejects_deleted_binary(fake_agency, tmp_path, monkeypatch, capsys):
    discovered = F.discover_agency()
    route_path = tmp_path / "route.json"
    route_path.write_text(json.dumps(discovered), encoding="utf-8")
    monkeypatch.setattr(agency_mcp, "fetch_workiq_entity", lambda path, owner, **kw: {"value": []})

    args = [
        "workiq-read",
        "--account", "owner@example.test",
        "--route-file", str(route_path),
        "--entity-url", "/groups/one/members",
    ]
    assert cli.main(args) == 0
    assert json.loads(capsys.readouterr().out)["result"] == {"value": []}

    fake_agency.unlink()
    assert cli.main(args) == 1
    assert "Agency WorkIQ MCP route requires a real agency executable" in capsys.readouterr().out


@pytest.mark.parametrize("bad_result", [{"error": "AccessDenied"}, None, "a semantic summary"])
def test_failed_or_unstructured_fetch_never_becomes_a_success_envelope(fake_agency, bad_result):
    with pytest.raises(ValueError):
        F.read(
            "owner@example.test",
            "/groups",
            fetch_callable=lambda *_a, **_kw: bad_result,
        )


def test_agency_route_replaces_only_fetch_capability_not_other_required_tools(fake_agency):
    discovered = F.discover_agency()
    proof = evidence(state())
    proof["available_tools"].pop(F.FETCH_TOOL)
    assert F.FETCH_TOOL in M.missing_tools(proof["available_tools"])
    proof["structured_fetch"] = discovered
    assert not M.missing_tools(proof["available_tools"], structured_fetch=discovered)
    assert M.validate(state(), proof)["structured_fetch"] == discovered
    proof["available_tools"].pop("workiq_list_events")
    assert M.missing_tools(proof["available_tools"], structured_fetch=discovered) == ["workiq_list_events"]
    changed = {**discovered, "observed_at": (datetime.now(timezone.utc) - timedelta(minutes=16)).isoformat()}
    with pytest.raises(ValueError, match="stale"):
        M.missing_tools(proof["available_tools"], structured_fetch=changed)


def test_roster_followup_uses_returned_group_id_and_never_changes_target():
    proof = evidence(state())["observations"]
    member = proof["roster"].pop()
    request = M.read_plan("owner@example.test", proof)["requests"]["roster_next"]
    assert request["arguments"] == member["arguments"]
    proof["roster"].append(member)
    assert "roster_next" not in M.read_plan("owner@example.test", proof)["requests"]


def test_read_cli_never_discovers_loads_or_changes_release(fake_agency, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(C, "effective_release", lambda *a: pytest.fail("release discovery"))
    monkeypatch.setattr(C, "load_orch", lambda *a: pytest.fail("release loaded"))
    monkeypatch.setattr(agency_mcp, "fetch_workiq_entity", lambda *_a, **_kw: {"value": []})
    root = tmp_path / "no release runs"
    assert cli.main([
        "--runs-root", str(root),
        "workiq-read",
        "--account", "owner@example.test",
        "--entity-url", "/groups",
    ]) == 0
    assert json.loads(capsys.readouterr().out)["tool"] == F.FETCH_TOOL
    assert not root.exists()


def test_permission_denial_and_eula_errors_surface_explicitly(fake_agency):
    with pytest.raises(ValueError, match="403"):
        F.read(
            "owner@example.test",
            "/groups",
            fetch_callable=lambda *_a, **_kw: (_ for _ in ()).throw(
                ValueError("WorkIQ fetch failed (HTTP 403): AccessDenied")
            ),
        )
    with pytest.raises(F.WorkIqEulaRequiredError, match="accept-eula"):
        F.read(
            "owner@example.test",
            "/groups",
            fetch_callable=lambda *_a, **_kw: (_ for _ in ()).throw(
                ValueError("Please accept End User License Agreement via workiq accept-eula")
            ),
        )

