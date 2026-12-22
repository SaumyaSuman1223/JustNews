from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from justnews_api.core.auth import require_user
from justnews_api.core.db import get_beta_session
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
    reason: Literal["spam", "abuse", "hate", "false", "other"]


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
