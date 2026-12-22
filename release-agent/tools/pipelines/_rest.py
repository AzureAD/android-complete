"""Low-level ADO REST + `az` primitives shared by all pipeline queries."""
from __future__ import annotations

import json as _json
import shutil
import subprocess
import time
from urllib.parse import quote

from tools.coordinates import coords
from tools import pipelines as _pp


# ADO stage `result` values that mean the stage actually EXECUTED (vs never-ran).
# succeeded/succeededWithIssues (green/yellow) and failed (red) all count as "ran"
# — matches the release rule: only a stage that never ran (skipped/canceled/pending)
# blocks. See build_verify.mrwp_* steps.
RAN_RESULTS = {"succeeded", "succeededWithIssues", "failed"}


def _summarize_az_stderr(stderr_text: str) -> str:
    """Extract the most actionable error line(s) from multi-line `az` stderr rather than only `err[-1]`."""
    lines = [ln.strip() for ln in (stderr_text or "").splitlines() if ln.strip()]
    if not lines:
        return "az returned non-zero"
    signal_tokens = ("error", "401", "403", "404", "unauthor", "forbidden", "login", "claims", "token", "conditional access")
    matched = [ln for ln in lines if any(tok in ln.lower() for tok in signal_tokens)]
    chosen = matched[:2] if matched else lines[-2:]
    detail = " | ".join(chosen)[:320]
    full_low = (stderr_text or "").lower()
    if not detail.upper().startswith("AUTH:") and any(
        tok in full_low for tok in ("login", "401", "unauthor", "token", "claims challenge", "conditional access")
    ):
        detail = f"AUTH: {detail}"
    return detail


def _az_json(args, timeout):
    """Run `az <args> -o json` and return (ok, parsed_json, detail)."""
    az = shutil.which("az")
    if az is None:
        return (False, None, "az CLI not found")
    try:
        out = subprocess.run(
            [az, *args, "-o", "json"],
            capture_output=True, text=True, timeout=timeout, encoding="utf-8",
        )
    except subprocess.TimeoutExpired:
        return (False, None, f"timeout running az {' '.join(args[:2])}")
    except OSError as e:
        return (False, None, f"failed to run az: {e}")
    if out.returncode != 0:
        return (False, None, _summarize_az_stderr(out.stderr or ""))
    try:
        return (True, _json.loads(out.stdout or "null"), "")
    except ValueError:
        return (False, None, "could not parse az output")


import http.client
import os
import threading
import urllib.parse
import urllib.request

# endpoints `az devops invoke` mis-routes (e.g. the Test Runs API).
_ADO_RESOURCE = coords.resource_id()

_DEFAULT_URLOPEN = urllib.request.urlopen
_HTTPS_POOL = threading.local()
_POOL_MAX_IDLE_WRITE_SECONDS = 45.0
_POOL_MAX_IDLE_READ_SECONDS = 90.0


def _retry_delay_seconds(headers: dict | None, attempt: int, *, base: float = 0.5, cap: float = 15.0) -> float:
    """Compute retry sleep honoring numeric HTTP `Retry-After` headers when present."""
    raw_ra = None
    if headers:
        raw_ra = headers.get("retry-after") or headers.get("Retry-After")
    if raw_ra is not None:
        try:
            parsed_ra = float(str(raw_ra).strip())
            if parsed_ra >= 0:
                return min(cap, parsed_ra)
        except ValueError:
            pass
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return 0.05
    return min(cap, base * (2 ** attempt))


def _pooled_https_request(url: str, method: str, headers: dict, body: bytes | None, timeout: float):
    """Send an HTTPS request reusing a thread-local Keep-Alive connection when fresh and safe."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        return None
    conns: dict = getattr(_HTTPS_POOL, "conns", None)
    if conns is None:
        conns = {}
        _HTTPS_POOL.conns = conns
    key = (parsed.hostname, parsed.port or 443)
    path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
    req_headers = {"Connection": "keep-alive", **headers}
    max_idle = _POOL_MAX_IDLE_READ_SECONDS if method == "GET" else _POOL_MAX_IDLE_WRITE_SECONDS
    for attempt in range(2):
        entry = conns.get(key)
        conn = None
        if isinstance(entry, tuple) and len(entry) == 2:
            cached_conn, last_used = entry
            if (time.monotonic() - float(last_used)) <= max_idle:
                conn = cached_conn
            else:
                try:
                    cached_conn.close()
                except Exception:
                    pass
                conns.pop(key, None)
        if conn is None:
            conn = http.client.HTTPSConnection(parsed.hostname, parsed.port or 443, timeout=timeout)
        else:
            conn.timeout = timeout
        try:
            conn.request(method, path, body=body, headers=req_headers)
            resp = conn.getresponse()
            raw = resp.read()
            hdrs = {k.lower(): v for k, v in resp.getheaders()}
            status = resp.status
            if hdrs.get("connection", "").lower() == "close":
                conn.close()
                conns.pop(key, None)
            else:
                conns[key] = (conn, time.monotonic())
            return status, raw, hdrs
        except (http.client.RemoteDisconnected, http.client.BadStatusLine, ConnectionResetError, BrokenPipeError):
            try:
                conn.close()
            except Exception:
                pass
            conns.pop(key, None)
            if attempt == 0 and method == "GET":
                continue
            raise
        except Exception:
            try:
                conn.close()
            except Exception:
                pass
            conns.pop(key, None)
            raise
    return None


def _use_keepalive_pool() -> bool:
    return (
        not os.environ.get("PYTEST_CURRENT_TEST")
        and urllib.request.urlopen is _DEFAULT_URLOPEN
    )


_TRANSIENT_HTTP = {429, 502, 503, 504}
_TOKEN_TTL_SECONDS = 600.0
_TOKEN_LOCK = threading.Lock()
_TOKEN_CACHE: dict = {"token": None, "expires_at": 0.0}


def _invalidate_ado_token() -> None:
    with _TOKEN_LOCK:
        _TOKEN_CACHE["token"] = None
        _TOKEN_CACHE["expires_at"] = 0.0


def _get_ado_token(timeout):
    """Mint (or return cached) ADO bearer token via `az account get-access-token`.

    Caches the token in-process for 10 minutes outside pytest so multi-call Phase-2/Phase-3
    operations don't spawn dozens of ~2s `az.cmd` subprocesses. Invalidated automatically on 401/403.
    """
    use_cache = not os.environ.get("PYTEST_CURRENT_TEST")
    if use_cache:
        with _TOKEN_LOCK:
            if _TOKEN_CACHE["token"] and time.monotonic() < _TOKEN_CACHE["expires_at"]:
                return (True, _TOKEN_CACHE["token"], "")
    az = shutil.which("az")
    if az is None:
        return (False, None, "az CLI not found")
    try:
        tok = subprocess.run(
            [az, "account", "get-access-token", "--resource", _ADO_RESOURCE,
             "--query", "accessToken", "-o", "tsv"],
            capture_output=True, text=True, timeout=timeout, encoding="utf-8")
    except (subprocess.TimeoutExpired, OSError) as e:
        return (False, None, f"failed to get token: {e}")
    if tok.returncode != 0 or not (tok.stdout or "").strip():
        return (False, None, "AUTH: could not get an ADO token (run `az login`)")
    token = tok.stdout.strip()
    if use_cache:
        with _TOKEN_LOCK:
            _TOKEN_CACHE["token"] = token
            _TOKEN_CACHE["expires_at"] = time.monotonic() + _TOKEN_TTL_SECONDS
    return (True, token, "")


def _ado_rest_fetch(url, timeout, *, retries=2):
    """GET an ADO REST url with an az-minted bearer token and bounded transient retry."""
    ok_tok, token, tok_detail = _get_ado_token(timeout)
    if not ok_tok:
        return (False, None, {}, tok_detail)
    import urllib.error
    headers = {"Authorization": f"Bearer {token}"}
    use_pool = _use_keepalive_pool()
    req = None if use_pool else urllib.request.Request(url, headers=headers)
    for attempt in range(retries + 1):
        try:
            if use_pool:
                pooled = _pooled_https_request(url, "GET", headers, None, timeout)
                if pooled is not None:
                    status, raw, hdrs = pooled
                    if 200 <= status < 300:
                        return (True, _json.loads(raw.decode("utf-8")), hdrs, "")
                    if status in (401, 403):
                        _invalidate_ado_token()
                    detail = f"AUTH: HTTP {status} (run `az login` / check access)" if status in (401, 403) else f"HTTP {status}"
                    if status in _TRANSIENT_HTTP and attempt < retries:
                        from tools.progress_log import emit_progress
                        emit_progress(f"ADO REST transient HTTP {status} on GET (retry {attempt + 1}/{retries})…", level="warn")
                        time.sleep(_retry_delay_seconds(hdrs, attempt))
                        continue
                    return (False, None, {}, detail)
            with urllib.request.urlopen(req or urllib.request.Request(url, headers=headers), timeout=timeout) as resp:
                hdrs = {k.lower(): v for k, v in resp.headers.items()}
                return (True, _json.loads(resp.read().decode("utf-8")), hdrs, "")
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                _invalidate_ado_token()
            detail = f"AUTH: HTTP {e.code} (run `az login` / check access)" if e.code in (401, 403) else f"HTTP {e.code}"
            if e.code in _TRANSIENT_HTTP and attempt < retries:
                from tools.progress_log import emit_progress
                emit_progress(f"ADO REST transient HTTP {e.code} on GET (retry {attempt + 1}/{retries})…", level="warn")
                err_hdrs = {k.lower(): v for k, v in (e.headers.items() if getattr(e, "headers", None) else ())}
                time.sleep(_retry_delay_seconds(err_hdrs, attempt))
                continue
            return (False, None, {}, detail)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt < retries:
                time.sleep(_retry_delay_seconds(None, attempt))
                continue
            return (False, None, {}, f"REST GET failed: {e}")
        except ValueError as e:
            return (False, None, {}, f"REST GET failed: {e}")


def _ado_rest_get(url, timeout):
    """GET an ADO REST url with an az-minted bearer token. Returns (ok, json, detail).
    Used only where `az devops invoke` can't reach an endpoint cleanly."""
    ok, data, _hdrs, detail = _ado_rest_fetch(url, timeout)
    return (ok, data, detail)


def _ado_rest_get_h(url, timeout):
    """Like _ado_rest_get but also returns the response headers:
    (ok, json, headers_lower, detail). ADO returns paging tokens in the
    `x-ms-continuationtoken` HEADER (not the body), so header access is needed to page."""
    return _ado_rest_fetch(url, timeout)


def _ado_rest_get_all(url, timeout, cap_pages=60):
    """GET every page of a paged ADO collection, following the `x-ms-continuationtoken`
    response header. `url` must already carry its api-version (no continuationToken).
    Returns (ok, all_items, detail) where all_items is the concatenated `.value` lists."""
    items, token, seen = [], None, set()
    for _ in range(cap_pages):
        u = url + (f"&continuationToken={quote(str(token), safe='')}" if token else "")
        ok, j, hdrs, detail = _pp._ado_rest_get_h(u, timeout)
        if not ok:
            return (False, None, detail)
        if not isinstance(j, dict) or not isinstance(j.get("value"), list):
            return (False, None, "Malformed paged ADO collection")
        if "count" in j and (type(j["count"]) is not int or j["count"] != len(j["value"])):
            return (False, None, "Inconsistent ADO page count; collection is incomplete")
        items += j["value"]
        token = hdrs.get("x-ms-continuationtoken")
        if not token:
            return (True, items, "")
        if token in seen:
            return (False, None, "Repeated ADO continuation token; collection is incomplete")
        seen.add(token)
    return (False, None, f"ADO collection exceeded {cap_pages} pages; collection is incomplete")


def _ado_rest_get_text(url, timeout):
    """GET an ADO REST url returning PLAIN TEXT (e.g. a build log). (ok, text, detail)."""
    ok_tok, token, tok_detail = _get_ado_token(timeout)
    if not ok_tok:
        return (False, None, tok_detail)
    import urllib.request
    import urllib.error
    req = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return (True, resp.read().decode("utf-8", "replace"), "")
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            _invalidate_ado_token()
        detail = f"AUTH: HTTP {e.code}" if e.code in (401, 403) else f"HTTP {e.code}"
        return (False, None, detail)
    except (urllib.error.URLError, ValueError, TimeoutError) as e:
        return (False, None, f"REST GET failed: {e}")


def _ado_rest_send(url, method, body, timeout):
    """Send a JSON REST request (POST/PATCH/PUT) to ADO with an az-minted bearer token.
    Returns (ok, json, detail). The ONE write primitive — used for test-plan creates
    where `az devops invoke` has no clean surface."""
    ok_tok, token, tok_detail = _get_ado_token(timeout)
    if not ok_tok:
        return (False, None, tok_detail)
    import urllib.error
    data = _json.dumps(body or {}).encode("utf-8")
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": (
            "application/json-patch+json"
            if "/_apis/wit/workitems/$" in url.lower()
            else "application/json"
        ),
    }
    try:
        if _use_keepalive_pool():
            pooled = _pooled_https_request(url, method, headers, data, timeout)
            if pooled is not None:
                status, raw_bytes, _ = pooled
                raw = raw_bytes.decode("utf-8", "replace")
                if 200 <= status < 300:
                    return (True, (_json.loads(raw) if raw.strip() else {}), "")
                detail = f"HTTP {status}"
                if status in (401, 403):
                    _invalidate_ado_token()
                    detail = f"AUTH: HTTP {status} (run `az login` / check access)"
                else:
                    try:
                        msg = _json.loads(raw).get("message")
                        if msg:
                            detail = f"HTTP {status}: {str(msg)[:200]}"
                    except Exception:
                        pass
                return (False, None, detail)
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return (True, (_json.loads(raw) if raw.strip() else {}), "")
    except urllib.error.HTTPError as e:
        detail = f"HTTP {e.code}"
        if e.code in (401, 403):
            _invalidate_ado_token()
            detail = f"AUTH: HTTP {e.code} (run `az login` / check access)"
        else:
            try:
                msg = _json.loads(e.read().decode("utf-8")).get("message")
                if msg:
                    detail = f"HTTP {e.code}: {str(msg)[:200]}"
            except Exception:
                pass
        return (False, None, detail)
    except (urllib.error.URLError, ValueError, TimeoutError) as e:
        return (False, None, f"REST {method} failed: {e}")


def _tag_value(tags, key):
    """Return the value of a `key=value` build tag (e.g. NextMsalVersion=8.4.2 → '8.4.2'),
    or None. Case-sensitive key match; first match wins."""
    pfx = f"{key}="
    for t in tags or []:
        if t.startswith(pfx):
            return t[len(pfx):]
    return None


def _newest_id(ids):
    """The newest build id from a list. ADO build ids increase monotonically, so the
    max numeric id is the most-recent run — this is how a re-trigger's fresh MRWP run
    wins over the failed earlier one. Returns a string, or None if empty."""
    nums = [str(i) for i in (ids or []) if str(i).isdigit()]
    if nums:
        return str(max(int(i) for i in nums))
    return (ids[0] if ids else None)

__all__ = ['RAN_RESULTS', '_ADO_RESOURCE', '_ado_rest_get', '_ado_rest_get_all', '_ado_rest_get_h', '_ado_rest_get_text', '_ado_rest_send', '_az_json', '_newest_id', '_tag_value']
