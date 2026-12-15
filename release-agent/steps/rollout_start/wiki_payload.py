"""Step: `wiki_payload` — create/update the monthly release PAYLOAD wiki subpage (Phase 5,
rollout_start, in parallel after `identify_auth_build`; checklist Phase 2.2 Step 6,
relocated to the rollout-start boundary once every version/commit/tag is final).

This REPLACES the old Phase-0 `wiki` step (which only seeded an empty placeholder page). By the
time we reach here the Authenticator build + all SDK versions are final, so we fill the page in
one shot rather than creating an empty note early and updating it later.

The page mirrors the real payload pages under IdentityWiki / "Monthly Releases Payloads History":
  #App Version            → the final Authenticator version + its pipeline-475778 build run link
                            (the pipeline-475778 final Authenticator build captured by identify_auth_build)
  Authenticator + DID     → the merged-PR list for this release (auto-derived, tools.merged_release_prs)
  Auth Client Android SDKs→ Broker / Common / MSAL versions (state.versions)
  Email / Sign-offs /     → clearly-marked placeholders the owner fills (hand-curated, not derivable)
  Feature-flag rollouts

PREVIEW-FIRST (like oneauth_common_pr): `build()` only READS — it resolves the version + build
link, derives the PR list, and renders the markdown — then returns a NeedsSkill so the skill
PREVIEWS the composed page before the `create-payload-wiki` command does the create-or-update
write (`--dry-run` / `--execute`).

Step defaults (`step_defaults` / offline scenarios):
  version   : inject the Authenticator version + build link (skip the ADO build lookup).
  prs       : inject the merged-PR list [{id,title}] (skip the live PR derivation).
  page_name : write to this exact page name instead of '<Month> <Year> Release' (a REAL page).
  fail      : force a Blocked with this detail.
"""
from __future__ import annotations

from orchestrator.step_context import StepContext

from orchestrator.outcomes import NeedsSkill, Blocked
from orchestrator.step_context import MISSING
from tools.coordinates import coords

ID = "wiki_payload"
KIND = "auto_write"
NAME = 'Create/update the release payload wiki page'
REQUIRED_TOOLS = ('az',)
WRITE_COMMAND = "create-payload-wiki"

# The payload page lives in a DIFFERENT project (IdentityWiki) from the release chain — only the
# org host is shared. Same parent as the standing payloads-history tree.
CONFIG = {
    "org": coords.org_url("identity_wiki"),
    "project": coords.project("identity_wiki"),
    "wiki": "IdentityWiki.wiki",
    "parent_path": "/IdentityWiki/Services/Microsoft Authenticator/Release/Android/Monthly Releases Payloads History",
    "sdks": [("broker", "Broker"), ("common", "Common"), ("msal", "Msal")],
}

# Pure localization auto-checkins — noise the real payload pages curate out of the PR list.
_NOISE_PREFIXES = ("LEGO: check in to working",)

def _month_year(context) -> str:
    from orchestrator import schedule
    return schedule.target_month_label(context.release) or str(context.release.release_id)

def page_name(context) -> str:
    """Payload page name: '<Ship Month> <Year> Release' (prefixed by `artifacts.wiki_page_prefix`
    from `config/environment.yaml` in test profile)."""
    ov = context.input("page_name", MISSING)
    if ov is not MISSING and ov:
        return str(ov)
    from orchestrator import environment as env, schedule
    prefix = env.artifact_prefix("wiki_page_prefix")
    label = schedule.target_month_label(context.release)
    base = f"{label} Release" if label else f"{context.release.release_id} Release"
    return f"{prefix}{base}"

def page_path(context) -> str:
    return f"{CONFIG['parent_path'].rstrip('/')}/{page_name(context)}"

def wiki_url(path: str) -> str:
    from urllib.parse import quote
    return (f"{CONFIG['org'].rstrip('/')}/{CONFIG['project']}/_wiki/wikis/"
            f"{CONFIG['wiki']}?pagePath={quote(path or '')}")

def _auth_build(context):
    """(version, build_number, build_url, detail) — from a `version` input override, else the
    captured final Authenticator build. version is None on failure."""
    ov = context.input("version", MISSING)
    if ov is not MISSING and ov:
        d = ov if isinstance(ov, dict) else {"version": ov}
        return (d.get("version"), d.get("build_number"), d.get("build_url"), "")
    branch = (getattr(context.release, "versions", None) or {}).get("authenticator")
    if not branch:
        return (None, None, None, "no Authenticator release branch on record (state.versions.authenticator)")
    from tools.pipelines import auth_build_url
    final = (context.evidence.pipeline_runs or {}).get("final_auth") or {}
    build_id = final.get("authenticator_build_id")
    expected_version = final.get("authenticator_version")
    if not build_id or not expected_version:
        return (
            None,
            None,
            None,
            "final Authenticator build evidence is missing "
            "(run rollout_start.identify_auth_build first)",
        )
    ok, info, detail = context.services.pipelines.find_final_auth_build(
        branch, build_id=build_id
    )
    if not ok or not info:
        return (None, None, None, detail or "no succeeded final Authenticator build yet")
    if str(info.get("build_id")) != str(build_id):
        return (
            None,
            None,
            None,
            f"resolved Authenticator build {info.get('build_id')} does not match "
            f"captured final build {build_id}",
        )
    if str(info.get("version")) != str(expected_version):
        return (
            None,
            None,
            None,
            f"captured final Authenticator version {expected_version} does not match "
            f"build {build_id} tag {info.get('version')}",
        )
    return (info.get("version"), info.get("build_number"), auth_build_url(info.get("build_id")), "")

def _prs(context):
    """(prs, detail) — merged-PR list [{id,title}], noise-filtered. From `prs` input, else live."""
    ov = context.input("prs", MISSING)
    if ov is not MISSING and ov is not None:
        rows = list(ov)
    else:
        branch = (getattr(context.release, "versions", None) or {}).get("authenticator")
        if not branch:
            return (None, "no Authenticator release branch to derive PRs from")
        ok, rows, detail = context.services.pipelines.merged_release_prs(branch)
        if not ok:
            return (None, detail)
    clean = [p for p in rows
             if not any(str(p.get("title", "")).startswith(pfx) for pfx in _NOISE_PREFIXES)]
    return (clean, "")

def _render(context, version, build_number, build_url, prs) -> str:
    run_link = ""
    if build_url:
        label = f"Pipelines - Run {build_number}" if build_number else "Pipelines - Run"
        run_link = f" [{label}]({build_url})"
    pr_lines = "\n".join(f"PR {p.get('id')}: {p.get('title')}" for p in prs) or "_No merged PRs derived._"
    sv = getattr(context.release, "versions", None) or {}
    sdk_lines = "\n".join(f"*   {label}: {sv.get(key) or '_TBD_'}" for key, label in CONFIG["sdks"])
    return (
        f"#App Version\n{version}{run_link}\n\n\n"
        f"Release Payload\n===============\n\n"
        f"Authenticator + DID\n-------------\n{pr_lines}\n\n"
        f"* * *\n\n"
        f"Auth Client Android SDKs\n------------------------\n\n"
        f"### Release: {_month_year(context)}\n\n"
        f"Email with release notes: _Add the Broker release-announcement email title._\n\n"
        f"{sdk_lines}\n\n"
        f"* * *\n\n"
        f"DID\n---\n\n"
        f"* * *\n\n"
        f"### Sign-offs\n\n"
        f"*   Broker Library / Authenticator: _Add sign-off._\n"
        f"*   DID: _Add sign-off._\n\n"
        f"Expected Feature flags rollouts\n-------------------------------\n\n"
        f"_Feature owners: list the flags rolling out this release and their default states._\n"
    )

def compose_payload(context):
    """Resolve everything and render the payload markdown. Returns (ok, plan, detail) where
    plan = {content, page_name, page_path, url, version, build_url, pr_count}. Read-only."""
    version, build_number, build_url, d = _auth_build(context)
    if not version:
        return (False, None, f"couldn't resolve the Authenticator version ({d})")
    prs, dp = _prs(context)
    if prs is None:
        return (False, None, f"couldn't derive the merged-PR list ({dp})")
    content = _render(context, version, build_number, build_url, prs)
    path = page_path(context)
    return (True, {"content": content, "page_name": page_name(context), "page_path": path,
                   "url": wiki_url(path), "version": version, "build_url": build_url,
                   "pr_count": len(prs)}, "")

def build(context: StepContext):
    fail = context.input("fail", MISSING)
    if fail is not MISSING:
        return Blocked(f"wiki_payload: {fail}")

    ok, plan, detail = compose_payload(context)
    if not ok:
        hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
        return Blocked(f"wiki_payload: {detail}{hint}.")

    exists = context.services.repositories.wiki_page_exists(CONFIG["org"], CONFIG["project"], CONFIG["wiki"], plan["page_path"])
    if type(exists) is not bool:
        return Blocked("wiki_payload: page existence is unknown; inspect access before reviewing a write.")
    verb = "update" if exists else "create"
    summary = (f"{verb.capitalize()} the '{plan['page_name']}' payload wiki page — App Version "
               f"{plan['version']} + {plan['pr_count']} merged PR(s) + SDK versions "
               f"(email/sign-offs/feature-flags left as placeholders).")
    return NeedsSkill(
        tool="create-payload-wiki",
        payload={
            "release": context.release.release_id,
            "plan": {"page_name": plan["page_name"], "page_path": plan["page_path"],
                     "url": plan["url"], "version": plan["version"], "pr_count": plan["pr_count"],
                     "action": verb, "content": plan["content"]},
            "followup_command": (
                f"create-payload-wiki --release {context.release.release_id} "
                "--execute --auto-approve --executor payload-wiki-automation"),
            "execution_instructions": (
                "Run the checked command with --execute --auto-approve. It recomputes the "
                "current page plan, checkpoints its hash, and fences one ETag-guarded wiki write."),
        },
        record_as=ID,
        summary=summary,
        note=f"{verb} payload page '{plan['page_name']}' ({plan['pr_count']} PRs)",
        outbound=True,
    )

def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    from orchestrator.remediation import RemediationSpec

    if connector_error:
        return None
    return RemediationSpec(
        category="domain_blocker",
        system="IdentityWiki — Monthly Releases Payloads History",
        headline="Could not compose or write the monthly release payload wiki page.",
        steps=(
            "Check IdentityWiki permissions and verify `identify_auth_build` captured the final `AndroidBuild-1ES` (355246) build.",
            "Click **Retry Step** to re-run the ETag-guarded wiki write (or run **Diagnose with AI**).",
        ),
        recommended_actions=("open_link", "retry_step", "diagnose_ai"),
    )


KNOWLEDGE = {'summary': 'Create or update the monthly Authenticator release payload page in IdentityWiki.',
 'what': "Creates or updates the monthly payload subpage under IdentityWiki / 'Monthly Releases "
         "Payloads History'. Auto-fills `#App Version` (the final `AndroidBuild-1ES` def 355246 "
         'version + run link), the noise-filtered merged-PR list for this release, and the final '
         'SDK versions (Broker, Common, MSAL), leaving hand-curated sections (release-notes email '
         'title, sign-offs, expected feature-flag rollouts) as clearly marked placeholders.\n',
 'who': 'Automated by Release Console (Auto-Drain) — performs an ETag-guarded create/update write; '
        'the release owner fills in the placeholder sections afterward if needed.\n',
 'where': ["Wiki: IdentityWiki / IdentityWiki.wiki → 'Monthly Releases Payloads History'",
           "Page: '<Ship Month> <Year> Release' (prefixed with `[TEST] ` in test profile)",
           'Inputs: state.pipeline_runs.final_auth (def 355246) + merged release PRs'],
 'how': 'Runs automatically once `identify_auth_build` completes. If the page already exists, it is '
        'updated with an ETag precondition check; otherwise it is created. Under `active_profile: test`, '
        'the page name is prefixed with `[TEST] ` so production history pages are never overwritten. '
        'If blocked, check IdentityWiki access and click **Retry Step**.\n',
 'consequences': 'Creates or updates the IdentityWiki payload page for this release month.\n',
 'faqs': [{'q': 'Why does this run in Phase 5 instead of Phase 0?',
           'a': 'Running once at rollout start — when the Authenticator version, commit, merged PRs, '
                'and SDK versions are all final — fills the page in one pass instead of seeding an empty placeholder.'},
          {'q': 'Is the whole page auto-filled?',
           'a': 'App Version + `AndroidBuild-1ES` (355246) link, merged PR list, and SDK versions are '
                'auto-filled; email title, sign-offs, and feature-flag rollouts remain placeholders for manual completion.'}]}
