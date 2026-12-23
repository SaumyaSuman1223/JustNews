"""Integration tests for the Aquila issue composer.

The composer is the only thing that decides what a reader sees in Aquila, and
it runs unattended three times a day, so the properties worth pinning are the
ones a bad run would quietly violate: no duplicate issue, no story twice in
one paper, no outlet owning a page, and no publishing at all when the corpus
cannot support a paper.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from itertools import count

import pytest
from justnews_testing.factories import make_article, make_source, make_topic
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from justnews_core.models import (
    Article,
    ArticleTopic,
    Issue,
    IssuePage,
    IssueSlot,
    StoryCluster,
)
from justnews_ingestion.aquila import (
    EDITION_SLOTS,
    MAX_PER_SOURCE_PER_PAGE,
    MIN_ARTICLES_FOR_ISSUE,
    compose_issue,
    current_slot,
    edition_date,
    edition_published_at,
    repair_edition_times,
)

POLITICS = "medtop:11000000"


_corpus_calls = count(start=1)


async def _corpus(
    session: AsyncSession, *, count: int = 20, language: str = "en", sources: int = 4
) -> None:
    """A corpus wide enough to fill a front page, spread over several sources.

    Slugs carry a per-call prefix because `sources.slug` is unique and a test
    that builds two corpora (an English one and a Spanish one, say) would
    otherwise collide on its second call.
    """
    batch = next(_corpus_calls)
    made = [await make_source(session, slug=f"src-{batch}-{i}") for i in range(sources)]
    for i in range(count):
        await make_article(
            session,
            made[i % sources],
            title=f"Headline {i}",
            language=language,
            minutes_ago=i * 3,
        )


class TestComposeIssue:
    async def test_publishes_a_front_page(self, session: AsyncSession) -> None:
        # Six sources, not the helper's default four: the front page now
        # wants up to eleven slots (1 lead + 1 focus + 6 secondary + 3 brief),
        # and the per-source cap of 2 means four sources can supply at most
        # eight - enough for a real corpus, not enough for this test to see
        # every role filled.
        await _corpus(session, sources=6)
        await session.commit()

        result = await compose_issue(session, locale="en", edition_slot="morning")
        await session.commit()

        assert result.issue_id is not None
        assert result.skipped_reason is None
        assert result.pages >= 1
        assert result.articles > 0

        pages = (
            await session.scalars(
                select(IssuePage)
                .where(IssuePage.issue_id == result.issue_id)
                .order_by(IssuePage.page_no)
            )
        ).all()
        assert pages[0].page_no == 1
        assert pages[0].topic_id is None, "page 1 is the front, drawn from the whole corpus"

        roles = (
            await session.scalars(select(IssueSlot.role).where(IssueSlot.page_id == pages[0].id))
        ).all()
        assert roles.count("lead") == 1, "exactly one lead on the front page"
        assert roles.count("focus") == 1, "exactly one IN FOCUS piece in the left rail"
        assert "secondary" in roles and "brief" in roles

    async def test_front_page_secondaries_fill_the_right_rail_and_lower_row(
        self, session: AsyncSession
    ) -> None:
        """Third-pass audit §8: the front page needs enough secondaries for
        both the editorial right rail and a lower row of major stories - one
        `secondary` count the frontend splits by position, not two composer
        roles. Six sources so the per-source cap (2 each) does not itself
        become the bottleneck below the six secondaries wanted.
        """
        await _corpus(session, count=30, sources=6)
        await session.commit()

        result = await compose_issue(session, locale="en", edition_slot="morning")
        await session.commit()

        front_page_id = await session.scalar(
            select(IssuePage.id).where(
                IssuePage.issue_id == result.issue_id, IssuePage.page_no == 1
            )
        )
        roles = (
            await session.scalars(select(IssueSlot.role).where(IssueSlot.page_id == front_page_id))
        ).all()
        assert roles.count("secondary") == 6, (
            "a corpus this wide should fill both the right rail and the lower "
            "row rather than stopping at the old right-rail-only count of 3"
        )

    async def test_masthead_numbering_increments(self, session: AsyncSession) -> None:
        await _corpus(session)
        await session.commit()

        first = await compose_issue(session, locale="en", edition_slot="morning")
        await session.commit()
        second = await compose_issue(session, locale="en", edition_slot="midday")
        await session.commit()

        assert first.volume == second.volume
        assert second.number == first.number + 1

    async def test_recomposing_the_same_edition_is_a_no_op(self, session: AsyncSession) -> None:
        """The workflow can be re-run, and a retry must not publish twice."""
        await _corpus(session)
        await session.commit()

        first = await compose_issue(session, locale="en", edition_slot="morning")
        await session.commit()
        again = await compose_issue(session, locale="en", edition_slot="morning")
        await session.commit()

        assert again.issue_id == first.issue_id
        assert again.skipped_reason == "already_published"
        still_there = await session.scalar(select(Issue.id).where(Issue.id == first.issue_id))
        assert still_there is not None

    async def test_thin_corpus_publishes_nothing(self, session: AsyncSession) -> None:
        """A quiet night is an ordinary Tuesday, not an error."""
        await _corpus(session, count=MIN_ARTICLES_FOR_ISSUE - 1)
        await session.commit()

        result = await compose_issue(session, locale="en", edition_slot="morning")
        await session.commit()

        assert result.issue_id is None
        assert result.skipped_reason == "corpus_too_thin"
        assert (await session.scalars(select(Issue))).all() == []

    async def test_only_the_locale_language_is_printed(self, session: AsyncSession) -> None:
        """No query returns content in a language the reader did not ask for."""
        await _corpus(session, count=20, language="en")
        await _corpus(session, count=20, language="es", sources=2)
        await session.commit()

        result = await compose_issue(session, locale="es", edition_slot="morning")
        await session.commit()

        languages = (
            await session.scalars(
                select(IssueSlot.article_id)
                .join(IssuePage, IssuePage.id == IssueSlot.page_id)
                .where(IssuePage.issue_id == result.issue_id)
            )
        ).all()
        assert languages, "the Spanish issue should not be empty"
        from justnews_core.models import Article

        langs = (
            await session.scalars(select(Article.language).where(Article.id.in_(languages)))
        ).all()
        assert set(langs) == {"es"}

    async def test_one_article_per_story_cluster(self, session: AsyncSession) -> None:
        """A wire story reported by four outlets runs once, not four times."""
        cluster = StoryCluster(
            title="One event",
            first_seen_at=datetime.now(UTC),
            last_seen_at=datetime.now(UTC),
            article_count=4,
            source_count=4,
            language_count=1,
        )
        session.add(cluster)
        await session.flush()

        sources = [await make_source(session, slug=f"wire-{i}") for i in range(4)]
        for i, source in enumerate(sources):
            article = await make_article(session, source, title=f"Same story {i}", minutes_ago=i)
            article.story_cluster_id = cluster.id
        # Enough unclustered filler that the issue clears the publish floor.
        await _corpus(session, count=MIN_ARTICLES_FOR_ISSUE + 6, sources=3)
        await session.commit()

        result = await compose_issue(session, locale="en", edition_slot="morning")
        await session.commit()

        from justnews_core.models import Article

        printed = (
            await session.scalars(
                select(Article.story_cluster_id)
                .join(IssueSlot, IssueSlot.article_id == Article.id)
                .join(IssuePage, IssuePage.id == IssueSlot.page_id)
                .where(IssuePage.issue_id == result.issue_id)
            )
        ).all()
        clustered = [c for c in printed if c == cluster.id]
        assert len(clustered) <= 1, "the same story cluster must not run twice in one issue"

    async def test_a_story_carried_in_several_languages_leads(self, session: AsyncSession) -> None:
        """Breadth counts in the lead, as on Discover's Top: a story five
        outlets are carrying in three languages leads over newer single-outlet
        pieces. No pictures anywhere, so the picture preference decides
        nothing; the broad story is the oldest, so recency alone would bury it."""
        cluster = StoryCluster(
            title="Summit ends in agreement",
            first_seen_at=datetime.now(UTC),
            last_seen_at=datetime.now(UTC),
            article_count=5,
            source_count=5,
            language_count=3,
        )
        session.add(cluster)
        await session.flush()
        wire = await make_source(session, slug="wire-broad")
        lead = await make_article(session, wire, title="Summit ends in agreement", minutes_ago=45)
        lead.story_cluster_id = cluster.id
        fillers = [await make_source(session, slug=f"filler-{i}") for i in range(6)]
        for i in range(MIN_ARTICLES_FOR_ISSUE + 6):
            await make_article(session, fillers[i % 6], title=f"Brief {i}", minutes_ago=20 + i)
        await session.commit()

        result = await compose_issue(session, locale="en", edition_slot="morning")
        await session.commit()

        led = await session.scalar(
            select(IssueSlot.article_id)
            .join(IssuePage, IssuePage.id == IssueSlot.page_id)
            .where(
                IssuePage.issue_id == result.issue_id,
                IssuePage.page_no == 1,
                IssueSlot.role == "lead",
            )
        )
        assert led == lead.id

    async def test_no_source_dominates_a_page(self, session: AsyncSession) -> None:
        """The per-source cap is shared across a page's roles, not per role."""
        loud = await make_source(session, slug="loud-outlet")
        for i in range(30):
            await make_article(session, loud, title=f"Loud {i}", minutes_ago=i)
        # A couple of quiet sources so the page has somewhere else to go.
        await _corpus(session, count=10, sources=3)
        await session.commit()

        result = await compose_issue(session, locale="en", edition_slot="morning")
        await session.commit()

        from justnews_core.models import Article

        pages = (
            await session.scalars(select(IssuePage.id).where(IssuePage.issue_id == result.issue_id))
        ).all()
        for page_id in pages:
            source_ids = (
                await session.scalars(
                    select(Article.source_id)
                    .join(IssueSlot, IssueSlot.article_id == Article.id)
                    .where(IssueSlot.page_id == page_id)
                )
            ).all()
            assert source_ids.count(loud.id) <= MAX_PER_SOURCE_PER_PAGE, (
                "one outlet took more than its share of a page - the per-source "
                "budget is probably being reset between roles"
            )

    async def test_section_pages_carry_their_topic(self, session: AsyncSession) -> None:
        topic = await make_topic(session, topic_id=POLITICS, slug="politics")
        sources = [await make_source(session, slug=f"politics-source-{i}") for i in range(6)]
        for i in range(24):
            article = await make_article(
                session, sources[i % 6], title=f"Politics {i}", minutes_ago=i
            )
            session.add(ArticleTopic(article_id=article.id, topic_id=topic.id, is_primary=True))
        await _corpus(session, count=12, sources=3)
        await session.commit()

        result = await compose_issue(session, locale="en", edition_slot="morning")
        await session.commit()

        section = await session.scalar(
            select(IssuePage).where(
                IssuePage.issue_id == result.issue_id, IssuePage.topic_id == POLITICS
            )
        )
        assert section is not None, "a topic with plenty of coverage should get its own page"
        assert section.page_no > 1

    async def test_a_section_with_nothing_left_to_print_gets_no_page(
        self, session: AsyncSession
    ) -> None:
        """Unused articles are not printable ones: these all tell the front's lead."""
        topic = await make_topic(session, topic_id=POLITICS, slug="politics")
        now = datetime.now(UTC)
        cluster = StoryCluster(
            title="Same story",
            first_seen_at=now,
            last_seen_at=now,
            article_count=6,
            source_count=6,
            language_count=3,
        )
        session.add(cluster)
        await session.flush()
        for i in range(6):
            source = await make_source(session, slug=f"same-story-{i}")
            article = await make_article(session, source, title=f"Same story {i}", minutes_ago=i)
            article.story_cluster_id = cluster.id
            session.add(ArticleTopic(article_id=article.id, topic_id=topic.id, is_primary=True))
        await _corpus(session, count=20)
        await session.commit()

        result = await compose_issue(session, locale="en", edition_slot="morning")
        await session.commit()

        pages = (
            await session.scalars(select(IssuePage).where(IssuePage.issue_id == result.issue_id))
        ).all()
        assert [page.topic_id for page in pages] == [None]
        assert result.pages == 1


class TestImageAwareSelection:
    """A slot that prints a picture has to be chosen with that in mind.

    The composer used to select on recency and trust alone, so the lead - the
    one slot that renders an image - could land on an article that had none,
    and the page printed a hole where its picture should be.
    """

    async def _front_roles(
        self, session: AsyncSession, issue_id: int | None
    ) -> dict[str, list[bool]]:
        """Per role on page 1, whether each chosen article has an image."""
        rows = await session.execute(
            select(IssueSlot.role, Article.image_url)
            .join(Article, Article.id == IssueSlot.article_id)
            .join(IssuePage, IssuePage.id == IssueSlot.page_id)
            .where(IssuePage.issue_id == issue_id, IssuePage.page_no == 1)
        )
        by_role: dict[str, list[bool]] = {}
        for role, image_url in rows.all():
            by_role.setdefault(role, []).append(image_url is not None)
        return by_role

    async def test_the_lead_takes_an_article_that_has_a_picture(
        self, session: AsyncSession
    ) -> None:
        """Even when every fresher, more trusted article has none."""
        source = await make_source(session, slug="picture-test")
        # The newest twelve carry no image; only the oldest does. On recency
        # alone the lead would take one of the twelve.
        for i in range(12):
            await make_article(session, source, title=f"No picture {i}", minutes_ago=i)
        other = await make_source(session, slug="picture-test-2")
        for i in range(4):
            await make_article(session, other, title=f"Also none {i}", minutes_ago=i)
        await make_article(
            session,
            other,
            title="The one with a picture",
            minutes_ago=200,
            image_url="https://example.test/photo.jpg",
        )
        await session.commit()

        result = await compose_issue(session, locale="en", edition_slot="morning")
        await session.commit()

        by_role = await self._front_roles(session, result.issue_id)
        assert by_role["lead"] == [True], "the lead must be the article that has a picture"

    async def test_a_corpus_with_no_pictures_still_fills_the_lead(
        self, session: AsyncSession
    ) -> None:
        """Preference, not a filter - a thin corpus prints a page, not a hole."""
        await _corpus(session)
        await session.commit()

        result = await compose_issue(session, locale="en", edition_slot="morning")
        await session.commit()

        by_role = await self._front_roles(session, result.issue_id)
        assert by_role["lead"] == [False]
        assert by_role["focus"] == [False]

    async def test_text_only_roles_do_not_consume_the_pictures(self, session: AsyncSession) -> None:
        """The brief prints no images, so it must not take the only one."""
        sources = [await make_source(session, slug=f"greedy-{i}") for i in range(4)]
        for i in range(16):
            await make_article(session, sources[i % 4], title=f"Plain {i}", minutes_ago=i + 20)
        # A single picture, older than everything else - so if the brief were
        # filled before the lead, recency would hand it to the brief.
        await make_article(
            session,
            sources[0],
            title="Sole picture",
            minutes_ago=300,
            image_url="https://example.test/only.jpg",
        )
        await session.commit()

        result = await compose_issue(session, locale="en", edition_slot="morning")
        await session.commit()

        by_role = await self._front_roles(session, result.issue_id)
        assert by_role["lead"] == [True]
        assert not any(by_role.get("brief", [])), "the brief renders no images and takes none"


class TestEditionTime:
    """An edition is dated by its slot, never by when the composer ran.

    The bug this pins: a cron that fires at 14:47 used to stamp 14:47 on the
    issue, so the masthead read "Midday Edition" beside a 4:47 PM timestamp.
    """

    async def test_published_at_is_the_slots_hour_not_the_run_clock(
        self, session: AsyncSession
    ) -> None:
        await _corpus(session)
        await session.commit()
        ran_at = datetime(2026, 9, 4, 14, 47, 31, tzinfo=UTC)

        result = await compose_issue(session, locale="en", edition_slot="midday", now=ran_at)
        await session.commit()

        issue = await session.get(Issue, result.issue_id)
        assert issue is not None
        assert issue.published_at == datetime(2026, 9, 4, 14, tzinfo=UTC)
        assert issue.published_at.hour == EDITION_SLOTS["midday"]

    def test_every_slot_maps_to_its_own_hour(self) -> None:
        day = date(2026, 9, 4)
        for slot, hour in EDITION_SLOTS.items():
            assert edition_published_at(day, slot) == datetime(2026, 9, 4, hour, tzinfo=UTC)

    def test_an_unknown_slot_is_rejected(self) -> None:
        with pytest.raises(ValueError):
            edition_published_at(date(2026, 9, 4), "teatime")

    def test_a_run_after_midnight_is_still_last_nights_paper(self) -> None:
        late = datetime(2026, 12, 23, 2, 3, 50, tzinfo=UTC)
        assert edition_date(late, "evening") == date(2026, 12, 22)
        assert edition_date(late.replace(hour=22), "evening") == date(2026, 12, 23)
        assert edition_date(late.replace(hour=6), "morning") == date(2026, 12, 23)

    async def test_a_late_evening_does_not_take_the_next_evenings_place(
        self, session: AsyncSession
    ) -> None:
        await _corpus(session)
        await session.commit()
        late = datetime(2026, 9, 5, 2, 3, tzinfo=UTC)

        first = await compose_issue(session, locale="en", edition_slot="evening", now=late)
        await session.commit()
        issue = await session.get(Issue, first.issue_id)
        assert issue is not None
        assert issue.published_at == datetime(2026, 9, 4, 22, tzinfo=UTC)

        on_time = late.replace(hour=22)
        second = await compose_issue(session, locale="en", edition_slot="evening", now=on_time)
        assert second.skipped_reason is None

    async def test_repair_re_dates_issues_stamped_with_the_run_clock(
        self, session: AsyncSession
    ) -> None:
        await _corpus(session)
        await session.commit()
        result = await compose_issue(session, locale="en", edition_slot="evening")
        await session.commit()

        issue = await session.get(Issue, result.issue_id)
        assert issue is not None
        # Put the old bug back, so the repair has something real to fix.
        issue.published_at = datetime(
            issue.published_on.year,
            issue.published_on.month,
            issue.published_on.day,
            23,
            12,
            4,
            tzinfo=UTC,
        )
        await session.commit()

        assert (await repair_edition_times(session, dry_run=True))["corrected"] == 1
        await session.refresh(issue)
        assert issue.published_at.hour == 23, "a dry run must not write"

        assert (await repair_edition_times(session))["corrected"] == 1
        await session.commit()
        await session.refresh(issue)
        assert issue.published_at.hour == EDITION_SLOTS["evening"]

        # Re-runnable: a repaired corpus reports nothing left to correct.
        assert (await repair_edition_times(session))["corrected"] == 0


class TestCurrentSlot:
    def test_maps_the_hour_to_the_most_recent_edition(self) -> None:
        day = datetime(2026, 9, 4, tzinfo=UTC)
        assert current_slot(day.replace(hour=7)) == "morning"
        assert current_slot(day.replace(hour=13)) == "morning"
        assert current_slot(day.replace(hour=14)) == "midday"
        assert current_slot(day.replace(hour=21)) == "midday"
        assert current_slot(day.replace(hour=22)) == "evening"

    def test_before_the_first_edition_the_paper_is_last_nights(self) -> None:
        assert current_slot(datetime(2026, 9, 4, 3, tzinfo=UTC)) == "evening"


class TestWindow:
    async def test_a_quiet_window_is_filled_out_with_older_stories(
        self, session: AsyncSession
    ) -> None:
        """Enough for a front page is not enough for a paper."""
        topic = await make_topic(session, topic_id=POLITICS, slug="politics")
        await _corpus(session, count=20)
        sources = [await make_source(session, slug=f"earlier-{i}") for i in range(3)]
        for i in range(6):
            article = await make_article(
                session, sources[i % 3], title=f"Earlier {i}", minutes_ago=20 * 60 + i
            )
            session.add(ArticleTopic(article_id=article.id, topic_id=topic.id, is_primary=True))
        await session.commit()

        result = await compose_issue(session, locale="en", edition_slot="morning")

        assert result.pages == 2, "the stories from before the window should fill a section"

    async def test_articles_older_than_the_window_are_not_printed(
        self, session: AsyncSession
    ) -> None:
        """Fresh news fills the paper; the widened fallback only rescues a
        genuinely quiet window, and even then stops at the fallback horizon."""
        source = await make_source(session, slug="stale")
        ancient = datetime.now(UTC) - timedelta(days=10)
        for i in range(30):
            await make_article(session, source, title=f"Old {i}", published_at=ancient)
        await session.commit()

        result = await compose_issue(session, locale="en", edition_slot="morning")
        await session.commit()

        assert result.issue_id is None
        assert result.skipped_reason == "corpus_too_thin"
