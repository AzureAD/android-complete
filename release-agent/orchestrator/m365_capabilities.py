"""Read-only entry probes and explicit limits of Microsoft 365 capability evidence."""
from __future__ import annotations

from urllib.parse import quote, urlsplit

from . import delivery, m365, structured_fetch as F


REQUIRED_TOOLS = (
    "workiq_get_my_profile", "workiq_list_events", "workiq_get_event",
    "workiq_create_event", "workiq_send_email", "workiq_send_chat_message",
    "microsoft_teams-GetChat", "microsoft_teams-ListChatMembers",
    "microsoft_teams-SendMessageToUser", "microsoft_teams-SendMessageToChannel",
    "playwright-browser_navigate", "playwright-browser_snapshot",
    F.FETCH_TOOL,
)

_TEAMS_TOOL_ALIASES = {
    "microsoft_teams-GetChat": ("microsoft_teams-GetChat", "teams-GetChat"),
    "microsoft_teams-ListChatMembers": ("microsoft_teams-ListChatMembers", "teams-ListChatMembers"),
    "microsoft_teams-SendMessageToUser": ("microsoft_teams-SendMessageToUser", "teams-SendMessageToUser"),
    "microsoft_teams-SendMessageToChannel": ("microsoft_teams-SendMessageToChannel", "teams-SendMessageToChannel"),
}


def targets():
    from tools.coordinates import coords
    from tools.distribution import load_config

    return {
        "roster_group": load_config()["roster_group"],
        "representative_chat": coords.team("code_reviews")["chat"],
    }


def binding(state):
    return delivery.fingerprint({
        "release": state.release_id, "owner": state.owner_email, "ccd": state.ccd,
        "tools": REQUIRED_TOOLS, "targets": targets(),
    })


def _rows(result, label):
    if isinstance(result, list):
        return result
    if (not isinstance(result, dict) or result.get("@odata.nextLink")
            or result.get("nextLink") or result.get("hasMoreResults")
            or not isinstance(result.get("value"), list)):
        raise ValueError(f"{label} requires a complete structured collection")
    return result["value"]


def read_plan(owner, observations=None, *, now=None):
    from tools.distribution import roster_read_request, roster_observed, ConnectorObservationRequired
    target = targets()
    requests = {
        "profile": m365.observation_request("workiq_get_my_profile", {}, owner),
        "calendar": m365.observation_request(
            "workiq_list_events", {"limit": 1, "query": {"select": [
                "id", "organizer", "attendees", "onlineMeeting", "start", "end"]}}, owner),
        "chat": m365.observation_request(
            "microsoft_teams-GetChat", {"chatId": target["representative_chat"]}, owner),
        "members": m365.observation_request(
            "microsoft_teams-ListChatMembers", {"chatId": target["representative_chat"]}, owner),
        "roster": roster_read_request(target["roster_group"], owner),
    }
    if observations is not None and not isinstance(observations, dict):
        raise ValueError("Capability observations must be an object")
    if observations is not None:
        if "roster" in observations:
            try:
                roster_observed(target["roster_group"], {"observations": observations["roster"]}, owner, now=now)
            except ConnectorObservationRequired as exc:
                requests["roster_next"] = exc.requests[0]
            else:
                requests.pop("roster")
    return {
        "required_tools": list(REQUIRED_TOOLS),
        "requests": requests,
        "structured_fetch_required": True,
        "routing": (
            "Inspect actual MCP fetch tools, then this user's native WorkIQ fetch --help. "
            "A missing custom remote registration is not a missing structured-read capability."),
        "permission_to_send": False,
        "limitations": (
            "Read probes and discovered write tools do not prove permission to send. "
            "Check access and authorization at each owning write step, not through a blanket "
            "entry attestation. A future Bug Bash event/chat must be verified "
            "when created. Exact group/member reads must succeed through "
            "the current user's verified structured fetch route, not WorkIQ Ask or people search."
        ),
    }


def plan(state, evidence=None):
    observations = None
    if evidence is not None:
        if not isinstance(evidence, dict) or evidence.get("binding") != binding(state):
            raise ValueError("Capability follow-up evidence belongs to another release/owner/configuration")
        observations = evidence.get("observations") or {}
    return {"binding": binding(state), **read_plan(state.owner_email, observations)}


def _tool_present(available: dict, tool: str) -> bool:
    if available.get(tool) == tool:
        return True
    for alias in _TEAMS_TOOL_ALIASES.get(tool, ()):
        if available.get(alias) == alias:
            return True
    return False


def missing_tools(available, *, structured_fetch=None, now=None):
    if (not isinstance(available, dict)
            or any(not isinstance(key, str) or not key.strip()
                   or not isinstance(value, str) or not value.strip()
                   for key, value in available.items())):
        raise ValueError("Record the actual loaded tool inventory, not server registration alone")
    missing = [tool for tool in REQUIRED_TOOLS if tool != F.FETCH_TOOL and not _tool_present(available, tool)]
    if F.route(available, structured_fetch, now=now) is None:
        missing.append(F.FETCH_TOOL)
    return missing


def fetch_live_roster_bundle(owner: str, group_mail: str | None = None, *,
                             scout_root: str | None = None, workiq_path: str | None = None) -> dict:
    """Fetch the configured distribution group lookup and ALL member pages directly in Python
    via `structured_fetch.read` (Agency `mcp workiq` primary, WorkIQ CLI fallback)."""
    from . import infra
    from tools.distribution import ConnectorObservationRequired, load_config, roster_lookup_path, roster_observed

    resolved_root = infra.scout_profile_root(scout_root)
    use_agency_first = workiq_path is None
    discovered = None
    if not use_agency_first:
        discovered = F.discover_cli(resolved_root, workiq_path)
        if F.route({}, discovered) is None:
            raise ValueError(discovered.get("detail") or "WorkIQ CLI launcher not found")
    mail = group_mail or load_config()["roster_group"]
    first = F.read(
        resolved_root, owner, roster_lookup_path(mail),
        preferred=workiq_path, discovered=discovered, prefer_agency=use_agency_first,
    )
    discovered = first.get("structured_fetch")
    envelopes = [first]
    while True:
        try:
            roster_observed(mail, {"observations": envelopes}, owner)
            return {"observations": envelopes}
        except ConnectorObservationRequired as exc:
            next_path = exc.arguments["entityUrls"][0]
            envelopes.append(
                F.read(
                    resolved_root, owner, next_path,
                    preferred=workiq_path, discovered=discovered, prefer_agency=use_agency_first,
                )
            )


def fetch_live_evidence(state, *, scout_root: str | None = None,
                        workiq_path: str | None = None) -> dict:
    """Execute all 3 M365 readiness read checks directly in Python via `structured_fetch.read`
    (Agency `mcp workiq` primary over one persistent stdio pipe, WorkIQ CLI fallback)."""
    from . import infra
    from tools.distribution import roster_observed

    owner = getattr(state, "owner_email", None)
    if not owner:
        raise ValueError("Release owner email is unset; set-owner before verifying M365 capabilities")
    resolved_root = infra.scout_profile_root(scout_root)
    use_agency_first = workiq_path is None
    discovered = None
    if not use_agency_first:
        discovered = F.discover_cli(resolved_root, workiq_path)
        if F.route({}, discovered) is None:
            raise ValueError(discovered.get("detail") or "WorkIQ CLI launcher not available")

    target = targets()

    # 1. Owner profile + calendar (first read locks in the active route for all remaining reads)
    profile_env = F.read(
        resolved_root, owner, "/me?$select=id,displayName,mail,userPrincipalName",
        preferred=workiq_path, discovered=discovered, prefer_agency=use_agency_first)
    discovered = profile_env.get("structured_fetch")
    selected_route = F.route({}, discovered)
    profile = profile_env["result"]
    if not m365.profile_matches(profile, owner):
        raise ValueError(f"M365 profile does not match release owner '{owner}'")

    cal_env = F.read(
        resolved_root, owner, "/me/events?$select=id,subject,start,end&$top=1",
        preferred=workiq_path, discovered=discovered, prefer_agency=use_agency_first)
    cal = cal_env["result"]
    if not (isinstance(cal, list) or isinstance(cal, dict) and isinstance(cal.get("events", cal.get("value")), list)):
        raise ValueError("Calendar read returned no structured event collection")

    # 2. Distribution roster (group lookup + all member pages)
    roster_bundle = fetch_live_roster_bundle(
        owner, target["roster_group"], scout_root=resolved_root, workiq_path=workiq_path)
    roster, _ = roster_observed(target["roster_group"], roster_bundle, owner)
    if not roster:
        raise ValueError(f"Roster '{target['roster_group']}' returned no eligible directory users")

    # 3. Representative Teams chat + full member pagination
    cid = quote(target["representative_chat"], safe="")
    chat_env = F.read(
        resolved_root, owner, f"/chats/{cid}?$select=id,chatType,topic",
        preferred=workiq_path, discovered=discovered, prefer_agency=use_agency_first)
    chat = chat_env["result"]
    if (not isinstance(chat, dict) or chat.get("id") != target["representative_chat"]
            or chat.get("chatType") not in ("meeting", "group")):
        raise ValueError("Teams probe did not read the configured Code Reviews chat")

    chat_members, next_path, seen_chat_pages = [], f"/chats/{cid}/members", set()
    while next_path:
        if next_path in seen_chat_pages or len(seen_chat_pages) >= 100:
            raise ValueError("Cyclic/excessive Teams chat member pagination")
        seen_chat_pages.add(next_path)
        mem_env = F.read(
            resolved_root, owner, next_path,
            preferred=workiq_path, discovered=discovered, prefer_agency=use_agency_first)
        mem_res = mem_env["result"]
        if not isinstance(mem_res, dict) or not isinstance(mem_res.get("value"), list):
            raise ValueError("Teams chat member probe returned malformed page")
        chat_members.extend(mem_res["value"])
        nxt = mem_res.get("@odata.nextLink")
        if not nxt:
            next_path = None
        else:
            parsed = urlsplit(nxt)
            next_path = (
                parsed.path.removeprefix("/v1.0") + ("?" + parsed.query if parsed.query else "")
                if parsed.scheme else nxt
            )
    if not chat_members or not any(
        isinstance(row, dict) and row.get("userId") == profile["id"] for row in chat_members
    ):
        raise ValueError("Teams chat membership does not include the verified release owner")

    expected = plan(state)
    observations_summary = {
        "profile_id": profile["id"],
        "roster_count": len(roster),
        "chat_id": chat["id"],
    }
    return {
        "capability_binding": expected["binding"],
        "structured_fetch": selected_route,
        "checks": [
            {"name": "owner/calendar", "ok": True, "detail": "owner identity and event read verified"},
            {"name": "distribution roster", "ok": True, "detail": f"exact group and {len(roster)} members verified"},
            {"name": "Teams chat/members", "ok": True, "detail": "exact representative chat and owner membership"},
        ],
        "limitations": expected["limitations"],
        "observation_hash": delivery.fingerprint(observations_summary),
    }


def validate(state, evidence, *, now=None):
    expected = plan(state)
    if not isinstance(evidence, dict) or evidence.get("binding") != expected["binding"]:
        raise ValueError("M365 capability evidence does not match this release/owner/CCD/target configuration")
    missing = missing_tools(
        evidence.get("available_tools"), structured_fetch=evidence.get("structured_fetch"), now=now)
    if missing:
        raise ValueError("Missing loaded connector capabilities: " + ", ".join(missing))
    return {"capability_binding": expected["binding"],
            "structured_fetch": F.route(evidence["available_tools"], evidence.get("structured_fetch"), now=now),
            **validate_reads(state.owner_email, evidence.get("observations"), now=now)}


def validate_reads(owner, observations, *, now=None):
    expected = read_plan(owner)
    if not isinstance(observations, dict):
        raise ValueError("Successful read probes are required; tool names alone are not capability proof")

    def read(key, tool=None, arguments=None):
        request = expected["requests"].get(key)
        return m365.validate_observation(
            observations.get(key), tool=tool or request["tool"],
            arguments=arguments if arguments is not None else request["arguments"],
            owner=owner, now=now)

    profile = read("profile")
    if not m365.profile_matches(profile, owner):
        raise ValueError("M365 profile does not identify the release owner")
    calendar = read("calendar")
    if not (isinstance(calendar, list) or isinstance(calendar, dict)
            and isinstance(calendar.get("events", calendar.get("value")), list)):
        raise ValueError("Calendar probe returned no structured event collection")
    target = targets()
    from tools.distribution import roster_observed
    roster, _ = roster_observed(
        target["roster_group"], {"observations": observations.get("roster")}, owner, now=now)
    if not roster:
        raise ValueError("Roster member probe returned no eligible directory users")
    chat = read("chat")
    if (not isinstance(chat, dict) or chat.get("id") != target["representative_chat"]
            or chat.get("chatType") not in ("meeting", "group")):
        raise ValueError("Teams probe did not read the exact configured chat")
    member_result = read("members")
    if isinstance(member_result, dict) and isinstance(member_result.get("members"), list):
        if (member_result.get("hasMoreResults") or member_result.get("nextLink")
                or member_result.get("@odata.nextLink")):
            raise ValueError("Teams member probe is incomplete")
        member_result = member_result["members"]
    chat_members = _rows(member_result, "Teams members")
    if not chat_members or not any(isinstance(row, dict) and row.get("userId") == profile["id"]
                                   for row in chat_members):
        raise ValueError("Teams membership does not include the verified release owner")
    return {
        "checks": [
            {"name": "owner/calendar", "ok": True, "detail": "owner identity and event read verified"},
            {"name": "distribution roster", "ok": True, "detail": "exact group and complete member read"},
            {"name": "Teams chat/members", "ok": True, "detail": "exact representative chat and owner membership"},
        ],
        "limitations": expected["limitations"],
        "observation_hash": delivery.fingerprint(observations),
    }
