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
_CHANGELOG_VER_RE = re.compile(r"^(?:Version|v)\s+(\d+\.\d+\.\d+)\b", re.IGNORECASE)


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
    var_map = {
        "broker": "broker.hotfix.version",
        "common": "common.hotfix.version",
        "msal": "msal.hotfix.version",
    }
    variables: dict[str, dict] = {}
    for k, var_name in var_map.items():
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
    stage_id = checkpoint.get("stage_id") or checkpoint.get("stage")
    stage_label = SDK_HOTFIX_STAGE_LABELS.get(str(stage_id), str(checkpoint.get("stage") or stage_id))
    return (
        True,
        {
            "approval_id": approval_id,
            "build_id": str(bid),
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


def validate_sdk_base_versions_exist(
    sdk_components: Mapping[str, str] | None,
    *,
    check_fn=None,
    latest_versions: Mapping[str, str | None] | None = None,
) -> tuple[bool, list[str]]:
    """Verify every non-'skip' SDK base version corresponds to an existing release tag."""
    if not isinstance(sdk_components, Mapping):
        return (True, [])
    checker = check_fn or check_sdk_base_tag_exists
    latest = dict(latest_versions) if isinstance(latest_versions, Mapping) else discover_latest_sdk_versions()
    errors: list[str] = []
    for key in SDK_COMPONENT_ORDER:
        val = str(sdk_components.get(key) or "skip").strip()
        if not val or val.lower() == "skip":
            continue
        ok, exists, detail = checker(key, val)
        if ok and exists:
            continue
        lat = latest.get(key)
        hint = f" Latest released: `{lat}`." if lat else ""
        if ok and not exists:
            errors.append(f"{detail}{hint}")
        else:
            errors.append(f"{detail} (check `gh auth status` / network connectivity).")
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
