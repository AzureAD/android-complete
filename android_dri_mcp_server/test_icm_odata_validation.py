# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.
"""Offline checks for IcM client input validation and error handling."""

import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from android_dri_mcp_server import search_tools
from android_dri_mcp_server.icm_odata import IcmODataClient, is_valid_incident_id

INCIDENT_ID = "123456789"
INVALID_IDS = ["", " 123", "123 ", "12a", "1/2", "123)", "123\n", "\u0661\u0662", None, 123]


@pytest.mark.parametrize("incident_id", INVALID_IDS)
def test_invalid_incident_ids_are_rejected(incident_id):
    assert not is_valid_incident_id(incident_id)


def test_numeric_incident_id_is_accepted():
    assert is_valid_incident_id(INCIDENT_ID)


@pytest.mark.parametrize("incident_id", ["12a", "123)"])
def test_client_makes_no_request_for_invalid_id(incident_id):
    client = IcmODataClient()
    with patch.object(client, "_patch") as patch_call, patch.object(client, "_request") as get_call:
        result = client.post_discussion_entry(incident_id, "note")
        assert client.get_incident(incident_id) is None
        assert client.get_incident_discussion(incident_id) is None
        assert client.get_incident_rca(incident_id) is None
    assert result["success"] is False
    patch_call.assert_not_called()
    get_call.assert_not_called()


def test_client_posts_for_numeric_id():
    client = IcmODataClient()
    with patch.object(client, "_patch", return_value=Mock(status_code=204)) as patch_call:
        result = client.post_discussion_entry(INCIDENT_ID, "note")
    assert result["success"] is True
    assert patch_call.call_args.args[0].endswith(f"/incidents({INCIDENT_ID})")


def test_backend_error_body_is_not_returned():
    client = IcmODataClient()
    with patch.object(client, "_patch", return_value=Mock(status_code=500, text="backend detail")):
        result = client.post_discussion_entry(INCIDENT_ID, "note")
    assert result == {"success": False, "error": "IcM request failed (HTTP 500)"}


def test_exception_detail_is_not_returned():
    client = IcmODataClient()
    with patch.object(client, "_patch", side_effect=RuntimeError("backend detail")):
        result = client.post_discussion_entry(INCIDENT_ID, "note")
    assert result == {"success": False, "error": "IcM request failed"}


def test_post_discussion_logs_requesting_user(caplog):
    user = SimpleNamespace(email="user@example.com", kusto_token="token")
    with patch.object(search_tools, "check_incident_access", return_value=True), \
            patch.object(search_tools, "get_user_context", return_value=user), \
            patch.object(search_tools, "icm_client") as icm, \
            caplog.at_level(logging.INFO, logger=search_tools.logger.name):
        icm.post_discussion_entry.return_value = {"success": True}
        asyncio.run(search_tools.post_icm_discussion(INCIDENT_ID, "note"))
    assert any("user@example.com" in r.getMessage() and INCIDENT_ID in r.getMessage() for r in caplog.records)
    assert not any("token" in r.getMessage() for r in caplog.records if "user@example.com" in r.getMessage())