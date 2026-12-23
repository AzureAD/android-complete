"""Bind the Bug Bash chat to the exact acknowledged calendar invitation.

Verify native connector observations, or record an explicit owner-confirmed Teams
link. Topic searches and bare pasted IDs are not evidence of either kind.
"""
from __future__ import annotations
from urllib.parse import urlparse

from orchestrator.step_context import StepContext

from orchestrator import delivery
from orchestrator.outcomes import Blocked, NeedsHuman
from steps.bug_bash.send_invite import delivered_invite, gate_preconditions
from tools.bugbash_meeting import meeting_chat_id, manual_matches, native_matches

ID = "activate_chat"
KIND = "human_action"
NAME = 'Activate the Bug Bash meeting chat + bind its id'
REQUIRED_TOOLS = ('workiq', 'microsoft_teams')


def meeting_matches(invite, verified, chat_id):
    if verified.get("verification") == "owner_attested":
        return manual_matches(invite, verified, chat_id)
    if verified.get("verification") == "native_connectors":
        return native_matches(invite, verified, chat_id)
    join = urlparse(verified.get("join_url") or "")
    return (verified.get("verification") is None
            and meeting_chat_id(chat_id)
            and verified.get("chat_id") == chat_id
            and verified.get("event_id") == invite["event_id"]
            and verified.get("subject") == invite["subject"]
            and ("join_url" not in invite or invite["join_url"] == verified.get("join_url"))
            and join.scheme == "https" and join.hostname in ("teams.microsoft.com", "teams.live.com")
            and not join.username and not join.password
            and isinstance(verified.get("online_meeting_id"), str)
            and bool(verified["online_meeting_id"].strip()))


def stored_chat_id(context):
    """Return only a chat bound to the still-current sent invitation."""
    step = context.evidence.step("bug_bash", ID)
    data = step.data or {}
    try:
        invite = delivered_invite(context)
        verified = data.get("meeting") or {}
        if (step.status != "done" or data.get("invite") != invite
                or not meeting_matches(invite, verified, data.get("chat_id"))):
            return None
    except (ValueError, TypeError, KeyError, AttributeError):
        return None
    return data["chat_id"]


def chat_state_matches(context):
    """Freeze chat and invite sources in the existing notification scope."""
    if not stored_chat_id(context):
        raise ValueError("Missing/stale invitation-to-chat binding; run activate_chat")
    invite = delivered_invite(context)
    data = context.evidence.step("bug_bash", ID).data
    sources = binding_preconditions(context, invite)
    sources += [{"path": ["steps", "bug_bash.activate_chat", "status"], "value": "done"}]
    paths = (("chat_id",), ("meeting",)) if data["meeting"].get(
        "verification") in ("owner_attested", "native_connectors") else (
        ("chat_id",), ("meeting", "event_id"), ("meeting", "chat_id"),
        ("meeting", "join_url"), ("meeting", "online_meeting_id"), ("meeting", "subject"))
    for path in paths:
        value = data
        for key in path:
            value = value[key]
        sources.append({"path": ["steps", "bug_bash.activate_chat", "data", *path],
                        "hash": delivery.fingerprint(value)})
    return sources


def binding_preconditions(context, invite):
    if invite.get("adoption_hash"):
        return gate_preconditions(context, [
            {"path": ["steps", "bug_bash.send_invite", "status"], "value": "done"},
            {"path": ["steps", "bug_bash.send_invite", "data", "external_adoption"],
             "hash": invite["adoption_hash"]},
        ])
    prefix = ["notification_deliveries", invite["notification_id"]]
    return gate_preconditions(context, [
        {"path": ["target_month"], "value": context.release.target_month},
        {"path": ["steps", "bug_bash.send_invite", "status"], "value": "done"},
        {"path": ["steps", "bug_bash.send_invite", "data", "notification_id"],
         "value": invite["notification_id"]},
        {"path": ["steps", "bug_bash.send_invite", "data", "notification_execution_id"],
         "value": invite["execution_id"]},
        {"path": prefix + ["descriptor", "hash"], "value": invite["delivery_hash"]},
        {"path": prefix + ["status"], "value": "sent"},
        {"path": prefix + ["completion", "status"], "value": "applied"},
        {"path": prefix + ["attempts", -1, "id"], "value": invite["execution_id"]},
        {"path": prefix + ["attempts", -1, "receipt", "id"], "value": invite["event_id"]},
        {"path": prefix + ["attempts", -1, "receipt"], "hash": invite["receipt_hash"]},
    ])


def build(context: StepContext):
    if not context.release.ccd:
        return Blocked("activate_chat: no CCD set - cannot identify the Bug Bash meeting.")
    try:
        invite = delivered_invite(context)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        return Blocked(f"activate_chat: {exc}")
    instructions = (
        "1. Open the Bug Bash event in Teams Calendar and click the 'Chat' button in the "
        "top-right corner (next to 'Join'; send a quick hello if needed so Teams unhides the "
        "thread and hydrates invited DLs/participants).\n"
        f"2. Run `record-bugbash-chat --release {context.release.release_id} --auto` (or click "
        "'Verify Live Chat & Bind via MCP' in Release Console) to verify `/me/chats/{thread}` has "
        "`viewpoint.isHidden == false` and bind the exact `19:meeting_...@thread.v2` `chat_id`.\n"
        "Fallback if Graph read is unavailable: copy the link from the meeting's Chat pane, preview "
        f"`record-bugbash-chat --release {context.release.release_id} --chat-link <link>`, and confirm "
        "with `--confirm-activated --review-hash <hash> --approved-by <owner_email> --reason \"...\"`."
    )
    return NeedsHuman(
        f"Activate and bind the Bug Bash meeting chat for '{invite['subject']}' "
        f"(event {invite['event_id']}).\n{instructions}",
    )

KNOWLEDGE = {
    'summary': 'Open the event in Teams Calendar, click the top-right "Chat" button (next to "Join"), then verify & bind.',
    'what': 'When `send_invite` creates the calendar event, Teams creates the `19:meeting_...@thread.v2` '
            'thread in a dormant `isHiddenForAllMembers` state (`viewpoint: null`, absent from your '
            'Teams Chat list, and Graph `unhide` is forbidden). Clicking the **💬 Chat** button in '
            'the top-right corner of the event in Teams Calendar hydrates the participant roster '
            'and makes the chat live (`viewpoint.isHidden == false`).\n',
    'who': 'Release Owner — click **💬 Chat** (top-right corner, next to **Join**) in Teams Calendar, '
           'then click **Verify Live Chat & Bind via MCP** in Release Console.\n',
    'how': '1. Open the Bug Bash event in **Teams Calendar** and click the **💬 Chat** button in the '
           'top-right corner (right next to **📹 Join**; send a quick welcome note if needed so Teams '
           'unhides the thread).\n'
           '2. Click **🔗 Verify Live Chat & Bind via MCP** in the Release Console — it verifies '
           '`viewpoint.isHidden == false` on Graph before binding `chat_id` and draining `bugbash_updates`.\n',
    'faqs': [
        {
            'q': 'Why did sending a message via Graph before clicking "Chat" not make the chat appear?',
            'a': 'Teams keeps newly created meeting threads hidden for all members (`viewpoint: null`) '
                 'until you click the top-right "Chat" button on the calendar event, and Graph rejects '
                 'API `unhide` calls. `Verify Live Chat & Bind via MCP` checks `viewpoint.isHidden == false` '
                 'so a dormant hidden stub is never accepted as live.',
        },
    ],
}
