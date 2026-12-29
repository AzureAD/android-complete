"""Immutable RC snapshots; state/status contain summaries, handlers see original evidence."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import tempfile


from orchestrator.pipeline_schema import (
    AUTH_SNAPSHOT_FIELDS,
    AUTH_SUITE_FIELDS,
    AUTH_TEST_FIELDS,
    MRWP_COUNT_FIELDS,
    MRWP_SNAPSHOT_FIELDS,
    MRWP_STAGE_LIST_FIELDS,
    RC_ARTIFACT_LANES,
    RC_SUMMARY_KIND_BY_LANE,
)

SCHEMA_VERSION = 1
LANES = dict(RC_ARTIFACT_LANES)
_COUNTS = MRWP_COUNT_FIELDS


class EvidenceError(ValueError):
    """A referenced snapshot is unavailable or no longer matches its checkpoint."""


def _json_bytes(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
            + "\n").encode("utf-8")


def _select(value, keys):
    return {key: deepcopy(value[key]) for key in keys if key in value}


def _summary(snapshot, lane):
    if RC_SUMMARY_KIND_BY_LANE.get(lane) == "auth":
        result = _select(snapshot, AUTH_SNAPSHOT_FIELDS)
        test = snapshot.get("test")
        if isinstance(test, dict):
            result["test"] = _select(test, AUTH_TEST_FIELDS)
            suites = test.get("suites")
            if isinstance(suites, dict):
                result["test"]["suites"] = {
                    name: _select(suite, AUTH_SUITE_FIELDS)
                    for name, suite in suites.items() if isinstance(suite, dict)
                }
        elif "test" in snapshot:
            result["test"] = test
        return result
    result = _select(snapshot, MRWP_SNAPSHOT_FIELDS)
    for key in MRWP_STAGE_LIST_FIELDS:
        if isinstance(snapshot.get(key), list):
            result[key + "_count"] = len(snapshot[key])
    tests = snapshot.get("tests")
    if isinstance(tests, dict):
        result["tests"] = _select(tests, _COUNTS)
        if isinstance(tests.get("categories"), dict):
            result["tests"]["categories"] = {
                name: _select(counts, _COUNTS)
                for name, counts in tests["categories"].items() if isinstance(counts, dict)
            }
    elif "tests" in snapshot:
        result["tests"] = tests
    return result


def _pack(snapshot, lane):
    """Keep repeated failing-suite structures only once, without changing logical inputs."""
    packed = deepcopy(snapshot)
    aliases = []
    if lane != "auth" and isinstance(packed.get("tests"), dict):
        tests = packed["tests"]
        failed = tests.get("failed_suites")
        suites = tests.get("suites")
        if isinstance(failed, list) and isinstance(suites, list):
            idx_by_bytes: dict[bytes, int] = {}
            for idx, suite in enumerate(suites):
                idx_by_bytes.setdefault(_json_bytes(suite), idx)
            indices = []
            for suite in failed:
                found_idx = idx_by_bytes.get(_json_bytes(suite))
                if found_idx is not None:
                    indices.append(found_idx)
            if len(indices) == len(failed):
                tests["failed_suites"] = {"suite_indices": indices}
                aliases.append("tests.failed_suites")
                if ("failed_suites" in packed
                        and _json_bytes(packed["failed_suites"]) == _json_bytes(failed)):
                    del packed["failed_suites"]
                    aliases.append("failed_suites")
    return packed, aliases


def _unpack(document, *, copy_root: bool = True):
    snapshot = deepcopy(document["snapshot"]) if copy_root else document["snapshot"]
    aliases = document["aliases"]
    if aliases not in ([], ["tests.failed_suites"], ["tests.failed_suites", "failed_suites"]):
        raise EvidenceError("RC evidence has invalid snapshot aliases")
    if aliases:
        tests = snapshot.get("tests")
        if not isinstance(tests, dict):
            raise EvidenceError("RC evidence has invalid test summary")
        reference, suites = tests.get("failed_suites"), tests.get("suites")
        if (not isinstance(reference, dict) or set(reference) != {"suite_indices"}
                or not isinstance(suites, list)
                or not isinstance(reference["suite_indices"], list)
                or any(type(i) is not int or not 0 <= i < len(suites)
                       for i in reference["suite_indices"])):
            raise EvidenceError("RC evidence has invalid failing-suite references")
        tests["failed_suites"] = [deepcopy(suites[i]) for i in reference["suite_indices"]]
        if "failed_suites" in aliases:
            if "failed_suites" in snapshot:
                raise EvidenceError("RC evidence has conflicting failing-suite aliases")
            snapshot["failed_suites"] = deepcopy(tests["failed_suites"])
    return snapshot


def _rc_folder(rc):
    if (not isinstance(rc, bool) and isinstance(rc, (str, int))
            and re.fullmatch(r"[0-9]+", str(rc)) and int(rc) > 0):
        return f"rc{int(rc)}"
    # Preserve incomplete observations without inventing an authoritative RC number.
    return "unresolved"


def _parts(rc, lane, digest):
    return ("evidence", _rc_folder(rc), f"{LANES[lane]}-{digest}.json")


def _describe(snapshot, release_id, rc, lane):
    packed, aliases = _pack(snapshot, lane)
    document = {
        "schema_version": SCHEMA_VERSION, "release_id": release_id,
        "rc": rc, "lane": lane, "snapshot": packed, "aliases": aliases,
    }
    content = _json_bytes(document)
    digest = sha256(content).hexdigest()
    summary = _summary(snapshot, lane)
    summary["evidence_ref"] = {
        "schema_version": SCHEMA_VERSION,
        "path": "\\".join(_parts(rc, lane, digest)),
        "sha256": digest,
    }
    return summary, content


def _contained_path(directory, parts):
    root = Path(directory).resolve()
    target = root.joinpath(*parts)
    if not target.resolve().is_relative_to(root):
        raise EvidenceError(f"RC evidence path escapes release directory: {target}")
    return target


def _read(path):
    try:
        return path.read_bytes()
    except OSError as exc:
        raise EvidenceError(
            f"RC evidence unavailable: {path}. Restore the original evidence file; "
            "ADO will not be refetched automatically."
        ) from exc


def _write(directory, parts, content):
    target = _contained_path(directory, parts)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists():
        if _read(target) != content:
            raise EvidenceError(f"RC evidence changed on disk: {target}; restore the original file")
        return
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".evidence-", delete=False) as fh:
            temporary = Path(fh.name)
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            # Publish without replacing an existing immutable checkpoint, even across writers.
            os.link(temporary, target)
        except FileExistsError:
            if _read(target) != content:
                raise EvidenceError(f"RC evidence changed on disk: {target}; restore the original file")
        except PermissionError:
            try:
                with open(target, "xb") as dst:
                    dst.write(content.encode("utf-8") if isinstance(content, str) else content)
                    dst.flush()
                    os.fsync(dst.fileno())
            except FileExistsError:
                if _read(target) != content:
                    raise EvidenceError(f"RC evidence changed on disk: {target}; restore the original file")
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


_VERIFIED_EVIDENCE_SUMMARIES: set[tuple[str, str, type, object, str, bytes]] = set()


def _hydrate(snapshot, release_id, rc, lane, directory):
    reference = snapshot["evidence_ref"]
    if (not isinstance(reference, dict)
            or set(reference) != {"schema_version", "path", "sha256"}
            or type(reference.get("schema_version")) is not int
            or reference["schema_version"] != SCHEMA_VERSION
            or not isinstance(reference.get("sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", reference["sha256"])
            or not isinstance(reference.get("path"), str)):
        raise EvidenceError(f"Invalid RC evidence reference for RC{rc} {lane}")
    parts = _parts(rc, lane, reference["sha256"])
    if reference["path"].replace("\\", "/") != "/".join(parts):
        raise EvidenceError(f"Invalid RC evidence path for RC{rc} {lane}")
    path = _contained_path(directory, parts)
    content = _read(path)
    if sha256(content).hexdigest() != reference["sha256"]:
        raise EvidenceError(f"RC evidence SHA-256 mismatch: {path}; restore the original file")
    try:
        document = json.loads(content)
    except (ValueError, UnicodeError) as exc:
        raise EvidenceError(f"RC evidence is not valid JSON: {path}") from exc
    if (not isinstance(document, dict)
            or set(document) != {"schema_version", "release_id", "rc", "lane", "snapshot", "aliases"}
            or type(document["schema_version"]) is not int
            or document["schema_version"] != SCHEMA_VERSION
            or document["release_id"] != release_id
            or type(document["rc"]) is not type(rc) or document["rc"] != rc
            or document["lane"] != lane or not isinstance(document["snapshot"], dict)
            or "evidence_ref" in document["snapshot"]):
        raise EvidenceError(f"RC evidence schema/identity mismatch: {path}")
    restored = _unpack(document, copy_root=False)
    expected_summary_bytes = _json_bytes({k: v for k, v in snapshot.items() if k != "evidence_ref"})
    ver_key = (reference["sha256"], release_id, type(rc), rc, lane, expected_summary_bytes)
    if ver_key not in _VERIFIED_EVIDENCE_SUMMARIES:
        if _json_bytes(_summary(restored, lane)) != expected_summary_bytes:
            raise EvidenceError(f"RC evidence summary mismatch: {path}")
        if len(_VERIFIED_EVIDENCE_SUMMARIES) > 512:
            _VERIFIED_EVIDENCE_SUMMARIES.clear()
        _VERIFIED_EVIDENCE_SUMMARIES.add(ver_key)
    return restored


def _transform(runs, transform):
    if not isinstance(runs, dict):
        return deepcopy(runs)
    rcs = runs.get("rcs")
    if rcs is None:
        return deepcopy(runs)
    if not isinstance(rcs, list) or any(not isinstance(rc, dict) for rc in rcs):
        raise EvidenceError("RC evidence requires an array of RC records")
    result = {k: deepcopy(v) for k, v in runs.items() if k != "rcs"}
    new_rcs = []
    for rc in rcs:
        rc_copy = {k: deepcopy(v) for k, v in rc.items() if k not in LANES}
        for lane in LANES:
            snapshot = rc.get(lane)
            if snapshot is not None:
                if not isinstance(snapshot, dict):
                    raise EvidenceError(f"Invalid RC{rc.get('rc')} {lane} snapshot")
                rc_copy[lane] = transform(snapshot, rc.get("rc"), lane)
            elif lane in rc:
                rc_copy[lane] = None
        new_rcs.append(rc_copy)
    result["rcs"] = new_rcs
    return result


def externalize(runs, release_id, directory):
    """Write all referenced files before the caller atomically replaces release-state."""
    def store(snapshot, rc, lane):
        if "evidence_ref" in snapshot:
            snapshot = _hydrate(snapshot, release_id, rc, lane, directory)
        summary, content = _describe(snapshot, release_id, rc, lane)
        _write(directory, _parts(rc, lane, summary["evidence_ref"]["sha256"]), content)
        return summary
    return _transform(runs, store)


def hydrate(runs, release_id, directory):
    """Read/verify referenced snapshots; in-memory inline snapshots remain valid until saved."""
    return _transform(runs, lambda snapshot, rc, lane:
                      _hydrate(snapshot, release_id, rc, lane, directory)
                      if "evidence_ref" in snapshot else snapshot)


def summarize(runs, release_id):
    """Compact status projection without persisting data or exposing per-test evidence."""
    return _transform(runs, lambda snapshot, rc, lane:
                      snapshot if "evidence_ref" in snapshot else
                      _describe(snapshot, release_id, rc, lane)[0])


def _record_fields(document, transform):
    result = deepcopy(document)
    if isinstance(result.get("steps"), dict):
        for record in result["steps"].values():
            if isinstance(record, dict):
                for field in ("data", "execution"):
                    if isinstance(record.get(field), dict):
                        record[field] = transform(record[field])
    for field in ("resources", "notification_deliveries"):
        if isinstance(result.get(field), dict):
            result[field] = {key: transform(value) if isinstance(value, dict) else value
                             for key, value in result[field].items()}
    if isinstance(result.get("task_attempts"), dict):
        for attempt in result["task_attempts"].values():
            if isinstance(attempt, dict) and isinstance(attempt.get("history"), list):
                attempt["history"] = [transform(item) if isinstance(item, dict) else item
                                      for item in attempt["history"]]
            if isinstance(attempt, dict) and isinstance(attempt.get("result"), dict):
                attempt["result"] = transform(attempt["result"])
    return result


def externalize_records(document, directory):
    """Keep bulky step/recovery bodies out of the hot state without losing their values."""
    release = document["release_id"]

    def store(value):
        if len(_json_bytes(value)) <= 16_384:
            return value
        content = _json_bytes({"schema_version": SCHEMA_VERSION, "release_id": release,
                               "record": value})
        digest = sha256(content).hexdigest()
        parts = ("evidence", "records", f"{digest}.json")
        _write(directory, parts, content)
        return {"evidence_ref": {"schema_version": SCHEMA_VERSION,
                                 "path": str(Path(*parts)), "sha256": digest}}

    return _record_fields(document, store)


def hydrate_records(document, directory):
    """Verify immutable record references before constructing any execution/evidence objects."""
    def restore(value):
        if set(value) != {"evidence_ref"}:
            return value
        ref = value["evidence_ref"]
        if (not isinstance(ref, dict) or set(ref) != {"schema_version", "path", "sha256"}
                or type(ref.get("schema_version")) is not int or ref["schema_version"] != SCHEMA_VERSION
                or not isinstance(ref.get("sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", ref["sha256"])
                or not isinstance(ref.get("path"), str)):
            raise EvidenceError("Invalid immutable record reference")
        parts = ("evidence", "records", f"{ref['sha256']}.json")
        if ref["path"].replace("\\", "/") != "/".join(parts):
            raise EvidenceError("Invalid immutable record path")
        content = _read(_contained_path(directory, parts))
        if sha256(content).hexdigest() != ref["sha256"]:
            raise EvidenceError("Immutable record SHA-256 mismatch; restore the original evidence")
        try:
            record = json.loads(content)
        except (ValueError, UnicodeError) as exc:
            raise EvidenceError("Immutable record is not valid JSON") from exc
        if (not isinstance(record, dict) or set(record) != {"schema_version", "release_id", "record"}
                or type(record["schema_version"]) is not int or record["schema_version"] != SCHEMA_VERSION
                or record["release_id"] != document["release_id"] or not isinstance(record["record"], dict)
                or set(record["record"]) == {"evidence_ref"}):
            raise EvidenceError("Immutable record identity/schema mismatch")
        return record["record"]

    return _record_fields(document, restore)
