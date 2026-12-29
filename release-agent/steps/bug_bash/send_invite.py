"""Step: `send_invite` — schedule the combined Bug Bash and send the Teams meeting invite
(Phase 3, bug_bash).

Composes the Bug Bash meeting from the release's real artifacts and returns a
NeedsSkill(workiq_create_event) the skill executes (the engine can't create calendar
events). The invite body is rendered from templates/bug-bash-invite.html (edit the file to
restyle — the step always renders from it).

When (agreed rule, see tools.invite.schedule_bugbash):
  * all scheduling uses America/Los_Angeles, not the owner or runner timezone
  * reached after 3pm or on a weekend -> next BUSINESS morning at 09:00
  * reached before 3pm on a weekday    -> later the SAME day, no earlier than 09:00
  Weekends roll forward to Monday. ~2h duration (extend if failures need investigation).

Recipients come from `emails.bug_bash_invite` in `config/environment.yaml` (`@owner` in
`test` profile, Azure Identity Android SDK / Android Identity DLs + Dublin CIAM alias in `prod`).

Links come from prior steps + Phase 2 (no re-discovery):
  * Broker test plan  <- clone_plans_broker.data.plan_id   (blocks if not cloned)
  * Auth test suite   <- clone_plans_auth.data.suite_id     (blocks if not created)
  * ECS / Local MRWP  <- state.pipeline_runs latest rc      (blocks if unresolved)
  * Auth ECS build    <- latest rc.auth.build.run_id         (blocks if missing/stale)
  * Local flags       <- ADO variable group 40 'local-flights' (live; TBD on failure)

Step defaults (`step_defaults` / offline scenarios):
  now      : override the clock (ISO) so the schedule rule is deterministic in tests.
  flags    : inject the local-flights string (skip the live var-group fetch).
  send_to  : redirect the invite to these attendee(s) for testing (payload override).
"""
from __future__ import annotations

from orchestrator.step_context import StepContext, thaw

from datetime import datetime
from dataclasses import asdict
from html import escape
from urllib.parse import urlparse

from orchestrator import schedule
from orchestrator.delivery import fingerprint
from orchestrator.outcomes import NeedsSkill, Blocked
from steps.lib.context import resolve_recipients
from orchestrator.step_context import MISSING
from steps.build_verify._common import valid_id
from tools import invite as I
from tools import testplans as T
from tools.pipelines.auth_app import auth_build_url

ID = "send_invite"
KIND = "auto_notify"
NAME = 'Schedule Bug Bash + send Teams invite'
REQUIRED_TOOLS = ('workiq',)
MANUAL_RESULT = True

# The real invite recipients (the Azure Identity Android SDK / Android Identity team DL +
# the Dublin CIAM alias). Redirect for a test with the `send_to` knob.
RECIPIENTS = ["androididentity@microsoft.com", "idnadevexciamdublin@microsoft.com"]

def _latest_rc(context):
    rcs = context.evidence.pipeline_runs.get("rcs")
    return rcs[-1] if isinstance(rcs, list) and rcs and isinstance(rcs[-1], dict) else {}

def source_matches(context, *steps, pipelines=False):
    fields = {"clone_plans_broker": ("plan_id",), "clone_plans_auth": (
        "plan_id", "suite_id", "layout", "manual_suite_id", "automated_suite_id")}
    sources = []
    for step in steps:
        if step == "ui_test_status":
            continue
        record = context.evidence.step("bug_bash", step)
        prefix = ["steps", f"bug_bash.{step}"]
        sources.append((prefix + ["status"], record.status))
        sources.extend((prefix + ["data", key], record.data[key])
                       for key in fields[step] if key in record.data)
        if step == "clone_plans_auth":
            for path in (("monthly", "plan_id"), ("monthly", "suite_id")):
                value = record.data
                for key in path:
                    if not isinstance(value, dict) or key not in value:
                        break
                    value = value[key]
                else:
                    sources.append((prefix + ["data", *path], value))
    sources += [(["target_month"], context.release.target_month),
                (["owner_name"], context.release.owner_name)]
    if pipelines:
        from .ui_results import is_auth_only, is_sdk_only
        rc = _latest_rc(context)
        if is_auth_only(context):
            paths = (("rc",), ("auth", "build", "run_id"), ("auth", "build", "rc"))
        elif is_sdk_only(context):
            paths = (("rc",), ("ecs", "run_id"), ("local", "run_id"))
        else:
            paths = (("rc",), ("ecs", "run_id"), ("local", "run_id"),
                     ("auth", "build", "run_id"), ("auth", "build", "rc"))
        for path in paths:
            value = rc
            for key in path:
                value = value[key]
            sources.append((["pipeline_runs", "rcs", -1, *path], value))
    return [{"path": path, "hash": fingerprint(value)} for path, value in sources]

def gate_preconditions(context, sources):
    return thaw(sources) + [
        {"path": ["release_id"], "value": context.release.release_id},
        {"path": ["ccd"], "value": context.release.ccd},
        {"path": ["owner_email"], "value": context.release.owner_email},
    ]

def _check_source_matches(context, scope):
    values = {"steps": {k: thaw(asdict(v)) for k, v in context.evidence.steps.items()},
              "pipeline_runs": thaw(context.evidence.pipeline_runs),
              "resources": thaw(context.evidence.resources),
              "target_month": context.release.target_month, "owner_name": context.release.owner_name}
    for match in scope.get("state_matches", []):
        path = match["path"]
        # The engine validates its workflow revision; this view only exposes step sources.
        if path == ["workflow_revision"]:
            continue
        try:
            value = values
            for key in path:
                value = value[key]
        except (KeyError, TypeError, IndexError):
            raise ValueError("Invitation source checkpoint missing; owner recovery required.") from None
        if fingerprint(value) != match.get("hash"):
            raise ValueError("Invitation source checkpoint changed; owner recovery required.")

def sent_notification(context, step_id, tool):
    """Read a step's exact terminal delivery, without granting new send authority."""
    try:
        step = context.evidence.step("bug_bash", step_id)
        notification_id = step.data.get("notification_id")
        if not isinstance(notification_id, str) or not notification_id.strip():
            raise ValueError("Missing delivery identity; recover the original notification evidence.")
        record = context.evidence.notification_deliveries.get(notification_id) or {}
        item = record.get("descriptor") or {}
        attempts = record.get("attempts") or []
        attempt = attempts[-1] if isinstance(attempts, list) and attempts else {}
        scope = item.get("scope") or {}
        if (step.status != "done" or record.get("status") != "sent"
                or (record.get("completion") or {}).get("status") != "applied"
                or item.get("id") != notification_id or item.get("release") != context.release.release_id
                or item.get("tool") != tool or scope.get("kind") != "step"
                or scope.get("phase") != "bug_bash" or scope.get("step") != step_id
                or not attempt.get("id")
                or attempt.get("id") != step.data.get("notification_execution_id")
                or attempt.get("status") != "sent"
                or item.get("hash") != fingerprint({k: v for k, v in item.items() if k != "hash"})
                or attempt.get("hash") != item.get("hash")
                or (item.get("completion") or {}).get("record_as") != step_id
                or (item.get("completion") or {}).get("kind") != "step"
                or scope.get("release_matches", {}).get("owner_email") != context.release.owner_email
                or scope.get("release_matches", {}).get("ccd") != context.release.ccd
                or ("generation" in scope
                    and step.invalidated_at is not None
                    and scope["generation"] != step.invalidated_at)):
            raise ValueError("Missing or mismatched terminal notification evidence; owner recovery required.")
        _check_source_matches(context, scope)
        return step, item, attempt
    except (TypeError, KeyError, AttributeError, IndexError):
        raise ValueError("Malformed notification evidence; owner recovery required.") from None

def delivered_invite(context):
    """Identity from this step's acknowledged calendar receipt, never a topic search."""
    selected = context.evidence.step("bug_bash", ID)
    adoption = selected.data.get("external_adoption")
    if adoption:
        invite = adoption.get("invitation")
        if (selected.status != "done" or not isinstance(invite, dict)
                or adoption.get("verification") != "owner_selected_provider_event_verified"
                or invite.get("release") != context.release.release_id
                or invite.get("ccd") != context.release.ccd
                or invite.get("owner") != context.release.owner_email
                or adoption.get("confirmed_by", "").casefold()
                != (context.release.owner_email or "").casefold()):
            raise ValueError("Owner-selected invitation no longer matches this release")
        _check_source_matches(context, {"state_matches": adoption["source_matches"]})
        return {**thaw(invite), "adoption_hash": fingerprint(adoption)}
    try:
        import json as _json
        step, item, attempt = sent_notification(context, ID, "workiq_create_event")
        receipt = attempt.get("receipt") or {}
        event_id = receipt.get("id")
        online_meeting = receipt.get("onlineMeeting") if isinstance(receipt.get("onlineMeeting"), dict) else {}
        if not event_id and isinstance(receipt.get("message"), str) and "{" in receipt["message"]:
            try:
                emb, _ = _json.JSONDecoder().raw_decode(receipt["message"][receipt["message"].index("{"):])
                if isinstance(emb, dict):
                    event_id = emb.get("id")
                    if not online_meeting and isinstance(emb.get("onlineMeeting"), dict):
                        online_meeting = emb["onlineMeeting"]
            except (ValueError, TypeError):
                pass
        payload = item.get("payload") or {}
        recipients = payload.get("attendees")
        expected_subject = f"{schedule.target_month_label(context.release)} Release Bug Bash"
        subj_val = str(payload.get("subject") or "")
        valid_subj = subj_val == expected_subject or (
            subj_val.startswith("[TEST") and subj_val.endswith(expected_subject)
        )
        if (not isinstance(event_id, str) or not event_id.strip()
                or item.get("channel") != "calendar"
                or not valid_subj
                or not isinstance(recipients, list) or not recipients
                or any(not isinstance(v, str) or v != v.strip() or "@" not in v for v in recipients)
                or item.get("target") != {"attendees": recipients}
                or not all(isinstance(payload.get(k), str) and payload[k]
                           for k in ("start", "end", "timeZone"))):
            raise ValueError("Missing or mismatched invitation identity/receipt; owner recovery required.")
        zone = schedule.get_tz(payload["timeZone"])
        start, end = [datetime.fromisoformat(payload[k]).replace(tzinfo=zone) for k in ("start", "end")]
        if zone is None or start >= end:
            raise ValueError("Invalid invitation time range; owner recovery required.")
        for key in ("optionalAttendees", "resourceAttendees"):
            if key in payload and (not isinstance(payload[key], list)
                    or any(not isinstance(v, str) or v != v.strip() or "@" not in v
                           for v in payload[key])):
                raise ValueError("Invalid invitation recipient list; owner recovery required.")
        join = online_meeting.get("joinUrl")
        if join is not None:
            parsed = urlparse(join)
            if (parsed.scheme != "https" or parsed.hostname not in ("teams.microsoft.com", "teams.live.com")
                    or parsed.username or parsed.password):
                raise ValueError("Malformed invitation join URL; owner recovery required.")
    except (TypeError, KeyError, AttributeError, IndexError):
        raise ValueError("Malformed invitation evidence; owner recovery required.") from None
    return {"release": context.release.release_id, "notification_id": item["id"],
            "delivery_hash": item["hash"],
            "execution_id": step.data["notification_execution_id"],
            "receipt_hash": fingerprint(receipt), "event_id": event_id,
            "owner": context.release.owner_email, "subject": payload["subject"],
            **{k: thaw(payload[k]) for k in ("attendees", "optionalAttendees", "resourceAttendees")
               if k in payload},
            **({"join_url": join} if join is not None else {}),
            "start": payload["start"], "end": payload["end"], "timeZone": payload["timeZone"]}

def build(context: StepContext):
    if not context.release.ccd:
        return Blocked("send_invite: no CCD set — can't title/schedule the Bug Bash.")

    from .ui_results import is_auth_only, is_sdk_only
    auth_only = is_auth_only(context)
    sdk_only = is_sdk_only(context)

    # hard deps: plans must exist for targeted products
    broker_step = None if auth_only else context.evidence.step("bug_bash", "clone_plans_broker")
    broker_plan = None if auth_only else broker_step.data.get("plan_id")
    if not auth_only and (broker_step.status != "done" or not valid_id(broker_plan)):
        return Blocked("send_invite: the Broker test plan hasn't been cloned yet "
                       "(clone_plans_broker) — run that first.")
    auth_step = None if sdk_only else context.evidence.step("bug_bash", "clone_plans_auth")
    auth_suite = None if sdk_only else auth_step.data.get("suite_id")
    if not sdk_only and (auth_step.status != "done" or not valid_id(auth_suite)):
        return Blocked("send_invite: the Authenticator bug-bash suite hasn't been created yet "
                       "(clone_plans_auth) — run that first.")
    from tools import auth_partition as A
    monthly_links = []
    if not sdk_only:
        try:
            A.current(context, thaw(auth_step.data))
            if A.has_monthly(thaw(auth_step.data)):
                from .ui_results import completed_result
                from tools import auth_monthly as M, distribution as D
                result = completed_result(context)
                context.services.testplans.validate_release_targets(
                    context.release.release_id, context.release.ccd, result["binding"],
                    expected_names=D.release_target_names(
                        {} if auth_only else broker_step.data, auth_step.data))
                monthly_links = M.links(result["monthly"]["target"])
        except (ValueError, KeyError, TypeError) as exc:
            return Blocked(f"send_invite: {exc}")

    month_year = schedule.target_month_label(context.release)

    # when
    zone_name = I.SCHEDULING_TIMEZONE
    zone = schedule.get_tz(zone_name)
    if zone is None:
        return Blocked(f"send_invite: timezone data unavailable for {zone_name}")
    now_raw = context.input("now", MISSING)
    if now_raw is not MISSING:
        try:
            now = datetime.fromisoformat(str(now_raw).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return Blocked("send_invite: invalid scheduling clock; supply an ISO 8601 timestamp.")
        now = now.astimezone(zone) if now.tzinfo else now.replace(tzinfo=zone)
    else:
        now = context.clock.now().astimezone(zone)
    start, end, when_note = I.schedule_bugbash(now.replace(tzinfo=None))
    start_zoned = start.replace(tzinfo=zone)
    offset = start_zoned.strftime("%z")
    when_note += f" ({zone_name}, UTC{offset[:3]}:{offset[3:]})"

    # Links must be resolved from the current Phase-2 RC, never guessed.
    rc = _latest_rc(context)
    ecs_node, local_node, auth_node = (rc.get(k) for k in ("ecs", "local", "auth"))
    ecs = ecs_node.get("run_id") if isinstance(ecs_node, dict) else None
    local = local_node.get("run_id") if isinstance(local_node, dict) else None
    auth_build = auth_node.get("build") if isinstance(auth_node, dict) else None
    auth_build = auth_build if isinstance(auth_build, dict) else {}
    if not valid_id(rc.get("rc")):
        return Blocked("send_invite: current RC iteration is missing/invalid; refresh Phase-2 verification.")
    if not sdk_only and (
        not valid_id(auth_build.get("run_id"))
        or not valid_id(auth_build.get("rc"))
        or int(auth_build["rc"]) != int(rc["rc"])
    ):
        return Blocked("send_invite: current RC Authenticator ECS build link is missing/invalid "
                       "or belongs to another RC; refresh auth_ecs before preparing the invitation.")
    if not auth_only and (not valid_id(ecs) or not valid_id(local)):
        return Blocked("send_invite: current RC ECS/Local run IDs are missing/invalid; "
                       "refresh the pipeline evidence before preparing the invitation.")

    # local flags (live var group 40, or configured `flags` input) — Broker-only
    flags = context.input("flags", MISSING)
    if flags is MISSING and not auth_only:
        ok, flags, _d = context.services.pipelines.local_flights()
        if not ok:
            flags = None
    elif flags is MISSING:
        flags = None
    if flags:
        flags_summary, flags_html = I.summarize_flags(flags)
    else:
        flags_summary = "Overrides pending"
        flags_html = "&lt;TBD — see variable group 40&gt;"

    rc_num = int(rc["rc"])
    versions_map = getattr(context.release, "versions", None) or {}
    lib_versions = [
        (lib_name, str(versions_map.get(lib_name) or "").strip())
        for lib_name in ("broker", "msal", "common")
        if str(versions_map.get(lib_name) or "").strip()
    ]
    rc_badge = f"RC{rc_num}"

    def _pill(text, bg, fg):
        return (
            f"<code style=\"display:inline-block;background:{bg};color:{fg};"
            f"padding:1px 6px;border-radius:4px;font-size:11.5px;margin:2px 4px 0 0;\">"
            f"{escape(text)}</code>"
        )

    if lib_versions:
        broker_header_pills = "".join(
            f"&nbsp;<span style=\"display:inline-block;background-color:#e8f3fc;color:#0f548c;"
            f"font-size:11.5px;font-weight:600;padding:2px 7px;border-radius:10px;vertical-align:middle;\">"
            f"{escape(f'{name} v{ver}')}</span>"
            for name, ver in lib_versions
        )
        ecs_ver_label = (
            "<div style=\"margin-top:3px;\">"
            + "".join(_pill(f"{name}: {ver}-rc{rc_num}-ecs", "#eef6fc", "#0f548c") for name, ver in lib_versions)
            + "</div>"
        )
        local_ver_label = (
            "<div style=\"margin-top:3px;\">"
            + "".join(_pill(f"{name}: {ver}-rc{rc_num}-local", "#fdf6e7", "#8a5100") for name, ver in lib_versions)
            + "</div>"
        )
    else:
        broker_header_pills = (
            f"&nbsp;<span style=\"display:inline-block;background-color:#e8f3fc;color:#0f548c;"
            f"font-size:12px;font-weight:600;padding:2px 8px;border-radius:10px;vertical-align:middle;\">{rc_badge}</span>"
        )
        ecs_ver_label = ""
        local_ver_label = ""

    auth_bnum = str(auth_build.get("build_number") or "").strip()
    auth_bver = str(auth_build.get("version") or "").strip()
    auth_pills = []
    if auth_bnum:
        auth_pills.append(_pill(f"apk: {auth_bnum}", "#ebf7ed", "#0e6027"))
    if lib_versions:
        for name, ver in lib_versions:
            resolved_ecs = auth_bver if (name == "broker" and auth_bver) else f"{ver}-rc{rc_num}-ecs"
            auth_pills.append(_pill(f"{name}: {resolved_ecs}", "#ebf7ed", "#0e6027"))
    elif auth_bver:
        auth_pills.append(_pill(f"broker: {auth_bver}", "#ebf7ed", "#0e6027"))
    auth_ver_label = f"<div style=\"margin-top:3px;\">{''.join(auth_pills)}</div>" if auth_pills else ""

    ecs_build_href = I.build_url(ecs) or "#"
    local_build_href = I.build_url(local) or "#"
    auth_raw_href = auth_build_url(auth_build["run_id"]) if not sdk_only else "#"
    auth_build_href = escape(auth_raw_href, quote=True)

    tokens = {
        "MONTH_YEAR": month_year,
        "RC_BADGE": f"&nbsp;<span style=\"display:inline-block;background-color:#0b5394;color:#ffffff;font-size:12px;font-weight:700;padding:2px 9px;border-radius:12px;vertical-align:middle;\">{rc_badge}</span>",
        "BROKER_VERSION_BADGE": broker_header_pills,
        "WHEN": when_note,
        "BROKER_PLAN_URL": I.testplan_url(broker_plan) if broker_plan else "#",
        "ECS_URL": ecs_build_href,
        "ECS_ARTIFACTS_URL": escape(I.artifacts_url(ecs_build_href), quote=True),
        "ECS_VERSION_LABEL": ecs_ver_label,
        "LOCAL_URL": local_build_href,
        "LOCAL_ARTIFACTS_URL": escape(I.artifacts_url(local_build_href), quote=True),
        "LOCAL_VERSION_LABEL": local_ver_label,
        "LOCAL_FLAGS_SUMMARY": escape(flags_summary),
        "LOCAL_FLAGS_HTML": flags_html,
        "FLAGS_GROUP_URL": I.FLAGS_GROUP_URL,
        "AUTH_PLAN_URL": I.testplan_url(T.AUTH_PLAN, auth_suite) if auth_suite else "#",
        "AUTH_PIPELINE_URL": auth_build_href,
        "AUTH_ARTIFACTS_URL": escape(I.artifacts_url(auth_raw_href), quote=True) if not sdk_only else "#",
        "AUTH_VERSION_LABEL": auth_ver_label,
        "BROKER_ICON_URL": I.BROKER_SDK_ICON_URL,
        "AUTH_LOGO_URL": I.AUTHENTICATOR_LOGO_URL,
        "BUG_BASH_WIKI_URL": I.BUG_BASH_WIKI_URL,
    }
    if auth_only:
        from tools.coordinates import coords
        body = (
            f'<div style="font-family:\'Segoe UI\',Arial,sans-serif;font-size:14px;color:#201f1e;line-height:1.5;">'
            f'<p>Hi team — please join the <b>{escape(month_year)} Authenticator Release Bug Bash</b>!</p>'
            f'<p><b>Authenticator Suite:</b> <a href="{escape(I.testplan_url(T.AUTH_PLAN, auth_suite), quote=True)}">'
            f'ADO Test Suite {escape(str(auth_suite))}</a><br>'
            f'<b>Authenticator RC APK Build:</b> <a href="{auth_build_href}">{escape(auth_bnum or str(auth_build.get("run_id")))}</a> '
            f'(<a href="{escape(I.artifacts_url(auth_raw_href), quote=True)}">Artifacts</a>){auth_ver_label}<br>'
            f'<b>Test Accounts:</b> <a href="{escape(coords.link("test_accounts"), quote=True)}">Get test accounts</a> · '
            f'<a href="{escape(I.BUG_BASH_WIKI_URL, quote=True)}">Bug Bash Wiki</a></p></div>'
        )
    elif sdk_only:
        from tools.coordinates import coords
        body = (
            f'<div style="font-family:\'Segoe UI\',Arial,sans-serif;font-size:14px;color:#201f1e;line-height:1.5;">'
            f'<p>Hi team — please join the <b>{escape(month_year)} SDK Release Bug Bash</b> ({rc_badge}){broker_header_pills}!</p>'
            f'<p><b>Broker Test Plan:</b> <a href="{escape(I.testplan_url(broker_plan), quote=True)}">'
            f'ADO Test Plan {escape(str(broker_plan))}</a><br>'
            f'<b>MRWP ECS Run:</b> <a href="{escape(ecs_build_href, quote=True)}">#{escape(str(ecs))}</a> '
            f'(<a href="{escape(I.artifacts_url(ecs_build_href), quote=True)}">Artifacts</a>){ecs_ver_label}'
            f'<b>MRWP Local Run:</b> <a href="{escape(local_build_href, quote=True)}">#{escape(str(local))}</a> '
            f'(<a href="{escape(I.artifacts_url(local_build_href), quote=True)}">Artifacts</a>){local_ver_label}'
            f'<b>Local Flights:</b> {flags_html} (<a href="{escape(I.FLAGS_GROUP_URL, quote=True)}">Variable Group #40</a>)<br>'
            f'<b>Test Accounts:</b> <a href="{escape(coords.link("test_accounts"), quote=True)}">Get test accounts</a> · '
            f'<a href="{escape(I.BUG_BASH_WIKI_URL, quote=True)}">Bug Bash Wiki</a></p></div>'
        )
    else:
        body = I.render_invite(tokens, context.services.assets.invite_template())
    for link in monthly_links:
        body += f'<p><a href="{escape(link["url"], quote=True)}">{escape(link["name"])}</a> — release-owned failure investigations; canonical E2E cases unchanged.</p>'

    try:
        recipients, rnote, prefix = resolve_recipients(context, None, group_key="bug_bash_invite")
    except ValueError as exc:
        return Blocked(f"send_invite: {exc}")
    scope_prefix = "Authenticator " if auth_only else ("SDK " if sdk_only else "")
    subject = f"{prefix}{month_year} {scope_prefix}Release Bug Bash"

    if auth_only:
        sources = source_matches(context, "clone_plans_auth", pipelines=True)
    elif sdk_only:
        sources = source_matches(context, "clone_plans_broker", pipelines=True)
    else:
        sources = source_matches(context, "clone_plans_broker", "clone_plans_auth", pipelines=True)
    if not sdk_only and A.has_monthly(thaw(auth_step.data)):
        sources += source_matches(context, "ui_test_status")
    return NeedsSkill(
        tool="workiq_create_event",
        payload={
            "subject": subject,
            "attendees": recipients,
            "body": body,
            "bodyContentType": "html",
            "start": start.strftime("%Y-%m-%dT%H:%M:%S"),
            "end": end.strftime("%Y-%m-%dT%H:%M:%S"),
            "timeZone": zone_name,
            "isOnlineMeeting": True,
        },
        record_as=ID,
        summary=f"Auto-schedule the {month_year} Bug Bash ({when_note}) + invite {len(recipients)} "
                f"recipient(s) ({rnote}). This slot is deterministic, not availability or OOF evidence. "
                "Delivered automatically via Agency MCP calendar/CreateEvent and recorded in "
                "notification_deliveries so activate_chat can bind to this meeting.",
        note=f"invited {', '.join(recipients) if recipients else '(no recipients)'}",
        outbound=True,
        notification={"expires_at": start_zoned.isoformat(),
                      "state_matches": sources,
                      "completion": {"data": {
                          "gate_preconditions": gate_preconditions(context, sources)}}},
    )

KNOWLEDGE = {'summary': 'Schedule the combined Bug Bash and send the Teams meeting invite.',
 'what': "Composes the Bug Bash Teams meeting from the release's real artifacts and sends the "
         "invite. Subject '<Month Year> Release Bug Bash'; ~2h; body has the Broker section "
         '(test plan + ECS/Local MRWP runs + the local-flights JSON from variable group 40) '
         "and the Auth App section (test suite + real ECS build pipeline from the latest RC's "
         'auth.build.run_id, using the msazure/One URL helper). Rendered from '
         'templates/bug-bash-invite.html (edit the file to restyle).\n',
 'who': 'Sent automatically by Release Console once test plans are distributed (redirected only '
        'to your own calendar in Test Profile; Android Identity + Dublin CIAM DLs in Prod Profile).\n',
 'how': 'Scheduled automatically for the same weekday if before 3:00 PM Pacific, or 9:00 AM Pacific '
        'the next business day if after 3:00 PM / on a weekend. If automatic sending is blocked, '
        'create a 2-hour Teams meeting titled "<Month Year> Release Bug Bash" in Outlook inviting '
        'Android Identity and Dublin CIAM with links to the Broker/Authenticator test plans, RC '
        'builds, and local-flights JSON, then mark this step completed manually.\n',
 'links': [{'name': 'Local flags — variable group 40',
            'url': 'https://identitydivision.visualstudio.com/Engineering/_library?view=VariableGroupView&variableGroupId=40&path=release'}],
 'faqs': [{'q': 'When is it scheduled?',
           'a': 'All rules use America/Los_Angeles: after 3pm or on a weekend → next business '
                'morning (9am); before 3pm on a weekday → two hours later rounded to a half '
                'hour, but never before 9am Los Angeles time. The timezone and meeting-date '
                'UTC offset are explicit. Attendees elsewhere see the equivalent local time. '
                'Weekends roll to Monday.'},
          {'q': 'Why might an old invite show an overnight time?',
           'a': "Older code used the runner's naive local clock but labelled the payload with "
                "the owner's timezone, and the same-day rule had no morning floor. Current "
                'code converts to Los Angeles time first and never schedules before 9am there, '
                'independent of owner timezone. Check actual calendar times separately from '
                'stale body text; correcting an existing invitation requires its organizer and '
                'a reviewed update, not rerunning create.'},
          {'q': 'Who gets invited?',
           'a': 'The Azure Identity Android SDK / Android Identity team '
                '(androididentity@microsoft.com) and idnadevexciamdublin@microsoft.com. In Test '
                'Profile, the invite is automatically redirected only to your own calendar.'},
          {'q': 'Where does the template live?',
           'a': 'templates/bug-bash-invite.html — edit it to restyle; the step always renders '
                'from that file.'}]}
