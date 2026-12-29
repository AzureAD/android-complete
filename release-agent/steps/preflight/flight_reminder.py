"""Step: `flight_reminder` — combined feature-owner reminders (Phase 0, S3/S4/S5).

Three checklist reminders (user-facing strings by CCD-7 · local flights ·
feature-flag freeze / default-OFF review) folded into ONE Teams message to the
Android Core Team. Posting to Teams needs the WorkIQ MCP the engine can't reach,
so this is an `external` step: `build()` resolves the message + target and
returns a NeedsSkill(workiq_send_chat_message) for the skill to send.

Posts to the configured Android Core Team target from `config/environment.yaml`
(`self` in `test` profile, live group chat in `prod` profile). See
EXTERNAL-REFERENCES.md for the fixed links.
"""
from __future__ import annotations

import os

from orchestrator.step_context import MISSING, StepContext, thaw

from orchestrator import schedule
from orchestrator.outcomes import NeedsSkill, Blocked
from steps.lib import templating as T
from steps.lib.context import release_ctx, resolve_chat_target, SELF_CHAT_ID
from tools import flights_audit as FA
from tools.coordinates import coords

ID = "flight_reminder"
KIND = "auto_notify"
NAME = 'Send feature-owner reminders (strings · flights · flag-freeze)'
REQUIRED_TOOLS = ('workiq',)

# Step config (co-located). Target resolved via `config/environment.yaml` active profile.
_CHAT = coords.team("android_core")
CONFIG = {
    "live_chat_id": _CHAT["chat"],
    "live_chat_name": _CHAT["name"],
    "links": {
        "localization": "https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android/android-auth-libraries/releases/combined-release-checklist/localization",
        "variable_group": "https://identitydivision.visualstudio.com/Engineering/_library?itemType=VariableGroups&view=VariableGroupView&variableGroupId=40&path=release",
        "ecs_flight_history": "https://msazure.visualstudio.com/One/_git/AD-MFA-phonefactor-phoneApp-android?path=/PhoneFactor/ExperimentationLibrary/src/main/java/com/microsoft/authenticator/experimentation/ecs/entities/EcsFlight.kt&version=GBworking",
    },
}


def _render_html_table(rows: list[dict]) -> str:
    th_style = "text-align:left;padding:6px 8px;border:1px solid #d0d7de;background:#f6f8fa;font-weight:600;"
    td_style = "text-align:left;padding:6px 8px;border:1px solid #d0d7de;vertical-align:top;"
    tr_html = []
    for r in rows:
        repo = str(r.get("repo") or "").strip()
        fname = str(r.get("flag_name") or "").strip()
        display_name = f"[{repo}] {fname}" if repo else fname
        owner = str(r.get("owner") or "TBD")
        def_val = str(r.get("default_value") or "—")
        rel_val = str(r.get("release_var_value") or "(not set)")
        action = str(r.get("action") or "—")
        is_warn = r.get("status") == "action_required"
        act_style = f"{td_style}color:#b54708;font-weight:600;" if is_warn else f"{td_style}color:#027a48;font-weight:600;"
        tr_html.append(
            "<tr>"
            f"<td style=\"{td_style}\"><code>{T.esc(display_name)}</code></td>"
            f"<td style=\"{td_style}\">{T.esc(owner)}</td>"
            f"<td style=\"{td_style}\"><code>{T.esc(def_val)}</code></td>"
            f"<td style=\"{td_style}\"><code>{T.esc(rel_val)}</code></td>"
            f"<td style=\"{act_style}\">{T.esc(action)}</td>"
            "</tr>"
        )
    return (
        "<table style=\"border-collapse:collapse;width:100%;font-size:13px;\">"
        "<thead><tr>"
        f"<th style=\"{th_style}\">Flag Name</th>"
        f"<th style=\"{th_style}\">Owner</th>"
        f"<th style=\"{th_style}\">Default Value</th>"
        f"<th style=\"{th_style}\">Release Variable</th>"
        f"<th style=\"{th_style}\">Action</th>"
        "</tr></thead>"
        f"<tbody>{''.join(tr_html)}</tbody>"
        "</table>"
    )


def _render_flags_table(audit: dict | None) -> str:
    """Render Teams-friendly HTML tables for (1) newly introduced flags and (2) default-changed flag cleanup."""
    if not isinstance(audit, dict):
        return ""
    new_rows = audit.get("rows") or []
    flipped_rows = audit.get("default_changed_rows") or []
    comps = audit.get("comparisons") or {}
    scope_bits = []
    for key, label in (("common", "Common"), ("broker", "Broker")):
        c = comps.get(key)
        if isinstance(c, dict) and c.get("from"):
            scope_bits.append(f"{label} <code>{T.esc(c['from'])}</code> → <code>{T.esc(c.get('to') or 'origin/dev')}</code>")
    scope_note = f" ({' · '.join(scope_bits)})" if scope_bits else ""

    sections: list[str] = []
    if not new_rows:
        sections.append(
            f"<p><b>📋 New Broker &amp; Common Flags{scope_note}:</b> "
            "No newly added flags detected since the last release.</p>"
        )
    else:
        new_req = sum(1 for r in new_rows if r.get("status") == "action_required")
        new_tail = f" — <b>{new_req} action(s) required</b>" if new_req > 0 else " — <b>all OK</b>"
        sections.append(
            f"<p><b>📋 New Broker &amp; Common Flags{scope_note}</b>{new_tail}:</p>"
            + _render_html_table(new_rows)
        )

    if flipped_rows:
        flip_req = sum(1 for r in flipped_rows if r.get("status") == "action_required")
        flip_tail = (
            f" — <b>{flip_req} cleanup action(s) required</b>"
            if flip_req > 0
            else " — <b>all cleaned up</b>"
        )
        sections.append(
            f"<p><b>🧹 Default-Changed Flags — Verify Removed from Release Variable</b>{flip_tail}:</p>"
            + _render_html_table(flipped_rows)
        )

    return "\n".join(sections)


def _html(
    ctx: dict,
    links: dict,
    audit: dict | None = None,
    *,
    has_sdk: bool = True,
    has_auth: bool = True,
) -> str:
    """Teams-friendly HTML for the combined feature-owner reminders."""
    loc = links.get("localization", "#")
    vg = links.get("variable_group", "#")
    ecs = links.get("ecs_flight_history", "#")
    table_html = _render_flags_table(audit) if has_sdk else ""
    table_block = f"\n{table_html}" if table_html else ""
    bullets: list[str] = []
    if has_auth:
        bullets.append(
            f'  <li>🌐 <b>[Auth App] Merge user-facing strings by {T.esc(ctx["ccd7_date"])} (CCD−7)</b><br>'
            f'It is each Feature Owner\'s <b>sole responsibility</b> to ensure every Authenticator PR with a new or '
            f'modified user-facing string is <b>merged by {T.esc(ctx["ccd7_date"])} (CCD−7)</b>. Strings landing inside '
            f'the 1-week window are <b>not guaranteed</b> to be localized — call out any late strings and escalate to '
            f'the team lead if not resolved by end of day. → <a href="{loc}">Localization Instructions</a></li>'
        )
    if has_sdk:
        bullets.append(
            f'  <li>🛫 <b>[Broker &amp; Common] Update local flights</b> — Review the tables below and update '
            f'<code>local-flights</code> in the <code>release</code> variable group before Code Complete (the release '
            f'engineer will <b>not</b> edit flight values on your behalf). → <a href="{vg}">Release variable group</a><br>'
            f'&nbsp;&nbsp;• <b>If new &amp; planned to roll out this period</b> (or enabled by default) → add to '
            f'<code>local-flights</code> as <code>true</code> (keep code default OFF unless approved) so MRWP Local tests it.<br>'
            f'&nbsp;&nbsp;• <b>If new, default-OFF, &amp; not rolling out yet</b> (or depends on another flight) → leaving '
            f'it unset in <code>local-flights</code> may be intentional; review and confirm.<br>'
            f'&nbsp;&nbsp;• <b>If an existing flight\'s code default flipped to <code>true</code></b> → remove it from '
            f'<code>local-flights</code> once no longer needed.</li>'
        )
    if has_auth:
        bullets.append(
            f'  <li>🚦 <b>[Auth App] Feature-flag freeze &amp; default-OFF review</b><br>'
            f'Review all features added since the last release and ensure they are <b>default OFF</b>; any feature '
            f'rolling out <b>default ON</b> requires explicit <b>Team Lead / Engineering Manager approval documented '
            f'in the release wiki</b>, and the release should be <b>blocked</b> if such approval is missing. '
            f'<b>No feature work is allowed after Code Complete (CCD)</b> — all feature-flag changes must land before '
            f'CCD, and any flag changes after CCD require the same cherry-pick approval process as code changes. '
            f'Review <code>EcsFlight.kt</code> history since the last Code Complete to verify compliance. → '
            f'<a href="{ecs}">EcsFlight.kt history</a></li>'
        )
    if len(bullets) == 1:
        count_html = "<b>this reminder</b>"
    elif len(bullets) == 2:
        count_html = "these <b>two reminders</b>"
    else:
        count_html = "these <b>three reminders</b>"
    ul_body = "\n".join(bullets)
    return f"""\
<p>📣 <b>{T.esc(ctx['month'])} Release — Feature-Owner Reminders</b></p>
<p>Hi Android Core Team — as we approach Code Complete (<b>📅 {T.esc(ctx['ccd_long'])}</b>), please action {count_html}:</p>
<ul>
{ul_body}
</ul>{table_block}
<p>Thanks,<br><b>{T.esc(ctx['owner'])}</b></p>"""

def build(context: StepContext):
    """Resolve the reminder into a NeedsSkill(workiq_send_chat_message), or Blocked
    if the release has no CCD."""
    if not context.release.ccd:
        return Blocked("no CCD set for this release")
    if schedule.parse_date(context.release.ccd) is None:
        return Blocked("invalid CCD for this release")

    cfg = CONFIG
    ctx = release_ctx(context)
    ccd = schedule.parse_date(context.release.ccd)
    ctx["ccd7_date"] = schedule.anchor_date(ccd, "CCD-7").strftime("%m/%d/%Y")

    targets = tuple(getattr(context.release, "targets", None) or ("sdk", "authenticator"))
    has_sdk = "sdk" in targets
    has_auth = "authenticator" in targets

    inj_audit = context.input("flights_audit", MISSING)
    audit = None
    if has_sdk:
        if inj_audit is not MISSING:
            audit = thaw(inj_audit) if inj_audit is not None else None
        else:
            is_live_pytest = (
                bool(os.environ.get("PYTEST_CURRENT_TEST"))
                and getattr(FA.collect_new_flags_audit, "__module__", "") == "tools.flights_audit"
            )
            if not is_live_pytest:
                ok_a, audit, det_a = FA.collect_new_flags_audit(fetch_remote=True)
                if not ok_a:
                    return Blocked(
                        f"flight_reminder: could not build Broker/Common flags verification table ({det_a}). "
                        "Verify `az login` and git repo access, then retry."
                    )

    html = _html(ctx, cfg.get("links", {}) or {}, audit=audit, has_sdk=has_sdk, has_auth=has_auth)
    chat_id, target_note, banner = resolve_chat_target(
        context, cfg.get("live_chat_id"), cfg.get("live_chat_name", "the group chat"),
        team_key="android_core",
    )
    note_prefix = "[test-redirect] " if banner else ""

    return NeedsSkill(
        tool="workiq_send_chat_message",
        payload={"chatId": chat_id, "content": banner + html, "contentType": "html"},
        record_as=ID,
        summary=f"Post the flight & string reminders to {target_note}",
        note=f"{note_prefix}posted to {target_note}",
        outbound=True,
    )

KNOWLEDGE = {
    'summary': 'Post the combined feature-owner reminders and Broker/Common local-flights verification tables to the Android Core Team Teams chat.',
    'what': (
        'Posts one Teams message with three pre-CCD reminders for feature owners:\n'
        '1. **[Auth App] Merge user-facing strings by CCD−7**.\n'
        '2. **[Broker & Common] Update `local-flights` in the `release` variable group (#40)** — '
        'accompanied by two automated verification tables comparing `CommonFlight.java` and `BrokerFlight.java` '
        'from the previous release tag (`vX.Y.Z`) to `origin/dev` against ADO variable group `#40`:\n'
        '   - **New Broker & Common Flags:** verifies each new flag against `local-flights` (flags `default=true` missing '
        'from `local-flights` or disabled in `local-flights` as `Action Required`; flags `default=false` unset as `Review Required`; '
        '`default=false` with `local-flights=true` as `OK`).\n'
        '   - **Default-Changed Flags (Cleanup):** verifies existing flags whose code default flipped have been removed from `local-flights`.\n'
        '3. **[Auth App] Feature-flag freeze & default-OFF review** (`EcsFlight.kt` history).\n'
    ),
    'who': 'Posted automatically by Release Console when Phase 0 opens (redirected to your Notes to Self chat in Test Profile).\n',
    'how': (
        'Requires `az login` (to read ADO variable group `#40`) and up-to-date local `common` / `broker` checkouts. '
        'If posting is blocked, verify `az login` and retry; or post the 3-point reminder and flag audit manually in the '
        'Android Core Team Teams chat (linking localization instructions, the release variable group, and `EcsFlight.kt` '
        'history below), then mark this step completed manually.\n'
    ),
    'links': [
        {
            'name': 'Localization instructions',
            'url': 'https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android/android-auth-libraries/releases/combined-release-checklist/localization',
        },
        {
            'name': 'release variable group (#40 local-flights)',
            'url': 'https://identitydivision.visualstudio.com/Engineering/_library?itemType=VariableGroups&view=VariableGroupView&variableGroupId=40&path=release',
        },
        {
            'name': 'EcsFlight.kt history (flag-freeze review)',
            'url': 'https://msazure.visualstudio.com/One/_git/AD-MFA-phonefactor-phoneApp-android?path=/PhoneFactor/ExperimentationLibrary/src/main/java/com/microsoft/authenticator/experimentation/ecs/entities/EcsFlight.kt&version=GBworking',
        },
    ],
    'faqs': [
        {
            'q': 'Why CCD-7 for strings?',
            'a': "Strings merged inside the 1-week window aren't guaranteed to be localized in "
                 'time, so user-facing strings must land by CCD-7.',
        },
        {
            'q': 'When should a new Broker/Common flag be added to `local-flights`?',
            'a': 'If it is enabled by default (`true`) or planned to roll out in this release period, set it to `true` in '
                 '`local-flights` (variable group `#40`) so MRWP Local validation tests it. If it is default-OFF and '
                 'deferred or depends on another flight, review and confirm leaving it unset is intentional. Once an '
                 'existing flag flips to default `true`, remove it from `local-flights`.',
        },
    ],
}
