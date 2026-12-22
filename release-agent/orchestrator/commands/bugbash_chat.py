"""Verify the sent invitation's exact meeting thread, then record activate_chat.

The optional --chat-id is an assertion, never implicit manual approval.
--chat-link previews an explicit owner-attested recovery, without Graph access.
Already-completed bindings cannot be silently replaced; failures leave state unchanged.
"""
from __future__ import annotations

import json

from orchestrator import cli_common as C, delivery
from orchestrator.outcomes import Done
from orchestrator.transitions import TransitionIntent
from steps.bug_bash import activate_chat, send_invite, notify_native_auth
from tools import bugbash_meeting


def _auto_fetch_chat_observations(invite: dict) -> tuple[dict, dict, dict]:
    """Fetch profile, invitation event, and meeting chat directly in Python via Copilot Agency MCP."""
    from urllib.parse import quote
    from orchestrator import agency_mcp as A

    owner = invite["owner"]
    observed_at = delivery.now_iso()
    profile_data = A.fetch_workiq_entity("/me?$select=id,displayName,mail,userPrincipalName", owner)
    profile_obs = {
        "version": 1,
        "tool": bugbash_meeting.PROFILE_TOOL,
        "arguments": {},
        "account": owner,
        "observed_at": observed_at,
        "result": profile_data,
    }
    evt_select = ",".join(bugbash_meeting.EVENT_FIELDS)
    evt_path = f"/me/events/{quote(invite['event_id'], safe='')}?$select={evt_select}"
    event_data = A.fetch_workiq_entity(evt_path, owner)
    event_obs = {
        "version": 1,
        "tool": bugbash_meeting.EVENT_TOOL,
        "arguments": bugbash_meeting.event_arguments(invite),
        "account": owner,
        "observed_at": delivery.now_iso(),
        "result": event_data,
    }
    thread = bugbash_meeting._verify_event(invite, event_data)
    # Verify the meeting chat is genuinely LIVE (unhidden in Teams — `viewpoint.isHidden == False`),
    # not still in Teams' dormant post-CreateEvent `isHiddenForAllMembers` (`viewpoint: null`) state.
    graph_chat = A.fetch_workiq_entity(
        f"/me/chats/{quote(thread, safe='')}?$select=id,topic,chatType,viewpoint",
        owner,
    )
    viewpoint = graph_chat.get("viewpoint") if isinstance(graph_chat, dict) else None
    if not isinstance(viewpoint, dict) or viewpoint.get("isHidden") is not False:
        raise ValueError(
            f"Meeting chat '{invite['subject']}' ({thread}) is still hidden/dormant in Microsoft Teams "
            "(viewpoint is null). Open the Bug Bash event in Teams Calendar, click the 'Chat' button "
            "in the top-right corner (next to 'Join') to activate the thread, then click "
            "'Verify Live Chat & Bind via MCP' again."
        )
    chat_data = A.call_mcp_tool("teams", "GetChat", {"chatId": thread}, timeout=90.0)
    chat_obs = {
        "version": 1,
        "tool": bugbash_meeting.CHAT_TOOL,
        "arguments": {"chatId": thread},
        "account": owner,
        "observed_at": delivery.now_iso(),
        "result": chat_data,
    }
    return profile_obs, event_obs, chat_obs


def cmd_record_bugbash_chat(args):
    with C.state_lock(args.runs_root, args.release):
        return _cmd_record_bugbash_chat_locked(args)


def _cmd_record_bugbash_chat_locked(args):
    st, orch = C.load_orch(args.runs_root, args.release, args.config)
    chat_id = (args.chat_id or "").strip()
    chat_link = args.chat_link
    guard = orch.step_action_guard("bug_bash", "activate_chat")
    if isinstance(guard, Done):
        stored = activate_chat.stored_chat_id(orch.context("bug_bash", "activate_chat"))
        binding = orch.context("bug_bash", "activate_chat").evidence.step(
            "bug_bash", "activate_chat").data.get("meeting") or {}
        if (stored and (not chat_id or stored == chat_id)
                and (not chat_link or binding.get("chat_link") == chat_link)):
            print(f"Already bound to meeting chat {stored}; no changes.")
            return 0
        print("Chat step is terminal but this binding is stale/different. Owner-reviewed reopen "
              "of activate_chat is required; never silently replace a completed binding.")
        return 1
    if guard is not None:
        print(guard.reason)
        return 1
    try:
        permit = orch.authorize_outcome(TransitionIntent.PREPARE, "bug_bash", "activate_chat")
        if getattr(args, "as_of", None):
            raise ValueError("Chat recording requires the current clock, not --as-of")
        if chat_id and not bugbash_meeting.meeting_chat_id(chat_id):
            raise ValueError("Invalid meeting chat ID")
        invite = send_invite.delivered_invite(orch.context(
            "bug_bash", "activate_chat", permit=permit))
        if chat_link is not None:
            if any(getattr(args, key, None) is not None for key in (
                    "profile_observation", "event_observation", "chat_observation")):
                raise ValueError("Choose native observations or owner-attested --chat-link, not both")
            meeting = bugbash_meeting.manual_candidate(invite, chat_link)
            if chat_id and chat_id != meeting["chat_id"]:
                raise ValueError("Supplied chat ID differs from the provided chat link")
            if not args.confirm_activated:
                if args.review_hash or args.approved_by or args.reason:
                    raise ValueError("Manual recording requires explicit --confirm-activated")
                print(json.dumps({
                    "mode": "owner_attested", "invitation": invite, **meeting,
                    "permission_to_record": False, "permission_to_send": False,
                    "warning": "Owner must confirm they opened THIS invitation's Chat pane, "
                               "activated its chat and copied this link. Current event/attendees "
                               "and chat access are not independently verified; confirmer identity "
                               "is not independently authenticated. This records no "
                               "message delivery and approves no release gate.",
                }, indent=2))
                return 0
            if (not args.approved_by or args.approved_by.casefold() != invite["owner"].casefold()
                    or not args.reason or not args.reason.strip()):
                raise ValueError("Manual chat binding requires the release owner's explicit confirmation/reason")
            if args.review_hash != meeting["review_hash"]:
                raise ValueError("Manual chat review changed; preview and obtain fresh owner confirmation")
            meeting.update(approved_by=args.approved_by, reason=args.reason.strip(), activated=True)
        else:
            if args.confirm_activated or args.review_hash or args.approved_by or args.reason:
                raise ValueError("Manual confirmation requires --chat-link and its exact reviewed hash")
            prof_obs = getattr(args, "profile_observation", None)
            evt_obs = getattr(args, "event_observation", None)
            ch_obs = getattr(args, "chat_observation", None)
            use_auto = bool(getattr(args, "auto", False) or getattr(args, "auto_approve", False))
            if use_auto and prof_obs is None and evt_obs is None and ch_obs is None:
                prof_obs, evt_obs, ch_obs = _auto_fetch_chat_observations(invite)
            meeting = bugbash_meeting.resolve(
                invite, profile_observation=prof_obs,
                event_observation=evt_obs,
                chat_observation=ch_obs)
        if not activate_chat.meeting_matches(invite, meeting, meeting.get("chat_id")):
            raise ValueError("Resolved meeting has missing or mismatched event/chat evidence")
        if chat_id and chat_id != meeting["chat_id"]:
            raise ValueError("Supplied chat does not belong to the acknowledged invitation")
    except bugbash_meeting.ConnectorEvidenceRequired as exc:
        print(json.dumps({
            "status": "needs-connector-evidence",
            "event_id": invite["event_id"],
            "requests": exc.requests,
            "followup_args": ["record-bugbash-chat", "--release", args.release],
            "followup_flags": {
                "--profile-observation": getattr(args, "profile_observation", None) or "<profile-envelope.json>",
                "--event-observation": getattr(args, "event_observation", None) or "<event-envelope.json>",
                "--chat-observation": getattr(args, "chat_observation", None) or "<chat-envelope.json>",
                **({"--chat-id": chat_id} if chat_id else {}),
            },
            "next": ("Use the explicit owner-confirmed recovery described by missing_capability, "
                     "or keep this held; do not retry unchanged evidence or mark activate_chat complete."
                     if exc.missing_capability else
                     "Gather the requested structured read observations, save their envelopes, "
                     "then rerun with the follow-up flags. The exact chat request is available "
                     "after validating the current event. Do not mark activate_chat complete yet."),
            "missing_capability": exc.missing_capability,
            "completed": False, "permission_to_record": False, "permission_to_send": False,
            "provenance": "Tool-host-supplied observations, not cryptographic identity or write approval.",
        }, indent=2))
        return 0
    except (ValueError, TypeError, KeyError, AttributeError, IndexError, OSError) as exc:
        print(f"Chat binding blocked: {exc}")
        print("Do not wait/retry unchanged access errors. Offer owner-confirmed --chat-link "
              "recovery now, or owner-reviewed manual posting with bugbash-progress. "
              "Never create another invitation or infer delivery.")
        return 1
    note = (
        f"Bug Bash chat {'owner-confirmed' if chat_link else 'native-connector-verified'} "
        f"for event {invite['event_id']}: {meeting['chat_id']}"
    )
    chat_data = {
        "chat_id": meeting["chat_id"],
        "invite": invite,
        "meeting": meeting,
        "confirmed_at" if chat_link else "verified_at": delivery.now_iso(),
        "gate_preconditions": activate_chat.binding_preconditions(
            orch.context("bug_bash", "activate_chat", permit=permit), invite),
    }
    ann = orch.annotate_step("bug_bash", "activate_chat", data=chat_data)
    if ann.kind == "blocked":
        print(f"Chat binding blocked: {ann.message}")
        return 1
    res = orch.complete_step("bug_bash", "activate_chat", note)
    if res.kind == "blocked":
        print(f"Chat binding blocked: {res.message}")
        return 1
    C.save_state(orch.state, args.runs_root, args.release)
    C.emit(args.runs_root, args.release,
           f"[ok] activate_chat: {'owner-attested' if chat_link else 'native-connector-verified'} "
           f"event-bound chat stored ({meeting['chat_id']})", kind="step")
    return 0


def cmd_record_nativeauth_notify(args):
    """Idempotent terminal check; sending requires notification prepare/claim/result with a verified engineer."""
    _, orch = C.load_orch(args.runs_root, args.release, args.config, C.parse_as_of(args))
    completed = orch.completed_step_outcome("bug_bash", "notify_native_auth")
    if completed and notify_native_auth.notified_engineer(
            orch.context("bug_bash", "notify_native_auth")):
        print(completed.note)
        return 0
    print("Use notification prepare/claim/result with a verified engineer; no delivery may be inferred.")
    return 1


def cmd_adopt_bugbash_invite(args):
    state, orch = C.load_orch(args.runs_root, args.release, args.config)
    with open(args.result_file, encoding="utf-8-sig") as stream:
        value = json.load(stream)
    if not isinstance(value, dict):
        raise ValueError("Invitation result must be a structured object")
    context = orch.context("bug_bash", send_invite.ID)
    for step in ("clone_plans_broker", "clone_plans_auth"):
        if context.evidence.step("bug_bash", step).status != "done":
            raise ValueError("Create the release test plans before adopting their invitation")
    invite = bugbash_meeting.adopt_invitation(
        value, state.owner_email, state.release_id, state.ccd)
    old = state.get_step("bug_bash", send_invite.ID)
    if (old.status == "done"
            and old.data.get("external_adoption", {}).get("invitation") == invite):
        print(json.dumps({"status": "done", "summary": "This existing invitation is already recorded.",
                          "permission_to_send": False}))
        return 0
    sources = send_invite.source_matches(context, "clone_plans_broker", "clone_plans_auth")
    adoption = {"invitation": invite, "source_matches": sources,
                "verification": "owner_selected_provider_event_verified",
                "source_applicability": "owner_attested",
                "confirmed_by": args.confirmed_by, "reason": args.reason}
    result = orch.adopt_result(
        "bug_bash", send_invite.ID,
        data={"external_adoption": adoption,
              "gate_preconditions": send_invite.gate_preconditions(context, sources)},
        links=[], note=args.reason or "", confirmed_by=args.confirmed_by,
        prior_writer_stopped=args.prior_writer_stopped,
    )
    if not result.changed:
        raise ValueError(result.message)
    C.save_state(state, args.runs_root, args.release)
    C.elog(args.runs_root, args.release).log("external_invite_adopted", reason=args.reason)
    print(json.dumps({"status": "done", "summary": result.message,
                      "event_id": invite["event_id"], "permission_to_send": False,
                      "verification": "owner_selected"}))
    return 0


def register(sub):
    adopt = sub.add_parser("adopt-bugbash-invite", help="Record a verified owner-selected existing calendar event; never send")
    adopt.add_argument("--release", required=True)
    adopt.add_argument("--result-file", required=True, help="Release/CCD/event ID plus exact profile and event read observations")
    adopt.add_argument("--confirmed-by", required=True, help="Release owner selecting this invitation")
    adopt.add_argument("--reason", required=True)
    adopt.add_argument("--prior-writer-stopped", action="store_true")
    adopt.set_defaults(func=cmd_adopt_bugbash_invite)

    p = sub.add_parser("record-bugbash-chat",
                       help="Verify & bind the Bug Bash meeting chat id (Phase-3 activate_chat)")
    p.add_argument("--release", required=True)
    p.add_argument("--auto", action="store_true",
                   help="Fetch profile, invitation event, and Teams meeting chat directly in Python via Agency MCP")
    p.add_argument("--execute", action="store_true",
                   help="Execute automated binding via the standard AUTO_WRITE_COMMANDS contract")
    p.add_argument("--auto-approve", dest="auto_approve", action="store_true",
                   help="Authorize automated MCP chat verification during release drain")
    p.add_argument("--executor", default=None,
                   help="Automation executor identifier when invoked by release-drainer")
    p.add_argument("--chat-id", default=None, dest="chat_id",
                   help="Optional assertion; must equal the thread resolved from the sent invitation")
    p.add_argument("--chat-link", help="Preview owner-attested recovery using the exact meeting's Teams link")
    p.add_argument("--profile-observation", help="Structured workiq_get_my_profile observation envelope file")
    p.add_argument("--event-observation", help="Structured workiq_get_event observation for the exact invitation")
    p.add_argument("--chat-observation", help="Structured microsoft_teams-GetChat observation for its exact thread")
    p.add_argument("--confirm-activated", action="store_true",
                   help="Record only after the owner explicitly confirms this invitation's chat/link")
    p.add_argument("--review-hash", help="Exact manual candidate hash approved by the owner")
    p.add_argument("--approved-by", help="Confirming release owner's email; not independently authenticated")
    p.add_argument("--reason", help="Owner's explicit activation/link confirmation")
    p.set_defaults(func=cmd_record_bugbash_chat)

    n = sub.add_parser("record-nativeauth-notify",
                       help="Record that the Native Auth release engineer was notified the bug bash is ready")
    n.add_argument("--release", required=True)
    n.add_argument("--engineer", default=None,
                   help="Alias or UPN of the notified Native Auth RE. Omit to hold for the owner.")
    n.add_argument("--as-of", default=None, help="Simulated clock (YYYY-MM-DD); default today")
    n.set_defaults(func=cmd_record_nativeauth_notify)
