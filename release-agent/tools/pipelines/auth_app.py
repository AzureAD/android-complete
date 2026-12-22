"""Authenticator app (msazure/One) build+UI discovery, release tagging, payload PRs."""
from __future__ import annotations

from tools.coordinates import coords
from tools import pipelines as _pp
from concurrent.futures import ThreadPoolExecutor
import json as _json
import re as _re_mod
from urllib.parse import quote, urlencode


# ============================================================ Authenticator ECS RC
# The Authenticator RC app build + its post-build UI tests live in a DIFFERENT org —
# msazure/One — and are NOT part of the Engineering release-verification chain above
# (the orchestrator cuts the auth working-branch; the build self-triggers off that cut,
# the test self-triggers off the build). So this leg is discovered independently and
# read cross-org via the same az/REST helpers, then evaluated on its OWN quality bar
# (both Firebase suites >= AUTH_UI_PASS_THRESHOLD) — it does NOT feed the MRWP UI gate.
AUTH_ORG = coords.org_url("one")
AUTH_PROJECT = coords.project("one")
AUTH_BUILD_DEF = coords.pipeline_def("auth_build")   # AndroidBuildBroker1ES — RC auth-app build
AUTH_TEST_DEF = coords.pipeline_def("auth_test")     # Authenticator Post-Build UI Tests
AUTH_RELEASE_APP_DEF = coords.pipeline_def("auth_release_app")  # AndroidBuild-1ES — release-branch app build
AUTH_SIGNOFF_DEF = coords.pipeline_def("auth_signoff")  # Android Build Release — Release Sign Off
AUTH_SIGNOFF_STAGE_ID = "Sign_Off"
AUTH_ALPHA_STAGE_ID = "Upload_To_Alpha_GPS"
AUTH_WHATS_NEW_STAGE_ID = "Upload_Whats_New"
AUTH_BETA_STAGE_ID = "Progress_Beta_100"
AUTH_PROD_5_STAGE_ID = "Progress_Prod_5"
AUTH_PROD_25_STAGE_ID = "Progress_Prod_25"
AUTH_PROD_50_STAGE_ID = "Progress_Prod_50"
AUTH_PROD_100_STAGE_ID = "Progress_Prod_100"
AUTH_NGMS_STAGE_ID = "Publish_To_nGMS"

AUTH_SIGNOFF_STAGE_NAME = "Release Sign Off"
AUTH_ALPHA_STAGE_NAME = "Upload Alpha - Google Play"
AUTH_WHATS_NEW_STAGE_NAME = "Upload What's New"
AUTH_BETA_STAGE_NAME = "100% Beta - Play Store"
AUTH_PROD_5_STAGE_NAME = "5% Production - Play Store"
AUTH_PROD_25_STAGE_NAME = "25% Production - Play Store"
AUTH_PROD_50_STAGE_NAME = "50% Production - Play Store"
AUTH_PROD_100_STAGE_NAME = "100% Production - Play Store"
AUTH_NGMS_STAGE_NAME = "Publish to nGMS"

AUTH_STAGE_LABELS = {
    AUTH_SIGNOFF_STAGE_ID: AUTH_SIGNOFF_STAGE_NAME,
    AUTH_ALPHA_STAGE_ID: AUTH_ALPHA_STAGE_NAME,
    AUTH_WHATS_NEW_STAGE_ID: AUTH_WHATS_NEW_STAGE_NAME,
    AUTH_BETA_STAGE_ID: AUTH_BETA_STAGE_NAME,
    AUTH_PROD_5_STAGE_ID: AUTH_PROD_5_STAGE_NAME,
    AUTH_PROD_25_STAGE_ID: AUTH_PROD_25_STAGE_NAME,
    AUTH_PROD_50_STAGE_ID: AUTH_PROD_50_STAGE_NAME,
    AUTH_PROD_100_STAGE_ID: AUTH_PROD_100_STAGE_NAME,
    AUTH_NGMS_STAGE_ID: AUTH_NGMS_STAGE_NAME,
}
_AUTH_STAGE_ALIASES = {
    AUTH_SIGNOFF_STAGE_ID.casefold(): {AUTH_SIGNOFF_STAGE_NAME.casefold(), "releasesignoff"},
    AUTH_ALPHA_STAGE_ID.casefold(): {AUTH_ALPHA_STAGE_NAME.casefold(), "upload alpha", "uploadalpha"},
    AUTH_WHATS_NEW_STAGE_ID.casefold(): {AUTH_WHATS_NEW_STAGE_NAME.casefold(), "uploadwhatsnew"},
    AUTH_BETA_STAGE_ID.casefold(): {AUTH_BETA_STAGE_NAME.casefold(), "betaplaystore"},
    AUTH_PROD_5_STAGE_ID.casefold(): {AUTH_PROD_5_STAGE_NAME.casefold(), "prod 5%", "5% production"},
    AUTH_PROD_25_STAGE_ID.casefold(): {AUTH_PROD_25_STAGE_NAME.casefold(), "prod 25%", "25% production"},
    AUTH_PROD_50_STAGE_ID.casefold(): {AUTH_PROD_50_STAGE_NAME.casefold(), "prod 50%", "50% production"},
    AUTH_PROD_100_STAGE_ID.casefold(): {AUTH_PROD_100_STAGE_NAME.casefold(), "prod 100%", "100% production"},
    AUTH_NGMS_STAGE_ID.casefold(): {AUTH_NGMS_STAGE_NAME.casefold(), "publishngms", "publish to ngms"},
}
for _sid, _lbl in list(AUTH_STAGE_LABELS.items()):
    _AUTH_STAGE_ALIASES[_lbl.casefold()] = {_sid.casefold(), *_AUTH_STAGE_ALIASES[_sid.casefold()]}
_AUTH_STAGE_ALIASES["upload alpha"] = {AUTH_ALPHA_STAGE_ID.casefold(), AUTH_ALPHA_STAGE_NAME.casefold()}
# The final Auth App version tag format on the release-app build, e.g. '6.2608.5658'.
_AUTH_RELEASE_VERSION = _re_mod.compile(r"^\d+\.\d+\.\d+$")
_ZERO_SHA = "0" * 40                                 # ADO "create ref" sentinel (no old object)
# The two Firebase device suites the auth leg is gated on (both must clear the threshold).
AUTH_UI_SUITES = tuple(coords.gate("auth_ui_suites"))
AUTH_UI_PASS_THRESHOLD = coords.gate("auth_ui_pass_pct")

# adAccountsVersion encodes the RC iteration + flight flavor, e.g. '16.6.0-RC1-ecs'
# (ECS) or '16.6.0-RC1-local-flights' (Local). This is the deterministic key that
# says which RC/flavor an auth build is — no branch/date parsing needed.
_AUTH_RC_VERSION = _re_mod.compile(r"-RC(\d+)-(ecs|local-flights)$", _re_mod.I)
_PINNED_LIBS_TAG = _re_mod.compile(r"^AdAccounts-([^_]+)_Common-([^_]+)_Msal-([^_]+)$")
_DATED_RELEASE = _re_mod.compile(r"^release/(\d{4})/(\d{2})/(\d{2})$")
_COMMIT = _re_mod.compile(r"^[0-9a-f]{40}$", _re_mod.I)
_PR_COMMIT = _re_mod.compile(
    r"^(?:Merged PR|Merge pull request)\s+(\d+)(?::\s*(.*))?",
    _re_mod.I,
)
_DID_PATHS = (
    "/PhoneFactor/VerifiableCredential-Wallet/",
    "/PhoneFactor/VerifiableCredential-SDK",
    "/PhoneFactor/WalletLibrary",
    "/PhoneFactor/WalletLibrary-FaceCheck-Extension",
)
_GENERATED_PATHS = ("/Localization/",)
_GENERATED_TITLES = (
    "Localized file check-in by OneLocBuild Task",
    "LEGO: check in to working",
)
_ECS_FLIGHT_PATH = (
    "/PhoneFactor/ExperimentationLibrary/src/main/java/com/microsoft/authenticator/"
    "experimentation/ecs/entities/EcsFlight.kt"
)
_FLIGHT_LINE = _re_mod.compile(
    r'^\s*([A-Za-z_]\w*)\(\s*"([^"]+)"\s*,\s*(.+)\),\s*$',
    _re_mod.M,
)


def _auth_build_ref(auth_branch):
    """The auth build's git ref from the canonical state.versions.authenticator value.

    orchestrator_health stores it as 'release/YYYY/MM/DD' (from the AuthenticatorBranch
    tag); the RC build runs on the WORKING branch 'working-release/YYYY/MM/DD'. Returns the
    full ref 'refs/heads/working-release/YYYY/MM/DD', or None when no branch is known."""
    if not auth_branch:
        return None
    b = str(auth_branch).strip()
    if b.startswith("refs/heads/"):
        b = b[len("refs/heads/"):]
    if not b.startswith("working-"):
        b = "working-" + b
    return f"refs/heads/{b}"


def _auth_release_ref(auth_branch):
    """The release branch ref used by final Authenticator builds."""
    if not auth_branch:
        return None
    b = str(auth_branch).strip()
    if b.startswith("refs/heads/"):
        return b
    if not b.startswith("release/"):
        b = "release/" + b.strip("/")
    return f"refs/heads/{b}"


def _build_number_version(build_number):
    match = _re_mod.search(r"\d+\.\d+\.\d+", str(build_number or ""))
    return match.group(0) if match else None


def _parse_pinned_versions(tags) -> dict[str, str]:
    """Parse `AdAccounts-<bVer>_Common-<cVer>_Msal-<mVer>` build tag into lower-case SDK versions."""
    for raw in tags or ():
        m = _PINNED_LIBS_TAG.match(str(raw or "").strip())
        if m:
            return {
                "broker": m.group(1).strip(),
                "common": m.group(2).strip(),
                "msal": m.group(3).strip(),
            }
    return {}


def _is_hotfix_rc_build(build: dict) -> bool:
    if not isinstance(build, dict):
        return False
    if str(build.get("result") or "").lower() == "canceled":
        return False
    params = build.get("templateParameters") or {}
    if isinstance(params, dict) and str(params.get("buildType") or "").strip() == "ReleaseCandidate":
        return True
    tags = [str(t or "").strip() for t in (build.get("tags") or ())]
    return "BuildType-ReleaseCandidate" in tags


def find_auth_ecs_build(auth_branch, timeout=90, *, build_id=None):
    """Discover the CURRENT-RC Authenticator ECS build (def 475778) on the release's auth
    working-branch, or read an explicitly pinned `build_id` live from ADO. Returns (ok, info, detail) where info is
      {build_id, rc, version, build_number, status, result[, pinned_versions]}
      (or None when no ECS build exists yet). version is the broker library version;
      build_number carries the Authenticator APK version.

    Deterministic selection:
      1. Among builds on `refs/heads/working-<auth_branch>` whose adAccountsVersion matches
         '-RC<N>-ecs', take the HIGHEST N (the current RC iteration, mirroring mrwp_run_ids),
         newest build id within it.
      2. Otherwise (Authenticator-only hotfix RC builds with pinned GA libraries), select
         non-canceled builds on `ref` with `templateParameters.buildType == 'ReleaseCandidate'`
         or tag `'BuildType-ReleaseCandidate'`, sorted ascending by build id so the k-th attempt
         gets `rc = k`, and return the latest attempt.
    `status`/`result` are returned raw so the caller can distinguish in-flight (status != 'completed')
    from a bad result."""
    if build_id is not None:
        if not _positive_build_id(build_id):
            return (False, None, f"invalid Authenticator ECS build id: {build_id!r}")
        ok, build, detail = _pp._ado_rest_get(
            f"{AUTH_ORG}/{AUTH_PROJECT}/_apis/build/builds/{build_id}?api-version=7.1",
            timeout,
        )
        if not ok or not isinstance(build, dict) or not _positive_build_id(build.get("id")):
            hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
            return (False, None, f"{detail or 'malformed build payload'}{hint}")
        def_id = ((build.get("definition") or {}).get("id")
                  if isinstance(build.get("definition"), dict) else None)
        if def_id is not None and str(def_id) != str(AUTH_BUILD_DEF):
            return (False, None, f"build {build_id} is definition {def_id}, expected {AUTH_BUILD_DEF}")
        ver = ((build.get("templateParameters") or {}).get("adAccountsVersion")) or ""
        m = _AUTH_RC_VERSION.search(ver)
        rc_parsed = int(m.group(1)) if m else None
        pinned = _parse_pinned_versions(build.get("tags"))
        info = {
            "build_id": build.get("id"),
            "rc": rc_parsed,
            "version": ver if (ver and ver.lower() != "default") else (pinned.get("broker") or _build_number_version(build.get("buildNumber"))),
            "build_number": build.get("buildNumber"),
            "status": build.get("status"),
            "result": build.get("result"),
        }
        if pinned:
            info["pinned_versions"] = pinned
        return (True, info, "")
    ref = _pp._auth_build_ref(auth_branch)
    if not ref:
        return (False, None, "no authenticator branch known (run orchestrator_health first)")
    ok, builds, detail = _pp._az_json(
        ["pipelines", "build", "list", "--definition-ids", str(AUTH_BUILD_DEF),
         "--org", AUTH_ORG, "--project", AUTH_PROJECT, "--branch", ref, "--top", "60"], timeout)
    if not ok:
        return (False, None, detail)
    by_rc = {}                                   # N -> list of {id, version, status, result, tags}
    hotfix_attempts = []
    for b in builds or []:
        ver = ((b.get("templateParameters") or {}).get("adAccountsVersion")) or ""
        m = _AUTH_RC_VERSION.search(ver)
        if m and m.group(2).lower() == "ecs":
            by_rc.setdefault(int(m.group(1)), []).append(
                {"id": b.get("id"), "version": ver, "build_number": b.get("buildNumber"),
                 "status": b.get("status"), "result": b.get("result"), "tags": b.get("tags") or []})
        elif _is_hotfix_rc_build(b):
            hotfix_attempts.append(b)
    if by_rc:
        n = max(by_rc)                               # highest RC iteration = current
        newest = max(by_rc[n], key=lambda x: x.get("id") or 0)
        pinned = _parse_pinned_versions(newest.get("tags"))
        info = {"build_id": newest["id"], "rc": n, "version": newest["version"],
                "build_number": newest["build_number"],
                "status": newest["status"], "result": newest["result"]}
        if pinned:
            info["pinned_versions"] = pinned
        return (True, info, "")
    if hotfix_attempts:
        hotfix_attempts.sort(key=lambda b: int(b.get("id") or 0))
        latest = hotfix_attempts[-1]
        rc_num = len(hotfix_attempts)
        pinned = _parse_pinned_versions(latest.get("tags"))
        ver = pinned.get("broker") or _build_number_version(latest.get("buildNumber")) or f"RC{rc_num}"
        info = {
            "build_id": latest.get("id"),
            "rc": rc_num,
            "version": ver,
            "build_number": latest.get("buildNumber"),
            "status": latest.get("status"),
            "result": latest.get("result"),
        }
        if pinned:
            info["pinned_versions"] = pinned
        return (True, info, "")
    return (True, None, f"no ECS release-candidate auth build found on {ref}")


def _build_version_from_tags_or_number(build: dict | None) -> str | None:
    """Extract numeric Authenticator app version (e.g. `6.2611.7583`) from build tags first
    (how `AndroidBuild-1ES` def 355246 stamps official release builds), falling back to `buildNumber`."""
    if not isinstance(build, dict):
        return None
    for tag in build.get("tags") or ():
        tok = str(tag or "").strip()
        if _AUTH_RELEASE_VERSION.match(tok):
            return tok
    return _build_number_version(build.get("buildNumber"))


def _tag_resource_run_ids(build: dict | None) -> list[str]:
    """Read `resourcePipelineRunID=<id>` build tag stamped by `AndroidRelease.yml` `Tag_Run`."""
    if not isinstance(build, dict):
        return []
    ids: list[str] = []
    for tag in build.get("tags") or ():
        s = str(tag or "").strip()
        if s.lower().startswith("resourcepipelinerunid="):
            val = s.split("=", 1)[1].strip()
            if _positive_build_id(val):
                norm = str(int(val))
                if norm not in ids:
                    ids.append(norm)
    return ids


def find_auth_freeze_pr(auth_branch, *, pr_id=None, timeout=60):
    """Find/read the Authenticator Freeze PR (`working-release/<tok> -> release/<tok>`) in `msazure/One`.

    Returns `(ok, info|None, detail)` where `info` is:
      `{pr_id, url, status, merge_commit, source_ref, target_ref}`
    with `status` normalized to `'merged'`, `'open'`, or `'closed'`.
    """
    ref = _auth_release_ref(auth_branch)
    if not ref and pr_id is None:
        return (False, None, "no authenticator release branch known (run orchestrator_health first)")
    repo = coords.repo("authenticator")
    org = str(repo["org"]).rstrip("/")
    project = str(repo["project"])
    repo_name = str(repo["name"])
    base_api = f"{org}/{quote(project, safe='')}/_apis/git/repositories/{quote(repo_name, safe='')}/pullrequests"

    pr = None
    if pr_id is not None and _positive_build_id(pr_id):
        ok, data, detail = _pp._ado_rest_get(f"{base_api}/{int(str(pr_id))}?api-version=7.1", timeout)
        if not ok:
            hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
            return (False, None, f"{detail}{hint}")
        pr = data if isinstance(data, dict) else None
    else:
        token = ref[len("refs/heads/release/"):]
        src_ref = f"refs/heads/working-release/{token}"
        qs = urlencode({
            "searchCriteria.sourceRefName": src_ref,
            "searchCriteria.targetRefName": ref,
            "searchCriteria.status": "all",
            "$top": "20",
            "api-version": "7.1",
        })
        ok, data, detail = _pp._ado_rest_get(f"{base_api}?{qs}", timeout)
        if not ok:
            hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
            return (False, None, f"{detail}{hint}")
        vals = [p for p in ((data or {}).get("value") or []) if isinstance(p, dict) and _positive_build_id(p.get("pullRequestId"))]
        if vals:
            completed = [p for p in vals if str(p.get("status") or "").lower() == "completed"]
            active = [p for p in vals if str(p.get("status") or "").lower() == "active"]
            pool = completed or active or vals
            pr = max(pool, key=lambda p: int(p["pullRequestId"]))

    if not pr or not _positive_build_id(pr.get("pullRequestId")):
        return (True, None, f"no Authenticator Freeze PR found targeting {ref or pr_id}")
    pid = int(pr["pullRequestId"])
    raw_status = str(pr.get("status") or "").lower()
    norm_status = "merged" if raw_status == "completed" else ("open" if raw_status == "active" else "closed")
    merge_commit = ((pr.get("lastMergeCommit") or {}).get("commitId") or "").strip() or None
    closed_at = str(pr.get("closedDate") or "").strip() or None
    pr_url = f"{org}/{quote(project, safe='')}/_git/{quote(repo_name, safe='')}/pullrequest/{pid}"
    return (True, {
        "pr_id": pid,
        "url": pr_url,
        "status": norm_status,
        "merge_commit": merge_commit,
        "closed_at": closed_at,
        "source_ref": pr.get("sourceRefName"),
        "target_ref": pr.get("targetRefName"),
    }, "")


def find_final_auth_build(auth_branch, timeout=90, *, build_id=None, commit=None, merged_at=None):
    """Find/read the official final Authenticator build from `AndroidBuild-1ES` (def 355246)
    on `refs/heads/release/YYYY/MM/DD`.

    When `commit` (the merged Freeze PR's merge commit SHA) is provided, only builds with
    matching `sourceVersion` are considered (strictly ignoring pre-merge branch-cut runs and
    `pullRequest` validation runs). Extracts the numeric app version from build tags first
    (e.g. `6.2611.7583`), falling back to `buildNumber`.
    """
    ref = _auth_release_ref(auth_branch)
    if not ref and build_id is None:
        return (False, None, "no authenticator release branch known (run orchestrator_health first)")
    if build_id is not None:
        if not _positive_build_id(build_id):
            return (False, None, f"invalid final Authenticator build id: {build_id!r}")
        ok, build, detail = _pp._ado_rest_get(
            f"{AUTH_ORG}/{AUTH_PROJECT}/_apis/build/builds/{build_id}?api-version=7.1",
            timeout,
        )
        if not ok:
            hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
            return (False, None, f"{detail}{hint}")
        builds = [build or {}]
    else:
        ok, builds, detail = _pp._az_json(
            ["pipelines", "build", "list", "--definition-ids", str(AUTH_RELEASE_APP_DEF),
             "--org", AUTH_ORG, "--project", AUTH_PROJECT, "--branch", ref, "--top", "60"], timeout)
        if not ok:
            return (False, None, detail)
    valid = [
        b for b in (builds or [])
        if _positive_build_id(b.get("id"))
        and str(b.get("reason") or "").lower() != "pullrequest"
    ]
    if commit and build_id is None:
        want = str(commit).strip().lower()
        exact = [b for b in valid if str(b.get("sourceVersion") or "").strip().lower() == want]
        if exact:
            valid = exact
        else:
            # Check if a newer non-PR build was queued on `release/*` after the Freeze PR merged
            # (e.g. `batch: True` or a post-freeze commit) so callers can alert loudly instead of polling forever.
            from tools.pipelines.orchestrator import _parse_ado_iso
            post_merge = []
            merged_dt = _parse_ado_iso(merged_at) if merged_at else None
            if merged_dt is not None:
                for b in valid:
                    if str(b.get("result") or "").lower() == "canceled":
                        continue
                    q_dt = _parse_ado_iso(b.get("queueTime"))
                    if q_dt is not None and q_dt >= merged_dt:
                        post_merge.append(b)
            if post_merge:
                newer = max(post_merge, key=lambda item: int(item["id"]))
                return (
                    True,
                    {
                        "commit_mismatch": True,
                        "build_id": newer.get("id"),
                        "version": _build_version_from_tags_or_number(newer),
                        "commit": newer.get("sourceVersion"),
                        "expected_commit": commit,
                        "build_number": newer.get("buildNumber"),
                        "status": newer.get("status"),
                        "result": newer.get("result"),
                        "queue_time": newer.get("queueTime"),
                        "url": auth_build_url(newer.get("id")),
                    },
                    f"newer build #{newer.get('id')} queued after Freeze PR merge has commit "
                    f"{str(newer.get('sourceVersion') or '')[:10]} != {want[:10]}",
                )
            valid = []
    if not valid:
        suffix = f" for commit {str(commit)[:10]}" if commit else ""
        return (True, None, f"no final Authenticator build found on {ref or 'pinned build'}{suffix} in def {AUTH_RELEASE_APP_DEF}")
    non_canceled = [b for b in valid if str(b.get("result") or "").lower() != "canceled"]
    newest = max(non_canceled or valid, key=lambda item: int(item["id"]))
    sandbox_pin = build_id is not None and auth_signoff_def() != AUTH_SIGNOFF_DEF
    if ref and not sandbox_pin and str(newest.get("sourceBranch") or ref) != ref:
        return (False, None, f"final Authenticator build {newest.get('id')} belongs to "
                f"{newest.get('sourceBranch') or 'an unknown branch'}, not {ref}")
    version = _build_version_from_tags_or_number(newest)
    completed_ok = (
        str(newest.get("status") or "").lower() == "completed"
        and str(newest.get("result") or "").lower() in ("succeeded", "partiallysucceeded")
    )
    if completed_ok and not version:
        return (False, None, f"final Authenticator build {newest.get('id')} has no numeric app "
                             f"version in tags or buildNumber {newest.get('buildNumber')!r}")
    out = {
        "build_id": newest.get("id"),
        "version": version,
        "commit": newest.get("sourceVersion"),
        "build_number": newest.get("buildNumber"),
        "status": newest.get("status"),
        "result": newest.get("result"),
        "definition_id": AUTH_RELEASE_APP_DEF,
    }
    raw_branch = str(newest.get("sourceBranch") or "").strip()
    if raw_branch:
        out["source_branch"] = raw_branch[len("refs/heads/"):] if raw_branch.startswith("refs/heads/") else raw_branch
    if newest.get("finishTime"):
        out["finish_time"] = newest.get("finishTime")
    return (True, out, "")


def _stage_record(records, stage_name=AUTH_SIGNOFF_STAGE_ID):
    desired = str(stage_name or "").strip().casefold()
    if not desired:
        return None
    canonical_targets = {desired, *_AUTH_STAGE_ALIASES.get(desired, set())}
    # 1. Exact canonical YAML `identifier` match first.
    for record in records or []:
        if record.get("type") != "Stage":
            continue
        ident = str(record.get("identifier") or "").strip().casefold()
        if ident and ident == desired:
            return record
    # 2. Alias / fallback match (e.g. synthetic test records or display-name callers).
    for record in records or []:
        if record.get("type") != "Stage":
            continue
        ident = str(record.get("identifier") or "").strip().casefold()
        name = str(record.get("name") or "").strip().casefold()
        if (ident and ident in canonical_targets) or (not ident and name in canonical_targets) or (name == desired):
            return record
    return None


def _resource_build_ids(definition_id, run_id, timeout=60):
    """Return build/run ids referenced by a YAML pipeline's pipeline resources.

    Pipeline 397224 currently runs as the legacy Android Build Release pipeline on
    the release branch. It is expected to become resource-linked to
    AndroidBuildBroker1ES; when that happens, the resource id is the safest match.
    """
    if not _positive_build_id(run_id):
        return (False, None, f"invalid pipeline run id: {run_id!r}")
    ok, run, detail = _pp._ado_rest_get(
        f"{AUTH_ORG.rstrip('/')}/{AUTH_PROJECT}/_apis/pipelines/{definition_id}/runs/{run_id}"
        f"?api-version=7.1",
        timeout,
    )
    if not ok:
        return (False, None, detail)
    resources = (((run or {}).get("resources") or {}).get("pipelines") or {})
    if not isinstance(resources, dict):
        return (False, None, f"run {run_id} has malformed pipeline resources")
    ids = set()
    for res in resources.values():
        if not isinstance(res, dict):
            continue
        candidates = [
            res.get("id"),
            res.get("runId"),
            res.get("runID"),
            res.get("version"),
        ]
        pipeline = res.get("pipeline")
        if isinstance(pipeline, dict):
            candidates.extend([
                pipeline.get("id"),
                pipeline.get("runId"),
                pipeline.get("runID"),
                pipeline.get("version"),
            ])
        for value in candidates:
            if _positive_build_id(value):
                ids.add(str(int(str(value))))
    return (True, sorted(ids), "")


def _signoff_build_url(build_id) -> str:
    return f"{AUTH_ORG.rstrip('/')}/{AUTH_PROJECT}/_build/results?buildId={build_id}&view=results"


def _stage_triggered(record, records) -> bool:
    """True when ADO has actually started/triggered a stage (as opposed to an unstarted
    `trigger: manual` stage which ADO initializes with `state="pending"`, `startTime=None`,
    and only an unstarted `Phase` child without any `Checkpoint` child)."""
    state = str((record or {}).get("state") or "").lower()
    result = str((record or {}).get("result") or "").lower()
    if result in {"skipped", "canceled"} or state == "canceled":
        return False
    if state in {"inprogress", "completed"}:
        return True
    if record.get("startTime") or record.get("finishTime"):
        return True
    sid = record.get("id")
    if not sid:
        return False
    for child in records or ():
        if child.get("parentId") != sid:
            continue
        if str(child.get("type") or "") == "Checkpoint":
            return True
        if child.get("startTime") or str(child.get("state") or "").lower() in {"inprogress", "completed"}:
            return True
    return False


def auth_signoff_def() -> int:
    """Active `AndroidBuildRelease` definition ID (`397224` in prod; overridable in `test` profile)."""
    return coords.active_pipeline_def("auth_signoff")


def _signoff_info(build, records, *, match_basis, stage_name=AUTH_SIGNOFF_STAGE_ID,
                  linked_build_ids=None, definition_id=None):
    record = _stage_record(records, stage_name)
    if record is None:
        return None
    ident = record.get("identifier")
    default_label = AUTH_STAGE_LABELS.get(str(ident or stage_name), str(stage_name))
    def_id = definition_id if definition_id is not None else auth_signoff_def()
    return {
        "build_id": build.get("id"),
        "build_number": build.get("buildNumber"),
        "source_branch": build.get("sourceBranch"),
        "source_version": build.get("sourceVersion"),
        "status": build.get("status"),
        "result": build.get("result"),
        "definition_id": def_id,
        "stage_name": record.get("name") or default_label,
        "stage_ref": ident or record.get("name") or stage_name,
        "stage_id": record.get("id"),
        "stage_state": record.get("state"),
        "stage_result": record.get("result"),
        "stage_start_time": record.get("startTime"),
        "stage_finish_time": record.get("finishTime"),
        "stage_triggered": _stage_triggered(record, records),
        "linked_auth_build_ids": linked_build_ids or [],
        "match_basis": match_basis,
        "url": _signoff_build_url(build.get("id")),
    }


def signoff_stage_started(info):
    state = str((info or {}).get("stage_state") or "").lower()
    result = str((info or {}).get("stage_result") or "").lower()
    if result in {"skipped", "canceled"} or state == "canceled":
        return False
    if state in {"inprogress", "completed"}:
        return True
    if state == "pending":
        return bool((info or {}).get("stage_triggered") or (info or {}).get("stage_start_time"))
    return False


def signoff_stage_failed(info):
    state = str((info or {}).get("stage_state") or "").lower()
    result = str((info or {}).get("stage_result") or "").lower()
    return state == "canceled" or result in {"failed", "canceled"}


def read_auth_signoff_run(build_id, timeout=60, *, stage_name=AUTH_SIGNOFF_STAGE_ID):
    """Read pipeline-397224 (or test-profile sandbox) signoff run state for a known build/run id."""
    if not _positive_build_id(build_id):
        return (False, None, f"invalid signoff build id: {build_id!r}")
    signoff_def = auth_signoff_def()
    ok, build, detail = _pp._ado_rest_get(
        f"{AUTH_ORG.rstrip('/')}/{AUTH_PROJECT}/_apis/build/builds/{build_id}?api-version=7.1",
        timeout,
    )
    if not ok:
        return (False, None, detail)
    if str(((build or {}).get("definition") or {}).get("id")) != str(signoff_def):
        return (False, None, f"build {build_id} is not signoff definition {signoff_def}")
    okt, records, timeline_detail = _pp.get_timeline(AUTH_ORG, AUTH_PROJECT, build_id, timeout)
    if not okt:
        return (False, None, timeline_detail)
    info = _signoff_info(
        build or {}, records, match_basis="build_id", stage_name=stage_name, definition_id=signoff_def
    )
    if info is None:
        return (True, None, f"{stage_name} stage not found on build {build_id}")
    return (True, info, "")


def find_auth_signoff_run(
    auth_branch,
    timeout=90,
    *,
    final_auth_build_id=None,
    build_id=None,
    scan=100,
    stage_name=AUTH_SIGNOFF_STAGE_ID,
    require_resource_match=False,
):
    """Find the pipeline-397224 (`AndroidBuildRelease`, or test-profile sandbox) run that owns the release's stages.

    Matches `final_auth_build_id` (from `AndroidBuild-1ES`, def 355246) via the build's
    `resourcePipelineRunID=<id>` tag first, falling back to the pipeline resources API.
    When `require_resource_match=True` (used by `identify_auth_build`), returns `(True, None, ...)`
    instead of falling back to an unrelated branch run (e.g. a stale `individualCI` run).
    """
    signoff_def = auth_signoff_def()
    is_sandbox_override = signoff_def != AUTH_SIGNOFF_DEF
    ref = _auth_release_ref(auth_branch)
    if not ref and not is_sandbox_override:
        return (False, None, "no authenticator release branch known (run orchestrator_health first)")
    if build_id is not None:
        if not _positive_build_id(build_id):
            return (False, None, f"invalid pinned Android Build Release id: {build_id!r}")
        url = (
            f"{AUTH_ORG.rstrip('/')}/{AUTH_PROJECT}/_apis/build/builds/"
            f"{quote(str(build_id), safe='')}?api-version=7.1")
        ok, build, detail = _pp._ado_rest_get(url, timeout)
        if not ok:
            hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
            return (False, None, f"{detail}{hint}")
        definition_id = str(((build or {}).get("definition") or {}).get("id") or "")
        if definition_id != str(signoff_def):
            return (False, None, f"pinned build {build_id} is not pipeline {signoff_def}")
        if not is_sandbox_override and str((build or {}).get("sourceBranch") or "") != ref:
            return (False, None, f"pinned build {build_id} is not on {ref}")
        builds = [build]
    else:
        branch_q = "" if is_sandbox_override else f"&branchName={quote(ref, safe='')}"
        url = (f"{AUTH_ORG.rstrip('/')}/{AUTH_PROJECT}/_apis/build/builds"
               f"?definitions={signoff_def}{branch_q}"
               f"&queryOrder=queueTimeDescending&$top={int(scan)}&api-version=7.1")
        ok, data, detail = _pp._ado_rest_get(url, timeout)
        if not ok:
            hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
            return (False, None, f"{detail}{hint}")
        builds = [b for b in ((data or {}).get("value") or [])
                  if _positive_build_id(b.get("id"))]
    if not builds:
        where = "" if is_sandbox_override else f" on {ref}"
        return (True, None, f"no Android Build Release run (def {signoff_def}){where}")
    ordered = sorted(builds, key=lambda item: int(item["id"]), reverse=True)

    resource_reads, resource_matches, resource_mismatches = 0, [], []
    expected = (
        str(int(str(final_auth_build_id)))
        if build_id is None and _positive_build_id(final_auth_build_id)
        else None
    )
    if expected:
        for build in ordered:
            linked_ids = _tag_resource_run_ids(build)
            if not linked_ids:
                okr, linked_ids, resource_detail = _resource_build_ids(signoff_def, build.get("id"), timeout)
                if not okr:
                    return (False, None, f"could not read pipeline resources for signoff build "
                                         f"{build.get('id')} ({resource_detail})")
            if not linked_ids:
                continue
            resource_reads += 1
            if expected in linked_ids:
                resource_matches.append((build, linked_ids))
            else:
                resource_mismatches.append((build.get("id"), linked_ids))
        if resource_matches:
            build, linked_ids = resource_matches[0]
            okt, records, timeline_detail = _pp.get_timeline(AUTH_ORG, AUTH_PROJECT, build.get("id"), timeout)
            if not okt:
                return (False, None, timeline_detail)
            info = _signoff_info(build, records, match_basis="pipeline_resource",
                                 stage_name=stage_name,
                                 linked_build_ids=linked_ids,
                                 definition_id=signoff_def)
            if info is None:
                return (True, None, f"{stage_name} stage not found on signoff build {build.get('id')}")
            return (True, info, "")
        if resource_reads or require_resource_match:
            sample = ", ".join(f"{bid}->{ids}" for bid, ids in resource_mismatches[:5])
            extra = f"; scanned {resource_reads} resource-linked run(s): {sample}" if resource_reads else ""
            return (True, None, f"no signoff run resource-linked to final Authenticator build {expected}{extra}")

    build = ordered[0]
    okt, records, timeline_detail = _pp.get_timeline(AUTH_ORG, AUTH_PROJECT, build.get("id"), timeout)
    if not okt:
        return (False, None, timeline_detail)
    info = _signoff_info(
        build, records,
        match_basis="pinned_prior_stage" if build_id is not None else "release_branch",
        stage_name=stage_name,
        definition_id=signoff_def)
    if info is None:
        return (True, None, f"{stage_name} stage not found on latest signoff build {build.get('id')}")
    return (True, info, "")


def start_auth_signoff_stage(build_id, stage_ref, timeout=60):
    """Start a manual stage on a pipeline-397224 (`AndroidBuildRelease`) run.

    Azure DevOps exposes this as `PATCH _apis/build/builds/{buildId}/stages/{stageRefName}`
    with `UpdateStageParameters.state = "run"` (StageUpdateType: cancel | retry | run).
    """
    if not _positive_build_id(build_id):
        return (False, f"invalid signoff build id: {build_id!r}", False)
    stage = str(stage_ref or "").strip()
    if not stage:
        return (False, "missing Release Sign Off stage reference", False)
    url = (
        f"{AUTH_ORG.rstrip('/')}/{AUTH_PROJECT}/_apis/build/builds/"
        f"{quote(str(build_id), safe='')}/stages/{quote(stage, safe='')}"
        "?api-version=7.1"
    )
    ok, _response, detail = _pp._ado_rest_send(url, "PATCH", {"state": "run"}, timeout)
    if not ok:
        no_request_or_definitive_rejection = (
            detail == "az CLI not found"
            or detail.startswith("failed to get token:")
            or detail.startswith("AUTH:")
            or any(
                detail.startswith(f"HTTP {code}")
                for code in range(400, 500)
                if code != 408
            )
        )
        return (False, detail, not no_request_or_definitive_rejection)
    return (True, f"started stage {stage} on build {build_id}", True)


def _auth_test_source_build_id(build_id, timeout=60):
    """The auth BUILD id a given post-build-UI-test run consumed — read from its pipeline
    resource `resources.pipelines.authenticatorBuild.pipeline.id` (the completion-trigger
    link PR 16976328 wires up). Returns the int id or None."""
    ok, run, _d = _pp._ado_rest_get(
        f"{AUTH_ORG.rstrip('/')}/{AUTH_PROJECT}/_apis/pipelines/{AUTH_TEST_DEF}/runs/{build_id}"
        f"?api-version=7.1", timeout)
    if not ok:
        return None
    res = (((run or {}).get("resources") or {}).get("pipelines") or {}).get("authenticatorBuild") or {}
    return ((res.get("pipeline") or {}).get("id"))


def queue_auth_ui_tests(auth_branch, apk_build_number, *, apk_build_id=None, timeout=60):
    """Queue `msazure/One` def 444678 (Authenticator Post-Build UI Tests) on the RC working
    branch with `resources.pipelines.authenticatorBuild` explicitly pinned to `apk_build_number`.

    Prevents the ADO manual-run trap where changing the YAML branch silently leaves
    `authenticatorBuild` pointing at the latest `refs/heads/working` dev build.
    Returns `(ok, info, detail)` where `info` is `{run_id, url, branch, apk_build_id, apk_build_number}`.
    """
    ref = _auth_build_ref(auth_branch)
    if not ref:
        return (False, None, "no authenticator working branch known (run orchestrator_health first)")
    ver = str(apk_build_number or "").strip()
    if not ver:
        return (False, None, "no Authenticator RC APK build_number known (run auth_ecs first)")
    url = f"{AUTH_ORG.rstrip('/')}/{AUTH_PROJECT}/_apis/pipelines/{AUTH_TEST_DEF}/runs?api-version=7.1"
    body = {
        "resources": {
            "repositories": {
                "self": {"refName": ref},
            },
            "pipelines": {
                "authenticatorBuild": {"version": ver},
            },
        },
    }
    ok, data, detail = _pp._ado_rest_send(url, "POST", body, timeout)
    if not ok or not isinstance(data, dict) or not _positive_build_id(data.get("id")):
        return (False, None, detail or "failed to queue Authenticator Post-Build UI Tests (444678)")
    run_id = int(data["id"])
    web_url = f"{AUTH_ORG.rstrip('/')}/{AUTH_PROJECT}/_build/results?buildId={run_id}&view=results"
    return (
        True,
        {
            "run_id": run_id,
            "url": web_url,
            "branch": ref,
            "apk_build_id": str(apk_build_id) if apk_build_id else None,
            "apk_build_number": ver,
        },
        "",
    )


def find_auth_ui_test_build(auth_build_id, timeout=90, scan=25):
    """Find the post-build UI-test run (def 444678) that tested `auth_build_id`, via the
    deterministic build->test resource link. Returns (ok, test_build_id|None, detail).

    Scans the most-recent `scan` runs of def 444678 (newest first) and returns the first
    whose consumed authenticatorBuild == auth_build_id. None = the test hasn't run yet
    (e.g. still in-flight, or the completion trigger hasn't fired)."""
    if not auth_build_id:
        return (False, None, "no auth build id to match a test against")
    ok, builds, detail = _pp._az_json(
        ["pipelines", "build", "list", "--definition-ids", str(AUTH_TEST_DEF),
         "--org", AUTH_ORG, "--project", AUTH_PROJECT, "--top", str(scan)], timeout)
    if not ok:
        return (False, None, detail)
    ordered = sorted(builds or [], key=lambda b: b.get("id") or 0, reverse=True)
    for b in ordered:
        if _pp._auth_test_source_build_id(b.get("id"), timeout) == int(auth_build_id):
            return (True, b.get("id"), "")
    return (True, None, f"no post-build UI-test run found for auth build {auth_build_id} yet")


def auth_ui_suite_rates(test_build_id, timeout=90):
    """Per-suite pass rates for the auth UI gate. Returns (ok, suites, detail) where
    `suites` maps each AUTH_UI_SUITES name -> {present, passed, failed, total, pct}
    (pct = passed/(passed+failed)*100, excluding not-applicable; None when the suite has no
    executed result). Keeps the separate Firebase gate's ADO aggregate policy; MRWP's
    per-title pass-any policy does not change this gate or its selected build."""
    ok, runs, detail = _pp._test_runs(AUTH_ORG, AUTH_PROJECT, test_build_id, timeout)
    if not ok:
        return (False, None, detail)
    from .tests_results import canonical_auth_suite_name
    out = {}
    for name in AUTH_UI_SUITES:
        selected = [
            r for r in runs
            if (canonical_auth_suite_name(r.get("name")) or r.get("name")) == name
        ]
        if not selected:
            out[name] = {"present": False, "passed": 0, "failed": 0, "total": 0, "pct": None}
            continue
        r = max(selected, key=lambda r: r.get("id") or 0)
        passed, total = r.get("passedTests") or 0, r.get("totalTests") or 0
        failed = max(total - passed - (r.get("notApplicableTests") or 0), 0)
        denom = passed + failed
        out[name] = {"present": True, "passed": passed, "failed": failed,
                     "total": total,
                     "pct": (round(passed * 100.0 / denom, 1) if denom else None)}
    return (True, out, "")


# ---------------------------------------------------------------- Auth release tag (Phase 4)
def _release_ref(release_branch):
    """Full ref for the Auth App RELEASE branch. state.versions.authenticator is stored as
    'release/YYYY/MM/DD' (the release branch — the working branch is 'working-release/…')."""
    if not release_branch:
        return None
    b = str(release_branch).strip()
    return b if b.startswith("refs/heads/") else f"refs/heads/{b}"


def _positive_build_id(value):
    return (not isinstance(value, bool) and isinstance(value, (int, str))
            and str(value).isdigit() and int(value) > 0)


def find_auth_release_build(release_branch, timeout=90, *, build_id=None, require_latest=True):
    """Read an Auth App release build (def AUTH_RELEASE_APP_DEF = AndroidBuild-1ES).

    When build_id is supplied, require that exact successful build on the release branch.
    Otherwise discover the newest successful build. Returns (ok, info, detail) where info is
      {build_id, version, commit}   (or None when no succeeded build exists on the branch yet).

    The release-app build carries the final Auth App version as an ADO build TAG matching
    _AUTH_RELEASE_VERSION (e.g. '6.2608.5658'); `commit` is the exact commit it was built from
    (build.sourceVersion) — the commit Phase-5 `tag_authenticator` tags with that version."""
    from urllib.parse import quote
    ref = _pp._release_ref(release_branch)
    if not ref:
        return (False, None, "no authenticator release branch known (run orchestrator_health first)")
    if build_id is not None:
        if not _positive_build_id(build_id):
            return (False, None, f"invalid release-app build id: {build_id!r}")
        url = (
            f"{AUTH_ORG}/{AUTH_PROJECT}/_apis/build/builds/"
            f"{quote(str(build_id), safe='')}?api-version=7.1"
        )
        ok, b, detail = _pp._ado_rest_get(url, timeout)
        if not ok:
            hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
            return (False, None, f"{detail}{hint}")
        b = b or {}
        if str(b.get("id")) != str(build_id):
            return (False, None, f"release-app build response did not match build {build_id}")
        if str((b.get("definition") or {}).get("id")) != str(AUTH_RELEASE_APP_DEF):
            return (False, None, f"build {build_id} is not release-app definition {AUTH_RELEASE_APP_DEF}")
        if b.get("sourceBranch") != ref:
            return (False, None, f"release-app build {build_id} belongs to "
                    f"{b.get('sourceBranch') or 'an unknown branch'}, not {ref}")
        if str(b.get("result") or "").lower() != "succeeded":
            return (False, None, f"release-app build {build_id} is not successful "
                    f"(result {b.get('result')!r})")
    else:
        result_filter = "" if require_latest else "&resultFilter=succeeded"
        url = (f"{AUTH_ORG}/{AUTH_PROJECT}/_apis/build/builds"
               f"?definitions={AUTH_RELEASE_APP_DEF}&branchName={quote(ref, safe='')}"
               f"{result_filter}&queryOrder=queueTimeDescending&$top=100&api-version=7.1")
        ok, data, detail = _pp._ado_rest_get(url, timeout)
        if not ok:
            hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
            return (False, None, f"{detail}{hint}")
        builds = (data or {}).get("value") or []
        if not builds:
            noun = "succeeded release-app build" if not require_latest else "release-app build"
            return (True, None, f"no {noun} (def {AUTH_RELEASE_APP_DEF}) on {ref}")
        valid_builds = [item for item in builds if _positive_build_id(item.get("id"))]
        if not valid_builds:
            return (False, None, f"release-app build collection on {ref} has no valid build ids")
        ordered = sorted(valid_builds, key=lambda item: int(item["id"]), reverse=True)
        if require_latest:
            b = ordered[0]
            if b.get("status") != "completed":
                return (True, None, f"latest release-app build {b.get('id')} is still "
                        f"{b.get('status') or 'in progress'} on {ref}")
            if b.get("result") != "succeeded":
                return (True, None, f"latest release-app build {b.get('id')} did not succeed "
                        f"(result: {b.get('result') or 'unknown'}) on {ref}")
        else:
            b = next((item for item in ordered
                      if item.get("status") == "completed" and item.get("result") == "succeeded"), None)
            if b is None:
                return (True, None, f"no succeeded release-app build "
                        f"(def {AUTH_RELEASE_APP_DEF}) on {ref}")
    commit = b.get("sourceVersion")
    if not commit:
        return (False, None, f"release-app build {b.get('id')} has no sourceVersion (built commit)")
    okt, tags_data, dt = _pp._ado_rest_get(
        f"{AUTH_ORG}/{AUTH_PROJECT}/_apis/build/builds/{b.get('id')}/tags?api-version=7.1", timeout)
    if not okt:
        return (False, None, f"could not read tags for build {b.get('id')} ({dt})")
    tags = (tags_data or {}).get("value") or []
    version = next((t for t in tags if _AUTH_RELEASE_VERSION.match(str(t).strip())), None)
    if not version:
        return (False, None, f"release-app build {b.get('id')} has no version tag "
                             f"(expected \\d+.\\d+.\\d+); tags: {', '.join(map(str, tags)) or 'none'}")
    return (True, {"build_id": b.get("id"), "version": str(version).strip(),
                   "commit": commit, "build_number": b.get("buildNumber")}, "")


def auth_build_url(build_id) -> str:
    """Browser URL for an Authenticator (msazure/One) build results page."""
    return f"{AUTH_ORG}/{AUTH_PROJECT}/_build/results?buildId={build_id}&view=results" if build_id else ""


def auth_branch_url(branch, commit=None) -> str:
    """Browser URL for an Authenticator branch or the exact built commit."""
    repo = coords.repo("authenticator")
    base = f"{repo['org'].rstrip('/')}/{repo['project']}/_git/{repo['name']}"
    if commit:
        return f"{base}/commit/{commit}"
    return (
        f"{base}?path=%2F&version=GB{quote(str(branch or ''), safe='')}"
        "&_a=contents"
    )


def _release_branch(value):
    branch = str(value or "").strip()
    if branch.startswith("refs/heads/"):
        branch = branch[len("refs/heads/"):]
    return branch if _DATED_RELEASE.fullmatch(branch) else None


def _repo_base():
    repo = coords.repo("authenticator")
    return (
        repo,
        f"{repo['org'].rstrip('/')}/{repo['project']}/_apis/git/"
        f"repositories/{repo['name']}",
    )


def _auth_file_text(base, path, commit, timeout):
    url = base + "/items?" + urlencode({
        "path": path,
        "includeContent": "true",
        "versionDescriptor.versionType": "commit",
        "versionDescriptor.version": commit,
        "api-version": "7.1",
        "$format": "json",
    })
    ok, raw, detail = _pp._ado_rest_get_text(url, timeout)
    if not ok:
        return (False, None, detail)
    try:
        item = _json.loads(raw)
    except (TypeError, ValueError) as exc:
        return (False, None, f"invalid item response for {path}@{commit}: {exc}")
    content = item.get("content") if isinstance(item, dict) else None
    if not isinstance(content, str):
        return (False, None, f"missing text content for {path}@{commit}")
    return (True, content, "")


def parse_ecs_flights(source):
    """Exact enum name/key/default triples from EcsFlight.kt; no rollout inference."""
    flights = {}
    for match in _FLIGHT_LINE.finditer(str(source or "")):
        name, key, default = (part.strip() for part in match.groups())
        if key in flights and flights[key] != {"name": name, "key": key, "default": default}:
            raise ValueError(f"duplicate EcsFlight key with different definitions: {key}")
        flights[key] = {"name": name, "key": key, "default": default}
    if not flights:
        raise ValueError("no EcsFlight declarations parsed")
    return flights


def ecs_flight_changes(before, after):
    old, new = parse_ecs_flights(before), parse_ecs_flights(after)
    added = [new[key] for key in sorted(new.keys() - old.keys())]
    changed = [
        {**new[key], "previous_default": old[key]["default"]}
        for key in sorted(new.keys() & old.keys())
        if old[key]["default"] != new[key]["default"]
    ]
    return {"added": added, "default_changed": changed}


def _commit_pr(comment):
    first = str(comment or "").splitlines()[0].strip()
    match = _PR_COMMIT.match(first)
    if not match:
        return (None, first or "(no commit title)")
    title = (match.group(2) or first).strip()
    return (int(match.group(1)), title)


def classify_release_commits(commits, changes_by_commit, pr_titles=None):
    """Classify exact reachable commits and use canonical PR titles when supplied."""
    repo = coords.repo("authenticator")
    web = f"{repo['org'].rstrip('/')}/{repo['project']}/_git/{repo['name']}"
    entries = {}
    omitted = []
    for commit in commits or []:
        sha = str(commit.get("commitId") or "").lower()
        if not _COMMIT.fullmatch(sha):
            raise ValueError("release commit collection contains an invalid commit id")
        paths = sorted(set(changes_by_commit.get(sha) or []))
        if not paths:
            raise ValueError(f"release commit {sha} has no complete changed-path evidence")
        pr_id, title = _commit_pr(commit.get("comment"))
        if pr_id is not None and pr_titles is not None:
            canonical = pr_titles.get(pr_id)
            if not isinstance(canonical, str) or not canonical.strip():
                raise ValueError(f"release PR {pr_id} has no canonical title")
            title = canonical.strip()
        generated = (
            any(title.startswith(prefix) for prefix in _GENERATED_TITLES)
            or all(any(path.startswith(prefix) for prefix in _GENERATED_PATHS) for path in paths)
        )
        key = f"pr:{pr_id}" if pr_id else f"commit:{sha}"
        url = f"{web}/pullrequest/{pr_id}" if pr_id else f"{web}/commit/{sha}"
        did = any(any(path == prefix or path.startswith(prefix) for prefix in _DID_PATHS)
                  for path in paths)
        general = any(
            not any(path.startswith(prefix) for prefix in _GENERATED_PATHS)
            and not any(path == prefix or path.startswith(prefix) for prefix in _DID_PATHS)
            for path in paths
        )
        if generated:
            omitted.append({"commit": sha, "id": pr_id, "title": title})
            continue
        existing = entries.get(key)
        if existing:
            paths = sorted(set(existing["paths"]) | set(paths))
            did = did or "DID" in existing["components"]
            general = general or "Authenticator" in existing["components"]
        components = [
            component for component, present in (("Authenticator", general), ("DID", did))
            if present
        ]
        entries[key] = {
            "id": pr_id,
            "commit": sha,
            "title": title,
            "url": url,
            "date": ((commit.get("author") or {}).get("date")
                     or (commit.get("committer") or {}).get("date")),
            "paths": paths,
            "components": components or ["Authenticator"],
            "mixed": general and did,
        }
    ordered = sorted(
        entries.values(),
        key=lambda item: (item.get("date") or "", item.get("id") or 0, item["commit"]),
        reverse=True,
    )
    return {
        "general": [
            item for item in ordered
            if "Authenticator" in item["components"] and "DID" not in item["components"]
        ],
        "did": [item for item in ordered if "DID" in item["components"]],
        "generated_omitted": omitted,
    }


def _pull_request_titles(base, commits, timeout):
    pr_ids = sorted({
        pr_id
        for commit in commits
        for pr_id, _ in [_commit_pr(commit.get("comment"))]
        if pr_id is not None
    })
    titles = {}
    with ThreadPoolExecutor(max_workers=8) as workers:
        futures = {
            pr_id: workers.submit(
                _pp._ado_rest_get,
                f"{base}/pullRequests/{pr_id}?api-version=7.1",
                timeout,
            )
            for pr_id in pr_ids
        }
        for pr_id, future in futures.items():
            ok, data, detail = future.result()
            title = (data or {}).get("title") if isinstance(data, dict) else None
            if not ok or not isinstance(title, str) or not title.strip():
                return (False, None, f"could not read canonical title for PR {pr_id} "
                        f"({detail or 'missing title'})")
            titles[pr_id] = title.strip()
    return (True, titles, "")


def _commit_changes(base, commit, timeout):
    items, token, seen = [], None, set()
    for _ in range(60):
        url = f"{base}/commits/{commit}/changes?$top=2000&api-version=7.1"
        if token:
            url += f"&continuationToken={quote(str(token), safe='')}"
        ok, data, headers, detail = _pp._ado_rest_get_h(url, timeout)
        if not ok:
            return (False, None, detail)
        page = (data or {}).get("changes")
        if not isinstance(page, list):
            return (False, None, "malformed Authenticator commit changes page")
        items.extend(page)
        token = headers.get("x-ms-continuationtoken")
        if not token:
            paths = []
            for change in items:
                item = change.get("item") or {}
                if not item.get("isFolder"):
                    paths.append(item.get("path"))
                if "rename" in str(change.get("changeType") or "").lower():
                    paths.extend((
                        change.get("originalPath"),
                        change.get("sourceServerItem"),
                        item.get("originalPath"),
                    ))
            paths = [path for path in paths if path is not None]
            if any(not isinstance(path, str) or not path.startswith("/") for path in paths):
                return (False, None, "invalid Authenticator changed path")
            return (True, sorted(set(paths)), "")
        if token in seen:
            return (False, None, "repeated Authenticator changes continuation token")
        seen.add(token)
    return (False, None, "Authenticator commit changes exceeded page limit")


def release_change_manifest(release_branch, target_commit, timeout=90):
    """Exact source manifest for Phase-5 Authenticator/DID release communication."""
    branch = _release_branch(release_branch)
    if not branch:
        return (False, None, f"not a dated Authenticator release branch: {release_branch!r}")
    target = str(target_commit or "").lower()
    if not _COMMIT.fullmatch(target):
        return (False, None, "final Authenticator build has no valid 40-character commit")
    repo, base = _repo_base()
    refs_url = f"{base}/refs?filter=heads/release/20&$top=100&api-version=7.1"
    ok, refs, detail = _pp._ado_rest_get_all(refs_url, timeout)
    if not ok:
        return (False, None, f"could not list Authenticator release refs ({detail})")
    dated = []
    for ref in refs:
        name = str(ref.get("name") or "")
        short = name[len("refs/heads/"):] if name.startswith("refs/heads/") else name
        if _DATED_RELEASE.fullmatch(short):
            dated.append((short, ref.get("objectId")))
    earlier = sorted((name, sha) for name, sha in dated if name < branch)
    if not earlier:
        return (False, None, f"no previous dated release branch before {branch}")
    previous_branch = previous_build = None
    build_detail = ""
    for candidate, _ in reversed(earlier):
        ok_build, info, build_detail = find_auth_release_build(
            candidate, timeout, require_latest=False)
        if not ok_build:
            return (False, None, f"could not resolve previous Authenticator build ({build_detail})")
        if info:
            previous_branch, previous_build = candidate, info
            break
    if not previous_build:
        return (False, None, f"no previous successful Authenticator release build ({build_detail})")
    baseline = str(previous_build.get("commit") or "").lower()
    if not _COMMIT.fullmatch(baseline):
        return (False, None, "previous Authenticator release build has no valid commit")
    diff_url = (
        f"{base}/diffs/commits?baseVersion={baseline}&baseVersionType=commit"
        f"&targetVersion={target}&targetVersionType=commit&$top=2000"
        f"&api-version=7.1-preview.1"
    )
    ok_diff, diff, diff_detail = _pp._ado_rest_get(diff_url, timeout)
    if not ok_diff:
        return (False, None, f"could not compare Authenticator release commits ({diff_detail})")
    if (not isinstance(diff, dict) or diff.get("allChangesIncluded") is not True
            or not _COMMIT.fullmatch(str(diff.get("commonCommit") or ""))):
        return (False, None, "Authenticator release diff is incomplete or has no merge-base")
    common = diff["commonCommit"]
    ahead = diff.get("aheadCount")
    if type(ahead) is not int or ahead < 0:
        return (False, None, "Authenticator release diff has invalid aheadCount")
    commits_url = (
        f"{base}/commits?searchCriteria.itemVersion.version={common}"
        f"&searchCriteria.itemVersion.versionType=commit"
        f"&searchCriteria.compareVersion.version={target}"
        f"&searchCriteria.compareVersion.versionType=commit&$top=200&api-version=7.1"
    )
    ok_commits, commits, commit_detail = _pp._ado_rest_get_all(commits_url, timeout)
    if not ok_commits:
        return (False, None, f"could not enumerate reachable Authenticator commits ({commit_detail})")
    if len(commits) != ahead:
        return (False, None, f"reachable Authenticator commit count mismatch ({len(commits)} != {ahead})")
    changes = {}
    with ThreadPoolExecutor(max_workers=8) as workers:
        futures = {
            str(commit.get("commitId") or "").lower():
            workers.submit(_commit_changes, base, commit.get("commitId"), timeout)
            for commit in commits
        }
        for sha, future in futures.items():
            ok_changes, paths, changed_detail = future.result()
            if not ok_changes:
                return (False, None, f"could not read changes for {sha} ({changed_detail})")
            changes[sha] = paths
    ok_titles, pr_titles, title_detail = _pull_request_titles(base, commits, timeout)
    if not ok_titles:
        return (False, None, title_detail)
    try:
        classified = classify_release_commits(commits, changes, pr_titles)
    except ValueError as exc:
        return (False, None, str(exc))
    ok_old, old_flights, old_detail = _auth_file_text(
        base, _ECS_FLIGHT_PATH, baseline, timeout)
    ok_new, new_flights, new_detail = _auth_file_text(
        base, _ECS_FLIGHT_PATH, target, timeout)
    if not ok_old or not ok_new:
        return (False, None, "could not read EcsFlight.kt at exact release commits "
                f"({old_detail or new_detail})")
    try:
        flight_changes = ecs_flight_changes(old_flights, new_flights)
    except ValueError as exc:
        return (False, None, f"could not compare EcsFlight.kt ({exc})")
    return (True, {
        "version": 1,
        "branch": branch,
        "target_commit": target,
        "baseline_branch": previous_branch,
        "baseline_commit": baseline,
        "merge_base": common,
        "reachable_commit_count": len(commits),
        **classified,
        "flight_changes": flight_changes,
    }, "")


def merged_release_prs(release_branch, timeout=90):
    """Derive the release PAYLOAD PR list for the Authenticator app — the merged PRs that make
    up this month's release. Returns (ok, prs, detail) where `prs` is an ordered, de-duplicated
    list of {id, title} newest-first.

    The auth branch model: feature work lands on the `working` mainline during the cycle, and the
    release branch (`release/YYYY/MM/DD`) additionally carries the RC/final version-bump + cherry-
    pick PRs. So the payload = completed PRs into `working` within the cycle window (bounded by the
    PREVIOUS dated release branch and this one), PLUS completed PRs into the release branch itself.
    Deterministic, read-only; the skill previews the list before it writes the wiki page."""
    import re as _re2
    from urllib.parse import quote
    from tools.coordinates import coords
    rel = str(release_branch or "").strip()
    if rel.startswith("refs/heads/"):
        rel = rel[len("refs/heads/"):]
    m = _re2.match(r"release/(\d{4})/(\d{2})/(\d{2})$", rel)
    if not m:
        return (False, None, f"not a dated auth release branch: {release_branch!r}")
    cur_date = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
    r = coords.repo("authenticator")
    base = f"{r['org']}/{r['project']}/_apis/git/repositories/{r['name']}"

    # Lower bound = the PREVIOUS dated release branch (release/YYYY/MM/DD). Fall back to
    # ~35 days before this release when no earlier branch is found.
    ok, data, det = _pp._ado_rest_get(f"{base}/refs?filter=heads/release/20&api-version=7.1", timeout)
    dated = []
    for ref in ((data or {}).get("value") or []):
        rm = _re2.match(r"refs/heads/release/(\d{4})/(\d{2})/(\d{2})$", ref.get("name") or "")
        if rm:
            dated.append(f"{rm.group(1)}-{rm.group(2)}-{rm.group(3)}")
    earlier = sorted(d for d in dated if d < cur_date)
    if earlier:
        min_time = earlier[-1] + "T00:00:00Z"
    else:
        from datetime import datetime, timedelta
        min_time = (datetime.strptime(cur_date, "%Y-%m-%d") - timedelta(days=35)).strftime("%Y-%m-%dT00:00:00Z")
    # Upper bound = a week past the release-branch date (captures late RC/final bumps).
    from datetime import datetime as _dt, timedelta as _td
    max_time = (_dt.strptime(cur_date, "%Y-%m-%d") + _td(days=7)).strftime("%Y-%m-%dT00:00:00Z")

    def _completed(target_ref, windowed):
        u = (f"{base}/pullrequests?searchCriteria.status=completed"
             f"&searchCriteria.targetRefName={quote('refs/heads/' + target_ref, safe='')}"
             f"&$top=200&api-version=7.1")
        if windowed:
            u += (f"&searchCriteria.queryTimeRangeType=closed"
                  f"&searchCriteria.minTime={min_time}&searchCriteria.maxTime={max_time}")
        ok2, d2, _ = _pp._ado_rest_get(u, timeout)
        return ((d2 or {}).get("value") or []) if ok2 else []

    rows = _completed("working", windowed=True) + _completed(rel, windowed=False)
    if not rows:
        return (False, None, f"no completed PRs found for the {rel} cycle (det: {det})")
    seen, out = set(), []
    # Order newest-first by closedDate (release-branch bumps interleave naturally).
    for p in sorted(rows, key=lambda p: (p.get("closedDate") or ""), reverse=True):
        pid = p.get("pullRequestId")
        if pid in seen:
            continue
        seen.add(pid)
        out.append({"id": pid, "title": (p.get("title") or "").strip()})
    return (True, out, "")


def create_lightweight_tag(org, project, repo, tag_name, commit, timeout=60):
    """Create a LIGHTWEIGHT git tag `tag_name` pointing at `commit` in an ADO git repo.
    Returns (ok, info, detail) where info is {created: bool, objectId: <commit the tag points at>}.

    Idempotent: if the tag already exists it is NOT recreated — `created` is False and objectId
    is the existing target (the caller decides whether that matches the intended commit). `repo`
    may be the repository name or id."""
    base = f"{org}/{project}/_apis/git/repositories/{repo}"
    ref = f"refs/tags/{tag_name}"
    okx, ex, _dx = _pp._ado_rest_get(f"{base}/refs?filter=tags/{tag_name}&api-version=7.1", timeout)
    if okx:
        for r in ((ex or {}).get("value") or []):
            if r.get("name") == ref:                 # exact match (filter is a prefix)
                return (True, {"created": False, "objectId": r.get("objectId")}, "")
    ok, res, d = _pp._ado_rest_send(f"{base}/refs?api-version=7.1", "POST",
                                [{"name": ref, "oldObjectId": _ZERO_SHA, "newObjectId": commit}],
                                timeout)
    entry = ((res or {}).get("value") or [{}])[0] if isinstance(res, dict) else {}
    if ok and entry.get("success"):
        return (True, {"created": True, "objectId": commit}, "")
    why = entry.get("customMessage") or d or "tag ref create rejected"
    return (False, None, why)

def normalize_ngms_semver(version: str | None) -> str | None:
    """Normalize an Authenticator version string to SemVer 2.0 (stripping leading zeros),
    matching `authenticator/.pipelines/templates/publish-to-ngms-steps.yml`."""
    raw = str(version or "").strip()
    if not raw:
        return None
    parts = raw.split(".")
    if len(parts) < 3 or not all(p.isdigit() for p in parts[:3]):
        return raw
    return f"{int(parts[0])}.{int(parts[1])}.{int(parts[2])}"


def check_aosp_ngms_package(
    version: str | None,
    *,
    feed_name: str = "AOSPManagement",
    package_name: str = "com.azure.authenticator",
    timeout: int = 30,
    rest_get=None,
) -> tuple[bool, dict | None, str]:
    """Verify `package_name` at SemVer-normalized `version` exists in `msazure/One` `AOSPManagement` feed."""
    semver = normalize_ngms_semver(version)
    if not semver:
        return (False, None, f"invalid Authenticator version: {version!r}")
    auth_repo = coords.repo("authenticator")
    proj_id = str(auth_repo.get("project_id") or AUTH_PROJECT)
    url = (
        f"https://feeds.dev.azure.com/msazure/{proj_id}/_apis/packaging/Feeds/{feed_name}/packages"
        f"?packageNameQuery={package_name}&includeAllVersions=true&api-version=7.1"
    )
    getter = rest_get or _pp._ado_rest_get
    ok, body, detail = getter(url, timeout)
    if not ok or not isinstance(body, dict):
        return (False, None, detail or "failed to query AOSPManagement feed")
    packages = [p for p in (body.get("value") or ()) if isinstance(p, dict)]
    matched_pkg = next(
        (p for p in packages if str(p.get("name") or "").casefold() == package_name.casefold()),
        None,
    )
    if not matched_pkg:
        return (True, {"published": False, "semver": semver, "available_versions": []}, "")
    versions = [
        str(v.get("version") or "").strip()
        for v in (matched_pkg.get("versions") or ())
        if isinstance(v, dict) and v.get("version") and not v.get("isDeleted")
    ]
    published = any(v == semver for v in versions)
    return (
        True,
        {
            "published": published,
            "package_name": package_name,
            "feed_name": feed_name,
            "semver": semver,
            "available_versions": versions[:10],
            "feed_url": coords.link("aosp_management_feed"),
        },
        "",
    )


def _pick_best_release_tag(tags: list[str]) -> str | None:
    """Pick the primary release tag on a commit, preferring numeric `X.Y.Z` release tags."""
    if not tags:
        return None
    numeric = [t for t in tags if _AUTH_RELEASE_VERSION.fullmatch(t)]
    if numeric:
        numeric.sort(key=lambda t: tuple(int(p) for p in t.split(".")), reverse=True)
        return numeric[0]
    return sorted(tags, reverse=True)[0]


def list_auth_release_branches(top: int = 10, timeout: int = 60, *, include_tags: bool = True):
    """List dated Authenticator `release/YYYY/MM/DD` branches descending by date, enriched with
    any git release tag pointing at each branch's tip commit."""
    _repo, base = _repo_base()
    url = f"{base}/refs?filter=heads/release/&api-version=7.1"
    ok, data, detail = _pp._ado_rest_get(url, timeout)
    if not ok:
        return (False, [], detail)
    entries = []
    for ref in (data or {}).get("value") or ():
        name = str(ref.get("name") or "")
        if not name.startswith("refs/heads/"):
            continue
        short = name[len("refs/heads/"):]
        m = _DATED_RELEASE.fullmatch(short)
        if not m:
            continue
        entries.append((
            (int(m.group(1)), int(m.group(2)), int(m.group(3))),
            {
                "branch": short,
                "commit": str(ref.get("objectId") or ""),
                "tag": None,
                "tags": [],
                "url": auth_branch_url(short),
            },
        ))
    entries.sort(key=lambda item: item[0], reverse=True)
    selected = [item[1] for item in entries[:max(1, int(top))]]

    if include_tags and selected:
        ok_t, tdata, _tdet = _pp._ado_rest_get(
            f"{base}/refs?filter=tags/&peelTags=true&api-version=7.1", timeout
        )
        if ok_t and isinstance(tdata, dict):
            by_sha: dict[str, list[str]] = {}
            for tref in tdata.get("value") or ():
                tname = str(tref.get("name") or "")
                if not tname.startswith("refs/tags/"):
                    continue
                tag_short = tname[len("refs/tags/"):]
                sha = str(tref.get("peeledObjectId") or tref.get("objectId") or "").strip().lower()
                if sha and tag_short:
                    by_sha.setdefault(sha, []).append(tag_short)
            for item in selected:
                matched = by_sha.get(str(item.get("commit") or "").strip().lower()) or []
                if matched:
                    item["tags"] = sorted(set(matched), reverse=True)
                    item["tag"] = _pick_best_release_tag(item["tags"])

    return (True, selected, "")


def inspect_auth_branch_refs(branch_names, timeout: int = 60):
    """Resolve current commit SHA (or None if absent) for each Authenticator branch name."""
    names = []
    for raw in branch_names or ():
        b = str(raw or "").strip()
        if b.startswith("refs/heads/"):
            b = b[len("refs/heads/"):]
        if b and b not in names:
            names.append(b)
    if not names:
        return (True, {}, "")
    _repo, base = _repo_base()
    result = {b: None for b in names}
    for b in names:
        filt = quote(f"heads/{b}", safe="/")
        ok, data, detail = _pp._ado_rest_get(
            f"{base}/refs?filter={filt}&api-version=7.1", timeout
        )
        if not ok:
            return (False, {}, detail)
        target_ref = f"refs/heads/{b}"
        for ref in (data or {}).get("value") or ():
            if ref.get("name") == target_ref:
                sha = str(ref.get("objectId") or "").strip()
                result[b] = sha if sha and sha != _ZERO_SHA else None
                break
    return (True, result, "")


def create_auth_branch_refs(branches, target_commit: str, timeout: int = 60):
    """Create Authenticator git branch refs via ADO Git Refs CAS (`oldObjectId = _ZERO_SHA`)."""
    commit = str(target_commit or "").strip().lower()
    if not _COMMIT.fullmatch(commit):
        return (False, None, f"invalid 40-char target commit SHA: {target_commit!r}")
    clean = []
    for raw in branches or ():
        b = str(raw or "").strip()
        if b.startswith("refs/heads/"):
            b = b[len("refs/heads/"):]
        if b and b not in clean:
            clean.append(b)
    if not clean:
        return (False, None, "no branches specified to create")
    _repo, base = _repo_base()
    payload = [
        {"name": f"refs/heads/{b}", "oldObjectId": _ZERO_SHA, "newObjectId": commit}
        for b in clean
    ]
    ok, res, detail = _pp._ado_rest_send(f"{base}/refs?api-version=7.1", "POST", payload, timeout)
    if not ok:
        return (False, None, detail or "branch ref creation failed")
    values = (res or {}).get("value") if isinstance(res, dict) else None
    if not isinstance(values, list) or len(values) != len(clean):
        return (False, None, detail or "malformed ADO refs create response")
    failures = []
    created = {}
    for entry in values:
        ref_name = str(entry.get("name") or "")
        short = ref_name[len("refs/heads/"):] if ref_name.startswith("refs/heads/") else ref_name
        if entry.get("success") is True:
            created[short] = str(entry.get("newObjectId") or commit)
        else:
            msg = entry.get("customMessage") or entry.get("updateStatus") or "rejected"
            failures.append(f"{short}: {msg}")
    if failures:
        return (False, None, "ADO ref creation failed — " + "; ".join(failures))
    return (True, {"branches": created, "commit": commit}, "")


def _auth_file_text_at_ref(path: str, ref: str, *, version_type: str = "branch", timeout: int = 30):
    """Read a text file from `AD-MFA-phonefactor-phoneApp-android` at a branch or commit ref."""
    _repo, base = _repo_base()
    ver = str(ref or "").strip()
    if version_type == "branch" and ver.startswith("refs/heads/"):
        ver = ver[len("refs/heads/"):]
    if not ver:
        return (False, None, "missing branch/commit ref")
    url = base + "/items?" + urlencode({
        "path": path,
        "includeContent": "true",
        "versionDescriptor.versionType": version_type,
        "versionDescriptor.version": ver,
        "api-version": "7.1",
        "$format": "json",
    })
    ok, raw, detail = _pp._ado_rest_get_text(url, timeout)
    if not ok:
        return (False, None, detail)
    try:
        item = _json.loads(raw)
    except (TypeError, ValueError) as exc:
        return (False, None, f"invalid item response for {path}@{ver}: {exc}")
    content = item.get("content") if isinstance(item, dict) else None
    if not isinstance(content, str):
        return (False, None, f"missing text content for {path}@{ver}")
    return (True, content, "")


def _extract_yaml_top_block(yaml_text: str, key: str) -> str:
    """Slice a single top-level YAML mapping section (e.g. `parameters:`) so `${{ }}` template
    expressions in other sections cannot interfere with `yaml.safe_load`."""
    lines = str(yaml_text or "").splitlines()
    start = None
    target = f"{key}:"
    for idx, line in enumerate(lines):
        if line.rstrip() == target or line.startswith(target + " "):
            start = idx
            break
    if start is None:
        return ""
    out = [lines[start]]
    for line in lines[start + 1:]:
        stripped = line.lstrip()
        if stripped and not stripped.startswith("#") and line[0] not in (" ", "\t", "-"):
            break
        out.append(line)
    return "\n".join(out)


def parse_pipeline_yaml_parameters(yaml_text: str) -> dict[str, dict]:
    """Parse top-level Azure Pipelines `parameters:` declarations into `{name: {type, default, values}}`."""
    import yaml

    block = _extract_yaml_top_block(yaml_text, "parameters")
    if not block:
        return {}
    try:
        parsed = yaml.safe_load(block) or {}
    except Exception:  # noqa: BLE001
        return {}
    raw_params = parsed.get("parameters") if isinstance(parsed, dict) else None
    if not isinstance(raw_params, list):
        return {}
    out: dict[str, dict] = {}
    for entry in raw_params:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        name = str(entry["name"]).strip()
        values = entry.get("values")
        out[name] = {
            "type": str(entry.get("type") or "string"),
            "default": entry.get("default"),
            "values": [str(v) for v in values] if isinstance(values, list) else None,
        }
    return out


def parse_pipeline_yaml_stages(yaml_text: str) -> list[str]:
    """Extract declared `- stage: <StageId>` identifiers from an Azure Pipelines YAML file."""
    stages: list[str] = []
    for m in _re_mod.finditer(r"^\s*-\s*stage:\s*([A-Za-z0-9_]+)\b", str(yaml_text or ""), _re_mod.M):
        sid = m.group(1)
        if sid not in stages:
            stages.append(sid)
    return stages


_AUTH_RC_YAML_PATH = "/.pipelines/AndroidBuildUnified.yml"
_AUTH_RELEASE_YAML_PATH = "/.pipelines/AndroidRelease.yml"
_AUTH_RC_REQUIRED_PARAMS = {
    "buildType": "ReleaseCandidate",
    "adAccountsVersion": "Default",
    "commonVersion": "Default",
    "msalVersion": "Default",
}
_AUTH_RC_OPTIONAL_PARAMS = {
    "forceBypassPlayIntegrityOnDemand": "true",
}


def resolve_auth_rc_template_parameters(
    branch_or_commit: str,
    *,
    version_type: str = "branch",
    desired_required: dict[str, str] | None = None,
    desired_optional: dict[str, str] | None = None,
    timeout: int = 30,
):
    """Introspect `.pipelines/AndroidBuildUnified.yml` at `branch_or_commit` and build the
    exact branch-compatible `templateParameters` dict for Pipeline 475778.

    - Required parameters (`buildType`, `adAccountsVersion`, `commonVersion`, `msalVersion`) MUST
      exist on the target branch (and satisfy declared `values:` if any); otherwise returns
      `(False, None, <clear drift detail>, meta)` BEFORE any POST call.
    - Optional overrides (e.g. `forceBypassPlayIntegrityOnDemand`) are included ONLY when
      declared in that branch's YAML, so older branches never fail with `HTTP 400: Unexpected parameter`.
    """
    req = dict(_AUTH_RC_REQUIRED_PARAMS if desired_required is None else desired_required)
    opt = dict(_AUTH_RC_OPTIONAL_PARAMS if desired_optional is None else desired_optional)
    ok, yaml_text, detail = _auth_file_text_at_ref(
        _AUTH_RC_YAML_PATH, branch_or_commit, version_type=version_type, timeout=timeout
    )
    meta = {
        "yaml_path": _AUTH_RC_YAML_PATH,
        "ref": branch_or_commit,
        "version_type": version_type,
        "declared_parameters": [],
        "applied_optional": [],
        "omitted_optional": [],
    }
    if not ok or not yaml_text:
        return (
            False,
            None,
            f"Could not read {_AUTH_RC_YAML_PATH} at {branch_or_commit} ({detail or 'empty file'})",
            meta,
        )
    declared = parse_pipeline_yaml_parameters(yaml_text)
    meta["declared_parameters"] = sorted(declared.keys())
    if not declared:
        return (
            False,
            None,
            f"No top-level `parameters:` declarations found in {_AUTH_RC_YAML_PATH} at {branch_or_commit}",
            meta,
        )

    problems = []
    resolved: dict[str, str] = {}
    for pname, pval in req.items():
        spec = declared.get(pname)
        if spec is None:
            problems.append(f"missing required parameter '{pname}'")
            continue
        allowed = spec.get("values")
        if allowed is not None and str(pval) not in allowed:
            problems.append(f"parameter '{pname}' does not allow '{pval}' (allowed: {', '.join(allowed)})")
            continue
        resolved[pname] = str(pval)

    if problems:
        return (
            False,
            None,
            f"Pipeline {AUTH_BUILD_DEF} YAML contract mismatch at {branch_or_commit}: "
            f"{'; '.join(problems)}. Declared parameters on this branch: "
            f"{', '.join(meta['declared_parameters'])}.",
            meta,
        )

    for pname, pval in opt.items():
        spec = declared.get(pname)
        if spec is None:
            meta["omitted_optional"].append(pname)
            continue
        allowed = spec.get("values")
        if allowed is not None and str(pval) not in allowed:
            meta["omitted_optional"].append(pname)
            continue
        resolved[pname] = str(pval)
        meta["applied_optional"].append(pname)

    return (True, resolved, "", meta)


def check_auth_pipeline_contracts(
    ref: str = "working",
    *,
    def_ids=(),
    timeout: int = 60,
) -> list[dict]:
    """Validate live Authenticator pipeline YAML contracts on `ref` for Entry Gate `build_access`."""
    ids = {int(x) for x in (def_ids or ()) if str(x).isdigit()}
    repo = coords.repo("authenticator")
    repo_base_web = f"{repo['org'].rstrip('/')}/{repo['project']}/_git/{repo['name']}"
    clean_ref = str(ref or "working").strip()
    if clean_ref.startswith("refs/heads/"):
        clean_ref = clean_ref[len("refs/heads/"):]
    out: list[dict] = []

    if AUTH_BUILD_DEF in ids:
        yaml_url = f"{repo_base_web}?path={quote(_AUTH_RC_YAML_PATH, safe='')}&version=GB{quote(clean_ref, safe='')}"
        ok, resolved, detail, meta = resolve_auth_rc_template_parameters(
            clean_ref, version_type="branch", timeout=timeout
        )
        if ok:
            opt_note = (
                f"; optional applied: {', '.join(meta['applied_optional'])}"
                if meta["applied_optional"]
                else (
                    f"; optional omitted (not on branch): {', '.join(meta['omitted_optional'])}"
                    if meta["omitted_optional"]
                    else ""
                )
            )
            msg = f"All required RC parameters verified ({', '.join(sorted(resolved.keys()))}{opt_note})"
        else:
            msg = detail
        out.append({
            "name": f"Contract: Pipeline {AUTH_BUILD_DEF} YAML parameters ({clean_ref})",
            "url": yaml_url,
            "ok": ok,
            "detail": msg,
        })

    if AUTH_SIGNOFF_DEF in ids:
        yaml_url = f"{repo_base_web}?path={quote(_AUTH_RELEASE_YAML_PATH, safe='')}&version=GB{quote(clean_ref, safe='')}"
        ok_y, ytxt, ydet = _auth_file_text_at_ref(
            _AUTH_RELEASE_YAML_PATH, clean_ref, version_type="branch", timeout=timeout
        )
        if not ok_y or not ytxt:
            out.append({
                "name": f"Contract: Pipeline {AUTH_SIGNOFF_DEF} YAML stages ({clean_ref})",
                "url": yaml_url,
                "ok": False,
                "detail": f"Could not read {_AUTH_RELEASE_YAML_PATH} at {clean_ref} ({ydet or 'empty'})",
            })
        else:
            found_stages = set(parse_pipeline_yaml_stages(ytxt))
            expected_stages = list(AUTH_STAGE_LABELS.keys())
            missing = [s for s in expected_stages if s not in found_stages]
            if missing:
                out.append({
                    "name": f"Contract: Pipeline {AUTH_SIGNOFF_DEF} YAML stages ({clean_ref})",
                    "url": yaml_url,
                    "ok": False,
                    "detail": (
                        f"Missing expected stage(s) in {_AUTH_RELEASE_YAML_PATH}@{clean_ref}: "
                        f"{', '.join(missing)}. Declared stages: {', '.join(sorted(found_stages))}."
                    ),
                })
            else:
                out.append({
                    "name": f"Contract: Pipeline {AUTH_SIGNOFF_DEF} YAML stages ({clean_ref})",
                    "url": yaml_url,
                    "ok": True,
                    "detail": f"All {len(expected_stages)} rollout/partner stages verified",
                })

    return out


def find_existing_auth_rc_build_for_commit(
    auth_branch: str,
    working_commit: str,
    *,
    min_queue_time: str | None = None,
    timeout: int = 60,
):
    """Find an already-queued or succeeded Authenticator RC build (def 475778) on `working_commit`
    so interrupted retries adopt the existing run instead of queueing a duplicate RC build."""
    from datetime import datetime, timedelta, timezone

    ref = _auth_build_ref(auth_branch)
    clean_sha = str(working_commit or "").strip().lower()
    if not ref or not clean_sha:
        return (True, None, "")
    ok, builds, detail = _pp._az_json(
        [
            "pipelines", "build", "list",
            "--definition-ids", str(AUTH_BUILD_DEF),
            "--org", AUTH_ORG,
            "--project", AUTH_PROJECT,
            "--branch", ref,
            "--top", "20",
        ],
        timeout,
    )
    if not ok:
        return (False, None, detail)
    min_dt = None
    if min_queue_time:
        try:
            min_dt = datetime.fromisoformat(str(min_queue_time).replace("Z", "+00:00")).astimezone(timezone.utc) - timedelta(seconds=60)
        except ValueError:
            min_dt = None
    for b in (builds if isinstance(builds, list) else []):
        if not isinstance(b, dict) or not _positive_build_id(b.get("id")):
            continue
        if str(b.get("sourceVersion") or "").strip().lower() != clean_sha:
            continue
        status_low = str(b.get("status") or "").strip().lower()
        result_low = str(b.get("result") or "").strip().lower()
        if status_low == "cancelling" or result_low in ("failed", "canceled", "partiallysucceeded"):
            continue
        tp = b.get("templateParameters") if isinstance(b.get("templateParameters"), dict) else {}
        tags = [str(t).strip() for t in (b.get("tags") or ())]
        is_rc = str(tp.get("buildType") or "").strip() == "ReleaseCandidate" or "BuildType-ReleaseCandidate" in tags
        if not is_rc:
            continue
        if min_dt is not None:
            raw_qt = b.get("queueTime") or b.get("startTime")
            if raw_qt:
                try:
                    q_dt = datetime.fromisoformat(str(raw_qt).replace("Z", "+00:00")).astimezone(timezone.utc)
                    if q_dt < min_dt:
                        continue
                except ValueError:
                    pass
        run_id = int(b["id"])
        return (
            True,
            {
                "run_id": run_id,
                "build_number": b.get("buildNumber"),
                "branch": ref,
                "url": auth_build_url(run_id),
                "adopted_existing": True,
            },
            "",
        )
    return (True, None, "")


def queue_auth_rc_build(auth_branch: str, *, template_parameters: dict[str, str] | None = None, timeout: int = 60):
    """Queue `msazure/One` def 475778 (`AndroidBuildBroker1ES`) as a pinned-GA ReleaseCandidate
    build on `refs/heads/working-release/YYYY/MM/DD` (auto-triggers def 444678 UI tests)."""
    ref = _auth_build_ref(auth_branch)
    if not ref:
        return (False, None, "no authenticator release branch known (cut branches first)")
    url = f"{AUTH_ORG.rstrip('/')}/{AUTH_PROJECT}/_apis/pipelines/{AUTH_BUILD_DEF}/runs?api-version=7.1"
    tp = dict(template_parameters) if isinstance(template_parameters, dict) and template_parameters else dict(_AUTH_RC_REQUIRED_PARAMS)
    body = {
        "resources": {"repositories": {"self": {"refName": ref}}},
        "templateParameters": tp,
    }
    ok, data, detail = _pp._ado_rest_send(url, "POST", body, timeout)
    if not ok or not isinstance(data, dict) or not _positive_build_id(data.get("id")):
        hint = " — run `az login`" if str(detail).startswith("AUTH") else ""
        return (False, None, f"{detail or 'failed to queue pipeline 475778'}{hint}")
    run_id = int(data["id"])
    return (True, {
        "run_id": run_id,
        "build_number": data.get("name"),
        "branch": ref,
        "url": auth_build_url(run_id),
    }, "")


__all__ = ['AUTH_ALPHA_STAGE_ID', 'AUTH_ALPHA_STAGE_NAME', 'AUTH_BETA_STAGE_ID', 'AUTH_BETA_STAGE_NAME', 'AUTH_BUILD_DEF', 'AUTH_NGMS_STAGE_ID', 'AUTH_NGMS_STAGE_NAME', 'AUTH_ORG', 'AUTH_PROD_100_STAGE_ID', 'AUTH_PROD_100_STAGE_NAME', 'AUTH_PROD_25_STAGE_ID', 'AUTH_PROD_25_STAGE_NAME', 'AUTH_PROD_50_STAGE_ID', 'AUTH_PROD_50_STAGE_NAME', 'AUTH_PROD_5_STAGE_ID', 'AUTH_PROD_5_STAGE_NAME', 'AUTH_PROJECT', 'AUTH_RELEASE_APP_DEF', 'AUTH_SIGNOFF_DEF', 'AUTH_SIGNOFF_STAGE_ID', 'AUTH_SIGNOFF_STAGE_NAME', 'AUTH_STAGE_LABELS', 'AUTH_TEST_DEF', 'AUTH_UI_PASS_THRESHOLD', 'AUTH_UI_SUITES', 'AUTH_WHATS_NEW_STAGE_ID', 'AUTH_WHATS_NEW_STAGE_NAME', '_AUTH_RC_VERSION', '_AUTH_RELEASE_VERSION', '_ZERO_SHA', '_auth_build_ref', '_auth_test_source_build_id', '_release_ref', 'auth_branch_url', 'auth_build_url', 'auth_signoff_def', 'auth_ui_suite_rates', 'check_aosp_ngms_package', 'check_auth_pipeline_contracts', 'classify_release_commits', 'create_auth_branch_refs', 'create_lightweight_tag', 'ecs_flight_changes', 'find_auth_ecs_build', 'find_existing_auth_rc_build_for_commit', 'find_auth_freeze_pr', 'find_auth_release_build', 'find_final_auth_build', 'find_auth_signoff_run', 'find_auth_ui_test_build', 'inspect_auth_branch_refs', 'list_auth_release_branches', 'merged_release_prs', 'normalize_ngms_semver', 'parse_ecs_flights', 'parse_pipeline_yaml_parameters', 'parse_pipeline_yaml_stages', 'queue_auth_rc_build', 'queue_auth_ui_tests', 'read_auth_signoff_run', 'release_change_manifest', 'resolve_auth_rc_template_parameters', 'signoff_stage_failed', 'signoff_stage_started', 'start_auth_signoff_stage']
