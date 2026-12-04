"""Step: `notify_native_auth` — one-shot Teams ping to the Native Auth release engineer that
the bug bash is ready (Phase 3, bug_bash).

The Broker test plan now carries a "Manual Tests (Native Auth)" folder (see
clone_plans_broker). This step sends ONE Teams message to the month's Native Auth Release
Engineer — from the release-engineer schedule — telling them the bug bash is ready, asking
them to run their Native Auth tests at their earliest convenience, and to send the release
owner a confirmation when they finish. It is fired once and done — no poller, no automation.

Scout-assisted (skill-driven), three tiers:
  1. RESOLVE — read the Native Auth Release Engineer for <release month> from the schedule
     doc (link below). The inline NATIVE_AUTH_RE hint seeds the likely alias; the skill
     confirms/overrides it from the live doc.
  2. SEND — resolve that engineer's UPN (workiq_search_people) and send them the 1:1 Teams
     message (workiq_send_chat_message / SendMessageToUser) with the text the engine composed.
  3. HUMAN FALLBACK — if the engineer can't be resolved, ask the owner who the Native Auth RE
     is (m_ask_user), or hold the step.

The skill records completion through notification claim/result with a verified engineer;
unresolved identity stays pending for owner review.

Depends on clone_plans_broker (for the Native Auth suite link). Idempotent — once recorded
with an engineer it reports done without re-sending.
"""
from __future__ import annotations
from dataclasses import dataclass
from html import escape
import re

from orchestrator.step_context import StepContext

from orchestrator import schedule
from orchestrator.outcomes import NeedsSkill, Blocked, Done
from tools import testplans as T
from orchestrator import delivery
from steps.build_verify._common import valid_id
from steps.bug_bash.send_invite import sent_notification, source_matches, gate_preconditions
from orchestrator.step_context import MISSING

ID = "notify_native_auth"
KIND = "scout"
NAME = 'Notify the Native Auth release engineer'
REQUIRED_TOOLS = ('microsoft_teams', 'workiq')
REQUIRES_APPROVAL = False
NOTIFICATION = True

@dataclass(frozen=True)
class BuildParameters:
    engineer: str | None = None
    engineer_source: str | None = None

PARAMETERS = {"build": BuildParameters}

SCHEDULE_DOC = ("https://eng.ms/docs/microsoft-security/identity/entra-developer-application-"
                "platform/auth-client/authn-sdk-msal-android/android-auth-libraries/releases/"
                "internal-release-checklist/release-engineer-schedule")

# Native Auth Release Engineer per release, seeded from the schedule doc. A HINT only — the
# skill confirms against the live doc and may override. Keyed by the release NAME ('Month YYYY',
# the ship/target month).
NATIVE_AUTH_RE = {
    "April 2026": "mmizrak", "May 2026": "mmizrak", "June 2026": "mmizrak",
    "July 2026": "mmizrak", "August 2026": "mmizrak",
    "September 2026": "silviu.petrescu", "October 2026": "mmizrak",
    "November 2026": "silviu.petrescu", "December 2026": "mmizrak",
    "February 2027": "silviu.petrescu", "March 2027": "mmizrak", "April 2027": "silviu.petrescu",
}

def notified_engineer(context):
    """Return a verified recipient only from this step's acknowledged exact delivery."""
    try:
        step, item, attempt = sent_notification(context, ID, "microsoft_teams-SendMessageToUser")
        engineer = step.data.get("engineer")
        source = step.data.get("engineer_source")
        redirected_to = step.data.get("redirected_to")
        expected_target_upn = redirected_to or engineer
        payload = item.get("payload") or {}
        completion = item["completion"].get("data") or {}
        broker_plan = context.evidence.step("bug_bash", "clone_plans_broker").data.get("plan_id")
        base_html = _message_html(schedule.target_month_label(context.release),
                                  context.release.owner_name, T.plan_web_url(broker_plan))
        expected = (
            f"<p><b>[TEST \u2192 me (intended: {escape(str(engineer))})]</b></p>" + base_html
            if redirected_to
            else base_html
        )
        if (not _verified_recipient(engineer, source)
                or item.get("channel") != "teams"
                or item.get("target") != {"userIdOrUpn": expected_target_upn}
                or payload != {"userIdOrUpn": expected_target_upn, "content": expected, "contentType": "html"}
                or completion.get("engineer") != engineer
                or completion.get("engineer_source") != source):
            return None
        delivery.require_receipt({"attempts": [attempt]})
        return engineer
    except (ValueError, TypeError, KeyError, AttributeError, IndexError):
        return None

def _verified_recipient(engineer, source):
    return (isinstance(engineer, str)
            and re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", engineer)
            is not None
            and isinstance(source, str) and bool(source.strip()))

def _message_html(month_year, owner_name, plan_url):
    who = escape(owner_name or "the release owner")
    month_year, plan_url = escape(month_year), escape(plan_url, quote=True)
    return (
        f'<div style="font-family:\'Segoe UI\',Arial,sans-serif;font-size:14px;">'
        f'<p>Hi \u2014 the <b>{month_year} Android release Bug Bash</b> is ready to go.</p>'
        f'<p>This month the Broker test plan includes a '
        f'<b><a href="{plan_url}">Manual Tests (Native Auth)</a></b> folder with your Native '
        f'Auth test cases. Could you please <b>run your Native Auth tests at your earliest '
        f'convenience</b> and mark pass/fail in the test plan?</p>'
        f'<p>When you\u2019re done, please <b>send {who} a quick confirmation message</b> so '
        f'we can close out the bash. Thanks!</p>'
        f'</div>')

def build(context: StepContext[BuildParameters]):
    engineer = context.parameters.engineer
    engineer_source = context.parameters.engineer_source
    if not context.release.ccd:
        return Blocked("notify_native_auth: no CCD set — can't identify the release month.")
    broker = context.evidence.step("bug_bash", "clone_plans_broker")
    broker_plan = broker.data.get("plan_id")
    if broker.status != "done" or not valid_id(broker_plan):
        return Blocked("notify_native_auth: the Broker test plan isn't built yet "
                       "(clone_plans_broker) — run that first.")

    # Idempotent: already recorded as notified → done, no re-send.
    previous = context.evidence.step("bug_bash", ID)
    if previous.data.get("engineer") or previous.status in ("done", "skipped"):
        already = notified_engineer(context)
        if not already:
            return Blocked("Native Auth engineer data lacks terminal delivery evidence; owner recovery required.")
        return Done(f"Native Auth RE ({already}) already notified the {ID} for "
                    f"{context.release.release_id}.")

    month_year = schedule.target_month_label(context.release)
    re_hint = NATIVE_AUTH_RE.get(month_year, "")
    plan_url = T.plan_web_url(broker_plan)
    html = _message_html(month_year, context.release.owner_name, plan_url)
    if engineer is not None or engineer_source is not None:
        if not _verified_recipient(engineer, engineer_source):
            return Blocked("Provide the verified Native Auth RE UPN and engineer_source evidence; never guess.")
        from orchestrator import environment as env

        sources = source_matches(context, "clone_plans_broker")
        send_to_raw = context.input("send_to", MISSING)
        try:
            target_upn, is_redirected = env.resolve_native_auth_dm(
                engineer,
                owner_email=context.release.owner_email,
                override=(None if send_to_raw is MISSING else send_to_raw),
            )
        except ValueError as exc:
            return Blocked(f"notify_native_auth: {exc}")
        out_html = html
        comp_data: dict = {
            "engineer": engineer,
            "engineer_source": engineer_source,
            "gate_preconditions": gate_preconditions(context, sources),
        }
        note_prefix = ""
        if is_redirected:
            out_html = f"<p><b>[TEST \u2192 me (intended: {escape(engineer)})]</b></p>" + html
            comp_data["redirected_to"] = target_upn
            note_prefix = f"[test-redirect -> {target_upn}] "
        return NeedsSkill(
            tool="microsoft_teams-SendMessageToUser",
            payload={"userIdOrUpn": target_upn, "content": out_html, "contentType": "html"},
            record_as=ID,
            summary=f"{note_prefix}Notify verified Native Auth RE {engineer}; obtain explicit "
                    "recipient approval before claiming this exact payload.",
            outbound=True,
            notification={"state_matches": sources, "completion": {"data": comp_data}},
        )

    hint_txt = (f"The unverified inline hint is '{re_hint}' for {month_year} "
                f"(confirm against the doc)." if re_hint
                else f"The inline hint has no entry for {month_year} — read it from the doc.")
    instructions = (
        f"Notify the Native Auth Release Engineer that the {month_year} bug bash is ready.\n"
        f"1. AUTO-DELIVER IN PYTHON: Run `deliver-step --release {context.release.release_id} "
        f"--phase bug_bash --step notify_native_auth --json` (or `next --release {context.release.release_id} "
        f"--deliver --json`). Python reads `{SCHEDULE_DOC}` ({hint_txt}), verifies the UPN in Entra via "
        f"Copilot Agency WorkIQ, and sends the 1:1 Teams notification directly via Copilot Agency Teams MCP.\n"
        f"2. EXPLICIT OVERRIDE / HUMAN FALLBACK: If auto-resolution returns `needs_gather`, ask the owner "
        f"for the Native Auth RE's email via `m_ask_user` and run "
        f"`deliver-step --release {context.release.release_id} --phase bug_bash --step notify_native_auth "
        f"--param engineer=<verified-UPN> --param \"engineer_source=<schedule-or-owner-evidence>\" --json`. "
        f"Do not guess an unverified alias.")

    return NeedsSkill(
        tool="record-nativeauth-notify",
        payload={
            "release": context.release.release_id,
            "engineer_hint": re_hint,
            "content": html,
            "contentType": "html",
            "_gather": {"month_year": month_year, "schedule_doc": SCHEDULE_DOC,
                        "instructions": instructions},
        },
        record_as=ID,
        summary=(f"Notify the {month_year} Native Auth RE"
                 + (f" ({re_hint})" if re_hint else "")
                 + " that the bug bash is ready + ask for a confirmation when done"),
        note="awaiting Native Auth RE notification (resolve → prepare → claim → send → result)",
        outbound=False,
    )

def auto_resolve_gather_params(st, orch, mcp_caller) -> tuple[list[str] | None, str | None]:
    """Auto-resolve the month's Native Auth RE UPN via EngHub + Agency WorkIQ."""
    import json
    import re
    from urllib.parse import quote
    from orchestrator import agency_mcp as A

    month_year = schedule.target_month_label(st) or ""
    alias = NATIVE_AUTH_RE.get(month_year, "").strip()
    source_parts: list[str] = []
    try:
        doc_resp = mcp_caller("enghub", "fetch", {"url": SCHEDULE_DOC}, timeout=30.0)
        doc_text = json.dumps(doc_resp, ensure_ascii=False)
        if month_year:
            for line in doc_text.splitlines():
                if month_year.lower() in line.lower():
                    parens = re.findall(r"\(([a-zA-Z0-9._-]+)\)", line)
                    if parens:
                        alias = parens[-1].strip()
                        source_parts.append(f"enghub:{SCHEDULE_DOC}")
                        break
    except Exception:  # noqa: BLE001
        pass
    if not alias:
        return None, None
    if not source_parts:
        source_parts.append(f"schedule-seed:{month_year}:{alias}")

    candidate_upn = alias if "@" in alias else f"{alias}@microsoft.com"
    verified_upn: str | None = None
    for path in (
        f"/users/{quote(candidate_upn, safe='')}?$select=id,displayName,mail,userPrincipalName",
        f"/users?$filter={quote(f'mailNickname eq {chr(39)}{alias}{chr(39)}', safe='=$,')}&$select=id,displayName,mail,userPrincipalName",
    ):
        try:
            data = A.fetch_workiq_entity(path, st.owner_email, timeout=30.0)
            row = data[0] if isinstance(data, list) and data else (
                (data.get("value") or [None])[0] if isinstance(data, dict) and isinstance(data.get("value"), list) else data
            )
            if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"].strip():
                upn = str(row.get("userPrincipalName") or row.get("mail") or "").strip()
                if "@" in upn:
                    verified_upn = upn
                    source_parts.append(f"entra:{row['id'].strip()}")
                    break
        except Exception:  # noqa: BLE001
            continue
    if not verified_upn:
        return None, None
    return [f"engineer={verified_upn}", f"engineer_source={'|'.join(source_parts)}"], None


KNOWLEDGE = {'summary': 'One-shot Teams ping to the Native Auth release engineer that the bug bash is '
            'ready.',
 'what': "Sends ONE Teams message to the month's Native Auth Release Engineer (from the "
         'release-engineer schedule doc) telling them the bug bash is ready, that the Broker '
         "test plan now has a 'Manual Tests (Native Auth)' folder with their cases (linked), "
         'asking them to run their Native Auth tests at their earliest convenience, and to '
         'send the release owner a confirmation when done. Fired once and done — no '
         'poller/automation.\n',
 'who': 'Scout runs it during `next` (a scout step). It resolves the Native Auth RE for the '
        'release month from the schedule doc (an inline hint seeds the likely alias; the skill '
        'confirms against the live doc), resolves their UPN (workiq_search_people), and sends '
        'a 1:1 Teams message through the notification contract '
        "(microsoft_teams-SendMessageToUser). Human fallback: if it can't resolve them it asks "
        'the owner for the alias, or holds the step.\n',
 'how': "The skill verifies the engineer's UPN and schedule source, then uses `notification "
        'prepare --release <id> --source step --phase bug_bash --step notify_native_auth` with '
        'engineer and engineer_source parameters, followed by claim/result. Only confirmed '
        'delivery records who was notified; replay never changes that evidence. Idempotent — '
        'once an engineer is recorded it reports done without re-sending. Blocks if the Broker '
        "plan isn't built yet (needs the Native Auth suite link).\n",
 'links': [{'name': 'Release engineer schedule (Native Auth RE column)',
            'url': 'https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android/android-auth-libraries/releases/internal-release-checklist/release-engineer-schedule'}],
 'faqs': [{'q': 'Who receives the message?',
           'a': 'The Native Auth Release Engineer for the release month, from the schedule doc '
                '(e.g. Aug 2026 → silviu.petrescu). The inline hint in the step is confirmed '
                'against the live doc; update the hint when the schedule changes.'},
          {'q': 'Does it track their confirmation?',
           'a': "No — it just asks them to reply to the release owner when they finish. It's a "
                'one-shot notification, not a poller.'}]}
