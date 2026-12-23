"""Release-agent tests — finalize. Shared harness in tests/_harness.py."""
from tests._context import (
    context as _context,
    fresh_orchestrator,
    invoke as _invoke,
    invoke_effect as _invoke_effect,
)
from tests._context import approval as _approval
from tests._harness import *  # noqa: F401,F403




def test_remove_rc_tags_gate_build_shows_pending_brief():
    """build() with an injected pending approval → a needs_human brief naming the build, the
    stage, and the publish consequences."""
    from steps.finalize import remove_rc_tags_gate as gw
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    st = ReleaseState(release_id="2026-08")
    info = {"approval_id": "A1", "build_id": 1681228, "stage": "Remove RC Tags", "build_url": "u"}
    with mockctx.active({
        "approval": info,
        "stage_state": {"state": "pending", "result": None},
    }):
        out = as_dict(_invoke(gw.build, st))
    assert out["kind"] == "needs_human"
    assert "1681228" in out["prompt"] and "Remove RC Tags" in out["prompt"]
    assert "Maven Central" in out["prompt"]




def test_remove_rc_tags_gate_build_holds_when_not_parked():
    """No approval and an incomplete stage must hold; absence never skips the gate."""
    from steps.finalize import remove_rc_tags_gate as gw
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    st = ReleaseState(release_id="2026-08")
    with mockctx.active({
        "approval": None,
        "stage_state": {"state": "notStarted", "result": None},
    }):
        out = as_dict(_invoke(gw.build, st))
    assert out["kind"] == "needs_human"
    assert "isn't parked yet" in out["prompt"] and "remains incomplete" in out["prompt"]


def test_remove_rc_tags_gate_build_done_only_after_stage_succeeds():
    from steps.finalize import remove_rc_tags_gate as gw
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict

    st = ReleaseState(release_id="2026-08")
    with mockctx.active({
        "approval": None,
        "stage_state": {"state": "completed", "result": "succeeded"},
    }):
        out = as_dict(_invoke(gw.build, st))
    assert out["kind"] == "done" and "completed successfully" in out["note"]


def test_remove_rc_tags_gate_build_blocks_failed_stage():
    from steps.finalize import remove_rc_tags_gate as gw
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict

    st = ReleaseState(release_id="2026-08")
    with mockctx.active({
        "approval": None,
        "stage_state": {"state": "completed", "result": "failed"},
    }):
        out = as_dict(_invoke(gw.build, st))
    assert out["kind"] == "blocked" and "result 'failed'" in out["reason"]




def test_remove_rc_tags_gate_submit_approval_submits():
    """Preparation freezes the pending identity/comment; submission calls the injected writer."""
    from steps.finalize import remove_rc_tags_gate as gw
    from tests import _fixtures as mockctx
    from tools import pipelines as P
    st = ReleaseState(release_id="2026-08")
    sent = {}

    def fake_submit(org, project, approval_id, comment="", status="approved", timeout=60):
        sent.update(org=org, project=project, id=approval_id, comment=comment)
        return (True, f"approval {approval_id} -> approved")

    o = P.submit_pipeline_approval
    P.submit_pipeline_approval = fake_submit
    try:
        info = {"approval_id": "A1", "build_id": 123, "stage": "Remove RC Tags", "build_url": "u"}
        with mockctx.active({
            "approval": info,
            "stage_state": {"state": "pending", "result": None},
        }):
            ok, detail = _approval(gw.submit_approval, st, "go")
    finally:
        P.submit_pipeline_approval = o
    assert ok and detail == "approval A1 -> approved"
    assert sent == {"org": gw.CONFIG["org"], "project": gw.CONFIG["project"],
                    "id": "A1", "comment": "go"}


def test_remove_rc_tags_gate_submit_approval_rejects_different_stage():
    from steps.finalize import remove_rc_tags_gate as gw
    from tests import _fixtures as mockctx
    from tools import pipelines as P

    st = ReleaseState(release_id="2026-08")
    original = P.submit_pipeline_approval
    P.submit_pipeline_approval = lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError("wrong stage must not be submitted")
    )
    try:
        info = {
            "approval_id": "A2",
            "build_id": 124,
            "stage": "Publish GitHub Release Notes",
            "build_url": "u",
        }
        with mockctx.active({
            "approval": info,
            "stage_state": {"state": "pending", "result": None},
        }):
            ok, detail = _approval(gw.submit_approval, st, "go")
    finally:
        P.submit_pipeline_approval = original
    assert not ok
    assert "not 'Remove RC Tags'" in detail


def test_remove_rc_tags_gate_submit_refuses_completed_stage_without_approval_identity():
    from steps.finalize import remove_rc_tags_gate as gw
    from tests import _fixtures as mockctx

    st = ReleaseState(release_id="2026-08")
    with mockctx.active({
        "approval": None,
        "stage_state": {"state": "completed", "result": "succeeded"},
    }):
        ok, detail = _approval(gw.submit_approval, st, "go")
    assert not ok
    assert "No identifiable pending approval" in detail
    assert "Stage completion alone" in detail


def test_remove_rc_tags_gate_refuses_later_gate_even_when_original_stage_completed():
    from steps.finalize import remove_rc_tags_gate as gw
    from tests import _fixtures as mockctx

    st = ReleaseState(release_id="2026-08")
    later = {
        "approval_id": "A2",
        "build_id": 125,
        "stage": "Publish GitHub Release Notes",
        "build_url": "u",
    }
    with mockctx.active({
        "approval": later,
        "stage_state": {"state": "completed", "result": "succeeded"},
    }):
        ok, detail = _approval(gw.submit_approval, st, "recover")
    assert not ok
    assert "not 'Remove RC Tags'" in detail




def test_remove_rc_tags_gate_submit_approval_skip_knob():
    """Legacy submit: skip blocks preparation; it never fabricates provider success."""
    from steps.finalize import remove_rc_tags_gate as gw
    from tests import _fixtures as mockctx
    st = ReleaseState(release_id="2026-08")
    with mockctx.active({"approval": {"approval_id": "A1", "build_id": 1, "stage": "x", "build_url": "u"},
                         "submit": "skip"}):
        ok, detail = _approval(gw.submit_approval, st, "go")
    assert not ok and "submit='skip' cannot authorize" in detail




# ---- Phase 4: publish_notes_gate (auto-approve & monitor 'Publish GitHub Release Notes') ----

def test_publish_notes_gate_auto_submits_when_parked_at_notes(monkeypatch):
    """When parked at `PublishGitHubReleaseNotes`, `publish_notes_gate` auto-submits the ADO
    approval and returns `InProgress` to poll stage completion."""
    from steps.finalize import publish_notes_gate as PG
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    from tools import pipelines as P

    st = ReleaseState(release_id="2026-08")
    sent = {}

    def fake_submit(org, project, approval_id, comment="", status="approved", timeout=60):
        sent.update(org=org, project=project, id=approval_id, comment=comment)
        return (True, f"approval {approval_id} -> approved")

    monkeypatch.setattr(P, "submit_pipeline_approval", fake_submit)
    info = {"approval_id": "A2", "build_id": 1678611, "stage": "Publish GitHub Release Notes",
            "stage_id": "PublishGitHubReleaseNotes", "build_url": "u"}
    with mockctx.active({"approval": info, "stage_state": {"state": "pending", "result": None}}):
        out = as_dict(_invoke(PG.build, st))
    assert out["kind"] == "in_progress"
    assert "A2" in out["note"] and "1678611" in out["note"]
    assert sent["id"] == "A2" and sent["org"] == PG.CONFIG["org"] and sent["project"] == PG.CONFIG["project"]


def test_publish_notes_gate_done_when_stage_completed():
    """If the notes stage completed successfully -> Done without re-submitting."""
    from steps.finalize import publish_notes_gate as PG
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict

    st = ReleaseState(release_id="2026-08")
    with mockctx.active({"stage_state": {"state": "completed", "result": "succeeded"}}):
        out = as_dict(_invoke(PG.build, st))
    assert out["kind"] == "done" and "completed" in out["note"]


def test_publish_notes_gate_blocks_when_stage_failed():
    """Failed/skipped notes stage -> Blocked."""
    from steps.finalize import publish_notes_gate as PG
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict

    st = ReleaseState(release_id="2026-08")
    with mockctx.active({"stage_state": {"state": "completed", "result": "failed"}}):
        out = as_dict(_invoke(PG.build, st))
    assert out["kind"] == "blocked" and "failed" in out["reason"]


def test_publish_notes_gate_blocks_and_refuses_different_stage(monkeypatch):
    """Parked at a DIFFERENT stage (e.g. Remove RC Tags) -> Blocked and NEVER submits."""
    from steps.finalize import publish_notes_gate as PG
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict
    from tools import pipelines as P

    monkeypatch.setattr(P, "submit_pipeline_approval", lambda *_a, **_k: (_ for _ in ()).throw(
        AssertionError("wrong stage must never be auto-approved")))
    st = ReleaseState(release_id="2026-08")
    info = {"approval_id": "A1", "build_id": 1, "stage": "Remove RC Tags", "stage_id": "RemoveRCTags", "build_url": "u"}
    with mockctx.active({"approval": info, "stage_state": {"state": "notStarted", "result": None}}):
        out = as_dict(_invoke(PG.build, st))
    assert out["kind"] == "blocked"
    assert "Remove RC Tags" in out["reason"] and "refusing to auto-approve" in out["reason"]


def test_publish_notes_gate_waits_when_not_parked():
    """Nothing parked + notes not completed -> InProgress (auto-poll)."""
    from steps.finalize import publish_notes_gate as PG
    from tests import _fixtures as mockctx
    from orchestrator.outcomes import as_dict

    st = ReleaseState(release_id="2026-08")
    with mockctx.active({"approval": None, "stage_state": None}):
        out = as_dict(_invoke(PG.build, st))
    assert out["kind"] == "in_progress" and "Waiting for Release Orchestrator" in out["note"]




def test_integ_prs_reads_versions_from_state():
    """integ_prs uses state.versions as the source of truth (no versions mock, no re-discovery),
    and derives authenticator branches from its stored release branch."""
    from tests import _fixtures as mockctx
    from steps.finalize import integ_prs as S
    from tools import prs as P
    restore = _patch_pr_reads(P, exists=True, existing_pr=None, behind=0, gradle=[], conflicts=[])
    st = ReleaseState(release_id="2026-08")
    st.record_versions({"common": "24.6.0", "msal": "8.4.2", "broker": "16.5.0",
                        "authenticator": "release/2026/08/22"})
    try:
        with mockctx.active({"pbi": "skip"}):        # NO versions mock -> must come from state
            p = S.plan(_context(st))
    finally:
        restore()
    by = {r["key"]: r for r in p["repos"]}
    assert by["msal"]["prs"][1]["head"] == "release-integration/8.4.2"
    auth = by["authenticator"]["prs"]
    assert auth[0]["head"] == "working-release/2026/08/22"        # WR token from the release branch
    assert auth[0]["base"] == "release/2026/08/22"                # R is the stored branch
    assert auth[1]["head"] == "release-integration/2026/08/22" and auth[1]["base"] == "working"




def test_integ_prs_plan_computes_8_prs_offline():
    """plan() computes 2 PRs for each of the 4 repos with the right head/base/labels and
    an RI-edit analysis for the integration PRs — all offline."""
    from tests import _fixtures as mockctx
    from steps.finalize import integ_prs as S
    from tools import prs as P
    restore = _patch_pr_reads(P, exists=True, existing_pr=None, behind=3,
                              gradle=["msal/build.gradle"], conflicts=["msal/build.gradle", "changelog"])
    st = ReleaseState(release_id="2026-08")
    knobs = {"versions": {"common": "24.6.0", "msal": "8.4.2", "broker": "20.1.0",
                          "authenticator": "9.9.9"}, "pbi": "skip"}
    try:
        with mockctx.active(knobs):
            p = S.plan(_context(st))
    finally:
        restore()
    assert p["ready"] and len(p["repos"]) == 4
    by = {r["key"]: r for r in p["repos"]}
    # msal freeze + integration branches/targets
    msal = by["msal"]["prs"]
    assert msal[0]["kind"] == "freeze" and msal[0]["head"] == "working/release/8.4.2" and msal[0]["base"] == "release/8.4.2"
    assert msal[1]["kind"] == "integration" and msal[1]["head"] == "release-integration/8.4.2" and msal[1]["base"] == "dev"
    # authenticator integration targets 'working', not 'dev', with hyphenated WR prefix
    auth = by["authenticator"]["prs"]
    assert auth[1]["base"] == "working" and auth[0]["head"] == "working-release/9.9.9"
    # labels: all github/GHE repos get skip-coverage-check + changelog:none; common also gets Skip-Consumers-Check
    assert set(by["common"]["labels"]) == {"skip-coverage-check", "Skip-Consumers-Check", "changelog:none"}
    assert set(by["msal"]["labels"]) == {"skip-coverage-check", "changelog:none"}
    assert set(by["broker"]["labels"]) == {"skip-coverage-check", "changelog:none"}
    # ADO PR body uses WIClose URL for the PBI; GitHub PR body uses AB#<id>
    auth_body = S.pr_body("authenticator", "freeze", auth[0] | {"wr": "working-release/9.9.9", "r": "release/9.9.9"}, "3852055")
    assert "WIClose: https://identitydivision.visualstudio.com/Engineering/_workitems/edit/3852055" in auth_body
    gh_body = S.pr_body("msal", "freeze", {"wr": "working/release/8.4.2", "r": "release/8.4.2"}, "3852055")
    assert "\nAB#3852055\n" in gh_body and "WIClose:" not in gh_body
    # RI analysis separates the human conflict (changelog) from the build.gradle revert
    ri = msal[1]["ri_analysis"]
    assert ri["behind_target"] == 3 and ri["gradle_to_revert"] == ["msal/build.gradle"]
    assert ri["human_conflicts"] == ["changelog"]




def test_integ_prs_in_progress_when_branch_missing():
    """A missing required branch → InProgress (waiting on the orchestrator), not a crash."""
    from tests import _fixtures as mockctx
    from steps.finalize import integ_prs as S
    from tools import prs as P
    restore = _patch_pr_reads(P, exists=False)
    st = ReleaseState(release_id="2026-08")
    try:
        with mockctx.active({
            "versions": {"msal": "8.4.2"}, "repos": ["msal"], "pbi": "skip",
        }):
            out = _invoke(S.build, st)
    finally:
        restore()
    assert out.kind == "in_progress"




def test_orchestrator_finalization_monitors_stage_states():
    from tests import _fixtures as mockctx
    from steps.finalize import orchestrator_finalization as S

    st = ReleaseState(release_id="2026-08")
    with mockctx.active({"stage": "wait"}):
        out = _invoke(S.build, st)
        assert out.kind == "in_progress" and out.poll_in_min == 120
    with mockctx.active({"stage": "failed"}):
        assert _invoke(S.build, st).kind == "blocked"
    with mockctx.active({"stage": "ready", "final": {
        "orchestrator_run_id": 1690355,
        "mrwp_run_id": 1692575,
    }}):
        assert _invoke(S.build, st).kind == "done"
    assert st.pipeline_runs["final"] == {
        "orchestrator_run_id": "1690355",
        "mrwp_run_id": "1692575",
        "resolved_at": st.pipeline_runs["final"]["resolved_at"],
    }


def test_orchestrator_finalization_monitors_stable_stage_identifier(monkeypatch):
    from steps.finalize import orchestrator_finalization as S
    from tools import pipelines as P

    calls = []

    def finalization_state(org, project, release, stage_ref):
        calls.append((org, project, release, stage_ref))
        return True, {"status": "waiting", "stage_state": "inProgress"}, ""

    monkeypatch.setattr(P, "orchestrator_finalization_status", finalization_state)
    st = ReleaseState(release_id="2026-08")
    out = _invoke(S.build, st)

    assert out.kind == "in_progress"
    assert calls[-1][-1] == "PublishGitHubReleaseNotes"
    assert S.STAGE_NAME == "Publish GitHub Release Notes"


def test_orchestrator_finalization_ado_reads_respect_two_hour_cadence(monkeypatch):
    from datetime import datetime, timedelta, timezone
    from orchestrator.state import StepState
    from steps.finalize import orchestrator_finalization as S
    from tools import pipelines as P

    started = datetime(2026, 9, 16, 8, 0, tzinfo=timezone.utc)
    st = ReleaseState(release_id="2026-09", ccd="2026-09-09", timezone="UTC")
    st.set_step("finalize", "orchestrator_finalization", StepState(
        status="in_flight",
        note="Still running",
        data={
            "in_flight_since": started.isoformat(),
            "last_polled_at": started.isoformat(),
            "poll_in_min": 120,
        },
    ))
    calls = []
    monkeypatch.setattr(P, "orchestrator_finalization_status", lambda *args: (
        calls.append(args) or True, {"status": "waiting"}, "still running"))

    assert S.build(_context(st, now=started + timedelta(minutes=119))).kind == "in_progress"
    assert calls == []
    assert S.build(_context(st, now=started + timedelta(minutes=120))).kind == "in_progress"
    assert len(calls) == 1


def test_orchestrator_finalization_force_poll_bypasses_two_hour_cadence(monkeypatch):
    """Interactive drains and explicit retries pass `force_poll=True` so live ADO state is read immediately."""
    from datetime import datetime, timedelta, timezone
    from orchestrator.state import StepState
    from steps.finalize import orchestrator_finalization as S
    from tools import pipelines as P

    started = datetime(2026, 9, 16, 8, 0, tzinfo=timezone.utc)
    st = ReleaseState(release_id="2026-09", ccd="2026-09-09", timezone="UTC")
    st.set_step("finalize", "orchestrator_finalization", StepState(
        status="in_flight",
        note="Still running",
        data={
            "in_flight_since": started.isoformat(),
            "last_polled_at": started.isoformat(),
            "poll_in_min": 120,
        },
    ))
    calls = []
    monkeypatch.setattr(P, "orchestrator_finalization_status", lambda *args, **kw: (
        calls.append(args) or True,
        {"status": "ready", "orchestrator_run_id": "1737120", "mrwp_run_id": "1741046"},
        "",
    ))

    # Scheduled poll within 2 hours skips ADO; forced poll checks immediately and advances.
    assert S.build(_context(st, now=started + timedelta(minutes=5))).kind == "in_progress"
    assert calls == []
    out = S.build(_context(st, now=started + timedelta(minutes=5), force_poll=True))
    assert out.kind == "done"
    assert len(calls) == 1


def test_integ_prs_build_only_prepares_pr_action():
    from tests import _fixtures as mockctx
    from steps.finalize import integ_prs as S
    from tools import prs as P

    restore = _patch_pr_reads(
        P, exists=True, existing_pr=None, behind=0, gradle=[], conflicts=[])
    st = ReleaseState(release_id="2026-08")
    try:
        with mockctx.active({
            "versions": {"msal": "8.4.2"},
            "repos": ["msal"],
            "pbi": "skip",
        }):
            out = _invoke(S.build, st)
    finally:
        restore()

    assert out.kind == "needs_skill"
    assert out.tool == "create-integration-prs"




def test_integ_prs_blocked_without_versions():
    """No versions resolved (and az blocked) → Blocked, no network crash."""
    from tests import _fixtures as mockctx
    from steps.finalize import integ_prs as S
    st = ReleaseState(release_id="2026-08")
    with mockctx.active({"repos": ["msal"]}):
        out = _invoke(S.build, st)
    assert out.kind == "blocked"


def test_step_action_persists_external_blocked_outcome():
    from argparse import Namespace
    from orchestrator.commands.step_action import prepare_step

    st = ReleaseState(release_id="2026-08")
    _active_step(st, "finalize", "integ_prs")
    orch = Orchestrator(CONFIG, st, step_defaults={})
    out = prepare_step(
        Namespace(
            phase="finalize",
            step="integ_prs",
            release=st.release_id,
            param=[],
            reserve=False,
            executor=None,
        ),
        st,
        orch,
    )
    assert out["kind"] == "blocked"
    assert out["state_changed"] is True
    assert st.get_step("finalize", "integ_prs").status == "blocked"




def _integration_provider(monkeypatch, *, behind=0, conflicts=()):
    from pathlib import Path
    from tools import git_review as G, prs as P

    tips, prs, writes = {}, {}, []
    tip = lambda name: tips.setdefault(name, "1" * 40)
    monkeypatch.setattr(G, "clean_repository", lambda root: Path(root))
    monkeypatch.setattr(G, "remote_url", lambda root: "https://example.test/msal.git")
    monkeypatch.setattr(G, "remote_tip", lambda root, remote, name: tip(name))
    monkeypatch.setattr(P, "provider_branch_object_id", lambda target, name: tip(name))
    monkeypatch.setattr(P, "provider_repository_urls", lambda target: ["https://example.test/msal.git"])
    monkeypatch.setattr(P, "gh_find_open_pr",
                        lambda repo, head, base: (True, prs.get((head, base)), ""))

    def plan_ri(root, head, base, target):
        if conflicts:
            raise ValueError("Human conflicts: " + ", ".join(conflicts))
        return {"behind": behind, "ahead": 0, "commit": "reviewed commit" if behind else None,
                "commit_id": "2" * 40 if behind else head, "tree": "3" * 40,
                "parents": [head, base], "message": "Merge and restore Gradle",
                "files_before": {"msal/build.gradle": "old"},
                "files_after": {"msal/build.gradle": "reviewed"},
                "gradle_reverted": ["msal/build.gradle"] if behind else []}

    def push(root, remote, head, expected, content, validate):
        validate()
        assert tips[head] == expected
        tips[head] = content["commit_id"]
        writes.append(("push", head))

    def create(repo, head, base, title, body, labels=None):
        url = f"https://example.test/pr/{len(prs) + 1}"
        prs[head, base] = {"number": len(prs) + 1, "title": title, "body": body,
                           "labels": list(labels or []), "url": url}
        writes.append((head, base))
        return True, url, ""

    pbi_store = {}

    def create_pbi(org, project, title, **k):
        pbi_store["4242"] = {"id": "4242", "title": title, "type": "Product Backlog Item", "project": project}
        writes.append(("pbi", 4242))
        return True, 4242, "https://example.test/wi/4242", ""

    monkeypatch.setattr(G, "plan_ri", plan_ri)
    monkeypatch.setattr(G, "push_reviewed", push)
    monkeypatch.setattr(P, "gh_create_pr", create)
    monkeypatch.setattr(P, "create_pbi", create_pbi)
    monkeypatch.setattr(P, "read_pbi", lambda org, project, wid: (True, pbi_store.get(str(wid)), ""))
    return writes


def _run_integration_review(ns):
    from orchestrator import write_review as W
    from orchestrator.commands import integ_prs_cmd as CMD

    with C.state_lock(ns.runs_root, ns.release):
        _, orch = C.load_orch(ns.runs_root, ns.release, ns.config)
        step_inputs = W.step_defaults(orch, "finalize", "integ_prs")
        plan = CMD.integration_plan(orch.context("finalize", "integ_prs", inputs=step_inputs), ns)
        ns.review_hash = W.review_hash(orch, "finalize", "integ_prs", plan)
        return CMD.cmd_create_integration_prs(ns)


def test_create_integration_prs_dry_run_writes_nothing(monkeypatch):
    """The command's default (no --execute) prints the plan and performs NO writes."""
    import tempfile
    from orchestrator.commands import integ_prs_cmd as CMD
    writes = _integration_provider(monkeypatch)
    with tempfile.TemporaryDirectory() as d:
        ns, restore_mocks = _integ_release(d, {"versions": {"msal": "8.4.2"},
                                             "repos": ["msal"], "pbi": "skip"})
        try:
            rc = CMD.cmd_create_integration_prs(ns)
        finally:
            restore_mocks()
    assert rc == 0 and writes == []




def test_create_integration_prs_execute_opens_and_records(monkeypatch):
    """--execute opens the msal PRs (freeze + integration), does the RI edit, and records the step."""
    import tempfile
    from orchestrator.commands import integ_prs_cmd as CMD
    from orchestrator import cli_common as _C
    created = _integration_provider(monkeypatch, behind=2)
    with tempfile.TemporaryDirectory() as d:
        ns, restore_mocks = _integ_release(d, {"versions": {"msal": "8.4.2"},
                                               "repos": ["msal"]})
        ns.execute = True
        try:
            rc = _run_integration_review(ns)
            after = _C.load_state(d, "2026-08")
        finally:
            restore_mocks()
    assert rc == 0
    assert ("working/release/8.4.2", "release/8.4.2") in created        # freeze opened
    assert ("release-integration/8.4.2", "dev") in created              # integration opened
    assert after.is_done("finalize", "integ_prs")                       # step recorded
    assert ("push", "release-integration/8.4.2") in created
    assert after.get_step("finalize", "integ_prs").data["last_write_review"]["hash"] == ns.review_hash




def test_create_integration_prs_opens_pr_with_conflict_banner_without_pushing(monkeypatch):
    """A human merge conflict on an RI branch skips auto-push for that branch (never guesses)
    while still opening both Freeze and Integration PRs with an explicit conflict banner."""
    import tempfile
    from orchestrator import cli_common as _C
    created = _integration_provider(monkeypatch, behind=1, conflicts=[".pipelines/app.yml"])
    with tempfile.TemporaryDirectory() as d:
        ns, restore_mocks = _integ_release(d, {"versions": {"msal": "8.4.2"},
                                               "repos": ["msal"], "pbi": "skip"})
        ns.execute = True
        try:
            rc = _run_integration_review(ns)
            after = _C.load_state(d, "2026-08")
        finally:
            restore_mocks()
    assert rc == 0
    assert ("push", "release-integration/8.4.2") not in created          # never pushes conflicted merge
    assert ("working/release/8.4.2", "release/8.4.2") in created        # freeze still opened
    assert ("release-integration/8.4.2", "dev") in created              # integration still opened
    rec = after.get_step("finalize", "integ_prs")
    assert ".pipelines/app.yml" in rec.note and "Manual conflict resolution needed" in rec.note


def test_create_integration_prs_isolates_conflict_across_multiple_repos(monkeypatch):
    """When one repo's RI branch conflicts, other clean repos still get their auto-sync push
    and all PRs across all repos are created."""
    import tempfile
    from steps.finalize import _git_write_plans as WP
    from tools import git_review as G

    created = _integration_provider(monkeypatch, behind=2)
    orig_plan_ri = G.plan_ri

    def per_repo_plan_ri(root, head, base, target, **kw):
        if "msal" in str(root):
            raise G.MergeConflictError(
                "Merge conflicts require human resolution: .pipelines/app.yml",
                conflicts=(".pipelines/app.yml",),
            )
        return orig_plan_ri(root, head, base, target)

    monkeypatch.setattr(G, "plan_ri", per_repo_plan_ri)
    with tempfile.TemporaryDirectory() as d:
        ns, restore_mocks = _integ_release(d, {
            "versions": {"common": "24.6.0", "msal": "8.4.2"},
            "repos": ["common", "msal"],
            "pbi": "skip",
        })
        ns.execute = True
        try:
            rc = _run_integration_review(ns)
        finally:
            restore_mocks()
    assert rc == 0
    assert ("push", "release-integration/24.6.0") in created            # common clean -> pushed
    assert ("push", "release-integration/8.4.2") not in created         # msal conflicted -> skipped push
    assert ("working/release/24.6.0", "release/24.6.0") in created
    assert ("release-integration/24.6.0", "dev") in created
    assert ("working/release/8.4.2", "release/8.4.2") in created
    assert ("release-integration/8.4.2", "dev") in created
    assert WP._extract_ri_conflicts(ValueError("unrelated error")) is None




def test_release_announcement_builds_channel_post_from_state_versions():
    """build() returns a needs_skill microsoft_teams channel post with the SDK table from
    state.versions and the correct title/target."""
    from tests import _fixtures as mockctx
    from steps.finalize import release_announcement as RA
    from orchestrator.outcomes import as_dict
    st = ReleaseState(release_id="2026-08", ccd="2026-08-26")
    st.record_versions({"common": "24.6.0", "msal": "8.4.2", "broker": "16.5.0",
                        "authenticator": "release/2026/08/22"})
    with mockctx.active({}):
        out = as_dict(_invoke(RA.build, st))
    assert out["kind"] == "needs_skill"
    assert out["tool"] == "microsoft_teams-SendMessageToChannel"
    p = out["payload"]
    assert p["teamId"] == RA.CONFIG["team_id"] and p["channelId"] == RA.CONFIG["channel_id"]
    assert p["subject"] == "Auth Client Android SDKs August 2026 Release"
    assert p["contentType"] == "html"
    # table shows the 3 SDKs with their versions; authenticator branch is NOT in the table
    for v in ("24.6.0", "8.4.2", "16.5.0"):
        assert v in p["content"]
    assert "2026/08/22" not in p["content"]
    assert out["outbound"] is True




def test_release_announcement_cc_grouped_by_team():
    """cc renders one line PER TEAM (bold group label + member @mentions), and the mentions
    array covers every member across groups."""
    import json as _json
    from tests import _fixtures as mockctx
    from steps.finalize import release_announcement as RA
    st = ReleaseState(release_id="2026-08", ccd="2026-08-26")
    st.record_versions({"common": "24.6.0", "msal": "8.4.2", "broker": "16.5.0"})
    groups = [{"group": "OneAuth", "members": [{"name": "Nick Bopp", "email": "nichbop@microsoft.com"}]},
              {"group": "Native Auth", "members": [{"name": "Yu Xin", "email": "yuxin@microsoft.com"}]}]
    with mockctx.active({"cc_groups": groups}):
        out = _invoke(RA.build, st)
    content = out.payload["content"]
    assert "<b>OneAuth</b>: @Nick Bopp" in content
    assert "<b>Native Auth</b>: @Yu Xin" in content
    mentions = _json.loads(out.payload["mentions"])
    assert {m["id"] for m in mentions} == {"nichbop@microsoft.com", "yuxin@microsoft.com"}


def test_prs_decode_output_handles_utf8_and_windows_cp1252_em_dash(monkeypatch):
    """Windows az.cmd emits cp1252 bytes (0x97 for '—'); _decode_output preserves UTF-8 and falls back cleanly."""
    from tools import prs as PR
    monkeypatch.setattr(PR.locale, "getpreferredencoding", lambda do_setlocale=False: "cp1252")
    expected = '{"System.Title": "Android 2026-12-07 release \u2014 integration PRs"}'
    assert PR._decode_output(expected.encode("utf-8")) == expected
    assert PR._decode_output(expected.encode("cp1252")) == expected


def test_az_create_pr_sends_multiline_utf8_body_via_json_file(monkeypatch):
    """az_create_pr uses az rest --body @file so multiline descriptions are never truncated by Windows cmd.exe."""
    import json as _json
    from pathlib import Path
    from tools import prs as PR
    captured = {}

    def fake_run(args, cwd=None, timeout=120):
        body_arg = args[args.index("--body") + 1]
        assert body_arg.startswith("@")
        captured["payload"] = _json.loads(Path(body_arg[1:]).read_text(encoding="utf-8"))
        return 0, '{"pullRequestId": 999}', ""

    monkeypatch.setattr(PR, "_run", fake_run)
    ok, url, detail = PR.az_create_pr(
        "https://msazure.visualstudio.com/", "One", "AD-MFA",
        "working-release/2026/12/08", "release/2026/12/08",
        "Working/release/2026/12/08", "## authenticator \u2014 Freeze\n\nAB#3852055\n",
    )
    assert ok and url.endswith("/pullrequest/999") and detail == ""
    assert captured["payload"]["description"] == "## authenticator \u2014 Freeze\n\nAB#3852055\n"
    assert "workItemRefs" not in captured["payload"]


def test_cross_org_ado_pbi_detection():
    from steps.finalize import _git_write_plans as WP
    assert WP._is_cross_org_ado_pbi("https://msazure.visualstudio.com/", "https://identitydivision.visualstudio.com") is True
    assert WP._is_cross_org_ado_pbi("https://dev.azure.com/msazure/", "https://identitydivision.visualstudio.com") is True
    assert WP._is_cross_org_ado_pbi("https://identitydivision.visualstudio.com/", "https://dev.azure.com/identitydivision") is False
    assert WP._is_cross_org_ado_pbi("https://example.test/org/", "https://identitydivision.visualstudio.com") is False


def test_canonical_pr_body_strips_ado_ai_description_footer():
    from steps.finalize import _git_write_plans as WP
    base = "## authenticator \u2014 Freeze\n\nAB#3852055\n\n### What this PR does\nMerge."
    with_bot = base + "\n\n----\n#### AI description  (iteration 1)\n#### PR Classification\nCI/CD build configuration fix"
    assert WP._canonical_pr_body(with_bot) == WP._canonical_pr_body(base)
    assert WP._canonical_pr_title("Working/release/0.045.3325, Fixes AB#3852055") == "Working/release/0.045.3325"
    assert WP._canonical_pr_title("Release integration/0.045.3325 [AB#3852055]") == "Release integration/0.045.3325"


def test_az_find_open_pr_fetches_full_description_when_list_truncates_at_400_chars(monkeypatch):
    """az repos pr list truncates description at 400 chars; az_find_open_pr hydrates full body via pr show."""
    import json as _json
    from tools import prs as PR
    full_body = "x" * 650

    def fake_run(args, cwd=None, timeout=60):
        if "list" in args:
            return 0, _json.dumps([{"pullRequestId": 123, "title": "T", "description": full_body[:400]}]), ""
        if "show" in args:
            return 0, _json.dumps({"pullRequestId": 123, "title": "T", "description": full_body}), ""
        raise AssertionError(f"unexpected args: {args}")

    monkeypatch.setattr(PR, "_run", fake_run)
    ok, pr, detail = PR.az_find_open_pr("https://msazure.visualstudio.com/", "One", "AD-MFA", "h", "b")
    assert ok and detail == "" and pr["body"] == full_body





def test_release_announcement_cc_mode_self_pings_only_you():
    """cc_mode='self' mentions ONLY self_email (safe test — never pings the real members)."""
    import json as _json
    from tests import _fixtures as mockctx
    from steps.finalize import release_announcement as RA
    st = ReleaseState(release_id="2026-08", ccd="2026-08-26")
    st.record_versions({"common": "24.6.0"})
    with mockctx.active({"cc_mode": "self", "self_email": "pedroro@microsoft.com"}):
        out = _invoke(RA.build, st)
    mentions = _json.loads(out.payload["mentions"])
    assert mentions == [{"displayName": "pedroro", "id": "pedroro@microsoft.com", "type": "user"}]




def test_release_announcement_post_to_renders_plain_text_real_cc():
    """A test redirect (post_to) shows the FULL real cc grouped as PLAIN TEXT — real member
    names present, but NO mentions (nobody pinged), mirroring reality closely."""
    from tests import _fixtures as mockctx
    from steps.finalize import release_announcement as RA
    st = ReleaseState(release_id="2026-08", ccd="2026-08-26")
    st.record_versions({"common": "24.6.0"})
    with mockctx.active({"post_to": {"teamId": "T", "channelId": "19:test@thread.tacv2"}}):
        out = _invoke(RA.build, st)
    content = out.payload["content"]
    assert "mentions" not in out.payload                 # nobody @-pinged
    # full real cc present, grouped, as plain text (no @)
    assert "<b>CP/Intune</b>: Bing Xia" in content
    assert "<b>Native Auth</b>: Yu Xin" in content
    assert "@Bing Xia" not in content
    # explicit cc_mode:self still overrides a redirect
    with mockctx.active({"post_to": {"teamId": "T", "channelId": "19:test@thread.tacv2"},
                         "cc_mode": "self", "self_email": "pedroro@microsoft.com"}):
        out2 = _invoke(RA.build, st)
    import json as _json
    assert _json.loads(out2.payload["mentions"]) == \
        [{"displayName": "pedroro", "id": "pedroro@microsoft.com", "type": "user"}]




def test_release_announcement_cc_mode_off_is_plain_text():
    """cc_mode='off' lists member names grouped as plain text with NO mentions key."""
    from tests import _fixtures as mockctx
    from steps.finalize import release_announcement as RA
    st = ReleaseState(release_id="2026-08", ccd="2026-08-26")
    st.record_versions({"common": "24.6.0"})
    groups = [{"group": "OneAuth", "members": [{"name": "Nick Bopp", "email": "nichbop@microsoft.com"}]}]
    with mockctx.active({"cc_mode": "off", "cc_groups": groups}):
        out = _invoke(RA.build, st)
    assert "mentions" not in out.payload
    assert "<b>OneAuth</b>: Nick Bopp" in out.payload["content"]
    assert "@Nick Bopp" not in out.payload["content"]




def test_release_announcement_post_to_redirects_target():
    """The `post_to` mock redirects to a test channel while keeping the post real."""
    from tests import _fixtures as mockctx
    from steps.finalize import release_announcement as RA
    st = ReleaseState(release_id="2026-08", ccd="2026-08-26")
    st.record_versions({"common": "24.6.0", "msal": "8.4.2", "broker": "16.5.0"})
    with mockctx.active({"post_to": {"teamId": "T-test", "channelId": "19:test@thread.tacv2"}}):
        out = _invoke(RA.build, st)
    assert out.payload["teamId"] == "T-test"
    assert out.payload["channelId"] == "19:test@thread.tacv2"




def test_release_announcement_blocks_without_versions():
    """No SDK versions anywhere -> Blocked (never posts an empty table)."""
    from tests import _fixtures as mockctx
    from steps.finalize import release_announcement as RA
    st = ReleaseState(release_id="2026-08", ccd="2026-08-26")   # no versions recorded
    with mockctx.active({}):
        out = _invoke(RA.build, st)
    assert out.kind == "blocked"




def test_release_announcement_month_year_from_release_id_without_ccd():
    """Title month/year matches the calendar month of release_id even when no CCD is set."""
    from tests import _fixtures as mockctx
    from steps.finalize import release_announcement as RA
    st = ReleaseState(release_id="2026-08")                     # no ccd
    st.record_versions({"common": "1.0.0"})
    with mockctx.active({}):
        out = _invoke(RA.build, st)
    assert out.payload["subject"] == "Auth Client Android SDKs August 2026 Release"




def test_verify_pub_all_published_done():
    """All three artifacts present on Maven Central -> Done, with links."""
    from tests import _fixtures as mockctx
    from steps.finalize import verify_pub as VP
    st = ReleaseState(release_id="2026-08")
    st.record_versions({"common": "24.6.0", "msal": "8.4.2"})
    with mockctx.active({"results": {"common4j": "published", "common": "published", "msal": "published"}}):
        out = _invoke(VP.build, st)
    assert out.kind == "done"
    assert "24.6.0" in out.note and "8.4.2" in out.note
    assert any("24.6.0" in (l.get("url") or "") for l in out.links)




def test_verify_pub_missing_is_in_progress():
    """A not-yet-published artifact -> InProgress (poll), never Blocked/failed."""
    from tests import _fixtures as mockctx
    from steps.finalize import verify_pub as VP
    st = ReleaseState(release_id="2026-08")
    st.record_versions({"common": "24.6.0", "msal": "8.4.2"})
    with mockctx.active({"results": {"common4j": "published", "common": "published", "msal": "missing"}}):
        out = _invoke(VP.build, st)
    assert out.kind == "in_progress"
    assert "MSAL 8.4.2" in out.note                # names the pending artifact
    assert "Common 24.6.0" in out.note             # notes what's already published




def test_verify_pub_network_error_blocks():
    """A check that errors out -> Blocked (surface it; don't assume 'not published')."""
    from tests import _fixtures as mockctx
    from steps.finalize import verify_pub as VP
    st = ReleaseState(release_id="2026-08")
    st.record_versions({"common": "24.6.0", "msal": "8.4.2"})
    with mockctx.active({"results": {"common4j": "published", "common": "error", "msal": "published"}}):
        out = _invoke(VP.build, st)
    assert out.kind == "blocked" and "Common 24.6.0" in out.reason




def test_verify_pub_blocks_without_versions():
    """No versions in state -> Blocked (nothing to verify)."""
    from tests import _fixtures as mockctx
    from steps.finalize import verify_pub as VP
    st = ReleaseState(release_id="2026-08")
    with mockctx.active({}):
        out = _invoke(VP.build, st)
    assert out.kind == "blocked"




def test_verify_pub_common4j_uses_common_version():
    """Common4j is checked at the COMMON version (not a separate one)."""
    from tests import _fixtures as mockctx
    from steps.finalize import verify_pub as VP
    from tools import maven as M
    st = ReleaseState(release_id="2026-08")
    st.record_versions({"common": "24.6.0", "msal": "8.4.2"})
    seen = {}

    def fake(key, version, timeout=25):
        seen[key] = version
        return (True, True, "ok")

    o = M.is_published
    M.is_published = fake
    try:
        with mockctx.active({}):
            _invoke(VP.build, st)
    finally:
        M.is_published = o
    assert seen == {"common4j": "24.6.0", "common": "24.6.0", "msal": "8.4.2"}


def test_verify_pub_blocks_when_publish_external_stage_failed():
    """Missing Maven artifacts + failed/canceled/skipped `PublishExternal` -> Blocked immediately."""
    from tests import _fixtures as mockctx
    from steps.finalize import verify_pub as VP

    st = ReleaseState(release_id="2026-08")
    st.record_versions({"common": "24.6.0", "msal": "8.4.2"})
    for bad_result in ("failed", "canceled", "skipped"):
        with mockctx.active({
            "results": {"common4j": "missing", "common": "missing", "msal": "missing"},
            "publish_stage": {"state": "completed", "result": bad_result, "build_id": 1737120},
        }):
            out = _invoke(VP.build, st)
        assert out.kind == "blocked", bad_result
        assert "PublishExternal" in out.reason and bad_result in out.reason
        assert any("buildId=1737120" in (l.get("url") or "") for l in out.links)


def test_verify_pub_in_progress_reflects_publish_external_state():
    """`PublishExternal` still running vs succeeded distinguishes ADO build wait from Maven propagation."""
    from tests import _fixtures as mockctx
    from steps.finalize import verify_pub as VP

    st = ReleaseState(release_id="2026-08")
    st.record_versions({"common": "24.6.0", "msal": "8.4.2"})
    with mockctx.active({
        "results": {"common4j": "missing", "common": "missing", "msal": "missing"},
        "publish_stage": {"state": "inProgress", "result": None, "build_id": 1737120},
    }):
        out_running = _invoke(VP.build, st)
    assert out_running.kind == "in_progress"
    assert "inProgress" in out_running.note
    assert any("buildId=1737120" in (l.get("url") or "") for l in out_running.links)

    with mockctx.active({
        "results": {"common4j": "published", "common": "published", "msal": "missing"},
        "publish_stage": {"state": "completed", "result": "succeeded", "build_id": 1737120},
    }):
        out_prop = _invoke(VP.build, st)
    assert out_prop.kind == "in_progress"
    assert "succeeded; waiting on Maven Central propagation" in out_prop.note


def test_verify_pub_live_check_reads_publish_external_only_when_missing(monkeypatch):
    """Live 404 queries `orchestrator_stage_state(..., 'PublishExternal')` and blocks on failure;
    live 200 across all 3 artifacts finishes immediately without querying ADO."""
    from steps.finalize import verify_pub as VP
    from tools import maven as M, pipelines as P

    st = ReleaseState(release_id="2026-12-07", ccd="2026-12-07")
    st.record_versions({"common": "0.045.3325", "msal": "0.045.3325"})
    st.pipeline_runs["orchestrator"] = {"run_id": "1737120"}

    stage_calls = []

    def fake_stage_state(org, project, rel, stage, **kw):
        stage_calls.append((stage, kw.get("pinned_run_id")))
        return (True, {"state": "completed", "result": "failed", "stage_id": stage, "build_id": 1737120}, "")

    monkeypatch.setattr(P, "orchestrator_stage_state", fake_stage_state)
    monkeypatch.setattr(M, "is_published", lambda key, ver, timeout=25: (True, False, "HTTP 404"))
    out_missing = _invoke(VP.build, st)
    assert out_missing.kind == "blocked"
    assert stage_calls == [("PublishExternal", "1737120")]

    stage_calls.clear()
    monkeypatch.setattr(M, "is_published", lambda key, ver, timeout=25: (True, True, "HTTP 200"))
    out_live = _invoke(VP.build, st)
    assert out_live.kind == "done"
    assert stage_calls == []




def test_tag_authenticator_creates_tag():
    """Discovers the version+commit from the release-app build and creates a lightweight tag
    (no 'v' prefix) at the built commit."""
    from tests import _fixtures as mockctx
    from steps.rollout_start import tag_authenticator as TA
    from tools import pipelines as P
    seen = {}

    def fake_find(branch, timeout=90, *, build_id=None):
        seen["branch"] = branch
        seen["build_id"] = build_id
        return (True, {"build_id": 177976153, "version": "6.2608.5658", "commit": _TA_COMMIT}, "")

    def fake_create(org, project, repo, tag, commit, timeout=60):
        seen["create"] = (repo, tag, commit)
        return (True, {"created": True, "objectId": commit}, "")

    of, oc = P.find_final_auth_build, P.create_lightweight_tag
    P.find_final_auth_build, P.create_lightweight_tag = fake_find, fake_create
    try:
        with mockctx.active({}):
            out = _invoke(TA.build, _ta_state())
    finally:
        P.find_final_auth_build, P.create_lightweight_tag = of, oc
    assert out.kind == "done" and "6.2608.5658" in out.note and _TA_COMMIT[:8] in out.note
    assert seen["branch"] == "release/2026/08/13"
    assert seen["build_id"] == "177976153"
    # tags the built commit with the bare version (NO 'v' prefix) in the auth repo
    assert seen["create"] == ("AD-MFA-phonefactor-phoneApp-android", "6.2608.5658", _TA_COMMIT)
    assert TA.KIND == "auto_step"




def test_tag_authenticator_idempotent_same_commit():
    """An existing tag AT the same commit → Done (idempotent), no error."""
    from tests import _fixtures as mockctx
    from steps.rollout_start import tag_authenticator as TA
    from tools import pipelines as P
    of, oc = P.find_final_auth_build, P.create_lightweight_tag
    P.find_final_auth_build = lambda b, timeout=90, *, build_id=None: (
        True, {"build_id": build_id, "version": "6.2608.5658", "commit": _TA_COMMIT}, "")
    P.create_lightweight_tag = lambda o, pj, r, t, c, timeout=60: (True, {"created": False, "objectId": _TA_COMMIT}, "")
    try:
        with mockctx.active({}):
            out = _invoke(TA.build, _ta_state())
    finally:
        P.find_final_auth_build, P.create_lightweight_tag = of, oc
    assert out.kind == "done" and "idempotent" in out.note.lower()


def test_tag_authenticator_blocks_when_captured_version_disagrees_with_build():
    from tests import _fixtures as mockctx
    from steps.rollout_start import tag_authenticator as TA
    from tools import pipelines as P

    original = P.find_final_auth_build
    P.find_final_auth_build = lambda b, timeout=90, *, build_id=None: (
        True, {
            "build_id": build_id,
            "version": "6.2608.9999",
            "commit": _TA_COMMIT,
        }, "")
    try:
        with mockctx.active({}):
            out = _invoke(TA.build, _ta_state())
    finally:
        P.find_final_auth_build = original

    assert out.kind == "blocked"
    assert "captured final version 6.2608.5658" in out.reason
    assert "build 177976153 tag 6.2608.9999" in out.reason


def test_tag_authenticator_recovery_uses_frozen_target():
    from tests import _fixtures as mockctx
    from steps.rollout_start import tag_authenticator as TA
    from tools import pipelines as P
    from orchestrator import effects
    from orchestrator.state import ReleaseState, StepState

    state = ReleaseState(release_id="2026-08")
    state.versions["authenticator"] = "release/2026/08/13"
    handler = effects.EffectHandler(
        step_id=TA.ID,
        mode=effects.EffectMode.IDEMPOTENT,
        recovery=effects.EffectRecovery.FROZEN,
        prepare=TA.prepare_effect,
        execute=TA.execute,
    )
    with mockctx.active({"version": "6.2608.5658", "commit": _TA_COMMIT}):
        prepared = effects.prepare(handler, _context(state))
    execution = {
        "id": "effect",
        "owner": "engine",
        "started_at": "2026-09-12T00:00:00Z",
        "refresh": False,
        "effect_mode": "idempotent",
        "effect_recovery": "frozen",
        "operation_key": prepared["operation_key"],
        "effect_input": prepared["input"],
    }
    state.set_step(
        "rollout_start", TA.ID, StepState(status="running", execution=execution)
    )
    seen = {}
    original = P.create_lightweight_tag
    P.create_lightweight_tag = lambda _o, _p, _r, tag, commit, timeout=60: (
        seen.update(tag=tag, commit=commit),
        (True, {"created": False, "objectId": commit}, ""),
    )[1]
    try:
        with mockctx.active({"version": "6.2608.9999", "commit": "f" * 40}):
            assert TA.prepare_effect(_context(state)) == prepared["input"]
            outcome = _invoke_effect(TA.execute, state, execution)
    finally:
        P.create_lightweight_tag = original

    assert outcome.kind == "done"
    assert seen == {"tag": "6.2608.5658", "commit": _TA_COMMIT}
    assert prepared["input"]["repository"] == {
        "org": TA._REPO["org"],
        "project": TA._REPO["project"],
        "name": TA._REPO["name"],
    }




def test_tag_authenticator_conflict_different_commit_blocks():
    """An existing tag pointing at a DIFFERENT commit → Blocked (human must reconcile)."""
    from tests import _fixtures as mockctx
    from steps.rollout_start import tag_authenticator as TA
    from tools import pipelines as P
    of, oc = P.find_final_auth_build, P.create_lightweight_tag
    P.find_final_auth_build = lambda b, timeout=90, *, build_id=None: (
        True, {"build_id": build_id, "version": "6.2608.5658", "commit": _TA_COMMIT}, "")
    P.create_lightweight_tag = lambda o, pj, r, t, c, timeout=60: (True, {"created": False, "objectId": "dead" * 10}, "")
    try:
        with mockctx.active({}):
            out = _invoke(TA.build, _ta_state())
    finally:
        P.find_final_auth_build, P.create_lightweight_tag = of, oc
    assert out.kind == "blocked" and "already exists" in out.reason and "reconcile" in out.reason




def test_tag_authenticator_dry_run_does_not_write():
    """dry_run composes the tag but never calls create."""
    from tests import _fixtures as mockctx
    from steps.rollout_start import tag_authenticator as TA
    from tools import pipelines as P
    called = {"create": False}
    of, oc = P.find_final_auth_build, P.create_lightweight_tag
    P.find_final_auth_build = lambda b, timeout=90, *, build_id=None: (
        True, {"build_id": build_id, "version": "6.2608.5658", "commit": _TA_COMMIT}, "")

    def _boom(*a, **k):
        called["create"] = True
        return (True, {"created": True, "objectId": _TA_COMMIT}, "")
    P.create_lightweight_tag = _boom
    try:
        with mockctx.active({"dry_run": "true"}):
            out = _invoke(TA.build, _ta_state())
    finally:
        P.find_final_auth_build, P.create_lightweight_tag = of, oc
    assert out.kind == "done" and "dry-run" in out.note.lower() and called["create"] is False




def test_tag_authenticator_injected_version_commit_skips_lookup():
    """version+commit mocks bypass the build lookup entirely (offline)."""
    from tests import _fixtures as mockctx
    from steps.rollout_start import tag_authenticator as TA
    from tools import pipelines as P
    of, oc = P.find_final_auth_build, P.create_lightweight_tag

    def _nolookup(*a, **k):
        raise AssertionError("find_final_auth_build must not be called when both are injected")
    P.find_final_auth_build = _nolookup
    P.create_lightweight_tag = lambda o, pj, r, t, c, timeout=60: (True, {"created": True, "objectId": c}, "")
    try:
        with mockctx.active({"version": "6.2608.9999", "commit": "abc123"}):
            out = _invoke(TA.build, _ta_state())
    finally:
        P.find_final_auth_build, P.create_lightweight_tag = of, oc
    assert out.kind == "done" and "6.2608.9999" in out.note




def test_tag_authenticator_blocks_without_branch():
    """No authenticator release branch on state.versions → Blocked."""
    from tests import _fixtures as mockctx
    from steps.rollout_start import tag_authenticator as TA
    with mockctx.active({}):
        out = _invoke(TA.build, ReleaseState(release_id="2026-08"))
    assert out.kind == "blocked" and "release branch" in out.reason




def test_tag_authenticator_blocks_when_build_not_run():
    """Release-app build hasn't run on the branch yet (info=None) → Blocked."""
    from tests import _fixtures as mockctx
    from steps.rollout_start import tag_authenticator as TA
    from tools import pipelines as P
    of = P.find_final_auth_build
    P.find_final_auth_build = lambda b, timeout=90, *, build_id=None: (
        True, None, "no succeeded release-app build on refs/heads/release/2026/08/13")
    try:
        with mockctx.active({}):
            out = _invoke(TA.build, _ta_state())
    finally:
        P.find_final_auth_build = of
    assert out.kind == "blocked" and "final Authenticator build is not ready" in out.reason




def test_oneauth_common_pr_preview_computes_plan():
    """build() is preview-first: reads versions, merge-needed, edits, existing PR → NeedsSkill."""
    from tests import _fixtures as mockctx
    from steps.finalize import oneauth_common_pr as S
    from orchestrator.outcomes import as_dict
    from tools import oneauth as OA
    o_ab, o_rt, o_fp = OA.ahead_behind, OA.read_text, OA.find_open_pr
    OA.ahead_behind = lambda base, target, timeout=60: (True, {"ahead": 29, "behind": 35}, "")
    key_by_path = {OA.FILES[k]: k for k in OA.FILES}
    OA.read_text = lambda path, ref, ref_type="branch", timeout=60: (True, _OA_FILES[key_by_path[path]], "")
    OA.find_open_pr = lambda source, target, timeout=60: (True, None, "")
    try:
        with mockctx.active({}):
            out = as_dict(_invoke(S.build, _oa_state()))
    finally:
        OA.ahead_behind, OA.read_text, OA.find_open_pr = o_ab, o_rt, o_fp
    assert out["kind"] == "needs_skill" and out["tool"] == "create-oneauth-common-pr"
    p = out["payload"]["plan"]
    assert p["common"] == "24.7.0" and p["msal"] == "8.5.0"
    assert p["merge_needed"] is True and p["behind"] == 35
    assert len(p["changed_files"]) == 4 and p["existing_pr"] is None
    assert "create-oneauth-common-pr --release 2026-08" in out["payload"]["followup_command"]




def test_oneauth_common_pr_reuses_existing_pr_in_plan():
    """An existing open ingestion->dev PR is surfaced in the plan (idempotency)."""
    from tests import _fixtures as mockctx
    from steps.finalize import oneauth_common_pr as S
    from orchestrator.outcomes import as_dict
    from tools import oneauth as OA
    o_ab, o_rt, o_fp = OA.ahead_behind, OA.read_text, OA.find_open_pr
    OA.ahead_behind = lambda base, target, timeout=60: (True, {"ahead": 0, "behind": 0}, "")
    key_by_path = {OA.FILES[k]: k for k in OA.FILES}
    OA.read_text = lambda path, ref, ref_type="branch", timeout=60: (True, _OA_FILES[key_by_path[path]], "")
    OA.find_open_pr = lambda source, target, timeout=60: (True, {"id": 99, "url": "u", "title": "t"}, "")
    try:
        with mockctx.active({}):
            out = as_dict(_invoke(S.build, _oa_state()))
    finally:
        OA.ahead_behind, OA.read_text, OA.find_open_pr = o_ab, o_rt, o_fp
    p = out["payload"]["plan"]
    assert p["merge_needed"] is False and p["existing_pr"] == {"id": 99, "url": "u", "title": "t"}




def test_oneauth_common_pr_blocks_without_versions():
    """Missing Common/MSAL versions → Blocked."""
    from tests import _fixtures as mockctx
    from steps.finalize import oneauth_common_pr as S
    with mockctx.active({}):
        out = _invoke(S.build, ReleaseState(release_id="2026-08"))
    assert out.kind == "blocked" and "Common and MSAL" in out.reason




def test_oneauth_common_pr_blocks_on_missing_anchor():
    """If a file's bump anchor can't be found, build() blocks (no silent no-op)."""
    from tests import _fixtures as mockctx
    from steps.finalize import oneauth_common_pr as S
    from tools import oneauth as OA
    o_ab, o_rt, o_fp = OA.ahead_behind, OA.read_text, OA.find_open_pr
    OA.ahead_behind = lambda base, target, timeout=60: (True, {"ahead": 0, "behind": 1}, "")
    OA.read_text = lambda path, ref, ref_type="branch", timeout=60: (True, "garbage with no anchors", "")
    OA.find_open_pr = lambda source, target, timeout=60: (True, None, "")
    try:
        with mockctx.active({}):
            out = _invoke(S.build, _oa_state())
    finally:
        OA.ahead_behind, OA.read_text, OA.find_open_pr = o_ab, o_rt, o_fp
    assert out.kind == "blocked" and "anchors" in out.reason




def test_wiki_payload_composes_page_and_filters_noise():
    """compose_payload renders the App Version line, the merged-PR list (LEGO noise dropped),
    the SDK versions, and the hand-curated placeholders."""
    from tests import _fixtures as mockctx
    from steps.rollout_start import wiki_payload as W
    st = ReleaseState(release_id="2026-08", ccd="2026-08-13")
    st.versions = {"authenticator": "release/2026/08/13", "broker": "16.5.0",
                   "common": "24.6.0", "msal": "8.4.2"}
    knobs = {"version": {"version": "6.2608.5658", "build_number": "20260824.9",
                         "build_url": "https://msazure.visualstudio.com/One/_build/results?buildId=177976153&view=results"},
             "prs": [{"id": 1, "title": "Real feature"},
                     {"id": 2, "title": "LEGO: check in to working."}]}
    with mockctx.active(knobs):
        ok, plan, det = W.compose_payload(_context(st))
    assert ok, det
    c = plan["content"]
    assert "# App Version\n\n**6.2608.5658** — [Final Authenticator build](https://msazure.visualstudio.com/One/_build/results?buildId=177976153&view=results)" in c
    assert "- Pipeline run number: 20260824.9" in c
    assert "[PR 1: Real feature](" in c and "LEGO: check in to working" not in c   # noise filtered
    assert "| Broker | 16.5.0 |" in c and "| Common | 24.6.0 |" in c and "| Common4j | 24.6.0 |" in c and "| MSAL | 8.4.2 |" in c
    assert "## Release: August 2026" in c
    assert "_Add the Broker release-announcement email title._" in c
    assert "# Expected Feature Flags Rollouts" in c
    assert plan["page_name"] == "August 2026 Release" and plan["pr_count"] == 1




def test_wiki_payload_build_reports_create_or_update():
    """build() is preview-first: it checks whether the page exists and names create vs update
    in a NeedsSkill(create-payload-wiki) with the composed content in the payload."""
    from tests import _fixtures as mockctx
    from steps.rollout_start import wiki_payload as W
    from tools import checks
    st = ReleaseState(release_id="2026-08", ccd="2026-08-13")
    st.versions = {"authenticator": "release/2026/08/13", "broker": "16.5.0",
                   "common": "24.6.0", "msal": "8.4.2"}
    knobs = {"version": {"version": "6.2608.5658", "build_url": "https://x/y"},
             "prs": [{"id": 1, "title": "Feature"}]}
    oe = checks.wiki_page_exists
    checks.wiki_page_exists = lambda *a, **k: True         # page exists → update
    try:
        with mockctx.active(knobs):
            out = _invoke(W.build, st)
    finally:
        checks.wiki_page_exists = oe
    assert out.kind == "needs_skill" and out.tool == "create-payload-wiki"
    assert out.payload["plan"]["action"] == "update"
    assert "# App Version" in out.payload["plan"]["content"]
    assert "--execute --auto-approve" in out.payload["followup_command"]


def test_wiki_payload_requires_captured_final_authenticator_build(monkeypatch):
    from tests import _fixtures as mockctx
    from steps.rollout_start import wiki_payload as W
    from tools import pipelines as P

    st = ReleaseState(release_id="2026-08", ccd="2026-08-13")
    st.versions = {"authenticator": "release/2026/08/13"}
    monkeypatch.setattr(
        P,
        "find_final_auth_build",
        lambda *_args, **_kwargs: pytest.fail("must not select the newest build"),
    )

    with mockctx.active({}):
        version, build_number, build_url, detail = W._auth_build(_context(st))

    assert version is build_number is build_url is None
    assert "final Authenticator build evidence is missing" in detail




def test_broker_change_list_reads_changes_txt():
    """broker_change_list reads changes.txt from the broker release branch (trying candidate
    refs), returns THIS version's 'Version <v>' section, joins wrapped bullets, parses the
    optional [LEVEL] + trailing (#PR), and never fabricates a level."""
    import base64
    from tools import prs
    changes_txt = (
        "vNext\n----------\n\n"
        "Version 16.5.0\n----------\n"
        "- [PATCH] Update common @24.6.0\n"
        "- [MINOR] Add GetDeviceTokenV1Executor to handle\n"
        "  GET_DEVICE_TOKEN_V1 protocol (#261)\n"          # wrapped bullet → joined
        "- Plain entry with no level (#238)\n"
        "\nVersion 16.4.1\n----------\n"
        "- [PATCH] Older release entry (#100)\n")           # must NOT bleed into 16.5.0
    b64 = base64.b64encode(changes_txt.encode()).decode()
    calls = {"refs": []}

    def fake_run(args, cwd=None, timeout=120):
        a = " ".join(args)
        import re as _re
        m = _re.search(r"contents/changes\.txt\?ref=(\S+)", a)
        if m:
            calls["refs"].append(m.group(1))
            # working/release/<v> 404s (e.g. not yet promoted) → falls back to release/<v>
            if m.group(1).startswith("working/release/"):
                return (1, "", "No commit found")
            return (0, b64, "")
        return (1, "", "unexpected")

    orig = prs._run
    prs._run = fake_run
    try:
        ok, ch, _d = prs.broker_change_list("msft.ghe.com/security/ad-accounts-for-android", "16.5.0")
    finally:
        prs._run = orig
    assert ok
    assert ch == [
        {"level": "PATCH", "text": "Update common @24.6.0", "pr": None},
        {"level": "MINOR", "text": "Add GetDeviceTokenV1Executor to handle GET_DEVICE_TOKEN_V1 protocol", "pr": 261},
        {"level": None, "text": "Plain entry with no level", "pr": 238}]
    # tried the finalized ref first, then fell back to release/<v>
    assert calls["refs"][0] == "working/release/16.5.0" and "release/16.5.0" in calls["refs"]


def test_finalize_phase_dependency_graph_matches_approved_10_step_flow():
    """Verify the approved 10-step Phase 4 (`finalize`) DAG in `config/phases.yaml`."""
    from pathlib import Path
    import yaml
    from orchestrator.workflow import normalize_workflow_config

    wf = normalize_workflow_config(yaml.safe_load(Path(CONFIG).read_text(encoding="utf-8")))
    phase = next(p for p in wf["phases"] if p["id"] == "finalize")
    deps = {s["id"]: list(s.get("depends_on") or []) for s in phase["steps"]}
    assert list(deps.keys()) == [
        "remove_rc_tags_gate",
        "orchestrator_finalization",
        "verify_pub",
        "integ_prs",
        "oneauth_common_pr",
        "integ_prs_merged",
        "publish_notes_gate",
        "release_announcement",
        "final_status_email",
    ]
    assert deps == {
        "remove_rc_tags_gate": ["bug_bash.distribute_tests", "bug_bash.bugbash_updates", "bug_bash.native_auth_signoff"],
        "orchestrator_finalization": ["remove_rc_tags_gate"],
        "verify_pub": ["orchestrator_finalization"],
        "integ_prs": ["orchestrator_finalization"],
        "oneauth_common_pr": ["orchestrator_finalization"],
        "integ_prs_merged": ["integ_prs"],
        "publish_notes_gate": ["integ_prs_merged"],
        "release_announcement": ["verify_pub", "publish_notes_gate", "oneauth_common_pr"],
        "final_status_email": ["release_announcement"],
    }


def test_integ_prs_merged_blocks_until_all_prs_merge_and_rechecks_automatically():
    """`integ_prs_merged` blocks with direct links to unmerged PRs (holding `publish_notes_gate`),
    opts into `RECHECK_WHEN_BLOCKED`, and resolves to `done` once all 8 PRs merge."""
    from orchestrator import drain
    from orchestrator.state import StepState
    from steps.finalize import integ_prs_merged as M
    from tests import _fixtures as mockctx

    assert M.RECHECK_WHEN_BLOCKED is True
    st = ReleaseState(release_id="2026-08", ccd="2026-08-13")
    st.versions = {
        "common": "24.6.0",
        "msal": "8.4.2",
        "broker": "16.5.0",
        "authenticator": "release/2026/08/13",
    }
    st.set_step("finalize", "integ_prs", StepState(
        status="done",
        data={
            "last_write_progress": {
                "operations": {
                    "op1": {
                        "kind": "integration.create",
                        "target": {"repo": "msal", "head": "working/release/8.4.2", "base": "release/8.4.2"},
                        "receipt": {"id": "2140", "url": "https://github.com/AzureAD/msal/pull/2140"},
                    },
                },
            },
        },
    ))

    # 1 open freeze PR on msal -> Blocked with link to PR #2140 only!
    partial = {
        "common": "merged",
        "msal:freeze": "open",
        "msal:integration": "merged",
        "broker": "merged",
        "authenticator": "merged",
    }
    with mockctx.active({"prs": partial}):
        blocked = _invoke(M.build, st)
    assert blocked.kind == "blocked"
    assert "1 of 8" in blocked.reason
    assert "msal freeze PR #2140 (open)" in blocked.reason
    assert blocked.links == [{
        "name": "msal freeze PR #2140 (open)",
        "url": "https://github.com/AzureAD/msal/pull/2140",
    }]

    # Once all 8 PRs merge -> Done (preserving recorded receipt URLs)!
    all_merged = {k: "merged" for k in ("common", "msal", "broker", "authenticator")}
    with mockctx.active({"prs": all_merged}):
        done = _invoke(M.build, st)
    assert done.kind == "done"
    assert "8/8" in done.note
    assert any("2140" in lnk["url"] for lnk in done.links)

    # Verify drain._should_recheck_step selects blocked `integ_prs_merged` AND `publish_notes_gate` stays gated!
    orch = fresh_orchestrator(CONFIG, st, step_defaults={})
    _active_step(st, "finalize", "integ_prs_merged")
    st.set_step("finalize", "integ_prs_merged", StepState(status="blocked", note=blocked.reason))
    runnable_ids = {item.step.id for item in orch.scheduling().runnable}
    assert "publish_notes_gate" not in runnable_ids
    step_def = next(
        s.definition for s in orch.scheduling().steps
        if s.definition.phase_id == "finalize" and s.definition.id == "integ_prs_merged"
    )
    assert drain._should_recheck_step(step_def, st.get_step("finalize", "integ_prs_merged")) is True


def test_pr_merge_state_helpers_normalize_gh_and_ado(monkeypatch):
    """`gh_pr_merge_state` and `az_pr_merge_state` normalize GitHub/GHE and ADO merge states."""
    import json
    from tools import prs

    monkeypatch.setattr(prs, "_run", lambda args, **kw: (
        0,
        json.dumps({"number": 512, "url": "https://github.com/o/r/pull/512", "title": "Freeze", "state": "MERGED", "mergedAt": "2026-08-14T10:00:00Z"})
        if "gh" in args[0] else
        json.dumps({"pullRequestId": 9901, "title": "Auth RI", "status": "active"}),
        "",
    ))
    ok_gh, info_gh, _ = prs.gh_pr_merge_state("o/r", "working/release/1.0.0", "release/1.0.0", number=512)
    assert ok_gh and info_gh["state"] == "merged" and info_gh["number"] == 512

    ok_az, info_az, _ = prs.az_pr_merge_state("https://msazure.visualstudio.com/", "One", "AD-Authenticator-Android", "ri/1", "working", number=9901)
    assert ok_az and info_az["state"] == "open" and info_az["number"] == 9901




def test_final_status_email_step_sends_and_closes():
    from tests import _fixtures as mockctx
    from steps.finalize import final_status_email as FSE
    st = _status_state("finalize")
    with mockctx.active({"send_to": "me@microsoft.com"}):
        out = FSE.build(Orchestrator(CONFIG, st).context(
            "finalize", FSE.ID, inputs={"send_to": "me@microsoft.com"}))
    assert out.kind == "needs_skill" and out.tool == "workiq_send_email"
    assert out.payload["to"] == ["me@microsoft.com"]
    assert "Final Status" in out.payload["subject"]
    assert "followup_command" not in out.payload


def test_integ_prs_merged_posts_code_reviews_teams_message_once_and_redirects_in_test(tmp_path, monkeypatch):
    """Once all PRs are created and `integ_prs_merged` detects open PRs, `drain_auto_notifications`
    posts a one-time Teams message with all PR links:
      - In `test` profile -> SendMessageToSelf (release owner) with `[TEST · intended: Code reviews]` banner
      - In `prod` profile -> SendMessageToChat to the 'Code reviews' chat
    Subsequent drains and `integ_prs_merged.build()` re-checks preserve `pr_review_announced_at`
    and never double-post."""
    from orchestrator import cli_common as C, delivery_runner as DR, write_review as W
    from orchestrator.state import StepState
    from steps.finalize import integ_prs_merged as M
    from tests import _fixtures as mockctx
    from tools.coordinates import coords

    rid = "2026-12-07"

    def _seed_state(profile_name: str, runs_dir):
        monkeypatch.setenv("RELEASE_AGENT_PROFILE", profile_name)
        st = ReleaseState(
            release_id=rid,
            ccd="2026-12-07",
            timezone="America/Los_Angeles",
            owner_email="pedroro@microsoft.com",
            owner_name="Pedro",
        )
        _active_phase(st, "finalize")
        st.versions = {"common": "0.045.3325", "msal": "0.045.3325", "broker": "0.045.3325", "authenticator": "release/2026/12/08"}
        st.set_step("finalize", "remove_rc_tags_gate", StepState(status="done"))
        st.gate_decisions.append({
            "step": "finalize.remove_rc_tags_gate", "decision": "approved",
            "at": "2026-12-12T00:00:00Z", "by": "human", "comment": "ok",
        })
        st.set_step("finalize", "orchestrator_finalization", StepState(status="done"))
        st.set_step("finalize", "verify_pub", StepState(status="skipped", note="rehearsal"))
        st.set_step("finalize", "integ_prs", StepState(status="done"))
        oa_hash = W.digest({"step": "oneauth_common_pr"})
        oa_op_desc = {
            "kind": "oneauth.create",
            "target": {"head": "android/common-ingestion", "base": "dev"},
            "expected": W.digest({"pr": "59001"}),
            "before": None,
        }
        st.set_step("finalize", "oneauth_common_pr", StepState(
            status="done",
            data={
                "last_write_progress": W._sealed({
                    "scope": W.digest({"repo": "OneAuth"}),
                    "policy": {"automatic": True, "reviewer": "oneauth-common-automation"},
                    "reviews": [{"hash": oa_hash, "approved_by": "oneauth-common-automation"}],
                    "operations": [{
                        "key": W.digest({"op": "oneauth.create"}),
                        "descriptor": oa_op_desc,
                        "receipt": {"id": "59001", "url": "https://office.visualstudio.com/OneAuth/_git/OneAuth/pullrequest/59001"},
                        "candidate": "https://office.visualstudio.com/OneAuth/_git/OneAuth/pullrequest/59001",
                        "resolutions": [],
                    }],
                    "finished": True,
                    "manual_completion": None,
                })
            },
        ))
        st.set_step("finalize", "integ_prs_merged", StepState(
            status="blocked",
            note="integ_prs_merged: 2 of 8 release PR(s) not yet merged",
            data={
                "prs": [
                    {"repo": "common", "kind": "freeze", "number": "3397", "url": "https://github.com/AzureAD/common/pull/3397", "state": "open", "head": "working/release/0.045.3325", "base": "release/0.045.3325"},
                    {"repo": "authenticator", "kind": "integration", "number": "18334155", "url": "https://msazure.visualstudio.com/One/_git/auth/pullrequest/18334155", "state": "open", "head": "release-integration/2026/12/08", "base": "working"},
                ],
                "merged_prs": [],
                "unmerged": ["common freeze PR #3397 (open)", "authenticator integration PR #18334155 (open)"],
            },
        ))
        C.save_state(st, str(runs_dir), rid)
        return st

    # 1. TEST profile -> redirects to Release Owner (`SendMessageToSelf`) with [TEST] banner, and never double-posts.
    test_dir = tmp_path / "test_prof"
    test_dir.mkdir()
    _seed_state("test", test_dir)
    sent_test = []

    def fake_mcp_test(server, tool_name, args):
        sent_test.append((server, tool_name, dict(args)))
        return {"id": "msg-test-1"}

    res1 = DR.drain_auto_notifications(str(test_dir), rid, CONFIG, mcp_caller=fake_mcp_test)
    assert len(sent_test) == 1
    assert sent_test[0][0] == "teams" and sent_test[0][1] == "SendMessageToSelf"
    body_test = sent_test[0][2]["content"]
    assert "[TEST · intended: Code reviews]" in body_test
    assert "https://github.com/AzureAD/common/pull/3397" in body_test
    assert "https://msazure.visualstudio.com/One/_git/auth/pullrequest/18334155" in body_test
    assert "https://office.visualstudio.com/OneAuth/_git/OneAuth/pullrequest/59001" in body_test
    assert any(r.get("status") == "done" for r in res1)

    st_after = C.load_state(str(test_dir), rid)
    stamped = st_after.get_step("finalize", "integ_prs_merged").data.get("pr_review_announced_at")
    assert stamped

    # Re-running integ_prs_merged.build() preserves `pr_review_announced_at` and a 2nd drain sends nothing.
    with mockctx.active({"prs": {k: "open" for k in ("common", "msal", "broker", "authenticator")}}):
        _invoke(M.build, st_after)
    assert st_after.get_step("finalize", "integ_prs_merged").data.get("pr_review_announced_at") == stamped
    C.save_state(st_after, str(test_dir), rid)
    DR.drain_auto_notifications(str(test_dir), rid, CONFIG, mcp_caller=fake_mcp_test)
    assert len(sent_test) == 1

    # 2. PROD profile -> posts directly to the 'Code reviews' Teams chat (`SendMessageToChat`).
    prod_dir = tmp_path / "prod_prof"
    prod_dir.mkdir()
    _seed_state("prod", prod_dir)
    sent_prod = []

    def fake_mcp_prod(server, tool_name, args):
        sent_prod.append((server, tool_name, dict(args)))
        return {"id": "msg-prod-1"}

    DR.drain_auto_notifications(str(prod_dir), rid, CONFIG, mcp_caller=fake_mcp_prod)
    assert len(sent_prod) == 1
    assert sent_prod[0][0] == "teams" and sent_prod[0][1] == "SendMessageToChat"
    assert sent_prod[0][2]["chatId"] == coords.team("code_reviews")["chat"]
    assert "[TEST" not in sent_prod[0][2]["content"]
    assert "https://github.com/AzureAD/common/pull/3397" in sent_prod[0][2]["content"]
