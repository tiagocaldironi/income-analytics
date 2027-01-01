"""Explicit composition of the optional MCP SDK and the existing web app."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from importlib import import_module
from typing import Protocol, cast
from urllib.parse import urlsplit

from starlette.applications import Starlette
from starlette.routing import Mount, Route

from income_analytics.mcp.authorization import GrantAuthority
from income_analytics.mcp.boundary import MCP_PATH, METADATA_PATH, McpBoundary, McpSettings
from income_analytics.mcp.tool_registration import (
    ToolRegistrar,
    portfolio_tool_guard,
    register_portfolio_tools,
)

SDK_VERSION = "2.4.1"


class _McpServer(ToolRegistrar, Protocol):
    def streamable_http_app(
        self,
        *,
        stateless_http: bool,
        json_response: bool,
        max_request_body_size: int,
        transport_security: object,
    ) -> Starlette: ...


def settings_from_environment() -> McpSettings:
    enabled = os.getenv("INCOME_MCP_ENABLED", "0")
    if enabled not in {"0", "1"}:
        raise ValueError("MCP_FEATURE_FLAG_INVALID")
    return McpSettings(
        enabled=enabled == "1",
        issuer=os.getenv("INCOME_MCP_ISSUER", ""),
        resource=os.getenv("INCOME_MCP_RESOURCE", ""),
        allowed_origins=tuple(filter(None, os.getenv("INCOME_MCP_ORIGINS", "").split(","))),
    )


def sdk_app(settings: McpSettings) -> Starlette:
    """Lazy-load the optional, independently locked SDK only after configuration."""
    from importlib.metadata import version

    if version("mcp") != SDK_VERSION:
        raise RuntimeError("MCP_SDK_VERSION_UNREVIEWED")
    module = import_module("mcp.server")
    security_module = import_module("mcp.server.transport_security")
    server_factory = cast(Callable[..., _McpServer], module.MCPServer)
    security_factory = cast(Callable[..., object], security_module.TransportSecuritySettings)
    server = server_factory(
        name="Income Analytics",
        version="0.1.0",
        log_level="ERROR",
        extensions=[portfolio_tool_guard()],
    )
    register_portfolio_tools(server)
    security = security_factory(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[urlsplit(settings.resource).netloc],
        allowed_origins=list(settings.allowed_origins),
    )
    return server.streamable_http_app(
        stateless_http=True,
        json_response=True,
        transport_security=security,
        max_request_body_size=McpBoundary.max_body,
    )


def compose_mcp(
    web: Starlette, settings: McpSettings, authority: GrantAuthority | None = None
) -> Starlette:
    """Preserve all web routes/middleware and isolate only the exact MCP paths.

    The default application is returned unchanged. An enabled composition
    requires a trusted OAuth/consent authority supplied by server startup.
    """
    if not settings.enabled:
        return web
    if authority is None:
        raise RuntimeError("HUMAN_DECISION_REQUIRED: MCP_OAUTH_CONSENT_AUTHORITY")
    sdk = sdk_app(settings)
    boundary = McpBoundary(sdk, settings, authority)

    @asynccontextmanager
    async def lifespan(_: Starlette) -> AsyncIterator[None]:
        async with web.router.lifespan_context(web), sdk.router.lifespan_context(sdk):
            yield

    application = Starlette(
        routes=[
            Route(MCP_PATH, boundary),
            Route(METADATA_PATH, boundary),
            Mount("/", app=web),
        ],
        lifespan=lifespan,
    )
    application.router.redirect_slashes = False
    return application
