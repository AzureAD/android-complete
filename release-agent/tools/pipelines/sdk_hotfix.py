# Copyright (c) Microsoft Corporation. All rights reserved.
"""SDK Hotfix pipeline (IdentityDivision/Engineering def 3033) & Auth gradle.properties updater."""
from __future__ import annotations

from collections.abc import Mapping
import os
import re
from urllib.parse import quote

from tools.coordinates import coords
from tools import pipelines as _pp
from tools.pipelines.orchestrator import (
    ENGINEERING_ORG,
    ENGINEERING_PROJECT,
    _numeric_build_id,
    _pending_checkpoint,
)

SDK_HOTFIX_DEF = coords.pipeline_def("sdk_hotfix")  # 3033 — AuthClientAndroidPipelines/production/hot-fix/hot-fix.yml
SDK_HOTFIX_PIPELINE_YAML_URL = (
    "https://identitydivision.visualstudio.com/Engineering/_git/"
    "AuthClientAndroidPipelines?path=/production/hot-fix/hot-fix.yml"
)
SDK_HOTFIX_GUIDE_URL = (
    "https://identitydivision.visualstudio.com/Engineering/_git/"
    "AuthClientAndroidPipelines?path=/docs/hot-fix-pipeline-user-guide.md&_a=preview"
)

SDK_HOTFIX_STAGE_LABELS = {
    "VersionResolution": "Validate Input and Resolve Versions",
    "ValidateBranchesAndLibraries": "Validate Branches and Libraries",
    "BranchSetup": "Branch Setup and Creation",
    "TriggerRCTesting": "Trigger RC Testing",
    "RemoveRC": "Remove RC Suffix from Versions",
    "PublishInternal": "Publish Internal Hotfix Packages",
    "PublishToMavenCentral": "Publish Hotfix to Maven Central",
    "UpdatePipelineVariables": "Update Pipeline Variables",
    "CreateBranchesForAutomatedPRs": "Create Branches for Automated PRs",
    "PublishGitHubReleaseNotes": "Publish GitHub Release Notes",
}
SDK_HOTFIX_LABEL_TO_STAGE_ID = {label: sid for sid, label in SDK_HOTFIX_STAGE_LABELS.items()}

SDK_HOTFIX_PREP_STAGE_IDS = (
    "VersionResolution",
    "ValidateBranchesAndLibraries",
    "BranchSetup",
)
SDK_HOTFIX_RC_STAGE_ID = "TriggerRCTesting"
SDK_HOTFIX_REMOVE_RC_STAGE_ID = "RemoveRC"
SDK_HOTFIX_PUBLISH_STAGE_IDS = (
    "RemoveRC",
    "PublishInternal",
    "PublishToMavenCentral",
    "UpdatePipelineVariables",
    "CreateBranchesForAutomatedPRs",
)
SDK_HOTFIX_NOTES_STAGE_ID = "PublishGitHubReleaseNotes"

SDK_COMPONENT_ORDER = ("common", "msal", "broker")
_SDK_VERSION_TAG_PREFIXES = {
    "common": "HotfixCommonVersion-",
    "msal": "HotfixMsalVersion-",
    "broker": "HotfixBrokerVersion-",
}
_GRADLE_PROP_KEYS = {
    "broker": "broker_adAccountsVersion",
    "common": "broker_commonVersion",
    "msal": "broker_msalVersion",
}
_AUTH_GRADLE_PROPS_PATH = "/PhoneFactor/gradle.properties"
_SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:[-+][A-Za-z0-9._-]+)?$")
_STRICT_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_CHANGELOG_VER_RE = re.compile(r"^(?:Version|v)\s+(\d+\.\d+\.\d+)\b", re.IGNORECASE)
_COMMON_DEP_RE = re.compile(r"Update\s+common\s*@\s*v?(\d+\.\d+\.\d+)", re.IGNORECASE)

# Azure Artifacts feed checked by #3033 Stage 2 (`check-version-exists-in-feed.ps1`).
_ARTIFACTS_ORG = "identitydivision"
_ARTIFACTS_FEED_ID = "721ea09d-097d-4c5f-b8d3-56d4b5ff53ec"
_ARTIFACTS_FEED_URL = "https://identitydivision.visualstudio.com/Engineering/_artifacts/feed/AndroidADAL"
_SDK_FEED_PACKAGES: dict[str, tuple[str, ...]] = {
    "common": ("com.microsoft.identity:common", "com.microsoft.identity:common4j"),
    "msal": ("com.microsoft.identity.client:msal",),
    "broker": ("com.microsoft.workplace:ad-accounts-for-android", "com.microsoft.identity:broker4j"),
}
# Exact ADO pipeline variable names on def #3033 (verified via `az pipelines variable list --pipeline-id 3033`).
_SDK_OVERRIDE_VAR_NAMES: dict[str, str] = {
    "broker": "broker.hot.fix.version",
    "common": "common.hot.fix.version",
    "msal": "msal.hot.fix.version",
}


def sdk_hotfix_build_url(build_id: int | str) -> str:
    return f"{ENGINEERING_ORG.rstrip('/')}/{ENGINEERING_PROJECT}/_build/results?buildId={build_id}&view=results"


def normalize_sdk_component_inputs(
    *,
    broker_version: str | None = None,
    common_version: str | None = None,
    msal_version: str | None = None,
) -> dict[str, str]:
    """Normalize component version inputs into `{'broker': ..., 'common': ..., 'msal': ...}` with 'skip' defaults."""
    def _clean(val: str | None) -> str:
        s = str(val or "").strip()
        if not s or s.lower() == "skip":
            return "skip"
        if s.lower().startswith("v") and _SEMVER_RE.fullmatch(s[1:]):
            s = s[1:]
        if not _SEMVER_RE.fullmatch(s):
            raise ValueError(f"Invalid SDK base version {val!r}; expected X.Y.Z or 'skip'")
        return s

    return {
        "broker": _clean(broker_version),
        "common": _clean(common_version),
        "msal": _clean(msal_version),
    }


def resolve_expected_sdk_components(sdk_components: Mapping[str, str] | None) -> tuple[str, ...]:
    """Return the canonical ordered tuple of components that WILL receive hotfix versions.

    Matches `determine-hotfix-version.sh`:
      - If `common != 'skip'`, ALL three (`common`, `msal`, `broker`) receive hotfix versions.
      - Otherwise, ONLY explicitly non-'skip' components receive hotfix versions.
    """
    if not isinstance(sdk_components, Mapping):
        return ()
    common = str(sdk_components.get("common") or "skip").strip()
    if common and common.lower() != "skip":
        return SDK_COMPONENT_ORDER
    out = []
    for key in SDK_COMPONENT_ORDER:
        val = str(sdk_components.get(key) or "skip").strip()
        if val and val.lower() != "skip":
            out.append(key)
    return tuple(out)


def extract_sdk_hotfix_versions(build: Mapping | None) -> dict[str, str]:
    """Parse `Hotfix{Common,Msal,Broker}Version-<v>` build tags from a #3033 build.

    Returns only patched components (omitting 'skip'/absent entries).
    """
    tags = (build or {}).get("tags") or []
    out: dict[str, str] = {}
    for raw in tags:
        s = str(raw or "").strip()
        for key, prefix in _SDK_VERSION_TAG_PREFIXES.items():
            if s.startswith(prefix):
                val = s[len(prefix):].strip()
                if val and val.lower() != "skip":
                    out[key] = val
    return out


def find_active_matching_sdk_hotfix_run(
    *,
    template_parameters: Mapping[str, str],
    branch: str = "refs/heads/main",
    min_queue_time: str | None = None,
    exclude_run_ids: set[str] | frozenset[str] | None = None,
    timeout: int = 60,
    org: str = ENGINEERING_ORG,
    project: str = ENGINEERING_PROJECT,
    def_id: int = SDK_HOTFIX_DEF,
) -> tuple[bool, dict | None, str]:
    """Check ADO for an already-running #3033 Hot fix run with identical `templateParameters`
    queued in the current attempt window so interrupted retries adopt rather than double-queue."""
    from datetime import datetime, timedelta, timezone

    ref = str(branch or "refs/heads/main").strip()
    if not ref.startswith("refs/"):
        ref = f"refs/heads/{ref}"
    ok, builds, detail = _pp._az_json(
        [
            "pipelines", "build", "list",
            "--definition-ids", str(def_id),
            "--org", org,
            "--project", project,
            "--branch", ref,
            "--top", "15",
        ],
        timeout,
    )
    if not ok:
        return (False, None, detail)
    excluded = {str(x).strip() for x in (exclude_run_ids or ()) if str(x).strip()}
    min_dt = None
    if min_queue_time:
        try:
            min_dt = datetime.fromisoformat(str(min_queue_time).replace("Z", "+00:00")).astimezone(timezone.utc) - timedelta(seconds=60)
        except ValueError:
            min_dt = None
    expected_tp = {
        k: str(template_parameters.get(k) or "").strip()
        for k in ("brokerVersion", "commonVersion", "msalVersion", "isLatestRelease")
    }
    for b in (builds if isinstance(builds, list) else []):
        if not isinstance(b, Mapping):
            continue
        bid = _numeric_build_id(b.get("id"))
        if bid is None or str(bid) in excluded:
            continue
        status_low = str(b.get("status") or "").strip().lower()
        if status_low not in ("inprogress", "notstarted"):
            continue
        tp = b.get("templateParameters") if isinstance(b.get("templateParameters"), Mapping) else {}
        actual_tp = {
            k: str(tp.get(k) or "").strip()
            for k in ("brokerVersion", "commonVersion", "msalVersion", "isLatestRelease")
        }
        if actual_tp["isLatestRelease"]:
            actual_tp["isLatestRelease"] = actual_tp["isLatestRelease"].lower()
        if expected_tp["isLatestRelease"]:
            expected_tp["isLatestRelease"] = expected_tp["isLatestRelease"].lower()
        if actual_tp != expected_tp:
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
        return (
            True,
            {
                "run_id": str(bid),
                "build_id": str(bid),
                "url": sdk_hotfix_build_url(bid),
                "state": b.get("status"),
                "template_parameters": dict(tp),
                "adopted_existing": True,
            },
            "",
        )
    return (True, None, "")


def queue_sdk_hotfix_run(
    *,
    broker_version: str = "skip",
    common_version: str = "skip",
    msal_version: str = "skip",
    is_latest_release: bool = True,
    version_overrides: Mapping[str, str] | None = None,
    branch: str = "refs/heads/main",
    timeout: int = 60,
) -> tuple[bool, dict | None, str]:
    """Queue `IdentityDivision/Engineering` def 3033 (`Hot fix`) via ADO Pipelines Runs API."""
    norm = normalize_sdk_component_inputs(
        broker_version=broker_version,
        common_version=common_version,
        msal_version=msal_version,
    )
    if all(v == "skip" for v in norm.values()):
        return (False, None, "At least one of brokerVersion, commonVersion, or msalVersion must be non-'skip'.")

    ref = str(branch or "refs/heads/main").strip()
    if not ref.startswith("refs/"):
        ref = f"refs/heads/{ref}"

    body: dict = {
        "resources": {"repositories": {"self": {"refName": ref}}},
        "templateParameters": {
            "brokerVersion": norm["broker"],
            "commonVersion": norm["common"],
            "msalVersion": norm["msal"],
            "isLatestRelease": "true" if bool(is_latest_release) else "false",
        },
    }
    overrides = version_overrides or {}
    variables: dict[str, dict] = {}
    for k, var_name in _SDK_OVERRIDE_VAR_NAMES.items():
        val = str(overrides.get(k) or "").strip()
        if val:
            variables[var_name] = {"value": val, "isSecret": False}
    if variables:
        body["variables"] = variables

    url = (
        f"{ENGINEERING_ORG.rstrip('/')}/{ENGINEERING_PROJECT}/_apis/pipelines/"
        f"{SDK_HOTFIX_DEF}/runs?api-version=7.1"
    )
    ok, data, detail = _pp._ado_rest_send(url, "POST", body, timeout)
    if not ok:
        return (False, None, detail)
    run_id = _numeric_build_id((data or {}).get("id")) if isinstance(data, Mapping) else None
    if run_id is None:
        return (False, None, "ADO pipelines/runs returned no numeric run id")
    web_url = (
        (((data or {}).get("_links") or {}).get("web") or {}).get("href")
        or sdk_hotfix_build_url(run_id)
    )
    return (
        True,
        {
            "run_id": str(run_id),
            "build_id": str(run_id),
            "url": web_url,
            "state": (data or {}).get("state"),
            "template_parameters": dict(body["templateParameters"]),
        },
        "",
    )


def find_sdk_hotfix_run(
    pinned_run_id: int | str | None = None,
    timeout: int = 60,
    *,
    org: str = ENGINEERING_ORG,
    project: str = ENGINEERING_PROJECT,
    def_id: int = SDK_HOTFIX_DEF,
) -> tuple[bool, dict | None, str]:
    """Fetch a pinned #3033 Hot fix run (or return None if no run_id is pinned yet)."""
    pinned_num = _numeric_build_id(pinned_run_id)
    if pinned_num is None:
        return (True, None, "no SDK hotfix run_id pinned yet")
    ok, shown, detail = _pp._az_json(
        [
            "pipelines", "build", "show", "--id", str(pinned_num),
            "--org", org, "--project", project,
        ],
        timeout,
    )
    if not ok:
        return (False, None, detail)
    if not isinstance(shown, Mapping) or _numeric_build_id(shown.get("id")) != pinned_num:
        return (False, None, f"malformed SDK hotfix build {pinned_num}")
    shown_def = (shown.get("definition") or {}).get("id") if isinstance(shown.get("definition"), Mapping) else None
    if shown_def is not None and str(shown_def) != str(def_id):
        return (False, None, f"build {pinned_num} is definition {shown_def}, expected {def_id}")
    return (True, dict(shown), "")


def sdk_hotfix_mrwp_run_ids(
    build: Mapping | None,
    timeout: int = 90,
    *,
    org: str = ENGINEERING_ORG,
    project: str = ENGINEERING_PROJECT,
) -> tuple[bool, dict | None, str, str]:
    """Resolve the two MRWP (def 2519) build IDs triggered by #3033 Stage 4 (`TriggerRCTesting`).

    PRIMARY — build tags `HF<N>-ECS=<id>` / `HF<N>-Local=<id>` (and `RC<N>-*` as fallback).
    SECONDARY — parse 'Trigger ADO Pipeline' task logs from #3033's timeline.
    Returns `(ok, {"ECS": id, "Local": id, "rc": N}, detail, source)`.
    """
    tags = (build or {}).get("tags") or []
    by_iter: dict[int, dict[str, str]] = {}
    for t in tags:
        m = re.match(r"(?:HF|RC)(\d+)-(ECS|Local)=(\d+)$", str(t).strip())
        if m:
            by_iter.setdefault(int(m.group(1)), {})[m.group(2)] = m.group(3)
    complete = [n for n, d in by_iter.items() if d.get("ECS") and d.get("Local")]
    if complete:
        n = max(complete)
        return (True, {"ECS": by_iter[n]["ECS"], "Local": by_iter[n]["Local"], "rc": n}, "", "tags")

    bid = _numeric_build_id((build or {}).get("id")) if isinstance(build, Mapping) else None
    if bid is None:
        return (False, None, "SDK hotfix build has no numeric id", "logs")
    ok, recs, detail = _pp.get_timeline(org, project, bid, timeout)
    if not ok:
        return (False, None, detail, "logs")
    trigger_tasks = [
        r for r in (recs or [])
        if r.get("type") == "Task"
        and r.get("name") == "Trigger ADO Pipeline"
        and (r.get("log") or {}).get("id")
    ]
    found: dict[str, list[str]] = {"ECS": [], "Local": []}
    base = org.rstrip("/")
    for t in trigger_tasks:
        log_id = t["log"]["id"]
        url = f"{base}/{project}/_apis/build/builds/{bid}/logs/{log_id}?api-version=7.1"
        ok2, txt, _ = _pp._ado_rest_get_text(url, timeout)
        if not ok2 or not txt:
            continue
        m_id = re.search(r"Run ID:\s*(\d+)", txt)
        m_pr = re.search(r"Flight Provider:\s*(ECS|Local)", txt, re.IGNORECASE)
        if m_id and m_pr:
            prov = "ECS" if m_pr.group(1).upper() == "ECS" else "Local"
            found[prov].append(m_id.group(1))
    ecs, local = _pp._newest_id(found["ECS"]), _pp._newest_id(found["Local"])
    if ecs or local:
        return (True, {"ECS": ecs, "Local": local, "rc": None}, "", "logs")
    return (True, None, f"no HF<N>-ECS / HF<N>-Local MRWP runs resolved yet for build #{bid}", "logs")


def sdk_hotfix_stage_state(
    pinned_run_id: int | str,
    stage_id: str,
    timeout: int = 60,
    *,
    org: str = ENGINEERING_ORG,
    project: str = ENGINEERING_PROJECT,
) -> tuple[bool, dict | None, str]:
    """Return `(ok, {state, result, build_id, stage_id, name}, detail)` for a stage on #3033."""
    bid = _numeric_build_id(pinned_run_id)
    if bid is None:
        return (False, None, "no SDK hotfix build id pinned")
    ok, recs, detail = _pp.get_timeline(org, project, bid, timeout)
    if not ok:
        return (False, None, detail)
    label = SDK_HOTFIX_STAGE_LABELS.get(stage_id, stage_id)
    match = None
    for r in (recs or []):
        if r.get("type") != "Stage":
            continue
        if r.get("identifier") == stage_id or r.get("name") in (stage_id, label):
            match = r
            break
    if not match:
        return (True, None, f"stage '{stage_id}' not reached yet on build #{bid}")
    return (
        True,
        {
            "state": match.get("state"),
            "result": match.get("result"),
            "build_id": str(bid),
            "stage_id": match.get("identifier") or stage_id,
            "name": match.get("name") or label,
        },
        "",
    )


def find_sdk_hotfix_pending_approval(
    pinned_run_id: int | str,
    timeout: int = 90,
    *,
    org: str = ENGINEERING_ORG,
    project: str = ENGINEERING_PROJECT,
) -> tuple[bool, dict | None, str]:
    """Find a parked manual approval on pinned #3033 build (`TriggerRCTesting`, `RemoveRC`, or `PublishGitHubReleaseNotes`)."""
    bid = _numeric_build_id(pinned_run_id)
    if bid is None:
        return (False, None, "no SDK hotfix build id pinned")
    okt, recs, dt = _pp.get_timeline(org, project, bid, timeout)
    if not okt:
        return (False, None, dt)
    checked, checkpoint, dc = _pending_checkpoint(recs)
    if not checked:
        return (False, None, dc)
    if checkpoint is None:
        return (True, None, f"SDK hotfix build #{bid} is not parked at a manual approval")
    oka, approval_id, da = _pp._pending_approval_for_build(org, project, bid, timeout)
    if not oka:
        return (False, None, da)
    if not approval_id:
        return (True, None, f"no pending approval visible to you on build #{bid}")
    checked2, current_recs, dc2 = _pp.get_timeline(org, project, bid, timeout)
    if not checked2:
        return (False, None, dc2)
    checked3, current_cp, dc3 = _pending_checkpoint(current_recs)
    if not checked3 or current_cp != checkpoint:
        return (False, None, dc3 or "approval checkpoint changed during discovery; inspect the ADO gate")
    stage_id = checkpoint[3] if len(checkpoint) > 3 and checkpoint[3] else checkpoint[2]
    stage_label = SDK_HOTFIX_STAGE_LABELS.get(str(stage_id), str(checkpoint[2] or stage_id))
    return (
        True,
        {
            "approval_id": approval_id,
            "build_id": bid,
            "stage_id": stage_id,
            "stage": stage_label,
            "build_url": sdk_hotfix_build_url(bid),
        },
        "",
    )


def _latest_version_from_changelog(path: str) -> str | None:
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh):
                if idx > 200:
                    break
                m = _CHANGELOG_VER_RE.match(line.strip())
                if m:
                    return m.group(1)
    except OSError:
        return None
    return None


def _parse_semver_tuple(ver: str | None) -> tuple[int, int, int] | None:
    s = str(ver or "").strip()
    if s.lower().startswith("v"):
        s = s[1:]
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)\b", s)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def infer_is_latest_release(
    sdk_components: Mapping[str, str] | None,
    latest_versions: Mapping[str, str | None] | None = None,
) -> tuple[bool, str]:
    """Automatically infer `isLatestRelease` by comparing requested base version(s) against latest changelogs.

    Returns `(is_latest, reason)`:
      - `False` if ANY requested component is strictly older than its latest released version.
      - `True` otherwise (matches or is newer than local changelog tip, or no comparison data available).
    """
    if not isinstance(sdk_components, Mapping):
        return (True, "defaulting to latest release")
    latest = dict(latest_versions) if isinstance(latest_versions, Mapping) else discover_latest_sdk_versions()
    older: list[str] = []
    matched: list[str] = []
    for key in SDK_COMPONENT_ORDER:
        raw = str(sdk_components.get(key) or "skip").strip()
        if not raw or raw.lower() == "skip":
            continue
        cur_t = _parse_semver_tuple(raw)
        lat_raw = latest.get(key)
        lat_t = _parse_semver_tuple(lat_raw)
        if cur_t is None or lat_t is None:
            continue
        if cur_t < lat_t:
            older.append(f"{key} {raw} < latest {lat_raw}")
        else:
            matched.append(f"{key} {raw}")
    if older:
        return (False, f"Older release ({', '.join(older)}) — isLatestRelease=false")
    if matched:
        return (True, f"Latest release ({', '.join(matched)}) — isLatestRelease=true")
    return (True, "Latest release (isLatestRelease=true)")


_SDK_REPO_REFS = {
    "common": {
        "label": "Common",
        "repo": "AzureAD/microsoft-authentication-library-common-for-android",
        "hostname": None,
        "releases_url": "https://github.com/AzureAD/microsoft-authentication-library-common-for-android/releases",
    },
    "msal": {
        "label": "MSAL",
        "repo": "AzureAD/microsoft-authentication-library-for-android",
        "hostname": None,
        "releases_url": "https://github.com/AzureAD/microsoft-authentication-library-for-android/releases",
    },
    "broker": {
        "label": "Broker",
        "repo": "security/ad-accounts-for-android",
        "hostname": "msft.ghe.com",
        "releases_url": "https://msft.ghe.com/security/ad-accounts-for-android/releases",
    },
}


def check_sdk_base_tag_exists(
    component: str,
    version: str,
    *,
    timeout: int = 20,
) -> tuple[bool, bool, str]:
    """Verify whether release tag `v<version>` exists in the component's GitHub/GHE repo.

    Returns `(ok, exists, detail)`:
      - `(True, True, "")` when the tag exists.
      - `(True, False, reason)` when GitHub/GHE returns 404 (definitely does not exist).
      - `(False, False, detail)` on auth/CLI/network errors.
    """
    import shutil
    import subprocess

    meta = _SDK_REPO_REFS.get(str(component or "").strip().lower())
    if not meta:
        return (False, False, f"unknown SDK component {component!r}")
    ver = str(version or "").strip()
    if ver.lower().startswith("v"):
        ver = ver[1:]
    gh = shutil.which("gh")
    if not gh:
        return (False, False, "gh CLI not found on PATH")

    tag = f"v{ver}"
    cmd = [gh, "api"]
    if meta["hostname"]:
        cmd.extend(["--hostname", meta["hostname"]])
    cmd.append(f"repos/{meta['repo']}/git/ref/tags/{quote(tag, safe='')}")
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace",
        )
    except (subprocess.TimeoutExpired, OSError) as exc:
        return (False, False, f"gh api timed out/failed checking {meta['label']} {tag}: {exc}")

    if proc.returncode == 0:
        return (True, True, "")
    err = (proc.stderr or proc.stdout or "").strip()
    if "404" in err or "Not Found" in err:
        return (
            True,
            False,
            f"{meta['label']} base version `{tag}` does not exist in `{meta['repo']}` "
            f"(see {meta['releases_url']}).",
        )
    return (False, False, f"could not verify {meta['label']} tag `{tag}` ({err[:200]})")


def increment_patch_version(version: str) -> str | None:
    """Increment the patch segment of `X.Y.Z` -> `X.Y.(Z+1)` (matching `version-helper.sh`)."""
    t = _parse_semver_tuple(version)
    if t is None:
        return None
    return f"{t[0]}.{t[1]}.{t[2] + 1}"


def fetch_feed_package_versions(
    package_name: str,
    *,
    timeout: int = 30,
) -> tuple[bool, set[str], str]:
    """Query Azure Artifacts (`AndroidADAL`) for all published strict `X.Y.Z` versions of `package_name`."""
    url = (
        f"https://feeds.dev.azure.com/{_ARTIFACTS_ORG}/_apis/packaging/feeds/{_ARTIFACTS_FEED_ID}/packages"
        f"?protocolType=maven&packageNameQuery={quote(package_name, safe='')}"
        "&includeAllVersions=true&api-version=7.1-preview.1"
    )
    ok, data, detail = _pp._ado_rest_get(url, timeout)
    if not ok:
        return (False, set(), detail)
    found: set[str] = set()
    for entry in ((data or {}).get("value") or ()):
        if not isinstance(entry, Mapping) or entry.get("name") != package_name:
            continue
        for v in (entry.get("versions") or ()):
            raw = str((v or {}).get("version") or "").strip()
            if _STRICT_SEMVER_RE.fullmatch(raw):
                found.add(raw)
    return (True, found, "")


def fetch_published_sdk_versions(
    component: str,
    *,
    timeout: int = 30,
    pkg_fetcher=None,
) -> tuple[bool, set[str], str]:
    """Return the union of strict `X.Y.Z` versions published in `AndroidADAL` across all packages of `component`."""
    pkgs = _SDK_FEED_PACKAGES.get(str(component or "").strip().lower())
    if not pkgs:
        return (False, set(), f"unknown SDK component {component!r}")
    fetcher = pkg_fetcher or fetch_feed_package_versions
    union: set[str] = set()
    for pkg in pkgs:
        ok, vers, detail = fetcher(pkg, timeout=timeout)
        if not ok:
            return (False, set(), f"{pkg}: {detail}")
        union |= vers
    return (True, union, "")


def _all_versions_from_changelog(path: str) -> list[str]:
    if not os.path.isfile(path):
        return []
    out: list[str] = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = _CHANGELOG_VER_RE.match(line.strip())
                if m:
                    out.append(m.group(1))
    except OSError:
        return []
    return out


def discover_patchable_sdk_versions(
    workspace_root: str | None = None,
    *,
    include_live_feed: bool = True,
    feed_fetcher=None,
    top_lines: int = 12,
) -> dict[str, list[dict]]:
    """Discover ONLY the latest unpatched base version per `major.minor` release line for each SDK.

    Combines changelog release lines (filtering out test/rogue major versions) with live
    `AndroidADAL` Azure Artifacts versions so any minor line that already had a hotfix
    published (e.g. `16.2.1` or `25.1.1`) surfaces that latest patch as the ONLY selectable
    base for that line — preventing `16.2.0 -> 16.2.1` collisions in #3033 Stage 2.

    Returns `{component: [{"version": "16.8.1", "next_version": "16.8.2", "is_latest": True}, ...]}`.
    """
    from concurrent.futures import ThreadPoolExecutor

    root = workspace_root or os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    )
    changelog_paths = {
        "common": os.path.join(root, "common", "changelog.txt"),
        "msal": os.path.join(root, "msal", "changelog"),
        "broker": os.path.join(root, "broker", "changes.txt"),
    }

    feed_versions: dict[str, set[str]] = {k: set() for k in SDK_COMPONENT_ORDER}
    if include_live_feed:
        fetcher = feed_fetcher or fetch_published_sdk_versions
        with ThreadPoolExecutor(max_workers=3) as pool:
            futs = {comp: pool.submit(fetcher, comp) for comp in SDK_COMPONENT_ORDER}
            for comp, fut in futs.items():
                try:
                    ok, vers, _ = fut.result()
                    if ok and vers:
                        feed_versions[comp] = set(vers)
                except Exception:  # noqa: BLE001
                    pass

    result: dict[str, list[dict]] = {}
    for comp in SDK_COMPONENT_ORDER:
        changelog_vers = _all_versions_from_changelog(changelog_paths[comp])
        known_minor_lines: set[tuple[int, int]] = set()
        by_minor: dict[tuple[int, int], tuple[int, int, int]] = {}

        for raw in changelog_vers:
            t = _parse_semver_tuple(raw)
            if t is None:
                continue
            mm = (t[0], t[1])
            known_minor_lines.add(mm)
            if mm not in by_minor or t > by_minor[mm]:
                by_minor[mm] = t

        # Advance any known minor line (or newer release line within 1 major of changelog max)
        # using live Azure Artifacts versions so published hotfixes (like 16.2.1 / 25.1.1) win.
        max_changelog_major = max((t[0] for t in by_minor.values()), default=0)
        for raw in feed_versions.get(comp) or ():
            t = _parse_semver_tuple(raw)
            if t is None:
                continue
            mm = (t[0], t[1])
            if mm in known_minor_lines or (
                max_changelog_major > 0 and t[0] <= max_changelog_major and mm in by_minor
            ):
                if mm not in by_minor or t > by_minor[mm]:
                    by_minor[mm] = t

        ordered = sorted(by_minor.values(), reverse=True)[:top_lines]
        items: list[dict] = []
        for idx, t in enumerate(ordered):
            ver_str = f"{t[0]}.{t[1]}.{t[2]}"
            next_str = f"{t[0]}.{t[1]}.{t[2] + 1}"
            items.append({
                "version": ver_str,
                "next_version": next_str,
                "is_latest": idx == 0,
            })
        result[comp] = items
    return result


def _parse_common_deps_from_changelog(path: str) -> tuple[dict[str, str], dict[tuple[int, int], str]]:
    """Parse `Update common @X.Y.Z` lines from `msal/changelog` or `broker/changes.txt`.

    Returns `(by_version, by_minor_line)` where `by_version["8.7.0"] = "25.1.0"` and
    `by_minor_line[(8, 7)] = "25.1.0"` (fallback for patch releases that omit repeating the line).
    """
    by_ver: dict[str, str] = {}
    by_mm: dict[tuple[int, int], str] = {}
    if not os.path.isfile(path):
        return (by_ver, by_mm)
    cur_ver: str | None = None
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = _CHANGELOG_VER_RE.match(line.strip())
                if m:
                    cur_ver = m.group(1)
                    continue
                if cur_ver and cur_ver not in by_ver:
                    cm = _COMMON_DEP_RE.search(line)
                    if cm:
                        dep = cm.group(1)
                        by_ver[cur_ver] = dep
                        t = _parse_semver_tuple(cur_ver)
                        if t is not None:
                            mm = (t[0], t[1])
                            if mm not in by_mm:
                                by_mm[mm] = dep
    except OSError:
        pass
    return (by_ver, by_mm)


def discover_sdk_release_trains(
    workspace_root: str | None = None,
    *,
    include_live_feed: bool = True,
    feed_fetcher=None,
    top_trains: int = 12,
) -> list[dict]:
    """Build coherent, compatible SDK Release Trains anchored by Common's `major.minor` lines.

    Each train pairs the latest unpatched version (merging changelogs + live `AndroidADAL` feed)
    of Common, MSAL, and Broker that share the same Common dependency line, so selecting a train
    makes cross-month version mismatches and already-published patch collisions impossible.
    """
    root = workspace_root or os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    )
    patchable = discover_patchable_sdk_versions(
        root,
        include_live_feed=include_live_feed,
        feed_fetcher=feed_fetcher,
        top_lines=max(top_trains * 2, 24),
    )
    msal_by_ver, msal_by_mm = _parse_common_deps_from_changelog(os.path.join(root, "msal", "changelog"))
    broker_by_ver, broker_by_mm = _parse_common_deps_from_changelog(os.path.join(root, "broker", "changes.txt"))

    def _common_mm(ver: str | None) -> tuple[int, int] | None:
        t = _parse_semver_tuple(ver)
        return (t[0], t[1]) if t is not None else None

    # Map Common major.minor -> newest MSAL / Broker version built on that Common line
    # (indexed by Common major.minor directly, because MSAL occasionally ships multiple
    # monthly trains as patch bumps on the same MSAL major.minor, e.g. 8.4.0 / 8.4.1 / 8.4.2).
    def _index_by_common_mm(
        comp_key: str,
        by_ver: dict[str, str],
        by_mm: dict[tuple[int, int], str],
    ) -> dict[tuple[int, int], dict]:
        best: dict[tuple[int, int], tuple[int, int, int]] = {}
        # Seed from every changelog version that declares a Common dependency
        for ver_str, dep_ver in by_ver.items():
            vt = _parse_semver_tuple(ver_str)
            cmm = _common_mm(dep_ver)
            if vt and cmm and (cmm not in best or vt > best[cmm]):
                best[cmm] = vt
        # Advance with any newer patchable version from AndroidADAL on the same minor line
        for entry in patchable.get(comp_key) or ():
            v = entry["version"]
            vt = _parse_semver_tuple(v)
            if not vt:
                continue
            dep = by_ver.get(v) or by_mm.get((vt[0], vt[1]))
            cmm = _common_mm(dep)
            if cmm and (cmm not in best or vt > best[cmm]):
                best[cmm] = vt
        out: dict[tuple[int, int], dict] = {}
        for cmm, vt in best.items():
            v_str = f"{vt[0]}.{vt[1]}.{vt[2]}"
            out[cmm] = {"version": v_str, "next_version": f"{vt[0]}.{vt[1]}.{vt[2] + 1}"}
        return out

    msal_by_common_mm = _index_by_common_mm("msal", msal_by_ver, msal_by_mm)
    broker_by_common_mm = _index_by_common_mm("broker", broker_by_ver, broker_by_mm)

    trains: list[dict] = []
    for idx, c_entry in enumerate((patchable.get("common") or ())[:top_trains]):
        c_ver = c_entry["version"]
        cmm = _common_mm(c_ver)
        if cmm is None:
            continue
        m_entry = msal_by_common_mm.get(cmm)
        b_entry = broker_by_common_mm.get(cmm)
        is_latest = idx == 0
        parts = [f"Common {c_ver}"]
        if m_entry:
            parts.append(f"MSAL {m_entry['version']}")
        if b_entry:
            parts.append(f"Broker {b_entry['version']}")
        prefix = "Latest · " if is_latest else ""
        trains.append({
            "id": f"{cmm[0]}.{cmm[1]}",
            "is_latest": is_latest,
            "common": c_ver,
            "common_next": c_entry["next_version"],
            "msal": m_entry["version"] if m_entry else None,
            "msal_next": m_entry["next_version"] if m_entry else None,
            "broker": b_entry["version"] if b_entry else None,
            "broker_next": b_entry["next_version"] if b_entry else None,
            "label": f"{prefix}{' · '.join(parts)}",
        })
    return trains


def validate_sdk_version_compatibility(
    sdk_components: Mapping[str, str] | None,
    *,
    workspace_root: str | None = None,
) -> tuple[bool, list[str]]:
    """Verify selected non-'skip' SDK versions share a compatible Common major.minor line.

    Mirrors #3033 Stage 2 (`validate-version-compatibility.sh`) so cross-month combinations
    (e.g., May Common + October MSAL) are blocked immediately before queueing #3033.
    """
    if not isinstance(sdk_components, Mapping):
        return (True, [])
    root = workspace_root or os.path.dirname(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    )
    c_raw = str(sdk_components.get("common") or "skip").strip()
    m_raw = str(sdk_components.get("msal") or "skip").strip()
    b_raw = str(sdk_components.get("broker") or "skip").strip()

    chosen_count = sum(1 for v in (c_raw, m_raw, b_raw) if v and v.lower() != "skip")
    if chosen_count < 2:
        return (True, [])

    msal_by_ver, msal_by_mm = _parse_common_deps_from_changelog(os.path.join(root, "msal", "changelog"))
    broker_by_ver, broker_by_mm = _parse_common_deps_from_changelog(os.path.join(root, "broker", "changes.txt"))

    def _mm_str(ver: str | None) -> str | None:
        t = _parse_semver_tuple(ver)
        return f"{t[0]}.{t[1]}" if t is not None else None

    def _dep_for(ver: str, by_ver: dict[str, str], by_mm: dict[tuple[int, int], str]) -> str | None:
        if ver in by_ver:
            return by_ver[ver]
        t = _parse_semver_tuple(ver)
        return by_mm.get((t[0], t[1])) if t is not None else None

    resolved_lines: dict[str, tuple[str, str]] = {}
    if c_raw and c_raw.lower() != "skip":
        cmm = _mm_str(c_raw)
        if cmm:
            resolved_lines["Common"] = (c_raw, cmm)
    if m_raw and m_raw.lower() != "skip":
        m_dep = _dep_for(m_raw, msal_by_ver, msal_by_mm)
        m_cmm = _mm_str(m_dep)
        if m_dep and m_cmm:
            resolved_lines["MSAL"] = (f"{m_raw} (uses Common {m_dep})", m_cmm)
    if b_raw and b_raw.lower() != "skip":
        b_dep = _dep_for(b_raw, broker_by_ver, broker_by_mm)
        b_cmm = _mm_str(b_dep)
        if b_dep and b_cmm:
            resolved_lines["Broker"] = (f"{b_raw} (uses Common {b_dep})", b_cmm)

    distinct_lines = {mm for _, mm in resolved_lines.values()}
    if len(distinct_lines) > 1:
        summary = "; ".join(f"{name} {desc}" for name, (desc, _) in resolved_lines.items())
        return (
            False,
            [
                f"Incompatible SDK component versions selected: {summary}. "
                "All components in a single hotfix MUST belong to the same Common release train."
            ],
        )
    return (True, [])


def validate_sdk_base_versions_exist(
    sdk_components: Mapping[str, str] | None,
    *,
    check_fn=None,
    feed_fn=None,
    version_overrides: Mapping[str, str] | None = None,
    latest_versions: Mapping[str, str | None] | None = None,
) -> tuple[bool, list[str]]:
    """Verify every non-'skip' SDK base version exists AND its target hotfix version is free.

    Checks:
      1. Base tag `v<base>` exists on GitHub / MSFT GHE.
      2. Target hotfix version `X.Y.(Z+1)` (or explicit override) does NOT already exist
         in the `AndroidADAL` Azure Artifacts feed (exact mirror of #3033 Stage 2) or as a GitHub tag.
    """
    if not isinstance(sdk_components, Mapping):
        return (True, [])
    checker = check_fn or check_sdk_base_tag_exists
    overrides = version_overrides or {}
    latest = dict(latest_versions) if isinstance(latest_versions, Mapping) else discover_latest_sdk_versions()
    errors: list[str] = []

    for key in SDK_COMPONENT_ORDER:
        val = str(sdk_components.get(key) or "skip").strip()
        if not val or val.lower() == "skip":
            continue
        # 1. Base release tag must exist
        ok, exists, detail = checker(key, val)
        if not (ok and exists):
            lat = latest.get(key)
            hint = f" Latest released: `{lat}`." if lat else ""
            if ok and not exists:
                errors.append(f"{detail}{hint}")
            else:
                errors.append(f"{detail} (check `gh auth status` / network connectivity).")
            continue

        # 2. Target hotfix version (auto-increment or explicit override) must NOT already exist
        override_v = str(overrides.get(key) or "").strip()
        target_v = override_v or increment_patch_version(val)
        if not target_v:
            continue

        # 2a. Check live Azure Artifacts feed (catches versions like broker4j 16.2.1 even if untagged/unmerged)
        published_set: set[str] = set()
        if feed_fn is not None:
            ok_f, vers_f, _ = feed_fn(key)
            if ok_f and vers_f:
                published_set = set(vers_f)
        elif not os.environ.get("PYTEST_CURRENT_TEST"):
            ok_f, vers_f, _ = fetch_published_sdk_versions(key)
            if ok_f and vers_f:
                published_set = set(vers_f)

        base_t = _parse_semver_tuple(val)
        if target_v in published_set:
            # Find highest published patch on this major.minor line to suggest the exact valid base
            highest = target_v
            if base_t is not None:
                same_line = [
                    t for t in (_parse_semver_tuple(v) for v in published_set)
                    if t is not None and t[0] == base_t[0] and t[1] == base_t[1]
                ]
                if same_line:
                    ht = max(same_line)
                    highest = f"{ht[0]}.{ht[1]}.{ht[2]}"
            next_free = increment_patch_version(highest) or target_v
            var_name = _SDK_OVERRIDE_VAR_NAMES[key]
            label = _SDK_REPO_REFS[key]["label"]
            errors.append(
                f"{label} hotfix target `{target_v}` (from base `{val}`) ALREADY exists in Azure Artifacts "
                f"(`AndroidADAL` feed: {_ARTIFACTS_FEED_URL}). "
                f"Select the latest version on that release line (`{highest}` -> `{next_free}`), "
                f"or set `{var_name}={next_free}`."
            )
            continue

        # 2b. Also check if GitHub/GHE tag v<target_v> already exists
        ok_n, exists_n, _ = checker(key, target_v)
        if ok_n and exists_n:
            next_free = increment_patch_version(target_v) or target_v
            var_name = _SDK_OVERRIDE_VAR_NAMES[key]
            label = _SDK_REPO_REFS[key]["label"]
            errors.append(
                f"{label} `{val}` has already been patched (tag `v{target_v}` already exists). "
                f"Select `{target_v}` (-> `{next_free}`) instead, or set `{var_name}={next_free}`."
            )

    if not errors:
        compat_ok, compat_errors = validate_sdk_version_compatibility(sdk_components)
        if not compat_ok:
            errors.extend(compat_errors)

    return (not errors, errors)


def discover_latest_sdk_versions(workspace_root: str | None = None) -> dict[str, str | None]:
    """Best-effort local changelog scan for latest released Common / MSAL / Broker versions."""
    root = workspace_root
    if not root:
        # release-agent/tools/pipelines/sdk_hotfix.py -> workspace root is 4 levels up
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
    candidates = {
        "common": os.path.join(root, "common", "changelog.txt"),
        "msal": os.path.join(root, "msal", "changelog"),
        "broker": os.path.join(root, "broker", "changes.txt"),
    }
    return {k: _latest_version_from_changelog(p) for k, p in candidates.items()}


def parse_auth_gradle_sdk_versions(text: str) -> dict[str, str]:
    """Extract current `broker_adAccountsVersion`, `broker_commonVersion`, `broker_msalVersion` values."""
    out: dict[str, str] = {}
    for line in (text or "").splitlines():
        s = line.strip()
        for comp, prop in _GRADLE_PROP_KEYS.items():
            prefix = f"{prop}="
            if s.startswith(prefix):
                out[comp] = s[len(prefix):].strip()
    return out


def rewrite_auth_gradle_properties(text: str, updates: Mapping[str, str]) -> tuple[str, dict[str, tuple[str, str]]]:
    """Return `(updated_text, changed)` updating ONLY the specified SDK keys in `PhoneFactor/gradle.properties`."""
    target_props = {
        _GRADLE_PROP_KEYS[k]: (k, str(v).strip())
        for k, v in (updates or {}).items()
        if k in _GRADLE_PROP_KEYS and str(v or "").strip() and str(v).strip().lower() != "skip"
    }
    changed: dict[str, tuple[str, str]] = {}
    seen: set[str] = set()
    lines = text.splitlines(keepends=True)
    out_lines: list[str] = []
    for line in lines:
        stripped = line.rstrip("\r\n")
        eol = line[len(stripped):]
        replaced = False
        for prop, (comp, new_ver) in target_props.items():
            prefix = f"{prop}="
            if stripped.startswith(prefix):
                seen.add(prop)
                old_ver = stripped[len(prefix):].strip()
                if old_ver != new_ver:
                    changed[comp] = (old_ver, new_ver)
                out_lines.append(f"{prop}={new_ver}{eol}")
                replaced = True
                break
        if not replaced:
            out_lines.append(line)
    missing = [prop for prop in target_props if prop not in seen]
    if missing:
        raise ValueError(f"PhoneFactor/gradle.properties is missing key(s): {', '.join(sorted(missing))}")
    return ("".join(out_lines), changed)


def read_auth_gradle_properties(branch: str, timeout: int = 45) -> tuple[bool, str | None, str]:
    """Read `PhoneFactor/gradle.properties` at the tip of `branch` via ADO Git Items API."""
    repo = coords.repo("authenticator")
    clean_branch = str(branch or "").strip()
    if clean_branch.startswith("refs/heads/"):
        clean_branch = clean_branch[len("refs/heads/"):]
    url = (
        f"{repo['org'].rstrip('/')}/{repo['project']}/_apis/git/repositories/{repo['name']}/items"
        f"?path={quote(_AUTH_GRADLE_PROPS_PATH, safe='')}"
        f"&versionDescriptor.versionType=branch"
        f"&versionDescriptor.version={quote(clean_branch, safe='')}"
        "&includeContent=true&api-version=7.1"
    )
    return _pp._ado_rest_get_text(url, timeout)


def push_auth_gradle_properties(
    branch: str,
    old_object_id: str,
    new_content: str,
    commit_message: str,
    timeout: int = 45,
) -> tuple[bool, dict | None, str]:
    """Push an atomic edit of `PhoneFactor/gradle.properties` to `branch` via ADO Git Pushes API."""
    repo = coords.repo("authenticator")
    clean_branch = str(branch or "").strip()
    if clean_branch.startswith("refs/heads/"):
        clean_branch = clean_branch[len("refs/heads/"):]
    url = (
        f"{repo['org'].rstrip('/')}/{repo['project']}/_apis/git/repositories/{repo['name']}/pushes"
        "?api-version=7.1"
    )
    body = {
        "refUpdates": [{"name": f"refs/heads/{clean_branch}", "oldObjectId": old_object_id}],
        "commits": [
            {
                "comment": commit_message,
                "changes": [
                    {
                        "changeType": "edit",
                        "item": {"path": _AUTH_GRADLE_PROPS_PATH},
                        "newContent": {"content": new_content, "contentType": "rawtext"},
                    }
                ],
            }
        ],
    }
    ok, data, detail = _pp._ado_rest_send(url, "POST", body, timeout)
    if not ok:
        return (False, None, detail)
    commits = (data or {}).get("commits") if isinstance(data, Mapping) else None
    new_sha = None
    if isinstance(commits, list) and commits and isinstance(commits[0], Mapping):
        new_sha = commits[0].get("commitId")
    return (
        True,
        {
            "push_id": (data or {}).get("pushId") if isinstance(data, Mapping) else None,
            "commit_id": new_sha,
            "branch": clean_branch,
            "url": _pp.auth_branch_url(clean_branch, commit=new_sha),
        },
        "",
    )
