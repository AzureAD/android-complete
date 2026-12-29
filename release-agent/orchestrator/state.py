"""Persisted release facts. Lifecycle, frontier and holds are projections."""
from __future__ import annotations
import json
import os
import time
import uuid
from copy import deepcopy
from dataclasses import dataclass, field, asdict, fields
from datetime import datetime
from typing import Callable, ClassVar, Optional

from orchestrator.effects import execution_input_is_valid
from orchestrator import evidence_store
from orchestrator.schedule import utc_now_iso as _now


SCHEMA_VERSION = 6


@dataclass
class StepState:
    """Persisted state for a single step."""
    status: str = "pending"          # pending | running (reserved) | done | skipped | blocked | in_flight
    completed_at: Optional[str] = None
    invalidated_at: Optional[str] = None
    invalidation_reason: Optional[str] = None
    note: Optional[str] = None
    by: Optional[str] = None         # 'agent' (stub) or 'human'
    links: list = field(default_factory=list)   # [{name, url}] — durable refs (wiki page, CG alerts)
    execution: Optional[dict] = None            # active {id, owner, started_at}; cleared at terminal
    data: dict = field(default_factory=dict)    # domain evidence and checkpoints only


@dataclass
class GateDecision:
    """A recorded human decision at a gate (audit trail)."""
    step: str
    decision: str                    # approved | denied | held
    at: str
    by: str = "human"
    comment: Optional[str] = None


@dataclass
class ReleaseState:
    """The Release State Record — one per monthly release."""
    schema_version: int = SCHEMA_VERSION
    workflow_revision: Optional[dict] = None
    release_id: str = ""             # e.g. 2026-07
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    # Release owner — the engineer running this release (release metadata). The
    # push reminders email this address; resolved from the signed-in user at init.
    owner_email: Optional[str] = None
    owner_name: Optional[str] = None
    # The owner's IANA timezone (e.g. 'America/Los_Angeles'), captured at init from the
    # owner's machine. Phase due-ness + every fire_at_local are evaluated on THIS zone,
    # so a headless automation running in a UTC process still uses the owner's clock.
    timezone: Optional[str] = None
    # Code Complete Date — the anchor the phases hang off of (orchestrator's truth,
    # seeded from / written back to pipeline 3155). ccd is 'YYYY-MM-DD'.
    ccd: Optional[str] = None
    ccd_source: Optional[str] = None      # 'default' (2nd Wed) | 'override' | 'manual'
    ccd_conflict: Optional[str] = None    # a pipeline override date that DIFFERS from ccd (unresolved)
    # The calendar month the release is labeled for, e.g. 'November 2026' / 'November'.
    # Directly matches the calendar month of the elected release date (no +1 month offset).
    target_month: Optional[str] = None
    cancellation: Optional[dict] = None   # {reason, at}; independent from emergency halt
    halt: Optional[dict] = None           # {reason, at}
    release_kind: str = "monthly"         # "monthly" | "hotfix"
    targets: list = field(default_factory=lambda: ["sdk", "authenticator"])
    hotfix: Optional[dict] = None         # {"source_branch": str, "branch_date": str} when release_kind == "hotfix"
    profile: Optional[str] = None         # per-release environment profile ("test" | "prod"); None falls back to config
    # Readiness is derived from these facts and config.
    readiness_items: dict = field(default_factory=dict)   # item_id -> {status,...}
    # persisted detail
    steps: dict = field(default_factory=dict)         # "phase.step" -> StepState (as dict)
    gate_decisions: list = field(default_factory=list)
    escalation_checkpoints: dict = field(default_factory=dict)  # successfully sent alert key -> {sent_at, target}
    notification_deliveries: dict = field(default_factory=dict)  # id -> immutable descriptor, status, attempts, completion
    resources: dict = field(default_factory=dict)  # release-owned external identities; survives step reopen
    task_attempts: dict = field(default_factory=dict)  # owner requests and immutable prior-attempt snapshots
    last_owner_interaction_at: Optional[str] = None    # UTC ISO timestamp of latest owner decision/action/check-in
    drain_tracker: dict = field(default_factory=dict)  # hold signature + CTA pacing state across drain runs
    _checkpoint: ClassVar[Optional[Callable[[], None]]] = None
    # Phase-2 release-pipeline runs — the RECORD of what verification resolved, reused by
    # the RC report + gate (no re-discovery). Because a re-triggered 'Trigger RC Testing'
    # stage spawns NEW MRWP runs, these are re-resolved (newest wins) — not a fixed cache.
    # Logical in-memory schema (save externalizes ECS/Local/Auth detail to immutable
    # evidence files; load verifies/hydrates it without changing handler inputs):
    #   { checker:      {run_id, when, resolved_at},
    #     orchestrator: {run_id, versions:{Common,Msal,Broker}, parked, resolved_at},
    #     final:        {orchestrator_run_id, mrwp_run_id, resolved_at},
    #     final_auth:   {authenticator_build_id, authenticator_version, authenticator_commit,
    #                    authenticator_build_number, authenticator_resolved_at},
    #     rcs: [ {rc, ecs:{run_id,id_source,complete,ran,total,failed_stages,
    #                       yellow_stages,never_ran,tests,failed_suites,resolved_at},
    #            local:{...same...}, resolved_at} ] }
    # There is exactly ONE checker + ONE orchestrator, but MULTIPLE RC iterations (each a
    # re-trigger of RC Testing spawns a new ecs/local pair). The LATEST RC is rcs[-1] — the
    # report + gate always use it. A per-provider id change appends a new rc entry.
    pipeline_runs: dict = field(default_factory=dict)
    # Release payload versions, populated at Phase 2 (orchestrator_health) from the orchestrator
    # run tags — stored so later steps (e.g. the release announcement) reuse them instead of
    # re-discovering. Keys: common/msal/broker (version strings from Next*Version) and
    # authenticator (the release BRANCH, e.g. 'release/2026/08/22', from the AuthenticatorBranch
    # tag; the actual app version is resolved later and isn't needed here).
    versions: dict = field(default_factory=dict)

    # ---- dynamic capability projection ----
    @property
    def scope(self):
        from orchestrator.workflow_composer import ReleaseScope
        return ReleaseScope.from_release(self)

    # ---- persistence ----
    @classmethod
    def load(cls, path: str) -> "ReleaseState":
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict):
            raise ValueError("Release state must be a JSON object")
        if type(data.get("schema_version")) is not int or data.get("schema_version") != SCHEMA_VERSION:
            raise ValueError(
                f"Unsupported release-state schema {data.get('schema_version')!r}; "
                f"this version requires schema {SCHEMA_VERSION}. "
                "Older runs are not supported or automatically migrated; the file is unchanged."
            )
        known = {f.name for f in fields(cls)}
        unknown = set(data) - known
        if unknown:
            raise ValueError(
                "Unknown release-state fields: " + ", ".join(sorted(unknown))
            )
        data = evidence_store.hydrate_records(data, os.path.dirname(os.path.abspath(path)))
        obj = cls(**data)
        from orchestrator.write_review import is_hash
        obj._loaded_from_disk = True
        for name, value in (("cancellation", obj.cancellation), ("halt", obj.halt)):
            if value is not None and (
                not isinstance(value, dict)
                or not isinstance(value.get("reason"), str)
                or not isinstance(value.get("at"), str)
            ):
                raise ValueError(f"Invalid release {name} fact")
        from orchestrator import workflow_composer as _wc
        if obj.release_kind not in _wc.VALID_RELEASE_KINDS:
            raise ValueError(f"Invalid release_kind: {obj.release_kind!r}")
        if obj.profile is not None and (not isinstance(obj.profile, str) or not obj.profile.strip()):
            raise ValueError(f"Invalid release profile: {obj.profile!r}")
        if not isinstance(obj.targets, list):
            raise ValueError(f"Invalid release targets: {obj.targets!r}")
        try:
            canonical_targets = _wc.normalize_targets(obj.targets, release_kind=obj.release_kind)
        except ValueError as exc:
            raise ValueError(f"Invalid release targets: {obj.targets!r}") from exc
        if obj.targets != canonical_targets:
            raise ValueError(f"Invalid release targets: {obj.targets!r}")
        scope = obj.scope
        if scope.is_monthly:
            if obj.hotfix is not None:
                raise ValueError("Monthly releases cannot carry hotfix metadata")
        else:
            if obj.hotfix is not None and not isinstance(obj.hotfix, dict):
                raise ValueError("Invalid hotfix metadata")
            if scope.has_auth:
                hf = obj.hotfix or {}
                src_br = str(hf.get("source_branch") or "").strip().removeprefix("refs/heads/")
                if (
                    not isinstance(hf.get("source_branch"), str)
                    or not src_br
                    or not isinstance(hf.get("branch_date"), str)
                    or not hf["branch_date"].strip()
                ):
                    raise ValueError(
                        "Authenticator hotfix releases require non-empty hotfix.source_branch and hotfix.branch_date"
                    )
                if src_br == "working":
                    raise ValueError(
                        "Hotfix releases cannot cut from mainline 'working'; use a regular release targeting 'authenticator'"
                    )
        if not isinstance(obj.readiness_items, dict) or any(
            not isinstance(key, str) or not isinstance(value, dict)
            for key, value in obj.readiness_items.items()
        ):
            raise ValueError("Invalid readiness facts")
        if obj.last_owner_interaction_at is not None and not isinstance(obj.last_owner_interaction_at, str):
            raise ValueError("Invalid last_owner_interaction_at timestamp")
        if not isinstance(obj.drain_tracker, dict):
            raise ValueError("Invalid drain_tracker state")
        if not isinstance(obj.gate_decisions, list):
            raise ValueError("Invalid gate decisions")
        gate_fields = {"step", "decision", "at", "by", "comment"}
        for decision in obj.gate_decisions:
            if (
                not isinstance(decision, dict)
                or not gate_fields.issubset(decision)
                or set(decision) - gate_fields - {"invalidated_at", "invalidation_reason", "threshold_override"}
                or not isinstance(decision.get("step"), str)
                or decision.get("decision") not in ("approved", "denied")
                or not isinstance(decision.get("at"), str)
                or not isinstance(decision.get("by"), str)
                or (
                    decision.get("comment") is not None
                    and not isinstance(decision.get("comment"), str)
                )
                or (
                    "threshold_override" in decision
                    and not isinstance(decision.get("threshold_override"), bool)
                )
            ):
                raise ValueError("Invalid gate decisions")
            if any(key in decision and not isinstance(decision[key], str)
                   for key in ("invalidated_at", "invalidation_reason")):
                raise ValueError("Invalid gate invalidation history")
        if not isinstance(obj.steps, dict):
            raise ValueError("Invalid step state map")
        step_fields = {f.name for f in fields(StepState)}
        for key, raw in obj.steps.items():
            if not isinstance(key, str) or not isinstance(raw, dict) or set(raw) - step_fields:
                raise ValueError(f"Invalid step state for {key}")
            step = StepState(**raw)
            if step.status not in (
                "pending", "running", "in_flight", "blocked", "done", "skipped"
            ):
                raise ValueError(
                    f"Invalid step status for {key}: {step.status!r}"
                )
            if step.execution is not None and not isinstance(step.execution, dict):
                raise ValueError(f"Invalid step execution for {key}")
            if step.execution is not None:
                if "write_progress" in step.execution:
                    from .write_review import validate_progress
                    validate_progress(step.execution["write_progress"])
                if "approval" in step.execution:
                    from .approvals import validate_approval
                    if set(step.execution) != {"id", "owner", "started_at", "approval"}:
                        raise ValueError(f"Invalid approval execution fields for {key}")
                    validate_approval(step.execution["approval"], state=obj, key=key,
                                      status=step.status, started_at=step.execution.get("started_at"))
                review = step.execution.get("write_review")
                if "write_review" in step.execution and (
                    not isinstance(review, dict)
                    or set(review) != {"hash", "approved_by"}
                    or not is_hash(review["hash"])
                    or not isinstance(review["approved_by"], str)
                    or not review["approved_by"].strip()
                ):
                    raise ValueError(f"Invalid execution write review for {key}")
                if (
                    not isinstance(step.execution.get("id"), str)
                    or not step.execution["id"]
                    or not isinstance(step.execution.get("owner"), str)
                    or not step.execution["owner"]
                    or not isinstance(step.execution.get("started_at"), str)
                    or not step.execution["started_at"]
                    or not isinstance(step.execution.get("refresh", False), bool)
                ):
                    raise ValueError(f"Invalid step execution for {key}")
                effect_mode = step.execution.get("effect_mode")
                if effect_mode is not None and (
                    effect_mode not in ("idempotent", "transactional")
                    or step.execution.get("effect_recovery")
                    not in ("frozen", "match_current")
                    or not isinstance(step.execution.get("operation_key"), str)
                    or not step.execution["operation_key"]
                    or not isinstance(step.execution.get("effect_input"), dict)
                    or step.execution.get("owner") != "engine"
                    or not execution_input_is_valid(
                        key.split(".", 1)[-1], step.execution
                    )
                ):
                    raise ValueError(f"Invalid step effect execution for {key}")
                if step.status not in ("running", "in_flight", "blocked"):
                    raise ValueError(
                        f"Step execution for {key} is incompatible with {step.status}"
                    )
            if not isinstance(step.data, dict) or not isinstance(step.links, list):
                raise ValueError(f"Invalid step evidence for {key}")
            if "last_write_progress" in step.data:
                from .write_review import validate_progress
                validate_progress(step.data["last_write_progress"])
            if "last_approval" in step.data:
                from .approvals import validate_closed_approval
                validate_closed_approval(step.data["last_approval"])
            review = step.data.get("last_write_review")
            req_rev = {"execution_id", "hash", "approved_by", "approved_at"}
            if "last_write_review" in step.data and (
                not isinstance(review, dict)
                or not req_rev.issubset(review)
                or set(review) - req_rev - {"workflow_revision"}
                or any(not isinstance(value, str) or not value.strip() for value in review.values())
                or not is_hash(review["hash"])
            ):
                raise ValueError(f"Invalid terminal write review for {key}")
            for timestamp in (
                step.completed_at, step.invalidated_at
            ):
                if timestamp is not None and not isinstance(timestamp, str):
                    raise ValueError(f"Invalid step timestamp for {key}")
        if not isinstance(obj.notification_deliveries, dict):
            raise ValueError("Invalid notification ledger; owner recovery required")
        if not isinstance(obj.resources, dict):
            raise ValueError("Invalid resource registry; owner recovery required")
        obj.validate_task_attempts()
        if not isinstance(obj.pipeline_runs, dict) or not isinstance(obj.versions, dict):
            raise ValueError("Invalid release evidence maps")
        obj.pipeline_runs = evidence_store.hydrate(
            obj.pipeline_runs, obj.release_id, os.path.dirname(os.path.abspath(path)))
        return obj

    def save(self, path: str) -> None:
        from dataclasses import fields as _dc_fields
        path = os.path.abspath(path)
        data = {
            f.name: (
                None
                if f.name == "pipeline_runs"
                else deepcopy(getattr(self, f.name))
            )
            for f in _dc_fields(self)
            if not f.name.startswith("_")
        }
        data["pipeline_runs"] = evidence_store.externalize(
            self.pipeline_runs, self.release_id, os.path.dirname(path))
        data = evidence_store.externalize_records(data, os.path.dirname(path))
        self.updated_at = _now()
        data["updated_at"] = self.updated_at
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            delay = 0.01
            for attempt in range(6):
                try:
                    os.replace(tmp, path)
                    break
                except PermissionError:
                    if attempt == 5:
                        raise
                    time.sleep(delay)
                    delay *= 2
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass

    def checkpoint(self) -> None:
        """Persist an external-action boundary through the active CLI transaction."""
        if self._checkpoint is None:
            raise RuntimeError("External resource work requires a locked, persisted release state")
        self._checkpoint()

    # ---- step helpers ----
    @staticmethod
    def key(phase: str, step: str) -> str:
        return f"{phase}.{step}"

    def get_step(self, phase: str, step: str) -> StepState:
        raw = self.steps.get(self.key(phase, step))
        return StepState(**deepcopy(raw)) if raw else StepState()

    def set_step(self, phase: str, step: str, state: StepState) -> None:
        self.steps[self.key(phase, step)] = asdict(state)

    def record_versions(self, versions: dict) -> None:
        """Merge resolved payload versions (common/msal/broker/authenticator) into the record,
        ignoring blank values. Idempotent — safe to call on every discovery."""
        self.versions.update({k: v for k, v in (versions or {}).items() if v})

    def touch_owner_interaction(self, at: Optional[str] = None) -> None:
        """Record an interactive owner check-in/decision so idle-stall escalation resets."""
        self.last_owner_interaction_at = at or _now()

    def is_done(self, phase: str, step: str) -> bool:
        """Raw terminal fact only; workflow completion is StateProjection.step_complete."""
        return self.get_step(phase, step).status in ("done", "skipped")

    def validate_task_attempts(self) -> None:
        if not isinstance(self.task_attempts, dict):
            raise ValueError("Task attempts must be a mapping")
        for key, attempt in self.task_attempts.items():
            if (not isinstance(key, str) or not isinstance(attempt, dict)
                    or set(attempt) != {"id", "at", "by", "reason", "mode", "generation",
                                        "parameters", "history", "result"}
                    or any(not isinstance(attempt.get(field), str) or not attempt[field].strip()
                           for field in ("id", "at", "by", "reason", "generation"))
                    or attempt["mode"] not in ("rerun", "manual", "skip")
                    or not isinstance(attempt["parameters"], dict)
                    or any(not isinstance(role, str) or not isinstance(values, dict)
                           for role, values in attempt["parameters"].items())
                    or not isinstance(attempt["history"], list)
                    or any(not isinstance(item, dict) or not isinstance(item.get("step"), dict)
                           or not isinstance(item.get("notifications"), list)
                           or type(item.get("writer_stopped")) is not bool
                           or not isinstance(item.get("at"), str)
                           or any(not isinstance(item["step"].get(field), expected)
                                  for field, expected in (("data", dict), ("links", list), ("status", str)))
                           for item in attempt["history"])
                    or attempt["result"] is not None and not isinstance(attempt["result"], dict)):
                raise ValueError(f"Invalid task attempt for {key}")
            for field in ("at", "generation"):
                try:
                    datetime.fromisoformat(attempt[field].replace("Z", "+00:00"))
                except ValueError as exc:
                    raise ValueError(f"Invalid task attempt timestamp for {key}") from exc

    def owner_task_active(self, phase: str, step: str) -> bool:
        attempt = self.task_attempts.get(self.key(phase, step)) or {}
        record = self.get_step(phase, step)
        return bool(
            attempt.get("mode") == "rerun"
            and attempt.get("generation") == record.invalidated_at
            and self.owner_email
            and attempt.get("by", "").casefold() == self.owner_email.casefold()
        )
