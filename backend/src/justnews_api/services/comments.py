"""Comments and replies (ADR 0022)."""

from __future__ import annotations

import unicodedata
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from justnews_api.repositories import comments as repo
from justnews_core.errors import ConflictError, ValidationError
from justnews_core.models import CommentAuthor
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
