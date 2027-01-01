"""Server-side OAuth token and consent boundary for the MCP foundation."""

from __future__ import annotations

import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from income_analytics.application.auth_context import Principal, principal_context
from income_analytics.infrastructure.database import SessionFactory
from income_analytics.infrastructure.models import AuthIdentityRecord, UserRecord
from income_analytics.infrastructure.sqlite_repositories import SqlitePortfolioRepository

READ_SCOPE = "portfolio:read"


@dataclass(frozen=True, slots=True)
class AccessGrant:
    """Verified claims AND server-side consent from the configured authority.

    The identity binding may differ from the OAuth subject (e.g. Firebase).
    Neither the binding nor the granted portfolio comes from request arguments.
    """

    issuer: str
    subject: str
    audience: str
    expires_at: int
    scopes: frozenset[str]
    active: bool
    identity_issuer: str
    identity_subject: str
    portfolio_id: UUID


class GrantAuthority(Protocol):
    async def lookup(self, token: str) -> AccessGrant | None:
        """Validate an OAuth access token and current consent, without caching."""
        ...


@dataclass(frozen=True, slots=True)
class CallContext:
    principal: Principal
    portfolio_id: UUID


call_context: ContextVar[CallContext | None] = ContextVar("mcp_call_context", default=None)


def current_call() -> CallContext:
    context = call_context.get()
    if context is None:
        raise RuntimeError("MCP_CONTEXT_REQUIRED")
    return context


def valid_claims(grant: AccessGrant, issuer: str, audience: str) -> bool:
    return (
        grant.active is True
        and grant.issuer == issuer
        and grant.audience == audience
        and bool(grant.subject and grant.identity_issuer and grant.identity_subject)
        and type(grant.expires_at) is int
        and grant.expires_at > time.time()
        and isinstance(grant.portfolio_id, UUID)
    )


def resolve_local_grant(grant: AccessGrant) -> CallContext | None:
    """Map an authoritative identity to an existing active user and owned portfolio."""
    with SessionFactory() as db:
        identity = db.query(AuthIdentityRecord).filter_by(
            issuer=grant.identity_issuer, subject=grant.identity_subject
        ).one_or_none()
        if identity is None:
            return None
        user = db.get(UserRecord, identity.user_id)
        if user is None or user.status != "ACTIVE":
            return None
        user_id = UUID(user.id)
    principal = Principal(user_id, grant.identity_subject)
    token = principal_context.set(principal)
    try:
        portfolio = SqlitePortfolioRepository().get_owned(grant.portfolio_id, user_id)
    finally:
        principal_context.reset(token)
    if portfolio is None or portfolio.status != "ACTIVE":
        return None
    return CallContext(principal, grant.portfolio_id)
