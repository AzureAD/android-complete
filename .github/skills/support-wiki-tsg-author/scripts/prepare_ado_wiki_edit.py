# Copyright (c) Microsoft Corporation. All rights reserved.
"""Prepare and verify a single existing wiki page edit without network access."""

import argparse
import base64
import codecs
import difflib
import hashlib
import json
import re
import sys
from pathlib import Path


LINE_ENDING = re.compile(r"\r\n|\r|\n")


def git_blob_id(data):
    return hashlib.sha1(f"blob {len(data)}\0".encode("ascii") + data).hexdigest()


def decode_source(data):
    if data.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        raise ValueError("UTF-32 is not supported")
    for bom, encoding in (
        (codecs.BOM_UTF8, "utf-8"),
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
    ):
        if data.startswith(bom):
            break
    else:
        bom, encoding = b"", "utf-8"
    text = data[len(bom):].decode(encoding, errors="strict")
    if "\0" in text:
        raise ValueError("Source contains NULs (binary data or ambiguous encoding)")
    return text, bom, encoding


def apply_operations(text, operations):
    if not isinstance(operations, list) or not operations:
        raise ValueError("Operations must be a non-empty JSON array")
    endings = set(LINE_ENDING.findall(text))
    # Uniform files accept LF anchors; mixed files require literal separators.
    ending = next(iter(endings), "\n") if len(endings) <= 1 else None
    counts = []
    for index, operation in enumerate(operations, 1):
        if not isinstance(operation, dict) or set(operation) != {"old", "new", "count"}:
            raise ValueError(f"Operation {index}: expected old, new, and count")
        old, new, count = operation["old"], operation["new"], operation["count"]
        if (not isinstance(old, str) or not old or not isinstance(new, str)
                or type(count) is not int or count < 1 or "\0" in old + new):
            raise ValueError(f"Operation {index}: invalid strings or count")
        if ending is not None:
            old = LINE_ENDING.sub(lambda _: ending, old)
            new = LINE_ENDING.sub(lambda _: ending, new)
        if old == new:
            raise ValueError(f"Operation {index}: replacement does not change the anchor")
        spans = [
            (match.start(), match.start() + len(old))
            for match in re.finditer(r"(?=" + re.escape(old) + r")", text)
        ]
        for start, end in spans:
            if ((start > 0 and text[start - 1] == "\r" and text[start] == "\n")
                    or (end < len(text) and text[end - 1] == "\r" and text[end] == "\n")):
                raise ValueError(
                    f"Operation {index}: anchor match splits a CRLF line ending"
                )
        matches = len(spans)
        non_overlapping = text.count(old)
        if matches != non_overlapping:
            raise ValueError(
                f"Operation {index}: anchor has overlapping matches "
                f"({matches} total, {non_overlapping} non-overlapping)"
            )
        if non_overlapping != count:
            raise ValueError(
                f"Operation {index}: expected {count} non-overlapping matches, found {non_overlapping}"
            )
        text = text.replace(old, new)
        counts.append(non_overlapping)
    return text, counts


def _format_diff_line(line, show_eol):
    if line.endswith("\r\n"):
        body, marker = line[:-2], "<CRLF>"
    elif line.endswith("\r"):
        body, marker = line[:-1], "<CR>"
    elif line.endswith("\n"):
        body, marker = line[:-1], "<LF>"
    else:
        return line + "\n\\ No newline at end of file\n"
    return f"{body}{marker}\n" if show_eol else f"{body}\n"


def diff_text(before, after, path):
    show_eol = len(set(LINE_ENDING.findall(before)) | set(LINE_ENDING.findall(after))) > 1
    lines = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile=f"a{path}",
        tofile=f"b{path}",
    )
    return "".join(
        _format_diff_line(
            line,
            show_eol=show_eol and line[:1] in {"-", "+"} and not line.startswith(("---", "+++")),
        )
        for line in lines
    )


def prepare(args):
    for value, label in ((args.source_oid, "Source blob ID"), (args.base_commit, "Base commit")):
        if not re.fullmatch(r"[a-fA-F0-9]{40}", value) or value == "0" * 40:
            raise ValueError(f"{label} must be a nonzero 40-digit Git SHA-1")
    if (not args.path.startswith("/") or not args.path.lower().endswith(".md")
            or any(part in {"", ".", ".."} for part in args.path[1:].split("/"))
            or "\\" in args.path or any(ord(char) < 32 for char in args.path)):
        raise ValueError("Provide the literal repository-rooted Markdown Git path")
    if (not re.fullmatch(r"refs/heads/docs/[A-Za-z0-9][A-Za-z0-9._/-]*", args.source_ref)
            or ".." in args.source_ref
            or any(not part or part.startswith(".") or part.endswith((".", ".lock"))
                   for part in args.source_ref.split("/"))):
        raise ValueError("Provide a valid documentation source ref under refs/heads/docs/")
    message = args.commit_message.read_text(encoding="utf-8-sig").rstrip("\n")
    if not message.strip() or "\0" in message:
        raise ValueError("Commit message must be nonempty text without NULs")
    original = args.source_blob.read_bytes()
    source_oid = git_blob_id(original)
    if source_oid != args.source_oid.lower():
        raise ValueError(f"Source Git blob mismatch: found {source_oid}")
    before, bom, encoding = decode_source(original)
    operations = json.loads(args.operations.read_text(encoding="utf-8-sig"))
    after, counts = apply_operations(before, operations)
    updated = bom + after.encode(encoding, errors="strict")
    if updated == original or decode_source(updated) != (after, bom, encoding):
        raise ValueError("Edit has no net change or changes the detected encoding/BOM")
    updated_oid = git_blob_id(updated)

    manifest = {
        "source_oid": source_oid,
        "updated_oid": updated_oid,
        "encoding": encoding,
        "bom_hex": bom.hex(),
        "base_commit": args.base_commit.lower(),
        "path": args.path,
        "source_ref": args.source_ref,
        "operation_counts": counts,
    }
    payload = {
        "refUpdates": [{"name": args.source_ref, "oldObjectId": manifest["base_commit"]}],
        "commits": [{
            "comment": message,
            "changes": [{
                "changeType": "edit",
                "item": {"path": args.path},
                "newContent": {
                    "content": base64.b64encode(updated).decode("ascii"),
                    "contentType": "base64encoded",
                },
            }],
        }],
    }
    outputs = {
        "updated.bin": updated,
        "edit.diff": diff_text(before, after, args.path).encode("utf-8"),
        "manifest.json": (json.dumps(manifest, indent=2) + "\n").encode("utf-8"),
        "push.json": (json.dumps(payload, indent=2) + "\n").encode("utf-8"),
    }
    args.output_dir.mkdir()
    for name, data in outputs.items():
        with (args.output_dir / name).open("xb") as file:
            file.write(data)
    for name, data in outputs.items():
        if (args.output_dir / name).read_bytes() != data:
            raise ValueError(f"Output read-back failed: {name}")
    saved_push = json.loads((args.output_dir / "push.json").read_bytes())
    saved_content = saved_push["commits"][0]["changes"][0]["newContent"]["content"]
    if git_blob_id(base64.b64decode(saved_content, validate=True)) != updated_oid:
        raise ValueError("Payload does not reproduce the updated Git blob")
    return updated_oid


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-blob", required=True, type=Path)
    parser.add_argument("--source-oid", required=True)
    parser.add_argument("--path", required=True)
    parser.add_argument("--base-commit", required=True)
    parser.add_argument("--source-ref", required=True)
    parser.add_argument("--operations", required=True, type=Path)
    parser.add_argument("--commit-message", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path, help="New directory for outputs")
    args = parser.parse_args()
    try:
        oid = prepare(args)
    except (OSError, ValueError) as error:
        print(f"Cannot prepare wiki edit: {error}", file=sys.stderr)
        return 1
    print(f"Prepared and verified Git blob {oid} in {args.output_dir}; no remote changes made.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
