"""Step: `lockdown` — detect CCOA lockdown / holiday overlap (Phase 0, S1).

This is the "gather-then-decide" external step. The CCOA "No-Fly Zones" source is an
AAD-gated web app the engine can't read, so the flow is two hops:

  1. GATHER (skill): `build(context)` returns a NeedsSkill describing the browser
     scrape — the URL, the release window, and what rows to extract. The skill
     scrapes the authenticated page and produces the periods JSON.
  2. DECIDE (engine): the skill hands the periods to `check-lockdown`, which calls
     `decide()` here — a DETERMINISTIC overlap rule (not the LLM) — and records the
     step: no Production overlap → pass; one or more → hold for the owner (attention).

Both the gather description and the decision live here, so `commands/lockdown.py`
is just the thin recorder seam; notification steps use notification claim/result instead.
"""
from __future__ import annotations

from orchestrator.step_context import MISSING, StepContext

from orchestrator import schedule
from orchestrator.outcomes import Done, Blocked
from tools import ccoa as CCOA

ID = "lockdown"
KIND = "agent"
NAME = 'Detect lockdown/holiday overlap'
EFFECT_MODE = "read_only"
REQUIRED_TOOLS = ('az',)
REQUIRES_APPROVAL = False

# Step config (co-located). Queries the Change Manager CCOA REST API directly via
# `az account get-access-token` and decides overlap deterministically against the
# deployment/rollout window CCD .. CCD+14 (Production only; Banner advisories and
# past lockdowns are ignored).
CONFIG = {
    "url": "https://prod.change-manager.msidentity.com/ccoa-periods",
    "api_url": CCOA.CCOA_API_URL,
    "api_resource": CCOA.CCOA_RESOURCE,
    "blocking_environment": "Production",     # only Production-env CCOA periods block
    "window_start_anchor": "CCD",
    "window_end_anchor": "CCD+14",
}


def _cfg() -> dict:
    return CONFIG


def release_window(context, cfg: dict | None = None):
    """(win_start, win_end) dates for the deployment/rollout window (CCD .. CCD+14 by default)."""
    cfg = cfg or _cfg()
    ccd = schedule.parse_date(context.release.ccd)
    if ccd is None:
        raise ValueError("invalid CCD for the lockdown release window")
    ws = schedule.anchor_date(ccd, cfg.get("window_start_anchor", "CCD"))
    we = schedule.anchor_date(ccd, cfg.get("window_end_anchor", "CCD+14"))
    if ws > we:
        raise ValueError("lockdown release window starts after it ends")
    return ws, we


def overlapping_periods(win_start, win_end, periods, blocking_env="Production"):
    """Pure overlap rule. `periods` is a list of dicts with keys name, environment,
    start (date), end (date). Returns those whose Environment contains
    `blocking_env` (case-insensitive) AND whose [start,end] intersects the window
    [win_start,win_end]. Banner-only advisories (no Production) are excluded."""
    hits = []
    for p in periods:
        if blocking_env.lower() not in (p.get("environment") or "").lower():
            continue
        s, e = p.get("start"), p.get("end")
        if s is None or e is None:
            continue
        if s <= win_end and e >= win_start:      # ranges intersect
            hits.append(p)
    return hits


def decide(context, raw_periods, cfg: dict | None = None):
    """Deterministic overlap decision from scraped periods. Returns (status, detail)
    where status is 'pass' (no Production overlap) or 'attention' (holds for owner).
    Invalid or incomplete evidence raises ValueError instead of implying no overlap."""
    cfg = cfg or _cfg()
    blocking_env = cfg.get("blocking_environment", "Production")
    win_start, win_end = release_window(context, cfg)

    if not isinstance(raw_periods, list):
        raise ValueError("CCOA periods must be a JSON array")
    periods = []
    for index, p in enumerate(raw_periods, 1):
        if not isinstance(p, dict):
            raise ValueError(f"CCOA period {index} must be an object")
        for field in ("name", "environment", "start", "end"):
            if not isinstance(p.get(field), str) or not p[field].strip():
                raise ValueError(f"CCOA period {index}: '{field}' must be non-empty text")
        dates = {}
        for field in ("start", "end"):
            value = schedule.parse_date(p[field])
            if value is None or value.isoformat() != p[field].strip():
                raise ValueError(f"CCOA period {index}: '{field}' must be a YYYY-MM-DD date")
            dates[field] = value
        s, e = dates["start"], dates["end"]
        if s > e:
            raise ValueError(f"CCOA period {index}: start is after end")
        periods.append({"name": p["name"].strip(),
                        "environment": p["environment"].strip(), "start": s, "end": e})

    hits = overlapping_periods(win_start, win_end, periods, blocking_env)
    window = f"{win_start.isoformat()}..{win_end.isoformat()}"
    if not hits:
        return "pass", (f"No {blocking_env} CCOA lockdown overlaps the release window "
                        f"({window}). Checked {len(periods)} period(s).")
    listed = "; ".join(
        f"{h['name']} ({h['start'].isoformat()}..{h['end'].isoformat()})" for h in hits)
    return "attention", (
        f"{len(hits)} {blocking_env} CCOA lockdown(s) overlap the release window ({window}): "
        f"{listed}. Review CCOA freeze dates — shift CCD outside the freeze (set-ccd) and re-check, "
        f"or confirm rollout avoids deploying during the freeze before waiving: {cfg['url']}"
    )


def build(context: StepContext):
    """Fetch CCOA lockdown periods from Change Manager REST API (or injected test
    `periods`), run the deterministic overlap rule vs CCD-7..CCD+14, and return
    Done (no Production overlap) or Blocked (overlap or API failure)."""
    if not context.release.ccd:
        return Blocked("no CCD set for this release — cannot compute the release window")

    cfg = _cfg()
    try:
        release_window(context, cfg)
    except ValueError as exc:
        return Blocked(str(exc))

    links = [{"name": "CCOA periods (change-manager)", "url": cfg["url"]}]
    injected = context.input("periods", MISSING)
    if injected is not MISSING:
        raw_periods = injected
    else:
        ok, raw_periods, detail = CCOA.fetch_ccoa_periods(
            url=cfg.get("api_url", CCOA.CCOA_API_URL),
            resource=cfg.get("api_resource", CCOA.CCOA_RESOURCE),
        )
        if not ok:
            return Blocked(f"Could not fetch CCOA lockdown periods: {detail}", links=links)

    try:
        status, detail = decide(context, raw_periods, cfg)
    except ValueError as exc:
        return Blocked(f"Invalid CCOA period data: {exc}", links=links)

    if status == "pass":
        return Done(detail, links=links)
    return Blocked(detail, links=links)

KNOWLEDGE = {'summary': 'Detect whether an active/upcoming Production CCOA lockdown overlaps the rollout window (requires MSFT VPN).',
 'what': "Queries the Change Manager CCOA REST API (`GET /api/ccoa?org=idna&status=active`) using your "
         "`az login` Entra ID token and checks whether any active or upcoming PRODUCTION-environment "
         "lockdown overlaps the deployment/rollout window (CCD through CCD+14). Requires an active "
         "**MSFT VPN** (or corporate network) connection. Past lockdowns and Banner-only advisories "
         "don't block; an active/upcoming Production overlap holds the step so the owner can shift "
         'the CCD past it.\n',
 'where': ["Change Manager CCOA Periods UI: https://prod.change-manager.msidentity.com/ccoa-periods (requires MSFT VPN)",
           "Change Manager CCOA REST API: https://prod.change-manager.msidentity.com/api/ccoa?org=idna&status=active"],
 'how': 'Runs automatically during Drain Ready Steps / Auto-Drain via `az login` (no browser needed). '
        'If it fails with a token timeout, `AUTH`, network error, or `HTTP 401`/`403`: first confirm '
        'you are connected to **MSFT VPN** (or corporate network) and signed in via `az login`, then '
        'click **Re-run**. On an overlap it names the clashing lockdown(s); shift the CCD with '
        'Change CCD / `set-ccd` if you want to proceed, or confirm an approved exception. On no '
        'overlap it passes automatically.\n',
 'links': [{'name': 'CCOA periods (change-manager)',
            'url': 'https://prod.change-manager.msidentity.com/ccoa-periods'}],
 'faqs': [{'q': 'Why did this step fail with a token timeout, HTTP 401/403, or network error?',
           'a': 'Change Manager (`prod.change-manager.msidentity.com`) requires an active MSFT VPN '
                '(or corporate network) connection and a valid `az login` session. Connect to MSFT VPN, '
                'verify `az login`, and click Re-run.'},
          {'q': 'Which lockdowns actually block?',
           'a': 'Only active or upcoming Production-environment CCOA periods that intersect CCD..CCD+14. '
                'Already-ended lockdowns and Banner-only advisories are ignored.'}]}
