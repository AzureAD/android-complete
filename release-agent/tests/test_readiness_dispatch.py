"""Persisted CLI routing with fake providers; no live release or host actions."""
import json
import shlex

import pytest

from orchestrator import cli, cli_common as C, render
from orchestrator.readiness import dispatch_plan
from tests._harness import CONFIG, _orch, _pass_scout_checks, _stub_build_defs
from tests.test_m365_capabilities import evidence


RID = "2026-11"
EXTERNAL_IDS = {"ccd_confirmed"}


def _config_with_external_ccd(tmp_path):
    """Clone config/*.yaml with `ccd_confirmed` marked `source: external`
    so persisted external-probe dispatch tests continue exercising the external queue contract."""
    import shutil, yaml
    from pathlib import Path

    cfg_dir = tmp_path / "_ext_cfg"
    cfg_dir.mkdir(exist_ok=True)
    src_dir = Path(CONFIG).parent
    for yml in src_dir.glob("*.yaml"):
        shutil.copy2(yml, cfg_dir / yml.name)
    data = yaml.safe_load((src_dir / "readiness.yaml").read_text(encoding="utf-8"))
    for it in data.get("items", []):
        if it.get("id") == "ccd_confirmed":
            it["source"] = "external"
    (cfg_dir / "readiness.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return str(cfg_dir / "phases.yaml")


def call(capsys, root, *args, config=None):
    prefix = ["--runs-root", str(root)]
    if config:
        prefix += ["--config", str(config)]
    code = cli.main([*prefix, *args])
    return code, capsys.readouterr().out


def start(capsys, root, monkeypatch, *, config=None):
    from tools import checks
    _stub_build_defs("pass")
    monkeypatch.setattr(checks, "read_pipeline_variable",
                        lambda *args, **kwargs: (True, None, "offline provider fixture"))
    code, out = call(capsys, root, "init", "--release", RID, "--json",
                     "--owner-email", "owner@example.test", "--timezone", "America/Los_Angeles",
                     config=config)
    assert code == 0
    payload = json.loads(out)
    assert payload["readiness_dispatch"]["continue_automatically"]
    code, _ = call(capsys, root, "verify", "--release", RID, "--pending-only", config=config)
    assert code == 0
    state = C.load_state(str(root), RID)
    from tests._automation import seed_driver
    seed_driver(root, state)
    return state


@pytest.mark.parametrize("surface", [
    "checklist", "checklist-json", "checklist-verify", "attest", "attest-json",
    "status", "status-json", "next", "next-json", "resume", "verify",
])
def test_test5_python_only_state_cannot_hide_external_queue(
        tmp_path, monkeypatch, capsys, surface):
    ext_cfg = _config_with_external_ccd(tmp_path)
    start(capsys, tmp_path, monkeypatch, config=ext_cfg)
    command = surface.split("-")[0]
    args = [command, "--release", RID]
    if surface.endswith("-json"):
        args.append("--json")
    elif surface == "checklist-verify":
        args.append("--verify")
    if command == "attest":
        args = ["checklist", "--release", RID, "--attest-prompt"]
        if surface.endswith("-json"):
            args.append("--json")
    code, out = call(capsys, tmp_path, *args, config=ext_cfg)
    assert code == 0
    if surface.endswith("-json"):
        payload = json.loads(out)
        plan = payload if command == "attest" else payload[
            "dispatch" if command == "checklist" else "readiness_dispatch"]
        assert {item["id"] for item in plan["pending_auto_checks"]} == EXTERNAL_IDS
        assert plan["continue_automatically"] and not plan["may_return_to_user"]
    elif command == "status":
        assert "Required:" in out and "| | Type | Item | Status |" not in out
    else:
        assert "The orchestrator must exhaust all runnable readiness checks" in out
        assert "Automated queue (not owner tasks)" in out
        for iid in EXTERNAL_IDS:
            assert f"`{iid}`" in out
        if command != "verify":
            assert "| | Type | Item | Status |" in out
    saved = C.load_state(str(tmp_path), RID)
    assert set(saved.readiness_items) == {
        "build_access", "mcp_servers", "m365_access", "teams_notify", "adx_access", "oncall_now", "play_console_api"
    }
    assert not saved.steps and not saved.notification_deliveries
    assert call(capsys, tmp_path, "checklist", "--release", RID,
                "--attest-prompt", "--handoff", "--json", config=ext_cfg)[0] == 2


@pytest.mark.parametrize("outcome", ["pass", "needs_input", "fail"])
def test_persisted_host_dispatch_exhausts_every_probe_before_handoff(
        tmp_path, monkeypatch, capsys, outcome):
    ext_cfg = _config_with_external_ccd(tmp_path)
    start(capsys, tmp_path, monkeypatch, config=ext_cfg)
    executed = []
    while True:
        code, out = call(capsys, tmp_path, "checklist", "--release", RID,
                         "--attest-prompt", "--handoff", "--json", config=ext_cfg)
        payload = json.loads(out)
        if code == 0:
            break
        assert code == 2 and not payload["may_return_to_user"] and not payload["ready"]
        assert "answers" not in payload
        # Simulate the host receiving one real-shaped response at a time and
        # recording it through the actual persisted CLI, not hand-editing state.
        item = payload["pending_auto_checks"][0]
        iid, probe = item["id"], item["probe"]
        assert iid not in executed
        executed.append(iid)
        kwargs = []
        actual = outcome if iid == "ccd_confirmed" else "pass"
        if "command" in probe:
            rc, observed = call(capsys, tmp_path, *shlex.split(probe["command"]), config=ext_cfg)
            assert rc == 0 and isinstance(json.loads(observed), dict)
        elif iid == "silent_perms":
            assert probe == {"tool": "m_get_settings", "arguments": {}}
            assert "workiq" in item["required_servers"]
        elif iid == "teams_notify":
            assert probe == {"tool": "m_relay_status", "arguments": {}}
        elif iid == "adx_access":
            assert probe["arguments"]["query"] == "print 1"
            assert probe["arguments"]["cluster_uri"].startswith("https://")
            assert probe["arguments"]["database"]
        elif iid == "oncall_now":
            assert probe["arguments"]["teamIds"] == [78848]
            assert item["identity_probe"]["tool"] == "icm-get_my_icm_context"
        elif iid == "m365_access":
            assert probe["command"] == f"m365-capabilities --release {RID}"
        else:
            pytest.fail(f"Unexecutable probe: {item}")
        if iid == "m365_access":
            path = tmp_path / "observations.json"
            path.write_text(json.dumps(evidence(C.load_state(str(tmp_path), RID))), encoding="utf-8")
            kwargs = ["--evidence-file", str(path)]
        code, _ = call(capsys, tmp_path, "record-check", "--release", RID,
                        "--item", iid, "--status", actual,
                        "--detail", "offline probe result; explicit date decision needed" if actual == "needs_input"
                        else "offline probe result", *kwargs, config=ext_cfg)
        assert code == 0
    assert set(executed) == EXTERNAL_IDS and len(executed) == 1
    assert payload["may_return_to_user"] and not payload["continue_automatically"]
    assert payload["progression_policy"] == "automatic_until_input_or_wait"
    assert payload["display_before_prompt"]
    assert payload["pending_auto_checks"] == []
    assert payload["next_action"] == {
        "pass": "attest", "needs_input": "resolve_auto_input", "fail": "resolve_auto_checks",
    }[outcome]
    assert payload["ready"] == (outcome == "pass")
    assert payload["input_required_auto_checks"] == (["ccd_confirmed"] if outcome == "needs_input" else [])
    saved = C.load_state(str(tmp_path), RID)
    assert not saved.steps and not saved.gate_decisions and not saved.notification_deliveries
    assert not C.load_orch(str(tmp_path), RID, ext_cfg)[1].gate.signed
    assert len([line for line in payload["display_markdown"].splitlines() if line.startswith("|")]) == 14
    if outcome == "pass":
        assert set(payload["confirm_items"]) == {
            "play_console_access", "oncall_window", "saw_ame", "yubikey"}
    else:
        assert "answers" not in payload and "offline probe result" in payload["display_markdown"]


def test_input_hold_requires_evidence_and_never_satisfies_or_retries(tmp_path, monkeypatch, capsys):
    start(capsys, tmp_path, monkeypatch)
    path = tmp_path / RID / "release-state.json"
    before = path.read_bytes()
    code, out = call(capsys, tmp_path, "record-check", "--release", RID,
                    "--item", "ccd_confirmed", "--status", "needs_input")
    assert code == 1 and "specific missing input or consent" in out
    assert path.read_bytes() == before
    code, _ = call(capsys, tmp_path, "record-check", "--release", RID,
                   "--item", "ccd_confirmed", "--status", "needs_input",
                   "--detail", "Need owner selection between default CCD and pipeline override")
    assert code == 0
    st, orch = C.load_orch(str(tmp_path), RID, CONFIG)
    chk = orch.gate.checklist()
    assert not next(item for item in chk["items"] if item["id"] == "ccd_confirmed")["satisfied"]
    assert "ccd_confirmed" in chk["dispatch"]["input_required_auto_checks"]
    assert not chk["dispatch"]["continue_automatically"] and chk["dispatch"]["may_return_to_user"]
    assert "ccd_confirmed" not in {item["id"] for item in chk["dispatch"]["pending_auto_checks"]}
    assert "Input needed" in render.readiness_table(chk, RID)
    assert not orch.gate.signed


def test_invalidated_capability_pass_is_executable_not_a_failed_probe():
    st, orch = _orch()
    st.owner_email = "changed-owner@example.test"
    chk = orch.gate.checklist()
    plan = chk["dispatch"]
    assert {item["id"] for item in plan["pending_auto_checks"]} == {"m365_access"}
    assert plan["failed_auto_checks"] == [] and not plan["may_return_to_user"]
    row = next(line for line in render.readiness_table(chk, st.release_id).splitlines()
               if "**M365 connector capabilities**" in line)
    assert "Outstanding" in row and "PASS" not in row and "prior evidence" in row


def test_verify_re_runs_invalidated_m365_capability_read_proof(tmp_path, capsys):
    st, _ = _orch()
    st.owner_email = "changed-owner@example.test"
    C.save_state(st, str(tmp_path), st.release_id)
    code, out = call(capsys, tmp_path, "verify", "--release", st.release_id, "--pending-only")
    assert code == 0 and "[OK] m365_access: pass" in out
    reloaded, orch2 = C.load_orch(str(tmp_path), st.release_id, CONFIG)
    assert next(i for i in orch2.gate.checklist()["items"] if i["id"] == "m365_access")["satisfied"]


@pytest.mark.parametrize("hold", ["halt", "cancellation", "decline"])
def test_readiness_exhaustion_preserves_release_holds(hold):
    st, orch = _orch(signed=False)
    if hold == "decline":
        orch.gate.decline(["yubikey"])
    else:
        setattr(st, hold, {"reason": "owner stopped", "at": "2026-10-22T04:00:00Z"})
    report = orch.status_report()
    plan = report["readiness_dispatch"]
    assert report["readiness"]["dispatch"] == plan
    assert plan["continue_automatically"] == (hold == "decline")
    assert plan["may_return_to_user"] == (hold != "decline")
    if hold == "decline":
        assert "The orchestrator must exhaust" in render.status_view(report)
    else:
        assert "Automated queue" not in render.status_view(report)


def test_pending_only_python_dispatch_does_not_replay_failed_verifier():
    st, orch = _orch(signed=False)
    st.readiness_items["build_access"] = {"status": "fail", "message": "access denied"}
    pending = orch.gate.checklist()["dispatch"]["pending_auto_checks"]
    assert all("--pending-only" in item["probe"]["command"]
               for item in pending if item["source"] == "python")
    orch.gate.verify(pending_only=True)
    assert st.readiness_items["build_access"] == {"status": "fail", "message": "access denied"}
    assert st.readiness_items["mcp_servers"]["status"] == "pass"


def test_no_readiness_configuration_has_no_artificial_probe_queue():
    assert dispatch_plan({"items": [], "signed": True}, RID)["may_return_to_user"]


def test_plain_handoff_refuses_pending_work_and_complete_decline_is_not_an_attestation(
        tmp_path, monkeypatch, capsys):
    ext_cfg = _config_with_external_ccd(tmp_path)
    start(capsys, tmp_path, monkeypatch, config=ext_cfg)
    code, out = call(capsys, tmp_path, "checklist", "--release", RID, "--handoff", config=ext_cfg)
    assert code == 2 and "Automated queue" in out
    st, orch = C.load_orch(str(tmp_path), RID, ext_cfg)
    _pass_scout_checks(orch)
    orch.gate.decline(["yubikey"])
    C.save_state(st, str(tmp_path), RID)
    code, out = call(capsys, tmp_path, "checklist", "--release", RID,
                     "--attest-prompt", "--handoff", config=ext_cfg)
    assert code == 0 and "| | Type | Item | Status |" in out
    assert "Your confirmation needed" not in out and "blocked" in out


def test_dispatch_uses_configured_coordinates_not_author_defaults(monkeypatch):
    from orchestrator import agency_mcp as A
    from phases import readiness_verifiers as RV

    seen = {}
    monkeypatch.setattr(A, "query_kusto", lambda c, d, q, **_kw: (seen.update(cluster=c, db=d, q=q) or [{"print_0": 1}]))
    monkeypatch.setattr(A, "inspect_icm_oncall", lambda tid, owner_email=None, **_kw: (
        seen.update(team_id=tid, owner=owner_email) or {"primary_alias": "other", "is_primary": False, "is_backup": False}
    ))
    assert RV.verify_kusto_access({"cluster_uri": "https://other.kusto.windows.net", "database": "custom-db"}).status == "pass"
    assert seen["cluster"] == "https://other.kusto.windows.net" and seen["db"] == "custom-db" and seen["q"] == "print 1"
    st_fake = type("S", (), {"owner_email": "owner@microsoft.com"})()
    assert RV.verify_oncall({"team_id": 123456, "team_name": "Custom Team"}, st_fake).status == "pass"
    assert seen["team_id"] == 123456 and seen["owner"] == "owner@microsoft.com"

    st, orch = _orch(signed=False)
    chk = orch.gate.checklist()
    plan = dispatch_plan(chk, "2099-12")
    tasks = {item["id"]: item for item in plan["pending_auto_checks"]}
    assert "2099-12" in tasks["ccd_confirmed"]["probe"]["command"]
    assert tasks["m365_access"]["probe"]["command"] == "verify --release 2099-12 --pending-only"
    assert tasks["adx_access"]["probe"]["command"] == "verify --release 2099-12 --pending-only"
    assert tasks["oncall_now"]["probe"]["command"] == "verify --release 2099-12 --pending-only"
