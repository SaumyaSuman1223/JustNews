"""FastAPI application factory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from justnews_api.core import cache, upstash
from justnews_api.core.errors import install_error_handlers
from justnews_api.core.middleware import RequestContextMiddleware
from justnews_api.core.ratelimit import RateLimitMiddleware
from justnews_api.routers import (
    admin,
    comments,
    content,
    discover,
    exploration_deck,
    explore,
    feed,
    feedback,
    follows,
    health,
    interactions,
    invites,
    issues,
    me,
    saves,
    search,
    topics,
    widgets,
)
from justnews_api.services.auth import SupabaseJWKSProvider
from justnews_core.db import dispose_engine, init_engine
from justnews_core.logging import configure_logging, get_logger
from justnews_core.settings import Settings, get_settings

log = get_logger(__name__)


def _lifespan(settings: Settings):  # type: ignore[no-untyped-def]
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        init_engine(settings)
        app.state.jwks_provider = SupabaseJWKSProvider(settings)
        log.info("api_started", environment=settings.app_env)
        try:
            yield
        finally:
            await cache.drain()
            await upstash.close()
            await dispose_engine()
            log.info("api_stopped")

    return lifespan


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)

    app = FastAPI(
        title="JustNews API",
        version="0.1.0",
        summary="Personalised, multilingual news.",
        lifespan=_lifespan(settings),
        docs_url="/docs" if settings.app_env != "production" else None,
    )

    # Innermost first: RateLimit sits inside RequestContext, so a 429 still
    # gets a request id and an access log line, and inside CORS, so a 429
    # still carries the headers a browser needs to read it.
    app.add_middleware(RateLimitMiddleware, settings=settings)
    app.add_middleware(RequestContextMiddleware)
    app.add_middleware(
        CORSMiddleware,
        # localhost:3000 is the web app's dev server; the 8081 pair is Expo's
        # web preview (`expo start --web`) - localhost and 127.0.0.1 are
        # different origins to a browser, so both are listed rather than one.
        allow_origins=(
            ["http://localhost:3000", "http://localhost:8081", "http://127.0.0.1:8081"]
            if settings.app_env == "local"
            else []
        ),
        # Expo's LAN mode serves the web preview from whatever private IP the
        # dev machine currently has (DHCP-assigned, changes across networks
        # and reconnects) - a literal allowlist entry would go stale the next
        # time that address changes, which is exactly what just happened.
        # Scoped to Expo's default port and RFC 1918 private ranges only.
        allow_origin_regex=(
            r"^http://(10\.\d{1,3}\.\d{1,3}\.\d{1,3}|172\.(1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3}"
            r"|192\.168\.\d{1,3}\.\d{1,3}):8081$"
            if settings.app_env == "local"
            else None
        ),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["authorization", "content-type", "x-request-id"],
    )

    install_error_handlers(app)
    app.include_router(health.router)
    app.include_router(content.router)
    app.include_router(feed.router)
    app.include_router(discover.router)
    app.include_router(explore.router)
    app.include_router(issues.router)
    app.include_router(exploration_deck.router)
    app.include_router(me.router)
    app.include_router(saves.router)
    app.include_router(follows.router)
    app.include_router(comments.router)
    app.include_router(interactions.router)
    app.include_router(topics.router)
    app.include_router(search.router)
    app.include_router(invites.router)
    app.include_router(feedback.router)
    app.include_router(widgets.router)
    app.include_router(admin.router)
    return app


app = create_app()
