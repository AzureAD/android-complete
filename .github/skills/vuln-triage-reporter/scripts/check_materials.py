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
import json
import os
import re
import shutil
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path, PurePosixPath, PureWindowsPath

from check_case_packet import get, numeric_id
from shift import WORKSPACE

sys.stdout.reconfigure(encoding="utf-8")

KEEP_IN_ZIP = {".apk", ".aab", ".dex", ".exe", ".dll", ".jar", ".so", ".msi", ".ipa"}
SOURCE_EXT = {".kt", ".java", ".js", ".ts", ".py", ".c", ".cpp", ".swift", ".cs", ".html"}
MAX_TOTAL_BYTES = 500 * 1024 * 1024
MAX_SUBMISSION_BYTES = 4 * 1024 * 1024
REQUIRED = ("password_ok", "submission_text_readable", "matches_case", "confined_to_private_folder")


class MaterialsBlocked(ValueError):
    """An archive cannot be safely accepted as case material."""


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
    return []


def safe_parts(name):
    rel = PurePosixPath(name)
    if "\\" in name or rel.is_absolute() or not rel.parts or any(
        p == ".." or p.endswith((" ", ".")) or PureWindowsPath(p).is_reserved()
        or re.search(r'[<>:"|?*\x00-\x1f]', p) for p in rel.parts
    ):
        return None
    return rel.parts


def private_path(path):
    if path.resolve() != path or path.is_symlink():
        raise ValueError(f"{path.name} must not be a link or cross a linked directory")
    if any((p / ".git").exists() or (p / ".git").is_symlink() for p in (path, *path.parents)):
        raise ValueError("case materials must be outside Git checkouts")


def password_source(case_number):
    passwords = None
    prompted = False

    def candidates():
        nonlocal passwords, prompted
        if passwords is None:
            passwords = [p.encode() for p in candidate_passwords(case_number)]
        yield from passwords
        if not prompted and sys.stdin.isatty() and sys.stderr.isatty():
            prompted = True
            password = getpass.getpass("Bundle password (from the MSRC tab): ").encode()
            if password:
                passwords.append(password)
                yield password

    return candidates


def open_member(zf, info, passwords):
    if not info.flag_bits & 0x1:
        return zf.open(info)
    for pwd in passwords():
        try:
            return zf.open(info, pwd=pwd)
        except RuntimeError as err:
            if type(err) is not RuntimeError or not str(err).startswith("Bad password for file"):
                raise
    raise MaterialsBlocked("password: an encrypted member did not open; check the MSRC tab and "
                           "private bundle-passwords.json, or run interactively")


def matches_case(text, ids):
    for identity in ids:
        left, right = r"(?<![A-Za-z0-9])", r"(?![A-Za-z0-9])"
        if numeric_id(identity):
            left += r"(?<![0-9][-/.])"
            right += r"(?![-/.][0-9])"
        if re.search(left + re.escape(identity) + right, text, re.IGNORECASE | re.ASCII):
            return True
    return False


def copy_member(source, target, remaining):
    digest, size = hashlib.sha256(), 0
    while block := source.read(min(1 << 20, remaining - size + 1)):
        size += len(block)
        if size > remaining:
            raise MaterialsBlocked("bundle: extracted data exceeds the shared outer and inner ZIP size limit")
        target.write(block)
        digest.update(block)
    return size, digest.hexdigest()


def extract(zf, passwords, out, entries, remaining, prefix=()):
    for info in zf.infolist():
        parts = safe_parts(info.filename)
        if info.is_dir() or parts is None:
            continue
        name = "/".join(prefix + parts)
        ext = PurePosixPath(parts[-1]).suffix.lower()
        entry = {"name": name, "size": info.file_size, "kept_in_zip": ext in KEEP_IN_ZIP}
        entries.append(entry)
        if entry["kept_in_zip"]:
            continue
        with open_member(zf, info, passwords) as source:
            if ext == ".zip" and not prefix:
                with tempfile.TemporaryFile(dir=out) as archive:
                    size, entry["sha256"] = copy_member(source, archive, remaining)
                    with zipfile.ZipFile(archive) as inner:
                        remaining = extract(inner, passwords, out, entries, remaining - size,
                                            parts[:-1] + (PurePosixPath(parts[-1]).stem,))
            else:
                target = out.joinpath(*prefix, *parts)
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as dest:
                    size, entry["sha256"] = copy_member(source, dest, remaining)
                remaining -= size
        entry["size"] = size
    return remaining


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
    bundle = intake / "bundle.zip"
    materials = intake / "materials"
    receipt = intake / "materials.json"
    for path in (intake, bundle, materials, receipt):
        private_path(path)
    receipt.unlink(missing_ok=True)
    if materials.exists():
        shutil.rmtree(materials)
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
    checks = result["checks"]
    checks.update(password_ok=False, submission_text_readable=False, matches_case=False)
    passwords = password_source(case_number)
    try:
        with zipfile.ZipFile(bundle) as zf:
            member = next((i for i in zf.infolist() if not i.is_dir() and safe_parts(i.filename)
                           and i.filename.lower().endswith("submissiondata.txt")), None)
            if member is None:
                raise MaterialsBlocked("submission text: SubmissionData.txt is missing; check the MSRC bundle")
            with open_member(zf, member, passwords) as source:
                raw = source.read(MAX_SUBMISSION_BYTES + 1)
            checks["password_ok"] = True
            if len(raw) > MAX_SUBMISSION_BYTES:
                raise MaterialsBlocked("submission text: SubmissionData.txt exceeds the size limit")
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                raise MaterialsBlocked("submission text: SubmissionData.txt is not readable UTF-8") from None
            if not text.strip():
                raise MaterialsBlocked("submission text: SubmissionData.txt is empty")
            checks["submission_text_readable"] = True
            ids = [case_number] + [str(v) for v in (get(packet, "case.msrc_case_guid"),
                                                   get(packet, "case.msrc_submission_id")) if v]
            checks["matches_case"] = matches_case(text, ids)
            if not checks["matches_case"]:
                raise MaterialsBlocked("bundle: submission text does not name this case; "
                                       "re-download it from this IcM's MSRC tab")
            if not checks["confined_to_private_folder"]:
                return result, intake
            with tempfile.TemporaryDirectory(dir=intake, prefix="materials-") as stage:
                out = Path(stage) / "output"
                out.mkdir()
                entries = []
                extract(zf, passwords, out, entries, MAX_TOTAL_BYTES)
                out.rename(materials)
                result["entries"] = entries
    except MaterialsBlocked as err:
        result["asks"].append(str(err))
        return result, intake
    except (NotImplementedError, zipfile.BadZipFile, zlib.error, EOFError,
            FileExistsError, IsADirectoryError, NotADirectoryError):
        result["asks"].append("bundle: damaged or unsupported archive contents; check the ZIP in the MSRC tab")
        return result, intake
    checks["poc_source_present"] = any(PurePosixPath(e["name"]).suffix.lower() in SOURCE_EXT
                                       for e in result["entries"])
    checks["binaries_kept_in_zip"] = sum(e["kept_in_zip"] for e in result["entries"])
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
        packet_path = Path(os.path.abspath(args.packet))
        private_path(packet_path)
        packet = json.loads(packet_path.read_text(encoding="utf-8"))
        result, intake = check(packet, packet_path, args.remove_strays)
        intake.mkdir(parents=True, exist_ok=True)
        receipt = intake / "materials.json"
        private_path(receipt)
        with receipt.open("x", encoding="utf-8") as fh:
            fh.write(json.dumps(result, indent=2) + "\n")
    except (OSError, ValueError, EOFError) as err:
        print(f"ERROR: materials check failed: {err}", file=sys.stderr)
        return 1
    summary = {k: v for k, v in result.items() if k != "entries"}
    summary["extracted"] = sum(not e["kept_in_zip"] for e in result["entries"])
    print(json.dumps(summary, indent=2))
    return 0 if result["status"] == "MATERIALS_OK" else 2


if __name__ == "__main__":
    sys.exit(main())
