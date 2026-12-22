"""Tests for the retention window and for giving its space back."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from justnews_testing.factories import make_article, make_source, make_topic
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from justnews_core.models import Article, ArticleTopic, StoryCluster
from justnews_core.settings import Settings
from justnews_ingestion import retention


def _days_ago(days: int) -> datetime:
    return datetime.now(UTC) - timedelta(days=days)


async def _titles(session: AsyncSession) -> set[str]:
    return set((await session.scalars(select(Article.title))).all())


class TestPrune:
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
