# Copyright (c) Microsoft Corporation. All rights reserved.
# Licensed under the MIT License.
"""Offline authentication and request-isolation regression tests."""

import asyncio
from unittest.mock import Mock

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from android_dri_mcp_server import auth
from android_dri_mcp_server.user_context import get_user_context


def test_missing_audience_fails_closed(monkeypatch):
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.delenv("AUTH_CLIENT_ID", raising=False)
    with pytest.raises(ValueError, match="AUTH_CLIENT_ID"):
        auth.build_auth_middleware_args()


def test_group_membership_is_enforced(monkeypatch):
    validator = Mock()
    validator.validate.return_value = {"groups": ["another-group"]}
    monkeypatch.setattr(auth, "_get_validator", Mock(return_value=validator))
    with pytest.raises(auth.AuthError, match="group"):
        auth.validate_token("Bearer test", "tenant", "audience", None,
                            allowed_group_ids={"required-group"})
    validator.validate.return_value = {"groups": "required-group"}
    assert auth.validate_token("Bearer test", "tenant", "audience", None,
                               allowed_group_ids={"required-group"})


def test_identity_does_not_leak_between_requests(monkeypatch):
    validator = Mock()
    validator.validate.return_value = {
        "preferred_username": "user@example.test", "roles": "Reader",
    }
    monkeypatch.setattr(auth, "_get_validator", Mock(return_value=validator))

    async def endpoint(request):
        context = get_user_context()
        return JSONResponse({"has_context": context is not None})

    app = Starlette(routes=[Route("/mcp", endpoint), Route("/health", endpoint)])
    app.add_middleware(auth.EntraAuthMiddleware, tenant_id="tenant",
                       client_id="audience", required_roles={"Reader"})

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url="https://testserver") as client:
            response = await client.get("/mcp")
            assert response.status_code == 401
            assert "resource_metadata" in response.headers["www-authenticate"]
            response = await client.get("/mcp", headers={"Authorization": "Bearer test"})
            assert response.status_code == 200
            assert response.json() == {"has_context": True}
            assert get_user_context() is None
            response = await client.get("/health")
            assert response.json() == {"has_context": False}

    asyncio.run(exercise())


@pytest.mark.parametrize("transport", ["sse", "unexpected"])
def test_unsupported_transports_fail_before_network(monkeypatch, transport):
    from android_dri_mcp_server import server
    monkeypatch.setenv("MCP_TRANSPORT", transport)
    warm_up = Mock()
    monkeypatch.setattr(server.icm_client, "warm_up", warm_up)
    monkeypatch.setattr(server.mcp, "run", Mock(side_effect=AssertionError("unexpected server start")))
    with pytest.raises(ValueError, match="transport"):
        server.main()
    warm_up.assert_not_called()


def test_hosted_transport_requires_auth_and_access_policy(monkeypatch):
    from android_dri_mcp_server import server
    monkeypatch.setenv("MCP_TRANSPORT", "streamable-http")
    monkeypatch.setenv("AUTH_ENABLED", "false")
    warm_up = Mock()
    monkeypatch.setattr(server.icm_client, "warm_up", warm_up)
    monkeypatch.setattr(server.mcp, "run", Mock(side_effect=AssertionError("unexpected server start")))
    with pytest.raises(ValueError, match="AUTH_ENABLED"):
        server.main()
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_CLIENT_ID", "audience")
    monkeypatch.delenv("AUTH_ALLOWED_GROUP_IDS", raising=False)
    monkeypatch.delenv("AUTH_REQUIRED_ROLES", raising=False)
    with pytest.raises(ValueError, match="AUTH_REQUIRED_ROLES"):
        server.main()
    warm_up.assert_not_called()


def test_stateless_mcp_tools_use_the_current_callers_identity(monkeypatch):
    from android_dri_mcp_server import search_tools, server

    validator = Mock()
    validator.validate.side_effect = lambda header, *_: {
        "preferred_username": header.split()[-1], "roles": "Reader",
    }
    monkeypatch.setattr(auth, "_get_validator", Mock(return_value=validator))
    monkeypatch.setattr(search_tools, "_fetch_live_incident", lambda _: {
        "caller": get_user_context().email,
    })
    app = server.mcp.streamable_http_app()
    app.add_middleware(auth.EntraAuthMiddleware, tenant_id="tenant",
                       client_id="audience", required_roles={"Reader"})

    async def exercise():
        async with server.mcp.session_manager.run():
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="https://testserver") as client:
                for user in ("first@example.test", "second@example.test"):
                    response = await client.post("/mcp", headers={
                        "Authorization": f"Bearer {user}",
                        "Accept": "application/json, text/event-stream",
                    }, json={
                        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "get_incident", "arguments": {"incident_id": "123"}},
                    })
                    assert response.status_code == 200
                    assert "mcp-session-id" not in response.headers
                    import json
                    messages = [json.loads(line[6:]) for line in response.text.splitlines()
                                if line.startswith("data: ")]
                    result = messages[0]["result"]
                    assert not result.get("isError", False)
                    assert json.loads(result["content"][0]["text"]) == {"caller": user}
                    assert get_user_context() is None

    asyncio.run(exercise())


def test_tool_listing_marks_discussion_updates_as_mutations():
    from android_dri_mcp_server import server
    tools = {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}
    assert set(tools) == {"get_incident", "search_tsgs", "batch_search", "post_icm_discussion"}
    assert tools["get_incident"].annotations.readOnlyHint is True
    write = tools["post_icm_discussion"].annotations
    assert write.readOnlyHint is False
    assert write.destructiveHint is True
    assert write.idempotentHint is False
