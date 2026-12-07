# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.
"""Offline tool-boundary and restricted-incident regression tests."""

import asyncio
import json
from unittest.mock import Mock

import pytest

from android_dri_mcp_server import restricted_cri_checker as access
from android_dri_mcp_server import search_tools as tools
from android_dri_mcp_server.icm_odata import _format_live_incident


@pytest.fixture(autouse=True)
def isolate_search_backends(monkeypatch):
    monkeypatch.setattr(tools.clients, "embed_query", Mock(return_value=[1.0]))
    monkeypatch.setattr(tools.clients, "get_search_client", Mock())
    monkeypatch.setattr(tools, "_hybrid_search_tsg", Mock(return_value=[]))
    monkeypatch.setattr(tools, "_hybrid_search_icm", Mock(return_value=[]))


@pytest.mark.parametrize("incident_id", ["", "0", "-1", "1') or true", "１２３", "9" * 30])
def test_invalid_incident_ids_are_rejected(incident_id):
    with pytest.raises(ValueError, match="incident_id"):
        access.validate_incident_id(incident_id)


def test_restricted_incidents_fail_closed_without_delegation():
    assert not access.check_incident_access("10000000000001", None, None)
    assert access.check_incident_access("123", None, None)


def test_failed_restriction_lookup_denies_access(monkeypatch):
    monkeypatch.setattr(access, "_build_kusto_client",
                        Mock(side_effect=RuntimeError("unavailable")))
    assert not access.check_incident_access(
        "10000000000001", "user@example.test", "test-token")


def test_missing_restriction_record_is_not_treated_as_unrestricted(monkeypatch):
    client = Mock()
    client.execute.return_value.primary_results = [Mock(rows_count=0)]
    monkeypatch.setattr(access, "_build_kusto_client", Mock(return_value=client))
    assert access.is_restricted("10000000000001", "test-token")


@pytest.mark.parametrize("operation", ["get", "context", "post"])
def test_all_direct_incident_paths_check_access(monkeypatch, operation):
    live = Mock(return_value={"title": "must not be read"})
    post = Mock()
    monkeypatch.setattr(tools, "_fetch_live_incident", live)
    monkeypatch.setattr(tools.icm_client, "post_discussion_entry", post)
    monkeypatch.setattr(tools, "check_incident_access", Mock(return_value=False))
    if operation == "get":
        call = tools.get_incident("10000000000001")
    elif operation == "context":
        call = tools.search_tsgs("test", incident_id="10000000000001")
    else:
        call = tools.post_icm_discussion("10000000000001", "test")
    result = json.loads(asyncio.run(call))
    assert "error" in result
    live.assert_not_called()
    post.assert_not_called()


def test_batch_filters_incidents_even_without_user_context(monkeypatch):
    monkeypatch.setattr(tools.clients, "embed_query", Mock(return_value=[1.0]))
    monkeypatch.setattr(tools, "_hybrid_search_icm", Mock(return_value=[
        {"ticket_id": "10000000000001", "summary": "restricted"},
        {"ticket_id": "123", "summary": "allowed"},
    ]))
    monkeypatch.setattr(tools, "get_user_context", Mock(return_value=None))
    check = Mock(side_effect=lambda incident_id, *args: incident_id == "123")
    monkeypatch.setattr(tools, "check_incident_access", check)
    result = json.loads(asyncio.run(tools.batch_search(
        '[{"type":"icm","query":"test"}]')))
    assert [r["ticket_id"] for r in result["searches"][0]["results"]] == ["123"]
    assert check.call_count == 2


@pytest.mark.parametrize("specs", [
    "[1]", '[{"type":"unknown","query":"test"}]',
    '[{"type":"tsg","query":123}]', '[{"query":""}]', "[]", "not-json",
])
def test_invalid_batch_input_is_reported_without_network(monkeypatch, specs):
    embed = Mock()
    monkeypatch.setattr(tools.clients, "embed_query", embed)
    result = json.loads(asyncio.run(tools.batch_search(specs)))
    assert "error" in result
    embed.assert_not_called()


@pytest.mark.parametrize("limit", [0, -1, 21])
def test_search_limits_are_enforced(monkeypatch, limit):
    embed = Mock()
    monkeypatch.setattr(tools.clients, "embed_query", embed)
    result = json.loads(asyncio.run(tools.search_tsgs("test", max_results=limit)))
    assert "error" in result
    embed.assert_not_called()


def test_discussion_overflow_is_rejected_not_silently_truncated(monkeypatch):
    post = Mock()
    monkeypatch.setattr(tools.icm_client, "post_discussion_entry", post)
    result = json.loads(asyncio.run(tools.post_icm_discussion("123", "x" * 8001)))
    assert "error" in result
    post.assert_not_called()


def test_live_summary_is_sanitized_and_preserved():
    result = _format_live_incident({
        "incident": {"Id": 123, "Summary": "<p>Example <b>summary</b></p>"},
    })
    assert result["summary"] == "Example summary"
