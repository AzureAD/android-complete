"""Unit + flow-replay tests for the Release Orchestrator (X4+X5).


Run from release-agent: python -m pytest -q tests/test_core.py
See README.md for isolated temporary state/lock cleanup and full-suite usage.

"""
from tests._context import context as _context, invoke as _invoke, pipeline as _pipeline

import os

import sys

import tempfile


HERE = os.path.dirname(os.path.abspath(__file__))

ROOT = os.path.dirname(HERE)

sys.path.insert(0, ROOT)


from orchestrator.state import ReleaseState, StepState

from tests._context import fresh_orchestrator as Orchestrator

from orchestrator import cli_common as C

from orchestrator import environment as _mocks_mod
from tests._auth_evidence import capture as _auth_capture, auth_test as _auth_test


CONFIG = os.path.join(ROOT, "config", "phases.yaml")


def _enable_memory_checkpoints(state):
    """Unit-flow persistence seam; production effects require the real locked checkpoint."""
    state._checkpoint = lambda: None
    return state


def _register_automation(registry, automation_id, name, **kwargs):
    """Test helper for the required prepare -> observed-adopt lifecycle."""
    from tests._automation import spec, observed
    kwargs = dict(kwargs)
    kwargs.setdefault("slug", automation_id)
    kwargs.setdefault("schedule", "every 1 hour")
    provider = spec(name, kwargs["schedule"])
    entry = registry.prepare(name, spec=provider, **kwargs)
    return registry.reconcile_create(
        entry["key"], observed({"id": automation_id, "spec": provider}), spec=provider,
    )["entry"]


# Make tests hermetic: stub the AUTO verifier so it never hits az / the network.
# Auto verifiers return pass/fail (no half-measures). Default: pass, so the gate
# can clear in flow tests. Individual tests override this to test failure.
import phases.readiness_verifiers as _rv

from phases.readiness_verifiers import VerifyResult

def _bd_result(status):
    def _fn(item):
        details = [{"name": c.get("name", str(c.get("id"))), "url": c.get("url"),
                    "ok": status == "pass", "detail": "stubbed"}
                   for c in item.get("checks", [])]
        return VerifyResult(status, f"stubbed {status}", details)
    return _fn


def _m365_verifier_result(status="pass"):
    def _fn(item, state=None):
        from orchestrator import m365_capabilities as M
        extra = {"capability_binding": M.binding(state)} if state is not None and status == "pass" else {}
        return _rv.VerifyResult(status, f"stubbed ({status})", [], extra=extra)
    return _fn


_rv.REGISTRY = {
    "build_defs": _bd_result("pass"),
    "ccd_confirmed": _bd_result("pass"),
    "mcp_servers": _bd_result("pass"),
    "m365_capabilities": _m365_verifier_result("pass"),
    "teams_notify": _bd_result("pass"),
    "kusto_access": _bd_result("pass"),
    "oncall": _bd_result("pass"),
    "play_console_api": _bd_result("pass"),
}



# Safe-agent profile: injected inputs so Phase-0 agents run their REAL logic
# offline (no network / no ADO write) during run_until_gate. Replaces what the old
# removed simulate branches used to do — now offline via injected inputs.
def _recent_iso():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")



_SAFE_AGENTS = {
    "preflight.lockdown": {
        "outcome": "done",
        "note": "No Production CCOA lockdown overlaps the release window (test).",
    },
    "preflight.cg": {"alerts": []},                                     # → 0 active → pass
    "preflight.oneauth_access": {
        "outcome": "done",
        "note": "OneAuth write access confirmed (test)",
    },
    "preflight.cron": {
        "outcome": "done",
        "note": "Code Complete Calendar Checker is scheduled and firing (test).",
    },
    "preflight.breaking": {"changelog": "vNext\n----\n- [MINOR] x (#1)\nVersion 1.0.0\n"},  # no [MAJOR] → pass
    # Phase-2 build_verify agent steps — injected offline inputs so they pass without az.
    "build_verify.checker_fired": {
        "triggering": {"run": {"id": 1678599, "queueTime": "2026-07-08T06:00:00Z"},
                       "result": "succeeded"}},
    "build_verify.orchestrator_health": {
        "run": {"id": 1678611, "tags": ["AuthenticatorBranch=release-2026-07-08",
                                        "NextCommonVersion=1.0.0", "NextMsalVersion=1.0.0",
                                        "NextBrokerVersion=1.0.0"]},
        "stages": [
            {"name": "Validate Branch and Versions availability", "state": "completed", "result": "succeeded"},
            {"name": "Create Release Branches", "state": "completed", "result": "succeeded"},
            {"name": "Trigger RC Testing", "state": "completed", "result": "succeeded"},
            {"name": "Remove RC Tags", "state": "pending", "result": None},
        ]},
    "build_verify.mrwp_ecs": {
        "mrwp_id": "900001",
        "stages": [{"name": "Build", "state": "completed", "result": "succeeded"},
                   {"name": "UI Automation", "state": "completed", "result": "failed"}],
        "tests": {"total": 100, "passed": 96, "failed": 4,
                  "count_basis": "distinct_tests_pass_any", "failed_suites": [],
                  "categories": {"ui": {"total": 100, "passed": 96, "failed": 4}}}},
    "build_verify.mrwp_local": {
        "mrwp_id": "900002",
        "stages": [{"name": "Build", "state": "completed", "result": "succeeded"},
                   {"name": "UI Automation", "state": "completed", "result": "failed"}],
        "tests": {"total": 100, "passed": 98, "failed": 2,
                  "count_basis": "distinct_tests_pass_any", "failed_suites": [],
                  "categories": {"ui": {"total": 100, "passed": 98, "failed": 2}}}},
    "build_verify.auth_ecs": {
        "auth_build": {"build_id": 900010, "rc": 1, "version": "0.0.02468-rc-RC1-ecs",
                       "status": "completed", "result": "succeeded"}},
    "build_verify.auth_ecs_ui": {
        "test_build": 900011,
        "stages": [
            {"name": "Validate post-build test configuration", "state": "completed", "result": "succeeded"},
            {"name": "Run app-module UI automation", "state": "completed", "result": "succeeded"},
            {"name": "Run standalone UIAutomator E2E tests", "state": "completed", "result": "failed"},
        ],
        "suites": {
            "Firebase Test Lab - UIAutomator E2E Tests":
                {"present": True, "passed": 96, "failed": 4, "total": 100, "pct": 96.0},
            "Firebase Test Lab - Monthly UI Tests":
                {"present": True, "passed": 306, "failed": 0, "total": 306, "pct": 100.0}}},
    "build_verify.rc_report_generate": {"outcome": "done", "note": "RC verification report generated (test)"},
    "build_verify.rc_report_notify": {"outcome": "done", "note": "RC report summary posted to Scout bot (test)"},
    # Phase-2 telemetry_verify — scout Kusto check; short-circuit so flow tests never hit the MCP.
    "build_verify.telemetry_verify": {"outcome": "done", "note": "bug-bash telemetry verified (test)"},
    # Phase-3 bug_bash clone steps — real agents; keep flow tests offline.
    "bug_bash.clone_plans_broker": {"outcome": "done", "note": "broker plan cloned (test)"},
    "bug_bash.clone_plans_auth": {"outcome": "done", "note": "auth suite created (test)"},
    "bug_bash.distribute_tests": {"outcome": "done", "note": "tests distributed (test)"},
    "bug_bash.ui_test_status": {"outcome": "done", "note": "UI automation results filled (test)"},
    "bug_bash.send_invite": {"outcome": "done", "note": "bug bash invite sent (test)"},
    "bug_bash.notify_native_auth": {"outcome": "done", "note": "native auth RE notified (test)"},
    "bug_bash.activate_chat": {"outcome": "done", "note": "meeting chat activated (test)"},
    "bug_bash.bugbash_updates": {"outcome": "done", "note": "first bug-bash update posted (test)"},
    "bug_bash.native_auth_signoff": {"outcome": "done", "note": "native auth sign-off recorded (test)"},
    # Phase-4 first gate — show the exact pending gate without a provider read.
    "finalize.remove_rc_tags_gate": {
        "approval": {
            "approval_id": "remove-rc-tags-test",
            "build_id": 900020,
            "stage": "Remove RC Tags",
            "build_url": "https://example.invalid/build/900020",
        },
        "stage_state": {"state": "pending", "result": None},
    },
    "finalize.orchestrator_finalization": {
        "stage": "ready",
        "final": {
            "orchestrator_run_id": 1690355,
            "mrwp_run_id": 1692575,
        },
    },
    # Phase-4 finalize scout post — short-circuit so flow tests never hit Teams.
    "finalize.release_announcement": {"outcome": "done", "note": "release announced (test)"},
    # Phase-4 verify_pub — real agent (Maven Central HEADs). Short-circuit for flow tests.
    "finalize.verify_pub": {"outcome": "done", "note": "maven central verified (test)"},
    # Phase-4 finalize integ_prs — real agent (gh/az/git). Short-circuit so flow tests
    # never hit the network; dedicated integ_prs tests exercise its real logic offline.
    "finalize.integ_prs": {"outcome": "done", "note": "integration PRs opened (test)"},
    "finalize.integ_prs_merged": {"outcome": "done", "note": "integration and freeze PRs merged (test)"},
    # Phase-5 tag_authenticator — real agent (msazure/One git write). Short-circuit for flow
    # tests; dedicated tag_authenticator tests exercise its logic offline.
    "rollout_start.identify_auth_build": {
        "build": {
            "build_id": "177976153",
            "version": "6.2608.5658",
            "commit": "87b921ccf73c322a1907936e74c8d1a984e27102",
            "build_number": "6.2608.5658",
            "status": "completed",
            "result": "succeeded",
        },
    },
    "rollout_start.tag_authenticator": {"outcome": "done", "note": "auth release tagged (test)"},
    # Phase-4 oneauth_common_pr — real agent (OneAuth REST reads/merge/PR). Short-circuit so flow
    # tests never hit the network; dedicated tests exercise its logic offline.
    "finalize.oneauth_common_pr": {"outcome": "done", "note": "OneAuth common ingested (test)"},
    # Phase-4 publish_notes_gate — automated idempotent step (submits ADO approval + polls stage).
    "finalize.publish_notes_gate": {"outcome": "done", "note": "github release notes published (test)"},
    # Phase-5 wiki_payload — real agent (ADO wiki create/update). Short-circuit so flow tests never
    # hit the network; dedicated wiki_payload tests exercise its compose logic offline.
    "rollout_start.wiki_payload": {"outcome": "done", "note": "payload wiki page updated (test)"},
    "rollout_start.signoff_start": {"outcome": "done", "note": "Release Sign Off started (test)"},
    "rollout_start.upload_alpha": {"outcome": "done", "note": "Alpha upload started (test)"},
    "rollout_start.verify_alpha_uploaded": {"outcome": "done", "note": "Alpha APK upload verified (test)"},
    "rollout_start.upload_whats_new": {"outcome": "done", "note": "What's New upload started (test)"},
    "rollout_start.beta_play_store":  {"outcome": "done", "note": "Beta Play Store started (test)"},
    # Phase-6 monitor steps — keep broad flow tests offline.
    "monitor.bake_beta": {"outcome": "done", "note": "Beta 2-day bake cleared (test)"},
    "monitor.prod_5_play_store": {"outcome": "done", "note": "Prod 5% Play Store started (test)"},
    "monitor.bake_prod_5": {"outcome": "done", "note": "Prod 5% bake cleared (test)"},
    "monitor.prod_25_play_store": {"outcome": "done", "note": "Prod 25% Play Store started (test)"},
    "monitor.bake_prod_25": {"outcome": "done", "note": "Prod 25% bake cleared (test)"},
    "monitor.prod_50_play_store": {"outcome": "done", "note": "Prod 50% Play Store started (test)"},
    "monitor.bake_prod_50": {"outcome": "done", "note": "Prod 50% bake cleared (test)"},
    "monitor.prod_100_play_store": {"outcome": "done", "note": "Prod 100% Play Store started (test)"},
    "monitor.bake_prod_100": {"outcome": "done", "note": "Prod 100% bake cleared (test)"},
    # Phase-7 partner automated steps — keep broad flow tests offline.
    "partner.china": {"outcome": "done", "note": "China APKs staged & CodeNGo emailed (test)"},
    "partner.ngms": {"outcome": "done", "note": "nGMS verified in AOSPManagement (test)"},
    "partner.teams_dev": {"outcome": "done", "note": "Teams Devices announcement posted (test)"},
    "partner.final_notice": {"outcome": "done", "note": "Closing Authenticator email sent (test)"},
    # Phase-4 final_status_email — scout send (workiq). Short-circuit so flow tests never hit email.
    "finalize.final_status_email": {"outcome": "done", "note": "closing status email sent (test)"},

}
_SAFE_AGENTS["build_verify.auth_ecs_ui"]["capture"] = _auth_capture(
    _SAFE_AGENTS["build_verify.auth_ecs_ui"]["suites"])



def _safe(step_defaults=None):
    """Merge the safe-agent profile with a test's specific step_defaults (test wins)."""
    return {**_SAFE_AGENTS, **(step_defaults or {})}



# Every test flow (incl. tests that build Orchestrator(CONFIG, st) directly) runs
# with the safe-agent profile so agents never hit the network — replaces the
# offline via injected inputs. Tests needing specific mocks pass step_defaults= explicitly.
_mocks_mod.load_step_defaults = lambda *a, **k: dict(_SAFE_AGENTS)



def _stub_build_defs(status):
    _rv.REGISTRY["build_defs"] = _bd_result(status)
    _rv.REGISTRY.setdefault("m365_capabilities", _m365_verifier_result("pass"))



def _pass_scout_checks(orch):
    """Record all scout-assisted (source: scout) auto checks as pass — mirrors the
    skill running the ICM + Kusto + Teams checks and recording results."""
    orch.gate.verify(pending_only=True)
    orch.gate.record_check("oncall_now", "pass", "stubbed: not on-call")
    orch.gate.record_check("adx_access", "pass", "stubbed: can query cluster")
    orch.gate.record_check("teams_notify", "pass", "stubbed: Scout Teams bot reachable")
    orch.gate.record_check("ccd_confirmed", "pass", "stubbed: CCD reconciled with pipeline")
    # Broad offline flows do not claim real connector capability observations.
    _pass_m365_check(orch)


def _pass_m365_check(orch):
    from orchestrator.m365_capabilities import binding
    from orchestrator.state import _now
    orch.state.readiness_items["m365_access"] = {
        "status": "pass", "message": "synthetic offline connector evidence",
        "source": "fixture", "at": _now(), "capability_binding": binding(orch.state),
    }


def _ready_state(st):
    """Populate every readiness fact; readiness itself remains derived."""
    orch = Orchestrator(CONFIG, st)
    orch.gate.verify()
    _pass_scout_checks(orch)
    orch.gate.sign()
    return st


def _gate_decision(step, decision="approved", comment=None):
    return {
        "step": step,
        "decision": decision,
        "at": "2026-09-12T00:00:00Z",
        "by": "human",
        "comment": comment,
    }



def _clear_notice(orch):
    """Record the external `notice` step as pass."""
    orch.record_external_step("preflight", "notice", "pass", "test: notice sent")



def _clear_lockdown(orch):
    """Record the CCOA lockdown auto step as pass (no overlap)."""
    orch.state.set_step("preflight", "lockdown", StepState(status="done", note="test: no CCOA overlap", by="agent"))



def _clear_phase0_scout(orch):
    """Clear ALL Phase-0 human/external holds dynamically from workflow config."""
    for step_def in orch.workflow.phase("preflight").steps:
        if step_def.kind.value == "external":
            orch.record_external_step("preflight", step_def.id, "pass", f"test: {step_def.id} completed")
        elif step_def.is_human_action:
            orch.complete_step("preflight", step_def.id, f"test: {step_def.id} confirmed")



def _clear_ccd_scout(orch):
    """Clear all Phase-1 external comms/trigger holds dynamically from workflow config."""
    for step_def in orch.workflow.phase("ccd").steps:
        orch.state.set_step(
            "ccd", step_def.id,
            StepState(status="done", note=f"test: {step_def.id} completed", by="external"),
        )



def _clear_early_phase0_scout(orch):
    """Clear the first two Phase-0 external holds (notice + flight_reminder) but LEAVE
    vitals holding — so the flow stays IN Phase 0 with progress + a hold."""
    _clear_notice(orch)
    orch.record_external_step("preflight", "flight_reminder", "pass", "test: reminders posted")



def _drain_phase0_scout_only(orch):
    """Run all Phase-0 EXTERNAL steps dynamically while leaving human holds open."""
    for step_def in orch.workflow.phase("preflight").steps:
        if step_def.kind.value == "external":
            orch.record_external_step("preflight", step_def.id, "pass", f"test: {step_def.id} completed")



def _orch(signed=True):
    """Fresh orchestrator. By default the readiness entry gate is pre-signed so
    tests can focus on the phase flow; readiness itself is tested separately."""
    _stub_build_defs("pass")
    st = _enable_memory_checkpoints(ReleaseState(release_id="t"))
    orch = Orchestrator(CONFIG, st)
    if signed:
        # scout-assisted checks (skill records them) + attest the rest + verify auto
        orch.gate.verify()
        _pass_scout_checks(orch)
        orch.gate.sign()
        _clear_phase0_scout(orch)   # skill-run notice + CCOA lockdown → pass
        _clear_ccd_scout(orch)      # Phase-1 comms/trigger scout steps → pass (Phase 1 is gateless)
    return st, orch



def _advance_to_first_gate(orch):
    """Position a focused test at the first pure approval gate without replaying the whole workflow."""
    if orch.state._checkpoint is None:
        _enable_memory_checkpoints(orch.state)
    for phase in orch.workflow.phases:
        for step in phase.steps:
            if (phase.id, step.id) == ("build_verify", "rc_report_gate"):
                orch.run_until_gate()
                return
            orch.state.set_step(phase.id, step.id, StepState(status="done", by="test"))
            if step.is_gate:
                orch.state.gate_decisions.append(_gate_decision(f"{phase.id}.{step.id}"))
    raise AssertionError("build_verify.rc_report_gate is missing from the test workflow")



# ---- phase time-anchoring (Phase 0 opens CCD-7) ----

def _ccd_orch(as_of):
    """Signed orchestrator with CCD=2026-07-08 (Phase 0 opens 2026-07-01)."""
    from datetime import date
    _stub_build_defs("pass")
    st = _enable_memory_checkpoints(
        ReleaseState(release_id="2026-07", ccd="2026-07-08", ccd_source="default")
    )
    orch = Orchestrator(CONFIG, st, as_of=date(*[int(x) for x in as_of.split("-")]))
    orch.gate.verify()
    _pass_scout_checks(orch)
    orch.gate.sign()
    return st, orch



# ---- Phase-0 real pre-flight agents (breaking detect) ----
_SAMPLE_CHANGELOG = """vNext

----------

- [MINOR] add a thing (#1)

- [MAJOR] breaking change OneAuth consumers must handle (#2)

- [PATCH] small fix (#3)

Version 24.5.0

----------

- [MAJOR] an OLD breaking change already shipped (#0)

"""



def _bv_state(mocks):
    """A signed release positioned in Phase 2 with the given build_verify mocks."""
    from datetime import date
    _stub_build_defs("pass")
    st = ReleaseState(release_id="2026-08", ccd="2026-08-26", ccd_source="confirmed")
    _active_phase(st, "build_verify")
    orch = Orchestrator(CONFIG, st, as_of=date(2026, 8, 27), step_defaults=_safe(mocks))
    return st, orch



def _bv_build(orch, st, sid):
    """Build a build_verify step outcome with its mock context active (as the engine
    does), so injected inputs apply instead of hitting live az."""
    import steps as _steps
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    inputs = dict(orch.step_defaults.get(f"build_verify.{sid}", {}))
    if sid == "auth_ecs_ui" and "suites" in inputs and "capture" not in inputs:
        rc_entry = (st.pipeline_runs.get("rcs") or [{"rc": 1}])[-1]
        auth_b = ((rc_entry.get("auth") or {}).get("build") or {})
        rc_n = auth_b.get("rc") or rc_entry.get("rc") or 1
        apk_id = auth_b.get("run_id") or 900010
        inputs["capture"] = _auth_capture(
            inputs["suites"], rc=rc_n, apk=apk_id, build=inputs["test_build"]
        )
        inputs["suites"] = inputs["capture"]["suites"]
    with mockctx.active(inputs):
        return as_dict(_invoke(_steps.get_step("build_verify", sid).build, st))



def _seed_rc_pipeline(st, ecs_ui, local_ui, *, ecs_id="1678863", local_id="1678864"):
    """Seed state.pipeline_runs with a full RC snapshot (checker + orchestrator + one RC
    pair) the way the verify steps would, so rc_report / record-rc-report read it from
    state (no live re-discovery). `ecs_ui`/`local_ui` are the UI category dicts the gate
    consumes ({total,passed,failed})."""
    from steps.build_verify import _common as K
    _pipeline(K.stash_checker, st, "1678599", "2026-08-13T06:00")
    _pipeline(K.stash_orchestrator, st, "1678611", parked=True)
    st.record_versions({"common": "24.6.0", "msal": "8.4.2", "broker": "16.5.0"})

    from tests._mrwp_evidence import snapshot, PROD

    def snap(run_id, ui):
        return snapshot(run_id, {PROD: [
            (f"test_{1000 + i}_Scenario", "Passed" if i < ui["passed"] else "Failed")
            for i in range(ui["total"])]})
    _pipeline(K.stash_mrwp, st, "ECS", snap(ecs_id, ecs_ui))
    _pipeline(K.stash_mrwp, st, "Local", snap(local_id, local_ui))
    _seed_auth(st)


def _seed_auth(st):
    from steps.build_verify import _common as K
    rc = K.latest_rc(_context(st))["rc"]
    _pipeline(K.stash_auth, st, rc, {
        "build": {"run_id": "900010", "rc": rc, "complete": True, "result": "succeeded"},
        "test": _auth_test(_auth_suites(97), rc=rc),
        "verdict": "clean"})


def _ready_for_rc_report(st):
    """Position an isolated test at the report without running any external work."""
    from orchestrator.state import StepState
    _ready_state(st)
    orch = Orchestrator(CONFIG, st)
    for phase in orch.config["phases"]:
        for step in phase["steps"]:
            if (phase["id"], step["id"]) == ("build_verify", "rc_report_notify"):
                return
            st.set_step(phase["id"], step["id"], StepState(status="done"))



def _auth_suites(e2e_pct, monthly_pct=100.0, e2e_present=True, monthly_present=True):
    """Build the auth_ui_suite_rates map for the two Firebase suites at given pass rates."""
    def suite(pct, present):
        if not present:
            return {"present": False, "passed": 0, "failed": 0, "total": 0, "pct": None}
        passed = int(round(pct))
        return {"present": True, "passed": passed, "failed": 100 - passed,
                "total": 100, "pct": float(pct)}
    from tools.pipelines import AUTH_UI_SUITES
    return {AUTH_UI_SUITES[0]: suite(e2e_pct, e2e_present),
            AUTH_UI_SUITES[1]: suite(monthly_pct, monthly_present)}



# ---- Phase 3: clone_plans_broker / clone_plans_auth ----

def _bb_build(sid, mocks, release="2026-08", ccd="2026-08-13"):
    """Build a bug_bash step outcome offline with the given mock inputs active."""
    import steps as _steps
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    st = ReleaseState(release_id=release, ccd=ccd)
    _enable_memory_checkpoints(st)
    with mockctx.active(mocks):
        return st, as_dict(_invoke(_steps.get_step("bug_bash", sid).build, st))



# ---- Phase 3: ui_test_status ----

def _uts_state(plan_id="900", release="2026-08"):
    from orchestrator.state import StepState
    st = ReleaseState(release_id=release)
    if plan_id is not None:
        st.set_step("bug_bash", "clone_plans_broker",
                    StepState(status="done", data={"plan_id": plan_id, "ui_suite_id": 901}))
    from tests._ui_results import checkpoint_memory
    checkpoint_memory(st)
    return st



def _dist_build(mocks, owner="owner@microsoft.com", broker_plan="900", *, oof=None):
    import steps as _steps
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    from orchestrator.state import StepState
    st = ReleaseState(release_id="2026-08", owner_email=owner)
    from tests._mrwp_evidence import current_rc
    st.pipeline_runs = {"rcs": [current_rc()]}
    st.set_step("bug_bash", "clone_plans_broker",
                StepState(status="done", data={"plan_id": broker_plan, "ui_suite_id": 901}))
    st.set_step("bug_bash", "clone_plans_auth", StepState(status="done", data={"suite_id": 902}))
    if broker_plan:
        from tests._ui_results import publish
        publish(st)
    from tests.test_distribution import observe
    with mockctx.active(observe(mocks)):
        from tests._context import inspect
        outcome, report = inspect(
            _steps.get_step("bug_bash", "distribute_tests").inspect_distribution, st, oof=oof)
        return st, {**as_dict(outcome), "report": report}



def _invite_state():
    from orchestrator.state import StepState
    st = ReleaseState(release_id="2026-08", ccd="2026-08-13",
                      owner_email="owner@microsoft.com", timezone="America/Los_Angeles")
    st.set_step("bug_bash", "clone_plans_broker", StepState(status="done", data={"plan_id": 3730001}))
    st.set_step("bug_bash", "clone_plans_auth", StepState(status="done", data={"suite_id": 3730002}))
    st.pipeline_runs = {"rcs": [{"rc": 1, "ecs": {"run_id": "1678863"}, "local": {"run_id": "1678864"},
                               "auth": {"build": {"run_id": "301", "rc": 1}, "test": {"run_id": "302"}}}]}
    return st



# ---- Phase 3: notify_native_auth ----

def _na_state(release="2026-08", ccd="2026-08-13", broker_plan=3730001, owner="Pedro"):
    from orchestrator.state import StepState
    st = ReleaseState(release_id=release, ccd=ccd, owner_name=owner)
    Orchestrator(CONFIG, st, step_defaults={})
    st.set_step("bug_bash", "clone_plans_broker", StepState(status="done",
                                                            data={"plan_id": broker_plan}))
    return st



def _bb_updates_state(chat_id="19:meeting_X@thread.v2"):
    from orchestrator.state import StepState
    st = ReleaseState(release_id="2026-08", ccd="2026-08-13")
    st.pipeline_runs = {"rcs": [{"rc": 1, "ecs": {"run_id": "201"}, "local": {"run_id": "202"},
                               "auth": {"build": {"run_id": "301"}, "test": {"run_id": "302"}}}]}
    st.set_step("bug_bash", "clone_plans_broker", StepState(status="done", data={"plan_id": 3730001}))
    st.set_step("bug_bash", "clone_plans_auth", StepState(status="done", data={"suite_id": 3730002}))
    if chat_id:
        from tests._meeting import seed_invite
        seed_invite(st, chat_id)
    return st



# ---- Phase 1 (ccd) step modules ----

def _ccd_state():
    return ReleaseState(release_id="2026-09", ccd="2026-09-09", ccd_source="default",
                        owner_email="pedroro@microsoft.com", owner_name="Pedro")



# ---- localization trigger → poll → complete/timeout state machine ----

def _loc_state(started_min_ago=None, build_id="177219192"):
    from datetime import datetime, timezone, timedelta
    st = ReleaseState(release_id="2026-09", ccd="2026-09-09",
                      owner_email="pedroro@microsoft.com", owner_name="Pedro")
    if started_min_ago is not None:
        start = datetime.now(timezone.utc) - timedelta(minutes=started_min_ago)
        step = st.get_step("ccd", "localization")
        step.data["started_at"] = start.isoformat()
        if build_id:
            step.data["build_id"] = build_id     # so decide() can attach the run proof link
        st.set_step("ccd", "localization", step)
    return st



_PR_LOG = "2026-09-09T20:00:00 blah\nPull request created with ID '16790317'\nmore lines"

# The real OneLocBuild@3 log prints the full PR URL after the id (build 176407869):
_PR_LOG_WITH_URL = ("OneLocBuildClient.exe Information: 0 : Pull request created with ID "
                    "'16790317': https://msazure.visualstudio.com/DefaultCollection/One/"
                    "_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/16790317")

_NO_PR_CREATE_TRUE_LOG = (
    "OneLocBuildClient.exe Information: 0 : /createpr: True\n"
    "OneLocBuildClient.exe Information: 0 : Localization build complete\n")

_NO_PR_CREATE_FALSE_LOG = (
    "OneLocBuildClient.exe Information: 0 : /createpr: False\n"
    "OneLocBuildClient.exe Information: 0 : Localization build complete\n")



# ---- local step mocks (personal mocks.local.yaml, injected as step_defaults=) --------
def _mock_orch(mocks, as_of="2026-07-02"):
    """Signed, Phase-0-open orchestrator with an explicit mocks map (isolated from
    any developer's mocks.local.yaml)."""
    from datetime import date
    _stub_build_defs("pass")
    st = _enable_memory_checkpoints(
        ReleaseState(release_id="2026-07", ccd="2026-07-08", ccd_source="default")
    )
    orch = Orchestrator(CONFIG, st, as_of=date(*[int(x) for x in as_of.split("-")]), step_defaults=_safe(mocks))
    orch.gate.verify()
    _pass_scout_checks(orch)
    orch.gate.sign()
    return st, orch



def _patch_pr_reads(P, exists=True, existing_pr=None, behind=0, gradle=None, conflicts=None):
    """Replace integ_prs' read helpers with offline stubs; returns a restore() callable."""
    orig = {k: getattr(P, k) for k in
            ("remote_branch_exists", "gh_find_open_pr", "az_find_open_pr",
             "behind_count", "gradle_diff_files", "merge_conflict_preview")}
    P.remote_branch_exists = lambda d, b, timeout=60: (True, exists, "")
    P.gh_find_open_pr = lambda r, h, b, timeout=60: (True, existing_pr, "")
    P.az_find_open_pr = lambda org, proj, repo, h, b, timeout=60: (True, existing_pr, "")
    P.behind_count = lambda d, h, b, timeout=60: (True, behind, "")
    P.gradle_diff_files = lambda d, h, b, timeout=60: (True, list(gradle or []), "")
    P.merge_conflict_preview = lambda d, h, b, timeout=90: (True, list(conflicts or []), "")

    def restore():
        for k, v in orig.items():
            setattr(P, k, v)
    return restore



def _integ_release(d, mocks):
    """Save a finalize/integ_prs release and point load_mocks at `mocks`; return (ns, restore)."""
    import argparse
    from orchestrator import cli_common as _C
    st = ReleaseState(release_id="2026-08")
    _active_step(st, "finalize", "integ_prs")
    orch = Orchestrator(CONFIG, st, step_defaults={})
    _C.save_state(st, d, "2026-08")
    o = _mocks_mod.load_step_defaults
    _mocks_mod.load_step_defaults = lambda *a, **k: {"finalize.integ_prs": dict(mocks)}
    ns = argparse.Namespace(runs_root=d, release="2026-08", config=CONFIG, as_of=None,
                            execute=False, repos=None, pbi=None, pbi_title=None,
                            execution_id=None, reserve=False, review_hash=None,
                            approved_by="test-reviewer", executor="test-executor")

    def restore():
        _mocks_mod.load_step_defaults = o
    return ns, restore



# ---- Phase 4: verify_release_notes (GitHub releases for Broker + MSAL + Common) ----

def _vrn_state():
    st = ReleaseState(release_id="2026-08")
    st.record_versions({"common": "24.6.0", "msal": "8.4.2", "broker": "16.5.0"})
    return st



# ---- Phase 5: tag_authenticator ----

_TA_COMMIT = "87b921ccf73c322a1907936e74c8d1a984e27102"



def _ta_state():
    st = ReleaseState(release_id="2026-08", ccd="2026-08-13")
    st.record_versions({"authenticator": "release/2026/08/13"})
    st.pipeline_runs["final_auth"] = {
        "authenticator_build_id": "177976153",
        "authenticator_version": "6.2608.5658",
        "authenticator_commit": _TA_COMMIT,
    }
    return st



# ---- Phase 4: oneauth_common_pr (OneAuth Common ingestion) ----

_OA_FILES = {
    "toml": ('[versions]\n'
             'msIdentityCommon = "24.6.0"\n'
             'msIdentityCommonTest = "0.0.20260506.3"\n'),
    "cgmanifest": ('{\n  "Registrations": [\n    {\n      "component": {\n'
                   '        "type": "maven",\n        "maven": {\n'
                   '          "groupId": "com.microsoft.identity",\n'
                   '          "artifactId": "common",\n'
                   '          "version": "24.6.0"\n        }\n      }\n    }\n  ]\n}\n'),
    "readme": ('| Name | Version | License |\n'
               '| MSAL Android Common              | 24.6.0   | [MIT] | Prod | https://x |\n'),
    "changelog": ('# Changelog\n\n## [Unreleased]\n### Breaking Changes\n\n'
                  '### Other Changes\n- (iOS) something.\n\n## [11.2.0] (2026-08-26)\n- old.\n'),

}



def _oa_state():
    st = ReleaseState(release_id="2026-08")
    st.record_versions({"common": "24.7.0", "msal": "8.5.0"})
    return st



# ======================= partner status email =======================

def _status_state(phase="build_verify"):
    from orchestrator.state import ReleaseState, StepState
    st = ReleaseState(release_id="2026-08", ccd="2026-08-11", target_month="2026-09",
                      owner_name="Praveen", owner_email="praveen@microsoft.com")
    _active_phase(st, phase)
    st.record_versions({"msal": "8.4.2", "common": "24.6.0", "broker": "16.5.0",
                        "authenticator": "release/2026/08/13"})
    st.set_step("ccd", "final_reminder", StepState(status="done"))
    st.set_step("build_verify", "orchestrator_health", StepState(status="done"))
    st.set_step("bug_bash", "send_invite", StepState(status="done", completed_at="2026-08-13T10:00:00"))
    st.pipeline_runs = {"rcs": [{"rc": 1, "ecs": {"run_id": 1678863,
        "tests": {"categories": {"ui": {"passed": 96, "failed": 4, "total": 100}}}},
        "local": {"run_id": 1678864,
        "tests": {"categories": {"ui": {"passed": 98, "failed": 2, "total": 100}}}}}]}
    return st


_PHASE_ORDER = ["preflight", "ccd", "build_verify", "bug_bash", "finalize", "rollout_start", "monitor"]


def _active_phase(st, phase):
    """Make an isolated domain fixture satisfy the shared lifecycle prerequisites."""
    from orchestrator.state import StepState
    _ready_state(st)
    for p in Orchestrator(CONFIG, st, step_defaults={}).config["phases"]:
        if p["id"] == phase:
            break
        for s in p["steps"]:
            st.set_step(p["id"], s["id"], StepState(status="done"))
            if s.get("kind") == "approval_gate":
                st.gate_decisions.append(_gate_decision(
                    f"{p['id']}.{s['id']}"))
    return st


def _active_step(st, phase_id, step_id):
    """Seed a coherent frontier at one sequential step."""
    _active_phase(st, phase_id)
    phase = next(
        phase
        for phase in Orchestrator(CONFIG, st, step_defaults={}).config["phases"]
        if phase["id"] == phase_id
    )
    for step in phase["steps"]:
        if step["id"] == step_id:
            break
        st.set_step(phase_id, step["id"], StepState(status="done"))
        if step.get("kind") == "approval_gate":
            st.gate_decisions.append(_gate_decision(
                f"{phase_id}.{step['id']}"))
    return st


def _ack_notifications(root, rid, as_of, items=None):
    """Simulated provider receipts, never transport calls; exercises real completion."""
    from orchestrator import delivery as D
    from orchestrator.commands.delivery_cmd import finish
    from datetime import datetime
    st, orch = C.load_orch(root, rid, CONFIG, datetime.fromisoformat(as_of.replace("Z", "+00:00")))
    items = items or [r["descriptor"] for r in st.notification_deliveries.values()
                      if r["status"] in ("prepared", "not_sent")]
    for item in items:
        D.offer(orch, item)
        claim = D.claim(orch, item["id"], item["hash"], "test-worker")
        D.result(orch, item["id"], claim["execution_id"], "sent", "Simulated provider success",
                 D.exact_payload_receipt(item, {"accepted": True}) if item["tool"] == "workiq_send_email" else None)
        finish(orch, item["id"])
    C.save_state(st, root, rid)


def _ack_step(root, rid, phase, sid, as_of="2026-09-11T12:00:00+00:00", **params):
    from argparse import Namespace
    from orchestrator.commands.step_action import prepare_step
    from datetime import datetime
    st, orch = C.load_orch(root, rid, CONFIG, datetime.fromisoformat(as_of))
    args = Namespace(phase=phase, step=sid, release=rid,
                     param=[f"{k}={v}" for k, v in params.items()])
    out = prepare_step(args, st, orch)
    assert out["kind"] == "needs_skill", out
    _ack_notifications(root, rid, as_of, out["notifications"])

# Re-export the entire harness namespace so per-area test files get an identical
# module scope via `from tests._harness import *` (includes underscore helpers).
__all__ = [k for k in list(globals()) if not k.startswith('__')]
