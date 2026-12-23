# Copyright (c) Microsoft Corporation. All rights reserved.
"""Microsoft Authenticator (Android) Play Store rollout status email composer & event-driven monitor.

Mirrors `orchestrator/status_email.py` (Phases 0–4 SDK partner comms) for Phases 5–7
(`rollout_start`, `monitor`, `partner`):
  - Uses the same polished HTML card shell, status pills, and `config/environment.yaml`
    profile routing:
      * `prod`: To `MAuthenticatorRel@microsoft.com`, CC `windevxeng@microsoft.com`
      * `test`: To `@owner`, CC `[]`, subject prefixed with `[TEST] `
  - Fires automatically during `drain` on meaningful rollout transitions (no daily spam):
      * Ring transitions: `100% Beta`, `5% Prod`, `25% Prod`, `50% Prod`, `100% Prod`,
        `100% Prod Bake Complete`, and `Partner Stores Complete`
      * Immediate HOLD alert when any `bake_*` step blocks (active IcM, Play rejection,
        or ANR spike) and HOLD-cleared update when resolved.
  - Also powers on-demand preview & send from the Release Console Partner Update modal
    once the release enters Phase 5+.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from typing import Any, Optional

from orchestrator import schedule, templating as T
from tools import pipelines as P

AUTH_ROLLOUT_PHASES = ("rollout_start", "monitor", "partner")

_PILL = {
    "complete":    ("✅ Done",        "#d1fadf", "#027a48"),
    "in_progress": ("🟡 In Progress", "#fef0c7", "#b54708"),
    "blocked":     ("🔴 HOLD",        "#fee4e2", "#b42318"),
    "not_started": ("⬜ Not Started", "#f2f4f7", "#475467"),
}


def _step(state, phase: str, step: str):
    try:
        return state.get_step(phase, step)
    except Exception:  # noqa: BLE001
        return None


def _is_done(state, phase: str, step: str) -> bool:
    rec = _step(state, phase, step)
    return bool(rec and rec.status in ("done", "skipped"))


def _fmt_long_date(d: date | None) -> str:
    if d is None:
        return ""
    return f"{d.strftime('%A')}, {d.strftime('%B')} {d.day}, {d.year}"


def _fmt_local_timestamp(raw: str | None, tz) -> str:
    dt = schedule.parse_iso_utc(raw)
    if dt is None:
        return ""
    local = dt.astimezone(tz) if (tz and dt.tzinfo) else dt
    hour12 = local.hour % 12 or 12
    ampm = "AM" if local.hour < 12 else "PM"
    tz_abbr = local.tzname() or ""
    tz_part = f" {tz_abbr}" if tz_abbr else ""
    return (
        f"{local.strftime('%A')}, {local.strftime('%B')} {local.day}, {local.year}, "
        f"{hour12}:{local.minute:02d}{ampm}{tz_part}"
    )


def _next_ring_eta(start_d: date | None, *, biz_days: int = 2, allow_friday: bool = False) -> date | None:
    if start_d is None:
        return None
    cur = start_d
    added = 0
    while added < max(1, int(biz_days)):
        cur = cur + timedelta(days=1)
        if cur.weekday() < 5:
            added += 1
    while not allow_friday and cur.weekday() == 4:
        cur = cur + timedelta(days=3)
    return cur


def _step_local_date(rec, tz) -> tuple[date | None, str]:
    """Return `(local_date, formatted_timestamp)` from a step's bake_started_at or completed_at."""
    if rec is None:
        return None, ""
    data = rec.data if isinstance(rec.data, dict) else {}
    raw = data.get("bake_started_at") or rec.completed_at
    if not raw:
        return None, ""
    dt = schedule.parse_iso_utc(raw)
    if dt is None:
        return None, ""
    local = dt.astimezone(tz) if (tz and dt.tzinfo) else dt
    return local.date(), _fmt_local_timestamp(raw, tz)


def _bake_telemetry_data(state, bake_step_id: str, bake_rec) -> dict[str, Any]:
    """Return observed telemetry dict for `monitor.<bake_step_id>`, falling back to the
    most recent archived attempt in `task_attempts.history` when the step was completed manually."""
    data = (bake_rec.data if (bake_rec and isinstance(bake_rec.data, dict)) else {}) or {}
    if data.get("adoption") or data.get("play_console") or data.get("checked_at"):
        return data
    attempts = getattr(state, "task_attempts", None)
    attempt = attempts.get(f"monitor.{bake_step_id}") if isinstance(attempts, dict) else None
    history = attempt.get("history") if isinstance(attempt, dict) else None
    if isinstance(history, list):
        for entry in reversed(history):
            step_snap = entry.get("step") if isinstance(entry, dict) else None
            hist_data = step_snap.get("data") if isinstance(step_snap, dict) else None
            if isinstance(hist_data, dict) and (
                hist_data.get("adoption") or hist_data.get("play_console") or hist_data.get("checked_at")
            ):
                return hist_data
    return data


def _format_adoption_note(
    state,
    bake_step_id: str,
    bake_rec,
    *,
    ring_label: str,
    fallback: str,
) -> str:
    data = _bake_telemetry_data(state, bake_step_id, bake_rec)
    parts: list[str] = []
    adoption = data.get("adoption")
    if isinstance(adoption, dict) and adoption.get("status") == "ok":
        ver_devs = adoption.get("version_devices")
        pct = adoption.get("adoption_pct")
        if ver_devs is not None and pct is not None:
            pool_lbl = "7d fleet" if adoption.get("mode") == "fleet_share" else "eligible pool"
            parts.append(f"Number of users: {int(ver_devs):,} ({pct}% of {pool_lbl}).")
    elif fallback:
        parts.append(fallback)
    elapsed = data.get("elapsed_business_days")
    req = data.get("required_business_days")
    if bake_rec and bake_rec.status == "in_flight" and elapsed is not None and req is not None:
        parts.append(f"Baking {elapsed}/{req} business day(s).")
    play = data.get("play_console")
    if isinstance(play, dict) and play.get("status") == "ok":
        st_lbl = play.get("lifecycle_state")
        anr = play.get("user_perceived_anr_rate_pct")
        if st_lbl:
            parts.append(f"Play: {st_lbl}" + (f" (ANR {anr}%)." if anr is not None else "."))
    icms = data.get("icms")
    if isinstance(icms, dict) and icms.get("status") == "ok":
        blocking = icms.get("blocking") or []
        if blocking:
            sample = "; ".join(f"IcM #{c.get('id')} (Sev{c.get('severity')})" for c in blocking[:2])
            parts.append(f"HOLD — active blocking {sample}.")
    return " ".join(parts) or f"{ring_label} update."


def resolve_auth_rollout_targets(
    *,
    owner_email: str | None,
    config_path: str | None = None,
    profile: str | None = None,
) -> tuple[list[str], list[str], str, list[str], list[str]]:
    """Return `(to, cc, subject_prefix, prod_to, prod_cc)` respecting `environment.yaml`."""
    from orchestrator import environment as env

    raw = env.load_raw_environment(config_path)
    prod_emails = ((raw.get("profiles") or {}).get("prod") or {}).get("emails") or {}
    prod_to = list(prod_emails.get("auth_rollout") or ["MAuthenticatorRel@microsoft.com"])
    prod_cc = list(prod_emails.get("auth_rollout_cc") or ["windevxeng@microsoft.com"])

    prof_name, prof = env.load_profile(config_path, profile)
    emails_cfg = prof.get("emails") or {}
    prefix = str(emails_cfg.get("subject_prefix") or "")
    if prefix and not prefix.endswith(" "):
        prefix += " "

    if prof_name != "prod":
        raw_to = emails_cfg.get("auth_rollout") or ["@owner"]
        raw_cc = emails_cfg.get("auth_rollout_cc") or []
        to_list = env.normalize_email_list(raw_to, owner_email=owner_email)
        cc_list = env.normalize_email_list(raw_cc, owner_email=owner_email)
    else:
        to_list = env.normalize_email_list(prod_to, owner_email=owner_email)
        cc_list = env.normalize_email_list(prod_cc, owner_email=owner_email)
    return to_list, cc_list, prefix, prod_to, prod_cc


def _build_progression_rows(state, tz, now_local: datetime) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build the 8 Release Progression rows + current milestone/hold metadata."""
    rings_spec = [
        ("beta_100", "Publishing to BETA 100%", ("rollout_start", "beta_play_store"), ("monitor", "bake_beta"), False),
        ("prod_5", "Publishing to PROD 5%", ("monitor", "prod_5_play_store"), ("monitor", "bake_prod_5"), False),
        ("prod_25", "Publishing to PROD 25%", ("monitor", "prod_25_play_store"), ("monitor", "bake_prod_25"), False),
        ("prod_50", "Publishing to PROD 50%", ("monitor", "prod_50_play_store"), ("monitor", "bake_prod_50"), True),
        ("prod_100", "Publishing to PROD 100%", ("monitor", "prod_100_play_store"), ("monitor", "bake_prod_100"), True),
    ]

    beta_rec = _step(state, "rollout_start", "beta_play_store")
    beta_date, _ = _step_local_date(beta_rec, tz)
    init_date = beta_date or now_local.date()

    # Track highest reached ring and any active HOLD across bake_* steps
    reached_label: str | None = None
    reached_key: str = "pre_rollout"
    active_hold: dict[str, str] | None = None

    ring_rows: list[dict[str, Any]] = []
    prev_ring_date: date | None = None
    prev_ring_started = False

    for key, label, promote_ref, bake_ref, allow_friday in rings_spec:
        p_rec = _step(state, *promote_ref)
        b_rec = _step(state, *bake_ref)
        p_done = bool(p_rec and p_rec.status in ("done", "skipped"))
        b_status = b_rec.status if b_rec else "pending"
        p_status = p_rec.status if p_rec else "pending"

        r_date, r_ts = _step_local_date(p_rec, tz)
        if not r_ts:
            r_date, r_ts = _step_local_date(b_rec, tz)

        if b_status == "blocked" or p_status == "blocked":
            row_status = "blocked"
            reason = str((b_rec.note if b_status == "blocked" else p_rec.note) or "Rollout on hold.")
            if active_hold is None:
                active_hold = {"key": key, "label": label.replace("Publishing to ", ""), "reason": reason}
            reached_key = key
            reached_label = label.replace("Publishing to ", "")
        elif p_done:
            row_status = "complete"
            reached_key = key
            reached_label = label.replace("Publishing to ", "")
            if key == "prod_100" and b_status in ("done", "skipped"):
                reached_key = "prod_100_baked"
        elif p_status in ("in_flight", "running"):
            row_status = "in_progress"
        else:
            row_status = "not_started"

        if r_ts:
            eta_str = r_ts
        elif prev_ring_started and prev_ring_date is not None and row_status == "not_started":
            next_eta = _next_ring_eta(prev_ring_date, biz_days=2, allow_friday=allow_friday)
            eta_str = _fmt_long_date(next_eta) if next_eta else "To be scheduled"
        else:
            eta_str = "To be scheduled"

        if row_status == "blocked":
            note = str((b_rec.note if b_status == "blocked" else p_rec.note) or "Rollout on hold.")
        elif key == "beta_100":
            if p_done:
                prod_started = _is_done(state, "monitor", "prod_5_play_store")
                base_note = (
                    "100% Beta Publishing succeeded."
                    if prod_started
                    else "100% Beta Publishing succeeded. Prod rollout has not started."
                )
                extra = _format_adoption_note(
                    state, bake_ref[1], b_rec,
                    ring_label="Beta 100%",
                    fallback="Rollout initiated — user count pending Play Store propagation.",
                )
                note = f"{base_note} {extra}".strip()
            else:
                note = "Number of users: TBD."
        elif p_done:
            note = _format_adoption_note(
                state, bake_ref[1], b_rec,
                ring_label=label,
                fallback="Rollout initiated — user count pending Play Store propagation.",
            )
            if key == "prod_100":
                note = f"{note} Triggers nGMS publishing."
        else:
            note = "Number of users: TBD." + (" Triggers nGMS publishing." if key == "prod_100" else "")

        ring_rows.append({
            "id": key,
            "step": label,
            "status": row_status,
            "date": eta_str,
            "notes": note,
        })
        prev_ring_started = p_done and row_status != "blocked"
        prev_ring_date = r_date

    # Partner stores row (Phase 7)
    partner_steps = [("partner", "china"), ("partner", "samsung"), ("partner", "ngms")]
    p_statuses = [(_step(state, p, s).status if _step(state, p, s) else "pending") for p, s in partner_steps]
    if all(x in ("done", "skipped") for x in p_statuses):
        partner_status = "complete"
        partner_date = _fmt_long_date(now_local.date())
        partner_notes = "Samsung, China, and nGMS partner store uploads completed."
        reached_key = "partner_complete"
    elif any(x == "blocked" for x in p_statuses):
        partner_status = "blocked"
        partner_date = "In progress"
        partner_notes = "One or more partner store uploads are blocked."
    elif any(x in ("done", "skipped", "in_flight", "running") for x in p_statuses):
        partner_status = "in_progress"
        partner_date = "In progress"
        ngms_done = _is_done(state, "partner", "ngms")
        partner_notes = (
            "nGMS upload verified; remaining partner-store uploads in progress."
            if ngms_done
            else "Partner-store publishing in progress; nGMS upload pending."
        )
    else:
        partner_status = "not_started"
        partner_date = "To be scheduled"
        partner_notes = "nGMS publishing is pending; other partner-store statuses and user counts are not confirmed."

    # Final completion mail row
    final_notice_done = _is_done(state, "partner", "final_notice")
    final_row = {
        "id": "final_notice",
        "step": "Final release completion mail notification",
        "status": "complete" if final_notice_done else "not_started",
        "date": _fmt_long_date(now_local.date()) if final_notice_done else "To be scheduled",
        "notes": "Sent after rollout and partner-store completion",
    }

    init_row = {
        "id": "initial_notice",
        "step": "Initial Release Notification Email",
        "status": "complete" if reached_key != "pre_rollout" else "not_started",
        "date": _fmt_long_date(init_date) if reached_key != "pre_rollout" else "To be scheduled",
        "notes": "Intent to begin staged rollout",
    }

    rows = [
        init_row,
        *ring_rows,
        {
            "id": "partner_stores",
            "step": "Publishing to Partner Stores: Samsung, China, Intune AOSP",
            "status": partner_status,
            "date": partner_date,
            "notes": partner_notes,
        },
        final_row,
    ]

    halt_obj = getattr(state, "halt", None)
    halted_reason = (
        str(halt_obj.get("reason") or "Release halted by release owner.").strip()
        if isinstance(halt_obj, dict)
        else (str(halt_obj).strip() if halt_obj else "")
    )
    if halted_reason and active_hold is None:
        active_hold = {
            "key": reached_key,
            "label": reached_label or "Rollout",
            "reason": halted_reason,
            "halted": True,
        }

    meta = {
        "reached_key": reached_key,
        "reached_label": reached_label,
        "active_hold": active_hold,
        "halted": bool(halted_reason),
    }
    return rows, meta


def _banner_headline(meta: dict[str, Any]) -> tuple[str, str, str]:
    """Return `(plain_headline, html_headline, tone)` where tone is `'ok' | 'hold' | 'info'`."""
    hold = meta.get("active_hold")
    if hold:
        lbl = hold["label"]
        verb = "HALTED" if (hold.get("halted") or meta.get("halted")) else "ON HOLD"
        plain = f"Rollout {verb} during {lbl} — {hold['reason']}"
        html = f"Rollout <strong>{verb}</strong> during <strong>{T.esc(lbl)}</strong> — {T.esc(hold['reason'])}"
        return plain, html, "hold"

    key = meta.get("reached_key")
    labels = {
        "beta_100": "100% Beta",
        "prod_5": "5% Production",
        "prod_25": "25% Production",
        "prod_50": "50% Production",
        "prod_100": "100% Production",
    }
    if key == "partner_complete":
        plain = "The release has reached 100% Production and Partner Stores publishing is complete."
        html = "The release has reached <strong>100% Production</strong> and <strong>Partner Stores</strong> publishing is complete."
        return plain, html, "ok"
    if key == "prod_100_baked":
        plain = "The release has completed its 100% Production bake with clean health signals; Partner Stores publishing is next."
        html = "The release has completed its <strong>100% Production</strong> bake with clean health signals; Partner Stores publishing is next."
        return plain, html, "ok"
    if key in labels:
        ring = labels[key]
        plain = f"The release has now reached {ring}; the progression table below reflects the current status."
        html = f"The release has now reached <strong>{T.esc(ring)}</strong>; the progression table below reflects the current status."
        return plain, html, ("ok" if key == "prod_100" else "info")
    plain = "Microsoft Authenticator staged rollout is preparing to begin; the progression table below reflects the current status."
    return plain, T.esc(plain), "info"


def _pill(status_key: str) -> str:
    label, bg, fg = _PILL.get(status_key, _PILL["not_started"])
    return (
        f"<span style=\"display:inline-block;padding:3px 10px;border-radius:12px;"
        f"background:{bg};color:{fg};font-size:12px;font-weight:600;white-space:nowrap;\">"
        f"{label}</span>"
    )


def render_html(model: dict[str, Any]) -> str:
    """Render the Microsoft Authenticator Rollout Status HTML email card."""
    month_year = model.get("month_year", "")
    tone = model.get("tone", "info")
    owner = model.get("owner_name") or "the release team"
    if tone == "hold":
        b_bg, b_border, b_fg, b_label = "#fef3f2", "#fecdca", "#b42318", "Attention:"
    elif tone == "ok":
        b_bg, b_border, b_fg, b_label = "#ecfdf3", "#abefc6", "#027a48", "Rollout Update:"
    else:
        b_bg, b_border, b_fg, b_label = "#f2f7ff", "#d1e9ff", "#175cd3", "Current status:"

    app_ver = model.get("app_version") or "TBD"
    bid = model.get("build_id")
    b_url = model.get("build_url")
    branch = model.get("release_branch") or "TBD"
    branch_url = model.get("branch_url")
    wiki_url = model.get("wiki_url")

    build_cell = (
        f"<a href=\"{T.esc(b_url)}\" style=\"color:#175cd3;text-decoration:none;font-weight:600;\">"
        f"Run {T.esc(str(bid))}</a>"
        if (bid and b_url)
        else T.esc(f"Run {bid}" if bid else "TBD")
    )
    branch_cell = (
        f"<a href=\"{T.esc(branch_url)}\" style=\"color:#175cd3;text-decoration:none;font-weight:600;\">"
        f"{T.esc(branch)}</a>"
        if (branch and branch_url)
        else T.esc(branch)
    )

    wiki_col_th = (
        "<th align=\"left\" style=\"padding:8px 14px;font-size:11px;color:#475467;"
        "text-transform:uppercase;letter-spacing:.04em;\">Release Payload</th>"
        if wiki_url else ""
    )
    wiki_col_td = (
        f"<td style=\"padding:10px 14px;border-top:1px solid #eaecf0;\">"
        f"<a href=\"{T.esc(wiki_url)}\" style=\"color:#175cd3;text-decoration:none;font-weight:600;\">"
        f"Payload Wiki</a></td>"
        if wiki_url else ""
    )

    meta_strip = (
        "<table role=\"presentation\" cellpadding=\"0\" cellspacing=\"0\" "
        "style=\"border-collapse:collapse;width:100%;margin-bottom:20px;"
        "border:1px solid #eaecf0;border-radius:8px;overflow:hidden;\">"
        "<tr style=\"background:#f9fafb;\">"
        "<th align=\"left\" style=\"padding:8px 14px;font-size:11px;color:#475467;"
        "text-transform:uppercase;letter-spacing:.04em;\">App version</th>"
        "<th align=\"left\" style=\"padding:8px 14px;font-size:11px;color:#475467;"
        "text-transform:uppercase;letter-spacing:.04em;\">Release build</th>"
        "<th align=\"left\" style=\"padding:8px 14px;font-size:11px;color:#475467;"
        "text-transform:uppercase;letter-spacing:.04em;\">Release branch</th>"
        f"{wiki_col_th}</tr>"
        "<tr>"
        f"<td style=\"padding:10px 14px;border-top:1px solid #eaecf0;font-weight:700;"
        f"font-family:'SFMono-Regular',Consolas,monospace;color:#101828;\">{T.esc(app_ver)}</td>"
        f"<td style=\"padding:10px 14px;border-top:1px solid #eaecf0;\">{build_cell}</td>"
        f"<td style=\"padding:10px 14px;border-top:1px solid #eaecf0;"
        f"font-family:'SFMono-Regular',Consolas,monospace;font-size:13px;\">{branch_cell}</td>"
        f"{wiki_col_td}</tr></table>"
    )

    owner_note_html = ""
    raw_owner_note = str(model.get("owner_note") or "").strip()
    if raw_owner_note:
        note_lines = "<br>".join(T.esc(line) for line in raw_owner_note.splitlines())
        owner_note_html = (
            "<div style=\"background:#fffbeb;border:1px solid #fde68a;border-left:4px solid #d97706;"
            "border-radius:8px;padding:12px 14px;margin-bottom:18px;\">"
            "<div style=\"font-weight:700;color:#92400e;font-size:12px;text-transform:uppercase;"
            "letter-spacing:.04em;margin-bottom:4px;\">Note from Release Owner</div>"
            f"<div style=\"color:#344054;\">{note_lines}</div>"
            "</div>"
        )

    prog_head = (
        "<tr style=\"background:#f9fafb;\">"
        "<th align=\"left\" style=\"padding:10px 14px;font-size:12px;color:#475467;"
        "text-transform:uppercase;letter-spacing:.04em;\">Step</th>"
        "<th align=\"left\" style=\"padding:10px 14px;font-size:12px;color:#475467;"
        "text-transform:uppercase;letter-spacing:.04em;\">Status</th>"
        "<th align=\"left\" style=\"padding:10px 14px;font-size:12px;color:#475467;"
        "text-transform:uppercase;letter-spacing:.04em;white-space:nowrap;\">ETA / Date</th>"
        "<th align=\"left\" style=\"padding:10px 14px;font-size:12px;color:#475467;"
        "text-transform:uppercase;letter-spacing:.04em;\">Notes</th></tr>"
    )
    prog_body = ""
    for row in model.get("rows") or ():
        prog_body += (
            "<tr>"
            f"<td style=\"padding:10px 14px;border-top:1px solid #eaecf0;font-weight:600;"
            f"color:#101828;\">{T.esc(row['step'])}</td>"
            f"<td style=\"padding:10px 14px;border-top:1px solid #eaecf0;\">{_pill(row['status'])}</td>"
            f"<td style=\"padding:10px 14px;border-top:1px solid #eaecf0;color:#475467;"
            f"font-size:13px;\">{T.esc(row['date'])}</td>"
            f"<td style=\"padding:10px 14px;border-top:1px solid #eaecf0;color:#475467;"
            f"font-size:13px;\">{T.esc(row['notes'])}</td></tr>"
        )

    kind_label = "Hotfix Release" if model.get("release_kind") == "hotfix" else "Release"
    return (
        "<div style=\"font-family:'Segoe UI',-apple-system,Arial,sans-serif;color:#101828;"
        "max-width:820px;margin:0 auto;font-size:14px;line-height:1.5;\">"
        "<div style=\"padding:20px 22px;background:#0b3a6f;border-radius:12px 12px 0 0;color:#fff;\">"
        "<div style=\"font-size:12px;letter-spacing:.08em;text-transform:uppercase;opacity:.8;\">"
        "Microsoft Authenticator (Android) — Release Rollout Status</div>"
        f"<div style=\"font-size:22px;font-weight:700;margin-top:4px;\">{T.esc(month_year)} {kind_label}</div>"
        "</div>"
        "<div style=\"border:1px solid #eaecf0;border-top:none;border-radius:0 0 12px 12px;padding:22px;\">"
        f"<div style=\"background:{b_bg};border:1px solid {b_border};border-radius:8px;"
        f"padding:12px 14px;margin-bottom:18px;\"><span style=\"font-weight:700;color:{b_fg};\">"
        f"{b_label}</span> <span style=\"color:#344054;\">{model.get('headline_html', '')}</span></div>"
        f"{owner_note_html}"
        f"{meta_strip}"
        "<h3 style=\"margin:0 0 8px;font-size:15px;color:#101828;\">Release Progression</h3>"
        f"<table role=\"presentation\" cellpadding=\"0\" cellspacing=\"0\" "
        f"style=\"border-collapse:collapse;width:100%;border:1px solid #eaecf0;"
        f"border-radius:8px;overflow:hidden;\">{prog_head}{prog_body}</table>"
        f"<p style=\"margin:26px 0 0;color:#344054;\">Thank you,<br>{T.esc(owner)}</p>"
        "<p style=\"margin:16px 0 0;color:#98a2b3;font-size:11px;\">"
        "Automated rollout communication from the Android Release Orchestrator.</p>"
        "</div></div>"
    )


def render_plain(model: dict[str, Any]) -> str:
    lines = [
        f"Microsoft Authenticator (Android) — {model.get('month_year', '')} Release",
        "",
        str(model.get("headline_plain") or ""),
        "",
        f"App version: {model.get('app_version') or 'TBD'} | "
        f"Release build: Run {model.get('build_id') or 'TBD'} | "
        f"Release branch: {model.get('release_branch') or 'TBD'}",
    ]
    if model.get("wiki_url"):
        lines.append(f"Payload Wiki: {model['wiki_url']}")
    if model.get("owner_note"):
        lines.extend(["", f"Note from Release Owner:\n{model['owner_note']}"])
    lines.extend(["", "Release Progression:"])
    for row in model.get("rows") or ():
        pill_txt = _PILL.get(row["status"], _PILL["not_started"])[0]
        lines.append(f"- {row['step']} | {pill_txt} | {row['date']} | {row['notes']}")
    lines.extend(["", f"Thank you,\n{model.get('owner_name') or 'the release team'}"])
    return "\n".join(lines)


def compose(
    state,
    *,
    to: list[str],
    cc: list[str] | None = None,
    subject_prefix: str = "",
    tz=None,
    now_local: datetime | None = None,
    owner_note: str | None = None,
    final_closing: bool = False,
) -> dict[str, Any]:
    """Compose the Authenticator rollout status email descriptor."""
    tz = tz or schedule.get_tz(getattr(state, "timezone", None))
    now_local = now_local or schedule.now_local(tz)
    month_year = schedule.target_month_label(state) or str(getattr(state, "release_id", ""))
    rows, meta = _build_progression_rows(state, tz, now_local)
    if final_closing:
        for row in rows:
            if row.get("id") == "final_notice":
                row["status"] = "complete"
                row["date"] = _fmt_long_date(now_local.date())
                row["notes"] = "All Google Play and Partner Store releases are live."
        meta = {**meta, "reached_key": "partner_complete"}
    headline_plain, headline_html, tone = _banner_headline(meta)

    final_auth = (getattr(state, "pipeline_runs", None) or {}).get("final_auth") or {}
    app_ver = str(final_auth.get("authenticator_version") or "").strip() or None
    bid = str(final_auth.get("authenticator_build_id") or "").strip() or None
    branch = str((getattr(state, "versions", None) or {}).get("authenticator") or "").strip() or None
    wiki_rec = _step(state, "rollout_start", "wiki_payload")
    wiki_url = next((str(l.get("url") or "").strip() for l in (wiki_rec.links or ()) if l.get("url")), None) if wiki_rec else None

    ring_subject_labels = {
        "beta_100": "100% Beta",
        "prod_5": "5% Production",
        "prod_25": "25% Production",
        "prod_50": "50% Production",
        "prod_100": "100% Production",
    }
    ver_tag = f" ({app_ver})" if app_ver else ""
    rel_kind = getattr(state, "release_kind", "monthly") or "monthly"
    kind_label = "Hotfix Release" if rel_kind == "hotfix" else "Release"
    if meta.get("halted"):
        hold_lbl = ring_subject_labels.get((meta.get("active_hold") or {}).get("key"), meta.get("reached_label") or "Rollout")
        base_subject = f"[HALTED] Microsoft Authenticator Android {month_year} {kind_label}{ver_tag} — {hold_lbl}"
    else:
        if meta.get("active_hold"):
            hold_lbl = ring_subject_labels.get(meta["active_hold"].get("key"), meta["active_hold"]["label"])
            stage_tag = f"HOLD ({hold_lbl})"
        elif meta.get("reached_key") == "partner_complete":
            stage_tag = "Rollout & Partner Stores Complete"
        elif meta.get("reached_key") == "prod_100_baked":
            stage_tag = "100% Production Complete"
        elif meta.get("reached_key") in ring_subject_labels:
            stage_tag = ring_subject_labels[meta["reached_key"]]
        else:
            stage_tag = "Rollout Status"
        base_subject = f"Microsoft Authenticator Android {month_year} {kind_label}{ver_tag} — {stage_tag}"
    full_subject = (
        f"{subject_prefix}{base_subject}"
        if subject_prefix and not base_subject.startswith("[TEST")
        else base_subject
    )

    model = {
        "month_year": month_year,
        "release_kind": rel_kind,
        "tone": tone,
        "headline_plain": headline_plain,
        "headline_html": headline_html,
        "app_version": app_ver,
        "build_id": bid,
        "build_url": P.auth_build_url(bid) if bid else None,
        "release_branch": branch,
        "branch_url": P.auth_branch_url(branch) if branch else None,
        "wiki_url": wiki_url,
        "rows": rows,
        "meta": meta,
        "owner_note": str(owner_note or "").strip(),
        "owner_name": getattr(state, "owner_name", None) or getattr(state, "owner_email", None),
    }
    return {
        "to": list(to or []),
        "cc": list(cc or []),
        "subject": full_subject,
        "html": render_html(model),
        "plain": render_plain(model),
        "model": model,
    }


def event_signature(meta: dict[str, Any]) -> str:
    """Stable signature for ring milestone transitions and HOLD / clear events."""
    hold = meta.get("active_hold")
    canonical = {
        "reached_key": meta.get("reached_key"),
        "hold_key": hold.get("key") if isinstance(hold, dict) else None,
        "hold_reason": (hold.get("reason") or "")[:120] if isinstance(hold, dict) else None,
    }
    digest = hashlib.sha256(
        json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    ).hexdigest()
    return f"sha256:{digest[:16]}"


def evaluate_and_deliver_auth_rollout_status(
    orch,
    *,
    runs_root: str,
    config_path: str,
    now_utc: datetime,
    deliver: bool = False,
    mcp_caller=None,
) -> dict[str, Any]:
    """Automatic event-driven Authenticator rollout email delivery during Phases 5–7.

    Fires once per ring milestone (`beta_100`, `prod_5`, `prod_25`, `prod_50`, `prod_100`,
    `prod_100_baked`, `partner_complete`) and immediately whenever a `bake_*` HOLD is raised
    or cleared. No daily duplicate spam when nothing changed.
    """
    from orchestrator import cli_common as C, delivery as D, environment as env

    state = orch.state
    selection = orch.scheduling()
    frontier_id = selection.frontier.id if selection.frontier else None

    if (
        not orch.gate.signed
        or state.halt
        or state.cancellation
        or frontier_id not in AUTH_ROLLOUT_PHASES
    ):
        return {"sent": False, "due": False, "reason": "outside_auth_rollout_window"}

    rows, meta = _build_progression_rows(state, orch.tz, orch.now_local)
    # Automated partner rollout emails fire ONLY on clean ring promotions/completions.
    # Automated bake anomalies/blocks alert the release owner first (unified into `[🔵 Action Needed]` CTA in drain.py);
    # partner-facing HOLD broadcasts stay manual / owner-confirmed from the Communications tab.
    # Once `partner.approvals` is confirmed, `partner.final_notice` sends the closing email directly.
    if meta.get("active_hold"):
        return {"sent": False, "due": False, "reason": "hold_requires_owner_confirmation"}
    if meta["reached_key"] == "partner_complete" and (_is_done(state, "partner", "approvals") or _is_done(state, "partner", "final_notice")):
        return {"sent": False, "due": False, "reason": "handled_by_partner_final_notice"}
    if meta["reached_key"] == "pre_rollout":
        return {"sent": False, "due": False, "reason": "before_beta_start"}

    sig = event_signature(meta)
    tracker = dict((state.drain_tracker or {}).get("auth_rollout_status") or {})
    if tracker.get("last_event_sig") == sig:
        return {"sent": False, "due": False, "reason": "no_milestone_change", "event_sig": sig}

    try:
        to_list, cc_list, prefix, _, _ = resolve_auth_rollout_targets(
            owner_email=state.owner_email, config_path=config_path
        )
    except ValueError as exc:
        return {"sent": False, "due": True, "reason": f"recipients_error: {exc}"}
    if not to_list:
        return {"sent": False, "due": True, "reason": "no_recipients"}

    pending_note = str(tracker.get("pending_owner_note") or "").strip()
    composed = compose(
        state,
        to=to_list,
        cc=cc_list,
        subject_prefix=prefix,
        tz=orch.tz,
        now_local=orch.now_local,
        owner_note=pending_note or None,
    )
    reason = "hold_alert" if meta.get("active_hold") else f"milestone:{meta['reached_key']}"

    if not deliver:
        return {
            "sent": False,
            "due": True,
            "reason": f"dry_run:{reason}",
            "to": to_list,
            "cc": cc_list,
            "subject": composed["subject"],
            "event_sig": sig,
        }

    logical_id = f"auth-rollout:{meta['reached_key']}:{sig.split(':')[-1]}"
    scope = {
        "kind": "release",
        "date": orch.now_local.date().isoformat(),
        "release_matches": {"ccd": state.ccd},
    }
    payload: dict[str, Any] = {
        "to": composed["to"],
        "subject": composed["subject"],
        "body": composed["html"],
        "isHtml": True,
    }
    if composed["cc"]:
        payload["cc"] = composed["cc"]

    desc = D.descriptor(state, logical_id, scope, "workiq_send_email", payload)

    from orchestrator.delivery_runner import deliver_descriptor_items

    C.save_state(state, runs_root, state.release_id)
    results = deliver_descriptor_items(
        runs_root,
        state.release_id,
        config_path,
        [desc],
        executor="release-drainer-auth-rollout",
        mcp_caller=mcp_caller,
        as_of=orch.now_local,
    )
    res0 = results[0] if results else {}
    if res0.get("status") != "done":
        return {
            "sent": False,
            "due": True,
            "reason": f"delivery_failed:{res0.get('error') or res0.get('status', 'unknown')}",
            "event_sig": sig,
        }

    reloaded = C.load_state(runs_root, state.release_id)
    dt_all = dict(reloaded.drain_tracker or {})
    ar_tracker = dict(dt_all.get("auth_rollout_status") or {})
    ar_tracker.update({
        "last_sent_at": now_utc.isoformat(),
        "last_event_sig": sig,
        "last_reason": reason,
        "pending_owner_note": "",
    })
    dt_all["auth_rollout_status"] = ar_tracker
    reloaded.drain_tracker = dt_all
    C.save_state(reloaded, runs_root, state.release_id)
    state.drain_tracker = dt_all

    return {
        "sent": True,
        "due": True,
        "reason": reason,
        "to": composed["to"],
        "cc": composed["cc"],
        "subject": composed["subject"],
        "event_sig": sig,
    }


def send_auth_rollout_update_now(
    orch,
    *,
    runs_root: str,
    config_path: str,
    owner_note: Optional[str] = None,
    preview_only: bool = False,
    review_hash: Optional[str] = None,
    mcp_caller=None,
) -> dict[str, Any]:
    """Compose (and optionally send) an on-demand Authenticator Rollout Status email from Console."""
    from orchestrator import environment as env

    with env.scoped_release_profile(getattr(orch.state, "profile", None)):
        return _send_auth_rollout_update_now_inner(
            orch,
            runs_root=runs_root,
            config_path=config_path,
            owner_note=owner_note,
            preview_only=preview_only,
            review_hash=review_hash,
            mcp_caller=mcp_caller,
        )


def _send_auth_rollout_update_now_inner(
    orch,
    *,
    runs_root: str,
    config_path: str,
    owner_note: Optional[str] = None,
    preview_only: bool = False,
    review_hash: Optional[str] = None,
    mcp_caller=None,
) -> dict[str, Any]:
    from orchestrator import cli_common as C, delivery as D, environment as env

    state = orch.state
    profile = env.active_profile_name(config_path)
    try:
        to_list, cc_list, prefix, prod_to, prod_cc = resolve_auth_rollout_targets(
            owner_email=state.owner_email, config_path=config_path
        )
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if not to_list:
        return {"ok": False, "error": "No Authenticator rollout email recipients configured."}

    tracker = dict((state.drain_tracker or {}).get("auth_rollout_status") or {})
    effective_note = str(
        owner_note if owner_note is not None else tracker.get("pending_owner_note") or ""
    ).strip()

    composed = compose(
        state,
        to=to_list,
        cc=cc_list,
        subject_prefix=prefix,
        tz=orch.tz,
        now_local=orch.now_local,
        owner_note=effective_note or None,
    )
    expected_hash = f"sha256:{D.fingerprint({'profile': profile, 'to': composed['to'], 'cc': composed['cc'], 'subject': composed['subject'], 'html': composed['html']})}"
    preview_payload = {
        "profile": profile,
        "redirected": profile != "prod",
        "to": composed["to"],
        "cc": composed["cc"],
        "intended_to": prod_to,
        "intended_cc": prod_cc,
        "subject": composed["subject"],
        "owner_note": effective_note,
        "html": composed["html"],
        "plain": composed["plain"],
        "review_hash": expected_hash,
    }
    if preview_only:
        return {"ok": True, "preview": preview_payload}
    clean_hash = str(review_hash or "").strip()
    if profile == "prod" and not clean_hash:
        return {
            "ok": False,
            "error": "PROD Authenticator rollout email send requires previewing first (missing review_hash).",
        }
    if clean_hash and clean_hash != expected_hash:
        return {
            "ok": False,
            "error": "Rollout update preview hash is stale (recipients, profile, or body changed after preview); preview again before sending.",
        }

    now_utc = datetime.now(timezone.utc)
    sig = event_signature(composed["model"]["meta"])
    logical_id = f"auth-rollout:manual:{now_utc.strftime('%Y%m%dT%H%M%SZ')}"
    scope = {
        "kind": "release",
        "date": orch.now_local.date().isoformat(),
        "release_matches": {"ccd": state.ccd},
        **({"allow_when_halted": True} if state.halt else {}),
    }
    payload: dict[str, Any] = {
        "to": composed["to"],
        "subject": composed["subject"],
        "body": composed["html"],
        "isHtml": True,
    }
    if composed["cc"]:
        payload["cc"] = composed["cc"]
    desc = D.descriptor(state, logical_id, scope, "workiq_send_email", payload)

    from orchestrator.delivery_runner import deliver_descriptor_items

    C.save_state(state, runs_root, state.release_id)
    results = deliver_descriptor_items(
        runs_root,
        state.release_id,
        config_path,
        [desc],
        executor="release-console-auth-rollout-update",
        mcp_caller=mcp_caller,
        as_of=orch.now_local,
    )
    res0 = results[0] if results else {}
    if res0.get("status") != "done":
        return {
            "ok": False,
            "error": res0.get("error") or f"Delivery failed ({res0.get('status', 'unknown')})",
            "preview": preview_payload,
        }

    reloaded = C.load_state(runs_root, state.release_id)
    dt_all = dict(reloaded.drain_tracker or {})
    ar_tracker = dict(dt_all.get("auth_rollout_status") or {})
    ar_tracker.update({
        "last_sent_at": now_utc.isoformat(),
        "last_event_sig": sig,
        "last_reason": "manual_auth_rollout_update",
        "pending_owner_note": "",
    })
    dt_all["auth_rollout_status"] = ar_tracker
    reloaded.drain_tracker = dt_all
    C.save_state(reloaded, runs_root, state.release_id)

    return {
        "ok": True,
        "sent": True,
        "to": composed["to"],
        "cc": composed["cc"],
        "subject": composed["subject"],
        "owner_note": effective_note,
        "sent_at": now_utc.isoformat(),
    }
