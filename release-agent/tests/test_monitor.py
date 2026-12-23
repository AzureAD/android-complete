# Copyright (c) Microsoft Corporation. All rights reserved.
"""Phase-6 Authenticator rollout monitoring (`monitor`) and Google Play / rollout signal tests."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import json
from pathlib import Path
from urllib.parse import urlparse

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


@pytest.fixture(autouse=True)
def _isolate_bake_reports_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("RELEASE_AGENT_REPORTS_DIR", str(tmp_path / "reports"))


def _clean_inputs(stage_id: str, stage_name: str, *, adoption_pct: float | None = None, **extra):
    base = {
        "run": _stage_run(stage_id, stage_name),
        "icms": {"status": "ok", "team_id": 78848, "blocking": [], "aria_alert_count": 0, "other_active_count": 1},
        "play": {
            "status": "ok",
            "track": "production",
            "release_name": "6.2609.6000",
            "lifecycle_state": "RELEASE_LIFECYCLE_STATE_PUBLISHED",
            "user_perceived_anr_rate_pct": 0.05,
            "user_perceived_crash_rate_pct": 0.04,
            "new_issue_count": 0,
            "vitals_status": "ok",
        },
        "baseline": {
            "status": "ok",
            "app_version": "6.2609.6000",
            "version_devices": 12000,
            "baseline_version": "6.2608.5000",
            "baseline_devices": 800000,
            "prior_versions": ["6.2608.5000"],
        },
        "auth_health": {
            "status": "ok",
            "app_version": "6.2609.6000",
            "baseline_version": "6.2608.5000",
            "window_days": 14,
            "scenarios": [
                {
                    "scenario": "Entra MFA PN+CFA",
                    "family": "pn_cfa",
                    "metric": "CompletionRate",
                    "current_pct": 94.2,
                    "baseline_pct": 94.0,
                    "delta_pp": 0.2,
                    "current_volume": 5000,
                    "baseline_volume": 500000,
                    "verdict": "ok",
                },
            ],
            "anomaly_count": 0,
            "watch_count": 0,
        },
        "broker_health": {
            "status": "ok",
            "package_name": "com.azure.authenticator",
            "app_version": "6.2609.6000",
            "baseline_version": "6.2608.5000",
            "window_days": 14,
            "host_scoped": {
                "current_devices": 12000,
                "baseline_devices": 800000,
                "kpis": [
                    {
                        "metric": "DeviceErrorRate",
                        "label": "Device Error Rate",
                        "current_pct": 1.2,
                        "baseline_pct": 1.3,
                        "delta_pp": -0.1,
                        "lower_is_better": True,
                        "current_volume": 12000,
                        "verdict": "ok",
                    }
                ],
                "top_error_movers": [],
            },
            "fleet": None,
            "anomaly_count": 0,
            "watch_count": 0,
        },
        "appcenter": {"status": "not_configured", "detail": "no local token"},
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
    for sid in ("china", "samsung", "ngms"):
        step = next(s for s in partner["steps"] if s["id"] == sid)
        assert step["depends_on"] == ["monitor.bake_prod_100"]
    td = next(s for s in partner["steps"] if s["id"] == "teams_dev")
    assert td["depends_on"] == ["ngms"]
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


def test_bake_stays_in_flight_on_anomalies_and_blocks_day2_auto_complete():
    state = _state()
    # Day 0 (mid-bake) + active Sev2 IcM -> stays InProgress with structured anomaly flag
    icm_flag = bake_beta.build(context(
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
    assert isinstance(icm_flag, InProgress)
    icm_data = icm_flag.updates[0].values
    assert icm_data["verdict"] == "anomaly"
    assert any("777001" in str(a.get("code")) for a in icm_data["anomalies"])
    assert icm_data["report_path"] and Path(icm_data["report_path"]).is_file()

    # Day 2 (bake timer met) + Play rejection -> transitions to Blocked, refuses auto-completion to Done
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
        now=datetime(2026, 9, 16, 19, 0, tzinfo=timezone.utc),
    ))
    assert isinstance(play_rej, Blocked)
    assert "HELD" in play_rej.reason
    assert play_rej.updates[0].values["verdict"] == "anomaly"

    # Play Console ANR >= 0.47% OR Crash >= 1.09% -> flagged anomaly, blocks Day 2 Done
    anr_flag = bake_beta.build(context(
        state,
        inputs=_clean_inputs(
            "Progress_Beta_100", "100% Beta - Play Store",
            play={
                "status": "ok",
                "track": "beta",
                "lifecycle_state": "RELEASE_LIFECYCLE_STATE_PUBLISHED",
                "user_perceived_anr_rate_pct": 0.52,
                "user_perceived_crash_rate_pct": 1.25,
            },
        ),
        now=datetime(2026, 9, 16, 19, 0, tzinfo=timezone.utc),
    ))
    assert isinstance(anr_flag, Blocked)
    codes = {a["code"] for a in anr_flag.updates[0].values["anomalies"]}
    assert {"play_anr_high", "play_crash_high"}.issubset(codes)

    # Kusto Authenticator or Broker regression above volume floor -> flagged anomaly, blocks Day 2 Done
    kusto_flag = bake_beta.build(context(
        state,
        inputs=_clean_inputs(
            "Progress_Beta_100", "100% Beta - Play Store",
            auth_health={
                "status": "ok",
                "app_version": "6.2609.6000",
                "baseline_version": "6.2608.5000",
                "scenarios": [{
                    "scenario": "Passkey WebAuthN Auth",
                    "family": "outcome",
                    "metric": "SuccessRate",
                    "current_pct": 88.0,
                    "baseline_pct": 92.5,
                    "delta_pp": -4.5,
                    "current_volume": 2000,
                    "verdict": "anomaly",
                }],
                "anomaly_count": 1,
                "watch_count": 0,
            },
        ),
        now=datetime(2026, 9, 16, 19, 0, tzinfo=timezone.utc),
    ))
    assert isinstance(kusto_flag, Blocked)
    assert any(a["code"] == "kusto_auth:Passkey WebAuthN Auth" for a in kusto_flag.updates[0].values["anomalies"])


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

    # Prod 50% & Prod 100% allowed on Friday without manager approval when prior bake was clean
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

    # Promoting after a skipped or anomalous bake (even on a Tuesday and even at >=50%) requires manager_approved_by!
    tuesday = datetime(2026, 9, 15, 18, 0, tzinfo=timezone.utc)
    state.set_step("monitor", "bake_prod_25", StepState(
        status="done",
        note="Owner-attested manual completion: Emergency push",
        links=[{"name": "run", "url": BUILD_URL}],
        data={"build_id": "397224001", "verdict": "anomaly", "anomalies": [{"code": "anr_spike"}], "elapsed_business_days": 1, "required_business_days": 2},
    ))
    blocked_anom = prod_50_play_store.build(context(
        state,
        inputs={"run": _stage_run("Progress_Prod_50", "50% Production - Play Store", state="notStarted", result=None)},
        now=tuesday,
        model=prod_50_play_store.PARAMETERS["build"],
    ))
    assert isinstance(blocked_anom, Blocked)
    assert "--manager-approved-by" in blocked_anom.reason

    approved_anom = prod_50_play_store.build(context(
        state,
        inputs={"run": _stage_run("Progress_Prod_50", "50% Production - Play Store", state="notStarted", result=None)},
        now=tuesday,
        parameters={"manager_approved_by": "moghosh@microsoft.com"},
        model=prod_50_play_store.PARAMETERS["build"],
    ))
    assert isinstance(approved_anom, NeedsSkill)
    assert approved_anom.payload["plan"]["manager_approved_by"] == "moghosh@microsoft.com"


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

    from urllib.parse import urlparse

    def fake_403(url, **kwargs):
        if urlparse(url).hostname == "oauth2.googleapis.com":
            return (200, {"access_token": "tok-123"}, "")
        return (403, {"error": {"message": "PERMISSION_DENIED"}}, "HTTP 403")

    pending = PC.collect_play_signals(
        "production", sa_path=str(sa_file), http_fn=fake_403, signer=lambda _b, _k: "fakesig"
    )
    assert pending["status"] == "permission_pending"

    # Valid SA JSON + 200 -> ok with lifecycle_state + ANR/crash percentages
    def fake_200(url, **kwargs):
        if urlparse(url).hostname == "oauth2.googleapis.com":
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
        if urlparse(url).hostname == "oauth2.googleapis.com":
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
        if urlparse(url).hostname == "oauth2.googleapis.com":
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


def test_play_console_http_json_retries_transient_503_and_skips_403(monkeypatch):
    """`_http_json` retries transient 503 responses with backoff, but does not retry 403."""
    import io
    import urllib.error

    sleeps: list[float] = []
    monkeypatch.setattr(PC.time, "sleep", lambda s: sleeps.append(s))

    attempts = {"n": 0}

    class _FakeResp:
        status = 200
        def read(self):
            return b'{"ok": true}'
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=30):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise urllib.error.HTTPError(
                req.full_url, 503, "Service Unavailable", {}, io.BytesIO(b'{"error":{"code":503}}')
            )
        return _FakeResp()

    monkeypatch.setattr(PC.urllib.request, "urlopen", fake_urlopen)
    code, body, detail = PC._http_json("https://example.test/vitals", backoff_sec=0.5)
    assert (code, body, detail) == (200, {"ok": True}, "")
    assert attempts["n"] == 2
    assert sleeps == [0.5]

    # Non-transient 403 must not retry
    attempts["n"] = 0
    sleeps.clear()

    def fake_urlopen_403(req, timeout=30):
        attempts["n"] += 1
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, io.BytesIO(b"{}"))

    monkeypatch.setattr(PC.urllib.request, "urlopen", fake_urlopen_403)
    code, body, detail = PC._http_json("https://example.test/vitals", backoff_sec=0.5)
    assert (code, detail) == (403, "HTTP 403")
    assert attempts["n"] == 1
    assert sleeps == []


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


def test_bake_surfaces_degraded_vpn_and_attaches_anomaly_links():
    state = _state()
    # Play Console status='error' (e.g. KV 401 off-VPN) is flagged `degraded` and blocks Day-2 auto-complete
    waiting = bake_beta.build(context(
        state,
        inputs=_clean_inputs(
            "Progress_Beta_100", "100% Beta - Play Store",
            play={"status": "error", "error_kind": "vpn_or_auth", "track": "beta", "detail": "Key Vault HTTP 401"},
        ),
        now=datetime(2026, 9, 16, 19, 0, tzinfo=timezone.utc),
    ))
    assert isinstance(waiting, Blocked)
    assert "degraded" in waiting.reason.lower() and "vpn" in waiting.reason.lower()
    wdata = waiting.updates[0].values
    assert wdata["verdict"] == "degraded"
    assert wdata["degraded"][0]["key"] == "play_console"
    assert "VPN" in wdata["degraded"][0]["hint"]

    # Blocking IcM stays InProgress, attaches clickable IcM URL + Rollout Report link, and updates history
    icm_url = "https://portal.microsofticm.com/imp/v5/incidents/details/987654/summary"
    flagged = bake_beta.build(context(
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
    assert isinstance(flagged, InProgress)
    assert any(l.get("url") == icm_url for l in flagged.links)
    assert any("Rollout Health Report" in l.get("name", "") for l in flagged.links)
    assert flagged.updates[0].values["drain_count"] >= 2
    hint = bake_beta.remediation_hint("2026-09", "active blocking icm detected")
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


def test_unified_signals_play_issues_kusto_health_and_appcenter(tmp_path):
    """Verify Play errorIssues/reviews, Kusto 13-scenario Auth + Host/Fleet Broker health, and App Center newcrashes."""
    # 1. Play errorIssues (tags net-new via firstAppVersion) & reviews
    def fake_play_http(url, **_kw):
        if "errorIssues:search" in url:
            if "versionCode" in url:
                # Google Play scopes `firstAppVersion` to the filter on version-filtered calls
                return (200, {
                    "errorIssues": [
                        {
                            "type": "CRASH",
                            "cause": "NullPointerException",
                            "location": "com.azure.authenticator.Main.onCreate",
                            "distinctUsers": "42",
                            "errorReportCount": "55",
                            "firstAppVersion": {"versionCode": "202660004"},
                            "lastAppVersion": {"versionCode": "202660004"},
                            "issueUri": "https://play.google.com/console/issue/new1",
                        },
                        {
                            "type": "CRASH",
                            "cause": "Hilt.SwitchingProvider.get0",
                            "location": "ANR binder",
                            "distinctUsers": "14010",
                            "errorReportCount": "14539",
                            "firstAppVersion": {"versionCode": "202660004"},
                            "lastAppVersion": {"versionCode": "202660004"},
                            "issueUri": "https://play.google.com/console/issue/old1",
                        },
                    ]
                }, "")
            # Unfiltered call reveals true historical firstAppVersion
            return (200, {
                "errorIssues": [
                    {
                        "type": "CRASH",
                        "cause": "Hilt.SwitchingProvider.get0",
                        "location": "ANR binder",
                        "distinctUsers": "16749",
                        "errorReportCount": "20000",
                        "firstAppVersion": {"versionCode": "202371743"},
                        "lastAppVersion": {"versionCode": "202660004"},
                        "issueUri": "https://play.google.com/console/issue/old1",
                    },
                    {
                        "type": "CRASH",
                        "cause": "NullPointerException",
                        "location": "com.azure.authenticator.Main.onCreate",
                        "distinctUsers": "42",
                        "errorReportCount": "55",
                        "firstAppVersion": {"versionCode": "202660004"},
                        "lastAppVersion": {"versionCode": "202660004"},
                        "issueUri": "https://play.google.com/console/issue/new1",
                    },
                ]
            }, "")
        if "/reviews" in url:
            return (200, {
                "reviews": [{
                    "comments": [{
                        "userComment": {
                            "starRating": 1,
                            "text": "Crashes after update",
                            "appVersionCode": 202660004,
                            "appVersionName": "6.2609.6000",
                            "androidOsVersion": 34,
                            "device": "Pixel 8",
                        }
                    }]
                }]
            }, "")
        return (404, {}, "HTTP 404")

    code, issues, _ = PC.fetch_error_issues(
        "com.azure.authenticator", "tok", issue_type="CRASH", version_codes=[202660004], http_fn=fake_play_http
    )
    assert code == 200 and len(issues) == 2
    by_uri = {i["issue_uri"]: i for i in issues}
    assert by_uri["https://play.google.com/console/issue/new1"]["is_new_in_version"] is True
    assert by_uri["https://play.google.com/console/issue/old1"]["is_new_in_version"] is False
    assert by_uri["https://play.google.com/console/issue/old1"]["first_version_code"] == 202371743
    revs = PC.fetch_recent_reviews("com.azure.authenticator", "tok", version_codes=[202660004], http_fn=fake_play_http)
    assert revs["status"] == "ok" and revs["low_star_count"] == 1 and revs["version_matched"] == 1

    # 2. Kusto Authenticator 13-scenario health + Broker host/fleet/latency health
    def fake_kusto(_cluster, _db, kql, **_kw):
        if "Entra_PSI_Push_Notification_Registration_MV_V1" in kql:
            return (True, [
                {"Scenario": "Passkey WebAuthN Auth", "AppVersion": "6.2609.6000", "Initiated": 2000, "Succeeded": 1700, "Failed": 300, "SuccessRate": 85.0, "FailureRate": 15.0},
                {"Scenario": "Passkey WebAuthN Auth", "AppVersion": "6.2608.5000", "Initiated": 50000, "Succeeded": 46000, "Failed": 4000, "SuccessRate": 92.0, "FailureRate": 8.0},
            ], "")
        if "Entra_MSA_Push_Notification_And_CheckForAuth_Results_MV_V1" in kql:
            return (True, [
                {"Scenario": "Entra MFA PN+CFA", "AppVersion": "6.2609.6000", "Initiated": 5000, "Completed": 4700, "Approved": 4500, "Denied": 200, "Error": 10, "CompletionRate": 94.0, "ErrorRate": 0.21, "ApprovedRate": 95.5},
                {"Scenario": "Entra MFA PN+CFA", "AppVersion": "6.2608.5000", "Initiated": 100000, "Completed": 94100, "Approved": 90000, "Denied": 4100, "Error": 200, "CompletionRate": 94.1, "ErrorRate": 0.21, "ApprovedRate": 95.4},
            ], "")
        if "active_broker_package_name" in kql and "shareDeltaPp" not in kql:
            return (True, [
                {"AppInfo_Version": "6.2609.6000", "TotalDevices": 4000, "DevicesWithError": 200, "DeviceErrorRate": 5.0, "SilentReqReliability": 98.5, "SilentDevReliability": 97.5, "InteractiveReqReliability": 96.0, "InteractiveDevReliability": 95.0},
                {"AppInfo_Version": "6.2608.5000", "TotalDevices": 50000, "DevicesWithError": 1000, "DeviceErrorRate": 2.0, "SilentReqReliability": 98.6, "SilentDevReliability": 97.6, "InteractiveReqReliability": 96.1, "InteractiveDevReliability": 95.1},
            ], "")
        if "shareDeltaPp" in kql:
            return (True, [{"error_code": "invalid_grant", "firstDevs": 100, "secondDevs": 500, "firstReqs": 200, "secondReqs": 1000, "firstShare": 2.5, "secondShare": 1.0, "shareDeltaPp": 1.5}], "")
        if "PerfStatsUpdated" in kql:
            return (True, [
                {"broker_version": "16.6.0", "Percentile": "P50", "LatencyMs": 120},
                {"broker_version": "16.5.0", "Percentile": "P50", "LatencyMs": 115},
            ], "")
        if "broker_version in (vers)" in kql:
            return (True, [
                {"broker_version": "16.6.0", "TotalDevices": 4000, "DeviceErrorRate": 2.1, "SilentDevReliability": 98.0, "InteractiveDevReliability": 96.0},
                {"broker_version": "16.5.0", "TotalDevices": 50000, "DeviceErrorRate": 2.0, "SilentDevReliability": 98.1, "InteractiveDevReliability": 96.0},
            ], "")
        return (True, [], "")

    ah = RS.query_authenticator_health("6.2609.6000", "6.2608.5000", query_fn=fake_kusto)
    assert ah["status"] == "ok" and len(ah["scenarios"]) == 13 and ah["anomaly_count"] == 1
    bh = RS.query_broker_health(
        "6.2609.6000", "6.2608.5000", broker_version="16.6.0", baseline_broker_version="16.5.0", query_fn=fake_kusto
    )
    assert bh["status"] == "ok" and bh["anomaly_count"] == 1
    assert bh["host_scoped"]["top_error_movers"][0]["error_code"] == "invalid_grant"
    assert bh["fleet"]["latency"][0]["delta_ms"] == 5

    # 3. Optional App Center crashes + newcrashes anti-join
    tok_file = tmp_path / "ac.token"
    tok_file.write_text("fake-ac-token", encoding="utf-8")

    def fake_ac(url, _tok):
        if "version=6.2609.6000" in url:
            return (200, {"errorGroups": [
                {"errorGroupId": "g1", "exceptionType": "NPE", "codeRaw": "com.ms.NewCrash.run", "count": 40, "deviceCount": 30},
                {"errorGroupId": "g2", "exceptionType": "IOE", "codeRaw": "com.ms.OldCrash.run", "count": 10, "deviceCount": 8},
            ]}, "")
        return (200, {"errorGroups": [
            {"errorGroupId": "b1", "exceptionType": "IOE", "codeRaw": "com.ms.OldCrash.run", "count": 100, "deviceCount": 80},
        ]}, "")

    ac = RS.query_appcenter_crashes(
        "6.2609.6000", "6.2608.5000", current_devices=10_000, baseline_devices=100_000,
        token_path=str(tok_file), http_fn=fake_ac,
    )
    assert ac["status"] == "ok" and ac["new_java_crash_count"] == 1 and ac["rate_ratio"] == 5.0


def test_bake_owner_only_alerts_partner_decoupling_and_ai_triggers(tmp_path, monkeypatch):
    """Verify owner-only anomaly/VPN emails, deduplication, recovery, partner HOLD decoupling,
    Tier 2 AI scheduling triggers, and console_rpc bake report wiring."""
    from orchestrator import auth_rollout_email as ARE, board_view as BV, drain as DR
    from orchestrator.commands import console_rpc as CRPC

    runs_root = str(tmp_path / "runs")
    state = _active_step(
        ReleaseState(release_id="mon-alert", owner_email="owner@microsoft.com", ccd="2026-09-09", timezone="America/Los_Angeles"),
        "monitor", "bake_beta",
    )
    state.versions = {"authenticator": "release/2026/09/10", "broker": "16.6.0"}
    state.pipeline_runs = {"final_auth": {"authenticator_version": "6.2609.6000"}}
    state.set_step("monitor", "bake_beta", StepState(
        status="in_flight",
        note="bake_beta: baking with degraded VPN",
        data={
            "checked_at": "2026-09-15T18:00:00+00:00",
            "stage_name": "100% Beta - Play Store",
            "app_version": "6.2609.6000",
            "elapsed_business_days": 1,
            "required_business_days": 2,
            "verdict": "degraded",
            "alert_signature": "sha256:degvpn1111111111",
            "anomalies": [],
            "degraded": [{"key": "play_console", "source": "play_console", "detail": "Key Vault HTTP 401", "hint": "Connect to MSFT VPN", "error_kind": "vpn_or_auth"}],
            "drain_count": 1,
        },
    ))
    C.save_state(state, runs_root, "mon-alert")

    sent_emails = []
    def fake_mcp(server, tool, args):
        sent_emails.append((server, tool, args))
        return {"ok": True, "id": f"msg-{len(sent_emails)}"}

    now_tue = datetime(2026, 9, 15, 18, 0, tzinfo=timezone.utc)
    _, orch = C.load_orch(runs_root, "mon-alert", CONFIG, now_tue)

    # 1. Degraded VPN signal sends owner-only unified `[🔵 Action Needed]` CTA email immediately
    snap1 = DR.capture_snapshot(orch)
    waiting1 = DR.classify_waiting(orch, now_tue, runs_root=runs_root, config_path=CONFIG)
    _, res1 = DR.evaluate_risk_and_cta(
        orch, snap1, [], waiting1,
        runs_root=runs_root, config_path=CONFIG, now_utc=now_tue,
        deliver=True, trigger="scheduled", mcp_caller=fake_mcp,
    )
    assert res1["sent"] is True and res1["reason"] == "immediate_new_bake_degraded"
    assert "[🔵 Action Needed] Release mon-alert — " in res1["subject"]
    assert sent_emails[-1][2]["to"] == ["owner@microsoft.com"]
    assert "VPN" in sent_emails[-1][2]["body"]

    # 2. Same signature 2h later -> deduplicated (no duplicate email)
    t2 = datetime(2026, 9, 15, 20, 0, tzinfo=timezone.utc)
    _, orch2 = C.load_orch(runs_root, "mon-alert", CONFIG, t2)
    _, res2 = DR.evaluate_risk_and_cta(
        orch2, DR.capture_snapshot(orch2), [], DR.classify_waiting(orch2, t2, runs_root=runs_root, config_path=CONFIG),
        runs_root=runs_root, config_path=CONFIG, now_utc=t2,
        deliver=True, trigger="scheduled", mcp_caller=fake_mcp,
    )
    assert res2["sent"] is False
    assert len(sent_emails) == 1

    # 3. New anomaly detected 2h later (<24h!) -> sends IMMEDIATELY on the exact same email thread
    t3 = datetime(2026, 9, 15, 22, 0, tzinfo=timezone.utc)
    st3, orch3 = C.load_orch(runs_root, "mon-alert", CONFIG, t3)
    d3 = dict(st3.get_step("monitor", "bake_beta").data)
    d3["verdict"] = "anomaly"
    d3["alert_signature"] = "sha256:anom222222222222"
    d3["anomalies"] = [{
        "source": "play_console",
        "code": "play_new_anr",
        "title": "New Play ANR: mainProcessInit",
        "detail": "15,453 users affected",
        "url": "https://play.google.com/console/anr",
    }]
    st3.set_step("monitor", "bake_beta", StepState(status="in_flight", note="bake_beta: anomaly", data=d3))
    C.save_state(st3, runs_root, "mon-alert")
    _, res3 = DR.evaluate_risk_and_cta(
        orch3, DR.capture_snapshot(orch3), [], DR.classify_waiting(orch3, t3, runs_root=runs_root, config_path=CONFIG),
        runs_root=runs_root, config_path=CONFIG, now_utc=t3,
        deliver=True, trigger="scheduled", mcp_caller=fake_mcp,
    )
    assert res3["sent"] is True and res3["reason"] == "immediate_new_bake_anomaly"
    assert res3["subject"] == res1["subject"]  # Same Outlook thread!
    assert "New Play ANR: mainProcessInit" in sent_emails[-1][2]["body"]
    assert len(sent_emails) == 2

    # 4. Second distinct anomaly detected 1h later (still <24h!) -> sends IMMEDIATELY again on same thread
    t4 = datetime(2026, 9, 15, 23, 0, tzinfo=timezone.utc)
    st4, orch4 = C.load_orch(runs_root, "mon-alert", CONFIG, t4)
    d4 = dict(st4.get_step("monitor", "bake_beta").data)
    d4["alert_signature"] = "sha256:anom333333333333"
    d4["anomalies"] = list(d4["anomalies"]) + [{
        "source": "kusto_auth",
        "code": "passkey_drop",
        "title": "Passkey reliability -4.2 pp",
        "detail": "Regressed vs baseline",
    }]
    st4.set_step("monitor", "bake_beta", StepState(status="in_flight", note="bake_beta: 2 anomalies", data=d4))
    C.save_state(st4, runs_root, "mon-alert")
    _, res4 = DR.evaluate_risk_and_cta(
        orch4, DR.capture_snapshot(orch4), [], DR.classify_waiting(orch4, t4, runs_root=runs_root, config_path=CONFIG),
        runs_root=runs_root, config_path=CONFIG, now_utc=t4,
        deliver=True, trigger="scheduled", mcp_caller=fake_mcp,
    )
    assert res4["sent"] is True and res4["reason"] == "immediate_new_bake_anomaly"
    assert res4["subject"] == res1["subject"]
    assert "Passkey reliability -4.2 pp" in sent_emails[-1][2]["body"]
    assert len(sent_emails) == 3

    # 5. Tier 2 AI triggers daily on business day AND on new anomaly
    ai_daily = DR._pending_bake_ai_targets(orch)
    assert len(ai_daily) == 1 and ai_daily[0]["trigger_reason"] == "daily"

    # 4. record_bake_ai_triage persists AI synthesis and updates board_view.bake_reports
    rec_ai = CRPC.handle_rpc(
        "record_bake_ai_triage",
        {
            "release": "mon-alert",
            "step": "bake_beta",
            "trigger": "daily",
            "verdict": "WATCH",
            "summary": "VPN degraded Play vitals; Kusto MVs remain stable.",
            "causal_findings": ["Play Console offline due to VPN"],
            "recommended_actions": ["Connect to MSFT VPN and refresh"],
        },
        runs_root=runs_root,
        config_path=CONFIG,
    )
    assert rec_ai["ok"] is True
    assert len(rec_ai["snapshot"]["bake_reports"]) == 1
    assert rec_ai["snapshot"]["bake_reports"][0]["ai_triage"]["verdict"] == "WATCH"

    # 5. Partner rollout email does NOT auto-broadcast on bake HOLD/blocked
    st_hold, orch_hold = C.load_orch(runs_root, "mon-alert", CONFIG, now_tue)
    st_hold.set_step("monitor", "bake_beta", StepState(status="blocked", note="HOLD — IcM #999"))
    ar_res = ARE.evaluate_and_deliver_auth_rollout_status(
        orch_hold, runs_root=runs_root, config_path=CONFIG, now_utc=now_tue, deliver=True, mcp_caller=fake_mcp
    )
    assert ar_res["sent"] is False and ar_res["reason"] == "hold_requires_owner_confirmation"


def test_play_console_beta_cross_track_production_baseline_and_bake_override(tmp_path):
    """Verify Beta Play vitals fall back to `production` track for baseline comparison, and
    `--param baseline_version=...` overrides and persists on `monitor.bake_*`."""
    sa_file = tmp_path / "sa.json"
    sa_file.write_text(json.dumps({
        "client_email": "monitor@example.iam.gserviceaccount.com",
        "private_key": "-----BEGIN PRIVATE KEY-----\nFAKE\n-----END PRIVATE KEY-----\n",
    }), encoding="utf-8")

    def fake_beta_http(url, **kwargs):
        if urlparse(url).hostname == "oauth2.googleapis.com":
            return (200, {"access_token": "tok"}, "")
        if "tracks/beta/releases" in url:
            return (200, {
                "releases": [{
                    "releaseName": "6.2612.8206",
                    "track": "beta",
                    "releaseLifecycleState": "RELEASE_LIFECYCLE_STATE_PUBLISHED",
                    "activeArtifacts": [{"versionCode": 202682061}],
                }]
            }, "")
        if "tracks/production/releases" in url:
            return (200, {
                "releases": [{
                    "releaseName": "6.2611.7583",
                    "track": "production",
                    "releaseLifecycleState": "RELEASE_LIFECYCLE_STATE_PUBLISHED",
                    "activeArtifacts": [{"versionCode": 202675831}],
                }]
            }, "")
        if "anrRateMetricSet:query" in url:
            body = json.loads(kwargs["body"].decode("utf-8"))
            is_base = "202675831" in str(body.get("filter") or "")
            val = "0.0004" if is_base else "0.0005"
            return (200, {"rows": [{"metrics": [{"metric": "userPerceivedAnrRate", "decimalValue": {"value": val}}]}]}, "")
        if "crashRateMetricSet:query" in url:
            body = json.loads(kwargs["body"].decode("utf-8"))
            is_base = "202675831" in str(body.get("filter") or "")
            val = "0.0003" if is_base else "0.0004"
            return (200, {"rows": [{"metrics": [{"metric": "userPerceivedCrashRate", "decimalValue": {"value": val}}]}]}, "")
        return (200, {"rows": []}, "")

    res = PC.collect_play_signals(
        "beta",
        version_name="6.2612.8206",
        baseline_version_name="6.2611.7583",
        sa_path=str(sa_file),
        http_fn=fake_beta_http,
        signer=lambda _b, _k: "sig",
    )
    assert res["status"] == "ok"
    assert res["baseline_release_name"] == "6.2611.7583"
    assert res["baseline_anr_rate_pct"] == 0.04
    assert res["baseline_crash_rate_pct"] == 0.03

    # Manual `baseline_version` parameter override on bake_beta + persistence across drains
    state = _state()
    out1 = bake_beta.build(context(
        state,
        inputs=_clean_inputs("Progress_Beta_100", "100% Beta - Play Store"),
        now=datetime(2026, 9, 15, 19, 0, tzinfo=timezone.utc),
        parameters={"baseline_version": "6.2607.4000"},
        model=bake_beta.PARAMETERS["build"],
    ))
    assert isinstance(out1, InProgress)
    d1 = out1.updates[0].values
    assert d1["baseline_version"] == "6.2607.4000"
    assert d1["baseline_source"] == "manual_override"
    assert d1["baseline_override"] == "6.2607.4000"

    # Subsequent drain with no parameter preserves pinned override
    state.set_step("monitor", "bake_beta", StepState(status="in_flight", data=d1))
    out2 = bake_beta.build(context(
        state,
        inputs=_clean_inputs("Progress_Beta_100", "100% Beta - Play Store"),
        now=datetime(2026, 9, 15, 21, 0, tzinfo=timezone.utc),
        model=bake_beta.PARAMETERS["build"],
    ))
    assert out2.updates[0].values["baseline_version"] == "6.2607.4000"
    assert out2.updates[0].values["baseline_source"] == "manual_override"


def test_bake_tiered_play_new_issue_impact_gating():
    """Low-impact NEW Play clusters stay Watch (allowing Day-2 Done); high-impact rate or >=5k users escalate to Anomaly."""
    state = _state()
    day2 = datetime(2026, 9, 16, 19, 0, tzinfo=timezone.utc)

    # 1. Huge fleet (90M) + 600-user NEW crash (0.0007% < 0.05% and < 5k) -> Watch only, Day-2 clears to Done
    low_res = bake_beta.build(context(
        state,
        inputs=_clean_inputs(
            "Progress_Beta_100", "100% Beta - Play Store",
            play={
                "status": "ok", "track": "beta", "lifecycle_state": "RELEASE_LIFECYCLE_STATE_PUBLISHED",
                "user_perceived_anr_rate_pct": 0.05, "user_perceived_crash_rate_pct": 0.04,
                "distinct_users": 90_000_000,
                "top_crash_issues": [{
                    "type": "CRASH", "cause": "MainActivity.onStop", "location": "IllegalStateException",
                    "distinct_users": 600, "error_report_count": 700, "first_version_code": 202675831,
                    "is_new_in_version": True, "issue_uri": "https://play/issue/low",
                }],
                "top_anr_issues": [], "new_issue_count": 1,
            },
        ),
        now=day2,
    ))
    assert isinstance(low_res, Done)
    assert low_res.updates[0].values["verdict"] == "watch"
    assert low_res.updates[0].values["anomalies"] == []

    # 2. Beta-sized cohort (100k) + 80-user NEW crash (0.08% >= 0.05% and >= 50) -> Anomaly, blocks Day-2 Done
    beta_res = bake_beta.build(context(
        state,
        inputs=_clean_inputs(
            "Progress_Beta_100", "100% Beta - Play Store",
            play={
                "status": "ok", "track": "beta", "lifecycle_state": "RELEASE_LIFECYCLE_STATE_PUBLISHED",
                "user_perceived_anr_rate_pct": 0.05, "user_perceived_crash_rate_pct": 0.04,
                "distinct_users": 100_000,
                "top_crash_issues": [{
                    "type": "CRASH", "cause": "NewFeature.crash", "location": "NPE",
                    "distinct_users": 80, "error_report_count": 120, "first_version_code": 202682061,
                    "is_new_in_version": True, "issue_uri": "https://play/issue/beta",
                }],
                "top_anr_issues": [], "new_issue_count": 1,
            },
        ),
        now=day2,
    ))
    assert isinstance(beta_res, Blocked)
    assert beta_res.updates[0].values["verdict"] == "anomaly"
    assert any(a["code"].startswith("play_new_issue:crash") for a in beta_res.updates[0].values["anomalies"])

    # 3. Huge fleet (90M) + 16k-user NEW ANR (>= 5,000 absolute safety net) -> Anomaly, blocks Day-2 Done
    abs_res = bake_beta.build(context(
        state,
        inputs=_clean_inputs(
            "Progress_Beta_100", "100% Beta - Play Store",
            play={
                "status": "ok", "track": "beta", "lifecycle_state": "RELEASE_LIFECYCLE_STATE_PUBLISHED",
                "user_perceived_anr_rate_pct": 0.05, "user_perceived_crash_rate_pct": 0.04,
                "distinct_users": 90_000_000,
                "top_anr_issues": [{
                    "type": "APPLICATION_NOT_RESPONDING", "cause": "PhoneFactorApplication.mainProcessInit",
                    "location": "ANR binder", "distinct_users": 16_000, "error_report_count": 20_000,
                    "first_version_code": 202675831, "is_new_in_version": True, "issue_uri": "https://play/issue/big",
                }],
                "top_crash_issues": [], "new_issue_count": 1,
            },
        ),
        now=day2,
    ))
    assert isinstance(abs_res, Blocked)
    assert any(a["code"].startswith("play_new_issue:anr") for a in abs_res.updates[0].values["anomalies"])


def test_play_console_and_kusto_partial_failures_fail_closed_and_block_day2(tmp_path):
    """Verify Play track version mismatch, crashRateMetricSet failure, partial Play Vitals/errorIssues
    errors, and partial Kusto MV errors all fail closed into `degraded` and hold Day-2 auto-complete."""
    sa_file = tmp_path / "sa.json"
    sa_file.write_text(json.dumps({
        "client_email": "monitor@example.iam.gserviceaccount.com",
        "private_key": "-----BEGIN PRIVATE KEY-----\nFAKE\n-----END PRIVATE KEY-----\n",
    }), encoding="utf-8")

    # 1. Version not found on track -> never falls back to monitoring last month's release
    def fake_old_release_only(url, **_kw):
        if urlparse(url).hostname == "oauth2.googleapis.com":
            return (200, {"access_token": "tok"}, "")
        if "tracks/production/releases" in url:
            return (200, {
                "releases": [{
                    "releaseName": "6.2608.5000",
                    "track": "production",
                    "releaseLifecycleState": "RELEASE_LIFECYCLE_STATE_PUBLISHED",
                    "activeArtifacts": [{"versionCode": 202650001}],
                }]
            }, "")
        return (500, {}, "HTTP 500")

    mismatch = PC.collect_play_signals(
        "production",
        version_name="6.2609.6000",
        sa_path=str(sa_file),
        http_fn=fake_old_release_only,
        signer=lambda _b, _k: "sig",
    )
    assert mismatch["status"] == "version_not_found"
    assert mismatch["version_matched"] is False
    assert mismatch["available_releases"] == ["6.2608.5000"]

    # 2. crashRateMetricSet failure fails fetch_vitals_rates instead of silently returning crash_rate=None
    def fake_crash_500(url, **_kw):
        if urlparse(url).hostname == "oauth2.googleapis.com":
            return (200, {"access_token": "tok"}, "")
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
            return (200, {"rows": [{"metrics": [{"metric": "userPerceivedAnrRate", "decimalValue": {"value": "0.001"}}]}]}, "")
        if "crashRateMetricSet:query" in url:
            return (500, {}, "HTTP 500")
        return (500, {}, "HTTP 500")

    vitals_partial = PC.collect_play_signals(
        "production",
        version_name="6.2609.6000",
        sa_path=str(sa_file),
        http_fn=fake_crash_500,
        signer=lambda _b, _k: "sig",
    )
    assert vitals_partial["status"] == "ok"
    assert "crashRateMetricSet" in vitals_partial["vitals_status"]

    # 3. Day-2 bake MUST transition to Blocked (`degraded`) when Play vitals_status != ok or error_issues_status != ok
    state = _state()
    day2 = datetime(2026, 9, 16, 19, 0, tzinfo=timezone.utc)
    res_vitals = bake_beta.build(context(
        state,
        inputs=_clean_inputs("Progress_Beta_100", "100% Beta - Play Store", play=vitals_partial),
        now=day2,
    ))
    assert isinstance(res_vitals, Blocked)
    assert res_vitals.updates[0].values["verdict"] == "degraded"
    assert any(d["key"] == "play_console_vitals" for d in res_vitals.updates[0].values["degraded"])

    res_mismatch = bake_beta.build(context(
        state,
        inputs=_clean_inputs("Progress_Beta_100", "100% Beta - Play Store", play=mismatch),
        now=day2,
    ))
    assert isinstance(res_mismatch, Blocked)
    assert res_mismatch.updates[0].values["verdict"] == "degraded"

    # 4. Partial Kusto Authenticator MV failure (`partial_error`) blocks Day-2 auto-complete
    auth_partial = RS.query_authenticator_health(
        "6.2609.6000",
        "6.2608.5000",
        query_fn=lambda _c, _d, kql, **_kw: (
            (False, [], "Kusto timeout on Reg MVs")
            if "Passkey_WebAuthN_Registration_MV_V1" in kql
            else (True, [], "")
        ),
    )
    assert auth_partial["status"] == "ok" and "Kusto timeout" in auth_partial["partial_error"]
    res_kusto = bake_beta.build(context(
        state,
        inputs=_clean_inputs("Progress_Beta_100", "100% Beta - Play Store", auth_health=auth_partial),
        now=day2,
    ))
    assert isinstance(res_kusto, Blocked)
    assert res_kusto.updates[0].values["verdict"] == "degraded"
    assert any(d["key"] == "kusto_auth_partial" for d in res_kusto.updates[0].values["degraded"])

    # 5. Partial Kusto Broker error-movers failure sets `partial_error` and blocks Day-2 auto-complete
    broker_partial = RS.query_broker_health(
        "6.2609.6000",
        "6.2608.5000",
        query_fn=lambda _c, _d, kql, **_kw: (
            (False, [], "ErrorStatsMetrics timeout")
            if "shareDeltaPp" in kql
            else (True, [
                {"AppInfo_Version": "6.2609.6000", "TotalDevices": 4000, "DevicesWithError": 40, "DeviceErrorRate": 1.0,
                 "SilentReqReliability": 99.0, "SilentDevReliability": 99.0, "InteractiveReqReliability": 99.0, "InteractiveDevReliability": 99.0},
                {"AppInfo_Version": "6.2608.5000", "TotalDevices": 50000, "DevicesWithError": 500, "DeviceErrorRate": 1.0,
                 "SilentReqReliability": 99.0, "SilentDevReliability": 99.0, "InteractiveReqReliability": 99.0, "InteractiveDevReliability": 99.0},
            ], "")
        ),
    )
    assert broker_partial["status"] == "ok" and "error movers" in broker_partial["partial_error"]
    res_broker = bake_beta.build(context(
        state,
        inputs=_clean_inputs("Progress_Beta_100", "100% Beta - Play Store", broker_health=broker_partial),
        now=day2,
    ))
    assert isinstance(res_broker, Blocked)
    assert res_broker.updates[0].values["verdict"] == "degraded"
    assert any(d["key"] == "kusto_broker_partial" for d in res_broker.updates[0].values["degraded"])


def test_bake_report_strips_javascript_urls_from_ai_and_external_links():
    """Verify `_bake_report.render_bake_report_html` refuses `javascript:` URLs in href attributes."""
    from steps.monitor import _bake_report as BR

    html = BR.render_bake_report_html(
        {
            "release_id": "2026-12",
            "step_id": "bake_beta",
            "verdict": "anomaly",
            "anomalies": [{"source": "play_console", "title": "Bad", "detail": "x", "url": "javascript:alert(1)"}],
            "play_console": {
                "status": "ok",
                "top_crash_issues": [{
                    "type": "CRASH",
                    "cause": "NPE",
                    "location": "Main",
                    "distinct_users": 10,
                    "error_report_count": 12,
                    "issue_uri": "javascript:alert(2)",
                }],
            },
            "icms": {
                "status": "ok",
                "blocking": [{"id": "123", "severity": 2, "title": "Inc", "url": "javascript:alert(3)"}],
            },
            "ai_triage": {
                "verdict": "HOLD",
                "summary": "Review",
                "code_attributions": [{
                    "target": "Crash",
                    "originator": "Auth",
                    "mechanism": "NPE",
                    "likely_prs": [{"ref": "PR#1", "url": "javascript:alert(4)", "confidence": "HIGH"}],
                }],
            },
        },
        [],
    )
    assert "javascript:" not in html.lower()


def test_bake_rerun_evicts_cached_data_and_persisted_artifacts(tmp_path, monkeypatch):
    """Verify `monitor.bake_*` rerun evicts cached step data AND persisted snapshot/history/HTML files."""
    from orchestrator.engine import Orchestrator
    from steps.monitor import _bake_report as BR

    reports_dir = tmp_path / "reports"
    monkeypatch.setenv("RELEASE_AGENT_REPORTS_DIR", str(reports_dir))

    st = _active_step(
        ReleaseState(release_id="evict-bake", owner_email="owner@microsoft.com", ccd="2026-09-09"),
        "monitor", "bake_beta",
    )
    st.set_step("monitor", "bake_beta", StepState(
        status="done",
        data={"verdict": "healthy", "baseline_version": "6.2608.5000", "drain_count": 3},
    ))
    BR.write_snapshot("evict-bake", "bake_beta", {"verdict": "healthy"})
    BR.append_history_entry("evict-bake", "bake_beta", {"verdict": "healthy"})
    BR.html_report_path("evict-bake", "bake_beta").write_text("<html>stale</html>", encoding="utf-8")
    assert BR.snapshot_file_path("evict-bake", "bake_beta").is_file()
    assert BR.history_file_path("evict-bake", "bake_beta").is_file()
    assert BR.html_report_path("evict-bake", "bake_beta").is_file()

    orch = Orchestrator(CONFIG, st, step_defaults={})
    res = orch.reopen("monitor", "bake_beta", "Rerun against updated baseline")
    assert res.changed is True
    rec = st.get_step("monitor", "bake_beta")
    assert rec.status == "pending"
    assert "verdict" not in rec.data and "baseline_version" not in rec.data
    assert not BR.snapshot_file_path("evict-bake", "bake_beta").exists()
    assert not BR.history_file_path("evict-bake", "bake_beta").exists()
    assert not BR.html_report_path("evict-bake", "bake_beta").exists()


def test_bake_remediation_hint_omits_retry_for_anomaly_and_invalid_param_holds():
    """Active anomaly, Play ANR spike, and invalid-param holds must not suggest a useless Retry Step."""
    from orchestrator.remediation import step_remediation

    anomaly_reason = (
        "bake_beta: Bake window met, but auto-completion is HELD by 1 active anomaly(ies) "
        "(New Play ANR: com.azure.authenticator.PhoneFactorApplication.mainProcessInit (15,453 users); "
        "bake 2/2 biz day(s)). Resolve or override via **Mark Complete**."
    )
    rem_anomaly = step_remediation(
        "2026-12-07",
        "monitor",
        "bake_beta",
        anomaly_reason,
        available_actions={"open_link", "retry_step", "complete_manually", "diagnose_ai"},
        links=[{"name": "New Play ANR", "url": "https://play.google.com/console/anr"}],
    )
    assert "Could not evaluate" not in rem_anomaly["headline"]
    assert "anomaly" in rem_anomaly["headline"].lower()
    action_ids = [a["id"] for a in rem_anomaly["actions"]]
    assert "retry_step" not in action_ids
    assert "complete_manually" in action_ids
    assert "diagnose_ai" in action_ids

    degraded_reason = (
        "bake_beta: Bake window met, but auto-completion is HELD because 1 signal(s) are degraded "
        "(kusto_auth; bake 2/2 biz day(s)). Check MSFT VPN / `az login` and retry, or override via **Mark Complete**."
    )
    rem_degraded = step_remediation(
        "2026-12-07",
        "monitor",
        "bake_beta",
        degraded_reason,
        available_actions={"open_link", "retry_step", "complete_manually", "diagnose_ai"},
    )
    assert "Could not evaluate" not in rem_degraded["headline"]
    assert "degraded" in rem_degraded["headline"].lower()
    deg_ids = [a["id"] for a in rem_degraded["actions"]]
    assert "retry_step" in deg_ids
    assert "complete_manually" in deg_ids

    anr_hint = bake_beta.remediation_hint("2026-12-07", "Play ANR rate exceeded threshold")
    assert anr_hint is not None
    assert "retry_step" not in anr_hint.recommended_actions
    assert "complete_manually" in anr_hint.recommended_actions

    invalid_param_hint = bake_beta.remediation_hint("2026-12-07", "bake_beta: invalid baseline_version parameter 'bad'.")
    assert invalid_param_hint is not None
    assert "retry_step" not in invalid_param_hint.recommended_actions

    stage_fail_hint = bake_beta.remediation_hint(
        "2026-12-07", "bake_beta: '100% Beta - Play Store' finished with result='failed'"
    )
    assert stage_fail_hint is not None
    assert "retry_step" in stage_fail_hint.recommended_actions


def test_auth_rollout_email_preserves_user_count_and_publish_date_after_manual_bake_override():
    """Manual override (`complete_manually`) clears `bake_beta.data` and archives it in `task_attempts.history`;
    `auth_rollout_email` and `board_view` must still recover the observed user count & Play vitals."""
    from orchestrator import auth_rollout_email as ARE, board_view as BV
    from orchestrator.engine import Orchestrator

    state = _active_step(
        ReleaseState(release_id="2026-12-07", owner_email="owner@microsoft.com", ccd="2026-12-07", timezone="America/Los_Angeles"),
        "monitor", "bake_beta",
    )
    state.versions = {"authenticator": "release/2026/12/08", "broker": "16.8.1"}
    state.pipeline_runs = {"final_auth": {"authenticator_version": "6.2611.7583", "build_id": "190967730"}}
    state.set_step("rollout_start", "beta_play_store", StepState(
        status="done",
        completed_at="2026-12-15T06:50:00+00:00",
    ))
    state.set_step("monitor", "bake_beta", StepState(
        status="blocked",
        note="bake_beta: Bake window met, held by anomaly",
        data={
            "checked_at": "2026-12-16T20:15:00+00:00",
            "app_version": "6.2611.7583",
            "adoption": {
                "status": "ok",
                "mode": "fleet_share",
                "version_devices": 85987364,
                "adoption_pct": 88.2,
            },
            "play_console": {
                "status": "ok",
                "lifecycle_state": "RELEASE_LIFECYCLE_STATE_PUBLISHED",
                "user_perceived_anr_rate_pct": 0.05,
                "user_perceived_crash_rate_pct": 0.04,
            },
            "icms": {"status": "ok", "blocking": []},
        },
    ))

    orch = Orchestrator(CONFIG, state, step_defaults={})
    tr = orch.complete_manually("monitor", "bake_beta", note="Known ANR; approved to advance", confirmed_by="owner@microsoft.com")
    assert tr.changed is True
    assert state.get_step("monitor", "bake_beta").data == {}

    # Promote to Prod 5% while bake_prod_5 hasn't fetched adoption yet
    state.set_step("monitor", "prod_5_play_store", StepState(
        status="done",
        completed_at="2026-12-16T20:55:00+00:00",
    ))
    state.set_step("monitor", "bake_prod_5", StepState(
        status="in_flight",
        data={"checked_at": "2026-12-16T20:56:00+00:00", "stage_state": "pending"},
    ))

    composed = ARE.compose(state, to=["owner@microsoft.com"], cc=[], subject_prefix="[TEST] ")
    rows_by_id = {r["id"]: r for r in composed["model"]["rows"]}
    beta_row = rows_by_id["beta_100"]
    prod5_row = rows_by_id["prod_5"]

    # Beta 100% keeps its archived user count, Play vitals, and Dec 14 publish timestamp
    assert "Number of users: 85,987,364 (88.2% of 7d fleet)." in beta_row["notes"]
    assert "ANR 0.05%" in beta_row["notes"]
    assert "December 14, 2026" in beta_row["date"]

    # Prod 5% clearly indicates rollout initiated while Play propagation is pending
    assert "Rollout initiated — user count pending Play Store propagation." in prod5_row["notes"]

    # Once bake_prod_5 observes adoption, Prod 5% shows the eligible-pool user count
    state.set_step("monitor", "bake_prod_5", StepState(
        status="in_flight",
        data={
            "checked_at": "2026-12-17T16:00:00+00:00",
            "adoption": {
                "status": "ok",
                "mode": "eligible_pool",
                "version_devices": 1250000,
                "adoption_pct": 25.6,
            },
        },
    ))
    composed2 = ARE.compose(state, to=["owner@microsoft.com"], cc=[], subject_prefix="[TEST] ")
    prod5_row2 = {r["id"]: r for r in composed2["model"]["rows"]}["prod_5"]
    assert "Number of users: 1,250,000 (25.6% of eligible pool)." in prod5_row2["notes"]

    # board_view._collect_bake_reports also retains beta_100 metrics after manual override
    reports = {r["step_id"]: r for r in BV._collect_bake_reports(state)}
    assert "bake_beta" in reports
    assert reports["bake_beta"]["adoption_pct"] == 88.2
    assert reports["bake_beta"]["play_anr_pct"] == 0.05


def test_appcenter_rejects_untrusted_nextlink_and_broker_kql_guards_zero_division(tmp_path):
    """Verify App Center never sends X-API-Token to untrusted `nextLink` hosts and Broker KQL guards zero denominators."""
    tok_file = tmp_path / "ac.token"
    tok_file.write_text("secret-ac-token", encoding="utf-8")
    seen_urls = []

    def evil_nextlink_http(url, _tok):
        seen_urls.append(url)
        return (200, {"errorGroups": [], "nextLink": "https://evil.example.com/steal-token"}, "")

    res = RS.query_appcenter_crashes(
        "6.2609.6000", "6.2608.5000", token_path=str(tok_file), http_fn=evil_nextlink_http
    )
    assert res["status"] == "error" and "untrusted App Center nextLink host" in res["detail"]
    assert len(seen_urls) == 1 and "evil.example.com" not in seen_urls[0]

    captured_kqls = []
    def capture_kql(_c, _d, kql, **_kw):
        captured_kqls.append(kql)
        return (True, [], "")

    RS.query_broker_health(
        "6.2609.6000", "6.2608.5000", broker_version="16.6.0", baseline_broker_version="16.5.0",
        query_fn=capture_kql,
    )
    host_kql = next(q for q in captured_kqls if "SilentReqReliability" in q)
    fleet_kql = next(q for q in captured_kqls if "broker_version in (vers)" in q and "SilentDevReliability" in q)
    assert "case(totalDev > 0" in host_kql and "case(sAllReq > 0" in host_kql
    assert "case(totalDev > 0" in fleet_kql and "case(sAllDev > 0" in fleet_kql


def test_kusto_transient_503_retry_cached_baseline_fallback_and_accurate_hints():
    """Verify transient Kusto 503 ServerBusy retries, cached prior-drain baseline fallback,
    and accurate transient hints (instead of masking 503 as 'run az login')."""
    kusto_503 = (
        'Agency MCP \'kusto.kusto_query\' failed: [{"error":{"@context":{"serviceAlias":"IDSHAREDEUS2"},'
        '"@failureCode":520,"@message":"Rest(503, \\"HEAD ... x-ms-error-code: ServerBusy\\")",'
        '"@permanent":false,"@type":"Kusto.Data.Exceptions.KustoDataStreamException"}}]'
    )

    # 1. Transient 503 retries and recovers; permanent auth error does NOT retry
    slept = []
    calls = {"n": 0}
    def flaky_503():
        calls["n"] += 1
        if calls["n"] < 3:
            return (False, [], kusto_503)
        return (True, [{"AppVersion": "6.2611.7348"}], "")

    ok, rows, err = RS.run_kusto_with_retry(flaky_503, sleep_fn=slept.append)
    assert ok is True and len(rows) == 1 and err == ""
    assert calls["n"] == 3 and slept == [1.5, 3.0]

    auth_calls = {"n": 0}
    def perm_auth():
        auth_calls["n"] += 1
        return (False, [], "AUTH: could not acquire Kusto token (run `az login`)")

    ok2, _, _ = RS.run_kusto_with_retry(perm_auth, sleep_fn=slept.append)
    assert ok2 is False and auth_calls["n"] == 1

    # 2. Cached prior-drain baseline rescues Broker/Play when Kusto baseline lookup fails transiently
    state = _state()
    state.set_step("monitor", "bake_beta", StepState(
        status="in_flight",
        data={"app_version": "6.2609.6000", "baseline_version": "6.2608.5000", "baseline_source": "auto_kusto"},
    ))
    inputs = _clean_inputs(
        "Progress_Beta_100", "100% Beta - Play Store",
        baseline={"status": "unavailable", "detail": kusto_503},
    )
    res_cached = bake_beta.build(context(
        state, inputs=inputs, now=datetime(2026, 9, 15, 19, 0, tzinfo=timezone.utc),
    ))
    assert isinstance(res_cached, InProgress)
    vals = res_cached.updates[0].values
    assert vals["baseline_version"] == "6.2608.5000"
    assert vals["baseline_source"] == "cached_prior_drain"
    assert vals["degraded"] == []

    # 3. Fresh drain (no cached baseline) propagates summarized 503 + transient hint instead of 'az login'
    fresh_state = _state()
    inputs_fresh = _clean_inputs(
        "Progress_Beta_100", "100% Beta - Play Store",
        baseline={"status": "unavailable", "detail": kusto_503},
        auth_health={"status": "unavailable", "detail": "no baseline Authenticator version resolved"},
        broker_health={"status": "unavailable", "detail": "no baseline app version resolved for host-scoped Broker check"},
    )
    res_fresh = bake_beta.build(context(
        fresh_state, inputs=inputs_fresh, now=datetime(2026, 9, 15, 19, 0, tzinfo=timezone.utc),
    ))
    deg = res_fresh.updates[0].values["degraded"]
    assert len(deg) == 2
    assert all("503 ServerBusy on IDSHAREDEUS2" in d["detail"] for d in deg)
    assert all("no action needed on `az login`" in d["hint"] for d in deg)


def test_degraded_signals_retry_once_and_surface_ai_assistance_guidance(monkeypatch):
    """Transient degraded Play/IcM signals retry once automatically (while non-retryable statuses
    do not), and degraded remediation/report callouts direct owners to retry first then use AI Assistance."""
    from steps.monitor import _bake_report as BR, _ring_bake as RB

    calls = {"play": 0, "perm": 0}

    def fake_play_flaky(*_a, **_kw):
        calls["play"] += 1
        if calls["play"] == 1:
            return {"status": "error", "detail": "Key Vault remote RS256 sign failed (HTTP 403)"}
        return {"status": "ok", "release_name": "6.2612.8000", "vitals_status": "ok"}

    monkeypatch.setattr(PC, "collect_play_signals", fake_play_flaky)
    res_ok = RB._eval_play(context(_state()), "production", "6.2612.8000", "6.2611.7583")
    assert res_ok["status"] == "ok"
    assert calls["play"] == 2

    def fake_play_perm(*_a, **_kw):
        calls["perm"] += 1
        return {"status": "permission_pending", "detail": "403 PERMISSION_DENIED"}

    monkeypatch.setattr(PC, "collect_play_signals", fake_play_perm)
    res_perm = RB._eval_play(context(_state()), "production", "6.2612.8000", "6.2611.7583")
    assert res_perm["status"] == "permission_pending"
    assert calls["perm"] == 1

    spec = RB.bake_remediation_hint(
        "5% Production - Play Store",
        "Progress_Prod_5",
        "bake_prod_5: Bake window met, but auto-completion is HELD because 1 signal(s) are degraded (play_console).",
    )
    assert spec is not None
    assert "retry_step" in spec.recommended_actions and "diagnose_ai" in spec.recommended_actions
    joined_steps = " ".join(spec.steps)
    assert "Retry Step" in joined_steps and "AI Assistance" in joined_steps

    html = BR.render_bake_report_html({
        "release_id": "2026-12-07",
        "step_id": "bake_prod_5",
        "stage_name": "5% Production - Play Store",
        "app_version": "6.2612.8000",
        "verdict": "degraded",
        "degraded": [{"source": "play_console", "detail": "HTTP 403", "hint": "Connect to MSFT VPN"}],
    }, [])
    assert "Retry Bake Check" in html and "AI Assistance" in html


def test_adoption_dau_reconciliation_play_interval_and_icm_top100():
    """Verify adoption uses latest complete day DAU + Play track reconciliation (no 1777.6%),
    Play errorIssues scopes target query to trailing days (with 400 fallback), and IcM queries top=100."""
    from datetime import date
    from steps.monitor import _ring_bake as RB

    seen_kql: list[str] = []

    def fake_kusto(_c, _d, kql, **_kw):
        seen_kql.append(kql)
        return (True, [{"FleetDevices": 14_000_000, "VersionDevices": 12_446_000, "SampleDate": "2026-12-16"}], "")

    adopt = RS.query_adoption_ratio("6.2611.7583", 5.0, query_fn=fake_kusto)
    assert "startofday(now())" in seen_kql[0] and "top 1 by Day desc" in seen_kql[0]
    assert adopt["status"] == "ok"
    assert adopt["metric_basis"] == "latest_complete_day_dau"
    assert adopt["sample_date"] == "2026-12-16"
    assert adopt["fleet_share_pct"] == 88.9
    assert adopt["raw_adoption_pct"] == 1778.0
    assert adopt["adoption_pct"] == 100.0  # capped when uncapped ratio exceeds 100%

    reconciled = RB._reconcile_adoption_with_play_track(
        adopt,
        {"status": "ok", "lifecycle_state": "RELEASE_LIFECYCLE_STATE_PUBLISHED", "user_fraction_pct": None},
        play_track="production",
        configured_ring_pct=5.0,
    )
    assert reconciled["play_track_ring_pct"] == 100.0
    assert reconciled["adoption_pct"] == 88.9
    assert reconciled["eligible_pool"] == 14_000_000

    # Play errorIssues applies 7d interval to target query only, keeps historical unfiltered query un-intervaled,
    # and falls back cleanly on HTTP 400.
    seen_urls: list[str] = []

    def fake_http(url, **_kw):
        seen_urls.append(url)
        if len(seen_urls) == 1:
            return (400, {"error": {"message": "interval endTime exceeds freshness"}}, "HTTP 400")
        return (200, {"errorIssues": [{"cause": "MainInit", "distinctUsers": 100, "firstAppVersion": {"versionCode": 202675831}}]}, "")

    code, issues, _ = PC.fetch_error_issues(
        "com.azure.authenticator",
        "tok",
        issue_type="ANR",
        version_codes=[202675831],
        days=7,
        end_date=date(2026, 12, 16),
        http_fn=fake_http,
    )
    assert code == 200 and len(issues) == 1
    assert "interval.endTime.day=16" in seen_urls[0]
    assert "interval.endTime" not in seen_urls[1]  # fallback retry without interval
    assert "interval.endTime" not in seen_urls[2]  # historical cross-reference never interval-scoped

    # IcM uses top=100 and performs Sev 0-2 follow-up if 100 rows returned.
    icm_calls: list[dict] = []

    def fake_icm(_srv, _tool, args):
        icm_calls.append(args["incidentAdvancedSearchRequest"])
        if len(icm_calls) == 1:
            return [{"id": str(i), "severity": 3, "title": f"Noise {i}"} for i in range(100)]
        return [{"id": "999999", "severity": 2, "title": "Critical Sev2"}]

    icm_res = RS.query_active_release_icms("6.2611.7583", mcp_caller=fake_icm)
    assert icm_calls[0]["top"] == 100
    assert len(icm_calls) == 2 and icm_calls[1]["severity"] == ["0", "1", "2"]
    assert any(c["id"] == "999999" for c in icm_res["blocking"])


def test_kusto_timeout_falls_back_to_rest_and_uses_3min_default(monkeypatch):
    """Verify 180s Kusto defaults, timeout REST fallback in `_agency_or_rest_kusto_query`,
    and accurate timeout hint (not blaming `az login`)."""
    import inspect
    from orchestrator import agency_mcp
    from steps.monitor import _ring_bake as RB

    assert inspect.signature(RS.query_authenticator_health).parameters["timeout"].default == 180
    assert inspect.signature(RS.query_broker_health).parameters["timeout"].default == 180
    assert inspect.signature(RB._agency_or_rest_kusto_query).parameters["timeout"].default == 180

    timeout_msg = "Timed out waiting for Agency MCP 'kusto.kusto_query' response"
    assert RS.is_transient_kusto_error(timeout_msg) is True
    hint = RS.kusto_error_hint(timeout_msg)
    assert "timed out" in hint.lower() and "no action needed on `az login`" in hint

    rest_calls: list[int] = []
    monkeypatch.setattr(agency_mcp, "query_kusto", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError(timeout_msg)))
    monkeypatch.setattr(
        RS,
        "_kusto_rest_query",
        lambda c, db, kql, timeout=180: (rest_calls.append(timeout) or (True, [{"ok": 1}], "")),
    )
    ok, rows, err = RB._agency_or_rest_kusto_query("https://cluster", "db", "T | take 1")
    assert ok is True and rows == [{"ok": 1}] and err == ""
    assert rest_calls == [180]








