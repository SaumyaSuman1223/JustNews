from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from justnews_api.core import cache
from justnews_api.core.auth import optional_user, require_user
from justnews_api.core.db import get_beta_session, get_session
from justnews_api.repositories.comments import CommentRow
from justnews_api.services import comment_threads as threads
from justnews_api.services import comments as service
from justnews_api.services.auth import Principal

router = APIRouter(prefix="/v1", tags=["comments"])


class CommentAuthorOut(BaseModel):
    #: Null until the reader has chosen one.
    display_name: str | None
    blocked: bool


class CommentNameIn(BaseModel):
    # The service has the real rule; this only bounds what it is given.
    display_name: str = Field(max_length=200)


# Cache policy, both: never stored. The answer is one reader's own.
@router.get("/me/comment-author", response_model=CommentAuthorOut)
async def get_comment_author(
    principal: Principal = Depends(require_user),
    session: AsyncSession = Depends(get_beta_session),
) -> CommentAuthorOut:
    author = await service.get_author(session, principal.user_id)
    return CommentAuthorOut(
        display_name=author.display_name if author else None,
        blocked=author is not None and author.blocked_at is not None,
    )


@router.put("/me/comment-author", response_model=CommentAuthorOut)
async def set_comment_name(
    body: CommentNameIn,
    principal: Principal = Depends(require_user),
    session: AsyncSession = Depends(get_beta_session),
) -> CommentAuthorOut:
    author = await service.set_name(session, principal.user_id, body.display_name)
    return CommentAuthorOut(display_name=author.display_name, blocked=author.blocked_at is not None)


class CommentReportIn(BaseModel):
    reason: Literal["spam", "abuse", "hate", "false", "private", "illegal", "other"]


# Cache policy: a write, never stored. Says nothing about how many others have
# reported it, or whether this report was the one that hid it.
@router.post("/comments/{comment_id}/report", status_code=204)
async def report_comment(
    comment_id: int,
    body: CommentReportIn,
    principal: Principal = Depends(require_user),
    session: AsyncSession = Depends(get_beta_session),
) -> None:
    await service.report(
        session, user_id=principal.user_id, comment_id=comment_id, reason=body.reason
    )


class CommentOut(BaseModel):
    id: int
    article_id: int
    thread_id: int | None
    #: Null when the writer has deleted their account, or the comment.
    author_name: str | None
    reply_to_name: str | None
    body: str
    language: str
    created_at: datetime
    edited: bool
    deleted: bool
    like_count: int
    reply_count: int

    @classmethod
    def fields(cls, row: CommentRow) -> dict[str, Any]:
        deleted = row.status == "deleted"
        return {
            "id": row.id,
            "article_id": row.article_id,
            "thread_id": row.thread_id,
            "author_name": None if deleted else row.author_name,
            "reply_to_name": row.reply_to_name,
            "body": row.body,
            "language": row.language,
            "created_at": row.created_at,
            "edited": row.edited_at is not None,
            "deleted": deleted,
            "like_count": row.like_count,
            "reply_count": row.reply_count,
        }


class OwnCommentOut(CommentOut):
    """The writer's own view: `held` and `removed` are told to nobody else."""

    status: Literal["visible", "held", "removed"]
    #: The rule it broke. Null too when it was removed before reasons were kept.
    removed_for: Literal["spam", "abuse", "hate", "false", "private", "illegal"] | None
    editable_until: datetime


class LanguageCountOut(BaseModel):
    language: str
    count: int


class CommentPageOut(BaseModel):
    items: list[CommentOut]
    next_cursor: str | None
    #: What was left out because the reader did not ask for its language.
    other_languages: list[LanguageCountOut]
    #: Comments and replies in every language; null for a page of replies.
    total: int | None = None


class OwnActivityOut(BaseModel):
    comments: list[OwnCommentOut]
    liked_ids: list[int]
    #: Here as well as at `/me/comment-author`, so that opening a conversation
    #: takes one request and not two.
    author: CommentAuthorOut


class CommentIn(BaseModel):
    # The service has the real rule; this only bounds what it is given.
    body: str = Field(max_length=10_000)
    language: str = Field(max_length=12)
    reply_to_id: int | None = None


class CommentEditIn(BaseModel):
    body: str = Field(max_length=10_000)


def _page_out(page: threads.CommentPage) -> dict[str, Any]:
    return CommentPageOut(
        items=[CommentOut(**CommentOut.fields(row)) for row in page.items],
        next_cursor=page.next_cursor,
        other_languages=[
            LanguageCountOut(language=language, count=count)
            for language, count in page.other_languages
        ],
        total=page.total,
    ).model_dump(mode="json")


def _own_out(row: CommentRow) -> OwnCommentOut:
    return OwnCommentOut.model_validate(
        {
            **CommentOut.fields(row),
            "status": row.status,
            "removed_for": row.removed_for,
            "editable_until": row.created_at + service.EDIT_WINDOW,
        }
    )


def _own_activity_out(own: threads.OwnActivity) -> OwnActivityOut:
    return OwnActivityOut(
        comments=[_own_out(row) for row in own.comments],
        liked_ids=own.reader.liked_ids,
        author=CommentAuthorOut(display_name=own.reader.display_name, blocked=own.reader.blocked),
    )


# Cache, all three lists: 15 s fresh and 15 s stale, shared by every reader, behind
# a check of the switch that is never cached - turning comments off, or an
# admin looking before they are on, must not wait for or fill anyone's cache
# with the wrong answer. A removed comment is therefore gone within 30 s.
@router.get("/articles/{article_id}/comments", response_model=CommentPageOut)
async def list_comments(
    article_id: int,
    languages: str = Query(examples=["en,es"]),
    sort: threads.Sort = "top",
    cursor: str | None = None,
    limit: int = Query(default=20, ge=1, le=50),
    principal: Principal | None = Depends(optional_user),
    session: AsyncSession = Depends(get_session),
) -> CommentPageOut:
    await service.require_visible_to(session, principal.user_id if principal else None)

    async def load(s: AsyncSession) -> dict[str, Any]:
        return _page_out(
            await threads.list_threads(
                s,
                await threads.article_scope(s, article_id),
                languages=languages,
                sort=sort,
                cursor=cursor,
                limit=limit,
            )
        )

    key = f"comments:{article_id}:{sort}:{languages}:{limit}:{cursor or ''}"
    return CommentPageOut.model_validate(
        await cache.read_through(key, ttl=15, stale=15, session=session, load=load)
    )


@router.get("/stories/{story_id}/comments", response_model=CommentPageOut)
async def list_story_comments(
    story_id: int,
    languages: str = Query(examples=["en,es"]),
    sort: threads.Sort = "top",
    cursor: str | None = None,
    limit: int = Query(default=20, ge=1, le=50),
    principal: Principal | None = Depends(optional_user),
    session: AsyncSession = Depends(get_session),
) -> CommentPageOut:
    """The comments on every article in the story."""
    await service.require_visible_to(session, principal.user_id if principal else None)

    async def load(s: AsyncSession) -> dict[str, Any]:
        return _page_out(
            await threads.list_threads(
                s,
                await threads.story_scope(s, story_id),
                languages=languages,
                sort=sort,
                cursor=cursor,
                limit=limit,
            )
        )

    key = f"story-comments:{story_id}:{sort}:{languages}:{limit}:{cursor or ''}"
    return CommentPageOut.model_validate(
        await cache.read_through(key, ttl=15, stale=15, session=session, load=load)
    )


@router.get("/comments/{comment_id}/replies", response_model=CommentPageOut)
async def list_replies(
    comment_id: int,
    languages: str = Query(examples=["en,es"]),
    cursor: str | None = None,
    limit: int = Query(default=20, ge=1, le=50),
    principal: Principal | None = Depends(optional_user),
    session: AsyncSession = Depends(get_session),
) -> CommentPageOut:
    await service.require_visible_to(session, principal.user_id if principal else None)

    async def load(s: AsyncSession) -> dict[str, Any]:
        return _page_out(
            await threads.list_replies(
                s, comment_id, languages=languages, cursor=cursor, limit=limit
            )
        )

    key = f"replies:{comment_id}:{languages}:{limit}:{cursor or ''}"
    return CommentPageOut.model_validate(
        await cache.read_through(key, ttl=15, stale=15, session=session, load=load)
    )


# Cache policy for everything below: never stored.
@router.get("/articles/{article_id}/comments/mine", response_model=OwnActivityOut)
async def list_own_comments(
    article_id: int,
    principal: Principal = Depends(require_user),
    session: AsyncSession = Depends(get_beta_session),
) -> OwnActivityOut:
    await service.require_visible_to(session, principal.user_id)
    scope = await threads.article_scope(session, article_id)
    return _own_activity_out(await threads.own_activity(session, scope, principal.user_id))


@router.get("/stories/{story_id}/comments/mine", response_model=OwnActivityOut)
async def list_own_story_comments(
    story_id: int,
    principal: Principal = Depends(require_user),
    session: AsyncSession = Depends(get_beta_session),
) -> OwnActivityOut:
    await service.require_visible_to(session, principal.user_id)
    scope = await threads.story_scope(session, story_id)
    return _own_activity_out(await threads.own_activity(session, scope, principal.user_id))


@router.post("/articles/{article_id}/comments", response_model=OwnCommentOut, status_code=201)
async def post_comment(
    article_id: int,
    body: CommentIn,
    principal: Principal = Depends(require_user),
    session: AsyncSession = Depends(get_beta_session),
) -> OwnCommentOut:
    return _own_out(
        await service.post(
            session,
            user_id=principal.user_id,
            article_id=article_id,
            body=body.body,
            language=body.language,
            reply_to_id=body.reply_to_id,
        )
    )


@router.patch("/comments/{comment_id}", response_model=OwnCommentOut)
async def edit_comment(
    comment_id: int,
    body: CommentEditIn,
    principal: Principal = Depends(require_user),
    session: AsyncSession = Depends(get_beta_session),
) -> OwnCommentOut:
    return _own_out(
        await service.edit(
            session, user_id=principal.user_id, comment_id=comment_id, body=body.body
        )
    )


@router.delete("/comments/{comment_id}", status_code=204)
async def delete_comment(
    comment_id: int,
    principal: Principal = Depends(require_user),
    session: AsyncSession = Depends(get_beta_session),
) -> None:
    await service.delete(session, user_id=principal.user_id, comment_id=comment_id)


@router.put("/comments/{comment_id}/like", status_code=204)
async def like_comment(
    comment_id: int,
    principal: Principal = Depends(require_user),
    session: AsyncSession = Depends(get_beta_session),
) -> None:
    await service.like(session, user_id=principal.user_id, comment_id=comment_id)


@router.delete("/comments/{comment_id}/like", status_code=204)
async def unlike_comment(
    comment_id: int,
    principal: Principal = Depends(require_user),
    session: AsyncSession = Depends(get_beta_session),
) -> None:
    await service.unlike(session, user_id=principal.user_id, comment_id=comment_id)
