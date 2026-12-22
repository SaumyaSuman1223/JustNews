"""The batched run: every feed gets a turn, and a batch stores exactly what
storing its entries one at a time would."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from justnews_testing.factories import make_article, make_source, make_topic
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from justnews_core.db import dispose_engine, init_engine
from justnews_core.embedding import HashingEmbedder
from justnews_core.models import Article, ArticleTopic, Author, Feed, StoryCluster
from justnews_core.settings import Settings
from justnews_ingestion import pipeline
from justnews_ingestion.dedup import RecentIndex
from justnews_ingestion.pipeline import (
    FeedBatch,
    _deal,
    _reported_elsewhere,
    _to_enrich,
    run_ingestion,
    store_entries,
)
from justnews_ingestion.rss import FeedResult, ParsedEntry

EMBEDDER = HashingEmbedder()
POLITICS = "medtop:11000000"
DISASTER = "medtop:03000000"


def _entry(slug: str, title: str, *, minutes_ago: int = 5, **extra: object) -> ParsedEntry:
    values: dict[str, object] = {
        "url_canonical": f"https://pub.example/{slug}",
        "title": title,
        "snippet": "A summary of the report.",
        "image_url": f"https://pub.example/{slug}.jpg",
        "author_name": None,
        "language": "en",
        "published_at": datetime.now(UTC) - timedelta(minutes=minutes_ago),
    }
    return ParsedEntry(**(values | extra))  # type: ignore[arg-type]


def _batch(feed_id: int, count: int) -> FeedBatch:
    entries = [_entry(f"{feed_id}-{n}", f"Report {n}", minutes_ago=n) for n in range(count)]
    return FeedBatch(FeedResult(feed_id, "ok"), 1, None, entries)


@pytest.fixture
async def app_engine(database: str):
    init_engine(Settings(database_url=database))  # type: ignore[arg-type]
    yield
    await dispose_engine()


class TestDeal:
    def test_every_feed_gets_a_turn_before_any_gets_two(self) -> None:
        batches = [_batch(1, 10), _batch(2, 1), _batch(3, 10)]
        deferred = _deal(batches, 5)
        assert [len(batch.entries) for batch in batches] == [2, 1, 2]
        assert deferred == 16
        assert batches[0].deferred == 8

    def test_the_newest_are_kept(self) -> None:
        batches = [_batch(1, 5)]
        _deal(batches, 2)
        assert [entry.title for entry in batches[0].entries] == ["Report 0", "Report 1"]

    def test_nothing_is_deferred_within_the_allowance(self) -> None:
        batches = [_batch(1, 2), _batch(2, 3)]
        assert _deal(batches, 100) == 0
        assert [len(batch.entries) for batch in batches] == [2, 3]

    def test_no_allowance_stores_nothing(self) -> None:
        batches = [_batch(1, 2)]
        assert _deal(batches, 0) == 2
        assert batches[0].entries == []

    def test_runs_too_small_for_every_feed_take_turns(self) -> None:
        served: set[int] = set()
        for run_id in range(4):
            batches = [_batch(feed_id, 5) for feed_id in range(8)]
            _deal(batches, 2, start=run_id * 2)
            served |= {batch.result.feed_id for batch in batches if batch.entries}
        assert served == set(range(8))

    def test_shared_stories_come_first_widest_first(self) -> None:
        batches = [_batch(1, 10), _batch(2, 10)]
        shared = {
            "https://pub.example/1-7": 1,
            "https://pub.example/2-8": 3,
            "https://pub.example/2-9": 1,
        }
        assert _deal(batches, 4, shared) == 16
        kept = [e.url_canonical.rsplit("/", 1)[1] for b in batches for e in b.entries]
        # Half for shared stories, so every feed still gets its turn.
        assert kept == ["1-0", "1-7", "2-0", "2-8"]

    def test_reported_elsewhere_counts_other_outlets_only(self) -> None:
        quake = "Earthquake strikes the northern coast of Chile"
        ours = _entry("quake", quake)
        batches = [
            FeedBatch(FeedResult(1, "ok"), 1, None, [ours, _entry("again", quake)]),
            # Stored this morning: it still makes ours a shared story.
            FeedBatch(FeedResult(2, "ok"), 2, None, [], held=[_entry("held", quake)]),
            FeedBatch(FeedResult(3, "ok"), 3, None, [_entry("old", quake, minutes_ago=60 * 48)]),
            FeedBatch(FeedResult(4, "ok"), 4, None, [_entry("vote", "Parliament passes budget")]),
        ]
        since = datetime.now(UTC) - timedelta(hours=36)
        shared = _reported_elsewhere(batches, EMBEDDER, since=since, min_cosine=0.8)
        assert shared == {ours.url_canonical: 1, "https://pub.example/again": 1}

    def test_enrichment_goes_round_the_feeds(self) -> None:
        batches = [_batch(1, 2), _batch(2, 2)]
        for batch in batches:
            for entry in batch.entries:
                entry.image_url = None
        chosen = _to_enrich(batches, 3)
        assert [entry.url_canonical.rsplit("/", 1)[1] for entry in chosen] == ["1-0", "2-0", "1-1"]


class TestStoreEntries:
    async def _store(self, session: AsyncSession, entries: list[ParsedEntry], source_id: int):
        return await store_entries(
            session,
            entries,
            source_id=source_id,
            feed_id=None,
            feed_topic_hint=None,
            overrides={},
            embedder=EMBEDDER,
            settings=Settings(),
            now=datetime.now(UTC),
            recent=RecentIndex(),
        )

    async def test_stores_authors_topics_and_search(self, session: AsyncSession) -> None:
        await make_topic(session, topic_id=POLITICS, slug="politics")
        source = await make_source(session)
        entries = [
            _entry("a", "Minister and voters back the coalition", author_name="Ana Ruiz"),
            _entry("b", "Parliament votes on the budget", author_name="Ana Ruiz"),
        ]
        outcome = await self._store(session, entries, source.id)
        await session.commit()

        assert outcome.new == 2
        articles = (await session.scalars(select(Article).order_by(Article.id))).all()
        assert [a.title for a in articles] == [e.title for e in entries]
        assert all(a.search_vector and a.embedding is not None for a in articles)
        assert len((await session.scalars(select(Author))).all()) == 1
        assert articles[0].author_id == articles[1].author_id is not None
        topics = (await session.scalars(select(ArticleTopic.topic_id))).all()
        assert POLITICS in topics

    async def test_joins_a_stored_report_and_one_in_the_same_batch(
        self, session: AsyncSession
    ) -> None:
        title = "Earthquake strikes the northern coast of Chile"
        await make_topic(session, topic_id=POLITICS, slug="politics")
        await make_topic(session, topic_id=DISASTER, slug="disaster")
        first = await make_source(session, slug="first")
        second = await make_source(session, slug="second")
        await make_article(session, first, title=title, minutes_ago=60)
        await session.commit()

        outcome = await self._store(
            session,
            [
                _entry("quake", title),
                _entry("vote", "Parliament passes a record budget after a long night"),
                _entry("quake-2", title, minutes_ago=2),
                _entry("vote-2", "Parliament passes a record budget after a long night"),
            ],
            second.id,
        )
        await session.commit()

        assert outcome.new == 4
        clusters = (await session.scalars(select(StoryCluster).order_by(StoryCluster.id))).all()
        assert sorted((c.article_count, c.source_count) for c in clusters) == [(2, 1), (3, 2)]
        members = (await session.scalars(select(Article.story_cluster_id))).all()
        assert None not in members

    async def test_a_known_url_is_skipped_and_an_old_event_is_not_joined(
        self, session: AsyncSession
    ) -> None:
        source = await make_source(session)
        title = "Marathon winner breaks the course record"
        await make_article(session, source, title=title, url="https://pub.example/old")
        long_ago = await make_article(
            session, source, title=title, published_at=datetime.now(UTC) - timedelta(days=30)
        )
        await session.commit()
        outcome = await self._store(
            session,
            [
                _entry("old", title),
                _entry("last-month", title, minutes_ago=29 * 24 * 60),
            ],
            source.id,
        )
        await session.commit()
        assert outcome.new == 1
        # Matched to its own month's report, not to today's.
        await session.refresh(long_ago)
        assert long_ago.story_cluster_id is not None

    async def test_statements_do_not_grow_with_the_batch(
        self, session: AsyncSession, engine: object
    ) -> None:
        source = await make_source(session)
        await session.commit()
        seen: list[str] = []
        sync_engine = engine.sync_engine  # type: ignore[attr-defined]
        event.listen(sync_engine, "before_cursor_execute", lambda *a: seen.append(a[2]))
        words = [
            "alpha",
            "bravo",
            "carbon",
            "delta",
            "ember",
            "falcon",
            "garnet",
            "harbour",
            "indigo",
            "juniper",
        ]
        await self._store(session, [_entry("one", "Solitary headline here")], source.id)
        single = len(seen)
        seen.clear()
        await self._store(
            session,
            [_entry(f"n{i}", f"{w} {w[::-1]} {w * 2} {i}") for i, w in enumerate(words)],
            source.id,
        )
        assert len(seen) <= single + 1


class TestRun:
    async def _feeds(self, session: AsyncSession, count: int) -> list[Feed]:
        source = await make_source(session)
        feeds = [
            Feed(source_id=source.id, url=f"https://pub.example/feed{n}", language="en")
            for n in range(count)
        ]
        session.add_all(feeds)
        await session.commit()
        return feeds

    def _serve(
        self, monkeypatch: pytest.MonkeyPatch, by_feed: dict[int, list[ParsedEntry]]
    ) -> None:
        async def fetch(_client: object, feed: Feed, _settings: Settings) -> FeedResult:
            return FeedResult(feed.id, "ok", entries=list(by_feed[feed.id]), etag='"v1"')

        monkeypatch.setattr(pipeline, "fetch_feed", fetch)

    async def test_a_small_budget_still_reaches_every_feed(
        self,
        database: str,
        session: AsyncSession,
        app_engine: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        feeds = await self._feeds(session, 3)
        self._serve(
            monkeypatch,
            {
                feeds[0].id: [_entry(f"a{n}", f"Alpha item {n} zz{n}") for n in range(9)],
                feeds[1].id: [_entry("b0", "Bravo only item")],
                feeds[2].id: [_entry(f"c{n}", f"Charlie piece {n} qq{n}") for n in range(9)],
            },
        )
        settings = Settings(database_url=database, ingest_max_new_per_day=5)  # type: ignore[arg-type]
        stats = await run_ingestion(settings, EMBEDDER)

        assert (stats.articles_new, stats.articles_deferred) == (5, 14)
        by_feed = (await session.scalars(select(Article.feed_id))).all()
        assert {feed_id: by_feed.count(feed_id) for feed_id in by_feed} == {
            feeds[0].id: 2,
            feeds[1].id: 1,
            feeds[2].id: 2,
        }
        # A feed with entries left is fetched in full next time; a finished
        # one may answer "not modified".
        for feed in feeds:
            await session.refresh(feed)
        assert [feed.etag for feed in feeds] == [None, '"v1"', None]
        assert all(feed.last_success_at for feed in feeds)

        # The day's budget is spent.
        again = await run_ingestion(settings, EMBEDDER)
        assert again.articles_new == 0

    async def test_a_story_two_outlets_carry_is_stored_before_newer_ones(
        self,
        database: str,
        session: AsyncSession,
        app_engine: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        quake = "Earthquake strikes the northern coast of Chile"
        await make_topic(session, topic_id=DISASTER, slug="disaster")
        first = await make_source(session, slug="first")
        second = await make_source(session, slug="second")
        feeds = [
            Feed(source_id=source.id, url=f"https://pub.example/{source.slug}", language="en")
            for source in (first, second)
        ]
        session.add_all(feeds)
        await session.commit()
        self._serve(
            monkeypatch,
            {
                feed.id: [
                    *(_entry(f"{feed.id}-{n}", f"{w} {w[::-1]} {feed.id}") for n, w in fillers),
                    _entry(f"{feed.id}-quake", quake, minutes_ago=300),
                ]
                for feed, fillers in zip(
                    feeds,
                    (
                        list(enumerate(["alpha", "bravo", "carbon", "delta"])),
                        list(enumerate(["ember", "falcon", "garnet", "harbour"])),
                    ),
                    strict=True,
                )
            },
        )
        settings = Settings(database_url=database, ingest_max_new_per_day=4)  # type: ignore[arg-type]
        stats = await run_ingestion(settings, EMBEDDER)
        assert stats.articles_new == 4
        assert (await session.scalars(select(Article.title))).all().count(quake) == 2
        [cluster] = (await session.scalars(select(StoryCluster))).all()
        assert cluster.source_count == 2

    async def test_one_bad_entry_does_not_cost_the_others(
        self,
        database: str,
        session: AsyncSession,
        app_engine: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        feeds = await self._feeds(session, 1)
        self._serve(
            monkeypatch,
            {
                feeds[0].id: [
                    _entry("good", "A perfectly good headline"),
                    _entry("bad", "Postgres refuses\x00 this one"),
                    _entry("also-good", "Another fine report entirely"),
                ]
            },
        )
        stats = await run_ingestion(Settings(database_url=database), EMBEDDER)  # type: ignore[arg-type]
        assert stats.articles_new == 2
        assert len(stats.errors) == 1
        titles = set((await session.scalars(select(Article.title))).all())
        assert titles == {"A perfectly good headline", "Another fine report entirely"}

    async def test_a_url_in_two_feeds_is_stored_once(
        self,
        database: str,
        session: AsyncSession,
        app_engine: None,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        feeds = await self._feeds(session, 2)
        shared = _entry("shared", "One report in two sections")
        self._serve(monkeypatch, {feed.id: [shared] for feed in feeds})
        stats = await run_ingestion(Settings(database_url=database), EMBEDDER)  # type: ignore[arg-type]
        assert (stats.articles_new, stats.articles_duplicate) == (1, 1)
