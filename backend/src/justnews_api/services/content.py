"""Public, unauthenticated content service.

Anonymous browsing over the corpus - no ranking, no personalisation. That is
``services/feed.py``, which requires a signed-in reader.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from justnews_api.repositories import content as repo
from justnews_api.services import ranking
from justnews_api.services.cursor import decode_cursor, encode_cursor
from justnews_api.services.perspectives import PerspectiveGroup, group_by_role
from justnews_core.errors import NotFoundError, ValidationError
from justnews_core.language import normalise_language_code
from justnews_core.models import Edition, Source, StoryCluster, Topic
from justnews_core.text import normalise_text

MAX_PAGE_SIZE = 50
DEFAULT_PAGE_SIZE = 20


@dataclass(frozen=True, slots=True)
class ArticlePage:
    items: list[repo.ArticleRow]
    next_cursor: str | None


def parse_languages(raw: str | None) -> list[str] | None:
    """``"en,es,ar"`` to a validated list. No reader receives a language they
    did not ask for, so junk here is rejected rather than ignored."""
    if not raw:
        return None
    codes: list[str] = []
    for part in raw.split(","):
        code = normalise_language_code(part)
        if code is None:
            raise ValidationError(f"Not a language code: {part.strip()!r}")
        if code not in codes:
            codes.append(code)
    return codes or None


async def get_article_page(
    session: AsyncSession,
    *,
    languages: str | None = None,
    cursor: str | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
    topic: str | None = None,
    topics: list[str] | None = None,
    country: str | None = None,
    source: int | None = None,
) -> ArticlePage:
    if not 1 <= page_size <= MAX_PAGE_SIZE:
        raise ValidationError(f"page_size must be between 1 and {MAX_PAGE_SIZE}.")

    before_published_at, before_id = (None, None)
    if cursor:
        before_published_at, before_id = decode_cursor(cursor)

    # Fetch one extra row to learn whether another page exists without a count.
    rows = await repo.list_articles(
        session,
        languages=parse_languages(languages),
        limit=page_size + 1,
        before_published_at=before_published_at,
        before_id=before_id,
        topic_id=topic,
        topic_ids=topics,
        country=country,
        source_id=source,
    )

    has_more = len(rows) > page_size
    items = await repo.attach_card_details(session, rows[:page_size])
    next_cursor = (
        encode_cursor(items[-1].published_at, items[-1].id) if has_more and items else None
    )
    return ArticlePage(items=items, next_cursor=next_cursor)


async def get_article(session: AsyncSession, article_id: int) -> repo.ArticleRow:
    article = await repo.get_article(session, article_id)
    if article is None:
        raise NotFoundError(f"No article with id {article_id}.")
    return article


async def get_article_topics(session: AsyncSession, article_id: int) -> list[tuple[Topic, bool]]:
    """The topics a live article is filed under, primary first. Raises
    NotFound for a missing or taken-down article, the same as reading it."""
    await get_article(session, article_id)
    return await repo.get_article_topics(session, article_id)


@dataclass(frozen=True, slots=True)
class SourceDetail:
    source: Source
    article_count: int


async def get_source(session: AsyncSession, slug: str) -> SourceDetail:
    """A publisher's own page (fifth pass F3): who they are, and how much of
    their reporting this corpus holds. Inactive sources are not found - a
    publisher we have stopped carrying has no page to land on."""
    source = await repo.get_source_by_slug(session, slug)
    if source is None:
        raise NotFoundError(f"No source {slug!r}.")
    return SourceDetail(
        source=source, article_count=await repo.count_live_articles_for_source(session, source.id)
    )


@dataclass(frozen=True, slots=True)
class StoryDetail:
    cluster: StoryCluster
    articles: list[repo.ArticleRow]
    # Which languages this story is being reported in, and by how many
    # distinct outlets each. Cross-lingual clustering is what makes this
    # answerable at all - it is the same event in three languages, not three
    # events (ADR 0005).
    coverage: list[repo.LanguageCoverage]
    # None when the cluster's articles don't agree on one primary topic -
    # see repositories.content.dominant_topic_for_story.
    category: Topic | None
    # ADR 0013, scoped to this one story rather than a topic's recent
    # clusters - every article in the cluster is live coverage already.
    perspectives: list[PerspectiveGroup]


async def get_story(session: AsyncSession, story_id: int) -> StoryDetail:
    cluster = await repo.get_story_cluster(session, story_id)
    if cluster is None:
        raise NotFoundError(f"No story with id {story_id}.")
    articles = await repo.list_articles_in_cluster(session, story_id)
    coverage = (await repo.language_coverage(session, [story_id])).get(story_id, [])
    category = await repo.dominant_topic_for_story(session, story_id)
    perspectives = group_by_role(await repo.article_source_roles_for_story(session, story_id))
    return StoryDetail(
        cluster=cluster,
        articles=articles,
        coverage=coverage,
        category=category,
        perspectives=perspectives,
    )


@dataclass(frozen=True, slots=True)
class Blindspot:
    """A story with real coverage, none of it in a language the reader reads."""

    cluster: StoryCluster
    coverage: list[repo.LanguageCoverage]


# A story carried by only one outlet is not a blindspot, it is one outlet's
# story. Two is the smallest number that means "this is being reported".
BLINDSPOT_MIN_SOURCES = 2
BLINDSPOT_WINDOW = timedelta(days=3)


async def get_blindspots(
    session: AsyncSession, *, languages: list[str], limit: int = 6
) -> list[Blindspot]:
    """Recent stories nobody is covering in the reader's languages.

    Deliberately not a recommendation: it is a factual statement about where
    coverage exists. That is also why it is honest in a way a partisan
    blindspot feed is not - it counts articles rather than judging outlets.
    """
    clusters = await repo.list_blindspot_clusters(
        session,
        languages=languages,
        since=datetime.now(UTC) - BLINDSPOT_WINDOW,
        min_sources=BLINDSPOT_MIN_SOURCES,
        limit=limit,
    )
    coverage = await repo.language_coverage(session, [cluster.id for cluster in clusters])
    return [
        Blindspot(cluster=cluster, coverage=coverage.get(cluster.id, [])) for cluster in clusters
    ]


@dataclass(frozen=True, slots=True)
class AcrossLanguages:
    cluster: StoryCluster
    #: Every language the story is reported in, counted - including ones the
    #: reader does not read, which are named but never quoted.
    coverage: list[repo.LanguageCoverage]
    #: The story's first headline in each of the reader's languages.
    headlines: list[repo.Headline]


# Two days: long enough that a quiet morning still has a story reported
# across languages, short enough that it is today's news.
ACROSS_LANGUAGES_WINDOW = timedelta(hours=48)


async def get_across_languages(
    session: AsyncSession, *, languages: list[str], limit: int = 4
) -> list[AcrossLanguages]:
    """Stories reported both in the reader's languages and in others.

    The product's cross-lingual clustering, made visible: the same event, and
    how many outlets in each language are reporting it.
    """
    clusters = await repo.list_multilingual_clusters(
        session,
        languages=languages,
        since=datetime.now(UTC) - ACROSS_LANGUAGES_WINDOW,
        limit=limit,
    )
    ids = [cluster.id for cluster in clusters]
    coverage = await repo.language_coverage(session, ids)
    headlines = await repo.first_headlines(session, ids, languages)
    return [
        AcrossLanguages(
            cluster=cluster,
            coverage=coverage.get(cluster.id, []),
            headlines=headlines.get(cluster.id, []),
        )
        for cluster in clusters
        if headlines.get(cluster.id)
    ]


# A day and a half: yesterday evening's story is still this morning's news.
BRIEFING_WINDOW = timedelta(hours=36)
#: Stories scored for the briefing, taken widest first.
BRIEFING_POOL = 60
BRIEFING_HEADLINES = 4
#: Outlets that make a story worth briefing with no second headline to read.
BRIEFING_WIDE = 3


@dataclass(frozen=True, slots=True)
class BriefingStory:
    #: The report that stands for the story, in the reader's language.
    article: repo.ArticleRow
    #: How other outlets headlined it, in the reader's languages only.
    headlines: list[repo.OutletHeadline]
    #: Every language it is reported in, counted.
    coverage: list[repo.LanguageCoverage]


def briefing_score(cluster: StoryCluster, *, now: datetime, comparable: bool = False) -> float:
    """How much a story belongs in the briefing: how many newsrooms chose to
    report it and in how many languages, halved for every twelve hours since
    it was last added to. Logarithmic, so ten outlets do not outweigh two by
    five times. `comparable` - a second headline in the reader's languages to
    set beside the first - helps, but a big story told once still beats a
    small one told twice. Nothing else about the reader enters."""
    age_hours = max((now - cluster.last_seen_at).total_seconds() / 3600, 0.0)
    breadth = math.log(1 + cluster.source_count) + 0.5 * math.log(max(cluster.language_count, 1))
    return (breadth + (0.5 if comparable else 0.0)) * math.exp2(-age_hours / 12.0)


def choose_headlines(
    headlines: list[repo.OutletHeadline], *, lead: repo.OutletHeadline, limit: int
) -> list[repo.OutletHeadline]:
    """The headlines set beside the lead's: one in each of the reader's other
    languages before a second in any, and never the same words twice - wire
    copy run by three outlets is one headline, not a comparison."""
    said = {normalise_text(lead.title).casefold()}
    distinct = []
    for headline in headlines:
        words = normalise_text(headline.title).casefold()
        if headline.article_id != lead.article_id and words not in said:
            said.add(words)
            distinct.append(headline)
    heard = {lead.language}
    first: list[repo.OutletHeadline] = []
    rest: list[repo.OutletHeadline] = []
    for headline in distinct:
        (rest if headline.language in heard else first).append(headline)
        heard.add(headline.language)
    return (first + rest)[:limit]


async def get_briefing(
    session: AsyncSession, *, languages: list[str], limit: int, now: datetime | None = None
) -> list[BriefingStory]:
    """The few stories most newsrooms are reporting, each with how they put it.

    Finite on purpose: a reader can finish it. `languages` is in the reader's
    order, and the first one a story is reported in is the one it is told in.
    """
    now = now or datetime.now(UTC)
    clusters = await repo.list_widely_reported(
        session, languages=languages, since=now - BRIEFING_WINDOW, limit=BRIEFING_POOL
    )
    reports = await repo.outlet_headlines(session, [c.id for c in clusters], languages)
    order = {language: index for index, language in enumerate(languages)}
    leads = {
        story_id: min(
            options, key=lambda h: (order[h.language], not h.illustrated, -h.trust, h.article_id)
        )
        for story_id, options in reports.items()
    }
    beside = {
        story_id: choose_headlines(
            reports[story_id], lead=leads[story_id], limit=BRIEFING_HEADLINES
        )
        for story_id in leads
    }
    # The briefing promises how each newsroom put it. Two outlets, one of them
    # unreadable or running the same words, is not that.
    clusters = [c for c in clusters if beside.get(c.id) or c.source_count >= BRIEFING_WIDE]
    clusters.sort(
        key=lambda c: (-briefing_score(c, now=now, comparable=bool(beside.get(c.id))), c.id)
    )
    ids = [cluster.id for cluster in clusters[:limit] if cluster.id in leads]
    coverage = await repo.language_coverage(session, ids)
    rows = await repo.get_articles_by_id(session, [leads[i].article_id for i in ids])
    articles = {
        row.story_cluster_id: row
        for row in await repo.attach_card_details(session, list(rows.values()))
    }
    return [
        BriefingStory(
            article=articles[story_id],
            headlines=beside[story_id],
            coverage=coverage.get(story_id, []),
        )
        for story_id in ids
        if story_id in articles
    ]


# Long enough that a quiet overnight window still has something in it, short
# enough that "trending" means now rather than this week.
TRENDING_WINDOW = timedelta(hours=24)


async def get_trending(
    session: AsyncSession, *, languages: list[str] | None, limit: int = 6
) -> list[repo.ArticleRow]:
    return await repo.list_trending(
        session,
        languages=languages,
        since=datetime.now(UTC) - TRENDING_WINDOW,
        limit=limit,
    )


#: How many recent articles the signed-out importance order considers.
TOP_CANDIDATE_POOL = 300
MAX_TOP_ARTICLES = 30


async def get_top_articles(
    session: AsyncSession,
    *,
    languages: list[str] | None,
    limit: int,
    topics: list[str] | None = None,
    now: datetime | None = None,
) -> list[repo.ArticleRow]:
    """The signed-out importance order: recent articles scored by recency,
    breadth of coverage and source trust, one per story, spread across
    sources - see ``ranking.score_for_everyone``.

    A bounded list, not a feed: Home takes its editorial tiers from it and
    continues with the ordinary cursor-paginated stream, so this has no
    cursor of its own.
    """
    if not 1 <= limit <= MAX_TOP_ARTICLES:
        raise ValidationError(f"limit must be between 1 and {MAX_TOP_ARTICLES}.")
    now = now or datetime.now(UTC)
    pool = await repo.list_articles_window(
        session,
        languages=languages,
        upper_bound=now,
        exclude_article_ids=None,
        limit=TOP_CANDIDATE_POOL,
        topic_ids=topics,
    )
    scored = ranking.dedupe_story_clusters(ranking.score_for_everyone(pool, now=now))
    # Diversify a margin past `limit`, then hold each source to about a fifth
    # of the list: 18 of the first 30 on Top were one publisher's briefs.
    ordered = ranking.diversify(scored, limit=limit * 3)
    capped = ranking.cap_per_source(ordered, cap=max(2, math.ceil(limit / 5)), limit=limit)
    return await repo.attach_card_details(session, capped)


#: The most topics one Discover request may filter to - "Make it yours" picks
#: are a handful, and an unbounded IN list is an easy way to make a query slow.
MAX_TOPIC_FILTER = 12


def parse_topics(value: str | None) -> list[str] | None:
    """``"medtop:11000000,medtop:15000000"`` into ids, de-duplicated in order.

    Ids are passed through, not validated against the taxonomy: an unknown id
    matches nothing, the same answer as a topic with no articles.
    """
    if not value:
        return None
    ids: list[str] = []
    for part in value.split(","):
        part = part.strip()
        if part and part not in ids:
            ids.append(part)
    if len(ids) > MAX_TOPIC_FILTER:
        raise ValidationError(f"At most {MAX_TOPIC_FILTER} topics per request.")
    return ids or None


async def list_editions(session: AsyncSession, *, languages: list[str] | None) -> list[Edition]:
    return await repo.list_editions(session, languages=languages)


# A discovery list for onboarding, not a directory - bounded so a reader
# meets a handful of recognisable names, not the entire source table.
SOURCE_DISCOVERY_LIMIT = 12


async def list_sources_for_language(session: AsyncSession, *, language: str) -> list[Source]:
    code = normalise_language_code(language)
    if code is None:
        raise ValidationError(f"Not a language code: {language!r}")
    return await repo.list_sources_for_language(
        session, language=code, limit=SOURCE_DISCOVERY_LIMIT
    )


async def list_all_sources(session: AsyncSession) -> list[Source]:
    return await repo.list_all_sources(session)
