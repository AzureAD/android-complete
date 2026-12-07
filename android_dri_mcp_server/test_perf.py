# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.
"""Offline embedding-cache regressions."""

from types import SimpleNamespace
from unittest.mock import Mock

from android_dri_mcp_server.client import SearchClients


def test_queries_with_the_same_prefix_have_distinct_embeddings(monkeypatch):
    clients = SearchClients()
    api = Mock()
    api.embeddings.create.side_effect = [
        SimpleNamespace(data=[SimpleNamespace(embedding=[1.0])]),
        SimpleNamespace(data=[SimpleNamespace(embedding=[2.0])]),
    ]
    monkeypatch.setattr(clients, "get_openai_client", Mock(return_value=api))
    first, second = "x" * 500 + "first", "x" * 500 + "second"
    assert clients.embed_query(first) == [1.0]
    assert clients.embed_query(second) == [2.0]
    assert clients.embed_query(first) == [1.0]
    assert api.embeddings.create.call_count == 2
