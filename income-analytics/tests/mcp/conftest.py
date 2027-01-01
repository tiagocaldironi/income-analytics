"""Isolated MCP authorization fixtures using the existing SQLite schema."""

from datetime import UTC, datetime
from time import time
from uuid import uuid4

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from income_analytics.infrastructure import auth_repository, sqlite_repositories
from income_analytics.infrastructure.database import Base
from income_analytics.infrastructure.models import (
    AuthIdentityRecord,
    PortfolioRecord,
    UserRecord,
)
from income_analytics.mcp import authorization
from income_analytics.mcp.authorization import AccessGrant
from income_analytics.mcp.boundary import McpSettings

ISSUER = "https://authorization.example.test"
RESOURCE = "https://mcp.example.test/mcp"


class Authority:
    def __init__(self, grants: dict[str, AccessGrant]):
        self.grants = grants

    async def lookup(self, token: str) -> AccessGrant | None:
        return self.grants.get(token)


@pytest.fixture
def mcp_fixture(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'mcp.db'}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(authorization, "SessionFactory", factory)
    monkeypatch.setattr(auth_repository, "SessionFactory", factory)
    monkeypatch.setattr(sqlite_repositories, "SessionFactory", factory)
    monkeypatch.setattr(sqlite_repositories, "initialize_database", lambda: None)
    monkeypatch.setattr(sqlite_repositories, "saas_enabled", lambda: True)
    from income_analytics.application import portfolio_session
    from income_analytics.mcp import portfolio_tools

    monkeypatch.setattr(portfolio_session, "initialize_database", lambda: None)
    monkeypatch.setattr(portfolio_tools, "saas_enabled", lambda: True)
    monkeypatch.setattr(sqlite_repositories, "database_url", lambda: str(engine.url))
    sqlite_repositories._cached_market_prices.cache_clear()
    sqlite_repositories._cached_market_prices_by_asset.cache_clear()
    grants = {}
    for subject in ("alice", "bob"):
        user, portfolio = uuid4(), uuid4()
        with factory.begin() as db:
            db.add(UserRecord(id=str(user), status="ACTIVE"))
            db.add(
                AuthIdentityRecord(
                    id=str(uuid4()),
                    user_id=str(user),
                    issuer="https://identity.example.test",
                    subject=subject,
                    approved_methods='["password"]',
                    link_confirmed_until=0,
                )
            )
            db.add(
                PortfolioRecord(
                    id=str(portfolio),
                    owner_user_id=str(user),
                    name="Test portfolio",
                    status="ACTIVE",
                    base_currency="BRL",
                    created_at=datetime.now(UTC),
                    updated_at=datetime.now(UTC),
                )
            )
        grants[subject] = AccessGrant(
            issuer=ISSUER,
            subject="oauth-" + subject,
            audience=RESOURCE,
            expires_at=int(time()) + 600,
            scopes=frozenset({"portfolio:read"}),
            active=True,
            identity_issuer="https://identity.example.test",
            identity_subject=subject,
            portfolio_id=portfolio,
        )
    authority = Authority(grants)
    settings = McpSettings(enabled=True, issuer=ISSUER, resource=RESOURCE)
    yield settings, authority
    sqlite_repositories._cached_market_prices.cache_clear()
    sqlite_repositories._cached_market_prices_by_asset.cache_clear()
    engine.dispose()
