"""Real SQLite portfolio fixtures with application-layer financial evidence."""

from contextlib import contextmanager
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import event

from income_analytics.application.auth_context import principal_context
from income_analytics.application.fx_data import FxRateObservation
from income_analytics.application.portfolio_context import (
    reset_active_portfolio_id,
    reset_request_session,
    set_active_portfolio_id,
    set_request_session,
)
from income_analytics.application.portfolio_session import PortfolioSession
from income_analytics.domain.enums.asset_class import AssetClass
from income_analytics.domain.enums.asset_type import AssetType
from income_analytics.domain.enums.financial_event_type import FinancialEventType
from income_analytics.domain.enums.fixed_income import (
    FixedIncomeIndexerType,
    FixedIncomeInstrumentType,
)
from income_analytics.infrastructure import sqlite_repositories
from income_analytics.mcp.authorization import call_context, resolve_local_grant
from income_analytics.mcp.portfolio_tools import (
    ReadError,
    get_allocation,
    get_dividends,
    get_portfolio_summary,
    get_positions,
)


@contextmanager
def granted(grant):
    context = resolve_local_grant(grant)
    assert context is not None
    token = call_context.set(context)
    actor = principal_context.set(context.principal)
    wallet = set_active_portfolio_id(context.portfolio_id)
    try:
        yield context
    finally:
        reset_active_portfolio_id(wallet)
        principal_context.reset(actor)
        call_context.reset(token)


def seed_portfolio(grant, *, partial=False):
    today = date.today()
    start = today - timedelta(days=30)
    with granted(grant):
        portfolio = PortfolioSession(portfolio_id=grant.portfolio_id, persistent=True)
        portfolio.register_external_flow(
            event_type=FinancialEventType.DEPOSIT, amount=Decimal("100000"), effective_date=start
        )
        assets = (
            ("BRSA3", AssetClass.BRAZILIAN_STOCK, AssetType.STOCK, "BRL", "10", "30.123456789123"),
            ("USAA", AssetClass.INTERNATIONAL, AssetType.STOCK, "USD", "2", "101.25"),
            ("FIIX11", AssetClass.FII, AssetType.FII, "BRL", "3", "91"),
            ("BTC", AssetClass.CRYPTO, AssetType.CRYPTO, "BRL", "0.01234567", "400000"),
            ("TESOUR-2029", AssetClass.FIXED_INCOME, AssetType.TREASURY, "BRL", "1", "980"),
            ("ETFB11", AssetClass.BRAZILIAN_ETF, AssetType.ETF, "BRL", "1", "50"),
            ("ETFU", AssetClass.INTERNATIONAL_ETF, AssetType.ETF, "USD", "1", "90"),
            ("REITX", AssetClass.US_REIT, AssetType.REIT, "USD", "1", "30"),
            ("ENCERR3", AssetClass.BRAZILIAN_STOCK, AssetType.STOCK, "BRL", "1", "10"),
            ("SEM-PRICE", AssetClass.OTHER, AssetType.OTHER, "BRL", "1", "15"),
        )
        for ticker, cls, kind, currency, quantity, price in assets:
            portfolio.register_trade(
                event_type=FinancialEventType.BUY,
                ticker=ticker,
                asset_class=cls,
                asset_type=kind,
                name="Tesouro Selic 2029" if kind is AssetType.TREASURY else ticker,
                currency_code=currency,
                quantity=Decimal(quantity),
                unit_price=Decimal(price),
                effective_date=start,
            )
            if ticker != "ENCERR3" and (ticker != "SEM-PRICE" or not partial):
                portfolio.update_market_price(
                    ticker=ticker,
                    current_price=Decimal(price),
                    effective_date=today - timedelta(days=10) if ticker == "ETFB11" else today,
                )
        portfolio.register_income(
            event_type=FinancialEventType.DIVIDEND,
            asset=portfolio._assets["ENCERR3"],
            amount=Decimal("2"),
            effective_date=start + timedelta(days=1),
        )
        portfolio.register_trade(
            event_type=FinancialEventType.SELL,
            ticker="ENCERR3",
            asset_class=AssetClass.BRAZILIAN_STOCK,
            quantity=Decimal("1"),
            unit_price=Decimal("11"),
            effective_date=today,
        )
        portfolio.register_income(
            event_type=FinancialEventType.INTEREST_ON_EQUITY,
            asset=portfolio._assets["BRSA3"],
            amount=Decimal("3.14"),
            effective_date=today,
        )
        portfolio.register_income(
            event_type=FinancialEventType.FII_INCOME,
            asset=portfolio._assets["FIIX11"],
            amount=Decimal("1.23"),
            effective_date=today,
        )
        portfolio.register_dividend(ticker="USAA", amount=Decimal("4.25"), effective_date=today)
        portfolio.register_asset(ticker="ALVO3", name="Target only", asset_class=AssetClass.OTHER)
        portfolio.register_fixed_income_asset(
            ticker="CDB-PRE",
            name="CDB prefixado",
            instrument_type=FixedIncomeInstrumentType.CDB,
            indexer_type=FixedIncomeIndexerType.PREFIXED,
            application_date=start,
            principal_amount=Decimal("1000"),
            contracted_rate=Decimal("0.1"),
        )
        portfolio.register_pension_plan(
            ticker="PENSION-X",
            institution="Fixture",
            plan_name="Fixture plan",
            tax_regime="PROGRESSIVO",
            start_date=start,
            reported_balance=Decimal("200"),
            reported_balance_date=today,
        )
        portfolio.register_real_estate(
            ticker="IMOVEL-X",
            name="Fixture property",
            property_type="APARTAMENTO",
            description="Fixture",
            cep="01001000",
            current_manual_value=Decimal("1500"),
            valuation_date=today,
        )
        sqlite_repositories.SqliteFxRateRepository().save(
            FxRateObservation(
                base_currency="USD",
                quote_currency="BRL",
                rate=Decimal("5.125"),
                effective_date=today - timedelta(days=12) if partial else today,
                source="fixture",
            )
        )
    return start, today


@pytest.mark.parametrize("partial", [False, True])
def test_real_portfolio_parity_security_and_no_writes(mcp_fixture, partial):
    _, authority = mcp_fixture
    alice, bob = authority.grants["alice"], authority.grants["bob"]
    start, today = seed_portfolio(alice, partial=partial)
    engine = sqlite_repositories.SessionFactory.kw["bind"]
    statements = []

    @event.listens_for(engine, "before_cursor_execute")
    def inspect_statement(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement.split()[0].upper())

    try:
        with granted(alice):
            summary = get_portfolio_summary(alice.portfolio_id)
            positions = get_positions(alice.portfolio_id)
            allocation = get_allocation(alice.portfolio_id)
            dividends = get_dividends(alice.portfolio_id, start, today)
            canonical = PortfolioSession(portfolio_id=alice.portfolio_id, persistent=True)
            projection = canonical.projection(as_of=today)
            valuation = canonical.base_currency_valuation(as_of=today, projection=projection)
            assert {row.ticker for row in positions.positions} == {
                str(row.asset.ticker) for row in projection.positions if not row.is_empty
            }
            assert "ALVO3" not in {row.ticker for row in positions.positions}
            assert "ENCERR3" not in {row.ticker for row in positions.positions}
            assert summary.known_market_value == valuation.market_value
            assert sum(row.known_value for row in allocation.groups) == summary.known_market_value
            assert summary.open_positions == 12
            assert dividends.totals_by_currency == {"BRL": Decimal("6.37"), "USD": Decimal("4.25")}
            assert {row.event_type for row in dividends.events} == {
                FinancialEventType.DIVIDEND,
                FinancialEventType.INTEREST_ON_EQUITY,
                FinancialEventType.FII_INCOME,
            }
            assert any(row.ticker == "ENCERR3" for row in dividends.events)
            assert get_dividends(alice.portfolio_id, start, today, limit=1).next_cursor == 1
            assert get_positions(alice.portfolio_id, limit=2).next_cursor == 2
            assert get_positions(alice.portfolio_id, ticker="brsa3").total == 1
            assert get_positions(alice.portfolio_id, ticker="ETFB11").positions[0].stale
            assert "STALE_QUOTE" in positions.warnings
            earlier = get_dividends(alice.portfolio_id, start - timedelta(days=1), today)
            assert not earlier.complete and "PERIOD_BEFORE_OBSERVED_HISTORY" in earlier.warnings
            assert next(row for row in positions.positions if row.ticker == "CDB-PRE").estimated
            assert next(
                row for row in positions.positions if row.ticker == "BRSA3"
            ).market_value == (Decimal("301.234567891230"))
            if partial:
                assert summary.total_market_value is None
                assert summary.reconstructed_equity is None
                assert allocation.total_market_value is None
                assert set(allocation.unknown_positions) == {"SEM-PRICE", "USAA", "ETFU", "REITX"}
                assert all(group.percentage is None for group in allocation.groups)
            else:
                assert allocation.complete
                assert abs(
                    sum(row.percentage for row in allocation.groups) - Decimal(100)
                ) < Decimal("1e-20")
                from income_analytics.api.routers import dashboard

                session_token = set_request_session(canonical)
                try:
                    expected = dashboard.serialize_portfolio(
                        projection, as_of=today, include_history=False
                    )
                    expected_classes = dashboard.get_portfolio_class_allocation(as_of=today)
                finally:
                    reset_request_session(session_token)
                assert summary.portfolio_equity == expected["portfolio_equity"]
                assert summary.reconstructed_equity == expected["reconstructed_portfolio_equity"]
                expected_values = {
                    str(row["asset_class"]): row["market_value"]
                    for row in expected_classes["classes"]
                }
                assert {row.key: row.value for row in allocation.groups} == expected_values
            with pytest.raises(ReadError, match="MCP_PORTFOLIO_FORBIDDEN"):
                get_positions(bob.portfolio_id)
            with pytest.raises(ReadError, match="MCP_PORTFOLIO_FORBIDDEN"):
                get_positions(uuid4())
            with pytest.raises(ReadError, match="MCP_INVALID_TICKER"):
                get_positions(alice.portfolio_id, ticker="../secret")
            with pytest.raises(ReadError, match="MCP_INVALID_DATE_RANGE"):
                get_dividends(alice.portfolio_id, today - timedelta(days=367), today)
            with pytest.raises(ReadError, match="MCP_INVALID_CURSOR"):
                get_positions(alice.portfolio_id, cursor=999)
        with granted(bob):
            empty = get_portfolio_summary(bob.portfolio_id)
            assert empty.open_positions == 0 and empty.total_market_value == 0
            assert empty.portfolio_equity is None
        assert statements and set(statements) == {"SELECT"}
    finally:
        event.remove(engine, "before_cursor_execute", inspect_statement)
