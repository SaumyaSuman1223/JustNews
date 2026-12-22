"""Tests for the retention window and for giving its space back."""

from __future__ import annotations

import importlib.util
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from justnews_testing.factories import make_article, make_source, make_topic
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from justnews_core.models import Article, ArticleTopic, Comment, StoryCluster, UserProfile, UserSave
from justnews_core.settings import Settings
from justnews_ingestion import retention


def _days_ago(days: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=days)


async def _titles(session: AsyncSession) -> set[str]:
    return set((await session.scalars(select(Article.title))).all())


MIGRATION = Path(__file__).parents[3] / "backend/migrations/versions/0022_prune_reads_saves.py"


def _sync_engine(database: str) -> sa.Engine:
    return sa.create_engine(str(Settings(database_url=database).sync_database_url))  # type: ignore[arg-type]


def _apply(connection: sa.Connection, step: str) -> None:
    """Run one step of migration 0022 itself, not a copy of its SQL."""
    spec = importlib.util.spec_from_file_location("migration_0022", MIGRATION)
    assert spec and spec.loader
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with Operations.context(MigrationContext.configure(connection)):
        getattr(migration, step)()


@pytest.fixture
def forced_rls(database: str, truncate: None) -> Iterator[None]:
    """Row-level security on saves, which the test schema is built without."""
    engine = _sync_engine(database)
    with engine.begin() as connection:
        connection.execute(
            text(
                "DO $$ BEGIN CREATE ROLE rls_checked; "
                "EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$"
            )
        )
        connection.execute(text("GRANT ALL ON ALL TABLES IN SCHEMA public TO rls_checked"))
        connection.execute(text("ALTER TABLE user_saves ENABLE ROW LEVEL SECURITY"))
    yield
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE user_saves DISABLE ROW LEVEL SECURITY"))
    engine.dispose()


@pytest.fixture
async def restricted(database: str, forced_rls: None) -> AsyncIterator[AsyncSession]:
    """A session whose user the policies apply to: the test server's own is a
    superuser, who sees everything whatever they say."""
    engine = create_async_engine(
        database,
        poolclass=sa.pool.NullPool,
        connect_args={"server_settings": {"role": "rls_checked"}},
    )
    async with AsyncSession(engine) as session:
        yield session
    await engine.dispose()


async def _save_one_of_two_old_articles(session: AsyncSession) -> None:
    source = await make_source(session)
    saved = await make_article(session, source, title="Saved", published_at=_days_ago(200))
    await make_article(session, source, title="Old", published_at=_days_ago(200))
    reader = UserProfile(id=uuid4())
    session.add(reader)
    await session.flush()
    session.add(UserSave(user_id=reader.id, article_id=saved.id))
    await session.commit()


class TestPrune:
    async def test_a_saved_article_stays(
        self, session: AsyncSession, database: str, restricted: AsyncSession
    ) -> None:
        await _save_one_of_two_old_articles(session)
        engine = _sync_engine(database)
        with engine.begin() as connection:
            _apply(connection, "upgrade")
        try:
            # Without saying which job it is, it sees no saves at all.
            assert await restricted.scalar(select(func.count()).select_from(UserSave)) == 0
            result = await retention.prune(restricted, Settings(database_url=database))  # type: ignore[arg-type]
        finally:
            await restricted.rollback()
            with engine.begin() as connection:
                _apply(connection, "downgrade")
            engine.dispose()

        assert result.articles_deleted == 1
        assert await _titles(session) == {"Saved"}

    async def test_an_article_stays_while_people_are_commenting_on_it(
        self, session: AsyncSession, database: str
    ) -> None:
        source = await make_source(session)
        for title, status in (
            ("Talked about", "visible"),
            ("Waiting", "held"),
            ("Gone", "deleted"),
        ):
            article = await make_article(session, source, title=title, published_at=_days_ago(200))
            body = "" if status == "deleted" else "A comment"
            session.add(Comment(article_id=article.id, body=body, language="en", status=status))
        await session.commit()
        await retention.prune(session, Settings(database_url=database))  # type: ignore[arg-type]
        assert await _titles(session) == {"Talked about", "Waiting"}

    async def test_deletes_nothing_when_saves_are_hidden_from_it(
        self, session: AsyncSession, database: str, restricted: AsyncSession
    ) -> None:
        await _save_one_of_two_old_articles(session)
        with pytest.raises(RuntimeError, match="0022"):
            await retention.prune(restricted, Settings(database_url=database))  # type: ignore[arg-type]
        await restricted.rollback()
        assert await _titles(session) == {"Saved", "Old"}

    async def test_deletes_past_the_window_across_batches(
        self, session: AsyncSession, database: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(retention, "PRUNE_BATCH", 2)
        topic = await make_topic(session)
        source = await make_source(session)
        for n in range(5):
            old = await make_article(session, source, title=f"Old {n}", published_at=_days_ago(91))
            session.add(ArticleTopic(article_id=old.id, topic_id=topic.id, assigned_by="mapping"))
        await make_article(session, source, title="Inside", published_at=_days_ago(89))
        await session.commit()

        result = await retention.prune(session, Settings(database_url=database))  # type: ignore[arg-type]

        assert result.articles_deleted == 5
        assert await _titles(session) == {"Inside"}
        assert await session.scalar(select(func.count()).select_from(ArticleTopic)) == 0

    async def test_only_an_emptied_cluster_goes(self, session: AsyncSession, database: str) -> None:
        source = await make_source(session)
        old = await make_article(session, source, title="Old", published_at=_days_ago(120))
        kept = await make_article(session, source, title="Kept", published_at=_days_ago(1))
        clusters = [
            StoryCluster(title=a.title, first_seen_at=a.published_at, last_seen_at=a.published_at)
            for a in (old, kept)
        ]
        session.add_all(clusters)
        await session.flush()
        old.story_cluster_id, kept.story_cluster_id = clusters[0].id, clusters[1].id
        kept_id = clusters[1].id
        await session.commit()

        result = await retention.prune(session, Settings(database_url=database))  # type: ignore[arg-type]

        assert result.clusters_deleted == 1
        assert (await session.scalars(select(StoryCluster.id))).all() == [kept_id]

    async def test_nothing_expired_deletes_nothing(
        self, session: AsyncSession, database: str
    ) -> None:
        await make_article(session, await make_source(session), title="Today")
        await session.commit()
        result = await retention.prune(session, Settings(database_url=database))  # type: ignore[arg-type]
        assert result.articles_deleted == 0
        assert await _titles(session) == {"Today"}


class TestReclaim:
    async def test_rebuilds_every_index_and_keeps_the_articles(
        self, session: AsyncSession, database: str
    ) -> None:
        source = await make_source(session)
        await make_article(session, source, title="Still here")
        await session.commit()

        result = await retention.reclaim(Settings(database_url=database))  # type: ignore[arg-type]

        assert "ix_articles_embedding_hnsw" in result["indexes"]
        assert all(sizes["after"] is not None for sizes in result["indexes"].values())
        assert await _titles(session) == {"Still here"}
        invalid = await session.scalar(
            text(
                "SELECT count(*) FROM pg_index "
                "WHERE indrelid = 'articles'::regclass AND NOT indisvalid"
            )
        )
        assert invalid == 0
