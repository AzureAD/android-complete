# Copyright (c) Microsoft Corporation. All rights reserved.
"""Periodic & on-demand Release Health Auditor (deterministic invariants + Copilot AI prompt).

Inspects a release's live state, recent events, and frozen checkpoints to flag erroneous or
stuck states and propose allowlisted, kernel-safe 1-click unblock actions for the Release
Console. Read-only by design: this module never mutates state or external ADO/GitHub systems.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from orchestrator.state import ReleaseState

ALLOWED_UNBLOCK_ACTIONS = frozenset({
    "rerun_step",
    "retry_step",
    "queue_auth_ui_tests",
    "drain",
    "open_url",
})

_SEVERITY_RANK = {"critical": 0, "warning": 1, "info": 2}


def _finding(
    finding_id: str,
    severity: str,
    title: str,
    detail: str,
    *,
    phase: str | None = None,
    step: str | None = None,
    source: str = "deterministic",
    unblock_action: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sev = severity if severity in _SEVERITY_RANK else "warning"
    return {
        "id": finding_id,
        "severity": sev,
        "phase": phase,
        "step": step,
        "title": title,
        "detail": detail,
        "source": source,
        "unblock_action": sanitize_unblock_action(unblock_action),
    }


def sanitize_unblock_action(action: Any) -> dict[str, Any] | None:
    """Validate and normalize an unblock action against the strict allowlist."""
    if not isinstance(action, dict):
        return None
    kind = str(action.get("type") or "").strip()
    if kind not in ALLOWED_UNBLOCK_ACTIONS:
        return None
    label = str(action.get("label") or "").strip()
    description = str(action.get("description") or "").strip()
    if kind in ("rerun_step", "retry_step"):
        phase = str(action.get("phase") or "").strip()
        step = str(action.get("step") or "").strip()
        if not phase or not step:
            return None
        out: dict[str, Any] = {
            "type": kind,
            "phase": phase,
            "step": step,
            "label": label or (f"Rerun {step}" if kind == "rerun_step" else f"Retry {step}"),
            "description": description or (
                f"Reset and re-run {phase}.{step} through the orchestrator kernel."
                if kind == "rerun_step"
                else f"Retry {phase}.{step} without discarding prior checkpoints."
            ),
        }
        if kind == "rerun_step":
            if action.get("reason"):
                out["reason"] = str(action["reason"]).strip()[:300]
            if action.get("prior_writer_stopped"):
                out["prior_writer_stopped"] = True
            plan_id = action.get("delete_ado_plan_id")
            if isinstance(plan_id, int) and plan_id > 0:
                out["delete_ado_plan_id"] = plan_id
        return out
    if kind == "queue_auth_ui_tests":
        return {
            "type": "queue_auth_ui_tests",
            "label": label or "Queue Auth UI Tests (444678) for RC APK",
            "description": description or (
                "Queue pipeline 444678 pinned to the RC working branch and exact RC APK."
            ),
        }
    if kind == "drain":
        return {
            "type": "drain",
            "label": label or "Run Drain Now",
            "description": description or (
                "Run an orchestrator drain pass to advance ready automatic steps."
            ),
        }
    if kind == "open_url":
        url = str(action.get("url") or "").strip()
        if not (url.startswith("https://") or url.startswith("http://")):
            return None
        return {
            "type": "open_url",
            "url": url,
            "label": label or "Open in Browser",
            "description": description or "Inspect the linked external resource.",
        }
    return None


def _read_recent_events(runs_root: Path | None, release_id: str, limit: int = 25) -> list[dict]:
    if not runs_root:
        return []
    path = Path(runs_root) / release_id / "events.jsonl"
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: list[dict] = []
    for raw in lines[-limit:]:
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append(item)
    return out


def _step_attr(step: Any, name: str, default: Any = None) -> Any:
    if isinstance(step, dict):
        return step.get(name, default)
    return getattr(step, name, default)


def _check_stuck_running_steps(state: ReleaseState) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for key, step in sorted((state.steps or {}).items()):
        if _step_attr(step, "status") != "running" or "." not in key:
            continue
        phase, sid = key.split(".", 1)
        note = _step_attr(step, "note") or "none"
        execution = _step_attr(step, "execution") or {}
        is_transactional = isinstance(execution, dict) and execution.get("effect_mode") == "transactional"
        broker_res = (state.resources or {}).get("broker_test_plan") if key == "bug_bash.clone_plans_broker" else None
        has_valid_broker_checkpoint = (
            isinstance(broker_res, dict)
            and broker_res.get("status") == "created"
            and bool(broker_res.get("plan_id"))
            and not any(
                isinstance(r, dict) and r.get("category") == "Other UI Automation"
                for r in (((broker_res.get("source") or {}).get("scenario_projection") or {}).get("triage") or [])
            )
        )
        if is_transactional and (has_valid_broker_checkpoint or key != "bug_bash.clone_plans_broker"):
            ops_n = len((broker_res or {}).get("operations") or {}) if isinstance(broker_res, dict) else 0
            plan_info = (
                f" (plan {broker_res.get('plan_id')}, {ops_n} checkpointed op(s))"
                if isinstance(broker_res, dict) and broker_res.get("plan_id")
                else ""
            )
            findings.append(_finding(
                f"resumable_running:{key}",
                "warning",
                f"Step {sid} paused mid-run with a resumable checkpoint",
                (
                    f"{key} was interrupted while running{plan_info}. Its checkpoint is intact — "
                    "running Drain will resume from the last checkpointed operation without duplicating work."
                ),
                phase=phase,
                step=sid,
                unblock_action={
                    "type": "drain",
                    "label": f"Resume {sid} via Drain",
                    "description": (
                        f"Runs a drain pass so {key} resumes cleanly from its saved checkpoint "
                        "without discarding already-created ADO resources."
                    ),
                },
            ))
            continue
        findings.append(_finding(
            f"stuck_running:{key}",
            "critical",
            f"Step {sid} is stuck in running state",
            (
                f"{key} is marked running (likely interrupted mid-execution or after a restart). "
                f"Note: {note}. Resetting and rerunning will start a clean attempt."
            ),
            phase=phase,
            step=sid,
            unblock_action={
                "type": "rerun_step",
                "phase": phase,
                "step": sid,
                "prior_writer_stopped": True,
                "reason": f"Unblock stuck running step {key} flagged by Health Auditor",
                "label": f"Reset & Rerun {sid}",
                "description": (
                    f"Marks the interrupted runner stopped and resets {key} to pending so it "
                    "re-runs cleanly from current evidence."
                ),
            },
        ))
    return findings


def _check_blocked_steps(state: ReleaseState) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for key, step in sorted((state.steps or {}).items()):
        if _step_attr(step, "status") != "blocked" or "." not in key:
            continue
        phase, sid = key.split(".", 1)
        note = str(_step_attr(step, "note") or "").strip()
        low = note.lower()
        if sid == "auth_ecs_ui" and ("apk" in low or "mismatch" in low or "444678" in low):
            action: dict[str, Any] = {
                "type": "queue_auth_ui_tests",
                "label": "Queue Auth UI Tests (444678) for RC APK",
                "description": (
                    "Queues pipeline 444678 pinned to the release working branch and exact RC APK, "
                    "clearing any stale build pin."
                ),
            }
        else:
            action = {
                "type": "rerun_step",
                "phase": phase,
                "step": sid,
                "reason": f"Unblock {key} after resolving blocker",
                "label": f"Rerun {sid}",
                "description": (
                    f"Resets {key} to pending and re-runs it cleanly through the orchestrator kernel."
                ),
            }
        findings.append(_finding(
            f"blocked_step:{key}",
            "critical",
            f"Step {sid} is blocked",
            note or f"{key} is blocked and cannot advance until unblocked.",
            phase=phase,
            step=sid,
            unblock_action=action,
        ))
    return findings


def _check_stale_broker_plan(state: ReleaseState) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    res = (state.resources or {}).get("broker_test_plan")
    if not isinstance(res, dict):
        return findings
    plan_id = res.get("plan_id")
    status = res.get("status")
    source = res.get("source") if isinstance(res.get("source"), dict) else {}
    sp = source.get("scenario_projection") if isinstance(source.get("scenario_projection"), dict) else {}
    triage = sp.get("triage") if isinstance(sp.get("triage"), list) else []
    other_ui = sum(1 for row in triage if isinstance(row, dict) and row.get("category") == "Other UI Automation")
    if other_ui > 0:
        plan_name = str(res.get("plan_name") or "")
        action: dict[str, Any] = {
            "type": "rerun_step",
            "phase": "bug_bash",
            "step": "clone_plans_broker",
            "prior_writer_stopped": True,
            "reason": (
                f"Reset Broker plan checkpoint ({plan_id}): {other_ui} UI failure(s) were "
                "misclassified as 'Other UI Automation'"
            ),
            "label": "Reset & Rerun clone_plans_broker",
            "description": (
                "Clears the stale broker_test_plan checkpoint so clone_plans_broker rebuilds with "
                "the fixed UI Automation category and ADO configs (292/294/328)."
            ),
        }
        if isinstance(plan_id, int) and plan_id > 0 and "[TEST]" in plan_name:
            action["delete_ado_plan_id"] = plan_id
            action["label"] = f"Delete [TEST] Plan {plan_id} & Reset Broker Clone"
            action["description"] = (
                f"Deletes the partial [TEST] ADO plan {plan_id} and resets clone_plans_broker so "
                "Auto-Drain creates a clean plan with the fixed UI Automation configs."
            )
        findings.append(_finding(
            "stale_broker_plan_other_ui",
            "warning",
            f"Broker plan {plan_id or '?'} has {other_ui} misrouted 'Other UI Automation' failure(s)",
            (
                f"resources.broker_test_plan (status={status}, plan_id={plan_id}) contains "
                f"{other_ui} failure(s) bucketed under 'Other UI Automation'. Resetting "
                "clone_plans_broker will re-classify them with the updated route_suite parser."
            ),
            phase="bug_bash",
            step="clone_plans_broker",
            unblock_action=action,
        ))
    return findings


def _check_auth_apk_binding(state: ReleaseState) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    rcs = (state.pipeline_runs or {}).get("rcs") or []
    if not rcs or not isinstance(rcs[-1], dict):
        return findings
    rc = rcs[-1]
    auth = rc.get("auth") if isinstance(rc.get("auth"), dict) else {}
    build = auth.get("build") if isinstance(auth.get("build"), dict) else {}
    test = auth.get("test") if isinstance(auth.get("test"), dict) else {}
    apk_id = build.get("run_id")
    tested_apk = test.get("apk_build_id") or test.get("consumed_apk_build_id")
    if apk_id and tested_apk and str(apk_id) != str(tested_apk):
        findings.append(_finding(
            "auth_apk_mismatch",
            "critical",
            f"Authenticator UI tests ran on APK {tested_apk} instead of RC APK {apk_id}",
            (
                f"The captured Authenticator UI test run ({test.get('run_id')}) tested APK "
                f"{tested_apk}, which does not match RC build APK {apk_id}."
            ),
            phase="build_verify",
            step="auth_ecs_ui",
            unblock_action={
                "type": "queue_auth_ui_tests",
                "label": "Queue Auth UI Tests (444678) for RC APK",
                "description": (
                    f"Queues pipeline 444678 pinned to the RC working branch and RC APK {apk_id}."
                ),
            },
        ))
    return findings


def _check_ui_assignment_errors(state: ReleaseState) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    step = state.get_step("bug_bash", "ui_test_status")
    data = step.data if isinstance(step.data, dict) else {}
    if not data:
        return findings
    broker_errs = ((data.get("broker") or {}).get("assignment_errors")) or []
    auth_errs = ((data.get("auth") or {}).get("assignment_errors")) or []
    monthly_errs = data.get("monthly_assignment_errors") or []
    total_errs = len(broker_errs) + len(auth_errs) + len(monthly_errs)
    if total_errs > 0:
        findings.append(_finding(
            "ui_assignment_errors",
            "warning",
            f"{total_errs} failed UI test(s) could not be assigned a Current Tester",
            (
                f"ui_test_status recorded {len(broker_errs)} Broker, {len(auth_errs)} Auth, and "
                f"{len(monthly_errs)} Monthly tester assignment error(s). Rerunning ui_test_status "
                "retries Current Tester assignment without overwriting passed/manual outcomes."
            ),
            phase="bug_bash",
            step="ui_test_status",
            unblock_action={
                "type": "rerun_step",
                "phase": "bug_bash",
                "step": "ui_test_status",
                "reason": f"Retry {total_errs} incomplete failed-point Current Tester assignment(s)",
                "label": "Rerun ui_test_status",
                "description": (
                    "Re-runs ui_test_status to retry Current Tester assignments on failed points "
                    "while preserving already-applied outcomes."
                ),
            },
        ))
    return findings


def _check_idle_ready_steps(orch) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    if getattr(orch.state, "halted", False):
        return findings
    try:
        ready = orch.ready_auto_steps() if hasattr(orch, "ready_auto_steps") else []
    except Exception:
        ready = []
    if ready:
        labels = ", ".join(f"{p}.{s}" for p, s in ready[:5])
        findings.append(_finding(
            "idle_ready_steps",
            "info",
            f"{len(ready)} automatic step(s) ready to run",
            f"Ready automatic steps waiting for next drain: {labels}.",
            phase=ready[0][0],
            step=ready[0][1],
            unblock_action={
                "type": "drain",
                "label": "Run Drain Now",
                "description": "Triggers an orchestrator drain pass to execute ready automatic steps.",
            },
        ))
    return findings


def _read_recent_drains(runs_root: Path | None, release_id: str, limit: int = 8) -> list[dict[str, Any]]:
    if not runs_root:
        return []
    path = Path(runs_root) / release_id / "drain-runs.jsonl"
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for raw in lines[-limit:]:
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        executed = [
            {
                "step": e.get("step"),
                "from": e.get("from_status"),
                "to": e.get("to_status"),
                "note": str(e.get("note") or "")[:180],
            }
            for e in (item.get("executed_steps") or [])[:6]
            if isinstance(e, dict)
        ]
        waiting = [
            {
                "step": w.get("step"),
                "category": w.get("category"),
                "waiting_minutes": w.get("waiting_minutes"),
                "reason": str(w.get("reason") or "")[:180],
            }
            for w in ((item.get("waiting") or {}).get("items") or [])[:5]
            if isinstance(w, dict)
        ]
        out.append({
            "started_at": item.get("started_at"),
            "trigger": item.get("trigger"),
            "status": item.get("status"),
            "duration_ms": item.get("duration_ms"),
            "missed_slot_count": item.get("missed_slot_count"),
            "executed_steps": executed,
            "waiting": waiting,
            "risk": (item.get("risk") or {}).get("level"),
        })
    return out


def _collect_task_attempts_summary(state: ReleaseState) -> dict[str, dict[str, Any]]:
    summary: dict[str, dict[str, Any]] = {}
    for key, raw in sorted((getattr(state, "task_attempts", None) or {}).items()):
        if not isinstance(raw, dict):
            continue
        params = raw.get("parameters") if isinstance(raw.get("parameters"), dict) else {}
        non_empty_params = {k: v for k, v in params.items() if v not in (None, "", [], {})}
        attempt = raw.get("attempt") or raw.get("count") or 1
        if non_empty_params or (isinstance(attempt, int) and attempt > 1):
            summary[key] = {
                "attempt": attempt,
                "parameters": non_empty_params,
                **({"reason": str(raw.get("reason") or "")[:160]} if raw.get("reason") else {}),
            }
    return summary


def _collect_phase_metrics(state: ReleaseState) -> dict[str, Any]:
    from tools import pipelines as P

    rcs = (state.pipeline_runs or {}).get("rcs") or []
    latest_rc = rcs[-1] if rcs and isinstance(rcs[-1], dict) else {}
    phase2: dict[str, Any] = {"rc": latest_rc.get("rc")}
    for slot in ("ecs", "local"):
        leg = latest_rc.get(slot)
        if not isinstance(leg, dict):
            continue
        rates = {}
        try:
            from tools.pipelines import test_evidence as TE
            normalized = TE.report_snapshot(leg)
            norm_tests = normalized.get("tests") if isinstance(normalized, dict) else None
            if isinstance(norm_tests, dict):
                rates = {
                    cat: {"passed": v.get("passed"), "failed": v.get("failed"), "pass_pct": v.get("pass_pct")}
                    for cat, v in P.category_pass_rates(norm_tests).items()
                }
        except Exception:
            rates = {}
        phase2[f"mrwp_{slot}"] = {
            "run_id": leg.get("run_id"),
            "complete": leg.get("complete"),
            "category_pass_rates": rates,
            "failed_stages": leg.get("failed_stages") or [],
        }

    auth = latest_rc.get("auth") if isinstance(latest_rc.get("auth"), dict) else {}
    auth_test = auth.get("test") if isinstance(auth.get("test"), dict) else {}
    if auth_test:
        suites = auth_test.get("suites") if isinstance(auth_test.get("suites"), dict) else {}
        suite_rates = {}
        for sname, sdata in suites.items():
            if isinstance(sdata, dict):
                passed = sdata.get("passed")
                total = sdata.get("total")
                rate = sdata.get("pass_rate")
                if rate is None and isinstance(passed, (int, float)) and isinstance(total, (int, float)) and total > 0:
                    rate = round((passed / total) * 100.0, 1)
                suite_rates[sname] = {
                    "passed": passed,
                    "failed": sdata.get("failed"),
                    "total": total,
                    "pass_rate": rate,
                }
        phase2["auth_test"] = {
            "run_id": auth_test.get("run_id"),
            "apk_build_id": auth_test.get("apk_build_id"),
            "complete": auth_test.get("complete"),
            "suites": suite_rates,
        }

    rc_gen = state.get_step("build_verify", "rc_report_generate")
    rc_gen_data = _step_attr(rc_gen, "data") or {}
    if isinstance(rc_gen_data, dict) and rc_gen_data:
        phase2["rc_report_generate"] = {
            "rc": rc_gen_data.get("rc"),
            "generated_at": rc_gen_data.get("generated_at"),
            "failure_owners_count": len(rc_gen_data.get("failure_owners") or {}),
        }

    phase3: dict[str, Any] = {}
    broker_res = (state.resources or {}).get("broker_test_plan")
    if isinstance(broker_res, dict):
        sp = ((broker_res.get("source") or {}).get("scenario_projection") or {})
        triage = sp.get("triage") if isinstance(sp.get("triage"), list) else []
        cats: dict[str, int] = {}
        cfgs: dict[str, int] = {}
        for row in triage:
            if not isinstance(row, dict):
                continue
            c = str(row.get("category") or "unknown")
            cats[c] = cats.get(c, 0) + 1
            ck = f"{row.get('flight')}:{row.get('config_id')}"
            cfgs[ck] = cfgs.get(ck, 0) + 1
        phase3["broker_test_plan"] = {
            "status": broker_res.get("status"),
            "plan_id": broker_res.get("plan_id"),
            "plan_name": broker_res.get("plan_name"),
            "triage_categories": cats,
            "triage_configs": cfgs,
        }

    uts = state.get_step("bug_bash", "ui_test_status")
    uts_data = _step_attr(uts, "data") or {}
    if isinstance(uts_data, dict) and uts_data:
        bdata = uts_data.get("broker") if isinstance(uts_data.get("broker"), dict) else {}
        adata = uts_data.get("auth") if isinstance(uts_data.get("auth"), dict) else {}
        phase3["ui_test_status"] = {
            "fill_status": uts_data.get("fill_status"),
            "broker_failed": len(bdata.get("failed_case_ids") or []),
            "broker_assigned_testers": bdata.get("assigned_testers") or {},
            "broker_assignment_errors": len(bdata.get("assignment_errors") or []),
            "auth_failed": len(adata.get("failed_case_ids") or []),
            "auth_assigned_testers": adata.get("assigned_testers") or {},
            "auth_assignment_errors": len(adata.get("assignment_errors") or []),
            "monthly_assignment_errors": len(uts_data.get("monthly_assignment_errors") or []),
        }

    return {"phase2": phase2, "phase3": phase3}


def build_audit_prompt(
    state: ReleaseState,
    deterministic_findings: list[dict[str, Any]],
    recent_events: list[dict[str, Any]],
    recent_drains: list[dict[str, Any]] | None = None,
) -> str:
    """Build a compact, high-signal structured prompt for the Copilot AI Health Auditor."""
    active_or_done_steps = []
    invalidated_by_reason: dict[str, int] = {}
    for key, step in sorted((state.steps or {}).items()):
        st_status = _step_attr(step, "status")
        st_note = str(_step_attr(step, "note") or "").strip()
        if st_status == "pending":
            if st_note.startswith("Invalidated:"):
                invalidated_by_reason[st_note[:160]] = invalidated_by_reason.get(st_note[:160], 0) + 1
            continue
        active_or_done_steps.append({
            "step": key,
            "status": st_status,
            "note": st_note[:220],
        })
    rcs = (state.pipeline_runs or {}).get("rcs") or []
    latest_rc = rcs[-1] if rcs and isinstance(rcs[-1], dict) else {}
    rc_compact = {
        "rc": latest_rc.get("rc"),
        "ecs": {k: (latest_rc.get("ecs") or {}).get(k) for k in ("run_id", "complete", "result")},
        "local": {k: (latest_rc.get("local") or {}).get(k) for k in ("run_id", "complete", "result")},
        "auth_build": {
            k: ((latest_rc.get("auth") or {}).get("build") or {}).get(k)
            for k in ("run_id", "build_number", "complete", "result")
        },
        "auth_test": {
            k: ((latest_rc.get("auth") or {}).get("test") or {}).get(k)
            for k in ("run_id", "complete", "result", "apk_build_id")
        },
    }
    compact_events = [
        {k: ev.get(k) for k in ("ts", "event", "phase", "step", "driver", "status", "reason") if ev.get(k) is not None}
        for ev in recent_events[-15:]
    ]
    payload = {
        "release_id": state.release_id,
        "owner_email": state.owner_email,
        "halted": getattr(state, "halted", False),
        "latest_rc": rc_compact,
        "metrics": _collect_phase_metrics(state),
        "task_attempts": _collect_task_attempts_summary(state),
        "steps": active_or_done_steps,
        "invalidated_pending_summary": invalidated_by_reason,
        "deterministic_findings": deterministic_findings,
        "recent_drains": recent_drains or [],
        "recent_events": compact_events,
    }
    return (
        "You are the Release Health Auditor for the Android Auth Release Orchestrator.\n"
        "Inspect the compact release state, recent events, and deterministic findings below.\n"
        "Identify ONLY genuine, actionable anomalies or erroneous states NOT already covered by "
        "`deterministic_findings` (for example: repeated retry loops, conflicting step notes, "
        "stuck pipelines/gates, or mismatched versions/bindings). If everything looks healthy "
        "beyond the deterministic findings, return an empty `findings` list.\n\n"
        "For any finding that can be unblocked in Release Console, attach an `unblock_action` using "
        "ONLY one of these allowlisted types:\n"
        '- `{"type": "rerun_step", "phase": "<phase>", "step": "<step>", "reason": "<short reason>", '
        '"prior_writer_stopped": false, "label": "<button text>", "description": "<what this does>"}`\n'
        '- `{"type": "retry_step", "phase": "<phase>", "step": "<step>", "label": "<button text>", "description": "<what this does>"}`\n'
        '- `{"type": "queue_auth_ui_tests", "label": "Queue Auth UI Tests (444678) for RC APK", "description": "<what this does>"}`\n'
        '- `{"type": "drain", "label": "Run Drain Now", "description": "<what this does>"}`\n'
        '- `{"type": "open_url", "url": "https://...", "label": "<button text>", "description": "<what this does>"}`\n\n'
        "Return STRICT JSON ONLY (no markdown fences) with schema:\n"
        '{"summary": "<1-sentence overall health summary>", "findings": ['
        '{"id": "ai_<slug>", "severity": "critical|warning|info", "phase": "<phase or null>", '
        '"step": "<step or null>", "title": "<short title>", "detail": "<concise explanation>", '
        '"unblock_action": <object or null>}]}\n\n'
        "RELEASE STATE JSON:\n"
        + json.dumps(payload, indent=2, default=str)
    )


def merge_ai_findings(
    deterministic_findings: list[dict[str, Any]],
    ai_payload: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], str]:
    """Merge validated Copilot AI findings with deterministic findings (deduplicated)."""
    merged = list(deterministic_findings)
    seen_ids = {f["id"] for f in merged}
    seen_step_titles = {(f.get("phase"), f.get("step"), f.get("title", "").lower()) for f in merged}
    ai_summary = ""
    if isinstance(ai_payload, dict):
        ai_summary = str(ai_payload.get("summary") or "").strip()
        for raw in (ai_payload.get("findings") or []):
            if not isinstance(raw, dict):
                continue
            title = str(raw.get("title") or "").strip()
            detail = str(raw.get("detail") or "").strip()
            if not title or not detail:
                continue
            fid = str(raw.get("id") or f"ai_{len(merged) + 1}").strip()
            phase = str(raw.get("phase") or "").strip() or None
            step = str(raw.get("step") or "").strip() or None
            if fid in seen_ids or (phase, step, title.lower()) in seen_step_titles:
                continue
            seen_ids.add(fid)
            seen_step_titles.add((phase, step, title.lower()))
            merged.append(_finding(
                fid,
                str(raw.get("severity") or "warning").lower(),
                title,
                detail,
                phase=phase,
                step=step,
                source="copilot",
                unblock_action=raw.get("unblock_action"),
            ))
    merged.sort(key=lambda f: (_SEVERITY_RANK.get(f["severity"], 9), f["id"]))
    return merged, ai_summary


def audit_release(
    state: ReleaseState,
    *,
    orch=None,
    runs_root: Path | None = None,
) -> dict[str, Any]:
    """Run deterministic health checks and build the Copilot AI audit payload."""
    findings: list[dict[str, Any]] = []
    findings.extend(_check_stuck_running_steps(state))
    findings.extend(_check_blocked_steps(state))
    findings.extend(_check_stale_broker_plan(state))
    findings.extend(_check_auth_apk_binding(state))
    findings.extend(_check_ui_assignment_errors(state))
    if orch is not None:
        findings.extend(_check_idle_ready_steps(orch))
    findings.sort(key=lambda f: (_SEVERITY_RANK.get(f["severity"], 9), f["id"]))

    recent_events = _read_recent_events(runs_root, state.release_id)
    recent_drains = _read_recent_drains(runs_root, state.release_id)
    critical_n = sum(1 for f in findings if f["severity"] == "critical")
    warning_n = sum(1 for f in findings if f["severity"] == "warning")
    if critical_n:
        summary = f"{critical_n} critical issue(s) need attention" + (f" ({warning_n} warning)" if warning_n else "")
    elif warning_n:
        summary = f"{warning_n} warning(s) detected"
    elif findings:
        summary = f"{len(findings)} informational note(s)"
    else:
        summary = "Release state looks healthy — no anomalies detected."

    return {
        "release_id": state.release_id,
        "audited_at": datetime.now(timezone.utc).isoformat(),
        "healthy": critical_n == 0 and warning_n == 0,
        "counts": {
            "critical": critical_n,
            "warning": warning_n,
            "info": sum(1 for f in findings if f["severity"] == "info"),
        },
        "summary": summary,
        "findings": findings,
        "ai_prompt": build_audit_prompt(state, findings, recent_events, recent_drains),
    }
