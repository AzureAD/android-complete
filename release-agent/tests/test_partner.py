# Copyright (c) Microsoft Corporation. All rights reserved.
"""Phase 7 (`partner`) Partner Stores DAG, nGMS verifier, Teams Devices post & closing notice tests."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import yaml

from orchestrator.outcomes import Blocked, Done, InProgress, NeedsSkill
from orchestrator.state import ReleaseState, StepState
from orchestrator.workflow import normalize_workflow_config
from steps.partner import final_notice, ngms, teams_dev
from tests._context import context
from tests._harness import CONFIG
from tools import pipelines as P

COMMIT = "0123456789abcdef0123456789abcdef01234567"
BUILD_URL = "https://msazure.visualstudio.com/One/_build/results?buildId=397224001&view=results"


def _state():
    st = ReleaseState(
        release_id="2026-12-07",
        target_month="2026-12",
        owner_email="owner@microsoft.com",
        owner_name="Release Owner",
        timezone="America/Los_Angeles",
    )
    st.versions = {"authenticator": "release/2026/12/08", "broker": "16.8.0"}
    st.pipeline_runs = {
        "final_auth": {
            "authenticator_build_id": "190967730",
            "authenticator_version": "6.2611.7583",
            "authenticator_commit": COMMIT,
            "release_pipeline_run_id": "397224001",
            "release_pipeline_run_url": BUILD_URL,
        },
    }
    st.set_step("rollout_start", "wiki_payload", StepState(
        status="done",
        links=[{"name": "Payload Wiki", "url": "https://identitydivision.visualstudio.com/IdentityWiki/_wiki/59148"}],
    ))
    st.set_step("monitor", "prod_100_play_store", StepState(
        status="done",
        completed_at="2026-12-18T18:00:00+00:00",
        links=[{"name": "100% Production - Play Store run", "url": BUILD_URL}],
    ))
    return st


def _ngms_run(*, state="completed", result="succeeded"):
    return {
        "build_id": 397224001,
        "build_number": "20261218.1",
        "source_branch": "refs/heads/release/2026/12/08",
        "source_version": COMMIT,
        "status": "completed" if state == "completed" else "inProgress",
        "result": result,
        "stage_name": P.AUTH_NGMS_STAGE_NAME,
        "stage_ref": P.AUTH_NGMS_STAGE_ID,
        "stage_id": "stage-Publish_To_nGMS",
        "stage_state": state,
        "stage_result": result,
        "stage_finish_time": "2026-12-18T18:30:00Z" if state == "completed" else None,
        "match_basis": "build_id",
        "url": BUILD_URL,
    }


def test_partner_dag_and_cleanup_wiring():
    wf = normalize_workflow_config(yaml.safe_load(Path(CONFIG).read_text(encoding="utf-8")))
    partner = next(p for p in wf["phases"] if p["id"] == "partner")
    deps = {s["id"]: list(s.get("depends_on") or []) for s in partner["steps"]}
    assert list(deps.keys()) == ["china", "samsung", "ngms", "teams_dev", "approvals", "final_notice"]
    assert "review_times" not in deps
    assert deps["ngms"] == ["monitor.bake_prod_100"]
    assert deps["teams_dev"] == ["ngms"]
    assert deps["approvals"] == ["china", "samsung", "ngms", "teams_dev"]
    assert deps["final_notice"] == ["approvals"]

    cleanup = next(p for p in wf["phases"] if p["id"] == "cleanup")
    rm = next(s for s in cleanup["steps"] if s["id"] == "remove_local_autostart")
    assert rm["depends_on"] == ["partner.final_notice"]


def test_ngms_semver_and_aosp_feed_checker():
    assert P.normalize_ngms_semver("6.2611.7583") == "6.2611.7583"
    assert P.normalize_ngms_semver("6.0801.0042") == "6.801.42"

    ok, info, _ = P.check_aosp_ngms_package(
        "6.0801.0042",
        rest_get=lambda _u, _t: (
            True,
            {"value": [{"name": "com.azure.authenticator", "versions": [{"version": "6.801.42"}, {"version": "6.701.10"}]}]},
            "",
        ),
    )
    assert ok and info["published"] is True and info["semver"] == "6.801.42"


def test_partner_ngms_step_lifecycle():
    st = _state()
    # Stage running -> InProgress
    running = ngms.build(context(st, inputs={"run": _ngms_run(state="inProgress", result=None)}))
    assert isinstance(running, InProgress) and running.poll_in_min == 10

    # Stage failed -> Blocked
    failed = ngms.build(context(st, inputs={"run": _ngms_run(state="completed", result="failed")}))
    assert isinstance(failed, Blocked)
    hint = ngms.remediation_hint("2026-12-07", failed.reason)
    assert hint is not None and "Publish_To_nGMS" in hint.headline

    # Stage succeeded, feed not indexed yet -> InProgress
    waiting_feed = ngms.build(context(st, inputs={
        "run": _ngms_run(),
        "feed": {"published": False, "semver": "6.2611.7583", "available_versions": ["6.2610.7000"]},
    }))
    assert isinstance(waiting_feed, InProgress) and waiting_feed.poll_in_min == 5

    # Stage succeeded + package published -> Done
    done = ngms.build(context(st, inputs={
        "run": _ngms_run(),
        "feed": {"published": True, "semver": "6.2611.7583", "feed_name": "AOSPManagement"},
    }))
    assert isinstance(done, Done)
    assert done.updates[0].values["feed_published"] is True
    assert done.updates[0].values["ngms_semver"] == "6.2611.7583"


def test_partner_teams_dev_routing_test_vs_prod(monkeypatch):
    st = _state()
    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "test")
    res_test = teams_dev.build(context(st))
    assert isinstance(res_test, NeedsSkill)
    assert res_test.tool == "workiq_send_chat_message"
    assert res_test.payload["chatId"] == "48:notes"
    assert "6.2611.7583" in res_test.payload["content"]
    assert "AOSPManagement" in res_test.payload["content"]

    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "prod")
    res_prod = teams_dev.build(context(st))
    assert isinstance(res_prod, NeedsSkill)
    assert res_prod.tool == "microsoft_teams-SendMessageToChannel"
    assert res_prod.payload["teamId"] == "7b7c97d7-b302-4261-9f40-db48a1be4bfc"
    assert res_prod.payload["channelId"] == "19:1c4033319ad246399756e4ea90a726ca@thread.tacv2"
    assert "6.2611.7583" in res_prod.payload["subject"]


def test_partner_final_notice_composes_closing_email_and_routes_by_profile(monkeypatch):
    st = _state()
    for s in ("china", "samsung", "ngms", "teams_dev", "approvals"):
        st.set_step("partner", s, StepState(status="done"))

    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "test")
    res_t = final_notice.build(context(st, now=datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)))
    assert isinstance(res_t, NeedsSkill)
    assert res_t.tool == "workiq_send_email"
    assert res_t.payload["to"] == ["owner@microsoft.com"]
    assert "cc" not in res_t.payload
    assert res_t.payload["subject"].startswith("[TEST] ")
    assert "Partner Stores Complete" in res_t.payload["subject"]
    assert "All Google Play and Partner Store releases are live." in res_t.payload["body"]

    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "prod")
    res_p = final_notice.build(context(st, now=datetime(2026, 12, 20, 18, 0, tzinfo=timezone.utc)))
    assert isinstance(res_p, NeedsSkill)
    assert res_p.payload["to"] == ["MAuthenticatorRel@microsoft.com"]
    assert res_p.payload["cc"] == ["windevxeng@microsoft.com"]
    assert not res_p.payload["subject"].startswith("[TEST]")


def test_partner_china_stage_apks_preview_and_owner_approved_email(tmp_path, monkeypatch, capsys):
    """Verify China APK staging + SHA-256 checksums, stage-only preview, hash-bound preview,
    owner-only execution (forbids --auto-approve), and test/prod CodeNGo routing."""
    import json
    from orchestrator import cli_common as C
    from orchestrator.cli import build_parser
    from orchestrator.commands import china_cmd
    from steps.partner import china
    from tests._harness import _active_step
    from tools import china_drop as CD

    monkeypatch.setenv("RELEASE_AGENT_DROPS_DIR", str(tmp_path / "drops"))

    # 1. Stage APKs using fake downloader + idempotent reuse on second call
    dl_calls = []
    def fake_dl(bid, dest_dir):
        dl_calls.append((bid, str(dest_dir)))
        dest_dir.mkdir(parents=True, exist_ok=True)
        for name in CD.EXPECTED_CHINA_APKS:
            (dest_dir / name).write_bytes(f"signed-{name}-{bid}".encode("utf-8"))
        return (True, "")

    s1 = CD.stage_china_apks("190967730", "6.2611.7583", release_date="2026-12-15", downloader=fake_dl)
    assert s1["ok"] is True and s1["downloaded"] is True and len(s1["apks"]) == 5
    assert Path(s1["checksums_file"]).is_file()
    s2 = CD.stage_china_apks("190967730", "6.2611.7583", release_date="2026-12-15", downloader=fake_dl)
    assert s2["ok"] is True and s2["downloaded"] is False and len(dl_calls) == 1

    # 2. Target routing: prod -> CodeNGo + CC msidappeng; test -> @owner only
    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "prod")
    to_p, cc_p, pfx_p, _, _ = china.resolve_china_email_targets(owner_email="owner@microsoft.com")
    assert to_p == ["jason@codengo.com", "ray@codengo.com", "jt@codengo.com"]
    assert cc_p == ["msidappeng@microsoft.com"] and pfx_p == ""

    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "test")
    to_t, cc_t, pfx_t, _, _ = china.resolve_china_email_targets(owner_email="owner@microsoft.com")
    assert to_t == ["owner@microsoft.com"] and cc_t == [] and pfx_t == "[TEST] "

    # 3. CLI preview (stage-only, then with share-url) & reject --auto-approve
    runs_root = str(tmp_path / "runs")
    st = _active_step(
        ReleaseState(release_id="china-test", owner_email="owner@microsoft.com", ccd="2026-12-07"),
        "partner", "china",
    )
    st.pipeline_runs = {"final_auth": {"authenticator_build_id": "190967730", "authenticator_version": "6.2611.7583"}}
    C.save_state(st, runs_root, "china-test")
    real_stage = CD.stage_china_apks
    monkeypatch.setattr(china_cmd.CD, "stage_china_apks", lambda bid, ver, **kw: real_stage(bid, ver, release_date="2026-12-15", downloader=fake_dl))

    parser = build_parser()
    args_stage = parser.parse_args(["--runs-root", runs_root, "send-china-store-email", "--release", "china-test"])
    assert args_stage.func(args_stage) == 0
    out_stage = json.loads(capsys.readouterr().out)
    assert out_stage["stage_only"] is True and len(out_stage["staged_drop"]["apks"]) == 5

    args_prev = parser.parse_args([
        "--runs-root", runs_root, "send-china-store-email", "--release", "china-test",
        "--share-url", "https://1drv.ms/f/c/example-link",
    ])
    assert args_prev.func(args_prev) == 0
    out_prev = json.loads(capsys.readouterr().out)
    assert out_prev["review_hash"].startswith("sha256:")
    assert out_prev["plan"]["operations"][0]["target"]["to"] == ["owner@microsoft.com"]

    args_auto = parser.parse_args([
        "--runs-root", runs_root, "send-china-store-email", "--release", "china-test",
        "--share-url", "https://1drv.ms/f/c/example-link", "--execute", "--auto-approve",
    ])
    assert args_auto.func(args_auto) == 1
    assert "auto-approval is forbidden" in json.loads(capsys.readouterr().out)["error"]

    # 4. Non-owner reviewer is rejected before authorization
    args_non_owner = parser.parse_args([
        "--runs-root", runs_root, "send-china-store-email", "--release", "china-test",
        "--share-url", "https://1drv.ms/f/c/example-link", "--execute",
        "--review-hash", out_prev["review_hash"], "--approved-by", "someone-else@microsoft.com",
    ])
    assert args_non_owner.func(args_non_owner) == 1
    assert "release owner" in json.loads(capsys.readouterr().out)["error"]

    # 5. Owner-approved --execute delivers email, persists valid schema (reloadable), and records done
    from orchestrator import delivery_runner as DR
    sent_calls = []
    monkeypatch.setattr(
        DR,
        "call_mcp_tool",
        lambda server, tool, payload, **_kw: (sent_calls.append((server, tool, payload)) or {"id": "mail-1"}),
    )
    args_exec = parser.parse_args([
        "--runs-root", runs_root, "send-china-store-email", "--release", "china-test",
        "--share-url", "https://1drv.ms/f/c/example-link", "--execute",
        "--review-hash", out_prev["review_hash"], "--approved-by", "owner@microsoft.com",
    ])
    assert args_exec.func(args_exec) == 0
    out_exec = json.loads(capsys.readouterr().out)
    assert out_exec["ok"] is True and out_exec["review_hash"] == out_prev["review_hash"]
    assert len(sent_calls) == 1 and sent_calls[0][0:2] == ("mail", "SendEmailWithAttachments")
    assert sent_calls[0][2]["to"] == ["owner@microsoft.com"]

    reloaded = C.load_state(runs_root, "china-test")
    rec = reloaded.get_step("partner", "china")
    assert rec.status == "done"
    assert rec.execution is None
    assert rec.data["share_url"] == "https://1drv.ms/f/c/example-link"
    assert rec.data["last_write_review"]["hash"] == out_prev["review_hash"]
    assert rec.data["last_write_review"]["approved_by"] == "owner@microsoft.com"
    assert rec.data["last_write_review"]["approved_at"]

    # 6. Transport failure settles execution as blocked (not stuck running)
    st_fail = _active_step(
        ReleaseState(release_id="china-fail", owner_email="owner@microsoft.com", ccd="2026-12-07"),
        "partner", "china",
    )
    st_fail.pipeline_runs = {"final_auth": {"authenticator_build_id": "190967730", "authenticator_version": "6.2611.7583"}}
    C.save_state(st_fail, runs_root, "china-fail")
    args_prev2 = parser.parse_args([
        "--runs-root", runs_root, "send-china-store-email", "--release", "china-fail",
        "--share-url", "https://1drv.ms/f/c/example-link",
    ])
    assert args_prev2.func(args_prev2) == 0
    prev2 = json.loads(capsys.readouterr().out)

    def _boom(*_a, **_kw):
        raise RuntimeError("SMTP transport error")

    monkeypatch.setattr(DR, "call_mcp_tool", _boom)
    args_fail = parser.parse_args([
        "--runs-root", runs_root, "send-china-store-email", "--release", "china-fail",
        "--share-url", "https://1drv.ms/f/c/example-link", "--execute",
        "--review-hash", prev2["review_hash"], "--approved-by", "owner@microsoft.com",
    ])
    assert args_fail.func(args_fail) == 1
    assert "Failed to send CodeNGo email" in json.loads(capsys.readouterr().out)["error"]
    reloaded_fail = C.load_state(runs_root, "china-fail")
    assert reloaded_fail.get_step("partner", "china").status == "blocked"

    # Untrusted share-url domain is rejected before staging/sending
    import pytest
    from orchestrator.commands import china_cmd
    with pytest.raises(ValueError, match="not an allowed Microsoft OneDrive"):
        china_cmd.validate_china_share_url("https://evil.example.com/apk-drop")
    assert china_cmd.validate_china_share_url("https://microsoft-my.sharepoint.com/:f:/g/personal/user/abc")
    assert china_cmd.validate_china_share_url("https://mystorage.blob.core.windows.net/drops/auth.zip?sv=2024")


def test_git_transport_environment_isolates_bearer_token_in_temp_include_file(monkeypatch):
    """`transport_environment` writes ADO extraheader into a temporary 0600 gitconfig file
    rather than exposing `AUTHORIZATION: bearer <token>` in child process env vars, and deletes it on exit."""
    import os
    from tools import git_review as G

    monkeypatch.setattr(G, "_ado_bearer_token", lambda: "super-secret-ado-jwt-token")
    cfg_path = None
    with G.transport_environment("https://msazure.visualstudio.com/One/_git/AD-MFA-phonefactor-phoneApp-android") as env:
        for val in env.values():
            assert "super-secret-ado-jwt-token" not in str(val)
        assert env.get("GIT_CONFIG_KEY_0") == "include.path"
        cfg_path = env.get("GIT_CONFIG_VALUE_0")
        assert cfg_path and os.path.isfile(cfg_path)
        with open(cfg_path, encoding="utf-8") as fh:
            txt = fh.read()
        assert "AUTHORIZATION: bearer super-secret-ado-jwt-token" in txt
    assert cfg_path and not os.path.exists(cfg_path)


def test_partner_attestation_steps_emit_needs_human_attest():
    from orchestrator.outcomes import NeedsHuman
    from steps.partner import approvals, samsung

    st = _state()
    for mod in (samsung, approvals):
        assert mod.KIND == "human_attest"
        out = mod.build(context(st))
        assert isinstance(out, NeedsHuman) and out.attest is True
        assert "6.2611.7583" in out.prompt
        assert mod.KNOWLEDGE.get("links") and mod.KNOWLEDGE.get("how")


def test_communications_audit_fixes_audience_halted_and_upcoming_projection(monkeypatch):
    from orchestrator import auth_rollout_email as ARE, board_view as BV, delivery as D
    from orchestrator.engine import Orchestrator

    # 1. classify_audience accurately categorizes auth-rollout, china, and bake-owner-alert
    assert D.classify_audience("auth-rollout:beta_100:abc:email", {"descriptor": {"channel": "email", "tool": "workiq_send_email"}}) == "partner_email"
    assert D.classify_audience("partner-china-email:2026-12:abc:email", {"descriptor": {"channel": "email", "tool": "workiq_send_email"}}) == "partner_email"
    assert D.classify_audience("bake-owner-alert:2026-12:bake_beta:sig:ep1:email", {"descriptor": {"channel": "email", "tool": "workiq_send_email"}}) == "owner_alert"

    # 2. state.halt produces a red [HALTED] banner & subject in auth_rollout_email.compose()
    st = _state()
    st.halt = {"reason": "Sev2 crash regression on 6.2611.7583", "at": "2026-12-16T00:00:00+00:00"}
    composed = ARE.compose(st, to=["MAuthenticatorRel@microsoft.com"], cc=["windevxeng@microsoft.com"])
    assert composed["subject"].startswith("[HALTED] Microsoft Authenticator Android")
    assert composed["model"]["tone"] == "hold"
    assert "HALTED" in composed["html"]

    # 3. board_view upcoming_step_notifications maps channels & audiences accurately
    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "prod")
    st2 = ReleaseState(release_id="2026-12", owner_email="owner@microsoft.com", ccd="2026-12-09")
    snap = BV.build_board_snapshot(Orchestrator(CONFIG, st2))
    by_key = {n["key"]: n for n in snap["drain_journal"]["upcoming_step_notifications"]}
    assert by_key["build_verify.rc_report_notify"]["channel"] == "Email"
    assert by_key["bug_bash.send_invite"]["channel"] == "Calendar"
    assert by_key["partner.final_notice"]["channel"] == "Email"
    assert by_key["partner.final_notice"]["audience"] == "Authenticator Rollout DL"
    assert by_key["partner.china"]["channel"] == "Email"
    assert by_key["partner.teams_dev"]["channel"] == "Teams"


def test_send_partner_update_now_routes_to_auth_halted_email_when_halted(tmp_path, monkeypatch):
    from orchestrator import cli_common as C, status_email as SE
    from tests._harness import _active_step

    runs_root = str(tmp_path / "runs")
    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "test")
    st = _active_step(
        ReleaseState(release_id="halt-mail", owner_email="owner@microsoft.com", ccd="2026-12-07"),
        "monitor", "bake_beta",
    )
    st.pipeline_runs = {"final_auth": {"authenticator_build_id": "190967730", "authenticator_version": "6.2611.7583"}}
    st.halt = {"reason": "Halted in Play Console due to crash spike", "at": "2026-12-16T00:00:00+00:00"}
    C.save_state(st, runs_root, "halt-mail")

    sent = []
    def fake_mcp(server, tool, args):
        sent.append((server, tool, args))
        return {"ok": True, "id": "halt-msg-1"}

    _, orch = C.load_orch(runs_root, "halt-mail", CONFIG, datetime(2026, 12, 16, 18, 0, tzinfo=timezone.utc))
    res = SE.send_partner_update_now(
        orch,
        runs_root=runs_root,
        config_path=CONFIG,
        owner_note="Investigating crash cluster",
        preview_only=False,
        mcp_caller=fake_mcp,
    )
    assert res["ok"] is True and len(sent) == 1
    assert "[HALTED]" in sent[0][2]["subject"]
    assert "6.2611.7583" in sent[0][2]["subject"]


def test_china_drop_sanitizes_traversal_rejects_empty_apks_and_cleans_staging(tmp_path):
    from tools import china_drop as CD

    root = tmp_path / "drops"

    # 1. Path traversal in release_date/version stays contained inside `root`
    def ok_dl(bid, dest_dir):
        for name in CD.EXPECTED_CHINA_APKS:
            (dest_dir / name).write_bytes(f"apk-{bid}-{name}".encode("utf-8"))
        return (True, "")

    res = CD.stage_china_apks(
        "190967730", "../../evil", release_date="../../2026-12-15", dest_root=root, downloader=ok_dl
    )
    assert res["ok"] is True
    assert Path(res["drop_dir"]).resolve().is_relative_to(root.resolve())
    assert ".." not in Path(res["drop_dir"]).name

    # 2. Zero-byte APK is rejected and temp staging directory is cleaned up without creating drop_dir
    def zero_byte_dl(_bid, dest_dir):
        for i, name in enumerate(CD.EXPECTED_CHINA_APKS):
            (dest_dir / name).write_bytes(b"" if i == 0 else b"signed-ok")
        return (True, "")

    bad = CD.stage_china_apks(
        "190967731", "6.2611.9999", release_date="2026-12-16", dest_root=root, downloader=zero_byte_dl
    )
    assert bad["ok"] is False
    assert CD.EXPECTED_CHINA_APKS[0] in bad["missing"]
    assert not Path(bad["drop_dir"]).exists()
    assert not list(root.glob(".staging_*"))




