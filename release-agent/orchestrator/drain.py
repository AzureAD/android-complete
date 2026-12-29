# Copyright (c) Microsoft Corporation. All rights reserved.
"""Unified Release Drainer, structured `drain-runs.jsonl` journal, and CTA pacing engine."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from html import escape
import hashlib
import json
import os
import re
import time as _monotonic
import uuid
from typing import Any, Optional

from orchestrator import automations as auto_plan
from orchestrator import cli_common as C
from orchestrator import delivery as D
from orchestrator import notifications as notif
from orchestrator import schedule
from orchestrator.agency_mcp import MCPCaller
from orchestrator.effects import EffectMode
from orchestrator.locking import file_lock
from orchestrator.workflow import StepKind

DRAIN_SCHEMA_VERSION = 1
DEFAULT_WINDOW_SPEC = "07:00-19:00/2h"


def journal_path(runs_root: str, release: str) -> str:
    return os.path.join(os.path.dirname(C.state_path(runs_root, release)), "drain-runs.jsonl")


def active_run_path(runs_root: str, release: str) -> str:
    return os.path.join(os.path.dirname(C.state_path(runs_root, release)), "drain-active.json")


def _read_drain_runs_with_stats(
    runs_root: str, release: str, *, limit: Optional[int] = None
) -> tuple[list[dict[str, Any]], int]:
    path = journal_path(runs_root, release)
    if not os.path.isfile(path):
        return [], 0
    records: list[dict[str, Any]] = []
    corrupted = 0
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            txt = line.strip()
            if not txt:
                continue
            try:
                obj = json.loads(txt)
            except json.JSONDecodeError:
                corrupted += 1
                continue
            if isinstance(obj, dict):
                records.append(obj)
            else:
                corrupted += 1
    if limit is not None and limit >= 0:
        return (records[-limit:] if limit > 0 else []), corrupted
    return records, corrupted


def read_drain_runs(runs_root: str, release: str, *, limit: Optional[int] = None) -> list[dict[str, Any]]:
    records, _ = _read_drain_runs_with_stats(runs_root, release, limit=limit)
    return records


def _append_drain_record(runs_root: str, release: str, record: dict[str, Any]) -> None:
    path = journal_path(runs_root, release)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with file_lock(f"{path}.lock", timeout=10.0):
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
            os.fsync(fh.fileno())


def _write_active_run(runs_root: str, release: str, data: dict[str, Any]) -> None:
    path = active_run_path(runs_root, release)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def _pop_active_run(runs_root: str, release: str) -> Optional[dict[str, Any]]:
    path = active_run_path(runs_root, release)
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        data = None
    try:
        os.unlink(path)
    except OSError:
        pass
    return data if isinstance(data, dict) else None


def _slot_datetimes_between(
    start_local: datetime,
    end_local: datetime,
    *,
    window_spec: str = DEFAULT_WINDOW_SPEC,
) -> list[datetime]:
    slots_hm = auto_plan.daily_window_slots(window_spec)
    tz = end_local.tzinfo or start_local.tzinfo
    out: list[datetime] = []
    cur_d = start_local.date() - timedelta(days=1)
    end_d = end_local.date() + timedelta(days=1)
    while cur_d <= end_d:
        for h, m in slots_hm:
            dt = datetime.combine(cur_d, time(h, m), tz)
            if start_local <= dt <= end_local:
                out.append(dt)
        cur_d += timedelta(days=1)
    return out


def compute_slot_status(
    state,
    prior_runs: list[dict[str, Any]],
    now_local: datetime,
    *,
    window_spec: str = DEFAULT_WINDOW_SPEC,
    trigger: str = "scheduled",
) -> tuple[Optional[str], list[str]]:
    """Compute `(expected_slot_iso, missed_slot_isos)` on the owner's wall clock."""
    tz = now_local.tzinfo or schedule.get_tz(state.timezone)
    slots_hm = auto_plan.daily_window_slots(window_spec)

    # Identify the slot matching `now_local` (within [-15m, +105m] of a slot start).
    expected_dt: Optional[datetime] = None
    if trigger == "scheduled":
        candidates: list[datetime] = []
        for day_offset in (-1, 0, 1):
            d = now_local.date() + timedelta(days=day_offset)
            for h, m in slots_hm:
                candidates.append(datetime.combine(d, time(h, m), tz))
        matching = [
            dt for dt in candidates
            if timedelta(minutes=-15) <= (now_local - dt) <= timedelta(minutes=105)
        ]
        if matching:
            expected_dt = min(matching, key=lambda dt: abs((now_local - dt).total_seconds()))

    scheduled_runs = [r for r in prior_runs if r.get("trigger") == "scheduled"]
    covered_instants: list[datetime] = []
    for r in scheduled_runs:
        for field_name in ("expected_slot", "started_at"):
            dt = schedule.parse_iso_utc(r.get(field_name))
            if dt is not None:
                covered_instants.append(dt.astimezone(tz) if tz else dt)

    if scheduled_runs:
        last_dt = schedule.parse_iso_utc(
            scheduled_runs[-1].get("started_at") or scheduled_runs[-1].get("finished_at")
        )
        anchor_local = last_dt.astimezone(tz) if (last_dt and tz) else now_local
    else:
        created_dt = schedule.parse_iso_utc(getattr(state, "created_at", None))
        anchor_local = created_dt.astimezone(tz) if (created_dt and tz) else now_local

    upper_bound = (expected_dt - timedelta(minutes=20)) if expected_dt else (now_local - timedelta(minutes=20))
    lower_bound = anchor_local + timedelta(minutes=20)
    if upper_bound < lower_bound:
        return (expected_dt.isoformat() if expected_dt else None), []

    missed: list[str] = []
    for slot_dt in _slot_datetimes_between(lower_bound, upper_bound, window_spec=window_spec):
        if any(abs((seen - slot_dt).total_seconds()) <= 45 * 60 for seen in covered_instants):
            continue
        missed.append(slot_dt.isoformat())
    return (expected_dt.isoformat() if expected_dt else None), missed


def _status_map(orch) -> dict[str, tuple[str, str]]:
    """Map every readiness item + workflow step to `(status, note)` for transition diffing."""
    out: dict[str, tuple[str, str]] = {}
    for item_id, rec in (orch.state.readiness_items or {}).items():
        if isinstance(rec, dict):
            out[f"readiness.{item_id}"] = (str(rec.get("status") or "pending"), str(rec.get("message") or ""))
    for phase in orch.workflow.phases:
        for step in phase.steps:
            rec = orch.state.get_step(phase.id, step.id)
            out[step.key] = (rec.status, rec.note or "")
    return out


def _step_friendly_names(orch) -> dict[str, str]:
    """Map `<phase>.<step>` and `readiness.<id>` keys to human-friendly titles."""
    names: dict[str, str] = {}
    chk = orch.gate.checklist()
    for it in chk.get("items", []):
        names[f"readiness.{it['id']}"] = it.get("label") or it.get("text") or it["id"]
    for phase in orch.workflow.phases:
        for step in phase.steps:
            names[step.key] = step.name
    return names


def capture_snapshot(orch) -> dict[str, Any]:
    selection = orch.scheduling()
    frontier = selection.frontier
    included_steps = list(selection.steps)
    done = sum(1 for item in included_steps if item.complete)
    total = len(included_steps)
    if not orch.gate.signed:
        chk = orch.gate.checklist()
        r_items = chk.get("items", [])
        active_steps = [
            f"readiness.{it['id']}"
            for it in r_items
            if not it.get("satisfied")
        ]
        phase_id: Optional[str] = "readiness"
        phase_name = "Entry Gate (Readiness)"
        phase_done = sum(1 for it in r_items if it.get("satisfied"))
        phase_total = len(r_items)
        phase_steps = [
            {
                "step": f"readiness.{it['id']}",
                "name": it.get("label") or it.get("text") or it["id"],
                "status": (
                    "done" if it.get("satisfied")
                    else "blocked" if it.get("status") in ("fail", "unable", "needs_input")
                    else "human_input" if it.get("verify") != "auto"
                    else "pending"
                ),
            }
            for it in r_items
        ]
    elif frontier is not None:
        f_steps = [
            item for item in selection.steps
            if item.definition.phase_id == frontier.id
        ]
        active_steps = [
            item.definition.key
            for item in f_steps
            if not item.complete and item.prerequisites_met
        ]
        phase_id = frontier.id
        phase_name = frontier.name
        phase_done = sum(1 for item in f_steps if item.complete)
        phase_total = len(f_steps)
        phase_steps = []
        for item in f_steps:
            step_def = item.definition
            rec = orch.state.get_step(step_def.phase_id, step_def.id)
            if item.complete:
                st_label = "skipped" if rec.status == "skipped" else "done"
            elif rec.status == "blocked":
                st_label = "blocked"
            elif rec.status == "in_flight":
                st_label = "in_flight"
            elif item.prerequisites_met and not item.time_ready:
                st_label = "scheduled"
            elif item.prerequisites_met and (
                step_def.is_gate
                or step_def.is_human_action
                or (step_def.kind == StepKind.EXTERNAL and step_def.requires_approval)
            ):
                st_label = "human_input"
            else:
                st_label = "pending"
            phase_steps.append({
                "step": step_def.key,
                "name": step_def.name,
                "status": st_label,
            })
    else:
        active_steps = []
        phase_id = None
        phase_name = "Complete"
        phase_done = total
        phase_total = total
        phase_steps = []
    return {
        "lifecycle": selection.status,
        "phase": phase_id,
        "phase_name": phase_name,
        "phase_done": phase_done,
        "phase_total": phase_total,
        "phase_steps": phase_steps,
        "active_steps": active_steps,
        "done": done,
        "total": total,
    }


def _diff_executed_steps(
    before: dict[str, tuple[str, str]],
    after: dict[str, tuple[str, str]],
    names: Optional[dict[str, str]] = None,
) -> list[dict[str, str]]:
    changed: list[dict[str, str]] = []
    name_map = names or {}
    for key, (after_status, after_note) in after.items():
        if after_status == "pending":
            # Downstream invalidation cascades update `note` on untouched `pending` future steps;
            # never record `to_status == "pending"` as an executed step in `drain-runs.jsonl`.
            continue
        before_status, before_note = before.get(key, ("pending", ""))
        if (before_status, before_note) != (after_status, after_note):
            changed.append({
                "step": key,
                "name": name_map.get(key) or key,
                "from_status": before_status,
                "to_status": after_status,
                "note": after_note,
            })
    return changed


def _collect_pending_host_work(
    orch,
    *,
    runs_root: Optional[str] = None,
    config_path: Optional[str] = None,
    deliver: bool = False,
) -> list[dict[str, Any]]:
    """Return `requires_approval: false` external/MCP host tasks remaining in this drain turn.

    Includes:
      1. Readiness external auto-checks (`ccd_confirmed`).
      2. Non-approval external phase steps (`preflight.lockdown`, `ccd.localization`).
      3. Automatic pre-CTA AI failure diagnoses (`scope: "ai_diagnosis"`) for newly blocked
         pipeline/telemetry steps or `<100%` RC test failures — ordered BEFORE CTA finalize
         so CTA Email notifications include the AI root-cause & action brief.
    """
    if orch.state.halt or orch.state.cancellation:
        return []
    if not orch.gate.signed:
        chk = orch.gate.checklist()
        pending = (chk.get("dispatch") or {}).get("pending_auto_checks") or []
        return [
            {
                "scope": "readiness",
                "step": f"readiness.{item['id']}",
                "id": item["id"],
                "name": item["id"],
                "source": item.get("source"),
                "verifier": item.get("verifier"),
                "probe": item.get("probe"),
                "identity_probe": item.get("identity_probe"),
                "instructions": item.get("instructions"),
                "requires_approval": False,
                "command": item.get("record_command"),
                "input_command": item.get("input_command"),
            }
            for item in pending
            if item.get("source") == "external"
        ]
    rep = orch.status_report()
    pending_work = (rep.get("work_dispatch") or {}).get("pending_work") or []
    out: list[dict[str, Any]] = [
        {
            "scope": "phase",
            "step": item.get("key") or f"{item.get('phase')}.{item.get('step')}",
            "phase": item.get("phase"),
            "step_id": item.get("step"),
            "name": item.get("name") or item.get("step"),
            "requires_approval": False,
            "command": item.get("command"),
        }
        for item in pending_work
        if not item.get("requires_approval") and not item.get("outbound_notification")
    ]

    if deliver and runs_root and config_path:
        from orchestrator import diagnosis as DIAG
        out.extend(DIAG.pending_diagnosis_targets(orch, runs_root, config_path))
        out.extend(_pending_bake_ai_targets(orch))

    # Queue any remaining `requires_approval: false` two-stage gather notifications (`notify_native_auth`,
    # `bugbash_updates`) only if Python auto-resolution could not complete them inside `_drain_python_loop`.
    for item in pending_work:
        if item.get("requires_approval") or not item.get("outbound_notification"):
            continue
        phase_id = item.get("phase")
        step_id = item.get("step")
        step_def = orch.workflow.step(phase_id, step_id) if (phase_id and step_id) else None
        if step_def is None:
            continue
        if deliver:
            out.append({
                "scope": "phase",
                "step": step_def.key,
                "phase": phase_id,
                "step_id": step_id,
                "name": step_def.name,
                "requires_approval": False,
                "command": (
                    f"python -m orchestrator.cli --scheduled deliver-step --release {orch.state.release_id} "
                    f"--phase {phase_id} --step {step_id} --json"
                ),
            })
    return out


def _waiting_minutes(since_iso: Optional[str], now_utc: datetime) -> Optional[int]:
    parsed = schedule.parse_iso_utc(since_iso)
    if parsed is None:
        return None
    return max(0, int((now_utc - parsed.astimezone(timezone.utc)).total_seconds() // 60))


def classify_waiting(
    orch,
    now_utc: datetime,
    *,
    runs_root: Optional[str] = None,
    config_path: Optional[str] = None,
) -> dict[str, Any]:
    """Classify all currently eligible waiting items into `blocked`, `human_input`, `in_flight`, `unavailable`."""
    items: list[dict[str, Any]] = []
    selection = orch.scheduling()

    if selection.status in ("complete", "cancelled"):
        return {
            "blocked_count": 0,
            "human_input_count": 0,
            "in_flight_count": 0,
            "unavailable_count": 0,
            "items": [],
        }

    if not orch.gate.signed:
        chk = orch.gate.checklist()
        for it in chk.get("items", []):
            if it.get("satisfied"):
                continue
            raw_rec = (orch.state.readiness_items or {}).get(it["id"]) or {}
            since = raw_rec.get("at") or orch.state.created_at
            status = it.get("status")
            label = it.get("label") or it.get("text") or it["id"]
            links = list(it.get("links") or [])
            if it.get("verify") == "auto":
                if status in ("fail", "blocked", "needs_input", "unable"):
                    items.append({
                        "step": f"readiness.{it['id']}",
                        "name": label,
                        "category": "blocked",
                        "reason": it.get("message") or f"Readiness check '{it['id']}' ({status}) needs owner attention.",
                        "waiting_since": since,
                        "waiting_minutes": _waiting_minutes(since, now_utc),
                        "available_at": None,
                        "links": links,
                    })
            else:
                is_declined = status == "unable"
                items.append({
                    "step": f"readiness.{it['id']}",
                    "name": label,
                    "category": "blocked" if is_declined else "human_input",
                    "reason": (
                        f"Declined by owner: {it.get('message') or 'blocked'}"
                        if is_declined
                        else (it.get("message") or "Awaiting release owner readiness attestation.")
                    ),
                    "waiting_since": since,
                    "waiting_minutes": _waiting_minutes(since, now_utc),
                    "available_at": None,
                    "links": links,
                })
    elif selection.frontier is not None:
        frontier = selection.frontier
        f_ready = selection.phase(frontier.id)
        if not f_ready.due:
            first_step = frontier.steps[0]
            items.append({
                "step": first_step.key,
                "name": f"{frontier.name} ({first_step.name})",
                "category": "unavailable",
                "reason": f_ready.unavailable_reason or f"Not available before {f_ready.available_at}",
                "waiting_since": orch.state.updated_at,
                "waiting_minutes": _waiting_minutes(orch.state.updated_at, now_utc),
                "available_at": f_ready.available_at,
                "links": [],
            })
        else:
            for s_ready in selection.steps:
                step = s_ready.definition
                if step.phase_id != frontier.id or s_ready.complete or not s_ready.prerequisites_met:
                    continue
                rec = orch.state.get_step(step.phase_id, step.id)
                links = list(rec.links or [])
                since = rec.completed_at or (rec.execution or {}).get("started_at") or orch.state.updated_at
                gate_denied = bool(
                    step.is_gate
                    and (orch._projection().latest_gate_decision(step) or {}).get("decision") == "denied"
                )
                if rec.status == "blocked" or gate_denied:
                    reason = rec.note or (
                        (orch._projection().latest_gate_decision(step) or {}).get("comment")
                        if gate_denied else "Step is blocked and requires owner attention."
                    )
                    diag = None
                    if runs_root and config_path and rec.status == "blocked":
                        from orchestrator import diagnosis as DIAG
                        diag = DIAG.effective_diagnosis_for_step(
                            orch, runs_root, config_path, step.phase_id, step.id, fetch_live_logs=False
                        )
                    bake_alert = _extract_bake_alert(step, rec)
                    items.append({
                        "step": step.key,
                        "name": step.name,
                        "category": "blocked",
                        "reason": reason,
                        "waiting_since": since,
                        "waiting_minutes": _waiting_minutes(since, now_utc),
                        "available_at": None,
                        "links": links,
                        **({"diagnosis": diag} if diag else {}),
                        **({"bake_alert": bake_alert} if bake_alert else {}),
                    })
                elif not s_ready.time_ready:
                    items.append({
                        "step": step.key,
                        "name": step.name,
                        "category": "unavailable",
                        "reason": s_ready.unavailable_reason or f"Scheduled for {s_ready.available_at}",
                        "waiting_since": since,
                        "waiting_minutes": _waiting_minutes(since, now_utc),
                        "available_at": s_ready.available_at,
                        "links": links,
                    })
                elif rec.status == "in_flight":
                    bake_alert = _extract_bake_alert(step, rec)
                    wait_min = _waiting_minutes(since, now_utc)
                    stall_info = detect_in_flight_stall(step.key, rec, now_utc, waiting_minutes=wait_min)
                    items.append({
                        "step": step.key,
                        "name": step.name,
                        "category": "in_flight",
                        "reason": rec.note or "Async pipeline/operation is still running.",
                        "waiting_since": since,
                        "waiting_minutes": wait_min,
                        "available_at": None,
                        "links": links,
                        **({"bake_alert": bake_alert} if bake_alert else {}),
                        **({"stall_info": stall_info} if stall_info else {}),
                    })
                elif step.is_gate or step.is_human_action or (step.kind == StepKind.EXTERNAL and step.requires_approval):
                    default_reason = (
                        "Awaiting release owner approval decision."
                        if step.is_gate
                        else "Awaiting release owner confirmation/input."
                    )
                    diag = None
                    if runs_root and config_path and step.key == "build_verify.rc_report_gate":
                        from orchestrator import diagnosis as DIAG
                        diag = DIAG.effective_diagnosis_for_step(
                            orch, runs_root, config_path, step.phase_id, step.id, fetch_live_logs=False
                        )
                    items.append({
                        "step": step.key,
                        "name": step.name,
                        "category": "human_input",
                        "reason": rec.note or default_reason,
                        "waiting_since": since,
                        "waiting_minutes": _waiting_minutes(since, now_utc),
                        "available_at": None,
                        "links": links,
                        **({"diagnosis": diag} if diag else {}),
                    })

    return {
        "blocked_count": sum(1 for i in items if i["category"] == "blocked"),
        "human_input_count": sum(1 for i in items if i["category"] == "human_input"),
        "in_flight_count": sum(1 for i in items if i["category"] == "in_flight"),
        "unavailable_count": sum(1 for i in items if i["category"] == "unavailable"),
        "items": items,
    }


def detect_external_cutoff(orch) -> Optional[str]:
    """Check true external calendar cutoffs only (never rigid per-phase target dates)."""
    selection = orch.scheduling()
    frontier_id = selection.frontier.id if selection.frontier else None
    ccd_date = schedule.parse_date(orch.state.ccd)
    if ccd_date is not None:
        if (not orch.gate.signed or frontier_id == "preflight") and (
            orch.as_of >= schedule.previous_business_day(ccd_date)
        ):
            return f"Code Complete Day ({ccd_date.isoformat()})"
        if frontier_id == "ccd" and (
            orch.as_of > ccd_date
            or (orch.as_of == ccd_date and orch.now_local.hour >= 15)
        ):
            return f"CCD 11:00 PM branch cut ({ccd_date.isoformat()} 23:00)"

    rollout_phase = selection.find_phase("rollout_start")
    rollout_done = rollout_phase.complete if rollout_phase else True
    if not rollout_done:
        lockdown_data = orch.state.get_step("preflight", "lockdown").data or {}
        candidates: list[date] = []
        for key in ("next_freeze_start", "freeze_start"):
            d = schedule.parse_date(lockdown_data.get(key))
            if d is not None:
                candidates.append(d)
        for coll_key in ("overlaps", "windows", "upcoming_windows"):
            for entry in lockdown_data.get(coll_key) or ():
                if isinstance(entry, dict):
                    d = schedule.parse_date(entry.get("start") or entry.get("start_date"))
                    if d is not None:
                        candidates.append(d)
        for freeze_d in sorted(set(candidates)):
            bdays = schedule.business_days_until(orch.as_of, freeze_d)
            if 0 <= bdays <= 2:
                return f"Upcoming CCOA freeze ({freeze_d.isoformat()})"
    return None


def _extract_bake_alert(step, rec) -> Optional[dict[str, Any]]:
    """Return structured Phase-6 bake anomaly/degraded alert payload when present on a `monitor.bake_*` step."""
    if step.phase_id != "monitor" or not step.id.startswith("bake_"):
        return None
    data = rec.data if isinstance(rec.data, dict) else None
    if not data or not data.get("checked_at"):
        return None
    anomalies = [a for a in (data.get("anomalies") or ()) if isinstance(a, dict)]
    degraded = [d for d in (data.get("degraded") or ()) if isinstance(d, dict)]
    if not anomalies and not degraded:
        return None
    alert_sig = str(data.get("alert_signature") or "").strip()
    if not alert_sig:
        sig_payload = {
            "anomalies": sorted(str(a.get("code") or a.get("title") or "") for a in anomalies),
            "degraded": sorted(str(d.get("key") or d.get("source") or "") for d in degraded),
        }
        alert_sig = "sha256:" + hashlib.sha256(
            json.dumps(sig_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:16]
    return {
        "step_id": step.id,
        "stage_name": str(data.get("stage_name") or step.name),
        "app_version": str(data.get("app_version") or "TBD"),
        "elapsed_business_days": data.get("elapsed_business_days"),
        "required_business_days": data.get("required_business_days"),
        "verdict": str(data.get("verdict") or ("anomaly" if anomalies else "degraded")),
        "alert_signature": alert_sig,
        "anomalies": anomalies,
        "degraded": degraded,
        "ai_triage": data.get("ai_triage") if isinstance(data.get("ai_triage"), dict) else None,
    }


def _is_long_running_in_flight(step_key: str) -> bool:
    if not isinstance(step_key, str) or "." not in step_key:
        return False
    import steps as steps_pkg
    phase_id, _, step_id = step_key.partition(".")
    mod = steps_pkg.get_step(phase_id, step_id)
    return bool(mod is not None and getattr(mod, "LONG_RUNNING_IN_FLIGHT", False))


PIPELINE_WARN_MINUTES = 120
PIPELINE_STUCK_MINUTES = 240
PIPELINE_NORMAL_WINDOW = "~60–90m"


def _in_flight_thresholds(step_key: str) -> tuple[int, int, str]:
    """Return `(warn_minutes, stuck_minutes, normal_window_label)` for an in-flight step.

    Resolution order:
      1. Step module's `PIPELINE` key -> `config/coordinates.yaml` `pipelines.<key>` timing
      2. Optional step-module overrides (`IN_FLIGHT_WARN_MINUTES`, `IN_FLIGHT_STUCK_MINUTES`,
         `IN_FLIGHT_NORMAL_WINDOW`)
      3. Fallback defaults (`PIPELINE_WARN_MINUTES`, `PIPELINE_STUCK_MINUTES`, `PIPELINE_NORMAL_WINDOW`)
         for non-pipeline in-flight steps.
    """
    warn_min = PIPELINE_WARN_MINUTES
    stuck_min = PIPELINE_STUCK_MINUTES
    normal_window = PIPELINE_NORMAL_WINDOW
    if isinstance(step_key, str) and "." in step_key:
        import steps as steps_pkg
        phase_id, _, step_id = step_key.partition(".")
        mod = steps_pkg.get_step(phase_id, step_id)
        if mod is not None:
            pipe_key = getattr(mod, "PIPELINE", None)
            if isinstance(pipe_key, str) and pipe_key.strip():
                from tools.coordinates import coords
                timing = coords.pipeline_timing(pipe_key.strip())
                warn_min = timing["warn_minutes"]
                stuck_min = timing["stuck_minutes"]
                normal_window = timing["normal_window"]
            mod_warn = getattr(mod, "IN_FLIGHT_WARN_MINUTES", None)
            mod_stuck = getattr(mod, "IN_FLIGHT_STUCK_MINUTES", None)
            mod_window = getattr(mod, "IN_FLIGHT_NORMAL_WINDOW", None)
            if isinstance(mod_warn, (int, float)) and mod_warn > 0:
                warn_min = int(mod_warn)
            if isinstance(mod_stuck, (int, float)) and mod_stuck > 0:
                stuck_min = int(mod_stuck)
            if isinstance(mod_window, str) and mod_window.strip():
                normal_window = mod_window.strip()
    return warn_min, stuck_min, normal_window


def detect_in_flight_stall(
    step_key: str,
    rec,
    now_utc: datetime,
    *,
    waiting_minutes: Optional[int] = None,
) -> Optional[dict[str, Any]]:
    """Detect whether an `in_flight` non-bake step is stuck or running abnormally long.

    Shared by both `drain.py` (Owner CTA alerts) and `board_view.py` (Release Console UI)
    so emails and on-screen warnings always stay in lockstep:
      - Stuck ADO Checkpoint/Approval (`pipeline_health.stuck_checkpoints`) -> immediate `stuck`
      - Elapsed >= stuck threshold (default 240m / 4h, overridable per step) -> `stuck`
      - Already-failed job inside running build (`pipeline_health.failed_jobs`) -> `warning`
      - Elapsed >= warn threshold (default 120m / 2h, overridable per step) -> `warning`
    """
    if rec is None or getattr(rec, "status", None) != "in_flight":
        return None
    if _is_long_running_in_flight(step_key):
        return None

    warn_min, stuck_min, normal_window = _in_flight_thresholds(step_key)
    data = rec.data if isinstance(getattr(rec, "data", None), dict) else {}
    since = data.get("in_flight_since") or getattr(rec, "started_at", None)
    wait_min = (
        int(waiting_minutes)
        if waiting_minutes is not None
        else (_waiting_minutes(since, now_utc) if since else 0)
    )
    p_health = data.get("pipeline_health") if isinstance(data.get("pipeline_health"), dict) else {}
    stuck_cps = [c for c in (p_health.get("stuck_checkpoints") or ()) if isinstance(c, dict)]
    failed_jobs = [j for j in (p_health.get("failed_jobs") or ()) if isinstance(j, dict)]
    active_jobs = [str(j) for j in (p_health.get("active_jobs") or ()) if j]

    severity: Optional[str] = None
    reasons: list[str] = []
    headline = ""

    if stuck_cps:
        severity = "stuck"
        cp_txt = ", ".join(
            f"{c.get('name', 'Checkpoint')} ({_format_duration_minutes(c.get('waiting_minutes'))})"
            for c in stuck_cps[:3]
        )
        headline = f"Pipeline appears stuck on ADO check: {stuck_cps[0].get('name', 'Checkpoint')}"
        reasons.append(f"Waiting on ADO checkpoint(s): {cp_txt}. Open the build in Azure DevOps to approve or unblock the check.")

    if failed_jobs:
        if severity is None:
            severity = "warning"
        fj_txt = ", ".join(str(j.get("name") or "job") for j in failed_jobs[:3])
        if not headline:
            headline = f"Job already failed inside running pipeline ({failed_jobs[0].get('name', 'job')})"
        reasons.append(
            f"Job(s) already failed while the pipeline is still running: {fj_txt}. "
            "The run will end as failed unless you retry the failed job(s) in Azure DevOps."
        )

    if wait_min >= stuck_min:
        severity = "stuck"
        dur_txt = _format_duration_minutes(wait_min)
        stuck_txt = _format_duration_minutes(stuck_min)
        if not headline:
            headline = f"Pipeline appears stuck — waiting {dur_txt} ({stuck_txt}+ stall threshold)"
        reasons.append(
            f"This pipeline step has been waiting for {dur_txt} (normal build time is {normal_window}). "
            "Check Azure DevOps for pending approvals, agent pool queues, or hung tasks."
        )
    elif wait_min >= warn_min:
        if severity is None:
            severity = "warning"
        dur_txt = _format_duration_minutes(wait_min)
        if not headline:
            headline = f"Pipeline running longer than normal ({dur_txt})"
        reasons.append(
            f"Waiting for {dur_txt} (normal build time is {normal_window}). Inspect the build timeline in Azure DevOps to confirm it is making progress."
        )

    if severity is None:
        return None

    return {
        "severity": severity,
        "waiting_minutes": wait_min,
        "waiting_display": _format_duration_minutes(wait_min),
        "headline": headline,
        "detail": " ".join(reasons),
        "stuck_checkpoints": stuck_cps,
        "failed_jobs": failed_jobs,
        "active_jobs": active_jobs,
        "build_id": p_health.get("build_id"),
        "checked_at": p_health.get("checked_at"),
    }


def _actionable_waiting_items(waiting: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in waiting.get("items") or []:
        if item["category"] in ("blocked", "human_input"):
            out.append(item)
        elif item["category"] == "in_flight" and item.get("bake_alert"):
            out.append({
                **item,
                "category": "bake_alert",
            })
        elif item["category"] == "in_flight" and isinstance(item.get("stall_info"), dict) and (
            item["stall_info"].get("severity") == "stuck"
            or bool(item["stall_info"].get("failed_jobs"))
        ):
            si = item["stall_info"]
            out.append({
                **item,
                "category": "blocked",
                "reason": f"{si.get('headline')}: {si.get('detail') or item.get('reason')}",
            })
        elif (
            item["category"] == "in_flight"
            and not _is_long_running_in_flight(item.get("step", ""))
            and (item.get("waiting_minutes") or 0) >= _in_flight_thresholds(item.get("step", ""))[1]
        ):
            _, stuck_min, _ = _in_flight_thresholds(item.get("step", ""))
            out.append({
                **item,
                "category": "blocked",
                "reason": (
                    f"In-flight for {item['waiting_minutes']}m "
                    f"({_format_duration_minutes(stuck_min)}+ stall threshold): {item['reason']}"
                ),
            })
    return out


def _hold_signature(actionable: list[dict[str, Any]]) -> str:
    canonical = sorted(
        (
            item["step"],
            item["category"],
            str((item.get("bake_alert") or {}).get("alert_signature") or ""),
        )
        for item in actionable
    )
    digest = hashlib.sha256(
        json.dumps(canonical, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()
    return f"sha256:{digest}"


def _format_duration_minutes(minutes: Optional[int]) -> str:
    if minutes is None or minutes < 1:
        return "just now"
    if minutes < 60:
        return f"{minutes}m"
    hours, rem = divmod(minutes, 60)
    return f"{hours}h {rem}m" if rem else f"{hours}h"


_TSG_INLINE_RE = re.compile(r"Recovery TSG:\s*(https?://\S+)", re.IGNORECASE)
_ESC_INLINE_RE = re.compile(r"escalate:\s*(https?://\S+)", re.IGNORECASE)
_NEVER_RAN_LIST_RE = re.compile(
    r"(\d+\s+stage\(s\)\s+never\s+ran\s*\([^)]*\)):\s*[^.]+\.(?:\s*A stage that never ran means the pipeline aborted partway\.)?",
    re.IGNORECASE,
)


def _compact_blocked_item_for_cta(item: dict[str, Any]) -> tuple[str, list[dict[str, str]]]:
    """Strip redundant boilerplate / 15-stage walls of text and extract clean TSG/Escalate links."""
    raw = str(item.get("reason") or "").strip()
    links = [dict(lnk) for lnk in (item.get("links") or []) if lnk.get("name") and lnk.get("url")]
    existing_urls = {lnk["url"] for lnk in links}

    m_tsg = _TSG_INLINE_RE.search(raw)
    if m_tsg:
        tsg_url = m_tsg.group(1).rstrip(".,)")
        if tsg_url not in existing_urls:
            links.append({"name": "Recovery TSG", "url": tsg_url})
            existing_urls.add(tsg_url)
    m_esc = _ESC_INLINE_RE.search(raw)
    if m_esc:
        esc_url = m_esc.group(1).rstrip(".,)")
        if esc_url not in existing_urls:
            links.append({"name": "Escalate (Teams)", "url": esc_url})
            existing_urls.add(esc_url)

    # Strip the generic `UNBLOCK_HELP` tail (`→ Each failed stage's output describes...`)
    lead = raw.split("\n→")[0].split("→ Each failed stage")[0].strip()
    if item.get("diagnosis"):
        # When a rich Root-Cause Triage card follows right below, condense any 15-stage skipped list
        # to a crisp 1-line summary so we never dump a redundant wall of stage names above the triage.
        lead = _NEVER_RAN_LIST_RE.sub(r"\1 — pipeline aborted partway.", lead)
    return lead, links


def render_cta_messages(
    state,
    snapshot: dict[str, Any],
    executed_steps: list[dict[str, str]],
    actionable: list[dict[str, Any]],
    risk: dict[str, Any],
) -> tuple[str, str, str]:
    """Return `(subject, cta_markdown, email_html)` for a Release Drainer Call-to-Action.

    Uses phase-scoped progress (`3 of 4 phase steps complete` + current-phase checklist)
    and human-friendly step names everywhere (never raw `<phase>.<step>` IDs).
    """
    level = risk["level"]
    badge_map = {
        "cutoff_at_risk": "🔴 Cutoff At Risk",
        "stalled": "🔴 Stalled — Needs Owner",
        "attention": "🟡 Waiting 1d+ — Needs Attention",
        "normal": "🔵 Action Needed",
    }
    badge = badge_map.get(level, "🔵 Action Needed")
    phase_label = snapshot.get("phase_name") or snapshot.get("phase") or "Release"
    p_done = snapshot.get("phase_done", snapshot.get("done", 0))
    p_total = snapshot.get("phase_total", snapshot.get("total", 0))
    phase_progress = f"{p_done} of {p_total} phase steps complete"
    # Keep the subject stable per release + phase (without volatile step counters) so Outlook
    # groups owner alerts and rollout anomalies into a single thread.
    subject = f"[{badge}] Release {state.release_id} — {phase_label}"

    blocked_items = [i for i in actionable if i["category"] == "blocked"]
    human_items = [i for i in actionable if i["category"] == "human_input"]
    bake_alert_items = [i for i in actionable if i.get("bake_alert")]
    completed_this_run = [
        s for s in executed_steps
        if s.get("to_status") in ("done", "skipped", "pass", "attested")
    ]
    phase_steps = snapshot.get("phase_steps") or []

    status_icon_map = {
        "done": ("✅", "Done"),
        "skipped": ("⏭️", "Skipped"),
        "blocked": ("⛔", "Blocked"),
        "human_input": ("👤", "Needs your input"),
        "in_flight": ("⏳", "Running"),
        "scheduled": ("📅", "Scheduled"),
        "pending": ("⬜", "Pending"),
    }

    md_lines = [
        f"**{badge} · Android Release {state.release_id}**",
        f"Current Phase: **{phase_label}** (**{phase_progress}**)",
    ]
    if risk.get("external_cutoff"):
        md_lines.append(f"⚠️ **External cutoff:** {risk['external_cutoff']}")
    elif risk.get("unattended_business_hours", 0) >= 8:
        md_lines.append(
            f"⏱️ **Unattended business time:** {risk['unattended_business_hours']:.1f}h without owner progress"
        )

    if bake_alert_items:
        for item in bake_alert_items:
            ba = item["bake_alert"]
            anomalies = ba.get("anomalies") or []
            degraded = ba.get("degraded") or []
            stage_name = ba.get("stage_name") or item.get("name") or item["step"]
            app_ver = ba.get("app_version") or "TBD"
            elapsed = ba.get("elapsed_business_days")
            req_days = ba.get("required_business_days")
            state_lbl = "Blocked at Day 2" if item["category"] == "blocked" else "Baking (In Progress)"
            if anomalies:
                md_lines.append(
                    f"\n🚨 **Rollout Anomalies Detected — {stage_name} (`{app_ver}`, bake {elapsed}/{req_days} biz day(s), {state_lbl}):**"
                )
                for a in anomalies:
                    src = str(a.get("source") or "signal").upper()
                    title = str(a.get("title") or a.get("code") or "Anomaly")
                    detail = str(a.get("detail") or "")
                    url = str(a.get("url") or "")
                    link_md = f" — [Open]({url})" if url.startswith("http") else ""
                    md_lines.append(f"- **[{src}] {title}:** {detail}{link_md}")
            if degraded:
                md_lines.append(
                    f"\n🔌 **Degraded Monitoring Signals — {stage_name} (`{app_ver}`, bake {elapsed}/{req_days} biz day(s)):**"
                )
                for d in degraded:
                    src = str(d.get("source") or "signal").upper()
                    detail = str(d.get("detail") or "Unavailable")
                    hint = f" — _{d['hint']}_" if d.get("hint") else ""
                    md_lines.append(f"- **[{src}]** {detail}{hint}")
            ai_triage = ba.get("ai_triage")
            if isinstance(ai_triage, dict) and ai_triage.get("source") not in (None, "ai_unavailable") and ai_triage.get("summary"):
                md_lines.append(
                    f"  - ✨ **AI Causal Triage ({str(ai_triage.get('verdict') or 'WATCH').upper()}):** {ai_triage['summary']}"
                )

    if completed_this_run:
        done_names = ", ".join(f"**{s.get('name') or s['step']}**" for s in completed_this_run[:6])
        md_lines.append(f"\n✅ **Completed automatically in this run:** {done_names}")

    if phase_steps:
        md_lines.append(f"\n📋 **{phase_label} Checklist ({p_done}/{p_total}):**")
        for ps in phase_steps:
            icon, st_word = status_icon_map.get(ps.get("status", "pending"), ("⬜", "Pending"))
            md_lines.append(f"- {icon} **{ps['name']}** — {st_word}")

    rc_plan = None
    if blocked_items:
        from orchestrator import diagnosis as DIAG
        rc_plan = DIAG.synthesize_rc_recovery_plan(state, blocked_items)
        md_lines.append(f"\n⛔ **Blocked — Action Required ({len(blocked_items)}):**")
        for item in blocked_items:
            friendly = item.get("name") or item["step"]
            wait_txt = _format_duration_minutes(item.get("waiting_minutes"))
            lead_reason, clean_links = _compact_blocked_item_for_cta(item)
            links_md = " · ".join(
                f"[{lnk['name']}]({lnk['url']})"
                for lnk in clean_links
            )
            suffix = f" — {links_md}" if links_md else ""
            md_lines.append(f"- **{friendly}** *(waiting {wait_txt})*: {lead_reason}{suffix}")
            if item.get("diagnosis"):
                md_lines.extend(DIAG.format_diagnosis_markdown(item["diagnosis"], indent="  "))
        if rc_plan:
            md_lines.append("")
            md_lines.extend(DIAG.format_rc_recovery_plan_markdown(rc_plan, indent=""))

    if human_items:
        from orchestrator import diagnosis as DIAG
        md_lines.append(f"\n👤 **Needs Your Input ({len(human_items)}):**")
        for item in human_items:
            friendly = item.get("name") or item["step"]
            wait_txt = _format_duration_minutes(item.get("waiting_minutes"))
            md_lines.append(f"- **{friendly}** *(waiting {wait_txt})*: {item['reason']}")
            if item.get("diagnosis"):
                md_lines.extend(DIAG.format_diagnosis_markdown(item["diagnosis"], indent="  "))

    focus_names = ", ".join(f"**{i.get('name') or i['step']}**" for i in actionable[:2])
    md_lines.append(
        f"\n👉 **Next step:** Open **Release Console** (http://localhost:4317) "
        f"to resolve {focus_names or 'the pending step(s)'} for release `{state.release_id}`."
    )
    markdown_body = "\n".join(md_lines)

    banner_bg = "#FEF3F2" if level in ("cutoff_at_risk", "stalled") else (
        "#FFFAEB" if level == "attention" else "#EFF8FF"
    )
    banner_border = "#F04438" if level in ("cutoff_at_risk", "stalled") else (
        "#F79009" if level == "attention" else "#2E90FA"
    )

    def _html_items(rows: list[dict[str, Any]], *, compact_blocked: bool = False) -> str:
        from orchestrator import diagnosis as DIAG
        parts = []
        for item in rows:
            friendly = item.get("name") or item["step"]
            wait_txt = _format_duration_minutes(item.get("waiting_minutes"))
            if compact_blocked:
                reason_txt, clean_links = _compact_blocked_item_for_cta(item)
            else:
                reason_txt = str(item.get("reason") or "")
                clean_links = [lnk for lnk in (item.get("links") or []) if lnk.get("name") and lnk.get("url")]
            links_html = " &middot; ".join(
                f'<a href="{escape(str(lnk["url"]), quote=True)}">{escape(str(lnk["name"]))}</a>'
                for lnk in clean_links
            )
            link_part = f" &mdash; {links_html}" if links_html else ""
            diag_card = (
                f"<br>{DIAG.format_diagnosis_html(item['diagnosis'])}"
                if item.get("diagnosis") else ""
            )
            parts.append(
                f"<li style=\"margin-bottom:10px;\"><div><b>{escape(str(friendly))}</b> "
                f"<span style=\"color:#475467;\">(waiting {escape(wait_txt)})</span>: "
                f"{escape(reason_txt)}{link_part}</div>{diag_card}</li>"
            )
        return "".join(parts)

    risk_html = ""
    if risk.get("external_cutoff"):
        risk_html = f"<p style=\"margin:6px 0 0;\"><b>External cutoff:</b> {escape(str(risk['external_cutoff']))}</p>"
    elif risk.get("unattended_business_hours", 0) >= 8:
        risk_html = (
            f"<p style=\"margin:6px 0 0;\"><b>Unattended business time:</b> "
            f"{risk['unattended_business_hours']:.1f}h</p>"
        )

    drained_html = ""
    if completed_this_run:
        drained_items = "".join(
            f"<li><b>{escape(str(s.get('name') or s['step']))}</b></li>"
            for s in completed_this_run[:8]
        )
        drained_html = f"<p><b>Completed automatically in this run:</b></p><ul>{drained_items}</ul>"

    checklist_html = ""
    if phase_steps:
        checklist_rows = "".join(
            f"<li>{status_icon_map.get(ps.get('status', 'pending'), ('⬜', 'Pending'))[0]} "
            f"<b>{escape(str(ps['name']))}</b> &mdash; "
            f"<span style=\"color:#475467;\">{escape(status_icon_map.get(ps.get('status', 'pending'), ('⬜', 'Pending'))[1])}</span></li>"
            for ps in phase_steps
        )
        checklist_html = (
            f"<p><b>{escape(str(phase_label))} Checklist ({p_done}/{p_total}):</b></p>"
            f"<ul style=\"list-style:none;padding-left:4px;\">{checklist_rows}</ul>"
        )

    rc_plan_html = ""
    if rc_plan:
        from orchestrator import diagnosis as DIAG
        rc_plan_html = DIAG.format_rc_recovery_plan_html(rc_plan)
    blocked_html = (
        f"<p><b>Blocked &mdash; Action Required ({len(blocked_items)}):</b></p><ul>{_html_items(blocked_items, compact_blocked=True)}</ul>{rc_plan_html}"
        if blocked_items else ""
    )
    human_html = (
        f"<p><b>Needs Your Input ({len(human_items)}):</b></p><ul>{_html_items(human_items)}</ul>"
        if human_items else ""
    )

    bake_alerts_html = ""
    if bake_alert_items:
        cards = []
        for item in bake_alert_items:
            ba = item["bake_alert"]
            anomalies = ba.get("anomalies") or []
            degraded = ba.get("degraded") or []
            stage_name = str(ba.get("stage_name") or item.get("name") or item["step"])
            app_ver = str(ba.get("app_version") or "TBD")
            elapsed = ba.get("elapsed_business_days")
            req_days = ba.get("required_business_days")
            state_lbl = "Blocked at Day 2" if item["category"] == "blocked" else "In Progress (Baking)"
            has_vpn = any(
                d.get("error_kind") == "vpn_or_auth"
                or "vpn" in str(d.get("hint") or d.get("detail") or "").lower()
                for d in degraded
            )
            c_bg = "#FEF3F2" if anomalies else "#FFF7ED"
            c_border = "#F04438" if anomalies else "#F97316"
            c_title = (
                f"🚨 Rollout Anomalies Detected ({len(anomalies)})"
                if anomalies else (
                    "🔌 Bake Signal Degraded — Check VPN" if has_vpn else "🔌 Bake Signal Degraded"
                )
            )
            anom_html = ""
            if anomalies:
                a_rows = "".join(
                    f'<li style="margin-bottom:6px;"><b>[{escape(str(a.get("source") or "signal").upper())}] '
                    f'{escape(str(a.get("title") or a.get("code") or "Anomaly"))}:</b> '
                    f'{escape(str(a.get("detail") or ""))}'
                    + (
                        f' &mdash; <a href="{escape(str(a["url"]), quote=True)}">Open</a>'
                        if a.get("url") and str(a["url"]).startswith("http")
                        else ""
                    )
                    + "</li>"
                    for a in anomalies
                )
                anom_html = f'<ul style="margin:8px 0 4px 18px;">{a_rows}</ul>'
            deg_html = ""
            if degraded:
                d_rows = "".join(
                    f'<li style="margin-bottom:6px;"><b>[{escape(str(d.get("source") or "signal").upper())}]</b> '
                    f'{escape(str(d.get("detail") or "Unavailable"))}'
                    + (f' &mdash; <i>{escape(str(d.get("hint")))}</i>' if d.get("hint") else "")
                    + "</li>"
                    for d in degraded
                )
                vpn_note = (
                    '<div style="background:#FFFAEB;border:1px solid #FDE68A;border-radius:6px;'
                    'padding:8px 10px;margin-top:8px;"><b>Next Step:</b> Google Play Console Key Vault '
                    'signing requires <b>MSFT VPN</b> (corpnet) and an active <code>az login</code>. '
                    'Try <b>↻ Retry Bake Check</b> in Release Console first; if that does not clear the degradation, '
                    'open <b>✨ AI Assistance</b> to diagnose and unblock.</div>'
                    if has_vpn else
                    '<div style="background:#FFFAEB;border:1px solid #FDE68A;border-radius:6px;'
                    'padding:8px 10px;margin-top:8px;"><b>Next Step:</b> Try <b>↻ Retry Bake Check</b> in Release Console first. '
                    'If retrying does not resolve the degradation, open <b>✨ AI Assistance</b> to diagnose and unblock.</div>'
                )
                deg_html = f'<p style="margin:8px 0 4px;"><b>Degraded Signals ({len(degraded)}):</b></p><ul style="margin:4px 0 4px 18px;">{d_rows}</ul>{vpn_note}'
            ai_html = ""
            ai_triage = ba.get("ai_triage")
            if isinstance(ai_triage, dict) and ai_triage.get("source") not in (None, "ai_unavailable") and ai_triage.get("summary"):
                ai_verdict = escape(str(ai_triage.get("verdict") or "WATCH").upper())
                ai_sum = escape(str(ai_triage.get("summary") or ""))
                ai_actions = "".join(
                    f"<li>{escape(str(act))}</li>"
                    for act in (ai_triage.get("recommended_actions") or ())[:4]
                )
                ai_html = (
                    '<div style="background:#EEF2FF;border-left:4px solid #6366F1;padding:8px 10px;margin-top:10px;">'
                    f'<b>✨ AI Causal Triage ({ai_verdict}):</b> {ai_sum}'
                    + (f"<ul style='margin:6px 0 0 18px;'>{ai_actions}</ul>" if ai_actions else "")
                    + "</div>"
                )
            halt_note = (
                '<p style="color:#B42318;margin:10px 0 0;"><b>Emergency Halt:</b> If customer-impacting, halt '
                'immediately in Google Play Console. Partner-facing HOLD emails are <b>not</b> auto-sent — '
                'send from Release Console &rarr; <b>📣 Communications</b> once confirmed.</p>'
                if anomalies else ""
            )
            cards.append(
                f'<div style="background:{c_bg};border-left:4px solid {c_border};padding:12px 14px;margin:12px 0;">'
                f'<div><b>{escape(c_title)}</b> &middot; {escape(stage_name)} (<code>{escape(app_ver)}</code>) '
                f'&middot; Bake {elapsed}/{req_days} biz day(s) &middot; {escape(state_lbl)}</div>'
                f'{anom_html}{deg_html}{ai_html}{halt_note}</div>'
            )
        bake_alerts_html = "".join(cards)

    email_html = (
        "<div style=\"font-family:-apple-system,Segoe UI,sans-serif;font-size:14px;color:#101828;\">"
        f"<div style=\"background:{banner_bg};border-left:4px solid {banner_border};padding:12px 14px;margin-bottom:14px;\">"
        f"<div><b>{escape(badge)} &middot; Android Release {escape(str(state.release_id))}</b></div>"
        f"<div style=\"margin-top:4px;\">Current Phase: <b>{escape(str(phase_label))}</b> "
        f"(<b>{escape(phase_progress)}</b>)</div>"
        f"{risk_html}</div>"
        f"{bake_alerts_html}{drained_html}{checklist_html}{blocked_html}{human_html}"
        "<p style=\"margin-top:16px;\"><b>Call to Action:</b> Open "
        "<a href=\"http://localhost:4317\"><b>Release Console</b> (http://localhost:4317)</a> "
        f"to resolve the pending step(s) for release <code>{escape(str(state.release_id))}</code>.</p></div>"
    )
    return subject, markdown_body, email_html


def _unsent_cta_descriptors(orch, sig: str) -> list[dict[str, Any]]:
    """Find any already-prepared but still-unsent CTA descriptors for the active hold signature."""
    prefix = f"drain-cta:{orch.state.release_id}:{sig[:19]}:"
    pending_items: list[dict[str, Any]] = []
    for nid, rec in (orch.state.notification_deliveries or {}).items():
        if not nid.startswith(prefix) or not isinstance(rec, dict):
            continue
        desc = rec.get("descriptor") or {}
        if rec.get("status") in ("prepared", "not_sent") and desc and D.available(orch, desc):
            pending_items.append(desc)
    return pending_items


def _cta_channels(config_path: str) -> dict[str, bool]:
    """Load configured channels; default to Email only when unconfigured."""
    p = notif.notifications_path(config_path)
    if os.path.isfile(p):
        return notif.channels(notif.load_config(config_path))
    return {"email": True, "teams": False}


def evaluate_risk_and_cta(
    orch,
    snapshot: dict[str, Any],
    executed_steps: list[dict[str, str]],
    waiting: dict[str, Any],
    *,
    runs_root: str,
    config_path: str,
    now_utc: datetime,
    deliver: bool = False,
    trigger: str = "scheduled",
    mcp_caller: MCPCaller | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Evaluate Idle-Stall + External-Cutoff risk and stage/deliver due CTA notifications."""
    state = orch.state
    selection = orch.scheduling()
    if selection.status in ("complete", "cancelled", "halted"):
        if selection.status in ("complete", "cancelled"):
            state.drain_tracker = {}
        return (
            {
                "level": "normal",
                "unattended_business_hours": 0.0,
                "external_cutoff": None,
                "reason": selection.status,
            },
            {"sent": False, "due": False, "reason": f"release_{selection.status}", "channels": []},
        )

    actionable = _actionable_waiting_items(waiting)
    external_cutoff = detect_external_cutoff(orch)
    if not actionable:
        existing_partner = (state.drain_tracker or {}).get("partner_status")
        existing_auth_rollout = (state.drain_tracker or {}).get("auth_rollout_status")
        existing_bake_alert = (state.drain_tracker or {}).get("bake_owner_alert")
        preserved = {}
        if existing_partner:
            preserved["partner_status"] = existing_partner
        if existing_auth_rollout:
            preserved["auth_rollout_status"] = existing_auth_rollout
        if existing_bake_alert:
            preserved["bake_owner_alert"] = existing_bake_alert
        state.drain_tracker = preserved
        return (
            {
                "level": "cutoff_at_risk" if external_cutoff else "normal",
                "unattended_business_hours": 0.0,
                "external_cutoff": external_cutoff,
                "reason": "no_actionable_hold",
            },
            {"sent": False, "due": False, "reason": "no_actionable_hold", "channels": []},
        )

    sig = _hold_signature(actionable)
    tracker = dict(state.drain_tracker or {})
    is_new_signature = tracker.get("hold_signature") != sig
    if is_new_signature:
        first_seen_iso = now_utc.isoformat()
        last_sent_iso: Optional[str] = None
        send_count = 0
    else:
        first_seen_iso = str(tracker.get("hold_first_seen_at") or now_utc.isoformat())
        last_sent_iso = tracker.get("last_sent_at")
        send_count = int(tracker.get("send_count") or 0)

    first_seen_dt = schedule.parse_iso_utc(first_seen_iso) or now_utc
    owner_touch_dt = schedule.parse_iso_utc(state.last_owner_interaction_at)
    effective_start = (
        max(first_seen_dt, owner_touch_dt)
        if owner_touch_dt is not None
        else first_seen_dt
    )
    unattended_bh = schedule.business_hours_between(
        effective_start,
        orch.now_local,
        tz=orch.tz,
        day_start_hour=7,
        day_end_hour=19,
    )

    only_baking_alerts = all(item["category"] == "bake_alert" for item in actionable)
    has_bake_anomalies = any(
        bool((item.get("bake_alert") or {}).get("anomalies")) for item in actionable
    )
    has_bake_degraded = any(
        bool((item.get("bake_alert") or {}).get("degraded")) for item in actionable
    )

    if external_cutoff:
        level = "cutoff_at_risk"
        risk_reason = f"External cutoff approaching: {external_cutoff}"
    elif not only_baking_alerts and unattended_bh >= 24.0:
        level = "stalled"
        risk_reason = f"Holding {unattended_bh:.1f} business hours without owner progress (>24h threshold)"
    elif not only_baking_alerts and unattended_bh >= 8.0:
        level = "attention"
        risk_reason = f"Holding {unattended_bh:.1f} business hours without owner progress (8-24h threshold)"
    else:
        level = "normal"
        risk_reason = (
            "Rollout bake anomaly detected — owner notified immediately"
            if has_bake_anomalies else (
                "Rollout bake signal degraded — owner notified immediately"
                if has_bake_degraded else "Actionable step waiting on release owner"
            )
        )

    risk = {
        "level": level,
        "unattended_business_hours": unattended_bh,
        "external_cutoff": external_cutoff,
        "reason": risk_reason,
    }

    last_sent_dt = schedule.parse_iso_utc(last_sent_iso)
    hours_since_last = (
        (now_utc - last_sent_dt.astimezone(timezone.utc)).total_seconds() / 3600.0
        if last_sent_dt is not None
        else None
    )
    last_sent_local_date = (
        last_sent_dt.astimezone(orch.tz).date()
        if (last_sent_dt is not None and orch.tz is not None)
        else (last_sent_dt.date() if last_sent_dt is not None else None)
    )
    hour_local = orch.now_local.hour

    due = False
    cta_reason = f"paced_{level}_cooldown"
    if last_sent_dt is None:
        due = True
        if has_bake_anomalies:
            cta_reason = "immediate_new_bake_anomaly"
        elif has_bake_degraded:
            cta_reason = "immediate_new_bake_degraded"
        else:
            cta_reason = "immediate_new_hold"
    elif level in ("stalled", "cutoff_at_risk"):
        if (hours_since_last or 0.0) >= 3.5 and 7 <= hour_local <= 20:
            due = True
            cta_reason = f"escalated_{level}_4h"
    elif level == "attention":
        if (hours_since_last or 0.0) >= 5.5 and (7 <= hour_local < 11 or 15 <= hour_local < 19):
            due = True
            cta_reason = "attention_twice_daily"
    else:
        if (
            7 <= hour_local < 11
            and last_sent_local_date != orch.now_local.date()
            and (hours_since_last or 0.0) >= 12.0
        ):
            due = True
            cta_reason = "daily_morning_digest"

    tracker.update({
        "hold_signature": sig,
        "hold_first_seen_at": first_seen_iso,
        "risk_level": level,
        "unattended_business_hours": unattended_bh,
        "last_evaluated_at": now_utc.isoformat(),
    })

    if not due:
        state.drain_tracker = tracker
        retry_descs = _unsent_cta_descriptors(orch, sig) if deliver else []
        if retry_descs:
            from orchestrator.delivery_runner import deliver_descriptor_items
            C.save_state(state, runs_root, state.release_id)
            py_results = deliver_descriptor_items(
                runs_root,
                state.release_id,
                config_path,
                retry_descs,
                executor="release-drainer-cta",
                mcp_caller=mcp_caller,
                as_of=orch.now_local,
            )
            reloaded = C.load_state(runs_root, state.release_id)
            state.notification_deliveries = reloaded.notification_deliveries
            retried_channels = [
                "email" if "email" in str(r.get("notification_id")) else "teams"
                for r in py_results if r.get("status") == "done"
            ]
            C.save_state(state, runs_root, state.release_id)
            if retried_channels:
                return (
                    risk,
                    {
                        "sent": True,
                        "due": True,
                        "reason": "retried_unsent_cta",
                        "channels": retried_channels,
                    },
                )
        return risk, {"sent": False, "due": False, "reason": cta_reason, "channels": []}

    if deliver and getattr(orch, "_clock_now", None) is None:
        from orchestrator import diagnosis as DIAG
        for item in actionable:
            diag = item.get("diagnosis")
            is_unfetched_blocked = item.get("category") == "blocked" and (
                diag is None or (isinstance(diag, dict) and diag.get("source") == "deterministic")
            )
            if is_unfetched_blocked and "." in str(item.get("step", "")):
                p_id, _, s_id = str(item["step"]).partition(".")
                if orch.workflow.step(p_id, s_id) is not None:
                    item["diagnosis"] = DIAG.effective_diagnosis_for_step(
                        orch, runs_root, config_path, p_id, s_id, fetch_live_logs=True
                    )

    ch = _cta_channels(config_path)
    ncfg = notif.load_config(config_path) if os.path.isfile(notif.notifications_path(config_path)) else {
        "channels": ch,
        "teams": {"target": ""},
    }
    subject, md_text, html_text = render_cta_messages(
        state, snapshot, executed_steps, actionable, risk
    )
    episode = send_count + 1
    logical_base = f"drain-cta:{state.release_id}:{sig[:19]}:ep{episode}"
    scope = {
        "kind": "phase" if snapshot.get("phase") not in (None, "readiness") else "release",
        **({"phase": snapshot["phase"]} if snapshot.get("phase") not in (None, "readiness") else {}),
        "date": orch.now_local.date().isoformat(),
        "release_matches": {"owner_email": state.owner_email},
    }

    sent_channels: list[str] = []

    if trigger == "interactive":
        # User is actively driving the Release Console right now: record hold signature
        # without blocking the click for ~15-20s to send a self-alert CTA email.
        state.drain_tracker = tracker
        return (
            risk,
            {"sent": False, "due": False, "reason": "interactive_session", "channels": []},
        )

    if not deliver:
        planned_channels = [
            name for name in ("teams", "email")
            if ch.get(name) and (name != "email" or bool(state.owner_email))
        ]
        state.drain_tracker = tracker
        return (
            risk,
            {"sent": False, "due": True, "reason": cta_reason, "channels": planned_channels},
        )

    python_descriptors: list[dict[str, Any]] = []
    if ch.get("email") and state.owner_email:
        python_descriptors.append(
            D.descriptor(
                state,
                f"{logical_base}:email",
                scope,
                "workiq_send_email",
                {"to": [state.owner_email], "subject": subject, "body": html_text, "isHtml": True},
            )
        )

    if ch.get("teams"):
        t_block = notif.teams_delivery(ncfg, html_text, md_text, md_text)
        if t_block:
            python_descriptors.append(
                D.descriptor(
                    state,
                    f"{logical_base}:teams",
                    scope,
                    "workiq_send_chat_message",
                    {k: v for k, v in t_block.items() if k != "via"},
                )
            )

    eligible_py = [d for d in python_descriptors if D.available(orch, d)]
    C.save_state(state, runs_root, state.release_id)
    if eligible_py:
        from orchestrator.delivery_runner import deliver_descriptor_items
        py_results = deliver_descriptor_items(
            runs_root,
            state.release_id,
            config_path,
            eligible_py,
            executor="release-drainer-cta",
            mcp_caller=mcp_caller,
            as_of=orch.now_local,
        )
        # Reload latest state after deliver_descriptor_items persisted delivery receipts.
        reloaded = C.load_state(runs_root, state.release_id)
        state.notification_deliveries = reloaded.notification_deliveries
        for res in py_results:
            if res.get("status") == "done":
                sent_channels.append("email" if "email" in str(res.get("notification_id")) else "teams")

    if sent_channels:
        tracker["last_sent_at"] = now_utc.isoformat()
        tracker["send_count"] = episode
    state.drain_tracker = tracker
    C.save_state(state, runs_root, state.release_id)
    return (
        risk,
        {
            "sent": bool(sent_channels),
            "due": True,
            "reason": cta_reason,
            "channels": sent_channels,
            "subject": subject,
        },
    )


def _pending_bake_ai_targets(orch) -> list[dict[str, Any]]:
    """Return active `in_flight` `monitor.bake_*` steps due for Tier 2 AI causal synthesis.

    Fires on two triggers:
      1. Immediately whenever a new anomaly signature appears (`anomalies` non-empty and
         not yet analyzed by `ai_triage`).
      2. Once per business day during bake (when `ai_triage.generated_date != today_local`).
    """
    if orch.state.halt or orch.state.cancellation or not orch.gate.signed:
        return []
    selection = orch.scheduling()
    frontier = selection.frontier
    monitor_phase = selection.find_phase("monitor")
    if frontier is None or frontier.id != "monitor" or not monitor_phase or not monitor_phase.due:
        return []
    today_local = orch.now_local.date().isoformat()
    is_biz_day = orch.now_local.weekday() < 5
    targets: list[dict[str, Any]] = []
    for s_ready in selection.steps:
        step = s_ready.definition
        if step.phase_id != "monitor" or not step.id.startswith("bake_") or s_ready.complete:
            continue
        rec = orch.state.get_step("monitor", step.id)
        if rec.status != "in_flight" or not isinstance(rec.data, dict) or not rec.data.get("checked_at"):
            continue
        anomalies = rec.data.get("anomalies") or []
        alert_sig = rec.data.get("alert_signature")
        prior_ai = rec.data.get("ai_triage") if isinstance(rec.data.get("ai_triage"), dict) else {}
        trigger_reason = None
        if anomalies and alert_sig and prior_ai.get("alert_signature") != alert_sig:
            trigger_reason = "anomaly"
        elif is_biz_day and prior_ai.get("generated_date") != today_local:
            trigger_reason = "daily"
        if trigger_reason:
            targets.append({
                "scope": "bake_ai_triage",
                "step": step.key,
                "phase": "monitor",
                "step_id": step.id,
                "name": step.name,
                "trigger_reason": trigger_reason,
                "alert_signature": alert_sig,
                "requires_approval": False,
            })
    return targets


def _should_recheck_step(step, rec) -> bool:
    """Generic check whether an `in_flight` or `blocked` step should be re-evaluated in a drain pass.

    Driven declaratively by step metadata (`EffectMode.READ_ONLY` + module `RECHECK_WHEN_BLOCKED`
    or `should_recheck_blocked(rec)`) so `_drain_python_loop` has zero per-step conditionals.
    """
    if (
        step.kind == StepKind.AUTO
        and step.effect_mode in (EffectMode.READ_ONLY, EffectMode.IDEMPOTENT)
        and rec.status == "in_flight"
    ):
        return True
    if rec.status != "blocked":
        return False
    import steps as steps_pkg
    mod = steps_pkg.get_step(step.phase_id, step.id)
    if mod is None:
        return False
    pred = getattr(mod, "should_recheck_blocked", None)
    if callable(pred):
        return bool(pred(rec))
    return bool(
        step.kind == StepKind.AUTO
        and step.effect_mode in (EffectMode.READ_ONLY, EffectMode.IDEMPOTENT)
        and getattr(mod, "RECHECK_WHEN_BLOCKED", False)
    )


def _can_resume_auto_write(rec) -> bool:
    """True for a pending auto-write step or an interrupted in-flight compound write whose
    `VerifiedProgress` can safely reconcile saved receipts and finish remaining work."""
    if rec.status == "pending":
        return True
    if rec.status == "in_flight" and isinstance(rec.execution, dict):
        wp = rec.execution.get("write_progress")
        if isinstance(wp, dict) and wp.get("finished") is False:
            return True
    return False


def _drain_auto_external_writes(
    runs_root: str,
    release: str,
    config_path: str,
    st,
    orch,
    *,
    attempted_keys: set[str],
) -> bool:
    """Contract-driven execution for ready `requires_approval == False` external `write_command` steps.

    Dispatches each ready step in `AUTO_APPROVED_WRITE_COMMANDS` through its fenced
    `--execute --auto-approve` CLI contract at most once per drain loop (including safely
    reconciling & resuming interrupted `in_flight` executions via `VerifiedProgress`), with
    zero step-specific special cases.
    """
    import contextlib
    import io
    from orchestrator import cli as cli_mod, environment as env_mod
    from orchestrator.step_runner import AUTO_APPROVED_WRITE_COMMANDS
    from tools.progress_log import emit_progress

    selection = orch.scheduling()
    if not selection.frontier or not selection.phase(selection.frontier.id).due:
        return False

    progressed = False
    for s_ready in selection.steps:
        step = s_ready.definition
        if (
            step.phase_id != selection.frontier.id
            or s_ready.complete
            or not s_ready.prerequisites_met
            or not s_ready.time_ready
            or not step.write_command
            or step.requires_approval
            or step.write_command not in AUTO_APPROVED_WRITE_COMMANDS
            or step.key in attempted_keys
        ):
            continue
        rec = st.get_step(step.phase_id, step.id)
        if not _can_resume_auto_write(rec):
            continue

        attempted_keys.add(step.key)
        if (
            step.write_command in env_mod.UNSANDBOXED_PROD_AUTO_WRITES
            and not env_mod.allow_prod_writes_in_test(config_path)
        ):
            prof_name = env_mod.active_profile_name(config_path)
            msg = (
                f"{step.id}: active_profile is '{prof_name}' — refusing unattended auto-execution of "
                f"production writer '{step.write_command}'. Switch to `prod` profile (or set "
                "`allow_prod_writes_in_test: true` in `environment.local.yaml`) to execute."
            )
            act = orch.fail_step(step.phase_id, step.id, msg)
            C.save_state(st, runs_root, release)
            C.log_actions(C.elog(runs_root, release), [act], state=st)
            st, orch = C.load_orch(runs_root, release, config_path)
            progressed = True
            continue
        verb = "Resuming & reconciling" if rec.status == "in_flight" else "Auto-executing"
        emit_progress(f"{verb} {step.key} ({step.write_command})…")
        argv = [
            "--runs-root", str(runs_root),
            "--config", str(config_path),
            step.write_command,
            "--release", str(release),
            "--execute",
            "--auto-approve",
            "--executor", "release-drainer",
        ]
        out_buf = io.StringIO()
        err_buf = io.StringIO()
        rc = 0
        with contextlib.redirect_stdout(out_buf), contextlib.redirect_stderr(err_buf):
            try:
                res_code = cli_mod.main(argv)
                rc = int(res_code) if isinstance(res_code, int) else 0
            except SystemExit as sys_exc:
                rc = int(sys_exc.code) if isinstance(sys_exc.code, int) else (1 if sys_exc.code else 0)
        progressed = True
        st, orch = C.load_orch(runs_root, release, config_path)
        rec_after = st.get_step(step.phase_id, step.id)
        exec_after = orch.step_execution(step.phase_id, step.id)
        if rc != 0 and (
            (rec_after.status == "pending" and not exec_after)
            or (rec_after.status == "in_flight" and exec_after)
        ):
            raw_out = out_buf.getvalue().strip()
            err_msg = ""
            if raw_out:
                for line in reversed(raw_out.splitlines()):
                    line = line.strip()
                    if line.startswith("{"):
                        try:
                            parsed = json.loads(line)
                            if isinstance(parsed, dict) and parsed.get("error"):
                                err_msg = str(parsed["error"]).strip()
                                break
                        except json.JSONDecodeError:
                            pass
            if not err_msg:
                err_msg = (err_buf.getvalue().strip() or raw_out or f"{step.write_command} exited with code {rc}")
            if rec_after.status == "in_flight" and exec_after:
                act = orch.record_external_step(
                    step.phase_id, step.id, "attention", err_msg,
                    execution_id=exec_after.get("id"),
                )
            else:
                act = orch.fail_step(step.phase_id, step.id, err_msg)
            C.save_state(st, runs_root, release)
            C.log_actions(C.elog(runs_root, release), [act], state=st)
            st, orch = C.load_orch(runs_root, release, config_path)
        selection = orch.scheduling()
        if not selection.frontier or not selection.phase(selection.frontier.id).due:
            break

    return progressed


def _drain_python_loop(
    runs_root: str,
    release: str,
    config_path: str,
    *,
    now=None,
    as_of=None,
    deliver: bool = False,
    mcp_caller: MCPCaller | None = None,
    defer_rc_report_for_ai_diagnosis: bool = False,
    interactive: bool = False,
    skip_reconcile_keys: Optional[set[str]] = None,
    reconciled_out: Optional[set[str]] = None,
):
    """Advance all eligible Python readiness checks, Python `auto` steps, `in_flight` reconciliations,
    and `requires_approval: false` notifications until quiescent."""
    st, orch = C.load_orch(runs_root, release, config_path, now or as_of)
    if st.halt or st.cancellation:
        return st, orch

    if not orch.gate.signed:
        orch.gate.verify(pending_only=True)
        C.save_state(st, runs_root, release)
        return st, orch

    reconciled_once: set[str] = set(skip_reconcile_keys or ())
    attempted_auto_writes: set[str] = set()
    for _ in range(16):
        before = _status_map(orch)
        actions = orch.run_until_gate(pending_only=True)
        if actions:
            C.save_state(st, runs_root, release)
            C.log_actions(C.elog(runs_root, release), actions, state=st)

        if deliver and (mcp_caller is not None or (now is None and as_of is None) or defer_rc_report_for_ai_diagnosis):
            from orchestrator.delivery_runner import drain_auto_notifications
            delivered = drain_auto_notifications(
                runs_root,
                release,
                config_path,
                executor="release-drainer-mcp",
                mcp_caller=mcp_caller,
                defer_rc_report_for_ai_diagnosis=defer_rc_report_for_ai_diagnosis,
            )
            if delivered:
                st, orch = C.load_orch(runs_root, release, config_path, now or as_of)

        if deliver and now is None and as_of is None:
            if _drain_auto_external_writes(
                runs_root, release, config_path, st, orch, attempted_keys=attempted_auto_writes
            ):
                st, orch = C.load_orch(runs_root, release, config_path, now or as_of)

        # Reconcile any eligible `in_flight` or declaratively `RECHECK_WHEN_BLOCKED` step at most once.
        selection = orch.scheduling()
        if selection.frontier and selection.phase(selection.frontier.id).due:
            for s_ready in selection.steps:
                step = s_ready.definition
                if (
                    step.phase_id != selection.frontier.id
                    or s_ready.complete
                    or not s_ready.prerequisites_met
                    or not s_ready.time_ready
                    or step.key in reconciled_once
                ):
                    continue
                rec = st.get_step(step.phase_id, step.id)
                if not _should_recheck_step(step, rec):
                    continue
                reconciled_once.add(step.key)
                if step.kind == StepKind.AUTO:
                    act = orch.run_task(step.phase_id, step.id, retry=True, force_poll=interactive)
                    C.save_state(st, runs_root, release)
                    C.log_actions(C.elog(runs_root, release), [act], state=st)
                else:
                    orch.reopen(
                        step.phase_id, step.id, f"Scheduled drainer re-checking {step.key}"
                    )
                    C.save_state(st, runs_root, release)

        after = _status_map(orch)
        if after == before:
            break
    if reconciled_out is not None:
        reconciled_out.update(reconciled_once)
    return st, orch


def _derive_run_status(
    orch,
    executed_steps: list[dict[str, str]],
    waiting: dict[str, Any],
) -> str:
    lifecycle = orch.scheduling().status
    if lifecycle == "complete":
        return "complete"
    if lifecycle in ("halted", "cancelled"):
        return lifecycle
    if executed_steps:
        has_hold = bool(
            waiting["blocked_count"]
            or waiting["human_input_count"]
            or waiting["in_flight_count"]
            or waiting["unavailable_count"]
        )
        return "advanced_then_parked" if has_hold else "advanced"
    return "parked"


def run_drain(
    runs_root: str,
    release: str,
    config_path: str,
    *,
    trigger: str = "scheduled",
    finalize_run: Optional[str] = None,
    deliver: bool = False,
    now: Optional[datetime] = None,
    as_of: Optional[date] = None,
    mcp_caller: MCPCaller | None = None,
) -> dict[str, Any]:
    """Execute or finalize one unified Release Drainer pass and record `drain-runs.jsonl`."""
    from orchestrator import environment as env_mod

    t_mono_start = _monotonic.monotonic()
    st_pre = C.load_state(runs_root, release)
    with env_mod.scoped_release_profile(getattr(st_pre, "profile", None)):
        return _run_drain_inner(
            runs_root,
            release,
            config_path,
            t_mono_start=t_mono_start,
            trigger=trigger,
            finalize_run=finalize_run,
            deliver=deliver,
            now=now,
            as_of=as_of,
            mcp_caller=mcp_caller,
        )


def _run_drain_inner(
    runs_root: str,
    release: str,
    config_path: str,
    *,
    t_mono_start: float,
    trigger: str = "scheduled",
    finalize_run: Optional[str] = None,
    deliver: bool = False,
    now: Optional[datetime] = None,
    as_of: Optional[date] = None,
    mcp_caller: MCPCaller | None = None,
) -> dict[str, Any]:
    st_initial, orch_initial = C.load_orch(runs_root, release, config_path, now or as_of)
    now_local = (
        now.astimezone(orch_initial.tz)
        if (now is not None and orch_initial.tz is not None)
        else (now or orch_initial.now_local)
    )
    now_utc = now_local.astimezone(timezone.utc) if now_local.tzinfo else datetime.now(timezone.utc)
    prior_runs = read_drain_runs(runs_root, release)

    active = _pop_active_run(runs_root, release)
    if finalize_run:
        if not active or active.get("run_id") != finalize_run:
            raise ValueError(f"No matching in-progress drain run '{finalize_run}' to finalize.")
        run_id = active["run_id"]
        trigger = active.get("trigger", trigger)
        started_at = active["started_at"]
        expected_slot = active.get("expected_slot")
        missed_slots = list(active.get("missed_slots") or [])
        entered = active["entered"]
        before_statuses = {
            k: tuple(v) for k, v in (active.get("before_statuses") or {}).items()
        }
        prior_ms = int(active.get("elapsed_ms") or 0)
        skip_reconcile_keys: set[str] = set(active.get("reconciled_steps") or ())
    else:
        skip_reconcile_keys = set()
        if active is not None:
            # Close any interrupted provisional run so the journal never drops a slot.
            interrupted_rec = {
                "schema_version": DRAIN_SCHEMA_VERSION,
                "run_id": active.get("run_id") or f"drain-{uuid.uuid4().hex[:10]}",
                "release_id": release,
                "trigger": active.get("trigger", "scheduled"),
                "expected_slot": active.get("expected_slot"),
                "started_at": active.get("started_at") or now_utc.isoformat(),
                "finished_at": now_utc.isoformat(),
                "duration_ms": int(active.get("elapsed_ms") or 0),
                "status": "interrupted",
                "missed_slots": list(active.get("missed_slots") or []),
                "missed_slot_count": len(active.get("missed_slots") or []),
                "entered": active.get("entered") or {},
                "exited": capture_snapshot(orch_initial),
                "executed_steps": [],
                "waiting": classify_waiting(orch_initial, now_utc),
                "risk": {
                    "level": "normal",
                    "unattended_business_hours": 0.0,
                    "external_cutoff": None,
                    "reason": "superseded_unfinalized_run",
                },
                "notification": {"sent": False, "due": False, "reason": "interrupted", "channels": []},
            }
            _append_drain_record(runs_root, release, interrupted_rec)
            prior_runs.append(interrupted_rec)

        run_id = f"drain-{now_local.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
        started_at = now_utc.isoformat()
        expected_slot, missed_slots = compute_slot_status(
            st_initial, prior_runs, now_local, trigger=trigger
        )
        entered = capture_snapshot(orch_initial)
        before_statuses = _status_map(orch_initial)
        prior_ms = 0

    reconciled_this_pass: set[str] = set()
    try:
        st, orch = _drain_python_loop(
            runs_root,
            release,
            config_path,
            now=now,
            as_of=as_of,
            deliver=deliver,
            mcp_caller=mcp_caller,
            defer_rc_report_for_ai_diagnosis=bool(deliver and not finalize_run),
            interactive=(trigger == "interactive"),
            skip_reconcile_keys=skip_reconcile_keys,
            reconciled_out=reconciled_this_pass,
        )
    except Exception as exc:
        err_elapsed = prior_ms + max(1, int((_monotonic.monotonic() - t_mono_start) * 1000))
        err_msg = f"{type(exc).__name__}: {exc}"
        err_rec = {
            "schema_version": DRAIN_SCHEMA_VERSION,
            "run_id": run_id,
            "release_id": release,
            "trigger": trigger,
            "expected_slot": expected_slot,
            "started_at": started_at,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "duration_ms": err_elapsed,
            "status": "error",
            "error": err_msg,
            "missed_slots": missed_slots,
            "missed_slot_count": len(missed_slots),
            "entered": entered,
            "exited": entered,
            "executed_steps": [],
            "waiting": classify_waiting(orch_initial, now_utc),
            "risk": {
                "level": "normal",
                "unattended_business_hours": 0.0,
                "external_cutoff": None,
                "reason": "drain_exception",
            },
            "notification": {"sent": False, "due": False, "reason": "drain_exception", "channels": []},
        }
        try:
            _append_drain_record(runs_root, release, err_rec)
            C.elog(runs_root, release).log(
                "drain_error", run_id=run_id, trigger=trigger, error=err_msg[:500]
            )
        except Exception:
            pass
        raise
    elapsed_ms = prior_ms + max(1, int((_monotonic.monotonic() - t_mono_start) * 1000))
    pending_host_work = (
        []
        if finalize_run
        else _collect_pending_host_work(
            orch, runs_root=runs_root, config_path=config_path, deliver=deliver
        )
    )

    friendly_names = _step_friendly_names(orch)
    if pending_host_work:
        _write_active_run(runs_root, release, {
            "run_id": run_id,
            "trigger": trigger,
            "started_at": started_at,
            "expected_slot": expected_slot,
            "missed_slots": missed_slots,
            "entered": entered,
            "before_statuses": {k: list(v) for k, v in before_statuses.items()},
            "elapsed_ms": elapsed_ms,
            "reconciled_steps": sorted(reconciled_this_pass),
        })
        return {
            "schema_version": DRAIN_SCHEMA_VERSION,
            "run_id": run_id,
            "release_id": release,
            "trigger": trigger,
            "status": "awaiting_host_work",
            "finalized": False,
            "expected_slot": expected_slot,
            "missed_slots": missed_slots,
            "missed_slot_count": len(missed_slots),
            "entered": entered,
            "current": capture_snapshot(orch),
            "executed_steps": _diff_executed_steps(before_statuses, _status_map(orch), friendly_names),
            "pending_host_work": pending_host_work,
            "finalize_command": (
                f"drain --release {release} --finalize-run {run_id}"
                + (" --deliver" if deliver else "")
                + " --json"
            ),
        }

    after_statuses = _status_map(orch)
    executed_steps = _diff_executed_steps(before_statuses, after_statuses, friendly_names)
    exited = capture_snapshot(orch)
    waiting = classify_waiting(orch, now_utc, runs_root=runs_root, config_path=config_path)
    risk, notif_summary = evaluate_risk_and_cta(
        orch,
        exited,
        executed_steps,
        waiting,
        runs_root=runs_root,
        config_path=config_path,
        now_utc=now_utc,
        deliver=deliver,
        trigger=trigger,
        mcp_caller=mcp_caller,
    )
    bake_owner_alert = {
        "sent": False,
        "due": False,
        "reason": "unified_into_owner_cta",
    }
    from orchestrator import auth_rollout_email as ARE, status_email as SE
    partner_status = SE.evaluate_and_deliver_partner_status(
        orch,
        waiting=waiting,
        risk=risk,
        runs_root=runs_root,
        config_path=config_path,
        now_utc=now_utc,
        deliver=deliver,
        mcp_caller=mcp_caller,
    )
    auth_rollout_status = ARE.evaluate_and_deliver_auth_rollout_status(
        orch,
        runs_root=runs_root,
        config_path=config_path,
        now_utc=now_utc,
        deliver=deliver,
        mcp_caller=mcp_caller,
    )
    finished_at = (
        now_utc + timedelta(milliseconds=elapsed_ms)
        if now is not None
        else datetime.now(timezone.utc)
    ).isoformat()
    run_status = _derive_run_status(orch, executed_steps, waiting)

    record = {
        "schema_version": DRAIN_SCHEMA_VERSION,
        "run_id": run_id,
        "release_id": release,
        "trigger": trigger,
        "expected_slot": expected_slot,
        "started_at": started_at,
        "finished_at": finished_at,
        "duration_ms": elapsed_ms,
        "status": run_status,
        "missed_slots": missed_slots,
        "missed_slot_count": len(missed_slots),
        "entered": entered,
        "exited": exited,
        "executed_steps": executed_steps,
        "waiting": waiting,
        "risk": risk,
        "notification": notif_summary,
        "bake_owner_alert": bake_owner_alert,
        "partner_status": partner_status,
        "auth_rollout_status": auth_rollout_status,
    }
    _append_drain_record(runs_root, release, record)
    C.elog(runs_root, release).log(
        "drain_run",
        run_id=run_id,
        trigger=trigger,
        status=run_status,
        executed_count=len(executed_steps),
        blocked_count=waiting["blocked_count"],
        human_input_count=waiting["human_input_count"],
        missed_slot_count= len(missed_slots),
        risk_level=risk["level"],
        cta_sent=notif_summary["sent"],
    )
    return {
        **record,
        "finalized": True,
        "pending_host_work": [],
    }


def drain_log_summary(
    runs_root: str,
    release: str,
    config_path: str,
    *,
    limit: int = 0,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """Read structured drain history plus live unrecorded missed slots for external tools."""
    st, orch = C.load_orch(runs_root, release, config_path, now)
    now_local = (
        now.astimezone(orch.tz)
        if (now is not None and orch.tz is not None)
        else (now or orch.now_local)
    )
    all_runs, corrupted_count = _read_drain_runs_with_stats(runs_root, release)
    _, live_missed = compute_slot_status(
        st, all_runs, now_local, trigger="audit"
    )
    selected = all_runs[-limit:] if (limit and limit > 0) else all_runs
    return {
        "schema_version": DRAIN_SCHEMA_VERSION,
        "release_id": release,
        "journal_path": journal_path(runs_root, release),
        "total_runs": len(all_runs),
        "corrupted_line_count": corrupted_count,
        "live_missed_slots": live_missed,
        "live_missed_slot_count": len(live_missed),
        "current": capture_snapshot(orch),
        "runs": selected,
    }
