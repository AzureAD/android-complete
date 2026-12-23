"""Step: `wiki_payload` — create/update the monthly release PAYLOAD wiki subpage (Phase 5,
rollout_start, in parallel after `identify_auth_build`).

Mirrors the production IdentityWiki payload pages under "Monthly Releases Payloads History":
  # App Version                     — version, final build link, pipeline/branch/commit/date metadata
  # Release Payload                 — exact commit-to-commit diff vs previous dated release via
                                      `release_change_manifest`, split into `## Authenticator` and
                                      `## DID / Verified ID` with clickable PR links
  # Auth Client Android SDKs        — Markdown table (Broker, Common, Common4j, MSAL) + email status
  # Sign-offs                       — Markdown sign-off table (Broker/Authenticator, DID/Verified ID)
  # Expected Feature Flags Rollouts — auto-diffed `EcsFlight.kt` additions & default changes table

Step defaults (`step_defaults` / offline scenarios):
  version   : inject the Authenticator version + build metadata (skip the ADO build lookup).
  manifest  : inject a `release_change_manifest` dict (skip live manifest/PR derivation).
  prs       : inject a flat merged-PR list [{id,title,url?}] (legacy offline shortcut).
  page_name : write to this exact page name instead of '<Month> <Year> Release'.
  fail      : force a Blocked with this detail.
"""
from __future__ import annotations

from datetime import datetime
import re
from typing import Any

from orchestrator.outcomes import Blocked, NeedsSkill
from orchestrator.step_context import MISSING, StepContext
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
    "sdks": [("broker", "Broker"), ("common", "Common"), ("common", "Common4j"), ("msal", "MSAL")],
}

# Pure localization auto-checkins — noise filtered out when flat `prs` are injected.
_NOISE_PREFIXES = ("LEGO: check in to working",)


def _month_year(context) -> str:
    from orchestrator import schedule
    return schedule.target_month_label(context.release) or str(context.release.release_id)


def page_name(context) -> str:
    """Payload page name: '<Ship Month> <Year> Release' for monthly, or
    '<Ship Month> <Year> Hotfix Release (<release_id>)' for hotfix (prefixed by
    `artifacts.wiki_page_prefix` from `config/environment.yaml` in test profile)."""
    ov = context.input("page_name", MISSING)
    if ov is not MISSING and ov:
        return str(ov)
    from orchestrator import environment as env, schedule
    prefix = env.artifact_prefix("wiki_page_prefix")
    label = schedule.target_month_label(context.release)
    is_hotfix = getattr(context.release, "release_kind", "monthly") == "hotfix"
    if is_hotfix:
        rid = str(context.release.release_id)
        base = f"{label} Hotfix Release ({rid})" if label else f"{rid} Hotfix Release"
    else:
        base = f"{label} Release" if label else f"{context.release.release_id} Release"
    return f"{prefix}{base}"


def page_path(context) -> str:
    return f"{CONFIG['parent_path'].rstrip('/')}/{page_name(context)}"


def wiki_url(path: str) -> str:
    from urllib.parse import quote
    return (f"{CONFIG['org'].rstrip('/')}/{CONFIG['project']}/_wiki/wikis/"
            f"{CONFIG['wiki']}?pagePath={quote(path or '')}")


def _auth_repo_web_url() -> str:
    r = coords.repo("authenticator")
    return f"{r['org'].rstrip('/')}/{r['project']}/_git/{r['name']}"


def _format_completed_date(raw: str | None) -> str | None:
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return f"{dt.strftime('%B')} {dt.day}, {dt.year}"
    except ValueError:
        return s[:10]


def _auth_build_meta(context) -> tuple[dict[str, Any] | None, str]:
    """Resolve full final Authenticator build metadata dict, or `(None, detail)` on failure."""
    ov = context.input("version", MISSING)
    branch_state = (getattr(context.release, "versions", None) or {}).get("authenticator")
    if ov is not MISSING and ov:
        d = dict(ov) if isinstance(ov, dict) else {"version": str(ov)}
        d.setdefault("branch", branch_state)
        return (d, "")
    if not branch_state:
        return (None, "no Authenticator release branch on record (state.versions.authenticator)")
    from tools.pipelines import AUTH_RELEASE_APP_DEF, auth_build_url
    final = (context.evidence.pipeline_runs or {}).get("final_auth") or {}
    build_id = final.get("authenticator_build_id")
    expected_version = final.get("authenticator_version")
    if not build_id or not expected_version:
        return (
            None,
            "final Authenticator build evidence is missing "
            "(run rollout_start.identify_auth_build first)",
        )
    ok, info, detail = context.services.pipelines.find_final_auth_build(
        branch_state, build_id=build_id
    )
    if not ok or not info:
        return (None, detail or "no succeeded final Authenticator build yet")
    if str(info.get("build_id")) != str(build_id):
        return (
            None,
            f"resolved Authenticator build {info.get('build_id')} does not match "
            f"captured final build {build_id}",
        )
    if str(info.get("version")) != str(expected_version):
        return (
            None,
            f"captured final Authenticator version {expected_version} does not match "
            f"build {build_id} tag {info.get('version')}",
        )
    return ({
        "version": info.get("version"),
        "build_id": info.get("build_id"),
        "build_number": info.get("build_number"),
        "build_url": auth_build_url(info.get("build_id")),
        "commit": info.get("commit") or final.get("authenticator_commit"),
        "branch": info.get("source_branch") or branch_state,
        "result": info.get("result") or "succeeded",
        "definition_id": info.get("definition_id") or AUTH_RELEASE_APP_DEF,
        "finish_time": info.get("finish_time"),
    }, "")


def _auth_build(context):
    """Backwards-compatible 4-tuple wrapper `(version, build_number, build_url, detail)`."""
    meta, detail = _auth_build_meta(context)
    if not meta:
        return (None, None, None, detail)
    return (meta.get("version"), meta.get("build_number"), meta.get("build_url"), "")


def _normalize_pr_entry(entry: dict[str, Any], web_base: str) -> dict[str, Any]:
    pid = entry.get("id")
    title = str(entry.get("title") or "").strip() or "(no title)"
    url = str(entry.get("url") or "").strip()
    if not url and pid:
        url = f"{web_base}/pullrequest/{pid}"
    return {
        "id": pid,
        "commit": entry.get("commit"),
        "title": title,
        "url": url,
        "paths": list(entry.get("paths") or ()),
    }


def _resolve_manifest(context, build_meta: dict[str, Any]) -> tuple[dict[str, Any] | None, str]:
    """Resolve structured release change manifest (preferred) or wrap injected/legacy PR lists."""
    web_base = _auth_repo_web_url()
    ov_manifest = context.input("manifest", MISSING)
    if ov_manifest is not MISSING and isinstance(ov_manifest, dict):
        return (ov_manifest, "")

    ov_prs = context.input("prs", MISSING)
    if ov_prs is not MISSING and ov_prs is not None:
        clean = [
            _normalize_pr_entry(p, web_base)
            for p in ov_prs
            if not any(str(p.get("title", "")).startswith(pfx) for pfx in _NOISE_PREFIXES)
        ]
        return ({
            "branch": build_meta.get("branch"),
            "target_commit": build_meta.get("commit"),
            "baseline_branch": None,
            "baseline_commit": None,
            "reachable_commit_count": None,
            "general": clean,
            "did": [],
            "flight_changes": {"added": [], "default_changed": []},
        }, "")

    branch = build_meta.get("branch") or (getattr(context.release, "versions", None) or {}).get("authenticator")
    commit = build_meta.get("commit")
    if not branch:
        return (None, "no Authenticator release branch to derive PRs from")

    manifest_fn = getattr(context.services.pipelines, "release_change_manifest", None)
    if callable(manifest_fn) and commit:
        ok, manifest, detail = manifest_fn(branch, commit)
        if ok and isinstance(manifest, dict):
            return (manifest, "")

    # Fallback to legacy merged_release_prs when commit diff isn't available
    ok, rows, detail = context.services.pipelines.merged_release_prs(branch)
    if not ok:
        return (None, detail)
    clean = [
        _normalize_pr_entry(p, web_base)
        for p in (rows or [])
        if not any(str(p.get("title", "")).startswith(pfx) for pfx in _NOISE_PREFIXES)
    ]
    return ({
        "branch": branch,
        "target_commit": commit,
        "baseline_branch": None,
        "baseline_commit": None,
        "reachable_commit_count": None,
        "general": clean,
        "did": [],
        "flight_changes": {"added": [], "default_changed": []},
    }, "")


def _format_pr_bullet(entry: dict[str, Any], web_base: str) -> str:
    pid = entry.get("id")
    title = str(entry.get("title") or "").strip().replace("[", "(").replace("]", ")")
    url = str(entry.get("url") or "").strip()
    if pid:
        label = f"PR {pid}: {title}"
        href = url or f"{web_base}/pullrequest/{pid}"
        return f"- [{label}]({href})"
    sha = str(entry.get("commit") or "")[:10]
    label = f"{sha}: {title}" if sha else title
    return f"- [{label}]({url})" if url else f"- {label}"


def _flight_pr_hint(flight_key: str, all_entries: list[dict[str, Any]]) -> str:
    """Link a source PR from the manifest if it touched `EcsFlight.kt` and clearly matches the flight."""
    flight_entries = [
        e for e in all_entries
        if any(str(p).endswith("EcsFlight.kt") for p in (e.get("paths") or ()))
    ]
    if not flight_entries:
        return ""
    key_low = flight_key.lower()
    # Direct substring match on key or camelCase tokens (len >= 4)
    tokens = [t.lower() for t in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?=[A-Z]|$)|\d+", flight_key) if len(t) >= 4]
    matches = []
    for e in flight_entries:
        title_low = str(e.get("title") or "").lower()
        if key_low in title_low or (tokens and sum(1 for t in tokens if t in title_low) >= min(2, len(tokens))):
            matches.append(e)
    if len(matches) == 1:
        m = matches[0]
        if m.get("id") and m.get("url"):
            return f"[PR {m['id']}]({m['url']}) — {m['title']}"
    return ""


def _sdk_comms_note(context) -> str:
    try:
        ann = context.evidence.step("finalize", "release_announcement")
        eml = context.evidence.step("finalize", "final_status_email")
        if ann and ann.status == "done" and eml and eml.status == "done":
            return "SDK release announcement and closing partner-status email completed via Release Console."
    except Exception:  # noqa: BLE001
        pass
    return "Email with release notes: _Add the Broker release-announcement email title._"


def _render(context, build_meta: dict[str, Any], manifest: dict[str, Any]) -> str:
    web_base = _auth_repo_web_url()
    version = str(build_meta.get("version") or "_TBD_")
    build_url = str(build_meta.get("build_url") or "").strip()
    build_num = str(build_meta.get("build_number") or "").strip()
    commit = str(build_meta.get("commit") or "").strip()
    branch = str(build_meta.get("branch") or "").strip()
    result_raw = str(build_meta.get("result") or "").strip()
    result_label = result_raw[:1].upper() + result_raw[1:] if result_raw else ""
    def_id = build_meta.get("definition_id")
    completed_str = _format_completed_date(build_meta.get("finish_time"))

    header_link = f" — [Final Authenticator build]({build_url})" if build_url else ""
    meta_lines: list[str] = []
    if result_label:
        meta_lines.append(f"- Build result: {result_label}")
    if def_id:
        meta_lines.append(f"- Pipeline: AndroidBuild-1ES ({def_id})")
    if build_num:
        meta_lines.append(f"- Pipeline run number: {build_num}")
    if branch:
        meta_lines.append(f"- Release branch: `{branch}`")
    if commit:
        meta_lines.append(f"- Built commit: `{commit}`")
    if completed_str:
        meta_lines.append(f"- Completed: {completed_str}")
    meta_block = ("\n" + "\n".join(meta_lines) + "\n") if meta_lines else "\n"

    # Release Payload intro + Authenticator / DID sections
    intro_parts: list[str] = []
    base_branch = manifest.get("baseline_branch")
    base_commit = manifest.get("baseline_commit")
    if commit and base_branch and base_commit:
        intro_parts.append(
            f"This draft reflects source changes at commit `{commit}`, compared against the "
            f"previous successful dated release baseline, `{base_branch}` at commit `{base_commit}`."
        )
    reachable = manifest.get("reachable_commit_count")
    if isinstance(reachable, int):
        intro_parts.append(
            f"The comparison contains {reachable} reachable commits before generated-localization "
            "filtering and PR deduplication. Entries below preserve source PR titles; inclusion "
            "does not imply feature-rollout approval."
        )
    intro_block = ("\n\n".join(intro_parts) + "\n\n") if intro_parts else ""

    general = list(manifest.get("general") or ())
    did = list(manifest.get("did") or ())
    auth_lines = "\n".join(_format_pr_bullet(e, web_base) for e in general) or "_No Authenticator PRs derived._"
    did_lines = "\n".join(_format_pr_bullet(e, web_base) for e in did) or "_No DID / Verified ID PRs derived._"

    # SDKs table
    sv = getattr(context.release, "versions", None) or {}
    sdk_rows = "\n".join(f"| {label} | {sv.get(key) or '_TBD_'} |" for key, label in CONFIG["sdks"])
    comms_note = _sdk_comms_note(context)

    # Feature flags table
    fc = manifest.get("flight_changes") or {}
    added_flights = list(fc.get("added") or ())
    changed_flights = list(fc.get("default_changed") or ())
    all_entries = [*general, *did]

    flag_parts: list[str] = [
        "Defaults below are compiled fallback values from `EcsFlight.kt`, not live ECS allocations "
        "or approval to enable a feature. Feature owners must separately confirm production targeting, "
        "rollout timing, monitoring and rollback criteria.",
    ]
    if added_flights:
        rows = [
            "| ECS key | Code default | Description / rollout notes |",
            "|---|---|---|",
        ]
        for fl in added_flights:
            key = str(fl.get("key") or fl.get("name") or "").strip()
            default = str(fl.get("default") or "").strip()
            hint = _flight_pr_hint(key, all_entries) or "_Feature owner: add rollout notes._"
            rows.append(f"| `{key}` | `{default}` | {hint.replace('|', '/')} |")
        flag_parts.append("\n".join(rows))
    else:
        flag_parts.append("_No newly added `EcsFlight.kt` keys detected in this release comparison._")

    if changed_flights:
        c_rows = [
            "### Compiled Default Changes",
            "",
            "| ECS key | Previous default | New default |",
            "|---|---|---|",
        ]
        for fl in changed_flights:
            key = str(fl.get("key") or fl.get("name") or "").strip()
            prev_d = str(fl.get("previous_default") or "").strip()
            new_d = str(fl.get("default") or "").strip()
            c_rows.append(f"| `{key}` | `{prev_d}` | `{new_d}` |")
        flag_parts.append("\n".join(c_rows))
    else:
        flag_parts.append("No changes to existing compiled defaults were detected in this release comparison.")

    flag_parts.append(
        "Production ECS audiences, percentages and activation dates have not been verified here. "
        "Default-on additions still require release-owner review; flighted E2E settings do not "
        "establish production rollout settings."
    )
    flags_block = "\n\n".join(flag_parts)

    return (
        f"# App Version\n\n"
        f"**{version}**{header_link}\n"
        f"{meta_block}\n"
        f"# Release Payload\n\n"
        f"{intro_block}"
        f"## Authenticator\n\n"
        f"{auth_lines}\n\n"
        f"## DID / Verified ID\n\n"
        f"{did_lines}\n\n"
        f"---\n\n"
        f"# Auth Client Android SDKs\n\n"
        f"## Release: {_month_year(context)}\n\n"
        f"Published SDK versions:\n\n"
        f"| Component | Version |\n"
        f"|---|---|\n"
        f"{sdk_rows}\n\n"
        f"{comms_note}\n\n"
        f"Final Authenticator ingestion of these SDK versions must be verified against the "
        f"successful final app build; SDK publication alone does not establish app ingestion.\n\n"
        f"---\n\n"
        f"# Sign-offs\n\n"
        f"| Area | Sign-off |\n"
        f"|---|---|\n"
        f"| Broker Library / Authenticator | _Add sign-off._ |\n"
        f"| DID / Verified ID | _Add sign-off._ |\n\n"
        f"# Expected Feature Flags Rollouts\n\n"
        f"{flags_block}\n"
    )


def compose_payload(context):
    """Resolve everything and render the payload markdown. Returns (ok, plan, detail) where
    plan = {content, page_name, page_path, url, version, build_url, pr_count, did_pr_count, flight_count}.
    Read-only."""
    build_meta, d = _auth_build_meta(context)
    if not build_meta or not build_meta.get("version"):
        return (False, None, f"couldn't resolve the Authenticator version ({d})")
    manifest, dm = _resolve_manifest(context, build_meta)
    if manifest is None:
        return (False, None, f"couldn't derive the release change manifest ({dm})")
    content = _render(context, build_meta, manifest)
    path = page_path(context)
    general = list(manifest.get("general") or ())
    did = list(manifest.get("did") or ())
    fc = manifest.get("flight_changes") or {}
    flight_count = len(fc.get("added") or ()) + len(fc.get("default_changed") or ())
    return (True, {
        "content": content,
        "page_name": page_name(context),
        "page_path": path,
        "url": wiki_url(path),
        "version": build_meta["version"],
        "build_url": build_meta.get("build_url"),
        "pr_count": len(general) + len(did),
        "did_pr_count": len(did),
        "flight_count": flight_count,
    }, "")


def build(context: StepContext):
    fail = context.input("fail", MISSING)
    if fail is not MISSING:
        return Blocked(f"wiki_payload: {fail}")

    ok, plan, detail = compose_payload(context)
    if not ok:
        hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
        return Blocked(f"wiki_payload: {detail}{hint}.")

    exists = context.services.repositories.wiki_page_exists(
        CONFIG["org"], CONFIG["project"], CONFIG["wiki"], plan["page_path"]
    )
    if type(exists) is not bool:
        return Blocked("wiki_payload: page existence is unknown; inspect access before reviewing a write.")
    verb = "update" if exists else "create"
    summary = (
        f"{verb.capitalize()} the '{plan['page_name']}' payload wiki page — App Version "
        f"{plan['version']}, {plan['pr_count']} PR(s) ({plan['did_pr_count']} DID), "
        f"{plan['flight_count']} ECS flight change(s), and SDK version table."
    )
    return NeedsSkill(
        tool="create-payload-wiki",
        payload={
            "release": context.release.release_id,
            "plan": {
                "page_name": plan["page_name"],
                "page_path": plan["page_path"],
                "url": plan["url"],
                "version": plan["version"],
                "pr_count": plan["pr_count"],
                "did_pr_count": plan["did_pr_count"],
                "flight_count": plan["flight_count"],
                "action": verb,
                "content": plan["content"],
            },
            "followup_command": (
                f"create-payload-wiki --release {context.release.release_id} "
                "--execute --auto-approve --executor payload-wiki-automation"),
            "execution_instructions": (
                "Run the checked command with --execute --auto-approve. It recomputes the "
                "current page plan, checkpoints its hash, and fences one ETag-guarded wiki write."),
        },
        record_as=ID,
        summary=summary,
        note=f"{verb} payload page '{plan['page_name']}' ({plan['pr_count']} PRs, {plan['flight_count']} flights)",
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
         "Payloads History'. Auto-fills `# App Version` (with build metadata from `AndroidBuild-1ES` "
         'def 355246), `# Release Payload` (exact commit diff vs the previous dated release, split '
         'into clickable `## Authenticator` and `## DID / Verified ID` PR links), `# Auth Client '
         'Android SDKs` (Markdown version table including Common4j), `# Sign-offs` table, and '
         '`# Expected Feature Flags Rollouts` (auto-diffed from `EcsFlight.kt`).\n',
 'who': 'Automated by Release Console (Auto-Drain) — performs an ETag-guarded create/update write; '
        'the release owner adds final sign-off mentions and feature-owner rollout notes afterward.\n',
 'where': ["Wiki: IdentityWiki / IdentityWiki.wiki → 'Monthly Releases Payloads History'",
           "Page: '<Ship Month> <Year> Release' (prefixed with `[TEST] ` in test profile)",
           'Inputs: state.pipeline_runs.final_auth (def 355246) + release_change_manifest + EcsFlight.kt diff'],
 'how': 'Runs automatically once `identify_auth_build` completes. If the page already exists, it is '
        'updated with an ETag precondition check; otherwise it is created. Under `active_profile: test`, '
        'the page name is prefixed with `[TEST] ` so production history pages are never overwritten. '
        'If blocked, check IdentityWiki access and click **Retry Step**.\n',
 'consequences': 'Creates or updates the IdentityWiki payload page for this release month.\n',
 'faqs': [{'q': 'Why does this run in Phase 5 instead of Phase 0?',
           'a': 'Running once at rollout start — when the Authenticator version, commit, merged PRs, '
                'ECS flight diffs, and SDK versions are all final — fills the page in one pass instead of seeding an empty placeholder.'},
          {'q': 'Is the whole page auto-filled?',
           'a': 'App Version metadata, categorized clickable PRs (`Authenticator` vs `DID / Verified ID`), '
                'SDK table, and `EcsFlight.kt` feature-flag diff table are auto-filled; sign-off mentions '
                'and rollout notes can be refined by hand afterward.'}]}
