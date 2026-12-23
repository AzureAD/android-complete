"""Release-agent tests — build_verify. Shared harness in tests/_harness.py."""
from tests._context import context as _context, invoke as _invoke, pipeline as _pipeline
from tests._harness import *  # noqa: F401,F403
from steps.build_verify import rc_report as report, _rc_report_rendering as rendering
import pytest


def _healthy_orchestrator():
    from steps.build_verify import orchestrator_health as OH

    return (
        {"id": 202, "tags": ["AuthenticatorBranch=release-2026-10-16",
                             "NextCommonVersion=1.0.0", "NextMsalVersion=2.0.0",
                             "NextBrokerVersion=3.0.0"]},
        [{"name": name, "state": "completed", "result": "succeeded"}
         for name in OH.CONFIG["required_stages"]]
        + [{"name": OH.CONFIG["park_stage"], "state": "pending", "result": None}],
    )


@pytest.mark.parametrize("triggering", [
    "malformed", {"result": "succeeded"},
    {"run": {"id": None}, "result": "succeeded"},
    {"run": {"id": True}, "result": "succeeded"},
    {"run": {"id": 0}, "result": "succeeded"},
    {"run": {"id": 101, "queueTime": 123}, "result": "succeeded"},
])
def test_checker_invalid_identity_or_payload_never_publishes_evidence(triggering):
    from copy import deepcopy
    from steps.build_verify import checker_fired as checker

    state = ReleaseState(release_id="2026-10", pipeline_runs={"checker": {"run_id": "old"}})
    before = deepcopy(state)
    result = checker.build(_context(state, inputs={"triggering": triggering}))
    assert result.kind == "blocked" and result.updates == ()
    assert state == before


@pytest.mark.parametrize("failed_first", [True, False])
def test_checker_partial_timeline_failure_is_not_misreported_as_not_triggered(failed_first):
    from dataclasses import replace
    from steps.build_verify import checker_fired as checker

    state = ReleaseState(release_id="2026-10")
    ctx = _context(state, inputs={})
    runs = [{"id": 101}, {"id": 102}]
    failed_id = 101 if failed_first else 102
    def timeline(_org, _project, run_id):
        return ((False, None, "AUTH: fixture denied") if run_id == failed_id
                else (True, [{"name": "Trigger Monthly Release", "type": "Job",
                              "result": "skipped"}], ""))
    ctx = replace(ctx, services=replace(ctx.services, pipelines=replace(
        ctx.services.pipelines, find_checker_runs=lambda *args: (True, runs, ""),
        get_timeline=timeline)))
    result = checker.build(ctx)
    assert result.kind == "blocked"
    assert "could not read checker run timelines" in result.reason
    assert "az login" in result.reason
    assert "doesn't appear to have been triggered" not in result.reason
    assert state.pipeline_runs == {}


@pytest.mark.parametrize("problem", [
    "missing_park", "duplicate_stage", "incomplete_required", "failed_park",
    "unknown_park", "pending_result", "missing_version", "duplicate_version", "bad_branch",
    "bad_id", "bad_tags", "bad_stages",
])
def test_orchestrator_invalid_evidence_cannot_reuse_old_versions_or_claim_park(problem):
    from copy import deepcopy
    from steps.build_verify import orchestrator_health as OH

    run, stages = _healthy_orchestrator()
    if problem == "missing_park":
        stages.pop()
    elif problem == "duplicate_stage":
        stages.append(deepcopy(stages[0]))
    elif problem == "incomplete_required":
        stages[0]["state"] = "inProgress"
    elif problem == "failed_park":
        stages[-1].update(state="completed", result="failed")
    elif problem == "unknown_park":
        stages[-1]["state"] = "inProgress"
    elif problem == "pending_result":
        stages[-1]["result"] = "failed"
    elif problem == "missing_version":
        run["tags"] = [tag for tag in run["tags"] if not tag.startswith("NextCommonVersion")]
    elif problem == "duplicate_version":
        run["tags"].append("NextCommonVersion=9.0.0")
    elif problem == "bad_branch":
        run["tags"][0] = "AuthenticatorBranch=release-2026-99-99"
    elif problem == "bad_id":
        run["id"] = None
    elif problem == "bad_tags":
        run["tags"] = [None]
    else:
        stages = [None]
    state = ReleaseState(release_id="2026-10", versions={"common": "old"},
                         pipeline_runs={"orchestrator": {"run_id": "old", "parked": True}})
    before = deepcopy(state)
    result = OH.build(_context(state, inputs={"run": run, "stages": stages}))
    assert result.kind == "blocked" and result.updates == ()
    assert state == before


@pytest.mark.parametrize("result", ["succeeded", "succeededWithIssues"])
def test_orchestrator_successfully_advanced_gate_is_not_claimed_still_parked(result):
    from steps.build_verify import orchestrator_health as OH
    from tests import _fixtures as mockctx

    run, stages = _healthy_orchestrator()
    stages[-1].update(state="completed", result=result)
    state = ReleaseState(release_id="2026-10")
    with mockctx.active({"run": run, "stages": stages}):
        out = _invoke(OH.build, state)
    assert out.kind == "done" and "already ran" in out.note
    assert state.pipeline_runs["orchestrator"]["parked"] is False
    assert state.versions["authenticator"] == "release/2026/10/16"


@pytest.mark.parametrize("function,payload", [
    ("find_checker_runs", None), ("find_checker_runs", {}),
    ("find_checker_runs", [{"id": 101, "queueTime": None}]),
    ("find_orchestrator_run", {}), ("find_orchestrator_run", [None]),
    ("find_orchestrator_run", [{"id": 202, "tags": [None]}]),
    ("get_timeline", {}), ("get_timeline", {"records": None}),
    ("get_timeline", {"records": [None]}),
])
def test_release_chain_provider_rejects_malformed_collections(monkeypatch, function, payload):
    from tools import pipelines as P

    monkeypatch.setattr(P, "_az_json", lambda *args: (True, payload, ""))
    method = getattr(P, function)
    args = ("ORG", "PROJ", 101) if function == "get_timeline" else ("ORG", "PROJ", 3155, "2026-10")
    ok, value, detail = method(*args)
    assert not ok and value is None and "malformed" in detail


def test_release_chain_discovery_keeps_month_filtering_and_newest_selection(monkeypatch):
    from tools import pipelines as P

    builds = [
        {"id": 101, "queueTime": "2026-10-16T08:00:00Z",
         "tags": ["AuthenticatorBranch=release-2026-10-16"]},
        {"id": 102, "queueTime": "2026-10-17T08:00:00Z",
         "tags": ["AuthenticatorBranch=release-2026-10-17"]},
        {"id": 103, "queueTime": "2026-11-01T08:00:00Z", "tags": None},
    ]
    monkeypatch.setattr(P, "_az_json", lambda *args: (True, builds, ""))
    ok, found, _ = P.find_orchestrator_run("ORG", "PROJ", 2828, "2026-10")
    assert ok and found["id"] == 102
    ok, found, _ = P.find_checker_runs("ORG", "PROJ", 3155, "2026-10")
    assert ok and [row["id"] for row in found] == [102, 101]


@pytest.mark.parametrize("missing_park", [False, True])
def test_phase2_audited_chain_persists_exact_source_outputs_without_framework(
        tmp_path, monkeypatch, capsys, missing_park):
    from copy import deepcopy
    from orchestrator import cli, environment as mocks
    from tools import pipelines as P

    run, stages = _healthy_orchestrator()
    if missing_park:
        stages.pop()
    monkeypatch.setattr(mocks, "load_step_defaults", lambda *_a, **_kw: {})
    monkeypatch.setattr(P, "find_checker_runs", lambda *args: (
        True, [{"id": 101, "queueTime": "2026-10-16T08:00:00Z"}], ""))
    monkeypatch.setattr(P, "get_timeline", lambda *args: (
        True, [{"name": "Trigger Monthly Release", "type": "Job", "result": "succeeded"}], ""))
    monkeypatch.setattr(P, "find_orchestrator_run", lambda *args: (True, run, ""))
    monkeypatch.setattr(P, "get_stages", lambda *args: (True, stages, ""))
    monkeypatch.setattr(P, "mrwp_run_ids", lambda *args: (
        False, None, "MRWP evidence deliberately unavailable in this focused audit", "fixture"))
    monkeypatch.setattr(P, "find_auth_ecs_build", lambda *args, **kw: (
        False, None, "Auth ECS evidence deliberately unavailable in this focused audit"))
    state = ReleaseState(release_id="2026-10", ccd="2026-10-16",
                         owner_email="owner@example.test", versions={"common": "old"})
    _active_phase(state, "build_verify")
    before = deepcopy(state)
    C.save_state(state, str(tmp_path), state.release_id)
    assert cli.main(["--runs-root", str(tmp_path), "next", "--release", state.release_id,
                     "--as-of", "2026-10-17", "--json"]) == 0
    capsys.readouterr()
    saved = C.load_state(str(tmp_path), state.release_id)
    assert saved.is_done("build_verify", "checker_fired")
    assert saved.pipeline_runs["checker"]["run_id"] == "101"
    assert saved.pipeline_runs["checker"]["when"] == "2026-10-16T08:00"
    assert saved.pipeline_runs["checker"]["resolved_at"]
    assert {key: value for key, value in saved.steps.items() if not key.startswith("build_verify.")} == before.steps
    assert saved.readiness_items == before.readiness_items
    assert saved.resources == saved.notification_deliveries == {}
    assert not saved.is_done("build_verify", "mrwp_ecs")
    if missing_park:
        assert saved.get_step("build_verify", "orchestrator_health").status == "blocked"
        assert "orchestrator" not in saved.pipeline_runs
        assert saved.versions == before.versions
    else:
        assert saved.is_done("build_verify", "orchestrator_health")
        assert saved.pipeline_runs["orchestrator"]["run_id"] == "202"
        assert saved.pipeline_runs["orchestrator"]["parked"] is True
        assert saved.versions == {
            "common": "1.0.0", "msal": "2.0.0", "broker": "3.0.0",
            "authenticator": "release/2026/10/16",
        }




def test_rerun_orchestrator_health_purges_stale_rc_and_broker_plan_cache(monkeypatch):
    """Unified `rerun` on `orchestrator_health` invalidates downstream RC + Phase 3 steps
    AND evicts cached `pipeline_runs.orchestrator`, `pipeline_runs.rcs`, `versions`, and
    `resources.broker_test_plan` so a fresh RC1 build never collides with a prior RC2 cache."""
    import tempfile
    from orchestrator import cli
    from orchestrator import cli_common as _C
    from orchestrator.state import StepState
    from tools import pipelines as P

    st = ReleaseState(
        release_id="2026-08",
        ccd="2026-08-26",
        ccd_source="confirmed",
        owner_email="owner@example.test",
        versions={"common": "9.9.9", "msal": "9.9.9", "broker": "9.9.9", "authenticator": "release/2026/08/26"},
        pipeline_runs={
            "checker": {"run_id": "100"},
            "orchestrator": {"run_id": "200", "parked": True},
            "rcs": [
                {"rc": 1, "ecs": {"run_id": "301"}},
                {"rc": 2, "ecs": {"run_id": "302"}, "local": {"run_id": "303"}, "auth": {"build": {"run_id": "402", "rc": 2}}},
            ],
        },
        resources={"broker_test_plan": {"status": "ready", "plan_id": 9001, "source": {"schema_version": 4}}},
    )
    orch_init = Orchestrator(CONFIG, st, step_defaults={})
    for p in orch_init.config["phases"]:
        if p["id"] in ("preflight", "ccd"):
            for s in p["steps"]:
                st.set_step(p["id"], s["id"], StepState(status="done"))
    for item in orch_init.gate.config["items"]:
        st.readiness_items[item["id"]] = {
            "status": "pass" if item["verify"] == "auto" else "attested",
            "at": "2026-08-20T00:00:00Z",
        }
    from orchestrator.m365_capabilities import binding
    st.readiness_items["m365_access"]["capability_binding"] = binding(st)
    for sid in ("checker_fired", "orchestrator_health", "mrwp_ecs", "mrwp_local", "auth_ecs"):
        st.set_step("build_verify", sid, StepState(status="done"))
    st.set_step("bug_bash", "clone_plans_broker", StepState(status="done", data={"plan_id": 9001}))

    # Pin a fresh orchestrator run 555 via `--param run_id=555`
    monkeypatch.setattr(P, "find_orchestrator_run", lambda org, proj, def_id, month, **kw: (
        True,
        {
            "id": int(kw["pinned_run_id"]),
            "tags": [
                "AuthenticatorBranch=release-2026-08-26",
                "NextCommonVersion=1.1.0",
                "NextMsalVersion=2.1.0",
                "NextBrokerVersion=3.1.0",
            ],
        } if kw.get("pinned_run_id") else None,
        "",
    ))
    monkeypatch.setattr(P, "get_stages", lambda *a, **kw: (True, [
        {"identifier": "ValidateBranchesAndVersions", "state": "completed", "result": "succeeded"},
        {"identifier": "BranchSetup", "state": "completed", "result": "succeeded"},
        {"identifier": "TriggerRC", "state": "completed", "result": "succeeded"},
        {"identifier": "RemoveRCTags", "state": "pending", "result": None},
    ], ""))

    with tempfile.TemporaryDirectory() as d:
        _C.save_state(st, d, "2026-08")
        rc = cli.main([
            "--config", CONFIG, "--runs-root", d,
            "rerun", "--release", "2026-08",
            "--phase", "build_verify", "--step", "orchestrator_health",
            "--reason", "fresh orchestrator build", "--param", "run_id=555",
        ])
        assert rc == 0
        again = _C.load_state(d, "2026-08")

    assert again.is_done("build_verify", "checker_fired")                  # untouched
    assert again.is_done("build_verify", "orchestrator_health")            # freshly re-evaluated!
    assert again.pipeline_runs["orchestrator"]["run_id"] == "555"
    assert "rcs" not in again.pipeline_runs                                # stale RC2 cache purged!
    assert "broker_test_plan" not in again.resources                       # stale Broker plan resource purged!
    assert again.versions["broker"] == "3.1.0"
    assert not again.is_done("build_verify", "mrwp_ecs")
    assert not again.is_done("build_verify", "mrwp_local")
    assert not again.is_done("build_verify", "auth_ecs")
    assert again.get_step("bug_bash", "clone_plans_broker").status == "pending"


def test_auth_ecs_param_build_id_overrides_step_defaults(monkeypatch):
    """Explicit `--param build_id=<id>` on `auth_ecs` wins over `step_defaults` and reads live build status."""
    from steps.build_verify import auth_ecs as AE
    from tools import pipelines as P

    st, orch = _bv_state({
        "build_verify.auth_ecs": {
            "auth_build": {
                "build_id": 189571744, "rc": 1, "version": "6.2611.7401",
                "status": "completed", "result": "partiallySucceeded",
            },
            "test_build": 190270697,
            "suites": {name: {"present": True, "passed": 10, "failed": 0, "total": 10} for name in P.AUTH_UI_SUITES},
        }
    })
    st.versions["authenticator"] = "release/2026/08/26"
    monkeypatch.setattr(P, "find_auth_ecs_build", lambda branch, **kw: (
        True,
        {
            "build_id": int(kw["build_id"]), "rc": 1, "version": "16.6.0-RC1-ecs",
            "build_number": "6.2612.1000-rc199999", "status": "inProgress", "result": None,
        },
        "",
    ))
    ctx = orch.context("build_verify", "auth_ecs", parameters={"build_id": "199999"})
    out = AE.build(ctx)
    assert out.kind == "in_progress"
    assert "199999" in out.note and "189571744" not in out.note


def test_find_orchestrator_run_rejects_distant_builds_outside_3day_window(monkeypatch):
    """`find_orchestrator_run` does not latch onto unrelated builds 4-14 days after `ccd`."""
    from tools import pipelines as P

    distant = {
        "id": 999,
        "queueTime": "2026-11-30T08:00:00Z",
        "tags": ["AuthenticatorBranch=release-2026-11-30"],
    }
    monkeypatch.setattr(P, "_az_json", lambda *a, **kw: (True, [distant], ""))
    ok, run, _ = P.find_orchestrator_run("ORG", "PROJ", 2828, "2026-11", ccd="2026-11-20")
    assert ok and run is None




def test_build_verify_mrwp_blocks_on_never_ran_stage():
    """An MRWP run with a skipped/pending stage blocks (aborted pipeline), with the
    recovery TSG + escalation in the reason."""
    st, orch = _bv_state({"build_verify.mrwp_ecs": {
        "mrwp_id": "555",
        "stages": [{"name": "Build", "state": "completed", "result": "succeeded"},
                   {"name": "UI Automation", "state": "pending", "result": None}]}})
    out = _bv_build(orch, st, "mrwp_ecs")
    assert out["kind"] == "blocked"
    assert "did NOT run to completion" in out["reason"] and "UI Automation" in out["reason"]
    assert "release-orchestrator-recovery" in out["reason"]        # TSG surfaced




def test_build_verify_checker_blocks_when_not_triggered():
    """checker_fired blocks when no run has a succeeded 'Trigger Monthly Release' job."""
    st, orch = _bv_state({"build_verify.checker_fired": {"triggering": None}})
    out = _bv_build(orch, st, "checker_fired")
    assert out["kind"] == "blocked" and "triggered the release" in out["reason"]




def test_find_auth_ecs_build_picks_highest_rc_ecs(monkeypatch):
    """Discovery keys off adAccountsVersion: newest ECS build of the HIGHEST RC iteration on
    the release working-branch; Local-flavor builds are ignored."""
    from tools import pipelines as P
    builds = [
        {"id": 10, "status": "completed", "result": "succeeded",
         "templateParameters": {"adAccountsVersion": "16.6.0-RC1-ecs"}},
        {"id": 11, "status": "completed", "result": "succeeded",
         "templateParameters": {"adAccountsVersion": "16.6.0-RC1-local-flights"}},
        {"id": 20, "status": "completed", "result": "partiallySucceeded",
         "templateParameters": {"adAccountsVersion": "16.6.0-RC2-ecs"}},
        {"id": 19, "status": "completed", "result": "succeeded",
         "templateParameters": {"adAccountsVersion": "16.6.0-RC2-ecs"}},
    ]
    seen = {}
    def fake_az(args, timeout):
        seen["args"] = args
        return (True, builds, "")
    monkeypatch.setattr(P, "_az_json", fake_az)
    ok, info, _ = P.find_auth_ecs_build("release/2026/08/28")
    assert ok and info["build_id"] == 20 and info["rc"] == 2       # highest RC, newest id
    assert info["result"] == "partiallySucceeded"
    # queried the WORKING branch ref for def 475778 in msazure/One
    assert "refs/heads/working-release/2026/08/28" in seen["args"]
    assert str(P.AUTH_BUILD_DEF) in seen["args"] and P.AUTH_PROJECT in seen["args"]


def test_find_auth_ecs_build_matches_live_release_versions(monkeypatch):
    from tools import pipelines as P
    builds = [
        {"id": 180488147, "status": "completed", "result": "partiallySucceeded",
         "templateParameters": {"adAccountsVersion": "16.6.0-RC1-local-flights"}},
        {"id": 180481190, "status": "completed", "result": "succeeded",
         "buildNumber": "6.2609.6056-rc180481190",
         "templateParameters": {"adAccountsVersion": "16.6.0-RC1-ecs"}},
        {"id": 180488148, "templateParameters": {"adAccountsVersion": "16.6.0"}},
        {"id": 180488149, "templateParameters": {}},
        {"id": 180488150,
         "templateParameters": {"adAccountsVersion": "16.6.0-RC2-ecs-extra"}},
    ]
    monkeypatch.setattr(P, "_az_json", lambda args, timeout: (True, builds, ""))
    ok, info, detail = P.find_auth_ecs_build("release/2026/09/10")
    assert ok and not detail
    assert info == {"build_id": 180481190, "rc": 1, "version": "16.6.0-RC1-ecs",
                    "build_number": "6.2609.6056-rc180481190",
                    "status": "completed", "result": "succeeded"}
    builds.remove(builds[1])
    ok, info, detail = P.find_auth_ecs_build("release/2026/09/10")
    assert ok and info is None and "no ECS release-candidate" in detail




def test_verify_auth_ecs_and_ui_done_when_both_suites_pass():
    st, orch = _bv_state({})
    out_build = _bv_build(orch, st, "auth_ecs")
    assert out_build["kind"] == "done" and "900010" in out_build["note"]
    assert st.pipeline_runs["rcs"][-1]["auth"]["build"]["run_id"] == "900010"
    assert st.pipeline_runs["rcs"][-1]["auth"]["test"] is None

    out_ui = _bv_build(orch, st, "auth_ecs_ui")
    assert out_ui["kind"] == "done" and "captured" in out_ui["note"] and "clears the 90% bar" in out_ui["note"]
    rc = st.pipeline_runs["rcs"][-1]
    assert rc["auth"]["verdict"] == "clean"
    assert rc["auth"]["build"]["run_id"] == "900010" and rc["auth"]["test"]["run_id"] == "900011"


def test_verify_auth_ecs_ui_captures_and_does_NOT_block_when_below_threshold():
    """auth_ecs_ui is a DATA-AVAILABILITY check: a sub-90% Firebase result is captured (verdict
    'attention' stashed) and the step is DONE — rc_report_gate enforces the >=90% threshold."""
    st, orch = _bv_state({
        "build_verify.auth_ecs": {
            "auth_build": {"build_id": 900010, "rc": 1, "version": "0.0.02468-rc-RC1-ecs",
                           "status": "completed", "result": "succeeded"},
        },
        "build_verify.auth_ecs_ui": {
            "test_build": 900011,
            "stages": [{"name": "Run standalone UIAutomator E2E tests", "state": "completed", "result": "failed"}],
            "suites": _auth_suites(82.76, 100.0),
        },
    })
    assert _bv_build(orch, st, "auth_ecs")["kind"] == "done"
    out = _bv_build(orch, st, "auth_ecs_ui")
    assert out["kind"] == "done" and "BELOW the 90% bar" in out["note"]
    assert st.pipeline_runs["rcs"][-1]["auth"]["verdict"] == "attention"


def test_verify_auth_ecs_ui_blocks_on_never_ran_stage_like_mrwp_local():
    """Like mrwp_local, an aborted Auth UI test pipeline with skipped/pending stages blocks."""
    st, orch = _bv_state({
        "build_verify.auth_ecs": {
            "auth_build": {"build_id": 900010, "rc": 1, "version": "0.0.02468-rc-RC1-ecs",
                           "status": "completed", "result": "succeeded"},
        },
        "build_verify.auth_ecs_ui": {
            "test_build": 900011,
            "stages": [
                {"name": "Validate post-build test configuration", "state": "completed", "result": "failed"},
                {"name": "Run app-module UI automation", "state": "completed", "result": "skipped"},
            ],
        },
    })
    assert _bv_build(orch, st, "auth_ecs")["kind"] == "done"
    out = _bv_build(orch, st, "auth_ecs_ui")
    assert out["kind"] == "blocked"
    assert "did NOT run to completion" in out["reason"]
    assert "Run app-module UI automation" in out["reason"]


def test_verify_auth_ecs_records_failed_build_without_blocking():
    """A completed-but-failed auth APK build is DATA (recorded, verdict 'attention', no test)
    and both auth_ecs + auth_ecs_ui complete so rc_report consolidates and holds."""
    st, orch = _bv_state({"build_verify.auth_ecs": {
        "auth_build": {"build_id": 900010, "rc": 1, "version": "0.0.02468-rc-RC1-ecs",
                       "status": "completed", "result": "failed"}}})
    out = _bv_build(orch, st, "auth_ecs")
    assert out["kind"] == "done" and "did not succeed" in out["note"]
    out_ui = _bv_build(orch, st, "auth_ecs_ui")
    assert out_ui["kind"] == "done" and "did not succeed" in out_ui["note"]
    auth = st.pipeline_runs["rcs"][-1]["auth"]
    assert auth["verdict"] == "attention" and auth["test"] is None


def test_verify_auth_ecs_ui_holds_when_test_not_run_yet(monkeypatch):
    from tools import pipelines as P
    monkeypatch.setattr(P, "find_auth_ui_test_build",
                        lambda bid, **k: (True, None, "no test yet"))
    st, orch = _bv_state({
        "build_verify.auth_ecs": {
            "auth_build": {"build_id": 900010, "rc": 1, "version": "0.0.02468-rc-RC1-ecs",
                           "status": "completed", "result": "succeeded"},
        },
        "build_verify.auth_ecs_ui": {},
    })
    assert _bv_build(orch, st, "auth_ecs")["kind"] == "done"
    out = _bv_build(orch, st, "auth_ecs_ui")
    assert out["kind"] == "in_progress" and "hasn't appeared yet" in out["note"]


def test_auth_suite_normalizer_and_pass_any_across_attempt_runs(monkeypatch):
    """Renamed ADO test runs ('Authenticator UIAutomator E2E Tests (Firebase, Attempt 1/2)') map
    to canonical suites and deduplicate retries via distinct_tests_pass_any."""
    from tools import pipelines as P

    runs_list = [
        {"id": 501, "name": "Authenticator UIAutomator E2E Tests (Firebase, Attempt 1)", "state": "Completed",
         "incompleteTests": 0, "build": {"id": 193129143},
         "totalTests": 2, "passedTests": 1, "notApplicableTests": 0},
        {"id": 502, "name": "Authenticator UIAutomator E2E Tests (Firebase, Attempt 2)", "state": "Completed",
         "incompleteTests": 0, "build": {"id": 193129143},
         "totalTests": 1, "passedTests": 1, "notApplicableTests": 0},
        {"id": 503, "name": "Authenticator Monthly UI Tests (Firebase, Attempt 1)", "state": "Completed",
         "incompleteTests": 0, "build": {"id": 193129143},
         "totalTests": 2, "passedTests": 2, "notApplicableTests": 0},
    ]
    by_id = {r["id"]: r for r in runs_list}
    results_by_run = {
        501: [{"id": 100001, "automatedTestName": "pkg.E2ETest#testOne", "testCaseTitle": "testOne", "outcome": "Passed"},
              {"id": 100002, "automatedTestName": "pkg.E2ETest#testFlaky", "testCaseTitle": "testFlaky", "outcome": "Failed"}],
        502: [{"id": 100001, "automatedTestName": "pkg.E2ETest#testFlaky", "testCaseTitle": "testFlaky", "outcome": "Passed"}],
        503: [{"id": 100001, "automatedTestName": "pkg.MonthlyTest#testA", "testCaseTitle": "testA", "outcome": "Passed"},
              {"id": 100002, "automatedTestName": "pkg.MonthlyTest#testB", "testCaseTitle": "testB", "outcome": "Passed"}],
    }
    monkeypatch.setattr(P, "_auth_test_source_build_id", lambda _bid, _t=120: 193115754)
    monkeypatch.setattr(P, "_test_runs", lambda _o, _p, _bid, _t=120: (True, runs_list, ""))
    monkeypatch.setattr(P, "_ado_rest_get", lambda url, _t=120: (
        True, by_id[int(url.split("/runs/")[1].split("?")[0])], ""
    ))
    monkeypatch.setattr(P, "_run_results", lambda _o, _p, rid, _t=120, **kw: (True, results_by_run[int(rid)], ""))

    ok, cap, det = P.collect_auth_ui_evidence(193129143, 193115754, 1)
    assert ok and not det
    assert cap["suites"]["Firebase Test Lab - UIAutomator E2E Tests"] == {
        "present": True, "passed": 2, "failed": 0, "total": 2, "pct": 100.0,
    }
    assert cap["suites"]["Firebase Test Lab - Monthly UI Tests"] == {
        "present": True, "passed": 2, "failed": 0, "total": 2, "pct": 100.0,
    }




def test_rc_email_includes_separate_auth_section():
    """The RC report renders an 'Authenticator ECS' section (its own gate), independent of
    the MRWP UI headline."""
    from steps.build_verify import _common as K
    st, _ = _bv_state({})
    _seed_rc_pipeline(st, {"total": 100, "passed": 100, "failed": 0},
                      {"total": 100, "passed": 100, "failed": 0})
    rc = st.pipeline_runs["rcs"][-1]
    _pipeline(K.stash_auth, st, rc["rc"], {
        "build": {"run_id": "900010", "rc": rc["rc"], "version": "0.0.02468-rc-RC1-ecs",
                  "complete": True, "result": "succeeded"},
        "test": _auth_test(_auth_suites(82.76, 97.0), rc=rc["rc"]),
        "verdict": "attention"})
    model = report.rc_report_model(_context(st))
    assert (model.get("auth") or {}).get("verdict") == "attention"
    gate, auth = report.rc_ui_gate(model), report.auth_report_gate(model)
    next_action = report.rc_next_action(model)
    html = rendering.rc_email_html(model, {"owner": "pedro"}, gate, auth, next_action)
    assert "Authenticator ECS" in html and "UIAutomator E2E" in html
    assert "UIAutomator E2E Tests" in html and "Monthly UI Tests" in html
    assert "test_1083_Scenario" in html and "monthly_scenario_97" in html
    assert "Source 1/84" in html and "Source 2/98" in html
    plain = rendering.rc_email_plain(model, {"owner": "pedro"}, gate, auth, next_action)
    assert "AUTHENTICATOR ECS" in plain and "each Firebase suite evaluated separately" in plain
    assert "UIAutomator E2E Tests" in plain and "Monthly UI Tests" in plain
    assert "test_1083_Scenario" in plain and "monthly_scenario_97" in plain




def test_rc_report_shows_three_result_legs_at_a_glance():
    """Subject, HTML and plain text keep ECS, Local and Authenticator results separate."""
    from steps.build_verify import _common as K
    st, _ = _bv_state({})
    # MRWP warn (94%), auth ECS below (E2E 82.76%) — two independent verdicts.
    _seed_rc_pipeline(st, {"total": 100, "passed": 94, "failed": 6},
                      {"total": 100, "passed": 100, "failed": 0})
    rc = st.pipeline_runs["rcs"][-1]
    _pipeline(K.stash_auth, st, rc["rc"], {
        "build": {"run_id": "900010", "rc": rc["rc"], "version": "0.0.02468-rc-RC1-ecs",
                  "complete": True, "result": "succeeded"},
        "test": _auth_test(_auth_suites(82.76, 100.0), rc=rc["rc"]),
        "verdict": "attention"})
    model = report.rc_report_model(_context(st))
    gate, auth = report.rc_ui_gate(model), report.auth_report_gate(model)
    next_action = report.rc_next_action(model)
    subj = rendering.rc_email_subject(model, gate, auth)
    assert "MRWP ECS: 94.0% pass" in subj and "MRWP Local: 100.0% pass" in subj
    assert "Auth ECS: HOLD" in subj and "MRWP UI:" not in subj
    html = rendering.rc_email_html(model, {"owner": "pedro"}, gate, auth, next_action)
    assert "MRWP ECS: 94.0% pass" in html and "MRWP Local: 100.0% pass" in html
    assert "Auth ECS: HOLD" in html and "MRWP UI:" not in html
    plain = rendering.rc_email_plain(model, {"owner": "pedro"}, gate, auth, next_action)
    assert "RESULTS (shown separately)" in plain
    assert "MRWP ECS: 94.0% pass" in plain and "MRWP Local: 100.0% pass" in plain
    assert "Authenticator ECS: HOLD" in plain
    # a clean auth leg flips only the auth surfaces, not the MRWP verdict
    _pipeline(K.stash_auth, st, rc["rc"], {
        "build": {"run_id": "900010", "rc": rc["rc"], "version": "0.0.02468-rc-RC1-ecs",
                  "complete": True, "result": "succeeded"},
        "test": _auth_test(_auth_suites(97.0, 100.0), rc=rc["rc"]),
        "verdict": "clean"})
    model = report.rc_report_model(_context(st))
    assert "Auth ECS: pass" in rendering.rc_email_subject(
        model, report.rc_ui_gate(model), report.auth_report_gate(model))




def test_build_verify_rc_report_notify_builds_summary_payload():
    """rc_report_notify composes the RC summary directly from state.pipeline_runs (no SharePoint upload)."""
    from orchestrator.outcomes import as_dict
    from steps.build_verify import _common as K
    import steps as _steps

    st = ReleaseState(release_id="2026-08", ccd="2026-08-26",
                      owner_email="dev@microsoft.com", owner_name="Dev")
    _pipeline(K.stash_checker, st, "1678599", "2026-08-13T06:00")
    _pipeline(K.stash_orchestrator, st, "1678611", parked=True)
    st.record_versions({"common": "24.6.0", "msal": "8.4.2", "broker": "16.5.0"})
    from tests._mrwp_evidence import snapshot, PROD
    ui = [(f"test_{i}_Foo", "Failed") for i in range(1, 103)]
    ui += [(f"test_{i}_pass", "Passed") for i in range(103, 166)]
    _pipeline(K.stash_mrwp, st, "ECS", snapshot(1678863, {
        PROD: ui, "sdk_UnitTests": [("unit", "Passed")],
        "sdk_InstrumentedTests": [("instrumented", "Failed")]}))
    _pipeline(K.stash_mrwp, st, "Local", snapshot(1678864, {PROD: ui}))
    _seed_auth(st)

    out = as_dict(_invoke(_steps.get_step("build_verify", "rc_report_notify").build, st))
    assert out["kind"] == "needs_skill" and out["tool"] == "workiq_send_email"
    assert "1678863" in out["payload"]["body"]
    assert out["record_as"] == "rc_report_notify" and out["outbound"] is True




def test_rc_ui_gate_and_run_links():
    """The Phase-2 UI gate is three-tier on the combined UI pass rate across BOTH MRWP
    providers: 100% → 'clean'; >=90% & <100% → 'warn' (non-blocking, investigate in
    parallel); <90% → 'attention' (blocking, with a failing-suite summary); no UI tests →
    'unavailable' and blocking. rc_run_links surfaces every evaluated run."""
    from steps.build_verify import _common as K

    def _model(ecs_ui, local_ui, ecs_suites=None):
        return {
            "release": "2026-08",
            "checker": {"fired": True, "run_id": 111},
            "orchestrator": {"found": True, "run_id": 222},
            "mrwp": {
                "ECS": {"run_id": 333, "failed_suites": ecs_suites or [],
                        "tests": {"count_basis": "distinct_tests_pass_any", "categories": {"ui": ecs_ui}}},
                "Local": {"run_id": 444, "failed_suites": [],
                          "tests": {"count_basis": "distinct_tests_pass_any", "categories": {"ui": local_ui}}}}}

    # 200/200 = 100% → clean (non-blocking)
    g0 = report.rc_ui_gate(_model({"total": 100, "passed": 100, "failed": 0},
                             {"total": 100, "passed": 100, "failed": 0}))
    assert g0["verdict"] == "clean" and g0["blocking"] is False and g0["pass_pct"] == 100.0

    # Both MRWP legs >= 90% (95% ECS, 90% Local) → warn (non-blocking)
    g = report.rc_ui_gate(_model({"total": 100, "passed": 95, "failed": 5},
                            {"total": 100, "passed": 90, "failed": 10}))
    assert g["verdict"] == "warn" and g["blocking"] is False
    assert g["pass_pct"] == 92.5 and g["ui_total"] == 200
    assert "in parallel" in g["detail"]

    # 100% ECS + 80% Local: pooled would be 90%, MUST block because Local < 90% separately!
    g_sep = report.rc_ui_gate(_model({"total": 100, "passed": 100, "failed": 0},
                                {"total": 100, "passed": 80, "failed": 20}))
    assert g_sep["verdict"] == "attention" and g_sep["blocking"] is True
    assert "MRWP Local (80.0%)" in g_sep["detail"]

    # 60% ECS + 100% Local → below the bar → attention (blocking), with the failing suite listed
    fail_model = _model({"total": 100, "passed": 60, "failed": 40},
                        {"total": 100, "passed": 100, "failed": 0},
                        ecs_suites=[{"name": "PROD MSAL - RC Broker (API 32)",
                                     "failed": 40, "total": 100, "category": "ui"}])
    g2 = report.rc_ui_gate(fail_model)
    assert g2["verdict"] == "attention" and g2["blocking"] is True and g2["pass_pct"] == 80.0
    assert "BELOW" in g2["detail"] and "PROD MSAL - RC Broker (API 32)" in g2["detail"]
    # The third exit requires explicit --override-threshold at rc_report_gate, never skipping the gate.
    assert "rerun --release" in g2["detail"]
    assert "cherry-pick-process-for-broker-libraries" in g2["detail"]
    assert "Owner decision" in g2["detail"] and "rc_report_gate" in g2["detail"]
    assert "--override-threshold" in g2["detail"]
    assert "Never skip the approval gate" in g2["detail"]

    # No UI tests anywhere is unavailable evidence, never a clean pass.
    g3 = report.rc_ui_gate({"mrwp": {"ECS": {"tests": {"categories": {}}},
                                "Local": {"tests": {"categories": {}}}}})
    assert g3["verdict"] == "unavailable" and g3["blocking"] is True
    assert g3["ui_total"] == 0 and "UI results" in g3["detail"]

    # every evaluated run becomes a durable link
    links = report.rc_run_links(fail_model)
    names = [l["name"] for l in links]
    assert names == ["Code Complete Checker run", "Release Orchestrator run",
                     "MRWP ECS run", "MRWP Local run"]
    assert all("buildId=" in l["url"] for l in links)




def test_rc_report_notifies_then_holds_for_human_gate(tmp_path):
    st = ReleaseState(release_id="2026-08", ccd="2026-08-26", owner_email="dev@microsoft.com")
    _ready_for_rc_report(st)
    _seed_rc_pipeline(st, {"total": 100, "passed": 95, "failed": 5},
                      {"total": 100, "passed": 95, "failed": 5})
    C.save_state(st, str(tmp_path), st.release_id)
    from orchestrator import cli
    assert cli.main([
        "--runs-root", str(tmp_path),
        "record-step", "--release", st.release_id,
        "--phase", "build_verify", "--step", "rc_report_notify",
        "--status", "pass", "--detail", "Sent RC summary",
    ]) == 0
    st = C.load_state(str(tmp_path), st.release_id)
    orch = Orchestrator(CONFIG, st, step_defaults={})
    report = orch.status_report()

    assert report["current_phase"] == "build_verify"
    assert report["current_step"] == "rc_report_gate"
    assert "build_verify.rc_report_gate" in report["pending_human"]
    assert not st.is_done("build_verify", "rc_report_gate")
    assert orch.approve_gate("Owner reviewed the RC summary; proceed to Bug Bash").kind == "ran"
    assert st.is_done("build_verify", "rc_report_gate")
    assert orch.current_phase_id() == "bug_bash"


def test_rc_report_gate_blocks_sub_90_leg_without_override_flag(tmp_path):
    """Normal `approve` at `rc_report_gate` is blocked when any of the 3 UI legs is < 90%,
    unless `--override-threshold` + non-empty `--comment` is supplied."""
    from steps.build_verify import _common as K
    from orchestrator import cli

    st = ReleaseState(release_id="2026-08", ccd="2026-08-26", owner_email="dev@microsoft.com")
    _ready_for_rc_report(st)
    _seed_rc_pipeline(st, {"total": 100, "passed": 99, "failed": 1},
                      {"total": 100, "passed": 95, "failed": 5})
    rc = K.latest_rc(_context(st))["rc"]
    _pipeline(K.stash_auth, st, rc, {
        "build": {"run_id": "900010", "rc": rc, "complete": True, "result": "succeeded"},
        "test": _auth_test(_auth_suites(22.0, 98.0), rc=rc),
        "verdict": "attention",
    })
    C.save_state(st, str(tmp_path), st.release_id)
    assert cli.main([
        "--runs-root", str(tmp_path),
        "record-step", "--release", st.release_id,
        "--phase", "build_verify", "--step", "rc_report_notify",
        "--status", "pass", "--detail", "Sent RC summary",
    ]) == 0

    st = C.load_state(str(tmp_path), st.release_id)
    orch = Orchestrator(CONFIG, st, step_defaults={})
    rep = orch.status_report()
    assert rep["owner_prompt"]["threshold_blocked"] is True
    assert any("UIAutomator E2E Tests" in x for x in rep["owner_prompt"]["below_threshold_legs"])

    # Standard approval MUST be rejected when Auth ECS UI E2E is 22% < 90%
    denied = orch.approve_gate("Looks ok")
    assert denied.kind == "idle" and "--override-threshold" in denied.message
    assert not st.is_done("build_verify", "rc_report_gate")

    # --override-threshold without comment is also rejected
    no_comment = orch.approve_gate("", override_threshold=True)
    assert no_comment.kind == "idle" and "non-empty `--comment`" in no_comment.message

    # Explicit override with justification succeeds and audits threshold_override=True
    ok_act = orch.approve_gate("Confirmed lab Key Vault Unauthorized outage", override_threshold=True)
    assert ok_act.kind == "ran"
    assert st.is_done("build_verify", "rc_report_gate")
    assert st.gate_decisions[-1]["threshold_override"] is True


def test_rc_report_gate_requires_override_when_leg_is_skipped_or_rcs_missing_in_prod(monkeypatch):
    """Skipping `auth_ecs_ui` (or empty `rcs` outside synthetic pytest positioning) cannot silently
    bypass `rc_report_gate` — it requires `--override-threshold --comment`."""
    from steps.build_verify import rc_report_gate

    st = ReleaseState(release_id="2026-08", ccd="2026-08-26", owner_email="dev@microsoft.com")
    _ready_for_rc_report(st)
    _seed_rc_pipeline(st, {"total": 100, "passed": 99, "failed": 1},
                      {"total": 100, "passed": 98, "failed": 2})
    st.set_step("build_verify", "rc_report_notify", StepState(status="done"))
    st.set_step("build_verify", "auth_ecs_ui", StepState(status="skipped", by="human", note="Firebase outage"))
    st.pipeline_runs["rcs"][-1]["auth"].pop("test", None)

    orch = Orchestrator(CONFIG, st, step_defaults={})
    denied = orch.approve_gate("Approving after skipping auth_ecs_ui")
    assert denied.kind == "idle"
    assert "--override-threshold" in denied.message and "auth_ecs_ui" in denied.message
    assert not st.is_done("build_verify", "rc_report_gate")

    ok_act = orch.approve_gate("Waived Firebase outage per release lead", override_threshold=True)
    assert ok_act.kind == "ran"
    assert st.is_done("build_verify", "rc_report_gate")
    assert st.gate_decisions[-1]["threshold_override"] is True

    # Outside PYTEST_CURRENT_TEST, empty `pipeline_runs.rcs` also requires override_threshold
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    empty_st = ReleaseState(release_id="2026-09", ccd="2026-09-09", owner_email="dev@microsoft.com")
    err_msg, _ = rc_report_gate.validate_gate_approval(empty_st, override_threshold=False, comment="ok")
    assert "without verified RC evidence" in err_msg
    err_ok, used_ov = rc_report_gate.validate_gate_approval(empty_st, override_threshold=True, comment="Emergency manual RC verification")
    assert err_ok == "" and used_ov is True


def test_rc_report_notify_includes_summary_and_pipeline_links():
    import steps as _steps
    from orchestrator.outcomes import as_dict
    st = ReleaseState(release_id="2026-08", ccd="2026-08-26",
                      owner_email="dev@microsoft.com", owner_name="Dev")
    _ready_for_rc_report(st)
    _seed_rc_pipeline(st, {"total": 100, "passed": 95, "failed": 5},
                      {"total": 100, "passed": 95, "failed": 5})

    out = as_dict(_invoke(_steps.get_step("build_verify", "rc_report_notify").build, st))

    assert out["kind"] == "needs_skill" and out["tool"] == "workiq_send_email"
    body = out["payload"]["body"]
    assert ("<b>Summary:</b> MRWP ECS: 95.0% pass (UI+Stress); MRWP Local: 95.0% pass (UI+Stress); "
            "Authenticator ECS: pass (97.0% lowest-suite pass).") in body
    assert "1678863" in body and "1678864" in body
    assert "Email" in out["summary"]
    assert out["record_as"] == "rc_report_notify" and out["outbound"] is True


def test_rc_report_notify_has_step_knowledge():
    from orchestrator import knowledge as kb

    k = kb.get_knowledge("build_verify", "rc_report_notify")

    assert k and "Email" in k["summary"]
    assert "RC verification report" in k["what"]


def test_rc_report_email_shows_retry_warning():
    """When a unit test recovered on retry, the RC report (plain + HTML) surfaces a retry
    warning that lists it (counted as passed but flagged)."""
    from tests._mrwp_evidence import current_rc, PROD
    st = ReleaseState(release_id="2026-08")
    st.pipeline_runs = {"rcs": [current_rc(ecs={
        PROD: [("test_100_UI", "Passed")],
        "sdk_UnitTests": [("testNullDrsMetadata", "Failed"), ("testNullDrsMetadata", "Passed")]})]}
    model = report.rc_report_model(_context(st))
    assert rendering.recovered_tests(model) == [
        "[ECS] sdk_UnitTests — testNullDrsMetadata (1 Failed, 1 Passed historical attempts; informational)"]
    gate, auth = report.rc_ui_gate(model), report.auth_report_gate(model)
    next_action = report.rc_next_action(model)
    plain = rendering.rc_email_plain(model, {}, gate, auth, next_action)
    html = rendering.rc_email_html(model, {}, gate, auth, next_action)
    assert "RETRY WARNING" in plain and "testNullDrsMetadata" in plain
    assert "Retry warning" in html and "testNullDrsMetadata" in html


def test_rc_report_all_renderers_show_every_failure_and_recovery(monkeypatch):
    from html import unescape
    from orchestrator.commands import rc_report as RR
    from tools import pipelines as P
    from tests.test_tools import _paged_test_api
    titles = [f"test_42_variant[{i:03}]<value>&" for i in range(55)]
    recovered = [f"recovered[{i:03}]<value>&" for i in range(35)]
    rows = {100 + i: [{"id": n + 1, "testCaseTitle": t, "outcome": "Failed"}
                      for n, t in enumerate(titles if i == 0 else [f"last_test_suite_{i}"])]
            for i in range(8)}
    rows[200] = [{"id": n + 1, "testCaseTitle": t, "outcome": "Failed"}
                 for n, t in enumerate(titles)]
    rows[300] = [{"id": n + 1, "testCaseTitle": t, "outcome": o}
                 for n, (t, o) in enumerate((t, o) for t in recovered for o in ("Passed", "Failed"))]
    rows[301] = rows[302] = rows[300]
    runs = [{"id": rid, "name": f"Suite {rid - 100} # first", "totalTests": len(r)}
            for rid, r in rows.items() if rid < 200]
    runs += [{"id": 200, "name": "Suite 0 # second", "totalTests": len(rows[200])},
             {"id": 300, "name": "sdk_UnitTests", "totalTests": len(rows[300])},
             {"id": 301, "name": "sdk_InstrumentedTests", "totalTests": len(rows[301])},
             {"id": 302, "name": "Recovered UI (API32)", "totalTests": len(rows[302])}]
    _paged_test_api(monkeypatch, runs, rows)
    ok, summary, detail = P.get_test_summary("O", "P", 1678863)
    assert ok, detail
    st = ReleaseState(release_id="2026-08")
    _seed_rc_pipeline(st, summary["categories"]["ui"], {"total": 100, "passed": 100, "failed": 0})
    rc = st.pipeline_runs["rcs"][-1]
    rc["ecs"]["tests"] = summary
    rc["ecs"]["run_id"] = summary["build_id"]
    rc["ecs"]["failed_suites"] = summary["failed_suites"]
    recovery_runs = [r for r in runs if r["id"] >= 300]
    _paged_test_api(monkeypatch, recovery_runs, {rid: rows[rid] for rid in (300, 301, 302)})
    ok, local, detail = P.get_test_summary("O", "P", 1678864)
    assert ok, detail
    rc["local"]["tests"] = local
    rc["local"]["run_id"] = local["build_id"]
    rc["local"]["failed_suites"] = local["failed_suites"]
    model = report.rc_report_model(_context(st))
    gate, auth = report.rc_ui_gate(model), report.auth_report_gate(model)
    html = rendering.rc_email_html(model, {}, gate, auth, report.rc_next_action(model))
    plain = rendering.rc_email_plain(model, {}, gate, auth, report.rc_next_action(model))
    for text in (unescape(html), plain, RR._format(model)):
        assert all(t in text for t in titles + recovered)
        assert all(f"last_test_suite_{i}" in text for i in range(1, 8))
        assert "distinct tests" in text and "Any Passed attempt wins" in text
        assert "All 55 unresolved failing titles" in text and "110 execution entries" in text
        assert "historical attempts; informational" in text and "Test runs: 100, 200" in text
        assert "[ECS] sdk_UnitTests" in text and "[Local] sdk_UnitTests" in text
        assert "[ECS] sdk_InstrumentedTests" in text and "[Local] Recovered UI (API32)" in text
        assert "210 recovered test(s)" in text
        assert "SUCCESS" in text
        assert "more" not in text
    assert "&lt;value&gt;&amp;" in html and "<value>" not in html


def test_rc_report_stale_raw_counts_require_refresh_not_relabeling():
    from orchestrator.commands import rc_report as RR
    st = ReleaseState(release_id="2026-08")
    _seed_rc_pipeline(st, {"total": 100, "passed": 20, "failed": 80},
                      {"total": 100, "passed": 100, "failed": 0})
    st.pipeline_runs["rcs"][-1]["ecs"]["failed_suites"] = [
        {"name": "UI", "total": 100, "failed": 80, "tests": [f"legacy_{i}" for i in range(45)]}]
    st.pipeline_runs["rcs"][-1]["ecs"]["tests"]["count_basis"] = "result_entries"
    model = report.rc_report_model(_context(st))
    gate, auth = report.rc_ui_gate(model), report.auth_report_gate(model)
    assert gate["verdict"] == "unavailable" and gate["blocking"]
    assert not report.report_readiness(model)["ready"]
    for text in (rendering.rc_email_html(model, {}, gate, auth, ""),
                 rendering.rc_email_plain(model, {}, gate, auth, ""), RR._format(model)):
        assert "legacy_44" not in text and "refresh verification" in text
        assert "20/100 passed" not in text
        assert "more" not in text


def test_rc_report_suite_note_explains_reconciled_failures():
    note = rendering.suite_failure_note({
        "category": "ui", "count_basis": "distinct_tests_pass_any", "failed": 1,
        "tests": ["aborted"], "result_entries": 3})
    assert "All 1 unresolved failing titles" in note and "3 execution entries" in note
    assert "none ever passed" in note




def test_rc_model_shape_agrees_across_live_and_state_paths():
    """H1 guard: the live builder (pipelines.release_report → assemble_rc_model) and the
    state builder (steps.build_verify.rc_report.rc_report_model → assemble_rc_model) produce the SAME
    top-level model shape, so the gate/email/diagnostic never drift."""
    from tools import pipelines as P
    from steps.build_verify import _common as K
    # a canonical assembled model has exactly these top-level keys
    m = P.assemble_rc_model("2026-08", {"fired": True, "run_id": 1},
                            {"found": True, "healthy": True, "run_id": 2, "versions": {}},
                            {"ECS": {"run_id": 3, "complete": True}}, rc=1, id_source="tags")
    assert set(m) == {"release", "checker", "orchestrator", "mrwp", "problems", "rc", "mrwp_id_source"}
    # the state path yields the same core keys (no id_source — that's live-only)
    st = ReleaseState(release_id="2026-08")
    _seed_rc_pipeline(st, {"total": 10, "passed": 10, "failed": 0},
                      {"total": 10, "passed": 10, "failed": 0})
    sm = report.rc_report_model(_context(st))
    assert {"release", "checker", "orchestrator", "mrwp", "problems", "rc"} <= set(sm)
    assert sm["rc"] == 1 and sm["problems"] == []
    # a never-ran MRWP snapshot yields the SAME problem string the live path derives
    st2 = ReleaseState(release_id="2026-08")
    from steps.build_verify import _common as K2
    _pipeline(K2.stash_mrwp, st2, "ECS", {"run_id": "9", "complete": False, "never_ran": ["UI Automation"]})
    pm = report.rc_report_model(_context(st2))
    assert any("did NOT run to completion" in p and "UI Automation" in p for p in pm["problems"])




def test_rc_report_aggregates_and_formats():
    """release_report composes the helpers into one model, and the rc-report formatter
    renders the chain + test breakdown. Helpers are monkeypatched so it's offline."""
    from tools import pipelines as P
    from orchestrator.commands import rc_report as RR
    orig = {n: getattr(P, n) for n in
            ("find_checker_runs", "get_timeline", "find_orchestrator_run", "get_stages",
             "mrwp_run_ids", "get_test_summary", "get_failed_tests")}
    try:
        suites = [
            {"name": "PROD MSAL - RC Broker (API 32)", "failed": 2, "total": 44,
             "count_basis": P.MRWP_COUNT_BASIS, "tests": ["test_1_Foo", "test_2_Bar"]}]
        def no_refetch(*a, **k):
            raise AssertionError("Summary and details must use the same acquisition")
        P.get_failed_tests = no_refetch
        P.find_checker_runs = lambda *a, **k: (True, [{"id": 10, "queueTime": "2026-08-13T06:00:00Z"}], "")
        P.get_timeline = lambda *a, **k: (True, [{"type": "Job", "name": "Trigger Monthly Release",
                                                  "result": "succeeded"}], "")
        P.find_orchestrator_run = lambda *a, **k: (True, {"id": 20, "tags": [
            "AuthenticatorBranch=release-2026-08-13", "NextCommonVersion=24.6.0",
            "NextMsalVersion=8.4.2", "NextBrokerVersion=16.5.0"]}, "")

        def _stages(org, project, bid, timeout=90):
            if bid == 20:   # orchestrator: pre-gate green, parked
                return (True, [
                    {"name": "Validate Branch and Versions availability", "state": "completed", "result": "succeeded"},
                    {"name": "Create Release Branches", "state": "completed", "result": "succeeded"},
                    {"name": "Trigger RC Testing", "state": "completed", "result": "succeeded"},
                    {"name": "Remove RC Tags", "state": "pending", "result": None}], "")
            return (True, [{"name": "Build", "state": "completed", "result": "succeeded"},
                           {"name": "UI Automation", "state": "completed", "result": "failed"}], "")
        P.get_stages = _stages
        P.mrwp_run_ids = lambda *a, **k: (True, {"ECS": 111, "Local": 222, "rc": 2}, "", "tags")
        P.get_test_summary = lambda org, project, bid, timeout=90: (
            True, {"total": 100, "passed": 96, "failed": 4, "count_basis": P.MRWP_COUNT_BASIS,
                   "failed_suites": suites,
                   "runs": [{"name": "UI", "total": 20, "passed": 16, "failed": 4}]}, "")

        m = P.release_report("O", "P", "2026-08")
        assert m["checker"]["fired"] and m["checker"]["run_id"] == 10
        assert m["orchestrator"]["healthy"] and m["orchestrator"]["parked"]
        assert m["orchestrator"]["versions"]["Common"] == "24.6.0"
        assert m["mrwp"]["ECS"]["complete"] and m["mrwp"]["Local"]["complete"]
        assert m["mrwp"]["ECS"]["failed_stages"] == ["UI Automation"]
        assert m["mrwp"]["ECS"]["failed_suites"][0]["tests"] == ["test_1_Foo", "test_2_Bar"]
        assert m["rc"] == 2                             # authoritative RC iteration flows into the model
        assert m["problems"] == []                      # red stages/tests don't add problems
        text = RR._format(m)
        assert "RC Pipeline Status" in text and "parked at 'Remove RC Tags'" in text
        assert "MRWP ECS" in text and "MRWP Local" in text
        assert "test_1_Foo" in text                     # individual failing tests listed
        assert "triaged in bug bash" not in text        # the dismissive line was removed
    finally:
        for n, f in orig.items():
            setattr(P, n, f)




def test_rc_report_flags_never_ran_stage_as_problem():
    """A never-ran MRWP stage becomes a reported problem (the report surfaces it even
    though the report itself never gates)."""
    from tools import pipelines as P
    orig = {n: getattr(P, n) for n in
            ("find_checker_runs", "get_timeline", "find_orchestrator_run", "get_stages",
             "mrwp_run_ids", "get_test_summary")}
    try:
        P.find_checker_runs = lambda *a, **k: (True, [{"id": 10, "queueTime": "t"}], "")
        P.get_timeline = lambda *a, **k: (True, [{"type": "Job", "name": "Trigger Monthly Release", "result": "succeeded"}], "")
        P.find_orchestrator_run = lambda *a, **k: (True, {"id": 20, "tags": []}, "")
        P.get_stages = lambda org, project, bid, timeout=90: (
            (True, [{"name": "Validate Branch and Versions availability", "state": "completed", "result": "succeeded"},
                    {"name": "Create Release Branches", "state": "completed", "result": "succeeded"},
                    {"name": "Trigger RC Testing", "state": "completed", "result": "succeeded"}], "")
            if bid == 20 else
            (True, [{"name": "Build", "state": "completed", "result": "succeeded"},
                    {"name": "UI Automation", "state": "pending", "result": None}], ""))
        P.mrwp_run_ids = lambda *a, **k: (True, {"ECS": 111, "Local": 222}, "", "logs")
        P.get_test_summary = lambda *a, **k: (False, None, "no tests")
        m = P.release_report("O", "P", "2026-08")
        assert not m["mrwp"]["ECS"]["complete"]
        assert any("did NOT run to completion" in p for p in m["problems"])
    finally:
        for n, f in orig.items():
            setattr(P, n, f)




def test_mrwp_run_ids_picks_newest_rc_iteration():
    """The orchestrator tags each RC iteration's MRWP runs as RC<N>-ECS / RC<N>-Local. A
    re-trigger adds a higher-numbered set; mrwp_run_ids must return the CURRENT (highest N)
    RC's ids + that rc number — regardless of build-id ordering."""
    from tools import pipelines as P
    run = {"id": 20, "tags": ["RC1-ECS=1678863", "RC1-Local=1678864",
                              "RC2-ECS=1679999", "RC2-Local=1679000"]}
    ok, ids, _, source = P.mrwp_run_ids("O", "P", run)
    assert ok and source == "tags"
    assert ids["ECS"] == "1679999" and ids["Local"] == "1679000" and ids["rc"] == 2
    # single RC iteration works
    ok2, ids2, _, _ = P.mrwp_run_ids("O", "P", {"id": 1, "tags": ["RC1-ECS=5", "RC1-Local=6"]})
    assert ok2 and ids2 == {"ECS": "5", "Local": "6", "rc": 1}
    # an incomplete RC (only one provider tagged yet) is ignored in favor of a complete lower RC
    run3 = {"id": 3, "tags": ["RC1-ECS=100", "RC1-Local=101", "RC2-ECS=200"]}
    ok3, ids3, _, _ = P.mrwp_run_ids("O", "P", run3)
    assert ok3 and ids3["rc"] == 1 and ids3["ECS"] == "100"




def test_stash_mrwp_uses_authoritative_rc_number():
    """stash_mrwp with an explicit rc merges ECS+Local into the entry with THAT number
    (mirroring the pipeline), and a higher rc appends a new entry — regardless of order."""
    from steps.build_verify import _common as K
    st = ReleaseState(release_id="2026-08")
    # RC1: ECS then Local -> one entry rc=1 with both providers
    _pipeline(K.stash_mrwp, st, "ECS", {"run_id": "100"}, rc=1)
    _pipeline(K.stash_mrwp, st, "Local", {"run_id": "101"}, rc=1)
    rcs = st.pipeline_runs["rcs"]
    assert len(rcs) == 1 and rcs[0]["rc"] == 1
    assert rcs[0]["ecs"]["run_id"] == "100" and rcs[0]["local"]["run_id"] == "101"
    # RC2 (re-trigger, authoritative) -> a second entry rc=2
    _pipeline(K.stash_mrwp, st, "ECS", {"run_id": "200"}, rc=2)
    rcs = st.pipeline_runs["rcs"]
    assert len(rcs) == 2 and rcs[-1]["rc"] == 2 and rcs[-1]["ecs"]["run_id"] == "200"
    # authoritative numbering is preserved even if the pipeline SKIPS a number (RC1 -> RC4)
    st2 = ReleaseState(release_id="2026-09")
    _pipeline(K.stash_mrwp, st2, "ECS", {"run_id": "1"}, rc=1)
    _pipeline(K.stash_mrwp, st2, "ECS", {"run_id": "4"}, rc=4)
    assert [e["rc"] for e in st2.pipeline_runs["rcs"]] == [1, 4]




def test_stash_mrwp_falls_back_to_local_counter_without_rc():
    """With rc=None (mock id / log fallback), a changed run_id rolls forward to the next
    local rc number (unchanged legacy behavior)."""
    from steps.build_verify import _common as K
    st = ReleaseState(release_id="2026-08")
    _pipeline(K.stash_mrwp, st, "ECS", {"run_id": "100"})
    _pipeline(K.stash_mrwp, st, "Local", {"run_id": "101"})           # same rc (no run_id change for local)
    assert [e["rc"] for e in st.pipeline_runs["rcs"]] == [1]
    _pipeline(K.stash_mrwp, st, "ECS", {"run_id": "200"})             # ECS run_id changed -> new rc
    assert [e["rc"] for e in st.pipeline_runs["rcs"]] == [1, 2]




def test_release_drainer_is_single_canonical_automation():
    """`config/automations.yaml` defines only the unified `release-drainer` (`07:00-19:00/2h`);
    phase steps run directly through the state machine without per-phase pollers."""
    from orchestrator import automations as A
    assert A.validate(CONFIG) == []
    plan = A.plan(
        CONFIG,
        "2026-08",
        "2026-08-26",
        owner_timezone="America/Los_Angeles",
        scheduler_timezone="America/Los_Angeles",
    )
    assert [a["slug"] for a in plan["automations"]] == ["release-drainer"]
    drainer = plan["automations"][0]
    assert drainer["schedule"] == "cron: 0 7-19/2 * * *"
    assert drainer["cleanup_when"] == "release_done"




def test_stash_mrwp_appends_new_rc_on_id_change():
    """stash_mrwp merges ecs+local into ONE rc entry, and appends a NEW rc iteration only
    when a provider's run id changes (RC Testing re-triggered). Latest = rcs[-1]."""
    from steps.build_verify import _common as K
    st = ReleaseState(release_id="2026-08")
    ecs1 = {"run_id": "900001", "complete": True, "tests": {"categories": {"ui": {"total": 10, "passed": 9, "failed": 1}}}}
    _pipeline(K.stash_mrwp, st, "ECS", ecs1)
    _pipeline(K.stash_mrwp, st, "Local", {"run_id": "900002", "complete": True})
    assert len(st.pipeline_runs["rcs"]) == 1                      # both merged into rc 1
    assert K.latest_rc(_context(st))["rc"] == 1
    # re-resolving the SAME ecs id updates in place — no new rc
    _pipeline(K.stash_mrwp, st, "ECS", ecs1)
    assert len(st.pipeline_runs["rcs"]) == 1
    # a NEW ecs id → RC re-triggered → append rc 2
    _pipeline(K.stash_mrwp, st, "ECS", {"run_id": "910001", "complete": True})
    _pipeline(K.stash_mrwp, st, "Local", {"run_id": "910002", "complete": True})
    rcs = st.pipeline_runs["rcs"]
    assert [r["rc"] for r in rcs] == [1, 2]
    assert K.latest_rc(_context(st))["ecs"]["run_id"] == "910001"          # latest = last




def test_ui_test_status_blocks_without_rc_runs():
    import steps as _steps
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    st = _uts_state(plan_id="900")     # plan present, but no pipeline_runs
    with mockctx.active({}):
        out = as_dict(_invoke(_steps.get_step("bug_bash", "ui_test_status").build, st))
    assert out["kind"] == "blocked" and "current RC not identified" in out["reason"]




def test_orchestrator_health_populates_state_versions():
    """Phase 2 orchestrator_health fills state.versions from the run tags — common/msal/broker
    from Next*Version and authenticator as the release branch from AuthenticatorBranch."""
    from tests import _fixtures as mockctx
    from steps.build_verify import orchestrator_health as OH
    st = ReleaseState(release_id="2026-08")
    run = {"id": 777, "tags": ["AuthenticatorBranch=release-2026-08-22",
                               "NextCommonVersion=24.6.0", "NextMsalVersion=8.4.2",
                               "NextBrokerVersion=16.5.0"]}
    stages = [{"name": n, "state": "completed", "result": "succeeded"}
              for n in OH.CONFIG["required_stages"]]
    stages.append({"name": OH.CONFIG["park_stage"], "state": "pending", "result": None})
    with mockctx.active({"run": run, "stages": stages}):
        _invoke(OH.build, st)
    assert st.versions == {"common": "24.6.0", "msal": "8.4.2", "broker": "16.5.0",
                           "authenticator": "release/2026/08/22"}




# ======================= telemetry_verify + wiki_payload (new steps) =======================

def test_telemetry_verify_queries_kusto_directly_via_agency_mcp(monkeypatch):
    """build() resolves the bug-bash version and executes the checklist Kusto query directly
    in Python via Copilot Agency (`agency.exe mcp kusto`), returning Done (>0) or Blocked (0)."""
    from orchestrator import agency_mcp as A
    from tests import _fixtures as mockctx
    from steps.build_verify import telemetry_verify as TV

    captured = {}

    def fake_kusto(cluster, db, q, **_kw):
        captured.update(cluster=cluster, db=db, query=q)
        return [{"Count": 14}]

    monkeypatch.setattr(A, "query_kusto", fake_kusto)
    st = ReleaseState(release_id="2026-08")
    with mockctx.active({"version": "6.2608.5658"}):
        out = _invoke(TV.build, st, services_override=True) if False else TV.build(
            Orchestrator(CONFIG, st, step_defaults={"build_verify.telemetry_verify": {"version": "6.2608.5658"}})
            .context("build_verify", "telemetry_verify")
        )
    assert out.kind == "done" and "14 row(s)" in out.note
    assert captured["cluster"].startswith("https://") and captured["db"]
    assert 'AppInfo_Version == "6.2608.5658"' in captured["query"] and "loadaccountsoperations" in captured["query"]
    assert captured["query"].rstrip().endswith("| count")

    monkeypatch.setattr(A, "query_kusto", lambda *_a, **_kw: [{"Count": 0}])
    out_zero = TV.build(
        Orchestrator(CONFIG, st, step_defaults={"build_verify.telemetry_verify": {"version": "6.2608.5658"}})
        .context("build_verify", "telemetry_verify")
    )
    assert out_zero.kind == "blocked" and "Android Core Team" in out_zero.reason




def test_telemetry_verify_blocks_without_version():
    """No current verified ECS APK on state means there is nothing reliable to query."""
    from steps.build_verify import telemetry_verify as TV
    st = ReleaseState(release_id="2026-08")               # no versions.authenticator
    out = _invoke(TV.build, st)
    assert out.kind == "blocked" and "run auth_ecs first" in out.reason


def test_telemetry_uses_captured_ecs_apk_not_release_app(monkeypatch):
    from tools import pipelines as P
    from steps.build_verify import telemetry_verify as TV
    from steps.build_verify._common import latest_rc

    def unexpected_lookup(*args, **kwargs):
        raise AssertionError("Telemetry must reuse the captured APK, not rediscover a build")

    monkeypatch.setattr(P, "find_auth_release_build", unexpected_lookup)
    monkeypatch.setattr(P, "find_final_auth_build", unexpected_lookup)
    monkeypatch.setattr(P, "find_auth_ecs_build", unexpected_lookup)
    st, orch = _bv_state({"build_verify.auth_ecs": {
        "auth_build": {"build_id": 180481190, "rc": 1, "version": "16.6.0-RC1-ecs",
                       "build_number": "6.2609.6056-rc180481190",
                       "status": "completed", "result": "succeeded"},
        "test_build": 180491310, "suites": _auth_suites(82.76, 100.0)}})
    assert _bv_build(orch, st, "auth_ecs")["kind"] == "done"
    assert latest_rc(_context(st))["auth"]["build"]["build_number"] == "6.2609.6056-rc180481190"
    from orchestrator import agency_mcp as A
    seen_queries = []
    monkeypatch.setattr(A, "query_kusto", lambda _c, _d, q, **_kw: (seen_queries.append(q) or [{"Count": 9}]))
    out = TV.build(Orchestrator(CONFIG, st, step_defaults={}).context("build_verify", "telemetry_verify"))
    assert out.kind == "done" and "6.2609.6056" in out.note
    assert seen_queries and 'AppInfo_Version == "6.2609.6056"' in seen_queries[-1]
    assert "16.6.0" not in seen_queries[-1]

    build = st.pipeline_runs["rcs"][-1]["auth"]["build"]
    for number in (None, "16.6.0-RC1-ecs", "6.2609.6056-rc999", "20260910.5"):
        build["build_number"] = number
        assert _invoke(TV.build, st).kind == "blocked"
    build["build_number"] = "6.2609.6056-rc180481190"
    build["result"] = "failed"
    assert _invoke(TV.build, st).kind == "blocked"
    build["result"] = "succeeded"
    st.pipeline_runs["rcs"].append({"rc": 2})
    assert _invoke(TV.build, st).kind == "blocked"  # Never reuse an older RC's telemetry version.




def test_record_telemetry_pass_and_attention():
    """record-telemetry: rows>0 → step done; rows==0 → attention (blocked) with the
    Android Core Team heads-up in the detail."""
    import tempfile as _tf
    from orchestrator.commands import telemetry_cmd as TC
    with _tf.TemporaryDirectory() as d:
        rid = "2026-08"
        _stub_build_defs("pass")
        st = ReleaseState(release_id=rid, ccd="2026-08-26", owner_email="dev@microsoft.com")
        _active_step(st, "build_verify", "telemetry_verify")
        orch = Orchestrator(CONFIG, st)
        C = __import__("orchestrator.cli_common", fromlist=["x"])
        from steps.build_verify._common import stash_auth
        _pipeline(stash_auth, st, 1, {
            "build": {"run_id": "180481190", "build_number": "6.2609.6056-rc180481190",
                      "complete": True, "result": "succeeded"},
            "test": {"run_id": "180491310"},
        })
        C.save_state(st, d, rid)

        class A:
            runs_root = d; release = rid; config = CONFIG; as_of = None; version = "6.2609.6056"
            build_id = "180481190"
            rows = "5"
        assert TC.cmd_record_telemetry(A) == 0
        assert C.load_state(d, rid).is_done("build_verify", "telemetry_verify")
        recorded = C.load_state(d, rid).get_step("build_verify", "telemetry_verify")
        assert recorded.data["rows"] == 5 and recorded.data["version"] == A.version
        assert recorded.data["source"]["build_id"] == A.build_id
        assert recorded.data["source"]["pipeline_id"] == 475778
        assert recorded.data["source"]["ui_test_build_id"] == "180491310"
        assert recorded.data["source"]["version_source"].startswith("ADO buildNumber")
        assert recorded.data["query"] and recorded.data["cluster_uri"] and recorded.data["database"]
        assert recorded.data["checked_at"] and recorded.links

        for field, bad in (("version", "16.6.0-RC1-ecs"), ("build_id", "999"), ("rows", "-1")):
            before = C.load_state(d, rid).steps
            original = getattr(A, field)
            setattr(A, field, bad)
            assert TC.cmd_record_telemetry(A) == 1
            assert C.load_state(d, rid).steps == before
            setattr(A, field, original)

        # zero rows → attention
        A.rows = "0"
        assert TC.cmd_record_telemetry(A) == 2
        s2 = C.load_state(d, rid)
        step = s2.get_step("build_verify", "telemetry_verify")
        assert step.status == "blocked" and "Android Core Team" in step.note
        assert step.data["rows"] == 0 and step.data["source"]["build_id"] == A.build_id


def test_find_orchestrator_run_discovers_stage1_failed_untagged_build_and_prefers_newer_rerun(monkeypatch):
    """A Stage-1-failed Release Orchestrator build lacks `AuthenticatorBranch=*` tags, but
    carries `templateParameters.authenticatorReleaseBranch` at queue time and is linked via
    the checker's `ReleaseOrchestratorRunId` tag — resolved in ONE `build list` call."""
    from tools import pipelines as P

    az_calls = []
    stage1_failed = {
        "id": 1730431,
        "queueTime": "2026-11-28T06:03:09Z",
        "tags": [
            "NextMsalVersion=0.045.3323",
            "NextBrokerVersion=0.045.3323",
            "NextCommonVersion=0.045.3323",
        ],
        "templateParameters": {
            "authenticatorReleaseBranch": "release/2026/11/28",
        },
    }
    debug_run = {
        "id": 1730500,
        "queueTime": "2026-11-28T08:00:00Z",
        "tags": [],
        "templateParameters": {"authenticatorReleaseBranch": "test/release/2026/11/28"},
    }
    earlier_release = {
        "id": 1716068,
        "queueTime": "2026-11-05T06:04:11Z",
        "tags": ["AuthenticatorBranch=release-2026-11-05"],
        "templateParameters": {"authenticatorReleaseBranch": "release/2026/11/05"},
    }

    def fake_az(args, timeout=60):
        az_calls.append(args)
        return (True, [debug_run, stage1_failed, earlier_release], "")

    monkeypatch.setattr(P, "_az_json", fake_az)
    ok, run, detail = P.find_orchestrator_run(
        "ORG", "PROJ", 2828, "2026-11", ccd="2026-11-27", orchestrator_run_id="1730431",
    )
    assert ok and run is not None and run["id"] == 1730431 and detail == ""
    assert len(az_calls) == 1  # single `build list` call — no extra `build show`

    # Manual re-trigger after fixing Stage 1 supersedes the older failed run automatically.
    manual_rerun = {
        "id": 1730999,
        "queueTime": "2026-11-28T15:00:00Z",
        "tags": ["AuthenticatorBranch=release-2026-11-28"],
        "templateParameters": {"authenticatorReleaseBranch": "release/2026/11/28"},
    }
    monkeypatch.setattr(P, "_az_json", lambda args, timeout=60: (True, [manual_rerun, stage1_failed], ""))
    ok2, run2, _ = P.find_orchestrator_run(
        "ORG", "PROJ", 2828, "2026-11", ccd="2026-11-27", orchestrator_run_id="1730431",
    )
    assert ok2 and run2 is not None and run2["id"] == 1730999


def test_checker_stashes_orchestrator_run_id_and_orchestrator_health_reports_stage1_failure(monkeypatch):
    """End-to-end: checker_fired captures `ReleaseOrchestratorRunId`, and orchestrator_health
    surfaces the Stage 1 failure + build link rather than 'No Release Orchestrator run found'."""
    from steps.build_verify import checker_fired as CF, orchestrator_health as OH
    from tools import pipelines as P

    st = ReleaseState(release_id="2026-11", ccd="2026-11-27", timezone="America/Los_Angeles")
    checker_run = {
        "id": 1730418,
        "queueTime": "2026-11-28T06:00:11Z",
        "tags": [
            "ReleaseOrchestratorPipelineId=2828",
            "ReleaseOrchestratorRunId=1730431",
            "authenticatorReleaseBranch=release/2026/11/28",
        ],
    }
    monkeypatch.setattr(P, "find_checker_runs", lambda *a, **kw: (True, [checker_run], ""))
    monkeypatch.setattr(P, "get_timeline", lambda *a, **kw: (True, [
        {"type": "Job", "identifier": "TriggerMonthlyRelease",
         "name": "Trigger Monthly Release", "result": "succeeded"},
    ], ""))
    out_cf = _invoke(CF.build, st)
    assert out_cf.kind == "done"
    assert st.pipeline_runs["checker"]["run_id"] == "1730418"
    assert st.pipeline_runs["checker"]["orchestrator_run_id"] == "1730431"

    captured_kwargs = {}

    def fake_find(*args, **kwargs):
        captured_kwargs.update(kwargs)
        return (True, {
            "id": 1730431,
            "queueTime": "2026-11-28T06:03:09Z",
            "tags": ["NextCommonVersion=0.045.3323"],
            "templateParameters": {"authenticatorReleaseBranch": "release/2026/11/28"},
        }, "")

    monkeypatch.setattr(P, "find_orchestrator_run", fake_find)
    monkeypatch.setattr(P, "get_stages", lambda *_a, **_kw: (True, [
        {"identifier": "ValidateBranchesAndVersions",
         "name": "Validate Branch and Versions availability",
         "state": "completed", "result": "failed"},
    ], ""))

    out_oh = _invoke(OH.build, st)
    assert captured_kwargs.get("orchestrator_run_id") == "1730431"
    assert out_oh.kind == "blocked"
    assert "Validate Branch and Versions availability" in out_oh.reason
    assert "1730431" in out_oh.reason
    assert any("buildId=1730431" in lnk.get("url", "") for lnk in out_oh.links)


def test_checker_fired_surfaces_failed_trigger_job_with_link(monkeypatch):
    """A failed TriggerMonthlyRelease job must surface the failed build + link instead of
    misdiagnosing as 'not triggered yet'."""
    from steps.build_verify import checker_fired as CF
    from tools import pipelines as P

    st = ReleaseState(release_id="2026-11", ccd="2026-11-27", timezone="America/Los_Angeles")
    runs = [
        {"id": 1730557, "queueTime": "2026-11-29T06:00:00Z", "tags": []},
        {"id": 1730418, "queueTime": "2026-11-28T06:00:00Z", "tags": []},
    ]
    monkeypatch.setattr(P, "find_checker_runs", lambda *a, **kw: (True, runs, ""))
    monkeypatch.setattr(P, "get_timeline", lambda _o, _p, bid: (
        True,
        [{"type": "Job", "identifier": "TriggerMonthlyRelease", "name": "Trigger Monthly Release",
          "result": "skipped" if bid == 1730557 else "failed"}],
        "",
    ))
    out = _invoke(CF.build, st)
    assert out.kind == "blocked"
    assert "did not succeed (result=failed)" in out.reason and "1730418" in out.reason
    assert any("buildId=1730418" in lnk.get("url", "") for lnk in out.links)


def test_phase4_pins_orchestrator_run_id_and_mrwp_log_fallback_handles_partial_launch(monkeypatch):
    """1. Phase 4 `find_orchestrator_run(..., pinned_run_id=...)` reads the exact verified build
    even when multiple builds exist in the same month.
    2. `mrwp_run_ids` log fallback returns the surviving provider ID when only one launched."""
    from tools import pipelines as P

    monkeypatch.setattr(P, "_az_json", lambda args, timeout=60: (
        True,
        {"id": 1730431, "definition": {"id": 2828}, "tags": []}
        if "show" in args else [{"id": 9999999}],
        "",
    ))
    ok, run, _ = P.find_orchestrator_run(
        "ORG", "PROJ", 2828, "2026-11", ccd="2026-11-27", pinned_run_id="1730431",
    )
    assert ok and run["id"] == 1730431

    # Partial TriggerRC: only ECS launched in logs; Local is None (not a total lookup failure).
    monkeypatch.setattr(P, "_az_json", lambda args, timeout=60: (
        True,
        {"records": [{"type": "Task", "name": "Trigger ADO Pipeline", "log": {"id": 11}}]},
        "",
    ))
    monkeypatch.setattr(P, "_ado_rest_get_text", lambda url, timeout=60: (
        True, "Flight Provider: ECS\nRun ID: 888001\n", "",
    ))
    ok_m, ids, _, src = P.mrwp_run_ids("ORG", "PROJ", {"id": 1730431, "tags": []})
    assert ok_m and src == "logs" and ids["ECS"] == "888001" and ids["Local"] is None


def test_identify_auth_build_ignores_canceled_over_succeeded_and_attaches_link_on_failure(monkeypatch):
    """find_final_auth_build prefers non-canceled builds over canceled ones, and
    identify_auth_build attaches the build link when blocking on a failed build."""
    from steps.rollout_start import identify_auth_build as IAB
    from tools import pipelines as P

    # 1. Newer canceled build without numeric buildNumber does not hide a succeeded build.
    monkeypatch.setattr(P, "_az_json", lambda args, timeout=60: (True, [
        {"id": 200, "sourceBranch": "refs/heads/release/2026/11/28", "sourceVersion": "a" * 40,
         "buildNumber": "20261128.2", "status": "completed", "result": "canceled"},
        {"id": 199, "sourceBranch": "refs/heads/release/2026/11/28", "sourceVersion": "b" * 40,
         "buildNumber": "6.2611.1234", "status": "completed", "result": "succeeded"},
    ], ""))
    ok, info, _ = P.find_final_auth_build("release/2026/11/28")
    assert ok and info["build_id"] == 199 and info["version"] == "6.2611.1234"

    # 2. Failed build without numeric buildNumber still surfaces build ID + clickable link.
    monkeypatch.setattr(P, "_ado_rest_get", lambda url, timeout=60: (True, {"value": []}, ""))
    monkeypatch.setattr(P, "_az_json", lambda args, timeout=60: (True, [
        {"id": 201, "sourceBranch": "refs/heads/release/2026/11/28", "sourceVersion": "c" * 40,
         "buildNumber": "20261128.3", "status": "completed", "result": "failed"},
    ], ""))
    st = ReleaseState(release_id="2026-11", versions={"authenticator": "release/2026/11/28"})
    out = _invoke(IAB.build, st)
    assert out.kind == "blocked" and "201" in out.reason and "result=failed" in out.reason
    assert any("buildId=201" in lnk.get("url", "") for lnk in out.links)
