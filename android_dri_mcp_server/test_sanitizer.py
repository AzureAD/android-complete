# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.
"""Offline tests for incident content formatting and payload bounds."""

import pytest

from android_dri_mcp_server.content_sanitizer import (
    extract_text_preserving_links,
    sanitize_inline_images,
    truncate_entry,
    sanitize_discussion_entry,
)


def test_html_and_tables_preserve_readable_content():
    html = (
        '<p>See <a href="https://example.test/fix">this fix</a>.</p>'
        '<table><tr><th>Column</th></tr><tr><td>value</td></tr></table>'
    )
    result = extract_text_preserving_links(html)
    assert "[this fix](https://example.test/fix)" in result
    assert '"Column": "value"' in result
    assert "<p>" not in result


def test_inline_images_are_replaced_without_payloads():
    image = "data:image/png;base64,iVBORw0KGgoAAAANSU="
    result, extracted = sanitize_inline_images(image + " " + image, max_images=1)
    assert "[IMAGE_0]" in result
    assert "base64" not in result
    assert extracted == [image]
    assert "1 more images removed" in result


@pytest.mark.parametrize("limit", [0, 5, 20, 10000])
def test_truncation_includes_marker_in_exact_budget(limit):
    result = truncate_entry("x" * 15000, max_len=limit)
    assert len(result) <= limit
    if limit >= 20:
        assert result.endswith("[truncated]")


def test_negative_content_limit_is_rejected():
    with pytest.raises(ValueError, match="max_len"):
        truncate_entry("content", -1)


def test_full_pipeline_removes_image_payloads_and_preserves_links():
    raw = (
        '<p>See <a href="https://example.test">guide</a>.</p>'
        '<img src="data:image/png;base64,iVBORw0KGgo="/>'
        '<p>Raw data:image/png;base64,iVBORw0KGgoAAAANSU= image</p>'
    )
    result = sanitize_discussion_entry(raw)
    assert "[guide](https://example.test)" in result
    assert "[IMAGE_0]" in result
    assert "base64" not in result


def test_empty_content():
    assert extract_text_preserving_links("") == ""
    assert sanitize_inline_images("") == ("", [])
