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


_TRANSIENT_HTTP_CODES = frozenset({429, 500, 502, 503, 504})


def _http_json(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: int = 30,
    retries: int = 2,
    backoff_sec: float = 0.75,
) -> tuple[int, Any, str]:
    max_attempts = max(1, 1 + int(retries))
    last: tuple[int, Any, str] = (0, None, "Network error: no attempts")
    for attempt in range(max_attempts):
        retry_after_sec: float | None = None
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
            if getattr(exc, "headers", None):
                ra_hdr = exc.headers.get("Retry-After")
                if ra_hdr is not None:
                    try:
                        val_ra = float(str(ra_hdr).strip())
                        if val_ra >= 0:
                            retry_after_sec = min(30.0, val_ra)
                    except ValueError:
                        pass
            parsed = None
            if raw.strip():
                try:
                    parsed = json.loads(raw)
                except ValueError:
                    parsed = None
            last = (exc.code, parsed, f"HTTP {exc.code}")
            if exc.code not in _TRANSIENT_HTTP_CODES or attempt + 1 >= max_attempts:
                return last
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last = (0, None, f"Network error: {exc}")
            if attempt + 1 >= max_attempts:
                return last
        delay = backoff_sec * (2 ** attempt) if backoff_sec > 0 else 0.0
        if retry_after_sec is not None:
            delay = max(delay, retry_after_sec)
        if delay > 0:
            time.sleep(delay)
    return last


def _az_kv_token(timeout: int = 45) -> str:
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
    timeout: int = 45,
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
    timeout: int = 45,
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


def _decimal_to_num(value: Any) -> float | None:
    """Convert Google's `google.type.Decimal` ({'value': '1234'}) to float."""
    if isinstance(value, dict):
        value = value.get("value")
    if value is None or value == "":
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _classify_play_error(detail: str) -> str:
    low = str(detail or "").lower()
    if any(tok in low for tok in ("vpn", "key vault", "az login", "auth:", "http 401", "http 403")):
        return "vpn_or_auth"
    if any(tok in low for tok in ("network", "timed out", "timeout", "urlopen", "dns")):
        return "network"
    return "config"


def _match_release_summary(releases: list[dict[str, Any]], version_name: str | None) -> dict[str, Any] | None:
    if not releases:
        return None
    if version_name:
        needle = str(version_name).strip()
        if needle:
            for rel in releases:
                if needle in str(rel.get("releaseName") or ""):
                    return rel
            return None
    return releases[0]


def _extract_version_codes(release_obj: dict[str, Any] | None) -> list[int]:
    if not isinstance(release_obj, dict):
        return []
    return [
        int(art["versionCode"])
        for art in (release_obj.get("activeArtifacts") or [])
        if isinstance(art, dict) and art.get("versionCode") is not None
    ]


def fetch_track_release_status(
    package_name: str,
    track: str,
    access_token: str,
    *,
    version_name: str | None = None,
    baseline_version_name: str | None = None,
    timeout: int = 60,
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
        return (
            200,
            {
                "track": track,
                "lifecycle_state": None,
                "release_name": None,
                "version_codes": [],
                "user_fraction_pct": None,
                "baseline_release_name": None,
                "baseline_version_codes": [],
                "version_matched": not bool(str(version_name or "").strip()),
                "available_releases": [
                    str(r.get("releaseName") or "") for r in releases[:5] if r.get("releaseName")
                ],
            },
            "",
        )
    codes = _extract_version_codes(matched)
    base_rel = None
    if baseline_version_name:
        needle = str(baseline_version_name).strip()
        for rel in releases:
            if rel is not matched and needle and needle in str(rel.get("releaseName") or ""):
                base_rel = rel
                break
    if base_rel is None:
        for rel in releases:
            if rel is not matched and _extract_version_codes(rel):
                base_rel = rel
                break
    user_frac = matched.get("userFraction")
    try:
        user_frac_val = round(float(user_frac) * 100.0, 2) if user_frac is not None else None
    except (TypeError, ValueError):
        user_frac_val = None
    return (
        200,
        {
            "track": matched.get("track") or track,
            "release_name": matched.get("releaseName"),
            "lifecycle_state": matched.get("releaseLifecycleState"),
            "version_codes": codes,
            "user_fraction_pct": user_frac_val,
            "baseline_release_name": base_rel.get("releaseName") if isinstance(base_rel, dict) else None,
            "baseline_version_codes": _extract_version_codes(base_rel),
            "version_matched": True,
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
    include_startup_rendering: bool = False,
    timeout: int = 60,
    http_fn: Callable[..., tuple[int, Any, str]] = _http_json,
) -> tuple[int, dict[str, Any] | None, str]:
    """Query `playdeveloperreporting/v1beta1` for user-perceived ANR & crash rates (plus optional startup/rendering)."""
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

    crash_code, crash_body, crash_detail = _query_metric(
        "crashRateMetricSet", ["crashRate", "userPerceivedCrashRate"], end_d
    )
    if crash_code != 200 or not isinstance(crash_body, dict):
        return (crash_code, None, f"crashRateMetricSet failed ({crash_detail or f'HTTP {crash_code}'})")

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
    distinct_users_raw = _decimal_to_num(anr_latest.get("distinctUsers"))
    result: dict[str, Any] = {
        "anr_rate_pct": _decimal_to_pct(anr_latest.get("anrRate")),
        "user_perceived_anr_rate_pct": _decimal_to_pct(anr_latest.get("userPerceivedAnrRate")),
        "crash_rate_pct": _decimal_to_pct(crash_latest.get("crashRate")),
        "user_perceived_crash_rate_pct": _decimal_to_pct(crash_latest.get("userPerceivedCrashRate")),
        "distinct_users": int(distinct_users_raw) if distinct_users_raw is not None else None,
        "freshness_end_date": end_d.isoformat(),
        "version_codes": list(version_codes or ()),
    }
    if include_startup_rendering:
        ss_code, ss_body, _ = _query_metric("slowStartRateMetricSet", ["slowStartRate"], end_d)
        sr_code, sr_body, _ = _query_metric(
            "slowRenderingRateMetricSet", ["slowRenderingRate20Fps", "slowRenderingRate30Fps"], end_d
        )
        ss_latest = _latest_metrics(ss_body if ss_code == 200 else None)
        sr_latest = _latest_metrics(sr_body if sr_code == 200 else None)
        result["slow_start_rate_pct"] = _decimal_to_pct(ss_latest.get("slowStartRate"))
        result["slow_rendering_20fps_pct"] = _decimal_to_pct(sr_latest.get("slowRenderingRate20Fps"))
        result["slow_rendering_30fps_pct"] = _decimal_to_pct(sr_latest.get("slowRenderingRate30Fps"))
    return (200, result, "")


def _parse_error_issue_rows(
    body: dict[str, Any],
    itype: str,
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []
    for raw in body.get("errorIssues") or ():
        if not isinstance(raw, dict):
            continue
        first_vc_raw = ((raw.get("firstAppVersion") or {}).get("versionCode"))
        last_vc_raw = ((raw.get("lastAppVersion") or {}).get("versionCode"))
        try:
            first_vc = int(first_vc_raw) if first_vc_raw is not None else None
        except (TypeError, ValueError):
            first_vc = None
        try:
            last_vc = int(last_vc_raw) if last_vc_raw is not None else None
        except (TypeError, ValueError):
            last_vc = None
        try:
            d_users = int(raw.get("distinctUsers") or 0)
        except (TypeError, ValueError):
            d_users = 0
        try:
            reports = int(raw.get("errorReportCount") or 0)
        except (TypeError, ValueError):
            reports = 0
        issues.append({
            "type": str(raw.get("type") or itype),
            "cause": str(raw.get("cause") or "")[:180],
            "location": str(raw.get("location") or "")[:180],
            "distinct_users": d_users,
            "error_report_count": reports,
            "first_version_code": first_vc,
            "last_version_code": last_vc,
            "is_new_in_version": False,
            "issue_uri": str(raw.get("issueUri") or ""),
        })
    return issues


def fetch_error_issues(
    package_name: str,
    access_token: str,
    *,
    issue_type: str = "ANR",
    version_codes: list[int] | None = None,
    baseline_version_codes: list[int] | None = None,
    days: int | None = None,
    end_date: date | None = None,
    top: int = 8,
    timeout: int = 60,
    http_fn: Callable[..., tuple[int, Any, str]] = _http_json,
) -> tuple[int, list[dict[str, Any]], str]:
    """Query `playdeveloperreporting/v1beta1` `errorIssues:search` for top ANR or CRASH clusters.

    When `days` is supplied, scopes the target-version search to that trailing day window
    (ending on `end_date` or Play reporting today) so `distinct_users` matches the rollout
    bake window instead of accumulating 30-day rolling counts; falls back without `interval`
    if Google returns HTTP 400.

    Because Google Play scopes `firstAppVersion` to the query's `versionCode` filter,
    when `version_codes` is provided we cross-reference against an unfiltered historical
    query (no interval) and optional `baseline_version_codes` to recover each cluster's
    true historical `first_version_code` and avoid falsely flagging perennial issues as `NEW`.
    """
    pkg = urllib.parse.quote(package_name, safe="")
    itype = str(issue_type or "ANR").upper()
    vc_set = {int(vc) for vc in (version_codes or ())}

    interval_params: dict[str, str] = {}
    if days is not None and int(days) > 0:
        end_d = end_date or _play_reporting_today()
        start_d = end_d - timedelta(days=max(1, int(days)))
        interval_params = {
            "interval.startTime.year": str(start_d.year),
            "interval.startTime.month": str(start_d.month),
            "interval.startTime.day": str(start_d.day),
            "interval.endTime.year": str(end_d.year),
            "interval.endTime.month": str(end_d.month),
            "interval.endTime.day": str(end_d.day),
        }

    def _search(
        filter_expr: str, page_size: int, *, use_interval: bool = False
    ) -> tuple[int, list[dict[str, Any]], str]:
        params = {
            "filter": filter_expr,
            "orderBy": "distinctUsers desc",
            "pageSize": str(min(100, max(1, int(page_size)))),
        }
        if use_interval and interval_params:
            params.update(interval_params)
        qs = urllib.parse.urlencode(params)
        url = f"{REPORTING_BASE}/apps/{pkg}/errorIssues:search?{qs}"
        c, b, d = http_fn(
            url, method="GET", headers={"Authorization": f"Bearer {access_token}"}, timeout=timeout
        )
        if c == 400 and use_interval and interval_params:
            # Retry once without interval if Google's errorIssues freshness lags end_date.
            return _search(filter_expr, page_size, use_interval=False)
        if c != 200 or not isinstance(b, dict):
            return (c, [], d)
        return (200, _parse_error_issue_rows(b, itype), "")

    filters = [f"errorIssueType = {itype}"]
    if vc_set:
        vc_expr = " OR ".join(f"versionCode = {vc}" for vc in sorted(vc_set)[:8])
        filters.append(f"({vc_expr})")
    code, issues, detail = _search(
        " AND ".join(filters), min(50, max(1, int(top))), use_interval=bool(interval_params)
    )
    if code != 200:
        return (code, [], detail)

    if vc_set and issues:
        # 1) Unfiltered query exposes true historical `firstAppVersion` across all versions.
        hist_by_uri: dict[str, int] = {}
        hist_by_sig: dict[tuple[str, str], int] = {}
        u_code, u_issues, _ = _search(f"errorIssueType = {itype}", 100)
        if u_code == 200:
            for ui in u_issues:
                fvc = ui.get("first_version_code")
                if fvc is None:
                    continue
                if ui.get("issue_uri"):
                    hist_by_uri[ui["issue_uri"]] = fvc
                sig = (ui.get("cause") or "", ui.get("location") or "")
                if sig != ("", "") and (sig not in hist_by_sig or fvc < hist_by_sig[sig]):
                    hist_by_sig[sig] = fvc

        # 2) Optional baseline-version query catches lower-volume pre-existing issues outside top 100.
        base_uris: set[str] = set()
        base_sigs: set[tuple[str, str]] = set()
        bvc_set = {int(vc) for vc in (baseline_version_codes or ())} - vc_set
        if bvc_set:
            bvc_expr = " OR ".join(f"versionCode = {vc}" for vc in sorted(bvc_set)[:8])
            b_code, b_issues, _ = _search(f"errorIssueType = {itype} AND ({bvc_expr})", 100)
            if b_code == 200:
                for bi in b_issues:
                    if bi.get("issue_uri"):
                        base_uris.add(bi["issue_uri"])
                    sig = (bi.get("cause") or "", bi.get("location") or "")
                    if sig != ("", ""):
                        base_sigs.add(sig)

        min_cur_vc = min(vc_set)
        for iss in issues:
            uri = iss.get("issue_uri") or ""
            sig = (iss.get("cause") or "", iss.get("location") or "")
            true_first = hist_by_uri.get(uri)
            if true_first is None:
                true_first = hist_by_sig.get(sig)
            if true_first is not None:
                iss["first_version_code"] = true_first
                iss["is_new_in_version"] = bool(true_first in vc_set)
            elif uri in base_uris or sig in base_sigs:
                iss["is_new_in_version"] = False
            else:
                fvc = iss.get("first_version_code")
                iss["is_new_in_version"] = bool(fvc is not None and fvc in vc_set and fvc >= min_cur_vc)
    return (200, issues, "")


def fetch_recent_reviews(
    package_name: str,
    access_token: str,
    *,
    version_codes: list[int] | None = None,
    max_results: int = 25,
    timeout: int = 45,
    http_fn: Callable[..., tuple[int, Any, str]] = _http_json,
) -> dict[str, Any]:
    """Best-effort query of `androidpublisher/v3/reviews` for recent 1-2 star feedback."""
    pkg = urllib.parse.quote(package_name, safe="")
    qs = urllib.parse.urlencode({"maxResults": str(min(100, max(1, int(max_results))))})
    url = f"{PUBLISHER_BASE}/applications/{pkg}/reviews?{qs}"
    code, body, detail = http_fn(
        url, method="GET", headers={"Authorization": f"Bearer {access_token}"}, timeout=timeout
    )
    if code != 200 or not isinstance(body, dict):
        return {"status": "unavailable", "detail": detail or f"HTTP {code}"}

    vc_set = {int(vc) for vc in (version_codes or ())}
    reviews_raw = [r for r in (body.get("reviews") or ()) if isinstance(r, dict)]
    matched_ratings: list[int] = []
    all_ratings: list[int] = []
    low_star_samples: list[dict[str, Any]] = []
    for rev in reviews_raw:
        comments = rev.get("comments") or []
        user_comment = next(
            (c.get("userComment") for c in comments if isinstance(c, dict) and isinstance(c.get("userComment"), dict)),
            None,
        )
        if not user_comment:
            continue
        try:
            rating = int(user_comment.get("starRating") or 0)
        except (TypeError, ValueError):
            rating = 0
        try:
            vc = int(user_comment.get("appVersionCode")) if user_comment.get("appVersionCode") is not None else None
        except (TypeError, ValueError):
            vc = None
        if rating > 0:
            all_ratings.append(rating)
        in_ver = bool(vc_set and vc in vc_set)
        if in_ver and rating > 0:
            matched_ratings.append(rating)
        if rating in (1, 2) and (in_ver or not vc_set):
            if len(low_star_samples) < 5:
                low_star_samples.append({
                    "rating": rating,
                    "text": str(user_comment.get("text") or "").strip()[:240],
                    "version_code": vc,
                    "version_name": str(user_comment.get("appVersionName") or ""),
                    "os_version": user_comment.get("androidOsVersion"),
                    "device": str(user_comment.get("device") or ""),
                })
    ratings_for_avg = matched_ratings if matched_ratings else all_ratings
    avg_rating = round(sum(ratings_for_avg) / len(ratings_for_avg), 2) if ratings_for_avg else None
    low_count = sum(1 for r in (matched_ratings if vc_set else all_ratings) if r <= 2)
    return {
        "status": "ok",
        "total_sampled": len(all_ratings),
        "version_matched": len(matched_ratings),
        "low_star_count": low_count,
        "avg_rating": avg_rating,
        "low_star_samples": low_star_samples,
    }


def collect_play_signals(
    track: str,
    *,
    package_name: str | None = None,
    version_name: str | None = None,
    baseline_version_name: str | None = None,
    sa_path: str | None = None,
    kv_config_path: str | None = None,
    include_extended: bool = True,
    top_issues: int | None = None,
    timeout: int = 60,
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
      - `error`              : invalid config/key, off-VPN Key Vault 401/403, or transient network error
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
            "error_kind": "config",
            "track": track,
            "detail": detail,
            "ticket_url": OSGS_TICKET_URL,
        }
    if cred_status != "ok" or sa is None:
        return {"status": "error", "error_kind": "config", "track": track, "detail": detail}

    ok_tok, token, tok_detail = mint_access_token(
        sa, timeout=timeout, http_fn=http_fn, signer=signer, kv_token_fn=kv_token_fn
    )
    if not ok_tok or not token:
        return {
            "status": "error",
            "error_kind": _classify_play_error(tok_detail),
            "track": track,
            "detail": tok_detail,
        }

    t_code, t_data, t_detail = fetch_track_release_status(
        pkg,
        track,
        token,
        version_name=version_name,
        baseline_version_name=baseline_version_name,
        timeout=timeout,
        http_fn=http_fn,
    )
    if t_code == 403:
        return {
            "status": "permission_pending",
            "error_kind": "vpn_or_auth",
            "track": track,
            "detail": "Play Console API returned 403 PERMISSION_DENIED (awaiting OSGS #65536890 invite)",
            "ticket_url": OSGS_TICKET_URL,
        }

    if t_code == 200 and isinstance(t_data, dict) and t_data.get("version_matched") is False:
        avail = ", ".join(t_data.get("available_releases") or ()) or "none"
        return {
            "status": "version_not_found",
            "error_kind": "track_mismatch",
            "track": track,
            "version_matched": False,
            "available_releases": list(t_data.get("available_releases") or ()),
            "detail": (
                f"Release '{version_name}' was not found on Google Play '{track}' track "
                f"(visible releases: {avail}). Refusing to monitor a prior release as a substitute."
            ),
        }

    v_codes = (t_data or {}).get("version_codes") or None
    v_code, v_data, v_detail = fetch_vitals_rates(
        pkg,
        token,
        version_codes=v_codes,
        include_startup_rendering=include_extended,
        timeout=timeout,
        http_fn=http_fn,
    )
    if v_code == 403 and t_code != 200:
        return {
            "status": "permission_pending",
            "error_kind": "vpn_or_auth",
            "track": track,
            "detail": "Play Developer Reporting API returned 403 PERMISSION_DENIED (awaiting OSGS #65536890)",
            "ticket_url": OSGS_TICKET_URL,
        }
    if t_code != 200 and v_code != 200:
        err_msg = f"Publisher API ({t_detail}); Reporting API ({v_detail})"
        return {
            "status": "error",
            "error_kind": _classify_play_error(err_msg),
            "track": track,
            "detail": err_msg,
        }

    out: dict[str, Any] = {
        "status": "ok",
        "track": track,
        "track_status": "ok" if t_code == 200 else (t_detail or f"HTTP {t_code}"),
        "version_matched": bool((t_data or {}).get("version_matched", True)),
        "release_name": (t_data or {}).get("release_name"),
        "lifecycle_state": (t_data or {}).get("lifecycle_state"),
        "user_fraction_pct": (t_data or {}).get("user_fraction_pct"),
        "version_codes": v_codes or [],
        "distinct_users": (v_data or {}).get("distinct_users"),
        "freshness_end_date": (v_data or {}).get("freshness_end_date"),
        "anr_rate_pct": (v_data or {}).get("anr_rate_pct"),
        "user_perceived_anr_rate_pct": (v_data or {}).get("user_perceived_anr_rate_pct"),
        "crash_rate_pct": (v_data or {}).get("crash_rate_pct"),
        "user_perceived_crash_rate_pct": (v_data or {}).get("user_perceived_crash_rate_pct"),
        "slow_start_rate_pct": (v_data or {}).get("slow_start_rate_pct"),
        "slow_rendering_20fps_pct": (v_data or {}).get("slow_rendering_20fps_pct"),
        "slow_rendering_30fps_pct": (v_data or {}).get("slow_rendering_30fps_pct"),
        "vitals_status": "ok" if v_code == 200 else ("permission_pending" if v_code == 403 else v_detail),
    }

    if include_extended and v_code == 200:
        try:
            limit = int(top_issues if top_issues is not None else coords.monitoring("play_top_issues"))
        except KeyError:
            limit = 8
        base_codes = (t_data or {}).get("baseline_version_codes") or []
        base_rel_name = (t_data or {}).get("baseline_release_name")
        # On Beta/Alpha tracks, last month's GA baseline usually lives on `production`.
        if track != "production" and (
            not base_codes
            or (baseline_version_name and baseline_version_name not in str(base_rel_name or ""))
        ):
            p_code, p_data, _ = fetch_track_release_status(
                pkg,
                "production",
                token,
                version_name=baseline_version_name,
                timeout=timeout,
                http_fn=http_fn,
            )
            if p_code == 200 and isinstance(p_data, dict) and p_data.get("version_codes"):
                prod_codes = list(p_data["version_codes"])
                if set(prod_codes) != set(v_codes or ()):
                    base_codes = prod_codes
                    base_rel_name = p_data.get("release_name")
        freshness_d = None
        raw_fresh = (v_data or {}).get("freshness_end_date")
        if isinstance(raw_fresh, str) and raw_fresh:
            try:
                freshness_d = date.fromisoformat(raw_fresh)
            except ValueError:
                freshness_d = None
        anr_iss_code, anr_issues, anr_iss_detail = fetch_error_issues(
            pkg,
            token,
            issue_type="ANR",
            version_codes=v_codes,
            baseline_version_codes=base_codes,
            days=7,
            end_date=freshness_d,
            top=limit,
            timeout=timeout,
            http_fn=http_fn,
        )
        crash_iss_code, crash_issues, crash_iss_detail = fetch_error_issues(
            pkg,
            token,
            issue_type="CRASH",
            version_codes=v_codes,
            baseline_version_codes=base_codes,
            days=7,
            end_date=freshness_d,
            top=limit,
            timeout=timeout,
            http_fn=http_fn,
        )
        iss_errs = [
            f"{lbl}: {det or f'HTTP {code_i}'}"
            for lbl, code_i, det in (("ANR", anr_iss_code, anr_iss_detail), ("CRASH", crash_iss_code, crash_iss_detail))
            if code_i != 200
        ]
        out["error_issues_status"] = "ok" if not iss_errs else "; ".join(iss_errs)
        out["top_anr_issues"] = anr_issues if anr_iss_code == 200 else []
        out["top_crash_issues"] = crash_issues if crash_iss_code == 200 else []
        out["new_issue_count"] = sum(
            1 for iss in (*out["top_anr_issues"], *out["top_crash_issues"]) if iss.get("is_new_in_version")
        )
        out["reviews"] = fetch_recent_reviews(
            pkg, token, version_codes=v_codes, timeout=min(timeout, 45), http_fn=http_fn
        )
        if base_codes and set(base_codes) != set(v_codes or ()):
            bv_code, bv_data, _ = fetch_vitals_rates(
                pkg,
                token,
                version_codes=base_codes,
                include_startup_rendering=False,
                timeout=timeout,
                http_fn=http_fn,
            )
            if bv_code == 200 and isinstance(bv_data, dict):
                out["baseline_release_name"] = base_rel_name
                out["baseline_anr_rate_pct"] = bv_data.get("user_perceived_anr_rate_pct")
                out["baseline_crash_rate_pct"] = bv_data.get("user_perceived_crash_rate_pct")
    return out
