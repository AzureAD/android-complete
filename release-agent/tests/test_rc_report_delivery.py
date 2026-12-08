# Copyright (c) Microsoft Corporation. All rights reserved.
"""RC summary notification (direct from captured evidence), 2-step contract, and human gate."""
from argparse import Namespace
from copy import deepcopy
from datetime import date
import json

import pytest

from orchestrator import cli, cli_common as C, delivery as D, environment as mocks, schedule
from orchestrator.commands.delivery_cmd import finish
from orchestrator.commands.step_action import prepare_step
from orchestrator.state import ReleaseState, StepState
from tests._context import context, fresh_orchestrator as Orchestrator
from tests._harness import CONFIG, _ready_for_rc_report, _seed_rc_pipeline
from steps.build_verify import rc_report as R, rc_report_notify as N


@pytest.fixture
def ready(monkeypatch):
    st = ReleaseState(release_id="2026-08", ccd="2026-08-26", owner_email="test@example.com")
    _ready_for_rc_report(st)
    _seed_rc_pipeline(st, {"total": 100, "passed": 100, "failed": 0},
                      {"total": 100, "passed": 100, "failed": 0})
    orch = Orchestrator(CONFIG, st, step_defaults={}, as_of=date(2026, 9, 11))
    monkeypatch.setattr(mocks, "load_step_defaults", lambda *_a, **_kw: {})
    monkeypatch.setattr(schedule, "now_local", lambda zone: orch.now_local.astimezone(zone))
    return st, orch


def test_rc_report_notify_builds_directly_without_sharepoint_publish(ready):
    st, orch = ready
    assert orch.workflow.step("build_verify", "rc_report_publish") is None
    args = Namespace(phase="build_verify", step="rc_report_notify", release=st.release_id)
    out = prepare_step(args, st, orch)
    assert out["tool"] == "workiq_send_email"
    assert "permission_to_send" not in out
    assert out["ready_to_execute"] is True
    assert out["mcp_arguments"]["to"] == ["test@example.com"]
    assert out["mcp_arguments"]["isHtml"] is True
    assert "MRWP ECS:" in out["mcp_arguments"]["body"]
    assert "MRWP Local:" in out["mcp_arguments"]["body"]
    assert "_also_email" not in out["mcp_arguments"]
    assert len(out["notifications"]) == 1
    assert out["notifications"][0]["tool"] == "workiq_send_email"
    assert out["execution_protocol"]["contract"] == "python_direct_delivery"
    assert "deliver-step" in out["execute_command"]
    assert "record-step" in out["complete_command"]


def test_deliver_one_step_completes_rc_report_notify_directly_via_agency_mcp(ready, tmp_path):
    """`deliver_one_step` delivers the rich HTML RC verification report directly via
    `workiq_send_email` (`SendEmailWithAttachments`) and records report_lineage + gate_preconditions."""
    from orchestrator.commands.deliver_cmd import deliver_one_step

    st, _ = ready
    C.save_state(st, str(tmp_path), st.release_id)
    calls: list[dict] = []

    def fake_mcp(server: str, tool_name: str, arguments: dict) -> dict:
        calls.append({"server": server, "tool": tool_name, "args": arguments})
        return {"id": f"msg-{len(calls)}", "status": "ok"}

    res = deliver_one_step(
        str(tmp_path),
        st.release_id,
        CONFIG,
        "build_verify",
        "rc_report_notify",
        mcp_caller=fake_mcp,
    )
    assert res["status"] == "done"
    assert [c["server"] for c in calls] == ["mail"]
    assert calls[0]["tool"] == "SendEmailWithAttachments"
    assert calls[0]["args"]["to"] == ["test@example.com"]
    assert calls[0]["args"]["contentType"] == "HTML"
    assert "MRWP ECS:" in calls[0]["args"]["body"]
    assert "<a href=" in calls[0]["args"]["body"]

    saved = C.load_state(str(tmp_path), st.release_id)
    assert saved.is_done("build_verify", "rc_report_notify")
    assert saved.get_step("build_verify", "rc_report_notify").data.get("report_lineage")
    assert saved.get_step("build_verify", "rc_report_notify").data.get("gate_preconditions")


def test_two_step_contract_completes_rc_notify_and_unlocks_human_gate(ready, tmp_path, capsys):
    st, orch = ready
    C.save_state(st, str(tmp_path), st.release_id)

    assert cli.main([
        "--runs-root", str(tmp_path),
        "step-action", "--release", st.release_id,
        "--phase", "build_verify", "--step", "rc_report_notify",
    ]) == 0
    action = json.loads(capsys.readouterr().out)
    assert action["tool"] == "workiq_send_email"
    assert action["mcp_arguments"]["body"]

    assert cli.main([
        "--runs-root", str(tmp_path),
        "record-step", "--release", st.release_id,
        "--phase", "build_verify", "--step", "rc_report_notify",
        "--status", "pass", "--detail", "Emailed HTML RC verification report",
    ]) == 0
    capsys.readouterr()

    saved = C.load_state(str(tmp_path), st.release_id)
    assert saved.is_done("build_verify", "rc_report_notify")
    assert saved.get_step("build_verify", "rc_report_notify").data.get("report_lineage")
    assert not saved.is_done("build_verify", "rc_report_gate")

    saved_orch = Orchestrator(CONFIG, saved, step_defaults={}, as_of=date(2026, 9, 11))
    assert saved_orch.approve_gate("Owner reviewed RC summary; proceed to Bug Bash").kind == "ran"
    assert saved.is_done("build_verify", "rc_report_gate")
    assert saved_orch.current_phase_id() == "bug_bash"


def test_changed_source_after_notify_blocks_stale_gate_approval(ready, tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("RELEASE_AGENT_REPORTS_DIR", str(tmp_path / "reports"))
    st, orch = ready
    st.set_step("build_verify", "rc_report_generate", StepState(status="pending"))
    # Run real rc_report_generate so it captures report_lineage + gate_preconditions
    orch.run_until_gate()
    assert st.is_done("build_verify", "rc_report_generate")
    C.save_state(st, str(tmp_path), st.release_id)
    capsys.readouterr()

    saved = C.load_state(str(tmp_path), st.release_id)
    _seed_rc_pipeline(saved, {"total": 100, "passed": 95, "failed": 5},
                      {"total": 100, "passed": 95, "failed": 5})
    C.save_state(saved, str(tmp_path), saved.release_id)

    assert cli.main([
        "--runs-root", str(tmp_path), "approve", "--release", saved.release_id,
        "--comment", "Reviewed the earlier clean report",
    ]) == 1
    assert "Gate precondition source changed" in capsys.readouterr().out
    after = C.load_state(str(tmp_path), saved.release_id)
    assert not after.is_done("build_verify", "rc_report_gate")


def test_rc_report_generate_persists_html_and_unlocks_gate_without_email(ready, tmp_path, monkeypatch):
    """rc_report_generate saves standalone HTML to disk and unlocks rc_report_gate even if rc_report_notify fails."""
    reports_dir = tmp_path / "reports"
    monkeypatch.setenv("RELEASE_AGENT_REPORTS_DIR", str(reports_dir))
    st, orch = ready
    st.set_step("build_verify", "rc_report_generate", StepState(status="pending"))
    orch.run_until_gate()
    gen_rec = st.get_step("build_verify", "rc_report_generate")
    assert gen_rec.status == "done"
    assert gen_rec.data["report_path"].endswith("-rc1-verification-report.html")
    assert (reports_dir / f"{st.release_id}-rc1-verification-report.html").is_file()
    html_text = (reports_dir / f"{st.release_id}-rc1-verification-report.html").read_text(encoding="utf-8")
    assert "<!doctype html>" in html_text.lower()
    assert gen_rec.data["report_url"].startswith("/api/releases/report?path=")
    assert gen_rec.data["rc_reports"][0]["rc"] == 1

    # Even if rc_report_notify is blocked (e.g. WorkIQ down), rc_report_gate is still ready for owner decision!
    st.set_step("build_verify", "rc_report_notify", StepState(status="blocked", note="WorkIQ unavailable"))
    C.save_state(st, str(tmp_path), st.release_id)
    _, orch2 = C.load_orch(str(tmp_path), st.release_id, CONFIG)
    snap = orch2.status_report()
    gate_step = next(s for s in snap["current_steps"] if s["id"] == "rc_report_gate")
    assert gate_step["state"] == "gate"


def test_fail_step_attaches_actionable_remediation_and_escape_hatches(ready, tmp_path, capsys):
    st, _ = ready
    C.save_state(st, str(tmp_path), st.release_id)
    assert cli.main([
        "--runs-root", str(tmp_path),
        "fail-step", "--release", st.release_id,
        "--phase", "build_verify", "--step", "rc_report_notify",
        "--tool", "workiq", "--reason", "M365 token expired",
    ]) == 0
    capsys.readouterr()

    saved = C.load_state(str(tmp_path), st.release_id)
    step = saved.get_step("build_verify", "rc_report_notify")
    assert step.status == "blocked"
    rem = step.data["remediation"]
    assert "WorkIQ" in rem["system"]
    assert "complete-manually" in rem["complete_manually_command"]
    assert "skip" in rem["skip_command"]

    # 1-click manual escape hatch works directly without --prior-writer-stopped
    assert cli.main([
        "--runs-root", str(tmp_path),
        "complete-manually", "--release", st.release_id,
        "--phase", "build_verify", "--step", "rc_report_notify",
        "--note", "Reviewed pipeline runs directly in ADO",
    ]) == 0
    capsys.readouterr()
    assert C.load_state(str(tmp_path), st.release_id).is_done("build_verify", "rc_report_notify")


def test_remediation_distinguishes_ccoa_overlap_finding_from_playwright_failure():
    from orchestrator.remediation import step_remediation

    overlap = step_remediation(
        "2026-11",
        "preflight",
        "lockdown",
        "1 Production CCOA lockdown(s) overlap the release window (2026-11-13..2026-12-04): "
        "[IDNA] Black Friday / Cyber Monday (2026-11-24..2026-12-01). Shift CCD past the lockdown (set-ccd) if needed.",
    )
    assert "CCOA Change-Freeze" in overlap["system"]
    assert "Playwright" not in overlap["system"]
    assert "Playwright" not in overlap["how_to_fix"]
    assert "Black Friday" in overlap["how_to_fix"]
    assert "set-ccd --release 2026-11" in overlap["how_to_fix"]

    pw_err = step_remediation(
        "2026-11",
        "preflight",
        "lockdown",
        "Required tool/connector 'playwright' failed: browser session disconnected",
        tool="playwright",
    )
    assert "Playwright" in pw_err["system"]

