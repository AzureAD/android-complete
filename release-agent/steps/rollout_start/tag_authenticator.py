"""Step: `tag_authenticator` — tag the Auth App release commit (Phase 5, rollout_start; F6).

Once the release has published, permanently mark the Authenticator app's released build by
creating a git tag on its release commit. Deterministic + idempotent, so it's an `agent` step
the engine runs in-process — there is NO preview/execute: it creates the tag when the step is
reached.

WHAT it tags:
  * repo   — the Authenticator app repo (config/coordinates.yaml repos.authenticator; msazure/One,
             AD-MFA-phonefactor-phoneApp-android).
  * build  — the exact final Authenticator build captured by identify_auth_build.
  * commit — that build's sourceVersion on the release branch, not merely the branch head.
  * name   — the captured Auth App version, verified against that build's numeric ADO
             build-tag (e.g. '6.2608.5658'). The auth app does NOT use a 'v' prefix.

The release branch is `state.versions.authenticator` ('release/YYYY/MM/DD', set at Phase 2 by
build_verify.orchestrator_health from the AuthenticatorBranch tag). The tag is LIGHTWEIGHT,
matching the repo's existing release tags.

Idempotent: if the tag already exists AT that commit -> Done; if it exists at a DIFFERENT commit
-> Blocked (a human must reconcile). No release-app build on the branch yet -> Blocked.

Step defaults (`step_defaults` / offline scenarios):
  version : inject the version / tag name (skip the final-build lookup).
  commit  : inject the commit to tag (skip the final-build lookup).
  dry_run : compose the tag but DON'T write it (report what it would do) — safe live testing.
  fail    : force a Blocked with this detail.
"""
from __future__ import annotations

from orchestrator.step_context import StepContext

from orchestrator.outcomes import Done, Blocked
from orchestrator.step_context import MISSING
from tools.coordinates import coords

from orchestrator.authority import WriteOperation

WRITES = (WriteOperation.CREATE_LIGHTWEIGHT_TAG,)
ID = "tag_authenticator"
KIND = "auto_step"
NAME = 'Tag the Authenticator release commit'
REQUIRED_TOOLS = ('az',)
EFFECT_MODE = "idempotent"
EFFECT_RECOVERY = "frozen"

def prepare_effect(context):
    phase_id, _, step_id = (context.step_key or f"rollout_start.{ID}").partition(".")
    execution = context.evidence.step(phase_id, step_id).execution or {}
    if isinstance(execution.get("effect_input"), dict):
        return dict(execution["effect_input"])
    fail = context.input("fail", MISSING)
    if fail is not MISSING:
        return Blocked(f"tag_authenticator: {fail}")
    branch = _auth_release_branch(context) or "unresolved"
    if branch == "unresolved":
        return Blocked("tag_authenticator: no authenticator release branch on state.versions "
                       "('release/YYYY/MM/DD') — run build_verify.orchestrator_health first.")
    target = _resolve_target(context, branch)
    if isinstance(target, Blocked):
        return target
    return {
        "release": context.release.release_id,
        "branch": branch,
        "repository": {
            "org": _REPO["org"],
            "project": _REPO["project"],
            "name": _REPO["name"],
        },
        **target,
    }

def execute(context: StepContext):
    return _apply_target(context, context.effect.execution["effect_input"])

_REPO = coords.repo("authenticator")

def _auth_release_branch(context):
    """The Auth App RELEASE branch ('release/YYYY/MM/DD') from state.versions, or None."""
    return (getattr(context.release, "versions", None) or {}).get("authenticator")

def _tag_url(repository, tag_name):
    return (
        f"{repository['org']}/{repository['project']}/_git/"
        f"{repository['name']}?version=GT{tag_name}"
    )

def build(context: StepContext):
    if context.effect is None:
        raise ValueError("Tagging requires an authorized effect context")
    return execute(context)

def _resolve_target(context, branch):
    # 1) resolve the version + commit (injected, or from the captured final release build)
    version = context.input("version", MISSING)
    commit = context.input("commit", MISSING)
    if version is MISSING or commit is MISSING:
        final = (context.evidence.pipeline_runs or {}).get("final_auth") or {}
        build_id = final.get("authenticator_build_id")
        expected_version = final.get("authenticator_version")
        if not build_id or not expected_version:
            return Blocked(
                "tag_authenticator: final Authenticator build evidence is missing — "
                "run rollout_start.identify_auth_build first."
            )
        ok, info, detail = context.services.pipelines.find_final_auth_build(
            branch, build_id=build_id
        )
        if not ok:
            hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
            return Blocked(f"tag_authenticator: couldn't resolve the Auth App version "
                           f"({detail}){hint}.")
        if not info:
            return Blocked(f"tag_authenticator: {detail} — the final Authenticator build is not ready.")
        if str(info.get("build_id")) != str(build_id):
            return Blocked(
                f"tag_authenticator: resolved build {info.get('build_id')} does not match "
                f"captured final build {build_id}."
            )
        if str(info.get("version")) != str(expected_version):
            return Blocked(
                f"tag_authenticator: captured final version {expected_version} does not match "
                f"build {build_id} tag {info.get('version')}."
            )
        version = info["version"] if version is MISSING else version
        commit = info["commit"] if commit is MISSING else commit

    return {
        "tag": str(version).strip(),
        "commit": str(commit).strip(),
        "dry_run": str(context.input("dry_run", "")).lower() in ("1", "true", "yes"),
    }

def _apply_target(context, target):
    tag = target["tag"]
    commit = target["commit"]
    repository = target.get("repository") or _REPO
    links = [{"name": f"Auth tag {tag}", "url": _tag_url(repository, tag)}]

    # 2) dry-run (personal live testing) — compose without writing
    if target.get("dry_run"):
        return Done(f"[dry-run] Would tag {repository['name']} commit {commit[:8]} as '{tag}' "
                    f"(no write).", links=links)

    from orchestrator import environment as env_mod
    if not env_mod.allow_prod_writes_in_test():
        prof_name = env_mod.active_profile_name()
        return Blocked(
            f"tag_authenticator: active_profile is '{prof_name}' — refusing to push lightweight "
            f"git tag '{tag}' to production repo {repository['name']}. Switch to `prod` profile, "
            "set step `dry_run: true`, or set `allow_prod_writes_in_test: true` in `environment.local.yaml`.",
            links=links,
        )

    # 3) create the lightweight tag (idempotent)
    ok, res, detail = context.effect.services.create_lightweight_tag(
        repository["org"],
        repository["project"],
        repository["name"],
        tag,
        commit,
    )
    if not ok:
        return Blocked(f"tag_authenticator: couldn't create tag '{tag}' on {repository['name']} "
                       f"({detail}).", links=links)
    if res.get("created"):
        return Done(f"Tagged the Auth App release: '{tag}' \u2192 commit {commit[:8]} in "
                    f"{repository['name']}.", links=links)
    # already existed — idempotent pass ONLY if it points at the same commit
    if res.get("objectId") == commit:
        return Done(f"Auth App release already tagged: '{tag}' \u2192 commit {commit[:8]} "
                    f"(idempotent).", links=links)
    return Blocked(f"tag_authenticator: tag '{tag}' already exists but points at "
                   f"{str(res.get('objectId'))[:8]}, not the release commit {commit[:8]}. "
                   f"A human must reconcile (delete/repoint the tag) before this can pass.",
                   links=links)

def remediation_hint(release_id: str, reason: str, *, connector_error: bool = False):
    from orchestrator.remediation import RemediationSpec

    if connector_error:
        return None
    low = (reason or "").lower()
    if "already exists" in low and "different" in low or "points at" in low:
        return RemediationSpec(
            category="domain_blocker",
            system="Authenticator Git Repo (AD-MFA-phonefactor-phoneApp-android)",
            headline="The Authenticator release tag already exists on a different commit.",
            steps=(
                "Open the linked tag in `msazure/One` and verify which commit is the true released build.",
                "Delete or repoint the conflicting tag if safe, then click **Retry Step**.",
            ),
            recommended_actions=("open_link", "retry_step", "diagnose_ai"),
        )
    return RemediationSpec(
        category="domain_blocker",
        system="Authenticator Git Repo (AD-MFA-phonefactor-phoneApp-android)",
        headline="Could not create the Authenticator release git tag.",
        steps=(
            "Verify `identify_auth_build` recorded the `AndroidBuild-1ES` (355246) build ID, version tag, and commit, and that Azure CLI has push permission to `msazure/One`.",
            "Click **Retry Step** once resolved (or run **Diagnose with AI**).",
        ),
        recommended_actions=("open_link", "retry_step", "diagnose_ai"),
    )


KNOWLEDGE = {'summary': "Create a lightweight git tag with the bare Authenticator version (no 'v' prefix) on the released commit.",
 'what': "Marks the released Authenticator build by creating a lightweight git tag on the exact commit "
         "built by the official `AndroidBuild-1ES` (pipeline 355246) release run (`build.sourceVersion`). "
         "The tag name is the bare numeric app version stamped on that build (e.g. `6.2611.7583` — no `v` prefix).\n",
 'who': 'Automated by Release Console (Auto-Drain) — idempotent write to `msazure/One` '
        '`AD-MFA-phonefactor-phoneApp-android`.\n',
 'where': ['Repo: msazure/One AD-MFA-phonefactor-phoneApp-android',
           "Branch: state.versions.authenticator ('release/YYYY/MM/DD')",
           'Version & commit: captured from AndroidBuild-1ES (def 355246) by identify_auth_build'],
 'how': 'Runs automatically once `identify_auth_build` completes. If the tag already exists on the exact '
        'same commit, it succeeds as an idempotent no-op. If the tag already exists pointing at a '
        'different commit, it blocks so you can reconcile the tag in Azure DevOps before clicking **Retry Step**.\n',
 'consequences': 'Creates a lightweight git tag ref in `AD-MFA-phonefactor-phoneApp-android` (never force-updates an existing tag).\n',
 'faqs': [{'q': "Does the tag use a 'v' prefix?",
           'a': "No. Authenticator release tags use the bare numeric version (e.g. `6.2611.7583`)."},
          {'q': 'Which commit gets tagged — the branch head or the built commit?',
           'a': 'The exact commit (`sourceVersion`) built by the official `AndroidBuild-1ES` (355246) run, '
                'so late commits on the release branch never skew the tag.'},
          {'q': 'Where does the version come from?',
           'a': 'From the numeric version build tag (`6.YYYY.xxxx`) on the `AndroidBuild-1ES` (355246) run captured by `identify_auth_build`.'}]}
