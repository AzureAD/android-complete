#!/usr/bin/env python3
# Copyright (c) Microsoft Corporation. All rights reserved.
"""Materials check: prove the private MSRC bundle is the right one and readable before investigation.

    python check_materials.py <packet.json>

Reads `_intake/<icm-id>/bundle.zip` next to the packet's shift folder, opens it with a password from
the private config `$VULN_TRIAGE_WORKSPACE/config/bundle-passwords.json` (a JSON list of templates;
`{case}` is replaced by the MSRC case number), or from an interactive prompt. The password is never
taken from arguments or written to output. Only allowlisted UTF-8 text is published to
`_intake/<icm-id>/materials/`. The result is written to `_intake/<icm-id>/materials.json`
and is required by `check_case_packet.py` before an IcM-intake packet can be READY.

Exit codes: 0 = MATERIALS_OK, 2 = MATERIALS_BLOCKED (asks listed), 1 = unreadable input.
"""
import argparse
import codecs
import getpass
import hashlib
import io
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import zipfile
import zlib
from pathlib import Path, PurePosixPath, PureWindowsPath

from check_case_packet import case_identity, file_sha256
from shift import WORKSPACE

sys.stdout.reconfigure(encoding="utf-8")

SOURCE_EXT = {".kt", ".java", ".js", ".ts", ".py", ".c", ".cpp", ".swift", ".cs", ".html"}
TEXT_EXT = SOURCE_EXT | {".txt", ".md", ".log", ".json", ".xml", ".csv", ".yaml", ".yml"}
MAX_TOTAL_BYTES = 500 * 1024 * 1024
MAX_SUBMISSION_BYTES = 4 * 1024 * 1024
REQUIRED = ("password_ok", "submission_text_readable", "matches_case", "confined_to_private_folder")


class MaterialsBlocked(ValueError):
    """An archive cannot be safely accepted as case material."""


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
        p == ".." or p.lower() == ".git" or p.endswith((" ", ".")) or PureWindowsPath(p).is_reserved()
        or re.search(r'[<>:"|?*\x00-\x1f]', p) for p in rel.parts
    ):
        return None
    return rel.parts


def private_path(path, *, include_leaf=True):
    if path.resolve() != path or path.is_symlink():
        raise ValueError(f"{path.name} must not be a link or cross a linked directory")
    checked = (path, *path.parents) if include_leaf else path.parents
    if any((p / ".git").exists() or (p / ".git").is_symlink() for p in checked):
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


def read_member(zf, info, passwords, target, remaining, *, text=False):
    if not info.flag_bits & 0x1:
        with zf.open(info) as source:
            return copy_member(source, target, remaining, text=text)
    for pwd in passwords():
        try:
            target.seek(0)
            target.truncate()
            with zf.open(info, pwd=pwd) as source:
                return copy_member(source, target, remaining, text=text)
        except RuntimeError as err:
            if not str(err).startswith("Bad password for file"):
                raise
        except (zipfile.BadZipFile, zlib.error, EOFError):
            # A password can pass the archive header check but fail the end-of-read integrity check.
            continue
    raise MaterialsBlocked("password: an encrypted member did not open; check the MSRC tab and "
                           "private bundle-passwords.json, or run interactively")


def verify_case(text, identity, confirmed):
    labels = {"case number": "msrc_case_id", "msrc case number": "msrc_case_id",
              "casenumber": "msrc_case_id", "case id": "msrc_case_guid", "case guid": "msrc_case_guid",
              "caseid": "msrc_case_guid", "msrc case id": "msrc_case_guid",
              "submission number": "msrc_submission_id", "submissionnumber": "msrc_submission_id",
              "submission id": "msrc_submission_id", "msrc submission id": "msrc_submission_id",
              "msrc submission number": "msrc_submission_id"}
    matched, fields_present = False, False
    # Only use the leading metadata block, never fields quoted in the write-up.
    for line in text.lstrip().splitlines():
        label, separator, value = line.partition(":")
        key = labels.get(label.strip().casefold())
        if not separator or key is None:
            break
        fields_present = True
        expected = identity[key]
        if expected is not None:
            if value.strip().casefold() != expected:
                raise MaterialsBlocked("bundle: submission metadata does not match this case")
            matched = True
    if matched:
        return "submission_metadata"
    if confirmed and not fields_present:
        return "on_call_confirmation"
    raise MaterialsBlocked("bundle: no comparable submission case metadata; ask the on-call engineer to "
                           "verify the bundle in the MSRC tab and rerun with --confirm-case if fields are absent")


def copy_member(source, target, remaining, *, text):
    digest, size = hashlib.sha256(), 0
    decoder = codecs.getincrementaldecoder("utf-8")() if text else None
    valid_text = True
    while block := source.read(min(1 << 20, remaining - size + 1)):
        size += len(block)
        if size > remaining:
            raise MaterialsBlocked("bundle: extracted data exceeds the shared outer and inner ZIP size limit")
        target.write(block)
        digest.update(block)
        if decoder and valid_text:
            try:
                decoded = decoder.decode(block)
                valid_text = not re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", decoded)
            except UnicodeDecodeError:
                valid_text = False
    if decoder and valid_text:
        try:
            decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            valid_text = False
    return size, digest.hexdigest(), valid_text


def extract(zf, passwords, out, entries, manifest, remaining, prefix=()):
    for info in zf.infolist():
        parts = safe_parts(info.filename)
        if info.is_dir() or parts is None:
            continue
        name = "/".join(prefix + parts)
        ext = PurePosixPath(parts[-1]).suffix.lower()
        nested = ext == ".zip" and not prefix
        entry = {"name": name, "size": info.file_size, "kept_in_zip": ext not in TEXT_EXT and not nested}
        entries.append(entry)
        if entry["kept_in_zip"]:
            continue
        if nested:
            inner_prefix = safe_parts("/".join(parts[:-1] + (PurePosixPath(parts[-1]).stem,)))
            if inner_prefix is None:
                entry["kept_in_zip"] = True
                continue
            with tempfile.TemporaryFile(dir=out) as archive:
                size, entry["sha256"], _ = read_member(zf, info, passwords, archive, remaining)
                with zipfile.ZipFile(archive) as inner:
                    remaining = extract(inner, passwords, out, entries, manifest, remaining - size, inner_prefix)
        else:
            target = out.joinpath(*prefix, *parts)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as dest:
                size, digest, valid_text = read_member(zf, info, passwords, dest, remaining, text=True)
            remaining -= size
            entry["kept_in_zip"] = not valid_text
            if valid_text:
                entry["sha256"] = manifest[name] = digest
            else:
                target.unlink()
        entry["size"] = size
    return remaining


def stray_copies(bundle, digest):
    """Byte-identical copies of the bundle in browser download folders (VULN_TRIAGE_DOWNLOAD_DIRS)."""
    dirs = os.environ.get("VULN_TRIAGE_DOWNLOAD_DIRS", str(Path.home() / "Downloads"))
    size, found, unreadable = bundle.stat().st_size, [], []

    def scan(folder):
        try:
            for path in folder.iterdir():
                try:
                    info = path.lstat()
                    if stat.S_ISLNK(info.st_mode) or (
                        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
                    ):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        scan(path)
                    elif (stat.S_ISREG(info.st_mode) and info.st_size == size and path.resolve() != bundle
                          and file_sha256(path) == digest):
                        found.append(path)
                except OSError:
                    unreadable.append(path)
        except OSError:
            unreadable.append(folder)

    for d in filter(None, dirs.split(os.pathsep)):
        folder = Path(os.path.abspath(os.path.expanduser(d)))
        try:
            info = folder.lstat()
            if stat.S_ISDIR(info.st_mode) and folder.resolve() == folder and not (
                getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                scan(folder)
        except FileNotFoundError:
            continue
        except OSError:
            unreadable.append(folder)
    return sorted(set(found)), sorted(set(unreadable))


def check(packet, packet_path, remove_strays=False, confirm_case=False):
    identity = case_identity(packet)
    if identity is None:
        raise ValueError("packet has invalid MSRC case GUID or submission number metadata")
    icm_id, case_number = identity["icm_id"], identity["msrc_case_id"]
    if not icm_id or not case_number or packet_path.parent.name != "packets":
        raise ValueError("packet needs case.icm_id and case.msrc_case_id and must live in <shift>/packets/")
    intake = packet_path.parent.parent / "_intake" / icm_id
    bundle = intake / "bundle.zip"
    materials = intake / "materials"
    receipt = intake / "materials.json"
    for path in (intake, bundle, materials, receipt):
        private_path(path, include_leaf=path != materials)
    receipt.unlink(missing_ok=True)
    if materials.exists():
        shutil.rmtree(materials)
    result = {"status": "MATERIALS_BLOCKED", "case": identity, "checks": {}, "asks": [], "entries": []}
    if not bundle.is_file() or bundle.stat().st_size == 0:
        result["asks"].append(f"bundle: on-call engineer downloads it from the MSRC tab to _intake/{icm_id}/bundle.zip")
        return result, intake
    result["bundle_sha256"] = file_sha256(bundle)
    strays, unreadable = stray_copies(bundle, result["bundle_sha256"])
    if remove_strays:
        for p in strays:
            p.unlink()
        result["strays_removed"] = [str(p) for p in strays if not p.exists()]
        strays = [p for p in strays if p.exists()]
    result["checks"]["confined_to_private_folder"] = not (strays or unreadable)
    for path in unreadable:
        result["asks"].append(f"bundle: could not verify download candidate {path}; wait for downloads to "
                              "finish or restore access, then rerun the materials check")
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
            submission = io.BytesIO()
            read_member(zf, member, passwords, submission, MAX_SUBMISSION_BYTES)
            checks["password_ok"] = True
            try:
                text = submission.getvalue().decode("utf-8-sig")
            except UnicodeDecodeError:
                raise MaterialsBlocked("submission text: SubmissionData.txt is not readable UTF-8") from None
            if not text.strip():
                raise MaterialsBlocked("submission text: SubmissionData.txt is empty")
            checks["submission_text_readable"] = True
            result["case_match_source"] = verify_case(text, identity, confirm_case)
            checks["matches_case"] = True
            if not checks["confined_to_private_folder"]:
                return result, intake
            with tempfile.TemporaryDirectory(dir=intake, prefix="materials-") as stage:
                out = Path(stage) / "output"
                out.mkdir()
                entries, manifest = [], {}
                extract(zf, passwords, out, entries, manifest, MAX_TOTAL_BYTES)
                if "/".join(safe_parts(member.filename)) not in manifest:
                    raise MaterialsBlocked("submission text: no validated submission text was extracted")
                if file_sha256(bundle) != result["bundle_sha256"]:
                    raise MaterialsBlocked("bundle: the ZIP changed during validation; rerun the materials check")
                out.rename(materials)
                result["entries"] = entries
                result["manifest"] = manifest
    except MaterialsBlocked as err:
        result["asks"].append(str(err))
        return result, intake
    except (NotImplementedError, zipfile.BadZipFile, zlib.error, EOFError,
            FileExistsError, IsADirectoryError, NotADirectoryError):
        result["asks"].append("bundle: damaged or unsupported archive contents; check the ZIP in the MSRC tab")
        return result, intake
    checks["poc_source_present"] = any(PurePosixPath(name).suffix.lower() in SOURCE_EXT
                                       for name in result["manifest"])
    checks["binaries_kept_in_zip"] = sum(e["kept_in_zip"] for e in result["entries"])
    if all(checks.get(k) for k in REQUIRED):
        result["status"] = "MATERIALS_OK"
    return result, intake


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("packet")
    parser.add_argument("--remove-strays", action="store_true",
                        help="delete byte-identical copies of the bundle found in download folders")
    parser.add_argument("--confirm-case", action="store_true",
                        help="on-call engineer verified the bundle in the MSRC tab; only for absent case fields")
    args = parser.parse_args()
    try:
        packet_path = Path(os.path.abspath(args.packet))
        private_path(packet_path)
        packet = json.loads(packet_path.read_text(encoding="utf-8"))
        result, intake = check(packet, packet_path, args.remove_strays, args.confirm_case)
        intake.mkdir(parents=True, exist_ok=True)
        receipt = intake / "materials.json"
        private_path(receipt)
        with receipt.open("x", encoding="utf-8") as fh:
            fh.write(json.dumps(result, indent=2) + "\n")
    except (OSError, ValueError, EOFError) as err:
        print(f"ERROR: materials check failed: {err}", file=sys.stderr)
        return 1
    summary = {k: v for k, v in result.items() if k not in ("entries", "manifest", "case")}
    summary["extracted"] = len(result.get("manifest", {}))
    print(json.dumps(summary, indent=2))
    return 0 if result["status"] == "MATERIALS_OK" else 2


if __name__ == "__main__":
    sys.exit(main())
