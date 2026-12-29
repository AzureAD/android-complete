# Copyright (c) Microsoft Corporation. All rights reserved.
"""End-to-end unit tests for Authenticator Hotfix steps, tools, RC report, and target-aware reuse."""
from __future__ import annotations

from datetime import date, datetime, timezone
import json
import os
from types import SimpleNamespace

import pytest

from orchestrator import cli_common as C, environment as env_mod
from orchestrator.commands import hotfix_cmd
from orchestrator.engine import Orchestrator
from orchestrator.outcomes import Blocked, Done, NeedsSkill
from orchestrator.services import EffectServices, RepositoryReads, Services
from orchestrator.state import ReleaseState, StepState
from steps.build_verify import auth_ecs, rc_report, rc_report_gate, rc_report_generate
from steps.finalize import cut_ri_branch, integ_prs
from steps.hotfix_prep import cut_branches, trigger_rc_build
from steps.rollout_start import wiki_payload
from tools import pipelines as P

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.path.join(ROOT, "config", "phases.yaml")

SHA_SRC = "a" * 40
SHA_PATCH = "b" * 40
SHA_OTHER = "c" * 40


def _signed_hotfix_state(release_id="2026-12-16-hotfix", *, branch_date="2026-12-16", source_branch="release/2026/11/11"):
    from orchestrator import m365_capabilities as M

    st = ReleaseState(
        release_id=release_id,
        ccd=branch_date,
        target_month="2026-12",
        owner_email="owner@microsoft.com",
        owner_name="Release Owner",
        timezone="America/Los_Angeles",
        release_kind="hotfix",
        targets=["authenticator"],
        hotfix={"source_branch": source_branch, "branch_date": branch_date},
    )
    st._checkpoint = lambda: None
    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 16), step_defaults={})
    chk = orch.gate.checklist()
    for it in chk["items"]:
        iid = it["id"]
        if it.get("verify") == "auto":
            extra = {"capability_binding": M.binding(st)} if iid == "m365_access" else {}
            st.readiness_items[iid] = {
                "status": "pass",
                "message": "ok",
                "at": "2026-12-16T00:00:00+00:00",
                **extra,
            }
    orch.gate.sign([it["id"] for it in chk["attest_items"]], note="confirmed")
    return st


# --------------------------------------------------------------------------- cut_branches tests

def test_cut_branches_happy_path_and_sets_authenticator_version(monkeypatch):
    st = _signed_hotfix_state()
    created_calls: list[tuple[list[str], str]] = []
    refs_state = {
        "release/2026/11/11": SHA_SRC,
        "release/2026/12/16": None,
        "working-release/2026/12/16": None,
    }

    def fake_inspect(names):
        return (True, {n: refs_state.get(n) for n in names}, "")

    def fake_create(branches, commit):
        created_calls.append((list(branches), commit))
        for b in branches:
            refs_state[b] = commit
        return (True, {"branches": {b: commit for b in branches}, "commit": commit}, "")

    monkeypatch.setattr(env_mod, "allow_prod_writes_in_test", lambda *_a, **_kw: True)
    monkeypatch.setattr(P, "inspect_auth_branch_refs", fake_inspect)
    monkeypatch.setattr(P, "create_auth_branch_refs", fake_create)

    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 16), step_defaults={})
    action = orch.step_once()
    assert action.kind == "ran" and action.step == "cut_branches"
    assert created_calls == [(["release/2026/12/16", "working-release/2026/12/16"], SHA_SRC)]
    assert st.versions["authenticator"] == "release/2026/12/16"
    rec = st.get_step("hotfix_prep", "cut_branches")
    assert rec.status == "done"
    assert rec.data["creation"]["status"] == "created"


def test_cut_branches_blocks_on_preexisting_branch_collision(monkeypatch):
    st = _signed_hotfix_state()
    created_calls: list = []

    def fake_inspect(names):
        return (
            True,
            {
                "release/2026/11/11": SHA_SRC,
                "release/2026/12/16": SHA_OTHER,
                "working-release/2026/12/16": None,
            },
            "",
        )

    monkeypatch.setattr(env_mod, "allow_prod_writes_in_test", lambda *_a, **_kw: True)
    monkeypatch.setattr(P, "inspect_auth_branch_refs", fake_inspect)
    monkeypatch.setattr(P, "create_auth_branch_refs", lambda *a: created_calls.append(a) or (True, {}, ""))

    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 16), step_defaults={})
    action = orch.step_once()
    assert "already exist" in action.message
    assert created_calls == []
    rec = st.get_step("hotfix_prep", "cut_branches")
    assert rec.status == "blocked"
    assert any("release%2F2026%2F12%2F16" in l["url"] for l in rec.links)


def test_cut_branches_enforces_test_profile_write_guard(monkeypatch):
    st = _signed_hotfix_state()
    created_calls: list = []
    monkeypatch.setattr(env_mod, "allow_prod_writes_in_test", lambda *_a, **_kw: False)
    monkeypatch.setattr(env_mod, "active_profile_name", lambda *_a, **_kw: "test")
    monkeypatch.setattr(
        P,
        "inspect_auth_branch_refs",
        lambda names: (True, {"release/2026/11/11": SHA_SRC, "release/2026/12/16": None, "working-release/2026/12/16": None}, ""),
    )
    monkeypatch.setattr(P, "create_auth_branch_refs", lambda *a: created_calls.append(a) or (True, {}, ""))

    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 16), step_defaults={})
    action = orch.step_once()
    assert st.get_step("hotfix_prep", "cut_branches").status == "blocked"
    assert "active_profile is 'test'" in action.message
    assert created_calls == []


def test_cut_branches_crash_recovery_is_idempotent(monkeypatch):
    """If the process crashed right after ADO created both refs (checkpoint status='creating'),
    reconcile verifies both refs point at `source_commit` and completes without recreating."""
    st = _signed_hotfix_state()
    create_calls = 0

    def fake_create_crash(branches, commit):
        nonlocal create_calls
        create_calls += 1
        # Simulate ADO creating the refs before network/process crash
        refs["release/2026/12/16"] = commit
        refs["working-release/2026/12/16"] = commit
        return (False, None, "simulated connection drop after ADO write")

    refs = {
        "release/2026/11/11": SHA_SRC,
        "release/2026/12/16": None,
        "working-release/2026/12/16": None,
    }
    monkeypatch.setattr(env_mod, "allow_prod_writes_in_test", lambda *_a, **_kw: True)
    monkeypatch.setattr(P, "inspect_auth_branch_refs", lambda names: (True, {n: refs.get(n) for n in names}, ""))
    monkeypatch.setattr(P, "create_auth_branch_refs", fake_create_crash)

    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 16), step_defaults={})
    first = orch.step_once()
    assert st.get_step("hotfix_prep", "cut_branches").status == "blocked"
    assert create_calls == 1
    assert st.get_step("hotfix_prep", "cut_branches").data["creation"]["status"] == "creating"

    # Recovery pass: must NOT call create_auth_branch_refs again; detects both branches at SHA_SRC -> Done!
    monkeypatch.setattr(
        P,
        "create_auth_branch_refs",
        lambda *_a: pytest.fail("Recovery must not recreate branches already at source_commit"),
    )
    orch2 = Orchestrator(CONFIG, st, as_of=date(2026, 12, 16), step_defaults={})
    recovered = orch2.step_once()
    assert recovered.kind == "ran" and recovered.step == "cut_branches"
    assert st.get_step("hotfix_prep", "cut_branches").status == "done"
    assert st.versions["authenticator"] == "release/2026/12/16"


# --------------------------------------------------------------------------- trigger_rc_build & auth_ecs tests

def test_trigger_rc_build_blocks_when_working_matches_release_and_queues_when_ahead(monkeypatch, tmp_path):
    st = _signed_hotfix_state()
    st.versions["authenticator"] = "release/2026/12/16"
    st.set_step("hotfix_prep", "cut_branches", StepState(status="done"))
    st.set_step("hotfix_prep", "commit_changes", StepState(status="done"))

    # 1. Identical SHAs -> Blocked (uncommitted changes guard)
    monkeypatch.setattr(
        P,
        "inspect_auth_branch_refs",
        lambda names: (True, {"release/2026/12/16": SHA_SRC, "working-release/2026/12/16": SHA_SRC}, ""),
    )
    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 16), step_defaults={})
    res_same = trigger_rc_build.build(orch.context("hotfix_prep", "trigger_rc_build"))
    assert isinstance(res_same, Blocked)
    assert "no new commits ahead" in res_same.reason

    # 2. Ahead SHA -> NeedsSkill with trigger-auth-rc-build + execute queues 475778 with YAML-validated params
    monkeypatch.setattr(
        P,
        "inspect_auth_branch_refs",
        lambda names: (True, {"release/2026/12/16": SHA_SRC, "working-release/2026/12/16": SHA_PATCH}, ""),
    )
    monkeypatch.setattr(
        P,
        "resolve_auth_rc_template_parameters",
        lambda ref, version_type="commit", **kw: (
            True,
            {
                "buildType": "ReleaseCandidate",
                "adAccountsVersion": "Default",
                "commonVersion": "Default",
                "msalVersion": "Default",
            },
            "",
            {"declared_parameters": ["adAccountsVersion", "buildType", "commonVersion", "msalVersion"], "applied_optional": [], "omitted_optional": ["forceBypassPlayIntegrityOnDemand"]},
        ),
    )
    res_ahead = trigger_rc_build.build(orch.context("hotfix_prep", "trigger_rc_build"))
    assert isinstance(res_ahead, NeedsSkill)
    assert res_ahead.tool == "trigger-auth-rc-build"
    assert res_ahead.payload["plan"]["template_parameters"]["buildType"] == "ReleaseCandidate"
    assert res_ahead.payload["plan"]["template_parameters"]["adAccountsVersion"] == "Default"
    assert "forceBypassPlayIntegrityOnDemand" not in res_ahead.payload["plan"]["template_parameters"]

    queued: list[tuple] = []
    monkeypatch.setattr(env_mod, "allow_prod_writes_in_test", lambda *_a, **_kw: True)
    monkeypatch.setattr(
        P,
        "queue_auth_rc_build",
        lambda br, *, template_parameters=None: (
            queued.append((br, dict(template_parameters or {})))
            or (True, {"run_id": 200555, "build_number": "6.2612.9001-rc200555", "branch": "refs/heads/working-release/2026/12/16", "url": P.auth_build_url(200555)}, "")
        ),
    )
    runs_root = str(tmp_path)
    C.save_state(st, runs_root, st.release_id)
    args = SimpleNamespace(
        runs_root=runs_root,
        release=st.release_id,
        config=CONFIG,
        as_of="2026-12-16",
        dry_run=False,
        execute=True,
        auto_approve=True,
        review_hash=None,
        approved_by=None,
        executor="auth-hotfix-rc-automation",
    )
    with C.state_lock(runs_root, st.release_id):
        rc_code = hotfix_cmd.cmd_trigger_auth_rc_build(args)
    assert rc_code == 0
    assert queued == [(
        "release/2026/12/16",
        {
            "buildType": "ReleaseCandidate",
            "adAccountsVersion": "Default",
            "commonVersion": "Default",
            "msalVersion": "Default",
        },
    )]
    reloaded = C.load_state(runs_root, st.release_id)
    assert reloaded.get_step("hotfix_prep", "trigger_rc_build").status == "done"


def test_find_auth_ecs_build_and_hotfix_rc_report_without_mrwp(monkeypatch, tmp_path):
    """Authenticator hotfix RC build (BuildType-ReleaseCandidate + pinned SDK tag) flows through
    `auth_ecs`, `rc_report_generate`, and `rc_report_gate` without any MRWP/Orchestrator runs."""
    monkeypatch.setenv("RELEASE_AGENT_REPORTS_DIR", str(tmp_path))

    # 1. Verify find_auth_ecs_build parses BuildType-ReleaseCandidate + pinned SDK tag
    monkeypatch.setattr(
        P,
        "_az_json",
        lambda cmd, timeout=90: (
            True,
            [
                {
                    "id": 200555,
                    "buildNumber": "6.2612.9001-rc200555",
                    "status": "completed",
                    "result": "succeeded",
                    "templateParameters": {"buildType": "ReleaseCandidate", "adAccountsVersion": "Default"},
                    "tags": [
                        "BuildType-ReleaseCandidate",
                        "AuthLibraries-Pinned",
                        "AdAccounts-14.2.0_Common-4.22.0_Msal-5.10.0",
                    ],
                }
            ],
            "",
        ),
    )
    ok, info, detail = P.find_auth_ecs_build("release/2026/12/16")
    assert ok and detail == ""
    assert info["build_id"] == 200555 and info["rc"] == 1
    assert info["pinned_versions"] == {"broker": "14.2.0", "common": "4.22.0", "msal": "5.10.0"}

    # 2. Run auth_ecs on hotfix state -> populates rcs[0].auth.build AND state.versions pinned SDKs
    st = _signed_hotfix_state()
    st.versions["authenticator"] = "release/2026/12/16"
    for sid in ("cut_branches", "commit_changes", "trigger_rc_build"):
        st.set_step("hotfix_prep", sid, StepState(status="done"))

    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 16), step_defaults={})
    act = orch.step_once()
    assert act.kind == "ran" and act.step == "auth_ecs"
    assert st.versions["broker"] == "14.2.0"
    assert st.versions["common"] == "4.22.0"
    assert st.versions["msal"] == "5.10.0"

    # 3. Populate passing Authenticator UI suites (>=90%) & telemetry_verify -> rc_report_generate & rc_report_gate pass!
    st.pipeline_runs["rcs"][-1]["auth"]["test"] = {
        "run_id": "200600",
        "apk_build_id": "200555",
        "complete": True,
        "ran": 4,
        "total": 4,
        "failed_stages": [],
        "yellow_stages": [],
        "never_ran": [],
        "suites": {
            "Firebase Test Lab - UIAutomator E2E Tests": {
                "present": True, "total": 20, "passed": 20, "failed": 0, "pct": 100.0,
                "count_basis": P.MRWP_COUNT_BASIS, "result_entries": 20,
            },
            "Firebase Test Lab - Monthly UI Tests": {
                "present": True, "total": 50, "passed": 48, "failed": 2, "pct": 96.0,
                "count_basis": P.MRWP_COUNT_BASIS, "result_entries": 50,
            },
        },
        "source_evidence": {
            "count_basis": P.MRWP_COUNT_BASIS,
            "source_executions": 70,
            "distinct_tests": 70,
            "suites": [
                {"name": "Firebase Test Lab - UIAutomator E2E Tests", "run_ids": [1], "test_results": []},
                {"name": "Firebase Test Lab - Monthly UI Tests", "run_ids": [2], "test_results": []},
            ],
        },
    }
    st.pipeline_runs["rcs"][-1]["auth"]["verdict"] = "clean"
    st.set_step("build_verify", "telemetry_verify", StepState(status="done", note="120 rows"))
    st.set_step("build_verify", "auth_ecs_ui", StepState(status="done"))

    monkeypatch.setattr(
        P,
        "inspect_auth_ui_evidence",
        lambda _rc: (True, {"provenance": {"source_executions": 70, "distinct_tests": 70}, "failures": []}, ""),
    )

    orch2 = Orchestrator(CONFIG, st, as_of=date(2026, 12, 16), step_defaults={})
    gen_res = rc_report_generate.build(orch2.context("build_verify", "rc_report_generate"))
    assert isinstance(gen_res, Done)
    report_path = gen_res.updates[0].values["report_path"]
    html = open(report_path, encoding="utf-8").read()
    assert "Authenticator Hotfix RC1 Verification Report" in html
    assert "MRWP ECS" not in html

    # Gate approval succeeds without MRWP legs
    err, used_override = rc_report_gate.validate_gate_approval(st)
    assert err == "" and used_override is False

    # And gate approval blocks if one Firebase suite drops below 90%
    st.pipeline_runs["rcs"][-1]["auth"]["test"]["suites"]["Firebase Test Lab - UIAutomator E2E Tests"].update(
        passed=15, failed=5, pct=75.0
    )
    err_low, _ = rc_report_gate.validate_gate_approval(st)
    assert "below threshold" in err_low


# --------------------------------------------------------------------------- cut_ri_branch, integ_prs & wiki_payload tests

def test_cut_ri_branch_integ_prs_target_scoping_and_hotfix_wiki_naming(monkeypatch):
    st = _signed_hotfix_state()
    st.versions["authenticator"] = "release/2026/12/16"
    for p in ("hotfix_prep", "build_verify"):
        for s in Orchestrator(CONFIG, st, as_of=date(2026, 12, 16), step_defaults={}).workflow.phase(p).steps:
            st.set_step(p, s.id, StepState(status="done"))
            if s.is_gate:
                st.gate_decisions.append({"step": s.key, "decision": "approved", "at": "2026-12-16T00:00:00Z", "by": "human", "comment": "ok"})

    created_ri: list = []
    monkeypatch.setattr(env_mod, "allow_prod_writes_in_test", lambda *_a, **_kw: True)
    monkeypatch.setattr(
        P,
        "inspect_auth_branch_refs",
        lambda names: (True, {"working-release/2026/12/16": SHA_PATCH, "release-integration/2026/12/16": None}, ""),
    )
    monkeypatch.setattr(
        P,
        "create_auth_branch_refs",
        lambda brs, sha: (created_ri.append((list(brs), sha)) or (True, {"branches": {brs[0]: sha}, "commit": sha}, "")),
    )

    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 16), step_defaults={})
    act = orch.step_once()
    assert act.kind == "ran" and act.step == "cut_ri_branch"
    assert created_ri == [(["release-integration/2026/12/16"], SHA_PATCH)]
    assert st.get_step("finalize", "cut_ri_branch").status == "done"

    # integ_prs selects ONLY ["authenticator"] when targets=["authenticator"]
    assert integ_prs._selected_repos(orch.context("finalize", "integ_prs")) == ["authenticator"]

    # wiki_payload produces a hotfix-specific page name that never collides with monthly
    monkeypatch.setattr(env_mod, "artifact_prefix", lambda _k: "")
    p_name = wiki_payload.page_name(orch.context("rollout_start", "wiki_payload"))
    assert p_name == "December 2026 Hotfix Release (2026-12-16-hotfix)"


def test_list_auth_release_branches_returns_last_10_with_matched_release_tags(monkeypatch):
    """`list_auth_release_branches(top=10)` sorts release/YYYY/MM/DD descending and resolves
    lightweight + annotated (peeledObjectId) release tags onto matching branch commits."""
    from tools.pipelines import _rest as R

    branch_refs = [
        {"name": f"refs/heads/release/2026/{m:02d}/05", "objectId": f"{m:040x}"}
        for m in range(1, 13)
    ] + [{"name": "refs/heads/release/not-dated", "objectId": "f" * 40}]
    tag_refs = [
        {"name": "refs/tags/6.2611.7583", "objectId": f"{11:040x}"},
        {"name": "refs/tags/v6.2611.0000-old", "objectId": f"{11:040x}"},
        {"name": "refs/tags/6.2610.7075", "objectId": "e" * 40, "peeledObjectId": f"{10:040x}"},
    ]

    def fake_get(url, timeout=60):
        if "filter=heads/release/" in url:
            return (True, {"value": branch_refs}, "")
        if "filter=tags/" in url and "peelTags=true" in url:
            return (True, {"value": tag_refs}, "")
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr(P, "_ado_rest_get", fake_get)
    ok, items, det = P.list_auth_release_branches(top=10, timeout=10)
    assert ok and det == ""
    assert len(items) == 10
    assert items[0]["branch"] == "release/2026/12/05" and items[0]["tag"] is None
    assert items[1]["branch"] == "release/2026/11/05" and items[1]["tag"] == "6.2611.7583"
    assert items[2]["branch"] == "release/2026/10/05" and items[2]["tag"] == "6.2610.7075"
    assert items[-1]["branch"] == "release/2026/03/05"


def test_resolve_auth_rc_template_parameters_adapts_across_branch_schemas_and_detects_drift(monkeypatch):
    """YAML introspection omits optional params absent on older branches, includes them on newer
    branches, and fails fast with declared params when a required param/value is renamed."""
    old_yaml = """
parameters:
- name: buildType
  type: string
  default: Official
  values: [Official, ReleaseCandidate]
- name: adAccountsVersion
  type: string
  default: 'Default'
- name: commonVersion
  type: string
  default: 'Default'
- name: msalVersion
  type: string
  default: 'Default'
variables:
  x: ${{ eq(parameters.buildType, 'ReleaseCandidate') }}
"""
    new_yaml = old_yaml.replace(
        "- name: adAccountsVersion",
        "- name: forceBypassPlayIntegrityOnDemand\n  type: boolean\n  default: true\n- name: adAccountsVersion",
    )
    broken_yaml = old_yaml.replace("name: buildType", "name: releaseMode")

    def _mock_file(txt):
        monkeypatch.setattr(P, "_ado_rest_get_text", lambda _u, _t=30: (True, json.dumps({"content": txt}), ""))

    _mock_file(old_yaml)
    ok_old, params_old, det_old, meta_old = P.resolve_auth_rc_template_parameters("release/2026/11/02")
    assert ok_old and det_old == ""
    assert "forceBypassPlayIntegrityOnDemand" not in params_old
    assert meta_old["omitted_optional"] == ["forceBypassPlayIntegrityOnDemand"]

    _mock_file(new_yaml)
    ok_new, params_new, det_new, meta_new = P.resolve_auth_rc_template_parameters("working")
    assert ok_new and det_new == ""
    assert params_new["forceBypassPlayIntegrityOnDemand"] == "true"
    assert meta_new["applied_optional"] == ["forceBypassPlayIntegrityOnDemand"]

    _mock_file(broken_yaml)
    ok_bad, params_bad, det_bad, meta_bad = P.resolve_auth_rc_template_parameters("release/2027/01/01")
    assert not ok_bad and params_bad is None
    assert "missing required parameter 'buildType'" in det_bad
    assert "releaseMode" in det_bad
    assert "releaseMode" in meta_bad["declared_parameters"]


def test_entry_gate_build_defs_checks_auth_pipeline_yaml_contracts(monkeypatch):
    """Entry Gate `verify_build_defs` checks 475778 YAML parameters & 397224 YAML stages on
    the release's target branch and fails immediately on breaking contract drift."""
    from phases import readiness_verifiers as RV
    from tools import checks as CH

    st = _signed_hotfix_state(source_branch="release/2026/11/05")
    item = {
        "id": "build_access",
        "checks": [
            {"type": "ado_build_def", "name": "475778", "org": "https://msazure.visualstudio.com/", "project": "One", "id": 475778, "url": "https://example/475778"},
            {"type": "ado_build_def", "name": "397224", "org": "https://msazure.visualstudio.com/", "project": "One", "id": 397224, "url": "https://example/397224"},
        ],
    }
    monkeypatch.setattr(CH, "check_ado_build_def", lambda *a: SimpleNamespace(ok=True, detail="accessible"))

    rc_yaml = """
parameters:
- name: buildType
  type: string
  values: [Official, ReleaseCandidate]
- name: adAccountsVersion
  type: string
- name: commonVersion
  type: string
- name: msalVersion
  type: string
"""
    rel_yaml_ok = "\n".join(f"  - stage: {sid}" for sid in P.AUTH_STAGE_LABELS.keys())
    rel_yaml_missing = rel_yaml_ok.replace("Progress_Prod_5\n", "Rollout_Prod_5\n")

    def _serve(rc_txt, rel_txt):
        def _fake(url, _t=30):
            if "AndroidBuildUnified.yml" in url:
                assert "release%2F2026%2F11%2F05" in url
                return (True, json.dumps({"content": rc_txt}), "")
            if "AndroidRelease.yml" in url:
                return (True, json.dumps({"content": rel_txt}), "")
            raise AssertionError(url)
        monkeypatch.setattr(P, "_ado_rest_get_text", _fake)

    _serve(rc_yaml, rel_yaml_ok)
    res_ok = RV.verify_build_defs(item, st)
    assert res_ok.status == "pass"
    assert len(res_ok.details) == 4
    assert all(d["ok"] for d in res_ok.details)

    _serve(rc_yaml, rel_yaml_missing)
    res_fail = RV.verify_build_defs(item, st)
    assert res_fail.status == "fail"
    failed = [d for d in res_fail.details if not d["ok"]]
    assert len(failed) == 1
    assert "Progress_Prod_5" in failed[0]["detail"]
    assert "Rollout_Prod_5" in failed[0]["detail"]


# --------------------------------------------------------------------------- partner notification rules

def test_hotfix_skips_partner_notifications_before_p3_and_uses_authenticator_template(tmp_path):
    """Hotfix releases must not auto-send partner emails in P0–P2 (hotfix_prep, build_verify,
    finalize), must activate partner comms only at P3 (rollout_start), and must always use
    the Authenticator rollout template (including save_partner_note & preview)."""
    from orchestrator import auth_rollout_email as ARE, board_view as BV, status_email as SE
    from orchestrator.commands import console_rpc

    runs_root = str(tmp_path / "runs")
    st = _signed_hotfix_state()
    st.versions["authenticator"] = "release/2026/12/16"
    # Advance into P1 (build_verify) — where monthly SDK partner emails would otherwise fire.
    for sid in ("cut_branches", "commit_changes", "trigger_rc_build"):
        st.set_step("hotfix_prep", sid, StepState(status="done"))
    C.save_state(st, runs_root, st.release_id)

    eod_utc = datetime(2026, 12, 17, 1, 30, tzinfo=timezone.utc)  # 17:30 PT Wed
    orch_p1 = Orchestrator(CONFIG, st, as_of=eod_utc, step_defaults={})
    assert orch_p1.scheduling().frontier.id == "build_verify"

    sdk_res = SE.evaluate_and_deliver_partner_status(
        orch_p1,
        waiting={"blocked_count": 0},
        risk={"level": "normal"},
        runs_root=runs_root,
        config_path=CONFIG,
        now_utc=eod_utc,
        deliver=True,
    )
    assert sdk_res == {"sent": False, "due": False, "reason": "outside_active_sdk_window"}

    ar_res = ARE.evaluate_and_deliver_auth_rollout_status(
        orch_p1,
        runs_root=runs_root,
        config_path=CONFIG,
        now_utc=eod_utc,
        deliver=True,
    )
    assert ar_res == {"sent": False, "due": False, "reason": "outside_auth_rollout_window"}

    snap_p1 = BV.build_board_snapshot(orch_p1, runs_root=runs_root, config_path=CONFIG)
    ps_p1 = snap_p1["drain_journal"]["partner_status"]
    assert ps_p1["active"] is False
    assert ps_p1["status"] == "upcoming"
    assert ps_p1["template"] == "authenticator"
    assert "P3" in ps_p1["status_label"]
    assert "P3" in ps_p1["when"]

    # On-demand preview & save_partner_note route to Authenticator template/tracker.
    saved = console_rpc.handle_rpc(
        "save_partner_note",
        {"release": st.release_id, "note": "Hotfix targets sign-in regression."},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert saved["ok"] is True
    assert saved["snapshot"]["drain_journal"]["partner_status"]["pending_owner_note"] == "Hotfix targets sign-in regression."

    preview = console_rpc.handle_rpc(
        "send_partner_update",
        {"release": st.release_id, "note": "Hotfix targets sign-in regression.", "preview": True},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert preview["ok"] is True
    assert "Microsoft Authenticator Android" in preview["preview"]["subject"]
    assert "Hotfix Release" in preview["preview"]["subject"]
    assert "Hotfix targets sign-in regression." in preview["preview"]["html"]

    # Combined SDK+Auth hotfix also skips SDK partner emails and uses the Authenticator template.
    st_both = _signed_hotfix_state(release_id="2026-12-16-both-hotfix")
    st_both.targets = ["sdk", "authenticator"]
    assert SE.uses_auth_rollout_template(st_both, "build_verify") is True
    assert SE.in_window(st_both, ["sdk_hotfix_prep", "sdk_hotfix_rc", "sdk_hotfix_publish", "hotfix_prep", "build_verify", "finalize", "rollout_start"])[0] is False

    # Advance through P1 (build_verify) and P2 (finalize) into P3 (rollout_start).
    st_p3, _ = C.load_orch(runs_root, st.release_id, CONFIG)
    for sid in ("auth_ecs", "telemetry_verify", "auth_ecs_ui", "rc_report_generate", "rc_report_notify"):
        st_p3.set_step("build_verify", sid, StepState(status="done"))
    st_p3.set_step("build_verify", "rc_report_gate", StepState(status="done"))
    st_p3.gate_decisions.append({"step": "build_verify.rc_report_gate", "decision": "approved"})
    for sid in ("cut_ri_branch", "integ_prs", "integ_prs_merged"):
        st_p3.set_step("finalize", sid, StepState(status="done"))
    C.save_state(st_p3, runs_root, st_p3.release_id)

    orch_p3_start = Orchestrator(CONFIG, st_p3, as_of=eod_utc, step_defaults={})
    assert orch_p3_start.scheduling().frontier.id == "rollout_start"
    snap_p3_start = BV.build_board_snapshot(orch_p3_start, runs_root=runs_root, config_path=CONFIG)
    assert snap_p3_start["drain_journal"]["partner_status"]["active"] is True
    assert snap_p3_start["drain_journal"]["partner_status"]["template"] == "authenticator"

    # Complete P3 (including 100% Beta promotion) -> Authenticator rollout email becomes due.
    for sid in ("identify_auth_build", "tag_authenticator", "wiki_payload", "signoff_start", "upload_alpha", "verify_alpha_uploaded", "upload_whats_new"):
        st_p3.set_step("rollout_start", sid, StepState(status="done"))
    st_p3.set_step("rollout_start", "beta_play_store", StepState(status="done", completed_at=eod_utc.isoformat()))
    C.save_state(st_p3, runs_root, st_p3.release_id)

    orch_p3 = Orchestrator(CONFIG, st_p3, as_of=eod_utc, step_defaults={})
    assert orch_p3.scheduling().frontier.id == "monitor"
    snap_p3 = BV.build_board_snapshot(orch_p3, runs_root=runs_root, config_path=CONFIG)
    ps_p3 = snap_p3["drain_journal"]["partner_status"]
    assert ps_p3["active"] is True
    assert ps_p3["status"] == "active"
    assert ps_p3["template"] == "authenticator"

    ar_p3 = ARE.evaluate_and_deliver_auth_rollout_status(
        orch_p3,
        runs_root=runs_root,
        config_path=CONFIG,
        now_utc=eod_utc,
        deliver=False,
    )
    assert ar_p3["due"] is True
    assert "Microsoft Authenticator Android" in ar_p3["subject"]
    assert "Hotfix Release" in ar_p3["subject"]
    assert "100% Beta" in ar_p3["subject"]


def test_hotfix_rc_triage_omits_mrwp_and_retry_failed_pipeline_stages_rpc(tmp_path, monkeypatch):
    """Authenticator-only hotfix RC triage HTML must NOT render MRWP Local/ECS or Broker Cherry-Pick
    links (while Monthly retains all 3 legs), and `retry_failed_pipeline_stages` previews with
    review_hash, triggers ADO stage retry, and transitions `auth_ecs_ui` back to `in_flight`."""
    from orchestrator import diagnosis as DIAG
    from orchestrator.commands import console_rpc

    # 1. Triage HTML scopes strictly to legs present in `leg_summaries`
    hotfix_html = DIAG.format_rc_triage_html(
        None,
        doc_links=[d for d in DIAG.RC_TRIAGE_DOC_LINKS if "broker" not in d["name"].lower()],
        leg_summaries={
            "authenticator": {"status": "attention", "summary": "79.3% pass (UI)", "links": []},
        },
    )
    assert "Authenticator ECS" in hotfix_html
    assert "MRWP Local" not in hotfix_html
    assert "MRWP ECS" not in hotfix_html
    assert "Broker Cherry-Pick Guide" not in hotfix_html
    assert "across Authenticator ECS" in hotfix_html

    monthly_html = DIAG.format_rc_triage_html(
        None,
        doc_links=list(DIAG.RC_TRIAGE_DOC_LINKS),
        leg_summaries={
            "local": {"status": "clean", "summary": "100%", "links": []},
            "ecs": {"status": "clean", "summary": "100%", "links": []},
            "authenticator": {"status": "attention", "summary": "79.3%", "links": []},
        },
    )
    assert "1. MRWP Local" in monthly_html
    assert "2. MRWP ECS" in monthly_html
    assert "3. Authenticator ECS" in monthly_html

    # 2. `retry_failed_pipeline_stages` preview + review_hash + execute + reopen auth_ecs_ui
    runs_root = str(tmp_path / "runs")
    st = _signed_hotfix_state()
    st.versions["authenticator"] = "release/2026/12/16"
    for sid in ("cut_branches", "commit_changes", "trigger_rc_build"):
        st.set_step("hotfix_prep", sid, StepState(status="done"))
    for sid in ("auth_ecs", "telemetry_verify", "auth_ecs_ui", "rc_report_generate", "rc_report_notify"):
        st.set_step("build_verify", sid, StepState(status="done"))
    st.pipeline_runs = {
        "rcs": [
            {
                "rc": 1,
                "auth": {
                    "build": {"run_id": "197055075", "rc": 1, "build_number": "6.2612.8416", "complete": True, "result": "succeeded"},
                    "test": {"run_id": "197205284", "complete": True},
                },
            }
        ]
    }
    C.save_state(st, runs_root, st.release_id)

    retried_calls: list[tuple] = []
    monkeypatch.setattr(
        P,
        "find_failed_stages",
        lambda org, proj, bid: (
            True,
            [{"identifier": "uiAutomatorE2e", "name": "Run UIAutomator E2E Tests", "state": "completed", "result": "failed", "attempt": 1}],
            "",
        ),
    )
    monkeypatch.setattr(
        P,
        "retry_build_stage",
        lambda org, proj, bid, stg, **_kw: (retried_calls.append((bid, stg)) or (True, "ok")),
    )

    prev = console_rpc.handle_rpc(
        "retry_failed_pipeline_stages",
        {"release": st.release_id, "step": "auth_ecs_ui", "confirm": False},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert prev["ok"] is True
    assert prev["preview"]["build_id"] == "197205284"
    assert prev["preview"]["stages"][0]["identifier"] == "uiAutomatorE2e"
    rhash = prev["preview"]["review_hash"]

    bad = console_rpc.handle_rpc(
        "retry_failed_pipeline_stages",
        {"release": st.release_id, "step": "auth_ecs_ui", "confirm": True, "review_hash": "sha256:wrong"},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert bad["ok"] is False and retried_calls == []

    done = console_rpc.handle_rpc(
        "retry_failed_pipeline_stages",
        {"release": st.release_id, "step": "auth_ecs_ui", "confirm": True, "review_hash": rhash},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert done["ok"] is True
    assert retried_calls == [("197205284", "uiAutomatorE2e")]
    reloaded = C.load_state(runs_root, st.release_id)
    assert reloaded.get_step("build_verify", "auth_ecs_ui").status == "in_flight"

    # 3. `execute_unblock` with `retry_failed_pipeline_stages` must auto-preview + confirm (not return a preview no-op)
    retried_calls.clear()
    reloaded.set_step("build_verify", "auth_ecs_ui", StepState(status="blocked"))
    reloaded.pipeline_runs["rcs"][-1]["auth"]["test"] = {"run_id": "197205284", "complete": False}
    C.save_state(reloaded, runs_root, st.release_id)
    unblocked = console_rpc.handle_rpc(
        "execute_unblock",
        {
            "release": st.release_id,
            "action": {"type": "retry_failed_pipeline_stages", "phase": "build_verify", "step": "auth_ecs_ui"},
        },
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert unblocked["ok"] is True
    assert "preview" not in unblocked
    assert retried_calls == [("197205284", "uiAutomatorE2e")]
    assert C.load_state(runs_root, st.release_id).get_step("build_verify", "auth_ecs_ui").status == "in_flight"


def test_gate_decision_with_threshold_override_round_trips_through_state_load(tmp_path):
    """Approving a gate with `--override-threshold` records `threshold_override: True`, which must
    reload cleanly through `ReleaseState.load()` without raising `Invalid gate decisions`."""
    runs_root = str(tmp_path / "runs")
    st = _signed_hotfix_state()
    st.gate_decisions.append({
        "step": "build_verify.rc_report_gate",
        "decision": "approved",
        "at": "2026-12-17T22:19:04+00:00",
        "by": "human",
        "comment": "Accepted known Firebase flake",
        "threshold_override": True,
    })
    C.save_state(st, runs_root, st.release_id)
    reloaded = C.load_state(runs_root, st.release_id)
    assert reloaded.gate_decisions[-1]["threshold_override"] is True


def test_integration_scope_respects_release_targets_for_auth_only_hotfix(monkeypatch):
    """`_integration_scope` must scope to `["authenticator"]` for Authenticator-only hotfixes even
    when `state.versions` carries pinned GA SDK versions (`common`, `msal`, `broker`)."""
    from steps.finalize import _git_write_plans as GWP

    st = _signed_hotfix_state()
    st.versions = {
        "authenticator": "release/2026/12/16",
        "common": "25.0.0",
        "msal": "8.6.0",
        "broker": "16.7.0",
    }
    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 16), step_defaults={})
    monkeypatch.setattr(GWP.G, "remote_url", lambda _p: "https://msazure.visualstudio.com/One/_git/AD-MFA-phonefactor-phoneApp-android")
    scope = GWP._integration_scope(orch.context("finalize", "integ_prs"), SimpleNamespace(release=st.release_id, repos=None, pbi="123456", pbi_title=None))
    assert scope["repos"] == ["authenticator"]
    assert list(scope["versions"].keys()) == ["authenticator"]


def test_trigger_auth_rc_build_adopts_existing_run_and_console_rerun_fences_active_writer(tmp_path, monkeypatch):
    """`cmd_trigger_auth_rc_build` adopts an already-queued RC build on the same commit instead of
    double-queueing, `rerun_step` refuses to clear an active writer without `prior_writer_stopped`,
    and `queue_auth_ui_tests` validates state eligibility BEFORE mutating ADO."""
    from orchestrator import environment as env_mod, health_audit as HA
    from orchestrator.commands import console_rpc, hotfix_cmd

    # 1. `sanitize_unblock_action` requires confirmation whenever `prior_writer_stopped` is true
    sanitized = HA.sanitize_unblock_action({
        "type": "rerun_step",
        "phase": "hotfix_prep",
        "step": "trigger_rc_build",
        "prior_writer_stopped": True,
    })
    assert sanitized is not None
    assert sanitized["prior_writer_stopped"] is True
    assert sanitized["requires_confirmation"] is True

    # 2. `cmd_trigger_auth_rc_build` adopts existing #475778 build on `working_commit` without calling `queue_auth_rc_build`
    runs_root = str(tmp_path / "runs")
    st = _signed_hotfix_state()
    st.created_at = "2026-12-16T10:00:00+00:00"
    st.versions["authenticator"] = "release/2026/12/16"
    for sid in ("cut_branches", "commit_changes"):
        st.set_step("hotfix_prep", sid, StepState(status="done"))
    C.save_state(st, runs_root, st.release_id)

    monkeypatch.setattr(env_mod, "allow_prod_writes_in_test", lambda *_a, **_kw: True)
    monkeypatch.setattr(
        P,
        "inspect_auth_branch_refs",
        lambda _brs: (True, {"release/2026/12/16": "a" * 40, "working-release/2026/12/16": "b" * 40}, ""),
    )
    monkeypatch.setattr(
        P,
        "resolve_auth_rc_template_parameters",
        lambda *_a, **_kw: (True, {"buildType": "ReleaseCandidate", "adAccountsVersion": "Default", "commonVersion": "Default", "msalVersion": "Default"}, "", None),
    )
    monkeypatch.setattr(
        P,
        "_az_json",
        lambda *_a, **_kw: (
            True,
            [{
                "id": 200777,
                "buildNumber": "6.2612.9001-rc200777",
                "sourceVersion": "b" * 40,
                "status": "inProgress",
                "queueTime": "2026-12-16T10:05:00+00:00",
                "templateParameters": {"buildType": "ReleaseCandidate"},
            }],
            "",
        ),
    )
    monkeypatch.setattr(
        P,
        "find_existing_auth_rc_build_for_commit",
        lambda br, sha, **kw: P.find_existing_auth_rc_build_for_commit.__wrapped__(br, sha, **kw)
        if hasattr(P.find_existing_auth_rc_build_for_commit, "__wrapped__")
        else (
            True,
            {
                "run_id": 200777,
                "build_number": "6.2612.9001-rc200777",
                "branch": "refs/heads/working-release/2026/12/16",
                "url": P.auth_build_url(200777),
                "adopted_existing": True,
            },
            "",
        ),
    )
    queue_calls: list = []
    monkeypatch.setattr(P, "queue_auth_rc_build", lambda *a, **kw: (queue_calls.append((a, kw)) or (False, None, "should not queue")))

    args = SimpleNamespace(
        runs_root=runs_root,
        release=st.release_id,
        config=CONFIG,
        as_of="2026-12-16",
        dry_run=False,
        execute=True,
        auto_approve=True,
        review_hash=None,
        approved_by=None,
        executor="auth-hotfix-rc-automation",
    )
    with C.state_lock(runs_root, st.release_id):
        assert hotfix_cmd.cmd_trigger_auth_rc_build(args) == 0
    assert queue_calls == []
    reloaded = C.load_state(runs_root, st.release_id)
    assert "Adopted existing" in (reloaded.get_step("hotfix_prep", "trigger_rc_build").note or "")

    # 3a. Active writer on `hotfix_prep.trigger_rc_build` blocks unchecked `rerun_step`, and succeeds with `prior_writer_stopped=True`
    reloaded.set_step(
        "hotfix_prep",
        "trigger_rc_build",
        StepState(
            status="blocked",
            execution={
                "id": "exec-live-1",
                "owner": "worker-1",
                "started_at": "2026-12-16T10:10:00+00:00",
                "write_review": {"hash": "sha256:" + ("a" * 64), "approved_by": "auth-hotfix-rc-automation"},
            },
        ),
    )
    C.save_state(reloaded, runs_root, st.release_id)

    rerun_denied = console_rpc.handle_rpc(
        "rerun_step",
        {"release": st.release_id, "phase": "hotfix_prep", "step": "trigger_rc_build", "reason": "Try rerun", "auto_drain": False},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert rerun_denied["ok"] is False

    rerun_allowed = console_rpc.handle_rpc(
        "rerun_step",
        {
            "release": st.release_id,
            "phase": "hotfix_prep",
            "step": "trigger_rc_build",
            "reason": "Confirmed worker stopped",
            "prior_writer_stopped": True,
            "auto_drain": False,
        },
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert rerun_allowed["ok"] is True

    # 3b. Active downstream transactional effect (`finalize.cut_ri_branch`) blocks `queue_auth_ui_tests` BEFORE calling ADO
    reloaded2 = C.load_state(runs_root, st.release_id)
    reloaded2.set_step("hotfix_prep", "trigger_rc_build", StepState(status="done"))
    reloaded2.set_step("build_verify", "auth_ecs", StepState(status="done"))
    reloaded2.set_step("build_verify", "auth_ecs_ui", StepState(status="done"))
    from orchestrator import effects as eff_mod
    cut_input = {"release": st.release_id, "source_branch": "release/2026/12/16", "branch_date": "2026-12-16", "release_branch": "release/2026/12/16", "working_branch": "working-release/2026/12/16", "ri_branch": "release-integration/2026/12/16", "dry_run": False, "__effect_defaults__": {}}
    op_key = eff_mod.input_key("cut_ri_branch", cut_input)
    reloaded2.set_step(
        "finalize",
        "cut_ri_branch",
        StepState(
            status="blocked",
            execution={
                "id": "exec-cut-ri-1",
                "owner": "engine",
                "started_at": "2026-12-16T10:20:00+00:00",
                "effect_mode": "transactional",
                "effect_recovery": "frozen",
                "operation_key": op_key,
                "effect_input": cut_input,
            },
        ),
    )
    reloaded2.pipeline_runs = {
        "rcs": [{"rc": 1, "auth": {"build": {"run_id": "200777", "build_number": "6.2612.9001"}}}]
    }
    C.save_state(reloaded2, runs_root, st.release_id)

    ui_queued: list = []
    monkeypatch.setattr(P, "queue_auth_ui_tests", lambda *a, **kw: (ui_queued.append(a) or (True, {"run_id": 888, "url": "https://x", "branch": "refs/heads/working-release/2026/12/16", "apk_build_number": "6.2612.9001"}, "")))
    prev_ui = console_rpc.handle_rpc(
        "queue_auth_ui_tests",
        {"release": st.release_id, "confirm": False},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    blocked_ui = console_rpc.handle_rpc(
        "queue_auth_ui_tests",
        {"release": st.release_id, "confirm": True, "review_hash": prev_ui["preview"]["review_hash"]},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert blocked_ui["ok"] is False
    assert ui_queued == []  # ZERO ADO builds queued when downstream invalidation is blocked!


def _signed_regular_state(
    release_id="2026-12-16-auth",
    *,
    ccd="2026-12-16",
    targets=None,
):
    from orchestrator import m365_capabilities as M

    st = ReleaseState(
        release_id=release_id,
        ccd=ccd,
        ccd_source="manual",
        target_month=ccd[:7],
        owner_email="owner@microsoft.com",
        owner_name="Release Owner",
        timezone="America/Los_Angeles",
        release_kind="monthly",
        targets=list(targets or ["authenticator"]),
    )
    st._checkpoint = lambda: None
    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 17), step_defaults={})
    chk = orch.gate.checklist()
    for it in chk["items"]:
        iid = it["id"]
        if it.get("verify") == "auto":
            extra = {"capability_binding": M.binding(st)} if iid == "m365_access" else {}
            st.readiness_items[iid] = {
                "status": "pass",
                "message": "ok",
                "at": "2026-12-16T00:00:00+00:00",
                **extra,
            }
    orch.gate.sign([it["id"] for it in chk["attest_items"]], note="confirmed")
    return st


def test_hotfix_rejects_working_mainline_branch_across_init_state_and_cut(tmp_path, capsys):
    """Hotfix releases strictly target existing `release/*` branches and reject `working`."""
    from orchestrator import cli

    rc = cli.main([
        "--runs-root", str(tmp_path),
        "--config", CONFIG,
        "init",
        "--kind", "hotfix",
        "--target", "authenticator",
        "--ccd", "2026-12-16",
        "--source-branch", "working",
        "--json",
    ])
    assert rc == 1
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["initialized"] is False
    assert "cannot use mainline branch 'working'" in parsed["error"]

    st_bad = _signed_hotfix_state(source_branch="working")
    bad_path = tmp_path / "bad-state.json"
    st_bad.save(str(bad_path))
    with pytest.raises(ValueError, match="cannot cut from mainline 'working'"):
        ReleaseState.load(str(bad_path))

    orch_bad = Orchestrator(CONFIG, st_bad, as_of=date(2026, 12, 16), step_defaults={})
    act = orch_bad.run_task("hotfix_prep", "cut_branches")
    assert st_bad.get_step("hotfix_prep", "cut_branches").status == "blocked"
    assert "cannot cut from mainline 'working'" in act.message


def test_authenticator_only_regular_release_defers_release_branch_and_skips_zero_diff_prs(monkeypatch, tmp_path):
    """Authenticator-only regular release (`release_kind='monthly'`, `targets=['authenticator']`):
    1. `build_verify.cut_branches` cuts ONLY `working-release/YYYY/MM/DD` from `working`,
    2. `build_verify.trigger_rc_build` + `trigger-auth-rc-build` queues `#475778` on `working-release/*`,
    3. `finalize.cut_ri_branch` cuts `release/YYYY/MM/DD` directly at validated `working-release/*` SHA
       (and skips `release-integration/*` when `working_sha == source_commit`),
    4. `integ_prs` + `integ_prs_merged` complete cleanly with 0 PRs,
    5. `identify_auth_build` matches `355246` directly against `release_commit`."""
    from orchestrator import board_view, environment as env_mod
    from steps.build_verify import trigger_rc_build as BV_TRB
    from steps.finalize import integ_prs as IP, integ_prs_merged as IPM
    from steps.preflight import flight_reminder as FR
    from steps.rollout_start import identify_auth_build as IAB

    monkeypatch.setattr(env_mod, "allow_prod_writes_in_test", lambda *_a, **_kw: True)

    created_batches: list[tuple[list[str], str]] = []
    monkeypatch.setattr(
        P,
        "create_auth_branch_refs",
        lambda branches, sha, **_kw: (created_batches.append((list(branches), sha)) or (True, {"branches": branches}, "")),
    )

    st = _signed_regular_state("2026-12-16-auth", ccd="2026-12-16", targets=["authenticator"])
    src_sha = "a" * 40

    # Preflight flight_reminder renders only the 2 Auth bullets without SDK local-flights audit
    orch_pre = Orchestrator(CONFIG, st, as_of=date(2026, 12, 17), step_defaults={})
    fr_out = FR.build(orch_pre.context("preflight", "flight_reminder"))
    assert fr_out.__class__.__name__ == "NeedsSkill"
    assert "[Auth App]" in fr_out.payload["content"]
    assert "[Broker &amp; Common]" not in fr_out.payload["content"]

    for sid in ("flight_reminder", "lockdown", "cg", "vitals"):
        st.set_step("preflight", sid, StepState(status="done"))
    for sid in ("pr_reminder", "localization", "localization_pr"):
        st.set_step("ccd", sid, StepState(status="done"))

    orch = Orchestrator(
        CONFIG,
        st,
        as_of=date(2026, 12, 17),
        step_defaults={
            "build_verify.cut_branches": {"source_commit": src_sha, "existing_branches": {}},
        },
    )

    # 1. build_verify.cut_branches cuts ONLY working-release/2026/12/16
    act = orch.run_task("build_verify", "cut_branches")
    assert act.kind == "ran" and st.get_step("build_verify", "cut_branches").status == "done"
    assert created_batches == [(["working-release/2026/12/16"], src_sha)]
    assert st.versions["authenticator"] == "release/2026/12/16"
    assert st.get_step("build_verify", "cut_branches").data["defer_release_branch"] is True

    # Board view renders "Auth Branches" card with "at freeze" label before finalize
    snap_mid = board_view.build_board_snapshot(orch)
    br_card = next(c for c in snap_mid["top_cards"] if c["id"] == "hotfix_branches")
    assert br_card["title"] == "Auth Branches"
    assert br_card["sub"] == "Source: working"
    assert "at freeze" in br_card["lanes"][0]["label"]

    # 2. build_verify.trigger_rc_build plans & executes via trigger-auth-rc-build
    orch_rc = Orchestrator(
        CONFIG,
        st,
        as_of=date(2026, 12, 17),
        step_defaults={
            "build_verify.trigger_rc_build": {
                "working_commit": src_sha,
            }
        },
    )
    ok_plan, plan, detail, _links = BV_TRB.inspect_plan(orch_rc.context("build_verify", "trigger_rc_build"))
    assert ok_plan is True, detail
    assert plan["working_branch"] == "working-release/2026/12/16"
    assert plan["working_commit"] == src_sha

    queued: list[tuple] = []
    monkeypatch.setattr(
        P,
        "inspect_auth_branch_refs",
        lambda names: (True, {"working-release/2026/12/16": src_sha}, ""),
    )
    monkeypatch.setattr(
        P,
        "resolve_auth_rc_template_parameters",
        lambda *_a, **_kw: (
            True,
            {"buildType": "ReleaseCandidate", "adAccountsVersion": "Default", "commonVersion": "Default", "msalVersion": "Default"},
            "",
            None,
        ),
    )
    monkeypatch.setattr(
        P,
        "find_existing_auth_rc_build_for_commit",
        lambda *_a, **_kw: (True, None, ""),
    )
    monkeypatch.setattr(
        P,
        "queue_auth_rc_build",
        lambda br, *, template_parameters=None: (
            queued.append((br, dict(template_parameters or {})))
            or (True, {"run_id": 200777, "url": P.auth_build_url(200777)}, "")
        ),
    )
    runs_root = str(tmp_path / "runs")
    C.save_state(st, runs_root, st.release_id)
    args = SimpleNamespace(
        runs_root=runs_root,
        release=st.release_id,
        config=CONFIG,
        as_of="2026-12-17",
        dry_run=False,
        execute=True,
        auto_approve=True,
        executor="auth-hotfix-rc-automation",
        review_hash=None,
        approved_by=None,
        execution_id=None,
    )
    with C.state_lock(runs_root, st.release_id):
        assert hotfix_cmd.cmd_trigger_auth_rc_build(args) == 0
    assert queued and queued[0][0] == "release/2026/12/16"
    st = C.load_state(runs_root, st.release_id)
    st._checkpoint = lambda: None
    assert st.get_step("build_verify", "trigger_rc_build").status == "done"

    for sid in ("auth_ecs", "telemetry_verify", "auth_ecs_ui", "rc_report_generate", "rc_report_notify", "rc_report_gate"):
        st.set_step("build_verify", sid, StepState(status="done"))
    st.gate_decisions.append({
        "step": "build_verify.rc_report_gate",
        "decision": "approved",
        "at": "2026-12-17T12:00:00+00:00",
        "by": "owner@microsoft.com",
    })
    for sid in ("clone_plans_auth", "ui_test_status", "distribute_tests", "send_invite", "activate_chat", "bugbash_updates"):
        st.set_step("bug_bash", sid, StepState(status="done"))

    # 3. cut_ri_branch with NO RC-only commits (working_sha == src_sha): cuts ONLY release/*, skips RI
    created_batches.clear()
    orch_fin = Orchestrator(
        CONFIG,
        st,
        as_of=date(2026, 12, 17),
        step_defaults={
            "finalize.cut_ri_branch": {"working_commit": src_sha, "existing_branches": {}},
        },
    )
    fin_act = orch_fin.run_task("finalize", "cut_ri_branch")
    assert fin_act.kind == "ran" and st.get_step("finalize", "cut_ri_branch").status == "done"
    assert created_batches == [(["release/2026/12/16"], src_sha)]
    cut_ri_data = st.get_step("finalize", "cut_ri_branch").data
    assert cut_ri_data["direct_release_branch"] is True
    assert cut_ri_data["release_commit"] == src_sha
    assert cut_ri_data["integration_needed"] is False

    # 4. integ_prs and integ_prs_merged complete cleanly with 0 PRs
    ip_out = IP.build(orch_fin.context("finalize", "integ_prs"))
    assert ip_out.__class__.__name__ == "Done"
    assert "No freeze or integration PRs needed" in ip_out.note
    st.set_step("finalize", "integ_prs", StepState(status="done"))

    ipm_out = IPM.build(orch_fin.context("finalize", "integ_prs_merged"))
    assert ipm_out.__class__.__name__ == "Done"
    st.set_step("finalize", "integ_prs_merged", StepState(status="done"))

    # 5. identify_auth_build skips Freeze PR lookup, polls while 355246 hasn't started, then matches release_commit
    seen_commits: list[str | None] = []
    monkeypatch.setattr(
        P,
        "find_auth_freeze_pr",
        lambda *_a, **_kw: (_ for _ in ()).throw(AssertionError("should not look up Freeze PR")),
    )
    monkeypatch.setattr(
        P,
        "find_final_auth_build",
        lambda br, commit=None, **_kw: (seen_commits.append(commit) or (True, None, "waiting")),
    )
    iab_wait = IAB.build(orch_fin.context("rollout_start", "identify_auth_build"))
    assert iab_wait.__class__.__name__ == "InProgress"
    assert seen_commits == [src_sha]


def test_authenticator_only_regular_release_with_rc_fixes_requires_only_integration_pr(monkeypatch):
    """When RC fixes ARE landed on `working-release/*` (`working_sha != source_commit`) for an
    Authenticator-only regular release, `cut_ri_branch` cuts BOTH `release/*` and `release-integration/*`,
    and `integ_prs` / `integ_prs_merged` require ONLY the integration PR (no freeze PR)."""
    from orchestrator import environment as env_mod
    from steps.finalize import integ_prs as IP

    monkeypatch.setattr(env_mod, "allow_prod_writes_in_test", lambda *_a, **_kw: True)
    created_batches: list[tuple[list[str], str]] = []
    monkeypatch.setattr(
        P,
        "create_auth_branch_refs",
        lambda branches, sha, **_kw: (created_batches.append((list(branches), sha)) or (True, {"branches": branches}, "")),
    )

    st = _signed_regular_state("2026-12-16-auth", ccd="2026-12-16", targets=["authenticator"])
    src_sha = "a" * 40
    patched_sha = "b" * 40
    st.versions["authenticator"] = "release/2026/12/16"
    for sid in ("flight_reminder", "lockdown", "cg", "vitals"):
        st.set_step("preflight", sid, StepState(status="done"))
    for sid in ("pr_reminder", "localization", "localization_pr"):
        st.set_step("ccd", sid, StepState(status="done"))
    st.set_step("build_verify", "cut_branches", StepState(status="done", data={
        "source_branch": "working",
        "source_commit": src_sha,
        "defer_release_branch": True,
    }))
    for sid in ("trigger_rc_build", "auth_ecs", "telemetry_verify", "auth_ecs_ui", "rc_report_generate", "rc_report_notify", "rc_report_gate"):
        st.set_step("build_verify", sid, StepState(status="done"))
    st.gate_decisions.append({
        "step": "build_verify.rc_report_gate",
        "decision": "approved",
        "at": "2026-12-17T12:00:00+00:00",
        "by": "owner@microsoft.com",
    })
    for sid in ("clone_plans_auth", "ui_test_status", "distribute_tests", "send_invite", "activate_chat", "bugbash_updates"):
        st.set_step("bug_bash", sid, StepState(status="done"))

    orch = Orchestrator(
        CONFIG,
        st,
        as_of=date(2026, 12, 17),
        step_defaults={
            "finalize.cut_ri_branch": {"working_commit": patched_sha, "existing_branches": {}},
        },
    )
    act = orch.run_task("finalize", "cut_ri_branch")
    assert act.kind == "ran" and st.get_step("finalize", "cut_ri_branch").status == "done"
    assert created_batches == [(["release/2026/12/16", "release-integration/2026/12/16"], patched_sha)]
    cut_ri_data = st.get_step("finalize", "cut_ri_branch").data
    assert cut_ri_data["direct_release_branch"] is True
    assert cut_ri_data["integration_needed"] is True

    specs = IP._repo_pr_specs(
        orch.context("finalize", "integ_prs"),
        "authenticator",
        {"wr": "working-release/2026/12/16", "r": "release/2026/12/16", "ri": "release-integration/2026/12/16", "target": "working"},
    )
    assert specs == [("integration", "release-integration/2026/12/16", "working")]


def test_single_target_regular_releases_auth_only_and_sdk_only_end_to_end(tmp_path, monkeypatch):
    """Both Authenticator-only and SDK-only regular releases initialize with collision-free IDs,
    compose target-scoped Bug Bash / RC reports / PR scopes, and never leak untargeted checks."""
    from orchestrator.commands import console_rpc
    from orchestrator import diagnosis as DIAG, status_email as SE
    from steps.bug_bash import bugbash_updates as BU, send_invite as SI, ui_results as UR
    from tools import checks

    monkeypatch.setattr(checks, "current_az_user", lambda: "owner@microsoft.com")
    monkeypatch.setattr(checks, "read_pipeline_variable", lambda *_a, **_kw: (True, "", "ok"))

    runs_root = str(tmp_path / "runs")
    os.makedirs(runs_root, exist_ok=True)

    # 1. Console RPC init_release produces `<ccd>-auth` & `<ccd>-sdk` without colliding (and `<ccd>` for Both)
    r_auth = console_rpc.handle_rpc(
        "init_release",
        {"ccd": "2026-12-16", "release_kind": "monthly", "targets": ["authenticator"], "auto_verify": False, "reconcile_ccd": True},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert r_auth["ok"] is True
    assert r_auth["result"]["release_id"] == "2026-12-16-auth"
    assert "reconcile_ccd" not in r_auth  # Pipeline 3155 never touched for Auth-only!

    r_sdk = console_rpc.handle_rpc(
        "init_release",
        {"ccd": "2026-12-16", "release_kind": "monthly", "targets": ["sdk"], "auto_verify": False, "reconcile_ccd": False},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert r_sdk["ok"] is True
    assert r_sdk["result"]["release_id"] == "2026-12-16-sdk"

    r_both = console_rpc.handle_rpc(
        "init_release",
        {"ccd": "2026-12-16", "release_kind": "monthly", "targets": ["sdk", "authenticator"], "auto_verify": False, "reconcile_ccd": False},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert r_both["ok"] is True
    assert r_both["result"]["release_id"] == "2026-12-16"

    # Patch hotfix from release/* still has NO bug_bash phase
    st_patch = _signed_hotfix_state(source_branch="release/2026/12/01")
    orch_p = Orchestrator(CONFIG, st_patch, as_of=date(2026, 12, 16), step_defaults={})
    assert "bug_bash" not in [p.id for p in orch_p.workflow.phases]

    # 2. Authenticator-only Regular Release Bug Bash binding & invite
    st_auth = _signed_regular_state("2026-12-16-auth", ccd="2026-12-16", targets=["authenticator"])
    orch_a = Orchestrator(CONFIG, st_auth, as_of=date(2026, 12, 17), step_defaults={})
    st_auth.pipeline_runs = {
        "rcs": [
            {
                "rc": 1,
                "auth": {
                    "build": {"run_id": "197055075", "rc": 1, "build_number": "6.2612.8416", "complete": True, "result": "succeeded"},
                    "test": {"run_id": "197205284", "complete": True},
                },
            }
        ]
    }
    st_auth.set_step("bug_bash", "clone_plans_auth", StepState(status="done", data={
        "plan_id": 714514,
        "suite_id": 3859999,
        "suite_name": "December 2026 Release",
    }))
    ctx_bb_a = orch_a.context("bug_bash", "bugbash_updates")
    assert UR.is_auth_only(ctx_bb_a) is True and UR.is_sdk_only(ctx_bb_a) is False
    binding_a = UR.current_binding(ctx_bb_a)
    assert binding_a["broker"] is None and binding_a["ecs_build"] is None and binding_a["local_build"] is None
    assert binding_a["auth_apk_build"] == 197055075 and binding_a["auth_test_build"] == 197205284
    link_names_a = [l["name"] for l in BU.plan_links(ctx_bb_a)]
    assert "Authenticator suite" in link_names_a and "Broker test plan" not in link_names_a
    out_inv_a = SI.build(orch_a.context("bug_bash", "send_invite"))
    assert out_inv_a.__class__.__name__ == "NeedsSkill"
    assert "Authenticator Release Bug Bash" in out_inv_a.payload["subject"]
    assert "3859999" in out_inv_a.payload["body"]

    # 3. SDK-only Regular Release RC report, gate, Bug Bash, PR scope, and comms
    from tests import _mrwp_evidence as ME

    st_sdk = _signed_regular_state("2026-12-16-sdk", ccd="2026-12-16", targets=["sdk"])
    st_sdk.versions = {"common": "25.2.0", "msal": "8.8.0", "broker": "16.9.0"}
    suite_rows = {
        ME.PROD: [*( (f"test_{100 + i}_Pass", "Passed") for i in range(19) ), ("test_199_Fail", "Failed")],
    }
    st_sdk.pipeline_runs = {
        "checker": {"run_id": "1001", "when": "2026-12-16T22:00"},
        "orchestrator": {"run_id": "2002", "parked": "Remove RC Tags"},
        "rcs": [
            {
                "rc": 1,
                "ecs": ME.snapshot(3001, suite_rows),
                "local": ME.snapshot(3002, suite_rows),
            }
        ],
    }
    for sid in ("checker_fired", "orchestrator_health", "mrwp_ecs", "mrwp_local"):
        st_sdk.set_step("build_verify", sid, StepState(status="done"))
    orch_s = Orchestrator(CONFIG, st_sdk, as_of=date(2026, 12, 17), step_defaults={"bug_bash.send_invite": {"flags": "flightA:true"}})
    composed_rc = rc_report.compose_full_rc_report(orch_s.context("build_verify", "rc_report_generate"))
    assert "Auth ECS" not in composed_rc["subject"]
    assert "Both MRWP UI legs clear" in composed_rc["standalone_html"]
    ok_gate_err, _ = rc_report_gate.validate_gate_approval(st_sdk)
    assert ok_gate_err == ""
    assert DIAG.compute_step_failure_signature(orch_s, runs_root, "build_verify", "rc_report_gate") is not None

    st_sdk.set_step("bug_bash", "clone_plans_broker", StepState(status="done", data={
        "plan_id": 990011,
        "ui_suite_id": 990012,
        "plan_name": "Android Monthly Release - Dec 2026",
    }))
    ctx_bb_s = orch_s.context("bug_bash", "bugbash_updates")
    assert UR.is_sdk_only(ctx_bb_s) is True and UR.is_auth_only(ctx_bb_s) is False
    binding_s = UR.current_binding(ctx_bb_s)
    assert binding_s["auth"] is None and binding_s["auth_apk_build"] is None
    assert binding_s["ecs_build"] == 3001 and binding_s["local_build"] == 3002
    link_names_s = [l["name"] for l in BU.plan_links(ctx_bb_s)]
    assert "Broker test plan" in link_names_s and "Authenticator suite" not in link_names_s
    out_inv_s = SI.build(orch_s.context("bug_bash", "send_invite"))
    assert out_inv_s.__class__.__name__ == "NeedsSkill"
    assert "SDK Release Bug Bash" in out_inv_s.payload["subject"]
    assert "990011" in out_inv_s.payload["body"]

    # SDK-only finalize PR scope excludes authenticator, and never switches to Auth rollout email
    assert integ_prs._selected_repos(orch_s.context("finalize", "integ_prs")) == ["common", "msal", "broker"]
    st_sdk.set_step("finalize", "final_status_email", StepState(status="done"))
    assert SE.uses_auth_rollout_template(st_sdk, "cleanup") is False
    assert SE.in_window(st_sdk, [p.id for p in orch_s.workflow.phases], orch_s.scheduling())[0] is False







