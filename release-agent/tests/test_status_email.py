"""Release-agent tests — unified 4-milestone partner status email & 24h monitor."""
from datetime import datetime, timedelta, timezone

from tests._harness import *  # noqa: F401,F403


def _compose(state, recipients, changes=None, **kwargs):
    from orchestrator import status_email as SE

    selection = Orchestrator(CONFIG, state).scheduling()
    return SE.compose(
        state,
        _PHASE_ORDER,
        recipients,
        changes=changes,
        selection=selection,
        **kwargs,
    )


def test_status_email_composes_4_milestone_dashboard():
    st = _status_state("build_verify")
    res = _compose(st, ["authsdkrelease@microsoft.com", "androididentity@microsoft.com"])
    assert res["skip"] is False
    assert res["subject"] == "Auth Client Android SDKs September 2026 Release — Daily Status"
    labels = [m["label"] for m in res["model"]["milestones"]]
    assert labels == [
        "Code Complete",
        "Automated Test Pass",
        "Manual Test Pass",
        "Final Release builds published",
    ]
    statuses = [m["status"] for m in res["model"]["milestones"]]
    assert statuses[0] == "complete"
    assert statuses[1] == "in_progress"
    html = res["html"]
    assert "September 2026 Release" in html and "8.4.2" in html
    assert "MRWP ECS UI+Stress: 96.0%" in html
    assert "MRWP Local UI+Stress: 98.0%" in html
    assert "tree/release/24.6.0" in html
    assert "Authenticator app built & tagged" not in html


def test_status_email_shows_three_ui_legs_separately_and_surfaces_auth_ecs_hold():
    """When Auth ECS UI is below 90%, Automated Test Pass surfaces all 3 legs separately
    and explicitly calls out the hold in both Current status and Details / Updates."""
    st = _status_state("build_verify")
    st.pipeline_runs["rcs"][-1]["auth"] = {
        "build": {"run_id": "193115754", "rc": 1, "complete": True, "result": "partiallySucceeded"},
        "test": {
            "run_id": "193129143",
            "complete": True,
            "suites": {
                "Firebase Test Lab - UIAutomator E2E Tests": {
                    "present": True, "passed": 6, "failed": 21, "total": 27, "pct": 22.2,
                },
                "Firebase Test Lab - Monthly UI Tests": {
                    "present": True, "passed": 424, "failed": 9, "total": 433, "pct": 97.9,
                },
            },
        },
        "verdict": "attention",
    }
    res = _compose(st, ["authsdkrelease@microsoft.com"])
    html = res["html"]
    assert "MRWP ECS UI+Stress: 96.0% (96/100, gate ≥90% ✅)" in html
    assert "MRWP Local UI+Stress: 98.0% (98/100, gate ≥90% ✅)" in html
    assert "Auth ECS UI: E2E 22.2% (6/27 🔴) · Monthly 97.9% (424/433 ✅) (gate ≥90% 🔴)" in html
    assert "On hold — Auth ECS UI (E2E 22.2% &lt; 90%)" in html
    assert "Automated Test Pass on hold pending UI test threshold (≥90%)" in html
    assert "buildId=193129143" in html and "Auth ECS UI</a>" in html


def test_unified_template_across_p0_p1_and_p4_final():
    """P0 and P1 omit versions/changelogs and drop the dead cherry-pick link; P4 Final marks
    all 4 milestones complete and renders Common, MSAL, and Broker changelogs."""
    from steps.preflight import notice as P0
    from steps.ccd import final_reminder as P1
    from steps.finalize import final_status_email as P4
    from tests._context import context as _ctx, fresh_orchestrator

    st = _status_state("preflight")
    p0_out = P0.build(_ctx(st, model=P0.BuildParameters, now=datetime.fromisoformat("2026-08-04T09:00:00-07:00")))
    assert p0_out.payload["to"] == ["authsdkrelease@microsoft.com", "androididentity@microsoft.com"]
    assert "SDK Versions" not in p0_out.payload["body"]
    assert "Changelogs" not in p0_out.payload["body"]
    assert "cherry-pick-to-hotfix-guidelines" not in p0_out.payload["body"]
    assert "hotfix cherry-pick process and EM approval" in p0_out.payload["body"]
    assert "📅 Scheduled" in p0_out.payload["body"]
    assert "ETA 08/11/2026" in p0_out.payload["body"]

    p1_out = P1.build(_ctx(st, model=P1.BuildParameters, now=datetime.fromisoformat("2026-08-11T09:00:00-07:00")))
    assert p1_out.payload["to"] == ["authsdkrelease@microsoft.com", "androididentity@microsoft.com"]
    assert "(Today)" in p1_out.payload["subject"]
    assert "<strong>Today</strong>" in p1_out.payload["body"]
    assert "🟡 In Progress" in p1_out.payload["body"]
    assert "SDK Versions" not in p1_out.payload["body"]

    st_fin = _status_state("finalize")
    _active_phase(st_fin, "finalize")
    changelogs = {
        "common": [{"level": "MINOR", "text": "Common telemetry update", "pr": 3301}],
        "msal": [{"level": "PATCH", "text": "Fix MsalArgumentException", "pr": 2621}],
        "broker": [{"level": "MAJOR", "text": "Broker IPC hardening", "pr": 363}],
    }
    orch = fresh_orchestrator(
        CONFIG, st_fin,
        step_defaults={"finalize.final_status_email": {"send_to": "me@x.com", "changelogs": changelogs}},
    )
    p4_out = P4.build(orch.context(
        "finalize", "final_status_email",
        inputs={"send_to": "me@x.com", "changelogs": changelogs},
    ))
    assert p4_out.payload["to"] == ["me@x.com"]
    assert p4_out.payload["subject"].startswith("[TEST → me] Auth Client Android SDKs")
    assert "Final Status" in p4_out.payload["subject"]
    body = p4_out.payload["body"]
    assert body.count("✅ Complete") == 4
    assert "Common (24.6.0)" in body and "Common telemetry update" in body
    assert "MSAL (8.4.2)" in body and "Fix MsalArgumentException" in body
    assert "Broker (16.5.0)" in body and "Broker IPC hardening" in body


def test_status_email_uses_calendar_icon_for_scheduled_milestones():
    from orchestrator import status_email as SE

    assert SE._PILL["scheduled"][0] == "📅 Scheduled"


def test_status_email_window_boundaries():
    # before Phase 2 → skip
    r0 = _compose(_status_state("preflight"), [])
    assert r0["skip"] and "before Phase 2" in r0["reason"]
    # Phase 4 → in window
    r4 = _compose(_status_state("finalize"), [])
    assert r4["skip"] is False
    # Phase 5 → skip (done)
    r5 = _compose(_status_state("rollout_start"), [])
    assert r5["skip"] and "after Phase 5" in r5["reason"]


def test_status_email_projection_does_not_complete_legacy_skipped_gate():
    from orchestrator import status_email as SE
    from orchestrator.state import StepState

    st = _status_state("build_verify")
    _active_phase(st, "build_verify")
    st.set_step(
        "build_verify",
        "rc_report_gate",
        StepState(status="skipped", note="legacy override"),
    )
    orch = Orchestrator(CONFIG, st, step_defaults={})
    result = SE.compose(
        st,
        _PHASE_ORDER,
        ["authsdkrelease@microsoft.com"],
        selection=orch.scheduling(),
    )
    milestone = next(
        item
        for item in result["model"]["milestones"]
        if item.get("id") == "automated_test_pass"
    )
    assert result["skip"] is False
    assert milestone["status"] != "complete"


def test_is_business_day_skips_weekends_and_holidays():
    from datetime import date
    from tools import bugbash as BB
    assert BB.is_business_day(date(2026, 8, 12)) is True        # Wed
    assert BB.is_business_day(date(2026, 8, 15)) is False       # Sat
    assert BB.is_business_day(date(2026, 12, 25)) is False      # Christmas (Fri)


def test_final_status_email_step_composes_closing_snapshot(monkeypatch):
    from steps.finalize import final_status_email
    from tests._context import fresh_orchestrator as Orchestrator
    from tools import prs
    monkeypatch.setattr(prs, "repo_change_list", lambda *a, **k: (True, [], ""))
    st = _status_state("finalize")
    _active_phase(st, "finalize")
    orch = Orchestrator(CONFIG, st, step_defaults={"finalize.final_status_email": {"send_to": "me@x.com"}})
    outcome = final_status_email.build(orch.context(
        "finalize", "final_status_email", inputs={"send_to": "me@x.com"}))
    assert outcome.tool == "workiq_send_email"
    assert outcome.payload["to"] == ["me@x.com"]
    assert "Final Status" in outcome.payload["subject"]


def test_partner_24h_monitor_eod_blocked_and_offline_catchup(tmp_path, monkeypatch):
    """Verify the P2-P4 24h partner status monitor:
      1) Global `status_email.send_to` mock redirects delivery away from real DLs.
      2) Sends at EOD (`17:30` local) with `Automated Test Pass = In Progress`.
      3) Next morning (`09:30` local) after >=8 business hours with zero progress, flips
         `Automated Test Pass` to `🔴 Blocked` and sends on `milestone_state_changed`.
      4) If offline for >20h across a missed afternoon, recovers automatically at `09:00` (`offline_catchup_24h`).
    """
    from orchestrator import cli_common as C, environment as env_mod, status_email as SE
    from tests._context import fresh_orchestrator

    sent_emails = []

    def fake_mcp(server, tool_name, arguments):
        sent_emails.append((server, tool_name, arguments))
        return {"status": "sent"}

    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "test")
    monkeypatch.setattr(env_mod, "load_step_defaults", lambda *_a, **_kw: {})

    runs_root = str(tmp_path)
    st = _status_state("build_verify")
    st.owner_email = "pedroro@microsoft.com"
    _active_phase(st, "build_verify")
    st.timezone = "America/Los_Angeles"

    # 1) Day 1 at 17:30 PT (Wed Aug 12, 2026) -> EOD heartbeat sends `🟡 In Progress` to `@owner` in test profile!
    t1 = datetime.fromisoformat("2026-08-12T17:30:00-07:00")
    orch1 = fresh_orchestrator(CONFIG, st, step_defaults={}, now=t1)
    C.save_state(st, runs_root, st.release_id)
    r1 = SE.evaluate_and_deliver_partner_status(
        orch1,
        waiting={"blocked_count": 0},
        risk={"level": "normal", "unattended_business_hours": 2.0},
        runs_root=runs_root,
        config_path=CONFIG,
        now_utc=t1.astimezone(timezone.utc),
        deliver=True,
        mcp_caller=fake_mcp,
    )
    assert r1["sent"] is True and r1["reason"] == "eod_daily_heartbeat"
    assert len(sent_emails) == 1
    assert sent_emails[-1][2]["to"] == ["pedroro@microsoft.com"]
    assert sent_emails[-1][2]["subject"].startswith("[TEST] ")
    assert "🟡 In Progress" in sent_emails[-1][2]["body"]

    # 2) Same evening at 19:00 PT -> already sent today with unchanged milestone state -> skipped!
    t1b = datetime.fromisoformat("2026-08-12T19:00:00-07:00")
    orch1b = fresh_orchestrator(CONFIG, st, step_defaults={}, now=t1b)
    r1b = SE.evaluate_and_deliver_partner_status(
        orch1b,
        waiting={"blocked_count": 0},
        risk={"level": "normal", "unattended_business_hours": 3.5},
        runs_root=runs_root,
        config_path=CONFIG,
        now_utc=t1b.astimezone(timezone.utc),
        deliver=True,
        mcp_caller=fake_mcp,
    )
    assert r1b["sent"] is False
    assert len(sent_emails) == 1

    # 3) Next day at 16:00 PT (Thu Aug 13, >8 business hours with ZERO step progress) -> flips to `🔴 Blocked`!
    t2 = datetime.fromisoformat("2026-08-13T16:00:00-07:00")
    orch2 = fresh_orchestrator(CONFIG, st, step_defaults={}, now=t2)
    r2 = SE.evaluate_and_deliver_partner_status(
        orch2,
        waiting={"blocked_count": 0},
        risk={"level": "attention", "unattended_business_hours": 9.0},
        runs_root=runs_root,
        config_path=CONFIG,
        now_utc=t2.astimezone(timezone.utc),
        deliver=True,
        mcp_caller=fake_mcp,
    )
    assert r2["sent"] is True and r2["reason"] == "milestone_state_changed"
    assert len(sent_emails) == 2
    assert "🔴 Blocked" in sent_emails[-1][2]["body"]

    # 4) Offline all Friday afternoon -> wakes up Monday morning 09:00 PT (>20h elapsed) -> `offline_catchup_24h`!
    t3 = datetime.fromisoformat("2026-08-17T09:00:00-07:00")
    orch3 = fresh_orchestrator(CONFIG, st, step_defaults={}, now=t3)
    r3 = SE.evaluate_and_deliver_partner_status(
        orch3,
        waiting={"blocked_count": 0},
        risk={"level": "stalled", "unattended_business_hours": 24.0},
        runs_root=runs_root,
        config_path=CONFIG,
        now_utc=t3.astimezone(timezone.utc),
        deliver=True,
        mcp_caller=fake_mcp,
    )
    assert r3["sent"] is True and r3["reason"] == "offline_catchup_24h"
    assert len(sent_emails) == 3


def test_partner_24h_monitor_routes_via_test_vs_prod_environment_profile(tmp_path, monkeypatch):
    """Under `active_profile: test`, partner-status automatically resolves `@owner` and `[TEST] `;
    under `active_profile: prod`, it uses the configured partner DLs."""
    from orchestrator import cli_common as C, environment as env_mod, status_email as SE
    from tests._context import fresh_orchestrator

    monkeypatch.setattr(env_mod, "load_step_defaults", lambda *_a, **_kw: {})
    for profile, expected_to, expected_prefix in (
        ("test", ["pedroro@microsoft.com"], "[TEST] "),
        ("prod", ["authsdkrelease@microsoft.com", "androididentity@microsoft.com"], "Auth Client Android SDKs"),
    ):
        monkeypatch.setenv("RELEASE_AGENT_PROFILE", profile)
        sent_emails = []
        runs_root = str(tmp_path / profile)
        st = _status_state("build_verify")
        st.owner_email = "pedroro@microsoft.com"
        _active_phase(st, "build_verify")
        st.timezone = "America/Los_Angeles"
        t = datetime.fromisoformat("2026-11-25T09:19:00-08:00")
        orch = fresh_orchestrator(CONFIG, st, step_defaults={}, now=t)
        C.save_state(st, runs_root, st.release_id)

        res = SE.evaluate_and_deliver_partner_status(
            orch,
            waiting={"blocked_count": 2},
            risk={"level": "stalled", "unattended_business_hours": 10.0},
            runs_root=runs_root,
            config_path=CONFIG,
            now_utc=t.astimezone(timezone.utc),
            deliver=True,
            mcp_caller=lambda s, tool, args: (sent_emails.append((s, tool, args)) or {"status": "sent"}),
        )
        assert res["sent"] is True
        assert len(sent_emails) == 1
        assert sent_emails[0][2]["to"] == expected_to
        assert sent_emails[0][2]["subject"].startswith(expected_prefix)


def test_blocked_automated_test_pass_keeps_all_three_sdk_links_and_daily_changelogs(tmp_path, monkeypatch):
    """Regression for Daily Status email:
      1) When `Automated Test Pass` is `blocked` before `rcs` exist, `rc_details` preserves all 3
         SDK links (`Common`, `MSAL`, `Broker`) rather than truncating `Broker` via `[:2]`.
      2) Phase 2-4 `Daily Status` emails include `Changelogs (Common · MSAL · Broker)` whenever
         release branches have changelog entries.
    """
    import base64
    from orchestrator import cli_common as C, environment as env_mod, status_email as SE
    from tests._context import fresh_orchestrator
    from tools import prs as PR

    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "test")
    monkeypatch.setattr(env_mod, "load_step_defaults", lambda *_a, **_kw: {})

    sample_entries = {
        "changelog.txt": "Version 0.045.3324\n----\n- [PATCH] Common Native Auth fix (AB#3832870) (#3363).\n",
        "changelog": "Version 0.045.3324\n----\n- [PATCH] Update common @0.045.3324-RC1\n",
        "changes.txt": "Version 0.045.3324\n----\n- [MINOR] Broker IPC telemetry improvement (#363)\n",
    }

    def fake_prs_run(args, cwd=None, timeout=120):
        joined = " ".join(args)
        for fname, content in sample_entries.items():
            if f"contents/{fname}?ref=" in joined:
                return (0, base64.b64encode(content.encode("utf-8")).decode("ascii"), "")
        return (1, "", "not found")

    monkeypatch.setattr(PR, "_run", fake_prs_run)

    st = _status_state("build_verify")
    st.owner_email = "pedroro@microsoft.com"
    st.timezone = "America/Los_Angeles"
    st.pipeline_runs = {"orchestrator": {"run_id": "1733001", "parked": True}}  # no `rcs` yet!
    st.versions = {"common": "0.045.3324", "msal": "0.045.3324", "broker": "0.045.3324"}
    _active_phase(st, "build_verify")
    st.set_step("build_verify", "mrwp_ecs", StepState(status="blocked", note="MRWP ECS failed"))

    sent_emails = []
    t = datetime.fromisoformat("2026-12-02T12:12:00-08:00")
    orch = fresh_orchestrator(CONFIG, st, step_defaults={}, now=t)
    runs_root = str(tmp_path)
    C.save_state(st, runs_root, st.release_id)

    res = SE.evaluate_and_deliver_partner_status(
        orch,
        waiting={"blocked_count": 1},
        risk={"level": "attention", "unattended_business_hours": 1.0},
        runs_root=runs_root,
        config_path=CONFIG,
        now_utc=t.astimezone(timezone.utc),
        deliver=True,
        mcp_caller=lambda s, tool, args: (sent_emails.append((s, tool, args)) or {"status": "sent"}),
    )
    assert res["sent"] is True
    html = sent_emails[0][2]["body"]
    # All 3 SDK branch links appear in Automated Test Pass (Broker is NOT truncated)
    assert "Investigating RC build/test validation; release team actively triaging." in html
    assert "Common 0.045.3324" in html
    assert "MSAL 0.045.3324" in html
    assert "Broker 0.045.3324" in html
    assert "msft.ghe.com/security/ad-accounts-for-android/tree/release/0.045.3324" in html
    # All 3 SDK changelogs render in Daily Status, and trailing `(#3363).` extracts `#3363`
    assert "Changelogs (Common · MSAL · Broker)" in html
    assert "Common (0.045.3324)" in html and "#3363" in html
    assert "MSAL (0.045.3324)" in html and "Update common @0.045.3324-RC1" in html
    assert "Broker (0.045.3324)" in html and "#363" in html


def test_stage_aware_manual_and_finalize_milestone_details():
    """Phase 3 (Manual Test Pass) and Phase 4 (Final Release builds published) report
    accurate stage-specific details and top-banner headlines instead of a hardcoded sign-off string."""
    from orchestrator.state import StepState

    # 1) Phase 3 pre-clone setup blocked -> reports test-plan preparation, NOT "Awaiting remaining Bug Bash sign-offs"
    st = _status_state("bug_bash")
    _active_phase(st, "bug_bash")
    st.set_step("bug_bash", "clone_plans_broker", StepState(status="blocked", note="validation failed"))
    st.set_step("bug_bash", "clone_plans_auth", StepState(status="done", data={"suite_id": 714999}))
    r_setup = _compose(st, ["authsdkrelease@microsoft.com"])
    assert "On hold while preparing Bug Bash test plans" in r_setup["html"]
    assert "Awaiting remaining Bug Bash sign-offs" not in r_setup["html"]
    assert "Authenticator Bug Bash suite 714999" in r_setup["html"]

    # 2) Phase 3 active Bug Bash with live counts from bugbash_updates
    st_active = _status_state("bug_bash")
    _active_phase(st_active, "bug_bash")
    for sid in ("clone_plans_broker", "clone_plans_auth", "ui_test_status", "distribute_tests", "send_invite", "activate_chat"):
        data = {"plan_id": 3848674} if sid == "clone_plans_broker" else ({"suite_id": 714999} if sid == "clone_plans_auth" else {})
        st_active.set_step("bug_bash", sid, StepState(status="done", data=data))
    st_active.set_step("bug_bash", "bugbash_updates", StepState(
        status="in_flight", data={"done": 34, "total": 40, "remaining": 6}
    ))
    r_active = _compose(st_active, ["authsdkrelease@microsoft.com"])
    assert "Bug Bash underway: 34/40 cases completed (85.0% — 6 remaining)." in r_active["html"]
    assert "Broker test plan 3848674" in r_active["html"]

    # 3) Phase 3 awaiting Native Auth sign-off after all cases complete
    st_active.set_step("bug_bash", "bugbash_updates", StepState(
        status="done", data={"done": 40, "total": 40, "remaining": 0}
    ))
    r_signoff = _compose(st_active, ["authsdkrelease@microsoft.com"])
    assert "All 40 Bug Bash cases completed; awaiting Native Auth team sign-off." in r_signoff["html"]

    # 4) Phase 4 awaiting SDK integration PR merges
    st_fin = _status_state("finalize")
    _active_phase(st_fin, "finalize")
    st_fin.set_step("finalize", "remove_rc_tags_gate", StepState(status="done"))
    st_fin.set_step("finalize", "orchestrator_finalization", StepState(status="done"))
    st_fin.set_step("finalize", "integ_prs", StepState(status="done"))
    st_fin.set_step("finalize", "integ_prs_merged", StepState(status="in_flight"))
    r_fin = _compose(st_fin, ["authsdkrelease@microsoft.com"])
    assert "Final SDK integration PRs open; awaiting review and merge." in r_fin["html"]


def test_send_partner_update_now_allows_phase0_to_4_halted_update_with_banner(tmp_path, monkeypatch):
    """During Phases 0-4, an active `state.halt` still permits explicit owner-triggered
    `send_partner_update_now` (`allow_when_halted=True`) with red `[HALTED]` subject and banner."""
    from orchestrator import cli_common as C, status_email as SE
    from tests._context import fresh_orchestrator

    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "test")
    runs_root = str(tmp_path / "runs")
    st = _status_state("build_verify")
    st.owner_email = "pedroro@microsoft.com"
    st.timezone = "America/Los_Angeles"
    _active_phase(st, "build_verify")
    st.halt = {"reason": "Critical regression discovered in RC1", "at": "2026-08-14T18:00:00+00:00"}
    C.save_state(st, runs_root, st.release_id)

    sent = []
    t = datetime.fromisoformat("2026-08-14T12:00:00-07:00")
    orch = fresh_orchestrator(CONFIG, st, step_defaults={}, now=t)
    res = SE.send_partner_update_now(
        orch,
        runs_root=runs_root,
        config_path=CONFIG,
        owner_note="Investigating fix for RC2.",
        preview_only=False,
        mcp_caller=lambda s, tool, args: (sent.append((s, tool, args)) or {"id": "halt-sdk-1"}),
    )
    assert res["ok"] is True and res["sent"] is True
    assert len(sent) == 1
    assert "[HALTED]" in sent[0][2]["subject"]
    assert "RELEASE HALTED:" in sent[0][2]["body"]
    assert "Critical regression discovered in RC1" in sent[0][2]["body"]



