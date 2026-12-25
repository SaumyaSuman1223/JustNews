from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, and_, delete, exists, func, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from justnews_api.repositories.content import shown_comment
from justnews_core.models import (
    Article,
    Comment,
    CommentAuthor,
    CommentLike,
    CommentReport,
    UserProfile,
)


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
    is_new = (
        select(UserProfile.created_at > func.now() - new_account)
        .where(UserProfile.id == user_id)
        .scalar_subquery()
    )
    since_short, since_day, account_is_new = (
        await session.execute(
            select(
                func.count().filter(Comment.created_at > func.now() - short),
                func.count(),
                is_new,
            ).where(
                Comment.author_id == user_id,
                Comment.created_at > func.now() - timedelta(days=1),
            )
        )
    ).one()
    return PostingHistory(
        since_short=since_short,
        since_day=since_day,
        account_is_new=account_is_new is not False,
    )


async def has_visible_and_written(
    session: AsyncSession, user_id: UUID, body: str, *, besides: int | None = None
) -> tuple[bool, bool]:
    """Whether this person has a comment readers can see, and whether they
    already have one with the same text, not counting ``besides``, the one
    being edited."""
    same_text = exists().where(
        Comment.author_id == user_id,
        func.lower(Comment.body) == func.lower(body),
        *([Comment.id != besides] if besides is not None else []),
    )
    seen = exists().where(Comment.author_id == user_id, Comment.status == "visible")
    has_visible, has_written = (await session.execute(select(seen, same_text))).one()
    return has_visible, has_written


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
class WaitingComment:
    id: int
    body: str
    language: str
    #: ``held``, or ``visible`` when readers reported it and it still shows.
    status: str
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


async def list_waiting(
    session: AsyncSession, *, after_id: int | None, limit: int
) -> list[WaitingComment]:
    """Held comments, and those still showing that a reader reported. Oldest
    first: whoever has waited longest is next."""
    answered = aliased(Comment)
    reasons = (
        select(func.array_agg(CommentReport.reason))
        .where(CommentReport.comment_id == Comment.id, CommentReport.reviewed_at.is_(None))
        .correlate(Comment)
        .scalar_subquery()
    )
    reported = exists().where(
        CommentReport.comment_id == Comment.id, CommentReport.reviewed_at.is_(None)
    )
    query = (
        select(Comment, CommentAuthor.display_name, Article.title, answered.body, reasons)
        .join(Article, Article.id == Comment.article_id)
        .outerjoin(CommentAuthor, CommentAuthor.user_id == Comment.author_id)
        .outerjoin(answered, answered.id == Comment.reply_to_id)
        .where(or_(Comment.status == "held", and_(Comment.status == "visible", reported)))
        .order_by(Comment.id)
        .limit(limit)
    )
    if after_id is not None:
        query = query.where(Comment.id > after_id)
    return [
        WaitingComment(
            id=comment.id,
            body=comment.body,
            language=comment.language,
            status=comment.status,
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


async def add_comment(
    session: AsyncSession,
    *,
    article_id: int,
    author_id: UUID,
    thread_id: int | None,
    reply_to_id: int | None,
    body: str,
    language: str,
    held_for: str | None,
) -> Comment:
    comment = Comment(
        article_id=article_id,
        author_id=author_id,
        thread_id=thread_id,
        reply_to_id=reply_to_id,
        body=body,
        language=language,
        status="held" if held_for else "visible",
        held_for=held_for,
    )
    session.add(comment)
    await session.flush()
    return comment


async def erase_comments(session: AsyncSession, author_id: UUID) -> None:
    """Empties everything one person wrote, whatever its status. The rows
    stay, so the replies other people wrote under them still make sense."""
    await session.execute(
        update(Comment)
        .where(Comment.author_id == author_id, Comment.status != "deleted")
        .values(status="deleted", held_for=None, removed_for=None, body="")
        .execution_options(synchronize_session=False)
    )


async def comments_by(session: AsyncSession, author_id: UUID, *, limit: int) -> list[Comment]:
    result = await session.scalars(
        select(Comment)
        .where(Comment.author_id == author_id)
        .order_by(Comment.id.desc())
        .limit(limit)
    )
    return list(result.all())


async def likes_by(session: AsyncSession, user_id: UUID, *, limit: int) -> list[CommentLike]:
    result = await session.scalars(
        select(CommentLike)
        .where(CommentLike.user_id == user_id)
        .order_by(CommentLike.comment_id.desc())
        .limit(limit)
    )
    return list(result.all())


async def reports_by(session: AsyncSession, user_id: UUID, *, limit: int) -> list[CommentReport]:
    result = await session.scalars(
        select(CommentReport)
        .where(CommentReport.user_id == user_id)
        .order_by(CommentReport.id.desc())
        .limit(limit)
    )
    return list(result.all())


async def add_like(session: AsyncSession, comment_id: int, user_id: UUID) -> None:
    await session.execute(
        pg_insert(CommentLike)
        .values(comment_id=comment_id, user_id=user_id)
        .on_conflict_do_nothing()
    )


async def remove_like(session: AsyncSession, comment_id: int, user_id: UUID) -> None:
    await session.execute(
        delete(CommentLike).where(
            CommentLike.comment_id == comment_id, CommentLike.user_id == user_id
        )
    )


@dataclass(frozen=True, slots=True)
class ReaderState:
    """Who a signed-in reader is in a conversation. The name is null until
    they have chosen one."""

    display_name: str | None
    blocked: bool
    liked_ids: list[int]


async def reader_state(session: AsyncSession, article_ids: list[int], user_id: UUID) -> ReaderState:
    liked = (
        select(func.array_agg(CommentLike.comment_id))
        .join(Comment, Comment.id == CommentLike.comment_id)
        .where(CommentLike.user_id == user_id, Comment.article_id.in_(article_ids))
        .scalar_subquery()
    )
    row = (
        await session.execute(
            select(CommentAuthor.display_name, CommentAuthor.blocked_at, liked)
            .select_from(UserProfile)
            .outerjoin(CommentAuthor, CommentAuthor.user_id == UserProfile.id)
            .where(UserProfile.id == user_id)
        )
    ).one_or_none()
    if row is None:
        return ReaderState(display_name=None, blocked=False, liked_ids=[])
    name, blocked_at, liked_ids = row
    return ReaderState(
        display_name=name, blocked=blocked_at is not None, liked_ids=sorted(liked_ids or [])
    )


@dataclass(frozen=True, slots=True)
class CommentRow:
    id: int
    article_id: int
    thread_id: int | None
    author_name: str | None
    #: Who it answers, when that is not simply the comment starting the thread.
    reply_to_name: str | None
    body: str
    language: str
    status: str
    removed_for: str | None
    created_at: datetime
    edited_at: datetime | None
    like_count: int
    reply_count: int

    @property
    def score(self) -> int:
        return self.like_count + self.reply_count


_reply = aliased(Comment, name="reply")
_answered = aliased(Comment, name="answered")
_answered_author = aliased(CommentAuthor, name="answered_author")

_LIKES: ColumnElement[int] = (
    select(func.count())
    .select_from(CommentLike)
    .where(CommentLike.comment_id == Comment.id)
    .correlate(Comment)
    .scalar_subquery()
)
_REPLIES: ColumnElement[int] = (
    select(func.count())
    .select_from(_reply)
    .where(_reply.thread_id == Comment.id, _reply.status == "visible")
    .correlate(Comment)
    .scalar_subquery()
)
# Stated here and not left to row-level security: these reads are cached for
# everyone, and the session that fills the cache may be an admin's.
_SHOWN = or_(Comment.status == "visible", and_(Comment.status == "deleted", _REPLIES > 0))


async def _rows(
    session: AsyncSession,
    *conditions: ColumnElement[bool],
    order_by: tuple[ColumnElement[int], ...],
    limit: int,
) -> list[CommentRow]:
    query = (
        select(Comment, CommentAuthor.display_name, _answered_author.display_name, _LIKES, _REPLIES)
        .outerjoin(CommentAuthor, CommentAuthor.user_id == Comment.author_id)
        .outerjoin(
            _answered,
            and_(_answered.id == Comment.reply_to_id, _answered.id != Comment.thread_id),
        )
        .outerjoin(_answered_author, _answered_author.user_id == _answered.author_id)
        .where(*conditions)
        .order_by(*order_by)
        .limit(limit)
        .execution_options(populate_existing=True)
    )
    return [
        CommentRow(
            id=comment.id,
            article_id=comment.article_id,
            thread_id=comment.thread_id,
            author_name=author_name,
            reply_to_name=reply_to_name,
            body=comment.body,
            language=comment.language,
            status=comment.status,
            removed_for=comment.removed_for,
            created_at=comment.created_at,
            edited_at=comment.edited_at,
            like_count=likes,
            reply_count=replies,
        )
        for comment, author_name, reply_to_name, likes, replies in await session.execute(query)
    ]


async def story_article_ids(session: AsyncSession, story_id: int) -> list[int]:
    result = await session.scalars(
        select(Article.id).where(Article.story_cluster_id == story_id, Article.removed_at.is_(None))
    )
    return list(result.all())


async def count_conversation(
    session: AsyncSession, article_ids: list[int], *, languages: list[str]
) -> tuple[int, list[tuple[str, int]]]:
    """Every comment and reply a reader could open, in any language - the same
    number a card shows - and how many threads the languages leave out."""
    threads = func.count().filter(Comment.thread_id.is_(None), _SHOWN)
    rows = (
        await session.execute(
            select(Comment.language, func.count().filter(shown_comment()), threads)
            .where(Comment.article_id.in_(article_ids))
            .group_by(Comment.language)
            .order_by(threads.desc(), Comment.language)
        )
    ).all()
    return (
        sum(shown for _, shown, _ in rows),
        [(code, number) for code, _, number in rows if number and code not in languages],
    )


async def list_threads(
    session: AsyncSession,
    article_ids: list[int],
    *,
    languages: list[str],
    by_score: bool,
    after: tuple[int, int] | None,
    limit: int,
) -> list[CommentRow]:
    conditions = [
        Comment.article_id.in_(article_ids),
        Comment.thread_id.is_(None),
        Comment.language.in_(languages),
        _SHOWN,
    ]
    score = _LIKES + _REPLIES
    if after is not None:
        conditions.append(tuple_(score, Comment.id) < after if by_score else Comment.id < after[1])
    order = (score.desc(), Comment.id.desc()) if by_score else (Comment.id.desc(),)
    return await _rows(session, *conditions, order_by=order, limit=limit)


async def list_replies(
    session: AsyncSession,
    thread_id: int,
    *,
    languages: list[str],
    after_id: int | None,
    limit: int,
) -> list[CommentRow]:
    """Oldest first, so a thread reads as a conversation."""
    conditions = [
        Comment.thread_id == thread_id,
        Comment.status == "visible",
        Comment.language.in_(languages),
    ]
    if after_id is not None:
        conditions.append(Comment.id > after_id)
    return await _rows(session, *conditions, order_by=(Comment.id.asc(),), limit=limit)


async def list_own(
    session: AsyncSession, article_ids: list[int], author_id: UUID, *, limit: int
) -> list[CommentRow]:
    return await _rows(
        session,
        Comment.article_id.in_(article_ids),
        Comment.author_id == author_id,
        Comment.status != "deleted",
        order_by=(Comment.id.desc(),),
        limit=limit,
    )


async def get_own(session: AsyncSession, comment_id: int) -> CommentRow | None:
    rows = await _rows(session, Comment.id == comment_id, order_by=(Comment.id.asc(),), limit=1)
    return rows[0] if rows else None


async def count_other_replies(
    session: AsyncSession, thread_id: int, *, languages: list[str]
) -> list[tuple[str, int]]:
    """How many replies in a thread were left out, by language."""
    count = func.count()
    result = await session.execute(
        select(Comment.language, count)
        .where(
            Comment.thread_id == thread_id,
            Comment.status == "visible",
            Comment.language.notin_(languages),
        )
        .group_by(Comment.language)
        .order_by(count.desc(), Comment.language)
    )
    return [(language, number) for language, number in result]
