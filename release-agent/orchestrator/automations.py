"""Per-release unified background scheduler planning + cleanup (`release-drainer`).

`config/automations.yaml` declares the optional per-release `release-drainer`
schedule (`daily_window: "07:00-19:00/2h"`, `cleanup_when: release_done`) executed
natively by the Release Console scheduler (or external cron runner).
"""
from __future__ import annotations

import os
from datetime import datetime, time as _time, timezone

import yaml

import steps as steps_pkg
from orchestrator import schedule

_CLEANUP_RULES = {"release_done", "manual"}


def _cleanup_rules(value) -> list:
    return list(value) if isinstance(value, list) else [value]


def _valid_cleanup_rule(rule) -> bool:
    return isinstance(rule, str) and rule in _CLEANUP_RULES


def _parse_daily_window(value) -> tuple[int, int, int, int] | None:
    """Parse `'HH:MM-HH:MM/<N>h'` -> `(start_hour, end_hour, step_hours, minute)`."""
    if not isinstance(value, str) or "/" not in value or "-" not in value:
        return None
    span, _, step_part = value.strip().partition("/")
    if not step_part.endswith("h") or not step_part[:-1].isdigit():
        return None
    step_hours = int(step_part[:-1])
    start_s, _, end_s = span.partition("-")
    try:
        if len(start_s) != 5 or len(end_s) != 5:
            return None
        t0 = datetime.strptime(start_s, "%H:%M")
        t1 = datetime.strptime(end_s, "%H:%M")
    except ValueError:
        return None
    if step_hours < 1 or t0.minute != t1.minute or t1.hour < t0.hour:
        return None
    return t0.hour, t1.hour, step_hours, t0.minute


def automations_path(config_path: str) -> str:
    """`config/automations.yaml` sits next to `phases.yaml` (`config_path`)."""
    return os.path.join(os.path.dirname(config_path), "automations.yaml")


def _definition_document(config_path: str) -> dict:
    try:
        with open(automations_path(config_path), "r", encoding="utf-8") as fh:
            doc = yaml.safe_load(fh)
    except (OSError, yaml.YAMLError) as exc:
        raise ValueError("Cannot read canonical automation definitions") from exc
    if (
        not isinstance(doc, dict)
        or doc.get("version") != 2
        or set(doc) != {"version", "automations"}
        or not isinstance(doc["automations"], list)
        or not doc["automations"]
        or any(
            not isinstance(d, dict)
            or not isinstance(d.get("slug"), str)
            or not d["slug"].strip()
            or not isinstance(d.get("steps", []), list)
            or any(not isinstance(step, str) for step in d.get("steps", []))
            for d in doc["automations"]
        )
    ):
        raise ValueError("Invalid canonical automation definitions; explicit version-2 data required")
    return doc


def load_defs(config_path: str) -> list:
    return [
        {**dict(item), "steps": list(item.get("steps") or ())}
        for item in _definition_document(config_path)["automations"]
    ]


def phase_label(config_path: str, phase_id: str) -> str:
    """Display name of a phase from `phases.yaml` (or `'Release-wide'` when unset)."""
    if not phase_id:
        return "Release-wide"
    try:
        with open(config_path, "r", encoding="utf-8") as fh:
            doc = yaml.safe_load(fh) or {}
        for p in (doc.get("phases") or []):
            if p.get("id") == phase_id:
                return p.get("name") or phase_id
    except (OSError, yaml.YAMLError):
        pass
    return phase_id


def automation_name(release: str, scope: str, label: str) -> str:
    """Standard automation title: `'<release-id> · <scope> — <label>'`."""
    scope = (scope or "Release-wide").strip()
    return f"{release} · {scope} — {str(label).strip()}"


def fire_at(phase_id: str, step_id: str):
    """Public: the `fire_at_local` (`HH:MM`) a step declares, or `None`."""
    mod = steps_pkg.get_step(phase_id, step_id)
    if mod is None:
        return None
    return (getattr(mod, "CONFIG", {}) or {}).get("fire_at_local")


def validate(config_path: str) -> list:
    """Validate `config/automations.yaml` definitions (returns list of problem strings)."""
    problems = []
    defs = load_defs(config_path)
    slugs = set()
    allowed_keys = {
        "slug", "label", "phase", "scope", "steps",
        "daily_window", "cleanup_when", "purpose",
    }
    for d in defs:
        slug = d.get("slug", "?")
        if slug in slugs:
            problems.append(f"duplicate automation slug '{slug}'")
        slugs.add(slug)
        if set(d) - allowed_keys:
            problems.append(f"automation '{slug}' has unknown settings")
        if _parse_daily_window(d.get("daily_window")) is None:
            problems.append(
                f"automation '{slug}' has invalid/missing daily_window {d.get('daily_window')!r} (expected HH:MM-HH:MM/<N>h)"
            )
        rules = _cleanup_rules(d.get("cleanup_when"))
        if not rules or not all(_valid_cleanup_rule(rule) for rule in rules):
            problems.append(f"automation '{slug}' has invalid/missing cleanup_when")
    return problems


def daily_window_slots(window_spec: str = "07:00-19:00/2h") -> tuple[tuple[int, int], ...]:
    """Return ordered `(hour, minute)` local slot tuples for a `'HH:MM-HH:MM/<N>h'` window."""
    parsed = _parse_daily_window(window_spec)
    if parsed is None:
        raise ValueError(f"Invalid daily_window specification: {window_spec!r}")
    start_h, end_h, step_h, minute = parsed
    return tuple((h, minute) for h in range(start_h, end_h + 1, step_h))


def _daily_window_cron(
    window_spec: str,
    *,
    owner_timezone=None,
    scheduler_timezone=None,
    now=None,
) -> str:
    """Compile a recurring daily window (`07:00-19:00/2h`) into a standard cron schedule."""
    parsed = _parse_daily_window(window_spec)
    if parsed is None:
        raise ValueError(f"Invalid daily_window specification: {window_spec!r}")
    start_h, end_h, step_h, minute = parsed
    if not owner_timezone or not scheduler_timezone or owner_timezone == scheduler_timezone:
        hour_expr = f"{start_h}-{end_h}/{step_h}" if step_h > 1 else f"{start_h}-{end_h}"
        return f"cron: {minute} {hour_expr} * * *"
    owner = schedule.get_tz(owner_timezone)
    host = schedule.get_tz(scheduler_timezone)
    if owner is None or host is None:
        raise ValueError("Owner and scheduler host IANA timezones must both be available")
    ref_utc = now if (now is not None and now.tzinfo is not None) else datetime.now(timezone.utc)
    ref_date = ref_utc.astimezone(owner).date()
    host_pts = [
        datetime.combine(ref_date, _time(h, minute), owner).astimezone(host)
        for h in range(start_h, end_h + 1, step_h)
    ]
    mins = sorted({dt.minute for dt in host_pts})
    hrs = sorted({dt.hour for dt in host_pts})
    return f"cron: {','.join(map(str, mins))} {','.join(map(str, hrs))} * * *"


def drainer_command_for(release: str) -> str:
    """Canonical native CLI command executed by the Release Console background drainer."""
    return f"python -m orchestrator.cli --scheduled drain --release {release} --trigger scheduled --deliver --json"


def plan(config_path: str, release: str, ccd: str, *, owner_timezone=None,
         scheduler_timezone=None, now=None) -> dict:
    """Concrete native scheduler specs for a release (`{release, ccd, problems, automations:[...]}`)."""
    problems = validate(config_path)
    defs = load_defs(config_path)
    scheduler_timezone = scheduler_timezone or schedule.detect_local_tz()
    ccd_date = schedule.parse_date(ccd) if ccd else None
    weekday = ccd_date.strftime("%A") if ccd_date else None

    out = []
    for d in defs:
        entry_problems = []
        slug = d.get("slug", "?")
        s_steps = d.get("steps", []) or []
        daily_window = d.get("daily_window")
        label = d.get("label", slug)
        scope = d.get("scope") or phase_label(config_path, d.get("phase"))
        name = automation_name(release, scope, label)
        slots = []
        try:
            sched = _daily_window_cron(
                daily_window,
                owner_timezone=owner_timezone,
                scheduler_timezone=scheduler_timezone,
                now=now,
            )
            slots = [f"{h:02d}:{m:02d}" for h, m in daily_window_slots(daily_window)]
        except ValueError as exc:
            sched = None
            entry_problems.append(str(exc))

        cmd = drainer_command_for(release)
        from orchestrator.registry import provider_spec
        prov_spec = None
        if sched:
            try:
                prov_spec = provider_spec({
                    "name": name,
                    "description": d.get("purpose", ""),
                    "command": cmd,
                    "schedule": sched,
                    "daily_window": daily_window,
                    "enabled": True,
                    "oneShot": False,
                    "triggerType": "schedule",
                })
            except ValueError as exc:
                entry_problems.append(str(exc))
        spec = {
            "slug": slug,
            "name": name,
            "phase": d.get("phase"),
            "steps": s_steps,
            "kind": "release-level",
            "purpose": d.get("purpose", ""),
            "fire_at": daily_window,
            "daily_window": daily_window,
            "slots": slots,
            "ccd_date": ccd_date.isoformat() if ccd_date else None,
            "weekday": weekday,
            "schedule": sched,
            "command": cmd,
            "one_shot": False,
            "optional": True,
            "cleanup_when": d.get("cleanup_when"),
            "provider_spec": prov_spec,
            "problems": entry_problems,
            "registration": {
                "name": name, "release": release, "purpose": d.get("purpose", ""),
                "steps": s_steps, "kind": "release-level", "schedule": sched, "slug": slug,
                "cleanup_when": d.get("cleanup_when"),
            },
        }
        out.append(spec)
    return {"release": release, "ccd": ccd, "problems": problems, "automations": out,
            "owner_timezone": owner_timezone, "scheduler_timezone": scheduler_timezone}


def ensure_reason(state, spec, config_path, selection=None, *, ignore_holds=False):
    """Why a declared optional accelerator is not eligible now; no provider calls or mutations."""
    if selection is None:
        from orchestrator.engine import Orchestrator
        selection = Orchestrator(config_path, state, step_defaults={}).scheduling()
    if selection.frontier is None or state.cancellation:
        return "The release is terminal; do not recreate its automations"
    if not ignore_holds and selection.suspension in ("halted", "denied", "blocked"):
        return "The release has an explicit hold; reconcile receipts but do not create workers"
    if "manual" in _cleanup_rules(spec["cleanup_when"]):
        return "Manual workers are not automatically ensured"
    target = {**spec["registration"], "id": None, "scope": "release", "status": "active"}
    cleanup = cleanup_plan(state, [target], config_path)
    if cleanup["problems"]:
        return "; ".join(cleanup["problems"])
    if cleanup["removals"]:
        return "The worker's objective is already complete; do not recreate it"
    return ""


def provisioning_obligations(state, entries: list[dict], config_path: str) -> dict:
    """Return optional background accelerators and any unresolved registry recoveries."""
    planned = plan(
        config_path, state.release_id, state.ccd, owner_timezone=state.timezone)
    by_slug = {
        entry.get("slug"): entry for entry in entries
        if entry.get("release") == state.release_id and entry.get("scope", "release") == "release"
    }
    from orchestrator.engine import Orchestrator
    selection = Orchestrator(config_path, state, step_defaults={}).scheduling()
    terminal = selection.frontier is None or bool(state.cancellation)
    optional, recoveries, active, ensure = [], [], [], []
    problems = list(planned["problems"])
    duplicates = {
        slug for slug in by_slug
        if sum(entry.get("slug") == slug and entry.get("release") == state.release_id
               and entry.get("scope", "release") == "release" for entry in entries) > 1
    }
    for spec in planned["automations"]:
        if terminal:
            continue
        if ensure_reason(state, spec, config_path, selection, ignore_holds=True):
            continue
        if spec["slug"] in duplicates:
            problems.append(f"{spec['slug']}: duplicate registry identities require reconciliation")
            continue
        problems.extend(f"{spec['slug']}: {problem}" for problem in spec["problems"])
        if not spec["problems"] and not ensure_reason(state, spec, config_path, selection):
            ensure.append(spec)
        existing = by_slug.get(spec["slug"])
        if existing is None or existing.get("status") in ("absent", "deleted", "abandoned"):
            if not spec["problems"]:
                optional.append(spec)
        elif existing.get("status") == "active" and existing.get("id"):
            active.append(spec["slug"])
        else:
            recoveries.append({
                "slug": spec["slug"],
                "key": existing.get("key"),
                "id": existing.get("id"),
                "status": existing.get("status"),
            })
    return {
        "release": state.release_id,
        "required": [],
        "optional": optional,
        "recoveries": recoveries,
        "active": active,
        "problems": problems,
        "ensure": ensure,
    }


def cleanup_plan(state, entries: list, config_path: str, *, now=None) -> dict:
    """Decide which registered automations reached their declared lifecycle end."""
    from orchestrator.engine import Orchestrator
    orch = Orchestrator(config_path, state, step_defaults={}, now=now)
    selection = orch.scheduling()
    release_terminal = selection.frontier is None or selection.status == "cancelled"
    terminal_reason = (
        "release cancelled"
        if selection.status == "cancelled"
        else "release complete"
    )
    removals, problems = [], []

    for entry in entries:
        rules = _cleanup_rules(entry.get("cleanup_when"))
        if "manual" in rules or entry.get("scope") == "shared":
            continue
        if entry.get("scope") != "release" or entry.get("release") != state.release_id:
            problems.append(f"{entry.get('id')}: explicit release scope required; owner recovery needed")
            continue
        if release_terminal:
            removals.append({
                "id": entry["id"], "name": entry["name"], "slug": entry.get("slug"),
                "cleanup_when": entry.get("cleanup_when"),
                "reason": f"{terminal_reason} (universal backstop)",
            })
            continue
        if selection.status == "halted":
            continue
        if not rules or not all(_valid_cleanup_rule(r) for r in rules):
            problems.append(f"{entry.get('id')}: invalid/missing cleanup_when; owner recovery required")
            continue
    removals.sort(key=lambda r: r["name"])
    return {"release": state.release_id, "removals": removals, "problems": problems}
