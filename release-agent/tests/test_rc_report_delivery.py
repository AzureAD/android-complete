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
    overlap_action_ids = [a["id"] for a in overlap["actions"]]
    assert "retry_step" not in overlap_action_ids
    assert "set_ccd" in overlap_action_ids
    assert "complete_manually" in overlap_action_ids

    pw_err = step_remediation(
        "2026-11",
        "preflight",
        "lockdown",
        "Required tool/connector 'playwright' failed: browser session disconnected",
        tool="playwright",
    )
    assert "Playwright" in pw_err["system"]


def test_mrwp_four_categories_separate_percentages_and_threshold_colors():
    """Unit passes cannot mask UI failures; each of the 4 categories has its own percentage
    and colors align with the 90% gate threshold (green=100%, amber=90-99.9%, red=<90%)."""
    from steps.build_verify import _rc_report_rendering as H, rc_report as R
    from tests._auth_evidence import auth_snapshot
    from tests._mrwp_evidence import snapshot
    from tools import pipelines as P

    # 100 passing unit tests + 10 failing UI tests -> UI must be 0.0% (red/blocking), NOT ~90.9%
    ecs = snapshot(301, {
        "Broker4j's Unit Tests": [(f"u_{i}", "Passed") for i in range(100)],
        "Broker's Instrumented Tests": [(f"ins_{i}", "Passed") for i in range(10)],
        "Native Auth's E2E Tests": [(f"na_{i}", "Passed") for i in range(5)],
        "PROD MSAL / RC Broker Ui Automation": [(f"test_{100+i}_UI", "Failed") for i in range(10)],
    })
    # Local has 92% UI (23/25), 99% unit (99/100), 100% instrumented, 100% native_auth_e2e -> amber (not red)
    local = snapshot(302, {
        "Common's Unit Tests": [("u_fail", "Failed")] + [(f"u_{i}", "Passed") for i in range(99)],
        "Common's Instrumented Tests": [(f"ins_{i}", "Passed") for i in range(10)],
        "Native Auth's E2E Tests": [(f"na_{i}", "Passed") for i in range(5)],
        "PROD MSAL / RC Broker Ui Automation": (
            [(f"test_{200+i}_UI", "Failed") for i in range(2)]
            + [(f"test_{300+i}_UI", "Passed") for i in range(23)]
        ),
    })

    model = R.prepare_report_evidence(
        P.assemble_rc_model(
            "2026-12",
            {"fired": True, "run_id": "1", "when": "2026-12-07"},
            {"found": True, "healthy": True, "run_id": "2"},
            {"ECS": ecs, "Local": local},
            rc=2,
            auth=auth_snapshot(rc=2),
        )
    )
    gate = R.rc_ui_gate(model)
    assert gate["legs"]["ECS"]["pass_pct"] == 0.0
    assert gate["legs"]["ECS"]["blocking"] is True
    assert gate["legs"]["Local"]["pass_pct"] == 92.0
    assert gate["legs"]["Local"]["blocking"] is False

    ecs_sum = H.mrwp_leg_summary(model, "ECS")
    local_sum = H.mrwp_leg_summary(model, "Local")
    assert set(ecs_sum["categories"]) == {"ui", "native_auth_e2e", "instrumented", "unit"}
    assert ecs_sum["categories"]["unit"]["pass_pct"] == 100.0
    assert ecs_sum["categories"]["ui"]["pass_pct"] == 0.0
    assert local_sum["categories"]["unit"]["pass_pct"] == 99.0
    assert local_sum["categories"]["ui"]["pass_pct"] == 92.0

    html = H.rc_email_html(model, {}, gate, R.auth_report_gate(model), R.rc_next_action(model))
    # All 4 categories appear in HTML
    for label in ("UI Automation", "Native Auth E2E", "Instrumented Tests", "Unit Tests"):
        assert label in html
    # Local 92.0% and 99.0% must be amber (#b54708), NOT red (#b42318)
    assert "color:#b54708;white-space:nowrap;'>99.00% pass" in html
    assert "color:#b54708;white-space:nowrap;'>92.00% pass" in html
    # ECS 0.0% UI must be red (#b42318)
    assert "color:#b42318;white-space:nowrap;'>0.00% pass" in html


def test_legacy_v1_snapshot_normalizes_to_four_categories_and_board_chip():
    """Frozen suite_name_stress_v1 snapshots (with space-separated Unit/Instrumented/Native Auth names
    bucketed under 'ui') normalize cleanly onto suite_name_4cat_v2 without mutating raw evidence."""
    from copy import deepcopy
    from orchestrator.board_view import _pass_rate_chip
    from tools import pipelines as P
    from tools.pipelines.test_evidence import report_snapshot
    from tests._mrwp_evidence import snapshot

    # Build a v2 snapshot, then downgrade it to mimic a frozen v1 capture where spaced names landed in 'ui'
    v2 = snapshot(401, {
        "Broker4j's Unit Tests": [("u_fail", "Failed")] + [(f"u_{i}", "Passed") for i in range(99)],
        "Native Auth's E2E Tests": [("na_1", "Passed")],
        "Broker's Instrumented Tests": [("ins_1", "Passed")],
        "PROD MSAL / RC Broker Ui Automation": [("test_100_UI", "Failed")] + [(f"test_{101+i}_UI", "Passed") for i in range(11)],
    })
    legacy = deepcopy(v2)
    t = legacy["tests"]
    t["category_basis"] = "suite_name_stress_v1"
    for s in t["suites"]:
        s["category"] = "ui"
    t["categories"] = {
        "unit": {"total": 0, "passed": 0, "failed": 0, "na": 0, "recovered": []},
        "instrumented": {"total": 0, "passed": 0, "failed": 0, "na": 0, "recovered": []},
        "ui": {"total": t["total"], "passed": t["passed"], "failed": t["failed"], "na": t["na"], "recovered": []},
        "stress": {"total": 0, "passed": 0, "failed": 0, "na": 0, "recovered": []},
    }
    t["failed_suites"] = sorted((s for s in t["suites"] if s["failed"]), key=lambda s: (-s["failed"], s["name"]))
    legacy["failed_suites"] = t["failed_suites"]
    before = deepcopy(legacy)

    normalized = report_snapshot(legacy)
    assert legacy == before  # raw frozen evidence untouched
    assert normalized["tests"]["category_basis"] == P.TEST_CATEGORY_BASIS
    cats = normalized["tests"]["categories"]
    assert cats["unit"]["total"] == 100 and cats["unit"]["failed"] == 1
    assert cats["native_auth_e2e"]["total"] == 1 and cats["native_auth_e2e"]["passed"] == 1
    assert cats["instrumented"]["total"] == 1 and cats["instrumented"]["passed"] == 1
    assert cats["ui"]["total"] == 12 and cats["ui"]["passed"] == 11 and cats["ui"]["failed"] == 1

    # Top card chip uses UI pass rate (11/12 = 91.7% >= 90%) -> amber ('warn'), NOT red ('danger')
    chip = _pass_rate_chip(legacy, "ECS")
    assert chip["tone"] == "warn"
    assert "UI 91.7%" in chip["label"]


def test_collect_rc_reports_discovers_disk_reports_without_name_error(tmp_path, monkeypatch):
    """_collect_rc_reports discovers persisted RC HTML files on disk cleanly."""
    from orchestrator.board_view import _collect_rc_reports
    from orchestrator.state import ReleaseState

    monkeypatch.setenv("RELEASE_AGENT_REPORTS_DIR", str(tmp_path))
    report_file = tmp_path / "2026-12-07-rc2-verification-report.html"
    report_file.write_text("<html><body>RC2</body></html>", encoding="utf-8")

    st = ReleaseState(release_id="2026-12-07", ccd="2026-12-07")
    reports = _collect_rc_reports(st)
    assert len(reports) == 1
    assert reports[0]["rc"] == 2
    assert reports[0]["generated_at"]
    assert "/api/releases/report?path=" in reports[0]["url"]


def test_rc_report_renders_ado_ui_test_owners_and_improved_next_box(monkeypatch):
    """Failing UI tests display ADO Test Case owners and the Next box renders clickable links."""
    from steps.build_verify import _rc_report_rendering as H, rc_report as R
    from tests._auth_evidence import auth_snapshot
    from tests._mrwp_evidence import snapshot
    from tools import pipelines as P

    def fake_ado_get(url, timeout=30):
        return (
            True,
            {
                "value": [
                    {
                        "id": 1400731,
                        "fields": {
                            "System.AssignedTo": {
                                "displayName": "Shahzaib Jameel",
                                "uniqueName": "shjameel@microsoft.com",
                            }
                        },
                    },
                    {
                        "id": 2916347,
                        "fields": {
                            "System.AssignedTo": {
                                "displayName": "Melissa Ahn",
                                "uniqueName": "melissaahn@microsoft.com",
                            }
                        },
                    },
                ]
            },
            "",
        )

    monkeypatch.setattr(P, "_ado_rest_get", fake_ado_get)
    ecs = snapshot(501, {"PROD MSAL / RC Broker Ui Automation": [("test_1400731_CrossCloud", "Failed")]})
    local = snapshot(502, {"PROD MSAL / RC Broker Ui Automation": [("test_1400731_CrossCloud", "Passed")]})
    auth = auth_snapshot(
        rc=2,
        rows={
            P.AUTH_UI_SUITES[0]: [("test_2916347_passkey", "Failed")],
            P.AUTH_UI_SUITES[1]: [("test_999_monthly", "Passed")],
        },
    )
    model = R.prepare_report_evidence(
        P.assemble_rc_model(
            "2026-12",
            {"fired": True, "run_id": "1", "when": "2026-12-07"},
            {"found": True, "healthy": True, "run_id": "2"},
            {"ECS": ecs, "Local": local},
            rc=2,
            auth=auth,
        )
    )
    R.enrich_failure_owners(model, force=True)
    gate, auth_g = R.rc_ui_gate(model), R.auth_report_gate(model)
    html = H.rc_email_html(model, {}, gate, auth_g, R.rc_next_action(model))
    assert "Shahzaib Jameel" in html
    assert "shjameel@microsoft.com" not in html
    assert "Case #1400731" in html
    assert "Melissa Ahn" in html
    assert "melissaahn@microsoft.com" not in html
    assert "Case #2916347" in html
    # Improved Next box has status styling and clean link labels (no raw CLI commands)
    assert "Broker Cherry-Pick Guide</a>" in html
    assert "Android Authenticator Cherry-Pick Guide</a>" in html
    assert "border-left:4px solid #d92d20" in html


def test_format_rc_triage_html_three_sections_and_no_silent_deterministic_fallback():
    """RC failure triage renders 3 structured sections (Local, ECS, Authenticator) with pipeline
    links & TSGs, and never silently substitutes a deterministic brief."""
    from orchestrator import diagnosis as DIAG

    ai_diag = {
        "source": "ai",
        "confidence": "high",
        "headline": "Shared lab account token error in Broker; Auth UI passkey timeout",
        "root_cause": "Cross-provider Broker failures share the same lab tenant response; Auth failure is isolated.",
        "sections": {
            "local": {
                "status": "warn",
                "summary": "6/76 UI failures (92.1% pass)",
                "likely_cause": "Lab tenant returning unexpected content-type on guest sign-in.",
                "evidence": ["6 tests failed with MsalClientException"],
                "recommended_actions": ["Retry failed UI stage in MRWP Local."],
            },
            "ecs": {
                "status": "warn",
                "summary": "10/125 UI failures (92.0% pass)",
                "likely_cause": "Same lab tenant error as Local plus 2 WPJ enroll prompts.",
                "evidence": ["8 tests overlap with Local"],
                "recommended_actions": ["Retry failed UI stages in MRWP ECS."],
            },
            "authenticator": {
                "status": "attention",
                "summary": "4/24 E2E failures (83.3% pass); Monthly UI missing",
                "likely_cause": "Firebase device timeout on passkey wizard and missing Monthly UI job.",
                "evidence": ["test_2916347_passkey timed out"],
                "recommended_actions": ["Rerun Firebase UI pipeline 444678."],
            },
        },
    }
    html = DIAG.format_rc_triage_html(
        ai_diag,
        pipeline_links=[{"name": "MRWP ECS run", "url": "https://example.test/ecs"}],
        doc_links=list(DIAG.RC_TRIAGE_DOC_LINKS),
    )
    assert "RC Test Failure Triage" in html
    assert "Copilot AI" in html
    assert "1. MRWP Local" in html
    assert "2. MRWP ECS" in html
    assert "3. Authenticator ECS" in html
    assert "Broker Cherry-Pick Guide" in html
    assert "Android Authenticator Cherry-Pick Guide" in html
    assert "Pipeline Status:" in html

    # When AI hasn't run yet, explicitly shows awaiting AI analysis (never fakes deterministic triage)
    pending_html = DIAG.format_rc_triage_html(None, pipeline_links=[], doc_links=list(DIAG.RC_TRIAGE_DOC_LINKS))
    assert "awaiting AI analysis" in pending_html
    assert "1. MRWP Local" in pending_html
    assert "2. MRWP ECS" in pending_html
    assert "3. Authenticator ECS" in pending_html


def test_ssot_eviction_and_readonly_rerun_prevent_state_drift():
    """Verify SSOT invariants:
    1. rc_report_gate.evict_evidence clears stale ai_diagnosis on upstream invalidation.
    2. telemetry_verify.evict_evidence clears stale APK telemetry on upstream invalidation.
    3. resolve_release_versions returns canonical APK build_number over Broker SDK tag.
    4. Read-only discovery steps do not silently inherit stale task_attempts parameters on rerun.
    """
    from orchestrator.engine import Orchestrator
    from orchestrator.pipeline_schema import resolve_release_versions
    from orchestrator.state import ReleaseState, StepState
    from steps.build_verify import rc_report_gate, telemetry_verify
    import os

    st = ReleaseState(
        release_id="2026-12-07",
        ccd="2026-12-07",
        owner_email="owner@microsoft.com",
        versions={"broker": "0.045.3325", "msal": "0.045.3325", "common": "0.045.3325", "authenticator": "release/2026/12/08"},
        pipeline_runs={
            "rcs": [
                {
                    "rc": 2,
                    "auth": {
                        "build": {
                            "run_id": "195385195",
                            "version": "0.045.3325-rc2-ecs",
                            "build_number": "6.2612.8206-rc195385195",
                        }
                    },
                }
            ]
        },
    )
    vers = resolve_release_versions(st.versions, st.pipeline_runs)
    assert vers["authenticator_version"] == "6.2612.8206-rc195385195"
    assert vers["authenticator_branch"] == "release/2026/12/08"

    st.set_step("build_verify", "rc_report_gate", StepState(status="done", data={"ai_diagnosis": {"headline": "Old OOM"}}))
    st.set_step("build_verify", "telemetry_verify", StepState(status="done", data={"version": "6.2612.8206", "rows": 391}))
    cfg = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "phases.yaml")
    orch = Orchestrator(cfg, st)
    assert orch.reopen("build_verify", "telemetry_verify", "Re-verify telemetry").changed
    assert "ai_diagnosis" not in st.get_step("build_verify", "rc_report_gate").data
    assert "version" not in st.get_step("build_verify", "telemetry_verify").data
    assert "rows" not in st.get_step("build_verify", "telemetry_verify").data

    # Read-only discovery step rerun without parameters clears stale prior pinned test_build_id
    st.set_step("build_verify", "auth_ecs_ui", StepState(status="blocked", note="wrong build"))
    r1 = orch.rerun_task(
        "build_verify", "auth_ecs_ui",
        reason="Pin wrong id", confirmed_by="owner@microsoft.com",
        parameters={"test_build_id": "195635881"},
    )
    assert r1.changed
    assert st.task_attempts["build_verify.auth_ecs_ui"]["parameters"]["build"]["test_build_id"] == "195635881"
    r2 = orch.rerun_task(
        "build_verify", "auth_ecs_ui",
        reason="Retry with auto-discovery", confirmed_by="owner@microsoft.com",
    )
    assert r2.changed
    assert st.task_attempts["build_verify.auth_ecs_ui"]["parameters"]["build"]["test_build_id"] is None




