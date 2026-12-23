"""Human confirmations and final gates bind to the release evidence actually reviewed."""
from copy import deepcopy
import json

import pytest

from orchestrator.state import ReleaseState, StepState
from orchestrator import cli, cli_common as C, environment as mocks, delivery as D
from orchestrator.commands.delivery_cmd import finish
from steps.bug_bash import native_auth_signoff as N, notify_native_auth as Notice
from tests._context import invoke, fresh_orchestrator as Orchestrator
from tests._harness import CONFIG, _active_step


def _config_with_optional_ui_failures(tmp_path=None):
    import atexit
    import os
    import shutil
    import tempfile
    import yaml
    with open(CONFIG, "r", encoding="utf-8") as fh:
        doc = yaml.safe_load(fh)
    for p in doc["phases"]:
        if p["id"] == "bug_bash":
            if not any(s["id"] == "ui_failures" for s in p["steps"]):
                p["steps"].append({
                    "id": "ui_failures",
                    "name": "Review Phase 2 automation failures (Broker + Authenticator)",
                    "kind": "human_action",
                    "depends_on": ["ui_test_status"],
                })
        elif p["id"] == "finalize":
            for s in p["steps"]:
                if s["id"] == "remove_rc_tags_gate":
                    s["depends_on"] = list(dict.fromkeys(
                        [*s.get("depends_on", []), "bug_bash.ui_failures"]
                    ))
    tdir = tempfile.mkdtemp(prefix="release-agent-uifail-")
    atexit.register(lambda d=tdir: shutil.rmtree(d, ignore_errors=True))
    src_cfg = os.path.dirname(CONFIG)
    for name in ("readiness.yaml", "automations.yaml", "notifications.yaml", "environment.yaml"):
        src = os.path.join(src_cfg, name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(tdir, name))
    path = os.path.join(tdir, "phases.yaml")
    with open(path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(doc, fh)
    return path


def _ready(step=N.ID):
    cfg = _config_with_optional_ui_failures() if step == "ui_failures" else CONFIG
    state = ReleaseState(release_id="2000-01", ccd="2000-01-12",
                         owner_email="owner@example.test")
    orch_seed = Orchestrator(cfg, state, step_defaults={})
    for p in orch_seed.workflow.phases:
        if p.id == "bug_bash":
            for s in p.steps:
                if s.id == step:
                    break
                state.set_step("bug_bash", s.id, StepState(status="done"))
            break
        for s in p.steps:
            state.set_step(p.id, s.id, StepState(status="done"))
            if s.is_gate:
                state.gate_decisions.append({"step": s.key, "decision": "approved", "at": "2000-01-12T00:00:00Z", "by": "human", "comment": "ok"})
    from tests._harness import _ready_state
    _ready_state(state)
    state.set_step("bug_bash", "clone_plans_broker", StepState(
        status="done", data={"plan_id": 900, "ui_suite_id": 901}))
    state.set_step("bug_bash", "notify_native_auth", StepState())
    orch = Orchestrator(cfg, state, step_defaults={})
    notice = orch.handler("bug_bash", Notice.ID).build(orch.context(
        "bug_bash", Notice.ID, parameters={"engineer": "engineer@example.test",
                                        "engineer_source": "synthetic verified directory"}))
    item = D.descriptor(state, "human-contract:native", {
        "kind": "step", "phase": "bug_bash", "step": Notice.ID,
        "release_matches": {"ccd": state.ccd, "owner_email": state.owner_email},
        "state_matches": notice.notification["state_matches"],
    }, notice.tool, notice.payload, {
        "kind": "step", "record_as": Notice.ID, **notice.notification["completion"]})
    if step == N.ID:
        D.offer(orch, item)
        claim = D.claim(orch, item["id"], item["hash"], "synthetic-notice-worker")
        D.result(orch, item["id"], claim["execution_id"], "sent",
                 "Synthetic direct provider acknowledgement", {"id": "synthetic-message"})
        assert finish(orch, item["id"])
    else:
        state.set_step("bug_bash", Notice.ID, StepState(status="done"))
    return state, orch


@pytest.mark.parametrize("damage", ["notice", "engineer", "plan"])
def test_done_rechecks_actual_signoff_prompt_before_recording_human_success(damage):
    state, orch = _ready()
    if damage == "notice":
        state.set_step("bug_bash", "notify_native_auth", StepState(status="done"))
    elif damage == "engineer":
        state.set_step("bug_bash", "notify_native_auth", StepState(
            status="done", data={"engineer": ["invalid"]}))
    else:
        state.set_step("bug_bash", "clone_plans_broker", StepState(status="done"))
    decisions = deepcopy(state.gate_decisions)
    action = orch.complete_step("bug_bash", N.ID, "Owner confirmed")
    assert not state.is_done("bug_bash", N.ID)
    assert state.gate_decisions == decisions
    assert "sign-off needs" in action.message


def test_changed_signoff_source_requires_fresh_confirmation():
    state, orch = _ready()
    prompt = invoke(N.build, state)
    assert prompt.kind == "needs_human"
    state.set_step("bug_bash", "notify_native_auth", StepState(
        status="done", data={"engineer": "replacement@example.test"}))
    decisions = deepcopy(state.gate_decisions)
    message = orch.complete_step("bug_bash", N.ID, "Old sign-off").message
    assert "changed" in message or "sign-off needs" in message
    assert not state.is_done("bug_bash", N.ID)
    assert state.gate_decisions == decisions


def test_pending_signoff_cannot_silently_replace_its_acknowledged_delivery():
    state, orch = _ready()
    assert invoke(N.build, state).kind == "needs_human"
    reviewed = deepcopy(state.get_step("bug_bash", N.ID).data)
    notice = state.get_step("bug_bash", Notice.ID)
    receipt = state.notification_deliveries[notice.data["notification_id"]]
    receipt["attempts"][-1]["id"] = "replacement-notice-execution"
    notice.data["notification_execution_id"] = "replacement-notice-execution"
    state.set_step("bug_bash", Notice.ID, notice)
    assert Notice.notified_engineer(orch.context("bug_bash", Notice.ID)) == "engineer@example.test"

    action = orch.complete_step("bug_bash", N.ID, "Confirmation for the original notice")

    assert action.kind == "recorded" and "changed" in action.message
    assert not state.is_done("bug_bash", N.ID)
    recorded = state.get_step("bug_bash", N.ID).data
    assert recorded["owner_claim"]["verification"] == "unverified"
    assert {key: value for key, value in recorded.items() if key != "owner_claim"} == reviewed

    assert orch.reopen("bug_bash", N.ID, "Review the replacement notice explicitly").kind == "ran"
    assert orch.complete_step("bug_bash", N.ID, "Confirmed the current notice").kind == "ran"
    assert state.get_step("bug_bash", N.ID).data["attestation_binding"] != reviewed["attestation_binding"]


def test_pending_signoff_ignores_cosmetic_delivery_updates():
    state, orch = _ready()
    assert invoke(N.build, state).kind == "needs_human"
    reviewed = deepcopy(state.get_step("bug_bash", N.ID).data)
    notice = state.get_step("bug_bash", Notice.ID)
    notice.note = "Delivery details refreshed for display"
    state.set_step("bug_bash", Notice.ID, notice)
    receipt = state.notification_deliveries[notice.data["notification_id"]]
    receipt["attempts"][-1]["acknowledged_at"] = "2026-10-17T05:00:00Z"
    assert invoke(N.build, state).kind == "needs_human"
    assert state.get_step("bug_bash", N.ID).data == reviewed


def test_human_confirmation_is_retained_with_its_source_binding_and_changes_block_gate(tmp_path):
    state, orch = _ready()
    assert orch.complete_step("bug_bash", N.ID, "Owner received release-specific sign-off").kind == "ran"
    data = state.get_step("bug_bash", N.ID).data
    assert data["attestation_binding"] and data["gate_preconditions"]
    path = tmp_path / "release-state.json"
    state.save(path)
    state = ReleaseState.load(path)
    orch = Orchestrator(CONFIG, state, step_defaults={})
    assert orch.status_report()["current_step"] == "remove_rc_tags_gate"
    state.set_step("bug_bash", "notify_native_auth", StepState(
        status="done", data={"engineer": "replacement@example.test"}))
    decisions = deepcopy(state.gate_decisions)
    with pytest.raises(ValueError, match="precondition"):
        orch.preview_gate_approval("finalize", "remove_rc_tags_gate", comment="Sign-off was for a different engineer")
    action = orch.approve_gate("Sign-off was for a different engineer")
    assert action.kind != "ran" and "precondition" in action.message
    assert state.gate_decisions == decisions
    assert not state.is_done("finalize", "remove_rc_tags_gate")


def test_final_gate_can_approve_current_sources_but_never_without_owner_action():
    from tools import pipelines as P

    state, orch = _ready()
    assert orch.complete_step("bug_bash", N.ID, "Owner received sign-off").kind == "ran"
    before = deepcopy(state.gate_decisions)
    info = {"approval_id": "A1", "build_id": 123, "stage": "Remove RC Tags", "build_url": "u"}
    orig_find = P.find_orchestrator_pending_approval
    orig_stage = P.orchestrator_stage_state
    orig_submit = P.submit_pipeline_approval
    orig_get = P.get_pipeline_approval
    P.find_orchestrator_pending_approval = lambda *_a, **_k: (True, info, "ok")
    P.orchestrator_stage_state = lambda *_a, **_k: (True, {"state": "pending", "result": None}, "ok")
    P.submit_pipeline_approval = lambda *_a, **_k: (True, "approval A1 -> approved")
    P.get_pipeline_approval = lambda *_a, **_k: (
        True,
        {"id": "A1", "status": "approved", "pipeline": {"owner": {"id": 123}}},
        "approved",
    )
    try:
        orch2 = Orchestrator(CONFIG, state, step_defaults={})
        assert orch2.step_once().kind == "gate"
        assert state.gate_decisions == before
        preview = orch2.preview_gate_approval(
            "finalize", "remove_rc_tags_gate", comment="Owner reviewed this release and approved completion"
        )
        res = orch2.execute_gate_approval(
            "finalize", "remove_rc_tags_gate",
            review_hash=preview["review_hash"],
            approved_by=state.owner_email,
            comment="Owner reviewed this release and approved completion",
        )
        assert res["status"] == "approved"
    finally:
        P.find_orchestrator_pending_approval = orig_find
        P.orchestrator_stage_state = orig_stage
        P.submit_pipeline_approval = orig_submit
        P.get_pipeline_approval = orig_get
    assert state.is_done("finalize", "remove_rc_tags_gate")


def test_ui_failure_human_done_cannot_ignore_stale_or_malformed_producer_conditions():
    state, orch = _ready("ui_failures")
    record = state.get_step("bug_bash", "ui_failures")
    record.data["gate_preconditions"] = [
        {"path": ["steps", "bug_bash.clone_plans_broker", "data", "plan_id"], "value": 901}]
    state.set_step("bug_bash", "ui_failures", record)
    action = orch.complete_step("bug_bash", "ui_failures", "Owner reviewed old plan")
    assert action.kind != "ran" and "Completion precondition" in action.message
    assert not state.is_done("bug_bash", "ui_failures")


def test_missing_native_signoff_evidence_is_a_normal_blocked_prompt(tmp_path, monkeypatch, capsys):
    state, _ = _ready()
    state.set_step("bug_bash", "notify_native_auth", StepState(status="done"))
    C.save_state(state, str(tmp_path), state.release_id)
    before = (tmp_path / state.release_id / "release-state.json").read_bytes()
    monkeypatch.setattr(mocks, "load_step_defaults", lambda *_a, **_kw: {})
    assert cli.main(["--runs-root", str(tmp_path), "step-action", "--release", state.release_id,
                     "--phase", "bug_bash", "--step", N.ID]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["kind"] == "blocked" and "sign-off needs" in result["reason"]
    assert (tmp_path / state.release_id / "release-state.json").read_bytes() == before


def test_done_cli_retains_unverified_claim_without_logging_success(tmp_path, monkeypatch, capsys):
    state, _ = _ready()
    state.set_step("bug_bash", Notice.ID, StepState(status="done"))
    C.save_state(state, str(tmp_path), state.release_id)
    path = tmp_path / state.release_id / "release-state.json"
    before = path.read_bytes()
    monkeypatch.setattr(mocks, "load_step_defaults", lambda *_a, **_kw: {})
    assert cli.main(["--runs-root", str(tmp_path), "done", "--release", state.release_id,
                     "--phase", "bug_bash", "--step", N.ID, "--note", "Owner confirmed"]) == 0
    assert "sign-off needs" in capsys.readouterr().out
    assert path.read_bytes() != before
    saved = ReleaseState.load(str(path)).get_step("bug_bash", N.ID)
    assert saved.status == "pending"
    assert saved.data["owner_claim"]["note"] == "Owner confirmed"
    assert saved.data["owner_claim"]["verification"] == "unverified"
    events = path.parent / "events.jsonl"
    assert not events.exists() or "reminder_done" not in events.read_text(encoding="utf-8")


def test_native_signoff_can_be_recorded_before_ui_review_without_advancing():
    state, orch = _ready()
    state.set_step("bug_bash", "ui_failures", StepState())
    decisions = deepcopy(state.gate_decisions)
    before = deepcopy(state.get_step("bug_bash", "ui_failures"))

    action = orch.complete_step("bug_bash", N.ID, "Owner received the release-specific sign-off")

    assert action.kind == "ran"
    assert state.get_step("bug_bash", N.ID).status == "done"
    assert state.get_step("bug_bash", N.ID).data["confirmation_preconditions"]
    assert state.get_step("bug_bash", "ui_failures") == before
    assert state.gate_decisions == decisions
    assert not state.is_done("finalize", "remove_rc_tags_gate")


def test_producer_refresh_cannot_rewrite_what_a_human_already_confirmed():
    state, orch = _ready("ui_failures")
    record = state.get_step("bug_bash", "ui_failures")
    path = ["steps", "bug_bash.clone_plans_broker", "data", "plan_id"]
    record.data["gate_preconditions"] = [{"path": path, "value": 900}]
    state.set_step("bug_bash", "ui_failures", record)
    assert orch.complete_step("bug_bash", "ui_failures", "Reviewed plan900").kind == "ran"
    reviewed = state.get_step("bug_bash", "ui_failures")
    assert reviewed.data["confirmation_preconditions"] == [{"path": path, "value": 900}]
    state.steps["bug_bash.clone_plans_broker"]["data"]["plan_id"] = 902
    reviewed.data["gate_preconditions"] = [{"path": path, "value": 902}]
    state.set_step("bug_bash", "ui_failures", reviewed)
    # A later human completion also checks the frozen confirmation on prior work.
    state.set_step("bug_bash", "native_auth_signoff", StepState(status="done"))
    assert orch.approve_gate("Old review cannot cover new plan").kind != "ran"
    assert not state.is_done("finalize", "remove_rc_tags_gate")


def test_legacy_human_done_without_a_source_confirmation_cannot_cover_new_generated_facts():
    state, orch = _ready("ui_failures")
    state.set_step("bug_bash", "ui_failures", StepState(status="done", data={
        "gate_preconditions": [
            {"path": ["steps", "bug_bash.clone_plans_broker", "data", "plan_id"], "value": 900}],
    }))
    state.set_step("bug_bash", N.ID, StepState(status="done"))
    action = orch.approve_gate("Legacy status is not a review of new evidence")
    assert action.kind != "ran" and "confirmation source missing" in action.message
    assert not state.is_done("finalize", "remove_rc_tags_gate")


def test_future_human_gate_and_scout_steps_are_pending_not_automatic_or_ready_for_approval():
    state = ReleaseState(release_id="2000-01", ccd="2000-01-12")
    _active_step(state, "bug_bash", "clone_plans_broker")
    report = Orchestrator(CONFIG, state, step_defaults={}).status_report()
    steps = {step["id"]: step for step in report["current_steps"]}
    phase_steps = {step["id"]: step for step in report["active_phase"]["steps"]}
    for step in ("send_invite", "activate_chat", "notify_native_auth", "native_auth_signoff"):
        assert steps[step]["state"] == phase_steps[step]["status"] == "pending"
        assert not phase_steps[step]["needs_owner"]
    assert not report["pending_human"]


@pytest.mark.parametrize("damage", ["status", "completion", "missing"])
def test_final_gate_rechecks_acknowledged_native_notice_after_human_signoff(damage):
    state, orch = _ready()
    assert orch.complete_step("bug_bash", N.ID, "Owner received sign-off").kind == "ran"
    notice = state.get_step("bug_bash", Notice.ID)
    record = state.notification_deliveries[notice.data["notification_id"]]
    if damage == "status":
        record["status"] = "uncertain"
        # Keep the corrupted ledger structurally valid for this source-binding probe.
        record["attempts"][-1]["status"] = "uncertain"
    elif damage == "completion":
        record["completion"]["status"] = "suppressed"
    else:
        del state.notification_deliveries[notice.data["notification_id"]]
    with pytest.raises(ValueError):
        orch.preview_gate_approval("finalize", "remove_rc_tags_gate", comment="Old confirmation cannot cover a broken delivery")
    assert orch.approve_gate("Old confirmation cannot cover a broken delivery").kind != "ran"
    assert not state.is_done("finalize", "remove_rc_tags_gate")


def test_real_ui_reminder_conditions_preserve_raw_id_types_and_survive_identical_rerun():
    from tests._mrwp_evidence import current_rc
    from tests._ui_results import publish

    state, orch = _ready("ui_failures")
    state.pipeline_runs = {"rcs": [current_rc()]}
    state.steps["bug_bash.clone_plans_broker"]["data"]["plan_id"] = "900"
    state.set_step("bug_bash", "clone_plans_auth", StepState(
        status="done", data={"suite_id": "902"}))
    publish(state)
    assert orch.complete_step("bug_bash", "ui_failures", "Reviewed current frozen UI evidence").kind == "ran"
    before = deepcopy(state.get_step("bug_bash", "ui_failures").data["confirmation_preconditions"])
    publish(state)
    assert state.get_step("bug_bash", "ui_failures").data["confirmation_preconditions"] == before
    gate = orch.workflow.step("finalize", "remove_rc_tags_gate")
    assert not orch._transition_kernel()._gate_precondition_problem(gate)


def test_changed_failure_facts_cannot_reuse_completed_review_with_the_same_run_ids():
    from tests._mrwp_evidence import current_rc, PROD
    from tests._ui_results import publish

    state, orch = _ready("ui_failures")
    state.pipeline_runs = {"rcs": [current_rc()]}
    state.set_step("bug_bash", "clone_plans_auth", StepState(
        status="done", data={"suite_id": 902}))
    publish(state)
    assert orch.complete_step("bug_bash", "ui_failures", "Reviewed original failures").kind == "ran"
    reviewed = deepcopy(state.get_step("bug_bash", "ui_failures"))
    state.pipeline_runs["rcs"][-1] = current_rc(
        ecs={PROD: [("test_100_Default", "Failed")]})

    publish(state)

    refreshed = state.get_step("bug_bash", "ui_failures")
    assert refreshed.status == reviewed.status == "done"
    assert refreshed.completed_at == reviewed.completed_at
    assert "Reviewed original failures" in refreshed.note
    assert refreshed.data["confirmation_preconditions"] == reviewed.data["confirmation_preconditions"]
    assert refreshed.data["gate_preconditions"] != reviewed.data["confirmation_preconditions"]
    gate = orch.workflow.step("finalize", "remove_rc_tags_gate")
    assert "source changed" in orch._transition_kernel()._gate_precondition_problem(gate)

    assert orch.reopen("bug_bash", "ui_failures", "Review the changed failures").kind == "ran"
    assert orch.complete_step("bug_bash", "ui_failures", "Reviewed refreshed failures").kind == "ran"
    confirmed = state.get_step("bug_bash", "ui_failures")
    assert confirmed.data["confirmation_preconditions"] == refreshed.data["gate_preconditions"]
    assert confirmed.note == "Reviewed refreshed failures"
    assert not orch._transition_kernel()._gate_precondition_problem(gate)
