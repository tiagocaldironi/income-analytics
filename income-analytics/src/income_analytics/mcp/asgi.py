"""Opt-in ASGI entry point; the existing launcher entry point remains unchanged."""

from starlette.applications import Starlette

from income_analytics.mcp.composition import compose_mcp, settings_from_environment
from income_analytics.mcp.introspection import IntrospectionAuthority, IntrospectionSettings


def create_app() -> Starlette:
    from income_analytics.main import app

    settings = settings_from_environment()
    authority = (
        IntrospectionAuthority(IntrospectionSettings.from_environment())
        if settings.enabled else None
    )
    return compose_mcp(app, settings, authority)
