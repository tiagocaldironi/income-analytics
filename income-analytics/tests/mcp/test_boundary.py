import asyncio
from dataclasses import replace
from time import time

import httpx
import pytest
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from income_analytics.application.auth_context import current_principal
from income_analytics.application.portfolio_context import MAIN_PORTFOLIO_ID, current_portfolio_id
from income_analytics.mcp.authorization import current_call
from income_analytics.mcp.boundary import McpBoundary


async def probe(scope: Scope, receive: Receive, send: Send) -> None:
    context = current_call()
    await asyncio.sleep(0.01)
    request = Request(scope, receive)
    assert not request.headers.get("authorization")
    assert current_call() == context
    assert current_principal() == context.principal
    assert current_portfolio_id() == context.portfolio_id
    await JSONResponse({"portfolio": str(context.portfolio_id)})(scope, receive, send)


def test_authorization_revocation_and_isolation(mcp_fixture):
    settings, authority = mcp_fixture
    app = McpBoundary(probe, settings, authority)

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://mcp.example.test"
        ) as client:
            async def call(token=None, **headers):
                if token:
                    headers["Authorization"] = f"Bearer {token}"
                return await client.post("/mcp", headers=headers, json={})

            assert (await call()).status_code == 401
            assert (await call("unknown")).status_code == 401
            assert (await call("alice", Cookie="session=anything")).status_code == 401
            assert (await call("alice", Origin="https://untrusted.example")).status_code == 403
            assert (await call("alice", Host="wrong.example")).status_code == 403
            assert (await call("alice", **{"X-Portfolio-Id":
                str(authority.grants["bob"].portfolio_id)})).status_code == 403
            alice = authority.grants["alice"]
            invalid = {
                "expired": replace(alice, expires_at=int(time()) - 1),
                "issuer": replace(alice, issuer="https://other.example"),
                "audience": replace(alice, audience="https://other.example/mcp"),
                "scope": replace(alice, scopes=frozenset()),
                "cross_tenant": replace(alice, portfolio_id=authority.grants["bob"].portfolio_id),
                "no_identity": replace(alice, identity_subject="unknown"),
                "main": replace(alice, portfolio_id=MAIN_PORTFOLIO_ID),
            }
            authority.grants.update(invalid)
            for name in ("expired", "issuer", "audience"):
                assert (await call(name)).status_code == 401
            for name in ("scope", "cross_tenant", "no_identity", "main"):
                assert (await call(name)).status_code == 403
            results = await asyncio.gather(call("alice"), call("bob"))
            for response, subject in zip(results, ("alice", "bob"), strict=True):
                assert response.status_code == 200
                assert response.json() == {"portfolio": str(authority.grants[subject].portfolio_id)}
            authority.grants["alice"] = replace(alice, active=False)
            assert (await call("alice")).status_code == 401
            assert (await call("bob")).status_code == 200
            assert current_principal() is None
            with pytest.raises(RuntimeError, match="MCP_CONTEXT_REQUIRED"):
                current_call()

    asyncio.run(scenario())


def test_metadata_limits_and_tls(mcp_fixture):
    settings, authority = mcp_fixture
    app = McpBoundary(probe, settings, authority)

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://mcp.example.test"
        ) as client:
            response = await client.get("/.well-known/oauth-protected-resource/mcp")
            assert response.status_code == 200
            assert response.json()["resource"] == settings.resource
            assert response.json()["authorization_servers"] == [settings.issuer]
            response = await client.post("/mcp")
            assert "resource_metadata=" in response.headers["www-authenticate"]
            response = await client.post("/mcp", content=b"x" * (app.max_body + 1),
                                         headers={"Authorization": "Bearer alice"})
            assert response.status_code == 413
            assert (await client.get("/mcp")).status_code == 405
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://mcp.example.test"
        ) as client:
            assert (await client.post("/mcp")).status_code == 403

    asyncio.run(scenario())


def test_timeout(mcp_fixture, monkeypatch):
    settings, authority = mcp_fixture

    async def slow(token):
        await asyncio.sleep(1)
        return None

    monkeypatch.setattr(authority, "lookup", slow)
    app = McpBoundary(probe, settings, authority)
    app.timeout_seconds = 0.01

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://mcp.example.test"
        ) as client:
            response = await client.post("/mcp", headers={"Authorization": "Bearer alice"})
            assert response.status_code == 504

    asyncio.run(scenario())


def test_authorized_rate_limit_is_enforced(mcp_fixture):
    settings, authority = mcp_fixture
    app = McpBoundary(probe, settings, authority)

    async def scenario():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="https://mcp.example.test"
        ) as client:
            for _ in range(30):
                response = await client.post("/mcp", headers={"Authorization": "Bearer alice"})
                assert response.status_code == 200
            response = await client.post("/mcp", headers={"Authorization": "Bearer alice"})
            assert response.status_code == 429
            assert response.headers["retry-after"] == "60"
            response = await client.post("/mcp", headers={"Authorization": "Bearer bob"})
            assert response.status_code == 200

    asyncio.run(scenario())
