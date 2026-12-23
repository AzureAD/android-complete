"""Release Orchestrator — the conductor (deterministic engine, X4).

Responsibilities (per §7.1):
  1. Compile config/phases.yaml and bind its validated handler catalog.
  2. Own the dispatch loop: find next step -> invoke its bound handler ->
     record result -> advance, or HOLD at a gate for human approval.
  3. Persist run-state via ReleaseState (X5).

The engine is the BRAIN: it decides what's next. The skill is only the mouth/ears.
No LLM logic here — this is fully unit-testable and replayable.
"""
from __future__ import annotations
from copy import deepcopy
import hashlib
import os
from dataclasses import dataclass, fields, replace
from datetime import date, datetime, time
from typing import Callable, Iterable, Mapping, Optional

import yaml

from .state import ReleaseState, _now
from .context_boundary import EvidenceSession, evidence_view, release_view
from .step_context import Clock, EffectContext, StepContext, freeze, thaw
from .handler_contracts import HookRole
from .outcomes import AutoOutcome, Done, Blocked, InProgress, NeedsHuman, NeedsSkill, require_auto_outcome
from .invariants import validate_snapshot
from . import effects
from .effects import EffectMode, EffectRecovery
from .handlers import HandlerCatalog, HandlerResolver, StepHandler
from .projection import SchedulingResult, StateProjection
from .readiness import ReadinessGate
from . import schedule
from . import environment as env_mod
from .status_views import StatusViewMixin
from .transitions import OutcomePermit, TransitionIntent, TransitionKernel, TransitionResult
from .workflow import (
    StepKind,
    WorkflowDefinition,
    normalize_workflow_config,
    workflow_fingerprint,
)
from . import workflow_composer
import steps

_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
_WORKFLOW_CACHE: dict[tuple[bytes, str, tuple[str, ...], int], tuple[dict, WorkflowDefinition]] = {}
_YAML_FILE_CACHE: dict[tuple[str, int, int], object] = {}


def _load_yaml_file_cached(path: str):
    abs_path = os.path.abspath(path)
    st = os.stat(abs_path)
    key = (abs_path, st.st_mtime_ns, st.st_size)
    if key not in _YAML_FILE_CACHE:
        with open(abs_path, "r", encoding="utf-8") as fh:
            _YAML_FILE_CACHE[key] = yaml.load(fh, Loader=_YAML_LOADER)
    return _YAML_FILE_CACHE[key]


@dataclass
class NextAction:
    """What the conductor decided on this invocation — the engine's output."""
    kind: str                 # presentation category; drain control is separate
    phase: Optional[str] = None
    step: Optional[str] = None
    name: Optional[str] = None
    message: str = ""
    continue_drain: bool = False


class Orchestrator(StatusViewMixin):
    """The conductor: owns the state machine, dispatch loop, gates, and structured
    status. The readiness entry gate is delegated to ReadinessGate (self.gate);
    presentation lives in render.py. This class holds no formatting logic."""

    def __init__(self, config_path: str, state: ReleaseState, readiness_path: str = None,
                 as_of: date = None, step_defaults: dict = None, tz=None, now: datetime = None,
                 *, handler_resolver: HandlerResolver | None = None, services=None,
                 effect_services=None, clock=None, new_id=None,
                 automation_entries: Callable[[], list[dict]] | None = None):
        self.config_path = os.path.abspath(config_path)
        self._handler_resolver = handler_resolver if handler_resolver is not None else steps.get_step
        self._release_kind = getattr(state, "release_kind", "monthly") or "monthly"
        self._targets = tuple(getattr(state, "targets", None) or ("sdk", "authenticator"))
        self._source_branch = (
            str((getattr(state, "hotfix", None) or {}).get("source_branch") or "")
            .strip()
            .removeprefix("refs/heads/")
            or None
        )
        with open(config_path, "rb") as fh:
            config_bytes = fh.read()
        self._config_file_hash = hashlib.sha256(config_bytes).digest()
        wf_key = (
            self._config_file_hash,
            self._release_kind,
            self._targets,
            self._source_branch,
            id(self._handler_resolver),
        )
        cached_wf = _WORKFLOW_CACHE.get(wf_key)
        if cached_wf is not None:
            norm_tpl, self.workflow = cached_wf
            self.config = deepcopy(norm_tpl)
            self.handlers = HandlerCatalog.compile(self.workflow, self._handler_resolver)
        else:
            raw_loaded = yaml.load(config_bytes, Loader=_YAML_LOADER)
            composed_cfg = workflow_composer.compose_workflow(
                raw_loaded,
                release_kind=self._release_kind,
                targets=self._targets,
                source_branch=self._source_branch,
            )
            norm_tpl, self.workflow, self.handlers = self._compile_pass(composed_cfg)
            if len(_WORKFLOW_CACHE) > 256:
                _WORKFLOW_CACHE.clear()
            _WORKFLOW_CACHE[wf_key] = (norm_tpl, self.workflow)
            self.config = deepcopy(norm_tpl)
        self._config_file_fingerprint = self.workflow.fingerprint
        self._last_mem_fingerprint = workflow_fingerprint(self.config)
        readiness_cfg = None
        if readiness_path is None:
            readiness_path = os.path.join(os.path.dirname(config_path), "readiness.yaml")
        if os.path.exists(readiness_path):
            readiness_cfg = workflow_composer.compose_readiness(
                deepcopy(_load_yaml_file_cached(readiness_path)),
                release_kind=self._release_kind,
                targets=self._targets,
            )
        self.readiness_path = os.path.abspath(readiness_path)
        self.state = state
        self._services = services
        self._effect_services = effect_services
        self._clock = clock
        self._new_id = new_id
        self._evidence_sessions = {}
        self._approval_results = {}
        self.automation_entries = automation_entries
        self.gate = ReadinessGate(readiness_cfg, state)
        # Per-step defaults from config/environment.yaml (`step_defaults`), or explicit dict in tests.
        with env_mod.scoped_release_profile(getattr(state, "profile", None)):
            self.step_defaults = (
                step_defaults
                if step_defaults is not None
                else env_mod.load_step_defaults(self.config_path)
            )
        self.gate.step_defaults = self.step_defaults
        # The simulated clock, in the OWNER's timezone (not the host's — a UTC host must
        # not roll the date early). Precedence: an explicit tz arg → the tz captured on
        # the release at init (state.timezone) → config/schedule.yaml → DEFAULT_TZ.
        # `self.as_of` is the date used for phase due-ness; `self.now_local` is the
        # wall-clock time used to gate a step's fire_at_local.
        tz_name = getattr(state, "timezone", None) or self._config_timezone(config_path)
        self.tz = tz if tz is not None else schedule.get_tz(tz_name)
        if now is not None:                      # explicit datetime (precise tests / callers)
            self.now_local = now
            self.as_of = (as_of.date() if isinstance(as_of, datetime)
                          else as_of) or now.date()
        elif isinstance(as_of, datetime):        # a datetime passed as as_of
            self.now_local = as_of
            self.as_of = as_of.date()
        elif as_of is not None:                  # a bare DATE (debug clock / most tests):
            # keep it as the due-date, and treat the wall clock as end-of-day so a
            # date-only test still sees fire_at_local steps as past their fire time.
            self.as_of = as_of
            self.now_local = datetime.combine(as_of, time(23, 59, 59), self.tz)
        else:                                    # live: real now in the owner's zone
            self.now_local = schedule.now_local(self.tz)
            self.as_of = self.now_local.date()
        if self.tz is not None:
            self.now_local = (self.now_local.astimezone(self.tz) if self.now_local.tzinfo
                              else self.now_local.replace(tzinfo=self.tz))
            if isinstance(as_of, datetime) or (as_of is None and now is not None):
                self.as_of = self.now_local.date()

    def _compile_pass(self, raw_cfg):
        """Run normalization + workflow/handler compilation resolving each step module once per pass."""
        pass_cache: dict[tuple[str, str], object] = {}

        def _once_resolver(p: str, s: str):
            key = (p, s)
            if key not in pass_cache:
                pass_cache[key] = self._handler_resolver(p, s)
            return pass_cache[key]

        normalized = normalize_workflow_config(raw_cfg, _once_resolver)
        workflow = WorkflowDefinition.compile(normalized, resolver=_once_resolver)
        handlers = HandlerCatalog.compile(workflow, _once_resolver)
        return normalized, workflow, handlers

    def _workflow_definition(self) -> WorkflowDefinition:
        """Read once per operation and recompile only when config content changes."""
        raw_mem_fp = workflow_fingerprint(self.config)
        with open(self.config_path, "rb") as fh:
            config_bytes = fh.read()
        config_hash = hashlib.sha256(config_bytes).digest()
        if config_hash != self._config_file_hash:
            composed_disk = workflow_composer.compose_workflow(
                yaml.safe_load(config_bytes),
                release_kind=self._release_kind,
                targets=self._targets,
            )
            disk_norm, disk_wf, disk_handlers = self._compile_pass(composed_disk)
            if disk_wf.fingerprint != self._config_file_fingerprint:
                self.config = disk_norm
                self.workflow, self.handlers = disk_wf, disk_handlers
                self._config_file_fingerprint = disk_wf.fingerprint
                self._last_mem_fingerprint = workflow_fingerprint(self.config)
                raw_mem_fp = self._last_mem_fingerprint
            self._config_file_hash = config_hash
        if raw_mem_fp != self._last_mem_fingerprint:
            norm_mem, wf_mem, handlers_mem = self._compile_pass(self.config)
            self.workflow, self.handlers = wf_mem, handlers_mem
            self._last_mem_fingerprint = raw_mem_fp
        return self.workflow

    def handler(self, phase_id: str, step_id: str) -> StepHandler:
        """Return the bound handler for a configured step."""
        self._workflow_definition()
        return self.handlers.get(phase_id, step_id)

    def context(self, phase_id, step_id, *, permit=None, parameters=None,
                inputs=None, role=HookRole.BUILD, execution_id=None,
                force_poll: bool = False) -> StepContext:
        """Build one immutable invocation. Writers require current engine authority."""
        from uuid import uuid4
        from . import service_adapters

        handler = self.handler(phase_id, step_id)
        if self.state.owner_task_active(phase_id, step_id):
            saved = self.state.task_attempts[f"{phase_id}.{step_id}"]["parameters"].get(
                HookRole(role).value)
            if parameters is None:
                parameters = saved
            elif saved is not None and isinstance(parameters, Mapping):
                parameters = {**saved, **{key: value for key, value in parameters.items() if value is not None}}
        parameters = handler.parse_parameters(role, parameters)
        role = HookRole(role)
        effect = role in (HookRole.EXECUTE, HookRole.RECONCILE)
        approval = role in (HookRole.APPROVAL, HookRole.APPROVAL_RECONCILE)
        clock = self._clock or Clock(self.now_local)
        services = self._services
        if services is None:
            from . import notifications
            status_email = None
            status_recipients = lambda: notifications.partner_recipients(self.config_path)
            if handler.status_email:
                from . import status_email as SE
                phase_ids = [p.id for p in self.workflow.phases]
                cur_sched = self.scheduling()

                def status_email(
                    recipients,
                    *,
                    changes=None,
                    changelogs=None,
                    stage="daily",
                    ccd_today=False,
                    ccd_long="",
                ):
                    return SE.compose(
                        self.state,
                        phase_ids,
                        recipients,
                        changes=thaw(changes) if changes is not None else None,
                        changelogs=thaw(changelogs) if changelogs is not None else None,
                        selection=cur_sched,
                        stage=stage,
                        ccd_today=ccd_today,
                        ccd_long=ccd_long,
                    )
            services = service_adapters.production_services(
                status_email=status_email, status_recipients=status_recipients)
        session = None
        if permit is not None and not approval:
            self.validate_outcome_permit(permit)
            if (permit.phase, permit.step) != (phase_id, step_id):
                raise ValueError("Outcome permit targets another handler")
            session = self._evidence_sessions.get(permit)
            if session is None:
                session = EvidenceSession(self.state, permit, self.validate_evidence_permit,
                                          authority=handler.evidence, durable=effect)
                self._evidence_sessions[permit] = session
            elif effect:
                session.enable_durable()
        effect_context = None
        if effect:
            execution = self.step_execution(phase_id, step_id)
            if (session is None or permit.intent != TransitionIntent.EFFECT
                    or not execution.get("id") or handler.effect is None
                    or not effects.execution_input_is_valid(step_id, execution)):
                raise ValueError("Durable effects require a valid owned execution permit")
            writers = (
                self._effect_services(handler.writes, lambda: self.validate_outcome_permit(permit), session, clock)
                if self._effect_services else service_adapters.production_effects(
                    handler.writes, validate=lambda: self.validate_outcome_permit(permit),
                    committer=session, clock=clock))
            effect_context = EffectContext(
                freeze(execution), session.committer(), handler.writes.validate_services(writers))
        approval_writer = None
        if approval:
            from .approvals import ApprovalPermit, request_from_dict
            from .step_context import ApprovalContext
            kernel = self._transition_kernel()
            if role == HookRole.APPROVAL:
                if (not isinstance(permit, ApprovalPermit)
                        or (permit.phase, permit.step) != (phase_id, step_id)):
                    raise ValueError("Submission requires an exact live approval permit")
                if rejected := kernel.validate_approval_permit(permit):
                    raise ValueError(rejected.message)
                execution_id = permit.execution_id
            elif permit is not None:
                raise ValueError("Approval reconciliation cannot carry a submission permit")
            if rejected := kernel.validate_approval_owner(phase_id, step_id, execution_id):
                raise ValueError(rejected.message)
            record = self.state.get_step(phase_id, step_id)
            generation = kernel._generation(record)
            request = request_from_dict(record.execution["approval"]["request"])
            submit = None
            if role == HookRole.APPROVAL:
                def validate_approval():
                    if rejected := kernel.validate_approval_owner(phase_id, step_id, execution_id, active=True):
                        raise ValueError(rejected.message)
                    if generation != kernel._generation(self.state.get_step(phase_id, step_id)):
                        raise ValueError("Approval invocation is no longer authorized")

                approval_services = (
                    self._effect_services(handler.writes, validate_approval, None, clock)
                    if self._effect_services else service_adapters.production_effects(
                        handler.writes, validate=validate_approval, committer=None, clock=clock))
                provider = handler.writes.validate_services(approval_services).submit_pipeline_approval

                def submit():
                    kernel.consume_approval_permit(permit)
                    result = provider(request.org, request.project, request.approval_id, request.comment)
                    from .handler_contracts import validate_result
                    validate_result(result, HookRole.APPROVAL)
                    self._approval_results[permit] = result[0]
                    return result
            approval_writer = ApprovalContext(execution_id, request, submit)
        return StepContext(
            release_view(self.state), evidence_view(self.state), clock, services,
            parameters,
            freeze(inputs if inputs is not None else self.step_defaults.get(f"{phase_id}.{step_id}", {})),
            effect_context, self._new_id or (lambda: uuid4().hex), approval_writer,
            role, handler.definition.key, force_poll=bool(force_poll),
        )

    def apply_evidence(self, permit, outcome, *, checkpoint=False):
        updates = outcome.updates
        if updates:
            self.validate_evidence_permit(permit)
            session = self._evidence_sessions.get(permit)
            if session is None:
                raise ValueError("Evidence requires an invocation context")
            session.apply(updates, checkpoint=checkpoint)
    def preview_gate_approval(self, phase_id, step_id, *, comment=""):
        from .approvals import preview
        return preview(self, phase_id, step_id, comment=comment)
    def execute_gate_approval(self, phase_id, step_id, **authorization):
        from .approvals import execute
        return execute(self, phase_id, step_id, **authorization)

    def _projection(self) -> StateProjection:
        workflow = self._workflow_definition()
        handlers = self.handlers
        projection = StateProjection(
            self.state,
            workflow,
            self.as_of,
            self.now_local,
            readiness_signed=self.gate.signed,
            readiness_blocked=self.gate.blocked,
            is_overridden=lambda step: self._has_outcome_override(step.phase_id, step.raw),
            fire_at=lambda step: handlers.get(step.phase_id, step.id).fire_at_local,
        )
        return projection

    def _transition_kernel(self) -> TransitionKernel:
        workflow = self._workflow_definition()
        kernel = getattr(self, "_kernel", None)
        if kernel is None or kernel.workflow is not workflow:
            self._kernel = TransitionKernel(
                self.state,
                workflow,
                self._projection,
                _now,
                handler_lookup=self.handlers.get,
            )
        return self._kernel
    def scheduling(self, attempted: Iterable[str] = ()) -> SchedulingResult:
        """Public, pure scheduling query shared by dispatch and presentation."""
        return self._projection().scheduling(attempted=attempted)

    def _next_from_transition(self, result) -> NextAction:
        definition = (
            self._workflow_definition().step(result.phase, result.step)
            if result.phase and result.step
            else None
        )
        return NextAction(
            kind=result.kind,
            phase=result.phase,
            step=result.step,
            name=definition.name if definition else None,
            message=result.message,
            continue_drain=result.changed and result.kind == "ran" and not self.scheduling().suspension,
        )

    def _step_complete(self, phase_id: str, step_id: str) -> bool:
        step = self._workflow_definition().step(phase_id, step_id)
        return bool(step and self._projection().step_complete(step))

    def invariant_violations(self):
        return validate_snapshot(
            self.state, self._workflow_definition()
        )

    @staticmethod
    def _config_timezone(config_path: str) -> Optional[str]:
        """Read the release timezone from config/schedule.yaml (`timezone:`), or None
        (⇒ schedule.DEFAULT_TZ). Best-effort; never fails the engine."""
        try:
            p = os.path.join(os.path.dirname(config_path), "schedule.yaml")
            if os.path.exists(p):
                with open(p, "r", encoding="utf-8") as fh:
                    return (yaml.safe_load(fh) or {}).get("timezone")
        except (OSError, yaml.YAMLError):    # missing/unreadable/invalid schedule.yaml
            pass
        return None

    @staticmethod
    def _is_reminder(step: dict) -> bool:
        """A human, non-gate step is a reminder: the engine can't do it, so it
        holds and tells the person to do it, then waits for them to mark it done."""
        return step.get("kind") in (
            StepKind.HUMAN_ACTION.value,
            StepKind.ATTESTATION.value,
        )

    # ---- dispatch ----
    def _current_phase(self):
        """The first phase that still has incomplete steps (definition order)."""
        phase = self.scheduling().frontier
        return phase.raw if phase else None
    def current_phase_id(self) -> Optional[str]:
        """Public: id of the first included phase with incomplete steps, or None when
        the release is complete. The engine's authoritative 'where are we' — derived
        from config order + the done-map, not the cached cursor. Used by the simulator
        to know when a fast-forward has reached a target phase."""
        p = self._current_phase()
        return p["id"] if p else None

    @staticmethod
    def _step_kind(step: dict) -> str:
        """Classify a step: gate | external | attest | reminder | auto."""
        return {
            StepKind.APPROVAL_GATE.value: "gate",
            StepKind.EXTERNAL.value: "external",
            StepKind.ATTESTATION.value: "attest",
            StepKind.HUMAN_ACTION.value: "reminder",
            StepKind.AUTO.value: "auto",
        }[step["kind"]]

    def _has_outcome_override(self, pid: str, step: dict) -> bool:
        """True if an explicit step outcome override short-circuits this step."""
        return ((step.get("kind") != StepKind.APPROVAL_GATE.value)
                and env_mod.outcome_override(self.step_defaults, pid, step["id"]) is not None)
    def step_once(self, attempted: set[str] | None = None) -> NextAction:
        """Advance exactly one step (or hold). For a sequential phase this is the
        classic first-incomplete-step logic. For a parallel phase it runs one ready
        step whose dependencies are met, letting independent steps progress even
        when a sibling is holding. `attempted` (a set, managed by run_until_gate)
        prevents re-running an auto step twice within one drain. The returned
        continue_drain distinguishes step-local waits from a settled phase hold."""
        errors = [
            violation for violation in self.invariant_violations()
            if violation.severity == "error"
        ]
        if errors:
            return NextAction(
                kind="blocked",
                message="Invalid release state: " + "; ".join(
                    violation.message for violation in errors
                ),
            )
        selection = self.scheduling(attempted=attempted or ())
        projected_status = selection.status
        if projected_status == "cancelled":
            return NextAction(
                kind="cancelled",
                message="Release is skipped/cancelled; clear skip-release before continuing.",
            )
        if projected_status == "complete":
            return NextAction(kind="complete", message="Release already complete.")

        if projected_status == "halted":
            return NextAction(
                kind="halted",
                message="Release is HALTED"
                        + (f": {self.state.halt.get('reason')}"
                           if self.state.halt else "")
                        + ". Run resume to continue.",
            )

        if selection.suspension == "automation":
            return NextAction(
                kind="automation",
                message="Required release-wide automation is not active. Run automation obligations "
                        "and its canonical prepare/reconcile/create-result lifecycle before phase execution. "
                        "Unknown provisioning outcomes require owning recovery, never another create.",
            )

        if selection.suspension == "blocked":
            labels = self.gate.blocked_labels()
            msg = (self.gate.config or {}).get("blocked_message", "").strip()
            return NextAction(
                kind="blocked",
                message="Entry gate blocked — cannot start: " + ", ".join(labels) + ". " + msg,
            )

        if selection.suspension == "readiness_gate":
            return NextAction(
                kind="readiness",
                message=self.gate.checklist()["dispatch"]["instruction"],
            )

        hold = selection.focus_hold
        if selection.suspension == "denied" and hold:
            return NextAction(
                kind="blocked",
                phase=hold.phase_id,
                step=hold.step_id,
                message=f"Gate denied — {hold.reason} Reopen the gate with a reason to reconsider.",
            )

        phase = selection.frontier
        if selection.runnable:
            candidate = selection.runnable[0]
            if attempted is not None:
                attempted.add(candidate.step.key)
            action = self._run_auto_step(
                phase.raw, candidate.step.raw,
                block_holds=phase.execution != "parallel",
            )
            # A step-local wait or recovery hold must not starve its siblings.
            return (
                replace(action, continue_drain=True)
                if phase.execution == "parallel" and not self.scheduling().suspension else action
            )
        return self._scheduled_hold_action(selection)

    def _scheduled_hold_action(self, selection: SchedulingResult) -> NextAction:
        """Render the shared selection; no readiness or hold-priority policy here."""
        phase = selection.frontier
        hold = selection.focus_hold
        step = phase.step(hold.step_id) if hold and hold.step_id else None
        action = NextAction(
            kind="waiting", phase=phase.id,
            step=step.id if step else None, name=step.name if step else None,
        )
        execution = self.step_execution(phase.id, step.id) if step else {}
        if execution.get("write_progress"):
            from orchestrator.write_review import continuation
            outcome = continuation(self, phase.id, step.id)
            if isinstance(outcome, NeedsSkill):
                action.kind = "external"
                action.message = (
                    f"Continue {step.name} with its checked command: an in-progress operation needs reconciliation. "
                    "Ask the AI agent to continue this step; ownership checks and partial-work "
                    "review are preserved, and unknown outcomes stay held. Do not repeat the action.")
                return action
        if execution.get("approval"):
            action.message = (
                f"External gate approval {execution['id']} retains ownership. "
                "Ask the AI agent to reconcile this approval with the original reservation context. "
                "An unattempted reservation also requires its original review hash/reviewer. "
                "Never resend an attempted approval or clear ownership with done/reopen. "
                "Do not repeat the action."
            )
            return action
        if not hold or hold.kind == "waiting":
            action.message = (
                "Step execution is reserved; do not run it again."
                if hold and hold.reason == "reservation" else
                "Ready work has already been attempted in this drain."
                if hold and hold.reason == "attempted" else
                "Waiting on prerequisite steps to complete."
            )
        elif hold.kind == "scheduled":
            action.kind = "scheduled"
            readiness = selection.phase(phase.id)
            if not readiness.due:
                opens = readiness.opens
                if opens is not None and self.as_of < opens:
                    days = (opens - self.as_of).days
                    action.message = (
                        f"{phase.name} opens {opens.isoformat()} "
                        f"({schedule.humanize_delta(days)}). Nothing to do yet."
                    )
                else:
                    detail = readiness.unavailable_reason or readiness.available_at or "scheduled"
                    action.message = f"{phase.name} is not available yet ({detail}). Nothing to do yet."
            else:
                fire = self.handler(phase.id, step.id).fire_at_local
                step_readiness = selection.step(phase.id, step.id)
                if fire and step.available is None:
                    action.message = (
                        f"{phase.name} → {step.name} is scheduled for {fire} "
                        "(fires via its timed automation). Nothing to do yet."
                    )
                else:
                    detail = (
                        step_readiness.unavailable_reason
                        or step_readiness.available_at
                        or fire
                        or "waiting for availability window"
                    )
                    action.message = (
                        f"{phase.name} → {step.name} is scheduled ({detail}). Nothing to do yet."
                    )
        elif hold.kind == "in_flight":
            record = self.state.get_step(phase.id, step.id)
            action.message = (
                f"WAITING — {step.name}: "
                f"{record.note or 'Underlying work is still running.'}"
            )
        elif hold.kind == "gate":
            action.kind = "gate"
            action.message = (
                f"HOLDING at gate: {phase.name} → {step.name}. Awaiting human decision."
            )
        else:
            action.kind = "reminder"
            if phase.execution == "parallel":
                holds = [
                    item for item in selection.action_holds
                    if item.kind in ("action", "external")
                ]
                names = "; ".join(phase.step(item.step_id).name for item in holds)
                action.message = f"{len(holds)} item(s) need attention: {names}"
            elif step.kind == StepKind.ATTESTATION:
                action.message = (
                    f"CONFIRM — attest that this is done to proceed: {step.name}. "
                    "Tell the AI agent once you've verified it so it can record completion."
                )
            elif hold.kind == "external":
                action.message = (
                    f"External step pending — {step.name}. "
                    "The orchestrator runs this automatically."
                )
            else:
                action.message = (
                    f"ACTION NEEDED — you need to: {step.name}. "
                    "Tell the AI agent when complete so it can record the result."
                )
        return action

    def _run_auto_step(self, phase: dict, step: dict, block_holds: bool, *,
                       refresh=False, parameters=None, force_poll: bool = False) -> NextAction:
        with env_mod.scoped_release_profile(getattr(self.state, "profile", None)):
            return self._run_auto_step_inner(
                phase, step, block_holds,
                refresh=refresh, parameters=parameters, force_poll=force_poll,
            )

    def _run_auto_step_inner(self, phase: dict, step: dict, block_holds: bool, *,
                             refresh=False, parameters=None, force_poll: bool = False) -> NextAction:
        """Run an agent step. On success → done. On failure: in sequential mode
        (block_holds=True) HOLD as action-needed and break; in parallel mode
        (block_holds=False) mark it blocked + register it, but return 'ran' so the
        drain continues with independent steps."""
        pid = phase["id"]
        handler = self.handler(pid, step["id"])
        definition = handler.definition
        active_effect = bool(
            definition
            and definition.effect_mode
            and definition.effect_mode.writes_external_state
            and (self.state.get_step(pid, step["id"]).execution or {}).get(
                "effect_mode"
            )
        )
        # An explicit outcome override short-circuits the handler. Active effects
        # always recover first so uncertain provider ownership is never erased.
        outcome: AutoOutcome | None = (
            None
            if active_effect
            else env_mod.outcome_override(self.step_defaults, pid, step["id"])
        )
        kernel = self._transition_kernel()
        permit = kernel.authorize_outcome(
            TransitionIntent.REFRESH if refresh else TransitionIntent.EFFECT if active_effect else (
                TransitionIntent.CONFIG_OVERRIDE if outcome is not None else TransitionIntent.EXECUTE),
            pid, step["id"],
            execution_id=self.step_execution(pid, step["id"]).get("id") if active_effect else None,
        )
        if isinstance(permit, TransitionResult):
            return self._next_from_transition(permit)
        if outcome is None:
            import time as _time
            from orchestrator.progress_log import emit_progress
            _step_t0 = _time.monotonic()
            emit_progress(f"Starting {pid}.{step['id']}…")
            effect = handler.effect
            if effect is not None:
                execution = self.step_execution(pid, step["id"])
                recovering = bool(execution)
                if not recovering:
                    prepared = effects.prepare(
                        effect,
                        self.context(pid, step["id"], permit=permit, role=HookRole.PREPARE,
                                     parameters=parameters),
                        self.step_defaults.get(f"{pid}.{step['id']}", {}),
                    )
                    if isinstance(prepared, Blocked):
                        outcome = prepared
                        execution = {}
                    else:
                        previous = self.state.get_step(pid, step["id"])
                        transition = kernel.begin_effect(
                            permit,
                            effect_mode=effect.mode,
                            operation_key=prepared["operation_key"],
                            effect_input=prepared["input"],
                        )
                        if not transition.changed:
                            return self._next_from_transition(transition)
                        self._evidence_sessions.pop(permit, None)
                        try:
                            self.state.checkpoint()
                        except Exception:
                            self.state.set_step(pid, step["id"], previous)
                            raise
                        execution = self.step_execution(pid, step["id"])
                        permit = kernel.authorize_outcome(
                            TransitionIntent.EFFECT, pid, step["id"],
                            execution_id=execution["id"],
                        )
                        if isinstance(permit, TransitionResult):
                            return self._next_from_transition(permit)
                else:
                    if not effects.execution_input_is_valid(
                        step["id"], execution
                    ):
                        return self._next_from_transition(
                            self._transition_kernel().hold_effect(
                                pid,
                                step["id"],
                                "Frozen effect input failed its operation-key "
                                "integrity check. Ownership is preserved for review.",
                            )
                        )
                    if effect.recovery == EffectRecovery.MATCH_CURRENT:
                        frozen_defaults = (execution.get("effect_input") or {}).get(
                            "__effect_defaults__", {}
                        )
                        current = effects.prepare(
                            effect, self.context(pid, step["id"], permit=permit,
                                                 inputs=frozen_defaults, role=HookRole.PREPARE), frozen_defaults
                        )
                        if isinstance(current, Blocked):
                            return self._next_from_transition(
                                self._transition_kernel().hold_effect(
                                    pid,
                                    step["id"],
                                    "Effect inputs cannot currently be verified. "
                                    f"{current.reason}",
                                )
                            )
                        if execution.get("operation_key") != current["operation_key"]:
                            return self._next_from_transition(
                                self._transition_kernel().hold_effect(
                                    pid,
                                    step["id"],
                                    "Effect inputs changed after execution started. "
                                    "The previous operation remains reserved; owner "
                                    "review is required.",
                                )
                            )
                if execution:
                    rejected = kernel.validate_outcome_permit(permit)
                    if rejected:
                        return self._next_from_transition(rejected)
                    effect_defaults = (
                        (execution.get("effect_input") or {}).get(
                            "__effect_defaults__", {}
                        )
                    )
                    outcome = effects.invoke(
                        effect,
                        self.context(pid, step["id"], permit=permit,
                                     inputs=effect_defaults, role=(
                                         HookRole.RECONCILE if recovering and effect.mode == EffectMode.TRANSACTIONAL
                                         else HookRole.EXECUTE)),
                        recovering=recovering,
                    )
            else:
                try:
                    outcome = handler.build(self.context(
                        pid, step["id"], permit=permit, parameters=parameters,
                        force_poll=force_poll,
                    ))
                except (FileNotFoundError, OSError) as exc:
                    outcome = Blocked(f"Required tool/connector error: {exc}")
        outcome = require_auto_outcome(outcome)
        if "_step_t0" in locals():
            _elapsed = _time.monotonic() - _step_t0
            _lvl = "ok" if outcome.kind == "done" else ("error" if outcome.kind == "blocked" else "info")
            _summary = str(getattr(outcome, "note", None) or getattr(outcome, "reason", None) or "").strip()[:160]
            emit_progress(
                f"Finished {pid}.{step['id']} -> {outcome.kind} ({_elapsed:.1f}s)"
                + (f": {_summary}" if _summary else ""),
                level=_lvl,
            )
        if refresh:
            if rejected := kernel.validate_outcome_application(permit, outcome):
                return self._next_from_transition(rejected)
            shadow = deepcopy(self.state)
            EvidenceSession(shadow, permit, lambda _: None, authority=handler.evidence,
                            durable=False).apply(outcome.updates)

            def business_facts(state):
                def normalize(value):
                    if isinstance(value, dict):
                        return {key: normalize(item) for key, item in value.items()
                                if key not in ("resolved_at", "observed_at", "last_checked", "in_flight_since")}
                    if isinstance(value, (list, tuple)):
                        return [normalize(item) for item in value]
                    return value
                return normalize({
                    "pipeline_runs": state.pipeline_runs, "versions": state.versions,
                    "resources": state.resources,
                    "steps": {key: record.get("data", {}) for key, record in state.steps.items()},
                })

            if business_facts(shadow) == business_facts(self.state):
                outcome = replace(outcome, updates=())
            else:
                invalidation = kernel.invalidate_dependents(
                    pid, step["id"], f"Business evidence changed after refreshing {pid}.{step['id']}.")
                if invalidation.kind != "invalidated":
                    return self._next_from_transition(invalidation)
        rejected = kernel.validate_outcome_application(permit, outcome)
        if rejected:
            return self._next_from_transition(rejected)
        self.apply_evidence(permit, outcome)
        transition = kernel.apply_outcome(permit, outcome, block_holds=block_holds)
        if transition.changed:
            self._evidence_sessions.pop(permit, None)
        return self._next_from_transition(transition)
    def run_task(self, phase_id: str, step_id: str, *, retry=False, parameters=None,
                 force_poll: bool = False) -> NextAction:
        """Execute only the selected automatic operation, never its siblings."""
        definition = self._workflow_definition().step(phase_id, step_id)
        if not definition or definition.kind != StepKind.AUTO:
            raise ValueError("This task requires an automatic step; use step-action for host-assisted work")
        handler = self.handler(phase_id, step_id)
        record = self.state.get_step(phase_id, step_id)
        if parameters is not None:
            parameters = handler.parse_parameters(handler.task_parameter_role, values=parameters)
        if parameters is not None and record.execution:
            raise ValueError("An active attempt uses frozen inputs; use rerun to request a reviewed new attempt")
        if parameters is not None and self._projection().step_complete(definition):
            if not (retry and definition.effect_mode == EffectMode.READ_ONLY):
                raise ValueError("Use rerun to execute completed work with new inputs")
        complete = self._projection().step_complete(definition)
        refresh = bool(complete and record.status == "done" and retry
                       and definition.effect_mode == EffectMode.READ_ONLY)
        if complete and not refresh:
            return NextAction(kind="ran", phase=phase_id, step=step_id, message=record.note or "Already complete")
        if record.status in ("blocked", "in_flight") and not record.execution and not retry:
            return NextAction(kind="blocked", phase=phase_id, step=step_id,
                              message=(record.note or "Task is held.") + " Use --retry after resolving the cause.")
        return self._run_auto_step(
            self.workflow.phase(phase_id).raw, definition.raw, block_holds=True,
            refresh=refresh, parameters=parameters, force_poll=force_poll)
    def rerun_task(self, phase_id: str, step_id: str, *, reason, confirmed_by,
                   parameters=None, cli=False, prior_writer_stopped=False) -> TransitionResult:
        """Prepare a fresh owner-requested attempt; execution remains a separate boundary."""
        handler = self.handler(phase_id, step_id)
        role = handler.task_parameter_role
        step_def = self.workflow.step(phase_id, step_id)
        inherit_prior = bool(
            step_def and step_def.effect_mode and step_def.effect_mode.writes_external_state
        )
        previous = self.state.task_attempts.get(f"{phase_id}.{step_id}") or {}
        previous_values = (
            (previous.get("parameters") or {}).get(role.value)
            if inherit_prior
            else None
        )
        parsed = handler.parse_parameters(role, parameters, cli=cli, base=previous_values)
        values = {item.name: thaw(getattr(parsed, item.name)) for item in fields(parsed)}
        from .authority import WriteOperation
        closure_keys = {
            s.key for s in self._workflow_definition().invalidation_closure(phase_id, step_id)
        }
        broker_record = self.state.resources.get("broker_test_plan")
        broker_partial = (
            isinstance(broker_record, dict)
            and broker_record.get("status") in ("creating", "created")
        )
        resources = (
            ("broker_test_plan",)
            if (
                WriteOperation.ENSURE_BROKER_PLAN in handler.writes.operations
                or ("bug_bash.clone_plans_broker" in closure_keys and not broker_partial)
            )
            else ()
        )
        return self._transition_kernel().owner_control(
            phase_id, step_id, mode="rerun", reason=reason, confirmed_by=confirmed_by,
            parameters={role.value: values}, prior_writer_stopped=prior_writer_stopped,
            reset_resources=resources,
        )
    def complete_manually(self, phase_id: str, step_id: str, *, note, confirmed_by,
                          links=None, outputs=None, prior_writer_stopped=False) -> TransitionResult:
        return self._transition_kernel().owner_control(
            phase_id, step_id, mode="manual", reason=note, confirmed_by=confirmed_by,
            links=links, outputs=outputs, prior_writer_stopped=prior_writer_stopped,
        )

    def run_until_gate(self, max_steps: int = 500, *, pending_only=True) -> list[NextAction]:
        """Drain independent work until a settled hold, completion, or step cap.

        Step-local parallel waits retain their kind but allow another selection.
        Each handler, including effect recovery, is attempted once per
        drain. A later invocation can poll/reconcile it again.
        """
        actions = []
        attempted = {
            step.key for step in self._workflow_definition().step_by_key.values()
            if pending_only
            and (record := self.state.get_step(step.phase_id, step.id)).status != "pending"
            and (not record.execution or record.status == "blocked")
        }
        for _ in range(max_steps):
            act = self.step_once(attempted)
            actions.append(act)
            if not act.continue_drain:
                break
        return actions

    # ---- external step execution (caller holds the release transaction lock) ----
    def step_execution(self, phase_id: str, step_id: str) -> dict:
        value = self.state.get_step(phase_id, step_id).execution
        return dict(value) if isinstance(value, dict) else {}
    def authorize_outcome(
        self, intent: TransitionIntent, phase_id: str, step_id: str, *,
        execution_id: str | None = None,
    ) -> OutcomePermit:
        """Capture permission before invoking an observation, prepare, poll or refresh."""
        result = self._transition_kernel().authorize_outcome(
            intent, phase_id, step_id, execution_id=execution_id,
        )
        if isinstance(result, TransitionResult):
            raise ValueError(result.message)
        return result
    def apply_outcome(
        self, permit: OutcomePermit, outcome: AutoOutcome, *, data: dict | None = None,
    ) -> NextAction:
        outcome = require_auto_outcome(outcome)
        if data is not None and not isinstance(data, dict):
            raise TypeError("Outcome data must be a dictionary")
        self.validate_evidence_permit(permit)
        if permit.intent == TransitionIntent.RECOVER_EVIDENCE:
            raise ValueError("Evidence recovery cannot apply a lifecycle outcome")
        self.validate_outcome_application(permit, outcome, data=data)
        self.apply_evidence(permit, outcome)
        result = self._transition_kernel().apply_outcome(permit, outcome, data=data)
        if not result.changed:
            raise ValueError(result.message)
        self._evidence_sessions.pop(permit, None)
        return self._next_from_transition(result)
    def validate_outcome_application(
        self, permit: OutcomePermit, outcome: AutoOutcome, *, data: dict | None = None,
    ) -> None:
        """Check a proposed result without changing evidence, ownership or its permit."""
        rejected = self._transition_kernel().validate_outcome_application(permit, outcome, data=data)
        if rejected:
            raise ValueError(rejected.message)
    def validate_outcome_permit(self, permit: OutcomePermit) -> None:
        """Revalidate a prepared action before offering or invoking further work."""
        rejected = self._transition_kernel().validate_outcome_permit(permit)
        if rejected:
            raise ValueError(rejected.message)
    def validate_evidence_permit(self, permit: OutcomePermit) -> None:
        rejected = self._transition_kernel().validate_evidence_permit(permit)
        if rejected:
            raise ValueError(rejected.message)
    def settle_execution(
        self, phase_id: str, step_id: str, execution_id: str, outcome: AutoOutcome,
        *, data: dict | None = None,
    ) -> NextAction:
        """Settle an existing owner's receipt; this does not authorize new work."""
        result = self._transition_kernel().settle_execution(
            phase_id, step_id, execution_id, outcome, data=data,
        )
        if not result.changed:
            raise ValueError(result.message)
        return self._next_from_transition(result)
    def step_action_intent(self, phase_id: str, step_id: str) -> TransitionIntent:
        if rejected := self._transition_kernel()._invalid():
            raise ValueError(rejected.message)
        definition = self._workflow_definition().step(phase_id, step_id)
        record = self.state.get_step(phase_id, step_id)
        if definition and definition.pollable and record.status == "in_flight":
            return TransitionIntent.POLL
        if definition and definition.repeatable and self._step_complete(phase_id, step_id):
            return TransitionIntent.REFRESH
        return TransitionIntent.PREPARE
    def omit_execution(
        self, permit: OutcomePermit, reason: str, *, links: list | None = None,
    ) -> NextAction:
        result = self._transition_kernel().omit_execution(permit, reason, links=links)
        if not result.changed:
            raise ValueError(result.message)
        return self._next_from_transition(result)
    def step_action_guard(self, phase_id: str, step_id: str):
        if rejected := self._transition_kernel()._invalid():
            return Blocked(rejected.message)
        definition = self._workflow_definition().step(phase_id, step_id)
        record = self.state.get_step(phase_id, step_id)
        if definition and definition.pollable and record.status == "in_flight":
            check = self._transition_kernel().eligibility().evaluate(
                TransitionIntent.POLL, phase_id, step_id
            )
            return None if check.allowed else Blocked(check.reason)
        completed = self.completed_step_outcome(phase_id, step_id)
        if completed is not None and definition and definition.repeatable:
            check = self._transition_kernel().eligibility().evaluate(
                TransitionIntent.REFRESH, phase_id, step_id
            )
            return None if check.allowed else Blocked(check.reason)
        if completed is not None:
            return completed
        check = self._transition_kernel().eligibility().evaluate(
            TransitionIntent.PREPARE, phase_id, step_id
        )
        return None if check.allowed else Blocked(check.reason)

    @staticmethod
    def supports_step_reservation(outcome) -> bool:
        """Every non-notification outbound action requires a durable reservation."""
        return isinstance(outcome, NeedsSkill) and outcome.outbound
    def reserve_step(self, phase_id: str, step_id: str, outcome, executor: str):
        if not isinstance(outcome, NeedsSkill):
            return outcome
        eligibility = self._transition_kernel().eligibility().evaluate(
            TransitionIntent.RESERVE, phase_id, step_id
        )
        if not eligibility.allowed:
            return Blocked(eligibility.reason)
        if not self.supports_step_reservation(outcome) or outcome.record_as != step_id:
            return Blocked("Reservation requires a standard action completed through record-step.")
        result = self._transition_kernel().reserve(phase_id, step_id, executor)
        return outcome if result.changed else Blocked(result.message)
    def annotate_step(self, phase_id: str, step_id: str, *, data: dict | None = None,
                      links: list | None = None, note: str | None = None,
                      by: str | None = None) -> TransitionResult:
        return self._transition_kernel().annotate_step(
            phase_id, step_id, data=data, links=links, note=note, by=by)
    def reopen(self, phase_id: str, step_id: str, reason: str = "",
               *, force_owner: bool = False, confirmed_by=None,
               prior_writer_stopped=False) -> TransitionResult:
        if force_owner:
            return self.rerun_task(
                phase_id, step_id, reason=reason,
                confirmed_by=confirmed_by or self.state.owner_email,
                prior_writer_stopped=prior_writer_stopped,
            )
        return self._transition_kernel().reopen(
            phase_id, step_id, reason
        )
    def cancel(self, reason: str) -> TransitionResult:
        return self._transition_kernel().cancel(reason)
    def reactivate(self, reason: str) -> TransitionResult:
        return self._transition_kernel().reactivate(reason)
    def claim_notification_step(self, notification_id: str, approved_hash: str, executor: str) -> TransitionResult:
        from orchestrator import delivery

        if rejected := self._transition_kernel()._invalid():
            return rejected
        if not isinstance(self.state.notification_deliveries, dict):
            return self._transition_kernel()._reject("Notification ledger must be a mapping.")
        try:
            ledger = self.state.notification_deliveries.get(notification_id)
            item = delivery.validate_record(self, ledger)
        except ValueError as exc:
            return self._transition_kernel()._reject(str(exc))
        if delivery.is_progress_receipt(ledger):
            return self._transition_kernel()._reject("A settled notification receipt cannot be claimed.")
        reason = delivery.scope_reason(self, item["scope"])
        if reason:
            return self._transition_kernel()._reject(reason)
        return self._transition_kernel()._claim_notification_step(notification_id, approved_hash, executor)
    def release_notification_step(self, notification_id: str, execution_id: str) -> TransitionResult:
        if not isinstance(self.state.notification_deliveries, dict):
            return self._transition_kernel()._reject("Notification ledger must be a mapping.")
        try:
            return self._transition_kernel().release_notification_step(notification_id, execution_id)
        except ValueError as exc:
            return self._transition_kernel()._reject(str(exc))
    def record_notification_evidence(self, notification_id: str) -> TransitionResult:
        from orchestrator import delivery

        if not isinstance(self.state.notification_deliveries, dict):
            return self._transition_kernel()._reject("Notification ledger must be a mapping.")
        try:
            ledger = self.state.notification_deliveries.get(notification_id)
            item = delivery.validate_record(self, ledger)
        except ValueError as exc:
            return self._transition_kernel()._reject(str(exc))
        if delivery.is_progress_receipt(ledger):
            return TransitionResult("annotated", "Notification receipt is already settled.")
        reason = delivery.scope_reason(self, item["scope"], acknowledgement=True)
        completed_reasons = ("owning step complete", "release complete", "outside owning phase/window")
        if reason and reason not in completed_reasons:
            return self._transition_kernel()._reject(reason)
        scope = item["scope"]
        completed_owner = False
        if item["completion"].get("kind") == "step" and self.workflow.step(scope.get("phase"), scope.get("step")):
            record = self.state.get_step(scope["phase"], scope["step"])
            ledger = self.state.notification_deliveries[notification_id]
            attempt = ledger["attempts"][-1] if ledger["attempts"] else {}
            completed_owner = (
                record.status == "done" and not record.execution
                and record.data.get("notification_id") == notification_id
                and record.data.get("notification_execution_id") == attempt.get("id"))
        if reason and not completed_owner:
            return self._transition_kernel()._reject(reason)
        return self._transition_kernel().record_notification_evidence(notification_id)
    def external_pending_steps(self) -> list:
        return list(self.scheduling().external_pending)

    # ---- manual overrides (human-driven transitions, §7.1 constraint #5) ----
    def completed_step_outcome(self, phase_id: str, step_id: str) -> Optional[Done]:
        """Terminal steps stay terminal until explicitly reopened."""
        if not self._step_complete(phase_id, step_id):
            return None
        record = self.state.get_step(phase_id, step_id)
        return Done(note=f"Already {record.status}: {phase_id}/{step_id}; no action required.",
                    links=list(record.links or []))

    def _find_step(self, phase_id: str, step_id: str):
        workflow = self._workflow_definition()
        phase = workflow.phase(phase_id)
        return phase.raw if phase and workflow.step(phase_id, step_id) else None
    def skip_step(self, phase_id: str, step_id: str, reason: str, *,
                  confirmed_by=None, prior_writer_stopped=False) -> NextAction:
        """Mark a step skipped (counts as done for progression) without running it.
        A reason is REQUIRED (audit). For 'doesn't apply' or 'done manually outside the tool'."""
        kernel = self._transition_kernel()
        result = (kernel.owner_control(
            phase_id, step_id, mode="skip", reason=reason, confirmed_by=confirmed_by,
            prior_writer_stopped=prior_writer_stopped,
        ) if confirmed_by is not None else kernel.skip(phase_id, step_id, reason))
        return self._next_from_transition(result)
    def adopt_result(self, phase_id: str, step_id: str, **evidence):
        """Record a domain-verified owner result without invoking its original writer."""
        return self._transition_kernel().adopt_result(phase_id, step_id, **evidence)
    def complete_step(self, phase_id: str = None, step_id: str = None, note: str = "") -> NextAction:
        """Mark a reminder (human, non-gate) step done. Defaults to the step the
        conductor is currently holding on. This is how a person clears an
        'ACTION NEEDED' hold once they've actually done the task."""
        if rejected := self._transition_kernel()._invalid():
            return self._next_from_transition(rejected)
        if bool(phase_id) != bool(step_id):
            return NextAction(kind="idle", message="Provide both --phase and --step, or neither.")
        if not phase_id:
            hold = self._projection().current_hold()
            phase_id = hold.phase_id if hold else None
            step_id = hold.step_id if hold else None
        kernel = self._transition_kernel()
        check = kernel.eligibility().evaluate(TransitionIntent.COMPLETE, phase_id, step_id)
        definition = self._workflow_definition().step(phase_id, step_id)
        if (check.allowed and definition and definition.is_human_action
                and not self.state.is_done(phase_id, step_id)):
            permit = self.authorize_outcome(TransitionIntent.PREPARE, phase_id, step_id)
            with env_mod.scoped_release_profile(getattr(self.state, "profile", None)):
                outcome = self.handler(phase_id, step_id).build(
                    self.context(phase_id, step_id, permit=permit))
            if isinstance(outcome, Blocked):
                if note.strip():
                    return self._next_from_transition(
                        kernel.record_human_claim(phase_id, step_id, note, outcome.reason))
                return NextAction(kind="blocked", phase=phase_id, step=step_id,
                                  message=outcome.reason)
            if not isinstance(outcome, NeedsHuman):
                raise TypeError("Human completion requires a current confirmation prompt")
            self.apply_evidence(permit, outcome)
        return self._next_from_transition(kernel.complete(phase_id, step_id, note))
    def record_external_step(self, phase_id: str, step_id: str, status: str,
                             detail: str = "", *, execution_id: str = None,
                             refresh: bool = False, links: list | None = None,
                             data: dict | None = None) -> NextAction:
        """Record the outcome of an external step (one executed via MCP/CLI/browser,
        e.g. the CCOA lockdown check or a 2-step notification).
          * status == "pass"      -> mark the step done and let the flow continue.
          * status == "attention" -> keep it held (needs the owner) with the detail
            (e.g. a Production CCOA lockdown overlaps — the owner must shift CCD).
        Repeatable observation commands may refresh prior results explicitly;
        this never overrides a reservation or a human skip."""
        if rejected := self._transition_kernel()._invalid():
            raise ValueError(rejected.message)
        definition = self._workflow_definition().step(phase_id, step_id)
        if not definition:
            return NextAction(kind="idle", message=f"No such step: {phase_id}/{step_id}")
        if definition.is_gate:
            raise ValueError(f"record-step cannot complete a human gate: {phase_id}/{step_id}")
        execution = self.step_execution(phase_id, step_id)
        completed = self.completed_step_outcome(phase_id, step_id)
        if completed is not None and (not refresh or self.state.get_step(phase_id, step_id).status == "skipped"):
            return NextAction(kind="idle", phase=phase_id, step=step_id, message=completed.note)
        if status not in ("pass", "attention", "in_flight"):
            raise ValueError("External step result must be pass, attention, or in_flight")
        if definition.kind != StepKind.EXTERNAL:
            raise ValueError("Only external steps accept generic record-step results.")
        if definition.write_command and not execution:
            raise ValueError(
                f"{phase_id}/{step_id} requires an active {definition.write_command} reservation."
            )
        step_links = links if links is not None else self.state.get_step(phase_id, step_id).links
        outcome = (
            Done(detail, by="external", links=step_links)
            if status == "pass"
            else (
                InProgress(detail, links=step_links)
                if status == "in_flight"
                else Blocked(detail, by="external", links=step_links)
            )
        )
        if execution or execution_id:
            return self.settle_execution(phase_id, step_id, execution_id, outcome, data=data)
        permit = self.authorize_outcome(
            TransitionIntent.REFRESH if refresh else TransitionIntent.RECORD,
            phase_id, step_id,
        )
        return self.apply_outcome(permit, outcome, data=data)
    def fail_step(self, phase_id: str, step_id: str, reason: str, *,
                  tool: str | None = None) -> NextAction:
        """Fail ONLY this specific step (e.g. when a required tool/connector is missing or
        misconfigured) with an explicit reason, without halting independent or satisfied-dependency steps."""
        kernel = self._transition_kernel()
        if rejected := kernel._invalid():
            raise ValueError(rejected.message)
        definition = self._workflow_definition().step(phase_id, step_id)
        if not definition:
            raise ValueError(f"No such step: {phase_id}/{step_id}")
        if definition.is_gate:
            raise ValueError(f"Gate steps require approve or deny: {phase_id}/{step_id}")
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError("A non-empty failure reason is required.")
        if self._projection().step_complete(definition):
            raise ValueError(f"Step {phase_id}/{step_id} is already complete; reopen or rerun to re-evaluate.")
        execution = self.step_execution(phase_id, step_id)
        if execution:
            raise ValueError(
                f"Step {phase_id}/{step_id} has an active execution ({execution.get('id')}); "
                "reconcile it through its owning command or owner recovery rather than overwriting ownership."
            )
        phase_def = self.workflow.phase(phase_id)
        if not self._projection().prerequisites_met(phase_def, definition):
            missing = [k for k in self.workflow.dependency_keys(definition)
                       if not self._projection().step_complete(self.workflow.step_by_key[k])]
            raise ValueError(
                f"Cannot evaluate {phase_id}/{step_id} before its dependencies complete: {', '.join(missing)}"
            )
        clean_reason = " ".join(ln.strip() for ln in reason.strip().splitlines() if ln.strip())
        if len(clean_reason) > 420:
            clean_reason = clean_reason[:417].rstrip() + "..."
        msg = (
            f"Required tool/connector '{tool.strip()}' failed: {clean_reason}"
            if isinstance(tool, str) and tool.strip()
            else clean_reason
        )
        from .remediation import step_remediation
        data = dict(self.state.get_step(phase_id, step_id).data or {})
        if isinstance(tool, str) and tool.strip():
            data["failed_tool"] = tool.strip()
        data["remediation"] = step_remediation(
            self.state.release_id, phase_id, step_id, msg, tool=tool,
        )
        res = kernel._apply_outcome(
            phase_id, step_id, status="blocked", note=msg, by="external",
            data=data, block_holds=False,
        )
        return self._next_from_transition(res)
    def reopen_step(self, phase_id: str, step_id: str, reason: str = "",
                    *, force_owner: bool = False, confirmed_by=None,
                    prior_writer_stopped=False) -> NextAction:
        """Undo a done/skipped step so the conductor runs it again. Reason optional."""
        return self._next_from_transition(
            self.reopen(phase_id, step_id, reason, force_owner=force_owner,
                        confirmed_by=confirmed_by, prior_writer_stopped=prior_writer_stopped)
        )
    def halt(self, reason: str) -> NextAction:
        """Emergency hold — nothing advances until resume(). Reason REQUIRED (audit)."""
        return self._next_from_transition(self._transition_kernel().halt(reason))
    def annotate_halt(self, *, play_status: dict | None = None) -> TransitionResult:
        """Attach verified external rollout status (e.g. Google Play track state) to an active halt."""
        return self._transition_kernel().annotate_halt(play_status=play_status)
    def resume(self, reason: str = "") -> NextAction:
        """Clear an emergency halt. Reason optional."""
        return self._next_from_transition(self._transition_kernel().resume(reason))

    def owner_task_problem(self, definition) -> Optional[str]:
        return self._projection().owner_task_problem(definition)

    # ---- gates ----
    def approve_gate(self, comment: str = "", *, override_threshold: bool = False) -> NextAction:
        """Record approval for the current holding gate and continue."""
        return self._next_from_transition(
            self._transition_kernel().approve_gate(comment, override_threshold=override_threshold)
        )
    def deny_gate(self, comment: str = "") -> NextAction:
        return self._next_from_transition(
            self._transition_kernel().deny_gate(comment)
        )
