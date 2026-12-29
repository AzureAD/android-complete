# Copyright (c) Microsoft Corporation. All rights reserved.
"""Unit tests for `orchestrator/board_view.py` and `orchestrator/commands/console_rpc.py`."""
from __future__ import annotations

from datetime import date
import os
import tempfile

from orchestrator import board_view
from orchestrator import cli_common as C
from orchestrator.commands import console_rpc
from orchestrator.engine import Orchestrator
from orchestrator.state import ReleaseState, StepState


CONFIG = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "phases.yaml")


def _signed_state(release_id: str = "2026-12", ccd: str = "2026-12-09") -> ReleaseState:
    from orchestrator import m365_capabilities as M

    st = ReleaseState(
        release_id=release_id,
        ccd=ccd,
        ccd_source="default",
        target_month="December 2026",
        owner_email="pedroro@microsoft.com",
        timezone="America/Los_Angeles",
    )
    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 10))
    chk = orch.gate.checklist()
    for item in chk["items"]:
        iid = item["id"]
        if item["verify"] == "auto":
            extra = {"capability_binding": M.binding(st)} if iid == "m365_access" else {}
            st.readiness_items[iid] = {
                "status": "pass",
                "message": "ok",
                "at": "2026-12-01T00:00:00+00:00",
                **extra,
            }
    orch.gate.sign([it["id"] for it in chk["attest_items"]], note="confirmed")
    return st


def test_board_snapshot_top_cards_octagon_gate_and_phase_colors():
    # 1. Unsigned gate -> entry_gate.active=True, Phase 0 is 'next', others 'upcoming'
    st_unsigned = ReleaseState(
        release_id="2026-12",
        ccd="2026-12-09",
        owner_email="pedroro@microsoft.com",
        timezone="America/Los_Angeles",
    )
    orch_unsigned = Orchestrator(CONFIG, st_unsigned, as_of=date(2026, 12, 2))
    snap_unsigned = board_view.build_board_snapshot(orch_unsigned)
    assert snap_unsigned["entry_gate"]["active"] is True
    assert snap_unsigned["entry_gate"]["signed"] is False
    assert snap_unsigned["phases"][0]["visual_state"] == "next"
    assert all(p["visual_state"] == "upcoming" for p in snap_unsigned["phases"][1:])

    # 2. Signed gate + Phase 0 & 1 done -> P0/P1 'completed', P2 'current', P3 'next', P4+ 'upcoming'
    st = _signed_state()
    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 10))
    for pid in ("preflight", "ccd"):
        for step in orch.workflow.phase(pid).steps:
            st.set_step(pid, step.id, StepState(status="done", by="agent", completed_at="2026-12-09T18:00:00+00:00"))
    st.set_step(
        "build_verify",
        "auth_ecs_ui",
        StepState(status="blocked", by="agent", note="2 Flank shards failed in Run #1085019"),
    )
    st.versions = {
        "broker": "14.2.0",
        "msal": "5.10.0",
        "common": "4.22.0",
        "authenticator": "release/2026/12",
    }
    st.pipeline_runs = {
        "orchestrator": {
            "run_id": 1084421,
            "parked": "Remove RC Tags",
            "versions": {"Broker": "14.2.0", "Msal": "5.10.0", "Common": "4.22.0"},
        },
        "rcs": [
            {
                "rc": 1,
                "ecs": {"run_id": 1084810, "complete": True, "failed_stages": [], "tests": {"passed": 48, "total": 48}},
                "local": {"run_id": 1084814, "complete": True, "failed_stages": [], "tests": {"passed": 47, "total": 48}},
                "auth": {
                    "build": {"run_id": "1084990", "version": "6.2612.0412", "complete": True, "result": "succeeded"},
                    "test": {
                        "run_id": "1085019",
                        "apk_build_id": "1084990",
                        "complete": True,
                        "suites": {
                            "Monthly UI Tests": {"present": True, "passed": 424, "total": 433, "failed": 9, "pct": 97.9},
                            "UIAutomator E2E Tests": {"present": True, "passed": 6, "total": 27, "failed": 21, "pct": 22.2},
                        },
                    },
                },
            }
        ],
    }

    snap = board_view.build_board_snapshot(orch)
    assert snap["entry_gate"]["signed"] is True
    assert snap["entry_gate"]["active"] is False
    states = {p["id"]: p["visual_state"] for p in snap["phases"]}
    assert states["preflight"] == "completed"
    assert states["ccd"] == "completed"
    assert states["build_verify"] == "blocked"
    assert states["bug_bash"] == "next"
    assert states["finalize"] == "upcoming"

    assert isinstance(snap["top_cards"], list)
    tc = {c["id"]: c for c in snap["top_cards"]}
    assert tc["orchestrator_pipeline"]["primary"] == "#1084421"
    assert tc["orchestrator_pipeline"]["chip"]["text"] == "Parked (Remove RC Tags)"
    assert tc["mrwp"]["chip"] == {"text": "RC1", "tone": "active"}
    mrwp_labels = [ln["label"] for ln in tc["mrwp"]["lanes"]]
    assert any("ECS #1084810" in lbl for lbl in mrwp_labels)
    assert any("Local #1084814" in lbl for lbl in mrwp_labels)
    assert tc["auth_build_ecs"]["primary"] == "#1084990"
    assert tc["auth_ui_testing"]["primary"] == "#1085019"
    assert tc["auth_ui_testing"]["chip"]["tone"] == "danger"
    assert tc["bug_bash_suites"]["chip"]["text"] == "Pending"
    bb_labels = [ln["label"] for ln in tc["bug_bash_suites"]["lanes"]]
    assert "Broker Test Plan: Pending" in bb_labels
    assert "Auth Test Plan: Pending" in bb_labels
    vers = {i["name"]: i["version"] for i in tc["sdk_versions"]["items"]}
    assert vers == {
        "Broker": "14.2.0",
        "MSAL": "5.10.0",
        "Common": "4.22.0",
        "Auth App": "6.2612.0412",
    }

    # Verify boolean `parked=True` renders "Parked" (never "Parked (True)") and Bug Bash suites populate
    st.pipeline_runs["orchestrator"]["parked"] = True
    st.set_step("bug_bash", "clone_plans_broker", StepState(status="done", data={"plan_id": 3848674}))
    st.set_step(
        "bug_bash",
        "clone_plans_auth",
        StepState(
            status="done",
            data={
                "plan_id": 714514,
                "suite_id": 3848787,
                "manual_suite_id": 3848795,
                "automated_suite_id": 3848797,
            },
        ),
    )
    st.set_step("bug_bash", "ui_test_status", StepState(status="done"))
    st.set_step(
        "bug_bash",
        "activate_chat",
        StepState(status="done", data={"chat_id": "19:meeting_TESTCHAT@thread.v2"}),
    )
    snap_bb = board_view.build_board_snapshot(Orchestrator(CONFIG, st, as_of=date(2026, 12, 10)))
    tc_bb = {c["id"]: c for c in snap_bb["top_cards"]}
    assert tc_bb["orchestrator_pipeline"]["chip"]["text"] == "Parked"
    assert tc_bb["bug_bash_suites"]["title"] == "Bug Bash"
    assert tc_bb["bug_bash_suites"]["chip"]["text"] == "Results Filled"
    bb_lanes = tc_bb["bug_bash_suites"]["lanes"]
    assert bb_lanes[0]["label"] == "Broker Test Plan ↗"
    assert "planId=3848674" in bb_lanes[0]["url"]
    assert bb_lanes[1]["label"] == "Auth Test Plan ↗"
    assert "suiteId=3848787" in bb_lanes[1]["url"]
    assert bb_lanes[2]["label"] == "💬 Teams Chat ↗"
    assert "https://teams.microsoft.com/l/chat/19%3Ameeting_TESTCHAT%40thread.v2/0" in bb_lanes[2]["url"]
    assert "sub_links" not in tc_bb["bug_bash_suites"]

    p2 = next(p for p in snap["phases"] if p["id"] == "build_verify")
    ui_step = next(s for s in p2["steps"] if s["id"] == "auth_ecs_ui")
    assert ui_step["status"] == "blocked"
    skill_names = [sk["skill"] for sk in ui_step["recommended_skills"]]
    assert "release-helper" in skill_names
    assert "codebase-researcher" in skill_names


def test_console_rpc_actions_and_skill_report_persistence():
    with tempfile.TemporaryDirectory() as tmp:
        st = _signed_state("2026-12", "2026-12-09")
        os.makedirs(os.path.join(tmp, "2026-12"), exist_ok=True)
        C.save_state(st, tmp, "2026-12")

        listed = console_rpc.handle_rpc("list_releases", {}, runs_root=tmp, config_path=CONFIG)
        assert listed["ok"] is True
        assert any(r["release_id"] == "2026-12" for r in listed["releases"])

        skipped = console_rpc.handle_rpc(
            "skip_step",
            {"release": "2026-12", "phase": "preflight", "step": "notice", "reason": "Handled manually", "auto_drain": False},
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert skipped["ok"] is True
        p0 = next(p for p in skipped["snapshot"]["phases"] if p["id"] == "preflight")
        notice_step = next(s for s in p0["steps"] if s["id"] == "notice")
        assert notice_step["status"] == "skipped"

        recorded = console_rpc.handle_rpc(
            "record_skill_report",
            {
                "release": "2026-12",
                "phase": "monitor",
                "step": "prod_25_play_store",
                "skill": "release-monitoring-report",
                "summary": "Safe to widen: Crash 0.08%, ANR 0.03%",
                "url": "https://example.com/dec-2026-health.html",
            },
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert recorded["ok"] is True
        p6 = next(p for p in recorded["snapshot"]["phases"] if p["id"] == "monitor")
        ring_step = next(s for s in p6["steps"] if s["id"] == "prod_25_play_store")
        assert ring_step["data"]["skill_reports"][0]["skill"] == "release-monitoring-report"
        assert any(lnk["url"] == "https://example.com/dec-2026-health.html" for lnk in ring_step["links"])

        # Re-recording the exact same report URL deduplicates instead of piling up duplicate chips
        recorded_dup = console_rpc.handle_rpc(
            "record_skill_report",
            {
                "release": "2026-12",
                "phase": "monitor",
                "step": "prod_25_play_store",
                "skill": "copilot",
                "summary": "Re-referenced same HTML report",
                "url": "https://example.com/dec-2026-health.html",
            },
            runs_root=tmp,
            config_path=CONFIG,
        )
        p6_dup = next(p for p in recorded_dup["snapshot"]["phases"] if p["id"] == "monitor")
        ring_step_dup = next(s for s in p6_dup["steps"] if s["id"] == "prod_25_play_store")
        urls = [r["url"] for r in ring_step_dup["data"]["skill_reports"] if r.get("url")]
        assert urls == ["https://example.com/dec-2026-health.html"]


def test_console_rpc_init_uses_ccd_as_id_and_lists_two_candidates(monkeypatch):
    from orchestrator import schedule
    from tools import checks

    monkeypatch.setattr(schedule, "today", lambda _tz=None: date(2026, 12, 4))
    monkeypatch.setattr(checks, "read_pipeline_variable", lambda *a, **k: (True, "", "no override"))
    monkeypatch.setattr(checks, "current_az_user", lambda: "auto-owner@microsoft.com")

    with tempfile.TemporaryDirectory() as tmp:
        listed = console_rpc.handle_rpc("list_releases", {}, runs_root=tmp, config_path=CONFIG)
        assert listed["ok"] is True
        cands = listed["candidates"]
        assert len(cands) == 2
        assert cands[0]["ccd"] == "2026-12-09" and cands[0]["recommended"] is True
        assert cands[1]["ccd"] == "2027-01-13"

        # Custom date in current month using CCD as the release ID, with owner & timezone auto-populated
        inited = console_rpc.handle_rpc(
            "init_release",
            {"ccd": "2026-12-07", "auto_verify": False},
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert inited["ok"] is True, inited
        snap = inited["snapshot"]
        assert snap["release_id"] == "2026-12-07"
        assert snap["ccd"] == "2026-12-07"
        assert snap["owner_email"] == "auto-owner@microsoft.com"

        # Custom date in a future month also works cleanly with CCD as the release ID
        inited_fut = console_rpc.handle_rpc(
            "init_release",
            {"release": "2027-03-18", "ccd": "2027-03-18", "auto_verify": False},
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert inited_fut["ok"] is True, inited_fut
        assert inited_fut["snapshot"]["release_id"] == "2027-03-18"
        assert inited_fut["snapshot"]["ccd"] == "2027-03-18"


def test_console_rpc_set_ccd_preview_and_confirm_reconciles_ccd_confirmed(monkeypatch):
    from types import SimpleNamespace
    from orchestrator import schedule

    monkeypatch.setattr(schedule, "today", lambda _tz=None: date(2026, 12, 4))
    writes = []
    monkeypatch.setattr(
        C,
        "write_ccd_var",
        lambda src, val: (writes.append((src.get("pipeline_id"), val)) or SimpleNamespace(ok=True, detail="pipeline updated")),
    )

    with tempfile.TemporaryDirectory() as tmp:
        st = ReleaseState(
            release_id="2026-12-07",
            ccd="2026-12-07",
            ccd_source="manual",
            ccd_conflict="2026-12-04",
            owner_email="pedroro@microsoft.com",
            timezone="America/Los_Angeles",
        )
        st.readiness_items["ccd_confirmed"] = {"status": "fail", "message": "conflict"}
        C.save_state(st, tmp, "2026-12-07")

        # 1. Preview only -> does not write pipeline variable
        prev = console_rpc.handle_rpc(
            "set_ccd",
            {"release": "2026-12-07", "date": "2026-12-10", "reason": "Shift CCD", "confirm": False},
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert prev["ok"] is True and prev["preview"] is True
        assert "[preview]" in prev["result"]["message"]
        assert writes == []
        assert prev["snapshot"]["ccd"] == "2026-12-07"

        # 2. Confirm -> writes pipeline 3155, updates state.ccd, clears ccd_conflict, passes ccd_confirmed
        done = console_rpc.handle_rpc(
            "set_ccd",
            {"release": "2026-12-07", "date": "2026-12-10", "reason": "Shift CCD", "confirm": True},
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert done["ok"] is True and done["preview"] is False
        assert writes == [(3155, "2026-12-10")]
        snap = done["snapshot"]
        assert snap["ccd"] == "2026-12-10"
        assert snap["ccd_conflict"] is None
        ccd_item = next(i for i in snap["entry_gate"]["items"] if i["id"] == "ccd_confirmed")
        assert ccd_item["status"] == "done" and ccd_item["raw_status"] == "pass"


def test_board_snapshot_hydrates_readiness_evidence_and_task_guides():
    st = ReleaseState(
        release_id="2026-12",
        ccd="2026-12-09",
        owner_email="pedroro@microsoft.com",
        timezone="America/Los_Angeles",
    )
    st.readiness_items["build_access"] = {
        "status": "pass",
        "message": "2/2 build definitions accessible",
        "at": "2026-12-01T12:00:00Z",
    }
    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 2))
    snap = board_view.build_board_snapshot(orch)

    gate = snap["entry_gate"]
    assert gate["auto_total"] == 8 and gate["attest_total"] == 4
    assert gate["auto_done"] == 1 and gate["attest_done"] == 0

    ba = next(i for i in gate["items"] if i["id"] == "build_access")
    assert ba["verified_at"] == "2026-12-01T12:00:00Z"
    assert ba["required_tools"] == ["az"]
    assert ba["knowledge"] and ba["knowledge"].get("how")

    pca = next(i for i in gate["items"] if i["id"] == "play_console_access")
    assert pca["verify"] == "attest"
    assert pca["message"] == ""
    assert pca["knowledge"] and pca["knowledge"].get("how")
    from urllib.parse import urlparse
    assert any(urlparse(ln["url"]).hostname in ("play.google.com", "eng.ms") for ln in pca["links"])

    # Workflow steps also receive hydrated knowledge from orchestrator.knowledge.get_knowledge
    p0 = next(p for p in snap["phases"] if p["id"] == "preflight")
    vitals = next(s for s in p0["steps"] if s["id"] == "vitals")
    assert vitals["knowledge"] and vitals["knowledge"].get("how")


def test_console_rpc_verify_readiness_single_item_only_reruns_target(monkeypatch):
    import phases.readiness_verifiers as rv

    called: list[str] = []

    def _rec(name: str):
        def _fn(item, *_a, **_kw):
            called.append(name)
            return rv.VerifyResult("pass", f"verified {name}", [])
        return _fn

    monkeypatch.setitem(rv.REGISTRY, "mcp_servers", _rec("mcp_servers"))
    monkeypatch.setitem(rv.REGISTRY, "build_defs", _rec("build_defs"))

    with tempfile.TemporaryDirectory() as tmp:
        st = ReleaseState(
            release_id="2026-12",
            ccd="2026-12-09",
            owner_email="pedroro@microsoft.com",
            timezone="America/Los_Angeles",
        )
        C.save_state(st, tmp, "2026-12")
        res = console_rpc.handle_rpc(
            "verify_readiness",
            {"release": "2026-12", "item": "mcp_servers", "pending_only": False},
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert res["ok"] is True, res
        assert called == ["mcp_servers"]
        snap = res["snapshot"]
        mcp_item = next(i for i in snap["entry_gate"]["items"] if i["id"] == "mcp_servers")
        ba_item = next(i for i in snap["entry_gate"]["items"] if i["id"] == "build_access")
        assert mcp_item["status"] == "done" and mcp_item["raw_status"] == "pass"
        assert ba_item["raw_status"] == "pending"


def test_board_snapshot_classifies_step_types_and_scheduled_transitions():
    st = _signed_state(release_id="2026-12-07", ccd="2026-12-07")
    # Today is 2026-12-04: P0 (opens 2026-11-30) is due; P1 (opens 2026-12-07) is scheduled.
    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 4))
    snap = board_view.build_board_snapshot(orch)

    p0 = next(p for p in snap["phases"] if p["id"] == "preflight")
    by_p0 = {s["id"]: s for s in p0["steps"]}
    assert by_p0["notice"]["step_type"] == "auto_notification"
    assert by_p0["notice"]["auto_drainable"] is True
    assert by_p0["notice"]["status"] == "ready"
    assert by_p0["notice"]["parameter_fields"] == []

    assert by_p0["breaking"]["step_type"] == "automated"
    assert by_p0["breaking"]["auto_drainable"] is True
    assert by_p0["breaking"]["status"] == "ready"

    assert by_p0["lockdown"]["step_type"] == "automated"
    assert by_p0["lockdown"]["auto_drainable"] is True
    assert by_p0["lockdown"]["status"] == "ready"

    assert by_p0["vitals"]["step_type"] == "human_action"

    p3 = next(p for p in snap["phases"] if p["id"] == "bug_bash")
    by_p3 = {s["id"]: s for s in p3["steps"]}
    assert by_p3["activate_chat"]["step_type"] == "human_action"
    assert by_p3["activate_chat"]["step_kind"] == "human_action"
    assert by_p3["activate_chat"]["auto_drainable"] is False
    assert by_p0["vitals"]["auto_drainable"] is False
    assert by_p0["vitals"]["status"] == "gate"

    p1 = next(p for p in snap["phases"] if p["id"] == "ccd")
    by_p1 = {s["id"]: s for s in p1["steps"]}
    assert by_p1["final_reminder"]["status"] == "scheduled"
    assert by_p1["final_reminder"]["available_at"] == "2026-12-07"
    assert by_p1["final_reminder"]["auto_drainable"] is True
    assert by_p1["final_reminder"]["parameter_fields"] == []
    assert by_p1["localization"]["step_type"] == "automated"
    assert by_p1["localization"]["auto_drainable"] is True
    assert by_p1["localization"]["requires_approval"] is False

    # Once preflight is done on CCD itself, ccd.localization is ready to auto-drain (not a gate awaiting approval).
    st_ccd = _signed_state(release_id="2026-12-07", ccd="2026-12-07")
    for s in orch.workflow.phase("preflight").steps:
        st_ccd.set_step("preflight", s.id, StepState(status="done"))
    orch_ccd = Orchestrator(CONFIG, st_ccd, as_of=date(2026, 12, 7))
    snap_ccd = board_view.build_board_snapshot(orch_ccd)
    p1_ccd = next(p for p in snap_ccd["phases"] if p["id"] == "ccd")
    loc_ccd = next(s for s in p1_ccd["steps"] if s["id"] == "localization")
    assert loc_ccd["status"] == "ready"
    assert loc_ccd["auto_drainable"] is True

    p2 = next(p for p in snap["phases"] if p["id"] == "build_verify")
    by_p2 = {s["id"]: s for s in p2["steps"]}
    assert by_p2["rc_report_gate"]["step_type"] == "approval_gate"
    assert by_p2["rc_report_gate"]["auto_drainable"] is False
    assert by_p2["rc_report_gate"]["status"] == "scheduled"

    p8 = next(p for p in snap["phases"] if p["id"] == "cleanup")
    assert p8["num"] == 8
    assert any(s["id"] == "remove_local_autostart" for s in p8["steps"])


def test_console_rpc_drain_auto_finalizes_awaiting_host_work(monkeypatch):
    calls: list[list[str]] = []

    def fake_invoke(argv):
        calls.append(list(argv))
        if "--finalize-run" not in argv:
            return 0, {"status": "awaiting_host_work", "run_id": "drain-test-123", "finalized": False}
        return 0, {"status": "parked", "run_id": "drain-test-123", "finalized": True}

    monkeypatch.setattr(console_rpc, "_invoke_cli_json", fake_invoke)
    monkeypatch.setattr(console_rpc, "_load_snapshot", lambda *_a, **_kw: {"release_id": "2026-12-07"})

    res = console_rpc.handle_rpc(
        "drain",
        {"release": "2026-12-07", "trigger": "scheduled", "deliver": True},
        runs_root=".",
        config_path=CONFIG,
    )
    assert res["ok"] is True
    assert res["result"]["finalized"] is True
    assert len(calls) == 2
    assert "--finalize-run" in calls[1] and "drain-test-123" in calls[1]
    assert "--deliver" in calls[1]


def test_pending_diagnosis_skips_open_localization_pr():
    from orchestrator import diagnosis as DIAG

    st = _signed_state(release_id="2026-12-07", ccd="2026-12-07")
    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 7))
    for s in orch.workflow.phase("preflight").steps:
        st.set_step("preflight", s.id, StepState(status="done"))
    for sid in ("final_reminder", "pr_reminder", "localization"):
        st.set_step("ccd", sid, StepState(status="done"))
    st.set_step(
        "ccd",
        "localization_pr",
        StepState(
            status="blocked",
            note="Localization PR #18224745 is open and not yet merged (ADO status: active).",
            data={"pr_id": "18224745", "pr_status": "active", "build_id": "195067625"},
        ),
    )
    targets = DIAG.pending_diagnosis_targets(orch, ".", CONFIG)
    assert targets == []


def test_attest_readiness_and_complete_manually_auto_drain_next_phase(monkeypatch):
    calls: list[list[str]] = []
    signed_flag = {"signed": False}

    def fake_invoke(argv):
        calls.append(list(argv))
        return 0, {"ok": True}

    monkeypatch.setattr(console_rpc, "_invoke_cli_json", fake_invoke)
    monkeypatch.setattr(console_rpc, "_gate_is_signed", lambda *_a, **_kw: signed_flag["signed"])
    monkeypatch.setattr(console_rpc, "_load_snapshot", lambda *_a, **_kw: {"release_id": "2026-12-07"})

    # 1. Attesting an intermediate readiness item (gate not yet signed) should NOT trigger drain
    res1 = console_rpc.handle_rpc(
        "attest_readiness",
        {"release": "2026-12-07", "item": "saw_ame"},
        runs_root=".",
        config_path=CONFIG,
    )
    assert res1["ok"] is True
    assert len(calls) == 1 and "sign" in calls[0]

    # 2. Attesting the final readiness item (gate now signed) MUST automatically drain into Phase 0
    signed_flag["signed"] = True
    res2 = console_rpc.handle_rpc(
        "attest_readiness",
        {"release": "2026-12-07", "item": "yubikey"},
        runs_root=".",
        config_path=CONFIG,
    )
    assert res2["ok"] is True
    assert len(calls) == 3
    assert "sign" in calls[1]
    assert "drain" in calls[2] and "--deliver" in calls[2]

    # 3. Completing a human step (e.g. preflight.vitals) MUST automatically drain into Phase 1
    with tempfile.TemporaryDirectory() as tmp:
        st = _signed_state("2026-12-07", "2026-12-07")
        os.makedirs(os.path.join(tmp, "2026-12-07"), exist_ok=True)
        C.save_state(st, tmp, "2026-12-07")
        calls.clear()
        res3 = console_rpc.handle_rpc(
            "complete_manually",
            {"release": "2026-12-07", "phase": "preflight", "step": "vitals", "note": "Vitals checked"},
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert res3["ok"] is True
        assert len(calls) == 2
        assert "done" in calls[0]
        assert "drain" in calls[1] and "--deliver" in calls[1]


def test_partner_progress_last_sent_projects_from_unified_delivery_ledger():
    st = _signed_state(release_id="2026-12-07", ccd="2026-12-07")
    st.notification_deliveries["step:ccd.final_reminder:once:abc123:email"] = {
        "status": "sent",
        "prepared_at": "2026-12-07T16:30:00+00:00",
        "descriptor": {
            "id": "step:ccd.final_reminder:once:abc123:email",
            "channel": "email",
            "tool": "workiq_send_email",
            "scope": {"phase": "ccd", "step": "final_reminder"},
            "payload": {
                "subject": "[TEST] Android Auth SDKs Dec 2026 — Code Complete Today",
                "to": ["pedroro@microsoft.com"],
            },
        },
        "attempts": [
            {"acknowledged_at": "2026-12-07T16:30:12+00:00", "status": "sent"}
        ],
    }
    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 7))
    snap = board_view.build_board_snapshot(orch)
    ps = snap["drain_journal"]["partner_status"]
    assert ps["last_sent_at"] == "2026-12-07T16:30:12+00:00"
    assert "Code Complete Today" in ps["last_subject"]
    assert ps["last_source"] == "CCD final code-complete reminder (email)"
    deliveries = snap["drain_journal"]["recent_deliveries"]
    assert deliveries[0]["audience"] == "partner_email"


def test_save_partner_note_and_preview_partner_update():
    with tempfile.TemporaryDirectory() as tmp:
        st = _signed_state("2026-12-07", "2026-12-07")
        os.makedirs(os.path.join(tmp, "2026-12-07"), exist_ok=True)
        C.save_state(st, tmp, "2026-12-07")

        saved = console_rpc.handle_rpc(
            "save_partner_note",
            {"release": "2026-12-07", "note": "Bug Bash starts at 2 PM PT today."},
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert saved["ok"] is True
        assert saved["snapshot"]["drain_journal"]["partner_status"]["pending_owner_note"] == "Bug Bash starts at 2 PM PT today."

        prev = console_rpc.handle_rpc(
            "send_partner_update",
            {"release": "2026-12-07", "note": "Bug Bash starts at 2 PM PT today.", "preview": True},
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert prev["ok"] is True
        assert "Note from Release Owner" in prev["preview"]["html"]
        assert "Bug Bash starts at 2 PM PT today." in prev["preview"]["html"]
        assert "Bug Bash starts at 2 PM PT today." in prev["preview"]["plain"]


def test_console_rpc_rerun_step_and_preview_notification_do_not_pass_invalid_json_flag(monkeypatch):
    from orchestrator import environment as env_mod

    monkeypatch.setattr(
        env_mod,
        "load_step_defaults",
        lambda *_a, **_kw: {"preflight.breaking": {"changelog": "vNext\n----\n- [MINOR] ok (#1)\nVersion 1.0.0\n"}},
    )
    with tempfile.TemporaryDirectory() as tmp:
        st = _signed_state(release_id="2026-12", ccd="2026-12-09")
        st.set_step("preflight", "breaking", StepState(status="done", by="agent", note="ok"))
        C.save_state(st, tmp, "2026-12")

        res = console_rpc.handle_rpc(
            "rerun_step",
            {
                "release": "2026-12",
                "phase": "preflight",
                "step": "breaking",
                "reason": "Retry check",
                "auto_drain": False,
            },
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert res["ok"] is True, res

        prev = console_rpc.handle_rpc(
            "preview_write",
            {"release": "2026-12", "phase": "preflight", "step": "notice"},
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert prev["ok"] is True, prev


def test_board_snapshot_includes_drain_journal_and_email_forecasts(monkeypatch):
    import json

    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "test")
    with tempfile.TemporaryDirectory() as tmp:
        st = _signed_state(release_id="2026-12", ccd="2026-12-09")
        C.save_state(st, tmp, "2026-12")
        jpath = os.path.join(tmp, "2026-12", "drain-runs.jsonl")
        with open(jpath, "w", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "run_id": "drain-test-1",
                "trigger": "scheduled",
                "started_at": "2026-12-04T20:00:00+00:00",
                "duration_ms": 120,
                "status": "parked",
                "entered": {"phase_name": "Pre-flight", "phase_done": 6, "phase_total": 8},
                "exited": {"phase_name": "Pre-flight", "phase_done": 6, "phase_total": 8},
                "waiting": {"blocked_count": 0, "human_input_count": 1},
                "notification": {"sent": False, "due": True, "reason": "immediate_new_hold", "subject": "Hold alert"},
                "partner_status": {"sent": False, "due": False, "reason": "outside_active_sdk_window"},
            }) + "\n")

        res = console_rpc.handle_rpc("snapshot", {"release": "2026-12"}, runs_root=tmp, config_path=CONFIG)
        assert res["ok"] is True
        dj = res["snapshot"]["drain_journal"]
        assert dj["profile"] == "test"
        assert dj["owner_cta"]["to"] == ["pedroro@microsoft.com"]
        assert dj["partner_status"]["redirected"] is True
        assert dj["partner_status"]["actual_to"] == ["pedroro@microsoft.com"]
        assert "authsdkrelease@microsoft.com" in dj["partner_status"]["intended_to"]
        assert len(dj["runs"]) == 1 and dj["runs"][0]["run_id"] == "drain-test-1"
        assert dj["runs"][0]["notification"]["subject"] == "Hold alert"
        assert any(s["key"] == "ccd.final_reminder" for s in dj["upcoming_step_notifications"])


def test_console_rpc_interactive_drain_trigger_and_unbounded_activity_log(monkeypatch):
    import json

    calls: list[list[str]] = []

    def fake_invoke(argv):
        calls.append(list(argv))
        return 0, {"status": "parked", "run_id": "drain-ui-1", "finalized": True}

    monkeypatch.setattr(console_rpc, "_invoke_cli_json", fake_invoke)
    monkeypatch.setattr(console_rpc, "_load_snapshot", lambda *_a, **_kw: {"release_id": "2026-12-07"})

    # `auto_finalize: False` (used by ReleaseBridge when ACP is active) must pass `--trigger interactive`.
    res = console_rpc.handle_rpc(
        "drain",
        {"release": "2026-12-07", "deliver": True, "auto_finalize": False},
        runs_root=".",
        config_path=CONFIG,
    )
    assert res["ok"] is True
    assert len(calls) == 1
    assert "--trigger" in calls[0]
    assert calls[0][calls[0].index("--trigger") + 1] == "interactive"
    assert "--scheduled" not in calls[0]

    # `finalize_drain` must also preserve `--trigger interactive` when not scheduled.
    fin = console_rpc.handle_rpc(
        "finalize_drain",
        {"release": "2026-12-07", "run_id": "drain-ui-1", "deliver": True},
        runs_root=".",
        config_path=CONFIG,
    )
    assert fin["ok"] is True
    assert len(calls) == 2
    assert "--trigger" in calls[1]
    assert calls[1][calls[1].index("--trigger") + 1] == "interactive"
    assert "--scheduled" not in calls[1]

    # Snapshot must return all (>25) drain runs without silent truncation.
    with tempfile.TemporaryDirectory() as tmp:
        st = _signed_state(release_id="2026-12", ccd="2026-12-09")
        C.save_state(st, tmp, "2026-12")
        jpath = os.path.join(tmp, "2026-12", "drain-runs.jsonl")
        with open(jpath, "w", encoding="utf-8") as fh:
            for idx in range(35):
                fh.write(json.dumps({
                    "run_id": f"drain-test-{idx}",
                    "trigger": "interactive" if idx % 2 else "scheduled",
                    "started_at": f"2026-12-04T20:{idx:02d}:00+00:00",
                    "duration_ms": 100,
                    "status": "parked",
                }) + "\n")
        orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 9))
        snap = board_view.build_board_snapshot(orch, runs_root=tmp)
        assert len(snap["drain_journal"]["runs"]) == 35
        assert snap["drain_journal"]["runs"][0]["run_id"] == "drain-test-34"
        assert snap["drain_journal"]["runs"][-1]["run_id"] == "drain-test-0"


def test_console_rpc_init_release_reconcile_ccd_invokes_set_ccd_before_verify(monkeypatch):
    calls: list[list[str]] = []

    def _fake_invoke(argv):
        calls.append(list(argv))
        if "init" in argv:
            return 0, {
                "initialized": True,
                "release_id": "2026-12-08",
                "ccd": "2026-12-08",
                "ccd_source": "manual",
                "ccd_conflict": "2026-12-07",
            }
        return 0, {"ok": True}

    monkeypatch.setattr(console_rpc, "_invoke_cli_json", _fake_invoke)
    monkeypatch.setattr(console_rpc, "_load_snapshot", lambda *_a, **_kw: {"release_id": "2026-12-08", "ccd_conflict": None})

    with tempfile.TemporaryDirectory() as tmp:
        res = console_rpc.handle_rpc(
            "init_release",
            {
                "release": "2026-12-08",
                "ccd": "2026-12-08",
                "reconcile_ccd": True,
                "auto_verify": True,
            },
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert res["ok"] is True
        assert res["reconcile_ccd"]["ok"] is True
        # Order must be: init -> set-ccd --confirm -> verify --pending-only
        verbs = [next(tok for tok in c if tok in ("init", "set-ccd", "verify")) for c in calls]
        assert verbs == ["init", "set-ccd", "verify"]
        set_ccd_argv = calls[1]
        assert "--date" in set_ccd_argv and "2026-12-08" in set_ccd_argv
        assert "--confirm" in set_ccd_argv


def test_play_console_api_vpn_hint_and_knowledge():
    import pytest
    from orchestrator import knowledge as know_mod
    from tools import play_console as PC

    # Knowledge entry documents MSFT VPN requirement
    k = know_mod.get_knowledge("readiness", "play_console_api")
    assert "MSFT VPN" in (k.get("what") or "")
    assert "MSFT VPN" in (k.get("how") or "")
    assert any("HTTP 401" in (f.get("q") or "") and "MSFT VPN" in (f.get("a") or "") for f in (k.get("faqs") or []))

    # Key Vault 401 raises an actionable MSFT VPN hint
    with pytest.raises(RuntimeError, match="MSFT VPN"):
        PC._sign_rs256_key_vault(
            b"header.payload",
            "https://mobilebuildvault.vault.azure.net/keys/GooglePlay-ReleaseMonitor-ReadOnly-SA",
            http_fn=lambda *_a, **_kw: (401, None, "HTTP 401"),
            kv_token_fn=lambda: "fake-token",
        )


def test_discover_participants_and_human_preview_summary():
    from datetime import datetime, timezone
    from orchestrator.commands import distribute as dist_cmd
    from tools import distribution as D

    now_iso = datetime.now(timezone.utc).isoformat()
    group_mail = D.load_config()["roster_group"]
    gid = "11111111-1111-1111-1111-111111111111"

    fake_bundle = {
        "observations": [
            {
                "version": 1,
                "tool": "workiq.fetch",
                "arguments": {"entityUrls": [D.roster_lookup_path(group_mail)]},
                "account": "pedroro@microsoft.com",
                "observed_at": now_iso,
                "result": {"value": [{"id": gid, "displayName": "Android Identity", "mail": group_mail}]},
            },
            {
                "version": 1,
                "tool": "workiq.fetch",
                "arguments": {"entityUrls": [f"/groups/{gid}/members?$select=id,displayName,userPrincipalName,mail&$top=100"]},
                "account": "pedroro@microsoft.com",
                "observed_at": now_iso,
                "result": {
                    "value": [
                        {"@odata.type": "#microsoft.graph.user", "id": "22222222-2222-2222-2222-222222222221", "displayName": "Pedro Romero", "userPrincipalName": "pedroro@microsoft.com", "mail": "pedroro@microsoft.com"},
                        {"@odata.type": "#microsoft.graph.user", "id": "22222222-2222-2222-2222-222222222222", "displayName": "Melissa Ahn", "userPrincipalName": "melissaahn@microsoft.com", "mail": "melissaahn@microsoft.com"},
                        {"@odata.type": "#microsoft.graph.user", "id": "22222222-2222-2222-2222-222222222223", "displayName": "Moumita Ghosh", "userPrincipalName": "moghosh@microsoft.com", "mail": "moghosh@microsoft.com"},
                        {"@odata.type": "#microsoft.graph.user", "id": "22222222-2222-2222-2222-222222222224", "displayName": "Alice Dev", "userPrincipalName": "alice@microsoft.com", "mail": "alice@microsoft.com"},
                        {"@odata.type": "#microsoft.graph.user", "id": "22222222-2222-2222-2222-222222222225", "displayName": "Bob Vacation", "userPrincipalName": "bob@microsoft.com", "mail": "bob@microsoft.com"},
                    ]
                },
            },
        ]
    }

    with tempfile.TemporaryDirectory() as tmp:
        st = _signed_state("2026-12-07", "2026-12-07")
        os.makedirs(os.path.join(tmp, "2026-12-07"), exist_ok=True)
        C.save_state(st, tmp, "2026-12-07")

        disc = dist_cmd.discover_participants_for_console(
            tmp,
            "2026-12-07",
            CONFIG,
            roster_fetcher=lambda *_a, **_kw: fake_bundle,
            oce_fetcher=lambda *_a, **_kw: {"primary_upn": "melissaahn@microsoft.com", "primary_alias": "melissaahn"},
            schedule_caller=lambda *_a, **_kw: {
                "structuredContent": {
                    "data": {
                        "value": [
                            {
                                "scheduleId": "alice@microsoft.com",
                                "availabilityView": "22222222",
                                "scheduleItems": [
                                    {
                                        "start": {"dateTime": "2020-01-01T00:00:00.0000000", "timeZone": "UTC"},
                                        "end": {"dateTime": "2035-01-01T00:00:00.0000000", "timeZone": "UTC"},
                                        "status": "busy",
                                    }
                                ],
                            },
                            {"scheduleId": "bob@microsoft.com", "availabilityView": "33333333"},
                        ]
                    }
                }
            },
        )
        assert disc["ok"] is True
        assert [c["upn"] for c in disc["candidates"]] == ["alice@microsoft.com", "bob@microsoft.com"]
        by_upn = {c["upn"]: c for c in disc["candidates"]}
        assert by_upn["alice@microsoft.com"]["selected"] is True
        assert by_upn["alice@microsoft.com"]["all_day_busy"] is True
        assert by_upn["bob@microsoft.com"]["calendar_oof"] is True
        assert by_upn["bob@microsoft.com"]["selected"] is False
        excluded_upns = {e["upn"] for e in disc["excluded_auto"]}
        assert {"pedroro@microsoft.com", "melissaahn@microsoft.com", "moghosh@microsoft.com"} <= excluded_upns

    # Human summary cleanly separates balanced manual cases from triage cases
    summary = dist_cmd.build_human_preview_summary({
        "plan": {
            "operations": [{"content": {"updates": [{"tester_id": "id1", "point_ids": [101, 102]}]}}],
            "preconditions": {
                "auth_suite": 3848787,
                "inputs": {
                    "roster": ["alice@microsoft.com", "bob@microsoft.com", "pedroro@microsoft.com"],
                    "always_excluded": [],
                    "owner": "pedroro@microsoft.com",
                    "oce": "melissaahn@microsoft.com",
                    "oof": {"upns": ["bob@microsoft.com"]},
                    "roster_source": {
                        "members": [
                            {"name": "Alice Dev", "upn": "alice@microsoft.com"},
                            {"name": "Bob Vacation", "upn": "bob@microsoft.com"},
                        ]
                    },
                },
                "current": {"B:1": {"assignee": "bob@microsoft.com"}, "A:2": {"assignee": "alice@microsoft.com"}, "B:99": {"assignee": "alice@microsoft.com"}},
                "targets": {"B:1": "alice@microsoft.com", "A:2": "alice@microsoft.com", "B:99": "alice@microsoft.com"},
                "points": [
                    {"prefix": "B", "suite_id": 10, "points": [{"id": 101, "case_id": "1"}]},
                    {"prefix": "A", "suite_id": 20, "points": [{"id": 102, "case_id": "2"}]},
                    {"prefix": "B", "suite_id": 30, "workload": "triage", "points": [{"id": 103, "case_id": "99"}]},
                ],
            },
        }
    })
    assert summary is not None
    assert summary["broker_manual_total"] == 1
    assert summary["auth_manual_total"] == 1
    assert summary["triage_total"] == 1
    assert summary["point_updates_count"] == 2
    assert summary["participants"] == [{"name": "Alice Dev", "upn": "alice@microsoft.com", "broker": 1, "auth": 1, "total": 2, "changed": 1}]
    assert summary["oof_confirmed"] == [{"name": "Bob Vacation", "upn": "bob@microsoft.com"}]


def test_four_archetype_step_classification_and_contract_write_rpc(monkeypatch):
    st = _signed_state("2026-12-07", "2026-12-07")
    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 10))
    snap = board_view.build_board_snapshot(orch)

    checked_write_keys = {
        s["key"]
        for p in snap["phases"]
        for s in p["steps"]
        if s["step_type"] == "checked_write"
    }
    # Strictly the 6 KIND="checked_write" outbound writes; all notifications (including send_invite) and auto_writes are automated.
    assert checked_write_keys == {
        "bug_bash.distribute_tests",
        "rollout_start.beta_play_store",
        "monitor.prod_5_play_store",
        "monitor.prod_25_play_store",
        "monitor.prod_50_play_store",
        "monitor.prod_100_play_store",
        "partner.china",
    }
    by_key_check = {s["key"]: s for p in snap["phases"] for s in p["steps"]}
    assert by_key_check["bug_bash.send_invite"]["step_type"] == "auto_notification"
    assert by_key_check["bug_bash.send_invite"]["auto_drainable"] is True

    auto_write_keys = {
        "ccd.localization",
        "finalize.integ_prs",
        "finalize.oneauth_common_pr",
        "rollout_start.wiki_payload",
        "rollout_start.signoff_start",
        "rollout_start.upload_alpha",
        "rollout_start.upload_whats_new",
    }
    by_key = {s["key"]: s for p in snap["phases"] for s in p["steps"]}
    for k in auto_write_keys:
        assert by_key[k]["step_type"] == "automated", k
        assert by_key[k]["auto_drainable"] is True, k

    # Contract-driven preview_write & execute_write for Play Store / external write commands
    calls: list[list[str]] = []

    def _fake_invoke(argv):
        calls.append(list(argv))
        if "--execute" not in argv and "record-bugbash-chat" not in argv:
            return 0, {
                "plan": {
                    "command": "start-beta-play-store",
                    "parameters": {"manager_approved_by": "mgr@microsoft.com"},
                    "operations": [{"kind": "start_stage", "target": {"build_id": 999}, "content": {"stage_name": "100% Beta"}}],
                },
                "review_hash": "sha256:" + ("a" * 64),
            }
        return 0, {"ok": True}

    monkeypatch.setattr(console_rpc, "_invoke_cli_json", _fake_invoke)
    monkeypatch.setattr(console_rpc, "_load_snapshot", lambda *_a, **_kw: {"release_id": "2026-12-07"})

    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, "2026-12-07"), exist_ok=True)
        C.save_state(st, tmp, "2026-12-07")

        prev = console_rpc.handle_rpc(
            "preview_write",
            {
                "release": "2026-12-07",
                "phase": "rollout_start",
                "step": "beta_play_store",
                "manager_approved_by": "mgr@microsoft.com",
            },
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert prev["ok"] is True
        assert "--preview" not in calls[0]
        assert prev["preview"]["write_summary"]["operations_count"] == 1
        assert "100% Beta" in prev["preview"]["write_summary"]["operations"][0]["detail"]

        r_hash = "sha256:" + ("a" * 64)
        exe = console_rpc.handle_rpc(
            "execute_write",
            {
                "release": "2026-12-07",
                "phase": "rollout_start",
                "step": "beta_play_store",
                "review_hash": r_hash,
                "manager_approved_by": "mgr@microsoft.com",
                "auto_drain": False,
            },
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert exe["ok"] is True
        assert "--execute" in calls[1]
        assert "--review-hash" in calls[1] and r_hash in calls[1]
        assert "--approved-by" in calls[1] and "pedroro@microsoft.com" in calls[1]

        bind_res = console_rpc.handle_rpc(
            "bind_meeting_chat",
            {"release": "2026-12-07", "auto_drain": False},
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert bind_res["ok"] is True
        assert "record-bugbash-chat" in calls[2] and "--auto" in calls[2]


def test_board_snapshot_aligns_structured_remediation_with_available_actions():
    """Blocked Phase-4 steps expose structured co-located remediation specs whose inline
    `actions` are strictly filtered by `available_actions` and never mislabel domain
    failures (such as merge conflicts or failed ADO stages) as connector issues."""
    st = _signed_state(release_id="2026-12-07", ccd="2026-12-07")
    st.set_step("finalize", "verify_pub", StepState(
        status="blocked",
        note="verify_pub: Release Orchestrator stage 'Publish to Maven Central' (PublishExternal) completed with result='failed'",
        links=[{"name": "Release Orchestrator #1737120 (Publish to Maven Central)",
                "url": "https://identitydivision.visualstudio.com/Engineering/_build/results?buildId=1737120"}],
    ))
    st.set_step("finalize", "integ_prs", StepState(
        status="blocked",
        note="integ_prs: Merge conflicts require human resolution: .pipelines/app.yml",
    ))
    st.set_step("finalize", "oneauth_common_pr", StepState(
        status="blocked",
        note="oneauth_common_pr: Merge conflicts require separate human resolution: deps/README.md",
    ))
    st.set_step("finalize", "integ_prs_merged", StepState(
        status="blocked",
        note="integ_prs_merged: 2 of 8 release PR(s) not yet merged",
        links=[{"name": "msal freeze PR #12 (open)", "url": "https://github.com/AzureAD/msal/pull/12"}],
    ))
    orch = Orchestrator(CONFIG, st, as_of=date(2026, 12, 14))
    snap = board_view.build_board_snapshot(orch)
    p4 = next(p for p in snap["phases"] if p["id"] == "finalize")
    by_p4 = {s["id"]: s for s in p4["steps"]}

    vp_rem = by_p4["verify_pub"]["remediation"]
    assert vp_rem["category"] == "pipeline_stage_failed"
    assert "PublishExternal" in vp_rem["headline"]
    assert len(vp_rem["steps"]) >= 2
    vp_ids = [a["id"] for a in vp_rem["actions"]]
    assert vp_ids == ["open_link", "retry_step", "diagnose_ai"]
    assert "buildId=1737120" in vp_rem["actions"][0]["url"]
    assert set(vp_ids).issubset(set(by_p4["verify_pub"]["available_actions"]))

    ip_rem = by_p4["integ_prs"]["remediation"]
    assert ip_rem["category"] == "merge_conflict"
    assert "External dependency" not in ip_rem["system"]
    assert [a["id"] for a in ip_rem["actions"]] == ["retry_step", "diagnose_ai"]
    assert set(a["id"] for a in ip_rem["actions"]).issubset(set(by_p4["integ_prs"]["available_actions"]))

    oa_rem = by_p4["oneauth_common_pr"]["remediation"]
    assert oa_rem["category"] == "merge_conflict"
    assert "External dependency" not in oa_rem["system"]
    assert [a["id"] for a in oa_rem["actions"]] == ["retry_step", "diagnose_ai"]

    im_rem = by_p4["integ_prs_merged"]["remediation"]
    assert im_rem["category"] == "prs_unmerged"
    assert im_rem["waiting"] is True
    assert im_rem["actions"] == []


def test_board_snapshot_top_card_release_prs_tracks_open_and_merged():
    """Top card #8 (`release_prs`) projects all PR receipts from `finalize.integ_prs` +
    `finalize.oneauth_common_pr` and overlays live OPEN / MERGED states from `integ_prs_merged`."""
    st = _signed_state(release_id="2026-12-07", ccd="2026-12-07")
    st.set_step("finalize", "integ_prs", StepState(
        status="done",
        data={
            "last_write_progress": {
                "operations": [
                    {
                        "descriptor": {
                            "kind": "integration.create",
                            "target": {"key": "common", "head": "working/release/0.045.3325", "base": "release/0.045.3325"},
                        },
                        "receipt": {"id": "3397", "url": "https://github.com/AzureAD/common/pull/3397"},
                    },
                    {
                        "descriptor": {
                            "kind": "integration.create",
                            "target": {"key": "common", "head": "release-integration/0.045.3325", "base": "dev"},
                        },
                        "receipt": {"id": "3398", "url": "https://github.com/AzureAD/common/pull/3398"},
                    },
                    {
                        "descriptor": {
                            "kind": "integration.create",
                            "target": {"key": "authenticator", "head": "working-release/2026/12/08", "base": "release/2026/12/08"},
                        },
                        "receipt": {"id": "18333850", "url": "https://msazure.visualstudio.com/One/_git/auth/pullrequest/18333850"},
                    },
                ]
            }
        },
    ))
    st.set_step("finalize", "integ_prs_merged", StepState(
        status="blocked",
        data={
            "prs": [
                {"repo": "common", "kind": "freeze", "number": "3397", "url": "https://github.com/AzureAD/common/pull/3397", "state": "merged"},
                {"repo": "common", "kind": "integration", "number": "3398", "url": "https://github.com/AzureAD/common/pull/3398", "state": "open"},
                {"repo": "authenticator", "kind": "freeze", "number": "18333850", "url": "https://msazure.visualstudio.com/One/_git/auth/pullrequest/18333850", "state": "open"},
            ]
        },
    ))
    st.set_step("finalize", "oneauth_common_pr", StepState(
        status="done",
        data={
            "last_write_progress": {
                "operations": [
                    {
                        "descriptor": {
                            "kind": "oneauth.create",
                            "target": {"head": "android/common-ingestion", "base": "dev"},
                        },
                        "receipt": {"id": "59001", "url": "https://office.visualstudio.com/OneAuth/_git/OneAuth/pullrequest/59001"},
                    }
                ]
            }
        },
    ))
    snap = board_view.build_board_snapshot(Orchestrator(CONFIG, st, as_of=date(2026, 12, 14)))
    card = next(c for c in snap["top_cards"] if c["id"] == "release_prs")
    assert card["total"] == 4 and card["merged"] == 1 and card["open"] == 3
    assert card["chip"] == {"text": "1/4 Merged · 3 Open", "tone": "warn"}
    by_pair = {(i["repo"], i["kind"]): i for i in card["items"]}
    assert by_pair[("common", "freeze")]["state"] == "MERGED" and by_pair[("common", "freeze")]["tone"] == "ok"
    assert by_pair[("common", "integration")]["state"] == "OPEN" and by_pair[("common", "integration")]["tone"] == "warn"
    assert by_pair[("authenticator", "freeze")]["url"].endswith("/18333850")
    assert by_pair[("oneauth", "oneauth")]["state"] == "OPEN" and by_pair[("oneauth", "oneauth")]["label"] == "OneAuth · OPEN"


def test_console_rpc_retry_step_dispatches_auto_write_without_task_error(monkeypatch):
    """`retry_step` on an `auto_write` step (e.g. `finalize.oneauth_common_pr`) invokes its
    fenced `--execute --auto-approve` write command directly instead of failing in `task --retry`."""
    calls: list[list[str]] = []

    def fake_invoke(argv):
        calls.append(list(argv))
        return 0, {"status": "done"}

    monkeypatch.setattr(console_rpc, "_invoke_cli_json", fake_invoke)

    with tempfile.TemporaryDirectory() as tmp:
        st = _signed_state(release_id="2026-12-07", ccd="2026-12-07")
        C.save_state(st, tmp, "2026-12-07")
        res = console_rpc.handle_rpc(
            "retry_step",
            {"release": "2026-12-07", "phase": "finalize", "step": "oneauth_common_pr", "auto_drain": False},
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert res["ok"] is True
        assert len(calls) == 1
        assert "create-oneauth-common-pr" in calls[0]
        assert "--execute" in calls[0] and "--auto-approve" in calls[0]
        assert "task" not in calls[0]


def test_console_rpc_approve_gate_and_queue_auth_ui_enforce_review_hash_and_halt(monkeypatch):
    """Checked-write enforcement:
      1. `approve_gate` for `approve-orchestrator-gate` refuses missing `review_hash` (never auto-forges).
      2. `queue_auth_ui_tests` refuses halted releases and missing/mismatched `review_hash`.
      3. `deliver_one_step` refuses `requires_approval=True` notification step when `approved=False`.
    """
    from types import SimpleNamespace
    from orchestrator import delivery_runner as DR
    from tools import pipelines as P

    calls: list[list[str]] = []
    monkeypatch.setattr(console_rpc, "_invoke_cli_json", lambda argv: (calls.append(list(argv)) or (0, {"ok": True})))

    with tempfile.TemporaryDirectory() as tmp:
        st = _signed_state(release_id="2026-12-07", ccd="2026-12-07")
        st.versions = {"authenticator": "release/2026/12/08"}
        st.pipeline_runs = {
            "rcs": [{
                "rc": 1,
                "auth": {"build": {"run_id": "190123", "build_number": "6.2612.8000"}},
            }]
        }
        C.save_state(st, tmp, "2026-12-07")

        # 1. Orchestrator gate without review_hash MUST be rejected (no auto-preview-and-execute)
        no_hash = console_rpc.handle_rpc(
            "approve_gate",
            {"release": "2026-12-07", "phase": "finalize", "step": "remove_rc_tags_gate"},
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert no_hash["ok"] is False
        assert "review_hash" in no_hash["error"]
        assert calls == []

        # 2. queue_auth_ui_tests preview returns review_hash; confirm without matching hash fails before ADO write
        queued = []
        monkeypatch.setattr(P, "queue_auth_ui_tests", lambda *a, **kw: (queued.append(a) or (True, {"run_id": 999, "url": "https://x", "branch": "refs/heads/working-release/2026/12/08", "apk_build_number": "6.2612.8000"}, "")))
        prev = console_rpc.handle_rpc(
            "queue_auth_ui_tests",
            {"release": "2026-12-07", "confirm": False},
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert prev["ok"] is True and prev["preview"]["review_hash"].startswith("sha256:")

        bad_confirm = console_rpc.handle_rpc(
            "queue_auth_ui_tests",
            {"release": "2026-12-07", "confirm": True},
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert bad_confirm["ok"] is False and "review_hash" in bad_confirm["error"]
        assert queued == []

        # Halted release refuses queue_auth_ui_tests even with valid review_hash
        st.halt = {"reason": "Emergency halt", "at": "2026-12-10T00:00:00+00:00"}
        C.save_state(st, tmp, "2026-12-07")
        halted_res = console_rpc.handle_rpc(
            "queue_auth_ui_tests",
            {"release": "2026-12-07", "confirm": True, "review_hash": prev["preview"]["review_hash"]},
            runs_root=tmp,
            config_path=CONFIG,
        )
        assert halted_res["ok"] is False and "halted" in halted_res["error"].lower()
        assert queued == []

        # 3. deliver_one_step enforces `approved=True` when `definition.requires_approval` is True
        import pytest
        st.halt = None
        C.save_state(st, tmp, "2026-12-07")
        orig_load = DR.C.load_orch

        def fake_load(*a, **kw):
            s, o = orig_load(*a, **kw)
            real_wf = o.workflow

            class _WrappedStep:
                def __init__(self, inner):
                    self._inner = inner

                @property
                def requires_approval(self):
                    return True

                def __getattr__(self, name):
                    return getattr(self._inner, name)

            class _WrappedWf:
                def step(self, p, sid):
                    inner = real_wf.step(p, sid)
                    if (p, sid) == ("preflight", "notice") and inner is not None:
                        return _WrappedStep(inner)
                    return inner

                def __getattr__(self, name):
                    return getattr(real_wf, name)

            monkeypatch.setattr(o, "workflow", _WrappedWf())
            return s, o

        monkeypatch.setattr(DR.C, "load_orch", fake_load)
        with pytest.raises(ValueError, match="requires explicit owner approval"):
            DR.deliver_one_step(
                tmp, "2026-12-07", CONFIG, "preflight", "notice",
                approved=False, mcp_caller=lambda *_a: {"id": "unused"},
            )
        # 4. approved=True without review_hash or with a stale review_hash fails BEFORE sending
        with pytest.raises(ValueError, match="review-hash"):
            DR.deliver_one_step(
                tmp, "2026-12-07", CONFIG, "preflight", "notice",
                approved=True, mcp_caller=lambda *_a: {"id": "unused"},
            )
        with pytest.raises(ValueError, match="stale"):
            DR.deliver_one_step(
                tmp, "2026-12-07", CONFIG, "preflight", "notice",
                approved=True, review_hash="sha256:" + ("0" * 64),
                mcp_caller=lambda *_a: {"id": "unused"},
            )


def test_console_rpc_notification_and_partner_update_enforce_review_hash_against_profile_drift(monkeypatch, tmp_path):
    """Previewing a notification or partner email under `test` and switching the release to `prod`
    invalidates the preview `review_hash`, preventing unreviewed live sends."""
    from orchestrator import delivery_runner as DR, environment as E
    from shutil import copyfile

    env_copy = tmp_path / "environment.yaml"
    copyfile(E.environment_path(), env_copy)
    monkeypatch.setenv("RELEASE_AGENT_ENVIRONMENT_FILE", str(env_copy))
    monkeypatch.setenv("RELEASE_AGENT_LOCAL_ENVIRONMENT_FILE", "")
    monkeypatch.delenv("RELEASE_AGENT_PROFILE", raising=False)

    runs_root = str(tmp_path / "runs")
    st = _signed_state(release_id="2026-12-07", ccd="2026-12-07")
    st.profile = "test"
    C.save_state(st, runs_root, "2026-12-07")

    # Preview notification under `test` profile
    prev = console_rpc.handle_rpc(
        "preview_write",
        {"release": "2026-12-07", "phase": "preflight", "step": "notice"},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert prev["ok"] is True
    test_hash = prev["preview"]["review_hash"]
    assert test_hash.startswith("sha256:")

    # Switch release profile to `prod`
    sw = console_rpc.handle_rpc(
        "set_profile",
        {"release": "2026-12-07", "profile": "prod"},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert sw["ok"] is True and sw["snapshot"]["active_profile"] == "prod"

    # Attempting to send with the stale `test` review_hash fails with zero MCP calls!
    sent_calls = []
    monkeypatch.setattr(DR, "call_mcp_tool", lambda *a, **kw: (sent_calls.append(a) or {"id": "msg"}))
    stale_exec = console_rpc.handle_rpc(
        "execute_write",
        {"release": "2026-12-07", "phase": "preflight", "step": "notice", "review_hash": test_hash, "auto_drain": False},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert stale_exec["ok"] is False
    assert "stale" in stale_exec["error"].lower()
    assert sent_calls == []

    # PROD partner update without review_hash or with stale hash also fails closed; fresh preview hash succeeds
    prod_no_hash = console_rpc.handle_rpc(
        "send_partner_update",
        {"release": "2026-12-07", "note": "Live update", "preview": False},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert prod_no_hash["ok"] is False and "review_hash" in prod_no_hash["error"]

    prod_prev = console_rpc.handle_rpc(
        "send_partner_update",
        {"release": "2026-12-07", "note": "Live update", "preview": True},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert prod_prev["ok"] is True and prod_prev["preview"]["review_hash"].startswith("sha256:")
    drift_send = console_rpc.handle_rpc(
        "send_partner_update",
        {"release": "2026-12-07", "note": "Edited after preview!", "preview": False, "review_hash": prod_prev["preview"]["review_hash"]},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert drift_send["ok"] is False and "stale" in drift_send["error"].lower()


def test_halt_probes_live_play_track_and_uninstall_autostart_guards_sibling_releases(monkeypatch, tmp_path):
    """`halt` checks Google Play track status when rollout is active and surfaces `halt_play_warning`
    if Play is still `IN_PROGRESS`, and `uninstall-autostart.ps1` refuses teardown while sibling releases run."""
    import shutil
    import subprocess
    from tools import checks, play_console as PC

    monkeypatch.setattr(checks, "read_pipeline_variable", lambda *_a, **_kw: (True, "", ""))

    runs_root = str(tmp_path / "runs")
    st_active = _signed_state(release_id="2026-12-monthly", ccd="2026-12-07")
    st_active.pipeline_runs = {"final_auth": {"authenticator_version": "6.2612.8000"}}
    st_active.set_step("monitor", "prod_5_play_store", StepState(status="done"))
    C.save_state(st_active, runs_root, "2026-12-monthly")

    st_finished = _signed_state(release_id="2026-12-hotfix", ccd="2026-12-10")
    st_finished.set_step("cleanup", "remove_local_autostart", StepState(status="done"))
    C.save_state(st_finished, runs_root, "2026-12-hotfix")

    # 1. `uninstall-autostart.ps1` refuses to delete shared tasks while `2026-12-monthly` is still active
    pwsh = shutil.which("powershell.exe") or shutil.which("pwsh")
    if pwsh:
        script_path = os.path.join(os.path.dirname(os.path.dirname(CONFIG)), "setup", "uninstall-autostart.ps1")
        proc = subprocess.run(
            [pwsh, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script_path, "-RunsRoot", runs_root, "-IgnoreRelease", "2026-12-hotfix"],
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert proc.returncode == 1
        assert "2026-12-monthly" in (proc.stdout + proc.stderr)

    # 2. Halting `2026-12-monthly` while Play `production` is IN_PROGRESS sets `halt_play_warning`
    monkeypatch.setattr(
        PC,
        "collect_play_signals",
        lambda track, version_name=None: {
            "status": "ok",
            "track": track,
            "lifecycle_state": "IN_PROGRESS",
            "release_name": version_name,
        },
    )
    h_res = console_rpc.handle_rpc(
        "halt",
        {"release": "2026-12-monthly", "reason": "Investigating ANR spike"},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert h_res["ok"] is True
    assert h_res["snapshot"]["halted"] is True
    assert h_res["snapshot"]["halt_play_status"]["still_live"] is True
    assert "STILL LIVE" in h_res["snapshot"]["halt_play_warning"]

    # 3. Once Play Console reports HALTED, `still_live` is False and no live warning is emitted
    console_rpc.handle_rpc("resume", {"release": "2026-12-monthly", "reason": "Re-halt test"}, runs_root=runs_root, config_path=CONFIG)
    monkeypatch.setattr(
        PC,
        "collect_play_signals",
        lambda track, version_name=None: {
            "status": "ok",
            "track": track,
            "lifecycle_state": "HALTED",
            "release_name": version_name,
        },
    )
    h_halted = console_rpc.handle_rpc(
        "halt",
        {"release": "2026-12-monthly", "reason": "Confirmed halted in Play Console"},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert h_halted["ok"] is True
    assert h_halted["snapshot"]["halt_play_status"]["still_live"] is False
    assert h_halted["snapshot"]["halt_play_warning"] is None

    # 4. Re-entrant `global_resource_lock` acquires `.global.lock` cleanly
    with C.global_resource_lock(runs_root):
        with C.global_resource_lock(runs_root):
            assert os.path.isfile(os.path.join(runs_root, ".global.lock"))


def test_http_pool_idle_eviction_retry_after_az_stderr_and_journal_corruption_stats(monkeypatch, tmp_path):
    """Verify Fix #7 resilience helpers:
      1. `_summarize_az_stderr` preserves multi-line Conditional Access / 401 errors above trailing footers.
      2. `_retry_delay_seconds` honors HTTP `Retry-After` headers.
      3. `_pooled_https_request` evicts stale idle connections before non-GET (`POST`/`PATCH`) writes.
      4. `EventLog` and `drain_log_summary` count corrupted JSONL lines without crashing.
      5. Monthly `readiness.yaml` `build_access` checks all 8 release pipelines.
    """
    import time as _time
    import yaml
    from orchestrator import drain as drain_mod, eventlog as EL
    from tools.pipelines import _rest as R

    # 1. Multi-line `az` stderr preserves line-1 auth/CAE error even when last line is a generic footer
    multi_stderr = (
        "ERROR: AADSTS53003: Access has been blocked by Conditional Access policies.\n"
        "To re-authenticate, run `az login`.\n"
        "Telemetry upload completed."
    )
    summarized = R._summarize_az_stderr(multi_stderr)
    assert summarized.startswith("AUTH:")
    assert "AADSTS53003" in summarized

    # 2. Retry-After header parsing
    assert R._retry_delay_seconds({"retry-after": "7"}, 0, cap=15.0) == 7.0
    assert R._retry_delay_seconds({"Retry-After": "99"}, 0, cap=15.0) == 15.0

    # 3. Pooled HTTPS connection evicts stale (>45s) socket before POST/PATCH
    closed = []

    class _FakeResp:
        status = 200

        def read(self):
            return b'{"ok":true}'

        def getheaders(self):
            return [("Content-Type", "application/json")]

    created_conns = []

    class _FakeConn:
        def __init__(self, host, port, timeout=None):
            self.host = host
            self.port = port
            self.timeout = timeout
            created_conns.append(self)

        def request(self, method, path, body=None, headers=None):
            pass

        def getresponse(self):
            return _FakeResp()

        def close(self):
            closed.append(self)

    monkeypatch.setattr(R.http.client, "HTTPSConnection", _FakeConn)
    old_conn = _FakeConn("dev.azure.com", 443)
    created_conns.clear()
    R._HTTPS_POOL.conns = {("dev.azure.com", 443): (old_conn, _time.monotonic() - 60.0)}
    status, raw, _ = R._pooled_https_request("https://dev.azure.com/org/_apis/build", "PATCH", {}, b"{}", 30.0)
    assert status == 200 and raw == b'{"ok":true}'
    assert old_conn in closed and len(created_conns) == 1
    R._HTTPS_POOL.conns = {}

    # 4. JSONL corruption counters on `events.jsonl` and `drain-runs.jsonl`
    runs_root = str(tmp_path / "runs")
    st = _signed_state(release_id="2026-12-j", ccd="2026-12-07")
    C.save_state(st, runs_root, "2026-12-j")
    el = EL.EventLog(runs_root, "2026-12-j")
    el.log("step_ran", phase="preflight", step="cg")
    with open(el.path, "a", encoding="utf-8") as fh:
        fh.write("{truncated-json-line\n")
    assert len(el.read()) == 1
    assert el.corrupted_line_count() == 1

    dj_path = drain_mod.journal_path(runs_root, "2026-12-j")
    with open(dj_path, "w", encoding="utf-8") as fh:
        fh.write('{"run_id":"d1","trigger":"scheduled","started_at":"2026-12-07T15:00:00+00:00"}\n')
        fh.write("corrupt-line\n")
    d_sum = drain_mod.drain_log_summary(runs_root, "2026-12-j", CONFIG)
    assert d_sum["total_runs"] == 1
    assert d_sum["corrupted_line_count"] == 1

    # 5. Monthly `readiness.yaml` `build_access` covers all 8 monthly pipelines
    readiness_file = os.path.join(os.path.dirname(CONFIG), "readiness.yaml")
    with open(readiness_file, encoding="utf-8") as fh:
        rcfg = yaml.safe_load(fh)
    ba = next(it for it in rcfg["items"] if it["id"] == "build_access")
    checked_defs = {int(c["id"]) for c in ba["checks"]}
    assert checked_defs == {3155, 2828, 2519, 475778, 444678, 355246, 397224, 405133}


def test_retry_step_routes_blocked_auto_notify_to_deliver_step(monkeypatch, tmp_path):
    """Clicking Retry Step on a blocked `auto_notify` step (e.g. `preflight.notice` or `bug_bash.bugbash_updates`)
    must invoke `deliver-step` rather than `task --retry` (which only accepts `StepKind.AUTO`)."""
    runs_root = str(tmp_path / "runs")
    st = _signed_state(release_id="2026-12-notify-retry", ccd="2026-12-07")
    st.set_step("preflight", "notice", StepState(status="blocked", note="Agency MCP -32001 Session not found"))
    C.save_state(st, runs_root, st.release_id)

    invoked: list[list[str]] = []
    monkeypatch.setattr(
        console_rpc,
        "_invoke_cli_json",
        lambda argv: (invoked.append(list(argv)) or (0, {"status": "done"})),
    )
    res = console_rpc.handle_rpc(
        "retry_step",
        {"release": st.release_id, "phase": "preflight", "step": "notice", "auto_drain": False},
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert res["ok"] is True
    assert len(invoked) == 1
    assert "deliver-step" in invoked[0]
    assert "--phase" in invoked[0] and "preflight" in invoked[0]
    assert "--step" in invoked[0] and "notice" in invoked[0]


def test_console_rpc_hotfix_init_targets_capabilities_and_no_pipeline_3155(monkeypatch, tmp_path):
    """`init_release` with `release_kind='hotfix'` never reads/writes Pipeline 3155,
    projects target-specific `capabilities` & `top_cards` list, and exposes `hotfix_defaults`."""
    from tools import checks, pipelines as P

    def forbid_3155(*_a, **_kw):
        raise AssertionError("Hotfix init must NEVER call Pipeline 3155!")

    monkeypatch.setattr(checks, "read_pipeline_variable", forbid_3155)
    monkeypatch.setattr(checks, "current_az_user", lambda: "owner@microsoft.com")
    monkeypatch.setattr(
        P,
        "list_auth_release_branches",
        lambda top=10, timeout=8: (
            True,
            [
                {"branch": "release/2026/12/08", "commit": "b" * 40, "tag": None, "url": "https://example.invalid/br2"},
                {"branch": "release/2026/11/11", "commit": "a" * 40, "tag": "6.2611.7583", "url": "https://example.invalid/br"},
            ],
            "",
        ),
    )

    runs_root = str(tmp_path)

    # 1. Authenticator-only hotfix
    r_auth = console_rpc.handle_rpc(
        "init_release",
        {
            "release": "2026-12-16-hotfix-auth",
            "ccd": "2026-12-16",
            "release_kind": "hotfix",
            "targets": ["authenticator"],
            "source_branch": "release/2026/11/11",
            "reconcile_ccd": True,  # must be ignored for hotfix
            "auto_verify": False,
        },
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert r_auth["ok"] is True
    assert "reconcile_ccd" not in r_auth
    s_auth = r_auth["snapshot"]
    assert s_auth["release_kind"] == "hotfix"
    assert s_auth["targets"] == ["authenticator"]
    assert s_auth["hotfix"] == {"source_branch": "release/2026/11/11", "branch_date": "2026-12-16"}
    assert s_auth["capabilities"] == {
        "has_rc_report": True,
        "has_rollout_report": True,
        "can_change_ccd": False,
        "uses_pipeline_3155": False,
    }
    assert [c["id"] for c in s_auth["top_cards"]] == [
        "hotfix_branches", "auth_build_ecs", "auth_ui_testing",
        "sdk_versions", "release_prs", "play_rollout",
    ]
    assert [p["id"] for p in s_auth["phases"]] == [
        "hotfix_prep", "build_verify", "finalize", "rollout_start", "monitor", "partner", "cleanup",
    ]

    # 2. SDK-only hotfix ([TODO] stub)
    r_sdk = console_rpc.handle_rpc(
        "init_release",
        {
            "release": "2026-12-16-hotfix-sdk",
            "ccd": "2026-12-16",
            "release_kind": "hotfix",
            "targets": ["sdk"],
            "broker_version": "16.8.1",
            "auto_verify": False,
        },
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert r_sdk["ok"] is True
    s_sdk = r_sdk["snapshot"]
    assert s_sdk["capabilities"] == {
        "has_rc_report": False,
        "has_rollout_report": False,
        "can_change_ccd": False,
        "uses_pipeline_3155": False,
    }
    assert [c["id"] for c in s_sdk["top_cards"]] == ["sdk_hotfix_pipeline", "mrwp", "sdk_versions", "release_prs"]
    assert [p["id"] for p in s_sdk["phases"]] == ["sdk_hotfix_prep", "sdk_hotfix_rc", "sdk_hotfix_publish", "cleanup"]

    # 3. Combined SDK + Authenticator hotfix
    r_both = console_rpc.handle_rpc(
        "init_release",
        {
            "release": "2026-12-16-hotfix-both",
            "ccd": "2026-12-16",
            "release_kind": "hotfix",
            "targets": ["authenticator", "sdk"],
            "broker_version": "16.8.1",
            "source_branch": "release/2026/11/11",
            "auto_verify": False,
        },
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert r_both["ok"] is True
    s_both = r_both["snapshot"]
    assert s_both["targets"] == ["sdk", "authenticator"]
    assert [c["id"] for c in s_both["top_cards"]] == [
        "sdk_hotfix_pipeline", "mrwp", "hotfix_branches", "auth_build_ecs", "auth_ui_testing",
        "sdk_versions", "release_prs", "play_rollout",
    ]
    assert [p["id"] for p in s_both["phases"]] == [
        "sdk_hotfix_prep", "sdk_hotfix_rc", "sdk_hotfix_publish",
        "hotfix_prep", "build_verify", "finalize",
        "rollout_start", "monitor", "partner", "cleanup",
    ]

    # 4. list_releases returns release_kind, targets, and hotfix_defaults (preferring latest tagged branch)
    listed = console_rpc.handle_rpc("list_releases", {}, runs_root=runs_root, config_path=CONFIG)
    assert listed["ok"] is True
    assert listed["hotfix_defaults"]["source_branch"] == "release/2026/11/11"
    assert listed["hotfix_defaults"]["recent_release_branches"][0]["branch"] == "release/2026/12/08"
    assert listed["hotfix_defaults"]["recent_release_branches"][0]["tag"] is None
    assert listed["hotfix_defaults"]["recent_release_branches"][1]["branch"] == "release/2026/11/11"
    assert listed["hotfix_defaults"]["recent_release_branches"][1]["tag"] == "6.2611.7583"
    by_rid = {r["release_id"]: r for r in listed["releases"]}
    assert by_rid["2026-12-16-hotfix-auth"]["release_kind"] == "hotfix"
    assert by_rid["2026-12-16-hotfix-auth"]["targets"] == ["authenticator"]
    assert by_rid["2026-12-16-hotfix-sdk"]["targets"] == ["sdk"]
    assert by_rid["2026-12-16-hotfix-both"]["targets"] == ["sdk", "authenticator"]









