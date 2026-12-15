# Copyright (c) Microsoft Corporation. All rights reserved.
"""Phase-6 Authenticator rollout monitoring (`monitor`) and Google Play / rollout signal tests."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path

import pytest
import yaml

from orchestrator import cli_common as C, write_review as W
from orchestrator.cli import build_parser
from orchestrator.commands import signoff_cmd as signoff
from orchestrator.outcomes import Blocked, Done, InProgress, NeedsSkill
from orchestrator.state import ReleaseState, StepState
from orchestrator.workflow import normalize_workflow_config
from steps.monitor import (
    bake_beta,
    bake_prod_5,
    bake_prod_25,
    bake_prod_50,
    bake_prod_100,
    prod_5_play_store,
    prod_25_play_store,
    prod_50_play_store,
    prod_100_play_store,
)
from tests._context import context, fresh_orchestrator
from tests._harness import CONFIG, _active_step
from tools import play_console as PC
from tools import rollout_signals as RS


COMMIT = "0123456789abcdef0123456789abcdef01234567"
BUILD_URL = "https://msazure.visualstudio.com/One/_build/results?buildId=397224001&view=results"


def _state():
    state = ReleaseState(
        release_id="2026-09",
        target_month="2026-09",
        owner_email="owner@microsoft.com",
        owner_name="Release Owner",
        timezone="America/Los_Angeles",
    )
    state.versions = {
        "authenticator": "release/2026/09/10",
        "broker": "16.6.0",
        "common": "24.7.0",
        "msal": "8.5.0",
    }
    state.pipeline_runs = {
        "final_auth": {
            "authenticator_build_id": "180500000",
            "authenticator_version": "6.2609.6000",
            "authenticator_commit": COMMIT,
            "authenticator_build_number": "6.2609.6000",
        },
    }
    state.set_step("rollout_start", "beta_play_store", StepState(
        status="done",
        completed_at="2026-09-14T18:00:00+00:00",
        links=[{"name": "100% Beta - Play Store run", "url": BUILD_URL}],
    ))
    return state


def _stage_run(stage_id: str, stage_name: str, *, state="completed", result="succeeded",
               finish_time="2026-09-14T18:00:00Z"):
    return {
        "build_id": 397224001,
        "build_number": "20260914.1",
        "source_branch": "refs/heads/release/2026/09/10",
        "source_version": COMMIT,
        "status": "inProgress",
        "result": None,
        "stage_name": stage_name,
        "stage_ref": stage_id,
        "stage_id": f"stage-{stage_id}",
        "stage_state": state,
        "stage_result": result,
        "stage_start_time": "2026-09-14T17:30:00Z",
        "stage_finish_time": finish_time,
        "match_basis": "build_id",
        "url": BUILD_URL,
    }


def _clean_inputs(stage_id: str, stage_name: str, *, adoption_pct: float | None = None, **extra):
    base = {
        "run": _stage_run(stage_id, stage_name),
        "icms": {"status": "ok", "team_id": 78848, "blocking": [], "other_active_count": 1},
        "play": {"status": "not_configured", "track": "production", "detail": "pending OSGS #65536890"},
    }
    if adoption_pct is not None:
        base["adoption"] = {
            "status": "ok",
            "app_version": "6.2609.6000",
            "ring_pct": 5.0,
            "version_devices": 1000,
            "fleet_devices": 100000,
            "eligible_pool": 5000,
            "adoption_pct": adoption_pct,
        }
    base.update(extra)
    return base


def test_monitor_nine_step_dag_and_downstream_wiring():
    """Verify the 9-step Phase 6 DAG (skipping 10%, no ADX dashboard) and Phase 7/close wiring."""
    wf = normalize_workflow_config(yaml.safe_load(Path(CONFIG).read_text(encoding="utf-8")))
    monitor = next(p for p in wf["phases"] if p["id"] == "monitor")
    deps = {s["id"]: list(s.get("depends_on") or []) for s in monitor["steps"]}
    assert list(deps.keys()) == [
        "bake_beta",
        "prod_5_play_store",
        "bake_prod_5",
        "prod_25_play_store",
        "bake_prod_25",
        "prod_50_play_store",
        "bake_prod_50",
        "prod_100_play_store",
        "bake_prod_100",
    ]
    assert deps == {
        "bake_beta": ["rollout_start.beta_play_store"],
        "prod_5_play_store": ["bake_beta"],
        "bake_prod_5": ["prod_5_play_store"],
        "prod_25_play_store": ["bake_prod_5"],
        "bake_prod_25": ["prod_25_play_store"],
        "prod_50_play_store": ["bake_prod_25"],
        "bake_prod_50": ["prod_50_play_store"],
        "prod_100_play_store": ["bake_prod_50"],
        "bake_prod_100": ["prod_100_play_store"],
    }
    partner = next(p for p in wf["phases"] if p["id"] == "partner")
    for sid in ("china", "samsung", "ngms", "teams_dev"):
        step = next(s for s in partner["steps"] if s["id"] == sid)
        assert step["depends_on"] == ["monitor.bake_prod_100"]
    phase_ids = {p["id"] for p in wf["phases"]}
    assert "hotfix" not in phase_ids and "close" not in phase_ids


def test_bake_beta_waits_for_stage_then_two_business_days_then_clears():
    state = _state()
    # Stage still running -> InProgress (10m poll)
    running = bake_beta.build(context(
        state,
        inputs=_clean_inputs("Progress_Beta_100", "100% Beta - Play Store",
                             run=_stage_run("Progress_Beta_100", "100% Beta - Play Store",
                                            state="inProgress", result=None)),
        now=datetime(2026, 9, 14, 19, 0, tzinfo=timezone.utc),
    ))
    assert isinstance(running, InProgress) and running.poll_in_min == 10

    # 1 business day elapsed (Mon Sep 14 -> Tue Sep 15) -> InProgress (120m poll)
    day1 = bake_beta.build(context(
        state,
        inputs=_clean_inputs("Progress_Beta_100", "100% Beta - Play Store"),
        now=datetime(2026, 9, 15, 19, 0, tzinfo=timezone.utc),
    ))
    assert isinstance(day1, InProgress) and day1.poll_in_min == 120
    assert "1/2 biz day(s)" in day1.note

    # 2 business days elapsed (Mon Sep 14 -> Wed Sep 16) -> Done
    day2 = bake_beta.build(context(
        state,
        inputs=_clean_inputs("Progress_Beta_100", "100% Beta - Play Store"),
        now=datetime(2026, 9, 16, 19, 0, tzinfo=timezone.utc),
    ))
    assert isinstance(day2, Done)
    assert "2/2 biz day(s)" in day2.note
    assert "/release-monitoring-report" in day2.note


def test_bake_immediately_holds_on_active_icm_or_play_rejection_or_high_anr():
    state = _state()
    # Day 0 (mid-bake) + active Sev2 IcM -> immediate Blocked HOLD
    icm_hold = bake_beta.build(context(
        state,
        inputs=_clean_inputs(
            "Progress_Beta_100", "100% Beta - Play Store",
            icms={
                "status": "ok",
                "team_id": 78848,
                "blocking": [{"id": "777001", "severity": 2, "title": "Crash spike on 6.2609.6000"}],
                "other_active_count": 0,
            },
        ),
        now=datetime(2026, 9, 14, 20, 0, tzinfo=timezone.utc),
    ))
    assert isinstance(icm_hold, Blocked)
    assert "HOLD" in icm_hold.reason and "777001" in icm_hold.reason

    # Play Console rejected release -> immediate Blocked HOLD
    play_rej = bake_beta.build(context(
        state,
        inputs=_clean_inputs(
            "Progress_Beta_100", "100% Beta - Play Store",
            play={
                "status": "ok",
                "track": "beta",
                "release_name": "6.2609.6000",
                "lifecycle_state": "RELEASE_LIFECYCLE_STATE_NOT_APPROVED",
            },
        ),
        now=datetime(2026, 9, 14, 20, 0, tzinfo=timezone.utc),
    ))
    assert isinstance(play_rej, Blocked)
    assert "RELEASE_LIFECYCLE_STATE_NOT_APPROVED" in play_rej.reason

    # Play Console ANR >= 0.47% -> immediate Blocked HOLD
    anr_hold = bake_beta.build(context(
        state,
        inputs=_clean_inputs(
            "Progress_Beta_100", "100% Beta - Play Store",
            play={
                "status": "ok",
                "track": "beta",
                "lifecycle_state": "RELEASE_LIFECYCLE_STATE_PUBLISHED",
                "user_perceived_anr_rate_pct": 0.52,
            },
        ),
        now=datetime(2026, 9, 14, 20, 0, tzinfo=timezone.utc),
    ))
    assert isinstance(anr_hold, Blocked)
    assert "0.52%" in anr_hold.reason


def test_bake_prod_5_waits_in_flight_until_20pct_adoption_met():
    state = _state()
    state.set_step("monitor", "prod_5_play_store", StepState(
        status="done",
        completed_at="2026-09-16T18:00:00+00:00",
        links=[{"name": "5% Production - Play Store run", "url": BUILD_URL}],
    ))
    # 2 biz days elapsed (Wed Sep 16 -> Fri Sep 18), but adoption 12.4% < 20% -> InProgress (wait_in_flight)
    waiting = bake_prod_5.build(context(
        state,
        inputs=_clean_inputs(
            "Progress_Prod_5", "5% Production - Play Store",
            run=_stage_run("Progress_Prod_5", "5% Production - Play Store", finish_time="2026-09-16T18:00:00Z"),
            adoption_pct=12.4,
        ),
        now=datetime(2026, 9, 18, 19, 0, tzinfo=timezone.utc),
    ))
    assert isinstance(waiting, InProgress)
    assert "12.4% < 20%" in waiting.note

    # Adoption reaches 21.5% -> Done
    cleared = bake_prod_5.build(context(
        state,
        inputs=_clean_inputs(
            "Progress_Prod_5", "5% Production - Play Store",
            run=_stage_run("Progress_Prod_5", "5% Production - Play Store", finish_time="2026-09-16T18:00:00Z"),
            adoption_pct=21.5,
        ),
        now=datetime(2026, 9, 18, 19, 0, tzinfo=timezone.utc),
    ))
    assert isinstance(cleared, Done)
    assert "21.5%/20%" in cleared.note


def test_friday_policy_blocks_prod_5_and_prod_25_but_allows_prod_50_and_prod_100():
    state = _state()
    for sid in ("bake_beta", "bake_prod_5", "bake_prod_25", "bake_prod_50"):
        state.set_step("monitor", sid, StepState(
            status="done",
            links=[{"name": "run", "url": BUILD_URL}],
            data={"build_id": "397224001", "elapsed_business_days": 2, "required_business_days": 2},
        ))
    friday = datetime(2026, 9, 18, 18, 0, tzinfo=timezone.utc)  # Friday 11:00 PDT

    # Prod 5% & Prod 25% blocked on Friday without manager approval
    for mod, stage_id, stage_name in (
        (prod_5_play_store, "Progress_Prod_5", "5% Production - Play Store"),
        (prod_25_play_store, "Progress_Prod_25", "25% Production - Play Store"),
    ):
        res_block = mod.build(context(
            state,
            inputs={"run": _stage_run(stage_id, stage_name, state="notStarted", result=None)},
            now=friday,
            model=mod.PARAMETERS["build"],
        ))
        assert isinstance(res_block, Blocked)
        assert "Friday" in res_block.reason

        # With manager approval -> NeedsSkill
        res_ok = mod.build(context(
            state,
            inputs={"run": _stage_run(stage_id, stage_name, state="notStarted", result=None)},
            now=friday,
            parameters={"manager_approved_by": "moghosh@microsoft.com"},
            model=mod.PARAMETERS["build"],
        ))
        assert isinstance(res_ok, NeedsSkill)
        assert res_ok.payload["plan"]["stage_id"] == stage_id
        assert res_ok.payload["plan"]["manager_approved_by"] == "moghosh@microsoft.com"

    # Prod 50% & Prod 100% allowed on Friday without manager approval
    for mod, stage_id, stage_name in (
        (prod_50_play_store, "Progress_Prod_50", "50% Production - Play Store"),
        (prod_100_play_store, "Progress_Prod_100", "100% Production - Play Store"),
    ):
        res = mod.build(context(
            state,
            inputs={"run": _stage_run(stage_id, stage_name, state="notStarted", result=None)},
            now=friday,
            model=mod.PARAMETERS["build"],
        ))
        assert isinstance(res, NeedsSkill)
        assert res.payload["plan"]["stage_id"] == stage_id
        assert res.payload["plan"]["allow_friday"] is True


def test_prod_25_checked_preview_and_owner_only_execution(monkeypatch, capsys):
    """Verify start-prod-25-play-store previews cleanly, skips 10%, and rejects --auto-approve."""
    state = _active_step(
        ReleaseState(release_id="mon-test", owner_email="owner@microsoft.com", ccd="2026-09-09"),
        "monitor", "prod_25_play_store",
    )
    state.versions = {"authenticator": "release/2026/09/10"}
    state.set_step("monitor", "bake_prod_5", StepState(
        status="done",
        links=[{"name": "5% Production - Play Store run", "url": BUILD_URL}],
        data={"build_id": "397224001"},
    ))
    mon_now = datetime(2026, 9, 21, 17, 0, tzinfo=timezone.utc).astimezone(
        signoff.schedule.get_tz("America/Los_Angeles")
    )
    orch = fresh_orchestrator(CONFIG, state, step_defaults={
        "monitor.prod_25_play_store": {
            "run": _stage_run("Progress_Prod_25", "25% Production - Play Store",
                              state="notStarted", result=None),
        },
    }, now=mon_now)
    monkeypatch.setattr(C, "load_orch", lambda *_: (orch.state, orch))
    monkeypatch.setattr(signoff.schedule, "now_local", lambda tz=None: mon_now)

    # Preview succeeds with canonical Progress_Prod_25 target
    args = build_parser().parse_args(["start-prod-25-play-store", "--release", "mon-test"])
    assert args.func(args) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["permission_to_execute"] is False
    op = shown["plan"]["operations"][0]
    assert op["target"]["build_id"] == "397224001"
    assert op["target"]["stage_ref"] == "Progress_Prod_25"

    # --auto-approve is strictly forbidden on owner-approved prod stages
    args_auto = build_parser().parse_args([
        "start-prod-25-play-store", "--release", "mon-test", "--execute", "--auto-approve",
    ])
    assert args_auto.func(args_auto) == 1
    err = json.loads(capsys.readouterr().out)
    assert "auto-approval is forbidden" in err["error"]


def test_play_console_client_missing_403_and_live_200(tmp_path):
    # Missing SA file -> not_configured
    missing = PC.collect_play_signals("production", sa_path=str(tmp_path / "absent.json"))
    assert missing["status"] == "not_configured"

    # Valid SA JSON + 403 -> permission_pending
    sa_file = tmp_path / "play-console-sa.json"
    sa_file.write_text(json.dumps({
        "client_email": "authenticator-release-monitor@msft-authenticator-release.iam.gserviceaccount.com",
        "private_key": "-----BEGIN PRIVATE KEY-----\nFAKE\n-----END PRIVATE KEY-----\n",
    }), encoding="utf-8")

    def fake_403(url, **kwargs):
        if "oauth2.googleapis.com" in url:
            return (200, {"access_token": "tok-123"}, "")
        return (403, {"error": {"message": "PERMISSION_DENIED"}}, "HTTP 403")

    pending = PC.collect_play_signals(
        "production", sa_path=str(sa_file), http_fn=fake_403, signer=lambda _b, _k: "fakesig"
    )
    assert pending["status"] == "permission_pending"

    # Valid SA JSON + 200 -> ok with lifecycle_state + ANR/crash percentages
    def fake_200(url, **kwargs):
        if "oauth2.googleapis.com" in url:
            return (200, {"access_token": "tok-123"}, "")
        if "tracks/production/releases" in url:
            return (200, {
                "releases": [{
                    "releaseName": "6.2609.6000",
                    "track": "production",
                    "releaseLifecycleState": "RELEASE_LIFECYCLE_STATE_PUBLISHED",
                    "activeArtifacts": [{"versionCode": 202660004}],
                }]
            }, "")
        if "anrRateMetricSet:query" in url:
            return (200, {
                "rows": [{"metrics": [
                    {"metric": "anrRate", "decimalValue": {"value": "0.0021"}},
                    {"metric": "userPerceivedAnrRate", "decimalValue": {"value": "0.0014"}},
                ]}]
            }, "")
        if "crashRateMetricSet:query" in url:
            return (200, {
                "rows": [{"metrics": [
                    {"metric": "crashRate", "decimalValue": {"value": "0.0042"}},
                    {"metric": "userPerceivedCrashRate", "decimalValue": {"value": "0.0031"}},
                ]}]
            }, "")
        return (404, {}, "HTTP 404")

    live = PC.collect_play_signals(
        "production", version_name="6.2609.6000", sa_path=str(sa_file),
        http_fn=fake_200, signer=lambda _b, _k: "fakesig",
    )
    assert live["status"] == "ok"
    assert live["lifecycle_state"] == "RELEASE_LIFECYCLE_STATE_PUBLISHED"
    assert live["user_perceived_anr_rate_pct"] == 0.14
    assert live["user_perceived_crash_rate_pct"] == 0.31


def test_play_console_key_vault_remote_signing(tmp_path):
    """Verify Key Vault remote RS256 signing works with zero private key on disk."""
    cfg_file = tmp_path / "play-console-config.json"
    cfg_file.write_text(json.dumps({
        "client_email": "monitor@example-project.iam.gserviceaccount.com",
        "key_vault_kid": "https://example-vault.vault.azure.net/keys/play-monitor/ver1",
        "private_key_id": "gcp-key-id-123",
    }), encoding="utf-8")
    seen_urls = []

    def fake_kv_http(url, **kwargs):
        seen_urls.append(url)
        if "/sign?api-version=7.4" in url:
            body = json.loads(kwargs["body"].decode("utf-8"))
            assert body["alg"] == "RS256" and body["value"]
            return (200, {"value": "kv-remote-sig"}, "")
        if "oauth2.googleapis.com" in url:
            return (200, {"access_token": "tok-kv-123"}, "")
        if "tracks/production/releases" in url:
            return (200, {
                "releases": [{
                    "releaseName": "6.2609.6000",
                    "track": "production",
                    "releaseLifecycleState": "RELEASE_LIFECYCLE_STATE_IN_REVIEW",
                    "activeArtifacts": [{"versionCode": 202660004}],
                }]
            }, "")
        return (200, {"rows": []}, "")

    res = PC.collect_play_signals(
        "production",
        version_name="6.2609.6000",
        kv_config_path=str(cfg_file),
        http_fn=fake_kv_http,
        kv_token_fn=lambda: "az-kv-token",
    )
    assert res["status"] == "ok"
    assert res["lifecycle_state"] == "RELEASE_LIFECYCLE_STATE_IN_REVIEW"
    assert any("example-vault.vault.azure.net/keys/play-monitor/ver1/sign?api-version=7.4" in u for u in seen_urls)


def test_play_console_coordinates_yaml_fallback_works_without_local_files(tmp_path, monkeypatch):
    """Any engineer cloning the repo resolves non-secret Key Vault coordinates from
    `config/coordinates.yaml` (`monitoring.play_console_kv`) with zero local files or env vars."""
    from tools.coordinates import _Coords

    monkeypatch.delenv("GOOGLE_PLAY_SA_EMAIL", raising=False)
    monkeypatch.delenv("GOOGLE_PLAY_KV_KEY_ID", raising=False)
    monkeypatch.delenv("GOOGLE_PLAY_CONFIG_FILE", raising=False)
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(PC, "coords", _Coords())

    status, cfg, source = PC.load_kv_config()
    assert status == "ok" and source == "coordinates.yaml"
    assert cfg["mode"] == "key_vault"
    assert "mobilebuildvault.vault.azure.net/keys/GooglePlay-ReleaseMonitor-ReadOnly-SA/" in cfg["key_vault_kid"]
    assert cfg["client_email"].endswith(".iam.gserviceaccount.com")

    seen_urls = []

    def fake_kv_http(url, **kwargs):
        seen_urls.append(url)
        if "/sign?api-version=7.4" in url:
            return (200, {"value": "kv-coord-sig"}, "")
        if "oauth2.googleapis.com" in url:
            return (200, {"access_token": "tok-coord-123"}, "")
        return (403, {"error": {"message": "PERMISSION_DENIED"}}, "HTTP 403")

    res = PC.collect_play_signals("production", http_fn=fake_kv_http, kv_token_fn=lambda: "az-tok")
    assert res["status"] == "permission_pending"
    assert any("mobilebuildvault.vault.azure.net/keys/GooglePlay-ReleaseMonitor-ReadOnly-SA/" in u for u in seen_urls)


def test_play_console_vitals_clamps_end_date_on_freshness_400(monkeypatch):
    """When Google Play Developer Reporting rejects `endTime` with HTTP 400 freshness lag,
    `fetch_vitals_rates` clamps to the reported freshness date and retries cleanly."""
    from datetime import date

    monkeypatch.setattr(PC, "_play_reporting_today", lambda: date(2026, 12, 1))
    seen_end_times = []

    def fake_http(url, **kwargs):
        body = json.loads(kwargs["body"].decode("utf-8"))
        end_t = body["timelineSpec"]["endTime"]
        seen_end_times.append((url.rsplit("/", 1)[-1], end_t))
        if end_t == {"year": 2026, "month": 12, "day": 1}:
            return (
                400,
                {
                    "error": {
                        "code": 400,
                        "message": "'timeline_spec.end_date' field should be at most the current freshness 2026-11-30 00:00",
                        "status": "INVALID_ARGUMENT",
                    }
                },
                "HTTP 400",
            )
        if "anrRateMetricSet:query" in url:
            return (
                200,
                {"rows": [{"metrics": [{"metric": "userPerceivedAnrRate", "decimalValue": {"value": "0.0004"}}]}]},
                "",
            )
        return (
            200,
            {"rows": [{"metrics": [{"metric": "userPerceivedCrashRate", "decimalValue": {"value": "0.0002"}}]}]},
            "",
        )

    code, data, detail = PC.fetch_vitals_rates("com.azure.authenticator", "tok-123", http_fn=fake_http)
    assert code == 200 and detail == ""
    assert data["user_perceived_anr_rate_pct"] == 0.04
    assert data["user_perceived_crash_rate_pct"] == 0.02
    assert seen_end_times == [
        ("anrRateMetricSet:query", {"year": 2026, "month": 12, "day": 1}),
        ("anrRateMetricSet:query", {"year": 2026, "month": 11, "day": 30}),
        ("crashRateMetricSet:query", {"year": 2026, "month": 11, "day": 30}),
    ]


def test_verify_play_console_api_readiness_verifier(monkeypatch):
    """Entry Gate `play_console_api` verifier validates both Publisher and Vitals health."""
    from phases.readiness_verifiers import verify_play_console_api

    monkeypatch.setattr(
        PC,
        "collect_play_signals",
        lambda track, **_kw: {
            "status": "ok",
            "track": track,
            "release_name": "6.2611.7583",
            "lifecycle_state": "RELEASE_LIFECYCLE_STATE_PUBLISHED",
            "user_perceived_anr_rate_pct": 0.04,
            "vitals_status": "ok",
        },
    )
    ok_res = verify_play_console_api({})
    assert ok_res.ok and "6.2611.7583" in ok_res.message and "0.04%" in ok_res.message

    monkeypatch.setattr(
        PC,
        "collect_play_signals",
        lambda track, **_kw: {
            "status": "ok",
            "track": track,
            "release_name": "6.2611.7583",
            "lifecycle_state": "RELEASE_LIFECYCLE_STATE_PUBLISHED",
            "vitals_status": "HTTP 400",
        },
    )
    vitals_fail = verify_play_console_api({})
    assert not vitals_fail.ok and "Android Vitals Reporting API failed" in vitals_fail.message


def test_rollout_signals_adoption_and_icm_filtering():
    adoption = RS.query_adoption_ratio(
        "6.2609.6000", 5.0,
        query_fn=lambda _c, _d, _q, **_kw: (True, [{"FleetDevices": 1_000_000, "VersionDevices": 12_500}], ""),
    )
    assert adoption["status"] == "ok"
    assert adoption["eligible_pool"] == 50_000
    assert adoption["adoption_pct"] == 25.0

    icms = RS.query_active_release_icms(
        "6.2609.6000",
        broker_version="16.6.0",
        mcp_caller=lambda _srv, _tool, _args: {
            "items": [
                {"id": 101, "severity": 2, "title": "Global auth outage"},
                {"id": 102, "severity": 3, "title": "Crash regression in 6.2609.6000"},
                {"id": 103, "severity": 3, "title": "Unrelated docs request"},
            ]
        },
    )
    assert icms["status"] == "ok"
    assert [c["id"] for c in icms["blocking"]] == ["101", "102"]
    assert icms["other_active_count"] == 1


def test_bake_surfaces_play_error_and_attaches_blocking_icm_links():
    state = _state()
    # Play Console status='error' (e.g. KV 403 off-VPN) is surfaced in pulse summary, not silently dropped
    waiting = bake_beta.build(context(
        state,
        inputs=_clean_inputs(
            "Progress_Beta_100", "100% Beta - Play Store",
            play={"status": "error", "track": "beta", "detail": "HTTP 403"},
        ),
        now=datetime(2026, 9, 15, 18, 0, tzinfo=timezone.utc),
    ))
    assert isinstance(waiting, InProgress)
    assert "Play: unavailable" in waiting.note

    # Blocking IcM attaches direct clickable IcM URL in links + remediation_hint categorizes HOLD
    icm_url = "https://portal.microsofticm.com/imp/v5/incidents/details/987654/summary"
    hold = bake_beta.build(context(
        state,
        inputs=_clean_inputs(
            "Progress_Beta_100", "100% Beta - Play Store",
            icms={
                "status": "ok",
                "team_id": 78848,
                "blocking": [{"id": "987654", "severity": 2, "title": "Auth crash spike", "url": icm_url}],
                "other_active_count": 0,
            },
        ),
        now=datetime(2026, 9, 15, 18, 0, tzinfo=timezone.utc),
    ))
    assert isinstance(hold, Blocked)
    assert any(l.get("url") == icm_url for l in hold.links)
    hint = bake_beta.remediation_hint("2026-09", hold.reason)
    assert hint is not None and "IcM" in hint.headline

    # All 9 Phase-6 steps expose complete KNOWLEDGE (summary/what/who/where/how) + remediation_hint
    for mod in (
        bake_beta, bake_prod_5, bake_prod_25, bake_prod_50, bake_prod_100,
        prod_5_play_store, prod_25_play_store, prod_50_play_store, prod_100_play_store,
    ):
        for key in ("summary", "what", "who", "where", "how"):
            assert mod.KNOWLEDGE.get(key), f"{mod.ID} missing KNOWLEDGE[{key!r}]"
        assert callable(getattr(mod, "remediation_hint", None)), f"{mod.ID} missing remediation_hint"


def test_auth_rollout_email_compose_routing_and_milestone_dedup(monkeypatch, tmp_path):
    """Verify Authenticator Rollout Status Email matches the 8-row progression table format,
    routes To MAuthenticatorRel + CC windevxeng in prod (and @owner-only with [TEST] in test),
    and deduplicates sends until a ring milestone or HOLD changes."""
    from orchestrator import auth_rollout_email as ARE

    state = _state()
    state.set_step("rollout_start", "wiki_payload", StepState(
        status="done",
        links=[{"name": "Release payload page", "url": "https://wiki/payload"}],
    ))
    state.set_step("rollout_start", "beta_play_store", StepState(
        status="done",
        completed_at="2026-09-14T22:30:00+00:00",
        links=[{"name": "100% Beta - Play Store run", "url": BUILD_URL}],
    ))

    # 1. Prod routing: To MAuthenticatorRel, CC windevxeng
    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "prod")
    to_p, cc_p, pfx_p, _, _ = ARE.resolve_auth_rollout_targets(owner_email=state.owner_email)
    assert to_p == ["MAuthenticatorRel@microsoft.com"]
    assert cc_p == ["windevxeng@microsoft.com"]
    assert pfx_p == ""

    # 2. Test routing: To @owner only, empty CC, [TEST] subject prefix
    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "test")
    to_t, cc_t, pfx_t, prod_to, prod_cc = ARE.resolve_auth_rollout_targets(owner_email=state.owner_email)
    assert to_t == ["owner@microsoft.com"] and cc_t == [] and pfx_t == "[TEST] "
    assert prod_to == ["MAuthenticatorRel@microsoft.com"] and prod_cc == ["windevxeng@microsoft.com"]

    # 3. Compose HTML at 100% Beta
    composed = ARE.compose(
        state,
        to=to_t,
        cc=cc_t,
        subject_prefix=pfx_t,
        now_local=datetime(2026, 9, 14, 15, 30, tzinfo=timezone.utc),
    )
    assert composed["subject"].startswith("[TEST] Microsoft Authenticator Android")
    assert "100% Beta" in composed["subject"]
    assert "6.2609.6000" in composed["html"]
    assert "Run 180500000" in composed["html"]
    assert "release/2026/09/10" in composed["html"]
    assert "Payload Wiki" in composed["html"]
    assert "Publishing to BETA 100%" in composed["html"]
    assert "Publishing to PROD 5%" in composed["html"]
    assert "Publishing to Partner Stores: Samsung, China, Intune AOSP" in composed["html"]
    assert "Final release completion mail notification" in composed["html"]
    assert len(composed["model"]["rows"]) == 8

    # 4. Event signature changes on HOLD and on next ring promotion, stays stable otherwise
    sig_beta = ARE.event_signature(composed["model"]["meta"])
    state.set_step("monitor", "bake_beta", StepState(status="blocked", note="HOLD — IcM #999 (Sev2)"))
    composed_hold = ARE.compose(state, to=to_t, cc=cc_t, subject_prefix=pfx_t)
    sig_hold = ARE.event_signature(composed_hold["model"]["meta"])
    assert sig_hold != sig_beta
    assert "HOLD" in composed_hold["subject"]

    state.set_step("monitor", "bake_beta", StepState(status="done"))
    state.set_step("monitor", "prod_5_play_store", StepState(status="done", completed_at="2026-09-16T18:00:00+00:00"))
    composed_p5 = ARE.compose(state, to=to_t, cc=cc_t, subject_prefix=pfx_t)
    sig_p5 = ARE.event_signature(composed_p5["model"]["meta"])
    assert sig_p5 not in (sig_beta, sig_hold)
    assert "5% Production" in composed_p5["html"]
