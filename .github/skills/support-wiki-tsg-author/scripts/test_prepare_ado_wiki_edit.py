# Copyright (c) Microsoft Corporation. All rights reserved.
"""Unit tests for prepare_ado_wiki_edit.py."""

import argparse
import base64
import codecs
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import prepare_ado_wiki_edit as helper


BASE_COMMIT = "a" * 40


def make_args(
    tmp: Path,
    source_bytes: bytes,
    operations,
    *,
    source_oid=None,
    base_commit=BASE_COMMIT,
    path="/AzureAD/Authentication/Guide.md",
    source_ref="refs/heads/docs/test-edit",
    commit_message="Update troubleshooting guide\n",
):
    blob_path = tmp / "source.bin"
    blob_path.write_bytes(source_bytes)
    ops_path = tmp / "ops.json"
    ops_path.write_text(json.dumps(operations), encoding="utf-8")
    msg_path = tmp / "commit.txt"
    msg_path.write_text(commit_message, encoding="utf-8")
    out_dir = tmp / "out"
    return argparse.Namespace(
        source_blob=blob_path,
        source_oid=source_oid if source_oid is not None else helper.git_blob_id(source_bytes),
        path=path,
        base_commit=base_commit,
        source_ref=source_ref,
        operations=ops_path,
        commit_message=msg_path,
        output_dir=out_dir,
    )


class TestEncodingAndLineEndings(unittest.TestCase):
    def test_preserves_encodings_boms_and_line_endings(self):
        cases = [
            (b"", "utf-8", "\n"),
            (codecs.BOM_UTF8, "utf-8", "\r\n"),
            (codecs.BOM_UTF16_LE, "utf-16-le", "\n"),
            (codecs.BOM_UTF16_LE, "utf-16-le", "\r\n"),
            (codecs.BOM_UTF16_BE, "utf-16-be", "\r"),
        ]
        for bom, encoding, eol in cases:
            with self.subTest(bom=bom.hex(), encoding=encoding, eol=repr(eol)):
                text = f"# Title{eol}{eol}## Triage{eol}Old step{eol}"
                source = bom + text.encode(encoding)
                ops = [{"old": "## Triage\nOld step\n", "new": "## Triage\nNew step\n", "count": 1}]
                with tempfile.TemporaryDirectory() as td:
                    args = make_args(Path(td), source, ops)
                    updated_oid = helper.prepare(args)
                    updated = (args.output_dir / "updated.bin").read_bytes()
                    manifest = json.loads((args.output_dir / "manifest.json").read_text(encoding="utf-8"))
                    push = json.loads((args.output_dir / "push.json").read_text(encoding="utf-8"))

                    expected = bom + f"# Title{eol}{eol}## Triage{eol}New step{eol}".encode(encoding)
                    self.assertEqual(updated, expected)
                    self.assertEqual(updated_oid, helper.git_blob_id(expected))
                    self.assertEqual(manifest["encoding"], encoding)
                    self.assertEqual(manifest["bom_hex"], bom.hex())
                    self.assertEqual(manifest["operation_counts"], [1])

                    encoded_b64 = push["commits"][0]["changes"][0]["newContent"]["content"]
                    self.assertEqual(base64.b64decode(encoded_b64), expected)

    def test_mixed_line_endings_require_literal_separators(self):
        text = "line1\r\nline2\nline3\r\n"
        updated, counts = helper.apply_operations(
            text, [{"old": "line1\r\nline2\n", "new": "line1\r\nLINE2\n", "count": 1}]
        )
        self.assertEqual(updated, "line1\r\nLINE2\nline3\r\n")
        self.assertEqual(counts, [1])

        with self.assertRaisesRegex(ValueError, "expected 1 non-overlapping matches, found 0"):
            helper.apply_operations(text, [{"old": "line1\nline2\n", "new": "x", "count": 1}])

    def test_rejects_anchor_splitting_crlf_on_mixed_ending_page(self):
        text = "First\r\nSecond\n"
        with self.assertRaisesRegex(ValueError, "splits a CRLF line ending"):
            helper.apply_operations(text, [{"old": "First\r", "new": "Updated\r", "count": 1}])
        with self.assertRaisesRegex(ValueError, "splits a CRLF line ending"):
            helper.apply_operations(text, [{"old": "\nSecond", "new": "\nUpdated", "count": 1}])

    def test_diff_text_shows_line_ending_markers_when_separators_differ(self):
        mixed_diff = helper.diff_text("First\r\nSecond\n", "First\nSecond\n", "/Guide.md")
        self.assertIn("-First<CRLF>\n", mixed_diff)
        self.assertIn("+First<LF>\n", mixed_diff)

        uniform_diff = helper.diff_text("First\nSecond\n", "Updated\nSecond\n", "/Guide.md")
        self.assertIn("-First\n", uniform_diff)
        self.assertIn("+Updated\n", uniform_diff)
        self.assertNotIn("<LF>", uniform_diff)

    def test_rejects_utf32_and_nul_bytes(self):
        with self.assertRaisesRegex(ValueError, "UTF-32"):
            helper.decode_source(codecs.BOM_UTF32_LE + "hi".encode("utf-32-le"))
        with self.assertRaisesRegex(ValueError, "NUL"):
            helper.decode_source(b"hello\x00world")


class TestOperationValidation(unittest.TestCase):
    def test_overlapping_anchor_reports_overlap_clearly(self):
        with self.assertRaisesRegex(ValueError, r"overlapping matches \(2 total, 1 non-overlapping\)"):
            helper.apply_operations("ababa", [{"old": "aba", "new": "xyz", "count": 2}])
        with self.assertRaisesRegex(ValueError, r"overlapping matches \(2 total, 1 non-overlapping\)"):
            helper.apply_operations("ababa", [{"old": "aba", "new": "xyz", "count": 1}])

    def test_wrong_count_reports_non_overlapping_count(self):
        with self.assertRaisesRegex(ValueError, r"expected 2 non-overlapping matches, found 1"):
            helper.apply_operations("alpha beta", [{"old": "alpha", "new": "gamma", "count": 2}])

    def test_rejects_noop_anchor_and_net_no_change(self):
        with self.assertRaisesRegex(ValueError, "does not change the anchor"):
            helper.apply_operations("hello\n", [{"old": "hello", "new": "hello", "count": 1}])

        source = b"hello\n"
        ops = [
            {"old": "hello", "new": "world", "count": 1},
            {"old": "world", "new": "hello", "count": 1},
        ]
        with tempfile.TemporaryDirectory() as td:
            args = make_args(Path(td), source, ops)
            with self.assertRaisesRegex(ValueError, "no net change"):
                helper.prepare(args)


class TestInputValidation(unittest.TestCase):
    def test_rejects_source_oid_mismatch_and_invalid_shas(self):
        source = b"# Doc\nold\n"
        ops = [{"old": "old", "new": "new", "count": 1}]
        with tempfile.TemporaryDirectory() as td:
            args = make_args(Path(td), source, ops, source_oid="b" * 40)
            with self.assertRaisesRegex(ValueError, "Source Git blob mismatch"):
                helper.prepare(args)

        with tempfile.TemporaryDirectory() as td:
            args = make_args(Path(td), source, ops, base_commit="0" * 40)
            with self.assertRaisesRegex(ValueError, "nonzero 40-digit"):
                helper.prepare(args)

    def test_rejects_unsafe_paths_and_refs(self):
        source = b"# Doc\nold\n"
        ops = [{"old": "old", "new": "new", "count": 1}]
        bad_paths = [
            "AzureAD/Guide.md",
            "/AzureAD/../Secret.md",
            "/AzureAD/Guide.txt",
            "/AzureAD\\Guide.md",
        ]
        for bad_path in bad_paths:
            with self.subTest(path=bad_path), tempfile.TemporaryDirectory() as td:
                args = make_args(Path(td), source, ops, path=bad_path)
                with self.assertRaisesRegex(ValueError, "Markdown Git path"):
                    helper.prepare(args)

        bad_refs = [
            "refs/heads/master",
            "refs/heads/docs/../master",
            "refs/heads/docs/topic.lock",
            "refs/heads/docs/.hidden",
        ]
        for bad_ref in bad_refs:
            with self.subTest(source_ref=bad_ref), tempfile.TemporaryDirectory() as td:
                args = make_args(Path(td), source, ops, source_ref=bad_ref)
                with self.assertRaisesRegex(ValueError, "refs/heads/docs/"):
                    helper.prepare(args)

    def test_rejects_empty_commit_message(self):
        source = b"# Doc\nold\n"
        ops = [{"old": "old", "new": "new", "count": 1}]
        with tempfile.TemporaryDirectory() as td:
            args = make_args(Path(td), source, ops, commit_message="   \n")
            with self.assertRaisesRegex(ValueError, "Commit message"):
                helper.prepare(args)


if __name__ == "__main__":
    unittest.main()
