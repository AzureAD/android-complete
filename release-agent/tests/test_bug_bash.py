"""Release-agent tests — bug_bash. Shared harness in tests/_harness.py."""
from tests._context import context as _context, invoke as _invoke, invoke_effect as _invoke_effect
from tests._harness import *  # noqa: F401,F403
from tests._mrwp_evidence import current_rc, PROD
from tests._ui_results import broker_fill, auth_fill, publish
import pytest


_fresh_bb_build = _bb_build


def _legacy_auth_input(state, name=None):
    from tools import testplans as T
    return {"release": state.release_id, "org": T.ORG, "project": T.PROJECT,
            "plan_id": T.AUTH_PLAN, "parent_suite_id": T.AUTH_ROOT_SUITE,
            "name": name or T.auth_suite_name(state.ccd), "query": T.auth_bugbash_query()}


def _bb_build(sid, mocks, release="2026-08", ccd="2026-08-13"):
    """Existing single-suite regressions replay historical frozen executions."""
    if sid != "clone_plans_auth" or not ccd:
        return _fresh_bb_build(sid, mocks, release=release, ccd=ccd)
    import steps
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    state = ReleaseState(release_id=release, ccd=ccd)
    state.set_step("bug_bash", sid, StepState(execution={
        "effect_input": _legacy_auth_input(state, mocks.get("name"))}))
    _enable_memory_checkpoints(state)
    with mockctx.active(mocks):
        return state, as_dict(_invoke(steps.get_step("bug_bash", sid).build, state))


@pytest.fixture(autouse=True)
def _synthetic_release_targets(monkeypatch):
    from tools import distribution
    monkeypatch.setattr(distribution, "validate_release_targets", lambda *a, **kw: None)
    monkeypatch.setattr(distribution, "set_point_testers", lambda *a, **kw: (True, ""))


def _ui_state(plan_id="900"):
    st = _uts_state(plan_id=plan_id)
    st.pipeline_runs = {"rcs": [current_rc()]}
    return st



def test_find_auth_ui_test_build_matches_resource_link(monkeypatch):
    """The build->test join is the test run's authenticatorBuild pipeline-resource id."""
    from tools import pipelines as P
    monkeypatch.setattr(P, "_az_json",
                        lambda a, t: (True, [{"id": 700}, {"id": 701}], ""))
    # 701 tested a different build; 700 tested our build 500
    monkeypatch.setattr(P, "_auth_test_source_build_id",
                        lambda bid, timeout=60: {700: 500, 701: 499}.get(bid))
    ok, tid, _ = P.find_auth_ui_test_build(500)
    assert ok and tid == 700




def test_clone_plans_broker_builds_then_idempotent():
    """First run builds the plan (Broker flat suite + Native Auth folder) and stashes the new
    plan id; a re-run with that id stored reports done WITHOUT rebuilding."""
    st, out = _bb_build("clone_plans_broker", {"clone_id": "5551212"})
    assert out["kind"] == "done"
    assert "Broker test plan" in out["note"] and "5551212" in out["note"]
    assert "Native Auth" in out["note"] and "UI Automation" in out["note"]
    assert st.get_step("bug_bash", "clone_plans_broker").data["plan_id"] == "5551212"
    assert out["links"][0]["url"].endswith("planId=5551212")
    # idempotent: an injected existing plan id → already-built, no rebuild
    _, out2 = _bb_build("clone_plans_broker", {"plan_id": "5551212"})
    assert out2["kind"] == "done" and "already built" in out2["note"]




def test_clone_plans_broker_blocks_on_api_failure():
    _, out = _bb_build("clone_plans_broker", {"fail": "HTTP 403: forbidden"})
    assert out["kind"] == "blocked" and "403" in out["reason"]




def test_ui_test_status_fills_from_snapshot(monkeypatch):
    """With a cloned plan + reconciled snapshot, fill and persist the summary."""
    import steps as _steps
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    from orchestrator import effects
    from tools import testplans as T
    st = _ui_state(plan_id="3737697")
    from orchestrator.state import StepState
    st.set_step("bug_bash", "clone_plans_auth", StepState(data={"suite_id": 902}))
    monkeypatch.setattr(T, "fill_auth_ui_results", auth_fill)
    captured = {}

    def fake_fill(plan_id, verdicts, timeout=120, *, suite_id, **_coordinates):
        captured["plan_id"] = plan_id
        return broker_fill(plan_id, verdicts, suite_id=suite_id)

    o = T.fill_ui_automation_results
    T.fill_ui_automation_results = fake_fill
    try:
        with mockctx.active({}):
            out = as_dict(_invoke(_steps.get_step("bug_bash", "ui_test_status").build, st))
    finally:
        T.fill_ui_automation_results = o
    assert out["kind"] == "done"
    assert "2 Passed" in out["note"] and "0 Failed" in out["note"] and "0 N/A" in out["note"]
    assert captured["plan_id"] == "3737697"
    data = st.get_step("bug_bash", "ui_test_status").data
    assert data["plan_id"] == "3737697" and data["summary"]["cases_touched"] == 1
    assert out["links"][0]["url"].endswith("planId=3737697")




def test_ui_test_status_fills_auth_and_assigns_failures_to_owner():
    """The expanded step also fills the Authenticator suite and reassigns every FAILED
    automated auth case to the release owner for triage."""
    import steps as _steps
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    from orchestrator.state import StepState
    from tools import testplans as T
    from tools import distribution as D
    st = _ui_state(plan_id="3737697")
    st.owner_email = "owner@microsoft.com"
    st.set_step("bug_bash", "clone_plans_auth", StepState(status="done", data={"suite_id": 714999}))
    from tests._auth_evidence import auth_snapshot
    from tools import pipelines as P
    rc = st.pipeline_runs["rcs"][-1]
    rc["auth"] = auth_snapshot(rc=rc["rc"], rows={P.AUTH_UI_SUITES[0]: [
        (f"test_{cid}_failed", "Failed") for cid in (2916347, 2916524, 3094649, 3261599, 3741283)]})

    assigned = []
    o_bfill, o_afill, o_assign = (T.fill_ui_automation_results, T.fill_auth_ui_results,
                                  D.set_point_testers)
    T.fill_ui_automation_results = broker_fill
    T.fill_auth_ui_results = auth_fill
    def assign_points(plan, suite, point_ids, upn, **kwargs):
        assert plan == T.AUTH_PLAN and suite == 714999
        rows = st.get_step("bug_bash", "ui_test_status").data["auth"]["mapping"]["applied_points"]
        assigned.extend((row["case_id"], upn) for row in rows if row["point_id"] in point_ids)
        return True, ""
    D.set_point_testers = assign_points
    try:
        with mockctx.active({}):
            out = as_dict(_invoke(_steps.get_step("bug_bash", "ui_test_status").build, st))
    finally:
        T.fill_ui_automation_results, T.fill_auth_ui_results, D.set_point_testers = (
            o_bfill, o_afill, o_assign)
    assert out["kind"] == "done"
    assert "Auth: 0 Passed, 5 Failed" in out["note"]
    assert "5 failed case(s) assigned to owner owner@microsoft.com" in out["note"]
    # every failed auth case was reassigned to the owner
    assert {c for c, _ in assigned} == {2916347, 2916524, 3094649, 3261599, 3741283}
    assert all(u == "owner@microsoft.com" for _, u in assigned)
    adata = st.get_step("bug_bash", "ui_test_status").data["auth"]
    assert adata["failed"] == 5 and adata["failed_assigned_to_owner"] == 5
    assert any("suite 714999" in l["name"] for l in out["links"])




def test_ui_test_status_surfaces_combined_failures_to_ui_failures():
    """ui_test_status forward-populates the `ui_failures` human-review reminder with BOTH the
    Broker MRWP UI failures AND the Authenticator ECS failed cases (+ run links)."""
    import steps as _steps
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    from orchestrator.state import StepState
    from tools import testplans as T
    from tools import distribution as D
    st = _ui_state(plan_id="3737697")
    st.owner_email = "owner@microsoft.com"
    st.set_step("bug_bash", "clone_plans_auth", StepState(status="done", data={"suite_id": 714999}))
    # seed a broker RC snapshot with a failing UI suite (individual tests) + an auth run
    rc = current_rc(ecs={PROD: [("test_831126_MDM_FirstPartyAppSignIn", "Failed"),
                               ("test_3321136_UpgradeFromRegularWpjToStrongKeyWpj", "Failed")]})
    from tests._auth_evidence import auth_snapshot
    rc["auth"] = auth_snapshot(rc=rc["rc"], apk=178685087, build=178777988, rows={
        "Firebase Test Lab - UIAutomator E2E": [
            ("test_2916347_passkeyInAppRegistration_fullWizard", "Failed"),
            ("test_2916524_passkeyDeregister_deleteFromAppAndVerifyMySecurityInfo", "Failed"),
            ("test_3094649_passkeyFromL2_createPasskeyFromAccountFullscreen", "Failed"),
            ("test_3261599_psiPushNotification_registerAfterEnablingNotifications", "Failed"),
            ("test_3741283_mfaDialogSurvivesProcessDeathRestore", "Failed")]})
    st.pipeline_runs = {"rcs": [rc]}
    o_b, o_a, o_as = T.fill_ui_automation_results, T.fill_auth_ui_results, D.set_point_testers
    T.fill_ui_automation_results = broker_fill
    T.fill_auth_ui_results = auth_fill
    assigned_calls = []
    def assign_points(plan, suite, point_ids, upn, **kwargs):
        product = "auth" if suite == 714999 else "broker"
        data = st.get_step("bug_bash", "ui_test_status").data
        rows = (data["auth"]["mapping"] if product == "auth" else data["summary"])["applied_points"]
        assigned_calls.extend((str(row["case_id"]), upn) for row in rows
                              if row["point_id"] in point_ids)
        return True, ""
    D.set_point_testers = assign_points
    try:
        with mockctx.active({}):
            as_dict(_invoke(_steps.get_step("bug_bash", "ui_test_status").build, st))
    finally:
        T.fill_ui_automation_results, T.fill_auth_ui_results, D.set_point_testers = o_b, o_a, o_as
    uf = st.get_step("bug_bash", "ui_failures")
    # step-8-style rich note: EVERY failing test listed individually, all 🔬 investigate for owner,
    # Broker grouped by provider (ECS/Local) then by bucket (suite name).
    assert uf.note.startswith("\U0001f9ea") and "UI failures to investigate" in uf.note
    assert "for owner@microsoft.com to investigate" in uf.note
    assert "**Broker (MRWP)** \u2014 2 failing test(s):" in uf.note
    assert "**ECS** \u2014 2 failing:" in uf.note                     # provider separation
    assert "_PROD MSAL - RC Broker (API 32)_ (2):" in uf.note         # bucket separation
    # each broker test is its own 🔬 line, linked by the case id parsed from the title
    assert "[831126](https://identitydivision.visualstudio.com/Engineering/_workitems/edit/831126)" in uf.note
    assert "test_3321136_UpgradeFromRegularWpjToStrongKeyWpj" in uf.note
    assert "**Authenticator (ECS)** \u2014 5 failing distinct test(s):" in uf.note
    assert "[2916347](https://identitydivision.visualstudio.com/Engineering/_workitems/edit/2916347)" in uf.note
    # auth lines show the automation test NAME, not a generic "Automated failure"
    assert "test_2916347_passkeyInAppRegistration_fullWizard" in uf.note
    assert "Automated failure" not in uf.note
    # user-facing action line — Scout speaking to the owner in first person, no raw engine command
    assert "let me know" in uf.note and "`done --step" not in uf.note
    assert uf.data["broker_failed_tests"] == 2 and len(uf.data["auth_failed_cases"]) == 5
    names = [l["name"] for l in uf.links]
    assert "MRWP ECS run" in names and "Authenticator ECS UI tests" in names
    # the reminder is NOT marked done — it stays a pending human review
    assert not st.is_done("bug_bash", "ui_failures")
    # BOTH apps' failures are physically reassigned to the release owner in ADO:
    #  - Broker: the 2 failing UI cases parsed from the ECS suite titles (831126, 3321136)
    #  - Auth: the 5 failed automated cases
    assigned_ids = {cid for cid, _ in assigned_calls}
    assert {"831126", "3321136"}.issubset(assigned_ids)      # broker cases reassigned
    assert {"2916347", "2916524", "3094649", "3261599", "3741283"}.issubset(assigned_ids)
    assert all(upn == "owner@microsoft.com" for _, upn in assigned_calls)
    bstep = st.get_step("bug_bash", "ui_test_status").data["broker"]
    assert bstep["failed_case_ids"] == [831126, 3321136] and bstep["failed_assigned_to_owner"] == 2




def test_ui_test_status_blocks_before_writes_when_no_auth_suite():
    """Missing target suite is not confused with Monthly's intentional lack of mapping."""
    import steps as _steps
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    from tools import testplans as T
    st = _ui_state(plan_id="900")
    o = T.fill_ui_automation_results
    T.fill_ui_automation_results = lambda p, v, timeout=120: (
        True, {"points_total": 5, "set_passed": 5, "set_failed": 0,
               "set_not_applicable": 0, "cases_touched": 3}, "")
    try:
        with mockctx.active({}):
            out = as_dict(_invoke(_steps.get_step("bug_bash", "ui_test_status").build, st))
    finally:
        T.fill_ui_automation_results = o
    assert out["kind"] == "blocked" and "Authenticator release suite" in out["reason"]




def test_ui_test_status_blocks_without_broker_plan():
    import steps as _steps
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    st = _uts_state(plan_id=None)
    with mockctx.active({}):
        out = as_dict(_invoke(_steps.get_step("bug_bash", "ui_test_status").build, st))
    assert out["kind"] == "blocked" and "cloned" in out["reason"]




def test_ui_test_status_uses_current_recorded_evidence(monkeypatch):
    """Historical failure details cannot cause reassignment after current recovery."""
    import steps as _steps
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    from tools import pipelines as P, testplans as T
    st = _ui_state(plan_id="900")
    from orchestrator.state import StepState
    st.set_step("bug_bash", "clone_plans_auth", StepState(data={"suite_id": 902}))
    st.pipeline_runs = {"rcs": [
        current_rc(ecs={PROD: [("test_100_Default", "Failed")]}, rc=1),
        current_rc(ecs={PROD: [("test_100_Default", "Failed"), ("test_100_Default", "Passed")]}),
    ]}
    seen = {}

    def forbidden(*a, **k):
        raise AssertionError("No live MRWP reads or recovered-case assignments")

    def fake_fill(plan_id, verdicts, timeout=120, *, suite_id, **_coordinates):
        seen["verdicts"] = verdicts
        return broker_fill(plan_id, verdicts, suite_id=suite_id)

    from tools import distribution as D
    st.owner_email = "owner@example.com"
    monkeypatch.setattr(P, "_ado_rest_get", forbidden)
    monkeypatch.setattr(P, "_run_results", forbidden)
    monkeypatch.setattr(D, "set_assigned_to", forbidden)
    monkeypatch.setattr(T, "fill_ui_automation_results", fake_fill)
    monkeypatch.setattr(T, "fill_auth_ui_results", auth_fill)
    with mockctx.active({}):
        out = as_dict(_invoke(_steps.get_step("bug_bash", "ui_test_status").build, st))
    assert out["kind"] == "done"
    assert seen["verdicts"] == {100: {("ECS", "prod_msal_rc_broker"): "Passed",
                                    ("Local", "prod_msal_rc_broker"): "Passed"}}
    assert not st.get_step("bug_bash", "ui_failures").note


def test_ui_test_status_assigns_to_test_owner_with_release_owner_fallback(monkeypatch):
    """Failed Broker + Auth points are assigned to each test's owner (from the RC report / ADO
    Test Case System.AssignedTo), falling back to the release owner when no active owner exists,
    and distribute_tests._owner_triage preserves those per-test assignees."""
    import steps as _steps
    from steps.bug_bash import distribute_tests as DT
    from tests import _fixtures as mockctx
    from tests._auth_evidence import auth_snapshot
    from orchestrator.outcomes import as_dict
    from orchestrator.state import StepState
    from tools import pipelines as P, testplans as T, distribution as D

    st = _ui_state(plan_id="3737697")
    st.owner_email = "release.owner@microsoft.com"
    st.set_step("bug_bash", "clone_plans_auth", StepState(status="done", data={"suite_id": 714999}))
    # Simulate owners already captured in the RC report (one Broker case + one Auth case owned,
    # one Broker case + one Auth case unowned, one Auth case with an inactive owner).
    st.set_step("build_verify", "rc_report_generate", StepState(status="done", data={
        "failure_owners": {
            "831126": {"name": "Alice Dev", "email": "alice@microsoft.com"},
            "2916347": {"name": "Bob Tester", "email": "bob@microsoft.com"},
            "3094649": {"name": "Former Emp", "email": "former@microsoft.com"},
        },
    }))
    rc = current_rc(ecs={PROD: [
        ("test_831126_OwnedBrokerFail", "Failed"),
        ("test_3321136_UnownedBrokerFail", "Failed"),
    ]})
    rc["auth"] = auth_snapshot(rc=rc["rc"], apk=178685087, build=178777988, rows={
        "Firebase Test Lab - UIAutomator E2E": [
            ("test_2916347_OwnedAuthFail", "Failed"),
            ("test_2916524_UnownedAuthFail", "Failed"),
            ("test_3094649_InactiveOwnerAuthFail", "Failed"),
        ],
    })
    st.pipeline_runs = {"rcs": [rc]}

    assigned = {}

    def fake_set_point_testers(plan, suite, point_ids, upn, **kwargs):
        if upn == "former@microsoft.com":
            raise ValueError("ADO tester former@microsoft.com did not resolve to one exact active identity")
        product = "auth" if suite == 714999 else "broker"
        data = st.get_step("bug_bash", "ui_test_status").data
        rows = (data["auth"]["mapping"] if product == "auth" else data["summary"])["applied_points"]
        for row in rows:
            if row["point_id"] in point_ids:
                assigned[str(row["case_id"])] = upn
        return True, ""

    monkeypatch.setattr(T, "fill_ui_automation_results", broker_fill)
    monkeypatch.setattr(T, "fill_auth_ui_results", auth_fill)
    monkeypatch.setattr(D, "set_point_testers", fake_set_point_testers)
    # No extra ADO fetch needed for unowned IDs when mocked to empty
    monkeypatch.setattr(P, "fetch_test_case_owners", lambda *a, **kw: {})

    with mockctx.active({}):
        out = as_dict(_invoke(_steps.get_step("bug_bash", "ui_test_status").build, st))
    assert out["kind"] == "done"
    assert assigned == {
        "831126": "alice@microsoft.com",
        "3321136": "release.owner@microsoft.com",
        "2916347": "bob@microsoft.com",
        "2916524": "release.owner@microsoft.com",
        "3094649": "release.owner@microsoft.com",
    }
    step_data = st.get_step("bug_bash", "ui_test_status").data
    assert step_data["broker"]["assigned_testers"] == {
        "831126": "alice@microsoft.com",
        "3321136": "release.owner@microsoft.com",
    }
    assert step_data["auth"]["assigned_testers"] == {
        "2916347": "bob@microsoft.com",
        "2916524": "release.owner@microsoft.com",
        "3094649": "release.owner@microsoft.com",
    }
    assert "(Owner: Alice Dev)" in st.get_step("bug_bash", "ui_failures").note
    assert "(Owner: Bob Tester)" in st.get_step("bug_bash", "ui_failures").note

    # Downstream distribute_tests._owner_triage must preserve per-test owners rather than
    # overwriting them back to the release owner.
    triage = DT._owner_triage(
        _context(st),
        cases=[
            {"id": 2916347, "tags": []},
            {"id": 2916524, "tags": []},
            {"id": 3094649, "tags": []},
            {"id": 9999999, "tags": ["Blocked"]},
        ],
        cfg={"authenticator": {"triage_tags": ["Blocked"]}},
    )
    assert triage["B:831126"]["assignee"] == "alice@microsoft.com"
    assert triage["B:3321136"]["assignee"] == "release.owner@microsoft.com"
    assert triage["A:2916347"]["assignee"] == "bob@microsoft.com"
    assert triage["A:2916524"]["assignee"] == "release.owner@microsoft.com"
    assert triage["A:3094649"]["assignee"] == "release.owner@microsoft.com"
    assert triage["A:9999999"]["assignee"] == "release.owner@microsoft.com"


def test_ui_test_status_resolves_cloned_case_owner_via_original_case_id():
    """Cloned/release-owned failure cases look up their owner via original_case_id."""
    from types import SimpleNamespace
    from steps.bug_bash import ui_test_status as U

    calls = []
    ctx = SimpleNamespace(effect=SimpleNamespace(services=SimpleNamespace(
        set_point_testers=lambda plan, suite, pts, upn, **kw: (calls.append((pts, upn)) is None, ""))))
    summary = {
        "target": {"plan_id": 900, "suite_id": 901},
        "applied_points": [
            {"point_id": 11, "case_id": 5001, "outcome": "Failed"},
            {"point_id": 12, "case_id": 5002, "outcome": "Failed"},
        ],
    }
    recorded = {}
    assigned, errors = U._assign_failure_points(
        ctx, summary, "release.owner@microsoft.com",
        {"test_plan_org": "org", "test_plan_project": "project"},
        case_owners={"831126": {"name": "Alice", "email": "alice@microsoft.com"}},
        source_case_map={"5001": 831126},
        assigned_testers=recorded,
    )
    assert assigned == 2 and not errors
    assert calls == [([11], "alice@microsoft.com"), ([12], "release.owner@microsoft.com")]
    assert recorded == {"5001": "alice@microsoft.com", "5002": "release.owner@microsoft.com"}




def test_clone_plans_auth_creates_query_suite_then_idempotent():
    """First run creates the query-based suite (name + stash); a re-run with the suite id
    stored reports done without re-creating."""
    st, out = _bb_build("clone_plans_auth", {"existing": None, "create_id": "778899"})
    assert out["kind"] == "done"
    assert "Created the Authenticator bug-bash query-suite 'Android release/08/13/2026'" in out["note"]
    assert "assign testers" in out["note"].lower()          # stops before assigning testers
    assert st.get_step("bug_bash", "clone_plans_auth").data["suite_id"] == "778899"
    # idempotent via injected existing suite id
    _, out2 = _bb_build("clone_plans_auth", {"suite_id": "778899"})
    assert out2["kind"] == "done" and "already exists" in out2["note"]




def test_clone_plans_auth_reuses_existing_same_named_suite():
    """If a same-named suite already exists under the root, reuse it (no duplicate create)."""
    st, out = _bb_build("clone_plans_auth", {"existing": "424242"})
    assert out["kind"] == "done" and "already exists" in out["note"]
    assert st.get_step("bug_bash", "clone_plans_auth").data["suite_id"] == "424242"


def test_clone_plans_auth_reconciles_creation_without_duplicate():
    from orchestrator import effects
    from orchestrator.outcomes import as_dict
    from orchestrator.state import ReleaseState, StepState
    from steps.bug_bash import clone_plans_auth as step
    from tests import _fixtures as mockctx

    state = ReleaseState(release_id="2026-08", ccd="2026-08-13")
    state.set_step("bug_bash", step.ID, StepState(execution={"effect_input": _legacy_auth_input(state)}))
    handler = effects.EffectHandler(
        step_id=step.ID,
        mode=effects.EffectMode.TRANSACTIONAL,
        recovery=effects.EffectRecovery.FROZEN,
        prepare=step.prepare_effect,
        execute=step.execute,
        reconcile=step.reconcile,
    )
    with mockctx.active({"existing": "424242"}):
        prepared = effects.prepare(handler, _context(state))
    execution = {
        "id": "effect",
        "owner": "engine",
        "started_at": "2026-09-12T00:00:00Z",
        "refresh": False,
        "effect_mode": "transactional",
        "effect_recovery": "frozen",
        "operation_key": prepared["operation_key"],
        "effect_input": prepared["input"],
    }
    state.set_step(
        "bug_bash",
        step.ID,
        StepState(
            status="running",
            execution=execution,
            data={
                "creation": {
                    "operation_key": prepared["operation_key"],
                    "status": "creating",
                }
            },
        ),
    )

    with mockctx.active({"existing": "424242"}):
        _enable_memory_checkpoints(state)
        recovered = as_dict(_invoke_effect(step.reconcile, state, execution))
    assert recovered["kind"] == "done"
    assert state.get_step("bug_bash", step.ID).data["suite_id"] == "424242"

    unresolved = ReleaseState(release_id="2026-08", ccd="2026-08-13")
    unresolved.set_step(
        "bug_bash",
        step.ID,
        StepState(
            status="running",
            execution=execution,
            data={
                "creation": {
                    "operation_key": prepared["operation_key"],
                    "status": "creating",
                }
            },
        ),
    )
    with mockctx.active({"existing": None, "create_id": "must-not-create"}):
        blocked = as_dict(_invoke_effect(step.reconcile, unresolved, execution))
    assert blocked["kind"] == "blocked"
    assert "Do not create another suite" in blocked["reason"]


def test_auth_suite_identity_rejects_duplicates_and_wrong_query(monkeypatch):
    from tools import pipelines as P, testplans as T

    duplicate = {
        "name": "Android release/08/13/2026",
        "parentSuite": {"id": T.AUTH_ROOT_SUITE},
        "suiteType": "dynamicTestSuite",
        "queryString": "query",
    }
    monkeypatch.setattr(
        P,
        "_ado_rest_get_all",
        lambda *_args, **_kwargs: (
            True,
            [{**duplicate, "id": 1}, {**duplicate, "id": 2}],
            "",
        ),
    )
    ok, _, detail = T.find_auth_query_suite(
        duplicate["name"], duplicate["queryString"]
    )
    assert not ok and "multiple same-named" in detail

    monkeypatch.setattr(
        T,
        "get_suite",
        lambda *_args, **_kwargs: (
            True,
            {
                "id": 1,
                "name": duplicate["name"],
                "parentSuite": {"id": T.AUTH_ROOT_SUITE},
                "suiteType": "dynamicTestSuite",
                "queryString": "wrong query",
            },
            "",
        ),
    )
    ok, _, detail = T.validate_auth_query_suite(
        1, duplicate["name"], duplicate["queryString"]
    )
    assert not ok and "query" in detail


def test_clone_plans_auth_owner_verified_retry_requires_absence(monkeypatch):
    from orchestrator.state import ReleaseState, StepState
    from steps.bug_bash import clone_plans_auth as step
    from tools import testplans as T

    state = ReleaseState(release_id="2026-08", ccd="2026-08-13")
    state.set_step("bug_bash", step.ID, StepState(execution={"effect_input": _legacy_auth_input(state)}))
    frozen = step.prepare_effect(_context(state))
    execution = {
        "id": "effect",
        "owner": "engine",
        "started_at": "2026-09-12T00:00:00Z",
        "refresh": False,
        "effect_mode": "transactional",
        "effect_recovery": "frozen",
        "operation_key": "key",
        "effect_input": frozen,
    }
    state.set_step(
        "bug_bash",
        step.ID,
        StepState(
            status="blocked",
            execution=execution,
            data={"creation": {"status": "creating"}},
        ),
    )
    captured = {}

    def absent(*args, **kwargs):
        captured.update(kwargs)
        return True, None, ""

    monkeypatch.setattr(T, "find_auth_query_suite", absent)

    _enable_memory_checkpoints(state)
    decision = _invoke_effect(step.authorize_retry, state, execution, "owner verified")

    assert decision.allowed and "retry authorized" in decision.detail
    creation = state.get_step("bug_bash", step.ID).data["creation"]
    assert creation["status"] == "retry_authorized"
    assert creation["retry_reason"] == "owner verified"
    assert captured == {
        "org": frozen["org"],
        "project": frozen["project"],
        "plan_id": frozen["plan_id"],
        "parent_suite_id": frozen["parent_suite_id"],
    }




def test_clone_plans_auth_blocks_without_ccd():
    """The suite name needs the CCD day ('Android release/MM/DD/YYYY') — no CCD → block."""
    st, out = _bb_build("clone_plans_auth", {"existing": None, "create_id": "1"}, ccd=None)
    assert out["kind"] == "blocked" and "Code Complete Date" in out["reason"]




def test_distribute_tests_step_returns_transient_corrections_without_storing_plan():
    """Corrections are read-only report data; the step waits for valid ADO."""
    mocks = {
        "roster": [{"name": "A", "upn": "a@microsoft.com"}, {"name": "B", "upn": "b@microsoft.com"},
                   {"name": "Owner", "upn": "owner@microsoft.com"}, {"name": "Oce", "upn": "oce@microsoft.com"}],
        "oce": "oce@microsoft.com",
        "broker_cases": [{"id": "1", "assignee": "a@microsoft.com"}, {"id": "2", "assignee": None},
                         {"id": "3", "assignee": "owner@microsoft.com"}, {"id": "4", "assignee": None}],
        "auth_cases": [{"id": "5", "assignee": "b@microsoft.com"}, {"id": "6", "assignee": None}],
    }
    st, out = _dist_build(mocks, oof=[])
    assert out["kind"] == "blocked" and "corrections need review" in out["reason"]
    plan = out["report"]
    assert "plan" not in st.get_step("bug_bash", "distribute_tests").data
    assert plan["owner_excluded"] == "owner@microsoft.com" and plan["oce_excluded"] == "oce@microsoft.com"
    # 6 tests / 2 eligible (a,b; owner+oce excluded) -> 3 each
    assert sorted(plan["proposed_counts"].values()) == [3, 3]
    assert set(plan["_targets"].values()) == {"a@microsoft.com", "b@microsoft.com"}




def test_distribute_excludes_automated_auth_cases():
    """distribute_tests drops auth cases already automated by this release's auth ECS run
    (empirical, via the `auth_automated` set) so they don't go to manual testers."""
    mocks = {
        "oce": "oce@microsoft.com",
        "roster": [{"name": "A", "upn": "a@microsoft.com"}, {"name": "B", "upn": "b@microsoft.com"}],
        "broker_cases": [],
        "auth_cases": [{"id": "5", "assignee": None}, {"id": "6", "assignee": None},
                       {"id": "7", "assignee": None}, {"id": "8", "assignee": None}],
        "auth_automated": [6, 8],                       # 6 + 8 already automated -> excluded
    }
    st, out = _dist_build(mocks, oof=[])
    assert out["kind"] == "blocked"
    plan = out["report"]
    assert "plan" not in st.get_step("bug_bash", "distribute_tests").data
    assert plan["auth_total"] == 2 and plan["auth_excluded_automated"] == 2   # 4 -> 2
    assigned_ids = {k.split(":")[1] for k in plan["_targets"]}
    assert assigned_ids == {"5", "7"}                   # only the non-automated cases distributed




def test_distribute_tests_blocks_without_broker_clone():
    """No cloned Broker plan → the step blocks (can't locate the manual tests)."""
    import steps as _steps
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    st = ReleaseState(release_id="2026-08", owner_email="o@x")
    with mockctx.active({"auth_cases": [], "roster": [{"name": "A", "upn": "a@x"}], "oce": "oce@x"}):
        out = as_dict(_invoke(_steps.get_step("bug_bash", "distribute_tests").build, st, oof=[]))
    assert out["kind"] == "blocked" and "ui_test_status" in out["reason"]




# ---- Phase 3: send_invite ----

def test_bugbash_schedule_rule():
    """schedule_bugbash: after-3pm/weekend -> next business 9am; before-3pm weekday -> same
    day later; weekends roll to Monday."""
    from datetime import datetime
    from tools import invite as I
    # Fri 6pm -> Mon 9am (after 3pm + weekend skip)
    s, e, _ = I.schedule_bugbash(datetime(2026, 8, 21, 18, 0))
    assert (s.year, s.month, s.day, s.hour) == (2026, 8, 24, 9) and e.hour == 11
    # Fri 10am -> same day noon
    s2, _, _ = I.schedule_bugbash(datetime(2026, 8, 21, 10, 0))
    assert s2.day == 21 and s2.hour == 12
    # Sat -> Mon 9am
    s3, _, _ = I.schedule_bugbash(datetime(2026, 8, 22, 11, 0))
    assert s3.day == 24 and s3.hour == 9
    # Tue 3:30pm -> Wed 9am
    s4, _, _ = I.schedule_bugbash(datetime(2026, 8, 25, 15, 30))
    assert (s4.day, s4.hour) == (26, 9)
    for hour in range(7):
        s5, e5, _ = I.schedule_bugbash(datetime(2026, 9, 11, hour, 0))
        assert s5 == datetime(2026, 9, 11, 9) and e5 == datetime(2026, 9, 11, 11)




def test_send_invite_composes_create_event():
    """send_invite returns a NeedsSkill(workiq_create_event) with the meeting, real
    recipients, and a body carrying every release link + the injected flags."""
    import steps as _steps
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    st = _invite_state()
    with mockctx.active({"now": "2026-08-21T18:00:00",
                         "flags": "{EnableBrowserSso:true,UseKdfVersion2:true}"}):
        out = as_dict(_invoke(_steps.get_step("bug_bash", "send_invite").build, st))
    assert out["kind"] == "needs_skill" and out["tool"] == "workiq_create_event"
    p = out["payload"]
    assert p["subject"] == "August 2026 Release Bug Bash"
    assert p["attendees"] == ["androididentity@microsoft.com", "idnadevexciamdublin@microsoft.com"]
    assert p["start"] == "2026-08-24T09:00:00" and p["end"] == "2026-08-24T11:00:00"
    assert p["isOnlineMeeting"] is True and p["bodyContentType"] == "html"
    b = p["body"]
    for frag in ("planId=3730001", "buildId=1678863", "buildId=1678864",
                 "planId=714514&suiteId=3730002", "EnableBrowserSso",
                 "variableGroupId=40", "August 2026"):
        assert frag in b, frag
    assert 'href="https://msazure.visualstudio.com/One/_build/results?buildId=301&amp;view=results"' in b
    assert "Authenticator &middot; ECS build</a>" in b and "buildId=302" not in b
    assert "&lt;TBD&gt;" not in b and "{{" not in b
    assert "release-engineer-schedule" not in b     # Native Auth row removed
    # Icons, Published Artifacts deep-links, APK guidance, and new-member onboarding
    from tools import invite as I_mod
    assert I_mod.BROKER_SDK_ICON_URL in b
    assert I_mod.AUTHENTICATOR_LOGO_URL in b
    assert "view=artifacts&amp;type=publishedArtifacts" in b
    assert "RC MSAL - RC Broker (LocalFlights)" in b
    assert "brokerapks" in b and "MicrosoftAuthenticatorAndroid" in b
    assert "2 local flight overrides baked in" in b
    assert "First Bug Bash? 4-Step Quick-Start Guide" in b
    assert "<table" not in b.lower() and "<td" not in b.lower()
    assert out["outbound"] is True
    assert out["notification"]["expires_at"] == "2026-08-24T09:00:00-07:00"


def test_summarize_flags_deduplicates_duplicate_entries():
    from tools import invite as I_mod
    summary, html = I_mod.summarize_flags("{FlagA:true,FlagB:1,FlagA:true}")
    assert summary == "2 local flight overrides baked in"
    assert html == "{ FlagA:true, FlagB:1 }"


def test_send_invite_tags_distinct_broker_msal_and_common_versions():
    """When broker, msal, and common have independent versions, all three are tagged explicitly."""
    import steps as _steps
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    st = _invite_state()
    st.versions = {
        "common": "23.2.0",
        "msal": "6.1.0",
        "broker": "16.4.0",
        "authenticator": "release/2026/08/19",
    }
    st.pipeline_runs["rcs"][-1]["auth"]["build"]["build_number"] = "6.2608.5500-rc301"
    st.pipeline_runs["rcs"][-1]["auth"]["build"]["version"] = "16.4.0-rc1-ecs"
    with mockctx.active({"now": "2026-08-21T18:00:00", "flags": "{}"}):
        out = as_dict(_invoke(_steps.get_step("bug_bash", "send_invite").build, st))
    body = out["payload"]["body"]
    for expected in (
        "broker v16.4.0",
        "msal v6.1.0",
        "common v23.2.0",
        "broker: 16.4.0-rc1-ecs",
        "msal: 6.1.0-rc1-ecs",
        "common: 23.2.0-rc1-ecs",
        "broker: 16.4.0-rc1-local",
        "msal: 6.1.0-rc1-local",
        "common: 23.2.0-rc1-local",
        "apk: 6.2608.5500-rc301",
    ):
        assert expected in body, expected


def test_send_invite_uses_los_angeles_timezone_and_blocks_missing_zone(monkeypatch):
    from datetime import datetime
    from orchestrator import schedule
    from steps.bug_bash import send_invite
    from tests import _fixtures as mockctx
    st = _invite_state()
    st.timezone = "Asia/Tokyo"
    monkeypatch.setattr(schedule, "now_local", lambda zone:
                        datetime.fromisoformat("2026-08-24T22:00:00+00:00").astimezone(zone))
    with mockctx.active({"flags": "{}"}):
        out = send_invite.build(_context(
            st, now=datetime.fromisoformat("2026-08-24T22:00:00+00:00")))
    assert out.payload["start"] == "2026-08-25T09:00:00"
    assert out.payload["timeZone"] == "America/Los_Angeles"
    assert out.notification["expires_at"] == "2026-08-25T09:00:00-07:00"
    monkeypatch.setattr(schedule, "get_tz", lambda _: None)
    assert _invoke(send_invite.build, st).kind == "blocked"


def test_send_invite_overnight_clock_and_timezone_are_explicit():
    from steps.bug_bash import send_invite
    from tests import _fixtures as mockctx
    st = _invite_state()
    for now, day, offset in (
        ("2026-09-11T00:49:35+00:00", "2026-09-11", "-07:00"),
        ("2026-09-11T07:00:00+00:00", "2026-09-11", "-07:00"),
        ("2026-11-06T08:00:00+00:00", "2026-11-06", "-08:00"),
        ("2026-03-06T23:30:00+00:00", "2026-03-09", "-07:00"),
        ("2026-10-30T22:30:00+00:00", "2026-11-02", "-08:00"),
    ):
        for owner_zone in ("America/Chicago", "Asia/Tokyo", "Europe/Dublin", None):
            st.timezone = owner_zone
            with mockctx.active({"now": now, "flags": "{}"}):
                out = _invoke(send_invite.build, st)
            assert out.payload["start"] == f"{day}T09:00:00"
            assert out.payload["end"] == f"{day}T11:00:00"
            assert out.payload["timeZone"] == "America/Los_Angeles"
            assert f"(America/Los_Angeles, UTC{offset})" in out.payload["body"]
            assert f"(America/Los_Angeles, UTC{offset})" in out.summary
            assert out.notification["expires_at"] == f"{day}T09:00:00{offset}"


def test_send_invite_expiry_refresh_and_ever_claimed_safety(tmp_path, monkeypatch, capsys):
    import json
    from datetime import datetime
    from orchestrator import cli, delivery as D, environment as mocks, schedule
    from orchestrator.state import StepState
    current = datetime.fromisoformat("2026-08-24T10:00:00-07:00")
    monkeypatch.setattr(schedule, "now_local", lambda zone: current.astimezone(zone))
    monkeypatch.setattr(mocks, "load_step_defaults", lambda *_a, **_kw: {"bug_bash.send_invite": {"flags": "{}"}})
    st = _active_phase(_invite_state(), "bug_bash")
    for sid in ("ui_test_status", "distribute_tests"):
        st.set_step("bug_bash", sid, StepState(status="done"))
    base = ["--config", CONFIG, "--runs-root", str(tmp_path), "notification"]
    scope = ["--release", st.release_id]
    prepare = base + ["prepare"] + scope + ["--source", "step", "--phase", "bug_bash",
                                          "--step", "send_invite"]
    C.save_state(st, str(tmp_path), st.release_id)
    assert cli.main(prepare) == 0
    first = json.loads(capsys.readouterr().out)["notifications"][0]
    claim_args = base + ["claim"] + scope + ["--id", first["id"], "--executor", "test-worker", "--hash"]
    current = datetime.fromisoformat("2026-08-24T12:00:00-07:00")
    assert cli.main(claim_args + [first["hash"]]) == 1
    assert "deadline expired" in json.loads(capsys.readouterr().out)["error"]
    current = datetime.fromisoformat("2026-08-25T10:00:00-07:00")
    assert cli.main(prepare) == 0
    fresh = json.loads(capsys.readouterr().out)["notifications"][0]
    assert fresh["id"] == first["id"] and fresh["hash"] != first["hash"]
    assert fresh["payload"]["start"] == "2026-08-25T12:00:00"
    refreshed = C.load_state(str(tmp_path), st.release_id)
    assert refreshed.notification_deliveries[first["id"]]["superseded"]
    assert cli.main(claim_args + [first["hash"]]) == 1
    capsys.readouterr()
    assert cli.main(claim_args + [fresh["hash"]]) == 0
    claim = json.loads(capsys.readouterr().out)
    assert claim["permission_to_send"]
    assert cli.main(base + ["result"] + scope + ["--id", first["id"], "--execution-id",
        claim["execution_id"], "--outcome", "uncertain", "--evidence", "Simulated timeout"]) == 0
    capsys.readouterr()
    current = datetime.fromisoformat("2026-08-26T10:00:00-07:00")
    assert cli.main(prepare) == 0
    capsys.readouterr()
    saved = C.load_state(str(tmp_path), st.release_id).notification_deliveries[first["id"]]
    assert saved["descriptor"]["hash"] == fresh["hash"] and len(saved["attempts"]) == 1
    assert cli.main(claim_args + [fresh["hash"]]) == 1
    capsys.readouterr()
    # Even explicit positive not-sent recovery cannot silently issue a different meeting.
    assert cli.main(base + ["result"] + scope + ["--id", first["id"], "--execution-id",
        claim["execution_id"], "--outcome", "not_sent", "--evidence", "Owner verified no event",
        "--owner-review"]) == 0
    capsys.readouterr()
    assert cli.main(prepare) == 0
    capsys.readouterr()
    saved = C.load_state(str(tmp_path), st.release_id).notification_deliveries[first["id"]]
    assert saved["status"] == "not_sent" and saved["descriptor"]["hash"] == fresh["hash"]
    assert cli.main(claim_args + [fresh["hash"]]) == 1
    assert "deadline expired" in json.loads(capsys.readouterr().out)["error"]




def test_send_invite_blocks_without_plans():
    """No cloned plans → the invite step blocks."""
    import steps as _steps
    from orchestrator.outcomes import as_dict
    st = ReleaseState(release_id="2026-08", ccd="2026-08-13", owner_email="o@x")
    out = as_dict(_invoke(_steps.get_step("bug_bash", "send_invite").build, st))
    assert out["kind"] == "blocked" and "cloned" in out["reason"]




# ---- Phase 3: activate_chat + record-bugbash-chat ----

def test_activate_chat_composes_needs_skill():
    """Chat activation is a human_action step with live MCP verification + --chat-link fallback."""
    import steps as _steps
    from orchestrator.outcomes import as_dict
    st = ReleaseState(release_id="2026-08", ccd="2026-08-13")
    from tests._meeting import seed_invite
    seed_invite(st)
    out = as_dict(_invoke(_steps.get_step("bug_bash", "activate_chat").build, st))
    assert out["kind"] == "needs_human"
    prompt = out["prompt"]
    assert "August 2026 Release Bug Bash" in prompt
    assert "top-right corner" in prompt and "'Chat'" in prompt
    assert "--chat-link" in prompt and "--confirm-activated" in prompt
    assert "record-bugbash-chat --release 2026-08" in prompt
    assert _steps.get_step("bug_bash", "activate_chat").KIND == "human_action"




def test_activate_chat_blocks_without_ccd():
    import steps as _steps
    from orchestrator.outcomes import as_dict
    out = as_dict(_invoke(_steps.get_step("bug_bash", "activate_chat").build, ReleaseState(release_id="2026-08")))
    assert out["kind"] == "blocked" and "CCD" in out["reason"]




def test_record_bugbash_chat_stores_verified_id_and_marks_done(monkeypatch):
    """Recorder resolves the exact invitation; a bare ID cannot bypass missing evidence."""
    import tempfile, argparse
    from orchestrator import cli_common as _C
    from orchestrator.commands import bugbash_chat as BC
    from steps.bug_bash.activate_chat import stored_chat_id
    from tests._meeting import seed_invite, meeting
    from tools import bugbash_meeting
    from orchestrator.state import StepState
    with tempfile.TemporaryDirectory() as d:
        rid = "2026-08"
        _stub_build_defs("pass")
        st = _active_phase(ReleaseState(release_id=rid, ccd="2026-08-13", ccd_source="confirmed"), "bug_bash")
        phase = next(p for p in Orchestrator(CONFIG, st, step_defaults={}).config["phases"] if p["id"] == "bug_bash")
        for s in phase["steps"]:
            if s["id"] == "activate_chat":
                break
            st.set_step("bug_bash", s["id"], StepState(status="done"))
        seed_invite(st)
        ready = Orchestrator(CONFIG, st, step_defaults={})
        _pass_m365_check(ready)
        _C.save_state(st, d, rid)
        cid = "19:meeting_ABC123@thread.v2"
        monkeypatch.setattr(bugbash_meeting, "resolve", lambda inv, **kwargs: meeting(inv, cid))
        ns = argparse.Namespace(runs_root=d, release=rid, config=CONFIG, as_of=None, chat_id=cid,
                                chat_link=None, confirm_activated=False, review_hash=None,
                                approved_by=None, reason=None)
        assert BC.cmd_record_bugbash_chat(ns) == 0
        again = _C.load_state(d, rid)
        assert again.is_done("bug_bash", "activate_chat")
        assert stored_chat_id(_context(again)) == cid
        chat_step_data = again.get_step("bug_bash", "activate_chat").data
        assert chat_step_data.get("gate_preconditions")
        assert chat_step_data.get("confirmation_preconditions") == chat_step_data["gate_preconditions"]

        # Missing prerequisite state cannot record even a supplied syntactically valid ID.
        st2 = ReleaseState(release_id=rid, ccd="2026-08-13", ccd_source="confirmed")
        _C.save_state(st2, d, rid)
        ns2 = argparse.Namespace(runs_root=d, release=rid, config=CONFIG, as_of=None,
                                 chat_id=None, chat_link=None)
        assert BC.cmd_record_bugbash_chat(ns2) == 1
        after = _C.load_state(d, rid)
        assert not after.is_done("bug_bash", "activate_chat")
        assert after.get_step("bug_bash", "activate_chat").status == "pending"




def test_notify_native_auth_composes_needs_skill():
    """notify_native_auth is an external step: NeedsSkill with the RE-resolution instructions,
    the composed message (linking the Native Auth suite + asking for a confirmation), and the
    recorder follow-up. Seeds the Aug 2026 RE hint from the schedule."""
    import steps as _steps
    from orchestrator.outcomes import as_dict
    st = _na_state()
    out = as_dict(_invoke(_steps.get_step("bug_bash", "notify_native_auth").build, st))
    assert out["kind"] == "needs_skill" and out["tool"] == "record-nativeauth-notify"
    assert out["payload"]["engineer_hint"] == "mmizrak"              # August 2026 from schedule
    assert "planId=3730001" in out["payload"]["content"]            # links the Broker plan
    assert "confirmation" in out["payload"]["content"].lower()
    assert "deliver-step --release 2026-08" in out["payload"]["_gather"]["instructions"]
    assert "release-engineer-schedule" in out["payload"]["_gather"]["schedule_doc"]
    assert _steps.get_step("bug_bash", "notify_native_auth").KIND == "auto_notify"




def test_notify_native_auth_blocks_without_broker_plan():
    import steps as _steps
    from orchestrator.outcomes import as_dict
    st = ReleaseState(release_id="2026-08", ccd="2026-08-13")
    out = as_dict(_invoke(_steps.get_step("bug_bash", "notify_native_auth").build, st))
    assert out["kind"] == "blocked" and "Broker test plan" in out["reason"]




def test_native_engineer_text_without_delivery_receipt_requires_recovery():
    import steps as _steps
    from orchestrator.outcomes import as_dict
    from orchestrator.state import StepState
    st = _na_state()
    st.set_step("bug_bash", "notify_native_auth",
                StepState(status="done", data={"engineer": "silviu.petrescu"}))
    out = as_dict(_invoke(_steps.get_step("bug_bash", "notify_native_auth").build, st))
    assert out["kind"] == "blocked" and "terminal delivery evidence" in out["reason"]




# ---- Phase 3: native_auth_signoff ----

def test_native_auth_signoff_is_owner_attestation():
    """native_auth_signoff is a pure human ATTEST step (owner: human): build() returns a
    NeedsHuman confirmation prompt with no outbound action and no record command — the owner
    tells Scout once sign-off is received and Scout clears it. The prompt names the engineer
    captured in notify_native_auth when present (falls back to a generic reference otherwise)."""
    import steps as _steps
    from orchestrator.outcomes import as_dict
    from orchestrator.state import StepState
    mod = _steps.get_step("bug_bash", "native_auth_signoff")
    assert mod.KIND == "human_attest"
    # Missing release-specific notification evidence cannot support sign-off.
    st = _na_state()
    out = as_dict(_invoke(mod.build, st))
    assert out["kind"] == "blocked"
    # engineer captured upstream → named in the prompt (reused, not re-collected)
    st.set_step("bug_bash", "notify_native_auth",
                StepState(status="done", data={"engineer": "silviu.petrescu"}))
    st.set_step("bug_bash", "clone_plans_broker", StepState(status="done", data={"plan_id": 900}))
    assert _invoke(mod.build, st).kind == "blocked"  # Bare engineer text is not a sent notice.
    from tests.test_phase3_human_contracts import _ready
    st, _ = _ready()
    out2 = as_dict(_invoke(mod.build, st))
    assert out2["kind"] == "needs_human" and out2.get("attest") is True
    assert "sign-off" in out2["prompt"] and "let me know" in out2["prompt"]
    assert "`done --step" not in out2["prompt"]
    assert not out2.get("outbound") and "tool" not in out2
    assert "engineer@example.test" in out2["prompt"]




# ---- Phase 3: bugbash_updates (periodic poster) ----

def test_bugbash_holidays_and_working_window():
    """US federal holidays are hardcoded (with observed shifts); is_working_time is a
    weekday, not-a-holiday, 09:00–18:00 gate."""
    from datetime import datetime
    from tools import bugbash as BB
    h = BB.us_holidays(2026)
    assert BB.date(2026, 7, 3) in h          # July 4 (Sat) observed Fri Jul 3
    assert BB.date(2026, 11, 26) in h        # Thanksgiving (4th Thu)
    assert BB.date(2026, 12, 25) in h        # Christmas
    assert BB.is_working_time(datetime(2026, 8, 21, 10))     # Fri 10am
    assert not BB.is_working_time(datetime(2026, 8, 21, 8))  # before 9
    assert not BB.is_working_time(datetime(2026, 8, 21, 18)) # 18:00 = closed
    assert not BB.is_working_time(datetime(2026, 8, 22, 10)) # Saturday
    assert not BB.is_working_time(datetime(2026, 7, 3, 10))  # observed holiday




def test_bugbash_render_mentions_finished_and_complete():
    """render_update @mentions (with <at id>) only owners with remaining tests; lists
    every test (unresolved first), including all cases under finished owners without
    mentions; all_complete flips when 0 remain."""
    from tools import bugbash as BB
    prog = {"total": 4, "done": 2, "remaining": 2, "unassigned": 0, "owners": {
        "a@x": {"name": "Alice", "total": 2, "done": 0, "remaining": 2, "tests": [
            {"id": "101", "name": "Login", "url": "u101", "state": "notrun", "products": ["Broker"]},
            {"id": "102", "name": "MFA", "url": "u102", "state": "failed", "products": ["Authenticator"]}]},
        "b@x": {"name": "Bob", "total": 2, "done": 2, "remaining": 0, "tests": [
            {"id": "201", "name": "X", "url": "u201", "state": "passed", "products": ["Broker"]},
            {"id": "202", "name": "Y", "url": "u202", "state": "na", "products": ["Authenticator"]}]}}}
    html, mentions = BB.render_update(prog, "August 2026",
                                      [{"name": "Broker plan", "url": "bp"}],
                                      {"a@x": {"id": "11111111-1111-1111-1111-111111111111", "name": "Alice"}})
    assert len(mentions) == 1 and mentions[0]["mentionText"] == "Alice"
    assert mentions[0]["mentioned"]["user"]["id"] == "11111111-1111-1111-1111-111111111111"
    assert '<at id="0">Alice</at>' in html                          # id matches mentions[0]
    # the FAILED test is surfaced (Option A) with a link, and ordered before the not-run one
    assert '<a href="u102">102</a>' in html and '<li>❌ <b>[Authenticator]</b>' in html
    assert html.index("102") < html.index("101")                   # failed listed first
    assert "all 2 tests completed" in html and "<at" not in html.split("Bob")[0][-40:]
    assert html.count("<li>") == 4 and '<li>✅ <b>[Broker]</b>' in html and '<li>➖ <b>[Authenticator]</b>' in html
    assert not BB.all_complete(prog)
    prog["done"], prog["remaining"] = 4, 0
    prog["owners"]["a@x"].update(done=2, remaining=0)
    assert BB.all_complete(prog)




def test_bugbash_updates_blocks_without_chat():
    """bugbash_updates blocks until the meeting chat is activated (no chat_id)."""
    import steps as _steps
    from orchestrator.outcomes import as_dict
    st = _bb_updates_state(chat_id=None)
    out = as_dict(_invoke(_steps.get_step("bug_bash", "bugbash_updates").build, st))
    assert out["kind"] == "blocked" and "chat" in out["reason"].lower()




def test_bugbash_updates_composes_needs_skill():
    """With the chat activated + progress injected, the first update is a NeedsSkill send to
    the stored chat carrying content + canonical Graph mentions, recorded as bugbash_updates."""
    import steps as _steps
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    st = _bb_updates_state()
    _active_phase(st, "bug_bash")
    prog = {"total": 2, "done": 0, "remaining": 2, "unassigned": 0, "owners": {
        "a@x": {"name": "Alice", "total": 2, "done": 0, "remaining": 2, "tests": [
            {"id": "1", "name": "T1", "url": "u1", "state": "notrun", "products": ["Broker"]},
            {"id": "2", "name": "T2", "url": "u2", "state": "notrun", "products": ["Authenticator"]}]}}}
    with mockctx.active({"progress": prog, "people": {
            "a@x": {"id": "11111111-1111-1111-1111-111111111111", "name": "Alice"}}}):
        out = as_dict(_invoke(_steps.get_step("bug_bash", "bugbash_updates").build, st))
    assert out["kind"] == "needs_skill" and out["tool"] == "workiq_send_chat_message"
    assert out["payload"]["chatId"] == "19:meeting_X@thread.v2"
    assert out["payload"]["mentions"][0]["mentionText"] == "Alice"
    assert out["payload"]["mentions"][0]["mentioned"]["user"]["id"] == "11111111-1111-1111-1111-111111111111"
    assert "_mentions" not in out["payload"]
    assert "_automation" not in out["payload"]
    assert out["notification"]["completion"]["status"] == "in_flight"
    assert out["notification"]["completion"]["data"]["posts_sent"] == 1
    assert "August 2026 Bug Bash" in out["payload"]["content"]
    assert out["record_as"] == "bugbash_updates" and out["outbound"] is True
    assert _steps.get_step("bug_bash", "bugbash_updates").KIND == "auto_notify"
    assert _steps.get_step("bug_bash", "bugbash_updates").POLLABLE is True


def test_bugbash_updates_stays_in_flight_across_multiple_posts_until_marked_complete(tmp_path, monkeypatch):
    """Step 7 (`bugbash_updates`) stays `in_flight` across multiple periodic posts, reuses
    `cached_people`, respects the 3h cooldown (unless `force=True`), never triggers a 4h
    stall alert in `release-drainer`, and unlocks `remove_rc_tags_gate` when marked complete."""
    from datetime import datetime, timedelta, timezone
    from orchestrator import cli_common as _C, drain as _D, environment as _mocks_mod
    from orchestrator.commands.deliver_cmd import deliver_one_step, drain_auto_notifications
    from orchestrator.dispatch import decorate_handoff_contract

    st = _bb_updates_state()
    _active_phase(st, "bug_bash")
    for dep_step in ("clone_plans_broker", "clone_plans_auth", "ui_test_status", "distribute_tests", "send_invite", "activate_chat", "notify_native_auth", "native_auth_signoff"):
        existing = st.get_step("bug_bash", dep_step)
        if existing.status != "done":
            existing.status = "done"
            st.set_step("bug_bash", dep_step, existing)
    rid = st.release_id
    _C.save_state(st, str(tmp_path), rid)

    prog_step1 = {"total": 4, "done": 1, "remaining": 3, "unassigned": 0, "owners": {
        "a@x": {"name": "Alice", "total": 4, "done": 1, "remaining": 3, "tests": [
            {"id": "1", "name": "T1", "url": "u1", "state": "notrun", "products": ["Broker"]}]}}}
    sent_msgs = []
    fake_mcp = lambda srv, tool, args: sent_msgs.append((srv, tool, args)) or {"id": f"msg-{len(sent_msgs)}"}

    # 1) Post #1 (with `people` resolved once -> cached in `step.data["cached_people"]`): step transitions `pending -> in_flight`!
    monkeypatch.setattr(_mocks_mod, "load_step_defaults", lambda *a, **k: {
        "bug_bash.bugbash_updates": {
            "progress": prog_step1,
            "people": {"a@x": {"id": "11111111-1111-1111-1111-111111111111", "name": "Alice"}},
            "now": "2026-08-18T09:05:00-07:00",
        }
    })
    r1 = drain_auto_notifications(str(tmp_path), rid, CONFIG, mcp_caller=fake_mcp)
    assert len(r1) == 1 and r1[0]["status"] == "done"
    st1 = _C.load_state(str(tmp_path), rid)
    rec1 = st1.get_step("bug_bash", "bugbash_updates")
    assert rec1.status == "in_flight"
    assert rec1.data["posts_sent"] == 1
    assert rec1.data["cached_people"]["chat_id"] == "19:meeting_X@thread.v2"
    assert len(sent_msgs) == 1

    # 2) Within 3h cooldown (1 hour later, WITHOUT `people` mock — proving `cached_people` + cooldown): returns `in_flight` without resending!
    rec1.data["last_posted_at"] = datetime.fromisoformat("2026-08-18T09:05:00-07:00").astimezone(timezone.utc).isoformat()
    st1.set_step("bug_bash", "bugbash_updates", rec1)
    _C.save_state(st1, str(tmp_path), rid)
    monkeypatch.setattr(_mocks_mod, "load_step_defaults", lambda *a, **k: {
        "bug_bash.bugbash_updates": {
            "progress": prog_step1,
            "now": "2026-08-18T10:15:00-07:00",
        }
    })
    r_cool = deliver_one_step(str(tmp_path), rid, CONFIG, "bug_bash", "bugbash_updates", mcp_caller=fake_mcp)
    assert r_cool["status"] == "in_flight"
    assert len(sent_msgs) == 1

    # 3) After 3h+ cooldown (1:00 PM working hours, NO `people` mock!): reuses `cached_people` and posts Update #2 while staying `in_flight`!
    prog_step2 = {**prog_step1, "done": 2, "remaining": 2}
    monkeypatch.setattr(_mocks_mod, "load_step_defaults", lambda *a, **k: {
        "bug_bash.bugbash_updates": {
            "progress": prog_step2,
            "now": "2026-08-18T13:10:00-07:00",
        }
    })
    r2 = drain_auto_notifications(str(tmp_path), rid, CONFIG, mcp_caller=fake_mcp)
    assert len(r2) == 1 and r2[0]["status"] == "done"
    assert len(sent_msgs) == 2
    st2 = _C.load_state(str(tmp_path), rid)
    rec2 = st2.get_step("bug_bash", "bugbash_updates")
    assert rec2.status == "in_flight"
    assert rec2.data["posts_sent"] == 2
    assert "Update #2 posted (2/4 done, 2 remaining" in rec2.note

    # 4) Verify `LONG_RUNNING_IN_FLIGHT`: even after 10 hours in `in_flight`, `_actionable_waiting_items` NEVER flags it as a 4h stalled pipeline!
    _, orch2 = _C.load_orch(str(tmp_path), rid, CONFIG)
    waiting = _D.classify_waiting(orch2, datetime.now(timezone.utc) + timedelta(hours=10))
    assert _D._actionable_waiting_items(waiting) == []

    # 5) Owner prompt offers `Mark complete` / `Post an immediate update now` / `Keep active`,
    #    and running `complete-manually` closes Step 7 (`in_flight -> done`) and unlocks `remove_rc_tags_gate`!
    from orchestrator import cli as _cli
    rep = decorate_handoff_contract(orch2.status_report())
    assert rep["owner_prompt"]["kind"] == "active_recurring_step"
    assert rep["owner_prompt"]["answers"][0]["action"] == "complete-manually"
    assert _cli.main([
        "--config", CONFIG,
        "--runs-root", str(tmp_path),
        "complete-manually",
        "--release", rid,
        "--phase", "bug_bash",
        "--step", "bugbash_updates",
        "--note", "Release engineer signed off Bug Bash updates",
    ]) == 0
    _, orch3 = _C.load_orch(str(tmp_path), rid, CONFIG)
    assert orch3.state.get_step("bug_bash", "bugbash_updates").status == "done"
    assert orch3.status_report()["gate"]["step"] == "remove_rc_tags_gate"




def test_bugbash_updates_done_when_all_complete():
    """If every test is already complete when the step is reached, it just completes (no
    poller needed) rather than posting an empty update."""
    import steps as _steps
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    st = _bb_updates_state()
    prog = {"total": 2, "done": 2, "remaining": 0, "unassigned": 0, "owners": {
        "a@x": {"name": "Alice", "total": 2, "done": 2, "remaining": 0, "tests": []}}}
    with mockctx.active({"progress": prog}):
        out = as_dict(_invoke(_steps.get_step("bug_bash", "bugbash_updates").build, st))
    assert out["kind"] == "done" and "complete" in out["note"].lower()




def test_bugbash_render_marks_auto_failed_auth_as_triage():
    """Automation triage renders in its own dedicated section without per-row `(Automation triage)` clutter."""
    from tools import bugbash as BB
    prog = {"total": 3, "done": 0, "remaining": 3, "auto_failed_remaining": 1,
            "auto_failed_remaining_by_product": {"Authenticator": 1},
            "unassigned": 0, "owners": {
        "o@x": {"name": "Owner", "total": 3, "done": 0, "remaining": 3, "tests": [
            {"id": "2916347", "name": "Passkey reg", "url": "uA", "state": "failed", "auto_failed": True,
             "products": ["Authenticator"]},
            {"id": "50", "name": "Manual T", "url": "uM", "state": "notrun", "auto_failed": False,
             "products": ["Broker"]},
            {"id": "51", "name": "Manual F", "url": "uF", "state": "failed", "auto_failed": False,
             "products": ["Broker"]}]}}}
    html, mentions = BB.render_update(prog, "August 2026", [{"name": "Broker", "url": "b"}],
                                     {"o@x": {"id": "11111111-1111-1111-1111-111111111111", "name": "Owner"}})
    assert "Manual Test Pass" in html and "Automation Failure Triage" in html
    assert "Authenticator: 1 remaining" in html
    assert "(Automation triage)" not in html                          # no repeated suffix per row
    assert "2916347" in html and "50" in html and "51" in html         # all three listed
    assert "⬜ Not run" in html and "❌ Failed" in html                  # legend remains explicit
    assert "<table" not in html.lower()                               # zero table boxes in Teams
    # Manual section comes first (failed manual before notrun), followed by dedicated Automation Failure Triage
    assert html.index("Manual F") < html.index("50</a> — Manual T") < html.index("2916347")
    assert len(mentions) == 1 and mentions[0]["mentionText"] == "Owner"
    assert mentions[0]["mentioned"]["user"]["id"] == "11111111-1111-1111-1111-111111111111"




def test_bugbash_updates_passes_automation_classification_and_failures_to_gather(monkeypatch):
    """Progress gets the same automated set as distribution and retains applied failure triage."""
    from steps.bug_bash import bugbash_updates as BU
    from orchestrator.state import StepState
    st = _bb_updates_state()
    from tests._auth_evidence import auth_snapshot
    rc = current_rc(rc=1)
    rc["auth"] = auth_snapshot(rows={
        "Firebase Test Lab - UIAutomator E2E": [("test_2916347_x", "Failed"),
                                               ("test_2916524_y", "Failed"),
                                               ("test_1579395_z", "Passed")]})
    st.pipeline_runs = {"rcs": [rc]}
    st.set_step("bug_bash", "clone_plans_broker",
                StepState(status="done", data={"plan_id": "900", "ui_suite_id": 901}))
    st.set_step("bug_bash", "clone_plans_auth", StepState(status="done", data={"suite_id": 714999}))
    publish(st)
    captured = {}
    from tools import bugbash as BB
    def gather(*args, **kwargs):
        captured.update(kwargs)
        return True, {"ok": 1}, ""
    monkeypatch.setattr(BB, "gather_progress", gather)
    ok, _prog, _ = BU.gather(_context(st))
    assert ok and captured["auto_failed_ids"] == [2916347, 2916524]
    assert captured["auth_automated_ids"] == [1579395, 2916347, 2916524]
    from steps.bug_bash.ui_results import completed_result
    assert captured["broker_ui_result"] == completed_result(_context(st))["broker"]




def test_clone_plans_name_override_knob():
    """The `name` mock knob overrides the derived plan/suite name (safe 'TEST ...' runs)."""
    st, out = _bb_build("clone_plans_broker",
                        {"name": "TEST Android Monthly Release - Aug 2026", "clone_id": "1"})
    assert "TEST Android Monthly Release - Aug 2026" in out["note"]
    st2, out2 = _bb_build("clone_plans_auth",
                          {"name": "TEST Android/release/08/2026", "existing": None, "create_id": "2"})
    assert "TEST Android/release/08/2026" in out2["note"]


def test_rerunning_activate_chat_resets_passive_in_flight_bugbash_updates_without_false_block():
    """Passive `in_flight` pollers (`execution=None`) reset cleanly to `pending` (not `blocked`
    with `execution None`) and evict stale delivery metadata when `activate_chat` is rerun, while
    genuinely owned executions (`execution != None`) remain quarantined."""
    from orchestrator.state import StepState
    from tests._meeting import seed_invite

    st = _active_phase(
        ReleaseState(release_id="2026-08", ccd="2026-08-13", owner_email="owner@microsoft.com"),
        "bug_bash",
    )
    for sid in ("clone_plans_broker", "clone_plans_auth", "ui_test_status", "distribute_tests"):
        st.set_step("bug_bash", sid, StepState(status="done", data={"plan_id": 900, "suite_id": 901}))
    seed_invite(st, chat_id="19:meeting_FIRST@thread.v2")
    st.set_step(
        "bug_bash",
        "bugbash_updates",
        StepState(
            status="in_flight",
            execution=None,
            data={"posts_sent": 1, "last_posted_at": "2026-08-13T17:00:00Z", "notification_id": "old-post"},
        ),
    )
    st.set_step(
        "bug_bash",
        "notify_native_auth",
        StepState(
            status="done",
            data={"engineer": "mmizrak@microsoft.com", "engineer_source": "doc", "notification_id": "old-dm"},
        ),
    )

    orch = Orchestrator(CONFIG, st, step_defaults={})
    res = orch.rerun_task("bug_bash", "activate_chat", reason="Rebind live meeting chat", confirmed_by="owner@microsoft.com", cli=True)
    assert res.changed

    upd = st.get_step("bug_bash", "bugbash_updates")
    assert upd.status == "pending"
    assert "execution None" not in (upd.note or "")
    assert "posts_sent" not in upd.data and "notification_id" not in upd.data

    na = st.get_step("bug_bash", "notify_native_auth")
    assert na.status == "pending"
    assert "engineer" not in na.data and "notification_id" not in na.data

    # Safety check: a step with an active owned execution (`execution != None`) STILL blocks on invalidation
    seed_invite(st, chat_id="19:meeting_SECOND@thread.v2")
    st.set_step(
        "bug_bash",
        "bugbash_updates",
        StepState(
            status="running",
            execution={"id": "live-exec-99", "owner": "worker", "started_at": "2026-08-13T18:00:00+00:00"},
        ),
    )
    orch2 = Orchestrator(CONFIG, st, step_defaults={})
    res2 = orch2.rerun_task("bug_bash", "activate_chat", reason="Active writer check", confirmed_by="owner@microsoft.com", cli=True)
    assert res2.changed
    quarantined = st.get_step("bug_bash", "bugbash_updates")
    assert quarantined.status == "blocked"
    assert "live-exec-99" in (quarantined.note or "")


def test_on_demand_bugbash_updates_force_send_after_owner_rerun_preserves_valid_in_flight_refresh_baseline(
    tmp_path, monkeypatch
):
    """Regression test: after an owner `rerun_task` on `bugbash_updates` leaves `invalidated_at`
    set on Update #1 (`in_flight`), clicking 'Send Progress Update Now' (`deliver_one_step` with
    `param=['force=true']`) for Update #2 and Update #3 must validate `previous_status == 'in_flight'`
    cleanly without wedging in `running`."""
    from orchestrator import cli_common as _C, delivery as _D, environment as _env_mod
    from orchestrator.delivery_runner import deliver_one_step
    from orchestrator.invariants import validate_snapshot
    from orchestrator.state import StepState

    st = _bb_updates_state()
    _active_phase(st, "bug_bash")
    for dep_step in (
        "clone_plans_broker",
        "clone_plans_auth",
        "ui_test_status",
        "distribute_tests",
        "send_invite",
        "activate_chat",
        "notify_native_auth",
        "native_auth_signoff",
    ):
        rec = st.get_step("bug_bash", dep_step)
        if rec.status != "done":
            rec.status = "done"
            st.set_step("bug_bash", dep_step, rec)

    orch = Orchestrator(CONFIG, st, step_defaults={})
    assert orch.rerun_task(
        "bug_bash", "bugbash_updates", reason="Owner rerun test", confirmed_by=st.owner_email, cli=True
    ).changed
    rid = st.release_id
    _C.save_state(st, str(tmp_path), rid)

    prog = {
        "total": 4,
        "done": 1,
        "remaining": 3,
        "unassigned": 0,
        "owners": {
            "a@x": {
                "name": "Alice",
                "total": 4,
                "done": 1,
                "remaining": 3,
                "tests": [{"id": "1", "name": "T1", "url": "u1", "state": "notrun", "products": ["Broker"]}],
            }
        },
    }
    monkeypatch.setattr(
        _env_mod,
        "load_step_defaults",
        lambda *_a, **_kw: {
            "bug_bash.bugbash_updates": {
                "progress": prog,
                "people": {"a@x": {"id": "11111111-1111-1111-1111-111111111111", "name": "Alice"}},
                "now": "2026-08-18T10:00:00-07:00",
            }
        },
    )
    sent = []
    fake_mcp = lambda srv, tool, args: sent.append((srv, tool, args)) or {"id": f"msg-{len(sent)}"}

    # Update #1 (initial post after owner rerun -> `in_flight` with `invalidated_at` preserved)
    r1 = deliver_one_step(str(tmp_path), rid, CONFIG, "bug_bash", "bugbash_updates", mcp_caller=fake_mcp)
    assert r1["status"] == "done"

    # Update #2 (`Send Progress Update Now` -> `force=true` while `in_flight` + `invalidated_at` set)
    r2 = deliver_one_step(
        str(tmp_path), rid, CONFIG, "bug_bash", "bugbash_updates", param=["force=true"], mcp_caller=fake_mcp
    )
    assert r2["status"] == "done"

    # Update #3 (back-to-back `Send Progress Update Now`)
    r3 = deliver_one_step(
        str(tmp_path), rid, CONFIG, "bug_bash", "bugbash_updates", param=["force=true"], mcp_caller=fake_mcp
    )
    assert r3["status"] == "done"
    assert len(sent) == 3

    final_st = _C.load_state(str(tmp_path), rid)
    final_orch = Orchestrator(CONFIG, final_st, step_defaults={})
    assert [v for v in validate_snapshot(final_st, final_orch.workflow) if v.severity == "error"] == []
    upd = final_st.get_step("bug_bash", "bugbash_updates")
    assert upd.status == "in_flight"
    assert upd.execution is None
    assert upd.data["posts_sent"] == 3


def test_owner_triage_reassigns_unavailable_owners_to_release_owner():
    """Automation failures owned by non-roster, OOF, OCE, or excluded engineers are
    reassigned to the Release Owner with original_assignee + reassigned_reason recorded;
    available team members and the Release Owner keep their own failures."""
    from types import SimpleNamespace
    from steps.bug_bash import distribute_tests as DT

    ui_data = {
        "fill_status": "completed",
        "broker": {
            "failed_case_ids": [101, 102, 103, 104, 105, 106],
            "assigned_testers": {
                "101": "active@microsoft.com",
                "102": "former@microsoft.com",
                "103": "oof_dev@microsoft.com",
                "104": "oce_dev@microsoft.com",
                "105": "mgr@microsoft.com",
                "106": "owner@microsoft.com",
            },
        },
        "auth": {
            "failed_case_ids": [201],
            "automated_case_ids": [201],
            "target": {"layout": "partitioned"},
            "assigned_testers": {"201": "former@microsoft.com"},
        },
    }
    ctx = SimpleNamespace(
        release=SimpleNamespace(owner_email="owner@microsoft.com"),
        input=lambda name, default=None: default,
        evidence=SimpleNamespace(step=lambda p, s: SimpleNamespace(data=ui_data)),
    )
    # Patch completed_result lookup on the lightweight context via direct monkeypatch
    orig_completed = DT.completed_result
    DT.completed_result = lambda _c: ui_data
    try:
        triage = DT._owner_triage(
            ctx,
            cases=[{"id": 201, "tags": []}],
            cfg={"authenticator": {"triage_tags": ["Blocked"]}},
            roster_upns={"active@microsoft.com", "oof_dev@microsoft.com", "oce_dev@microsoft.com", "owner@microsoft.com"},
            always_excluded={"mgr@microsoft.com"},
            oce="oce_dev@microsoft.com",
            oof={"oof_dev@microsoft.com"},
        )
    finally:
        DT.completed_result = orig_completed

    # Available team member + Release Owner keep their own failures
    assert triage["B:101"]["assignee"] == "active@microsoft.com"
    assert "original_assignee" not in triage["B:101"]
    assert triage["B:106"]["assignee"] == "owner@microsoft.com"
    assert "original_assignee" not in triage["B:106"]

    # Unavailable owners are reassigned to Release Owner with provenance
    assert triage["B:102"]["assignee"] == "owner@microsoft.com"
    assert triage["B:102"]["original_assignee"] == "former@microsoft.com"
    assert triage["B:102"]["reassigned_reason"] == "not on current team roster"

    assert triage["B:103"]["assignee"] == "owner@microsoft.com"
    assert triage["B:103"]["original_assignee"] == "oof_dev@microsoft.com"
    assert triage["B:103"]["reassigned_reason"] == "OOF"

    assert triage["B:104"]["assignee"] == "owner@microsoft.com"
    assert triage["B:104"]["original_assignee"] == "oce_dev@microsoft.com"
    assert triage["B:104"]["reassigned_reason"] == "OCE"

    assert triage["B:105"]["assignee"] == "owner@microsoft.com"
    assert triage["B:105"]["original_assignee"] == "mgr@microsoft.com"
    assert triage["B:105"]["reassigned_reason"] == "excluded"

    assert triage["A:201"]["assignee"] == "owner@microsoft.com"
    assert triage["A:201"]["original_assignee"] == "former@microsoft.com"
    assert triage["A:201"]["reassigned_reason"] == "not on current team roster"


def test_render_update_flaky_guidance_and_strikethrough_reassigned_owner():
    """Automation Failure Triage copy documents flaky-test fix + manual execution,
    notes unavailable-owner fallback to Release Owner, and strikes through original owners."""
    from tools import bugbash as BB

    prog = {
        "total": 1,
        "done": 0,
        "remaining": 1,
        "auto_failed_remaining_by_product": {"Broker": 1},
        "owners": {
            "owner@microsoft.com": {
                "name": "Pedro",
                "total": 1,
                "done": 0,
                "remaining": 1,
                "tests": [
                    {
                        "id": "1400731",
                        "name": "Broker Sign-In",
                        "url": "https://ado/1400731",
                        "state": "failed",
                        "products": ["Broker"],
                        "auto_failed": True,
                    }
                ],
            }
        },
    }
    html, _ = BB.render_update(
        prog,
        "August 2026",
        [{"name": "Broker test plan", "url": "https://ado/plan"}],
        {"owner@microsoft.com": {"id": "11111111-1111-1111-1111-111111111111", "name": "Pedro"}},
        triage_reassignments={
            "1400731": {
                "case_key": "B:1400731",
                "original_upn": "former@microsoft.com",
                "original_name": "Former Engineer",
                "assigned_upn": "owner@microsoft.com",
                "reason": "not on current team roster",
            }
        },
    )
    assert "flaky" in html
    assert "execute the test manually on a device" in html
    assert "reassigned to the Release Owner" in html
    assert "<s>Former Engineer</s> (not on current team roster → Release Owner)" in html


def test_render_update_separates_blocked_tagged_owner_review_section():
    """Blocked-tagged manual cases render in their own Release Owner Review section,
    separate from Manual Test Pass and Automation Failure Triage, without duplicate @mentions."""
    from tools import bugbash as BB

    prog = {
        "total": 2,
        "done": 0,
        "remaining": 2,
        "auto_failed_remaining_by_product": {"Broker": 1},
        "owners": {
            "owner@microsoft.com": {
                "name": "Pedro",
                "total": 2,
                "done": 0,
                "remaining": 2,
                "tests": [
                    {
                        "id": "1400731",
                        "name": "Broker Sign-In",
                        "url": "https://ado/1400731",
                        "state": "failed",
                        "products": ["Broker"],
                        "auto_failed": True,
                    },
                    {
                        "id": "1579394",
                        "name": "[USGov] Add MFA via QR code",
                        "url": "https://ado/1579394",
                        "state": "notrun",
                        "products": ["Authenticator"],
                        "auto_failed": False,
                    },
                ],
            }
        },
    }
    html, mentions = BB.render_update(
        prog,
        "August 2026",
        [{"name": "Broker test plan", "url": "https://ado/plan"}],
        {"owner@microsoft.com": {"id": "11111111-1111-1111-1111-111111111111", "name": "Pedro"}},
        blocked_triage_ids=["1579394"],
    )
    assert "Manual Test Pass" not in html
    assert "Automation Failure Triage" in html
    assert "Blocked-Tagged Cases (Release Owner Review)" in html
    assert "Blocked Review: <b>0/1</b>" in html
    assert "[USGov] Add MFA via QR code" in html
    # Owner is mentioned at most once across Triage + Blocked Review sections
    assert len(mentions) == 1


