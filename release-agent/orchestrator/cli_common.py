"""Shared CLI plumbing for the Release Orchestrator command modules.

The CLI is split into a thin assembler (`cli.py`) plus one module per command
domain under `commands/`. This module holds the pieces those command modules
share: path resolution, state/orchestrator loading, the event log, user-facing
emit (print + auto-log), and the small render helpers used when advancing.

Everything here takes explicit parameters (runs_root / release / config) rather
than the argparse namespace, so the helpers are decoupled from the parser and
easy to reuse and test.
"""
from __future__ import annotations

import json as _json
import os
from datetime import date, datetime
from contextlib import contextmanager
from contextvars import ContextVar

from orchestrator.state import ReleaseState
from orchestrator.engine import Orchestrator
from orchestrator import discovery, render, schedule
from orchestrator.eventlog import EventLog
from tools import checks
from tools._primitives import scoped_release_profile
from orchestrator.locking import file_lock
import yaml as _yaml

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)                                  # release-agent/
DEFAULT_CONFIG = os.path.join(ROOT, "config", "phases.yaml")
SCHEDULE_CONFIG = os.path.join(ROOT, "config", "schedule.yaml")
REQUIREMENTS_CONFIG = os.path.join(ROOT, "config", "requirements.yaml")
# runs live OUTSIDE release-agent/, in android-complete/.release-runs (gitignored)
DEFAULT_RUNS_ROOT = os.path.join(os.path.dirname(ROOT), ".release-runs")

# ---- inter-process state lock ----
_LOCK_TIMEOUT = 120.0   # max seconds to wait for a concurrent background/interactive CLI process
_LOCKED_STATE = ContextVar("locked_release_state", default=None)
_LOCKED_GLOBAL = ContextVar("locked_global_resource", default=None)


@contextmanager
def global_resource_lock(runs_root: str | None):
    """Cross-release OS file lock (`<runs-root>/.global.lock`) serializing shared singleton writes
    such as SDK Pipeline 3155's `CodeCompleteDateOverride` and `skipRelease` variables."""
    if not runs_root:
        yield
        return
    os.makedirs(runs_root, exist_ok=True)
    lock_path = os.path.abspath(os.path.join(runs_root, ".global.lock"))
    if _LOCKED_GLOBAL.get() == lock_path:
        yield
        return
    try:
        with file_lock(lock_path, _LOCK_TIMEOUT):
            token = _LOCKED_GLOBAL.set(lock_path)
            try:
                yield
            finally:
                _LOCKED_GLOBAL.reset(token)
    except TimeoutError as exc:
        raise TimeoutError("Shared release pipeline resource lock (.global.lock) is held by another process") from exc


def _peek_release_profile(abs_state_path: str) -> str | None:
    """Best-effort read of `profile` from a persisted `release-state.json` without failing on new/corrupt files."""
    if not abs_state_path or not os.path.isfile(abs_state_path):
        return None
    try:
        with open(abs_state_path, "r", encoding="utf-8") as fh:
            raw = _json.load(fh)
        val = raw.get("profile") if isinstance(raw, dict) else None
        return str(val).strip() if isinstance(val, str) and val.strip() else None
    except Exception:
        return None


@contextmanager
def state_lock(runs_root: str, release):
    """OS-held release transaction lock; process exit releases it, not elapsed time.

    Keep the file in place so all contenders lock the same file. Never unlink a
    live lock or infer a crashed owner from age alone.
    """
    if not release:
        yield
        return
    abs_state = os.path.abspath(state_path(runs_root, release))
    current = _LOCKED_STATE.get()
    if current is not None and current[0] == abs_state:
        with scoped_release_profile(_peek_release_profile(abs_state)):
            yield
        return
    lock_dir = os.path.join(runs_root, release)
    os.makedirs(lock_dir, exist_ok=True)
    lock_path = os.path.join(lock_dir, ".state.lock")
    try:
        with file_lock(lock_path, _LOCK_TIMEOUT):
            token = _LOCKED_STATE.set((abs_state, object()))
            try:
                with scoped_release_profile(_peek_release_profile(abs_state)):
                    yield
            finally:
                _LOCKED_STATE.reset(token)
    except TimeoutError as exc:
        raise TimeoutError(f"State for {release} is locked by another process") from exc


def effective_release(runs_root, release):
    """The release id to lock on. The explicit `--release` when given; otherwise,
    for discovery-mode mutating commands (e.g. the hourly `tick`), the single
    active release so it's still serialized against interactive commands. Returns
    None when ambiguous / none exist (nothing to serialize on)."""
    if release:
        return release
    if not runs_root:
        return None
    try:
        res = discovery.resolve(runs_root, None)
        if res.get("resolution") == "one" and res.get("release"):
            return res["release"].get("release_id")
    except Exception:
        pass
    return None


# ---- paths / state ----
def state_path(runs_root: str, release: str) -> str:
    return os.path.join(runs_root, release, "release-state.json")


def load_state(runs_root: str, release: str) -> ReleaseState:
    path = os.path.abspath(state_path(runs_root, release))
    st = ReleaseState.load(path)
    transaction = _LOCKED_STATE.get()

    def checkpoint():
        if transaction is None or transaction[0] != path or _LOCKED_STATE.get() is not transaction:
            raise RuntimeError("Checkpoint requires state loaded inside the current release state lock")
        st.save(path)

    st._checkpoint = checkpoint
    return st


def save_state(st: ReleaseState, runs_root: str, release: str) -> None:
    st.save(state_path(runs_root, release))


def parse_as_of(args):
    """The simulated clock from --as-of (None ⇒ engine uses today)."""
    s = getattr(args, "as_of", None)
    if not s:
        return None
    return datetime.fromisoformat(s) if "T" in s else date.fromisoformat(s)


def load_orch(runs_root: str, release: str, config: str, as_of=None):
    """Load state + build an Orchestrator wired to the --as-of clock."""
    st = load_state(runs_root, release)
    orch = Orchestrator(config, st, as_of=as_of)
    bind_automation_registry(orch, runs_root)
    return st, orch


def bind_automation_registry(orch, runs_root):
    """Attach the runtime run-store reader; pure domain engines have no run store."""
    from orchestrator.automations import automations_path
    # Standalone custom workflows may declare no automation policy. The shipped
    # release policy must never silently disappear into that mode.
    if (not os.path.isfile(automations_path(orch.config_path))
            and os.path.abspath(orch.config_path) != os.path.abspath(DEFAULT_CONFIG)):
        return
    from orchestrator.registry import AutomationRegistry
    registry = AutomationRegistry(runs_root, orch.state.release_id)
    orch.automation_entries = lambda: registry.list(release=orch.state.release_id)


# ---- config ----
def ccd_source() -> dict:
    """Where CCD comes from (pipeline coords) — from config/schedule.yaml."""
    try:
        with open(SCHEDULE_CONFIG, "r", encoding="utf-8") as fh:
            return (_yaml.safe_load(fh) or {}).get("ccd_source", {}) or {}
    except OSError:
        return {}


# ---- event log / emit ----
def elog(runs_root: str, release: str) -> EventLog:
    return EventLog(runs_root, release)


def emit(runs_root: str, release: str, text: str, kind: str = "message", options=None,
         log_text: str = None):
    """Print a display block and log the emitted output.

    Emission is not proof the host assistant pasted it into the conversation.

    `log_text` lets the caller journal a COMPACT form while still printing the full
    block to the console — used for the `advance`/`status` renders whose full status
    table is pure presentation (the structured step events already capture the state),
    so we don't bloat events.jsonl with repeated multi-KB table snapshots."""
    print(text)
    try:
        elog(runs_root, release).agent_said(
            log_text if log_text is not None else text, kind=kind, options=options)
    except Exception:
        pass


# ---- advancing the loop (shared by next / approve / done) ----
TAGS = {"ran": "[ok]", "gate": "[gate]", "reminder": "[action]", "scheduled": "[scheduled]",
        "complete": "[done]", "idle": "[--]", "readiness": "[entry-gate]",
        "blocked": "[BLOCKED]", "halted": "[HALTED]"}


def log_actions(el: EventLog, actions, state=None):
    """Record engine actions as events (step_ran / step_blocked / gate_hold / …).

    When `state` is provided, phase/step events are enriched with the step's recorded
    OUTCOME — `status` (done/blocked/skipped) and `note` (the actual result or block
    reason) — so the event log is self-contained and queryable without scraping the
    rendered `agent_output` blobs. A step that ran but recorded a block is logged as
    `step_blocked` (not `step_ran`) so failures are directly filterable."""
    events = {
        "ran": "step_ran", "gate": "gate_hold", "reminder": "reminder_hold",
        "scheduled": "scheduled_hold", "readiness": "readiness_hold",
        "blocked": "blocked_hold", "halted": "halted_hold", "complete": "release_complete",
    }
    for a in actions:
        name = events.get(a.kind)
        if not name:
            continue
        if a.kind in ("ran", "gate", "reminder", "scheduled"):
            fields = {"phase": a.phase, "step": a.step, "name": a.name}
            # Enrich with the step's recorded outcome (the finding / block reason),
            # not just the fact that it ran.
            if state is not None and a.phase and a.step:
                stp = state.get_step(a.phase, a.step)
                if stp is not None:
                    if getattr(stp, "status", None):
                        fields["status"] = stp.status
                    if getattr(stp, "note", None):
                        fields["note"] = stp.note
            # A ran step that recorded a block is a failure → log it distinctly.
            if a.kind == "ran" and fields.get("status") == "blocked":
                name = "step_blocked"
            el.log(name, **fields)
        else:
            el.log(name)


def guided_followup(orch, report=None) -> dict:
    """Expose the next classified work; atomic result commands never grant new write authority."""
    report = orch.status_report() if report is None else report
    result = {key: report[key] for key in (
        "progression_policy", "work_dispatch", "must_continue_automatic_work",
        "handoff_ready", "display_before_prompt",
    )}
    result["continue_automatically"] = report["must_continue_automatic_work"]
    for optional_key in ("display_markdown", "render_instruction", "owner_prompt", "prompt_instruction"):
        if report.get(optional_key) is not None:
            result[optional_key] = report[optional_key]
    return result


def advance_block(actions, orch, lead=None) -> str:
    """The canonical 'what happened + new status' block for advance commands."""
    out = list(lead or [])
    for a in actions:
        out.append(f"  {TAGS.get(a.kind, '-')} {a.message}")
    out.append("\n" + render.status_view(orch.status_report()))
    return "\n".join(out)


def advance_log_summary(actions, lead=None) -> str:
    """Compact journal form of an advance — the per-action outcome lines only, WITHOUT
    the appended full status table (presentation; the structured step_ran/step_blocked
    events already record the state). Keeps events.jsonl lean and self-describing."""
    out = [l.strip() for l in (lead or [])]
    for a in actions:
        out.append(f"{TAGS.get(a.kind, '-')} {a.message}")
    return "\n".join(l for l in out if l).strip()


# ---- CCD / pipeline helpers ----
def refresh_conflict(st: ReleaseState) -> bool:
    """Best-effort: re-read the pipeline override and refresh st.ccd_conflict
    (a pipeline date that differs from our stored CCD). Once the checker has
    already fired for this release, pipeline 3155's variable reflects future
    releases rather than an unresolved CCD conflict. Returns True if changed."""
    if not st.ccd:
        return False
    if st.pipeline_runs.get("checker") or st.get_step("build_verify", "checker_fired").status == "done":
        if st.ccd_conflict is not None:
            st.ccd_conflict = None
            return True
        return False
    src = ccd_source()
    if not src.get("pipeline_id"):
        return False
    ok, val, _ = checks.read_pipeline_variable(
        src["org"], src["project"], src["pipeline_id"], src["override_variable"])
    if not ok:
        return False
    conflict = schedule.pipeline_conflict(st.release_id, val, st.ccd)
    new = conflict.isoformat() if conflict else None
    if new != st.ccd_conflict:
        st.ccd_conflict = new
        return True
    return False


def write_ccd_var(src: dict, value: str):
    """Write the CCD override variable on the pipeline. Returns CheckResult."""
    return checks.set_pipeline_variable(
        src["org"], src["project"], src["pipeline_id"], src["override_variable"], value)


def resolve_release_id(runs_root: str, release):
    """Return an explicit release id or discover the active one (or None)."""
    if release:
        return release
    rel = discovery.resolve(runs_root, None).get("release")
    return rel["release_id"] if rel else None
