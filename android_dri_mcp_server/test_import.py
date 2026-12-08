# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.
"""Offline compatibility checks for the imported, unchanged service."""

import asyncio
from unittest.mock import Mock

from android_dri_mcp_server import auth, server
from android_dri_mcp_server.content_sanitizer import (
    extract_text_preserving_links,
    sanitize_inline_images,
)
from android_dri_mcp_server.icm_odata import _format_live_incident
from android_dri_mcp_server.search_tools import batch_search, search_tsgs


def test_existing_tool_contracts_are_registered():
    tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
    assert set(tools) == {"get_incident", "search_tsgs", "batch_search", "post_icm_discussion"}
    assert tools["get_incident"].inputSchema["required"] == ["incident_id"]
    assert tools["post_icm_discussion"].inputSchema["required"] == ["incident_id", "text"]


def test_mise_config_preserves_deployed_native_shape():
    import json
    validator = auth._MiseValidator("tenant", "audience", {"tenant"})
    config = json.loads(validator._build_config())
    assert config["AzureAd"]["ClientId"] == "audience"
    assert config["AzureAd"]["Protocols"]["Bearer"]["TokenTypes"]["AccessToken"]["UserToken"]
    assert config["Mise"]["TrV2"]["Enabled"]


def test_incident_summary_preserves_readable_content():
    result = _format_live_incident({
        "incident": {"Id": 123, "Summary": "<p>Example <b>summary</b></p>"},
    })
    assert result["ticket_id"] == "123"
    assert result["summary"] == "Example summary"
    assert result["source"] == "icm-odata-live"


def test_content_cleanup_preserves_links_and_removes_image_payloads():
    result = extract_text_preserving_links(
        '<p>See <a href="https://example.test/fix">guide</a></p>')
    assert result == "See [guide](https://example.test/fix)"
    result, images = sanitize_inline_images("data:image/png;base64,iVBORw0KGgo=")
    assert result == "[IMAGE_0]"
    assert len(images) == 1


def test_search_output_contract_with_mocked_backends(monkeypatch):
    import json
    from android_dri_mcp_server import search_tools
    monkeypatch.setattr(search_tools.clients, "embed_query", Mock(return_value=[1.0]))
    monkeypatch.setattr(search_tools, "_hybrid_search_tsg", Mock(return_value=[
        {"title": "Example", "content": "Guide", "score": 1.0},
    ]))
    result = json.loads(asyncio.run(search_tsgs("example")))
    assert result["tsg_results"][0]["title"] == "Example"
    result = json.loads(asyncio.run(batch_search('[{"type":"tsg","query":"example"}]')))
    assert result["searches"][0]["results"][0]["content"] == "Guide"
