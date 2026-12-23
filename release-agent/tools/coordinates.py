"""Loader for config/coordinates.yaml — the single source of truth for the release
toolchain's deployment identity (ADO org/project coordinates, pipeline definition ids,
repo identifiers, test-plan ids, Teams channel ids, portal links, quality-gate thresholds).

Loaded ONCE (cached) at first import. Consumers read named constants whose VALUES come
from here, e.g. `tools.pipelines.CHECKER_DEF = coords.pipeline_def("checker")`, so the
constant names (and every downstream import) stay unchanged while the values live in YAML.

All accessors FAIL FAST: a missing/misspelled key raises a KeyError naming the exact path,
so a typo surfaces at import time instead of silently yielding None deep in a call.
"""
from __future__ import annotations

import os
import yaml

from tools._primitives import get_scoped_release_profile

_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "coordinates.yaml")
_ENV_CONFIG_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "environment.yaml")
_ENV_CACHE: dict[str, tuple[tuple[int, int], dict]] = {}


def _load_yaml_cached(path: str) -> dict:
    if not path or not os.path.isfile(path):
        return {}
    st = os.stat(path)
    stamp = (st.st_mtime_ns, st.st_size)
    cached = _ENV_CACHE.get(path)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    with open(path, encoding="utf-8") as fh:
        loaded = yaml.safe_load(fh) or {}
    out = loaded if isinstance(loaded, dict) else {}
    _ENV_CACHE[path] = (stamp, out)
    return out


def _active_env_pipeline_override(key: str) -> int | None:
    """Read optional non-prod profile pipeline override (`profiles.<profile>.pipelines.<key>`).

    `prod` is always locked to canonical `config/coordinates.yaml` and never overridden.
    """
    base_path = os.environ.get("RELEASE_AGENT_ENVIRONMENT_FILE") or _ENV_CONFIG_PATH
    base = _load_yaml_cached(base_path)
    local_override = os.environ.get("RELEASE_AGENT_LOCAL_ENVIRONMENT_FILE")
    if local_override is not None:
        local_path = local_override
    else:
        stem, ext = os.path.splitext(base_path)
        local_path = f"{stem}.local{ext or '.yaml'}"
    local = _load_yaml_cached(local_path) if local_path else {}

    forced = (os.environ.get("RELEASE_AGENT_PROFILE") or "").strip()
    scoped = get_scoped_release_profile() or ""
    profile = forced or scoped or str(local.get("active_profile") or base.get("active_profile") or "prod").strip()
    if profile == "prod":
        return None
    for doc in (local, base):
        prof = (doc.get("profiles") or {}).get(profile)
        if not isinstance(prof, dict):
            continue
        pipes = prof.get("pipelines")
        if isinstance(pipes, dict) and key in pipes and pipes[key] is not None:
            raw = pipes[key]
            if not isinstance(raw, bool) and str(raw).strip().isdigit() and int(str(raw).strip()) > 0:
                return int(str(raw).strip())
            raise ValueError(
                f"environment.yaml: invalid pipeline override profiles.{profile}.pipelines.{key}={raw!r}"
            )
    return None


class _Coords:
    """Typed, fail-fast accessors over the parsed coordinates.yaml document."""

    def __init__(self, path=_CONFIG_PATH):
        self._path = path
        with open(path, encoding="utf-8") as fh:
            self._d = yaml.safe_load(fh) or {}

    # -- internal: walk a key path, raising a clear error on any missing segment --
    def _get(self, *path):
        cur = self._d
        walked = []
        for key in path:
            walked.append(key)
            if not isinstance(cur, dict) or key not in cur:
                raise KeyError(
                    f"coordinates.yaml: missing '{'.'.join(map(str, walked))}' "
                    f"(in {self._path})")
            cur = cur[key]
        return cur

    # -- ADO orgs / projects --
    def org_url(self, key) -> str:
        """The collection URL for a named org (e.g. 'engineering' -> identitydivision url)."""
        return self._get("orgs", key, "url")

    def project(self, key) -> str:
        """The project name inside a named org (e.g. 'engineering' -> 'Engineering')."""
        return self._get("orgs", key, "project")

    def resource_id(self) -> str:
        """The Azure DevOps resource GUID used to mint REST bearer tokens."""
        return self._get("ado_resource_id")

    def host(self, key) -> str:
        """A non-ADO host URL (e.g. 'cg_governance')."""
        return self._get("hosts", key)

    def link(self, key) -> str:
        """A user-facing portal URL, including its application path."""
        return self._get("links", key)

    # -- pipelines --
    def pipeline_def(self, key) -> int:
        """A pipeline's canonical definition id (e.g. 'checker' -> 3155)."""
        return self._get("pipelines", key, "def")

    def active_pipeline_def(self, key) -> int:
        """Active pipeline definition id, honoring non-prod `environment(.local).yaml` overrides."""
        ov = _active_env_pipeline_override(key)
        return ov if ov is not None else self.pipeline_def(key)

    def pipeline(self, key) -> dict:
        """A pipeline resolved to {org, project, def} (org/project are the URL + name)."""
        p = self._get("pipelines", key)
        org = p["org"]
        return {"org": self.org_url(org), "project": self.project(org), "def": p["def"]}

    def pipeline_timing(self, key) -> dict:
        """Per-pipeline runtime expectations `{avg_minutes, warn_minutes, stuck_minutes, normal_window}`."""
        p = self._get("pipelines", key)
        return {
            "avg_minutes": int(p["avg_minutes"]),
            "warn_minutes": int(p["warn_minutes"]),
            "stuck_minutes": int(p["stuck_minutes"]),
            "normal_window": str(p["normal_window"]),
        }

    # -- repos --
    def repo(self, key) -> dict:
        """A repo with its org resolved: {org, project, name, ...extra ids}."""
        r = dict(self._get("repos", key))
        org = r.pop("org")
        r["org"] = self.org_url(org)
        r["project"] = self.project(org)
        return r

    # -- test plans --
    def testplan(self, key) -> dict:
        """The raw test-plan block (plan/root_suite/configs/area/…)."""
        return dict(self._get("testplans", key))

    # -- teams --
    def team(self, key) -> dict:
        """A Teams target block ({team,channel,name} or {chat,name})."""
        return dict(self._get("teams", key))

    def team_keys(self) -> tuple[str, ...]:
        """All declared Teams target keys in `coordinates.yaml`."""
        raw = self._get("teams")
        return tuple(raw.keys()) if isinstance(raw, dict) else ()

    # -- quality gates --
    def gate(self, key):
        """A quality-gate value (threshold float or the auth suite-name list)."""
        return self._get("quality_gates", key)

    # -- Phase-6 rollout monitoring --
    def monitoring(self, key=None):
        """Phase-6 rollout monitoring coordinates (full dict or one named key)."""
        if key is None:
            return dict(self._get("monitoring"))
        return self._get("monitoring", key)


# The process-wide singleton (loaded once at first import).
coords = _Coords()
