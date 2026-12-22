from __future__ import annotations

import time
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from justnews_core.models import FeatureFlag
from justnews_core.settings import get_settings

#: How long a switch may keep its old value after someone changes it straight
#: in the database. A change made in the console is seen at once.
_REMEMBER_SECONDS = 15.0

#: Each switch's value, or None for one with no row, and when that was read.
_remembered: dict[str, tuple[bool | None, float]] = {}


def forget() -> None:
    _remembered.clear()


async def get_flag(session: AsyncSession, key: str) -> FeatureFlag | None:
    return await session.get(FeatureFlag, key)


async def is_enabled(session: AsyncSession, key: str, *, default: bool = True) -> bool:
    """A key with no row reads as `default` - a flag not yet created must not
    be able to silently disable the thing it would gate, which is what makes
    it safe to check a flag before the corresponding admin migration/seed row
    has landed anywhere a session might read from.

    Kept in this process for a few seconds where the read cache is, because
    nearly every request asks and each answer is a trip to the database."""
    known = _remembered.get(key)
    if known is None or time.monotonic() - known[1] > _REMEMBER_SECONDS:
        flag = await get_flag(session, key)
        known = (flag.enabled if flag is not None else None, time.monotonic())
        if get_settings().in_process_cache:
            _remembered[key] = known
    return default if known[0] is None else known[0]


async def list_flags(session: AsyncSession) -> list[FeatureFlag]:
    result = await session.execute(select(FeatureFlag).order_by(FeatureFlag.key))
    return list(result.scalars().all())


async def set_enabled(
    session: AsyncSession, key: str, *, enabled: bool, admin_user_id: UUID
) -> FeatureFlag | None:
    flag = await get_flag(session, key)
    if flag is None:
        return None
    flag.enabled = enabled
    flag.updated_by = admin_user_id
    flag.updated_at = datetime.now(UTC)
    await session.flush()
    forget()
    return flag


async def create_flag(
    session: AsyncSession, *, key: str, description: str, enabled: bool, admin_user_id: UUID
) -> FeatureFlag:
    flag = FeatureFlag(key=key, enabled=enabled, description=description, updated_by=admin_user_id)
    session.add(flag)
    await session.flush()
    forget()
    return flag
