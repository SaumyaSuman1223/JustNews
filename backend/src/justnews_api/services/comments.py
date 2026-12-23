"""Comments and replies (ADR 0022)."""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from justnews_api.repositories import comments as repo
from justnews_api.repositories import content as content_repo
from justnews_api.repositories import flags as flags_repo
from justnews_api.repositories import users as users_repo
from justnews_api.services.comment_words import has_listed_word
from justnews_core.db import set_current_user, set_job
from justnews_core.errors import (
    AuthorizationError,
    ConflictError,
    NotFoundError,
    QuotaExceededError,
    ValidationError,
)
from justnews_core.language import normalise_language_code
from justnews_core.models import Comment, CommentAuthor
from justnews_core.text import normalise_text

MIN_NAME_LENGTH = 3
MAX_NAME_LENGTH = 30
_NAME_PUNCTUATION = frozenset(" ._-'")
#: Invisible, but needed to write some Hindi conjuncts.
_JOINERS = frozenset("\u200c\u200d")
#: Names a reader would take for the site speaking.
_RESERVED = frozenset(
    {"admin", "administrator", "moderator", "mod", "staff", "support", "editor", "official"}
)

#: One comment per this long, so a reply storm needs more than a script.
POST_INTERVAL = timedelta(seconds=15)
POSTS_PER_DAY = 30
POSTS_PER_DAY_NEW_ACCOUNT = 5
NEW_ACCOUNT_AGE = timedelta(days=1)

MAX_BODY_LENGTH = 2000
EDIT_WINDOW = timedelta(minutes=15)
_BLANK_LINES = re.compile(r"\n[ \t]*(?:\n[ \t]*)+")

#: What the rules page says is removed, so a removal always names a rule.
REMOVAL_REASONS = ("spam", "abuse", "hate", "false", "private", "illegal")
REPORT_REASONS = (*REMOVAL_REASONS, "other")
#: This many readers reporting a comment hides it until an admin decides.
REPORTS_TO_HOLD = 3

# Short endings such as .in and .me only count before a slash: "the end.In my
# view" is a missing space, not a link.
_LINK = re.compile(
    r"://|\bwww\.|\b[\w-]+\.(?:com|net|org|info|biz|io|ru|xyz|top|shop|site|online|ly|gg)\b"
    r"|\b[\w-]+\.[a-z]{2,}/\S",
    re.IGNORECASE,
)


def name_key(display_name: str) -> str:
    """The name folded for comparison: "Ana Ruiz", "ana.ruiz" and "ANA RUIZ"
    are one name."""
    folded = unicodedata.normalize("NFKC", display_name).casefold()
    return "".join(c for c in folded if c not in _NAME_PUNCTUATION and c not in _JOINERS)


def validate_name(raw: str) -> tuple[str, str]:
    """The name as it will be shown, and its key."""
    name = normalise_text(raw)
    if not MIN_NAME_LENGTH <= len(name) <= MAX_NAME_LENGTH:
        raise ValidationError(f"A name has {MIN_NAME_LENGTH} to {MAX_NAME_LENGTH} characters.")
    # Letters, combining marks (Hindi vowels are marks) and digits, in any script.
    if not all(
        unicodedata.category(c)[0] in "LMN" or c in _NAME_PUNCTUATION or c in _JOINERS for c in name
    ):
        raise ValidationError("A name can use letters, numbers, spaces and . _ - '")
    key = name_key(name)
    if not any(unicodedata.category(c)[0] == "L" for c in key):
        raise ValidationError("A name needs at least one letter.")
    if key in _RESERVED or "justnews" in key:
        raise ValidationError("That name is reserved.")
    if has_listed_word(name):
        raise ValidationError("Please choose another name.")
    return name, key


async def get_author(session: AsyncSession, user_id: UUID) -> CommentAuthor | None:
    return await repo.get_author(session, user_id)


async def set_name(session: AsyncSession, user_id: UUID, raw: str) -> CommentAuthor:
    name, key = validate_name(raw)
    try:
        # Its own savepoint, so a taken name leaves the request's transaction usable.
        async with session.begin_nested():
            await repo.set_author_name(session, user_id, display_name=name, name_key=key)
    except IntegrityError as exc:
        raise ConflictError("Someone already uses that name.") from exc
    author = await repo.get_author(session, user_id)
    if author is None:
        raise RuntimeError("comment author missing straight after it was written")
    return author


async def require_visible_to(session: AsyncSession, user_id: UUID | None) -> None:
    """While the `comments` switch is off, only admins may know they exist."""
    # Unlike other flags, no row means off: this one hides unreviewed text.
    if await flags_repo.is_enabled(session, "comments", default=False):
        return
    profile = None
    if user_id is not None:
        # A profile can be read only by its owner, and a public read has not
        # said who is asking.
        await set_current_user(session, str(user_id))
        profile = await users_repo.get_profile(session, user_id)
    if profile is None or profile.role != "admin":
        raise NotFoundError("Comments are not available.")


async def require_may_post(session: AsyncSession, user_id: UUID) -> CommentAuthor:
    """The author, locked until the transaction ends, or the reason not.

    Counted in Postgres rather than by the Redis limiter, which lets requests
    through when Redis is down: right for reading, wrong for this."""
    if not await flags_repo.is_enabled(session, "comments_posting", default=False):
        raise AuthorizationError("New comments are switched off for now.")
    author = await repo.lock_author(session, user_id)
    if author is None:
        raise ConflictError("Choose a name before commenting.")
    if author.blocked_at is not None:
        raise AuthorizationError("You can no longer comment.")
    history = await repo.posting_history(
        session, user_id, short=POST_INTERVAL, new_account=NEW_ACCOUNT_AGE
    )
    if history.since_short:
        raise QuotaExceededError(
            "Wait a few seconds before commenting again.", details={"limit": "interval"}
        )
    allowed = POSTS_PER_DAY_NEW_ACCOUNT if history.account_is_new else POSTS_PER_DAY
    if history.since_day >= allowed:
        raise QuotaExceededError(
            "That is all the comments you can post today.", details={"limit": "day"}
        )
    return author


async def reason_to_hold(
    session: AsyncSession, user_id: UUID, body: str, *, editing: int | None = None
) -> str | None:
    """Why a comment waits for review, or None to show it at once."""
    if has_listed_word(body):
        return "words"
    if _LINK.search(body):
        return "link"
    has_visible, has_written = await repo.has_visible_and_written(
        session, user_id, body, besides=editing
    )
    if has_written:
        return "repeat"
    if has_visible:
        return None
    # Until one of theirs has been approved, not merely posted. An admin is
    # the person who would approve it.
    profile = await users_repo.get_profile(session, user_id)
    return None if profile is not None and profile.role == "admin" else "first"


async def report(session: AsyncSession, *, user_id: UUID, comment_id: int, reason: str) -> None:
    if reason not in REPORT_REASONS:
        raise ValidationError(f"reason must be one of {REPORT_REASONS}.")
    await require_visible_to(session, user_id)
    comment = await _shown_comment(session, comment_id)
    if comment.author_id == user_id:
        raise ValidationError("You cannot report your own comment.")
    await repo.add_report(session, comment_id=comment_id, user_id=user_id, reason=reason)

    # The one change a reader makes to someone else's comment (migration 0023).
    # Locked before counting, so reports arriving together are all counted.
    await set_job(session, "comment-report")
    locked = await repo.lock_comment(session, comment_id)
    if (
        locked is not None
        and locked.status == "visible"
        and await repo.count_open_reports(session, comment_id) >= REPORTS_TO_HOLD
    ):
        locked.status = "held"
        locked.held_for = "reports"
        await session.flush()
    await set_job(session, "")


def clean_body(raw: str) -> str:
    """The text as it will be stored: plain, with at most one blank line in a
    row, and without invisible characters that reorder or hide text. The
    joiners some Hindi words need are kept."""
    text = unicodedata.normalize("NFC", raw.replace("\r\n", "\n").replace("\r", "\n"))
    text = "".join(
        c
        for c in text
        if c in "\n\t" or c in _JOINERS or unicodedata.category(c) not in ("Cc", "Cf", "Cs", "Co")
    )
    text = _BLANK_LINES.sub("\n\n", text).strip()
    # A comment of joiners alone would show as nothing.
    if not text.strip("\u200c\u200d \n\t") or len(text) > MAX_BODY_LENGTH:
        raise ValidationError(f"A comment has 1 to {MAX_BODY_LENGTH} characters.")
    return text


async def _shown_comment(session: AsyncSession, comment_id: int) -> Comment:
    comment = await repo.get_comment(session, comment_id)
    if comment is None or comment.status != "visible":
        raise NotFoundError(f"No comment with id {comment_id}.")
    return comment


async def post(
    session: AsyncSession,
    *,
    user_id: UUID,
    article_id: int,
    body: str,
    language: str,
    reply_to_id: int | None,
) -> repo.CommentRow:
    await require_visible_to(session, user_id)
    text = clean_body(body)
    code = normalise_language_code(language)
    if code is None:
        raise ValidationError(f"Not a language code: {language!r}")
    if await content_repo.get_article(session, article_id) is None:
        raise NotFoundError(f"No article with id {article_id}.")
    thread_id = None
    if reply_to_id is not None:
        answered = await _shown_comment(session, reply_to_id)
        if answered.article_id != article_id:
            raise ValidationError("That comment is on another article.")
        # Two levels only: answering a reply adds to the same thread.
        thread_id = answered.thread_id or answered.id
    await require_may_post(session, user_id)
    comment = await repo.add_comment(
        session,
        article_id=article_id,
        author_id=user_id,
        thread_id=thread_id,
        reply_to_id=reply_to_id,
        body=text,
        language=code,
        held_for=await reason_to_hold(session, user_id, text),
    )
    return await _own_row(session, comment.id)


async def _own_row(session: AsyncSession, comment_id: int) -> repo.CommentRow:
    row = await repo.get_own(session, comment_id)
    if row is None:
        raise RuntimeError("comment missing straight after it was written")
    return row


async def _lock_own(session: AsyncSession, user_id: UUID, comment_id: int) -> Comment:
    comment = await repo.get_comment(session, comment_id)
    # Someone else's is "not found" too: held ones must not be discoverable.
    if comment is None or comment.author_id != user_id or comment.status == "deleted":
        raise NotFoundError(f"No comment of yours with id {comment_id}.")
    locked = await repo.lock_comment(session, comment_id)
    if locked is None or locked.status == "deleted":
        raise NotFoundError(f"No comment of yours with id {comment_id}.")
    return locked


async def edit(
    session: AsyncSession, *, user_id: UUID, comment_id: int, body: str
) -> repo.CommentRow:
    await require_visible_to(session, user_id)
    text = clean_body(body)
    if not await flags_repo.is_enabled(session, "comments_posting", default=False):
        raise AuthorizationError("Comments cannot be changed for now.")
    author = await repo.get_author(session, user_id)
    if author is None or author.blocked_at is not None:
        raise AuthorizationError("You can no longer comment.")
    comment = await _lock_own(session, user_id, comment_id)
    if comment.status == "removed":
        raise ConflictError("This comment was removed and cannot be edited.")
    if datetime.now(UTC) - comment.created_at > EDIT_WINDOW:
        raise ConflictError("A comment can be edited for 15 minutes.")
    if text != comment.body:
        if comment.status == "visible":
            # Or an approved comment could be turned into anything.
            held_for = await reason_to_hold(session, user_id, text, editing=comment_id)
            if held_for is not None:
                comment.status, comment.held_for = "held", held_for
        comment.body = text
        comment.edited_at = datetime.now(UTC)
        await session.flush()
    return await _own_row(session, comment_id)


async def delete(session: AsyncSession, *, user_id: UUID, comment_id: int) -> None:
    """Always allowed, blocked or switched off: the text is the writer's. The
    row stays, empty, so the replies under it still make sense."""
    comment = await _lock_own(session, user_id, comment_id)
    comment.status, comment.body = "deleted", ""
    comment.held_for = comment.removed_for = None
    await session.flush()


async def like(session: AsyncSession, *, user_id: UUID, comment_id: int) -> None:
    await require_visible_to(session, user_id)
    await _shown_comment(session, comment_id)
    await repo.add_like(session, comment_id, user_id)


async def unlike(session: AsyncSession, *, user_id: UUID, comment_id: int) -> None:
    await repo.remove_like(session, comment_id, user_id)
