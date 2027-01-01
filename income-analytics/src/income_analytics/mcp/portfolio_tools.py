"""Versioned read-only portfolio views over the canonical ledger and valuation engines."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from income_analytics.application.auth_context import current_principal
from income_analytics.application.base_currency_valuation import BaseCurrencyValuation
from income_analytics.application.portfolio_context import current_portfolio_id
from income_analytics.application.portfolio_session import PortfolioSession
from income_analytics.domain.enums.asset_class import AssetClass
from income_analytics.domain.enums.financial_event_type import FinancialEventType
from income_analytics.domain.projectors.asset_composition_projector import (
    AssetCompositionInput,
    AssetCompositionProjector,
)
from income_analytics.domain.projectors.performance_projector import PerformanceProjector
from income_analytics.domain.read_models.portfolio_history_boundary import PortfolioHistoryBoundary
from income_analytics.domain.value_objects.ticker import Ticker
from income_analytics.infrastructure.auth_config import saas_enabled
from income_analytics.infrastructure.sqlite_repositories import SqlitePortfolioRepository
from income_analytics.mcp.authorization import current_call

MAX_PAGE_SIZE = 100
MAX_OFFSET = 10_000
MAX_RANGE_DAYS = 366
PageSize = Annotated[int, Field(strict=True, ge=1, le=MAX_PAGE_SIZE)]
Cursor = Annotated[int, Field(strict=True, ge=0, le=MAX_OFFSET)]
TickerFilter = Annotated[str, Field(min_length=1, max_length=20)]
GroupBy = Literal["asset_class", "currency", "ticker"]

_RECEIVED_TYPES = frozenset(
    {
        FinancialEventType.DIVIDEND,
        FinancialEventType.INTEREST_ON_EQUITY,
        FinancialEventType.FII_INCOME,
    }
)
_UNSUPPORTED_INCOME_TYPES = frozenset(
    {
        FinancialEventType.FIXED_INCOME_INTEREST,
        FinancialEventType.STAKING_REWARD,
    }
)


class ReadError(Exception):
    """Stable public error code; never include record identifiers or exception payloads."""


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Result(Contract):
    version: Literal["1.0"] = "1.0"
    as_of: date
    base_currency: str
    complete: bool
    freshness: Literal["CURRENT", "PARTIAL", "STALE", "ESTIMATED", "LEDGER"]
    warnings: tuple[str, ...] = ()


class Position(Contract):
    ticker: str
    asset_class: AssetClass
    asset_type: str
    quantity: Decimal
    currency: str
    market_value: Decimal | None
    market_value_base: Decimal | None
    quote_date: date | None
    fx_date: date | None
    fx_status: str
    valuation_method: str
    estimated: bool
    stale: bool


class PortfolioSummary(Result):
    portfolio_equity: Decimal | None
    reconstructed_equity: Decimal | None
    total_market_value: Decimal | None
    known_market_value: Decimal
    open_positions: int
    valued_positions: int
    valuation_coverage_pct: Decimal
    opening_equity_reliable: bool


class Positions(Result):
    positions: tuple[Position, ...]
    total: int
    next_cursor: int | None


class AllocationGroup(Contract):
    key: str
    value: Decimal | None
    known_value: Decimal
    percentage: Decimal | None
    open_positions: int
    unknown_positions: int


class Allocation(Result):
    group_by: GroupBy
    calculation_base: Literal["OPEN_POSITIONS_BASE_CURRENCY"] = "OPEN_POSITIONS_BASE_CURRENCY"
    total_market_value: Decimal | None
    known_market_value: Decimal
    groups: tuple[AllocationGroup, ...]
    unknown_positions: tuple[str, ...]
    unknown_position_count: int


class IncomeEvent(Contract):
    event_id: UUID
    effective_date: date
    ticker: str
    event_type: FinancialEventType
    amount: Decimal | None
    currency: str


class Dividends(Result):
    recorded_ledger_only: Literal[True] = True
    earliest_observed_date: date | None
    start_date: date
    end_date: date
    events: tuple[IncomeEvent, ...]
    totals_by_currency: dict[str, Decimal | None]
    total: int
    next_cursor: int | None


def _authorized_session(portfolio_id: UUID, *, history_only: bool = False) -> PortfolioSession:
    context = current_call()
    if (
        portfolio_id != context.portfolio_id
        or current_principal() != context.principal
        or current_portfolio_id() != portfolio_id
        or not saas_enabled()
    ):
        raise ReadError("MCP_PORTFOLIO_FORBIDDEN")
    portfolio = SqlitePortfolioRepository().get_owned(portfolio_id, context.principal.user_id)
    if portfolio is None or portfolio.status != "ACTIVE":
        raise ReadError("MCP_PORTFOLIO_FORBIDDEN")
    # SaaS requires the database to have been migrated at startup; repository reads
    # and the local projection never start refresh jobs or persist a projection.
    session = PortfolioSession(
        portfolio_id=portfolio_id, persistent=True, history_only=history_only
    )
    if history_only:
        session._base_currency = portfolio.base_currency
    return session


def _ticker(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        return str(Ticker(value))
    except TypeError, ValueError:
        raise ReadError("MCP_INVALID_TICKER") from None


def _page(total: int, cursor: int, limit: int) -> int | None:
    if not 0 <= cursor <= MAX_OFFSET or not 1 <= limit <= MAX_PAGE_SIZE:
        raise ReadError("MCP_INVALID_PAGE")
    if cursor > total:
        raise ReadError("MCP_INVALID_CURSOR")
    next_offset = cursor + limit
    if next_offset < total and next_offset > MAX_OFFSET:
        raise ReadError("MCP_PAGE_WINDOW_EXCEEDED")
    return next_offset if next_offset < total else None


@dataclass(frozen=True)
class _CurrentView:
    as_of: date
    valuation: BaseCurrencyValuation
    positions: tuple[Position, ...]
    warnings: tuple[str, ...]

    @property
    def complete(self) -> bool:
        return all(item.market_value_base is not None for item in self.positions)

    @property
    def known_value(self) -> Decimal:
        return sum(
            (
                item.market_value_base
                for item in self.positions
                if item.market_value_base is not None
            ),
            Decimal(0),
        )

    @property
    def freshness(self) -> Literal["CURRENT", "PARTIAL", "STALE", "ESTIMATED"]:
        if not self.complete or not self.valuation.complete:
            return "PARTIAL"
        if any(item.stale for item in self.positions):
            return "STALE"
        if any(item.estimated for item in self.positions):
            return "ESTIMATED"
        return "CURRENT"


def _current_view(session: PortfolioSession) -> _CurrentView:
    as_of = date.today()
    projection = session.projection(as_of=as_of)
    valuation = session.base_currency_valuation(as_of=as_of, projection=projection)
    values = {item.ticker: item for item in valuation.positions}
    # Same as-of quote stream as the canonical projector, including contract curves.
    prices = sorted(
        session._market_prices_for_projection(as_of=as_of),
        key=lambda item: (item.effective_date, item.registered_at),
    )
    quotes = {item.asset.id: item for item in prices}
    positions: list[Position] = []
    for item in projection.positions:
        if item.is_empty:
            continue
        ticker = str(item.asset.ticker)
        value = values[ticker]
        quote = quotes.get(item.asset.id)
        method = item.asset.valuation_method.value
        positions.append(
            Position(
                ticker=ticker,
                asset_class=item.asset.asset_class,
                asset_type=item.asset.asset_type.value,
                quantity=item.quantity.value,
                currency=value.native_currency,
                market_value=item.market_value.amount if item.current_price is not None else None,
                market_value_base=value.market_value_base,
                quote_date=quote.effective_date if quote else None,
                fx_date=value.fx_effective_date,
                fx_status=value.fx_status,
                valuation_method=method,
                estimated=method in {"CONTRACT_CURVE", "MANUAL_ESTIMATE", "MARKET_MODEL_ESTIMATE"},
                stale=quote is not None
                and (as_of - quote.effective_date).days
                > PerformanceProjector.MAX_STALE_PRICE_AGE_DAYS,
            )
        )
    positions.sort(key=lambda item: item.ticker)
    warnings: list[str] = []
    if any(item.market_value_base is None for item in positions):
        warnings.append("INCOMPLETE_POSITION_VALUATION")
    if not valuation.complete:
        warnings.append("CANONICAL_VALUATION_PARTIAL")
    if any(item.stale for item in positions):
        warnings.append("STALE_QUOTE")
    if any(item.estimated for item in positions):
        warnings.append("ESTIMATED_VALUATION")
    return _CurrentView(as_of, valuation, tuple(positions), tuple(warnings))


def get_portfolio_summary(portfolio_id: UUID) -> PortfolioSummary:
    """Read current equity, market-value coverage and opening-history reliability."""
    session = _authorized_session(portfolio_id)
    view = _current_view(session)
    events = tuple(event for event in session.history() if event.effective_date <= view.as_of)
    boundary = PortfolioHistoryBoundary.from_observed_events(events)
    reliable = boundary.has_reliable_opening_equity
    complete = view.complete and view.valuation.complete and reliable
    equity = view.valuation.equity
    # Same confirmed opening equity + implicit-capital convention as /portfolio.
    equity = (
        equity + PerformanceProjector._implicit_capital(events, view.as_of).amount
        if complete and equity is not None
        else None
    )
    warnings = view.warnings + (() if reliable else ("OPENING_EQUITY_UNCONFIRMED",))
    return PortfolioSummary(
        as_of=view.as_of,
        base_currency=view.valuation.base_currency,
        complete=complete,
        freshness=view.freshness if complete else "PARTIAL",
        warnings=warnings,
        portfolio_equity=equity,
        reconstructed_equity=view.valuation.equity if view.valuation.complete else None,
        total_market_value=view.known_value if view.complete else None,
        known_market_value=view.known_value,
        open_positions=len(view.positions),
        valued_positions=sum(item.market_value_base is not None for item in view.positions),
        valuation_coverage_pct=view.valuation.valuation_coverage,
        opening_equity_reliable=reliable,
    )


def get_positions(
    portfolio_id: UUID,
    asset_class: AssetClass | None = None,
    ticker: TickerFilter | None = None,
    limit: PageSize = 50,
    cursor: Cursor = 0,
) -> Positions:
    """Read open positions sorted by ticker, with native and converted values."""
    normalized = _ticker(ticker)
    view = _current_view(_authorized_session(portfolio_id))
    rows = tuple(
        item
        for item in view.positions
        if (asset_class is None or item.asset_class == asset_class)
        and (normalized is None or item.ticker == normalized)
    )
    next_cursor = _page(len(rows), cursor, limit)
    return Positions(
        as_of=view.as_of,
        base_currency=view.valuation.base_currency,
        complete=view.complete,
        freshness=view.freshness,
        warnings=view.warnings,
        positions=rows[cursor : cursor + limit],
        total=len(rows),
        next_cursor=next_cursor,
    )


def get_allocation(portfolio_id: UUID, group_by: GroupBy = "asset_class") -> Allocation:
    """Read current allocation in base currency, without target-only or liquidated assets."""
    view = _current_view(_authorized_session(portfolio_id))
    grouped: dict[str, list[Position]] = defaultdict(list)
    for item in view.positions:
        key = (
            item.asset_class.value
            if group_by == "asset_class"
            else (item.currency if group_by == "currency" else item.ticker)
        )
        grouped[key].append(item)
    if len(grouped) > MAX_PAGE_SIZE:
        raise ReadError("MCP_ALLOCATION_TOO_LARGE")
    subtotals = {
        key: sum(
            (item.market_value_base for item in rows if item.market_value_base is not None),
            Decimal(0),
        )
        for key, rows in grouped.items()
    }
    missing = {
        key: sum(item.market_value_base is None for item in rows) for key, rows in grouped.items()
    }
    composition = AssetCompositionProjector.project(
        tuple(
            AssetCompositionInput(key, key, True, None if missing[key] else subtotals[key], None)
            for key in sorted(grouped)
        )
    )
    groups = tuple(
        AllocationGroup(
            key=item.asset_id,
            value=item.current_value,
            known_value=subtotals[item.asset_id],
            percentage=item.current_weight * Decimal(100)
            if item.current_weight is not None
            else None,
            open_positions=len(grouped[item.asset_id]),
            unknown_positions=missing[item.asset_id],
        )
        for item in composition.items
    )
    unknown = tuple(item.ticker for item in view.positions if item.market_value_base is None)
    return Allocation(
        as_of=view.as_of,
        base_currency=view.valuation.base_currency,
        complete=view.complete,
        freshness=view.freshness,
        warnings=view.warnings,
        group_by=group_by,
        total_market_value=view.known_value if view.complete else None,
        known_market_value=view.known_value,
        groups=groups,
        unknown_positions=unknown[:MAX_PAGE_SIZE],
        unknown_position_count=len(unknown),
    )


def get_dividends(
    portfolio_id: UUID,
    start_date: date,
    end_date: date,
    ticker: TickerFilter | None = None,
    limit: PageSize = 50,
    cursor: Cursor = 0,
) -> Dividends:
    """Read recorded paid income, with period totals separated by native currency."""
    today = date.today()
    if end_date < start_date or (end_date - start_date).days >= MAX_RANGE_DAYS or end_date > today:
        raise ReadError("MCP_INVALID_DATE_RANGE")
    normalized = _ticker(ticker)
    session = _authorized_session(portfolio_id, history_only=True)
    events: list[IncomeEvent] = []
    totals: dict[str, Decimal | None] = {}
    unsupported = False
    history = session.history()
    boundary = PortfolioHistoryBoundary.from_observed_events(history)
    for event in history:
        if not start_date <= event.effective_date <= end_date or event.asset is None:
            continue
        symbol = str(event.asset.ticker)
        if normalized is not None and normalized != symbol:
            continue
        if event.event_type in _UNSUPPORTED_INCOME_TYPES:
            unsupported = True
        if event.event_type not in _RECEIVED_TYPES:
            continue
        currency = event.asset.currency.code
        amount = event.known_total_amount
        value = amount.amount if amount is not None else None
        previous = totals.get(currency, Decimal(0))
        totals[currency] = previous + value if previous is not None and value is not None else None
        events.append(
            IncomeEvent(
                event_id=event.id,
                effective_date=event.effective_date,
                ticker=symbol,
                event_type=event.event_type,
                amount=value,
                currency=currency,
            )
        )
    if len(totals) > MAX_PAGE_SIZE:
        raise ReadError("MCP_TOO_MANY_CURRENCIES")
    events.sort(key=lambda item: (item.effective_date, str(item.event_id)))
    next_cursor = _page(len(events), cursor, limit)
    warnings: tuple[str, ...] = ("UNSUPPORTED_INCOME_EVENT_TYPES",) if unsupported else ()
    if any(value is None for value in totals.values()):
        warnings += ("INCOMPLETE_INCOME_AMOUNT",)
    if boundary.boundary_date is None or start_date < boundary.boundary_date:
        warnings += ("PERIOD_BEFORE_OBSERVED_HISTORY",)
    return Dividends(
        as_of=today,
        base_currency=session.base_currency,
        complete=not warnings,
        freshness="LEDGER",
        warnings=warnings,
        earliest_observed_date=boundary.boundary_date,
        start_date=start_date,
        end_date=end_date,
        events=tuple(events[cursor : cursor + limit]),
        totals_by_currency=totals,
        total=len(events),
        next_cursor=next_cursor,
    )
