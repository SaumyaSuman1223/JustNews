"""What is remembered between requests to save a trip to the database, and
that remembering it never outlives the truth for long."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import event, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from justnews_api.repositories import flags
from justnews_core import db
from justnews_core.models import FeatureFlag
from justnews_core.settings import Settings, get_settings


@pytest.fixture
def remembering(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    settings = Settings(app_env="production")  # type: ignore[call-arg]
    monkeypatch.setattr(flags, "get_settings", lambda: settings)
    flags.forget()
    yield
    flags.forget()


async def _set(session: AsyncSession, *, enabled: bool) -> None:
    await session.execute(
        update(FeatureFlag).where(FeatureFlag.key == "aquila").values(enabled=enabled)
    )
    session.expire_all()


async def test_a_switch_is_remembered_then_read_again(
    session: AsyncSession, remembering: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    if await session.get(FeatureFlag, "aquila") is None:
        session.add(FeatureFlag(key="aquila", enabled=True, description="aquila"))
        await session.flush()
    await _set(session, enabled=True)
    assert await flags.is_enabled(session, "aquila")
    await _set(session, enabled=False)
    assert await flags.is_enabled(session, "aquila")
    monkeypatch.setattr(flags, "_REMEMBER_SECONDS", -1.0)
    assert not await flags.is_enabled(session, "aquila")
    # No row still means whatever the caller says it means.
    assert await flags.is_enabled(session, "no_such_switch", default=True)
    assert not await flags.is_enabled(session, "no_such_switch", default=False)


@pytest.fixture
async def engine() -> AsyncEngine:
    return db.create_engine(get_settings())


async def test_only_an_idle_connection_is_checked(
    engine: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    pings = 0
    dialect = engine.sync_engine.dialect
    ping = dialect.do_ping

    def counted(connection: object) -> bool:
        nonlocal pings
        pings += 1
        return bool(ping(connection))  # type: ignore[arg-type]

    monkeypatch.setattr(dialect, "do_ping", counted)
    opened = 0

    @event.listens_for(engine.sync_engine, "connect")
    def _opened(*_: object) -> None:
        nonlocal opened
        opened += 1

    async def use() -> None:
        async with engine.connect() as connection:
            assert await connection.scalar(select(1)) == 1

    try:
        await use()
        await use()
        assert (pings, opened) == (0, 1)
        monkeypatch.setattr(db, "PING_AFTER_IDLE_SECONDS", -1.0)
        await use()
        assert (pings, opened) == (1, 1)

        # One that died while idle is replaced, and the request never knows.
        def dead(_: object) -> bool:
            monkeypatch.setattr(dialect, "do_ping", counted)
            raise dialect.dbapi.InterfaceError("closed")  # type: ignore[union-attr]

        monkeypatch.setattr(dialect, "do_ping", dead)
        await use()
        assert opened == 2
    finally:
        await engine.dispose()
