"""Bug-bash invite helpers for Phase 3 (bug_bash) — the `send_invite` step.

Three concerns, all here so the step stays thin:
  * schedule_bugbash(now) — the deterministic "when" rule (pure, testable).
  * local_flights(...) — fetch the local-flights flags JSON from ADO variable group 40.
  * render_invite(...) — fill the HTML template (templates/bug-bash-invite.html) with the
    release's real links + flags.

Scheduling rule (America/Los_Angeles, independent of the owner/runner timezone):
  * Reached AFTER 3pm, or on a weekend  -> next BUSINESS morning at 09:00.
  * Reached before 3pm on a weekday      -> later the SAME day (now + a short notice,
    rounded up to the next half hour), never before 09:00 Los Angeles time.
  Weekends always roll forward to Monday.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta
from html import escape

from tools import pipelines as P

ORG = P.ENGINEERING_ORG
PROJECT = P.ENGINEERING_PROJECT
_TPL_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "templates")

SCHEDULING_TIMEZONE = "America/Los_Angeles"
CUTOFF_HOUR = 15          # 3pm — after this, schedule for the next business morning
MORNING_HOUR = 9          # next-day start
SAME_DAY_NOTICE_H = 2     # same-day: start this many hours out (rounded up to :30)
DURATION_HOURS = 2
FLAGS_GROUP_ID = 40       # ADO variable group "release" holding `local-flights`

FLAGS_GROUP_URL = (f"{ORG}/{PROJECT}/_library?view=VariableGroupView"
                   f"&variableGroupId={FLAGS_GROUP_ID}&path=release")
BUG_BASH_WIKI_URL = (
    "https://dev.azure.com/IdentityDivision/IdentityWiki/_wiki/wikis/"
    "IdentityWiki.wiki/83945/Bug-bash-logistics"
)
BROKER_SDK_ICON_URL = (
    "https://raw.githubusercontent.com/microsoft/fluentui-emoji/main/"
    "assets/Package/3D/package_3d.png"
)
AUTHENTICATOR_LOGO_URL = (
    "https://play-lh.googleusercontent.com/7Qf6PPkO5HPtxkkGdI56KAXonEzgzyUv"
    "QARaDWP3dUsmwweJEHAI1oiZf6tSZn1wkSKKj7SO-eemScUh9a5k=s64"
)


def _next_business_day(d):
    d = d + timedelta(days=1)
    while d.weekday() >= 5:          # Sat=5, Sun=6
        d += timedelta(days=1)
    return d


def _round_up_half_hour(dt):
    if dt.second or dt.microsecond:
        dt = dt.replace(second=0, microsecond=0) + timedelta(minutes=1)
    if dt.minute == 0 or dt.minute == 30:
        return dt
    if dt.minute < 30:
        return dt.replace(minute=30)
    return (dt.replace(minute=0) + timedelta(hours=1))


def schedule_bugbash(now, duration_hours=DURATION_HOURS):
    """Return (start, end, when_note) — naive local datetimes for the meeting.

    `now` is the Los Angeles wall time supplied by the step. See the module docstring."""
    weekend = now.weekday() >= 5
    late = now.hour >= CUTOFF_HOUR
    if weekend or late:
        day = _next_business_day(now.date())
        start = datetime(day.year, day.month, day.day, MORNING_HOUR, 0)
    else:
        start = _round_up_half_hour(now + timedelta(hours=SAME_DAY_NOTICE_H))
        start = max(start, now.replace(hour=MORNING_HOUR, minute=0, second=0, microsecond=0))
    end = start + timedelta(hours=duration_hours)
    when = f"{start.strftime('%A, %b %d')} · {start.strftime('%-I:%M %p') if os.name != 'nt' else start.strftime('%#I:%M %p')}" \
           f"–{end.strftime('%-I:%M %p') if os.name != 'nt' else end.strftime('%#I:%M %p')}"
    return (start, end, when)


def local_flights(group_id=FLAGS_GROUP_ID, timeout=60):
    """(ok, flags_str, detail) — the raw `local-flights` value from ADO variable group
    `group_id`. The value is a brace-wrapped key:value list (not strict JSON)."""
    url = (f"{ORG}/{PROJECT}/_apis/distributedtask/variablegroups/{group_id}"
           f"?api-version=7.1")
    ok, j, _h, d = P._ado_rest_get_h(url, timeout)
    if not ok:
        return (False, None, d)
    v = ((j or {}).get("variables") or {}).get("local-flights")
    val = v.get("value") if isinstance(v, dict) else v
    if not val:
        return (False, None, f"variable group {group_id} has no 'local-flights' value")
    return (True, val, "")


def _parse_local_flag_entries(flags_str):
    """Extract deduplicated `Key:value` entries from the brace-wrapped `local-flights` string."""
    if not flags_str:
        return []
    raw = str(flags_str).strip()
    if raw.startswith("{") and raw.endswith("}"):
        raw = raw[1:-1]
    seen = set()
    items = []
    for part in raw.split(","):
        entry = part.strip()
        if not entry:
            continue
        if entry not in seen:
            seen.add(entry)
            items.append(entry)
    return items


def summarize_flags(flags_str):
    """Return `(summary_label, formatted_html)` for `local-flights`."""
    if not flags_str:
        return ("Overrides unavailable", "&lt;not available&gt;")
    entries = _parse_local_flag_entries(flags_str)
    if not entries:
        if str(flags_str).strip() == "{}":
            return ("0 local flight overrides", "{ }")
        return ("Local flight overrides", format_flags_html(flags_str))
    n = len(entries)
    noun = "override" if n == 1 else "overrides"
    formatted = "{ " + ", ".join(escape(item) for item in entries) + " }"
    return (f"{n} local flight {noun} baked in", formatted)


def format_flags_html(flags_str):
    """The local-flights value → readable deduplicated HTML (comma-separated, space after each comma).
    Preserves outer braces for clean monospace rendering."""
    if not flags_str:
        return "&lt;not available&gt;"
    entries = _parse_local_flag_entries(flags_str)
    if entries:
        return "{ " + ", ".join(escape(item) for item in entries) + " }"
    return (escape(str(flags_str)).replace("{", "{ ").replace("}", " }")
            .replace(",", ", ").replace("  ", " "))


def build_url(build_id):
    return f"{ORG}/{PROJECT}/_build/results?buildId={build_id}" if build_id else ""


def artifacts_url(build_or_url):
    """Return the direct Published Artifacts tab URL for an ADO build ID or build results URL."""
    if not build_or_url:
        return "#"
    val = str(build_or_url).strip()
    if val in ("#", ""):
        return "#"
    raw = val.replace("&amp;", "&")
    if raw.startswith("http://") or raw.startswith("https://"):
        base = raw.split("&view=", 1)[0]
        sep = "&" if "?" in base else "?"
        out = f"{base}{sep}view=artifacts&type=publishedArtifacts"
        return escape(out, quote=True) if "&amp;" in val else out
    return f"{ORG}/{PROJECT}/_build/results?buildId={val}&view=artifacts&type=publishedArtifacts"


def testplan_url(plan_id, suite_id=None):
    u = f"{ORG}/{PROJECT}/_testPlans/execute?planId={plan_id}"
    if suite_id:
        u += f"&suiteId={suite_id}"
    return u


def load_template(name="bug-bash-invite.html"):
    with open(os.path.join(_TPL_DIR, name), "r", encoding="utf-8") as fh:
        return fh.read()


def render_invite(tokens, template):
    """Fill the HTML template by replacing {{TOKEN}} markers. Manual replace (NOT
    str.format) so the braces in the flags JSON are never treated as fields."""
    ecs_url = tokens.get("ECS_URL") or "#"
    local_url = tokens.get("LOCAL_URL") or "#"
    auth_url = tokens.get("AUTH_PIPELINE_URL") or "#"
    defaults = {
        "BROKER_ICON_URL": BROKER_SDK_ICON_URL,
        "AUTH_LOGO_URL": AUTHENTICATOR_LOGO_URL,
        "BUG_BASH_WIKI_URL": BUG_BASH_WIKI_URL,
        "RC_BADGE": "",
        "BROKER_VERSION_BADGE": "",
        "ECS_VERSION_LABEL": "",
        "LOCAL_VERSION_LABEL": "",
        "AUTH_VERSION_LABEL": "",
        "ECS_ARTIFACTS_URL": artifacts_url(ecs_url),
        "LOCAL_ARTIFACTS_URL": artifacts_url(local_url),
        "AUTH_ARTIFACTS_URL": artifacts_url(auth_url),
        "LOCAL_FLAGS_SUMMARY": "Local flight overrides",
    }
    merged = {**defaults, **(tokens or {})}
    html = re.sub(r"<!--.*?-->\s*", "", template, flags=re.DOTALL)
    for k, v in merged.items():
        html = html.replace("{{" + k + "}}", str(v if v is not None else ""))
    return html
