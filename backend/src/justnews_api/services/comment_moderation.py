"""The review queue: what an admin sees and decides (ADR 0022).

Every read and decision here writes its own audit log row. The rows carry ids
and never the text of a comment, which has to be deletable.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from justnews_api.repositories import admin as admin_repo
from justnews_api.repositories import comments as repo
from justnews_api.services.comments import REMOVAL_REASONS
from justnews_api.services.cursor import decode_cursor, encode_cursor
from justnews_core.errors import ConflictError, NotFoundError, ValidationError
from justnews_core.models import CommentAuthor

DECISIONS = ("approve", "remove", "block")


@dataclass(frozen=True, slots=True)
class WaitingPage:
    items: list[repo.WaitingComment]
    next_cursor: str | None


async def list_queue(
    session: AsyncSession, *, admin_user_id: UUID, cursor: str | None, limit: int
) -> WaitingPage:
    after_id = decode_cursor(cursor)[1] if cursor else None
    rows = await repo.list_waiting(session, after_id=after_id, limit=limit + 1)
    items = rows[:limit]
    # Some of these nobody else can see, so looking is itself logged.
    await admin_repo.record_action(
        session, admin_user_id=admin_user_id, action="comment.view_queue"
    )
    more = len(rows) > limit
    return WaitingPage(
        items=items,
        next_cursor=encode_cursor(items[-1].created_at, items[-1].id) if more else None,
    )


async def decide(
    session: AsyncSession,
    *,
    admin_user_id: UUID,
    comment_id: int,
    decision: str,
    reason: str | None = None,
) -> str:
    """Approve, remove, or remove and block the writer. Works on any comment,
    held or not, so a decision can be reversed. A removal needs a reason, which
    its writer is told. Returns the new status."""
    if decision not in DECISIONS:
        raise ValidationError(f"decision must be one of {DECISIONS}.")
    if decision == "approve":
        reason = None
    elif reason not in REMOVAL_REASONS:
        raise ValidationError(f"A removal needs a reason: one of {REMOVAL_REASONS}.")
    comment = await repo.lock_comment(session, comment_id)
    if comment is None:
        raise NotFoundError(f"No comment with id {comment_id}.")
    if comment.status == "deleted":
        raise ConflictError("Its writer has already deleted this comment.")
    held_for = comment.held_for
    comment.status = "visible" if decision == "approve" else "removed"
    comment.held_for = None
    comment.removed_for = reason
    await session.flush()
    await repo.close_reports(session, comment_id)
    if decision == "block" and comment.author_id is not None:
        await repo.set_blocked(session, comment.author_id, blocked=True)
    await admin_repo.record_action(
        session,
        admin_user_id=admin_user_id,
        action=f"comment.{decision}",
        target_type="comment",
        target_id=str(comment_id),
        details={
            "held_for": held_for,
            "removed_for": reason,
            "author_id": str(comment.author_id) if comment.author_id else None,
        },
    )
    return comment.status


async def list_blocked(session: AsyncSession, *, limit: int = 100) -> list[CommentAuthor]:
    return await repo.list_blocked(session, limit=limit)


async def unblock(session: AsyncSession, *, admin_user_id: UUID, author_id: UUID) -> None:
    if not await repo.set_blocked(session, author_id, blocked=False):
        raise NotFoundError(f"No comment author with id {author_id}.")
    await admin_repo.record_action(
        session,
        admin_user_id=admin_user_id,
        action="comment_author.unblock",
        target_type="user",
        target_id=str(author_id),
    )
