"""Optional SDK integration suite: run explicitly with the MCP lock installed."""

import asyncio
from dataclasses import replace

import httpx2
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route

from income_analytics.mcp.boundary import McpSettings
from income_analytics.mcp.composition import compose_mcp
from tests.mcp.test_portfolio_tools import seed_portfolio


def test_sdk_discovery_with_independent_http_client(mcp_fixture):
    settings, authority = mcp_fixture
    alice, bob = authority.grants["alice"], authority.grants["bob"]
    start, today = seed_portfolio(alice)

    async def web_probe(request):
        return JSONResponse({"web": True})

    web = Starlette(routes=[Route("/web", web_probe)])
    assert compose_mcp(web, McpSettings()) is web
    with pytest.raises(RuntimeError, match="HUMAN_DECISION_REQUIRED"):
        compose_mcp(web, settings)
    app = compose_mcp(web, settings, authority)

    async def scenario():
        async with (
            app.router.lifespan_context(app),
            httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app),
                headers={"Authorization": "Bearer alice"},
            ) as client,
        ):
            response = await client.get(settings.resource.replace("/mcp", "/web"))
            assert response.json() == {"web": True}
            async with streamable_http_client(settings.resource, http_client=client) as streams:
                async with ClientSession(*streams) as session:
                    initialized = await session.initialize()
                    assert initialized.server_info.name == "Income Analytics"
                    tools = (await session.list_tools()).tools
                    assert {tool.name for tool in tools} == {
                        "get_portfolio_summary",
                        "get_positions",
                        "get_allocation",
                        "get_dividends",
                    }
                    assert all(tool.annotations.read_only_hint for tool in tools)
                    assert (await session.list_resources()).resources == []
                    selector = {"portfolio_id": str(alice.portfolio_id)}
                    calls = {
                        "get_portfolio_summary": selector,
                        "get_positions": {**selector, "limit": 2},
                        "get_allocation": selector,
                        "get_dividends": {
                            **selector,
                            "start_date": str(start),
                            "end_date": str(today),
                        },
                    }
                    for name, args in calls.items():
                        result = await session.call_tool(name, args)
                        assert not result.is_error, result.content
                        assert result.structured_content["version"] == "1.0"
                    result = await session.call_tool("get_positions", selector)
                    assert result.structured_content["total"] == 12
                    assert isinstance(result.structured_content["positions"][0]["quantity"], str)
                    assert (
                        await session.call_tool(
                            "get_positions",
                            {
                                "portfolio_id": str(bob.portfolio_id),
                            },
                        )
                    ).is_error
                    assert (
                        await session.call_tool(
                            "get_positions",
                            {
                                **selector,
                                "user_id": "UNTRUSTED_ID",
                            },
                        )
                    ).is_error
                    assert (
                        await session.call_tool(
                            "get_positions",
                            {
                                **selector,
                                "limit": 101,
                            },
                        )
                    ).is_error
                    assert (
                        await session.call_tool(
                            "get_positions",
                            {
                                **selector,
                                "ticker": "../private",
                            },
                        )
                    ).is_error
                    assert (
                        await session.call_tool(
                            "get_dividends",
                            {
                                **selector,
                                "start_date": "1900-01-01",
                                "end_date": str(today),
                            },
                        )
                    ).is_error

            async def positions_for(subject, portfolio_id):
                async with httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app),
                    headers={"Authorization": f"Bearer {subject}"},
                ) as peer:
                    async with streamable_http_client(
                        settings.resource, http_client=peer
                    ) as streams:
                        async with ClientSession(*streams) as connected:
                            await connected.initialize()
                            result = await connected.call_tool(
                                "get_positions",
                                {
                                    "portfolio_id": str(portfolio_id),
                                },
                            )
                            assert not result.is_error
                            return result.structured_content["total"]

            assert await asyncio.gather(
                positions_for("alice", alice.portfolio_id),
                positions_for("bob", bob.portfolio_id),
            ) == [12, 0]
            authority.grants["alice"] = replace(alice, active=False)
            denied = await client.post(
                settings.resource,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "get_positions",
                        "arguments": {"portfolio_id": str(alice.portfolio_id)},
                    },
                },
            )
            assert denied.status_code == 401

    asyncio.run(scenario())
