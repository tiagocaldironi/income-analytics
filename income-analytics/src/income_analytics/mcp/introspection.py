"""RFC 7662 resource-server adapter for a trusted OAuth consent authority."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from urllib.parse import quote_plus, urlsplit
from uuid import UUID

import httpx

from income_analytics.mcp.authorization import AccessGrant


@dataclass(frozen=True, slots=True)
class IntrospectionSettings:
    endpoint: str
    client_id: str
    client_secret: str = field(repr=False)

    def __post_init__(self) -> None:
        url = urlsplit(self.endpoint)
        if (
            url.scheme != "https" or not url.hostname or url.username or url.password
            or url.query or url.fragment or not self.client_id or not self.client_secret
        ):
            raise ValueError("MCP_INTROSPECTION_CONFIGURATION_REQUIRED")

    @classmethod
    def from_environment(cls) -> IntrospectionSettings:
        return cls(
            endpoint=os.getenv("INCOME_MCP_INTROSPECTION_ENDPOINT", ""),
            client_id=os.getenv("INCOME_MCP_INTROSPECTION_CLIENT_ID", ""),
            client_secret=os.getenv("INCOME_MCP_INTROSPECTION_CLIENT_SECRET", ""),
        )


def parse_grant(payload: object) -> AccessGrant | None:
    if not isinstance(payload, dict) or payload.get("active") is not True:
        return None
    if payload.get("consent_active") is not True:
        return None
    issuer = payload.get("iss")
    subject = payload.get("sub")
    audience = payload.get("aud")
    expiry = payload.get("exp")
    scope = payload.get("scope")
    identity_issuer = payload.get("identity_issuer")
    identity_subject = payload.get("identity_subject")
    portfolio = payload.get("portfolio_id")
    if isinstance(audience, list) and len(audience) == 1:
        audience = audience[0]
    token_type = payload.get("token_type", "Bearer")
    if not (
        isinstance(issuer, str) and isinstance(subject, str)
        and isinstance(audience, str) and type(expiry) is int
        and isinstance(scope, str) and isinstance(identity_issuer, str)
        and isinstance(identity_subject, str) and isinstance(portfolio, str)
        and isinstance(token_type, str) and token_type.lower() == "bearer"
    ):
        return None
    try:
        portfolio_id = UUID(portfolio)
    except ValueError:
        return None
    return AccessGrant(
        issuer=issuer, subject=subject, audience=audience, expires_at=expiry,
        scopes=frozenset(scope.split()), active=True, identity_issuer=identity_issuer,
        identity_subject=identity_subject, portfolio_id=portfolio_id,
    )


class IntrospectionAuthority:
    """Query a configured HTTPS endpoint without redirects, caching or ambient proxies."""

    def __init__(
        self, settings: IntrospectionSettings, *, transport: httpx.AsyncBaseTransport | None = None
    ) -> None:
        self.settings = settings
        self.transport = transport

    async def lookup(self, token: str) -> AccessGrant | None:
        credentials = (quote_plus(self.settings.client_id), quote_plus(self.settings.client_secret))
        try:
            async with httpx.AsyncClient(
                auth=credentials, timeout=5.0, follow_redirects=False, trust_env=False,
                transport=self.transport,
            ) as client:
                async with client.stream(
                    "POST", self.settings.endpoint,
                    data={"token": token},
                    headers={"Accept": "application/json", "Accept-Encoding": "identity"},
                ) as response:
                    if (
                        response.status_code != 200
                        or response.headers.get("Content-Encoding", "identity") != "identity"
                    ):
                        return None
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > 32 * 1024:
                            return None
                        body.extend(chunk)
            return parse_grant(json.loads(body))
        except (httpx.HTTPError, ValueError, UnicodeError):
            return None
