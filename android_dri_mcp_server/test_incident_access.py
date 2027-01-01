# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.
"""Offline checks that incident-scoped tools apply the per-incident access check."""

import asyncio
import json
from unittest.mock import Mock, patch

from android_dri_mcp_server import search_tools

INCIDENT_ID = "123456789"


def _run(coro):
    return json.loads(asyncio.run(coro))


def test_search_tsgs_denied_incident_is_not_fetched():
    with patch.object(search_tools, "check_incident_access", return_value=False), \
            patch.object(search_tools, "get_user_context", return_value=None), \
            patch.object(search_tools, "_fetch_live_incident") as fetch, \
            patch.object(search_tools, "clients") as clients:
        response = _run(search_tools.search_tsgs("q", incident_id=INCIDENT_ID))
    assert "Access denied" in response["error"]
    fetch.assert_not_called()
    clients.embed_query.assert_not_called()


def test_search_tsgs_allowed_incident_is_fetched():
    with patch.object(search_tools, "check_incident_access", return_value=True) as access, \
            patch.object(search_tools, "get_user_context", return_value=None), \
            patch.object(search_tools, "_fetch_live_incident", return_value={"title": "t"}) as fetch, \
            patch.object(search_tools, "_build_query_from_incident", return_value=""), \
            patch.object(search_tools, "clients", Mock(embed_query=Mock(return_value=[1.0]))), \
            patch.object(search_tools, "_hybrid_search_tsg", return_value=[]):
        response = _run(search_tools.search_tsgs("q", incident_id=INCIDENT_ID))
    access.assert_called_once_with(INCIDENT_ID, None, None)
    fetch.assert_called_once_with(INCIDENT_ID)
    assert response["current_incident"] == {"title": "t"}


def test_search_tsgs_without_incident_skips_access_check():
    with patch.object(search_tools, "check_incident_access") as access, \
            patch.object(search_tools, "clients", Mock(embed_query=Mock(return_value=[1.0]))), \
            patch.object(search_tools, "_hybrid_search_tsg", return_value=[]):
        response = _run(search_tools.search_tsgs("q"))
    access.assert_not_called()
    assert response["tsg_results"] == []


def test_post_discussion_denied_incident_is_not_posted():
    with patch.object(search_tools, "check_incident_access", return_value=False), \
            patch.object(search_tools, "get_user_context", return_value=None), \
            patch.object(search_tools, "icm_client") as icm:
        response = _run(search_tools.post_icm_discussion(INCIDENT_ID, "note"))
    assert "Access denied" in response["error"]
    icm.post_discussion_entry.assert_not_called()


def test_post_discussion_allowed_incident_is_posted():
    with patch.object(search_tools, "check_incident_access", return_value=True), \
            patch.object(search_tools, "get_user_context", return_value=None), \
            patch.object(search_tools, "icm_client") as icm:
        icm.post_discussion_entry.return_value = {"ok": True}
        response = _run(search_tools.post_icm_discussion(INCIDENT_ID, "note"))
    icm.post_discussion_entry.assert_called_once_with(INCIDENT_ID, "note")
    assert response == {"ok": True}
