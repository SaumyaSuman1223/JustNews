"""The briefing: the stories most newsrooms are reporting, and how each put it."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from httpx import AsyncClient
from justnews_testing.factories import make_article, make_source
from sqlalchemy.ext.asyncio import AsyncSession

from justnews_api.services.content import briefing_score
from justnews_core.models import StoryCluster


async def _story(
    session: AsyncSession, reports: list[tuple[str, str, str]], *, hours_ago: float = 1
) -> StoryCluster:
    """A story from (outlet, language, headline) reports."""
    seen = datetime.now(UTC) - timedelta(hours=hours_ago)
    cluster = StoryCluster(
        title=reports[0][2],
        first_seen_at=seen,
        last_seen_at=seen,
        article_count=len(reports),
        source_count=len({outlet for outlet, _, _ in reports}),
        language_count=len({language for _, language, _ in reports}),
    )
    session.add(cluster)
    await session.flush()
    for outlet, language, title in reports:
        source = await make_source(session, slug=f"{outlet}-{cluster.id}", language=language)
        article = await make_article(
            session, source, title=title, language=language, published_at=seen
        )
        article.story_cluster_id = cluster.id
    await session.commit()
    return cluster


async def _briefing(client: AsyncClient, languages: str, **params: int) -> list[dict]:
    response = await client.get("/v1/briefing", params={"languages": languages, **params})
    assert response.status_code == 200
    return response.json()


class TestBriefing:
    async def test_the_widest_story_leads_with_each_outlets_headline(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        await _story(session, [("a", "en", "Two outlets"), ("b", "en", "A pair of outlets")])
        await _story(
            session,
            [
                ("a", "en", "Nvidia reinstates Huang"),
                ("b", "en", "Huang returns after two weeks"),
                ("c", "en", "Trump convinced the board"),
            ],
        )
        first, second = await _briefing(client, "en")
        assert first["article"]["coverage"]["sources"] == 3
        told = {first["article"]["title"], *(h["title"] for h in first["headlines"])}
        assert told == {
            "Nvidia reinstates Huang",
            "Huang returns after two weeks",
            "Trump convinced the board",
        }
        assert len(second["headlines"]) == 1

    async def test_only_the_readers_languages_are_quoted_and_the_rest_counted(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        await _story(
            session, [("a", "en", "Fire in Java"), ("b", "es", "Incendio"), ("c", "de", "Brand")]
        )
        [story] = await _briefing(client, "en")
        assert story["article"]["language"] == "en"
        assert story["headlines"] == []
        assert {c["language"] for c in story["coverage"]} == {"en", "es", "de"}

        [story] = await _briefing(client, "es,en")
        assert story["article"]["title"] == "Incendio"
        assert [h["title"] for h in story["headlines"]] == ["Fire in Java"]

    async def test_wire_copy_is_one_headline(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        await _story(
            session,
            [("a", "en", "Talks fail"), ("b", "en", "Talks  Fail"), ("c", "en", "No deal")],
        )
        [story] = await _briefing(client, "en")
        titles = [story["article"]["title"], *(h["title"] for h in story["headlines"])]
        assert sorted(title.casefold() for title in titles)[0] == "no deal"
        assert len(titles) == 2

    async def test_another_language_comes_before_a_second_in_the_same(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        await _story(
            session,
            [("a", "en", "One"), ("b", "en", "Two"), ("c", "en", "Three"), ("d", "hi", "चार")],
        )
        [story] = await _briefing(client, "en,hi")
        assert story["headlines"][0]["language"] == "hi"

    async def test_a_comparison_breaks_ties_but_does_not_beat_a_bigger_story(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        await _story(session, [("a", "en", "Told once"), ("b", "de", "X"), ("c", "de", "Y")])
        await _story(session, [("a", "en", "This way"), ("b", "en", "Or that"), ("c", "de", "Z")])
        await _story(
            session, [("a", "en", "Big"), ("b", "de", "X"), ("c", "fr", "Y"), ("d", "es", "Z")]
        )
        first, second, third = await _briefing(client, "en")
        assert first["article"]["title"] == "Big"
        assert len(second["headlines"]) == 1
        assert third["article"]["title"] == "Told once"

    async def test_leaves_out_single_outlet_stale_and_unreadable_stories(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        await _story(session, [("a", "en", "Alone")])
        await _story(session, [("a", "en", "Old"), ("b", "en", "Older")], hours_ago=60)
        await _story(session, [("a", "de", "Nur"), ("b", "fr", "Seulement")])
        assert await _briefing(client, "en") == []

    async def test_leaves_out_a_small_story_with_nothing_to_compare(
        self, client: AsyncClient, session: AsyncSession
    ) -> None:
        await _story(session, [("a", "en", "Shoe deal ends"), ("b", "da", "Aftale slut")])
        await _story(session, [("a", "en", "Wire copy"), ("b", "en", "Wire Copy")])
        assert await _briefing(client, "en") == []
        assert len(await _briefing(client, "en,da")) == 1

    async def test_is_finite(self, client: AsyncClient, session: AsyncSession) -> None:
        for n in range(7):
            await _story(session, [("a", "en", f"Story {n}"), ("b", "en", f"Report {n}")])
        assert len(await _briefing(client, "en")) == 5
        assert len(await _briefing(client, "en", limit=3)) == 3

    async def test_languages_are_required(self, client: AsyncClient) -> None:
        assert (await client.get("/v1/briefing")).status_code == 422
        response = await client.get("/v1/briefing", params={"languages": "12"})
        assert response.status_code == 422


def test_an_older_story_needs_to_be_much_wider() -> None:
    now = datetime.now(UTC)

    def story(sources: int, hours: float) -> StoryCluster:
        return StoryCluster(
            title="s",
            source_count=sources,
            language_count=1,
            last_seen_at=now - timedelta(hours=hours),
        )

    assert briefing_score(story(4, 1), now=now) > briefing_score(story(8, 24), now=now)
    assert briefing_score(story(8, 1), now=now) > briefing_score(story(4, 1), now=now)
