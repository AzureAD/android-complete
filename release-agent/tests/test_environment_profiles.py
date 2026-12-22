"""End-to-end tests for the configuration-based environment profile system (`config/environment.yaml`)."""
from __future__ import annotations

import json
import os
from shutil import copyfile

import pytest

from orchestrator import cli, cli_common as C, environment as E, render
from orchestrator.state import ReleaseState, StepState
from steps.bug_bash import notify_native_auth, send_invite
from steps.ccd import final_reminder, pr_reminder
from steps.finalize import final_status_email, release_announcement
from steps.preflight import flight_reminder, notice
from steps.rollout_start import wiki_payload
from tests._context import context as _ctx, fresh_orchestrator
from tools import testplans as T


def test_committed_environment_yaml_defaults_to_safe_test_profile_without_cached_builds(monkeypatch):
    """Out-of-the-box repository default MUST be `test` so unconfigured clones never hit live DLs,
    and tracked `step_defaults` MUST be empty (`{}`) so test runs never reuse stale/cached builds."""
    monkeypatch.setattr(E, "load_step_defaults", E._real_load_step_defaults)
    monkeypatch.delenv("RELEASE_AGENT_PROFILE", raising=False)
    monkeypatch.setenv("RELEASE_AGENT_LOCAL_ENVIRONMENT_FILE", "")
    raw = E.load_raw_environment()
    assert raw["active_profile"] == "test"
    assert E.active_profile_name() == "test"
    assert raw["profiles"]["test"].get("step_defaults") == {}
    assert raw["profiles"]["prod"].get("step_defaults") == {}
    assert E.load_step_defaults() == {}


def test_test_vs_prod_profiles_route_all_communications_and_artifact_names(monkeypatch):
    st = ReleaseState(
        release_id="2026-11",
        ccd="2026-11-20",
        ccd_source="confirmed",
        owner_email="pedroro@microsoft.com",
        owner_name="Pedro Romero",
        timezone="America/Los_Angeles",
        versions={"common": "24.6.0", "msal": "8.4.2", "broker": "16.5.0"},
        pipeline_runs={
            "rcs": [{
                "rc": 1,
                "ecs": {"run_id": 1001},
                "local": {"run_id": 1002},
                "auth": {"build": {"run_id": 2001, "rc": 1}, "test": {"run_id": 2002}},
            }]
        },
    )
    st.set_step("bug_bash", "clone_plans_broker", StepState(status="done", data={"plan_id": 9001}))
    st.set_step("bug_bash", "clone_plans_auth", StepState(status="done", data={"suite_id": 9002}))

    # --- 1. TEST PROFILE ---
    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "test")
    orch_test = fresh_orchestrator(C.DEFAULT_CONFIG, st, step_defaults={})

    # Partner emails -> @owner + [TEST] subject prefix
    out_notice = notice.build(orch_test.context("preflight", "notice"))
    assert out_notice.payload["to"] == ["pedroro@microsoft.com"]
    assert out_notice.payload["subject"].startswith("[TEST] ")

    out_ccd_mail = final_reminder.build(orch_test.context("ccd", "final_reminder"))
    assert out_ccd_mail.payload["to"] == ["pedroro@microsoft.com"]
    assert out_ccd_mail.payload["subject"].startswith("[TEST] ")

    out_final_mail = final_status_email.build(
        orch_test.context("finalize", "final_status_email", inputs={"changelogs": {}})
    )
    assert out_final_mail.payload["to"] == ["pedroro@microsoft.com"]
    assert out_final_mail.payload["subject"].startswith("[TEST] ")

    # Calendar invite -> @owner + [TEST] subject prefix
    out_invite = send_invite.build(orch_test.context("bug_bash", "send_invite", inputs={"flags": "{}"}))
    assert out_invite.payload["attendees"] == ["pedroro@microsoft.com"]
    assert out_invite.payload["subject"] == "[TEST] November 2026 Release Bug Bash"

    # Teams group chats -> self-chat (48:notes)
    out_flight = flight_reminder.build(orch_test.context("preflight", "flight_reminder"))
    assert out_flight.payload["chatId"] == "48:notes"
    assert "[TEST" in out_flight.payload["content"]

    out_pr_rem = pr_reminder.build(orch_test.context("ccd", "pr_reminder"))
    assert out_pr_rem.payload["chatId"] == "48:notes"
    assert "[TEST" in out_pr_rem.payload["content"]

    # Release channel announcement -> self-chat (48:notes) with plain-text CC (zero @mentions)
    out_ann = release_announcement.build(orch_test.context("finalize", "release_announcement"))
    assert out_ann.tool == "workiq_send_chat_message"
    assert out_ann.payload["chatId"] == "48:notes"
    assert "mentions" not in out_ann.payload

    # Native Auth 1:1 DM -> owner_email (SendMessageToSelf)
    out_na = notify_native_auth.build(
        orch_test.context(
            "bug_bash",
            "notify_native_auth",
            parameters={"engineer": "silviu.petrescu@microsoft.com", "engineer_source": "schedule doc"},
        )
    )
    assert out_na.payload["userIdOrUpn"] == "pedroro@microsoft.com"
    assert out_na.notification["completion"]["data"]["redirected_to"] == "pedroro@microsoft.com"

    # Bug Bash updates -> bound [TEST] meeting chat directly (not redirected to 48:notes)
    from orchestrator import environment as env
    assert env.resolve_bugbash_chat("19:meeting_TEST123@thread.v2") == ("19:meeting_TEST123@thread.v2", False)

    # Artifact prefixes -> [TEST]
    assert T.broker_plan_name("2026-11") == "[TEST] Android Monthly Release - Nov 2026"
    assert T.broker_plan_name("2026-11-20") == "[TEST] Android Monthly Release - Nov 2026 (2026-11-20)"
    assert T.auth_suite_name("2026-11-20") == "[TEST] Android release/11/20/2026"
    assert wiki_payload.page_name(_ctx(st)) == "[TEST] November 2026 Release"

    # Status header shows safe test profile badge
    for item in orch_test.gate.config["items"]:
        st.readiness_items[item["id"]] = {"status": "pass" if item["verify"] == "auto" else "attested", "at": "2026-11-16T00:00:00Z"}
    from orchestrator.m365_capabilities import binding
    st.readiness_items["m365_access"]["capability_binding"] = binding(st)
    md_test = render.status_view(orch_test.status_report())
    assert "🧪 **test**" in md_test

    # --- 2. PROD PROFILE ---
    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "prod")
    orch_prod = fresh_orchestrator(C.DEFAULT_CONFIG, st, step_defaults={})

    prod_notice = notice.build(orch_prod.context("preflight", "notice"))
    assert prod_notice.payload["to"] == ["authsdkrelease@microsoft.com", "androididentity@microsoft.com"]
    assert not prod_notice.payload["subject"].startswith("[TEST]")

    prod_invite = send_invite.build(orch_prod.context("bug_bash", "send_invite", inputs={"flags": "{}"}))
    assert prod_invite.payload["attendees"] == ["androididentity@microsoft.com", "idnadevexciamdublin@microsoft.com"]
    assert prod_invite.payload["subject"] == "November 2026 Release Bug Bash"

    prod_ann = release_announcement.build(orch_prod.context("finalize", "release_announcement"))
    assert prod_ann.tool == "microsoft_teams-SendMessageToChannel"
    assert "mentions" in prod_ann.payload

    prod_na = notify_native_auth.build(
        orch_prod.context(
            "bug_bash",
            "notify_native_auth",
            parameters={"engineer": "silviu.petrescu@microsoft.com", "engineer_source": "schedule doc"},
        )
    )
    assert prod_na.payload["userIdOrUpn"] == "silviu.petrescu@microsoft.com"
    assert "redirected_to" not in prod_na.notification["completion"]["data"]

    assert T.broker_plan_name("2026-11") == "Android Monthly Release - Nov 2026"
    assert T.broker_plan_name("2026-11-20") == "Android Monthly Release - Nov 2026"
    assert T.auth_suite_name("2026-11-20") == "Android release/11/20/2026"
    assert wiki_payload.page_name(_ctx(st)) == "November 2026 Release"


def test_environment_and_set_profile_cli(tmp_path, monkeypatch, capsys):
    env_copy = tmp_path / "environment.yaml"
    copyfile(E.environment_path(), env_copy)
    monkeypatch.setenv("RELEASE_AGENT_ENVIRONMENT_FILE", str(env_copy))
    monkeypatch.delenv("RELEASE_AGENT_PROFILE", raising=False)

    assert cli.main(["--runs-root", str(tmp_path), "environment", "--json"]) == 0
    initial = json.loads(capsys.readouterr().out)
    assert initial["active_profile"] == "test" and not initial["is_production"]

    assert cli.main(["--runs-root", str(tmp_path), "set-profile", "--profile", "prod", "--json"]) == 0
    switched = json.loads(capsys.readouterr().out)
    assert switched["ok"] is True and switched["active_profile"] == "prod" and switched["is_production"] is True


def test_prod_profile_ignores_local_step_defaults_and_status_surfaces_active_overrides(tmp_path, monkeypatch):
    """`prod` never loads `step_defaults` even if `environment.local.yaml` defines them,
    and `status` / `render` visibly warn whenever local `step_defaults` are active in `test`."""
    env_copy = tmp_path / "environment.yaml"
    copyfile(E.environment_path(), env_copy)
    local_copy = tmp_path / "environment.local.yaml"
    local_copy.write_text(
        "profiles:\n"
        "  test:\n"
        "    step_defaults:\n"
        "      build_verify.auth_ecs:\n"
        "        test_build: 999999\n"
        "  prod:\n"
        "    step_defaults:\n"
        "      build_verify.auth_ecs:\n"
        "        test_build: 999999\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(E, "load_step_defaults", E._real_load_step_defaults)
    monkeypatch.setenv("RELEASE_AGENT_ENVIRONMENT_FILE", str(env_copy))
    monkeypatch.setenv("RELEASE_AGENT_LOCAL_ENVIRONMENT_FILE", str(local_copy))

    # Test profile loads local step_defaults and surfaces warning in status_view / status_brief
    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "test")
    assert E.load_step_defaults() == {"build_verify.auth_ecs": {"test_build": 999999}}
    st = ReleaseState(
        release_id="2026-12",
        ccd="2026-12-09",
        ccd_source="confirmed",
        owner_email="pedroro@microsoft.com",
    )
    orch = fresh_orchestrator(C.DEFAULT_CONFIG, st)
    for item in orch.gate.config["items"]:
        st.readiness_items[item["id"]] = {
            "status": "pass" if item["verify"] == "auto" else "attested",
            "at": "2026-12-02T00:00:00Z",
        }
    from orchestrator.m365_capabilities import binding
    st.readiness_items["m365_access"]["capability_binding"] = binding(st)
    rep = orch.status_report()
    assert rep["active_profile"] == "test"
    assert rep["step_defaults_keys"] == ["build_verify.auth_ecs"]
    assert "step_defaults active" in render.status_view(rep)
    assert "Profile: test (step_defaults: build_verify.auth_ecs)" in render.status_brief(rep)

    # Prod profile strictly ignores step_defaults even when present in environment.local.yaml
    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "prod")
    assert E.load_step_defaults() == {}
    assert E.environment_summary()["step_defaults_keys"] == []


def test_test_profile_fences_unsandboxed_prod_writers_and_syncs_local_profile(tmp_path, monkeypatch):
    """Under `active_profile: test`, un-sandboxed prod ADO/Git auto-writers are fenced by default,
    `set_active_profile` keeps `environment.local.yaml` in sync, and `environment_summary` exposes all targets."""
    from types import SimpleNamespace
    from steps.rollout_start import tag_authenticator
    from orchestrator.outcomes import Blocked

    env_copy = tmp_path / "environment.yaml"
    copyfile(E.environment_path(), env_copy)
    local_copy = tmp_path / "environment.local.yaml"
    local_copy.write_text("active_profile: test\n", encoding="utf-8")
    monkeypatch.setenv("RELEASE_AGENT_ENVIRONMENT_FILE", str(env_copy))
    monkeypatch.setenv("RELEASE_AGENT_LOCAL_ENVIRONMENT_FILE", str(local_copy))
    monkeypatch.delenv("RELEASE_AGENT_PROFILE", raising=False)

    assert E.active_profile_name() == "test"
    assert E.allow_prod_writes_in_test() is False
    summ = E.environment_summary(owner_email="pedroro@microsoft.com")
    assert summ["emails"]["auth_rollout"] == ["pedroro@microsoft.com"]
    assert summ["emails"]["china_partners"] == ["pedroro@microsoft.com"]
    assert summ["pipelines"].get("auth_signoff") == 493858

    # tag_authenticator refuses to push a real prod git tag under test profile unless dry_run or opted in
    called = []
    fake_ctx = SimpleNamespace(
        effect=SimpleNamespace(
            services=SimpleNamespace(
                create_lightweight_tag=lambda *a, **kw: (called.append(a) or (True, {"created": True}, ""))
            )
        )
    )
    res_block = tag_authenticator._apply_target(
        fake_ctx,
        {"tag": "6.2612.8000", "commit": "a" * 40, "dry_run": False},
    )
    assert isinstance(res_block, Blocked) and "active_profile is 'test'" in res_block.reason
    assert called == []

    # set_active_profile updates both environment.yaml AND environment.local.yaml so local overlay doesn't shadow it
    E.set_active_profile("prod")
    assert E.active_profile_name() == "prod"
    assert E.allow_prod_writes_in_test() is True


def test_per_release_profile_isolates_concurrent_releases_without_mutating_environment_yaml(tmp_path, monkeypatch):
    """Switching a release to `prod` via Console/CLI updates only that release's `state.profile`,
    leaves `config/environment.yaml` untouched, logs `profile_changed`, and isolates sibling `test` runs."""
    from orchestrator.commands import console_rpc
    from orchestrator.delivery_runner import deliver_one_step

    env_copy = tmp_path / "environment.yaml"
    copyfile(E.environment_path(), env_copy)
    local_copy = tmp_path / "environment.local.yaml"
    local_copy.write_text("profiles:\n  test:\n    allow_prod_writes_in_test: true\n", encoding="utf-8")
    monkeypatch.setenv("RELEASE_AGENT_ENVIRONMENT_FILE", str(env_copy))
    monkeypatch.setenv("RELEASE_AGENT_LOCAL_ENVIRONMENT_FILE", str(local_copy))
    monkeypatch.delenv("RELEASE_AGENT_PROFILE", raising=False)

    runs_root = str(tmp_path / "runs")
    before_yaml = env_copy.read_text(encoding="utf-8")

    st_rehearsal = ReleaseState(
        release_id="2026-12-rehearsal",
        ccd="2026-12-09",
        ccd_source="confirmed",
        owner_email="pedroro@microsoft.com",
        timezone="America/Los_Angeles",
        # Legacy run on disk with `profile=None` falls back to environment.yaml ('test')
    )
    st_live = ReleaseState(
        release_id="2026-12-live",
        ccd="2026-12-09",
        ccd_source="confirmed",
        owner_email="pedroro@microsoft.com",
        timezone="America/Los_Angeles",
        profile="test",
    )
    for st_obj in (st_rehearsal, st_live):
        orch_tmp = fresh_orchestrator(C.DEFAULT_CONFIG, st_obj)
        for item in orch_tmp.gate.config["items"]:
            st_obj.readiness_items[item["id"]] = {
                "status": "pass" if item["verify"] == "auto" else "attested",
                "at": "2026-12-02T00:00:00Z",
            }
        from orchestrator.m365_capabilities import binding
        st_obj.readiness_items["m365_access"]["capability_binding"] = binding(st_obj)
        C.save_state(st_obj, runs_root, st_obj.release_id)

    # Switch ONLY `2026-12-live` to `prod` through Console RPC
    sw = console_rpc.handle_rpc(
        "set_profile",
        {"release": "2026-12-live", "profile": "prod"},
        runs_root=runs_root,
        config_path=C.DEFAULT_CONFIG,
    )
    assert sw["ok"] is True
    assert sw["snapshot"]["active_profile"] == "prod"
    assert sw["snapshot"]["allow_prod_writes_in_test"] is False
    # Tracked environment.yaml is completely untouched!
    assert env_copy.read_text(encoding="utf-8") == before_yaml

    # Audit log captured `profile_changed`
    events = C.elog(runs_root, "2026-12-live").read()
    assert any(e.get("event") == "profile_changed" and e.get("profile") == "prod" for e in events)

    # Sibling rehearsal snapshot remains `test` and surfaces `allow_prod_writes_in_test`
    snap_reh = console_rpc.handle_rpc(
        "snapshot",
        {"release": "2026-12-rehearsal"},
        runs_root=runs_root,
        config_path=C.DEFAULT_CONFIG,
    )
    assert snap_reh["ok"] is True
    assert snap_reh["snapshot"]["active_profile"] == "test"
    assert snap_reh["snapshot"]["allow_prod_writes_in_test"] is True

    # Delivering `preflight.notice` on both releases routes each strictly to its own profile
    sent_reh: list[tuple] = []
    sent_live: list[tuple] = []
    r1 = deliver_one_step(
        runs_root, "2026-12-rehearsal", C.DEFAULT_CONFIG, "preflight", "notice",
        mcp_caller=lambda s, t, a: (sent_reh.append((s, t, a)) or {"id": "m-reh"}),
    )
    r2 = deliver_one_step(
        runs_root, "2026-12-live", C.DEFAULT_CONFIG, "preflight", "notice",
        mcp_caller=lambda s, t, a: (sent_live.append((s, t, a)) or {"id": "m-live"}),
    )
    assert r1["status"] == "done" and r2["status"] == "done"
    assert sent_reh[0][2]["to"] == ["pedroro@microsoft.com"]
    assert sent_reh[0][2]["subject"].startswith("[TEST] ")
    assert "authsdkrelease@microsoft.com" in sent_live[0][2]["to"]
    assert not sent_live[0][2]["subject"].startswith("[TEST]")



