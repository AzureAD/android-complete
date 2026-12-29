"""Step: `verify_pub` — verify Maven Central publication (Phase 4, finalize, F3).

After the orchestrator's publish stages, MSAL / Common / Common4j should appear on Maven
Central. This step confirms all three are live at the release versions:
  * common4j @ the Common version,
  * common   @ the Common version,
  * msal     @ the MSAL version.
Versions come from `state.versions` (populated at Phase 2). Common4j has no separate version —
it's published at the Common version (the orchestrator sets Common4jVersion = NextCommonVersion).

New releases can take a few HOURS to propagate to repo1.maven.org, so a not-yet-present
artifact is IN-PROGRESS (poll again) while `PublishExternal` is running or succeeded.
However, if the Release Orchestrator's `PublishExternal` ('Publish to Maven Central') stage
completed with a failure/cancel/skip result while artifacts are still missing, the step
immediately returns BLOCKED (with a direct link to the orchestrator run) instead of polling
HTTP 404 indefinitely. All three present -> Done. A network error that prevents checking
Maven Central -> Blocked (can't verify), so it's surfaced rather than assumed.

Read-only anonymous HTTPS (Maven Central is public) + read-only ADO stage check when missing.

Step defaults (`step_defaults` / offline scenarios):
  versions      : dict override {common, msal} (else read from state.versions).
  results       : dict key->'published'|'missing'|'error' to skip the live HEADs.
  publish_stage : dict override {state, result, build_id} for the `PublishExternal` stage.
"""
from __future__ import annotations

from collections.abc import Mapping

from orchestrator.step_context import StepContext

from orchestrator.outcomes import Done, Blocked, InProgress
from orchestrator.step_context import MISSING
from steps.finalize._orchestrator_gate import (
    GATE_CONFIG,
    payload_versions as _versions,
    stage_state as _orch_stage_state,
)
from tools import maven as M

ID = "verify_pub"
KIND = "auto_step"
NAME = 'Verify Maven Central publication (Common4j + Common + MSAL)'
REQUIRED_TOOLS = ()
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True
PIPELINE = "orchestrator"

PUBLISH_STAGE_ID = "PublishExternal"
PUBLISH_STAGE_NAME = "Publish to Maven Central"

# What to verify: (artifact key, which state.versions value supplies its version, label).
TARGETS = [
    ("common4j", "common", "Common4j"),
    ("common", "common", "Common"),
    ("msal", "msal", "MSAL"),
]

CONFIG = {"central": M.CENTRAL, "poll_in_min": 60}


def _check(context, key, version):
    """(ok, published, detail) — configured `results` first, else a live Maven Central HEAD."""
    inj = context.input("results", MISSING)
    if inj is not MISSING and isinstance(inj, dict) and key in inj:
        r = str(inj[key]).lower()
        if r == "published":
            return (True, True, "injected published")
        if r == "missing":
            return (True, False, "injected missing")
        return (False, False, "injected error")
    return context.services.assets.is_published(key, version)


def _publish_stage_state(context):
    """Read the Release Orchestrator's `PublishExternal` stage when artifacts are not yet live.

    Honors an explicit `publish_stage` input override first. When offline tests inject `results`
    without `publish_stage`, skips live ADO reads so unit tests remain self-contained.
    """
    inj = context.input("publish_stage", MISSING)
    if inj is not MISSING:
        return True, inj, ""
    if context.input("results", MISSING) is not MISSING:
        return True, None, ""
    return _orch_stage_state(context, PUBLISH_STAGE_ID, GATE_CONFIG)


def _orchestrator_link(stage_info: Mapping) -> dict | None:
    bid = stage_info.get("build_id")
    if (type(bid) is int and bid > 0) or (isinstance(bid, str) and bid.isascii() and bid.isdecimal() and int(bid) > 0):
        return {
            "name": f"Release Orchestrator #{bid} ({PUBLISH_STAGE_NAME})",
            "url": f"{GATE_CONFIG['org'].rstrip('/')}/{GATE_CONFIG['project']}/_build/results?buildId={bid}",
        }
    return None


def build(context: StepContext):
    versions = _versions(context)
    if not versions.get("common") or not versions.get("msal"):
        return Blocked(
            "verify_pub: missing release versions (need common + msal in state.versions, "
            "populated at Phase 2). Provide `versions` in `step_defaults` for rehearsals.")

    links, published, pending, errors = [], [], [], []
    for key, vkey, label in TARGETS:
        version = versions.get(vkey)
        links.append({"name": f"{label} {version} on Maven Central",
                      "url": M.pom_url(key, version).rsplit("/", 1)[0] + "/"})
        ok, is_pub, detail = _check(context, key, version)
        tag = f"{label} {version}"
        if not ok:
            errors.append(f"{tag} ({detail})")
        elif is_pub:
            published.append(tag)
        else:
            pending.append(tag)

    if errors:
        return Blocked(
            "verify_pub: couldn't verify Maven Central for " + "; ".join(errors) +
            ". Central may be unreachable — retry; do not assume the release failed.", links=links)
    if pending:
        pub_suffix = f" (published: {', '.join(published)})" if published else ""
        ok_stage, stage_info, stage_detail = _publish_stage_state(context)
        if ok_stage and isinstance(stage_info, Mapping):
            orch_link = _orchestrator_link(stage_info)
            if orch_link:
                links.insert(0, orch_link)
            st_state = str(stage_info.get("state") or "").lower()
            st_result = str(stage_info.get("result") or "").lower()
            if st_state == "completed" and st_result not in ("succeeded", "succeededwithissues"):
                return Blocked(
                    f"verify_pub: Release Orchestrator stage '{PUBLISH_STAGE_NAME}' "
                    f"({PUBLISH_STAGE_ID}) completed with result={stage_info.get('result')!r} — "
                    f"Maven Central artifacts not live: {', '.join(pending)}{pub_suffix}. "
                    f"Investigate and retry '{PUBLISH_STAGE_NAME}' in Azure DevOps before retrying.",
                    links=links,
                )
            if st_state in ("inprogress", "pending", "notstarted"):
                return InProgress(
                    f"verify_pub: Release Orchestrator stage '{PUBLISH_STAGE_NAME}' is "
                    f"{stage_info.get('state')} — not live on Maven Central yet: "
                    f"{', '.join(pending)}{pub_suffix}. Re-checking automatically.",
                    links=links, poll_in_min=CONFIG["poll_in_min"],
                )
            if st_state == "completed" and st_result in ("succeeded", "succeededwithissues"):
                return InProgress(
                    f"verify_pub: '{PUBLISH_STAGE_NAME}' succeeded; waiting on Maven Central "
                    f"propagation — not live yet: {', '.join(pending)}{pub_suffix}. "
                    "New releases can take a few hours to propagate; re-checking.",
                    links=links, poll_in_min=CONFIG["poll_in_min"],
                )
        stage_note = f" (ADO {PUBLISH_STAGE_ID} check unavailable: {stage_detail})" if not ok_stage and stage_detail else ""
        return InProgress(
            "verify_pub: waiting on Maven Central publication — not live yet: "
            f"{', '.join(pending)}{pub_suffix}"
            f". New releases can take a few hours to propagate; re-checking.{stage_note}",
            links=links, poll_in_min=CONFIG["poll_in_min"])
    return Done(
        f"All three artifacts are live on Maven Central: {', '.join(published)}.", links=links)


def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    import re as _re
    from orchestrator.remediation import RemediationSpec

    if connector_error:
        return None
    low = (reason or "").lower()
    if "publishexternal" in low or "publish to maven central" in low:
        m_res = _re.search(r"result='([^']+)'", reason or "")
        m_art = _re.search(r"not live:\s*([^.]+)", reason or "")
        res_txt = f" (`result={m_res.group(1)}`)" if m_res else ""
        art_txt = f" — missing: {m_art.group(1).strip()}" if m_art else ""
        return RemediationSpec(
            category="pipeline_stage_failed",
            system="Release Orchestrator — Publish to Maven Central",
            headline=f"ADO stage `PublishExternal` did not succeed{res_txt}{art_txt}.",
            steps=(
                "Click **Open Release Orchestrator** to inspect the failed job under `Publish to Maven Central` (Common4j / Common / MSAL).",
                "Fix the publishing failure and retry `PublishExternal` in Azure DevOps (or publish via the fallback pipeline), then click **Retry Step**.",
                "If this is a rehearsal that cannot publish externally, use **Skip Step** under **Manual Override** below.",
            ),
            recommended_actions=("open_link", "retry_step", "diagnose_ai"),
        )
    if "missing release versions" in low:
        return RemediationSpec(
            category="missing_versions",
            system="Release Version State",
            headline="Common and MSAL release versions are missing from release state.",
            steps=(
                "Confirm Phase 2 `orchestrator_health` captured `state.versions.common` and `state.versions.msal`.",
                "Click **Retry Step** once versions are populated.",
            ),
            recommended_actions=("retry_step", "diagnose_ai"),
        )
    return RemediationSpec(
        category="maven_unreachable",
        system="Maven Central (repo1.maven.org)",
        headline="Could not reach Maven Central to verify the published `.pom` files.",
        steps=(
            "Check network connectivity to `repo1.maven.org` (or open the Maven Central links below).",
            "Click **Retry Step** to re-check all three `.pom` URLs.",
        ),
        recommended_actions=("open_link", "retry_step", "diagnose_ai"),
    )

KNOWLEDGE = {'summary': 'Verify MSAL / Common / Common4j are live on Maven Central at the release '
            'versions.',
 'what': "After the orchestrator's publish stages, confirm the three externally-published "
         'artifacts appear on Maven Central: common4j and common at the Common version, and '
         'msal at the MSAL version. Versions come from state.versions (populated at Phase 2). '
         'Common4j has no separate version — it publishes at the Common version. All three '
         "present -> done; missing while `PublishExternal` is running or succeeded -> in-progress "
         "(poll); missing after `PublishExternal` failed/canceled/skipped -> blocked immediately "
         'with a link to the Release Orchestrator run; Maven Central network error -> blocked.\n',
 'who': 'Automated by Release Console (Auto-Drain) — anonymous HTTPS checks to Maven Central, '
        'plus read-only ADO `PublishExternal` stage inspection when artifacts return 404.',
 'where': ['Common4j: https://repo1.maven.org/maven2/com/microsoft/identity/common4j/',
           'Common:   https://repo1.maven.org/maven2/com/microsoft/identity/common/',
           'MSAL:     https://repo1.maven.org/maven2/com/microsoft/identity/client/msal/'],
 'how': "Runs automatically and re-checks on a poll. It HEADs each artifact's per-version `.pom` "
        '(200 = live, 404 = not yet). When any artifact returns 404, it inspects the Release '
        "Orchestrator's `PublishExternal` ('Publish to Maven Central') stage: a failed, canceled, "
        'or skipped stage blocks immediately with a direct link to the ADO build, while an '
        'in-progress or succeeded stage polls until Maven Central propagates (note: '
        '`search.maven.org` can lag ~a day, whereas the direct `repo1.maven.org` links checked '
        'here update within hours). If `PublishExternal` failed, fix and retry that stage in ADO '
        'then click **Retry Step** (or **Skip Step** in a non-publishing rehearsal).\n',
 'links': [{'name': 'Publish to Maven Central (internal checklist)',
            'url': 'https://eng.ms/docs/microsoft-security/identity/entra-developer-application-platform/auth-client/authn-sdk-msal-android/android-auth-libraries/releases/internal-release-checklist/publish-to-maven-central'}],
 'faqs': [{'q': "Why does it stay 'waiting' for a while?",
           'a': 'Either the ADO `Publish to Maven Central` stage is still running, or it '
                'succeeded and Maven Central propagation to repo1.maven.org is taking a few '
                'hours. The step polls the .pom URLs until all three return 200, then completes. '
                'If `Publish to Maven Central` fails in ADO, it blocks immediately.'},
          {'q': 'What version is Common4j checked at?',
           'a': 'The Common version. The orchestrator publishes Common4j with Common4jVersion '
                "= NextCommonVersion, so there's no separate Common4j version to track."}]}
