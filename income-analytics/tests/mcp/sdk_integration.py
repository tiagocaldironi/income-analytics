"""Optional SDK integration suite: run explicitly with the MCP lock installed."""

import asyncio

import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from income_analytics.mcp.boundary import McpSettings
from income_analytics.mcp.composition import compose_mcp


def test_sdk_discovery_with_independent_http_client(mcp_fixture):
    settings, authority = mcp_fixture
    async def web_probe(request):
        return JSONResponse({"web": True})

    web = Starlette(routes=[Route("/web", web_probe)])
    assert compose_mcp(web, McpSettings()) is web
    with pytest.raises(RuntimeError, match="HUMAN_DECISION_REQUIRED"):
        compose_mcp(web, settings)
    app = compose_mcp(web, settings, authority)

    async def scenario():
        async with app.router.lifespan_context(app), httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app),
            headers={"Authorization": "Bearer alice"},
        ) as client:
            response = await client.get(settings.resource.replace("/mcp", "/web"))
            assert response.json() == {"web": True}
            async with streamable_http_client(settings.resource, http_client=client) as streams:
                async with ClientSession(*streams) as session:
                    initialized = await session.initialize()
                    assert initialized.server_info.name == "Income Analytics"
                    assert (await session.list_tools()).tools == []
                    assert (await session.list_resources()).resources == []

    asyncio.run(scenario())
