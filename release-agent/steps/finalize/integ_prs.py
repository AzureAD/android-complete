"""Step: `integ_prs` — auto-create the release integration/freeze PRs (Phase 4, finalize, F2).

After `orchestrator_finalization` verifies that the orchestrator reached the
GitHub release-notes gate and captured the final build outputs, this step opens
the EIGHT PRs that the release owner previously opened by hand — 2 per repo
across 4 repos / 3 hosts:

  A. FREEZE      working/release/<v> -> release/<v>          (clean direct merge)
  B. INTEGRATION release-integration/<v> -> dev | working    (curated: see below)

For the INTEGRATION PRs the step also "helps the human": it brings the RI branch
up to date with the target, reverts build.gradle changes (so the target stays
DYNAMIC — only version + changelog transfer), and surfaces any remaining conflict
for a person. One shared PBI is created and referenced (AB#<id>) in every PR body.

This step is CHECKED-AUTO: `build()` only READS — it computes the full plan (branch
existence, existing-vs-new PR detection, per-RI edit analysis) and returns it for
review. The actual writes (create PBI, edit RI, open PRs, add labels) happen in the
`create-integration-prs` command. The automation executes with `--auto-approve`, which
checkpoints the current plan hash and each attempted/verified operation. The same
command reconciles saved receipts and reviews only remaining work; unknown outcomes hold.

Step defaults (`step_defaults` / offline scenarios):
  versions : dict repo->version, e.g. {msal: "8.4.2"} — override state.versions.
  branches : dict repo->{wr,r,ri,target} — override computed branch names.
  repos    : list of repo keys to include (default all) — e.g. ["msal"].
  pbi      : PBI work-item id to reference (skip creating one); "skip" = omit AB# line.
"""
from __future__ import annotations
from collections.abc import Mapping

from orchestrator.step_context import StepContext, thaw

from orchestrator.outcomes import Done, InProgress, NeedsSkill, Blocked
from orchestrator.step_context import MISSING
from tools import pipelines as PL
from tools.coordinates import coords

ID = "integ_prs"
KIND = "auto_write"
NAME = 'Auto-create integration PRs'
REQUIRED_TOOLS = ('gh', 'az')
POLLABLE = True
WRITE_COMMAND = "create-integration-prs"

# The authenticator repo lives in msazure/One; its coordinates come from coordinates.yaml.
_AUTH_REPO = coords.repo("authenticator")

# Shared branch prefixes (authenticator overrides wr_prefix + target below).
RELEASE_PREFIX = "release/"
WORKING_PREFIX = "working/release/"
INTEG_PREFIX = "release-integration/"

# The 4 release repos. `tool` selects the PR backend: 'gh' (github.com / GHE) or 'ado'.
# `gh_repo` is what we pass to `gh --repo` (bare owner/repo = github.com; host/owner/repo = GHE).
CONFIG = {
    "common": {
        "name": "common", "dir": "common", "tool": "gh",
        "gh_repo": "AzureAD/microsoft-authentication-library-common-for-android",
        "target": "dev", "labels": ["skip-coverage-check", "Skip-Consumers-Check", "changelog:none"],
    },
    "msal": {
        "name": "msal", "dir": "msal", "tool": "gh",
        "gh_repo": "AzureAD/microsoft-authentication-library-for-android",
        "target": "dev", "labels": ["skip-coverage-check", "changelog:none"],
    },
    "broker": {
        "name": "broker", "dir": "broker", "tool": "gh",
        "gh_repo": "msft.ghe.com/security/ad-accounts-for-android",
        "target": "dev", "labels": ["skip-coverage-check", "changelog:none"],
    },
    "authenticator": {
        "name": "authenticator", "dir": "authenticator", "tool": "ado",
        "ado": {"org": _AUTH_REPO["org"].rstrip("/") + "/", "project": _AUTH_REPO["project"],
                "repository": _AUTH_REPO["name"]},
        # authenticator's mainline is `working` (not dev) and its WR prefix is hyphenated.
        "target": "working", "wr_prefix": "working-release/", "labels": [],
    },
}

REPO_ORDER = ["common", "msal", "broker", "authenticator"]

# --------------------------------------------------------------------------- helpers
def _selected_repos(context):
    sel = context.input("repos", MISSING)
    if sel is not MISSING and sel:
        keys = list(sel)
    else:
        targets = getattr(context.release, "targets", None)
        if targets is not None:
            keys = []
            if "sdk" in targets:
                keys.extend(["common", "msal", "broker"])
            if "authenticator" in targets:
                keys.append("authenticator")
        else:
            keys = list(REPO_ORDER)
    return [k for k in REPO_ORDER if k in keys]

def _versions(context):
    """repo_key -> version. SOURCE OF TRUTH is state.versions (populated at Phase 2 by
    build_verify.orchestrator_health). A `versions` input overrides discovery;
    discover_versions is only a last-resort fallback if state has none yet (it shouldn't,
    since integ_prs runs in Phase 4, well after Phase 2)."""
    v = context.input("versions", MISSING)
    if v is not MISSING and v:
        return dict(v)
    if getattr(context.release, "versions", None):
        return {k: val for k, val in context.release.versions.items() if val}
    try:
        ok, versions, _detail = context.services.pipelines.discover_versions(
            PL.ENGINEERING_ORG, PL.ENGINEERING_PROJECT, getattr(context.release, "release_id", ""))
    except Exception:  # noqa: BLE001 — never crash the engine on a network hiccup
        return {}
    return {k: val for k, val in (versions or {}).items() if val} if ok else {}

def _branches(context, repo_key, cfg, version):
    """Resolve the {wr, r, ri, target} branch names for a repo, honoring a `branches` input
    override. For authenticator, state stores its release BRANCH (release/YYYY/MM/DD) rather
    than a semver, so strip the 'release/' prefix to get the branch token."""
    ov = (context.input("branches", MISSING) or {})
    ov = ov.get(repo_key, {}) if isinstance(ov, Mapping) else {}
    wr_prefix = cfg.get("wr_prefix", WORKING_PREFIX)
    token = version
    if repo_key == "authenticator" and version and str(version).startswith(RELEASE_PREFIX):
        token = str(version)[len(RELEASE_PREFIX):]     # release/2026/08/22 -> 2026/08/22
    return {
        "wr": ov.get("wr", f"{wr_prefix}{token}"),
        "r": ov.get("r", f"{RELEASE_PREFIX}{token}"),
        "ri": ov.get("ri", f"{INTEG_PREFIX}{token}"),
        "target": ov.get("target", cfg["target"]),
    }

def _pbi_ref(context):
    """(mode, value) — how the PBI is referenced. ('existing', id) reuses an id;
    ('skip', None) omits the AB# line; ('create', None) means the command must create one."""
    p = context.input("pbi", MISSING)
    if p is MISSING:
        return ("create", None)
    if str(p).lower() == "skip":
        return ("skip", None)
    return ("existing", str(p))

def _title(kind, version):
    return (f"Release integration/{version}" if kind == "integration"
            else f"Working/release/{version}")

def pr_body(repo_key, kind, br, pbi_id):
    """PR description skeleton (owner fills details later). Includes the shared PBI ref:
    `AB#<id>` on GitHub/GHE PRs and `WIClose: <ado-url>/_workitems/edit/<id>` on ADO PRs."""
    is_ado = (CONFIG.get(repo_key) or {}).get("tool") == "ado"
    if pbi_id and is_ado:
        pbi_url = f"{PL.ENGINEERING_ORG.rstrip('/')}/{PL.ENGINEERING_PROJECT}/_workitems/edit/{pbi_id}"
        ab = f"\nWIClose: {pbi_url}\n"
    elif pbi_id:
        ab = f"\nAB#{pbi_id}\n"
    else:
        ab = "\n"
    if kind == "integration":
        what = (f"Merge `{br['ri']}` into `{br['target']}` to bring this release's version "
                f"+ changelog back. build.gradle changes are reverted so `{br['target']}` "
                f"stays dynamic.")
        checks = ("- [x] RI brought up to date with target\n"
                  "- [x] build.gradle reverted (dynamic preserved)\n"
                  "- [ ] <add details>")
    else:
        what = f"Merge `{br['wr']}` into `{br['r']}` to freeze & tag the release (direct merge)."
        checks = "- [ ] <add details>"
    return (f"## {repo_key} — {'Integration' if kind=='integration' else 'Freeze'}\n"
            f"{ab}\n### What this PR does\n{what}\n\n"
            f"### Release Orchestrator automation (release-agent · integ_prs)\n{checks}\n\n"
            f"<!-- Release-Orchestrator-generated. Edit freely. -->\n")

def _auth_direct_release_info(context) -> tuple[bool, bool, str | None]:
    """Return `(direct_release_branch, integration_needed, release_commit)` from `finalize.cut_ri_branch`."""
    try:
        cut = context.evidence.step("finalize", "cut_ri_branch")
        data = thaw(cut.data) if cut and cut.data else {}
    except Exception:  # noqa: BLE001
        data = {}
    if not isinstance(data, Mapping) or not data.get("direct_release_branch"):
        return False, True, None
    return True, bool(data.get("integration_needed", True)), str(data.get("release_commit") or "").strip() or None


def _repo_pr_specs(context, repo_key, br):
    """Return the required `[(kind, head, base), ...]` PR specs for `repo_key`."""
    if repo_key == "authenticator":
        direct, integration_needed, _sha = _auth_direct_release_info(context)
        if direct:
            return [("integration", br["ri"], br["target"])] if integration_needed else []
    return [("freeze", br["wr"], br["r"]), ("integration", br["ri"], br["target"])]


# --------------------------------------------------------------------------- planning
def _plan_repo(context, repo_key, version):
    """Read-only plan for one repo: resolve branches, check existence, detect existing PRs,
    and (for gh repos) analyze the RI edit. Returns a dict (never raises)."""
    cfg = CONFIG[repo_key]
    br = _branches(context, repo_key, cfg, version)
    specs = _repo_pr_specs(context, repo_key, br)
    required_roles = set()
    for kind, _head, _base in specs:
        if kind == "freeze":
            required_roles.update(("wr", "r"))
        else:
            required_roles.update(("ri", "target"))
    out = {"key": repo_key, "tool": cfg["tool"], "version": version, "branches": br,
           "labels": cfg.get("labels", []), "prs": [], "notes": [], "required_roles": sorted(required_roles)}

    # branch existence (git ls-remote against the on-disk clone)
    exists = {}
    for role in ("wr", "r", "ri", "target"):
        if role not in required_roles:
            continue
        ok, present, detail = context.services.repositories.remote_branch_exists(cfg["dir"], br[role])
        exists[role] = present if ok else None
        if not ok:
            out["notes"].append(f"branch check failed for {br[role]}: {detail}")
    out["branch_exists"] = exists

    for kind, head, base in specs:
        pr = {"kind": kind, "head": head, "base": base,
              "title": _title(kind, version), "labels": cfg.get("labels", []),
              "head_exists": exists.get("wr" if kind == "freeze" else "ri"),
              "base_exists": exists.get("r" if kind == "freeze" else "target"),
              "existing": None}
        # existing-PR detection (idempotency) — tool-specific.
        if cfg["tool"] == "gh":
            ok, found, detail = context.services.repositories.gh_find_open_pr(cfg["gh_repo"], head, base)
        else:
            a = cfg["ado"]
            ok, found, detail = context.services.repositories.az_find_open_pr(a["org"], a["project"], a["repository"],
                                                   head, base)
        pr["existing"] = found if ok else None
        if not ok:
            pr["note"] = f"PR lookup failed: {detail}"
        # RI edit analysis (read-only) — same local-git logic for every host.
        if kind == "integration" and exists.get("ri") and exists.get("target"):
            pr["ri_analysis"] = _ri_analysis(context, cfg["dir"], head, base)
        out["prs"].append(pr)
    return out

def _ri_analysis(context, dir_name, ri, target):
    """Read-only 'what would the RI edit do' summary."""
    a = {}
    okb, n, _d = context.services.repositories.behind_count(dir_name, ri, target)
    a["behind_target"] = n if okb else None
    okg, files, _d2 = context.services.repositories.gradle_diff_files(dir_name, ri, target)
    a["gradle_to_revert"] = files if okg else None
    okm, conflicts, _d3 = context.services.repositories.merge_conflict_preview(dir_name, ri, target)
    # conflicts that are NOT just build.gradle are the ones a human must resolve.
    if okm:
        gradle = set(files or [])
        a["conflicts"] = conflicts
        a["human_conflicts"] = [c for c in conflicts if c not in gradle]
    else:
        a["conflicts"] = None
        a["human_conflicts"] = None
    return a

def plan(context):
    """Full read-only preview across all selected repos."""
    pbi_mode, pbi_id = _pbi_ref(context)
    versions = _versions(context)
    repos = []
    missing = []
    for key in _selected_repos(context):
        v = versions.get(key)
        if not v:
            repos.append({"key": key, "tool": CONFIG[key]["tool"], "version": None,
                          "notes": ["no version resolved (provide via `versions` step_defaults or "
                                    "orchestrator vars)"], "prs": []})
            missing.append(f"{key}: version")
            continue
        rp = _plan_repo(context, key, v)
        repos.append(rp)
        # a branch that must exist but doesn't -> not ready yet
        for role, label in (("wr", "working/release"), ("r", "release"),
                            ("ri", "release-integration"), ("target", rp["branches"]["target"])):
            if rp.get("branch_exists", {}).get(role) is False:
                missing.append(f"{key}: {rp['branches'][role]}")
    return {"pbi_mode": pbi_mode, "pbi_id": pbi_id, "versions": versions,
            "repos": repos, "missing": missing, "ready": not missing}

def build(context: StepContext):
    if not _versions(context):
        return Blocked(
            "integ_prs: no release versions resolved. Provide them via `step_defaults` `versions` "
            "(e.g. {msal: '8.4.2'}) for rehearsals, or wait for orchestrator version discovery.")

    p = plan(context)
    if not p["ready"]:
        return InProgress(
            "integ_prs: not all required branches are visible yet — "
            f"missing: {', '.join(p['missing'])}. Re-checking on the next poll.", poll_in_min=15)

    n_new = sum(1 for r in p["repos"] for pr in r["prs"] if not pr.get("existing"))
    n_reuse = sum(1 for r in p["repos"] for pr in r["prs"] if pr.get("existing"))
    if n_new == 0 and n_reuse == 0:
        _direct, _int_needed, rel_sha = _auth_direct_release_info(context)
        sha_note = f" (at {rel_sha[:8]})" if rel_sha else ""
        return Done(
            f"No freeze or integration PRs needed — release branch was cut directly from validated "
            f"working-release{sha_note} with no RC-only commits to integrate back to `working`."
        )
    summary = (f"Open the release integration/freeze PRs "
               f"({n_new} to create, {n_reuse} already open) across "
               f"{len(p['repos'])} repo(s).")
    return NeedsSkill(
        tool="create-integration-prs",
        payload={
            "release": context.release.release_id,
            "plan": p,
            "followup_command": (
                f"create-integration-prs --release {context.release.release_id} "
                "--execute --auto-approve --executor integration-pr-automation"),
            "execution_instructions": (
                "Run the checked command with --execute --auto-approve. It recomputes the "
                "remaining plan, checkpoints each mutation, and retains verified work across "
                "interruptions. Rerun this same command after drift; unknown outcomes stay held."),
            "_gather": {"preview": render_preview(p)},
        },
        record_as=ID,
        summary=summary,
        note=f"{n_new} PRs to open, {n_reuse} already open",
        outbound=True,
    )

def render_preview(p) -> str:
    """Human-readable dry-run preview of the whole plan."""
    lines = ["integ_prs -- PREVIEW (read-only; no branches touched, no PRs opened)"]
    if p["pbi_mode"] == "create":
        lines.append("PBI:      would CREATE one shared PBI and reference it in every PR body")
    elif p["pbi_mode"] == "existing":
        lines.append(f"PBI:      reuse AB#{p['pbi_id']} in every PR body")
    else:
        lines.append("PBI:      (skipped -- no AB# line)")
    for r in p["repos"]:
        head = f"\n{r['key']} ({r['tool']})  version={r.get('version')}"
        lines.append(head)
        for note in r.get("notes", []):
            lines.append(f"  ! {note}")
        for pr in r.get("prs", []):
            tag = (f"REUSE #{pr['existing']['number']}" if pr.get("existing")
                   else "NEW")
            lbl = (" labels: " + ", ".join(pr["labels"])) if pr.get("labels") else ""
            lines.append(f"  {pr['kind']:<11} {pr['head']} -> {pr['base']}   [{tag}]{lbl}")
            if pr.get("note"):
                lines.append(f"      ! {pr['note']}")
            a = pr.get("ri_analysis")
            if a:
                behind = a.get("behind_target")
                grad = a.get("gradle_to_revert")
                hc = a.get("human_conflicts")
                lines.append(
                    f"      RI edit: behind target by {behind if behind is not None else '?'} "
                    f"commit(s); revert {len(grad) if grad is not None else '?'} build.gradle; "
                    f"human conflicts: {len(hc) if hc is not None else '?'}")
                for c in (hc or [])[:5]:
                    lines.append(f"        !! conflict: {c}")
    if not p["ready"]:
        lines.append(f"\nNOT READY — missing: {', '.join(p['missing'])}")
    return "\n".join(lines)

def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    import re as _re
    from orchestrator.remediation import RemediationSpec

    if connector_error:
        return None
    low = (reason or "").lower()
    if "merge conflict" in low or "human conflict" in low:
        m = _re.search(
            r"(?:Merge conflicts require human resolution|Human conflicts):\s*([^\[\n]+?)(?:\s*\[([^:\]]+):\s*([^\]]+)\])?\s*$",
            reason or "",
        )
        files = m.group(1).strip() if m else ""
        repo = m.group(2).strip() if (m and m.group(2)) else ""
        branch_pair = m.group(3).strip() if (m and m.group(3)) else ""
        head_branch = branch_pair.split("->", 1)[0].strip() if "->" in branch_pair else "release-integration/*"
        file_ref = f"`{files}`" if files else "a non-Gradle file"
        target_ref = (
            f"**{repo}** (`{branch_pair.replace('->', '→')}`)"
            if repo and branch_pair else "one of the `release-integration/*` branches"
        )
        return RemediationSpec(
            category="merge_conflict",
            system="Release-Integration Git Merge Conflict",
            headline=f"{target_ref} has a non-Gradle merge conflict on {file_ref}.",
            steps=(
                f"Click **Retry Step** to open all 8 PRs now — clean repos auto-sync, and {repo or 'the conflicted repo'}'s PR opens with a conflict warning banner so you can resolve {file_ref} directly on the PR.",
                f"Or resolve {file_ref} on `{head_branch}` first, push, and click **Retry Step**.",
            ),
            recommended_actions=("retry_step", "diagnose_ai"),
        )
    if "missing release version" in low or "no versions" in low:
        return RemediationSpec(
            category="missing_versions",
            system="Release Version State",
            headline="Release versions are missing from release state.",
            steps=(
                "Verify Phase 2 `orchestrator_health` populated `state.versions` for Common, MSAL, Broker, and Authenticator.",
                "Click **Retry Step** once versions are present.",
            ),
            recommended_actions=("retry_step", "diagnose_ai"),
        )
    return RemediationSpec(
        category="domain_blocker",
        system="Release Integration PR Automation",
        headline="Could not plan or create all 8 Freeze and Release-Integration PRs.",
        steps=(
            "Review the failure reason in **Latest Activity** below (or click **Diagnose with AI**).",
            "Resolve the issue and click **Retry Step**.",
        ),
        recommended_actions=("open_link", "retry_step", "diagnose_ai"),
    )


KNOWLEDGE = {'summary': 'Auto-open the 8 release integration/freeze PRs across the 4 repos (2 per repo).',
 'what': 'Once `orchestrator_finalization` succeeds, this step opens 2 PRs per repo for '
         'common, msal, broker, and authenticator — (A) FREEZE working/release/<v> -> '
         "release/<v>, and (B) INTEGRATION release-integration/<v> -> dev (or 'working' for "
         'authenticator). For the integration PRs it also brings the RI branch up to date with '
         'the target and REVERTS build.gradle so the target stays dynamic (only version + '
         'changelog transfer); if a non-build.gradle conflict remains on one repo, auto-sync '
         'is skipped for that branch while all PRs are still opened with a conflict warning '
         'banner for human resolution.\n',
 'trigger': 'Runs only after `orchestrator_finalization` verifies that the Release '
            'Orchestrator reached the GitHub release-notes gate and captured the final build '
            'outputs. It independently confirms every required source and target branch exists '
            'before offering the checked write preview.\n',
 'who': 'Automated by Release Console (Auto-Drain) — creates one shared ADO PBI (referenced via '
        '`AB#<id>` on GitHub/GHE PRs and `WIClose: <PBI URL>` on Authenticator ADO PRs), syncs '
        'clean `release-integration/*` branches, and opens all 8 PRs hands-free.\n',
 'where': ['common: github.com/AzureAD/microsoft-authentication-library-common-for-android',
           'msal: github.com/AzureAD/microsoft-authentication-library-for-android',
           'broker: msft.ghe.com/security/ad-accounts-for-android',
           'authenticator: msazure/One AD-MFA-phonefactor-phoneApp-android (target = working)'],
 'how': 'Runs automatically once `orchestrator_finalization` completes. Applies '
        '`skip-coverage-check` and `changelog:none` on all GitHub/GHE PRs (plus '
        '`Skip-Consumers-Check` on `common`), and includes `WIClose: <PBI URL>` on Authenticator '
        'ADO PRs. Existing open `head -> base` PRs are reused idempotently (labels ensured). '
        'If interrupted or blocked, click **Retry Step** (or **Resume & Reconcile Execution**) — '
        'saved receipts prevent duplicating already-created PRs or PBIs.\n',
 'consequences': 'Creates one shared ADO PBI, pushes merged/Gradle-reverted commits to clean '
                 '`release-integration/*` branches (CAS `--force-with-lease`, never overwriting '
                 'concurrent edits), and opens real PRs on github.com, GHE, and Azure DevOps. '
                 'All Git operations run in an isolated bare object database so local checkouts '
                 'stay untouched. If an RI branch has a non-Gradle conflict, auto-push is skipped '
                 'for that branch and the PR is still opened with a conflict warning banner.\n',
 'faqs': [{'q': 'Why does it revert build.gradle?',
           'a': 'The RI branch is cut from the working-release branch, so it carries the '
                "release's PINNED build.gradle. dev/working must stay DYNAMIC, so the step "
                "restores the target's build.gradle and transfers only the version bump + "
                'changelog.'},
          {'q': 'What if there are real conflicts?',
           'a': 'Gradle, submodule, and standard `changelog.txt` conflicts are resolved '
                'deterministically. For any other conflicting file, auto-push is skipped on that '
                'branch (so no code is ever guessed or overwritten), all 8 PRs are still opened, '
                'and the conflicted PR includes a warning banner listing the files to resolve '
                'before merging.'},
          {'q': 'Will it duplicate a PR I already opened?',
           'a': 'No. It looks for an open PR with the same head->base first and reuses it '
                '(just ensuring labels).'}]}
