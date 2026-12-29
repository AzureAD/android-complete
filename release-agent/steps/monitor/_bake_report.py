# Copyright (c) Microsoft Corporation. All rights reserved.
"""Unified Phase-6 Rollout / Bake Health Report persistence and self-contained HTML renderer.

Writes per-ring HTML reports to `~/android-release-reports/<release_id>-rollout-<step_id>.html`
(respecting `$RELEASE_AGENT_REPORTS_DIR` for isolated tests) plus full structured JSON snapshots
and append-only drain history JSONL under `_bake_data/` so `release-state.json` stays lean.
"""
from __future__ import annotations

from datetime import datetime, timezone
from html import escape
import json
import os
from pathlib import Path
import re
from typing import Any
from urllib.parse import quote
import uuid

from tools.coordinates import coords

RING_ORDER: tuple[str, ...] = (
    "bake_beta",
    "bake_prod_5",
    "bake_prod_25",
    "bake_prod_50",
    "bake_prod_100",
)

RING_LABELS: dict[str, str] = {
    "bake_beta": "100% Beta",
    "bake_prod_5": "5% Production",
    "bake_prod_25": "25% Production",
    "bake_prod_50": "50% Production",
    "bake_prod_100": "100% Production",
}


def reports_root_dir() -> Path:
    override = os.environ.get("RELEASE_AGENT_REPORTS_DIR")
    return Path(override).expanduser() if override else (Path.home() / "android-release-reports")


def _safe_slug(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(raw or "release")).strip("_") or "release"


def report_url_for_path(abs_path: str) -> str:
    return f"/api/releases/report?path={quote(str(abs_path), safe='')}"


def _data_dir() -> Path:
    d = reports_root_dir() / "_bake_data"
    d.mkdir(parents=True, exist_ok=True)
    return d


def history_file_path(release_id: str, step_id: str) -> Path:
    return _data_dir() / f"{_safe_slug(release_id)}-{_safe_slug(step_id)}-history.jsonl"


def snapshot_file_path(release_id: str, step_id: str) -> Path:
    return _data_dir() / f"{_safe_slug(release_id)}-{_safe_slug(step_id)}-snapshot.json"


def html_report_path(release_id: str, step_id: str) -> Path:
    root = reports_root_dir()
    root.mkdir(parents=True, exist_ok=True)
    return (root / f"{_safe_slug(release_id)}-rollout-{_safe_slug(step_id)}.html").resolve()


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f"{path.name}.{os.getpid()}.{uuid.uuid4().hex[:6]}.tmp"
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def clear_bake_artifacts(release_id: str, step_id: str) -> None:
    """Remove persisted bake snapshot, drain history JSONL, and HTML report on step invalidation/rerun."""
    for target in (
        snapshot_file_path(release_id, step_id),
        history_file_path(release_id, step_id),
        html_report_path(release_id, step_id),
    ):
        try:
            if target.is_file():
                target.unlink()
        except OSError:
            pass


def read_history(release_id: str, step_id: str, *, limit: int = 60) -> list[dict[str, Any]]:
    path = history_file_path(release_id, step_id)
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            txt = line.strip()
            if not txt:
                continue
            try:
                obj = json.loads(txt)
            except ValueError:
                continue
            if isinstance(obj, dict):
                rows.append(obj)
    except OSError:
        return []
    return rows[-limit:] if limit > 0 else rows


def append_history_entry(release_id: str, step_id: str, entry: dict[str, Any]) -> list[dict[str, Any]]:
    path = history_file_path(release_id, step_id)
    existing = read_history(release_id, step_id, limit=0)
    existing.append(entry)
    try:
        payload = "\n".join(json.dumps(r, ensure_ascii=False) for r in existing) + "\n"
        _atomic_write_text(path, payload)
    except OSError:
        pass
    return existing[-60:]


def write_snapshot(release_id: str, step_id: str, snapshot: dict[str, Any]) -> str:
    path = snapshot_file_path(release_id, step_id)
    _atomic_write_text(path, json.dumps(snapshot, ensure_ascii=False, indent=2))
    return str(path.resolve())


def read_snapshot(release_id: str, step_id: str) -> dict[str, Any] | None:
    path = snapshot_file_path(release_id, step_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _fmt_pct(val: Any, decimals: int = 2) -> str:
    if val is None or val == "":
        return "—"
    try:
        return f"{float(val):.{decimals}f}%"
    except (TypeError, ValueError):
        return "—"


def _fmt_delta_pp(val: Any, decimals: int = 2) -> str:
    if val is None or val == "":
        return "—"
    try:
        f = float(val)
        sign = "+" if f > 0 else ""
        return f"{sign}{f:.{decimals}f} pp"
    except (TypeError, ValueError):
        return "—"


def _fmt_int(val: Any) -> str:
    if val is None or val == "":
        return "—"
    try:
        return f"{int(val):,}"
    except (TypeError, ValueError):
        return "—"


def _pill(verdict: str, label: str | None = None) -> str:
    v = str(verdict or "ok").lower()
    mapping = {
        "healthy": ("Healthy", "#d1fadf", "#027a48"),
        "ok": ("OK", "#d1fadf", "#027a48"),
        "safe": ("SAFE", "#d1fadf", "#027a48"),
        "improved": ("Improved", "#d1fadf", "#027a48"),
        "watch": ("Watch", "#fef0c7", "#b54708"),
        "low_volume": ("Low Vol", "#f2f4f7", "#475467"),
        "no_data": ("No Data", "#f2f4f7", "#475467"),
        "not_configured": ("Not Configured", "#f2f4f7", "#475467"),
        "degraded": ("Degraded", "#ffedd5", "#c2410c"),
        "anomaly": ("Anomaly", "#fee4e2", "#b42318"),
        "hold": ("HOLD", "#fee4e2", "#b42318"),
    }
    text, bg, fg = mapping.get(v, (v.title(), "#f2f4f7", "#344054"))
    return (
        f'<span class="pill" style="background:{bg};color:{fg};">'
        f"{escape(label or text)}</span>"
    )


def _safe_http_url(url: Any) -> str:
    """Allow only `https://` or `http://` URLs in rendered report href attributes."""
    s = str(url or "").strip()
    return s if s.lower().startswith(("https://", "http://")) else ""


def _safe_link(key: str) -> str:
    try:
        return _safe_http_url(coords.link(key))
    except KeyError:
        return ""


def _conf_pill(conf: str) -> str:
    c = str(conf or "LOW-MED").strip().upper()
    if "WIN" in c or "EXCLUD" in c:
        return _pill("ok", c)
    if c == "HIGH":
        return _pill("anomaly", c)
    if c == "MED" or c == "MEDIUM":
        return _pill("watch", c)
    return '<span class="pill" style="background:rgba(59,130,246,.2);color:#93c5fd;">' + escape(c) + "</span>"


def _render_code_attribution_cards(attrs: list[dict[str, Any]]) -> str:
    if not attrs:
        return ""
    cards: list[str] = []
    for attr in attrs[:6]:
        if not isinstance(attr, dict):
            continue
        target = escape(str(attr.get("target") or "Code Attribution"))
        originator = escape(str(attr.get("originator") or "—"))
        mechanism = escape(str(attr.get("mechanism") or "—"))
        rel_range = escape(str(attr.get("release_range") or ""))
        next_step = escape(str(attr.get("next_step") or ""))
        prs = [p for p in (attr.get("likely_prs") or ()) if isinstance(p, dict)]
        pr_cards = []
        for pr in prs[:6]:
            ref = escape(str(pr.get("ref") or pr.get("id") or "PR"))
            title = escape(str(pr.get("title") or ""))
            url = _safe_http_url(pr.get("url"))
            ref_html = f'<a href="{escape(url, quote=True)}" target="_blank" rel="noopener noreferrer"><b>{ref}</b> ↗</a>' if url else f"<b>{ref}</b>"
            meta_bits = [x for x in (pr.get("sha"), pr.get("author"), pr.get("files")) if x]
            meta_line = f'<div class="small-muted"><code>{escape(" · ".join(str(b) for b in meta_bits))}</code></div>' if meta_bits else ""
            analysis = escape(str(pr.get("analysis") or pr.get("reason") or ""))
            pr_cards.append(
                '<div class="attr-pr">'
                f'<div class="attr-pr-head">{_conf_pill(str(pr.get("confidence") or "LOW-MED"))} '
                f'{ref_html} {("· " + title) if title else ""}</div>'
                f"{meta_line}"
                + (f'<div class="attr-pr-body">{analysis}</div>' if analysis else "")
                + "</div>"
            )
        rows = [
            f'<div class="attr-row"><div class="attr-k">ORIGINATOR</div><div class="attr-v">{originator}</div></div>',
            f'<div class="attr-row"><div class="attr-k">MECHANISM</div><div class="attr-v">{mechanism}</div></div>',
        ]
        if rel_range:
            rows.append(f'<div class="attr-row"><div class="attr-k">RELEASE RANGE</div><div class="attr-v"><code>{rel_range}</code></div></div>')
        if pr_cards:
            rows.append(f'<div class="attr-row"><div class="attr-k">LIKELY PRS</div><div class="attr-v">{"".join(pr_cards)}</div></div>')
        if next_step:
            rows.append(f'<div class="attr-row"><div class="attr-k">NEXT STEP</div><div class="attr-v">{next_step}</div></div>')
        cards.append(
            '<div class="attr-card">'
            f'<div class="attr-head">🔬 CODE ATTRIBUTION — {target}</div>'
            f'{"".join(rows)}</div>'
        )
    return "".join(cards)


def _render_ai_section(ai_triage: dict[str, Any] | None) -> str:
    if not isinstance(ai_triage, dict) or not ai_triage:
        return ""
    src = str(ai_triage.get("source") or "ai")
    at = str(ai_triage.get("generated_at") or "")
    if src == "ai_unavailable":
        err = str(ai_triage.get("error") or "Copilot/Agency AI bridge was unavailable during this run.")
        return (
            '<section class="card card-warn">'
            '<div class="card-head"><h2>✨ AI Deep-Dive Synthesis</h2>'
            f'{_pill("degraded", "AI Unavailable")}</div>'
            f'<p class="muted">Tier 2 AI causal synthesis could not run ({escape(err)}). '
            "All deterministic signals below remain live and accurate. Click <b>Run AI Deep-Dive</b> "
            "in Release Console to retry.</p></section>"
        )
    verdict = str(ai_triage.get("verdict") or "WATCH").upper()
    summary = str(ai_triage.get("summary") or "").strip()
    findings = [f for f in (ai_triage.get("causal_findings") or ()) if f]
    attrs = [a for a in (ai_triage.get("code_attributions") or ()) if isinstance(a, dict)]
    suspects = [p for p in (ai_triage.get("suspect_prs") or ()) if isinstance(p, dict)]
    actions = [a for a in (ai_triage.get("recommended_actions") or ()) if a]
    findings_html = (
        "<ul>" + "".join(f"<li>{escape(str(f))}</li>" for f in findings[:8]) + "</ul>"
        if findings else ""
    )
    attrs_html = _render_code_attribution_cards(attrs)
    suspects_html = ""
    if suspects and not attrs:
        rows = []
        for pr in suspects[:6]:
            title = escape(str(pr.get("title") or pr.get("id") or "Suspect PR"))
            repo = escape(str(pr.get("repo") or ""))
            url = _safe_http_url(pr.get("url"))
            reason = escape(str(pr.get("reason") or ""))
            ref = f'<a href="{escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">{title}</a>' if url else f"<b>{title}</b>"
            rows.append(f"<li>{ref}" + (f" <code>{repo}</code>" if repo else "") + (f" — {reason}" if reason else "") + "</li>")
        suspects_html = f'<div class="subhead">Suspect PRs / Commits</div><ul>{"".join(rows)}</ul>'
    actions_html = (
        f'<div class="subhead">Recommended Owner Actions</div><ul>'
        + "".join(f"<li>{escape(str(a))}</li>" for a in actions[:6])
        + "</ul>"
        if actions else ""
    )
    trigger_lbl = str(ai_triage.get("trigger") or "auto")
    return (
        '<section class="card card-ai">'
        '<div class="card-head"><h2>✨ Tier 2 AI Causal Synthesis &amp; Code Attribution</h2>'
        f'<div>{_pill(verdict.lower(), verdict)} <span class="meta">({escape(trigger_lbl)} · {escape(at[:19].replace("T", " "))} UTC)</span></div></div>'
        f'<p>{escape(summary or "AI review completed.")}</p>'
        f"{findings_html}{attrs_html}{suspects_html}{actions_html}</section>"
    )


def render_bake_report_html(
    snapshot: dict[str, Any],
    history: list[dict[str, Any]],
    *,
    ai_triage: dict[str, Any] | None = None,
) -> str:
    """Render a self-contained HTML Rollout / Bake Health Report for Release Console & browser viewing."""
    release_id = str(snapshot.get("release_id") or "")
    step_id = str(snapshot.get("step_id") or "")
    stage_name = str(snapshot.get("stage_name") or RING_LABELS.get(step_id, step_id))
    ring_label = RING_LABELS.get(step_id, stage_name)
    app_ver = str(snapshot.get("app_version") or "TBD")
    base_ver = str(snapshot.get("baseline_version") or "—")
    broker_ver = str(snapshot.get("broker_version") or "—")
    checked_at = str(snapshot.get("checked_at") or datetime.now(timezone.utc).isoformat())
    elapsed = int(snapshot.get("elapsed_business_days") or 0)
    req_days = int(snapshot.get("required_business_days") or 2)
    min_adopt = snapshot.get("min_adoption_pct")
    verdict = str(snapshot.get("verdict") or "healthy").lower()
    anomalies = [a for a in (snapshot.get("anomalies") or ()) if isinstance(a, dict)]
    warnings = [w for w in (snapshot.get("warnings") or ()) if isinstance(w, dict)]
    degraded = [d for d in (snapshot.get("degraded") or ()) if isinstance(d, dict)]
    adoption = snapshot.get("adoption") if isinstance(snapshot.get("adoption"), dict) else None
    play = snapshot.get("play_console") if isinstance(snapshot.get("play_console"), dict) else {}
    icms = snapshot.get("icms") if isinstance(snapshot.get("icms"), dict) else {}
    auth_health = snapshot.get("auth_health") if isinstance(snapshot.get("auth_health"), dict) else {}
    broker_health = snapshot.get("broker_health") if isinstance(snapshot.get("broker_health"), dict) else {}
    appcenter = snapshot.get("appcenter") if isinstance(snapshot.get("appcenter"), dict) else {}
    effective_ai = ai_triage if ai_triage is not None else snapshot.get("ai_triage")

    # Banner styling
    banner_cls = {
        "anomaly": "banner-danger",
        "degraded": "banner-degraded",
        "watch": "banner-warn",
    }.get(verdict, "banner-ok")
    banner_title = {
        "anomaly": f"ANOMALY DETECTED ({len(anomalies)}) — Owner Review Required",
        "degraded": f"SIGNAL DEGRADED ({len(degraded)}) — Check VPN / Connectivity",
        "watch": f"WATCH ({len(warnings)}) — Soft Delta Detected, Monitoring Closely",
    }.get(verdict, "HEALTHY — All Bake Signals Within Thresholds")

    # Quick links strip
    portal_links = [
        ("Play Console", _safe_link("play_console")),
        ("Play Vitals", _safe_link("play_console_vitals")),
        ("Play Reviews", _safe_link("play_console_reviews")),
        ("Play Policy", _safe_link("play_console_policy")),
        ("App Center", _safe_link("appcenter_crashes")),
        ("ADX Auth", _safe_link("adx_auth_dashboard")),
        ("ADX Broker", _safe_link("adx_broker_dashboard")),
        ("Crash Parent AB#3380391", _safe_link("crash_parent_feature")),
    ]
    if snapshot.get("stage_run_url"):
        stage_url = _safe_http_url(snapshot["stage_run_url"])
        if stage_url:
            portal_links.insert(0, (f"ADO 397224 ({ring_label})", stage_url))
    links_html = "".join(
        f'<a class="qlink" href="{escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">{escape(lbl)} ↗</a>'
        for lbl, url in portal_links if url
    )

    # Active anomalies / degraded / warnings callouts
    callouts_parts: list[str] = []
    if anomalies:
        items = "".join(
            f'<li><b>[{escape(str(a.get("source") or "signal").upper())}] {escape(str(a.get("title") or a.get("code") or "Anomaly"))}:</b> '
            f'{escape(str(a.get("detail") or ""))}'
            + (
                f' — <a href="{escape(_safe_http_url(a.get("url")), quote=True)}" target="_blank" rel="noopener noreferrer">Open ↗</a>'
                if _safe_http_url(a.get("url"))
                else ""
            )
            + "</li>"
            for a in anomalies
        )
        callouts_parts.append(
            '<section class="card card-danger">'
            '<div class="card-head"><h2>🚨 Active Anomalies (Blocking Auto-Completion)</h2>'
            f'{_pill("anomaly", f"{len(anomalies)} Active")}</div>'
            f"<ul>{items}</ul>"
            '<div class="halt-box"><b>Emergency Halt Guidance:</b> You have unilateral authority to halt immediately '
            f'in <a href="{escape(_safe_link("play_console"), quote=True)}" target="_blank">Google Play Console</a> '
            '(Production → Releases → Halt rollout). Halting stops new installs but does not roll back already-installed devices. '
            'Run <b>✨ Run AI Deep-Dive</b> (<code>/release-monitoring-report</code>) for full root-cause &amp; PR attribution.</div>'
            "</section>"
        )
    if degraded:
        items = "".join(
            f'<li><b>[{escape(str(d.get("source") or "signal").upper())}]</b> {escape(str(d.get("detail") or "Unavailable"))}'
            + (f' <em>({escape(str(d.get("hint")))})</em>' if d.get("hint") else "")
            + "</li>"
            for d in degraded
        )
        callouts_parts.append(
            '<section class="card card-degraded">'
            '<div class="card-head"><h2>🔌 Degraded / Unavailable Signals (Blocking Day-2 Auto-Complete)</h2>'
            f'{_pill("degraded", f"{len(degraded)} Degraded")}</div>'
            f"<ul>{items}</ul>"
            '<p class="muted">Ensure MSFT VPN is connected and <code>az login</code> / Agency MCP are active, then try <b>↻ Retry Bake Check</b> / <b>↻ Refresh Now</b>. If retrying does not resolve the degradation, use <b>✨ AI Assistance</b> in Release Console to diagnose and unblock.</p>'
            "</section>"
        )
    if warnings:
        items = "".join(
            f'<li><b>[{escape(str(w.get("source") or "watch").upper())}]</b> {escape(str(w.get("detail") or ""))}</li>'
            for w in warnings
        )
        callouts_parts.append(
            '<section class="card card-warn">'
            '<div class="card-head"><h2>👀 Watch Items (Soft Signals)</h2>'
            f'{_pill("watch", f"{len(warnings)} Watch")}</div>'
            f"<ul>{items}</ul></section>"
        )

    # Top KPI summary tiles
    anr_val = play.get("user_perceived_anr_rate_pct") if play.get("status") == "ok" else None
    crash_val = play.get("user_perceived_crash_rate_pct") if play.get("status") == "ok" else None
    adopt_val = adoption.get("adoption_pct") if (adoption and adoption.get("status") == "ok") else None
    is_beta_fleet = bool(adoption and adoption.get("mode") == "fleet_share")
    adopt_lbl = "Beta Fleet Share" if is_beta_fleet else "Eligible-Pool Adoption"
    if adoption and adoption.get("status") == "ok":
        unit = "DAU" if adoption.get("metric_basis") == "latest_complete_day_dau" else "devices"
        fleet_share = adoption.get("fleet_share_pct")
        share_part = f" · {fleet_share:.1f}% of fleet" if fleet_share is not None else ""
        play_ring = adoption.get("play_track_ring_pct")
        play_part = f" · Play {play_ring:.0f}%" if play_ring is not None else ""
        if is_beta_fleet:
            adopt_sub = f"{_fmt_int(adoption.get('version_devices'))} / {_fmt_int(adoption.get('fleet_devices'))} {unit} · opt-in Beta (no % gate)"
        elif min_adopt is not None:
            adopt_sub = f"Target ≥ {min_adopt:.0f}% · {_fmt_int(adoption.get('version_devices'))} {unit}{share_part}{play_part}"
        else:
            adopt_sub = f"{_fmt_int(adoption.get('version_devices'))} {unit}{share_part} · 100% track"
    else:
        adopt_sub = "Informational / N/A"
    icm_blocking = icms.get("blocking") or []
    kpi_tiles = (
        '<section class="kpi-grid">'
        f'<div class="kpi"><div class="kpi-lbl">Bake Window</div><div class="kpi-val">{elapsed} / {req_days} biz days</div>'
        f'<div class="kpi-sub">Started {escape(str(snapshot.get("bake_start_date") or "—"))} · Drain #{len(history)}</div></div>'
        f'<div class="kpi"><div class="kpi-lbl">{escape(adopt_lbl)}</div><div class="kpi-val">{_fmt_pct(adopt_val, 1) if adopt_val is not None else "—"}</div>'
        f'<div class="kpi-sub">{escape(adopt_sub)}</div></div>'
        f'<div class="kpi"><div class="kpi-lbl">Play User-Perceived ANR</div><div class="kpi-val">{_fmt_pct(anr_val, 3)}</div>'
        f'<div class="kpi-sub">Threshold &lt; {coords.monitoring("anr_bad_behavior_pct")}% · Base {_fmt_pct(play.get("baseline_anr_rate_pct"), 3)}</div></div>'
        f'<div class="kpi"><div class="kpi-lbl">Play User-Perceived Crash</div><div class="kpi-val">{_fmt_pct(crash_val, 3)}</div>'
        f'<div class="kpi-sub">Threshold &lt; {coords.monitoring("crash_bad_behavior_pct")}% · Base {_fmt_pct(play.get("baseline_crash_rate_pct"), 3)}</div></div>'
        f'<div class="kpi"><div class="kpi-lbl">Blocking IcMs (78848)</div><div class="kpi-val">{len(icm_blocking) if icms.get("status") == "ok" else "—"}</div>'
        f'<div class="kpi-sub">{icms.get("aria_alert_count", 0)} Aria alert(s) · {icms.get("other_active_count", 0)} other active</div></div>'
        "</section>"
    )

    # Play Console section
    if play.get("status") == "ok":
        issues_rows = ""
        all_issues = [*(play.get("top_anr_issues") or ()), *(play.get("top_crash_issues") or ())]
        for iss in all_issues[:16]:
            if iss.get("is_new_in_version"):
                tier = str(iss.get("severity_tier") or "watch").lower()
                new_tag = _pill("anomaly", "NEW · Anomaly") if tier == "anomaly" else _pill("watch", "NEW · Watch")
            else:
                new_tag = _pill("low_volume", "Existing")
            raw_type = str(iss.get("type") or "").upper()
            short_type = "ANR" if ("ANR" in raw_type or "NOT_RESPONDING" in raw_type) else ("CRASH" if "CRASH" in raw_type else raw_type)
            loc = escape(str(iss.get("location") or iss.get("cause") or "—"))
            cause = escape(str(iss.get("cause") or ""))
            uri = _safe_http_url(iss.get("issue_uri"))
            loc_cell = f'<a href="{escape(uri, quote=True)}" target="_blank" rel="noopener noreferrer">{loc}</a>' if uri else loc
            imp = iss.get("impact_pct")
            users_cell = _fmt_int(iss.get("distinct_users")) + (f'<div class="small-muted">{imp:.3f}%</div>' if imp is not None else "")
            issues_rows += (
                f"<tr><td><code>{escape(short_type)}</code></td>"
                f"<td>{new_tag}</td>"
                f"<td class='wrap-cell'>{loc_cell}<div class='small-muted'>{cause}</div></td>"
                f"<td class='num'>{users_cell}</td>"
                f"<td class='num'>{_fmt_int(iss.get('error_report_count'))}</td>"
                f"<td class='num'><code>{escape(str(iss.get('first_version_code') or '—'))}</code></td></tr>"
            )
        issues_table = (
            '<div class="table-wrap"><table><thead><tr><th>Type</th><th>Origin</th><th>Location / Cause</th>'
            '<th class="num">Users</th><th class="num">Reports</th><th class="num">First VC</th></tr></thead>'
            f"<tbody>{issues_rows}</tbody></table></div>"
            if issues_rows
            else '<p class="muted">No ANR or Crash errorIssues returned for active version codes.</p>'
        )
        revs = play.get("reviews") if isinstance(play.get("reviews"), dict) else {}
        if revs.get("status") == "ok":
            rev_samples = "".join(
                f'<li><b>{int(r.get("rating") or 0)}★</b> '
                f'<code>v{escape(str(r.get("version_name") or r.get("version_code") or "?"))}</code> '
                f'({escape(str(r.get("device") or "device"))}, API {escape(str(r.get("os_version") or "?"))}): '
                f'{escape(str(r.get("text") or ""))}</li>'
                for r in (revs.get("low_star_samples") or ())
            )
            reviews_html = (
                f'<div class="subhead">Google Play User Reviews (sampled {revs.get("total_sampled", 0)} · '
                f'version-matched {revs.get("version_matched", 0)} · avg {revs.get("avg_rating") or "—"}★ · '
                f'{revs.get("low_star_count", 0)} low-star 1–2★)</div>'
                + (f"<ul>{rev_samples}</ul>" if rev_samples else '<p class="muted">No 1–2★ reviews matched this build in the latest sample.</p>')
            )
        else:
            reviews_html = (
                '<div class="subhead">Google Play User Reviews</div>'
                f'<p class="muted">Reviews API unavailable ({escape(str(revs.get("detail") or "scope not granted"))}) — '
                f'<a href="{escape(_safe_link("play_console_reviews"), quote=True)}" target="_blank">inspect manually in Play Console ↗</a>.</p>'
            )
        play_html = (
            '<section class="card">'
            '<div class="card-head"><h2>📱 Google Play Console — Track Review, Vitals &amp; Clusters</h2>'
            f'{_pill("ok" if play.get("lifecycle_state") != "RELEASE_LIFECYCLE_STATE_NOT_APPROVED" else "anomaly", str(play.get("lifecycle_state") or "OK"))}</div>'
            '<div class="meta-row">'
            f'<span><b>Track:</b> {escape(str(play.get("track") or "—"))}</span>'
            f'<span><b>Release:</b> <code>{escape(str(play.get("release_name") or app_ver))}</code></span>'
            f'<span><b>Rollout:</b> {_fmt_pct(play.get("user_fraction_pct"), 1) if play.get("user_fraction_pct") is not None else "100% / N/A"}</span>'
            f'<span><b>Vitals Freshness:</b> {escape(str(play.get("freshness_end_date") or "—"))}</span>'
            f'<span><b>Slow Start:</b> {_fmt_pct(play.get("slow_start_rate_pct"), 2)}</span>'
            f'<span><b>Slow Render (20fps):</b> {_fmt_pct(play.get("slow_rendering_20fps_pct"), 2)}</span>'
            '</div>'
            '<div class="subhead">Top ANR &amp; Crash Clusters (<code>errorIssues:search</code>)</div>'
            f"{issues_table}{reviews_html}"
            '<p class="small-muted" style="margin-top:10px;">Play review delayed? Contact '
            '<code>play-bd-ops@google.com</code> (technical) or <code>partnerdesk-na@google.com</code> (policy/expedite). '
            f'<a href="{escape(_safe_link("play_console_policy"), quote=True)}" target="_blank">Check Policy Status manually ↗</a> (no Google API).</p>'
            "</section>"
        )
    else:
        play_html = (
            '<section class="card card-degraded">'
            '<div class="card-head"><h2>📱 Google Play Console</h2>'
            f'{_pill("degraded", str(play.get("status") or "unavailable"))}</div>'
            f'<p>{escape(str(play.get("detail") or "Play Console signals unavailable — check MSFT VPN and az login."))}</p>'
            "</section>"
        )

    # Kusto Authenticator 13-scenario table
    if auth_health.get("status") == "ok":
        auth_rows = ""
        for sc in auth_health.get("scenarios") or ():
            err_cell = ""
            if sc.get("family") == "pn_cfa":
                err_cell = f"{_fmt_pct(sc.get('error_rate_pct'), 2)} ({_fmt_delta_pp(sc.get('error_delta_pp'), 2)})"
            else:
                err_cell = _fmt_pct(sc.get("failure_rate_pct"), 2)
            auth_rows += (
                f"<tr><td><b>{escape(str(sc.get('scenario') or ''))}</b></td>"
                f"<td>{escape(str(sc.get('metric') or ''))}</td>"
                f"<td class='num'>{_fmt_pct(sc.get('current_pct'), 2)}</td>"
                f"<td class='num'>{_fmt_pct(sc.get('baseline_pct'), 2)}</td>"
                f"<td class='num'>{_fmt_delta_pp(sc.get('delta_pp'), 2)}</td>"
                f"<td class='num'>{err_cell}</td>"
                f"<td class='num'>{_fmt_int(sc.get('current_volume'))}</td>"
                f"<td>{_pill(str(sc.get('verdict') or 'ok'))}</td></tr>"
            )
        auth_html = (
            '<section class="card">'
            '<div class="card-head"><h2>🔐 Authenticator Telemetry — All 13 Scenarios (Kusto MVs)</h2>'
            f'<span class="meta"><code>{escape(app_ver)}</code> vs <code>{escape(str(auth_health.get("baseline_version") or base_ver))}</code> ({auth_health.get("window_days", 14)}d)</span></div>'
            '<div class="table-wrap"><table><thead><tr><th>Scenario</th><th>Metric</th><th class="num">Current</th><th class="num">Baseline</th>'
            '<th class="num">Δ pp</th><th class="num">Fail / Err</th><th class="num">Volume</th><th>Status</th></tr></thead>'
            f"<tbody>{auth_rows}</tbody></table></div></section>"
        )
    else:
        auth_html = (
            '<section class="card card-degraded">'
            '<div class="card-head"><h2>🔐 Authenticator Telemetry (Kusto MVs)</h2>'
            f'{_pill("degraded", "Unavailable")}</div>'
            f'<p>{escape(str(auth_health.get("detail") or "Authenticator Kusto MVs unavailable."))}</p></section>'
        )

    # Kusto Broker section (host-scoped + fleet + latency + top error movers)
    if broker_health.get("status") == "ok":
        hs = broker_health.get("host_scoped") or {}
        hs_rows = "".join(
            f"<tr><td><b>{escape(str(k.get('label') or k.get('metric') or ''))}</b></td>"
            f"<td class='num'>{_fmt_pct(k.get('current_pct'), 3)}</td>"
            f"<td class='num'>{_fmt_pct(k.get('baseline_pct'), 3)}</td>"
            f"<td class='num'>{_fmt_delta_pp(k.get('delta_pp'), 3)}</td>"
            f"<td class='num'>{_fmt_int(k.get('current_volume'))}</td>"
            f"<td>{_pill(str(k.get('verdict') or 'ok'))}</td></tr>"
            for k in (hs.get("kpis") or ())
        )
        movers_rows = "".join(
            f"<tr><td><code>{escape(str(m.get('error_code') or ''))}</code></td>"
            f"<td class='num'>{_fmt_pct(m.get('current_share_pct'), 3)}</td>"
            f"<td class='num'>{_fmt_pct(m.get('baseline_share_pct'), 3)}</td>"
            f"<td class='num'>{_fmt_delta_pp(m.get('delta_pp'), 3)}</td>"
            f"<td class='num'>{_fmt_int(m.get('current_devices'))}</td></tr>"
            for m in (hs.get("top_error_movers") or ())[:8]
        )
        movers_html = (
            '<div class="subhead">Top Broker Error-Code Movers inside Authenticator</div>'
            '<div class="table-wrap"><table><thead><tr><th>Error Code</th><th class="num">Current Share</th>'
            '<th class="num">Baseline Share</th><th class="num">Δ pp</th><th class="num">Devices</th></tr></thead>'
            f"<tbody>{movers_rows}</tbody></table></div>"
            if movers_rows else ""
        )
        fleet = broker_health.get("fleet")
        fleet_html = ""
        if isinstance(fleet, dict):
            fk_rows = "".join(
                f"<tr><td><b>{escape(str(k.get('label') or ''))}</b></td>"
                f"<td class='num'>{_fmt_pct(k.get('current_pct'), 3)}</td>"
                f"<td class='num'>{_fmt_pct(k.get('baseline_pct'), 3)}</td>"
                f"<td class='num'>{_fmt_delta_pp(k.get('delta_pp'), 3)}</td>"
                f"<td>{_pill(str(k.get('verdict') or 'ok'))}</td></tr>"
                for k in (fleet.get("kpis") or ())
            )
            lat_rows = "".join(
                f"<tr><td><b>{escape(str(l.get('percentile') or ''))}</b></td>"
                f"<td class='num'>{_fmt_int(l.get('current_ms'))} ms</td>"
                f"<td class='num'>{_fmt_int(l.get('baseline_ms'))} ms</td>"
                f"<td class='num'>{('+' if (l.get('delta_ms') or 0) > 0 else '')}{_fmt_int(l.get('delta_ms'))} ms</td></tr>"
                for l in (fleet.get("latency") or ())
            )
            fleet_html = (
                f'<div class="subhead">Fleet-Wide Broker (<code>{escape(str(fleet.get("broker_version") or ""))}</code> '
                f'vs <code>{escape(str(fleet.get("baseline_version") or ""))}</code> · {_fmt_int(fleet.get("current_devices"))} devices)</div>'
                '<table><thead><tr><th>Metric</th><th class="num">Current</th><th class="num">Baseline</th><th class="num">Δ pp</th><th>Status</th></tr></thead>'
                f"<tbody>{fk_rows}</tbody></table>"
                + (
                    '<div class="subhead">Broker Latency Percentiles</div>'
                    '<table><thead><tr><th>Percentile</th><th class="num">Current</th><th class="num">Baseline</th><th class="num">Δ ms</th></tr></thead>'
                    f"<tbody>{lat_rows}</tbody></table>"
                    if lat_rows else ""
                )
            )
        broker_html = (
            '<section class="card">'
            '<div class="card-head"><h2>🧩 Broker Telemetry — Host-Scoped &amp; Fleet (Kusto MVs)</h2>'
            f'<span class="meta">Host <code>{escape(str(broker_health.get("package_name") or "com.azure.authenticator"))}</code> · {_fmt_int(hs.get("current_devices"))} devices</span></div>'
            '<table><thead><tr><th>Metric</th><th class="num">Current</th><th class="num">Baseline</th>'
            '<th class="num">Δ pp</th><th class="num">Devices</th><th>Status</th></tr></thead>'
            f"<tbody>{hs_rows}</tbody></table>{movers_html}{fleet_html}</section>"
        )
    else:
        broker_html = (
            '<section class="card card-degraded">'
            '<div class="card-head"><h2>🧩 Broker Telemetry (Kusto MVs)</h2>'
            f'{_pill("degraded", "Unavailable")}</div>'
            f'<p>{escape(str(broker_health.get("detail") or "Broker Kusto MVs unavailable."))}</p></section>'
        )

    # IcM + App Center side-by-side section
    if icms.get("status") == "ok":
        if icm_blocking:
            icm_items = "".join(
                f"<li>{_pill('anomaly', 'Sev' + str(c.get('severity')))} "
                + (_pill("watch", "Aria") + " " if c.get("is_aria_alert") else "")
                + (
                    f'<a href="{escape(_safe_http_url(c.get("url")), quote=True)}" target="_blank" rel="noopener noreferrer"><b>IcM #{escape(str(c.get("id") or ""))}</b></a>'
                    if _safe_http_url(c.get("url"))
                    else f'<b>IcM #{escape(str(c.get("id") or ""))}</b>'
                )
                + f': {escape(str(c.get("title") or ""))} <span class="small-muted">({escape(str(c.get("state") or ""))})</span></li>'
                for c in icm_blocking
            )
            icm_body = f"<ul>{icm_items}</ul>"
        else:
            icm_body = f'<p class="muted">Zero blocking Sev 0–2 or version-attributed IcMs on team {icms.get("team_id", 78848)} ({icms.get("other_active_count", 0)} unrelated active Sev3+).</p>'
    else:
        icm_body = f'<p class="muted">IcM MCP unavailable: {escape(str(icms.get("detail") or ""))}</p>'

    ac_status = str(appcenter.get("status") or "not_configured")
    if ac_status == "ok":
        ac_new = appcenter.get("new_crashes") or []
        ac_rows = "".join(
            f"<tr><td class='wrap-cell'><code>{escape(str(c.get('signature') or ''))}</code>"
            f"<div class='small-muted'>{escape(str(c.get('message') or ''))}</div></td>"
            f"<td>{_pill('watch' if c.get('is_native') else 'anomaly', 'Native?' if c.get('is_native') else 'New Java')}</td>"
            f"<td class='num'>{_fmt_int(c.get('count'))}</td><td class='num'>{_fmt_int(c.get('devices'))}</td></tr>"
            for c in ac_new[:8]
        )
        ac_body = (
            f'<div class="meta-row"><span><b>Current:</b> {_fmt_int(appcenter.get("current_crashes"))} crashes '
            f'({appcenter.get("current_per_1k") if appcenter.get("current_per_1k") is not None else "—"}/1k dev)</span>'
            f'<span><b>Baseline:</b> {_fmt_int(appcenter.get("baseline_crashes"))} crashes '
            f'({appcenter.get("baseline_per_1k") if appcenter.get("baseline_per_1k") is not None else "—"}/1k dev)</span>'
            f'<span><b>Rate Ratio:</b> {appcenter.get("rate_ratio") or "—"}x</span></div>'
            + (
                '<div class="subhead">Net-New Crash Signatures (anti-joined vs. prior releases)</div>'
                '<div class="table-wrap"><table><thead><tr><th>Signature</th><th>Kind</th><th class="num">Count</th><th class="num">Devices</th></tr></thead>'
                f"<tbody>{ac_rows}</tbody></table></div>"
                if ac_rows else '<p class="muted">No net-new crash signatures (count ≥ 5) vs. prior releases.</p>'
            )
        )
    elif ac_status == "not_configured":
        ac_body = (
            '<p class="muted">Optional App Center token not configured locally '
            '(<code>~/.android-release-reports/appcenter.token</code>). Play Console crash vitals &amp; '
            '<code>errorIssues</code> remain active above.</p>'
        )
    else:
        ac_body = f'<p class="muted">App Center error: {escape(str(appcenter.get("detail") or ""))}</p>'

    icm_ac_html = (
        '<section class="two-col">'
        '<div class="card">'
        f'<div class="card-head"><h2>🚨 Active IcMs &amp; Aria Alerts (Team {icms.get("team_id", 78848)})</h2>'
        f'{_pill("anomaly" if icm_blocking else ("ok" if icms.get("status") == "ok" else "degraded"))}</div>{icm_body}</div>'
        '<div class="card">'
        f'<div class="card-head"><h2>💥 App Center Crashes (Optional)</h2>{_pill(ac_status)}</div>{ac_body}</div>'
        "</section>"
    )

    # Drain-over-drain timeline table
    hist_rows = ""
    for h in reversed(history[-30:]):
        ts = str(h.get("checked_at") or "")[:19].replace("T", " ")
        hist_rows += (
            f"<tr><td><code>{escape(ts)}Z</code></td>"
            f"<td class='num'>{h.get('elapsed_business_days', 0)}/{h.get('required_business_days', req_days)}d</td>"
            f"<td class='num'>{_fmt_pct(h.get('adoption_pct'), 1) if h.get('adoption_pct') is not None else '—'}</td>"
            f"<td class='num'>{_fmt_pct(h.get('play_anr_pct'), 3)}</td>"
            f"<td class='num'>{_fmt_pct(h.get('play_crash_pct'), 3)}</td>"
            f"<td class='num'>{h.get('blocking_icms') if h.get('blocking_icms') is not None else '—'}</td>"
            f"<td class='num'>{h.get('anomaly_count', 0)} / {h.get('degraded_count', 0)}</td>"
            f"<td>{_pill(str(h.get('verdict') or 'healthy'))}</td></tr>"
        )
    history_html = (
        '<section class="card">'
        f'<div class="card-head"><h2>⏱ Drain-over-Drain Bake Timeline ({len(history)} drain(s))</h2>'
        '<span class="meta">Updated automatically on every 2h drain</span></div>'
        '<div class="table-wrap"><table><thead><tr><th>Drain Time (UTC)</th><th class="num">Bake</th><th class="num">Adoption</th>'
        '<th class="num">Play ANR</th><th class="num">Play Crash</th><th class="num">IcMs</th>'
        '<th class="num">Anom / Deg</th><th>Verdict</th></tr></thead>'
        f"<tbody>{hist_rows or '<tr><td colspan=8 class=muted>No drains recorded yet.</td></tr>'}</tbody></table></div>"
        "</section>"
    )

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>Rollout Health Report — {escape(release_id)} ({escape(ring_label)})</title>
<style>
  :root {{ --bg:#0b0f19; --card:#131a2a; --border:#25304a; --text:#e5ecf6; --muted:#94a3b8; --accent:#60a5fa; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; padding:22px; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif; background:var(--bg); color:var(--text); font-size:13.5px; line-height:1.5; }}
  .wrap {{ max-width:1180px; margin:0 auto; }}
  header {{ background:linear-gradient(135deg,#0f2a52,#131a2a); border:1px solid var(--border); border-radius:12px; padding:18px 22px; margin-bottom:16px; }}
  .eyebrow {{ font-size:11px; text-transform:uppercase; letter-spacing:.08em; color:#93c5fd; font-weight:700; }}
  h1 {{ margin:4px 0 6px; font-size:21px; }}
  h2 {{ margin:0; font-size:15px; }}
  .meta-row {{ display:flex; flex-wrap:wrap; gap:14px; color:var(--muted); font-size:12.5px; margin-top:6px; }}
  .meta-row b {{ color:var(--text); }}
  .qlinks {{ display:flex; flex-wrap:wrap; gap:8px; margin-top:12px; }}
  .qlink {{ color:#93c5fd; text-decoration:none; background:rgba(59,130,246,.12); border:1px solid rgba(59,130,246,.3); border-radius:6px; padding:4px 9px; font-size:12px; font-weight:600; }}
  .qlink:hover {{ background:rgba(59,130,246,.22); }}
  .banner {{ border-radius:10px; padding:12px 16px; margin-bottom:16px; font-weight:700; display:flex; justify-content:space-between; align-items:center; gap:12px; border:1px solid; }}
  .banner-ok {{ background:rgba(16,185,129,.12); border-color:rgba(16,185,129,.4); color:#6ee7b7; }}
  .banner-warn {{ background:rgba(245,158,11,.12); border-color:rgba(245,158,11,.45); color:#fcd34d; }}
  .banner-degraded {{ background:rgba(249,115,22,.14); border-color:rgba(249,115,22,.45); color:#fdba74; }}
  .banner-danger {{ background:rgba(239,68,68,.15); border-color:rgba(239,68,68,.5); color:#fca5a5; }}
  .kpi-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(200px,1fr)); gap:12px; margin-bottom:16px; }}
  .kpi {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:13px 15px; }}
  .kpi-lbl {{ font-size:11px; text-transform:uppercase; letter-spacing:.05em; color:var(--muted); font-weight:600; }}
  .kpi-val {{ font-size:21px; font-weight:700; margin:4px 0 2px; }}
  .kpi-sub {{ font-size:11.5px; color:var(--muted); }}
  .card {{ background:var(--card); border:1px solid var(--border); border-radius:10px; padding:16px 18px; margin-bottom:16px; min-width:0; }}
  .table-wrap {{ width:100%; overflow-x:auto; }}
  .wrap-cell {{ overflow-wrap:anywhere; word-break:break-word; }}
  .attr-card {{ margin-top:14px; border:1px solid var(--border); border-radius:10px; background:rgba(15,23,42,.65); overflow:hidden; }}
  .attr-head {{ padding:9px 14px; font-size:11.5px; font-weight:700; letter-spacing:.05em; text-transform:uppercase; color:#93c5fd; background:rgba(30,41,59,.75); border-bottom:1px solid var(--border); }}
  .attr-row {{ display:grid; grid-template-columns:130px minmax(0,1fr); gap:12px; padding:9px 14px; border-top:1px solid rgba(37,48,74,.65); font-size:12.5px; }}
  .attr-k {{ font-size:11px; font-weight:700; letter-spacing:.05em; color:var(--muted); text-transform:uppercase; padding-top:2px; }}
  .attr-v {{ min-width:0; overflow-wrap:anywhere; }}
  .attr-pr {{ padding:9px 11px; border:1px solid var(--border); border-radius:8px; background:rgba(11,15,25,.6); margin-bottom:8px; }}
  .attr-pr:last-child {{ margin-bottom:0; }}
  .attr-pr-head {{ display:flex; align-items:center; flex-wrap:wrap; gap:6px; margin-bottom:4px; }}
  .attr-pr-body {{ margin-top:4px; color:#cbd5e1; font-size:12.5px; }}
  .card-danger {{ border-color:rgba(239,68,68,.55); background:rgba(239,68,68,.07); }}
  .card-degraded {{ border-color:rgba(249,115,22,.5); background:rgba(249,115,22,.07); }}
  .card-warn {{ border-color:rgba(245,158,11,.45); background:rgba(245,158,11,.06); }}
  .card-ai {{ border-color:rgba(129,140,248,.55); background:rgba(99,102,241,.09); }}
  .card-head {{ display:flex; justify-content:space-between; align-items:center; gap:10px; margin-bottom:10px; flex-wrap:wrap; }}
  .meta {{ font-size:12px; color:var(--muted); }}
  .muted {{ color:var(--muted); margin:4px 0; }}
  .small-muted {{ font-size:11.5px; color:var(--muted); }}
  .subhead {{ font-size:12px; font-weight:700; text-transform:uppercase; letter-spacing:.05em; color:#93c5fd; margin:14px 0 6px; }}
  .pill {{ display:inline-block; padding:2px 9px; border-radius:999px; font-size:11.5px; font-weight:700; white-space:nowrap; }}
  .two-col {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(360px,1fr)); gap:16px; }}
  .halt-box {{ margin-top:10px; padding:10px 12px; border-radius:8px; background:rgba(15,23,42,.65); border:1px solid rgba(239,68,68,.35); font-size:12.5px; }}
  table {{ width:100%; border-collapse:collapse; margin-top:6px; font-size:12.5px; }}
  th, td {{ padding:7px 9px; border-top:1px solid var(--border); text-align:left; vertical-align:top; }}
  thead th {{ border-top:none; color:var(--muted); font-size:11px; text-transform:uppercase; letter-spacing:.04em; background:rgba(15,23,42,.5); }}
  td.num, th.num {{ text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }}
  code {{ font-family:Consolas,"SFMono-Regular",monospace; font-size:12px; background:rgba(148,163,184,.14); padding:1px 5px; border-radius:4px; }}
  a {{ color:var(--accent); }}
  ul {{ margin:6px 0 0 18px; padding:0; }}
  li {{ margin-bottom:5px; }}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <div class="eyebrow">Android Release Orchestrator · Phase 6 Unified Rollout Health Report</div>
    <h1>{escape(ring_label)} Bake — Release {escape(release_id)}</h1>
    <div class="meta-row">
      <span><b>Authenticator:</b> <code>{escape(app_ver)}</code> (baseline <code>{escape(base_ver)}</code>)</span>
      <span><b>Broker:</b> <code>{escape(broker_ver)}</code></span>
      <span><b>Pipeline 397224:</b> <code>#{escape(str(snapshot.get("build_id") or "—"))}</code></span>
      <span><b>Last Drain:</b> {escape(checked_at[:19].replace("T", " "))} UTC</span>
    </div>
    <div class="qlinks">{links_html}</div>
  </header>

  <div class="banner {banner_cls}">
    <span>{escape(banner_title)}</span>
    {_pill(verdict)}
  </div>

  {"".join(callouts_parts)}
  {_render_ai_section(effective_ai)}
  {kpi_tiles}
  {play_html}
  {auth_html}
  {broker_html}
  {icm_ac_html}
  {history_html}
</div>
</body>
</html>
"""


def persist_bake_report(
    release_id: str,
    step_id: str,
    snapshot: dict[str, Any],
    *,
    append_history: bool = True,
    ai_triage: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Persist snapshot JSON, append drain history JSONL, and regenerate the standalone HTML report."""
    existing_snap = read_snapshot(release_id, step_id) or {}
    merged_ai = ai_triage if ai_triage is not None else (snapshot.get("ai_triage") or existing_snap.get("ai_triage"))
    full_snap = {**snapshot, "release_id": release_id, "step_id": step_id}
    if merged_ai:
        full_snap["ai_triage"] = merged_ai

    play = full_snap.get("play_console") if isinstance(full_snap.get("play_console"), dict) else {}
    adoption = full_snap.get("adoption") if isinstance(full_snap.get("adoption"), dict) else {}
    icms = full_snap.get("icms") if isinstance(full_snap.get("icms"), dict) else {}
    hist_entry = {
        "checked_at": full_snap.get("checked_at"),
        "elapsed_business_days": full_snap.get("elapsed_business_days"),
        "required_business_days": full_snap.get("required_business_days"),
        "adoption_pct": adoption.get("adoption_pct") if adoption.get("status") == "ok" else None,
        "play_anr_pct": play.get("user_perceived_anr_rate_pct") if play.get("status") == "ok" else None,
        "play_crash_pct": play.get("user_perceived_crash_rate_pct") if play.get("status") == "ok" else None,
        "blocking_icms": len(icms.get("blocking") or ()) if icms.get("status") == "ok" else None,
        "anomaly_count": len(full_snap.get("anomalies") or ()),
        "degraded_count": len(full_snap.get("degraded") or ()),
        "watch_count": len(full_snap.get("warnings") or ()),
        "verdict": full_snap.get("verdict") or "healthy",
    }
    history = (
        append_history_entry(release_id, step_id, hist_entry)
        if append_history
        else read_history(release_id, step_id)
    )
    snap_path = write_snapshot(release_id, step_id, full_snap)
    html_doc = render_bake_report_html(full_snap, history, ai_triage=merged_ai)
    out_path = html_report_path(release_id, step_id)
    _atomic_write_text(out_path, html_doc)
    abs_str = str(out_path)
    return {
        "report_path": abs_str,
        "report_url": report_url_for_path(abs_str),
        "snapshot_path": snap_path,
        "history_count": len(history),
    }


def update_report_with_ai_triage(
    release_id: str,
    step_id: str,
    ai_triage: dict[str, Any],
) -> dict[str, Any] | None:
    """Attach Tier 2 AI causal synthesis to an existing bake snapshot and regenerate HTML without adding a drain row."""
    snap = read_snapshot(release_id, step_id)
    if not snap:
        return None
    return persist_bake_report(
        release_id,
        step_id,
        snap,
        append_history=False,
        ai_triage=ai_triage,
    )
