# Copyright (c) Microsoft Corporation. All rights reserved.
"""Unit tests for the pure Copilot AI Release Health Auditor and allowlisted unblock actions."""
from __future__ import annotations

from orchestrator import health_audit as HA
from orchestrator.state import ReleaseState, StepState


def test_audit_release_emits_no_deterministic_guesses_and_grounds_prompt_in_knowledge():
    st = ReleaseState(release_id="2026-12-07", owner_email="owner@microsoft.com")
    st.set_step("bug_bash", "clone_plans_broker", StepState(
        status="blocked",
        note="Owned case provenance/title changed",
        execution={"effect_mode": "transactional", "id": "exec-1"},
    ))
    st.resources["broker_test_plan"] = {
        "status": "created",
        "plan_id": 3848674,
        "operations": {"plan": {"status": "created"}},
        "source": {"scenario_projection": {"triage": [{"category": "UI Automation"}]}},
    }
    out = HA.audit_release(st)
    # Zero hardcoded deterministic findings or blind buttons!
    assert "findings" not in out
    assert '"effect_mode": "transactional"' in out["ai_prompt"]
    assert '"step_knowledge"' in out["ai_prompt"]
    assert "do NOT Reset & Rerun" in out["ai_prompt"]


def test_sanitize_unblock_action_enforces_strict_allowlist():
    assert HA.sanitize_unblock_action({"type": "shell", "cmd": "rm -rf /"}) is None
    assert HA.sanitize_unblock_action({"type": "open_url", "url": "javascript:alert(1)"}) is None
    assert HA.sanitize_unblock_action({"type": "rerun_step", "phase": "bug_bash"}) is None
    valid = HA.sanitize_unblock_action({"type": "open_url", "url": "https://dev.azure.com/org/proj"})
    assert valid is not None and valid["type"] == "open_url"
    retry = HA.sanitize_unblock_action({
        "type": "retry_step",
        "phase": "bug_bash",
        "step": "clone_plans_broker",
        "reload_worker_first": True,
    })
    assert retry is not None and retry["reload_worker_first"] is True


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


def test_deduplicate_ai_action_suppresses_duplicates_and_upgrades_reload_flag():
    findings = [
        HA._finding(
            "blocked_step:bug_bash.clone_plans_broker",
            "critical",
            "Blocked",
            "Detail",
            phase="bug_bash",
            step="clone_plans_broker",
            unblock_action={
                "type": "retry_step",
                "phase": "bug_bash",
                "step": "clone_plans_broker",
                "label": "Retry clone_plans_broker",
            },
        )
    ]
    # 1) Same (type, phase, step) + reload_worker_first=True -> suppressed as separate button, upgrades finding in-place
    dup = HA.deduplicate_ai_action(
        {
            "type": "retry_step",
            "phase": "bug_bash",
            "step": "clone_plans_broker",
            "reload_worker_first": True,
            "label": "Reload & Retry",
        },
        findings,
    )
    assert dup is None
    assert findings[0]["unblock_action"]["reload_worker_first"] is True

    # 2) Distinct action -> preserved so AI Assessment box renders its own 1-click button
    distinct = HA.deduplicate_ai_action(
        {"type": "restart_worker", "label": "Reload Python Worker"},
        findings,
    )
    assert distinct is not None and distinct["type"] == "restart_worker"


