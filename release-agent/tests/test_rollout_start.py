"""Phase-5 Authenticator rollout-start workflow, stage-identifier, and verification tests."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from orchestrator import drain
from orchestrator.outcomes import Blocked, Done, InProgress, NeedsSkill
from orchestrator.state import ReleaseState, StepState
from orchestrator.workflow import normalize_workflow_config
from steps.rollout_start import (
    beta_play_store,
    identify_auth_build,
    signoff_start,
    upload_alpha,
    upload_whats_new,
    verify_alpha_uploaded,
)
from tests._context import context, fresh_orchestrator, invoke
from tests._harness import CONFIG, _active_phase, _active_step


COMMIT = "0123456789abcdef0123456789abcdef01234567"


def _state():
    state = ReleaseState(
        release_id="2026-09",
        target_month="2026-10",
        owner_email="owner@microsoft.com",
        owner_name="Release Owner",
    )
    state.versions = {
        "authenticator": "release/2026/09/10",
        "broker": "16.6.0",
        "common": "24.7.0",
        "msal": "8.5.0",
    }
    state.pipeline_runs = {
        "rcs": [{
            "rc": 1,
            "auth": {
                "build": {
                    "run_id": "180400001",
                    "result": "succeeded",
                    "complete": True,
                },
            },
        }],
        "final_auth": {
            "authenticator_build_id": "180500000",
            "authenticator_version": "6.2609.6000",
            "authenticator_commit": COMMIT,
            "authenticator_build_number": "20260910.5",
        },
    }
    state.set_step("bug_bash", "clone_plans_auth", StepState(
        status="done", data={"suite_id": 3752749, "suite_name": "October Authenticator"}))
    state.set_step("bug_bash", "native_auth_signoff", StepState(
        status="done", completed_at="2026-09-12T18:00:00+00:00"))
    state.set_step("rollout_start", "wiki_payload", StepState(
        status="done",
        links=[{"name": "Release payload page", "url": "https://wiki/payload"}]))
    return state


def _production_context(state, *, now=None):
    ctx = context(state, now=now)
    pipelines = replace(
        ctx.services.pipelines,
        find_final_auth_build=lambda branch, **kwargs: (True, {
            "build_id": 180500000,
            "version": "6.2609.6000",
            "commit": COMMIT,
            "build_number": "20260910.5",
        }, ""),
    )
    return replace(ctx, services=replace(ctx.services, pipelines=pipelines))


def _signoff_run(**extra):
    return {
        "build_id": 397224001,
        "build_number": "signoff.1",
        "source_branch": "refs/heads/release/2026/09/10",
        "source_version": COMMIT,
        "status": "completed",
        "result": "succeeded",
        "stage_name": "Release Sign Off",
        "stage_ref": "Sign_Off",
        "stage_id": "stage-1",
        "stage_state": "notStarted",
        "stage_result": None,
        "match_basis": "release_branch",
        "url": "https://msazure.visualstudio.com/One/_build/results?buildId=397224001",
        **extra,
    }


def test_rollout_start_dependency_graph_and_parallel_branches():
    """Verify the approved 8-step `rollout_start` DAG and parallel fan-out after `identify_auth_build`."""
    wf = normalize_workflow_config(yaml.safe_load(Path(CONFIG).read_text(encoding="utf-8")))
    phase = next(p for p in wf["phases"] if p["id"] == "rollout_start")
    deps = {s["id"]: list(s.get("depends_on") or []) for s in phase["steps"]}
    assert list(deps.keys()) == [
        "identify_auth_build",
        "tag_authenticator",
        "wiki_payload",
        "signoff_start",
        "upload_alpha",
        "verify_alpha_uploaded",
        "upload_whats_new",
        "beta_play_store",
    ]
    assert deps == {
        "identify_auth_build": ["finalize.integ_prs_merged"],
        "tag_authenticator": ["identify_auth_build"],
        "wiki_payload": ["identify_auth_build"],
        "signoff_start": ["identify_auth_build"],
        "upload_alpha": ["signoff_start"],
        "verify_alpha_uploaded": ["upload_alpha"],
        "upload_whats_new": ["verify_alpha_uploaded"],
        "beta_play_store": ["upload_whats_new"],
    }

    # Once `identify_auth_build` completes, `tag_authenticator`, `wiki_payload`, and `signoff_start`
    # are all simultaneously ready in parallel!
    st = _state()
    _active_phase(st, "rollout_start")
    for s_id in deps:
        st.set_step("rollout_start", s_id, StepState(status="pending"))
    st.set_step("rollout_start", "identify_auth_build", StepState(status="done"))
    orch = fresh_orchestrator(CONFIG, st, step_defaults={})
    ready = {
        s.definition.id for s in orch.scheduling().steps
        if s.definition.phase_id == "rollout_start" and not s.complete and s.prerequisites_met
    }
    assert ready == {"tag_authenticator", "wiki_payload", "signoff_start"}


def test_identify_auth_build_records_final_pipeline_evidence():
    assert identify_auth_build.RECHECK_WHEN_BLOCKED is True
    build = {
        "build_id": 180500000,
        "version": "6.2609.6000",
        "commit": COMMIT,
        "build_number": "6.2609.6000",
        "status": "completed",
        "result": "succeeded",
    }
    state = _state()
    result = identify_auth_build.build(context(state, inputs={"build": build}))
    assert result.kind == "done"
    evidence = result.updates[0].values["final_auth"]
    assert evidence["authenticator_build_id"] == "180500000"
    assert evidence["authenticator_version"] == "6.2609.6000"
    assert evidence["authenticator_commit"] == COMMIT


def test_identify_auth_build_blocks_when_no_run_found():
    ctx = _production_context(_state())
    pipelines = replace(
        ctx.services.pipelines,
        find_auth_freeze_pr=lambda branch, **kwargs: (True, None, "no freeze PR"),
        find_final_auth_build=lambda branch, **kwargs: (True, None, "no run on release branch"),
    )
    result = identify_auth_build.build(replace(ctx, services=replace(ctx.services, pipelines=pipelines)))
    assert isinstance(result, Blocked)
    assert "no final Authenticator build found" in result.reason
    assert "email and Release Console" in result.reason


def test_identify_auth_build_3_artifact_chain_in_progress_until_all_linked():
    """Verify the 3-artifact Phase-5 chain (Freeze PR -> AndroidBuild-1ES 355246 -> AndroidBuildRelease 397224)
    stays InProgress with partial links until all 3 linked artifacts are complete, then records all 3 IDs."""
    pr_url = "https://msazure.visualstudio.com/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18333850"
    state = _state()

    # Stage 1: Freeze PR still active -> InProgress with PR link
    r1 = identify_auth_build.build(context(
        state,
        inputs={"freeze_pr": {"pr_id": 18333850, "url": pr_url, "status": "open", "merge_commit": None}},
    ))
    assert isinstance(r1, InProgress)
    assert "[1/3]" in r1.note and "18333850" in r1.note
    assert any(l["url"] == pr_url for l in r1.links)

    # Stage 2: Freeze PR merged, 355246 CI build not queued yet -> InProgress
    merged_pr = {"pr_id": 18333850, "url": pr_url, "status": "merged", "merge_commit": COMMIT}
    r2 = identify_auth_build.build(context(
        state,
        inputs={"freeze_pr": merged_pr, "build": None},
    ))
    assert isinstance(r2, InProgress)
    assert "[2/3]" in r2.note and "355246" in r2.note
    assert any(l["url"] == pr_url for l in r2.links)

    # Stage 3: 355246 CI build still running -> InProgress with PR + build links
    running_build = {
        "build_id": 196523495, "version": None, "commit": COMMIT,
        "build_number": "20261215.2", "status": "inProgress", "result": None,
    }
    r3 = identify_auth_build.build(context(
        state,
        inputs={"freeze_pr": merged_pr, "build": running_build},
    ))
    assert isinstance(r3, InProgress)
    assert "[2/3]" in r3.note and "196523495" in r3.note
    assert len(r3.links) == 2

    # Stage 4: 355246 succeeded (tagged 6.2612.8001), 397224 not auto-triggered yet -> InProgress
    done_build = {
        "build_id": 196523495, "version": "6.2612.8001", "commit": COMMIT,
        "build_number": "20261215.2", "status": "completed", "result": "succeeded",
    }
    r4 = identify_auth_build.build(context(
        state,
        inputs={"freeze_pr": merged_pr, "build": done_build, "release_run": None},
    ))
    assert isinstance(r4, InProgress)
    assert "[3/3]" in r4.note and "397224" in r4.note
    assert len(r4.links) == 2

    # Stage 5: Linked 397224 run created -> Done with all 3 links + all 3 IDs persisted in final_auth
    rel_run = _signoff_run(build_id=196600001, match_basis="pipeline_resource",
                           url="https://msazure.visualstudio.com/One/_build/results?buildId=196600001")
    r5 = identify_auth_build.build(context(
        state,
        inputs={"freeze_pr": merged_pr, "build": done_build, "release_run": rel_run},
    ))
    assert isinstance(r5, Done)
    assert len(r5.links) == 3
    fa = r5.updates[0].values["final_auth"]
    assert fa["freeze_pr_id"] == "18333850"
    assert fa["freeze_pr_url"] == pr_url
    assert fa["authenticator_build_id"] == "196523495"
    assert fa["authenticator_version"] == "6.2612.8001"
    assert fa["authenticator_commit"] == COMMIT
    assert fa["release_pipeline_run_id"] == "196600001"
    assert fa["release_pipeline_run_url"].endswith("buildId=196600001")


def test_find_final_auth_build_355246_tags_and_signoff_rejects_stale_ci(monkeypatch):
    """Verify 355246 filters out PR validation runs, matches merge commit, reads version from tags,
    and 397224 rejects stale individualCI runs when require_resource_match=True."""
    from tools import pipelines as P

    seen_args = []
    def fake_az_json(args, timeout=60):
        seen_args.append(args)
        if str(P.AUTH_RELEASE_APP_DEF) in args:
            return True, [
                # PR validation run — must be ignored
                {"id": 9001, "reason": "pullRequest", "sourceBranch": "refs/heads/release/2026/12/08",
                 "sourceVersion": COMMIT, "buildNumber": "20261215.1", "status": "completed",
                 "result": "succeeded", "tags": ["6.2612.9999"]},
                # Pre-merge branch-cut CI run — wrong commit, must be ignored when commit is given
                {"id": 9002, "reason": "individualCI", "sourceBranch": "refs/heads/release/2026/12/08",
                 "sourceVersion": "f" * 40, "buildNumber": "20261208.1", "status": "completed",
                 "result": "succeeded", "tags": ["6.2612.7000"]},
                # Official post-merge CI run — date-stamped buildNumber, version in tags!
                {"id": 9003, "reason": "individualCI", "sourceBranch": "refs/heads/release/2026/12/08",
                 "sourceVersion": COMMIT, "buildNumber": "20261215.2", "status": "completed",
                 "result": "succeeded", "tags": ["6.2612.8001", "official"]},
            ], ""
        if str(P.AUTH_SIGNOFF_DEF) in args:
            return True, [
                # Stale individualCI 397224 run pointing at OLD 355246 build 9002!
                {"id": 397100, "reason": "individualCI", "sourceBranch": "refs/heads/release/2026/12/08",
                 "sourceVersion": COMMIT, "buildNumber": "20261215.1", "status": "completed",
                 "result": "succeeded", "tags": ["resourcePipelineRunID=9002"]},
            ], ""
        return False, None, f"unexpected {args}"

    monkeypatch.setattr(P, "_az_json", fake_az_json)
    ok, info, _ = P.find_final_auth_build("release/2026/12/08", commit=COMMIT)
    assert ok and info["build_id"] == 9003 and info["version"] == "6.2612.8001"
    assert str(P.AUTH_RELEASE_APP_DEF) in seen_args[0]

    # Stale 397224 run pointing at 9002 must NOT match 9003 when require_resource_match=True
    monkeypatch.setattr(P, "_ado_rest_get", lambda url, timeout=60: (True, {"value": [
        {"id": 397100, "reason": "individualCI", "sourceBranch": "refs/heads/release/2026/12/08",
         "sourceVersion": COMMIT, "buildNumber": "20261215.1", "status": "completed",
         "result": "succeeded", "tags": ["resourcePipelineRunID=9002"]},
    ]}, ""))
    ok_r, rel, detail = P.find_auth_signoff_run(
        "release/2026/12/08", final_auth_build_id=9003, require_resource_match=True,
    )
    assert ok_r and rel is None and "9003" in detail

    # Once auto-triggered 397224 run tagged resourcePipelineRunID=9003 appears, it matches via tag!
    monkeypatch.setattr(P, "_ado_rest_get", lambda url, timeout=60: (True, {"value": [
        {"id": 397200, "reason": "resourceTrigger", "sourceBranch": "refs/heads/release/2026/12/08",
         "sourceVersion": COMMIT, "buildNumber": "20261215.2", "status": "inProgress",
         "result": None, "tags": ["resourcePipelineRunID=9003", "resourcePipelineName=AndroidBuild-1ES"]},
        {"id": 397100, "reason": "individualCI", "sourceBranch": "refs/heads/release/2026/12/08",
         "sourceVersion": COMMIT, "buildNumber": "20261215.1", "status": "completed",
         "result": "succeeded", "tags": ["resourcePipelineRunID=9002"]},
    ]}, ""))
    monkeypatch.setattr(P, "get_timeline", lambda org, proj, bid, timeout=60: (True, [
        {"type": "Stage", "id": "s-1", "identifier": "Sign_Off", "name": "Release Sign Off",
         "state": "pending", "result": None},
    ], ""))
    ok_r2, rel2, _ = P.find_auth_signoff_run(
        "release/2026/12/08", final_auth_build_id=9003, require_resource_match=True,
    )
    assert ok_r2 and rel2["build_id"] == 397200 and rel2["match_basis"] == "pipeline_resource"


def test_signoff_start_pins_to_final_auth_release_pipeline_run_id():
    state = _state()
    state.pipeline_runs["final_auth"]["release_pipeline_run_id"] = "397224999"
    ctx = _production_context(state)
    calls = []
    pipelines = replace(
        ctx.services.pipelines,
        find_auth_signoff_run=lambda branch, **kwargs: (
            calls.append(kwargs) or True, _signoff_run(build_id=397224999), ""),
    )
    result = signoff_start.build(replace(ctx, services=replace(ctx.services, pipelines=pipelines)))
    assert isinstance(result, NeedsSkill)
    assert calls[0]["build_id"] == "397224999"
    assert result.payload["plan"]["build_id"] == 397224999


def test_unstarted_manual_pending_stage_is_not_started_and_patch_sends_run(monkeypatch):
    """Regression: ADO initializes unstarted `trigger: manual` stages on pipeline 397224 with
    state='pending', result=None, startTime=None, and no Checkpoint child. Must NOT be treated
    as already started, and `start_auth_signoff_stage` must PATCH `{'state': 'run'}`."""
    from tools import pipelines as P

    # Unstarted manual stage (exact shape returned by ADO on build 195219031)
    unstarted_records = [
        {"id": "stg-1", "parentId": None, "type": "Stage", "identifier": "Sign_Off",
         "name": "Release Sign Off", "state": "pending", "result": None, "startTime": None},
        {"id": "ph-1", "parentId": "stg-1", "type": "Phase", "name": "CompleteSignOff",
         "state": "pending", "result": None, "startTime": None},
    ]
    monkeypatch.setattr(P, "_ado_rest_get", lambda url, timeout=60: (True, {
        "id": 195219031, "definition": {"id": P.AUTH_SIGNOFF_DEF},
        "sourceBranch": "refs/heads/release/2026/12/08", "sourceVersion": COMMIT,
        "buildNumber": "20261208.1", "status": "completed", "result": "succeeded",
    }, ""))
    monkeypatch.setattr(P, "get_timeline", lambda org, proj, bid, timeout=60: (True, unstarted_records, ""))
    ok, info, _ = P.read_auth_signoff_run(195219031, stage_name="Sign_Off")
    assert ok and info["stage_state"] == "pending" and info["stage_triggered"] is False
    assert P.signoff_stage_started(info) is False

    # Once ADO attaches a Checkpoint child (even while stage is still pending), it IS started!
    triggered_records = unstarted_records + [
        {"id": "chk-1", "parentId": "stg-1", "type": "Checkpoint", "name": "Checkpoint",
         "state": "inProgress", "result": None, "startTime": "2026-12-15T01:00:00Z"},
    ]
    monkeypatch.setattr(P, "get_timeline", lambda org, proj, bid, timeout=60: (True, triggered_records, ""))
    ok2, info2, _ = P.read_auth_signoff_run(195219031, stage_name="Sign_Off")
    assert ok2 and info2["stage_triggered"] is True
    assert P.signoff_stage_started(info2) is True

    # PATCH payload must send {"state": "run"} (StageUpdateType.Run), NEVER "pending"
    sent = []
    monkeypatch.setattr(P, "_ado_rest_send", lambda url, method, body, timeout=60: (sent.append((method, body)) or True, {}, ""))
    ok_s, _, _ = P.start_auth_signoff_stage(195219031, "Sign_Off")
    assert ok_s and sent == [("PATCH", {"state": "run"})]


def test_auth_signoff_def_override_applies_only_in_test_profile(monkeypatch, tmp_path):
    """`profiles.test.pipelines.auth_signoff` redirects Phase 5/6 to a cloned sandbox pipeline
    in `test` profile while `prod` always stays locked to canonical 397224."""
    from tools import pipelines as P

    env_file = tmp_path / "environment.yaml"
    env_file.write_text(
        "active_profile: test\n"
        "profiles:\n"
        "  test:\n"
        "    pipelines:\n"
        "      auth_signoff: 999888\n"
        "  prod:\n"
        "    pipelines:\n"
        "      auth_signoff: 777666\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("RELEASE_AGENT_ENVIRONMENT_FILE", str(env_file))
    monkeypatch.setenv("RELEASE_AGENT_LOCAL_ENVIRONMENT_FILE", "")

    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "test")
    assert P.auth_signoff_def() == 999888

    seen_urls = []
    monkeypatch.setattr(P, "_ado_rest_get", lambda url, timeout=60: (seen_urls.append(url) or True, {"value": []}, ""))
    ok, info, detail = P.find_auth_signoff_run("release/2026/12/08")
    assert ok and info is None and "999888" in detail
    assert "definitions=999888" in seen_urls[0] and "branchName=" not in seen_urls[0]

    # `prod` profile ignores any override, stays locked to canonical 397224, and enforces branchName
    monkeypatch.setenv("RELEASE_AGENT_PROFILE", "prod")
    assert P.auth_signoff_def() == P.AUTH_SIGNOFF_DEF == 397224
    ok_p, _, _ = P.find_auth_signoff_run("release/2026/12/08")
    assert ok_p and "definitions=397224" in seen_urls[1] and "branchName=refs%2Fheads%2Frelease%2F2026%2F12%2F08" in seen_urls[1]


def test_identify_auth_build_explicit_build_id_param_bypasses_open_freeze_pr():
    """Passing `--param build_id=...` skips the Freeze PR check so owners can pin an existing build."""
    state = _state()
    ctx = _production_context(state)
    pipelines = replace(
        ctx.services.pipelines,
        find_auth_freeze_pr=lambda *a, **k: pytest.fail("should skip Freeze PR when build_id is pinned"),
        find_final_auth_build=lambda branch, **kw: (True, {
            "build_id": 190967730, "version": "6.2611.7583", "commit": COMMIT,
            "build_number": "20261112.10", "status": "completed", "result": "succeeded",
        }, ""),
        find_auth_signoff_run=lambda branch, **kw: (True, _signoff_run(build_id=49385801), ""),
    )
    pinned_ctx = replace(
        context(state, parameters={"build_id": "190967730"}, model=identify_auth_build.PARAMETERS["build"]),
        services=replace(ctx.services, pipelines=pipelines),
    )
    out = identify_auth_build.build(pinned_ctx)
    assert isinstance(out, Done)
    assert out.updates[0].values["final_auth"]["authenticator_build_id"] == "190967730"
    assert out.updates[0].values["final_auth"]["release_pipeline_run_id"] == "49385801"


def test_wiki_payload_renders_manifest_did_split_and_ecs_flight_table():
    """Verify wiki_payload renders build metadata, Authenticator vs DID clickable PR sections,
    SDK table (with Common4j), Sign-offs table, and auto-diffed ECS flight table."""
    from steps.rollout_start import wiki_payload as W

    state = _state()
    manifest = {
        "branch": "release/2026/09/10",
        "target_commit": COMMIT,
        "baseline_branch": "release/2026/08/10",
        "baseline_commit": "f" * 40,
        "reachable_commit_count": 42,
        "general": [{
            "id": 17621225,
            "commit": COMMIT,
            "title": "Add sections to the account list (AccountListSections flight)",
            "url": "https://msazure.visualstudio.com/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/17621225",
            "paths": ["/PhoneFactor/src/EcsFlight.kt", "/PhoneFactor/src/AccountList.kt"],
        }],
        "did": [{
            "id": 17806268,
            "commit": "e" * 40,
            "title": "Flight issuance response issuer binding",
            "url": "https://msazure.visualstudio.com/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/17806268",
            "paths": ["/PhoneFactor/WalletLibrary/EcsFlight.kt"],
        }],
        "flight_changes": {
            "added": [{"name": "AccountListSections", "key": "AccountListSections", "default": "false"}],
            "default_changed": [{"name": "OTelEnabled", "key": "OTelEnabled", "previous_default": "false", "default": "true"}],
        },
    }
    ctx = context(state, inputs={
        "version": {
            "version": "6.2609.6000",
            "build_number": "20260910.5",
            "build_url": "https://msazure.visualstudio.com/One/_build/results?buildId=180500000&view=results",
            "commit": COMMIT,
            "branch": "release/2026/09/10",
            "result": "succeeded",
            "definition_id": 355246,
            "finish_time": "2026-09-11T18:00:00Z",
        },
        "manifest": manifest,
    })
    ok, plan, detail = W.compose_payload(ctx)
    assert ok, detail
    md = plan["content"]
    assert "# App Version\n\n**6.2609.6000** — [Final Authenticator build]" in md
    assert "- Pipeline: AndroidBuild-1ES (355246)" in md
    assert "- Completed: September 11, 2026" in md
    assert "42 reachable commits" in md
    assert "## Authenticator\n\n- [PR 17621225:" in md
    assert "## DID / Verified ID\n\n- [PR 17806268:" in md
    assert "| Common4j | 24.7.0 |" in md
    assert "| `AccountListSections` | `false` | [PR 17621225]" in md
    assert "| `OTelEnabled` | `false` | `true` |" in md
    assert plan["pr_count"] == 2 and plan["did_pr_count"] == 1 and plan["flight_count"] == 2


def test_signoff_start_prepares_checked_stage_start():
    ctx = _production_context(_state())
    calls = []
    pipelines = replace(
        ctx.services.pipelines,
        find_auth_signoff_run=lambda branch, **kwargs: (calls.append(kwargs) or True, _signoff_run(), ""),
    )
    result = signoff_start.build(replace(ctx, services=replace(ctx.services, pipelines=pipelines)))
    assert isinstance(result, NeedsSkill)
    assert result.tool == "start-release-signoff"
    assert "--auto-approve" in result.payload["followup_command"]
    assert result.payload["plan"]["build_id"] == 397224001
    assert result.payload["plan"]["stage"] == "Release Sign Off"
    assert result.payload["plan"]["stage_id"] == "Sign_Off"
    assert calls[0]["stage_name"] == "Sign_Off"


@pytest.mark.parametrize("module,stage_id,stage,command,previous", [
    (upload_alpha, "Upload_To_Alpha_GPS", "Upload Alpha - Google Play", "start-upload-alpha", "signoff_start"),
    (upload_whats_new, "Upload_Whats_New", "Upload What's New", "start-upload-whats-new", "verify_alpha_uploaded"),
])
def test_release_upload_stage_prepares_checked_stage_start(module, stage_id, stage, command, previous):
    state = _state()
    state.set_step("rollout_start", previous, StepState(
        status="done",
        links=[{
            "name": "prior stage run",
            "url": "https://msazure.visualstudio.com/One/_build/results?buildId=397224001",
        }],
    ))
    ctx = _production_context(state)
    calls = []
    pipelines = replace(
        ctx.services.pipelines,
        find_auth_signoff_run=lambda branch, **kwargs: (
            calls.append(kwargs) or True,
            _signoff_run(stage_name=stage, stage_ref=stage_id),
            ""),
    )
    result = module.build(replace(ctx, services=replace(ctx.services, pipelines=pipelines)))
    assert isinstance(result, NeedsSkill)
    assert result.tool == command
    assert "--auto-approve" in result.payload["followup_command"]
    assert result.payload["plan"]["build_id"] == 397224001
    assert result.payload["plan"]["stage"] == stage
    assert result.payload["plan"]["stage_id"] == stage_id
    assert calls[0]["stage_name"] == stage_id
    assert calls[0]["build_id"] == "397224001"


@pytest.mark.extended
@pytest.mark.parametrize("module,label", [
    (upload_alpha, "Release Sign Off"),
    (upload_whats_new, "Verify Alpha APK upload"),
])
def test_release_upload_stage_blocks_without_prior_build_identity(module, label):
    result = module.build(context(_state()))
    assert isinstance(result, Blocked)
    assert f"completed {label} evidence has no pipeline-397224 build identity" in result.reason


def test_verify_alpha_uploaded_waits_blocks_and_resolves_cleanly():
    """`verify_alpha_uploaded` stays `InProgress` while `Upload_To_Alpha_GPS` runs, blocks with
    `RECHECK_WHEN_BLOCKED` on failure, and resolves `Done` with a pinned link once succeeded."""
    assert verify_alpha_uploaded.RECHECK_WHEN_BLOCKED is True
    state = _state()
    state.set_step("rollout_start", "upload_alpha", StepState(
        status="done",
        links=[{
            "name": "Upload Alpha - Google Play run",
            "url": "https://msazure.visualstudio.com/One/_build/results?buildId=397224001",
        }],
    ))

    in_prog = invoke(verify_alpha_uploaded.build, state) if False else verify_alpha_uploaded.build(context(
        state,
        inputs={"run": _signoff_run(
            stage_name="Upload Alpha - Google Play",
            stage_ref="Upload_To_Alpha_GPS",
            stage_state="inProgress",
            stage_result=None,
        )},
    ))
    assert isinstance(in_prog, InProgress)
    assert "Upload_To_Alpha_GPS" in in_prog.note

    failed = verify_alpha_uploaded.build(context(
        state,
        inputs={"run": _signoff_run(
            stage_name="Upload Alpha - Google Play",
            stage_ref="Upload_To_Alpha_GPS",
            stage_state="completed",
            stage_result="failed",
        )},
    ))
    assert isinstance(failed, Blocked)
    assert "result='failed'" in failed.reason

    orch = fresh_orchestrator(CONFIG, state, step_defaults={})
    _active_step(state, "rollout_start", "verify_alpha_uploaded")
    state.set_step("rollout_start", "verify_alpha_uploaded", StepState(status="blocked", note=failed.reason))
    step_def = next(
        s.definition for s in orch.scheduling().steps
        if s.definition.phase_id == "rollout_start" and s.definition.id == "verify_alpha_uploaded"
    )
    assert drain._should_recheck_step(step_def, state.get_step("rollout_start", "verify_alpha_uploaded")) is True

    succeeded = verify_alpha_uploaded.build(context(
        state,
        inputs={"run": _signoff_run(
            stage_name="Upload Alpha - Google Play",
            stage_ref="Upload_To_Alpha_GPS",
            stage_state="completed",
            stage_result="succeeded",
        )},
    ))
    assert isinstance(succeeded, Done)
    assert "397224001" in succeeded.note
    assert succeeded.links == [{
        "name": "Upload Alpha - Google Play run",
        "url": "https://msazure.visualstudio.com/One/_build/results?buildId=397224001",
    }]


def test_beta_stage_requires_owner_review_and_binds_exact_stage():
    state = _state()
    state.set_step("rollout_start", "upload_whats_new", StepState(
        status="done",
        links=[{
            "name": "Upload What's New run",
            "url": "https://msazure.visualstudio.com/One/_build/results?buildId=397224001",
        }],
    ))
    ctx = _production_context(state, now=datetime(
        2026, 9, 21, 17, 0, tzinfo=timezone.utc))
    calls = []
    pipelines = replace(
        ctx.services.pipelines,
        find_auth_signoff_run=lambda branch, **kwargs: (
            calls.append(kwargs) or True,
            _signoff_run(
                stage_name="100% Beta - Play Store",
                stage_ref="Progress_Beta_100"),
            ""),
    )
    result = beta_play_store.build(replace(
        ctx,
        services=replace(ctx.services, pipelines=pipelines),
        parameters=beta_play_store.BuildParameters(),
    ))
    assert isinstance(result, NeedsSkill)
    assert result.tool == "start-beta-play-store"
    assert "--auto-approve" not in result.payload["followup_command"]
    assert result.payload["plan"]["stage"] == "100% Beta - Play Store"
    assert result.payload["plan"]["stage_id"] == "Progress_Beta_100"
    assert result.payload["plan"]["release_owner_approval_required"] is True
    assert result.payload["plan"]["start_date"] == "2026-09-21"
    assert result.payload["plan"]["manager_approved_by"] is None
    assert calls[0]["stage_name"] == "Progress_Beta_100"
    assert calls[0]["build_id"] == "397224001"
    assert "release owner" in result.payload["execution_instructions"]


def test_beta_stage_blocks_friday_without_manager_approval():
    friday = datetime(2026, 9, 18, 17, 0, tzinfo=timezone.utc)
    blocked = beta_play_store.build(context(
        _state(),
        now=friday,
        model=beta_play_store.BuildParameters,
    ))
    assert isinstance(blocked, Blocked)
    assert "cannot start on Friday" in blocked.reason
    assert "manager approval" in blocked.reason

    approved = beta_play_store.build(context(
        _state(),
        now=friday,
        parameters={"manager_approved_by": "manager@microsoft.com"},
        model=beta_play_store.BuildParameters,
        inputs={"run": _signoff_run(
            stage_name="100% Beta - Play Store",
            stage_ref="Progress_Beta_100")},
    ))
    assert isinstance(approved, NeedsSkill)
    assert '--manager-approved-by "manager@microsoft.com"' in \
        approved.payload["followup_command"]


def test_beta_stage_blocks_without_prior_stage_build_identity():
    result = beta_play_store.build(context(
        _state(),
        now=datetime(2026, 9, 21, 17, 0, tzinfo=timezone.utc),
        model=beta_play_store.BuildParameters,
    ))
    assert isinstance(result, Blocked)
    assert "Upload What's New evidence has no pipeline-397224 build identity" in result.reason


def test_signoff_start_is_done_when_stage_already_started():
    result = signoff_start.build(context(_state(), inputs={
        "run": _signoff_run(stage_state="inProgress", stage_result=None),
    }))
    assert result.kind == "done"
    assert result.links == [{
        "name": "Release Sign Off run",
        "url": "https://msazure.visualstudio.com/One/_build/results?buildId=397224001",
    }]


def test_signoff_start_blocks_when_no_release_build_found():
    ctx = _production_context(_state())
    pipelines = replace(
        ctx.services.pipelines,
        find_auth_signoff_run=lambda branch, **kwargs: (True, None, "no Android Build Release run"),
    )
    result = signoff_start.build(replace(ctx, services=replace(ctx.services, pipelines=pipelines)))
    assert isinstance(result, Blocked)
    assert "pipeline 397224" in result.reason


def test_canonical_yaml_identifiers_survive_display_title_changes():
    """Verify Phases 2, 4, and 5 match YAML `identifier`s even if `displayName` strings change."""
    from tools.pipelines import auth_app as A, orchestrator as O
    from steps.build_verify import orchestrator_health as OH
    from steps.finalize import remove_rc_tags_gate as RG, publish_notes_gate as PG

    # 1. Phase 2 checker job identifier (`TriggerMonthlyRelease`) with renamed displayName:
    recs = [{"type": "Job", "identifier": "TriggerMonthlyRelease", "name": "Renamed Trigger Title", "result": "succeeded"}]
    assert O.named_record(recs, O.TRIGGER_JOB_ID, aliases=(O.TRIGGER_JOB,)) is recs[0]

    # 2. Phase 2 orchestrator_health stage identifiers (`ValidateBranchesAndVersions`, `BranchSetup`, `TriggerRC`, `RemoveRCTags`):
    st = ReleaseState(release_id="2026-09", ccd="2026-09-09")
    renamed_stages = [
        {"identifier": "ValidateBranchesAndVersions", "name": "Renamed Validate", "state": "completed", "result": "succeeded"},
        {"identifier": "BranchSetup", "name": "Renamed Branches", "state": "completed", "result": "succeeded"},
        {"identifier": "TriggerRC", "name": "Renamed Trigger RC", "state": "completed", "result": "succeeded"},
        {"identifier": "RemoveRCTags", "name": "Renamed Gate", "state": "pending", "result": None},
    ]
    oh_res = OH.build(context(st, inputs={
        "run": {"id": 5001, "tags": [
            "AuthenticatorBranch=release-2026-09-09",
            "NextCommonVersion=1.0.0", "NextMsalVersion=1.0.0", "NextBrokerVersion=1.0.0",
        ]},
        "stages": renamed_stages,
    }))
    assert oh_res.kind == "done"

    # 3. Phase 4 gates match `stage_id` (`RemoveRCTags` / `PublishGitHubReleaseNotes`) despite renamed display title:
    rg_res = RG.build(context(st, inputs={
        "approval": {"approval_id": "A1", "build_id": 5001, "stage": "Renamed Gate Title", "stage_id": "RemoveRCTags", "build_url": "u"},
        "stage_state": {"state": "pending", "result": None},
    }))
    assert rg_res.kind == "needs_human" and "APPROVING submits" in rg_res.prompt

    pg_submitted = []
    from tools import pipelines as P_pkg
    orig_submit = P_pkg.submit_pipeline_approval
    P_pkg.submit_pipeline_approval = lambda *a, **k: (pg_submitted.append(a), (True, "ok"))[1]
    try:
        from tests._context import invoke as _inv
        from tests import _fixtures as _mockctx
        with _mockctx.active({
            "approval": {"approval_id": "A2", "build_id": 5001, "stage": "Renamed Notes Title", "stage_id": "PublishGitHubReleaseNotes", "build_url": "u"},
            "stage_state": {"state": "pending", "result": None},
        }):
            pg_res = _inv(PG.build, st)
    finally:
        P_pkg.submit_pipeline_approval = orig_submit
    assert pg_res.kind == "in_progress" and len(pg_submitted) == 1 and pg_submitted[0][2] == "A2"

    # 4. Phase 5 `AndroidRelease.yml` stage identifiers (`Sign_Off`, `Upload_To_Alpha_GPS`, `Upload_Whats_New`, `Progress_Beta_100`):
    auth_records = [
        {"id": "s1", "type": "Stage", "identifier": "Sign_Off", "name": "Renamed Signoff", "state": "notStarted", "result": None},
        {"id": "s2", "type": "Stage", "identifier": "Upload_To_Alpha_GPS", "name": "Upload Alpha - Google Play", "state": "notStarted", "result": None},
        {"id": "s3", "type": "Stage", "identifier": "Upload_Whats_New", "name": "Renamed Whats New", "state": "notStarted", "result": None},
        {"id": "s4", "type": "Stage", "identifier": "Progress_Beta_100", "name": "Renamed Beta", "state": "notStarted", "result": None},
    ]
    for stage_id in (A.AUTH_SIGNOFF_STAGE_ID, A.AUTH_ALPHA_STAGE_ID, A.AUTH_WHATS_NEW_STAGE_ID, A.AUTH_BETA_STAGE_ID):
        info = A._signoff_info({"id": 777}, auth_records, match_basis="release_branch", stage_name=stage_id)
        assert info is not None and info["stage_ref"] == stage_id


def test_find_final_auth_build_flags_newer_post_merge_commit_mismatch(monkeypatch):
    from tools import pipelines as P_pkg
    from tools.pipelines import auth_app as A

    # 1. Only a pre-merge branch-cut build exists -> still None (keep polling)
    monkeypatch.setattr(
        P_pkg, "_az_json",
        lambda args, timeout=90: (True, [
            {
                "id": 355246001,
                "reason": "individualCI",
                "sourceBranch": "refs/heads/release/2026/09/10",
                "sourceVersion": "aaaaaaa111111111111111111111111111111111",
                "queueTime": "2026-09-10T10:00:00Z",
                "status": "completed",
                "result": "succeeded",
                "tags": ["6.2609.5999"],
            },
        ], ""),
    )
    ok, info, _ = A.find_final_auth_build(
        "release/2026/09/10",
        commit=COMMIT,
        merged_at="2026-09-10T12:00:00Z",
    )
    assert ok is True and info is None

    # 2. A newer post-merge batched build exists with a different SHA -> commit_mismatch alert
    monkeypatch.setattr(
        P_pkg, "_az_json",
        lambda args, timeout=90: (True, [
            {
                "id": 355246002,
                "reason": "batchedCI",
                "sourceBranch": "refs/heads/release/2026/09/10",
                "sourceVersion": "bbbbbbb222222222222222222222222222222222",
                "queueTime": "2026-09-10T12:05:00Z",
                "status": "completed",
                "result": "succeeded",
                "tags": ["6.2609.6001"],
                "buildNumber": "20260910.6",
            },
        ], ""),
    )
    ok2, info2, _ = A.find_final_auth_build(
        "release/2026/09/10",
        commit=COMMIT,
        merged_at="2026-09-10T12:00:00Z",
    )
    assert ok2 is True and info2["commit_mismatch"] is True
    assert info2["build_id"] == 355246002
    assert info2["expected_commit"] == COMMIT


def test_identify_auth_build_blocks_loudly_on_post_freeze_commit_mismatch():
    st = _state()
    ctx = context(st, model=identify_auth_build.BuildParameters)
    pipelines = replace(
        ctx.services.pipelines,
        find_auth_freeze_pr=lambda branch, pr_id=None: (True, {
            "pr_id": 18385040,
            "url": "https://msazure.visualstudio.com/One/_git/AD-MFA-phonefactor-phoneApp-android/pullrequest/18385040",
            "status": "merged",
            "merge_commit": COMMIT,
            "closed_at": "2026-09-10T12:00:00Z",
        }, ""),
        find_final_auth_build=lambda branch, **kwargs: (True, {
            "commit_mismatch": True,
            "build_id": 355246002,
            "version": "6.2609.6001",
            "commit": "bbbbbbb222222222222222222222222222222222",
            "expected_commit": COMMIT,
            "status": "completed",
            "result": "succeeded",
        }, "commit mismatch"),
    )
    res = identify_auth_build.build(replace(ctx, services=replace(ctx.services, pipelines=pipelines)))
    assert isinstance(res, Blocked)
    assert "355246002" in res.reason
    assert "build_id=355246002" in res.reason
    assert any("355246002" in l["url"] for l in res.links)


