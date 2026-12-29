# Copyright (c) Microsoft Corporation. All rights reserved.
"""Step: `partner.teams_dev` — post the `[AOSP] Authenticator App Release` announcement to
the Teams Devices → Authenticator Release channel (redirected to self-chat in `test` profile)."""
from __future__ import annotations

from orchestrator.outcomes import Blocked, NeedsSkill
from orchestrator.step_context import MISSING, StepContext
from steps.lib import templating as T
from tools import pipelines as P
from tools.coordinates import coords

ID = "teams_dev"
KIND = "auto_notify"
NAME = "Post Authenticator release announcement to Teams Devices channel"
REQUIRED_TOOLS = ("microsoft_teams",)


def _month_year(context: StepContext) -> str:
    from orchestrator import schedule
    return schedule.target_month_label(context.release) or str(context.release.release_id)


def _wiki_url(context: StepContext) -> str | None:
    try:
        rec = context.evidence.step("rollout_start", "wiki_payload")
        return next((str(l.get("url") or "").strip() for l in (rec.links or ()) if l.get("url")), None)
    except Exception:  # noqa: BLE001
        return None


def build(context: StepContext):
    from orchestrator import environment as env

    final_auth = (context.evidence.pipeline_runs or {}).get("final_auth") or {}
    app_ver = str(context.input("app_version", MISSING) if context.input("app_version", MISSING) is not MISSING else (final_auth.get("authenticator_version") or "")).strip()
    if not app_ver:
        return Blocked(
            "teams_dev: no Authenticator version recorded in `pipeline_runs.final_auth` — "
            "complete Phase 5 (`rollout_start.identify_auth_build`) first."
        )
    ngms_semver = P.normalize_ngms_semver(app_ver) or app_ver
    auth_bid = str(final_auth.get("authenticator_build_id") or "").strip()
    rel_run_id = str(final_auth.get("release_pipeline_run_id") or "").strip()
    rel_run_url = str(final_auth.get("release_pipeline_run_url") or (P.auth_build_url(rel_run_id) if rel_run_id else "")).strip()
    build_url = P.auth_build_url(auth_bid) if auth_bid else ""
    feed_url = coords.link("aosp_management_feed")
    wiki_url = _wiki_url(context)

    month_year = _month_year(context)
    subject = f"[AOSP] Authenticator App {month_year} Release ({app_ver})"

    rows = [
        f"<tr><td><b>Authenticator Version</b></td><td><code>{T.esc(app_ver)}</code></td></tr>",
        f'<tr><td><b>nGMS / AOSP Package</b></td><td><a href="{T.esc(feed_url)}"><code>com.azure.authenticator {T.esc(ngms_semver)}</code> (AOSPManagement)</a></td></tr>',
    ]
    if build_url:
        rows.append(f'<tr><td><b>AndroidBuild-1ES Build</b></td><td><a href="{T.esc(build_url)}">Run #{T.esc(auth_bid)}</a></td></tr>')
    if rel_run_url:
        rows.append(f'<tr><td><b>Release Pipeline (397224)</b></td><td><a href="{T.esc(rel_run_url)}">Run #{T.esc(rel_run_id or "397224")}</a></td></tr>')
    if wiki_url:
        rows.append(f'<tr><td><b>Release Payload Wiki</b></td><td><a href="{T.esc(wiki_url)}">Payload Summary</a></td></tr>')

    html = (
        "<div>"
        "<p>Hi Teams Devices team,</p>"
        f"<p>The Microsoft Authenticator Android <b>{T.esc(month_year)}</b> release (<code>{T.esc(app_ver)}</code>) "
        "has completed 100% Google Play Production bake and has been published to the <b>AOSPManagement (nGMS)</b> feed.</p>"
        '<table border="1" cellpadding="6" cellspacing="0">'
        f'{"".join(rows)}</table>'
        "<p>Please reach out if you observe any issues on AOSP / Teams Devices.</p>"
        "</div>"
    )

    ov_chan = context.input("post_to", MISSING)
    ov_chat = context.input("send_to", MISSING)
    target = env.resolve_teams_channel(
        "teams_devices",
        override_chat=(None if ov_chat is MISSING else ov_chat),
        override_channel=(None if ov_chan is MISSING else ov_chan),
    )

    if target["mode"] == "chat":
        redirected_html = (
            f"<div><p><b>[TEST · intended channel: '{T.esc(target.get('intended', 'Authenticator Release'))}' "
            f"· {T.esc(subject)}]</b></p></div>" + html
        )
        return NeedsSkill(
            tool="workiq_send_chat_message",
            payload={
                "chatId": target["chat_id"],
                "content": redirected_html,
                "contentType": "html",
            },
            record_as=ID,
            summary=f"Post '{subject}' to {target['label']}",
            note=f"[test-redirect] posted Teams Devices release announcement to {target['label']}",
            outbound=True,
        )

    return NeedsSkill(
        tool="microsoft_teams-SendMessageToChannel",
        payload={
            "teamId": target["team_id"],
            "channelId": target["channel_id"],
            "subject": subject,
            "content": html,
            "contentType": "html",
        },
        record_as=ID,
        summary=f"Post '{subject}' to {target['label']}",
        note=f"posted Teams Devices release announcement to {target['label']}",
        outbound=True,
    )


KNOWLEDGE = {
    "summary": "Automatically post the `[AOSP] Authenticator App Release` announcement in the Teams Devices channel.",
    "what": (
        "Depends on `partner.ngms` so Teams Devices is only notified once the nGMS package is verified live "
        "in `AOSPManagement`. Composes a structured announcement with the Authenticator version, nGMS SemVer "
        "package link, `AndroidBuild-1ES` build link, and Payload Wiki link.\n"
    ),
    "who": (
        "Posted automatically by Release Console once `partner.ngms` completes "
        "(redirected to your Notes to Self chat in Test Profile; live Teams Devices channel in Prod Profile).\n"
    ),
    "where": [
        "Teams channel: Teams Devices → **Authenticator Release** (`19:1c4033319ad246399756e4ea90a726ca@thread.tacv2`)",
    ],
    "how": (
        "No manual action needed when Auto-Drain delivers cleanly. If posting fails, post the version and "
        "`AOSPManagement` feed link manually in the Teams Devices channel and click **Mark Complete**.\n"
    ),
    "links": [
        {"name": "Teams Devices — Authenticator Release Channel", "url": coords.link("teams_devices_channel")},
        {"name": "AOSPManagement nGMS Feed", "url": coords.link("aosp_management_feed")},
    ],
}
