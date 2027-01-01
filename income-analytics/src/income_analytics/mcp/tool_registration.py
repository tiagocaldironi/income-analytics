"""Lazy optional SDK registration of the four approved portfolio tools."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from functools import wraps
from importlib import import_module
from inspect import signature
from typing import ParamSpec, Protocol, TypeVar, cast

from pydantic import BaseModel

from income_analytics.mcp.portfolio_tools import (
    ReadError,
    get_allocation,
    get_dividends,
    get_portfolio_summary,
    get_positions,
)

_TOOLS = (get_portfolio_summary, get_positions, get_allocation, get_dividends)
_ARGUMENTS = {tool.__name__: frozenset(signature(tool).parameters) for tool in _TOOLS}
_MAX_RESPONSE_BYTES = 128 * 1024
P = ParamSpec("P")
R = TypeVar("R")


class ToolRegistrar(Protocol):
    def add_tool(
        self,
        fn: Callable[..., object],
        *,
        annotations: object,
        structured_output: bool,
    ) -> None: ...


class CallParameters(Protocol):
    name: str
    arguments: dict[str, object] | None


def _guarded(function: Callable[P, R], error_type: type[Exception]) -> Callable[P, R]:
    @wraps(function)
    def invoke(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return function(*args, **kwargs)
        except ReadError as error:
            raise error_type(str(error)) from None
        except Exception:
            # Do not let the SDK's unexpected-exception logging expose SQL or values.
            raise error_type("MCP_READ_UNAVAILABLE") from None

    return invoke


def register_portfolio_tools(server: ToolRegistrar) -> None:
    types = import_module("mcp.types")
    errors = import_module("mcp.server.mcpserver.exceptions")
    annotations = types.ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    )
    error_type = cast(type[Exception], errors.ToolError)
    for tool in _TOOLS:
        server.add_tool(_guarded(tool, error_type), annotations=annotations, structured_output=True)


def portfolio_tool_guard() -> object:
    """SDK interceptor: reject extra selectors and bound/sanitize tool responses."""
    extension = import_module("mcp.server.extension")
    types = import_module("mcp.types")
    result_factory = cast(Callable[..., object], types.CallToolResult)
    text_factory = cast(Callable[..., object], types.TextContent)

    def rejected(code: str) -> object:
        return result_factory(content=[text_factory(type="text", text=code)], is_error=True)

    async def intercept(
        self: object,
        params: CallParameters,
        context: object,
        call_next: Callable[[object], Awaitable[object]],
    ) -> object:
        allowed = _ARGUMENTS.get(params.name)
        if allowed is None or set(params.arguments or {}).difference(allowed):
            return rejected("MCP_INVALID_TOOL_ARGUMENTS")
        result = await call_next(context)
        if getattr(result, "is_error", False):
            return rejected("MCP_TOOL_REQUEST_REJECTED")
        if not isinstance(result, BaseModel):
            return rejected("MCP_READ_UNAVAILABLE")
        if len(result.model_dump_json().encode("utf-8")) > _MAX_RESPONSE_BYTES:
            return rejected("MCP_RESPONSE_TOO_LARGE")
        return result

    guard_type = type(
        "PortfolioToolGuard",
        (extension.Extension,),
        {
            "identifier": "com.incomeanalytics/portfolio-read-guard",
            "intercept_tool_call": intercept,
        },
    )
    return guard_type()
