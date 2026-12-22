"""Async engine and session factory.

Every external call gets an explicit timeout - including this one. A database
that has gone away must fail fast and loudly, not hang a request.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import event, exc, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from justnews_core.settings import Settings

#: A pooled connection used this recently is taken to be alive. The check costs
#: a round trip to the database, an ocean away, in front of every request.
PING_AFTER_IDLE_SECONDS = 30.0

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None


def create_engine(settings: Settings) -> AsyncEngine:
    engine = create_async_engine(
        str(settings.database_url),
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_recycle=1800,
        connect_args={
            "timeout": settings.db_command_timeout_seconds,
            "command_timeout": settings.db_command_timeout_seconds,
            "server_settings": {"application_name": "justnews"},
        },
    )
    _ping_idle_connections(engine)
    return engine


def _ping_idle_connections(engine: AsyncEngine) -> None:
    """`pool_pre_ping`, but only for a connection that has sat unused long
    enough for the database or a proxy to have closed it."""
    pool_events = engine.sync_engine

    @event.listens_for(pool_events, "connect")
    @event.listens_for(pool_events, "checkin")
    def _used(_connection: Any, record: Any) -> None:
        record.info["used_at"] = time.monotonic()

    @event.listens_for(pool_events, "checkout")
    def _check(connection: Any, record: Any, _proxy: Any) -> None:
        if time.monotonic() - record.info.get("used_at", 0.0) < PING_AFTER_IDLE_SECONDS:
            return
        dialect = engine.sync_engine.dialect
        try:
            dialect.do_ping(connection)
        except dialect.dbapi.Error as error:  # type: ignore[union-attr]
            # The pool drops the connection and opens another.
            raise exc.DisconnectionError() from error


def init_engine(settings: Settings) -> AsyncEngine:
    global _engine, _session_factory
    if _engine is None:
        _engine = create_engine(settings)
        _session_factory = async_sessionmaker(_engine, expire_on_commit=False)
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    if _session_factory is None:
        raise RuntimeError("init_engine() must be called before sessions are requested")
    return _session_factory


async def dispose_engine() -> None:
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


@asynccontextmanager
async def session_scope() -> AsyncIterator[AsyncSession]:
    """Transactional scope. Commits on success, rolls back on any exception."""
    factory = get_session_factory()
    async with factory() as session:
        try:
            yield session
        except Exception:
            await session.rollback()
            raise
        else:
            await session.commit()


async def set_current_user(session: AsyncSession, user_id: str | None) -> None:
    """Set the ``app.user_id`` RLS policies check, for this transaction only.

    ``set_config(..., true)`` - not a bare ``SET LOCAL`` string - because it
    takes a bound parameter. A user ID interpolated into raw SQL is exactly
    the kind of string this system otherwise never builds queries with.
    """
    await session.execute(
        text("SELECT set_config('app.user_id', :user_id, true)"),
        {"user_id": str(user_id) if user_id else ""},
    )


async def set_job(session: AsyncSession, job: str) -> None:
    """Declare, for this transaction, that a scheduled job is the caller -
    ``app.job``, which the policies of migration 0021 let read and write
    what that one job needs across readers. The same footing as
    ``app.user_id``: set by our own code, on our own connection, as defence
    in depth rather than an authorization boundary (ADR 0007)."""
    await session.execute(text("SELECT set_config('app.job', :job, true)"), {"job": job})
