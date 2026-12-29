"""Guardrail tests for the engine CLI, workflow, and external-step contract."""
from tests._harness import *  # noqa: F401,F403

import argparse
from dataclasses import fields
import json
import os
import re

import yaml

from orchestrator.outcomes import command_verb


def _registered_verbs():
    """The set of subcommand names the CLI actually registers."""
    from orchestrator.cli import build_parser
    parser = build_parser()
    verbs = set()
    for act in parser._actions:
        if isinstance(act, argparse._SubParsersAction):
            verbs |= set(act.choices.keys())
    return verbs


def _scan_files():
    """All engine source files that may declare a NeedsSkill tool / followup_command."""
    roots = [os.path.join(ROOT, "steps"), os.path.join(ROOT, "orchestrator")]
    out = []
    for r in roots:
        for dirpath, _dirs, files in os.walk(r):
            if "__pycache__" in dirpath:
                continue
            for fn in files:
                if fn.endswith(".py"):
                    out.append(os.path.join(dirpath, fn))
    return out


_FOLLOWUP_RE = re.compile(r"""followup_command["']?\s*[:=]\s*\(?\s*f?["']([^"'{]+)""")
_TOOL_RE = re.compile(r"""\btool\s*=\s*f?["']([^"'{]+)""")


def test_command_verb_classifies_engine_vs_mcp():
    """The contract helper separates engine commands (lowercase-hyphen) from MCP tools."""
    assert command_verb("create-payload-wiki --release 2026-08 --dry-run") == "create-payload-wiki"
    assert command_verb("rc-report") == "rc-report"
    assert command_verb("check-lockdown") == "check-lockdown"
    assert command_verb("workiq_send_email") is None
    assert command_verb("microsoft_teams-SendMessageToChannel") is None
    assert command_verb("kusto_query") is None
    assert command_verb("azure_devops-pipelines_run_pipeline") is None
    assert command_verb("") is None and command_verb(None) is None


def test_followup_commands_are_registered_cli_commands():
    """Every `followup_command` string in the engine names a registered CLI command."""
    verbs = _registered_verbs()
    offenders = []
    for path in _scan_files():
        src = open(path, encoding="utf-8").read()
        for m in _FOLLOWUP_RE.finditer(src):
            v = command_verb(m.group(1))
            rel = os.path.relpath(path, ROOT)
            if v is None:
                offenders.append(f"{rel}: followup_command '{m.group(1).strip()}' is not engine-command-shaped")
            elif v not in verbs:
                offenders.append(f"{rel}: followup_command verb '{v}' is not a registered CLI command")
    assert not offenders, "engine CLI contract drift:\n  " + "\n  ".join(offenders)


def test_engine_command_tools_are_registered_cli_commands():
    """Every NeedsSkill `tool` that is an ENGINE command (not an MCP tool) is registered."""
    verbs = _registered_verbs()
    offenders = []
    for path in _scan_files():
        src = open(path, encoding="utf-8").read()
        for m in _TOOL_RE.finditer(src):
            raw = m.group(1).strip()
            v = command_verb(raw)
            if v is None:
                continue
            if v not in verbs:
                rel = os.path.relpath(path, ROOT)
                offenders.append(f"{rel}: NeedsSkill engine-command tool '{v}' is not registered")
    assert not offenders, "engine CLI contract drift:\n  " + "\n  ".join(offenders)


def test_guardrail_actually_sees_the_contract():
    """Sanity: the scan finds a representative sample (so a broken regex can't pass vacuously)."""
    seen_followups, seen_tools = set(), set()
    for path in _scan_files():
        src = open(path, encoding="utf-8").read()
        for m in _FOLLOWUP_RE.finditer(src):
            v = command_verb(m.group(1))
            if v:
                seen_followups.add(v)
        for m in _TOOL_RE.finditer(src):
            v = command_verb(m.group(1))
            if v:
                seen_tools.add(v)
    assert {"create-integration-prs"} <= seen_followups
    assert {"create-payload-wiki", "create-oneauth-common-pr"} <= seen_tools


def test_all_readiness_and_workflow_steps_are_mandatory_with_explicit_dependencies_and_tools():
    from orchestrator.state import ReleaseState
    from orchestrator.workflow import normalize_workflow_config

    phases_raw = normalize_workflow_config(yaml.safe_load(open(CONFIG, encoding="utf-8")))
    for phase in phases_raw["phases"]:
        assert phase.get("execution") == "parallel"
        for step in phase["steps"]:
            assert "required" not in step
            assert "depends_on" in step and isinstance(step["depends_on"], list)
            assert "required_tools" in step and isinstance(step["required_tools"], list)

    readiness_path = os.path.join(ROOT, "config", "readiness.yaml")
    readiness_raw = yaml.safe_load(open(readiness_path, encoding="utf-8"))
    for item in readiness_raw["items"]:
        assert "required" not in item
        assert "depends_on" in item and isinstance(item["depends_on"], list)
        assert "required_tools" in item and isinstance(item["required_tools"], list)

    field_names = {f.name for f in fields(ReleaseState)}
    assert "execution_mode" not in field_names
    assert "last_status_email_date" not in field_names


def test_init_json_and_per_write_authorization_contract():
    from orchestrator.cli import build_parser
    args = build_parser().parse_args(["init", "--release", "2026-11", "--json"])
    assert args.json and args.release == "2026-11" and not hasattr(args, "unattended")


def test_unified_hybrid_dispatch_shares_locked_state_machine_with_optional_accelerators():
    from orchestrator import automations
    defs = automations.load_defs(CONFIG)
    assert all(not item.get("required_on_start") for item in defs)
    assert {item["slug"] for item in defs} == {"release-drainer"}
    for spec in automations.plan(CONFIG, "2026-09", "2026-09-09")["automations"]:
        assert spec["daily_window"] == "07:00-19:00/2h"
        assert "drain --release 2026-09 --trigger scheduled --deliver --json" in spec["command"]
    raw_cfg = yaml.safe_load(open(CONFIG, encoding="utf-8"))
    for phase in raw_cfg["phases"]:
        assert isinstance(phase.get("depends_on"), list), phase["id"]
        for step in phase["steps"]:
            assert isinstance(step.get("depends_on"), list), f"{phase['id']}.{step['id']}"


def test_handoff_json_fits_within_inline_tool_output_budget(tmp_path, monkeypatch, capsys):
    from orchestrator import cli, cli_common as C
    from orchestrator.engine import Orchestrator
    from orchestrator.state import ReleaseState, StepState
    from tools import checks

    monkeypatch.setattr(checks, "read_pipeline_variable", lambda *_a, **_kw: (True, None, "offline fixture"))

    init_rc = cli.main([
        "--runs-root", str(tmp_path),
        "init", "--release", "2026-12", "--ccd", "2026-12-09",
        "--owner-email", "owner@example.test", "--timezone", "America/Los_Angeles", "--json",
    ])
    assert init_rc == 0
    init_raw = capsys.readouterr().out
    init_bytes = len(init_raw.encode("utf-8"))
    assert init_bytes < 16_000, f"init --json is {init_bytes} bytes (>20 KB)"
    init_parsed = json.loads(init_raw)
    assert init_parsed["drainer_setup"]["provider_spec"]["schedule"].startswith("cron: ")

    st = ReleaseState(release_id="2026-11", ccd="2026-11-18", ccd_source="manual", owner_email="owner@example.test")
    _active_phase(st, "preflight")
    orch = Orchestrator(CONFIG, st, step_defaults={})
    for step_def in orch.workflow.phase("preflight").steps:
        if step_def.id != "vitals":
            st.set_step("preflight", step_def.id, StepState(status="done", note="ok"))
    C.save_state(st, str(tmp_path), st.release_id)
    assert cli.main(["--runs-root", str(tmp_path), "status", "--release", "2026-11",
                     "--as-of", "2026-11-17", "--details", "--handoff", "--json", "--no-pipeline-check"]) == 0
    raw = capsys.readouterr().out
    assert len(raw.encode("utf-8")) < 20_000, f"status --json is {len(raw.encode('utf-8'))} bytes (>20 KB)"
    parsed = json.loads(raw)
    assert "NEVER wrap" in parsed.get("render_instruction", "")


def test_external_steps_forbid_obsolete_requires_approval_flag_and_bound_error_markdown():
    from datetime import date
    import steps as steps_pkg
    from orchestrator import render
    from orchestrator.command_catalog import AUTO_WRITE_COMMANDS, CHECKED_WRITE_COMMANDS
    from orchestrator.workflow import CANONICAL_STEP_KINDS, normalize_workflow_config

    raw = normalize_workflow_config(yaml.safe_load(open(CONFIG, encoding="utf-8")))
    for phase in raw["phases"]:
        for step in phase["steps"]:
            assert "requires_approval" not in step, (
                f"{phase['id']}.{step['id']} must not carry obsolete boolean requires_approval"
            )
            mod = steps_pkg.get_step(phase["id"], step["id"])
            if mod is not None:
                assert not hasattr(mod, "REQUIRES_APPROVAL"), (
                    f"{phase['id']}.{step['id']} module still defines obsolete REQUIRES_APPROVAL"
                )
                assert not hasattr(mod, "NOTIFICATION"), (
                    f"{phase['id']}.{step['id']} module still defines obsolete NOTIFICATION boolean (use KIND='auto_notify')"
                )
                assert getattr(mod, "KIND", None) in CANONICAL_STEP_KINDS, (
                    f"{phase['id']}.{step['id']} must use a canonical kinship KIND in {sorted(CANONICAL_STEP_KINDS)}, got {getattr(mod, 'KIND', None)!r}"
                )
                wc = getattr(mod, "WRITE_COMMAND", None)
                if wc in CHECKED_WRITE_COMMANDS:
                    assert getattr(mod, "KIND", None) == "approval_write"
                elif wc in AUTO_WRITE_COMMANDS:
                    assert getattr(mod, "KIND", None) == "auto_write"

    st = ReleaseState(
        release_id="2026-11", ccd="2026-11-20", ccd_source="manual",
        owner_email="pedroro@microsoft.com", timezone="America/Los_Angeles",
    )
    orch = Orchestrator(CONFIG, st, step_defaults=_safe(), as_of=date(2026, 11, 16))
    _pass_scout_checks(orch)
    orch.gate.sign()

    external_keys = [
        item["key"]
        for item in orch.status_report()["work_dispatch"]["pending_work"]
        if item["kind"] == "external"
    ]
    assert set(external_keys) == {"preflight.notice", "preflight.flight_reminder"}

    # Even a 10,000-char CLI error never bloats `status_view` / `display_markdown`
    orch.fail_step("preflight", "notice", "ERROR_LINE\n" * 1000, tool="workiq_send_email")
    orch.fail_step("preflight", "flight_reminder", "ERROR_LINE\n" * 1000, tool="workiq_send_chat_message")
    orch.run_until_gate()
    md = render.status_view(orch.status_report())
    assert "### Phases" in md and "### ▶ Current phase" in md
    assert len(md) < 5_000


def test_every_step_declares_required_evidence_authority():
    """Static AST guardrail: any step emitting StepData/PipelineEvidence/ReleaseVersions/etc.
    MUST declare the matching EVIDENCE scope so runtime apply_evidence() can never crash."""
    import ast
    import inspect
    import steps as steps_pkg
    from orchestrator.authority import (
        BrokerPlanEvidence,
        OwnStepData,
        PipelineScope,
        UIFailureContribution,
        VersionEvidence,
    )

    constructor_to_scope = {
        "StepData": OwnStepData,
        "PipelineEvidence": PipelineScope,
        "ReleaseVersions": VersionEvidence,
        "BrokerResource": BrokerPlanEvidence,
        "UIFailureReminder": UIFailureContribution,
    }

    def _constructed_evidence_types(filepath: str) -> set[str]:
        with open(filepath, "r", encoding="utf-8") as fh:
            tree = ast.parse(fh.read(), filename=filepath)
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
                if name in constructor_to_scope:
                    found.add(name)
        return found

    # Map known internal helper modules that construct evidence on behalf of step modules.
    helper_evidence_by_call = {
        "check_sdk_mrwp_provider": {"StepData"},
        "evaluate_ring_bake": {"StepData"},
        "check_mrwp_lane": {"PipelineEvidence"},
    }

    discovered = steps_pkg.discover(force=True)
    assert discovered, "step discovery returned empty catalog"
    offenders: list[str] = []
    for key, mod in sorted(discovered.items()):
        path = inspect.getsourcefile(mod)
        if not path or not os.path.isfile(path):
            continue
        used = _constructed_evidence_types(path)
        with open(path, "r", encoding="utf-8") as fh:
            src = fh.read()
        for helper_fn, helper_types in helper_evidence_by_call.items():
            if helper_fn in src:
                used |= helper_types
        if not used:
            continue
        declared = tuple(getattr(mod, "EVIDENCE", ()) or ())
        declared_types = {type(s) for s in declared}
        for ev_name in sorted(used):
            req_scope = constructor_to_scope[ev_name]
            if req_scope not in declared_types:
                offenders.append(
                    f"{key} ({os.path.relpath(path, ROOT)}): emits {ev_name}(...) without declaring {req_scope.__name__} in EVIDENCE"
                )
    assert not offenders, (
        "Step EVIDENCE contract violation (would crash engine.apply_evidence() at runtime):\n  "
        + "\n  ".join(offenders)
    )


def test_run_drain_records_error_entry_in_journal_on_step_exception(tmp_path, monkeypatch):
    """If a step raises an unexpected error during drain, run_drain() writes status='error' to drain-runs.jsonl."""
    import pytest
    from orchestrator import drain as drain_mod
    from orchestrator import m365_capabilities as M

    runs_root = str(tmp_path / "runs")
    os.makedirs(runs_root, exist_ok=True)
    st = ReleaseState(
        release_id="2026-12-18-err-test",
        ccd="2026-12-18",
        release_kind="hotfix",
        targets=["sdk"],
        owner_email="owner@microsoft.com",
        timezone="America/Los_Angeles",
        hotfix={"sdk_components": {"broker": "14.2.0", "common": "skip", "msal": "skip"}, "sdk_hotfix_run_id": "1747069"},
    )
    for item_id in ("build_access", "mcp_servers", "m365_access", "teams_notify"):
        extra = {"capability_binding": M.binding(st)} if item_id == "m365_access" else {}
        st.readiness_items[item_id] = {"status": "pass", "at": "2026-12-18T00:00:00+00:00", **extra}
    for item_id in ("saw_ame", "yubikey"):
        st.readiness_items[item_id] = {"status": "attested", "at": "2026-12-18T00:00:00+00:00"}
    st.set_step("sdk_hotfix_prep", "trigger_pipeline", StepState(status="done", data={"run_id": "1747069"}))
    st.save(os.path.join(runs_root, st.release_id, "release-state.json"))

    def _boom(*_a, **_kw):
        raise RuntimeError("simulated handler crash")

    monkeypatch.setattr(drain_mod, "_drain_python_loop", _boom)
    with pytest.raises(RuntimeError, match="simulated handler crash"):
        drain_mod.run_drain(runs_root, st.release_id, CONFIG, trigger="interactive", deliver=False)

    records = drain_mod.read_drain_runs(runs_root, st.release_id)
    assert len(records) == 1
    assert records[0]["status"] == "error"
    assert "RuntimeError: simulated handler crash" in records[0]["error"]




