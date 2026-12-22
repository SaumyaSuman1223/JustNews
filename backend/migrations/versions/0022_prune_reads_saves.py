"""the retention job may see which articles are saved

Revision ID: 0022_prune_reads_saves
Revises: 0021_user_vectors
Create Date: 2026-12-22

`justnews-ingest prune` deletes articles past the retention window, and a
save goes with its article. It now leaves saved articles alone, which means
reading every reader's saves. Like the jobs of migration 0021 it says what it
is with `app.job`; this policy lets it read that one table and change nothing.
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0022_prune_reads_saves"
down_revision: str | None = "0021_user_vectors"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "CREATE POLICY user_saves_prune_job ON user_saves "
        "FOR SELECT USING (current_setting('app.job', true) = 'prune')"
    )


def downgrade() -> None:
    op.execute("DROP POLICY user_saves_prune_job ON user_saves")
