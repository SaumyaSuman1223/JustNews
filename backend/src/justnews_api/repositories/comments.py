from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from justnews_core.models import CommentAuthor


async def get_author(session: AsyncSession, user_id: UUID) -> CommentAuthor | None:
    result = await session.execute(
        select(CommentAuthor)
        .where(CommentAuthor.user_id == user_id)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def set_author_name(
    session: AsyncSession, user_id: UUID, *, display_name: str, name_key: str
) -> None:
    """Raises ``IntegrityError`` when another reader holds ``name_key``."""
    await session.execute(
        pg_insert(CommentAuthor)
        .values(user_id=user_id, display_name=display_name, name_key=name_key)
        .on_conflict_do_update(
            index_elements=[CommentAuthor.user_id],
            set_={"display_name": display_name, "name_key": name_key},
        )
    )
