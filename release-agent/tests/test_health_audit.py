# Copyright (c) Microsoft Corporation. All rights reserved.
"""Unit tests for the Copilot Release Health Auditor and allowlisted unblock actions."""
from __future__ import annotations

from orchestrator import health_audit as HA
from orchestrator.state import ReleaseState, StepState


def test_audit_flags_stuck_running_step_with_rerun_unblock():
    st = ReleaseState(release_id="2026-12-07", owner_email="owner@microsoft.com")
    st.set_step("bug_bash", "clone_plans_broker", StepState(status="running", note="interrupted"))
    out = HA.audit_release(st)
    assert out["healthy"] is False
    assert out["counts"]["critical"] == 1
    finding = out["findings"][0]
    assert finding["id"] == "stuck_running:bug_bash.clone_plans_broker"
    act = finding["unblock_action"]
    assert act["type"] == "rerun_step"
    assert act["phase"] == "bug_bash" and act["step"] == "clone_plans_broker"
    assert act["prior_writer_stopped"] is True


def test_audit_recommends_resume_via_drain_for_valid_transactional_broker_checkpoint():
    st = ReleaseState(release_id="2026-12-07", owner_email="owner@microsoft.com")
    st.set_step("bug_bash", "clone_plans_broker", StepState(
        status="running",
        execution={"effect_mode": "transactional", "id": "exec-1"},
    ))
    st.resources["broker_test_plan"] = {
        "status": "created",
        "plan_id": 3848674,
        "operations": {"plan": {"status": "created"}, "suite:broker": {"status": "created"}},
        "source": {"scenario_projection": {"triage": [{"category": "UI Automation"}]}},
    }
    out = HA.audit_release(st)
    assert out["counts"]["critical"] == 0
    assert out["counts"]["warning"] == 1
    f = out["findings"][0]
    assert f["id"] == "resumable_running:bug_bash.clone_plans_broker"
    assert f["unblock_action"]["type"] == "drain"


def test_audit_flags_stale_broker_plan_other_ui_and_only_deletes_test_plans():
    st = ReleaseState(release_id="2026-12-07", owner_email="owner@microsoft.com")
    st.resources["broker_test_plan"] = {
        "status": "created",
        "plan_id": 3848439,
        "plan_name": "[TEST] Android Monthly Release - Dec 2026",
        "source": {
            "scenario_projection": {
                "triage": [{"category": "Other UI Automation"}, {"category": "Unit Tests"}],
            }
        },
    }
    out = HA.audit_release(st)
    f = next(x for x in out["findings"] if x["id"] == "stale_broker_plan_other_ui")
    assert f["unblock_action"]["delete_ado_plan_id"] == 3848439

    # Production plan name must NOT attach delete_ado_plan_id
    st.resources["broker_test_plan"]["plan_name"] = "Android Monthly Release - Dec 2026"
    out_prod = HA.audit_release(st)
    f_prod = next(x for x in out_prod["findings"] if x["id"] == "stale_broker_plan_other_ui")
    assert "delete_ado_plan_id" not in f_prod["unblock_action"]


def test_audit_flags_auth_apk_mismatch_and_assignment_errors():
    st = ReleaseState(release_id="2026-12-07", owner_email="owner@microsoft.com")
    st.set_step("build_verify", "auth_ecs_ui", StepState(
        status="blocked", note="444678 tested APK 195577319 instead of RC APK 195385195"
    ))
    st.set_step("bug_bash", "ui_test_status", StepState(
        status="done", data={"broker": {"assignment_errors": [{"case_id": 831126, "detail": "403"}]}}
    ))
    out = HA.audit_release(st)
    by_id = {f["id"]: f for f in out["findings"]}
    assert by_id["blocked_step:build_verify.auth_ecs_ui"]["unblock_action"]["type"] == "queue_auth_ui_tests"
    assert by_id["ui_assignment_errors"]["unblock_action"]["type"] == "rerun_step"


def test_sanitize_unblock_action_enforces_strict_allowlist():
    assert HA.sanitize_unblock_action({"type": "shell", "cmd": "rm -rf /"}) is None
    assert HA.sanitize_unblock_action({"type": "open_url", "url": "javascript:alert(1)"}) is None
    assert HA.sanitize_unblock_action({"type": "rerun_step", "phase": "bug_bash"}) is None
    valid = HA.sanitize_unblock_action({"type": "open_url", "url": "https://dev.azure.com/org/proj"})
    assert valid is not None and valid["type"] == "open_url"


def test_merge_ai_findings_deduplicates_and_sanitizes():
    det = [HA._finding("stuck_running:bug_bash.clone_plans_broker", "critical", "Stuck", "Detail",
                       phase="bug_bash", step="clone_plans_broker")]
    ai_payload = {
        "summary": "One extra issue found.",
        "findings": [
            {"id": "stuck_running:bug_bash.clone_plans_broker", "severity": "critical",
             "phase": "bug_bash", "step": "clone_plans_broker", "title": "Dup", "detail": "Dup"},
            {"id": "ai_retry_loop", "severity": "warning", "phase": "build_verify", "step": "mrwp_ecs",
             "title": "Repeated retry loop", "detail": "3 consecutive retries failed",
             "unblock_action": {"type": "shell", "cmd": "bad"}},
            {"id": "ai_idle", "severity": "info", "phase": "bug_bash", "step": "clone_plans_auth",
             "title": "Ready to drain", "detail": "Trigger drain",
             "unblock_action": {"type": "drain", "label": "Run Drain"}},
        ],
    }
    merged, summary = HA.merge_ai_findings(det, ai_payload)
    assert summary == "One extra issue found."
    assert len(merged) == 3
    by_id = {f["id"]: f for f in merged}
    assert by_id["ai_retry_loop"]["source"] == "copilot"
    assert by_id["ai_retry_loop"]["unblock_action"] is None
    assert by_id["ai_idle"]["unblock_action"]["type"] == "drain"


def test_audit_prompt_includes_drains_attempts_metrics_and_collapses_invalidations(tmp_path):
    st = ReleaseState(release_id="2026-12-07", owner_email="owner@microsoft.com")
    st.task_attempts = {
        "build_verify.auth_ecs_ui": {"attempt": 3, "parameters": {"test_build_id": "195635881"}},
    }
    for sid in ("activate_chat", "send_invite", "distribute_tests"):
        st.set_step("bug_bash", sid, StepState(status="pending", note="Invalidated: Owner rerun for clone_plans_broker"))
    st.set_step("build_verify", "rc_report_generate", StepState(
        status="done", data={"rc": 2, "generated_at": "2026-12-10T18:00:00Z", "failure_owners": {"831126": {"name": "Alice"}}}
    ))
    run_dir = tmp_path / "2026-12-07"
    run_dir.mkdir(parents=True)
    (run_dir / "drain-runs.jsonl").write_text(
        '{"started_at":"2026-12-10T18:00:00Z","trigger":"scheduled","status":"parked","duration_ms":5000,'
        '"executed_steps":[{"step":"build_verify.auth_ecs_ui","from_status":"pending","to_status":"blocked","note":"APK mismatch"}],'
        '"waiting":{"items":[{"step":"build_verify.auth_ecs_ui","category":"blocked","reason":"APK mismatch"}]},"risk":{"level":"normal"}}\n',
        encoding="utf-8",
    )
    out = HA.audit_release(st, runs_root=tmp_path)
    prompt = out["ai_prompt"]
    assert '"task_attempts"' in prompt and '"test_build_id": "195635881"' in prompt
    assert '"recent_drains"' in prompt and '"APK mismatch"' in prompt
    assert '"failure_owners_count": 1' in prompt
    assert '"Invalidated: Owner rerun for clone_plans_broker": 3' in prompt
    assert '"bug_bash.activate_chat"' not in prompt

