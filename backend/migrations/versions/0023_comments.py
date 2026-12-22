"""comments: tables, access rules and switches

Revision ID: 0023_comments
Revises: 0022_prune_reads_saves
Create Date: 2026-12-22

The groundwork of ADR 0022. Nothing writes comments yet, and both sides of the
feature start behind a flag: `comments` shows them, `comments_posting` accepts
new ones.

A public name lives in `comment_authors`, not on `user_profiles`: a profile is
readable by its owner alone, and a name has to be readable by everyone.

Likes and replies are counted when read. A stored count would have to be
updated by people who may not update the comment.

`app.job = 'comment-report'` is the one step a reader takes on someone else's
comment: the report that brings it to the limit holds it for review.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0023_comments"
down_revision: str | None = "0022_prune_reads_saves"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("comment_authors", "comments", "comment_likes", "comment_reports")

ME = "NULLIF(current_setting('app.user_id', true), '')::uuid"
ADMIN = "is_current_user_admin()"
REPORTING = "current_setting('app.job', true) = 'comment-report'"
PRUNING = "current_setting('app.job', true) = 'prune'"


def _created_at() -> sa.Column[object]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


def create_tables() -> None:
    op.create_table(
        "comment_authors",
        sa.Column(
            "user_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("user_profiles.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("display_name", sa.String(30), nullable=False),
        sa.Column("name_key", sa.String(60), nullable=False),
        sa.Column("blocked_at", sa.DateTime(timezone=True)),
        _created_at(),
        sa.UniqueConstraint("name_key", name="uq_comment_authors_name_key"),
    )
    op.create_table(
        "comments",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "article_id",
            sa.BigInteger(),
            sa.ForeignKey("articles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "author_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("comment_authors.user_id", ondelete="SET NULL"),
        ),
        sa.Column("thread_id", sa.BigInteger(), sa.ForeignKey("comments.id", ondelete="CASCADE")),
        sa.Column(
            "reply_to_id", sa.BigInteger(), sa.ForeignKey("comments.id", ondelete="SET NULL")
        ),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("language", sa.String(12), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.Column("held_for", sa.String(20)),
        _created_at(),
        sa.Column("edited_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status in ('visible', 'held', 'removed', 'deleted')", name="ck_comments_status"
        ),
        sa.CheckConstraint("char_length(body) <= 2000", name="ck_comments_body_length"),
        sa.CheckConstraint("(status = 'deleted') = (body = '')", name="ck_comments_deleted_empty"),
    )
    op.create_index("ix_comments_article", "comments", ["article_id", sa.text("id DESC")])
    op.create_index("ix_comments_thread", "comments", ["thread_id", "id"])
    op.create_index("ix_comments_author", "comments", ["author_id", sa.text("created_at DESC")])
    op.create_index(
        "ix_comments_held", "comments", ["id"], postgresql_where=sa.text("status = 'held'")
    )
    op.create_table(
        "comment_likes",
        sa.Column(
            "comment_id",
            sa.BigInteger(),
            sa.ForeignKey("comments.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("user_profiles.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        _created_at(),
    )
    op.create_index("ix_comment_likes_user", "comment_likes", ["user_id"])
    op.create_table(
        "comment_reports",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column(
            "comment_id",
            sa.BigInteger(),
            sa.ForeignKey("comments.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.UUID(as_uuid=True),
            sa.ForeignKey("user_profiles.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("reason", sa.String(10), nullable=False),
        _created_at(),
        sa.Column("reviewed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "reason in ('spam', 'abuse', 'hate', 'false', 'other')",
            name="ck_comment_reports_reason",
        ),
        sa.UniqueConstraint("comment_id", "user_id", name="uq_comment_reports_comment_user"),
    )
    op.create_index("ix_comment_reports_user", "comment_reports", ["user_id"])


def apply_access_rules() -> None:
    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        # Supabase serves the public schema over its own API to anyone with
        # the site's public key. These tables are reached through ours only.
        op.execute(
            f"""
            DO $$
            DECLARE r text;
            BEGIN
                FOR r IN SELECT rolname FROM pg_roles
                         WHERE rolname IN ('anon', 'authenticated')
                LOOP
                    EXECUTE format('REVOKE ALL ON {table} FROM %I', r);
                END LOOP;
            END $$
            """
        )

    rules = {
        "comment_authors": (
            ("read", "SELECT", "USING (true)"),
            ("insert", "INSERT", f"WITH CHECK (user_id = {ME})"),
            ("update", "UPDATE", f"USING (user_id = {ME} OR {ADMIN})"),
        ),
        "comments": (
            (
                "read",
                "SELECT",
                f"USING (status IN ('visible', 'deleted') OR author_id = {ME} OR {ADMIN} "
                f"OR {REPORTING} OR {PRUNING})",
            ),
            ("insert", "INSERT", f"WITH CHECK (author_id = {ME})"),
            ("update", "UPDATE", f"USING (author_id = {ME} OR {ADMIN} OR {REPORTING})"),
        ),
        "comment_likes": (
            ("read", "SELECT", "USING (true)"),
            ("insert", "INSERT", f"WITH CHECK (user_id = {ME})"),
            ("delete", "DELETE", f"USING (user_id = {ME})"),
        ),
        "comment_reports": (
            ("read", "SELECT", f"USING (user_id = {ME} OR {ADMIN} OR {REPORTING})"),
            ("insert", "INSERT", f"WITH CHECK (user_id = {ME})"),
            ("update", "UPDATE", f"USING ({ADMIN})"),
        ),
    }
    for table, policies in rules.items():
        for name, action, rule in policies:
            op.execute(f"CREATE POLICY {table}_{name} ON {table} FOR {action} {rule}")


def upgrade() -> None:
    create_tables()
    apply_access_rules()
    op.execute(
        """
        INSERT INTO feature_flags (key, enabled, description) VALUES
        ('comments', false,
         'Shows comments to everyone. Off, only admins see them.'),
        ('comments_posting', true,
         'Accepts new comments and replies. Off, the existing ones can still be read.')
        """
    )


def downgrade() -> None:
    op.execute("DELETE FROM feature_flags WHERE key IN ('comments', 'comments_posting')")
    for table in reversed(TABLES):
        op.drop_table(table)
