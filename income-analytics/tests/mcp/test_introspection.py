import asyncio
from urllib.parse import parse_qs

import httpx
import pytest

from income_analytics.mcp.asgi import create_app
from income_analytics.mcp.boundary import McpBoundary
from income_analytics.mcp.introspection import IntrospectionAuthority, IntrospectionSettings
from tests.mcp.test_boundary import probe


def test_introspection_checks_current_consent_and_local_ownership(mcp_fixture):
    settings, fixture_authority = mcp_fixture
    alice = fixture_authority.grants["alice"]
    payload = {
        "active": True, "consent_active": True, "iss": alice.issuer,
        "sub": alice.subject, "aud": [alice.audience], "exp": alice.expires_at,
        "scope": "portfolio:read", "token_type": "Bearer",
        "identity_issuer": alice.identity_issuer, "identity_subject": alice.identity_subject,
        "portfolio_id": str(alice.portfolio_id),
    }
    calls = []
    status = 200

    def respond(request):
        calls.append(request)
        assert request.url == "https://authorization.example.test/introspect"
        assert request.headers["authorization"] == "Basic Y2xpZW50OnNlY3JldA=="
        assert parse_qs(request.content.decode()) == {
            "token": ["opaque-token"],
        }
        return httpx.Response(status, json=payload, headers={"Location": "https://other.test"})

    authority = IntrospectionAuthority(
        IntrospectionSettings("https://authorization.example.test/introspect", "client", "secret"),
        transport=httpx.MockTransport(respond),
    )
    app = McpBoundary(probe, settings, authority)

    async def scenario():
        nonlocal status
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app), base_url=settings.resource,
            headers={"Authorization": "Bearer opaque-token"},
        ) as client:
            async def call():
                return await client.post("https://mcp.example.test/mcp", json={})

            assert (await call()).status_code == 200
            for key, value, expected in (
                ("active", False, 401), ("consent_active", False, 401),
                ("iss", "https://other.test", 401), ("aud", ["other"], 401),
                ("aud", [alice.audience, "other"], 401), ("exp", 0, 401),
                ("scope", "", 403), ("token_type", 12, 401),
                ("portfolio_id", str(fixture_authority.grants["bob"].portfolio_id), 403),
            ):
                previous = payload[key]
                payload[key] = value
                assert (await call()).status_code == expected
                payload[key] = previous
            status = 302
            assert (await call()).status_code == 401
            status = 503
            assert (await call()).status_code == 401
            assert len(calls) == 12

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "endpoint", ["http://example.test", "https://user@example.test", "https://example.test?token=1"]
)
def test_introspection_rejects_unsafe_configuration(endpoint):
    with pytest.raises(ValueError, match="MCP_INTROSPECTION_CONFIGURATION_REQUIRED"):
        IntrospectionSettings(endpoint, "client", "secret")


def test_entrypoint_disabled_and_incomplete_configuration(monkeypatch):
    from income_analytics.main import app

    monkeypatch.setenv("INCOME_MCP_ENABLED", "0")
    assert create_app() is app
    monkeypatch.setenv("INCOME_MCP_ENABLED", "1")
    monkeypatch.setenv("INCOME_MCP_ISSUER", "https://authorization.example.test")
    monkeypatch.setenv("INCOME_MCP_RESOURCE", "https://mcp.example.test/mcp")
    monkeypatch.delenv("INCOME_MCP_INTROSPECTION_CLIENT_SECRET", raising=False)
    with pytest.raises(ValueError, match="MCP_INTROSPECTION_CONFIGURATION_REQUIRED"):
        create_app()