"""Offline checked ADO plans, exact receipts and single-attempt command execution."""
from argparse import Namespace
from copy import deepcopy
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import json
import os

import pytest

from orchestrator import cli_common as C, write_review as W
from orchestrator import write_review as revision
from orchestrator.cli import build_parser
from orchestrator.commands import distribute, localization, payload_wiki_cmd as wiki, signoff_cmd as signoff
from orchestrator.engine import Orchestrator
from orchestrator.state import ReleaseState
from steps.ccd import localization as L
from steps.rollout_start import beta_play_store
from tools import distribution as D, localization as provider
from tests._harness import _active_step


def make_orch(phase, step, *, now=None):
    state = _active_step(
        ReleaseState(release_id="checked-ado", owner_email="owner@example.com", ccd="2026-09-09"),
        phase, step)
    orch = Orchestrator(C.DEFAULT_CONFIG, state, step_defaults={}, now=now)
    return orch


def arguments(command, *flags):
    return build_parser().parse_args([command, "--release", "checked-ado", *flags])


@pytest.fixture
def beta_clock(monkeypatch):
    now = datetime(2026, 9, 21, 17, 0, tzinfo=timezone.utc).astimezone(
        signoff.schedule.get_tz("America/Los_Angeles"))
    monkeypatch.setattr(signoff.schedule, "now_local", lambda tz=None: now)
    return now


@pytest.fixture
def memory(monkeypatch):
    snapshots = []

    def attach(orch):
        monkeypatch.setattr(C, "load_orch", lambda *_: (orch.state, orch))
        monkeypatch.setattr(C, "save_state", lambda state, *_: snapshots.append(deepcopy(asdict(state))))
        monkeypatch.setattr(C, "emit", lambda *a, **k: None)
        orch.state._checkpoint = lambda: snapshots.append(deepcopy(asdict(orch.state)))
        token = C._LOCKED_STATE.set((os.path.abspath(C.state_path(C.DEFAULT_RUNS_ROOT, "checked-ado")), object()))
        return token

    yield attach, snapshots
    C._LOCKED_STATE.set(None)


@pytest.fixture
def distribution_inputs(monkeypatch):
    inputs = {
        "roster": [{"name": "Alice", "upn": "alice@example.com"},
                   {"name": "Bob", "upn": "bob@example.com"},
                   {"name": "Charlie", "upn": "charlie@example.com"}],
        "oce": "oce@example.com", "auth_automated": [],
        "broker_cases": [{"id": "1"}, {"id": "2"}, {"id": "3"}], "auth_cases": [],
        "point_sets": [{"prefix": "B", "plan_id": 91, "suite_id": 92,
                        "points": [{"id": i, "case_id": str(i), "config_id": "293",
                                    "tester_id": "alice-id", "tester_upn": "alice@example.com"}
                                   for i in range(1, 4)]}],
    }
    monkeypatch.setattr(distribute.env_mod, "load_step_defaults", lambda *_a, **_kw: {"bug_bash.distribute_tests": inputs})
    monkeypatch.setattr(D, "resolve_tester_identity", lambda upn, **kw: upn)
    return inputs


def test_distribution_preview_is_read_only_and_normalizes_inputs(distribution_inputs, monkeypatch, capsys):
    orch = make_orch("bug_bash", "distribute_tests")
    before = deepcopy(asdict(orch.state))
    monkeypatch.setattr(C, "load_orch", lambda *_: (orch.state, orch))
    monkeypatch.setattr(C, "save_state", lambda *_: pytest.fail("preview saved state"))
    args = arguments("distribute-tests", "--oof", " Charlie ", "--oce", " OCE@EXAMPLE.COM ")
    assert distribute.cmd_distribute_tests(args) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["permission_to_execute"] is False
    assert shown["plan"]["parameters"] == {
        "oof": ["charlie@example.com"], "oce": "oce@example.com", "roster_file": None}
    assert asdict(orch.state) == before
    again = arguments("distribute-tests", "--oof", "CHARLIE@example.com", "--oof", "Charlie",
                      "--oce", "oce@example.com")
    plan = distribute.plan_distribution(again, orch)
    assert W.review_hash(orch, "bug_bash", "distribute_tests", plan) == shown["review_hash"]
    assert all(op.kind == "align_point_testers" for op in plan.operations)
    assert plan.operations[0].as_dict()["preconditions"] == {
        "testers": {str(i): "alice-id" for i in range(1, 4)},
        "points": {str(i): {"case_id": str(i), "config_id": "293"} for i in range(1, 4)}}
    assert plan.operations[0].target["org"] == D.ORG
    assert plan.operations[-1].target["suite_id"] == 92


@pytest.mark.parametrize("change", ["configuration", "tester", "suite", "roster", "org"])
def test_distribution_hash_binds_live_review(distribution_inputs, monkeypatch, change):
    orch = make_orch("bug_bash", "distribute_tests")
    args = arguments("distribute-tests", "--no-oof")
    before = W.review_hash(orch, "bug_bash", "distribute_tests", distribute.plan_distribution(args, orch))
    if change == "configuration":
        distribution_inputs["point_sets"][0]["points"][0]["config_id"] = "330"
    elif change == "tester":
        distribution_inputs["point_sets"][0]["points"][0].update(
            tester_id="bob-id", tester_upn="bob@example.com")
    elif change == "suite":
        distribution_inputs["point_sets"][0]["suite_id"] += 1
    elif change == "roster":
        distribution_inputs["roster"].append({"name": "Dan", "upn": "dan@example.com"})
    else:
        monkeypatch.setattr(D, "ORG", "https://dev.azure.com/other")
    after = W.review_hash(orch, "bug_bash", "distribute_tests", distribute.plan_distribution(args, orch))
    assert before != after


def test_distribution_invalid_selection_and_unresolved_tester_reject(distribution_inputs):
    orch = make_orch("bug_bash", "distribute_tests")
    with pytest.raises(ValueError, match="Unknown OOF"):
        distribute.plan_distribution(arguments("distribute-tests", "--oof", "Nobody"), orch)
    distribution_inputs["point_sets"][0]["points"][0].pop("tester_upn")
    with pytest.raises(ValueError, match="Unresolved release-point Current Tester"):
        distribute.plan_distribution(arguments("distribute-tests", "--no-oof"), orch)


def test_distribution_missing_availability_returns_filtered_candidates(distribution_inputs, monkeypatch, capsys):
    orch = make_orch("bug_bash", "distribute_tests")
    monkeypatch.setattr(C, "load_orch", lambda *_: (orch.state, orch))
    before = deepcopy(asdict(orch.state))
    assert distribute.cmd_distribute_tests(arguments("distribute-tests")) == 1
    result = json.loads(capsys.readouterr().out)
    assert {row["upn"] for row in result["candidates"]} == {
        "alice@example.com", "bob@example.com", "charlie@example.com"}
    assert "review_hash" not in result and result["permission_to_execute"] is False
    assert asdict(orch.state) == before


def test_unverified_launch_receipt_identifies_known_queue_response_for_recovery(monkeypatch):
    operation = W.WriteOperation("queue_localization_build", {
        "org": "https://dev.azure.com/review", "project": "project", "definition_id": 1,
    }, {"definition": {"id": 1}})
    calls = []
    monkeypatch.setattr(provider.P, "_ado_rest_send", lambda *args: (
        calls.append(args) or True, {"id": 123}, ""))

    def unreadable(*args):
        raise ValueError("provider readback unavailable")

    monkeypatch.setattr(provider, "read_build", unreadable)
    with pytest.raises(ValueError, match="123.*unverified"):
        provider.trigger(operation)
    assert len(calls) == 1


def test_distribution_executor_uses_captured_targets(distribution_inputs, monkeypatch):
    orch = make_orch("bug_bash", "distribute_tests")
    plan = distribute.plan_distribution(arguments("distribute-tests", "--no-oof"), orch)
    original_org = D.ORG
    monkeypatch.setattr(D, "ORG", "https://dev.azure.com/changed")
    calls = []
    checks = []
    monkeypatch.setattr(D, "set_assigned_to", lambda *a, **kw: pytest.fail("shared case write"))
    monkeypatch.setattr(D, "sync_point_testers", lambda *a, **kw: (calls.append((a, kw)) or True, ""))
    distribute._apply(Namespace(plan=plan, validate=lambda: checks.append(True)))
    assert len(checks) == len(plan.operations)
    assert all(kw["org"] == original_org for _, kw in calls)
    assert calls[-1][1]["expected_testers"] == {1: "alice-id", 2: "alice-id", 3: "alice-id"}
    assert calls[-1][1]["reviewed_updates"] == plan.operations[-1].as_dict()["content"]["updates"]


@pytest.mark.parametrize("drift", [False, True])
def test_distribution_provider_uses_reviewed_point_tester_ids(monkeypatch, drift):
    points = [{"id": 1, "testCase": {"id": 10}, "configuration": {"id": 293},
               "assignedTo": {"id": "drift" if drift else "old"}, "outcome": "Passed"}]
    calls = []
    monkeypatch.setattr(D.P, "_ado_rest_get_all", lambda *a: (True, deepcopy(points), ""))
    monkeypatch.setattr(D.P, "_ado_rest_get", lambda *a: pytest.fail("shared case read"))

    def send(url, method, body, timeout):
        calls.append((url, body))
        points[0]["assignedTo"]["id"] = body["tester"]["id"]
        return True, {}, ""

    monkeypatch.setattr(D.P, "_ado_rest_send", send)
    ok, detail = D.sync_point_testers(
        91, 92, {"10": "alice@example.com"}, org="https://dev.azure.com/reviewed", project="project",
        expected_testers={1: "old"}, expected_identities={"10": "reviewed"},
        expected_points={"1": {"case_id": "10", "config_id": "293"}},
        reviewed_updates=[{"tester_id": "reviewed", "point_ids": [1]}])
    if drift:
        assert not ok and not calls and "testers changed after review" in detail
    else:
        assert ok and calls == [(
            "https://dev.azure.com/reviewed/project/_apis/test/Plans/91/Suites/92/points/1?api-version=5.0",
            {"tester": {"id": "reviewed"}})]


def test_distribution_identity_resolution_requires_exact_unique_account(monkeypatch):
    rows = {"value": [{"id": "exact", "isActive": True,
                       "properties": {"Account": {"$value": "Alice@example.com"}}},
                      {"id": "nearby", "providerDisplayName": "Alice Example"}]}
    monkeypatch.setattr(D.P, "_ado_rest_get", lambda *a: (True, rows, ""))
    assert D.resolve_tester_identity("alice@example.com") == "exact"
    rows["value"].append({"id": "other", "properties": {"Mail": {"$value": "alice@example.com"}}})
    with pytest.raises(ValueError, match="one exact"):
        D.resolve_tester_identity("alice@example.com")


@pytest.fixture
def wiki_inputs(monkeypatch):
    existing = {"content": "owner's existing page", "etag": '"etag-7"', "exists": True}
    mock_data = {"version": {"version": "6.0.0", "build_url": "https://example.test/build/1"}, "prs": []}
    monkeypatch.setattr(wiki.checks, "wiki_page_exists", lambda *a: existing["exists"])
    monkeypatch.setattr(wiki.checks, "get_wiki_page",
                        lambda *a, **kw: (True, existing["content"], existing["etag"], ""))
    orig = W.step_defaults
    monkeypatch.setattr(W, "step_defaults", lambda orch, phase, step: (
        dict(mock_data) if (phase, step) == ("rollout_start", "wiki_payload") else orig(orch, phase, step)))
    return existing


def test_wiki_plan_binds_content_target_and_etag(wiki_inputs, monkeypatch):
    orch = make_orch("rollout_start", "wiki_payload")
    # StepContext inputs come from the orchestrator, not an ambient write payload.
    orch.step_defaults = {"rollout_start.wiki_payload": W.step_defaults(orch, "rollout_start", "wiki_payload")}
    plan = wiki.plan_payload_wiki(orch)
    operation = plan.operations[0]
    assert operation.preconditions == {"exists": True, "content": "owner's existing page", "etag": '"etag-7"'}
    assert operation.content["content"].startswith("# App Version\n\n**6.0.0**")
    digest = W.review_hash(orch, "rollout_start", "wiki_payload", plan)
    wiki_inputs["etag"] = '"etag-8"'
    assert W.review_hash(orch, "rollout_start", "wiki_payload", wiki.plan_payload_wiki(orch)) != digest
    wiki_inputs["etag"] = '"etag-7"'
    monkeypatch.setitem(wiki.S.CONFIG, "wiki", "different.wiki")
    assert W.review_hash(orch, "rollout_start", "wiki_payload", wiki.plan_payload_wiki(orch)) != digest


@pytest.mark.parametrize("etag,exists", [("", True), ('""', True), ("*", True), ('"x"', None)])
def test_wiki_unknown_existence_and_unconditional_update_reject(wiki_inputs, etag, exists):
    orch = make_orch("rollout_start", "wiki_payload")
    orch.step_defaults = {"rollout_start.wiki_payload": W.step_defaults(orch, "rollout_start", "wiki_payload")}
    wiki_inputs.update(etag=etag, exists=exists)
    with pytest.raises(ValueError):
        wiki.plan_payload_wiki(orch)


@pytest.mark.parametrize("exists", [True, False])
def test_wiki_executor_never_rereads_etag_for_write(wiki_inputs, monkeypatch, exists):
    orch = make_orch("rollout_start", "wiki_payload")
    wiki_inputs["exists"] = exists
    plan = wiki.plan_payload_wiki(orch)
    calls, validations = [], []
    args = arguments("create-payload-wiki", "--execute")
    monkeypatch.setattr(C, "load_orch", lambda *_: (orch.state, orch))

    def authorize(*a, **kw):
        monkeypatch.setitem(wiki.S.CONFIG, "wiki", "late.wiki")
        wiki_inputs["etag"] = '"newer-etag"'
        return Namespace(plan=plan, execution_id="owned",
                         validate=lambda: validations.append(True))

    def write(**kw):
        calls.append(kw)
        wiki_inputs["content"] = kw["content"]
        return Namespace(ok=True, detail="")

    recorded = []
    monkeypatch.setattr(W, "authorize", authorize)
    monkeypatch.setattr(wiki.checks, "update_wiki_page", write)
    monkeypatch.setattr(wiki.checks, "create_wiki_page", write)
    monkeypatch.setattr(W, "record_step_write", lambda *a, **kw: recorded.append((a, kw)))
    assert wiki.cmd_create_payload_wiki(args) == 0
    assert len(calls) == 1 and len(validations) == 2
    assert calls[0]["wiki"] == plan.operations[0].target["wiki"]
    if exists:
        assert calls[0]["etag"] == '"etag-7"'
    else:
        assert calls[0]["require_absent"] is True
    assert recorded[0][0][4] == "pass"


def test_wiki_stale_etag_zero_writes(wiki_inputs, memory, monkeypatch):
    orch = make_orch("rollout_start", "wiki_payload")
    memory[0](orch)
    args = arguments("create-payload-wiki", "--execute", "--approved-by", "reviewer")
    args.review_hash = W.review_hash(orch, "rollout_start", wiki.S.ID, wiki.plan_payload_wiki(orch))
    wiki_inputs["etag"] = "stale"
    monkeypatch.setattr(wiki.checks, "update_wiki_page", lambda **kw: pytest.fail("stale update"))
    assert wiki.cmd_create_payload_wiki(args) == 1
    assert not orch.state.get_step("rollout_start", wiki.S.ID).execution


def test_wiki_auto_approve_executes_checked_write(wiki_inputs, memory, monkeypatch):
    orch = make_orch("rollout_start", "wiki_payload")
    memory[0](orch)
    args = arguments(
        "create-payload-wiki",
        "--execute",
        "--auto-approve",
        "--executor",
        "payload-wiki-automation",
    )
    writes = []

    def write(**kw):
        writes.append(kw)
        wiki_inputs["content"] = kw["content"]
        return type("Result", (), {"ok": True, "detail": ""})()

    monkeypatch.setattr(wiki.checks, "update_wiki_page", write)
    monkeypatch.setattr(wiki.checks, "create_wiki_page", write)
    assert wiki.cmd_create_payload_wiki(args) == 0
    step = orch.state.get_step("rollout_start", wiki.S.ID)
    assert step.status == "done"
    assert step.data["last_write_review"]["approved_by"] == "payload-wiki-automation"
    assert args.review_hash == step.data["last_write_review"]["hash"]
    assert len(writes) == 1


def _signoff_info(**extra):
    return {
        "build_id": "397224001",
        "build_number": "signoff.1",
        "source_branch": "refs/heads/release/2026/09/10",
        "source_version": "a" * 40,
        "status": "completed",
        "result": "succeeded",
        "stage_id": "stage-1",
        "stage_name": "Release Sign Off",
        "stage_ref": "ReleaseSignOff",
        "stage_state": "notStarted",
        "stage_result": None,
        "match_basis": "release_branch",
        "linked_auth_build_ids": [],
        "url": "https://msazure.visualstudio.com/One/_build/results?buildId=397224001",
        **extra,
    }


def test_signoff_plan_binds_build_stage_and_state(monkeypatch):
    orch = make_orch("rollout_start", "signoff_start")
    monkeypatch.setattr(signoff.S, "resolve_target", lambda ctx: (True, _signoff_info(), ""))
    plan = signoff._plan_stage_start(orch, signoff.signoff_start)
    operation = plan.operations[0]
    assert operation.kind == "run_build_stage"
    assert operation.target["definition_id"] == signoff.P.AUTH_SIGNOFF_DEF
    assert operation.target["build_id"] == "397224001"
    assert operation.target["stage_ref"] == "ReleaseSignOff"
    assert operation.preconditions["stage_state"] == "notStarted"
    digest = W.review_hash(orch, "rollout_start", "signoff_start", plan)
    monkeypatch.setattr(signoff.S, "resolve_target", lambda ctx: (
        True, _signoff_info(stage_state="skipped", stage_result="skipped"), ""))
    assert W.review_hash(orch, "rollout_start", "signoff_start",
                         signoff._plan_stage_start(orch, signoff.signoff_start)) != digest


@pytest.mark.parametrize("step,stage_id,stage,command,approver", [
    (signoff.signoff_start, "Sign_Off", "Release Sign Off", "start-release-signoff", "release-signoff-automation"),
    (signoff.upload_alpha, "Upload_To_Alpha_GPS", "Upload Alpha - Google Play", "start-upload-alpha", "upload-alpha-automation"),
    (signoff.upload_whats_new, "Upload_Whats_New", "Upload What's New", "start-upload-whats-new", "upload-whats-new-automation"),
])
def test_stage_start_commands_bind_their_stage(step, stage_id, stage, command, approver, memory, monkeypatch):
    orch = make_orch("rollout_start", step.ID)
    memory[0](orch)
    monkeypatch.setattr(step, "resolve_target", lambda ctx: (
        True, _signoff_info(stage_name=stage, stage_ref=stage_id), ""))
    plan = signoff._plan_stage_start(orch, step)
    assert plan.command == command
    assert plan.operations[0].content["stage"] == stage
    assert plan.operations[0].target["stage_ref"] == stage_id
    assert W.review_hash(orch, "rollout_start", step.ID, plan)

    monkeypatch.setattr(signoff.P, "start_auth_signoff_stage", lambda build_id, ref: (True, "started"))
    monkeypatch.setattr(signoff.P, "read_auth_signoff_run", lambda build_id, **kw: (
        True, _signoff_info(stage_name=stage, stage_ref=kw["stage_name"],
                            stage_state="inProgress", build_id=build_id), ""))
    args = arguments(command, "--execute", "--auto-approve", "--executor", approver)
    assert signoff._cmd_start_stage(args, step) == 0
    record = orch.state.get_step("rollout_start", step.ID)
    assert record.status == "done"
    assert record.data["last_write_review"]["approved_by"] == approver
    assert args.review_hash == record.data["last_write_review"]["hash"]


def test_beta_stage_start_requires_exact_release_owner_approval(memory, monkeypatch, capsys, beta_clock):
    orch = make_orch("rollout_start", beta_play_store.ID, now=beta_clock)
    memory[0](orch)
    monkeypatch.setattr(beta_play_store, "resolve_target", lambda ctx: (
        True,
        _signoff_info(
            stage_name=beta_play_store.STAGE_NAME,
            stage_ref="BetaPlayStore"),
        "",
    ))
    monkeypatch.setattr(
        signoff.P, "start_auth_signoff_stage",
        lambda build_id, ref: (True, "started"))
    monkeypatch.setattr(signoff.P, "read_auth_signoff_run", lambda build_id, **kw: (
        True,
        _signoff_info(
            stage_name=kw["stage_name"],
            stage_ref="BetaPlayStore",
            stage_state="inProgress",
            build_id=build_id),
        "",
    ))
    monkeypatch.setattr(signoff.checks, "current_az_user", lambda: "owner@example.com")
    preview_args = arguments("start-beta-play-store")
    assert signoff._cmd_start_stage(preview_args, beta_play_store) == 0
    preview = json.loads(capsys.readouterr().out)

    wrong_owner = arguments(
        "start-beta-play-store",
        "--execute",
        "--review-hash", preview["review_hash"],
        "--approved-by", "someone@example.com",
    )
    assert signoff._cmd_start_stage(wrong_owner, beta_play_store) == 1
    assert "release owner" in json.loads(capsys.readouterr().out)["error"]

    monkeypatch.setattr(signoff.checks, "current_az_user", lambda: "someone@example.com")
    wrong_identity = arguments(
        "start-beta-play-store",
        "--execute",
        "--review-hash", preview["review_hash"],
        "--approved-by", "owner@example.com",
    )
    assert signoff._cmd_start_stage(wrong_identity, beta_play_store) == 1
    assert "signed in to Azure CLI" in json.loads(capsys.readouterr().out)["error"]

    monkeypatch.setattr(signoff.checks, "current_az_user", lambda: "owner@example.com")
    approved = arguments(
        "start-beta-play-store",
        "--execute",
        "--review-hash", preview["review_hash"],
        "--approved-by", "owner@example.com",
    )
    assert signoff._cmd_start_stage(approved, beta_play_store) == 0
    assert orch.state.get_step("rollout_start", beta_play_store.ID).status == "done"


def test_beta_stage_execution_rejects_simulated_clock(memory, monkeypatch, capsys):
    orch = make_orch("rollout_start", beta_play_store.ID)
    memory[0](orch)
    monkeypatch.setattr(signoff.checks, "current_az_user", lambda: "owner@example.com")
    args = arguments(
        "start-beta-play-store",
        "--as-of", "2026-09-17",
        "--execute",
        "--review-hash", "sha256:" + "a" * 64,
        "--approved-by", "owner@example.com",
    )
    assert signoff._cmd_start_stage(args, beta_play_store) == 1
    shown = json.loads(capsys.readouterr().out)
    assert "--as-of is preview-only" in shown["error"]


def test_beta_stage_rechecks_trusted_date_immediately_before_write(
        memory, monkeypatch, capsys, beta_clock):
    orch = make_orch("rollout_start", beta_play_store.ID, now=beta_clock)
    memory[0](orch)
    monkeypatch.setattr(beta_play_store, "resolve_target", lambda ctx: (
        True,
        _signoff_info(
            stage_name=beta_play_store.STAGE_NAME,
            stage_ref="BetaPlayStore"),
        "",
    ))
    monkeypatch.setattr(signoff.checks, "current_az_user", lambda: "owner@example.com")
    preview_args = arguments("start-beta-play-store")
    assert signoff._cmd_start_stage(preview_args, beta_play_store) == 0
    preview = json.loads(capsys.readouterr().out)

    monkeypatch.setattr(
        signoff.schedule, "now_local",
        lambda tz=None: beta_clock.replace(day=22, hour=0, minute=1))
    execute = arguments(
        "start-beta-play-store",
        "--execute",
        "--review-hash", preview["review_hash"],
        "--approved-by", "owner@example.com",
    )
    assert signoff._cmd_start_stage(execute, beta_play_store) == 1
    assert "review hash is stale" in json.loads(capsys.readouterr().out)["error"]
    assert orch.state.get_step("rollout_start", beta_play_store.ID).execution is None


def test_stage_policy_failure_uses_shared_preflight_before_reservation(
        memory, monkeypatch, capsys, beta_clock):
    orch = make_orch("rollout_start", beta_play_store.ID, now=beta_clock)
    memory[0](orch)
    monkeypatch.setattr(beta_play_store, "resolve_target", lambda ctx: (
        True, _signoff_info(stage_name=beta_play_store.STAGE_NAME, stage_ref="BetaPlayStore"), ""))
    monkeypatch.setattr(signoff.checks, "current_az_user", lambda: "owner@example.com")
    assert signoff._cmd_start_stage(arguments("start-beta-play-store"), beta_play_store) == 0
    preview = json.loads(capsys.readouterr().out)
    before = deepcopy(asdict(orch.state))

    def expired_policy(*args):
        raise ValueError("Execution policy changed during preflight")

    monkeypatch.setattr(signoff, "_validate_owner_execution_policy", expired_policy)
    monkeypatch.setattr(signoff.P, "start_auth_signoff_stage",
                        lambda *a: pytest.fail("Preflight failure must never reach the provider"))
    args = arguments("start-beta-play-store", "--execute",
                     "--review-hash", preview["review_hash"], "--approved-by", "owner@example.com")
    assert signoff._cmd_start_stage(args, beta_play_store) == 1
    assert "Execution policy changed" in json.loads(capsys.readouterr().out)["error"]
    assert asdict(orch.state) == before
    assert orch.state.get_step("rollout_start", beta_play_store.ID).execution is None


def test_beta_stage_definitive_pre_request_failure_is_not_uncertain(
        memory, monkeypatch, capsys, beta_clock):
    orch = make_orch("rollout_start", beta_play_store.ID, now=beta_clock)
    memory[0](orch)
    monkeypatch.setattr(beta_play_store, "resolve_target", lambda ctx: (
        True,
        _signoff_info(
            stage_name=beta_play_store.STAGE_NAME,
            stage_ref="BetaPlayStore"),
        "",
    ))
    monkeypatch.setattr(signoff.checks, "current_az_user", lambda: "owner@example.com")
    preview_args = arguments("start-beta-play-store")
    assert signoff._cmd_start_stage(preview_args, beta_play_store) == 0
    preview = json.loads(capsys.readouterr().out)
    monkeypatch.setattr(
        signoff.P,
        "start_auth_signoff_stage",
        lambda *_: (False, "AUTH: could not get an ADO token", False),
    )
    execute = arguments(
        "start-beta-play-store",
        "--execute",
        "--review-hash", preview["review_hash"],
        "--approved-by", "owner@example.com",
    )
    assert signoff._cmd_start_stage(execute, beta_play_store) == 1
    record = orch.state.get_step("rollout_start", beta_play_store.ID)
    assert record.status == "blocked"
    assert "No provider write was attempted" in record.note


def test_beta_stage_uncertain_failure_keeps_exact_run_link(
        memory, monkeypatch, capsys, beta_clock):
    orch = make_orch("rollout_start", beta_play_store.ID, now=beta_clock)
    memory[0](orch)
    monkeypatch.setattr(beta_play_store, "resolve_target", lambda ctx: (
        True,
        _signoff_info(
            stage_name=beta_play_store.STAGE_NAME,
            stage_ref="BetaPlayStore"),
        "",
    ))
    monkeypatch.setattr(signoff.checks, "current_az_user", lambda: "owner@example.com")
    preview_args = arguments("start-beta-play-store")
    assert signoff._cmd_start_stage(preview_args, beta_play_store) == 0
    preview = json.loads(capsys.readouterr().out)
    monkeypatch.setattr(
        signoff.P,
        "start_auth_signoff_stage",
        lambda *_: (False, "REST PATCH failed: timeout", True),
    )
    execute = arguments(
        "start-beta-play-store",
        "--execute",
        "--review-hash", preview["review_hash"],
        "--approved-by", "owner@example.com",
    )
    assert signoff._cmd_start_stage(execute, beta_play_store) == 2
    record = orch.state.get_step("rollout_start", beta_play_store.ID)
    assert record.links == [{
        "name": f"{beta_play_store.STAGE_NAME} run",
        "url": "https://msazure.visualstudio.com/One/_build/results?buildId=397224001",
    }]


def test_beta_stage_verified_failure_is_blocked_not_uncertain(
        memory, monkeypatch, capsys, beta_clock):
    orch = make_orch("rollout_start", beta_play_store.ID, now=beta_clock)
    memory[0](orch)
    monkeypatch.setattr(beta_play_store, "resolve_target", lambda ctx: (
        True,
        _signoff_info(
            stage_name=beta_play_store.STAGE_NAME,
            stage_ref="BetaPlayStore"),
        "",
    ))
    monkeypatch.setattr(signoff.checks, "current_az_user", lambda: "owner@example.com")
    monkeypatch.setattr(
        signoff.P,
        "start_auth_signoff_stage",
        lambda *_: (True, "started", True),
    )
    monkeypatch.setattr(signoff.P, "read_auth_signoff_run", lambda build_id, **kw: (
        True,
        _signoff_info(
            stage_name=kw["stage_name"],
            stage_ref="BetaPlayStore",
            stage_state="completed",
            stage_result="failed",
            build_id=build_id),
        "",
    ))
    preview_args = arguments("start-beta-play-store")
    assert signoff._cmd_start_stage(preview_args, beta_play_store) == 0
    preview = json.loads(capsys.readouterr().out)
    execute = arguments(
        "start-beta-play-store",
        "--execute",
        "--review-hash", preview["review_hash"],
        "--approved-by", "owner@example.com",
    )
    assert signoff._cmd_start_stage(execute, beta_play_store) == 1
    record = orch.state.get_step("rollout_start", beta_play_store.ID)
    assert record.status == "blocked"
    assert "already failed" in record.note
    assert "Earlier operations may have succeeded" not in record.note
    assert record.links


def test_beta_stage_friday_plan_requires_manager_approval(monkeypatch):
    state = _active_step(
        ReleaseState(
            release_id="checked-ado",
            owner_email="owner@example.com",
            ccd="2026-09-09"),
        "rollout_start",
        beta_play_store.ID,
    )
    orch = Orchestrator(
        C.DEFAULT_CONFIG,
        state,
        step_defaults={},
        now=datetime(2026, 9, 18, 17, 0, tzinfo=timezone.utc),
    )
    monkeypatch.setattr(beta_play_store, "resolve_target", lambda ctx: (
        True,
        _signoff_info(
            stage_name=beta_play_store.STAGE_NAME,
            stage_ref="BetaPlayStore"),
        "",
    ))
    with pytest.raises(ValueError, match="cannot start on Friday"):
        signoff._plan_stage_start(orch, beta_play_store)
    plan = signoff._plan_stage_start(
        orch,
        beta_play_store,
        manager_approved_by="manager@example.com",
    )
    assert plan.parameters["manager_approved_by"] == "manager@example.com"
    assert plan.parameters["start_date"] == "2026-09-18"


def test_signoff_auto_approve_starts_stage_once(memory, monkeypatch):
    orch = make_orch("rollout_start", "signoff_start")
    memory[0](orch)
    monkeypatch.setattr(signoff.S, "resolve_target", lambda ctx: (True, _signoff_info(), ""))
    calls = []

    def start(build_id, stage_ref):
        calls.append((build_id, stage_ref))
        return True, "started"

    monkeypatch.setattr(signoff.P, "start_auth_signoff_stage", start)
    monkeypatch.setattr(signoff.P, "read_auth_signoff_run", lambda build_id, **kw: (
        True, _signoff_info(stage_state="inProgress", build_id=build_id), ""))
    args = arguments(
        "start-release-signoff",
        "--execute",
        "--auto-approve",
        "--executor",
        "release-signoff-automation",
    )
    assert signoff._cmd_start_stage(args, signoff.signoff_start) == 0
    step = orch.state.get_step("rollout_start", signoff.S.ID)
    assert step.status == "done"
    assert step.data["last_write_review"]["approved_by"] == "release-signoff-automation"
    assert args.review_hash == step.data["last_write_review"]["hash"]
    assert calls == [("397224001", "ReleaseSignOff")]


def test_distribution_final_validation_persists_availability_and_owned_progress(distribution_inputs, monkeypatch, memory):
    orch = make_orch("bug_bash", "distribute_tests")
    args = arguments("distribute-tests", "--apply", "--no-oof")
    plan = distribute.plan_distribution(args, orch)
    args.review_hash = W.review_hash(orch, "bug_bash", "distribute_tests", plan)
    args.approved_by = orch.state.owner_email
    memory[0](orch)
    stored = []
    monkeypatch.setattr(C, "load_orch", lambda *_: (orch.state, orch))
    monkeypatch.setattr(C, "save_state", lambda *a: None)
    monkeypatch.setattr(distribute, "_reconcile_distribution", lambda operation: {
        "points_sha256": operation["descriptor"]["expected"]})
    monkeypatch.setattr(orch, "settle_execution", lambda *a, **kw: stored.append((a, kw)))

    def sync(plan_id, suite_id, assignments, **kw):
        points = distribution_inputs["point_sets"][0]["points"]
        assert kw["expected_testers"] == {p["id"]: p["tester_id"] for p in points}
        for point in points:
            cid = point["case_id"]
            point.update(tester_id=kw["expected_identities"][cid], tester_upn=assignments[cid])
        return True, ""

    monkeypatch.setattr(D, "set_assigned_to", lambda *a, **kw: pytest.fail("shared case write"))
    monkeypatch.setattr(D, "sync_point_testers", sync)
    assert distribute.cmd_distribute_tests(args) == 0
    data = stored[-1][1]["data"]
    assert set(data) == {"oof", "oce", "in_flight_since"}
    assert data["oof"]["upns"] == []


def test_distribution_partial_write_never_claims_completion(distribution_inputs, monkeypatch, memory):
    orch = make_orch("bug_bash", "distribute_tests")
    args = arguments("distribute-tests", "--apply", "--no-oof")
    first = distribution_inputs["point_sets"][0]
    last = first["points"].pop()
    distribution_inputs["point_sets"].append({**first, "suite_id": 93, "points": [last]})
    plan = distribute.plan_distribution(args, orch)
    assert len(plan.operations) == 2
    args.review_hash = W.review_hash(orch, "bug_bash", "distribute_tests", plan)
    args.approved_by = orch.state.owner_email
    memory[0](orch)
    calls, settlements = [], []
    monkeypatch.setattr(C, "load_orch", lambda *_: (orch.state, orch))
    monkeypatch.setattr(C, "save_state", lambda *a: None)
    monkeypatch.setattr(distribute, "_reconcile_distribution", lambda operation: {
        "points_sha256": operation["descriptor"]["expected"]})
    monkeypatch.setattr(orch, "settle_execution", lambda *a, **kw: settlements.append((a, kw)))
    def sync(plan_id, suite_id, assignments, **kw):
        calls.append((plan_id, suite_id))
        if len(calls) == 2:
            return False, "Plan testers changed after review"
        for point in first["points"]:
            cid = point["case_id"]
            point.update(tester_id=kw["expected_identities"][cid], tester_upn=assignments[cid])
        return True, ""

    monkeypatch.setattr(D, "set_assigned_to", lambda *a, **kw: pytest.fail("shared case write"))
    monkeypatch.setattr(D, "sync_point_testers", sync)
    assert distribute.cmd_distribute_tests(args) == 2
    assert calls == [(91, 92), (91, 93)]
    assert first["points"][1]["tester_upn"] == "bob@example.com"
    assert last["tester_upn"] == "alice@example.com"
    assert "Earlier writes may have succeeded" in settlements[0][0][-1].reason
    assert not settlements[0][1]


@pytest.mark.parametrize("interruption", ["between_operations", "lost_readback"])
@pytest.mark.parametrize("completion", ["automatic", "owner_attested"])
def test_distribution_resumes_13_of_45_changes_without_repeating_inputs_or_writes(
        distribution_inputs, monkeypatch, memory, tmp_path, interruption, completion):
    import re

    inputs = distribution_inputs
    inputs["auth_cases"] = [{"id": str(1000 + i)} for i in range(13)]
    inputs["broker_cases"] = [{"id": str(2000 + i)} for i in range(32)]
    inputs["point_sets"] = [
        {"prefix": prefix, "plan_id": 91, "suite_id": suite,
         "points": [{"id": offset + i, "case_id": str(case + i), "config_id": "293",
                     "tester_id": "old-id", "tester_upn": "old@example.test"}
                    for i in range(count)]}
        for prefix, suite, offset, case, count in [
            ("A", 93, 1, 1000, 13), ("B", 92, 101, 2000, 32)]
    ]
    orch = make_orch("bug_bash", "distribute_tests")
    memory[0](orch)
    writes, interrupted = [], [False]

    def group_for(url):
        found = re.search(r"/Plans/(\d+)/Suites/(\d+)/points", url)
        assert found, url
        plan_id, suite_id = map(int, found.groups())
        return next(group for group in inputs["point_sets"]
                    if (group["plan_id"], group["suite_id"]) == (plan_id, suite_id))

    def read(url, timeout):
        group = group_for(url)
        if (interruption == "lost_readback" and writes and not interrupted[0]):
            interrupted[0] = True
            return False, None, "Injected lost readback after provider applied the first batch"
        return True, [
            {"id": point["id"], "testCase": {"id": int(point["case_id"])},
             "configuration": {"id": int(point["config_id"])},
             "assignedTo": {"id": point["tester_id"], "uniqueName": point["tester_upn"]}}
            for point in group["points"]], ""

    def send(url, method, body, timeout):
        group = group_for(url)
        ids = {int(value) for value in url.split("/points/")[1].split("?")[0].split(",")}
        writes.append(ids)
        for point in group["points"]:
            if point["id"] in ids:
                point.update(tester_id=body["tester"]["id"], tester_upn=body["tester"]["id"])
        return True, {}, ""

    def validate(plan):
        execution = orch.state.get_step("bug_bash", "distribute_tests").execution or {}
        operations = (execution.get("write_progress") or {}).get("operations", [])
        if (interruption == "between_operations" and not interrupted[0]
                and operations and operations[0]["receipt"] is not None):
            interrupted[0] = True
            raise ValueError("Injected interruption before the next provider operation")

    monkeypatch.setattr(D.P, "_ado_rest_get_all", read)
    monkeypatch.setattr(D.P, "_ado_rest_send", send)
    monkeypatch.setattr(distribute, "_validate_roster", validate)
    args = arguments("distribute-tests", "--apply", "--no-oof")
    original = distribute.plan_distribution(args, orch)
    args.review_hash = W.review_hash(orch, "bug_bash", "distribute_tests", original)
    args.approved_by = orch.state.owner_email
    assert distribute.cmd_distribute_tests(args) == 2
    assert sum(map(len, writes)) == 13
    first_execution = orch.state.get_step("bug_bash", "distribute_tests").execution["id"]
    path = tmp_path / "release-state.json"
    orch.state.save(str(path))
    loaded = ReleaseState.load(str(path))
    resumed = Orchestrator(C.DEFAULT_CONFIG, loaded, step_defaults={}, now=orch.now_local)
    memory[0](resumed)
    if completion == "owner_attested":
        args = arguments("distribute-tests", "--manual-completion",
                         "https://dev.azure.com/example/project/_testPlans/execute?planId=91&suiteId=92",
                         "--confirmed-by", loaded.owner_email,
                         "--recovery-reason", "The writer stopped; I completed all remaining original assignments")
        monkeypatch.setattr(distribute, "_reconcile_distribution",
                            lambda *a: pytest.fail("Owner-attested completion must not probe providers"))
        assert distribute.cmd_distribute_tests(args) == 0
        completed = resumed.state.get_step("bug_bash", "distribute_tests")
        assert completed.status == "done" and completed.by == "human"
        assert not completed.data["last_write_progress"]["finished"]
        assert completed.data["last_write_progress"]["manual_completion"]["confirmed_by"] == loaded.owner_email
        assert sum(map(len, writes)) == 13
        return
    args = arguments("distribute-tests", "--apply", "--review-hash", args.review_hash,
                     "--approved-by", loaded.owner_email)
    assert distribute.cmd_distribute_tests(args) == 0
    completed = resumed.state.get_step("bug_bash", "distribute_tests")
    assert completed.status == "done"
    assert completed.data["oof"]["upns"] == []
    assert completed.data["last_write_progress"]["finished"]
    assert completed.data["last_write_review"]["execution_id"] == first_execution
    assert sum(map(len, writes)) == 45
    assert len(set.union(*writes)) == 45
    assert not any(left & right for index, left in enumerate(writes) for right in writes[index + 1:])


@pytest.fixture
def launch_provider(monkeypatch):
    definition = {
        "id": L.CONFIG["pipeline_id"], "revision": 3,
        "project": {"id": "project-guid", "name": L.CONFIG["project"]},
        "repository": {"id": "repo-guid", "type": "TfsGit", "defaultBranch": "refs/heads/main"},
    }
    refs = {"value": [{"name": "refs/heads/main", "objectId": "a" * 40}]}
    reads, writes = [], []
    from orchestrator import environment as env_mod
    monkeypatch.setattr(env_mod, "load_step_defaults", lambda *_a, **_kw: {})

    def read(url, timeout):
        reads.append(url)
        if "/definitions/" in url:
            return True, deepcopy(definition), ""
        if "/refs?" in url:
            return True, deepcopy(refs), ""
        raise AssertionError(f"Unexpected read: {url}")
    monkeypatch.setattr(provider.P, "_ado_rest_get", read)
    monkeypatch.setattr(provider.P, "_ado_rest_send", lambda *a: pytest.fail("Unexpected provider write"))
    return definition, refs, reads, writes


def build_receipt(plan, *, queue_time=None):
    target = plan.operations[0].target
    content = plan.operations[0].as_dict()["content"]
    return {
        **content, "id": 123, "project": {"id": target["project"], "name": L.CONFIG["project"]},
        "queueTime": queue_time or datetime.now(timezone.utc).isoformat(),
        "url": f"{target['org']}/{target['project']}/_apis/build/builds/123",
    }


def test_localization_plan_normalizes_args_and_reconstructs_receipt(launch_provider):
    orch = make_orch("ccd", "localization")
    a = arguments("launch-localization", "--branch", "main",
                  "--variable", "isCreatePrSelected=TRUE")
    b = arguments("launch-localization", "--branch", "refs/heads/main",
                  "--variable", "ISCREATEPRSELECTED=true")
    plan = localization.plan_localization(a, orch)
    assert plan == localization.plan_localization(b, orch)
    assert plan.operations[0].content["sourceVersion"] == "a" * 40
    assert plan.operations[0].content["definition"]["revision"] == 3
    receipt = build_receipt(plan)
    assert provider.receipt_plan(orch, L.CONFIG, receipt, plan_factory=localization._make_write_plan) == plan
    receipt["url"] = "https://msazure.visualstudio.com/DefaultCollection/project-guid/_apis/build/builds/123"
    assert provider.receipt_plan(orch, L.CONFIG, receipt, plan_factory=localization._make_write_plan) == plan


@pytest.mark.parametrize("values", [None, {}, [None], ["not a ref"]])
def test_localization_launch_rejects_malformed_source_ref_collection(launch_provider, values):
    orch = make_orch("ccd", "localization")
    _, refs, _, _ = launch_provider
    refs["value"] = values
    with pytest.raises(ValueError, match="refs must be a complete array"):
        localization.plan_localization(arguments("launch-localization"), orch)


def test_localization_launch_rejects_incomplete_source_refs(launch_provider):
    orch = make_orch("ccd", "localization")
    launch_provider[1]["continuationToken"] = "more"
    with pytest.raises(ValueError, match="refs are incomplete"):
        localization.plan_localization(arguments("launch-localization"), orch)


def test_localization_new_run_does_not_inherit_no_strings_stamp(launch_provider, monkeypatch):
    orch = make_orch("ccd", "localization")
    args = arguments("record-localization-run", "--execution-id", "owned", "--build-id", "123")
    plan = localization.plan_localization(arguments("launch-localization"), orch)
    now = datetime.now(timezone.utc).isoformat()
    step = orch.state.get_step("ccd", L.ID)
    step.status = "in_flight"
    step.invalidated_at = now
    step.execution = {
        "id": "owned", "started_at": now, "refresh": True,
        "write_review": {"hash": W.review_hash(orch, "ccd", L.ID, plan), "approved_by": "owner"},
    }
    step.data = {
        "build_id": "122", "started_at": "2026-01-01T00:00:00+00:00",
        "no_strings_announced_at": "2026-01-01T01:00:00+00:00",
    }
    orch.state.set_step("ccd", L.ID, step)
    step.execution["write_review"]["hash"] = W.review_hash(orch, "ccd", L.ID, plan)
    orch.state.set_step("ccd", L.ID, step)
    settlements = []
    monkeypatch.setattr(orch, "settle_execution", lambda *a, **kw: settlements.append(kw["data"]))
    monkeypatch.setattr(C, "save_state", lambda *a: None)
    assert localization._attach_run(args, orch, build_receipt(plan, queue_time=now)) == 0
    data, = settlements
    assert "no_strings_announced_at" not in data
    assert data["previous_runs"][-1]["no_strings_announced_at"] == "2026-01-01T01:00:00+00:00"


@pytest.mark.parametrize("changed", ["revision", "branch", "version", "variables", "repository", "project", "definition", "url"])
def test_localization_receipt_identity_drift_rejected_or_changes_hash(launch_provider, changed):
    orch = make_orch("ccd", "localization")
    plan = localization.plan_localization(arguments("launch-localization"), orch)
    build = build_receipt(plan)
    if changed == "revision":
        build["definition"]["revision"] += 1
    elif changed == "branch":
        build["sourceBranch"] = "refs/heads/other"
    elif changed == "version":
        build["sourceVersion"] = "b" * 40
    elif changed == "variables":
        build["parameters"] = '{"isCreatePrSelected":"false"}'
    elif changed == "repository":
        build["repository"]["id"] = "other"
    elif changed == "project":
        build["project"]["id"] = "other"
    elif changed == "definition":
        build["definition"]["id"] += 1
    else:
        build["url"] = build["url"].replace("msazure", "other")
    try:
        observed = provider.receipt_plan(orch, L.CONFIG, build, plan_factory=localization._make_write_plan)
    except ValueError:
        return
    assert W.review_hash(orch, "ccd", L.ID, observed) != W.review_hash(orch, "ccd", L.ID, plan)


def test_localization_receipt_time_must_belong_to_attempt():
    now = datetime.now(timezone.utc)
    step = Namespace(execution={"started_at": now.isoformat()},
                     data={"in_flight_since": now.isoformat()})
    for seconds in (-61, 301):
        with pytest.raises(ValueError, match="window"):
            provider.receipt_time({"queueTime": (now + timedelta(seconds=seconds)).isoformat()}, step,
                                  now=now + timedelta(minutes=10))
    for seconds in (-60, -6, 0):
        queued = (now + timedelta(seconds=seconds)).isoformat()
        assert provider.receipt_time({"queueTime": queued}, step, now=now) == queued


def test_localization_recovery_hash_verification_without_launch_payload(launch_provider, monkeypatch):
    orch = make_orch("ccd", "localization")
    args = arguments("record-localization-run", "--execution-id", "owned", "--build-id", "123")
    plan = localization.plan_localization(arguments("launch-localization"), orch)
    now = datetime.now(timezone.utc).isoformat()
    step = orch.state.get_step("ccd", L.ID)
    step.status = "in_flight"
    step.execution = {"id": "owned", "started_at": now, "refresh": False,
                      "write_review": {"hash": W.review_hash(orch, "ccd", L.ID, plan), "approved_by": "owner"}}
    step.data = {"in_flight_since": now}
    orch.state.set_step("ccd", L.ID, step)
    settlements = []
    monkeypatch.setattr(orch, "settle_execution", lambda *a, **kw: settlements.append((a, kw)))
    monkeypatch.setattr(C, "save_state", lambda *a: None)
    assert localization._attach_run(args, orch, build_receipt(plan, queue_time=now)) == 0
    assert set(settlements[0][1]["data"]) == {"in_flight_since", "build_id", "started_at", "run_url"}
    bad = build_receipt(plan, queue_time=now)
    bad["sourceVersion"] = "b" * 40
    with pytest.raises(ValueError, match="stored launch review"):
        localization._attach_run(args, orch, bad)


def test_localization_trigger_reads_actual_receipt_and_uses_frozen_plan(launch_provider, monkeypatch):
    orch = make_orch("ccd", "localization")
    plan = localization.plan_localization(arguments("launch-localization"), orch)
    receipt = build_receipt(plan)
    calls = []
    monkeypatch.setattr(provider.P, "_ado_rest_send",
                        lambda *a: (calls.append(a) or True, {"id": 123}, ""))
    monkeypatch.setattr(provider.P, "_ado_rest_get", lambda *a: (True, receipt, ""))
    monkeypatch.setitem(L.CONFIG, "pipeline_id", 999)
    monkeypatch.setitem(L.CONFIG, "org", "https://dev.azure.com/other")
    assert provider.trigger(plan.operations[0]) == receipt
    assert len(calls) == 1
    assert "msazure/project-guid/" in calls[0][0]
    assert calls[0][2]["definition"]["id"] == plan.operations[0].target["definition_id"]


def test_recovery_refuses_unreviewed_execution_before_provider_read(launch_provider, memory):
    orch = make_orch("ccd", "localization")
    memory[0](orch)
    args = arguments("record-localization-run", "--execution-id", "arbitrary", "--build-id", "123")
    assert localization.cmd_record_localization_run(args) == 1
    assert not launch_provider[2]


def test_launch_routes_to_checked_command():
    from tests._context import context
    orch = make_orch("ccd", "localization")
    action = L.build(context(orch.state))
    assert action.tool == "launch-localization"
    assert "--auto-approve" in action.payload["followup_command"]
    assert "azure_devops-pipelines_run_pipeline" not in json.dumps(action.payload)


def test_localization_auto_approve_launches_without_human_hash(launch_provider, memory, monkeypatch):
    orch = make_orch("ccd", "localization")
    _, snapshots = memory
    memory[0](orch)
    args = arguments(
        "launch-localization",
        "--execute",
        "--auto-approve",
        "--executor",
        "localization-automation",
    )
    plan = localization.plan_localization(args, orch)
    expected_hash = W.review_hash(orch, "ccd", L.ID, plan)
    calls = []

    def trigger(operation):
        durable = snapshots[-1]["steps"]["ccd.localization"]
        assert durable["status"] == "in_flight"
        assert durable["execution"]["write_review"] == {
            "hash": expected_hash,
            "approved_by": "localization-automation",
        }
        calls.append(operation)
        return build_receipt(plan)

    monkeypatch.setattr(provider, "trigger", trigger)
    assert localization.cmd_launch_localization(args) == 0
    step = orch.state.get_step("ccd", L.ID)
    assert step.status == "done" and step.execution is None
    assert step.data["build_id"] == "123"
    assert args.review_hash == expected_hash
    assert args.approved_by == "localization-automation"
    assert len(calls) == 1


def test_auto_approve_uses_fixed_approver_not_executor(launch_provider, memory, monkeypatch):
    orch = make_orch("ccd", "localization")
    _, snapshots = memory
    memory[0](orch)
    args = arguments(
        "launch-localization",
        "--execute",
        "--auto-approve",
        "--executor",
        "runner-session",
    )
    plan = localization.plan_localization(args, orch)

    def trigger(operation):
        durable = snapshots[-1]["steps"]["ccd.localization"]
        assert durable["execution"]["owner"] == "runner-session"
        assert durable["execution"]["write_review"]["approved_by"] == "localization-automation"
        return build_receipt(plan)

    monkeypatch.setattr(provider, "trigger", trigger)
    assert localization.cmd_launch_localization(args) == 0
    step = orch.state.get_step("ccd", L.ID)
    assert step.status == "done" and step.execution is None
    assert step.data["last_write_review"]["approved_by"] == "localization-automation"


def test_launch_checkpoints_before_only_trigger_and_recovers_no_payload(launch_provider, memory, monkeypatch):
    orch = make_orch("ccd", "localization")
    _, snapshots = memory
    memory[0](orch)
    args = arguments("launch-localization", "--execute", "--approved-by", "reviewer")
    plan = localization.plan_localization(args, orch)
    args.review_hash = W.review_hash(orch, "ccd", L.ID, plan)
    calls = []

    def trigger(operation):
        durable = snapshots[-1]["steps"]["ccd.localization"]
        assert durable["status"] == "in_flight"
        assert durable["execution"]["write_review"]["hash"] == args.review_hash
        assert operation == plan.operations[0]
        calls.append(operation)
        return build_receipt(plan)

    monkeypatch.setattr(provider, "trigger", trigger)
    assert localization.cmd_launch_localization(args) == 0
    step = orch.state.get_step("ccd", L.ID)
    assert step.status == "done" and step.execution is None and step.data["build_id"] == "123"
    assert "parameters" not in step.data and "operations" not in step.data
    assert localization.cmd_launch_localization(args) == 1
    assert len(calls) == 1


def test_launch_missing_receipt_identity_retains_owned_uncertainty(launch_provider, memory, monkeypatch):
    orch = make_orch("ccd", "localization")
    memory[0](orch)
    args = arguments("launch-localization", "--execute", "--approved-by", "reviewer")
    plan = localization.plan_localization(args, orch)
    args.review_hash = W.review_hash(orch, "ccd", L.ID, plan)
    monkeypatch.setattr(provider, "trigger", lambda *_: {"id": 123})
    assert localization.cmd_launch_localization(args) == 2
    step = orch.state.get_step("ccd", L.ID)
    assert step.execution["id"] == args.execution_id
    assert step.execution["write_review"]["hash"] == args.review_hash
    assert not step.data.get("build_id")
    assert step.status in ("blocked", "in_flight")


def test_distribution_stale_hash_zero_writes(distribution_inputs, memory, monkeypatch, capsys):
    orch = make_orch("bug_bash", "distribute_tests")
    memory[0](orch)
    args = arguments("distribute-tests", "--apply", "--no-oof", "--approved-by", "reviewer")
    args.review_hash = W.review_hash(
        orch, "bug_bash", "distribute_tests", distribute.plan_distribution(args, orch))
    distribution_inputs["point_sets"][0]["points"][0].update(
        tester_id="bob-id", tester_upn="bob@example.com")
    monkeypatch.setattr(D, "set_assigned_to", lambda *a, **k: pytest.fail("stale write"))
    monkeypatch.setattr(D, "sync_point_testers", lambda *a, **k: pytest.fail("stale point write"))
    assert distribute.cmd_distribute_tests(args) == 1
    assert "review hash is stale" in json.loads(capsys.readouterr().out)["error"]
    assert not orch.state.get_step("bug_bash", "distribute_tests").execution
