"""comments: why one was removed, and two more reasons to report

Revision ID: 0024_comment_removal_reasons
Revises: 0023_comments
Create Date: 2026-12-23

`removed_for` is told to the writer. It is empty for a comment removed before
this, and may be set only while the comment is removed.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0024_comment_removal_reasons"
down_revision: str | None = "0023_comments"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("comments", sa.Column("removed_for", sa.String(10)))
    op.create_check_constraint(
        "ck_comments_removed_for",
        "comments",
        "removed_for IS NULL OR (status = 'removed' AND removed_for IN "
        "('spam', 'abuse', 'hate', 'false', 'private', 'illegal'))",
    )
    op.drop_constraint("ck_comment_reports_reason", "comment_reports", type_="check")
    op.create_check_constraint(
        "ck_comment_reports_reason",
        "comment_reports",
        "reason in ('spam', 'abuse', 'hate', 'false', 'private', 'illegal', 'other')",
    )


def downgrade() -> None:
    op.execute("UPDATE comment_reports SET reason = 'other' WHERE reason IN ('private', 'illegal')")
    op.drop_constraint("ck_comment_reports_reason", "comment_reports", type_="check")
    op.create_check_constraint(
        "ck_comment_reports_reason",
        "comment_reports",
        "reason in ('spam', 'abuse', 'hate', 'false', 'other')",
    )
    op.drop_constraint("ck_comments_removed_for", "comments", type_="check")
    op.drop_column("comments", "removed_for")
