"""Step: `bugbash_updates` — post periodic bug-bash progress updates until tests complete
(Phase 3, bug_bash).

While manual/triage tests remain incomplete, `bugbash_updates` posts a progress update to
the Bug Bash meeting chat and remains `in_flight` on a 3h working-hours cooldown
(09:00–18:00 America/Los_Angeles, weekdays excluding US holidays). Once all tests finish,
it posts the closing summary and transitions to `done`.

Each update is grouped by the release test-point Tester (set by distribute_tests):
owners with remaining tests (not-run, failed, or blocked — failed/blocked surfaced, not
hidden) are @mentioned. Always list every workload case, including completed cases, with
its source-plan product ([Broker] / [Authenticator]), link and live state. Unresolved
work comes first; Passed/N/A rows follow. Each row's leading icon alone shows the outcome:
checkmark for Passed, dash for N/A, cross for Failed, stop sign for Blocked, square for
Not run. A single report legend explains the icons; no repeated trailing status text.
Automation triage keeps a short context note, not a second status or product label.
Owners who finished retain their full list and an "all completed" line (no mention).
A test counts as done only when it passed
(or is N/A). Broker and Authenticator cases actually written Failed by `ui_test_status` are shown
distinctly as 'triage', not a manual test to run. Live assignments identify the current
owner; a failed reassignment must not invent an owner change.

The header includes the Broker plan, Authenticator suite, MRWP ECS/Local runs, the
Authenticator UI-test pipeline and the test-account portal. Run links use the latest recorded RC's run_id fields
(auth.test, not the upstream APK build), with the existing organization-specific URL
helpers. Missing run IDs block preparation rather than produce guessed/stale links.

The denominator covers manual/triage work, not every case in the Authenticator suite.
Use the completed fill's automated-case classification (the same source as distribution)
to exclude automation-only Auth cases, regardless of their current ADO owner/outcome.
Keep applied automation failures as explicit triage; keep genuine manual Passed/N/A
results in the done count. No internal assignment list or cached owner totals are used.
Broker UI triage reads the completed fill's originally failed points in its exact UI
suite, matching point/case/configuration IDs. Multiple configurations count as one case;
all tracked failing configurations must resolve. Successful automation and unexecuted
configurations outside this triage set do not affect totals or resolution.

Depends on: clone_plans_broker (Broker plan id), clone_plans_auth (Auth suite id),
ui_test_status (completed automation classification), activate_chat (meeting chat id).
Blocks if the chat hasn't been activated or the completed fill is missing/stale.
Missing member evidence requests a read-only Teams ListChatMembers call before preparing
any notification. members_file must contain its fresh owner-bound M365 observation envelope
(or the native workiq_get_chat envelope for this exact meeting), never bare JSON.
If assigned UPNs differ from member emails, fetch the exact directory users through
the discovered MCP or verified native WorkIQ CLI; bind GUIDs to actual members.

Step defaults (`step_defaults` / offline scenarios):
  progress : inject the gathered progress dict (skip the live ADO reads); include every
             owner's tests with state and products (["Broker"], ["Authenticator"], or
             both for a shared case), including all completed rows.
  people   : verified Teams people {upn: {id: Entra GUID, name}} for offline rendering.
  send_to  : redirect the post to this chat id for testing.
"""
from __future__ import annotations
from dataclasses import dataclass

from orchestrator.step_context import StepContext, thaw

import re

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from orchestrator import schedule
from orchestrator.outcomes import NeedsSkill, Blocked, Done, InProgress
from orchestrator.step_context import MISSING
from tools import bugbash as BB
from tools.distribution import ConnectorObservationRequired
from tools import testplans as T
from tools.coordinates import coords
from tools.pipelines.auth_app import auth_build_url
from steps.build_verify._common import build_url, latest_rc, valid_id
from steps.bug_bash.activate_chat import stored_chat_id, chat_state_matches
from steps.bug_bash.ui_results import completed_result, is_auth_only, is_sdk_only

ID = "bugbash_updates"
KIND = "auto_notify"
NAME = 'Post bug-bash progress updates (active until marked complete)'
REQUIRED_TOOLS = ('az', 'workiq')
REPEATABLE = True
POLLABLE = True
LONG_RUNNING_IN_FLIGHT = True

BROKER_SUITE_NAME = "Manual Tests (Android Broker)"

def _broker_plan(context):
    return (context.evidence.step("bug_bash", "clone_plans_broker").data or {}).get("plan_id")

def _auth_suite(context):
    return (context.evidence.step("bug_bash", "clone_plans_auth").data or {}).get("suite_id")

def gather(context):
    """(ok, progress, detail) — live progress, or the configured `progress` input."""
    inj = context.input("progress", MISSING)
    if inj is not MISSING:
        return (True, inj, "")
    auth_only = is_auth_only(context)
    sdk_only = is_sdk_only(context)
    bp = None if auth_only else _broker_plan(context)
    asuite = None if sdk_only else _auth_suite(context)
    if (not auth_only and not bp) or (not sdk_only and not asuite):
        return (False, None, "the Broker plan / Auth suite aren't ready (run the clone steps).")
    try:
        result = completed_result(context)
        auth_target = (result.get("auth") or {}).get("target")
        if isinstance(auth_target, dict) and auth_target.get("layout"):
            from tools import distribution as D
            context.services.testplans.validate_release_targets(
                context.release.release_id, context.release.ccd, result["binding"],
                expected_names=D.release_target_names(
                    {} if auth_only else context.evidence.step("bug_bash", "clone_plans_broker").data,
                    {} if sdk_only else context.evidence.step("bug_bash", "clone_plans_auth").data))
    except ValueError as exc:
        return False, None, str(exc)
    return context.services.testplans.gather_progress(
        bp,
        BROKER_SUITE_NAME,
        None if sdk_only else T.AUTH_PLAN,
        asuite,
        auto_failed_ids=result["auth"]["failed_case_ids"],
        auth_automated_ids=result["auth"]["automated_case_ids"],
        broker_ui_result=result["broker"],
        auth_ui_result=result["auth"],
        **({"monthly_result": result["monthly"]} if "monthly" in result else {}),
    )

def plan_links(context):
    """Header destinations from the current release targets and recorded RC run IDs."""
    auth_only = is_auth_only(context)
    sdk_only = is_sdk_only(context)
    rc = latest_rc(context)
    auth_node = rc.get("auth") or {}
    auth_apk_id = (auth_node.get("build") or {}).get("run_id") if not sdk_only else None
    runs = []
    if not auth_only:
        runs.extend([
            ("MRWP · ECS run", (rc.get("ecs") or {}).get("run_id"), build_url),
            ("MRWP · Local run", (rc.get("local") or {}).get("run_id"), build_url),
        ])
    if not sdk_only:
        runs.append(("Auth UI test run", (auth_node.get("test") or {}).get("run_id"), auth_build_url))
    for name, run_id, _ in runs:
        if not valid_id(run_id):
            raise ValueError(f"Missing/invalid current RC run ID for {name}; refresh the owning verification step")
    extra_runs = (
        [("Auth ECS APK build", auth_apk_id, auth_build_url)]
        if valid_id(auth_apk_id)
        else []
    )
    monthly_links = []
    if not sdk_only:
        from tools import auth_partition as A
        auth_data = thaw(context.evidence.step("bug_bash", "clone_plans_auth").data)
        if A.is_partition(auth_data):
            A.target(auth_data)
        if "monthly" in auth_data:
            from tools import auth_monthly as M
            monthly_links = M.links(completed_result(context)["monthly"]["target"])
    plan_items = []
    if not auth_only:
        plan_items.append({"name": "Broker test plan", "url": T.plan_web_url(_broker_plan(context))})
    if not sdk_only:
        plan_items.append({"name": "Authenticator suite", "url": T.plan_web_url(T.AUTH_PLAN, _auth_suite(context))})
    return plan_items + [{"name": name, "url": url_for(run_id)} for name, run_id, url_for in (*extra_runs, *runs)] + [
        {"name": "Get test accounts", "url": coords.link("test_accounts")},
    ] + monthly_links

DEFAULT_POLL_HOURS = 3


def _cached_people_if_complete(context, chat_id: str, progress: dict) -> dict | None:
    """Reuse cached Entra mention identities when bound to `chat_id` and covering all pending owners."""
    cached = (context.evidence.step("bug_bash", ID).data or {}).get("cached_people")
    if not isinstance(cached, dict) or cached.get("chat_id") != chat_id:
        return None
    people = thaw(cached.get("people"))
    if not isinstance(people, dict):
        return None
    by_lower = {str(k).casefold(): v for k, v in people.items()}
    for upn, info in (progress.get("owners") or {}).items():
        if (info or {}).get("remaining", 0) > 0 and str(upn).casefold() not in by_lower:
            return None
    return people

def prepare_update(context, progress, members_file=None):
    """One resolved transport payload shared by initial and periodic progress posts."""
    from orchestrator import environment as env

    chat_id = stored_chat_id(context)
    if not chat_id:
        return False, None, "Missing/stale meeting binding"
    send_to_raw = context.input("send_to", MISSING)
    target_chat, redirected_self = env.resolve_bugbash_chat(
        chat_id,
        override=(None if send_to_raw is MISSING else send_to_raw),
    )
    people = context.input("people", MISSING) if members_file is None else MISSING
    cc_mode = env.announcement_cc_mode()
    dist_data = context.evidence.step("bug_bash", "distribute_tests").data or {}
    triage_reassignments = thaw(dist_data.get("triage_reassignments")) if isinstance(dist_data.get("triage_reassignments"), dict) else None
    blocked_triage_ids = thaw(dist_data.get("blocked_triage_ids")) if isinstance(dist_data.get("blocked_triage_ids"), (list, tuple)) else None
    if people is MISSING and members_file is None and (redirected_self or cc_mode == "off"):
        # When redirected to self-chat OR when announcement_cc_mode is 'off' (test profile,
        # where the bound [TEST] meeting chat only invited @owner), render full owner names
        # without @-mentions so updates post cleanly into the [TEST] meeting chat with zero external pings.
        try:
            content, _ = BB.render_update(
                progress,
                schedule.target_month_label(context.release) or "Bug Bash",
                plan_links(context),
                {},
                mention_pending=False,
                triage_reassignments=triage_reassignments,
                blocked_triage_ids=blocked_triage_ids,
            )
        except ValueError as exc:
            return False, None, str(exc)
        banner = "<p><b>[TEST · intended: Bug Bash meeting chat]</b></p>" if redirected_self else ""
        return True, {
            "chatId": target_chat,
            "content": banner + content,
            "contentType": "html",
            "mentions": [],
            "_resolved_people": {},
        }, ""
    if people is MISSING and members_file is None:
        reused = _cached_people_if_complete(context, chat_id, progress)
        if reused is not None:
            people = reused
    if people is MISSING:
        observation = None
        if members_file is not None:
            try:
                observation = context.services.assets.json_file(members_file)
            except (OSError, ValueError) as exc:
                return False, None, f"Cannot read meeting-member observation: {exc}"
        ok, people, detail = context.services.identities.resolve_mention_people(
            chat_id, progress.get("owners") or {}, member_observation=observation,
            owner=context.release.owner_email)
        if not ok:
            return False, None, detail
    try:
        content, mentions = BB.render_update(
            progress,
            schedule.target_month_label(context.release) or "Bug Bash",
            plan_links(context),
            people,
            triage_reassignments=triage_reassignments,
            blocked_triage_ids=blocked_triage_ids,
        )
    except ValueError as exc:
        return False, None, str(exc)
    return True, {
        "chatId": target_chat,
        "content": content,
        "contentType": "html",
        "mentions": [] if redirected_self else mentions,
        "_resolved_people": thaw(people) if isinstance(people, dict) else {},
    }, ""

@dataclass(frozen=True)
class BuildParameters:
    members_file: str | None = None
    force: bool | str = False

    def __post_init__(self):
        if isinstance(self.force, str):
            norm = self.force.strip().lower()
            if norm in ("1", "true", "yes"):
                object.__setattr__(self, "force", True)
            elif norm in ("0", "false", "no", ""):
                object.__setattr__(self, "force", False)
            else:
                raise ValueError("force must be true or false")

PARAMETERS = {"build": BuildParameters}

def _cooldown_remaining_minutes(last_posted_iso: str | None, now_utc: datetime, interval_hours: int = DEFAULT_POLL_HOURS) -> int:
    last_dt = schedule.parse_iso_utc(last_posted_iso)
    if last_dt is None:
        return 0
    # Allow 5-minute grace so 2h/3h cron jitter never skips an aligned slot.
    target_min = max(30, interval_hours * 60 - 5)
    elapsed_min = int((now_utc - last_dt.astimezone(timezone.utc)).total_seconds() // 60)
    return max(0, target_min - elapsed_min)

def build(context: StepContext[BuildParameters]):
    members_file = context.parameters.members_file
    force = bool(context.parameters.force)
    if not context.release.ccd:
        return Blocked("bugbash_updates: no CCD set — can't title the Bug Bash.")
    chat_id = stored_chat_id(context)
    if not chat_id:
        return Blocked("bugbash_updates: meeting chat binding is missing/stale "
                       "(run activate_chat against the current invitation).")

    step_rec = context.evidence.step("bug_bash", ID)
    step_data = thaw(step_rec.data or {})
    posts_sent = int(step_data.get("posts_sent") or 0)
    last_posted_at = step_data.get("last_posted_at")

    ok, progress, detail = gather(context)
    if not ok:
        return Blocked(f"bugbash_updates: couldn't read test progress ({detail}).")

    month_year = schedule.target_month_label(context.release)
    if BB.all_complete(progress):
        if posts_sent == 0:
            if not progress["total"]:
                return Done(f"No manual or triage bug-bash work remains for {month_year}; nothing to post.")
            return Done(f"All {progress['total']} bug-bash tests are already complete — "
                        f"ready for {month_year} bug bash sign-off.")
        ok_fin, payload_fin, detail_fin = prepare_update(context, progress, members_file)
        if not ok_fin:
            return Done(f"All {progress['total']} bug-bash tests are complete — closing updates ({detail_fin}).")
        resolved_people = payload_fin.pop("_resolved_people", {})
        completion_text = (
            f"all {progress['total']} tests complete!"
            if progress["total"] else "no manual or triage work remaining!"
        )
        wrapup_html = (
            f'<div style="font-family:\'Segoe UI\',Arial,sans-serif;font-size:14px;">'
            f'<p><b>🎉 {month_year} Bug Bash — {completion_text}</b><br>'
            f'Thanks everyone. Closing out automated updates.</p></div>'
            + payload_fin["content"]
        )
        final_note = f"Final wrap-up posted (#{posts_sent + 1}) — all {progress['total']} bug-bash tests complete"
        return NeedsSkill(
            tool="workiq_send_chat_message",
            payload={**payload_fin, "content": wrapup_html},
            record_as=ID,
            summary=f"Post final {month_year} bug-bash wrap-up (all {progress['total']} tests complete)",
            note=final_note,
            outbound=True,
            notification={
                "checkpoint": f"complete-{posts_sent + 1}",
                "state_matches": chat_state_matches(context),
                "completion": {
                    "status": "pass",
                    "note": final_note,
                    "data": {
                        **({"cached_people": {"chat_id": chat_id, "people": resolved_people}} if resolved_people else {}),
                        "posts_sent": posts_sent + 1,
                        "done": progress["done"],
                        "total": progress["total"],
                        "remaining": 0,
                        "poll_complete": True,
                    },
                    "stamp": ["last_posted_at"],
                },
            },
        )

    # For periodic updates after Update #1 (`posts_sent >= 1`), honor working hours + 3h cooldown unless `force=True`.
    if posts_sent >= 1 and not force:
        la_tz = ZoneInfo("America/Los_Angeles")
        now_raw = context.input("now", MISSING)
        now_dt = (
            datetime.fromisoformat(str(now_raw).replace("Z", "+00:00")).astimezone(la_tz)
            if now_raw is not MISSING and now_raw
            else datetime.now(la_tz)
        )
        if not BB.is_working_time(now_dt.replace(tzinfo=None)):
            return InProgress(
                step_rec.note
                or f"Update #{posts_sent} active ({progress['done']}/{progress['total']} done, {progress['remaining']} remaining) — paused outside 09:00–18:00 PT working hours."
            )
        rem_min = _cooldown_remaining_minutes(last_posted_at, now_dt.astimezone(timezone.utc))
        if rem_min > 0:
            return InProgress(
                step_rec.note
                or f"Update #{posts_sent} active ({progress['done']}/{progress['total']} done, {progress['remaining']} remaining) — next update in ~{rem_min}m; mark complete anytime."
            )

    try:
        ok, payload, detail = prepare_update(context, progress, members_file)
    except ConnectorObservationRequired as exc:
        return NeedsSkill(
            tool=exc.tool,
            payload={**exc.arguments, "_connector_reads": exc.requests,
                     "_followup": "Append the requested fresh owner-bound directory envelopes "
                                  "as directory_observations on the members-file envelope; rerun "
                                  "step-action with --param members_file=<path>. Do not record completion."},
            summary="Resolve exact pending tester UPNs to verified meeting-member user IDs",
            note=str(exc))
    if not ok:
        if members_file is None and context.input("people", MISSING) is MISSING:
            request = BB.mention_read_request(chat_id, context.release.owner_email)
            return NeedsSkill(
                tool="microsoft_teams-ListChatMembers",
                payload={"chatId": chat_id, "_connector_reads": [request],
                         "_followup": "Save the fresh owner-bound observation envelope; rerun "
                                      "step-action with --param members_file=<path>. Do not record completion."},
                summary="Gather complete meeting-member identities before preparing the update",
                note=detail)
        return Blocked(f"bugbash_updates: {detail}")

    resolved_people = payload.pop("_resolved_people", {})
    next_num = posts_sent + 1
    active_note = (
        f"Update #{next_num} posted ({progress['done']}/{progress['total']} done, "
        f"{progress['remaining']} remaining across {len(progress['owners'])} owner(s)) — active until marked complete"
    )
    return NeedsSkill(
        tool="workiq_send_chat_message",
        payload=payload,
        record_as=ID,
        summary=(
            f"Post {month_year} bug-bash update #{next_num} "
            f"({progress['done']}/{progress['total']} done) to the meeting chat"
        ),
        note=active_note,
        outbound=True,
        notification={
            "checkpoint": f"post-{next_num}",
            "state_matches": chat_state_matches(context),
            "completion": {
                "status": "in_flight",
                "note": active_note,
                "data": {
                    **({"cached_people": {"chat_id": chat_id, "people": resolved_people}} if resolved_people else {}),
                    "posts_sent": next_num,
                    "done": progress["done"],
                    "total": progress["total"],
                    "remaining": progress["remaining"],
                },
                "stamp": ["last_posted_at"],
            },
        },
    )

EVICT_DATA_KEYS = (
    "cached_people",
    "posts_sent",
    "last_posted_at",
    "in_flight_since",
    "poll_in_min",
    "done",
    "total",
    "remaining",
    "poll_complete",
    "notification_id",
    "notification_execution_id",
)


def auto_resolve_gather_params(st, orch, mcp_caller) -> tuple[list[str] | None, str | None]:
    """Auto-resolve Bug Bash meeting chat members via Teams MCP + WorkIQ directory lookup."""
    import json
    import os
    import tempfile
    from orchestrator import delivery as _deliv, structured_fetch as F

    ctx = orch.context("bug_bash", ID)
    chat_id = stored_chat_id(ctx)
    ok_prog, progress, _ = gather(ctx)
    if not chat_id or not ok_prog or not isinstance(progress, dict):
        return None, None
    try:
        raw_members = mcp_caller("teams", "ListChatMembers", {"chatId": chat_id}, timeout=90.0)
        envelope: dict = {
            "version": 1,
            "tool": "microsoft_teams-ListChatMembers",
            "arguments": {"chatId": chat_id},
            "account": st.owner_email,
            "observed_at": _deliv.now_iso(),
            "result": raw_members,
        }
        members_list = (
            raw_members.get("members", raw_members.get("value"))
            if isinstance(raw_members, dict) else raw_members
        ) or []
        known_emails = {
            str(m.get("email") or "").strip().casefold()
            for m in members_list if isinstance(m, dict) and m.get("email")
        }
        dir_obs = []
        for upn, info in sorted((progress.get("owners") or {}).items()):
            if (info or {}).get("remaining", 0) > 0 and upn.casefold() not in known_emails:
                dir_obs.append(
                    F.read(
                        st.owner_email,
                        BB.mention_directory_path(upn),
                    )
                )
        if dir_obs:
            envelope["directory_observations"] = dir_obs
        fd, tmp_path = tempfile.mkstemp(prefix="release-bugbash-members-", suffix=".json")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(envelope, fh)
        return [f"members_file={tmp_path}"], tmp_path
    except Exception:  # noqa: BLE001
        return None, None


KNOWLEDGE = {
    'summary': 'Post Bug Bash progress updates to the bound Teams meeting chat until all tests complete.',
    'what': 'Driven directly by Drain (no separate background timer): posts Update #1 immediately '
            'once `activate_chat` binds the meeting thread, then re-evaluates live ADO Test Point '
            'outcomes on every 2-hour Auto-Drain (`07:00–19:00` PT) or manual Drain. Each message '
            'splits work into **🧪 Manual Test Pass** and **🔬 Automation Failure Triage**, uses '
            'human display names (with deduplicated `@mentions` in `prod`), and finishes '
            'automatically with a `🎉 Final wrap-up` post as soon as `remaining == 0`.\n',
    'who': 'Automated during Drain (`auto_notify`, `POLLABLE = True`), with an on-demand '
           '**📤 Send Progress Update Now** button in the Release Console.\n',
    'how': '- **Automatic cadence:** Evaluated on every Drain pass. Completion (`remaining == 0`) '
           'is checked **before** any cooldown, so the `🎉 Final wrap-up` posts on the very next '
           'Drain regardless of time of day. Ongoing reminder posts require `09:00–18:00` PT '
           '(Mon–Fri, non-holidays) and a 3-hour (`175m`) cooldown — on the 2-hour Auto-Drain '
           'schedule (`09:00, 11:00, 13:00, 15:00, 17:00`), that spaces automatic reminders ~4 hours '
           'apart (e.g. `09:00 → 13:00 → 17:00` PT).\n'
           '- **On-demand update:** Click **📤 Send Progress Update Now** anytime to bypass both '
           'the cooldown and working-hours window and post live ADO progress immediately.\n'
           '- **If blocked:** Click **🩺 Diagnose & Fix with AI Assistance** to inspect the bound '
           'chat or ADO suite state.\n',
    'faqs': [
        {
            'q': 'Is `bugbash_updates` synchronized with Drain, or does it have its own timer?',
            'a': 'It has no separate timer — it runs strictly inside Drain (`drain_auto_notifications`). '
                 'Make sure **Auto-Drain** is toggled `Active` in the top bar if you want automatic '
                 'scheduled checks; if Auto-Drain is paused, updates only run when you click '
                 '**▶ Drain Ready Steps** or **📤 Send Progress Update Now**.',
        },
        {
            'q': 'Why do automatic reminders post ~4 hours apart on a 2-hour Auto-Drain schedule?',
            'a': 'Auto-Drain ticks every 2 hours (`09:00, 11:00, 13:00, 15:00, 17:00` PT), while '
                 '`DEFAULT_POLL_HOURS = 3` enforces a 175-minute cooldown between reminder posts. '
                 'After a `09:00` post, the `11:00` tick is only 120 minutes later (still checking '
                 'for 100% completion, though), so the next reminder fires on the `13:00` tick.',
        },
        {
            'q': 'If all tests finish right after an update, does it wait 3 hours to close out?',
            'a': 'No — `all_complete(progress)` runs before the working-hours and cooldown checks, '
                 'so the very next Drain (or clicking **📤 Send Progress Update Now**) immediately '
                 'posts the closing wrap-up and marks `bugbash_updates` `done`.',
        },
        {
            'q': 'How are Manual Test Pass vs. Automation Failure Triage separated?',
            'a': '**🧪 Manual Test Pass** lists test points testers execute on devices; '
                 '**🔬 Automation Failure Triage** groups Broker and Authenticator CI failures '
                 'recorded by `ui_test_status` (assigned to available team test owners, or '
                 'reassigned to the release owner with the original owner struck through when '
                 'the test owner is not on the current team roster, OOF, OCE, or excluded). '
                 'If a failed automated test is flaky, it must be fixed so it does not fail '
                 'again; in the meantime, execute the test manually so the Bug Bash can proceed.',
        },
        {
            'q': "Why group by the release point's Current Tester instead of AssignedTo?",
            'a': "Each release suite's Test Point `tester` owns this month's work (set by "
                 '`distribute_tests`). The shared test-case `System.AssignedTo` field is never '
                 'mutated or used as an ownership fallback.',
        },
    ],
}
