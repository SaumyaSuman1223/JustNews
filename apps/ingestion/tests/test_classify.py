"""Tests for the topic fallback rules and ``repair_topics``.

Both exist because of two production stories: an election report tagged
Sport (the Spanish "partido" is a party as often as a match, and a tie was
decided by the order of a dict), and a factory fire leading the Politics
page (every "World" feed claimed Politics as its section).
"""

from __future__ import annotations

from justnews_testing.factories import make_article, make_source, make_topic
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from justnews_core.models import ArticleTopic, Feed
from justnews_ingestion.classify import fallback_topics, repair_topics

POLITICS = "medtop:11000000"
SPORT = "medtop:15000000"
DISASTER = "medtop:03000000"


class TestFallbackTopics:
    def test_partido_is_not_sport(self) -> None:
        topics = fallback_topics(
            None,
            "Los demócratas se aseguran la mayor victoria en la Cámara",
            "La mayoría del partido, que también controla el Senado",
        )
        assert topics[0].topic_id == POLITICS
        assert topics[0].is_primary
        assert SPORT not in {t.topic_id for t in topics}

    def test_a_tie_keeps_both_and_names_neither_primary(self) -> None:
        # One Sport keyword ("league") and one Politics keyword ("minister").
        topics = fallback_topics(None, "Minister visits league final", None)
        assert {t.topic_id for t in topics} == {SPORT, POLITICS}
        assert not any(t.is_primary for t in topics)

    def test_a_clear_lead_is_primary(self) -> None:
        topics = fallback_topics(None, "Minister and voters back the coalition", None)
        assert topics[0].topic_id == POLITICS
        assert topics[0].is_primary
        assert topics[0].confidence == 0.45

    def test_a_feed_hint_still_wins(self) -> None:
        topics = fallback_topics(SPORT, "Minister and voters back the coalition", None)
        assert [(t.topic_id, t.assigned_by, t.is_primary) for t in topics] == [
            (SPORT, "feed_hint", True)
        ]


async def _topics_of(session: AsyncSession, article_id: int) -> set[tuple[str, bool, str]]:
    rows = await session.execute(
        select(ArticleTopic.topic_id, ArticleTopic.is_primary, ArticleTopic.assigned_by).where(
            ArticleTopic.article_id == article_id
        )
    )
    return {(topic_id, primary, by) for topic_id, primary, by in rows.all()}


class TestRepairTopics:
    async def _setup(self, session: AsyncSession) -> dict[str, int]:
        for topic_id, slug in ((POLITICS, "politics"), (SPORT, "sport"), (DISASTER, "disaster")):
            await make_topic(session, topic_id=topic_id, slug=slug)
        source = await make_source(session)
        # A "World" feed that no longer claims a topic.
        world = Feed(source_id=source.id, url="https://test.example/world", language="en")
        session.add(world)
        await session.flush()

        fire = await make_article(
            session, source, title="Factory fire leaves three dead", snippet="Workers evacuated"
        )
        fire.feed_id = world.id
        session.add(
            ArticleTopic(
                article_id=fire.id,
                topic_id=POLITICS,
                confidence=0.8,
                is_primary=True,
                assigned_by="feed_hint",
            )
        )
        mapped = await make_article(session, source, title="Minister resigns")
        session.add(
            ArticleTopic(
                article_id=mapped.id,
                topic_id=SPORT,
                confidence=0.95,
                is_primary=True,
                assigned_by="mapping",
            )
        )
        await session.commit()
        return {"fire": fire.id, "mapped": mapped.id}

    async def test_dry_run_reports_and_writes_nothing(self, session: AsyncSession) -> None:
        ids = await self._setup(session)
        result = await repair_topics(session, dry_run=True)
        assert result["changed"] == 1
        assert result["samples"][0]["article_id"] == ids["fire"]
        assert await _topics_of(session, ids["fire"]) == {(POLITICS, True, "feed_hint")}

    async def test_a_stale_feed_hint_is_replaced_by_the_rules(self, session: AsyncSession) -> None:
        ids = await self._setup(session)
        result = await repair_topics(session)
        await session.commit()
        assert result["changed"] == 1
        assert await _topics_of(session, ids["fire"]) == {(DISASTER, True, "classifier")}

    async def test_a_mapped_topic_is_never_touched(self, session: AsyncSession) -> None:
        ids = await self._setup(session)
        await repair_topics(session)
        await session.commit()
        assert await _topics_of(session, ids["mapped"]) == {(SPORT, True, "mapping")}

    async def test_a_second_run_changes_nothing(self, session: AsyncSession) -> None:
        await self._setup(session)
        await repair_topics(session)
        await session.commit()
        result = await repair_topics(session)
        assert result["changed"] == 0
