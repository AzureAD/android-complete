# Copyright (c) Microsoft Corporation. All rights reserved.
"""Shared CCD validation logic for both `check-ccd` CLI and the `ccd_confirmed` readiness verifier."""
from __future__ import annotations

from datetime import date
from typing import Any

from orchestrator import cli_common as C
from orchestrator import schedule
from tools import checks


def evaluate_ccd(state, *, as_of: date | None = None) -> dict[str, Any]:
    """Evaluate whether `state.ccd` is temporally viable and reconciled with pipeline 3155.

    Updates `state.ccd_conflict` in-place when pipeline reconciliation succeeds.
    Returns a structured dict matching `check-ccd --json`, plus human-readable
    `message` and `checks` breakdown for the readiness verifier.
    """
    out: dict[str, Any] = {
        "release": state.release_id,
        "ccd": state.ccd,
        "ccd_source": state.ccd_source,
        "override": None,
        "ccd_conflict": None,
        "status": "unset",
        "state_changed": False,
    }
    if not state.ccd:
        out["message"] = "No CCD set for this release (release id isn't YYYY-MM). Use set-ccd."
        out["checks"] = [{"name": "CCD date", "ok": False, "detail": "unset"}]
        return out

    uses_3155 = state.scope.uses_pipeline_3155
    recon = "match"
    src = C.ccd_source() if uses_3155 else {}
    pipeline_id = src.get("pipeline_id") if uses_3155 else None
    override_detail = (
        "no pipeline source configured"
        if uses_3155
        else "not applicable (this release mode does not use Pipeline 3155)"
    )
    if uses_3155 and pipeline_id:
        ok, val, detail = checks.read_pipeline_variable(
            src["org"], src["project"], pipeline_id, src["override_variable"]
        )
        if not ok:
            recon = "unreadable"
            out["detail"] = detail
            override_detail = f"unreadable: {detail}"
        else:
            out["override"] = val or None
            conflict = schedule.pipeline_conflict(state.release_id, val, state.ccd)
            if conflict:
                recon = "conflict"
                out["ccd_conflict"] = conflict.isoformat()
                if state.ccd_conflict != conflict.isoformat():
                    state.ccd_conflict = conflict.isoformat()
                    out["state_changed"] = True
                override_detail = f"override={conflict.isoformat()} differs from CCD {state.ccd}"
            else:
                if state.ccd_conflict is not None:
                    state.ccd_conflict = None
                    out["state_changed"] = True
                override_detail = f"override={val}" if val else "no override (matches default)"

    eff_as_of = as_of or schedule.today()
    ccd_d = schedule.parse_date(state.ccd)
    via = schedule.ccd_viability(ccd_d, eff_as_of) if ccd_d else {}
    out.update({
        "today": eff_as_of.isoformat(),
        **{k: via.get(k) for k in ("days_to_ccd", "phase0_open", "runway_days", "compressed")},
    })
    manual_in_current_month = bool(
        ccd_d
        and state.ccd_source == "manual"
        and (ccd_d.year, ccd_d.month) == (eff_as_of.year, eff_as_of.month)
    )
    is_invalid_past = bool(via.get("past")) and not manual_in_current_month
    out["status"] = "past" if is_invalid_past else recon

    when = schedule.humanize_delta(via.get("days_to_ccd", 0)) if via else ""
    warn = (
        f"  ⚠ Phase 0 is compressed: only {via.get('runway_days')} of the normal "
        f"{via.get('normal_window', 7)} prep days remain."
        if via.get("compressed")
        else ""
    )
    messages = {
        "match": f"CCD {state.ccd} ({when}) is future-dated and reconciled with the pipeline.{warn}",
        "past": (
            f"⛔ CCD {state.ccd} is in the PAST ({when}) — reschedule to a future date "
            "with set-ccd before proceeding."
        ),
        "conflict": (
            f"⚠ Pipeline override {out['ccd_conflict']} DIFFERS from CCD {state.ccd} "
            f"({when}) — reconcile with set-ccd before proceeding.{warn}"
        ),
        "unreadable": (
            f"Couldn't read the pipeline override to validate CCD {state.ccd} "
            f"({out.get('detail', '')}). Confirm the CCD manually.{warn}"
        ),
        "unset": "No CCD set.",
    }
    out["message"] = messages[out["status"]]
    out["checks"] = [
        {
            "name": "CCD date",
            "ok": not is_invalid_past,
            "detail": f"{state.ccd} ({state.ccd_source or 'default'}, {when})" if when else str(state.ccd),
        },
        {
            "name": f"Pipeline {pipeline_id} override" if pipeline_id else "Pipeline override",
            "ok": recon == "match",
            "detail": override_detail,
        },
    ]
    return out
