"""Step: `telemetry_verify` — confirm bug-bash telemetry is reaching Kusto (Phase 2, after
`auth_ecs`; checklist Phase 3.3 Step 9, relocated to run right after the Authenticator ECS
build is verified).

The Authenticator ECS RC build captured by auth_ecs supplies the tested APK version,
not the separate release-app/NGMS build. This step executes the checklist's Kusto query
directly in Python via Copilot Agency (`agency.exe mcp kusto`):

    loadaccountsoperations | where AppInfo_Version == "<BUGBASH_APP_VERSION>" | count

Pass criterion: the count is > 0. If it's zero, the step records `Blocked` with the
Android Core Team heads-up guidance and automatically re-evaluates on subsequent drain ticks.
"""
from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timezone

from orchestrator.authority import OwnStepData
from orchestrator.evidence import StepData
from orchestrator.step_context import StepContext

import os as _os
import re

from orchestrator.outcomes import Blocked, Done
from orchestrator.step_context import MISSING

ID = "telemetry_verify"
KIND = "auto_step"
NAME = 'Verify bug-bash telemetry in Kusto'
REQUIRED_TOOLS = ('kusto',)
EFFECT_MODE = "read_only"
RECHECK_WHEN_BLOCKED = True
EVIDENCE = (OwnStepData(),)

def should_recheck_blocked(record) -> bool:
    """Re-query Kusto on scheduled drain ticks only when blocked due to 0 ingested rows."""
    return (getattr(record, "data", None) or {}).get("rows") == 0

@dataclass(frozen=True)
class BuildParameters:
    version: str | None = None

    def __post_init__(self):
        if self.version is not None and not re.fullmatch(r"\d+\.\d+\.\d+", self.version):
            raise ValueError("Version must be the numeric three-part APK version")

PARAMETERS = {"build": BuildParameters}

# The telemetry table + version column are this step's QUERY CONTRACT (coupled 1:1 to the
# parsing below), so they live here. The CLUSTER + database are the same ADX target the
# `adx_access` readiness item already owns — read from config/readiness.yaml so there's a
# single source of truth for the cluster coordinates.
TABLE = "loadaccountsoperations"
VERSION_COLUMN = "AppInfo_Version"

def _adx_target(context):
    """(cluster_uri, database) for the ADX release cluster — single source of truth from
    `config/coordinates.yaml` (`monitoring.adx_cluster` / `monitoring.adx_database`), with
    `config/readiness.yaml` fallback for custom test fixtures."""
    from tools.coordinates import coords

    cluster = coords.monitoring("adx_cluster")
    database = coords.monitoring("adx_database")
    if cluster and database:
        return (cluster, database)
    path = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))),
                         "config", "readiness.yaml")
    try:
        import yaml
        data = yaml.safe_load(context.services.assets.text_file(path)) or {}
    except Exception:  # noqa: BLE001
        return (None, None)

    def _walk(node):
        if isinstance(node, dict):
            if node.get("id") == "adx_access" and node.get("cluster_uri"):
                return (node.get("cluster_uri"), node.get("database"))
            for v in node.values():
                r = _walk(v)
                if r:
                    return r
        elif isinstance(node, list):
            for v in node:
                r = _walk(v)
                if r:
                    return r
        return None

    return _walk(data) or (None, None)


def evict_evidence(state) -> None:
    """Clear cached Kusto telemetry counts when upstream `auth_ecs` invalidates `telemetry_verify`."""
    rec = state.get_step("build_verify", ID)
    if isinstance(rec.data, dict):
        for field in ("version", "rows", "source", "query", "checked_at"):
            rec.data.pop(field, None)
        state.set_step("build_verify", ID, rec)

def _query(version: str) -> str:
    return (f"{TABLE}\n"
            f'| where {VERSION_COLUMN} == "{version}"\n'
            f"| count")

def _version(context):
    """Use the current verified ECS RC APK, stripping its build-number RC suffix. A `version`
    override skips discovery. Returns (version, detail) — version is None on failure."""
    ov = getattr(context.parameters, "version", None)
    if ov is None:
        ov = context.input("version", MISSING)
    if ov is not MISSING and ov:
        return (str(ov).strip(), "")
    from steps.build_verify._common import latest_rc
    build = (latest_rc(context).get("auth") or {}).get("build") or {}
    if not build.get("complete") or build.get("result") not in ("succeeded", "partiallySucceeded"):
        return (None, "no successful Authenticator ECS RC build recorded for the current RC — "
                      "run auth_ecs first")
    number = (build.get("build_number") or "").strip()
    # Accept `<X.Y.Z>-rc<build_id>` (with optional flavor suffix like `-ecs`) OR a bare 4-digit-middle
    # Authenticator APK version `<X.YYYY.Z>` (never a 3-part Broker version like `16.6.0-RC1-ecs` or mismatched `-rc<other>`).
    match = re.fullmatch(r"(\d+\.\d+\.\d+)-rc(\d+)(?:-[A-Za-z0-9._-]+)?", number, re.IGNORECASE)
    if match:
        if match.group(2) != str(build.get("run_id")):
            return (None, f"Authenticator ECS build {build.get('run_id')} has a mismatched "
                          f"APK build number ({number!r}) — re-run auth_ecs to capture it")
        return (match.group(1), "")
    bare_apk = re.fullmatch(r"(\d+\.\d{4}\.\d+)", number)
    if bare_apk:
        return (bare_apk.group(1), "")
    return (None, f"Authenticator ECS build {build.get('run_id')} has a missing or invalid "
                  f"APK build number ({number!r}) — re-run auth_ecs to capture it")

def resolve_telemetry_target(context: StepContext) -> tuple[dict | None, str]:
    """Resolve `{cluster_uri, database, query, version, source, links}` for the current ECS APK."""
    version, detail = _version(context)
    if not version:
        return (None, f"telemetry_verify: {detail}.")
    cluster_uri, database = _adx_target(context)
    if not cluster_uri:
        return (None, "telemetry_verify: could not read the ADX cluster coordinates from "
                      "config/readiness.yaml (adx_access item).")

    from steps.build_verify._common import latest_rc
    from tools.coordinates import coords
    from tools.pipelines import auth_build_url
    rc = latest_rc(context)
    auth = rc.get("auth") or {}
    apk = auth.get("build") or {}
    pipeline = coords.pipeline("auth_build")
    source = {
        "rc": rc.get("rc"),
        "org": pipeline["org"], "project": pipeline["project"],
        "pipeline_id": pipeline["def"],
        "build_id": apk.get("run_id"), "build_number": apk.get("build_number"),
        "ui_test_build_id": (auth.get("test") or {}).get("run_id"),
        "version_source": "ADO buildNumber: <AppInfo_Version>-rc<build_id>",
    }
    if getattr(context.parameters, "version", None) is not None:
        source = {"version_source": "explicit owner selection"}
    elif context.input("version", MISSING) is not MISSING:
        source = {"version_source": "explicit test override"}
    links = (
        [{"name": "Authenticator ECS APK build", "url": auth_build_url(source["build_id"])}]
        if source.get("build_id") else []
    )
    return ({
        "cluster_uri": cluster_uri,
        "database": database,
        "query": _query(version),
        "version": version,
        "source": source,
        "links": links,
    }, "")


def _extract_count(rows_payload) -> int:
    if isinstance(rows_payload, int) and not isinstance(rows_payload, bool):
        return rows_payload
    if isinstance(rows_payload, list):
        if not rows_payload:
            return 0
        first = rows_payload[0]
        if isinstance(first, dict) and first:
            val = first.get("Count") if "Count" in first else next(iter(first.values()))
            return int(val)
    raise ValueError(f"unexpected Kusto count payload: {rows_payload!r}")


def outcome_for_rows(target: dict, rows: int, *, by: str = "agent", checked_at: str | None = None):
    from tools.coordinates import coords

    version = target["version"]
    data = StepData({
        "version": version,
        "rows": int(rows),
        "source": target["source"],
        "cluster_uri": target["cluster_uri"],
        "database": target["database"],
        "query": target["query"],
        "checked_at": checked_at or datetime.now(timezone.utc).isoformat(),
    })
    if rows > 0:
        detail = f"telemetry flowing for {version} — {rows} row(s) in {TABLE}."
        return Done(detail, links=target["links"], by=by, updates=(data,))
    chan = coords.team("android_core")
    detail = (
        f"no telemetry rows for {version} yet — telemetry is NOT reaching Kusto from "
        f"any tester device. Post a heads-up in the {chan.get('name', 'Android Core Team')} "
        f"channel before declaring the bug bash complete, then re-run this check."
    )
    return Blocked(detail, links=target["links"], by=by, updates=(data,))


def build(context: StepContext):
    target, err = resolve_telemetry_target(context)
    if target is None:
        return Blocked(err)
    injected_rows = context.input("rows", MISSING)
    if injected_rows is not MISSING:
        try:
            rows = _extract_count(injected_rows)
        except (TypeError, ValueError) as exc:
            return Blocked(f"telemetry_verify: invalid injected rows ({exc}).", links=target["links"])
    else:
        qfn = getattr(context.services.pipelines, "query_kusto", None)
        if qfn is not None:
            ok, raw_rows, q_err = qfn(target["cluster_uri"], target["database"], target["query"])
        else:
            from orchestrator import agency_mcp as A
            try:
                raw_rows = A.query_kusto(target["cluster_uri"], target["database"], target["query"])
                ok, q_err = True, ""
            except Exception as exc:  # noqa: BLE001
                ok, raw_rows, q_err = False, None, str(exc)
        if not ok:
            return Blocked(
                f"telemetry_verify: Kusto query failed via Copilot Agency ({q_err}).",
                links=target["links"],
            )
        try:
            rows = _extract_count(raw_rows)
        except (TypeError, ValueError) as exc:
            return Blocked(
                f"telemetry_verify: could not parse Kusto count result ({exc}).",
                links=target["links"],
            )
    return outcome_for_rows(target, rows, checked_at=context.clock.iso())

KNOWLEDGE = {'summary': "Confirm the bug-bash APK version's telemetry is reaching the ADX/Kusto cluster.",
 'what': 'Once the Authenticator RC app build (`AndroidBuildBroker1ES`, def 475778) exists, its version IS '
         "the bug-bash APK version. This step runs the checklist's telemetry query — "
         '`loadaccountsoperations | where AppInfo_Version == "<version>" | count` — against '
         "the ADX release cluster and passes only when the count is > 0 (proof the build's "
         'instrumentation is reaching Kusto from at least one device). This is checklist Phase '
         '3.3 Step 9, relocated to run right after the Authenticator ECS build is verified.\n',
 'who': 'Checked automatically by Release Console right after the Authenticator ECS build completes — '
        'no owner action needed unless zero telemetry rows are found.\n',
 'where': ['ADX release-telemetry cluster + database (same as the adx_access readiness item).',
           'Table: loadaccountsoperations · version column: AppInfo_Version.'],
 'how': 'If zero telemetry rows appear: install and launch the RC Authenticator APK on a test device '
        '(or ask a tester to do so) and click **Retry Step** once events flow. If telemetry is still '
        'missing, post a heads-up in the Android Core Team chat before approving the RC gate.\n',
 'faqs': [{'q': 'Why is a Phase-3 checklist step (3.3 S9) run in Phase 2?',
           'a': 'Because the check only needs the built APK version to exist, and running it '
                "right after auth_ecs gives an early smoke-signal that the build's telemetry "
                'pipeline works — before the go/hold at rc_report. Placement was the release '
                "owner's call."},
          {'q': 'What if telemetry is sparse right after the build?',
           'a': 'The bar is just non-zero. As soon as the owner or any tester installs the '
                "build, rows appear. Zero rows means telemetry isn't flowing at all — worth "
                'surfacing before the bash closes.'}]}
