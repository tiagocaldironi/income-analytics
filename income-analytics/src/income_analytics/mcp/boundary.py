"""Exact-path ASGI authorization and bounded transport for MCP."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import HTTPException
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from income_analytics.application.auth_context import principal_context
from income_analytics.application.portfolio_context import (
    reset_active_portfolio_id,
    set_active_portfolio_id,
)
from income_analytics.infrastructure.auth_repository import rate_limit
from income_analytics.mcp.authorization import (
    READ_SCOPE,
    GrantAuthority,
    call_context,
    resolve_local_grant,
    valid_claims,
)

MCP_PATH = "/mcp"
METADATA_PATH = "/.well-known/oauth-protected-resource/mcp"
logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class McpSettings:
    enabled: bool = False
    issuer: str = ""
    resource: str = ""
    allowed_origins: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.enabled:
            return
        issuer, resource = urlsplit(self.issuer), urlsplit(self.resource)
        if any(
            url.scheme != "https" or not url.hostname or url.username or url.password
            or url.fragment or url.query
            for url in (issuer, resource)
        ) or resource.path != MCP_PATH:
            raise ValueError("MCP_HTTPS_CONFIGURATION_REQUIRED")
        for origin in self.allowed_origins:
            parsed = urlsplit(origin)
            if (
                parsed.scheme != "https" or not parsed.hostname or parsed.path
                or parsed.query or parsed.fragment or parsed.username or parsed.password
            ):
                raise ValueError("MCP_ORIGIN_INVALID")

    @property
    def metadata_url(self) -> str:
        url = urlsplit(self.resource)
        return f"{url.scheme}://{url.netloc}{METADATA_PATH}"


class McpBoundary:
    """Accept only bearer authorization at the two explicitly reserved paths."""

    max_body = 128 * 1024
    timeout_seconds = 15
    max_token = 8192

    def __init__(self, app: ASGIApp, settings: McpSettings, authority: GrantAuthority):
        self.app = app
        self.settings = settings
        self.authority = authority

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        if not self.settings.enabled:
            await JSONResponse({"error": "not_found"}, status_code=404)(scope, receive, send)
            return
        headers = Headers(scope=scope)
        started = False
        completed = False
        status = 500

        async def tracked_send(message: Message) -> None:
            nonlocal started, completed, status
            if message["type"] == "http.response.start":
                started = True
                status = message["status"]
            if message["type"] == "http.response.body" and not message.get("more_body"):
                completed = True
            await send(message)

        async def fail(code: int, reason: str) -> None:
            if started:
                if not completed:
                    await tracked_send({"type": "http.response.body", "body": b""})
                return
            response_headers = {"Cache-Control": "no-store"}
            if code in (401, 403):
                challenge = f'Bearer resource_metadata="{self.settings.metadata_url}"'
                if reason == "insufficient_scope":
                    challenge += f', error="insufficient_scope", scope="{READ_SCOPE}"'
                response_headers["WWW-Authenticate"] = challenge
            if code == 429:
                response_headers["Retry-After"] = "60"
            await JSONResponse(
                {"error": reason}, status_code=code, headers=response_headers
            )(scope, receive, tracked_send)

        try:
            async with asyncio.timeout(self.timeout_seconds):
                host = urlsplit(self.settings.resource).netloc
                origins = headers.getlist("origin")
                if (
                    scope.get("scheme") != "https"
                    or headers.getlist("host") != [host]
                    or len(origins) > 1
                    or (origins and origins[0] not in self.settings.allowed_origins)
                ):
                    await fail(403, "forbidden")
                    return
                path = scope.get("path")
                method = scope.get("method")
                if path not in {MCP_PATH, METADATA_PATH}:
                    await fail(404, "not_found")
                    return
                peer = scope.get("client")
                await run_in_threadpool(rate_limit, "mcp:ip:" + (peer[0] if peer else "unknown"),
                                        limit=60)
                if path == METADATA_PATH:
                    if method != "GET":
                        await fail(405, "method_not_allowed")
                        return
                    await JSONResponse(
                        {
                            "resource": self.settings.resource,
                            "authorization_servers": [self.settings.issuer],
                            "scopes_supported": [READ_SCOPE],
                            "bearer_methods_supported": ["header"],
                        },
                        headers={"Cache-Control": "no-store"},
                    )(scope, receive, tracked_send)
                    return
                if method != "POST":
                    await fail(405, "method_not_allowed")
                    return
                authorization = headers.getlist("authorization")
                if (
                    headers.getlist("cookie") or len(authorization) != 1
                    or scope.get("query_string")
                ):
                    await fail(401, "invalid_token")
                    return
                scheme, _, token = authorization[0].partition(" ")
                if (
                    scheme.lower() != "bearer" or not token or len(token) > self.max_token
                    or any(character.isspace() for character in token)
                ):
                    await fail(401, "invalid_token")
                    return
                grant = await self.authority.lookup(token)
                if grant is None or not valid_claims(
                    grant, self.settings.issuer, self.settings.resource
                ):
                    await fail(401, "invalid_token")
                    return
                if READ_SCOPE not in grant.scopes:
                    await fail(403, "insufficient_scope")
                    return
                selectors = headers.getlist("x-portfolio-id")
                if selectors and selectors != [str(grant.portfolio_id)]:
                    await fail(403, "forbidden")
                    return
                context = await run_in_threadpool(resolve_local_grant, grant)
                if context is None:
                    await fail(403, "forbidden")
                    return
                await run_in_threadpool(rate_limit, "mcp:user:" + str(context.principal.user_id),
                                        limit=30)
                body = bytearray()
                while True:
                    message = await receive()
                    if message["type"] != "http.request":
                        return
                    chunk = message.get("body", b"")
                    if len(body) + len(chunk) > self.max_body:
                        await fail(413, "request_too_large")
                        return
                    body.extend(chunk)
                    if not message.get("more_body", False):
                        break
                # Recheck expiry after reading a potentially slow request.
                if not valid_claims(grant, self.settings.issuer, self.settings.resource):
                    await fail(401, "invalid_token")
                    return

                pending = True

                async def replay() -> Message:
                    nonlocal pending
                    if pending:
                        pending = False
                        return {"type": "http.request", "body": bytes(body), "more_body": False}
                    return await receive()

                call_token = call_context.set(context)
                principal_token = principal_context.set(context.principal)
                portfolio_token = set_active_portfolio_id(context.portfolio_id)
                try:
                    inner_scope = dict(scope)
                    inner_scope["headers"] = [
                        (key, value) for key, value in scope.get("headers", [])
                        if key.lower() not in {b"authorization", b"cookie", b"x-portfolio-id"}
                    ]
                    await self.app(inner_scope, replay, tracked_send)
                finally:
                    reset_active_portfolio_id(portfolio_token)
                    principal_context.reset(principal_token)
                    call_context.reset(call_token)
        except TimeoutError:
            await fail(504, "request_timeout")
        except HTTPException as error:
            await fail(429 if error.status_code == 429 else 403, "request_denied")
        except Exception:
            await fail(503, "unavailable")
        finally:
            # No token, identity, selector, query, body, or exception payload.
            logger.info("mcp_request status=%d", status)
