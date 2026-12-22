"""Retention.

Supabase's free tier gives us 500 MB, and an ingestion job that runs every
fifteen minutes forever will fill it. The hot window is 90 days; older
articles are deleted, and clusters left with no articles go with them
(ADR 0003). An article a reader has saved stays for as long as it is saved,
and one people are commenting on stays with its conversation (ADR 0022).

``prune`` runs after every scheduled ingestion and stops the growth.
``reclaim`` is the occasional second half: a delete leaves the indexes at the
size they had grown to, and Supabase counts that size.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession, create_async_engine

from justnews_core.db import set_job
from justnews_core.logging import get_logger
from justnews_core.models import (
    Article,
    Comment,
    Issue,
    IssuePage,
    IssueSlot,
    StoryCluster,
    UserSave,
)
from justnews_core.settings import Settings

log = get_logger(__name__)

#: Rows per delete. Every statement has the client's ten-second limit
#: (``db_command_timeout_seconds``), and each article takes its topics,
#: impressions and page slots with it.
PRUNE_BATCH = 500

#: What the policy of migration 0022 calls this job.
JOB = "prune"

#: One index build. Long enough for the vector index on the free tier's
#: smallest machine, and still inside the workflow's own limit.
RECLAIM_STATEMENT_TIMEOUT_SECONDS = 20 * 60


@dataclass(frozen=True, slots=True)
class PruneResult:
    cutoff: datetime
    articles_deleted: int
    clusters_deleted: int
    issues_deleted: int = 0


async def prune(
    session: AsyncSession, settings: Settings, *, now: datetime | None = None
) -> PruneResult:
    """Delete what is past the window, committing after every batch, so an
    interrupted run keeps its progress and the next one carries on."""
    now = now or datetime.now(UTC)
    cutoff = now - timedelta(days=settings.article_retention_days)

    # Saves are hidden from a caller the policies do not know, and a hidden
    # save looks exactly like none. Better to delete nothing than to find out
    # that way that the migration has not run.
    saves_visible = await session.scalar(
        text(
            "SELECT NOT row_security_active('user_saves') OR EXISTS ("
            "SELECT 1 FROM pg_policies WHERE tablename = 'user_saves' "
            "AND policyname = 'user_saves_prune_job')"
        )
    )
    if not saves_visible:
        raise RuntimeError("prune cannot see which articles are saved: apply migration 0022")

    articles_deleted = 0
    while True:
        await set_job(session, JOB)  # for this transaction only
        expired = (
            select(Article.id)
            .where(
                Article.published_at < cutoff,
                ~select(UserSave.id).where(UserSave.article_id == Article.id).exists(),
                ~select(Comment.id)
                .where(Comment.article_id == Article.id, Comment.status.in_(("visible", "held")))
                .exists(),
            )
            .order_by(Article.published_at)
            .limit(PRUNE_BATCH)
        )
        batch: CursorResult[Any] = await session.execute(  # type: ignore[assignment]
            delete(Article)
            .where(Article.id.in_(expired))
            .execution_options(synchronize_session=False)
        )
        await session.commit()
        deleted = batch.rowcount or 0
        articles_deleted += deleted
        if deleted < PRUNE_BATCH:
            break

    orphan_clusters = select(StoryCluster.id).where(
        ~select(Article.id).where(Article.story_cluster_id == StoryCluster.id).exists()
    )
    clusters: CursorResult[Any] = await session.execute(  # type: ignore[assignment]
        delete(StoryCluster).where(StoryCluster.id.in_(orphan_clusters))
    )

    # An issue whose articles have aged out has nothing left to render - the
    # slots cascaded away with them. Aquila's archive is therefore bounded by
    # the retention window, and this is what stops it offering a back issue
    # that would open blank.
    empty_issues = select(Issue.id).where(
        ~select(IssueSlot.id)
        .join(IssuePage, IssuePage.id == IssueSlot.page_id)
        .where(IssuePage.issue_id == Issue.id)
        .exists()
    )
    issues: CursorResult[Any] = await session.execute(  # type: ignore[assignment]
        delete(Issue).where(Issue.id.in_(empty_issues))
    )

    await session.commit()

    result = PruneResult(cutoff, articles_deleted, clusters.rowcount or 0, issues.rowcount or 0)
    log.info(
        "retention_pruned",
        cutoff=cutoff.isoformat(),
        articles_deleted=result.articles_deleted,
        clusters_deleted=result.clusters_deleted,
        issues_deleted=result.issues_deleted,
    )
    return result


async def database_size_bytes(session: AsyncSession) -> int:
    """Current database size. Alert at 70% of the free-tier 500 MB."""
    return int(await session.scalar(text("SELECT pg_database_size(current_database())")) or 0)


async def article_count(session: AsyncSession) -> int:
    return int(await session.scalar(select(func.count()).select_from(Article)) or 0)


async def _article_index_sizes(connection: AsyncConnection) -> dict[str, int]:
    rows = await connection.execute(
        text(
            "SELECT c.relname, pg_relation_size(c.oid) FROM pg_index i "
            "JOIN pg_class c ON c.oid = i.indexrelid "
            "WHERE i.indrelid = 'articles'::regclass ORDER BY 2, 1"
        )
    )
    return {str(name): int(size) for name, size in rows}


async def reclaim(settings: Settings) -> dict[str, Any]:
    """Rebuild the indexes on ``articles`` at the size of the rows they hold.

    ``CONCURRENTLY``, one at a time, smallest first: the site goes on reading
    throughout, and at most one index exists twice. ``VACUUM FULL`` would
    also shrink the table, but locks every reader out of it and needs room
    for a second copy, which a full database does not have.

    Its own connection: neither statement may run in a transaction, and both
    outlast the ten seconds every other command gets.
    """
    timeout_ms = RECLAIM_STATEMENT_TIMEOUT_SECONDS * 1000
    engine = create_async_engine(
        str(settings.database_url),
        isolation_level="AUTOCOMMIT",
        connect_args={
            "timeout": settings.db_command_timeout_seconds,
            "command_timeout": RECLAIM_STATEMENT_TIMEOUT_SECONDS + 30,
        },
    )
    try:
        async with engine.connect() as connection:
            await connection.execute(text(f"SET statement_timeout = {timeout_ms}"))
            quote = connection.dialect.identifier_preparer.quote

            size = text("SELECT pg_database_size(current_database())")
            database_before = int(await connection.scalar(size) or 0)

            # An interrupted concurrent rebuild leaves an invalid copy behind,
            # named with this suffix: no use to a query, but it takes space.
            leftovers = await connection.scalars(
                text(
                    "SELECT c.relname FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                    "WHERE i.indrelid = 'articles'::regclass AND NOT i.indisvalid "
                    "AND c.relname ~ '_cc(new|old)[0-9]*$'"
                )
            )
            for name in leftovers.all():
                await connection.execute(text(f"DROP INDEX CONCURRENTLY {quote(name)}"))
                log.info("reclaim_dropped_leftover", index=name)

            before = await _article_index_sizes(connection)
            for name in before:
                await connection.execute(text(f"REINDEX INDEX CONCURRENTLY {quote(name)}"))
                log.info("reclaim_rebuilt", index=name)
            # After the rebuilds, which hold no trace of the deleted rows, so
            # this only has the table itself to clean.
            await connection.execute(text("VACUUM (ANALYZE) articles"))

            after = await _article_index_sizes(connection)
            return {
                "database_bytes_before": database_before,
                "database_bytes": int(await connection.scalar(size) or 0),
                "table_bytes": int(
                    await connection.scalar(text("SELECT pg_table_size('articles')")) or 0
                ),
                "indexes": {
                    name: {"before": size_before, "after": after.get(name)}
                    for name, size_before in before.items()
                },
            }
    finally:
        await engine.dispose()
