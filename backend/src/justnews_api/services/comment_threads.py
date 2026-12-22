"""Reading comments: threads on an article, replies, and the reader's own."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from justnews_api.repositories import comments as repo
from justnews_api.repositories import content as content_repo
from justnews_api.services.content import parse_languages
from justnews_api.services.cursor import decode_comment_cursor, encode_comment_cursor
from justnews_core.errors import NotFoundError, ValidationError

Sort = Literal["top", "newest"]

#: The most of one reader's own comments on one article that are sent back.
MAX_OWN = 100


@dataclass(frozen=True, slots=True)
class CommentPage:
    items: list[repo.CommentRow]
    next_cursor: str | None
    #: (language, count) of what the reader's languages left out.
    other_languages: list[tuple[str, int]]
    #: Comments and replies in every language. Not counted for a page of replies.
    total: int | None = None


@dataclass(frozen=True, slots=True)
class OwnActivity:
    comments: list[repo.CommentRow]
    liked_ids: list[int]


def _page(
    rows: list[repo.CommentRow],
    limit: int,
    others: list[tuple[str, int]],
    total: int | None = None,
) -> CommentPage:
    items = rows[:limit]
    more = len(rows) > limit
    return CommentPage(
        items=items,
        next_cursor=encode_comment_cursor(items[-1].score, items[-1].id) if more else None,
        other_languages=others,
        total=total,
    )


def _languages(raw: str) -> list[str]:
    codes = parse_languages(raw)
    if codes is None:
        raise ValidationError("languages is required.")
    return codes


async def article_scope(session: AsyncSession, article_id: int) -> list[int]:
    if await content_repo.get_article(session, article_id) is None:
        raise NotFoundError(f"No article with id {article_id}.")
    return [article_id]


async def story_scope(session: AsyncSession, story_id: int) -> list[int]:
    """Every report on the story: a comment belongs to one article, and a
    story page is where they are read together."""
    article_ids = await repo.story_article_ids(session, story_id)
    if not article_ids:
        raise NotFoundError(f"No story with id {story_id}.")
    return article_ids


async def list_threads(
    session: AsyncSession,
    article_ids: list[int],
    *,
    languages: str,
    sort: Sort,
    cursor: str | None,
    limit: int,
) -> CommentPage:
    """Top is likes plus replies, newest first among equals. A stated rule,
    not a model."""
    codes = _languages(languages)
    rows = await repo.list_threads(
        session,
        article_ids,
        languages=codes,
        by_score=sort == "top",
        after=decode_comment_cursor(cursor) if cursor else None,
        limit=limit + 1,
    )
    others = await repo.count_other_languages(
        session, languages=codes, article_ids=article_ids, thread_id=None
    )
    return _page(rows, limit, others, await repo.count_shown(session, article_ids))


async def list_replies(
    session: AsyncSession, thread_id: int, *, languages: str, cursor: str | None, limit: int
) -> CommentPage:
    codes = _languages(languages)
    thread = await repo.get_comment(session, thread_id)
    # Removing or holding a comment takes its thread with it; deleting does not.
    if (
        thread is None
        or thread.thread_id is not None
        or thread.status not in ("visible", "deleted")
        or await content_repo.get_article(session, thread.article_id) is None
    ):
        raise NotFoundError(f"No thread with id {thread_id}.")
    rows = await repo.list_replies(
        session,
        thread_id,
        languages=codes,
        after_id=decode_comment_cursor(cursor)[1] if cursor else None,
        limit=limit + 1,
    )
    others = await repo.count_other_languages(
        session, languages=codes, article_ids=[thread.article_id], thread_id=thread_id
    )
    return _page(rows, limit, others)


async def own_activity(session: AsyncSession, article_ids: list[int], user_id: UUID) -> OwnActivity:
    """What the shared, cached list cannot say: which comments are this
    reader's, held or removed ones included, and which they liked."""
    return OwnActivity(
        comments=await repo.list_own(session, article_ids, user_id, limit=MAX_OWN),
        liked_ids=await repo.liked_ids(session, article_ids, user_id),
    )
