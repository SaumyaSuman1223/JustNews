"""The ingestion run.

One pass: pick the feeds that are due, fetch them concurrently, then process
entries **serially** against the database.

The concurrency split is the important design choice. Fetching is IO-bound and
runs wide. Storage does not, because dedup compares each new article against
the ones already accepted in this same run - process two entries about the same
event in parallel and both pass the check, and the duplicate they were supposed
to prevent is written twice.

Failure isolation is the other. Every feed and every entry is wrapped: one bad
feed, one malformed entry, or one publisher that has started returning HTML
where XML used to be cannot fail the run.

The third is round trips. The runner is in the US and the database in Tokyo,
so a statement costs about 150 ms whatever it does, and a dozen for each article
came to two seconds: a run reached ten feeds of its forty-eight before time ran
out. So everything here works in batches - one query screens every feed's URLs,
and one short transaction stores all a feed's new articles. Known URLs go first,
before anything expensive: in a steady state that is nearly every entry.

The fourth is the deadline. This runs on a fifteen-minute GitHub Actions
cron, so a pass that overruns is not merely slow - it is killed mid-write by
the job timeout or lapped by the next run. The run therefore stops itself
cleanly and records what it managed, rather than being terminated with a
half-written picture of why.

The fifth is the intake budget. The database holds ninety days of about 800
articles a day, not of everything eighty feeds publish, so a run stores its
share: first the stories several outlets are carrying, then the rest dealt
round the feeds newest first (`_deal`, ADR 0019).
"""

from __future__ import annotations

import asyncio
import math
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

import httpx
import numpy as np
from sqlalchemy import cast, func, select, update
from sqlalchemy.dialects.postgresql import REGCONFIG, insert
from sqlalchemy.ext.asyncio import AsyncSession

from justnews_core.db import session_scope
from justnews_core.embedding import (
    Embedder,
    cosine_similarity,
    embed_article_text,
    embed_article_texts,
)
from justnews_core.errors import QuotaExceededError, UpstreamError
from justnews_core.language import tsvector_config
from justnews_core.logging import get_logger
from justnews_core.models import Article, ArticleTopic, Author, Feed, IngestRun, Source
from justnews_core.settings import Settings
from justnews_core.text import make_snippet, simhash64, slugify
from justnews_ingestion import dedup, gnews
from justnews_ingestion.classify import (
    CategoryOverrides,
    assign_topics,
    load_category_overrides,
    topics_for,
)
from justnews_ingestion.enrich import enrich
from justnews_ingestion.http import PoliteClient
from justnews_ingestion.images import placeholder_images, usable_image_url
from justnews_ingestion.rss import (
    FeedResult,
    ParsedEntry,
    fetch_feed,
    is_due,
    is_programme_episode,
)

log = get_logger(__name__)


@dataclass(slots=True)
class Deadline:
    """Wall-clock budget for one run."""

    expires_at: float

    @classmethod
    def after(cls, seconds: float) -> Deadline:
        return cls(expires_at=time.monotonic() + seconds)

    @property
    def expired(self) -> bool:
        return time.monotonic() >= self.expires_at

    @property
    def remaining_seconds(self) -> float:
        return max(0.0, self.expires_at - time.monotonic())


@dataclass(slots=True)
class RunStats:
    feeds_total: int = 0
    feeds_ok: int = 0
    feeds_not_modified: int = 0
    feeds_failed: int = 0
    entries_seen: int = 0
    articles_new: int = 0
    articles_duplicate: int = 0
    articles_clustered: int = 0
    articles_enriched: int = 0
    articles_deferred: int = 0
    gnews_calls: int = 0
    deadline_reached: bool = False
    errors: list[str] = field(default_factory=list)


async def _due_feeds(session: AsyncSession, *, now: datetime, limit: int | None) -> list[Feed]:
    result = await session.execute(
        select(Feed).where(Feed.active.is_(True)).order_by(Feed.last_fetched_at.asc().nulls_first())
    )
    feeds = [feed for feed in result.scalars().all() if is_due(feed, now=now)]
    return feeds[:limit] if limit else feeds


async def _record_feed_outcome(
    session: AsyncSession, result: FeedResult, *, now: datetime, complete: bool = True
) -> None:
    """``complete=False`` when some of the feed's new entries were not stored:
    its validators are then dropped, or the publisher would answer the next
    fetch "not modified" and the rest would never be seen again."""
    values: dict[str, object] = {"last_fetched_at": now}
    if result.status in ("ok", "not_modified"):
        values |= {"last_success_at": now, "consecutive_failures": 0, "last_error": None}
        if not complete:
            values |= {"etag": None, "last_modified": None}
        else:
            if result.etag:
                values["etag"] = result.etag
            if result.last_modified:
                values["last_modified"] = result.last_modified
    else:
        values |= {
            "consecutive_failures": Feed.consecutive_failures + 1,
            "last_error": (result.error or "unknown")[:2000],
        }
    await session.execute(update(Feed).where(Feed.id == result.feed_id).values(**values))


async def _get_or_create_author(
    session: AsyncSession, source_id: int, name: str | None
) -> int | None:
    if not name:
        return None
    slug = slugify(name)
    inserted = await session.scalar(
        insert(Author)
        .values(source_id=source_id, name=name[:200], slug=slug)
        .on_conflict_do_nothing(index_elements=[Author.source_id, Author.slug])
        .returning(Author.id)
    )
    if inserted is not None:
        return int(inserted)

    # ON CONFLICT DO NOTHING returns no row when the author already exists,
    # so read it back rather than treating a known author as a failure.
    existing = await session.scalar(
        select(Author.id).where(Author.source_id == source_id, Author.slug == slug)
    )
    return int(existing) if existing is not None else None


async def _resolve_gnews_source(
    session: AsyncSession, *, name: str, url: str | None, language: str, fallback_url: str
) -> int:
    """Get-or-create the ``Source`` a GNews-backfilled entry actually came from.

    Unlike RSS, one GNews response aggregates many publishers - there is no
    single source_id the caller can pass in for the whole batch, so this
    resolves one per entry from GNews' own ``source.name``/``source.url``.
    ``homepage_url`` is NOT NULL and GNews sometimes omits it, so this falls
    back to the entry's own article host rather than leaving it empty.
    """
    slug = slugify(name)
    inserted = await session.scalar(
        insert(Source)
        .values(
            slug=slug,
            name=name[:200],
            homepage_url=url or fallback_url,
            language=language,
            trust_score=0.5,
        )
        .on_conflict_do_nothing(index_elements=[Source.slug])
        .returning(Source.id)
    )
    if inserted is not None:
        return int(inserted)

    existing = await session.scalar(select(Source.id).where(Source.slug == slug))
    if existing is not None:
        return int(existing)

    # A slug collision that ON CONFLICT caught but the read-back missed is a
    # genuine race, not something to paper over with a fabricated id.
    raise RuntimeError(f"Could not resolve or create a Source for GNews publisher {name!r}")


async def store_entry(
    session: AsyncSession,
    entry: ParsedEntry,
    *,
    source_id: int,
    feed_id: int | None,
    feed_topic_hint: str | None,
    embedder: Embedder,
    settings: Settings,
    stats: RunStats,
    now: datetime,
    recent: dedup.RecentIndex | None = None,
    hint_assigned_by: str = "feed_hint",
) -> Article | None:
    """Dedup, embed, classify and store one entry. Returns None if dropped."""
    simhash = simhash64(entry.title)
    embedding = embed_article_text(embedder, entry.title, entry.snippet)

    verdict = await dedup.classify_candidate(
        session,
        url_canonical=entry.url_canonical,
        simhash=simhash,
        embedding=embedding,
        published_at=entry.published_at,
        settings=settings,
        now=now,
        recent=recent,
    )
    if not verdict.should_store:
        # Already counted by the URL screen for the common case; this catches
        # a URL that appeared twice inside one batch.
        stats.articles_duplicate += 1
        return None

    author_id = await _get_or_create_author(session, source_id, entry.author_name)

    article = Article(
        url_canonical=entry.url_canonical,
        title=entry.title[:2000],
        snippet=make_snippet(
            entry.snippet,
            settings.ingest_snippet_max_chars,
            summary_max_chars=settings.ingest_summary_max_chars,
        ),
        image_url=usable_image_url(entry.image_url),
        source_id=source_id,
        feed_id=feed_id,
        author_id=author_id,
        language=entry.language,
        published_at=entry.published_at,
        fetched_at=now,
        simhash=simhash,
        embedding=embedding,
        search_vector=func.to_tsvector(
            tsvector_config(entry.language), f"{entry.title} {entry.snippet or ''}"
        ),
    )
    session.add(article)
    await session.flush()
    stats.articles_new += 1
    if recent is not None:
        # So that two entries about one event in the same pass still collapse.
        recent.add(article.id, simhash, article.story_cluster_id, article.published_at)

    if verdict.kind == "cluster_member":
        cluster = await dedup.attach_to_cluster(session, article=article, verdict=verdict, now=now)
        if cluster is not None:
            stats.articles_clustered += 1
            log.debug(
                "article_clustered",
                article_id=article.id,
                cluster_id=cluster.id,
                reason=verdict.reason,
                similarity=verdict.similarity,
            )

    for assignment in await assign_topics(
        session,
        source_id=source_id,
        raw_categories=entry.raw_categories,
        feed_topic_hint=feed_topic_hint,
        title=entry.title,
        snippet=entry.snippet,
        hint_assigned_by=hint_assigned_by,
    ):
        await session.execute(
            insert(ArticleTopic)
            .values(
                article_id=article.id,
                topic_id=assignment.topic_id,
                confidence=assignment.confidence,
                is_primary=assignment.is_primary,
                assigned_by=assignment.assigned_by,
            )
            .on_conflict_do_nothing(index_elements=[ArticleTopic.article_id, ArticleTopic.topic_id])
        )

    return article


async def _run_gnews_backfill(
    settings: Settings,
    embedder: Embedder,
    *,
    stats: RunStats,
    deadline: Deadline,
    recent: dedup.RecentIndex,
) -> None:
    """Spend a small slice of today's GNews budget on whichever launch
    languages have the least recent RSS coverage.

    Best-effort only, by design: RSS is primary and must never be blocked by
    GNews being unconfigured, rate-limited or down, so every failure here is
    caught and logged rather than raised.
    """
    if not settings.gnews_api_key or deadline.expired:
        return

    since = datetime.now(UTC) - timedelta(hours=settings.gnews_backfill_window_hours)
    async with session_scope() as session:
        pairs = await gnews.thin_topics(
            session, since=since, limit=settings.ingest_max_gnews_calls_per_run
        )

    async with httpx.AsyncClient(timeout=15.0) as client:
        for language, topic_id in pairs:
            if deadline.expired:
                break
            category = gnews.GNEWS_CATEGORY_BY_TOPIC[topic_id]
            try:
                async with session_scope() as session:
                    entries = await gnews.top_headlines(
                        session, client, settings, language=language, category=category
                    )
                stats.gnews_calls += 1
            except (UpstreamError, QuotaExceededError) as exc:
                log.warning(
                    "gnews_backfill_call_failed",
                    language=language,
                    category=category,
                    error=str(exc),
                )
                continue

            for entry in entries:
                if deadline.expired:
                    break
                if not entry.source_name:
                    # Cannot attribute to a real publisher - skip rather than
                    # fabricate one (ADR-level: source identity matters for
                    # trust scoring and reader-facing attribution).
                    continue
                try:
                    async with session_scope() as session:
                        host = urlsplit(entry.url_canonical).netloc
                        source_id = await _resolve_gnews_source(
                            session,
                            name=entry.source_name,
                            url=entry.source_url,
                            language=entry.language,
                            fallback_url=f"https://{host}/" if host else entry.url_canonical,
                        )
                        await store_entry(
                            session,
                            entry,
                            source_id=source_id,
                            feed_id=None,
                            # The category we asked GNews for is real evidence
                            # about the subject, not a guess from the text -
                            # which is exactly what the es/hi general feeds
                            # lack. Labelled distinctly from a feed's own
                            # section so the provenance stays honest.
                            feed_topic_hint=topic_id,
                            hint_assigned_by="gnews_category",
                            embedder=embedder,
                            settings=settings,
                            stats=stats,
                            now=datetime.now(UTC),
                            recent=recent,
                        )
                except Exception as exc:
                    stats.errors.append(
                        f"gnews entry {entry.url_canonical}: {type(exc).__name__}: {exc}"
                    )
                    log.warning(
                        "gnews_entry_store_failed",
                        url=entry.url_canonical,
                        error=type(exc).__name__,
                    )


async def run_ingestion(
    settings: Settings,
    embedder: Embedder,
    *,
    feed_limit: int | None = None,
    enrich_articles: bool = True,
    trigger: str = "cron",
) -> RunStats:
    """One full ingestion pass. Records an ``ingest_runs`` row either way."""
    now = datetime.now(UTC)
    stats = RunStats()
    deadline = Deadline.after(settings.ingest_run_deadline_seconds)
    # RSS gets first claim on the budget, not the *entire* budget - without
    # its own, shorter deadline, a feed catalog that fills the full run every
    # time (it does, in steady state) starves GNews backfill completely,
    # every run, forever. `deadline` itself still bounds the backfill step.
    rss_deadline = Deadline.after(
        max(settings.ingest_run_deadline_seconds - settings.gnews_backfill_reserved_seconds, 0)
    )
    enrich_budget = settings.ingest_max_enrich_per_run if enrich_articles else 0
    window_start = now - timedelta(hours=settings.dedup_window_hours)

    async with session_scope() as session:
        run = IngestRun(started_at=now, trigger=trigger)
        session.add(run)
        await session.flush()
        run_id = run.id
        feeds = await _due_feeds(session, now=now, limit=feed_limit)
        stats.feeds_total = len(feeds)
        feed_meta = {
            feed.id: (feed.source_id, feed.topic_hint_id, feed.url, feed.language) for feed in feeds
        }
        # Loaded once for the whole run, not once per candidate entry.
        recent = await dedup.RecentIndex.load(session, since=window_start)

    log.info("dedup_window_loaded", articles=len(recent), hours=settings.dedup_window_hours)

    log.info("ingest_run_started", run_id=run_id, feeds_due=stats.feeds_total)

    if feeds:
        async with PoliteClient(settings) as client:
            results = await _fetch_all(client, feeds, settings)

            for result in results:
                if result.status == "ok":
                    stats.feeds_ok += 1
                elif result.status == "not_modified":
                    stats.feeds_not_modified += 1
                else:
                    stats.feeds_failed += 1
                    if result.error:
                        stats.errors.append(f"feed {result.feed_id}: {result.error}")

            async with session_scope() as session:
                for result in results:
                    if result.status != "ok":
                        await _record_feed_outcome(session, result, now=datetime.now(UTC))
                batches = await _screen(session, results, feed_meta, stats=stats, settings=settings)
                allowance = await _intake_allowance(session, settings, run_id=run_id, now=now)
                overrides = await load_category_overrides(session)

            compared_at = time.monotonic()
            shared: dict[str, int] = {}
            # With room for everything there is nothing to choose between.
            if 0 < allowance < sum(len(batch.entries) for batch in batches):
                shared = _reported_elsewhere(
                    batches,
                    embedder,
                    since=now - _SHARED_WINDOW,
                    min_cosine=settings.dedup_embedding_min_cosine,
                )
            # Each run starts dealing about where the last one stopped.
            stats.articles_deferred = _deal(
                batches, allowance, shared, start=run_id * max(allowance // 2, 1)
            )
            log.info(
                "ingest_intake",
                run_id=run_id,
                allowance=allowance,
                shared=len(shared),
                compare_seconds=round(time.monotonic() - compared_at, 1),
                chosen=sum(len(batch.entries) for batch in batches),
                deferred=stats.articles_deferred,
            )
            await _enrich_batch(
                _to_enrich(batches, enrich_budget),
                client=client,
                settings=settings,
                stats=stats,
                deadline=Deadline.after(
                    min(settings.ingest_enrich_deadline_seconds, rss_deadline.remaining_seconds / 2)
                ),
            )

        for batch in batches:
            if rss_deadline.expired:
                stats.deadline_reached = True
                log.warning(
                    "ingest_deadline_reached",
                    run_id=run_id,
                    entries_seen=stats.entries_seen,
                    articles_new=stats.articles_new,
                )
                break
            stored = await _store_feed_batch(
                batch,
                overrides=overrides,
                embedder=embedder,
                settings=settings,
                stats=stats,
                deadline=rss_deadline,
                recent=recent,
            )
            async with session_scope() as session:
                await _record_feed_outcome(
                    session,
                    batch.result,
                    now=datetime.now(UTC),
                    complete=stored and batch.deferred == 0,
                )

    await _run_gnews_backfill(settings, embedder, stats=stats, deadline=deadline, recent=recent)

    async with session_scope() as session:
        await session.execute(
            update(IngestRun)
            .where(IngestRun.id == run_id)
            .values(
                finished_at=datetime.now(UTC),
                feeds_total=stats.feeds_total,
                feeds_ok=stats.feeds_ok,
                feeds_not_modified=stats.feeds_not_modified,
                feeds_failed=stats.feeds_failed,
                entries_seen=stats.entries_seen,
                articles_new=stats.articles_new,
                articles_duplicate=stats.articles_duplicate,
                articles_clustered=stats.articles_clustered,
                articles_enriched=stats.articles_enriched,
                deadline_reached=stats.deadline_reached,
                gnews_calls=stats.gnews_calls,
                error="\n".join(stats.errors[:20]) or None,
            )
        )

    log.info(
        "ingest_run_finished",
        run_id=run_id,
        feeds_ok=stats.feeds_ok,
        feeds_failed=stats.feeds_failed,
        articles_new=stats.articles_new,
        articles_duplicate=stats.articles_duplicate,
        articles_clustered=stats.articles_clustered,
    )
    return stats


async def _fetch_all(
    client: PoliteClient, feeds: list[Feed], settings: Settings
) -> list[FeedResult]:
    """Fetch every due feed, bounded concurrency, isolated failures."""
    semaphore = asyncio.Semaphore(settings.ingest_max_feed_concurrency)

    async def one(feed: Feed) -> FeedResult:
        async with semaphore:
            return await fetch_feed(client, feed, settings)

    gathered = await asyncio.gather(*(one(feed) for feed in feeds), return_exceptions=True)

    results: list[FeedResult] = []
    for feed, outcome in zip(feeds, gathered, strict=True):
        if isinstance(outcome, BaseException):
            log.exception("feed_task_crashed", feed_id=feed.id, exc_info=outcome)
            results.append(FeedResult(feed.id, "failed", error=f"task: {outcome!r}"))
        else:
            results.append(outcome)
    return results


@dataclass(slots=True)
class FeedBatch:
    """One feed's entries that are new to us."""

    result: FeedResult
    source_id: int
    topic_hint: str | None
    entries: list[ParsedEntry]
    #: Entries of this feed that are stored already. Never stored again; they
    #: show which stories this outlet has reported.
    held: list[ParsedEntry] = field(default_factory=list)
    deferred: int = 0


#: URLs per screening query.
_SCREEN_BATCH = 500

#: How recent a report has to be to make another outlet's worth storing first.
#: The briefing's own window: an older story is not on the front page.
_SHARED_WINDOW = timedelta(hours=36)


async def _screen(
    session: AsyncSession,
    results: list[FeedResult],
    feed_meta: dict[int, tuple[int, str | None, str, str]],
    *,
    stats: RunStats,
    settings: Settings,
) -> list[FeedBatch]:
    """Each fetched feed with only the entries worth storing, newest first:
    not held already, not in an earlier feed of this run, not a programme
    episode, and not so old that the retention window would delete them."""
    fetched = [result for result in results if result.status == "ok"]
    urls = list({entry.url_canonical for result in fetched for entry in result.entries})
    stored: set[str] = set()
    for start in range(0, len(urls), _SCREEN_BATCH):
        stored |= await dedup.filter_known_urls(session, urls[start : start + _SCREEN_BATCH])
    known = set(stored)

    oldest = datetime.now(UTC) - timedelta(days=settings.article_retention_days)
    batches = []
    for result in fetched:
        fresh = []
        held = []
        for entry in result.entries:
            stats.entries_seen += 1
            if entry.url_canonical in known:
                stats.articles_duplicate += 1
                if entry.url_canonical in stored:
                    held.append(entry)
                continue
            known.add(entry.url_canonical)
            if entry.published_at > oldest and not is_programme_episode(entry.url_canonical):
                fresh.append(entry)
        fresh.sort(key=lambda entry: entry.published_at, reverse=True)
        source_id, topic_hint, _, _ = feed_meta[result.feed_id]
        batches.append(FeedBatch(result, source_id, topic_hint, fresh, held))
    return batches


async def _intake_allowance(
    session: AsyncSession, settings: Settings, *, run_id: int, now: datetime
) -> int:
    """How many new articles this run may store.

    Never more than the day has left. Within that, the share for the time
    since the last run - the schedule is irregular, and a run after twelve
    quiet hours has twelve hours of news to catch up on - or a quarter of
    what is left, so that a first run fills a front page.
    """
    per_day = settings.ingest_max_new_per_day
    stored = await session.scalar(
        select(func.count())
        .select_from(Article)
        .where(Article.fetched_at >= now - timedelta(hours=24))
    )
    left = max(per_day - int(stored or 0), 0)
    last = await session.scalar(select(func.max(IngestRun.started_at)).where(IngestRun.id < run_id))
    hours = min((now - last).total_seconds() / 3600, 24.0) if last is not None else 24.0
    return min(left, max(math.ceil(per_day * hours / 24), math.ceil(left / 4)))


def _reported_elsewhere(
    batches: list[FeedBatch], embedder: Embedder, *, since: datetime, min_cosine: float
) -> dict[str, int]:
    """For each new entry another outlet is also reporting: how many others.

    The same test of "same event" that clusters articles once stored, run
    beforehand over the feeds themselves, held entries included - a report
    that follows one stored this morning is as shared as one that beat it.
    """
    reports = [
        (batch.source_id, entry, is_new)
        for batch in batches
        for entries, is_new in ((batch.entries, True), (batch.held, False))
        for entry in entries
        if entry.published_at >= since
    ]
    if not reports:
        return {}
    vectors = np.asarray(
        embed_article_texts(embedder, [(entry.title, entry.snippet) for _, entry, _ in reports]),
        dtype=np.float32,
    )
    sources = np.array([source_id for source_id, _, _ in reports])
    same_event = vectors @ vectors.T >= min_cosine
    shared = {}
    for index, (source_id, entry, is_new) in enumerate(reports):
        others = len(set(sources[same_event[index]].tolist()) - {source_id})
        if is_new and others:
            shared[entry.url_canonical] = others
    return shared


def _deal(
    batches: list[FeedBatch],
    allowance: int,
    shared: dict[str, int] | None = None,
    *,
    start: int = 0,
) -> int:
    """Cut the batches to ``allowance`` entries and return how many were left
    for a later run.

    Up to half goes to the stories other outlets are also reporting (`shared`),
    widest first: one newest entry from each feed is a page of stories nobody
    else has, with nothing to compare. The rest is dealt one from each feed in
    turn from its newest. Whichever feeds came first used to take everything: a
    front page of one publisher, while the Hindi feeds waited days for their
    turn. A frequent run has fewer places than there are feeds, so ``start``
    says which feed is first; always the same one would do that again.
    """
    shared = shared or {}
    reported = sorted(
        (entry for batch in batches for entry in batch.entries if entry.url_canonical in shared),
        key=lambda entry: (shared[entry.url_canonical], entry.published_at),
        reverse=True,
    )
    chosen = {entry.url_canonical for entry in reported[: allowance // 2]}
    waiting = [
        [entry for entry in batch.entries if entry.url_canonical not in chosen] for batch in batches
    ]
    if waiting:
        first = start % len(waiting)
        waiting = waiting[first:] + waiting[:first]
    left = allowance - len(chosen)
    depth = 0
    while left > 0:
        turn = [entries[depth] for entries in waiting if len(entries) > depth][:left]
        if not turn:
            break
        chosen.update(entry.url_canonical for entry in turn)
        left -= len(turn)
        depth += 1
    for batch in batches:
        kept = [entry for entry in batch.entries if entry.url_canonical in chosen]
        batch.deferred = len(batch.entries) - len(kept)
        batch.entries = kept
    return sum(batch.deferred for batch in batches)


def _to_enrich(batches: list[FeedBatch], budget: int) -> list[ParsedEntry]:
    """The entries missing a picture or a summary, up to the budget, taken
    round the feeds: requests wait their turn per host, so a list grouped by
    publisher would fetch one site at a time."""
    waiting = [
        [entry for entry in batch.entries if not entry.image_url or not entry.snippet]
        for batch in batches
    ]
    deepest = max((len(entries) for entries in waiting), default=0)
    in_turn = [
        entries[depth] for depth in range(deepest) for entries in waiting if len(entries) > depth
    ]
    return in_turn[: max(budget, 0)]


async def _store_feed_batch(
    batch: FeedBatch,
    *,
    overrides: CategoryOverrides,
    embedder: Embedder,
    settings: Settings,
    stats: RunStats,
    deadline: Deadline,
    recent: dedup.RecentIndex,
) -> bool:
    """Store one feed's new entries. True when all of them were dealt with.

    One transaction for the batch. If anything in it is refused, the batch is
    stored again entry by entry, so the one bad entry is dropped and the good
    ones beside it are kept.
    """
    if not batch.entries:
        return True

    # A picture this source puts on every story is its placeholder: stored
    # as no picture, so the card is a text card rather than the same crest.
    async with session_scope() as session:
        placeholders = await placeholder_images(
            session,
            batch.source_id,
            [url for entry in batch.entries if (url := usable_image_url(entry.image_url))],
        )
    for entry in batch.entries:
        if usable_image_url(entry.image_url) in placeholders:
            entry.image_url = None

    try:
        async with session_scope() as session:
            outcome = await store_entries(
                session,
                batch.entries,
                source_id=batch.source_id,
                feed_id=batch.result.feed_id,
                feed_topic_hint=batch.topic_hint,
                overrides=overrides.get(batch.source_id, {}),
                embedder=embedder,
                settings=settings,
                now=datetime.now(UTC),
                recent=recent,
            )
    except Exception as exc:
        log.warning(
            "feed_batch_failed_storing_singly",
            feed_id=batch.result.feed_id,
            entries=len(batch.entries),
            error=type(exc).__name__,
        )
    else:
        # Only once committed: a rolled-back article must not be matched by
        # the next feed's, nor counted.
        recent.rows.extend(outcome.recent)
        stats.articles_new += outcome.new
        stats.articles_duplicate += len(batch.entries) - outcome.new
        stats.articles_clustered += outcome.clustered
        return True

    for entry in batch.entries:
        if deadline.expired:
            stats.deadline_reached = True
            return False
        try:
            async with session_scope() as session:
                await store_entry(
                    session,
                    entry,
                    source_id=batch.source_id,
                    feed_id=batch.result.feed_id,
                    feed_topic_hint=batch.topic_hint,
                    embedder=embedder,
                    settings=settings,
                    stats=stats,
                    now=datetime.now(UTC),
                    recent=recent,
                )
        except Exception as exc:
            stats.errors.append(f"entry {entry.url_canonical}: {type(exc).__name__}: {exc}")
            log.warning("entry_store_failed", url=entry.url_canonical, error=type(exc).__name__)
    return True


@dataclass(slots=True)
class StoredBatch:
    new: int
    clustered: int
    #: Rows for the run's `RecentIndex`.
    recent: list[tuple[int, int, int | None, datetime]]


async def store_entries(
    session: AsyncSession,
    entries: list[ParsedEntry],
    *,
    source_id: int,
    feed_id: int | None,
    feed_topic_hint: str | None,
    overrides: dict[str, str],
    embedder: Embedder,
    settings: Settings,
    now: datetime,
    recent: dedup.RecentIndex,
) -> StoredBatch:
    """`store_entry` for many entries of one source, in a fixed number of
    statements however many there are. The same rules in the same order: an
    entry is compared with what was stored before it, including the entries
    above it in this batch."""
    # Enrichment can resolve two links to one canonical URL.
    unique = list({entry.url_canonical: entry for entry in entries}.values())
    vectors = embed_article_texts(embedder, [(entry.title, entry.snippet) for entry in unique])
    simhashes = [simhash64(entry.title) for entry in unique]
    authors = await _authors(session, source_id, [entry.author_name for entry in unique])

    inserted = await session.execute(
        insert(Article)
        .values(
            [
                {
                    "url_canonical": entry.url_canonical,
                    "title": entry.title[:2000],
                    "snippet": make_snippet(
                        entry.snippet,
                        settings.ingest_snippet_max_chars,
                        summary_max_chars=settings.ingest_summary_max_chars,
                    ),
                    "image_url": usable_image_url(entry.image_url),
                    "source_id": source_id,
                    "feed_id": feed_id,
                    "author_id": authors.get(slugify(entry.author_name))
                    if entry.author_name
                    else None,
                    "language": entry.language,
                    "published_at": entry.published_at,
                    "fetched_at": now,
                    "simhash": simhash,
                    "embedding": vector,
                    "search_vector": func.to_tsvector(
                        cast(tsvector_config(entry.language), REGCONFIG),
                        f"{entry.title} {entry.snippet or ''}",
                    ),
                }
                for entry, vector, simhash in zip(unique, vectors, simhashes, strict=True)
            ]
        )
        .on_conflict_do_nothing(index_elements=[Article.url_canonical])
        .returning(Article.id, Article.url_canonical)
    )
    ids = {url: int(article_id) for article_id, url in inserted.all()}
    stored = [
        (ids[entry.url_canonical], entry, vector, simhash)
        for entry, vector, simhash in zip(unique, vectors, simhashes, strict=True)
        if entry.url_canonical in ids
    ]
    if not stored:
        return StoredBatch(0, 0, [])

    window = timedelta(hours=settings.dedup_window_hours)
    anchors = [min(entry.published_at, now) for _, entry, _, _ in stored]
    neighbours = await dedup.nearest_in_window(
        session,
        [(vector, anchor) for (_, _, vector, _), anchor in zip(stored, anchors, strict=True)],
        window=window,
        exclude=list(ids.values()),
    )
    batch_recent = dedup.RecentIndex()
    matches: list[tuple[int, int]] = []
    for index, (article_id, entry, vector, simhash) in enumerate(stored):
        anchor = anchors[index]
        near = recent.nearest(
            simhash, settings.dedup_simhash_max_distance, around=anchor, window=window
        ) or batch_recent.nearest(
            simhash, settings.dedup_simhash_max_distance, around=anchor, window=window
        )
        if near is not None:
            matches.append((article_id, near[0]))
        else:
            best = neighbours[index]
            for other_index in range(index):
                if abs(stored[other_index][1].published_at - anchor) > window:
                    continue
                similarity = cosine_similarity(vector, stored[other_index][2])
                if best is None or similarity > best.similarity:
                    best = dedup.Neighbour(stored[other_index][0], similarity)
            if best is not None and best.similarity >= settings.dedup_embedding_min_cosine:
                matches.append((article_id, best.article_id))
        batch_recent.add(article_id, simhash, None, entry.published_at)

    clustered = await dedup.attach_many(session, matches)

    topics = [
        {
            "article_id": article_id,
            "topic_id": assignment.topic_id,
            "confidence": assignment.confidence,
            "is_primary": assignment.is_primary,
            "assigned_by": assignment.assigned_by,
        }
        for article_id, entry, _, _ in stored
        for assignment in topics_for(
            overrides,
            raw_categories=entry.raw_categories,
            feed_topic_hint=feed_topic_hint,
            title=entry.title,
            snippet=entry.snippet,
        )
    ]
    if topics:
        await session.execute(
            insert(ArticleTopic)
            .values(topics)
            .on_conflict_do_nothing(index_elements=[ArticleTopic.article_id, ArticleTopic.topic_id])
        )
    return StoredBatch(len(stored), clustered, batch_recent.rows)


async def _authors(
    session: AsyncSession, source_id: int, names: list[str | None]
) -> dict[str, int]:
    """Author ids by slug, creating the ones this source has not had before."""
    by_slug = {slug: name[:200] for name in names if name and (slug := slugify(name))}
    if not by_slug:
        return {}
    await session.execute(
        insert(Author)
        .values(
            [{"source_id": source_id, "name": name, "slug": slug} for slug, name in by_slug.items()]
        )
        .on_conflict_do_nothing(index_elements=[Author.source_id, Author.slug])
    )
    rows = await session.execute(
        select(Author.slug, Author.id).where(
            Author.source_id == source_id, Author.slug.in_(by_slug)
        )
    )
    return {slug: int(author_id) for slug, author_id in rows.all()}


async def _enrich_batch(
    entries: list[ParsedEntry],
    *,
    client: PoliteClient,
    settings: Settings,
    stats: RunStats,
    deadline: Deadline,
) -> None:
    """Fill in missing images, summaries and canonical URLs, best-effort.

    Never raises and never blocks the run: enrichment improves an article the
    feed already gave us, so anything that fails is simply left as it was.
    """
    if not entries:
        return
    semaphore = asyncio.Semaphore(settings.ingest_max_enrich_concurrency)

    async def one(entry: ParsedEntry) -> None:
        async with semaphore:
            if deadline.expired:
                return
            metadata = await enrich(client, entry.url_canonical, settings)
        if metadata.canonical_url:
            entry.url_canonical = metadata.canonical_url
        entry.image_url = entry.image_url or metadata.image_url
        entry.snippet = entry.snippet or metadata.description
        entry.author_name = entry.author_name or metadata.author_name
        if metadata.image_url or metadata.description:
            stats.articles_enriched += 1

    try:
        async with asyncio.timeout(deadline.remaining_seconds):
            await asyncio.gather(*(one(entry) for entry in entries), return_exceptions=True)
    except TimeoutError:
        # Its own budget, not the run's: what is left is stored as it came.
        log.warning("enrichment_deadline_reached", requested=len(entries))
