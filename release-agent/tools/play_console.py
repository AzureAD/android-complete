# Copyright (c) Microsoft Corporation. All rights reserved.
"""Read-only Google Play Console API client (Android Publisher v3 + Play Developer Reporting v1beta1).

Supports two authentication modes (neither stores secrets in the repository):
  1. Azure Key Vault remote RS256 signing (recommended — zero private key on disk):
     Reads non-secret `client_email` + `key_vault_kid` from env vars
     (`GOOGLE_PLAY_SA_EMAIL`, `GOOGLE_PLAY_KV_KEY_ID`, optional `GOOGLE_PLAY_KEY_ID`) or
     `~/.android-release-reports/play-console-config.json` (`$GOOGLE_PLAY_CONFIG_FILE`),
     and signs the Google OAuth JWT server-side inside Key Vault via `az login`.
  2. Local GCP Service Account JSON fallback (`$GOOGLE_PLAY_SA_FILE` ->
     `~/.android-release-reports/play-console-sa.json`).

Queries:
  1. Android Publisher v3 (`tracks/{track}/releases`): review & publishing lifecycle state
     (IN_REVIEW, APPROVED_NOT_PUBLISHED, NOT_APPROVED, PUBLISHED).
  2. Play Developer Reporting v1beta1 (`anrRateMetricSet:query`, `crashRateMetricSet:query`):
     normalized user-perceived ANR rate and crash rate.

Degrades gracefully when credentials are missing or Key Vault / Play Console
permissions are unavailable for the current caller.
"""
from __future__ import annotations

import base64
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from tools.coordinates import coords

DEFAULT_SA_REL_PATH = os.path.join(".android-release-reports", "play-console-sa.json")
DEFAULT_KV_CONFIG_REL_PATH = os.path.join(".android-release-reports", "play-console-config.json")
KEY_VAULT_RESOURCE = "https://vault.azure.net"
PUBLISHER_BASE = "https://androidpublisher.googleapis.com/androidpublisher/v3"
REPORTING_BASE = "https://playdeveloperreporting.googleapis.com/v1beta1"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
DEFAULT_SCOPES = (
    "https://www.googleapis.com/auth/playdeveloperreporting "
    "https://www.googleapis.com/auth/androidpublisher"
)
OSGS_TICKET_URL = "https://dev.azure.com/microsoft/OSGS/_workitems/edit/65536890"


def resolve_sa_path(explicit: str | None = None) -> str:
    """Resolve the Google Play service-account JSON file path."""
    if explicit and str(explicit).strip():
        return os.path.expanduser(str(explicit).strip())
    env_path = (os.environ.get("GOOGLE_PLAY_SA_FILE") or "").strip()
    if env_path:
        return os.path.expanduser(env_path)
    return os.path.join(os.path.expanduser("~"), DEFAULT_SA_REL_PATH)


def resolve_kv_config_path(explicit: str | None = None) -> str:
    """Resolve the non-secret Key Vault remote-signing config JSON path."""
    if explicit and str(explicit).strip():
        return os.path.expanduser(str(explicit).strip())
    env_path = (os.environ.get("GOOGLE_PLAY_CONFIG_FILE") or "").strip()
    if env_path:
        return os.path.expanduser(env_path)
    return os.path.join(os.path.expanduser("~"), DEFAULT_KV_CONFIG_REL_PATH)


def load_kv_config(config_path: str | None = None) -> tuple[str, dict[str, Any] | None, str]:
    """Load non-secret Key Vault remote-signing coordinates.

    Precedence when `config_path` is omitted:
      1. Env vars (`GOOGLE_PLAY_SA_EMAIL` + `GOOGLE_PLAY_KV_KEY_ID`, or `GOOGLE_PLAY_CONFIG_FILE`)
      2. Optional per-user file `~/.android-release-reports/play-console-config.json`
      3. Shared non-secret repo coordinates (`monitoring.play_console_kv` in `config/coordinates.yaml`)

    Returns `(status, cfg_or_none, detail)` where status is `'ok' | 'missing' | 'invalid'`.
    """
    if config_path is None:
        env_email = (os.environ.get("GOOGLE_PLAY_SA_EMAIL") or "").strip()
        env_kid = (os.environ.get("GOOGLE_PLAY_KV_KEY_ID") or "").strip()
        if env_email and env_kid:
            return (
                "ok",
                {
                    "mode": "key_vault",
                    "client_email": env_email,
                    "key_vault_kid": env_kid.rstrip("/"),
                    "private_key_id": (os.environ.get("GOOGLE_PLAY_KEY_ID") or "").strip() or None,
                    "token_uri": DEFAULT_TOKEN_URI,
                },
                "env",
            )
    explicit_env_file = bool((os.environ.get("GOOGLE_PLAY_CONFIG_FILE") or "").strip())
    path = resolve_kv_config_path(config_path)
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as exc:
            return ("invalid", None, f"Could not parse Google Play Key Vault config at {path}: {exc}")
        if not isinstance(data, dict):
            return ("invalid", None, f"Google Play Key Vault config at {path} is not a JSON object")
        email = str(data.get("client_email") or "").strip()
        kv_kid = str(data.get("key_vault_kid") or "").strip().rstrip("/")
        if not email or not kv_kid:
            return (
                "invalid",
                None,
                f"Google Play Key Vault config at {path} is missing client_email or key_vault_kid",
            )
        return (
            "ok",
            {
                "mode": "key_vault",
                "client_email": email,
                "key_vault_kid": kv_kid,
                "private_key_id": str(data.get("private_key_id") or "").strip() or None,
                "token_uri": str(data.get("token_uri") or DEFAULT_TOKEN_URI).strip(),
            },
            path,
        )
    if config_path is not None or explicit_env_file:
        return ("missing", None, f"Google Play Key Vault config not found at {path}")

    # Fall back to shared non-secret coordinates in `config/coordinates.yaml`.
    try:
        mon = coords.monitoring()
    except KeyError:
        mon = {}
    kv_coords = mon.get("play_console_kv") if isinstance(mon, dict) else None
    if isinstance(kv_coords, dict):
        email = str(kv_coords.get("client_email") or "").strip()
        kv_kid = str(kv_coords.get("key_vault_kid") or "").strip().rstrip("/")
        if email and kv_kid:
            return (
                "ok",
                {
                    "mode": "key_vault",
                    "client_email": email,
                    "key_vault_kid": kv_kid,
                    "private_key_id": str(kv_coords.get("private_key_id") or "").strip() or None,
                    "token_uri": str(kv_coords.get("token_uri") or DEFAULT_TOKEN_URI).strip(),
                },
                "coordinates.yaml",
            )
    return ("missing", None, f"Google Play Key Vault config not found at {path}")


def load_service_account(sa_path: str | None = None) -> tuple[str, dict[str, Any] | None, str]:
    """Load and validate a GCP service account JSON file without echoing private keys.

    Returns `(status, sa_dict_or_none, detail)` where status is `'ok' | 'missing' | 'invalid'`.
    """
    path = resolve_sa_path(sa_path)
    if not os.path.isfile(path):
        return (
            "missing",
            None,
            f"Google Play SA key not found at {path} (tracking OSGS #65536890)",
        )
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        return ("invalid", None, f"Could not parse Google Play SA JSON at {path}: {exc}")
    if not isinstance(data, dict):
        return ("invalid", None, f"Google Play SA JSON at {path} is not a JSON object")
    email = str(data.get("client_email") or "").strip()
    private_key = str(data.get("private_key") or "").strip()
    if not email or not private_key:
        return (
            "invalid",
            None,
            f"Google Play SA JSON at {path} is missing client_email or private_key",
        )
    return ("ok", data, path)


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _sign_rs256(signing_input: bytes, private_key_pem: str) -> str:
    """Sign `signing_input` using RSASSA-PKCS1-v1_5 + SHA-256.

    Uses Python's `cryptography` package when installed, otherwise delegates the
    in-memory RSA sign to Node's built-in `crypto` module (zero extra pip deps).
    """
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding

        key = serialization.load_pem_private_key(private_key_pem.encode("utf-8"), password=None)
        signature = key.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        return _b64url(signature)
    except ImportError:
        pass

    node = shutil.which("node")
    if not node:
        raise RuntimeError(
            "Cannot sign Google Play OAuth JWT: neither Python 'cryptography' nor 'node' is available."
        )
    script = (
        "const crypto=require('crypto');"
        "let s='';process.stdin.on('data',c=>s+=c);process.stdin.on('end',()=>{"
        "const p=JSON.parse(s);"
        "const sig=crypto.createSign('RSA-SHA256').update(p.input).sign(p.key,'base64url');"
        "process.stdout.write(sig);});"
    )
    payload = json.dumps({"input": signing_input.decode("ascii"), "key": private_key_pem})
    out = subprocess.run(
        [node, "-e", script],
        input=payload,
        capture_output=True,
        text=True,
        timeout=15,
        encoding="utf-8",
    )
    if out.returncode != 0 or not out.stdout.strip():
        err = (out.stderr or "").strip().splitlines()
        raise RuntimeError(f"Node RS256 signing failed: {(err[-1] if err else 'unknown error')[:160]}")
    return out.stdout.strip()


def _http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: int = 30,
) -> tuple[int, Any, str]:
    req = urllib.request.Request(url, data=body, headers=headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return (resp.status, json.loads(raw) if raw.strip() else {}, "")
    except urllib.error.HTTPError as exc:
        raw = ""
        try:
            raw = exc.read().decode("utf-8", "replace")
        except Exception:
            pass
        parsed = None
        if raw.strip():
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = None
        return (exc.code, parsed, f"HTTP {exc.code}")
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return (0, None, f"Network error: {exc}")


def _az_kv_token(timeout: int = 20) -> str:
    az = shutil.which("az")
    if not az:
        raise RuntimeError("az CLI not found (required for Azure Key Vault remote signing)")
    out = subprocess.run(
        [az, "account", "get-access-token", "--resource", KEY_VAULT_RESOURCE, "--query", "accessToken", "-o", "tsv"],
        capture_output=True,
        text=True,
        timeout=timeout,
        encoding="utf-8",
    )
    tok = (out.stdout or "").strip()
    if out.returncode != 0 or not tok:
        raise RuntimeError("AUTH: could not acquire Azure Key Vault token (run `az login`)")
    return tok


def _sign_rs256_key_vault(
    signing_input: bytes,
    key_vault_kid: str,
    *,
    timeout: int = 20,
    http_fn: Callable[..., tuple[int, Any, str]] = _http_json,
    kv_token_fn: Callable[[], str] = _az_kv_token,
) -> str:
    """Sign `signing_input` remotely inside Azure Key Vault without exporting the private key."""
    digest = hashlib.sha256(signing_input).digest()
    kv_tok = kv_token_fn()
    url = f"{key_vault_kid.rstrip('/')}/sign?api-version=7.4"
    code, body, detail = http_fn(
        url,
        method="POST",
        headers={
            "Authorization": f"Bearer {kv_tok}",
            "Content-Type": "application/json",
        },
        body=json.dumps({"alg": "RS256", "value": _b64url(digest)}).encode("utf-8"),
        timeout=timeout,
    )
    if code == 200 and isinstance(body, dict) and body.get("value"):
        return str(body["value"])
    if code in (0, 401, 403):
        raise RuntimeError(
            f"Key Vault remote RS256 sign failed ({detail}) — ensure you are connected to MSFT VPN "
            f"and signed in via `az login`"
        )
    raise RuntimeError(f"Key Vault remote RS256 sign failed ({detail})")


def mint_access_token(
    sa: dict[str, Any],
    *,
    scopes: str = DEFAULT_SCOPES,
    timeout: int = 20,
    http_fn: Callable[..., tuple[int, Any, str]] = _http_json,
    signer: Callable[[bytes, str], str] | None = None,
    kv_token_fn: Callable[[], str] = _az_kv_token,
) -> tuple[bool, str | None, str]:
    """Exchange a GCP service account (Key Vault remote-sign or local key) for an OAuth2 bearer token."""
    now = int(time.time())
    token_uri = str(sa.get("token_uri") or DEFAULT_TOKEN_URI).strip()
    header_obj: dict[str, Any] = {"alg": "RS256", "typ": "JWT"}
    if sa.get("private_key_id"):
        header_obj["kid"] = str(sa["private_key_id"]).strip()
    hdr = _b64url(json.dumps(header_obj, separators=(",", ":")).encode("ascii"))
    clm = _b64url(
        json.dumps(
            {
                "iss": sa["client_email"],
                "scope": scopes,
                "aud": token_uri,
                "iat": now,
                "exp": now + 3600,
            },
            separators=(",", ":"),
        ).encode("ascii")
    )
    signing_input = f"{hdr}.{clm}".encode("ascii")
    try:
        if sa.get("mode") == "key_vault" or sa.get("key_vault_kid"):
            sig = _sign_rs256_key_vault(
                signing_input,
                str(sa["key_vault_kid"]),
                timeout=timeout,
                http_fn=http_fn,
                kv_token_fn=kv_token_fn,
            )
        else:
            sig = (signer or _sign_rs256)(signing_input, sa["private_key"])
    except Exception as exc:  # noqa: BLE001
        return (False, None, str(exc))
    assertion = f"{hdr}.{clm}.{sig}"
    form = urllib.parse.urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        }
    ).encode("utf-8")
    code, body, detail = http_fn(
        token_uri,
        method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        body=form,
        timeout=timeout,
    )
    if code == 200 and isinstance(body, dict) and body.get("access_token"):
        return (True, str(body["access_token"]), "")
    err_desc = ""
    if isinstance(body, dict):
        err_desc = str(body.get("error_description") or body.get("error") or "").strip()
    return (False, None, f"OAuth token exchange failed ({detail}{': ' + err_desc if err_desc else ''})")


def _decimal_to_pct(value: Any) -> float | None:
    """Convert Google's `google.type.Decimal` ({'value': '0.0021'}) to percentage (0.21)."""
    if isinstance(value, dict):
        value = value.get("value")
    if value is None or value == "":
        return None
    try:
        return round(float(value) * 100.0, 3)
    except (TypeError, ValueError):
        return None


def _match_release_summary(releases: list[dict[str, Any]], version_name: str | None) -> dict[str, Any] | None:
    if not releases:
        return None
    if version_name:
        needle = str(version_name).strip()
        for rel in releases:
            if needle and needle in str(rel.get("releaseName") or ""):
                return rel
    return releases[0]


def fetch_track_release_status(
    package_name: str,
    track: str,
    access_token: str,
    *,
    version_name: str | None = None,
    timeout: int = 30,
    http_fn: Callable[..., tuple[int, Any, str]] = _http_json,
) -> tuple[int, dict[str, Any] | None, str]:
    """Query `androidpublisher/v3` for active release review/publishing state on `track`."""
    pkg = urllib.parse.quote(package_name, safe="")
    trk = urllib.parse.quote(track, safe="")
    url = f"{PUBLISHER_BASE}/applications/{pkg}/tracks/{trk}/releases"
    code, body, detail = http_fn(
        url, method="GET", headers={"Authorization": f"Bearer {access_token}"}, timeout=timeout
    )
    if code != 200 or not isinstance(body, dict):
        return (code, None, detail)
    releases = [r for r in (body.get("releases") or []) if isinstance(r, dict)]
    matched = _match_release_summary(releases, version_name)
    if not matched:
        return (200, {"track": track, "lifecycle_state": None, "release_name": None, "version_codes": []}, "")
    codes = [
        int(art["versionCode"])
        for art in (matched.get("activeArtifacts") or [])
        if isinstance(art, dict) and art.get("versionCode") is not None
    ]
    return (
        200,
        {
            "track": matched.get("track") or track,
            "release_name": matched.get("releaseName"),
            "lifecycle_state": matched.get("releaseLifecycleState"),
            "version_codes": codes,
        },
        "",
    )


_FRESHNESS_DATE_RE = re.compile(r"freshness\s+(\d{4})-(\d{2})-(\d{2})\b")


def _play_reporting_today() -> date:
    """Google Play Developer Reporting evaluates `DAILY` freshness in `America/Los_Angeles`.

    Using UTC directly causes `HTTP 400 INVALID_ARGUMENT` after midnight UTC (4 PM PT)
    because `timeline_spec.end_date` exceeds Google's Pacific freshness boundary.
    """
    try:
        tz = ZoneInfo("America/Los_Angeles")
    except ZoneInfoNotFoundError:
        tz = timezone(timedelta(hours=-8))
    return datetime.now(tz).date()


def _parse_freshness_cap(err_body: Any) -> date | None:
    if not isinstance(err_body, dict):
        return None
    err = err_body.get("error")
    msg = str((err.get("message") if isinstance(err, dict) else None) or "")
    m = _FRESHNESS_DATE_RE.search(msg)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def fetch_vitals_rates(
    package_name: str,
    access_token: str,
    *,
    version_codes: list[int] | None = None,
    days: int = 7,
    today_utc: date | None = None,
    timeout: int = 30,
    http_fn: Callable[..., tuple[int, Any, str]] = _http_json,
) -> tuple[int, dict[str, Any] | None, str]:
    """Query `playdeveloperreporting/v1beta1` for user-perceived ANR & crash rates."""
    pkg = urllib.parse.quote(package_name, safe="")
    end_d = today_utc or _play_reporting_today()
    span_days = max(1, int(days))
    flt = ""
    if version_codes:
        flt = " OR ".join(f"versionCode = {int(vc)}" for vc in version_codes[:8])

    def _timeline_for(target_end: date) -> dict[str, Any]:
        start_d = target_end - timedelta(days=span_days)
        return {
            "aggregationPeriod": "DAILY",
            "startTime": {"year": start_d.year, "month": start_d.month, "day": start_d.day},
            "endTime": {"year": target_end.year, "month": target_end.month, "day": target_end.day},
        }

    def _query_metric(
        metric_set: str, metrics: list[str], target_end: date
    ) -> tuple[int, dict[str, Any] | None, str]:
        payload: dict[str, Any] = {"timelineSpec": _timeline_for(target_end), "metrics": metrics}
        if flt:
            payload["filter"] = flt
        url = f"{REPORTING_BASE}/apps/{pkg}/{metric_set}:query"
        return http_fn(
            url,
            method="POST",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
            body=json.dumps(payload).encode("utf-8"),
            timeout=timeout,
        )

    anr_code, anr_body, anr_detail = _query_metric(
        "anrRateMetricSet", ["anrRate", "userPerceivedAnrRate", "distinctUsers"], end_d
    )
    if anr_code == 400 and today_utc is None:
        # Early in the Pacific day before Google's daily rollup advances, `latestEndTime`
        # can still lag behind `_play_reporting_today()` by ~1 day; clamp to Google's
        # reported freshness date (or `end_d - 1 day`) and retry once.
        capped = _parse_freshness_cap(anr_body) or (end_d - timedelta(days=1))
        if capped < end_d:
            end_d = capped
            anr_code, anr_body, anr_detail = _query_metric(
                "anrRateMetricSet", ["anrRate", "userPerceivedAnrRate", "distinctUsers"], end_d
            )
    if anr_code != 200 or not isinstance(anr_body, dict):
        return (anr_code, None, anr_detail)

    crash_code, crash_body, _ = _query_metric(
        "crashRateMetricSet", ["crashRate", "userPerceivedCrashRate"], end_d
    )

    def _latest_metrics(resp: dict[str, Any] | None) -> dict[str, Any]:
        rows = (resp or {}).get("rows") or []
        if not rows:
            return {}
        last = rows[-1] if isinstance(rows[-1], dict) else {}
        out: dict[str, Any] = {}
        for m in last.get("metrics") or []:
            if isinstance(m, dict) and m.get("metric"):
                out[m["metric"]] = m.get("decimalValue")
        return out

    anr_latest = _latest_metrics(anr_body)
    crash_latest = _latest_metrics(crash_body if crash_code == 200 else None)
    return (
        200,
        {
            "anr_rate_pct": _decimal_to_pct(anr_latest.get("anrRate")),
            "user_perceived_anr_rate_pct": _decimal_to_pct(anr_latest.get("userPerceivedAnrRate")),
            "crash_rate_pct": _decimal_to_pct(crash_latest.get("crashRate")),
            "user_perceived_crash_rate_pct": _decimal_to_pct(crash_latest.get("userPerceivedCrashRate")),
            "version_codes": list(version_codes or ()),
        },
        "",
    )


def collect_play_signals(
    track: str,
    *,
    package_name: str | None = None,
    version_name: str | None = None,
    sa_path: str | None = None,
    kv_config_path: str | None = None,
    timeout: int = 30,
    http_fn: Callable[..., tuple[int, Any, str]] = _http_json,
    signer: Callable[[bytes, str], str] | None = None,
    kv_token_fn: Callable[[], str] = _az_kv_token,
) -> dict[str, Any]:
    """Best-effort read-only Google Play Console signal bundle for Phase-6 `bake_*` steps.

    Prefers Azure Key Vault remote signing (`play-console-config.json` / env vars) when
    configured and `sa_path` is not explicitly forced; falls back to local `play-console-sa.json`.

    Returns a structured dict with `status` in:
      - `ok`                 : live Play APIs returned data
      - `not_configured`     : neither Key Vault config nor local SA key is present
      - `permission_pending` : token minted, but Play Console returned 403 (OSGS #65536890 pending)
      - `error`              : invalid config/key or transient network error
    """
    pkg = package_name or coords.monitoring("package_name")
    cred_status, sa, detail = ("missing", None, "")
    if sa_path is None:
        cred_status, sa, detail = load_kv_config(kv_config_path)
    if cred_status == "missing":
        cred_status, sa, detail = load_service_account(sa_path)
    if cred_status == "missing":
        return {
            "status": "not_configured",
            "track": track,
            "detail": detail,
            "ticket_url": OSGS_TICKET_URL,
        }
    if cred_status != "ok" or sa is None:
        return {"status": "error", "track": track, "detail": detail}

    ok_tok, token, tok_detail = mint_access_token(
        sa, timeout=timeout, http_fn=http_fn, signer=signer, kv_token_fn=kv_token_fn
    )
    if not ok_tok or not token:
        return {"status": "error", "track": track, "detail": tok_detail}

    t_code, t_data, t_detail = fetch_track_release_status(
        pkg, track, token, version_name=version_name, timeout=timeout, http_fn=http_fn
    )
    if t_code == 403:
        return {
            "status": "permission_pending",
            "track": track,
            "detail": f"Play Console API returned 403 PERMISSION_DENIED (awaiting OSGS #65536890 invite)",
            "ticket_url": OSGS_TICKET_URL,
        }

    v_codes = (t_data or {}).get("version_codes") or None
    v_code, v_data, v_detail = fetch_vitals_rates(
        pkg, token, version_codes=v_codes, timeout=timeout, http_fn=http_fn
    )
    if v_code == 403 and t_code != 200:
        return {
            "status": "permission_pending",
            "track": track,
            "detail": f"Play Developer Reporting API returned 403 PERMISSION_DENIED (awaiting OSGS #65536890)",
            "ticket_url": OSGS_TICKET_URL,
        }
    if t_code != 200 and v_code != 200:
        return {
            "status": "error",
            "track": track,
            "detail": f"Publisher API ({t_detail}); Reporting API ({v_detail})",
        }

    return {
        "status": "ok",
        "track": track,
        "release_name": (t_data or {}).get("release_name"),
        "lifecycle_state": (t_data or {}).get("lifecycle_state"),
        "version_codes": v_codes or [],
        "anr_rate_pct": (v_data or {}).get("anr_rate_pct"),
        "user_perceived_anr_rate_pct": (v_data or {}).get("user_perceived_anr_rate_pct"),
        "crash_rate_pct": (v_data or {}).get("crash_rate_pct"),
        "user_perceived_crash_rate_pct": (v_data or {}).get("user_perceived_crash_rate_pct"),
        "vitals_status": "ok" if v_code == 200 else ("permission_pending" if v_code == 403 else v_detail),
    }
