# Copyright (c) Microsoft Corporation. All rights reserved.
"""Tests for deterministic pipeline/test failure evidence collection (`diagnose`),
AI root-cause triage persistence (`record-diagnosis`), and automatic pre-CTA / pre-RC-report
integration in `release-drainer`."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from zoneinfo import ZoneInfo

import pytest

from orchestrator import cli, cli_common as C, diagnosis as DIAG, drain as D, render as R
from orchestrator.state import ReleaseState, StepState
from tests._context import fresh_orchestrator as Orchestrator
from tests._harness import CONFIG, _active_phase
from tools import pipelines as P


LA = ZoneInfo("America/Los_Angeles")


def _mark_prior_phases_done(st: ReleaseState) -> None:
    for sid in ("notice", "flight_reminder", "lockdown", "breaking", "cg", "oneauth_access", "cron", "vitals"):
        st.set_step("preflight", sid, StepState(status="done"))
    for sid in ("final_reminder", "pr_reminder", "localization", "localization_pr"):
        st.set_step("ccd", sid, StepState(status="done"))


@pytest.mark.real_revision
def test_pipeline_block_pauses_cta_for_ai_diagnosis_then_delivers_enriched_cta_and_caches(
    tmp_path, monkeypatch, capsys
):
    from orchestrator import environment as _mocks_mod
    monkeypatch.setattr(_mocks_mod, "load_step_defaults", lambda *a, **k: {
        "build_verify.orchestrator_health": {
            "run": {
                "id": 9002,
                "tags": [
                    "AuthenticatorBranch=release-2026-09-09",
                    "NextCommonVersion=1.0.0",
                    "NextMsalVersion=1.0.0",
                    "NextBrokerVersion=1.0.0",
                ],
            },
            "stages": [
                {"name": "Validate Branch and Versions availability", "state": "completed", "result": "failed"},
                {"name": "Create Release Branches", "state": "pending", "result": None},
                {"name": "Trigger RC Testing", "state": "pending", "result": None},
                {"name": "Remove RC Tags", "state": "pending", "result": None},
            ],
        },
    })
    rid = "2026-09"
    st = ReleaseState(
        release_id=rid,
        ccd="2026-09-09",
        timezone="America/Los_Angeles",
        owner_email="owner@example.test",
        owner_name="Pedro",
    )
    _active_phase(st, "build_verify")
    _mark_prior_phases_done(st)
    st.set_step("build_verify", "checker_fired", StepState(status="done", data={"run_id": "9001"}))
    st.set_step(
        "build_verify",
        "orchestrator_health",
        StepState(
            status="blocked",
            note="Orchestrator run 9002 UNHEALTHY — stage 'Validate Branch and Versions' failed.",
            data={"run_id": "9002"},
            links=[{"name": "Release Orchestrator run", "url": "https://identitydivision.visualstudio.com/Engineering/_build/results?buildId=9002"}],
        ),
    )
    st.pipeline_runs = {"checker": {"run_id": "9001"}, "orchestrator": {"run_id": "9002"}, "rcs": []}
    C.save_state(st, str(tmp_path), rid)

    monkeypatch.setattr(
        P,
        "get_timeline",
        lambda org, project, bid, timeout=45: (
            True,
            [
                {"id": "stg-1", "type": "Stage", "name": "Validate Branch and Versions", "state": "completed", "result": "failed", "issues": [{"message": "1 task(s) failed"}]},
                {"id": "job-1", "parentId": "stg-1", "type": "Job", "name": "ValidateVersionsJob", "state": "completed", "result": "failed"},
                {
                    "id": "tsk-1",
                    "parentId": "job-1",
                    "type": "Task",
                    "name": "Run get_next_version.py",
                    "order": 3,
                    "state": "completed",
                    "result": "failed",
                    "log": {"id": 17},
                    "issues": [{"message": "Tag msal-8.5.0 already exists on AzureAD/microsoft-authentication-library-for-android"}],
                },
            ],
            "",
        ),
    )
    monkeypatch.setattr(
        P,
        "_ado_rest_get_text",
        lambda url, timeout=45: (
            True,
            "2026-09-10T08:01:00.0000000Z Checking tags...\n"
            "2026-09-10T08:01:02.0000000Z ##[error]ValueError: Tag msal-8.5.0 already exists on remote!\n",
            "",
        ),
    )

    sent_emails: list[dict] = []
    monkeypatch.setattr(
        "orchestrator.delivery_runner.deliver_descriptor_items",
        lambda runs_root, release, cfg, items, **kw: [
            sent_emails.append(it) or {"status": "done", "notification_id": it["id"]}
            for it in items
        ],
    )

    # 1) Initial `run_drain(..., deliver=True)` MUST hold CTA delivery and emit `scope: "ai_diagnosis"`!
    t1 = datetime(2026, 9, 10, 9, 0, tzinfo=LA)
    first = D.run_drain(
        str(tmp_path), rid, CONFIG, deliver=True, now=t1
    )
    assert first["status"] == "awaiting_host_work"
    assert sent_emails == []
    assert len(first["pending_host_work"]) == 1
    hw = first["pending_host_work"][0]
    assert hw["scope"] == "ai_diagnosis"
    assert hw["step"] == "build_verify.orchestrator_health"

    # 2) `cli diagnose --json` extracts the exact task, log excerpt, deep link, and `1ES-Pipelines/` YAML hint.
    assert cli.main([
        "--config", CONFIG,
        "--runs-root", str(tmp_path),
        "diagnose",
        "--release", rid,
        "--phase", "build_verify",
        "--step", "orchestrator_health",
        "--json",
    ]) == 0
    diag_ev = json.loads(capsys.readouterr().out)
    assert diag_ev["failure_signature"] == hw["failure_signature"]
    assert "AuthClientAndroidPipelines/production/monthly-release/release-orchestrator.yml" in diag_ev["skill_hints"]["workspace_files_to_inspect"]
    assert "AuthClientAndroidPipelines/templates/release/validate-branches-and-versions.yml" in diag_ev["matched_yaml_files"]
    assert "release-helper" in diag_ev["skill_hints"]["recommended_skills"]
    ft = diag_ev["builds"][0]["failed_tasks"][0]
    assert ft["task_name"] == "Run get_next_version.py"
    assert "&j=job-1&t=tsk-1" in ft["task_log_url"]
    assert any("Tag msal-8.5.0 already exists" in ln for ln in ft["log_excerpt"])

    # 3) Record AI triage via `record-diagnosis`, then finalize the drain run.
    det_lnk = diag_ev["deterministic_brief"]["links"][0]
    assert cli.main([
        "--config", CONFIG,
        "--runs-root", str(tmp_path),
        "--scheduled",
        "record-diagnosis",
        "--release", rid,
        "--phase", "build_verify",
        "--step", "orchestrator_health",
        "--signature", diag_ev["failure_signature"],
        "--confidence", "high",
        "--headline", "Tag collision (`msal-8.5.0`) in Validate Branch and Versions",
        "--root-cause", "`get_next_version.py` aborted because tag `msal-8.5.0` already exists on MSAL.",
        "--evidence", "Task `Run get_next_version.py` (log #17): `Tag msal-8.5.0 already exists on remote!`",
        "--action", "Bump patch/minor version in MSAL gradle.properties or remove stale tag, then rerun pipeline 2828.",
        "--skill", "release-helper",
        "--link", f"{det_lnk['name']}={det_lnk['url']}",
        "--json",
    ]) == 0
    capsys.readouterr()

    finalized = D.run_drain(
        str(tmp_path), rid, CONFIG, finalize_run=first["run_id"], deliver=True, now=t1
    )
    assert finalized["finalized"] is True
    cta_items = [e for e in sent_emails if e["id"].startswith("drain-cta:")]
    assert len(cta_items) == 1
    email_item = cta_items[0]
    assert email_item["id"].endswith(":email")
    email_html = email_item["payload"]["body"]
    assert "AI Root-Cause Triage" in email_html
    assert "Tag collision (`msal-8.5.0`)" in email_html
    assert "get_next_version.py" in email_html
    assert "&amp;j=job-1&amp;t=tsk-1" in email_html
    assert "scout_bot_cta" not in finalized

    # `status` also displays the recorded AI triage under Actionable fixes!
    _, orch_after = C.load_orch(str(tmp_path), rid, CONFIG, t1)
    status_md = R.status_view(orch_after.status_report())
    assert "**🤖 AI Triage (HIGH confidence):** Tag collision (`msal-8.5.0`)" in status_md

    # 4) Next 2h drain slot sees identical `failure_signature` -> cached! Does NOT re-queue `ai_diagnosis`.
    second = D.run_drain(
        str(tmp_path), rid, CONFIG, deliver=True, now=datetime(2026, 9, 10, 11, 0, tzinfo=LA)
    )
    assert second["status"] == "parked"
    assert second["finalized"] is True


@pytest.mark.real_revision
def test_rc_test_failures_cluster_overlap_and_embed_into_rc_report_before_send(tmp_path, monkeypatch, capsys):
    from orchestrator import environment as _mocks_mod
    from steps.build_verify import _common as K
    from tests._harness import _pipeline, _ready_for_rc_report, _seed_auth
    from tests._mrwp_evidence import PROD, snapshot

    monkeypatch.setattr(_mocks_mod, "load_step_defaults", lambda *a, **k: {})
    rid = "2026-09"
    st = ReleaseState(
        release_id=rid,
        ccd="2026-09-09",
        timezone="America/Los_Angeles",
        owner_email="owner@example.test",
        owner_name="Pedro",
    )
    _ready_for_rc_report(st)
    _pipeline(K.stash_checker, st, "9001", "2026-09-09T06:00")
    _pipeline(K.stash_orchestrator, st, "9002", parked=True)
    st.record_versions({"common": "4.1.0", "msal": "8.5.0", "broker": "14.2.0"})

    ecs_snap = snapshot("9101", {PROD: [
        *[(f"test_{1000 + i}_Pass", "Passed") for i in range(17)],
        ("FlakyNetworkTest", "Failed"),
        ("FlakyNetworkTest", "Passed"),
        ("BrokerWpJJoinTest", "Failed"),
        ("BrokerSharedDeviceTest", "Failed"),
        ("BrokerEcsFlightOnlyTest", "Failed"),
    ]})
    local_snap = snapshot("9102", {PROD: [
        *[(f"test_{1000 + i}_Pass", "Passed") for i in range(19)],
        ("BrokerWpJJoinTest", "Failed"),
    ]})
    # Attach real `errorMessage` + `stackTrace` on failed attempts to exercise clustering.
    err_by_title = {
        "BrokerWpJJoinTest": "com.microsoft.identity.labapi.LabApiException: HTTP 429 LabUser throttled for id=99182",
        "BrokerSharedDeviceTest": "com.microsoft.identity.labapi.LabApiException: HTTP 429 LabUser throttled for id=44210",
        "BrokerEcsFlightOnlyTest": "java.lang.AssertionError: Expected ECS flag X=true",
    }
    for snap_obj, id_suffix in ((ecs_snap, "1"), (local_snap, "2")):
        for s_obj in snap_obj["tests"]["suites"]:
            for tr in s_obj["test_results"]:
                if tr["verdict"] == "Failed":
                    tr["attempts"][0]["errorMessage"] = err_by_title[tr["title"]] + id_suffix
                    tr["attempts"][0]["stackTrace"] = "at com.microsoft.identity.labapi.LabClient.fetchUser(LabClient.java:88)"

    _pipeline(K.stash_mrwp, st, "ECS", ecs_snap)
    _pipeline(K.stash_mrwp, st, "Local", local_snap)
    _seed_auth(st)
    st.set_step("build_verify", "telemetry_verify", StepState(status="done", data={"version": "6.2609.1234", "rows": 42}))
    C.save_state(st, str(tmp_path), rid)

    # 1) Verify clustering normalizes dynamic IDs (`id=991821`, `id=442101`, `id=991822` -> 1 cluster of 3x!)
    clusters = DIAG.collect_rc_test_clusters(str(tmp_path), rid, st)
    assert clusters["total_failed_tests"] >= 4
    lab_cluster = next(c for c in clusters["clusters"] if "LabApiException" in c["signature"])
    assert lab_cluster["count"] == 3
    assert lab_cluster["hint"] == "lab_or_test_account_infra"
    assert clusters["provider_overlap"]["both_ecs_and_local_samples"] == ["BrokerWpJJoinTest"]
    assert clusters["provider_overlap"]["ecs_only_samples"] == ["BrokerEcsFlightOnlyTest", "BrokerSharedDeviceTest"]
    assert clusters["flaky_recovered_count"] >= 1

    # 2) `run_drain(..., deliver=True)` defers `rc_report_notify` on pass 1 so `ai_diagnosis` runs first!
    sent_mcp_calls: list[dict] = []

    def fake_mcp(server: str, tool_name: str, arguments: dict) -> dict:
        sent_mcp_calls.append({"server": server, "tool": tool_name, "args": arguments})
        return {"id": f"sent-{len(sent_mcp_calls)}", "status": "ok"}

    r1 = D.run_drain(
        str(tmp_path), rid, CONFIG, deliver=True, now=datetime(2026, 9, 10, 11, 0, tzinfo=LA), mcp_caller=fake_mcp
    )
    assert r1["status"] == "awaiting_host_work"
    assert sent_mcp_calls == []
    scopes = [(w["scope"], w["step"]) for w in r1["pending_host_work"]]
    assert scopes == [
        ("ai_diagnosis", "build_verify.rc_report_gate"),
        ("phase", "build_verify.rc_report_notify"),
    ]

    # 3) Record AI diagnosis on `rc_report_gate` and verify `--finalize-run --deliver` sends the HTML email in Python!
    DIAG.record_step_diagnosis(
        str(tmp_path),
        rid,
        CONFIG,
        phase_id="build_verify",
        step_id="rc_report_gate",
        signature=r1["pending_host_work"][0]["failure_signature"],
        headline="3/4 Broker UI failures caused by LabUser HTTP 429 throttling; 1 ECS-only flag assertion",
        root_cause="LabUserManager API returned HTTP 429 across ECS & Local; `BrokerEcsFlightOnlyTest` failed only on ECS.",
        confidence="high",
        evidence_bullets=["3x LabApiException HTTP 429 across ECS + Local", "1x ECS-only assertion in `BrokerEcsFlightOnlyTest`"],
        recommended_actions=["Verify ECS flight X for `BrokerEcsFlightOnlyTest`; Lab 429s are infra throttling."],
        skills_used=["release-helper"],
    )
    r_fin = D.run_drain(
        str(tmp_path),
        rid,
        CONFIG,
        finalize_run=r1["run_id"],
        deliver=True,
        now=datetime(2026, 9, 10, 11, 1, tzinfo=LA),
        mcp_caller=fake_mcp,
    )
    assert r_fin["finalized"] is True
    saved_after = C.load_state(str(tmp_path), rid)
    assert saved_after.is_done("build_verify", "rc_report_notify")
    rc_mail = next(c for c in sent_mcp_calls if c["server"] == "mail" and "RC Test Failure Triage" in c["args"].get("body", ""))
    assert "3/4 Broker UI failures caused by LabUser HTTP 429" in rc_mail["args"]["body"]
    assert "RC Test Failure Triage" in rc_mail["args"]["body"]
    assert "LabUserManager API returned HTTP 429" in rc_mail["args"]["body"]


@pytest.mark.real_revision
def test_telemetry_verify_zero_rows_diagnosis_includes_kql_and_elapsed_time(tmp_path):
    rid = "2026-09"
    st = ReleaseState(
        release_id=rid,
        ccd="2026-09-09",
        timezone="America/Los_Angeles",
        owner_email="owner@example.test",
    )
    _active_phase(st, "build_verify")
    _mark_prior_phases_done(st)
    for sid in ("checker_fired", "orchestrator_health", "mrwp_ecs", "mrwp_local"):
        st.set_step("build_verify", sid, StepState(status="done"))
    st.set_step(
        "build_verify",
        "auth_ecs",
        StepState(
            status="done",
            completed_at=datetime(2026, 9, 10, 10, 15, tzinfo=LA).astimezone(timezone.utc).isoformat(),
            data={"apk_version": "6.2609.1234"},
        ),
    )
    st.set_step(
        "build_verify",
        "telemetry_verify",
        StepState(
            status="blocked",
            note="0 telemetry rows for Authenticator 6.2609.1234 over 30d.",
            data={"version": "6.2609.1234", "rows": 0},
        ),
    )
    C.save_state(st, str(tmp_path), rid)

    _, orch = C.load_orch(str(tmp_path), rid, CONFIG, datetime(2026, 9, 10, 11, 0, tzinfo=LA))
    ev = DIAG.collect_step_evidence(
        orch, str(tmp_path), CONFIG, "build_verify", "telemetry_verify", fetch_live_logs=False
    )
    assert ev["telemetry"]["minutes_since_auth_ecs"] == 45
    assert "loadaccountsoperations" in ev["telemetry"]["diagnostic_kql"]
    assert "kusto-analyst" in ev["skill_hints"]["recommended_skills"]
    assert "(45m elapsed since `auth_ecs` completed)" in ev["deterministic_brief"]["headline"]


@pytest.mark.real_revision
def test_mrwp_blocked_with_empty_data_resolves_build_from_links_follows_child_pipeline_and_rejects_parrot(
    tmp_path, monkeypatch, capsys
):
    """Exact regression test for live 2026-11 MRWP 1725622/1725623:
    1. `mrwp_ecs` blocks with `data={}` and `run_id` ONLY in `links` + `note`.
    2. `diagnose` resolves `build_id=1725622`, inspects parent `/timeline`, follows child build
       `#1725630` queued by `queue-build.ps1`, and loads `build-and-publish-utilities.yml` from disk.
    3. `record-diagnosis` REJECTS shallow parroted summaries (`... is blocked` / `15 stages never ran`).
    4. When no timeline/log signal is available (offline), no redundant LOW-confidence parrot card is rendered.
    5. When real triage is present, the CTA email & markdown condense the 15-stage wall of text and extract
       clean clickable `[Recovery TSG]` / `[Escalate (Teams)]` links with `<br>` separation.
    """
    rid = "2026-11"
    st = ReleaseState(
        release_id=rid,
        ccd="2026-11-19",
        timezone="America/Los_Angeles",
        owner_email="pedroro@microsoft.com",
    )
    _active_phase(st, "build_verify")
    _mark_prior_phases_done(st)
    st.set_step("build_verify", "checker_fired", StepState(status="done"))
    st.set_step("build_verify", "orchestrator_health", StepState(status="done"))
    mrwp_note = (
        "MRWP ECS run 1725622 did NOT run to completion — 15 stage(s) never ran "
        "(pending/skipped/canceled): Instrumented Tests, AADAuthenticator, Promote published packages, "
        "Authenticator Broker Apk Generation, Company Portal Broker Apk Generation. "
        "A stage that never ran means the pipeline aborted partway.\n"
        "→ Each failed stage's output describes the root cause + corrective action. Follow it, then click "
        "Retry on the failed stage. Recovery TSG: https://eng.ms/docs/recovery-tsg . "
        "If unresolved within 2h, escalate: https://teams.microsoft.com/l/chat/19:core@thread.v2/conversations"
    )
    st.set_step(
        "build_verify",
        "mrwp_ecs",
        StepState(
            status="blocked",
            note=mrwp_note,
            links=[{"name": "MRWP ECS run", "url": "https://identitydivision.visualstudio.com/Engineering/_build/results?buildId=1725622"}],
            data={},  # `data` is empty on incomplete MRWP!
        ),
    )
    st.set_step(
        "build_verify",
        "mrwp_local",
        StepState(
            status="blocked",
            note=mrwp_note.replace("ECS run 1725622", "Local run 1725623"),
            links=[{"name": "MRWP Local run", "url": "https://identitydivision.visualstudio.com/Engineering/_build/results?buildId=1725623"}],
            data={},
        ),
    )
    C.save_state(st, str(tmp_path), rid)

    # Offline check: when timeline is not fetched, `effective_diagnosis_for_step` returns `None` (never a LOW-confidence parrot!).
    _, orch_offline = C.load_orch(str(tmp_path), rid, CONFIG, datetime(2026, 11, 20, 9, 0, tzinfo=LA))
    assert DIAG.effective_diagnosis_for_step(
        orch_offline, str(tmp_path), CONFIG, "build_verify", "mrwp_ecs", fetch_live_logs=False
    ) is None

    # Mock parent build `1725622` -> stage `Utility Libraries` queues child build `1725630` via `queue-build.ps1` -> child fails compiling `LabApiUtilities`!
    def fake_timeline(org, project, bid, timeout=45):
        if int(bid) == 1725622:
            return (True, [
                {"id": "s0", "type": "Stage", "name": "Add flight tag", "order": 1, "state": "completed", "result": "succeeded"},
                {"id": "s1", "type": "Stage", "name": "Utility Libraries", "identifier": "publishCommonUtilities", "order": 2, "state": "completed", "result": "failed"},
                {"id": "s2", "type": "Stage", "name": "Instrumented Tests", "order": 3, "state": "completed", "result": "skipped"},
                {"id": "j1", "parentId": "s1", "type": "Job", "name": "Update Testing libraries"},
                {"id": "t1", "parentId": "j1", "type": "Task", "name": "Queue and wait for utility libraries", "order": 2, "result": "failed", "log": {"id": 9},
                 "issues": [{"message": "Build https://identitydivision.visualstudio.com//Engineering/_build/results?buildId=1725630 did not complete successfully, BuildResult: failed."}]},
            ], "")
        if int(bid) == 1725630:
            return (True, [
                {"id": "cs1", "type": "Stage", "name": "Build and Publish LabApiUtilities", "order": 1, "state": "completed", "result": "failed"},
                {"id": "cj1", "parentId": "cs1", "type": "Job", "name": "PublishJob"},
                {"id": "ct1", "parentId": "cj1", "type": "Task", "name": "Gradle publish", "order": 4, "result": "failed", "log": {"id": 22},
                 "issues": [{"message": "Execution failed for task ':LabApiUtilities:publishMavenPublicationToVstsRepository': 403 Forbidden"}]},
            ], "")
        return (False, None, "unexpected build")

    def fake_log(url, timeout=45):
        if "/builds/1725622/logs/9" in url:
            return (True, "Build is queued: https://identitydivision.visualstudio.com//Engineering/_build/results?buildId=1725630\n##[error]Build https://identitydivision.visualstudio.com//Engineering/_build/results?buildId=1725630 did not complete successfully, BuildResult: failed.\n", "")
        if "/builds/1725630/logs/22" in url:
            return (True, "##[error]Execution failed for task ':LabApiUtilities:publishMavenPublicationToVstsRepository': status code 403 Forbidden from Azure Artifacts feed\n", "")
        return (False, "", "no log")

    monkeypatch.setattr(P, "get_timeline", fake_timeline)
    monkeypatch.setattr(P, "_ado_rest_get_text", fake_log)

    ev = DIAG.collect_step_evidence(
        orch_offline, str(tmp_path), CONFIG, "build_verify", "mrwp_ecs", fetch_live_logs=True
    )
    assert len(ev["builds"]) == 1 and ev["builds"][0]["build_id"] == 1725622
    assert len(ev["builds"][0]["child_builds"]) == 1
    assert ev["builds"][0]["child_builds"][0]["build_id"] == 1725630
    assert "AuthClientAndroidPipelines/templates/build/utilities/build-and-publish-utilities.yml" in ev["matched_yaml_files"]
    assert "AuthClientAndroidPipelines/templates/build/utilities/build-and-publish-utilities.yml" in ev["matched_yaml_snippets"]
    assert ev["sibling_context"]["sibling_step"] == "build_verify.mrwp_local"
    assert "child build #1725630" in ev["deterministic_brief"]["headline"]
    assert "403 Forbidden" in ev["deterministic_brief"]["root_cause"]

    # Parroted AI diagnosis MUST be rejected!
    with pytest.raises(ValueError, match="Rejected redundant/parroted AI diagnosis"):
        DIAG.record_step_diagnosis(
            str(tmp_path),
            rid,
            CONFIG,
            phase_id="build_verify",
            step_id="mrwp_ecs",
            signature=ev["failure_signature"],
            headline="Verify MRWP (ECS) ran to completion + tests is blocked",
            root_cause="MRWP ECS run 1725622 aborted before 15 downstream stages ran.",
        )

    # Real deep AI diagnosis succeeds and renders cleanly without wall-of-text duplication!
    rec_res = DIAG.record_step_diagnosis(
        str(tmp_path),
        rid,
        CONFIG,
        phase_id="build_verify",
        step_id="mrwp_ecs",
        signature=ev["failure_signature"],
        headline="Stage 'Utility Libraries' failed in child build #1725630 (`Gradle publish` 403 Forbidden)",
        root_cause="Child utility pipeline #1725630 (definition 1464) returned HTTP 403 publishing `LabApiUtilities` to Azure Artifacts.",
        confidence="high",
        evidence_bullets=["Child build #1725630 task `Gradle publish`: 403 Forbidden on `:LabApiUtilities:publishMavenPublicationToVstsRepository`"],
        recommended_actions=["Verify feed write permissions for pipeline #1464, then click 'Retry stage' on `Utility Libraries` in both #1725622 and #1725623."],
        links=ev["deterministic_brief"]["links"],
    )
    st_after, orch_after = C.load_orch(str(tmp_path), rid, CONFIG, datetime(2026, 11, 20, 9, 0, tzinfo=LA))
    waiting = D.classify_waiting(
        orch_after, datetime(2026, 11, 20, 17, 0, tzinfo=timezone.utc), runs_root=str(tmp_path), config_path=CONFIG
    )
    snap = D.capture_snapshot(orch_after)
    _, md_cta, html_cta = D.render_cta_messages(
        st_after, snap, [], D._actionable_waiting_items(waiting), {"level": "normal", "unattended_business_hours": 0.5, "external_cutoff": None}
    )
    # 15-stage list is compacted on the diagnosed item, links are clean, and `<br>` separates the triage card!
    assert "15 stage(s) never ran (pending/skipped/canceled) — pipeline aborted partway." in md_cta
    assert "[Recovery TSG](https://eng.ms/docs/recovery-tsg)" in md_cta
    assert "<br><div" in html_cta
    assert "child build #1725630" in html_cta


@pytest.mark.real_revision
def test_blocked_mrwp_auto_rechecks_through_inflight_to_done_when_retried_in_ado(
    tmp_path, monkeypatch
):
    """Verify declarative `RECHECK_WHEN_BLOCKED`:
    1. `mrwp_ecs` & `mrwp_local` start `blocked` (aborted stages).
    2. Owner clicks 'Retry stage' in ADO -> next `run_drain` automatically transitions
       both from `blocked -> in_flight` (quieting blocked CTAs while ADO runs).
    3. ADO runs finish -> next `run_drain` transitions both `in_flight -> done` automatically!
    """
    from orchestrator import environment as _mocks_mod
    from tests._mrwp_evidence import PROD, snapshot

    rid = "2026-11"
    st = ReleaseState(
        release_id=rid,
        ccd="2026-11-19",
        timezone="America/Los_Angeles",
        owner_email="pedroro@microsoft.com",
    )
    _active_phase(st, "build_verify")
    _mark_prior_phases_done(st)
    st.set_step("build_verify", "checker_fired", StepState(status="done"))
    st.set_step("build_verify", "orchestrator_health", StepState(status="done"))
    st.set_step("build_verify", "mrwp_ecs", StepState(status="blocked", note="MRWP ECS aborted"))
    st.set_step("build_verify", "mrwp_local", StepState(status="blocked", note="MRWP Local aborted"))
    C.save_state(st, str(tmp_path), rid)

    # Tick 1: ADO builds are now `inProgress` after owner clicked 'Retry stage' in ADO!
    monkeypatch.setattr(_mocks_mod, "load_step_defaults", lambda *a, **k: {
        "build_verify.mrwp_ecs": {"mrwp_id": "1725622", "build_status": "inProgress"},
        "build_verify.mrwp_local": {"mrwp_id": "1725623", "build_status": "inProgress"},
    })
    d1 = D.run_drain(str(tmp_path), rid, CONFIG, now=datetime(2026, 11, 20, 11, 0, tzinfo=LA))
    assert d1["waiting"]["blocked_count"] == 0
    assert d1["waiting"]["in_flight_count"] == 2
    assert {s["step"]: s["to_status"] for s in d1["executed_steps"]} == {
        "build_verify.mrwp_ecs": "in_flight",
        "build_verify.mrwp_local": "in_flight",
    }

    # Tick 2: Retried ADO builds complete -> both auto-transition `in_flight -> done`!
    ecs_done = snapshot("1725622", {PROD: [("test_1_Pass", "Passed")]})
    local_done = snapshot("1725623", {PROD: [("test_1_Pass", "Passed")]})
    monkeypatch.setattr(_mocks_mod, "load_step_defaults", lambda *a, **k: {
        "build_verify.mrwp_ecs": {
            "mrwp_id": "1725622",
            "rc": 1,
            "build_status": "completed",
            "stages": [{"name": "Build", "state": "completed", "result": "succeeded"}],
            "tests": ecs_done["tests"],
        },
        "build_verify.mrwp_local": {
            "mrwp_id": "1725623",
            "rc": 1,
            "build_status": "completed",
            "stages": [{"name": "Build", "state": "completed", "result": "succeeded"}],
            "tests": local_done["tests"],
        },
        "build_verify.auth_ecs": {
            "auth_build": {"build_id": 900010, "rc": 1, "status": "inProgress", "result": None},
        },
    })
    d2 = D.run_drain(str(tmp_path), rid, CONFIG, now=datetime(2026, 11, 20, 13, 0, tzinfo=LA))
    st_final = C.load_state(str(tmp_path), rid)
    assert st_final.get_step("build_verify", "mrwp_ecs").status == "done"
    assert st_final.get_step("build_verify", "mrwp_local").status == "done"
    # And downstream `auth_ecs` immediately unlocked and ran in the SAME drain pass!
    assert st_final.get_step("build_verify", "auth_ecs").status == "in_flight"


@pytest.mark.real_revision
def test_mixed_transient_and_deterministic_mrwp_failures_produce_parity_safe_rc2_plan_and_retrigger_rc(
    tmp_path, monkeypatch, capsys
):
    """Exact regression for 2026-12 MRWP ECS (#1733008 transient git init -1073741502) +
    MRWP Local (#1733009 deterministic missing INTUNE_MAM_SDK_DIR):
      1. Classifies ECS as `transient_infra` and Local as `deterministic_blocker`.
      2. Advises resolving Local's deterministic blocker FIRST, investigating ECS flakiness,
         and re-running `RC2` across BOTH ECS and Local via `retrigger-rc` to preserve strict
         RC-number parity (never queuing a single-leg MRWP run or repairing `D:\\a\\1\\s`).
      3. `retrigger-rc` previews `RC1 -> RC2`, blocks premature `--confirm` while deterministic
         sibling blockers are unacknowledged, and on `--acknowledge-sibling-blockers --confirm`
         sends `PATCH .../stages/TriggerRC` (`forceRetryAllJobs=true`) and transitions
         `orchestrator_health` into `in_flight` even with `attempt=1` + `attempt=2` timeline records.
    """
    from orchestrator import environment as _mocks_mod
    from orchestrator.dispatch import decorate_handoff_contract

    monkeypatch.setattr(_mocks_mod, "load_step_defaults", lambda *a, **k: {})
    rid = "2026-12"
    st = ReleaseState(
        release_id=rid,
        ccd="2026-12-01",
        timezone="America/Los_Angeles",
        owner_email="pedroro@microsoft.com",
    )
    _active_phase(st, "build_verify")
    _mark_prior_phases_done(st)
    st.pipeline_runs = {
        "checker": {"run_id": "1732997", "orchestrator_run_id": "1733001"},
        "orchestrator": {"run_id": "1733001", "parked": True},
    }
    st.versions = {"common": "0.045.3324", "msal": "0.045.3324", "broker": "0.045.3324", "authenticator": "release/2026/12/02"}
    st.set_step("build_verify", "checker_fired", StepState(status="done"))
    st.set_step("build_verify", "orchestrator_health", StepState(status="done"))
    st.set_step(
        "build_verify",
        "mrwp_ecs",
        StepState(
            status="blocked",
            note="MRWP ECS run 1733008 did NOT run to completion — 19 stage(s) never ran.",
            links=[{"name": "MRWP ECS run", "url": "https://identitydivision.visualstudio.com/Engineering/_build/results?buildId=1733008"}],
        ),
    )
    st.set_step(
        "build_verify",
        "mrwp_local",
        StepState(
            status="blocked",
            note="MRWP Local run 1733009 did NOT run to completion — 5 stage(s) never ran.",
            links=[{"name": "MRWP Local run", "url": "https://identitydivision.visualstudio.com/Engineering/_build/results?buildId=1733009"}],
            data={
                "ai_diagnosis": {
                    "signature": "sha256:local123",
                    "source": "ai",
                    "confidence": "high",
                    "failure_nature": "deterministic_blocker",
                    "headline": "MRWP Local #1733009 failed via child build #194146014 due to missing Intune MAM SDK",
                    "root_cause": "Internal MAM SDK build 191245932 is required. Set intune_mam_sdk_dir or INTUNE_MAM_SDK_DIR.",
                    "evidence": ["Missing INTUNE_MAM_SDK_DIR in Assemble NGMS Authenticator"],
                    "recommended_actions": ["Configure INTUNE_MAM_SDK_DIR before re-running RC."],
                    "links": [],
                }
            },
        ),
    )
    C.save_state(st, str(tmp_path), rid)

    orch_stage_attempt = {"retried": False}

    def fake_timeline(org, project, bid, timeout=45):
        bid = int(bid)
        if bid == 1733008:
            return (True, [
                {"id": "s1", "type": "Stage", "name": "Utility Libraries", "order": 1, "state": "completed", "result": "failed"},
                {"id": "j1", "parentId": "s1", "type": "Job", "name": "Update Testing libraries"},
                {"id": "t1", "parentId": "j1", "type": "Task", "name": "Queue and wait for utility libraries", "order": 1, "result": "failed", "log": {"id": 5},
                 "issues": [{"message": "Build https://identitydivision.visualstudio.com/Engineering/_build/results?buildId=1733013 failed."}]},
            ], "")
        if bid == 1733013:
            return (True, [
                {"id": "cs1", "type": "Stage", "name": "Build Utilities", "order": 1, "state": "completed", "result": "failed"},
                {"id": "cj1", "parentId": "cs1", "type": "Job", "name": "Build"},
                {"id": "ct1", "parentId": "cj1", "type": "Task", "name": "Checkout common", "order": 1, "result": "failed", "log": {"id": 2},
                 "issues": [{"message": "Unable to use git.exe init repository under D:\\a\\1\\s, git init failed with exit code -1073741502"}]},
            ], "")
        if bid == 1733001:
            recs = [
                {"id": "os1", "type": "Stage", "identifier": "ValidateBranchesAndVersions", "name": "Validate Branch and Versions availability", "order": 1, "state": "completed", "result": "succeeded", "attempt": 1},
                {"id": "os2", "type": "Stage", "identifier": "BranchSetup", "name": "Create Release Branches", "order": 2, "state": "completed", "result": "succeeded", "attempt": 1},
                {"id": "os3", "type": "Stage", "identifier": "TriggerRC", "name": "Trigger RC Testing", "order": 3, "state": "completed", "result": "succeeded", "attempt": 1},
                {"id": "os4", "type": "Stage", "identifier": "RemoveRCTags", "name": "Remove RC Tags", "order": 4, "state": "pending", "result": None, "attempt": 1},
            ]
            if orch_stage_attempt["retried"]:
                # Live ADO keeps attempt=1 and appends attempt=2 inProgress!
                recs.append({"id": "os3-a2", "type": "Stage", "identifier": "TriggerRC", "name": "Trigger RC Testing", "order": 3, "state": "inProgress", "result": None, "attempt": 2})
            return (True, recs, "")
        return (False, None, f"unexpected build {bid}")

    monkeypatch.setattr(P, "get_timeline", fake_timeline)
    monkeypatch.setattr(
        P,
        "_ado_rest_get_text",
        lambda url, timeout=45: (
            (True, "Build is queued: https://identitydivision.visualstudio.com/Engineering/_build/results?buildId=1733013\n", "")
            if "/builds/1733008/" in url
            else (True, "##[error]Unable to use git.exe init repository under D:\\a\\1\\s, git init failed with exit code -1073741502\n", "")
        ),
    )
    monkeypatch.setattr(
        P,
        "find_orchestrator_run",
        lambda org, project, def_id, month, timeout=90, **kw: (
            True,
            {
                "id": 1733001,
                "status": "inProgress",
                "tags": [
                    "RC1",
                    "NextCommonVersion=0.045.3324",
                    "NextMsalVersion=0.045.3324",
                    "NextBrokerVersion=0.045.3324",
                    "AuthenticatorBranch=release-2026-12-01",
                    "RC1-ECS=1733008",
                    "RC1-Local=1733009",
                ],
            },
            "",
        ),
    )

    _, orch = C.load_orch(str(tmp_path), rid, CONFIG, datetime(2026, 12, 2, 17, 0, tzinfo=LA))
    ev_ecs = DIAG.collect_step_evidence(orch, str(tmp_path), CONFIG, "build_verify", "mrwp_ecs", fetch_live_logs=True)
    det = ev_ecs["deterministic_brief"]
    assert det["failure_nature"] == "transient_infra"
    assert ev_ecs["sibling_context"]["has_deterministic_sibling_blocker"] is True
    joined_actions = " ".join(det["recommended_actions"])
    assert "ephemeral" in joined_actions
    assert "Retry stage" in joined_actions
    assert "Verify MRWP (Local)" in joined_actions and "FIRST before re-running RC" in joined_actions
    assert "Trigger RC Testing" in joined_actions
    assert "retrigger-rc" not in joined_actions
    assert "RC2-ECS" in joined_actions and "RC2-Local" in joined_actions

    # Record ECS AI diagnosis and verify CTA + `/release-agent status` + `owner_prompt` render parity guidance!
    DIAG.record_step_diagnosis(
        str(tmp_path),
        rid,
        CONFIG,
        phase_id="build_verify",
        step_id="mrwp_ecs",
        signature=ev_ecs["failure_signature"],
        headline="MRWP ECS #1733008 failed due to transient 1ES git init error in child build #1733013",
        root_cause="Child build #1733013 failed with git init exit code -1073741502 on hosted VM.",
        confidence="high",
        evidence_bullets=["Unable to use git.exe init repository under D:\\a\\1\\s"],
        recommended_actions=det["recommended_actions"],
    )
    st2, orch2 = C.load_orch(str(tmp_path), rid, CONFIG, datetime(2026, 12, 2, 17, 5, tzinfo=LA))
    waiting = D.classify_waiting(
        orch2, datetime(2026, 12, 3, 1, 5, tzinfo=timezone.utc), runs_root=str(tmp_path), config_path=CONFIG
    )
    _, md_cta, html_cta = D.render_cta_messages(
        st2, D.capture_snapshot(orch2), [], D._actionable_waiting_items(waiting),
        {"level": "normal", "unattended_business_hours": 0.5, "external_cutoff": None},
    )
    assert "Coordinated RC Recovery & Parity Guidance (RC1 -> RC2)" in md_cta
    assert "Resolve outstanding issue(s) first (Verify MRWP (Local)" in md_cta
    assert "NEVER queue a standalone single-leg MRWP" in md_cta
    assert "Coordinated RC Recovery &amp; Parity Guidance (RC1 -&gt; RC2)" in html_cta

    rep = decorate_handoff_contract(orch2.status_report())
    status_md = R.status_view(rep)
    assert "Coordinated RC Recovery & Parity Guidance (RC1 -> RC2)" in status_md
    op = rep["owner_prompt"]
    assert op["answers"][0]["action"] == "retrigger-rc"
    assert "RC2 (ECS + Local parity)" in op["answers"][0]["title"]
    # Because `mrwp_local` has an unresolved deterministic blocker, `Keep blocked` (index 4) is recommended first!
    assert op["recommendedIndex"] == 4

    # 1) `retrigger-rc` preview works read-only and warns about `mrwp_local`'s deterministic blocker.
    assert cli.main([
        "--config", CONFIG, "--runs-root", str(tmp_path),
        "retrigger-rc", "--release", rid, "--json",
    ]) == 0
    prev = json.loads(capsys.readouterr().out)
    assert prev["preview"] is True
    assert prev["current_rc"] == 1 and prev["next_rc"] == 2
    assert prev["unresolved_deterministic_blockers"] == ["build_verify.mrwp_local"]

    # 2) `--confirm` WITHOUT `--acknowledge-sibling-blockers` is refused to prevent burning RC2!
    assert cli.main([
        "--config", CONFIG, "--runs-root", str(tmp_path),
        "retrigger-rc", "--release", rid, "--reason", "Premature RC2", "--confirm", "--json",
    ]) == 1
    refused = json.loads(capsys.readouterr().out)
    assert "Refusing to trigger RC2" in refused["error"]

    # 3) `--confirm --acknowledge-sibling-blockers` retries `TriggerRC` (`forceRetryAllJobs=true`)
    #    and transitions `orchestrator_health` into `in_flight` cleanly across duplicate stage attempts!
    patch_calls = []

    def fake_send(url, method, body, timeout=60):
        patch_calls.append((url, method, body))
        orch_stage_attempt["retried"] = True
        return (True, {}, "")

    monkeypatch.setattr(P, "_ado_rest_send", fake_send)
    assert cli.main([
        "--config", CONFIG, "--runs-root", str(tmp_path),
        "retrigger-rc", "--release", rid,
        "--reason", "Local MAM SDK fixed; re-running RC2 after confirming ECS git init flake",
        "--acknowledge-sibling-blockers", "--confirm", "--json",
    ]) == 0
    trig = json.loads(capsys.readouterr().out)
    assert trig["triggered"] is True
    assert trig["previous_rc"] == 1 and trig["target_rc"] == 2
    assert trig["orchestrator_health_outcome"] == "waiting"
    assert len(patch_calls) == 1
    assert "/_apis/build/builds/1733001/stages/TriggerRC?api-version=7.1" in patch_calls[0][0]
    assert patch_calls[0][1] == "PATCH"
    assert patch_calls[0][2] == {"state": "retry", "forceRetryAllJobs": True}

    st_after_rc2 = C.load_state(str(tmp_path), rid)
    assert st_after_rc2.get_step("build_verify", "orchestrator_health").status == "in_flight"
    assert st_after_rc2.get_step("build_verify", "mrwp_ecs").status == "pending"
    assert st_after_rc2.get_step("build_verify", "mrwp_local").status == "pending"


def test_diagnosis_demotes_aria_consequence_stage_and_follows_cross_org_artifacttool_child(monkeypatch):
    from tools import pipelines as P

    def fake_timeline(org, project, bid, timeout=45):
        if bid == 1737140:
            return (True, [
                {"id": "s6", "type": "Stage", "identifier": "common4j", "name": "common4j", "order": 6, "state": "completed", "result": "failed"},
                {"id": "s7", "type": "Stage", "identifier": "broker4j", "name": "broker4j", "order": 7, "state": "completed", "result": "skipped"},
                {"id": "s23", "type": "Stage", "identifier": "validateAriaTraffic", "name": "Aria Telemetry Traffic Validation", "order": 23, "state": "completed", "result": "failed"},
                {"id": "j6", "parentId": "s6", "type": "Job", "name": "Build"},
                {"id": "j23", "parentId": "s23", "type": "Job", "name": "Validate"},
                {"id": "t23", "parentId": "j23", "type": "Task", "name": "Run Kusto Query", "order": 2, "result": "failed", "log": {"id": 490},
                 "issues": [{"type": "error", "message": "Script failed with exit code: 1"}]},
                {"id": "t6", "parentId": "j6", "type": "Task", "name": "Post-job: Checkout common to s", "order": 15, "result": "failed", "log": {"id": 478},
                 "issues": [{"type": "error", "message": "Value cannot be null. (Parameter 'gitVersion')"}]},
            ], "")
        if bid == 1737141:
            return (True, [
                {"id": "s17", "type": "Stage", "identifier": "oneauthTestAndBuild", "name": "OneAuthTestApp and Unit Tests", "order": 17, "state": "completed", "result": "failed"},
                {"id": "s18", "type": "Stage", "identifier": "preUiValidation", "name": "Pre-Ui Validation", "order": 18, "state": "completed", "result": "skipped"},
                {"id": "s22", "type": "Stage", "identifier": "validateAriaTraffic", "name": "Aria Telemetry Traffic Validation", "order": 22, "state": "completed", "result": "failed"},
                {"id": "j17", "parentId": "s17", "type": "Job", "name": "OneAuth"},
                {"id": "j22", "parentId": "s22", "type": "Job", "name": "Validate"},
                {"id": "t22", "parentId": "j22", "type": "Task", "name": "Run Kusto Query", "order": 2, "result": "failed", "log": {"id": 1689},
                 "issues": [{"type": "error", "message": "Script failed with exit code: 1"}]},
                {"id": "t17", "parentId": "j17", "type": "Task", "name": "Download OneAuth Artifact with AzureCLI", "order": 9, "result": "failed", "log": {"id": 1568},
                 "issues": [{"type": "error", "message": "Script failed with exit code: 1"}]},
            ], "")
        if bid == 62255918:
            return (True, [
                {"id": "cs1", "type": "Stage", "identifier": "Android", "name": "Android", "order": 1, "state": "completed", "result": "failed"},
                {"id": "cj1", "parentId": "cs1", "type": "Job", "name": "Build OneAuth Android"},
                {"id": "ct1", "parentId": "cj1", "type": "Task", "name": "Build OneAuth - Android x64 Release", "order": 4, "result": "failed", "log": {"id": 60},
                 "issues": [{"type": "error", "message": "subprocess.CalledProcessError: Command ['gradlew'] returned non-zero exit status 1."}]},
            ], "")
        return (False, None, f"unexpected {bid}")

    def fake_log(url, timeout=45):
        if "/builds/1737141/logs/1568" in url:
            return (
                True,
                "Downloading artifact from build id 62255918\n"
                "ERROR: The specified artfifact name was not found.\n"
                "ERROR: Process ['artifacttool', 'pipelineartifact', 'download', '--service', 'https://office.visualstudio.com/', '--project', 'OneAuth', '--pipeline-id', '62255918'] exited with return code 21\n",
                "",
            )
        if "/builds/62255918/logs/60" in url:
            return (
                True,
                "> Task :checkReleaseAarMetadata FAILED\n"
                "Execution failed for task ':checkReleaseAarMetadata'.\n"
                "Received status code 400 from server: Bad Request - Package com.microsoft.identity:common has more than the supported number of non-deleted versions (5000 versions).\n",
                "",
            )
        return (True, "##[error]Value cannot be null. (Parameter 'gitVersion')\n", "")

    monkeypatch.setattr(P, "get_timeline", fake_timeline)
    monkeypatch.setattr(P, "_ado_rest_get_text", fake_log)

    # 1. ECS #1737140: common4j must win over Aria Telemetry Traffic Validation
    b_ecs = DIAG.collect_pipeline_timeline_evidence(
        {"label": "MRWP ECS run", "pipeline_key": "mrwp", "org": "https://identitydivision.visualstudio.com",
         "project": "Engineering", "build_id": 1737140, "build_url": "https://identitydivision.visualstudio.com/Engineering/_build/results?buildId=1737140"},
        fetch_live_logs=True,
    )
    assert [s["name"] for s in b_ecs["root_failed_stages"]] == ["common4j"]
    assert [s["name"] for s in b_ecs["consequence_failed_stages"]] == ["Aria Telemetry Traffic Validation"]
    assert b_ecs["failed_tasks"][0]["stage_name"] == "common4j"

    # 2. Local #1737141: OneAuthTestApp must win, follow cross-org OneAuth #62255918, and extract 5000-version limit
    b_loc = DIAG.collect_pipeline_timeline_evidence(
        {"label": "MRWP Local run", "pipeline_key": "mrwp", "org": "https://identitydivision.visualstudio.com",
         "project": "Engineering", "build_id": 1737141, "build_url": "https://identitydivision.visualstudio.com/Engineering/_build/results?buildId=1737141"},
        fetch_live_logs=True,
    )
    assert [s["name"] for s in b_loc["root_failed_stages"]] == ["OneAuthTestApp and Unit Tests"]
    assert len(b_loc["child_builds"]) == 1
    assert b_loc["child_builds"][0]["build_id"] == 62255918
    assert b_loc["child_builds"][0]["project"] == "OneAuth"
    det_loc = DIAG.build_deterministic_brief({
        "release": "2026-12-07",
        "step": "build_verify.mrwp_local",
        "step_name": "Verify MRWP (Local)",
        "diagnosis_kind": "pipeline_failure",
        "builds": [b_loc],
    })
    assert det_loc["failure_nature"] == "deterministic_blocker"
    assert "62255918" in det_loc["headline"]
    assert "5000 versions" in det_loc["root_cause"]
    assert "Aria Telemetry Traffic Validation" in " ".join(det_loc["evidence"])
    loc_actions = " ".join(det_loc["recommended_actions"])
    assert "AndroidADAL" in loc_actions and "Retry stage" in loc_actions
    assert "retrigger-rc" not in loc_actions

    # 3. Late-stage Gradle exit code -1 in Generate Test Apps -> transient_infra + Retry stage FIRST, zero CLI jargon
    det_gradle = DIAG.build_deterministic_brief({
        "release": "2026-12-07",
        "step": "build_verify.mrwp_ecs",
        "step_name": "Verify MRWP (ECS)",
        "diagnosis_kind": "pipeline_failure",
        "rc_context": {"current_rc": 2, "next_rc": 3, "orchestrator_run_id": "1737120"},
        "builds": [{
            "label": "MRWP ECS",
            "build_id": 1737768,
            "build_url": "https://identitydivision.visualstudio.com/Engineering/_build/results?buildId=1737768",
            "succeeded_stages": ["common4j", "broker4j"],
            "failed_tasks": [{
                "stage_name": "Generate Test Apps",
                "task_name": "Assemble adalTestApp",
                "issues": ["Gradle execution for task(s) adalTestApp:clean, adalTestApp:assembleDistDebug failed with exit code -1."],
                "log_excerpt": ["Gradle execution for task(s) adalTestApp:clean failed with exit code -1."],
            }],
        }],
    })
    assert det_gradle["failure_nature"] == "transient_infra"
    assert "Try a simple retry first" in det_gradle["recommended_actions"][0]
    assert "Retry stage" in det_gradle["recommended_actions"][0]
    assert "retrigger-rc" not in " ".join(det_gradle["recommended_actions"])
    assert "python -m" not in " ".join(det_gradle["recommended_actions"])





