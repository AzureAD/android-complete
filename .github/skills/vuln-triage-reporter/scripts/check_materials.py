#!/usr/bin/env python3
# Copyright (c) Microsoft Corporation. All rights reserved.
"""Materials check: prove the private MSRC bundle is the right one and readable before investigation.

    python check_materials.py <packet.json>

Reads `_intake/<icm-id>/bundle.zip` next to the packet's shift folder, opens it with a password from
the private config `$VULN_TRIAGE_WORKSPACE/config/bundle-passwords.json` (a JSON list of templates;
`{case}` is replaced by the MSRC case number), or from an interactive prompt. The password is never
taken from arguments and never written anywhere. Compiled binaries stay inside the ZIP; everything else
is extracted to `_intake/<icm-id>/materials/`. The result is written to `_intake/<icm-id>/materials.json`
and is required by `check_case_packet.py` before an IcM-intake packet can be READY.

Exit codes: 0 = MATERIALS_OK, 2 = MATERIALS_BLOCKED (asks listed), 1 = unreadable input.
"""
import argparse
import getpass
import hashlib
import io
import json
import os
import sys
import zipfile
from pathlib import Path, PurePosixPath

from check_case_packet import get, numeric_id
from shift import WORKSPACE

sys.stdout.reconfigure(encoding="utf-8")

KEEP_IN_ZIP = {".apk", ".aab", ".dex", ".exe", ".dll", ".jar", ".so", ".msi", ".ipa"}
SOURCE_EXT = {".kt", ".java", ".js", ".ts", ".py", ".c", ".cpp", ".swift", ".cs", ".html"}
MAX_TOTAL_BYTES = 500 * 1024 * 1024
REQUIRED = ("password_ok", "submission_text_readable", "matches_case", "confined_to_private_folder")


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def candidate_passwords(case_number):
    config = Path(WORKSPACE).expanduser() / "config" / "bundle-passwords.json"
    if config.is_file():
        templates = json.loads(config.read_text(encoding="utf-8"))
        if not isinstance(templates, list) or not all(isinstance(t, str) and t for t in templates):
            raise ValueError("bundle-passwords.json must be a JSON list of non-empty strings")
        return [t.replace("{case}", case_number) for t in templates]
    if sys.stdin.isatty():
        return [getpass.getpass("Bundle password (from the MSRC tab): ")]
    return []


def safe_parts(name):
    rel = PurePosixPath(name)
    if "\\" in name or rel.is_absolute() or any(p in ("", "..") or ":" in p for p in rel.parts):
        return None
    return rel.parts


def submission_member(zf):
    return next((n for n in zf.namelist() if n.lower().endswith("submissiondata.txt")), None)


def open_with(zf, passwords):
    """Return the submission text with the first password that opens it, or None."""
    member = submission_member(zf)
    if member is None:
        return None, None
    for password in passwords:
        try:
            return zf.read(member, pwd=password.encode()).decode("utf-8", "replace"), password
        except (RuntimeError, zipfile.BadZipFile):
            continue
    if not zf.getinfo(member).flag_bits & 0x1:
        return zf.read(member).decode("utf-8", "replace"), None
    return None, None


def extract(zf, password, out, entries, prefix=()):
    total = 0
    pwd = password.encode() if password else None
    for info in zf.infolist():
        parts = safe_parts(info.filename)
        if info.is_dir() or parts is None:
            continue
        total += info.file_size
        if total > MAX_TOTAL_BYTES:
            raise ValueError("bundle expands beyond the size limit; extract it manually in a scratch VM")
        name = "/".join(prefix + parts)
        ext = PurePosixPath(parts[-1]).suffix.lower()
        entry = {"name": name, "size": info.file_size, "kept_in_zip": ext in KEEP_IN_ZIP}
        entries.append(entry)
        if entry["kept_in_zip"]:
            continue
        data = zf.read(info, pwd=pwd)
        entry["sha256"] = hashlib.sha256(data).hexdigest()
        if ext == ".zip" and not prefix:
            with zipfile.ZipFile(io.BytesIO(data)) as inner:
                extract(inner, password, out, entries, prefix + parts[:-1] + (PurePosixPath(parts[-1]).stem,))
            continue
        target = out.joinpath(*prefix, *parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)


def stray_copies(bundle, digest):
    """Byte-identical copies of the bundle in browser download folders (VULN_TRIAGE_DOWNLOAD_DIRS)."""
    dirs = os.environ.get("VULN_TRIAGE_DOWNLOAD_DIRS", str(Path.home() / "Downloads"))
    size, found = bundle.stat().st_size, []
    for d in filter(None, dirs.split(os.pathsep)):
        folder = Path(d)
        if not folder.is_dir():
            continue
        for p in folder.iterdir():
            try:
                if p.is_file() and p.stat().st_size == size and p.resolve() != bundle.resolve() and sha256(p) == digest:
                    found.append(p)
            except OSError:
                continue
    return found


def check(packet, packet_path, remove_strays=False):
    icm_id = numeric_id(get(packet, "case.icm_id"))
    case_number = numeric_id(get(packet, "case.msrc_case_id"))
    if not icm_id or not case_number or packet_path.parent.name != "packets":
        raise ValueError("packet needs case.icm_id and case.msrc_case_id and must live in <shift>/packets/")
    intake = packet_path.parent.parent / "_intake" / icm_id
    if any((p / ".git").exists() for p in intake.parents):
        raise ValueError("intake folder must be outside Git checkouts")
    bundle = intake / "bundle.zip"
    result = {"status": "MATERIALS_BLOCKED", "checks": {}, "asks": [], "entries": []}
    if not bundle.is_file() or bundle.stat().st_size == 0:
        result["asks"].append(f"bundle: on-call engineer downloads it from the MSRC tab to _intake/{icm_id}/bundle.zip")
        return result, intake
    result["bundle_sha256"] = sha256(bundle)
    strays = stray_copies(bundle, result["bundle_sha256"])
    if remove_strays:
        for p in strays:
            p.unlink()
        result["strays_removed"] = [str(p) for p in strays if not p.exists()]
        strays = [p for p in strays if p.exists()]
    result["checks"]["confined_to_private_folder"] = not strays
    for p in strays:
        result["asks"].append(f"bundle: a copy of this case's ZIP is outside the private folder at {p}; "
                              "re-run with --remove-strays (the private copy is kept)")
    if not zipfile.is_zipfile(bundle):
        with bundle.open("rb") as fh:
            head = fh.read(512).lstrip().lower()
        signin = head.startswith((b"<!doctype html", b"<html")) or b"<html" in head
        result["checks"]["is_zip"] = False
        result["asks"].append(
            f"bundle: the download is {'a sign-in web page' if signin else 'not a ZIP file'}; download it again "
            f"from the IcM's MSRC tab in a signed-in browser to _intake/{icm_id}/bundle.zip")
        return result, intake
    result["checks"]["is_zip"] = True
    with zipfile.ZipFile(bundle) as zf:
        text, password = open_with(zf, candidate_passwords(case_number))
        checks = result["checks"]
        checks["password_ok"] = text is not None
        checks["submission_text_readable"] = bool(text and text.strip())
        ids = [case_number] + [str(v) for v in (get(packet, "case.msrc_case_guid"),
                                                 get(packet, "case.msrc_submission_id")) if v]
        checks["matches_case"] = bool(text) and any(i.lower() in text.lower() for i in ids)
        if checks["password_ok"]:
            extract(zf, password, intake / "materials", result["entries"])

    checks["poc_source_present"] = any(PurePosixPath(e["name"]).suffix.lower() in SOURCE_EXT
                                       for e in result["entries"])
    checks["binaries_kept_in_zip"] = sum(e["kept_in_zip"] for e in result["entries"])
    if not checks["password_ok"]:
        result["asks"].append("password: no configured password opened the bundle; check the MSRC tab and "
                              "the private bundle-passwords.json, or run interactively")
    elif not checks["submission_text_readable"]:
        result["asks"].append("submission text: the bundle has no readable submission text; ask the MSRC case manager")
    elif not checks["matches_case"]:
        result["asks"].append("bundle: submission text does not name this case; re-download it from this IcM's MSRC tab")
    if all(checks.get(k) for k in REQUIRED):
        result["status"] = "MATERIALS_OK"
    return result, intake


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("packet")
    parser.add_argument("--remove-strays", action="store_true",
                        help="delete byte-identical copies of the bundle found in download folders")
    args = parser.parse_args()
    try:
        packet_path = Path(args.packet).resolve(strict=True)
        packet = json.loads(packet_path.read_text(encoding="utf-8"))
        result, intake = check(packet, packet_path, args.remove_strays)
        intake.mkdir(parents=True, exist_ok=True)
        (intake / "materials.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    except (OSError, ValueError, zipfile.BadZipFile, json.JSONDecodeError) as err:
        print(f"ERROR: materials check failed: {err}", file=sys.stderr)
        return 1
    summary = {k: v for k, v in result.items() if k != "entries"}
    summary["extracted"] = sum(not e["kept_in_zip"] for e in result["entries"])
    print(json.dumps(summary, indent=2))
    return 0 if result["status"] == "MATERIALS_OK" else 2


if __name__ == "__main__":
    sys.exit(main())
