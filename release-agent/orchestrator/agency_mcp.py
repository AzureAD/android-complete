"""Direct Python stdio JSON-RPC client for Agency CLI MCP servers (mail, teams, calendar).

Executes `requires_approval: false` outbound notifications directly inside Python via
`agency.exe mcp <server>` with `shell=False`, honoring `config/environment.yaml` profile
targets without routing through interactive LLM `workiq_send_*` tools.
"""
from __future__ import annotations

from collections import deque
from html import escape
import atexit
import json
import os
import queue
import re
import subprocess
import threading
import time
from typing import Any, Callable


MCPCaller = Callable[[str, str, dict[str, Any]], dict[str, Any]]


class AgencyTransportUnavailableError(RuntimeError):
    """Raised when `agency.exe` is absent or its MCP stdio server fails to start/respond."""


class AgencyAmbiguousDeliveryError(RuntimeError):
    """Raised when `tools/call` was dispatched over stdio and timed out or exited before replying."""


def resolve_agency_exe(explicit: str | None = None) -> str:
    """Locate a working `agency.exe` binary on this machine."""
    import shutil
    from orchestrator import infra

    env_override = explicit or os.environ.get("RELEASE_AGENT_AGENCY_EXE") or os.environ.get("RELEASE_AGENT_AGENCY_PATH")
    req_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "requirements.yaml")
    req = infra.load_requirements(req_path) if os.path.isfile(req_path) else {}
    exe = infra.resolve_agency_path(req, preferred=env_override)
    if not exe:
        for candidate in (
            shutil.which("agency"),
            shutil.which("agency.exe"),
            os.path.expandvars(r"%APPDATA%\agency\CurrentVersion\agency.exe"),
        ):
            if candidate and os.path.isfile(candidate):
                exe = os.path.abspath(candidate)
                break
    if not exe or not os.path.isfile(exe):
        raise AgencyTransportUnavailableError(
            "Agency CLI executable not found. Install Agency (https://aka.ms/agency) "
            "or set RELEASE_AGENT_AGENCY_EXE."
        )
    return exe


def _start_stderr_drain(stream, tail: deque[str]) -> None:
    """Continuously drain child `stderr` in a daemon thread so Windows' 4 KB pipe buffer never deadlocks."""
    if stream is None:
        return

    def _drain() -> None:
        try:
            for raw in stream:
                txt = str(raw).strip()
                if txt:
                    tail.append(txt)
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=_drain, daemon=True).start()


def _close_proc_handles(proc) -> None:
    for stream in (getattr(proc, "stdin", None), getattr(proc, "stdout", None), getattr(proc, "stderr", None)):
        if stream is not None:
            try:
                stream.close()
            except Exception:  # noqa: BLE001
                pass


class _AgencyInitializeError(RuntimeError):
    """Internal error raised strictly during MCP `initialize` before `tools/call` is dispatched."""


def call_mcp_tool(
    server: str,
    tool_name: str,
    arguments: dict[str, Any],
    *,
    timeout: float = 300.0,
    agency_exe: str | None = None,
) -> dict[str, Any]:
    """Invoke one MCP tool on `agency.exe mcp <server>` over stdio JSON-RPC.

    Retries startup (`initialize`) once on transient cold-start failure strictly before `tools/call`
    is ever dispatched; never retries once `tools/call` has been written.
    """
    for init_attempt in range(2):
        try:
            return _call_mcp_tool_once(
                server, tool_name, arguments, timeout=timeout, agency_exe=agency_exe
            )
        except _AgencyInitializeError:
            if init_attempt == 0:
                if not os.environ.get("PYTEST_CURRENT_TEST"):
                    time.sleep(0.5)
                continue
            raise
    raise RuntimeError(f"Agency MCP '{server}' initialize retry exhausted")


def _call_mcp_tool_once(
    server: str,
    tool_name: str,
    arguments: dict[str, Any],
    *,
    timeout: float = 300.0,
    agency_exe: str | None = None,
) -> dict[str, Any]:
    exe = resolve_agency_exe(agency_exe)
    proc = subprocess.Popen(
        [exe, "mcp", server],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        bufsize=1,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    lines: queue.Queue[str | None] = queue.Queue()
    stderr_tail: deque[str] = deque(maxlen=40)

    def _reader() -> None:
        assert proc.stdout is not None
        try:
            for raw in proc.stdout:
                lines.put(raw)
        finally:
            lines.put(None)

    threading.Thread(target=_reader, daemon=True).start()
    _start_stderr_drain(proc.stderr, stderr_tail)
    deadline = time.monotonic() + timeout

    def _send(payload: dict[str, Any]) -> None:
        assert proc.stdin is not None
        proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def _recv(expected_id: int) -> dict[str, Any]:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(f"Timed out waiting for Agency MCP '{server}.{tool_name}' response")
            try:
                raw = lines.get(timeout=remaining)
            except queue.Empty as exc:
                raise RuntimeError(f"Timed out waiting for Agency MCP '{server}.{tool_name}' response") from exc
            if raw is None:
                stderr = " | ".join(stderr_tail)
                raise RuntimeError(
                    f"Agency MCP '{server}' exited unexpectedly before replying"
                    + (f": {stderr[:300]}" if stderr else "")
                )
            text = raw.strip()
            if not text.startswith("{"):
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(msg, dict) and msg.get("id") == expected_id:
                return msg

    try:
        try:
            _send({
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "android-release-orchestrator", "version": "2.0"},
                },
            })
            init_resp = _recv(1)
            if "error" in init_resp:
                raise _AgencyInitializeError(f"Agency MCP '{server}' initialize failed: {init_resp['error']}")
            _send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except _AgencyInitializeError:
            raise
        except Exception as exc:
            raise _AgencyInitializeError(str(exc)) from exc
        _send({
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        })
        try:
            call_resp = _recv(2)
        except RuntimeError as exc:
            raise AgencyAmbiguousDeliveryError(str(exc)) from exc
        if isinstance(call_resp, dict) and isinstance(call_resp.get("error"), dict):
            err_obj = call_resp["error"]
            if err_obj.get("code") == -32001 or "session not found" in str(err_obj.get("message") or "").lower():
                raise _AgencyInitializeError(f"Agency MCP '{server}.{tool_name}' session dropped: {err_obj}")
        return _unwrap_mcp_result(server, tool_name, call_resp)
    finally:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        _close_proc_handles(proc)


def _unwrap_mcp_result(server: str, tool_name: str, call_resp: dict[str, Any]) -> dict[str, Any]:
    if "error" in call_resp:
        raise RuntimeError(f"Agency MCP '{server}.{tool_name}' error: {call_resp['error']}")
    result = call_resp.get("result") or {}
    content_items = result.get("content") if isinstance(result, dict) else None
    texts = [
        item.get("text", "")
        for item in (content_items or [])
        if isinstance(item, dict) and isinstance(item.get("text"), str)
    ]
    combined = "\n".join(t for t in texts if t).strip()
    if isinstance(result, dict) and result.get("isError"):
        raise RuntimeError(f"Agency MCP '{server}.{tool_name}' failed: {combined or result}")
    if combined:
        stripped = combined.lstrip()
        parsed = None
        if stripped.startswith(("{", "[")):
            try:
                val, end = json.JSONDecoder().raw_decode(stripped)
                trailer = stripped[end:].strip()
                if isinstance(val, dict):
                    parsed = dict(val)
                    if trailer:
                        parsed.setdefault("_trailer", trailer)
                else:
                    parsed = {"result": val, **({"_trailer": trailer} if trailer else {})}
            except json.JSONDecodeError:
                parsed = None
        if isinstance(parsed, dict):
            if parsed.get("isError") or parsed.get("success") is False or (
                isinstance(parsed.get("error"), str) and parsed["error"].strip()
            ):
                raise RuntimeError(
                    f"Agency MCP '{server}.{tool_name}' rejected request: "
                    f"{parsed.get('error') or parsed.get('message') or combined}"
                )
            return parsed
        return {"message": combined}
    return result if isinstance(result, dict) else {"result": result}


class AgencyMcpSession:
    """Persistent stdio JSON-RPC client for multi-call read workflows (e.g. `agency mcp workiq`)."""

    def __init__(self, server: str, *, agency_exe: str | None = None, startup_timeout: float = 120.0):
        self.server = server
        self.exe = resolve_agency_exe(agency_exe)
        self._lock = threading.Lock()
        self._next_id = 1
        self.verified_owner: str | None = None
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._stderr_tail: deque[str] = deque(maxlen=40)
        self._proc = subprocess.Popen(
            [self.exe, "mcp", server],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        threading.Thread(target=self._reader, daemon=True).start()
        _start_stderr_drain(self._proc.stderr, self._stderr_tail)
        try:
            init_id = self._alloc_id()
            self._send({
                "jsonrpc": "2.0",
                "id": init_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "android-release-orchestrator", "version": "2.0"},
                },
            })
            init_resp = self._recv(init_id, "initialize", time.monotonic() + startup_timeout)
            if "error" in init_resp:
                raise AgencyTransportUnavailableError(
                    f"Agency MCP '{server}' initialize failed: {init_resp['error']}"
                )
            self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        except Exception as exc:
            self.close()
            if isinstance(exc, AgencyTransportUnavailableError):
                raise
            raise AgencyTransportUnavailableError(str(exc)) from exc

    def _alloc_id(self) -> int:
        rid = self._next_id
        self._next_id += 1
        return rid

    def _reader(self) -> None:
        assert self._proc.stdout is not None
        try:
            for raw in self._proc.stdout:
                self._lines.put(raw)
        finally:
            self._lines.put(None)

    def _send(self, payload: dict[str, Any]) -> None:
        assert self._proc.stdin is not None
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()

    def _recv(self, expected_id: int, tool_name: str, deadline: float) -> dict[str, Any]:
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(f"Timed out waiting for Agency MCP '{self.server}.{tool_name}' response")
            try:
                raw = self._lines.get(timeout=remaining)
            except queue.Empty as exc:
                raise RuntimeError(f"Timed out waiting for Agency MCP '{self.server}.{tool_name}' response") from exc
            if raw is None:
                stderr = " | ".join(self._stderr_tail)
                raise RuntimeError(
                    f"Agency MCP '{self.server}' exited unexpectedly before replying"
                    + (f": {stderr[:300]}" if stderr else "")
                )
            text = raw.strip()
            if not text.startswith("{"):
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(msg, dict) and msg.get("id") == expected_id:
                return msg

    @property
    def alive(self) -> bool:
        return self._proc.poll() is None

    def call(self, tool_name: str, arguments: dict[str, Any], *, timeout: float = 300.0) -> dict[str, Any]:
        with self._lock:
            if not self.alive:
                raise AgencyTransportUnavailableError(
                    f"Agency MCP '{self.server}' session is closed"
                )
            req_id = self._alloc_id()
            try:
                self._send({
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": arguments},
                })
            except (BrokenPipeError, OSError, ValueError) as exc:
                self.close()
                raise AgencyTransportUnavailableError(
                    f"Agency MCP '{self.server}' pipe closed while sending '{tool_name}': {exc}"
                ) from exc
            try:
                resp = self._recv(req_id, tool_name, time.monotonic() + timeout)
            except RuntimeError as exc:
                if "Timed out" in str(exc) or "exited unexpectedly" in str(exc):
                    # Recycle poisoned stdio session so the next call starts clean.
                    self.close()
                raise
            return _unwrap_mcp_result(self.server, tool_name, resp)

    def close(self) -> None:
        try:
            if self._proc.poll() is None:
                try:
                    self._proc.terminate()
                    self._proc.wait(timeout=3)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
        finally:
            _close_proc_handles(self._proc)


_SHARED_SESSIONS_LOCK = threading.Lock()
_SHARED_SESSIONS: dict[tuple[str, str], AgencyMcpSession] = {}


def _close_all_shared_sessions() -> None:
    with _SHARED_SESSIONS_LOCK:
        sessions = list(_SHARED_SESSIONS.values())
        _SHARED_SESSIONS.clear()
    for sess in sessions:
        sess.close()


atexit.register(_close_all_shared_sessions)


def get_shared_session(server: str, *, agency_exe: str | None = None) -> AgencyMcpSession:
    exe = resolve_agency_exe(agency_exe)
    key = (exe, server)
    with _SHARED_SESSIONS_LOCK:
        sess = _SHARED_SESSIONS.get(key)
        if sess is not None and sess.alive:
            return sess
        if sess is not None:
            sess.close()
        sess = AgencyMcpSession(server, agency_exe=exe)
        _SHARED_SESSIONS[key] = sess
        return sess


def _call_shared_session(
    server: str,
    tool_name: str,
    arguments: dict[str, Any],
    *,
    timeout: float = 300.0,
    agency_exe: str | None = None,
) -> dict[str, Any]:
    """Call a tool on a shared `AgencyMcpSession`, recycling once if a concurrent timeout closed it."""
    sess = get_shared_session(server, agency_exe=agency_exe)
    try:
        return sess.call(tool_name, arguments, timeout=timeout)
    except AgencyTransportUnavailableError:
        if sess.alive:
            raise
        fresh = get_shared_session(server, agency_exe=agency_exe)
        return fresh.call(tool_name, arguments, timeout=timeout)


def _extract_workiq_fetch_data(raw: dict[str, Any], path: str) -> Any:
    structured = raw.get("structuredContent") if isinstance(raw, dict) else None
    results = (structured.get("results") if isinstance(structured, dict) else None) or (
        raw.get("results") if isinstance(raw, dict) else None
    )
    if not isinstance(results, list) or len(results) != 1 or not isinstance(results[0], dict):
        raise ValueError(f"Agency WorkIQ MCP fetch returned malformed response for '{path}'")
    entry = results[0]
    status = entry.get("statusCode")
    err = entry.get("error")
    if err or (isinstance(status, int) and status >= 400):
        raise ValueError(
            f"WorkIQ fetch failed (HTTP {status or 'error'}): {err or 'request rejected'}"
        )
    data = entry.get("data")
    if not isinstance(data, (dict, list)):
        raise ValueError(f"WorkIQ fetch returned empty or non-JSON entity payload for '{path}'")
    return data


def fetch_workiq_entity(
    path: str,
    owner: str,
    *,
    timeout: float = 300.0,
    agency_exe: str | None = None,
) -> Any:
    """Read a single Graph-relative entity URL via `agency.exe mcp workiq` (`fetch`),
    verifying once per session that the authenticated M365 user matches `owner`."""
    from orchestrator import m365

    sess = get_shared_session("workiq", agency_exe=agency_exe)
    if (sess.verified_owner or "").casefold() != owner.casefold():
        me_raw = sess.call(
            "fetch",
            {"entityUrls": ["/me?$select=id,displayName,mail,userPrincipalName"]},
            timeout=timeout,
        )
        me_data = _extract_workiq_fetch_data(me_raw, "/me")
        if not m365.profile_matches(me_data, owner):
            raise ValueError("Connector observation account differs from the release owner")
        sess.verified_owner = owner
        if path == "/me?$select=id,displayName,mail,userPrincipalName":
            return me_data

    raw = sess.call("fetch", {"entityUrls": [path]}, timeout=timeout)
    return _extract_workiq_fetch_data(raw, path)


def _extract_kusto_rows(raw: Any) -> list[dict[str, Any]]:
    """Normalize Agency Kusto MCP (`kusto_query`) responses into a list of row dicts."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError as exc:
            raise ValueError(f"Agency Kusto MCP returned non-JSON response: {raw[:200]}") from exc
    if isinstance(raw, list):
        if all(isinstance(r, dict) and "FrameType" not in r for r in raw):
            return list(raw)
        primary = next(
            (
                f for f in raw
                if isinstance(f, dict) and f.get("FrameType") == "DataTable" and f.get("TableKind") == "PrimaryResult"
            ),
            None,
        )
        if primary is not None:
            cols = [c.get("ColumnName") for c in (primary.get("Columns") or []) if isinstance(c, dict)]
            return [
                {cols[i]: row[i] for i in range(min(len(cols), len(row)))}
                for row in (primary.get("Rows") or [])
                if isinstance(row, list)
            ]
    if isinstance(raw, dict):
        data = raw.get("data") if isinstance(raw.get("data"), dict) else raw
        columns = data.get("columns") if "columns" in data else data.get("Columns")
        rows = data.get("rows") if "rows" in data else data.get("Rows")
        if isinstance(columns, list) and isinstance(rows, list):
            col_names = [
                (c.get("ColumnName") or c.get("name") or f"col_{idx}") if isinstance(c, dict) else str(c)
                for idx, c in enumerate(columns)
            ]
            return [
                {col_names[i]: row[i] for i in range(min(len(col_names), len(row)))}
                for row in rows
                if isinstance(row, list)
            ]
    raise ValueError(f"Agency Kusto MCP returned unexpected response shape: {type(raw).__name__}")


def query_kusto(
    cluster_uri: str,
    database: str,
    query: str,
    *,
    timeout: float = 300.0,
    agency_exe: str | None = None,
    mcp_caller: MCPCaller | None = None,
) -> list[dict[str, Any]]:
    """Execute a read-only KQL query directly in Python via Copilot Agency (`agency.exe mcp kusto`)."""
    args = {
        "cluster_uri": str(cluster_uri or "").rstrip("/"),
        "database": str(database or "").strip(),
        "query": str(query or ""),
    }
    if not args["cluster_uri"] or not args["database"] or not args["query"].strip():
        raise ValueError("Kusto query requires non-empty cluster_uri, database, and query")
    if mcp_caller is not None:
        raw = mcp_caller("kusto", "kusto_query", args)
    else:
        raw = _call_shared_session("kusto", "kusto_query", args, timeout=timeout, agency_exe=agency_exe)
    return _extract_kusto_rows(raw)


def _contact_identities(contact: dict[str, Any]) -> tuple[str | None, str | None, set[str], int | None]:
    """Extract `(alias, primary_email, all_lowercase_identities, contact_id)` from an IcM contact dict."""
    alias = str(contact.get("alias") or "").strip() or None
    cid_raw = contact.get("contactId") if "contactId" in contact else contact.get("id")
    cid = int(cid_raw) if isinstance(cid_raw, int) or (isinstance(cid_raw, str) and cid_raw.isdigit()) else None
    mech = contact.get("contactMechanism") if isinstance(contact.get("contactMechanism"), dict) else {}
    emails: list[str] = []
    for cand in [
        contact.get("emailAddress"),
        contact.get("upn"),
        *(mech.get("emailAddresses") or ()),
    ]:
        if isinstance(cand, str) and "@" in cand and cand.strip():
            norm = cand.strip()
            if norm.casefold() not in {e.casefold() for e in emails}:
                emails.append(norm)
    if not emails and alias:
        emails.append(f"{alias}@microsoft.com")
    upn = emails[0] if emails else None
    tokens = {e.casefold() for e in emails}
    if alias:
        tokens.add(alias.casefold())
        tokens.add(f"{alias.casefold()}@microsoft.com")
    return alias, upn, tokens, cid


def inspect_icm_oncall(
    team_id: int,
    owner_email: str | None = None,
    *,
    timeout: float = 300.0,
    agency_exe: str | None = None,
    mcp_caller: MCPCaller | None = None,
) -> dict[str, Any]:
    """Inspect an IcM team's live on-call rotation directly in Python via Copilot Agency (`agency.exe mcp icm`)."""
    def _call(tool_name: str, payload: dict[str, Any]) -> Any:
        if mcp_caller is not None:
            return mcp_caller("icm", tool_name, payload)
        return _call_shared_session("icm", tool_name, payload, timeout=timeout, agency_exe=agency_exe)

    sched_raw = _call("get_on_call_schedule_by_team_id", {"teamIds": [int(team_id)]})
    if isinstance(sched_raw, str):
        sched_raw = json.loads(sched_raw)
    entries = (
        sched_raw.get("result")
        if isinstance(sched_raw, dict) and isinstance(sched_raw.get("result"), list)
        else (sched_raw if isinstance(sched_raw, list) else [])
    )
    team_entry = next(
        (e for e in entries if isinstance(e, dict) and str(e.get("teamId")) == str(team_id)),
        entries[0] if entries and isinstance(entries[0], dict) else None,
    )
    if not isinstance(team_entry, dict):
        raise ValueError(f"IcM returned no on-call schedule entry for team {team_id}")
    shifts = [s for s in (team_entry.get("shiftCurrentOnCalls") or []) if isinstance(s, dict)]
    shifts.sort(key=lambda s: int(s.get("shiftOrder") or 0))
    contacts: list[dict[str, Any]] = []
    for shift in shifts:
        curr = [c for c in (shift.get("currentOnCallContacts") or []) if isinstance(c, dict)]
        if curr:
            contacts = curr
            break
    if not contacts:
        raise ValueError(f"IcM team {team_id} returned no current on-call contacts")

    primary_alias, primary_upn, primary_tokens, primary_cid = _contact_identities(contacts[0])
    backup_aliases: list[str] = []
    backup_tokens: set[str] = set()
    backup_cids: set[int] = set()
    for b in contacts[1:]:
        b_alias, _, b_toks, b_cid = _contact_identities(b)
        if b_alias:
            backup_aliases.append(b_alias)
        backup_tokens |= b_toks
        if b_cid is not None:
            backup_cids.add(b_cid)

    owner_tokens: set[str] = set()
    owner_cid: int | None = None
    norm_owner = str(owner_email or "").strip().casefold()
    if norm_owner:
        owner_tokens.add(norm_owner)
        if "@" in norm_owner:
            owner_tokens.add(norm_owner.split("@", 1)[0])
        try:
            me_raw = _call("get_my_icm_context", {})
            if isinstance(me_raw, str):
                me_raw = json.loads(me_raw)
            me_contact = me_raw.get("contact") if isinstance(me_raw, dict) else None
            if isinstance(me_contact, dict):
                _, _, me_toks, me_cid = _contact_identities(me_contact)
                if norm_owner in me_toks:
                    owner_tokens |= me_toks
                    owner_cid = me_cid
        except Exception:  # noqa: BLE001
            pass

    is_primary = bool(
        (owner_tokens and (owner_tokens & primary_tokens))
        or (owner_cid is not None and primary_cid is not None and owner_cid == primary_cid)
    )
    is_backup = bool(
        not is_primary
        and (
            (owner_tokens and (owner_tokens & backup_tokens))
            or (owner_cid is not None and owner_cid in backup_cids)
        )
    )
    return {
        "team_id": int(team_id),
        "team_name": str(team_entry.get("teamName") or f"team {team_id}"),
        "primary_alias": primary_alias,
        "primary_upn": primary_upn,
        "primary_contact_id": primary_cid,
        "backup_aliases": backup_aliases,
        "is_primary": is_primary,
        "is_backup": is_backup,
    }


def _convert_teams_mentions(content: str, mentions: Any) -> tuple[str, str | None]:
    """Convert Graph `<at id=\"N\">Name</at>` + mention objects into Agency Teams MCP format."""
    if not mentions:
        return content, None
    if isinstance(mentions, str):
        return content, mentions
    if not isinstance(mentions, list):
        return content, None
    agency_mentions = []
    rewritten = content
    for entry in mentions:
        if not isinstance(entry, dict):
            continue
        if "type" in entry and "displayName" in entry and "id" in entry:
            agency_mentions.append(entry)
            continue
        mid = entry.get("id")
        user = ((entry.get("mentioned") or {}).get("user") or {})
        uid = user.get("id")
        name = entry.get("mentionText") or user.get("displayName")
        if mid is None or not uid or not name:
            continue
        pattern = re.compile(rf"<at\s+id=[\"']?{re.escape(str(mid))}[\"']?\s*>.*?</at>", re.I | re.S)
        rewritten = pattern.sub(f"@{name}", rewritten)
        rewritten = rewritten.replace(f"@{escape(name)}", f"@{name}")
        agency_mentions.append({"displayName": name, "id": uid, "type": "user"})
    if not agency_mentions:
        return content, None
    return rewritten, json.dumps(agency_mentions, ensure_ascii=False)


def _markdown_to_teams_html(text: str) -> str:
    """Convert concise orchestrator Markdown (`**bold**`, `` `code` ``, `[label](url)`, bullets) into Teams HTML."""
    raw = str(text or "").strip()
    if not raw:
        return ""

    def _inline(line: str) -> str:
        placeholders: list[str] = []

        def _stash(html_frag: str) -> str:
            idx = len(placeholders)
            placeholders.append(html_frag)
            return f"\x00PH{idx}\x00"

        def _repl_code(m: re.Match[str]) -> str:
            return _stash(f"<code>{escape(m.group(1))}</code>")

        def _repl_link(m: re.Match[str]) -> str:
            label, url = m.group(1), m.group(2).strip()
            if url.startswith(("https://", "http://")):
                return _stash(f'<a href="{escape(url, quote=True)}">{escape(label)}</a>')
            return escape(m.group(0))

        s = re.sub(r"`([^`\n]+)`", _repl_code, line)
        s = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", _repl_link, s)
        s = escape(s)
        s = re.sub(r"\*\*([^\*\n]+)\*\*", r"<b>\1</b>", s)
        for idx, frag in enumerate(placeholders):
            s = s.replace(f"\x00PH{idx}\x00", frag)
        return s

    out: list[str] = []
    in_ul = False
    para: list[str] = []

    def _flush_para() -> None:
        if para:
            out.append("<p>" + "<br>".join(para) + "</p>")
            para.clear()

    def _close_ul() -> None:
        nonlocal in_ul
        if in_ul:
            out.append("</ul>")
            in_ul = False

    for raw_line in raw.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            _flush_para()
            _close_ul()
            continue
        bullet = re.match(r"^[-*]\s+(.*)$", stripped)
        if bullet:
            _flush_para()
            if not in_ul:
                out.append("<ul>")
                in_ul = True
            out.append(f"<li>{_inline(bullet.group(1))}</li>")
        else:
            _close_ul()
            para.append(_inline(stripped))
    _flush_para()
    _close_ul()
    return "".join(out)


def _is_self_target(target: str | None, owner_email: str | None) -> bool:
    if not target:
        return False
    norm = target.strip().casefold()
    if norm in ("me", "48:notes", "self"):
        return True
    return bool(owner_email and norm == owner_email.strip().casefold())


def send_notification(
    tool: str,
    payload: dict[str, Any],
    *,
    owner_email: str | None = None,
    mcp_caller: MCPCaller = call_mcp_tool,
    blocked_meeting_chat_ids: set[str] | frozenset[str] | None = None,
) -> dict[str, Any]:
    """Dispatch a canonical notification descriptor payload through Agency MCP.

    Also enforces the active `config/environment.yaml` profile at the wire boundary:
    when `active_profile != 'prod'`, fails closed if safe email redirect targets cannot be
    resolved, and enforces per-target Teams redirection so no external email, calendar invite,
    group chat, channel post, or 1:1 DM can escape to production targets.
    """
    from orchestrator import environment as env

    prof_name, prof = env.load_profile()
    is_non_prod = prof_name != "prod"
    redirect_emails: list[str] = []
    redirect_teams: str | None = None
    prod_static_chats: set[str] = set()
    prod_static_channels: set[str] = set()
    allowed_test_chats: set[str] = set()
    allowed_test_channels: set[str] = set()
    allowed_test_dm: str | None = None
    subj_prefix = str((prof.get("emails") or {}).get("subject_prefix") or "[TEST] ")
    if is_non_prod:
        raw_partner = (prof.get("emails") or {}).get("partner_status") or []
        if raw_partner:
            try:
                redirect_emails = env.normalize_email_list(raw_partner, owner_email=owner_email)
            except ValueError:
                redirect_emails = []
        elif owner_email and "@" in str(owner_email):
            redirect_emails = [str(owner_email).strip()]

        teams_cfg = prof.get("teams") or {}
        from tools.coordinates import coords as _coords
        coord_team_keys = _coords.team_keys() or (
            "android_core", "code_reviews", "general_announce", "teams_devices",
        )
        for k in coord_team_keys:
            prod_entry = env.prod_teams_entry(k) or {}
            if prod_entry.get("chat"):
                prod_static_chats.add(str(prod_entry["chat"]).strip())
            if prod_entry.get("channel"):
                prod_static_channels.add(str(prod_entry["channel"]).strip())
        for k, v in teams_cfg.items():
            if k in ("bug_bash_updates", "announcement_cc_mode"):
                continue
            if k == "native_auth_dm":
                dm_val = str(v or "").strip()
                if dm_val and dm_val.lower() not in ("self", "me", "@owner", "resolved_engineer", "engineer", env.SELF_CHAT_ID):
                    allowed_test_dm = dm_val
                continue
            if isinstance(v, dict):
                c_val = str(v.get("chat") or "").strip()
                ch_val = str(v.get("channel") or "").strip()
                if c_val and c_val not in prod_static_chats:
                    allowed_test_chats.add(c_val)
                if ch_val and ch_val not in prod_static_channels:
                    allowed_test_channels.add(ch_val)
            elif isinstance(v, str):
                s_val = v.strip()
                if s_val.startswith("19:") and s_val not in prod_static_chats and s_val not in prod_static_channels:
                    allowed_test_chats.add(s_val)
        redirect_teams = env.SELF_CHAT_ID

    if tool == "workiq_send_email":
        to_list = list(payload["to"])
        cc_list = list(payload.get("cc") or [])
        bcc_list = list(payload.get("bcc") or [])
        subject = str(payload["subject"])
        if is_non_prod:
            allowed = {addr.casefold() for addr in redirect_emails}
            if owner_email and "@" in str(owner_email):
                allowed.add(owner_email.strip().casefold())
            has_external = any(
                str(addr).strip().casefold() not in allowed
                for addr in (*to_list, *cc_list, *bcc_list)
            )
            if has_external:
                if not redirect_emails:
                    raise ValueError(
                        f"Refusing to send outbound email in '{prof_name}' profile without a valid "
                        "safe redirect target (set release owner_email)."
                    )
                to_list = list(redirect_emails)
                cc_list = []
                bcc_list = []
                if not subject.startswith("[TEST"):
                    subject = f"{subj_prefix}{subject}"
        args: dict[str, Any] = {
            "to": to_list,
            "subject": subject,
            "body": payload["body"],
            "contentType": "Text" if payload.get("isHtml") is False else "HTML",
        }
        if cc_list:
            args["cc"] = cc_list
        if bcc_list:
            args["bcc"] = bcc_list
        resp = mcp_caller("mail", "SendEmailWithAttachments", args)
        return {"server": "mail", "mcp_tool": "SendEmailWithAttachments", "response": resp}

    if tool == "workiq_send_chat_message":
        chat_id = str(payload.get("chatId") or "").strip()
        if not chat_id:
            raise ValueError("workiq_send_chat_message requires chatId")
        raw_content = str(payload.get("content") or "")
        raw_mentions = payload.get("mentions")
        bb_mode = str((prof.get("teams") or {}).get("bug_bash_updates") or "bound_meeting").strip().lower()
        blocked_meetings = {str(x).strip() for x in (blocked_meeting_chat_ids or ()) if x}
        is_bound_test_meeting_chat = (
            bb_mode in ("bound_meeting", "meeting")
            and chat_id.startswith("19:meeting_")
            and chat_id.endswith("@thread.v2")
            and chat_id not in prod_static_chats
            and chat_id not in blocked_meetings
        )
        if (
            redirect_teams
            and not _is_self_target(chat_id, owner_email)
            and chat_id != redirect_teams
            and chat_id not in allowed_test_chats
            and not is_bound_test_meeting_chat
        ):
            orig_chat = chat_id
            chat_id = redirect_teams
            if _is_self_target(chat_id, owner_email):
                raw_mentions = None
            if "[TEST" not in raw_content:
                raw_content = f"<p><b>[TEST → me (intended chat: {escape(orig_chat)})]</b></p>" + raw_content
        content, mentions_json = _convert_teams_mentions(raw_content, raw_mentions)
        ctype = str(payload.get("contentType") or "html").lower()
        if _is_self_target(chat_id, owner_email):
            args = {"content": content, "contentType": ctype}
            if mentions_json:
                args["mentions"] = mentions_json
            resp = mcp_caller("teams", "SendMessageToSelf", args)
            return {"server": "teams", "mcp_tool": "SendMessageToSelf", "response": resp}
        args = {"chatId": chat_id, "content": content, "contentType": ctype}
        if mentions_json:
            args["mentions"] = mentions_json
        resp = mcp_caller("teams", "SendMessageToChat", args)
        return {"server": "teams", "mcp_tool": "SendMessageToChat", "response": resp}

    if tool == "microsoft_teams-SendMessageToUser":
        recipient = str(payload.get("userIdOrUpn") or payload.get("owner") or owner_email or "").strip()
        has_html_content = payload.get("content") is not None
        raw_text = str(payload.get("content") if has_html_content else (payload.get("message") or ""))
        explicit_ctype = payload.get("contentType")
        if explicit_ctype:
            ctype = str(explicit_ctype).lower()
            content = raw_text
        elif has_html_content:
            ctype = "html"
            content = raw_text
        else:
            ctype = "html"
            content = _markdown_to_teams_html(raw_text)
        dm_allowed = bool(allowed_test_dm and recipient.casefold() == allowed_test_dm.casefold())
        if redirect_teams and not _is_self_target(recipient, owner_email) and not dm_allowed:
            orig_recipient = recipient
            recipient = redirect_teams
            if "[TEST" not in content:
                banner = f"<p><b>[TEST → me (intended user: {escape(orig_recipient)})]</b></p>"
                content = (banner + content) if ctype == "html" else f"[TEST -> me (intended user: {orig_recipient})]\n\n{content}"
        if _is_self_target(recipient, owner_email):
            resp = mcp_caller("teams", "SendMessageToSelf", {"content": content, "contentType": ctype})
            return {"server": "teams", "mcp_tool": "SendMessageToSelf", "response": resp}
        resp = mcp_caller(
            "teams",
            "SendMessageToUser",
            {"userIdOrUpn": recipient, "content": content, "contentType": ctype},
        )
        return {"server": "teams", "mcp_tool": "SendMessageToUser", "response": resp}

    if tool == "microsoft_teams-SendMessageToChannel":
        raw_content = str(payload.get("content") or "")
        chan_id = str(payload.get("channelId") or "").strip()
        if redirect_teams and (chan_id in prod_static_channels or chan_id not in allowed_test_channels):
            subj = str(payload.get("subject") or "").strip()
            banner = f"<p><b>[TEST → me (intended channel: {escape(str(payload.get('channelId')))}){' · ' + escape(subj) if subj else ''}]</b></p>"
            ctype = str(payload.get("contentType") or "html").lower()
            if _is_self_target(redirect_teams, owner_email):
                resp = mcp_caller("teams", "SendMessageToSelf", {"content": banner + raw_content, "contentType": ctype})
                return {"server": "teams", "mcp_tool": "SendMessageToSelf", "response": resp}
            resp = mcp_caller("teams", "SendMessageToChat", {"chatId": redirect_teams, "content": banner + raw_content, "contentType": ctype})
            return {"server": "teams", "mcp_tool": "SendMessageToChat", "response": resp}
        content, mentions_json = _convert_teams_mentions(raw_content, payload.get("mentions"))
        args = {
            "teamId": payload["teamId"],
            "channelId": payload["channelId"],
            "content": content,
            "contentType": str(payload.get("contentType") or "html").lower(),
        }
        if payload.get("subject"):
            args["subject"] = payload["subject"]
        if mentions_json:
            args["mentions"] = mentions_json
        resp = mcp_caller("teams", "SendMessageToChannel", args)
        return {"server": "teams", "mcp_tool": "SendMessageToChannel", "response": resp}

    if tool == "workiq_create_event":
        attendees = list(payload.get("attendees") or [])
        for extra_key in ("optionalAttendees", "resourceAttendees"):
            for addr in payload.get(extra_key) or []:
                if addr not in attendees:
                    attendees.append(addr)
        subject = str(payload["subject"])
        if is_non_prod:
            allowed = {addr.casefold() for addr in redirect_emails}
            if owner_email and "@" in str(owner_email):
                allowed.add(owner_email.strip().casefold())
            if any(str(addr).strip().casefold() not in allowed for addr in attendees):
                if not redirect_emails:
                    raise ValueError(
                        f"Refusing to create calendar invite in '{prof_name}' profile without a valid "
                        "safe redirect target (set release owner_email)."
                    )
                attendees = list(redirect_emails)
                if not subject.startswith("[TEST"):
                    subject = f"{subj_prefix}{subject}"
        args = {
            "subject": subject,
            "attendeeEmails": attendees,
            "startDateTime": payload["start"],
            "endDateTime": payload["end"],
            "bodyContent": payload.get("body") or "",
            "bodyContentType": "Text" if payload.get("isHtml") is False else "HTML",
            "isOnlineMeeting": payload.get("isOnlineMeeting", True) is not False,
        }
        if payload.get("timeZone"):
            args["timeZone"] = payload["timeZone"]
        if payload.get("location"):
            args["location"] = payload["location"]
        resp = mcp_caller("calendar", "CreateEvent", args)
        if isinstance(resp, dict):
            resp = dict(resp)
            msg_text = resp.get("message")
            if isinstance(msg_text, str) and "{" in msg_text:
                try:
                    embedded, _ = json.JSONDecoder().raw_decode(msg_text[msg_text.index("{"):])
                    if isinstance(embedded, dict):
                        if not resp.get("id") and isinstance(embedded.get("id"), str) and embedded["id"].strip():
                            resp["id"] = embedded["id"].strip()
                        if not isinstance(resp.get("onlineMeeting"), dict) and isinstance(embedded.get("onlineMeeting"), dict):
                            resp["onlineMeeting"] = embedded["onlineMeeting"]
                except (ValueError, TypeError):
                    pass
            if not resp.get("id"):
                nested_evt = resp.get("event") if isinstance(resp.get("event"), dict) else {}
                eid = resp.get("eventId") or nested_evt.get("id")
                if isinstance(eid, str) and eid.strip():
                    resp["id"] = eid.strip()
            if not isinstance(resp.get("onlineMeeting"), dict):
                jurl = resp.get("joinUrl") or resp.get("onlineMeetingUrl")
                if isinstance(jurl, str) and jurl.strip():
                    resp["onlineMeeting"] = {"joinUrl": jurl.strip()}
        return {"server": "calendar", "mcp_tool": "CreateEvent", "response": resp}

    raise ValueError(f"Unsupported notification transport for direct Agency MCP delivery: {tool}")
