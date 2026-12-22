from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from justnews_core.models import Article, Comment, CommentAuthor, CommentReport, UserProfile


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


async def lock_author(session: AsyncSession, user_id: UUID) -> CommentAuthor | None:
    """The author, held until this transaction ends, so that one person's
    comments are counted and added one at a time."""
    result = await session.execute(
        select(CommentAuthor)
        .where(CommentAuthor.user_id == user_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


@dataclass(frozen=True, slots=True)
class PostingHistory:
    """What the posting limits are decided from. Deleted and held comments
    count: deleting one must not buy another."""

    since_short: int
    since_day: int
    account_is_new: bool


async def posting_history(
    session: AsyncSession, user_id: UUID, *, short: timedelta, new_account: timedelta
) -> PostingHistory:
    counts = (
        await session.execute(
            select(
                func.count().filter(Comment.created_at > func.now() - short),
                func.count(),
            ).where(
                Comment.author_id == user_id,
                Comment.created_at > func.now() - timedelta(days=1),
            )
        )
    ).one()
    is_new = await session.scalar(
        select(UserProfile.created_at > func.now() - new_account).where(UserProfile.id == user_id)
    )
    return PostingHistory(
        since_short=counts[0], since_day=counts[1], account_is_new=is_new is not False
    )


async def has_visible_comment(session: AsyncSession, user_id: UUID) -> bool:
    found = await session.scalar(
        select(Comment.id).where(Comment.author_id == user_id, Comment.status == "visible").limit(1)
    )
    return found is not None


async def has_written(session: AsyncSession, user_id: UUID, body: str) -> bool:
    """Whether this person already has a comment with the same text."""
    found = await session.scalar(
        select(Comment.id)
        .where(Comment.author_id == user_id, func.lower(Comment.body) == func.lower(body))
        .limit(1)
    )
    return found is not None


async def get_comment(session: AsyncSession, comment_id: int) -> Comment | None:
    return await session.get(Comment, comment_id)


async def lock_comment(session: AsyncSession, comment_id: int) -> Comment | None:
    result = await session.execute(
        select(Comment)
        .where(Comment.id == comment_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


async def add_report(session: AsyncSession, *, comment_id: int, user_id: UUID, reason: str) -> None:
    """A second report by the same reader changes nothing."""
    await session.execute(
        pg_insert(CommentReport)
        .values(comment_id=comment_id, user_id=user_id, reason=reason)
        .on_conflict_do_nothing()
    )


async def count_open_reports(session: AsyncSession, comment_id: int) -> int:
    count = await session.scalar(
        select(func.count())
        .select_from(CommentReport)
        .where(CommentReport.comment_id == comment_id, CommentReport.reviewed_at.is_(None))
    )
    return count or 0


async def close_reports(session: AsyncSession, comment_id: int) -> None:
    await session.execute(
        update(CommentReport)
        .where(CommentReport.comment_id == comment_id, CommentReport.reviewed_at.is_(None))
        .values(reviewed_at=func.now())
    )


@dataclass(frozen=True, slots=True)
class HeldComment:
    id: int
    body: str
    language: str
    held_for: str | None
    created_at: datetime
    author_id: UUID | None
    author_name: str | None
    article_id: int
    article_title: str
    #: What it answers, when it is a reply.
    reply_to_body: str | None
    #: Reasons given in reports nobody has decided on, one per report.
    report_reasons: list[str]


async def list_held(
    session: AsyncSession, *, after_id: int | None, limit: int
) -> list[HeldComment]:
    """Oldest first: whoever has waited longest is next."""
    answered = aliased(Comment)
    reasons = (
        select(func.array_agg(CommentReport.reason))
        .where(CommentReport.comment_id == Comment.id, CommentReport.reviewed_at.is_(None))
        .correlate(Comment)
        .scalar_subquery()
    )
    query = (
        select(Comment, CommentAuthor.display_name, Article.title, answered.body, reasons)
        .join(Article, Article.id == Comment.article_id)
        .outerjoin(CommentAuthor, CommentAuthor.user_id == Comment.author_id)
        .outerjoin(answered, answered.id == Comment.reply_to_id)
        .where(Comment.status == "held")
        .order_by(Comment.id)
        .limit(limit)
    )
    if after_id is not None:
        query = query.where(Comment.id > after_id)
    return [
        HeldComment(
            id=comment.id,
            body=comment.body,
            language=comment.language,
            held_for=comment.held_for,
            created_at=comment.created_at,
            author_id=comment.author_id,
            author_name=name,
            article_id=comment.article_id,
            article_title=title,
            reply_to_body=reply_to_body,
            report_reasons=sorted(given or []),
        )
        for comment, name, title, reply_to_body, given in await session.execute(query)
    ]


async def set_blocked(session: AsyncSession, user_id: UUID, *, blocked: bool) -> bool:
    """False when there is no such author."""
    updated = await session.scalar(
        update(CommentAuthor)
        .where(CommentAuthor.user_id == user_id)
        .values(blocked_at=func.now() if blocked else None)
        .returning(CommentAuthor.user_id)
    )
    return updated is not None


async def list_blocked(session: AsyncSession, *, limit: int) -> list[CommentAuthor]:
    result = await session.execute(
        select(CommentAuthor)
        .where(CommentAuthor.blocked_at.is_not(None))
        .order_by(CommentAuthor.blocked_at.desc())
        .limit(limit)
        .execution_options(populate_existing=True)
    )
    return list(result.scalars().all())
