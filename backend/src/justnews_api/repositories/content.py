"""Read-side queries over the content tables.

Repositories issue SQL and return rows. They hold no business rules - ranking,
filtering policy and cursor semantics live in the service layer.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    ColumnElement,
    Select,
    and_,
    case,
    delete,
    exists,
    false,
    func,
    or_,
    select,
    true,
    tuple_,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, defer

from justnews_core.language import tsvector_config
from justnews_core.models import (
    Article,
    ArticleTopic,
    Comment,
    Edition,
    FeatureFlag,
    InteractionEvent,
    Source,
    StoryCluster,
    Topic,
    UserProfile,
)


@dataclass(frozen=True, slots=True)
class ClusterCoverage:
    """Audit §21's diversity line - "7 sources / 4 countries / 2 languages".

    One object, not four independently-optional counts on `ArticleRow`: the
    four numbers only ever exist together (they all come from the same
    `StoryCluster` row) and this makes that structural rather than a
    convention four separate `int | None` fields would rely on the reader to
    notice.
    """

    articles: int
    sources: int
    languages: int
    countries: int
    #: When this story cluster first appeared and when it was last added to -
    #: real `StoryCluster` columns, already joined by every query that builds
    #: an `ArticleRow`. Fourth-pass §19's `timeline` card variant is the first
    #: reader to need them; nothing new is fetched to carry them.
    first_seen_at: datetime
    last_seen_at: datetime
    #: A few of the outlets covering the story, most trusted first - the
    #: favicons on a Discover card's "26 sources" line. Empty until
    #: `attach_card_details` fills it; `sources` is the full count either way.
    outlets: tuple[Outlet, ...] = ()
    #: Which languages the story is reported in, the most-covered first - a
    #: card's "also in हिन्दी, Español". Filled by `attach_card_details` for
    #: stories in more than one language; empty otherwise.
    language_codes: tuple[str, ...] = ()

    @classmethod
    def from_cluster(cls, cluster: StoryCluster) -> ClusterCoverage:
        return cls(
            articles=cluster.article_count,
            sources=cluster.source_count,
            languages=cluster.language_count,
            countries=cluster.country_count,
            first_seen_at=cluster.first_seen_at,
            last_seen_at=cluster.last_seen_at,
        )


@dataclass(frozen=True, slots=True)
class Outlet:
    slug: str
    name: str
    homepage_url: str


@dataclass(frozen=True, slots=True)
class ArticleRow:
    id: int
    title: str
    snippet: str | None
    image_url: str | None
    url_canonical: str
    language: str
    published_at: datetime
    source_id: int
    source_name: str
    source_slug: str
    story_cluster_id: int | None
    # ADR 0013's Perspectives fact, carried onto the row for the fourth-pass
    # `perspective` card variant - `None` for the large majority of sources
    # that carry no assigned role, same as everywhere else this field is used.
    source_role: str | None = None
    # Internal only - never exposed on ArticleOut. The Stage 5 ranker's one
    # use for it; a public API response has no business telling a client how
    # much we trust the source.
    source_trust_score: float = 0.5
    # `None` whenever `story_cluster_id` is null (most articles are not part
    # of a cluster at all, which is a different fact from "a cluster of one").
    # Never inferred from `story_cluster_id` alone: a cluster genuinely can
    # have a single source, and `coverage.sources == 1` says that honestly
    # rather than the caller having to guess it from an id.
    coverage: ClusterCoverage | None = None
    #: Comments and replies on the article's story, or on the article alone
    #: when it is in none. Filled by `attach_card_details`; `None` anywhere
    #: else, and everywhere while comments are switched off.
    comment_count: int | None = None

    @classmethod
    def from_pair(cls, article: Article, source: Source) -> ArticleRow:
        """For the two callers with no cluster in scope (Aquila slots,
        admin's own listing query) - narrower queries this chunk did not
        touch. `from_row` is the real constructor; this is `cluster=None`."""
        return cls.from_row(article, source, None)

    @classmethod
    def from_row(cls, article: Article, source: Source, cluster: StoryCluster | None) -> ArticleRow:
        return cls(
            id=article.id,
            title=article.title,
            snippet=article.snippet,
            image_url=article.image_url,
            url_canonical=article.url_canonical,
            language=article.language,
            published_at=article.published_at,
            source_id=source.id,
            source_name=source.name,
            source_slug=source.slug,
            story_cluster_id=article.story_cluster_id,
            source_role=source.source_role,
            source_trust_score=source.trust_score,
            coverage=ClusterCoverage.from_cluster(cluster) if cluster else None,
        )


def _base_query() -> Select[tuple[Article, Source, StoryCluster]]:
    # The `StoryCluster` in this type is optimistic - SQLAlchemy's stubs do
    # not carry the outer join's nullability into the element type, and
    # every unpacking call site below binds it to a `StoryCluster | None`
    # anyway, so this is a documented gap in the annotation rather than a
    # runtime risk.
    # The one choke point every read path shares: a taken-down article stops
    # existing for readers here, without the row itself being deleted (the
    # admin console and the audit log both need it to still be there).
    #
    # Outer-joined to `story_clusters`, not inner: most articles carry no
    # `story_cluster_id` at all (clustering only happens on the second
    # article of a story - see `dedup.attach_to_cluster`), and an inner join
    # would silently drop every one of them from every feed. The join itself
    # is a single indexed primary-key lookup per row, which is why it is
    # unconditional here rather than a second query only some callers pay for.
    return (
        select(Article, Source, StoryCluster)
        .join(Source, Article.source_id == Source.id)
        .outerjoin(StoryCluster, StoryCluster.id == Article.story_cluster_id)
        .where(Article.removed_at.is_(None))
    )


async def list_articles(
    session: AsyncSession,
    *,
    languages: list[str] | None,
    limit: int,
    before_published_at: datetime | None,
    before_id: int | None,
    exclude_article_ids: set[int] | None = None,
    topic_id: str | None = None,
    topic_ids: list[str] | None = None,
    country: str | None = None,
    source_id: int | None = None,
) -> list[ArticleRow]:
    """Keyset pagination over ``(published_at DESC, id DESC)``.

    Keyset, not offset: on a feed that gains rows every fifteen minutes, an
    offset silently repeats and skips items as the underlying set shifts.
    """
    query = _base_query().order_by(Article.published_at.desc(), Article.id.desc()).limit(limit)

    if languages:
        query = query.where(Article.language.in_(languages))
    if exclude_article_ids:
        query = query.where(Article.id.notin_(exclude_article_ids))
    if topic_id:
        query = query.where(
            Article.id.in_(select(ArticleTopic.article_id).where(ArticleTopic.topic_id == topic_id))
        )
    if topic_ids:
        query = query.where(
            Article.id.in_(
                select(ArticleTopic.article_id).where(ArticleTopic.topic_id.in_(topic_ids))
            )
        )
    if country:
        # An edition is a language *and* a place; the place lives on the
        # publisher, not the article.
        query = query.where(Source.country == country)
    if source_id is not None:
        query = query.where(Article.source_id == source_id)
    if before_published_at is not None and before_id is not None:
        # sa.tuple_(), not a Python tuple. Writing
        # ``(Article.published_at, Article.id) < (ts, id)`` looks identical but
        # is evaluated by Python, not SQL: the tuple protocol compares element
        # zero first, discards the id entirely, and emits a bare
        # ``published_at < ts``. Feeds publish in batches, so articles routinely
        # share a timestamp - and every one of them after the first would be
        # silently skipped. This emits a real SQL row-value comparison, which
        # Postgres can also satisfy straight from the composite index.
        query = query.where(
            tuple_(Article.published_at, Article.id) < (before_published_at, before_id)
        )

    result = await session.execute(query)
    return [
        ArticleRow.from_row(article, source, cluster) for article, source, cluster in result.all()
    ]


async def list_articles_window(
    session: AsyncSession,
    *,
    languages: list[str] | None,
    upper_bound: datetime,
    exclude_article_ids: set[int] | None,
    limit: int,
    topic_ids: list[str] | None = None,
) -> list[ArticleRow]:
    """A bounded, reproducible candidate pool for the Stage 5 ranker:
    everything published at or before ``upper_bound``, most recent first.

    Deliberately not keyset-continued the way ``list_articles`` is. The
    ranker scores this whole window and reorders it, so "the next page" has
    no fixed relationship to any one row's ``(published_at, id)`` - what has
    to stay fixed across pages of *one ranked feed* is the window itself.
    Freezing it by bounding on ``upper_bound`` is what makes offset slicing
    into the ranked result safe: nothing published after the bound can enter
    this query, ever, so the classic offset-pagination bug (a live-growing
    table shifting rows underneath a fixed offset) cannot occur here - see
    ``services.ranking``.
    """
    query = (
        _base_query()
        .where(Article.published_at <= upper_bound)
        .order_by(Article.published_at.desc(), Article.id.desc())
        .limit(limit)
    )
    if languages:
        query = query.where(Article.language.in_(languages))
    if exclude_article_ids:
        query = query.where(Article.id.notin_(exclude_article_ids))
    if topic_ids:
        query = query.where(
            Article.id.in_(
                select(ArticleTopic.article_id).where(ArticleTopic.topic_id.in_(topic_ids))
            )
        )

    result = await session.execute(query)
    return [
        ArticleRow.from_row(article, source, cluster) for article, source, cluster in result.all()
    ]


async def get_article(session: AsyncSession, article_id: int) -> ArticleRow | None:
    result = await session.execute(_base_query().where(Article.id == article_id))
    row = result.first()
    if row is None:
        return None
    article, source, cluster = row
    return ArticleRow.from_row(article, source, cluster)


async def get_article_including_removed(
    session: AsyncSession, article_id: int
) -> ArticleRow | None:
    """For the admin console only - every other caller must go through
    ``get_article``, which is what makes a takedown actually take an article
    down everywhere else."""
    query = (
        select(Article, Source, StoryCluster)
        .join(Source, Article.source_id == Source.id)
        .outerjoin(StoryCluster, StoryCluster.id == Article.story_cluster_id)
        .where(Article.id == article_id)
    )
    row = (await session.execute(query)).first()
    if row is None:
        return None
    article, source, cluster = row
    return ArticleRow.from_row(article, source, cluster)


async def get_articles_by_id(
    session: AsyncSession, article_ids: list[int]
) -> dict[int, ArticleRow]:
    """Batch lookup, e.g. resolving a page of save/follow rows to articles in
    one query instead of N."""
    if not article_ids:
        return {}
    result = await session.execute(_base_query().where(Article.id.in_(set(article_ids))))
    return {
        article.id: ArticleRow.from_row(article, source, cluster)
        for article, source, cluster in result.all()
    }


async def get_article_topics(session: AsyncSession, article_id: int) -> list[tuple[Topic, bool]]:
    result = await session.execute(
        select(Topic, ArticleTopic.is_primary)
        .join(ArticleTopic, ArticleTopic.topic_id == Topic.id)
        .where(ArticleTopic.article_id == article_id)
        .order_by(ArticleTopic.is_primary.desc(), Topic.id)
    )
    return list(result.tuples().all())


async def set_article_topics(
    session: AsyncSession, article_id: int, assignments: list[tuple[str, bool]]
) -> None:
    """Full replace, not a diff - the same posture the onboarding topic
    picker's own submit already takes toward a checked-box set, and the one
    that lets the editor enforce "never leave an article with zero topics"
    as a single invariant on the replacement set rather than reasoning
    about adds and removes separately.

    Stable against ingestion's own backfill: `classify.py`'s backfill only
    ever touches articles with zero `article_topics` rows (an
    `on_conflict_do_nothing` insert), so a manual override here is never
    silently reclassified - the one case that *would* look untagged to the
    backfill (deleting every topic) is exactly what the caller's
    zero-topic rejection exists to prevent.
    """
    await session.execute(delete(ArticleTopic).where(ArticleTopic.article_id == article_id))
    session.add_all(
        [
            ArticleTopic(
                article_id=article_id,
                topic_id=topic_id,
                is_primary=is_primary,
                confidence=1.0,
                assigned_by="manual",
            )
            for topic_id, is_primary in assignments
        ]
    )
    await session.flush()


def _search_predicates(
    *,
    query_text: str,
    languages: list[str] | None,
    topic_id: str | None,
    source_id: int | None,
    published_after: datetime | None,
    published_before: datetime | None,
) -> list[Any]:
    """What a search matches, in one place.

    Extracted so the result list and the result *count* cannot drift apart -
    a total that counts something different from what the page lists is worse
    than no total at all.

    Each language's articles are matched with the query stemmed as that
    language, which is how they were indexed. One query for all of them finds
    only words that happen to be their own stem: "Nvidia" is indexed as
    "nvidi" in Spanish, so a reader of English and Spanish got no Spanish.
    With no language given, ``simple`` matches literal words.
    """

    def matches(config: str) -> Any:
        return Article.search_vector.op("@@")(func.websearch_to_tsquery(config, query_text))

    predicates: list[Any] = [
        or_(
            *(
                and_(Article.language == language, matches(tsvector_config(language)))
                for language in languages
            )
        )
        if languages
        else matches("simple")
    ]
    if topic_id:
        # The same containment the topic feed uses, so "search within a topic"
        # and "browse that topic" cannot disagree about what is in it.
        predicates.append(
            Article.id.in_(select(ArticleTopic.article_id).where(ArticleTopic.topic_id == topic_id))
        )
    if source_id is not None:
        predicates.append(Article.source_id == source_id)
    if published_after is not None:
        predicates.append(Article.published_at >= published_after)
    if published_before is not None:
        predicates.append(Article.published_at < published_before)
    return predicates


async def search_articles(
    session: AsyncSession,
    *,
    query_text: str,
    languages: list[str] | None,
    topic_id: str | None,
    source_id: int | None,
    published_after: datetime | None,
    published_before: datetime | None,
    limit: int,
    before_published_at: datetime | None,
    before_id: int | None,
) -> list[ArticleRow]:
    """Full text search over ``search_vector``, ranked by recency rather than
    rank - simple enough to share the exact keyset pagination ``list_articles``
    already uses, and search results skew toward "what just happened" anyway.
    """
    query = (
        _base_query()
        .where(
            *_search_predicates(
                query_text=query_text,
                languages=languages,
                topic_id=topic_id,
                source_id=source_id,
                published_after=published_after,
                published_before=published_before,
            )
        )
        .order_by(Article.published_at.desc(), Article.id.desc())
        .limit(limit)
    )
    if before_published_at is not None and before_id is not None:
        query = query.where(
            tuple_(Article.published_at, Article.id) < (before_published_at, before_id)
        )

    result = await session.execute(query)
    return [
        ArticleRow.from_row(article, source, cluster) for article, source, cluster in result.all()
    ]


async def count_search_articles(
    session: AsyncSession,
    *,
    query_text: str,
    languages: list[str] | None,
    topic_id: str | None,
    source_id: int | None,
    published_after: datetime | None,
    published_before: datetime | None,
) -> int:
    """How many articles the search matches in total.

    Audit §28 asks the results heading to say "234 results". A keyset-paginated
    feed cannot know that from the page it just returned, so this is a second
    query - deliberately, and only on the first page (see the service).

    The ``Source`` join and the ``removed_at`` filter are repeated from
    ``_base_query`` rather than reused: that helper selects entities, and
    wrapping it in a subquery would put the columns the predicates reference
    out of scope. The join is kept even though a count needs no columns from
    it, because ``source_id`` is a non-null foreign key and dropping the join
    would be a silent assumption about that staying true.
    """
    result = await session.execute(
        select(func.count())
        .select_from(Article)
        .join(Source, Article.source_id == Source.id)
        .where(
            Article.removed_at.is_(None),
            *_search_predicates(
                query_text=query_text,
                languages=languages,
                topic_id=topic_id,
                source_id=source_id,
                published_after=published_after,
                published_before=published_before,
            ),
        )
    )
    return int(result.scalar_one())


async def search_sources(session: AsyncSession, *, query: str, limit: int) -> list[Source]:
    """Sources whose name matches the search query - the other half of §21's
    result grouping, alongside `topics.search_topics`. A reader who typed a
    publisher's name should see that publisher as a match, not only articles
    that happen to mention it in their text."""
    pattern = f"%{query}%"
    result = await session.execute(
        select(Source)
        .where(Source.active.is_(True), Source.name.ilike(pattern))
        .order_by(Source.name)
        .limit(limit)
    )
    return list(result.scalars().all())


async def list_story_clusters(
    session: AsyncSession, *, limit: int, min_sources: int
) -> list[StoryCluster]:
    """Clusters covered by several sources - the ones worth showing as a story."""
    query = (
        select(StoryCluster)
        .where(StoryCluster.source_count >= min_sources)
        .order_by(StoryCluster.last_seen_at.desc())
        .limit(limit)
    )
    return list((await session.execute(query)).scalars().all())


async def get_story_cluster(session: AsyncSession, story_id: int) -> StoryCluster | None:
    return await session.get(StoryCluster, story_id)


async def list_articles_in_cluster(session: AsyncSession, story_id: int) -> list[ArticleRow]:
    """Every article this story clustered together - cross-lingual by
    construction, since the dedup layer that built the cluster compared
    multilingual embeddings, not text."""
    query = (
        _base_query()
        .where(Article.story_cluster_id == story_id)
        .order_by(Article.published_at.asc())
    )
    result = await session.execute(query)
    return [
        ArticleRow.from_row(article, source, cluster) for article, source, cluster in result.all()
    ]


async def dominant_topic_for_story(session: AsyncSession, story_id: int) -> Topic | None:
    """The story page's "category" eyebrow: whichever topic the most of this
    cluster's articles carry as their primary tag. `None` when the cluster's
    articles disagree entirely or carry none - an eyebrow naming a category
    only a third of the coverage actually uses would be a claim this page
    has no basis for, so it is simply omitted rather than guessed."""
    live = await session.scalar(
        select(func.count()).where(
            Article.story_cluster_id == story_id, Article.removed_at.is_(None)
        )
    )
    result = await session.execute(
        select(ArticleTopic.topic_id, func.count())
        .join(Article, Article.id == ArticleTopic.article_id)
        .where(
            Article.story_cluster_id == story_id,
            Article.removed_at.is_(None),
            ArticleTopic.is_primary.is_(True),
        )
        .group_by(ArticleTopic.topic_id)
        .order_by(func.count().desc(), ArticleTopic.topic_id)
        .limit(1)
    )
    row = result.first()
    # "The most articles" must be more than half of them: the most common tag
    # among three reports that carry one each is one report's word, and it
    # once labelled an election story Sport.
    if row is None or not live or row[1] * 2 <= live:
        return None
    return await session.get(Topic, row[0])


async def article_source_roles_for_story(
    session: AsyncSession, story_id: int
) -> list[tuple[str | None, int, str, str, str]]:
    """One row per live article in this cluster, carrying its publisher's
    role - the raw material `services.perspectives.group_by_role` groups.
    Every article in the cluster is live coverage, so unlike the topic-scoped
    version this needs no "recent clusters" window of its own."""
    result = await session.execute(
        select(Source.source_role, Source.id, Source.slug, Source.name, Source.homepage_url)
        .select_from(Article)
        .join(Source, Source.id == Article.source_id)
        .where(Article.story_cluster_id == story_id, Article.removed_at.is_(None))
    )
    return list(result.tuples().all())


async def corpus_stats(session: AsyncSession) -> dict[str, int]:
    articles = await session.scalar(select(func.count()).select_from(Article))
    sources = await session.scalar(select(func.count()).select_from(Source))
    clusters = await session.scalar(select(func.count()).select_from(StoryCluster))
    languages = await session.scalar(select(func.count(func.distinct(Article.language))))
    return {
        "articles": articles or 0,
        "sources": sources or 0,
        "story_clusters": clusters or 0,
        "languages": languages or 0,
    }


@dataclass(frozen=True, slots=True)
class LanguageCoverage:
    """How much of one story is written in one language."""

    language: str
    article_count: int
    source_count: int


async def language_coverage(
    session: AsyncSession, story_ids: list[int]
) -> dict[int, list[LanguageCoverage]]:
    """Per story, how many articles and distinct sources cover it in each
    language.

    The one query behind both the coverage breakdown on a story page and the
    blindspot rail, which ask the same question from opposite directions:
    "who is covering this, and in what language" versus "which stories is
    nobody covering in the language I read".

    Ordered by article count so the dominant language of a story leads.
    """
    if not story_ids:
        return {}

    result = await session.execute(
        select(
            Article.story_cluster_id,
            Article.language,
            func.count(Article.id),
            func.count(func.distinct(Article.source_id)),
        )
        .where(Article.story_cluster_id.in_(story_ids), Article.removed_at.is_(None))
        .group_by(Article.story_cluster_id, Article.language)
        .order_by(func.count(Article.id).desc(), Article.language)
    )

    coverage: dict[int, list[LanguageCoverage]] = {story_id: [] for story_id in story_ids}
    for story_id, language, articles, sources in result.all():
        if story_id is not None:
            coverage[story_id].append(
                LanguageCoverage(language=language, article_count=articles, source_count=sources)
            )
    return coverage


async def list_blindspot_clusters(
    session: AsyncSession,
    *,
    languages: list[str],
    since: datetime,
    min_sources: int,
    limit: int,
) -> list[StoryCluster]:
    """Stories being covered, but not in any language this reader reads.

    The honest analogue of a partisan "blindspot": it counts articles that
    exist rather than scoring anyone's politics, and it is only possible
    because clustering here is cross-lingual - the same event reported in
    Spanish and Hindi collapses into one cluster, so "covered, but not for
    you" is a question the data can actually answer.

    `min_sources` guards against surfacing a single outlet's story as though
    the world were covering it; requiring zero articles in the reader's own
    languages is what makes it a blindspot rather than merely foreign news
    they have already seen.
    """
    if not languages:
        return []

    covered_here = (
        select(Article.story_cluster_id)
        .where(
            Article.story_cluster_id.is_not(None),
            Article.language.in_(languages),
            Article.removed_at.is_(None),
        )
        .scalar_subquery()
    )

    query = (
        select(StoryCluster)
        .where(
            StoryCluster.last_seen_at >= since,
            StoryCluster.source_count >= min_sources,
            StoryCluster.id.not_in(covered_here),
        )
        .order_by(StoryCluster.source_count.desc(), StoryCluster.last_seen_at.desc())
        .limit(limit)
    )
    return list((await session.execute(query)).scalars().all())


async def list_multilingual_clusters(
    session: AsyncSession, *, languages: list[str], since: datetime, limit: int
) -> list[StoryCluster]:
    """Recent stories reported in more than one language, at least one of
    them a language this reader reads - the front page's "Across languages".

    The mirror of `list_blindspot_clusters`: that one asks what is covered
    only elsewhere, this one what is covered both here and elsewhere. Widest
    first: a story in three languages says more about how the world is
    reading an event than one in two.
    """
    if not languages:
        return []
    covered_here = (
        select(Article.story_cluster_id)
        .where(
            Article.story_cluster_id.is_not(None),
            Article.language.in_(languages),
            Article.removed_at.is_(None),
        )
        .scalar_subquery()
    )
    query = (
        select(StoryCluster)
        .where(
            StoryCluster.last_seen_at >= since,
            StoryCluster.language_count >= 2,
            StoryCluster.id.in_(covered_here),
        )
        .order_by(
            StoryCluster.language_count.desc(),
            StoryCluster.source_count.desc(),
            StoryCluster.last_seen_at.desc(),
        )
        .limit(limit)
    )
    return list((await session.execute(query)).scalars().all())


@dataclass(frozen=True, slots=True)
class Headline:
    """One language's headline for a story: its earliest report in it."""

    story_id: int
    language: str
    article_id: int
    title: str
    source_name: str


async def list_widely_reported(
    session: AsyncSession, *, languages: list[str], since: datetime, limit: int
) -> list[StoryCluster]:
    """Stories still being reported since `since`, by two outlets or more, with
    at least one live report in `languages`. Most outlets first."""
    if not languages:
        return []
    readable = (
        select(Article.story_cluster_id)
        .where(
            Article.story_cluster_id.is_not(None),
            Article.language.in_(languages),
            Article.published_at >= since,
            Article.removed_at.is_(None),
        )
        .scalar_subquery()
    )
    query = (
        select(StoryCluster)
        .where(
            StoryCluster.last_seen_at >= since,
            StoryCluster.source_count >= 2,
            StoryCluster.id.in_(readable),
        )
        .order_by(
            StoryCluster.source_count.desc(),
            StoryCluster.last_seen_at.desc(),
            StoryCluster.id.desc(),
        )
        .limit(limit)
    )
    return list((await session.scalars(query)).all())


@dataclass(frozen=True, slots=True)
class OutletHeadline:
    """How one outlet headlined a story: its latest report on it."""

    story_id: int
    article_id: int
    title: str
    url: str
    language: str
    source_name: str
    source_slug: str
    country: str | None
    trust: float
    illustrated: bool


async def outlet_headlines(
    session: AsyncSession, story_ids: list[int], languages: list[str]
) -> dict[int, list[OutletHeadline]]:
    """Per story, each outlet's latest live headline in `languages`, most
    trusted outlet first. As in `first_headlines`, only languages the reader
    asked for are ever quoted."""
    if not story_ids or not languages:
        return {}
    latest = (
        select(
            Article.id.label("article_id"),
            func.row_number()
            .over(
                partition_by=(Article.story_cluster_id, Article.source_id),
                order_by=(Article.published_at.desc(), Article.id.desc()),
            )
            .label("rank"),
        )
        .where(
            Article.story_cluster_id.in_(story_ids),
            Article.language.in_(languages),
            Article.removed_at.is_(None),
        )
        .subquery()
    )
    rows = await session.execute(
        select(Article, Source)
        .join(latest, latest.c.article_id == Article.id)
        .join(Source, Source.id == Article.source_id)
        .where(latest.c.rank == 1)
        .order_by(Source.trust_score.desc(), Article.id)
        .options(defer(Article.embedding), defer(Article.search_vector))
    )
    headlines: dict[int, list[OutletHeadline]] = {}
    for article, source in rows.tuples().all():
        if article.story_cluster_id is None:
            continue
        headlines.setdefault(article.story_cluster_id, []).append(
            OutletHeadline(
                story_id=article.story_cluster_id,
                article_id=article.id,
                title=article.title,
                url=article.url_canonical,
                language=article.language,
                source_name=source.name,
                source_slug=source.slug,
                country=source.country,
                trust=source.trust_score,
                illustrated=bool(article.image_url and article.snippet),
            )
        )
    return headlines


async def first_headlines(
    session: AsyncSession, story_ids: list[int], languages: list[str]
) -> dict[int, list[Headline]]:
    """Per story, the first live report in each of `languages` - one query.

    Only the reader's own languages: a headline is content, and no query
    returns content in a language the reader did not ask for. Other
    languages are still counted (`language_coverage`), just not quoted.
    """
    if not story_ids or not languages:
        return {}
    ranked = (
        select(
            Article.story_cluster_id.label("story_id"),
            Article.language,
            Article.id.label("article_id"),
            Article.title,
            Source.name.label("source_name"),
            func.row_number()
            .over(
                partition_by=(Article.story_cluster_id, Article.language),
                order_by=(Article.published_at.asc(), Article.id.asc()),
            )
            .label("rank"),
        )
        .join(Source, Source.id == Article.source_id)
        .where(
            Article.story_cluster_id.in_(story_ids),
            Article.language.in_(languages),
            Article.removed_at.is_(None),
        )
        .subquery()
    )
    result = await session.execute(
        select(
            ranked.c.story_id,
            ranked.c.language,
            ranked.c.article_id,
            ranked.c.title,
            ranked.c.source_name,
        )
        .where(ranked.c.rank == 1)
        .order_by(ranked.c.story_id, ranked.c.language)
    )
    headlines: dict[int, list[Headline]] = {}
    for story_id, language, article_id, title, source_name in result.all():
        headlines.setdefault(story_id, []).append(
            Headline(
                story_id=story_id,
                language=language,
                article_id=article_id,
                title=title,
                source_name=source_name,
            )
        )
    return headlines


async def list_trending(
    session: AsyncSession, *, languages: list[str] | None, since: datetime, limit: int
) -> list[ArticleRow]:
    """The most-clicked articles in a window, most-clicked first.

    Ranked on real reader behaviour rather than recency, which is what makes
    it worth showing beside a feed that is already recency-ordered - a rail
    that repeated the feed's own ordering would be decoration.

    An inner join on clicks is deliberate: an article nobody has clicked is
    not trending, and left-joining would rank the whole corpus by zero.
    """
    clicks = (
        select(
            InteractionEvent.article_id.label("article_id"),
            func.count().label("clicks"),
        )
        .where(InteractionEvent.event_type == "click", InteractionEvent.created_at >= since)
        .group_by(InteractionEvent.article_id)
        .subquery()
    )

    query = (
        _base_query()
        .join(clicks, clicks.c.article_id == Article.id)
        .order_by(clicks.c.clicks.desc(), Article.published_at.desc())
        .limit(limit)
    )
    if languages:
        query = query.where(Article.language.in_(languages))

    result = await session.execute(query)
    return [
        ArticleRow.from_row(article, source, cluster) for article, source, cluster in result.all()
    ]


async def list_editions(session: AsyncSession, *, languages: list[str] | None) -> list[Edition]:
    """The regional views on offer, default first."""
    query = select(Edition).order_by(Edition.is_default.desc(), Edition.code)
    if languages:
        query = query.where(Edition.language.in_(languages))
    return list((await session.execute(query)).scalars().all())


async def list_sources_for_language(
    session: AsyncSession, *, language: str, limit: int
) -> list[Source]:
    """Discovery order, not trust-score-as-quality-signal exposed to a reader
    - trust_score decides tie-breaking among sources that publish in the
    reader's language, it is never shown, and it is not a claim about which
    source is "better"."""
    result = await session.execute(
        select(Source)
        .where(Source.active.is_(True), Source.language == language)
        .order_by(Source.trust_score.desc(), Source.name)
        .limit(limit)
    )
    return list(result.scalars().all())


async def get_source_by_slug(session: AsyncSession, slug: str) -> Source | None:
    result = await session.execute(
        select(Source).where(Source.slug == slug, Source.active.is_(True))
    )
    return result.scalar_one_or_none()


async def count_live_articles_for_source(session: AsyncSession, source_id: int) -> int:
    result = await session.execute(
        select(func.count())
        .select_from(Article)
        .where(Article.source_id == source_id, Article.removed_at.is_(None))
    )
    return int(result.scalar_one())


async def list_all_sources(session: AsyncSession) -> list[Source]:
    """Every active source, alphabetical - the complete catalogue a filter
    needs (search's source picker; audit §27), as opposed to
    ``list_sources_for_language``'s bounded, ranked discovery sample for
    onboarding. No trust-score ordering here for the same reason: a filter
    list is alphabetical or it isn't scannable."""
    result = await session.execute(
        select(Source).where(Source.active.is_(True)).order_by(Source.name)
    )
    return list(result.scalars().all())


#: How many outlets a card shows as favicons beside its source count.
OUTLETS_PER_STORY = 3


async def attach_card_details(
    session: AsyncSession, rows: list[ArticleRow], *, reader_id: UUID | None = None
) -> list[ArticleRow]:
    """The same rows with what only a card shows: a few of the story's
    outlets, and how many comments it has. `reader_id` is whoever the page is
    for, when it is one person's: an admin sees comments while they are off."""
    return await _attach_comment_counts(
        session, await _attach_outlets(session, rows), reader_id=reader_id
    )


async def _attach_comment_counts(
    session: AsyncSession, rows: list[ArticleRow], *, reader_id: UUID | None
) -> list[ArticleRow]:
    """One statement for the whole page, the switch included: every feed page
    waits for this, and the database is an ocean away."""
    if not rows:
        return rows
    stories = {row.story_cluster_id for row in rows if row.story_cluster_id is not None}
    alone = {row.id for row in rows if row.story_cluster_id is None}
    is_admin = (
        exists().where(UserProfile.id == reader_id, UserProfile.role == "admin")
        if reader_id is not None
        else false()
    )
    counted = (
        select(
            Article.story_cluster_id.label("story_id"),
            case((Article.story_cluster_id.is_(None), Article.id)).label("alone_id"),
            func.count().label("comments"),
        )
        .select_from(Comment)
        .join(Article, Article.id == Comment.article_id)
        .where(
            or_(Article.story_cluster_id.in_(stories), Article.id.in_(alone)),
            Article.removed_at.is_(None),
            shown_comment(),
        )
        .group_by("story_id", "alone_id")
        .subquery()
    )
    found = (
        await session.execute(
            select(counted.c.story_id, counted.c.alone_id, counted.c.comments)
            .select_from(FeatureFlag)
            .outerjoin(counted, true())
            .where(FeatureFlag.key == "comments", or_(FeatureFlag.enabled, is_admin))
        )
    ).all()
    if not found:
        return rows
    counts = {(story_id, alone_id): number for story_id, alone_id, number in found}
    return [
        replace(
            row,
            comment_count=counts.get(
                (row.story_cluster_id, None if row.story_cluster_id is not None else row.id), 0
            ),
        )
        for row in rows
    ]


def shown_comment() -> ColumnElement[bool]:
    """A comment or reply that readers can see. Holding or removing the
    comment that started a thread hides the replies under it."""
    thread = aliased(Comment)
    return and_(
        Comment.status == "visible",
        or_(
            Comment.thread_id.is_(None),
            exists().where(
                thread.id == Comment.thread_id, thread.status.in_(("visible", "deleted"))
            ),
        ),
    )


async def _attach_outlets(session: AsyncSession, rows: list[ArticleRow]) -> list[ArticleRow]:
    """The same rows, each clustered one carrying up to three of its story's
    outlets - one query for the whole page, not one per card.

    Most trusted first, so the favicons a reader sees lead with the outlets
    most likely to be recognised; ties broken by id so the order is stable
    between requests.
    """
    cluster_ids = {row.story_cluster_id for row in rows if row.story_cluster_id is not None}
    if not cluster_ids:
        return rows
    multilingual = [
        row.story_cluster_id
        for row in rows
        if row.story_cluster_id is not None
        and row.coverage is not None
        and row.coverage.languages > 1
    ]
    languages = await language_coverage(session, sorted(set(multilingual)))
    distinct = (
        select(
            Article.story_cluster_id.label("cluster_id"),
            Source.id.label("source_id"),
            Source.slug,
            Source.name,
            Source.homepage_url,
            Source.trust_score,
        )
        .join(Source, Article.source_id == Source.id)
        .where(Article.story_cluster_id.in_(cluster_ids), Article.removed_at.is_(None))
        .distinct()
        .subquery()
    )
    ranked = select(
        distinct,
        func.row_number()
        .over(
            partition_by=distinct.c.cluster_id,
            order_by=(distinct.c.trust_score.desc(), distinct.c.source_id),
        )
        .label("rank"),
    ).subquery()
    result = await session.execute(
        select(ranked.c.cluster_id, ranked.c.slug, ranked.c.name, ranked.c.homepage_url)
        .where(ranked.c.rank <= OUTLETS_PER_STORY)
        .order_by(ranked.c.cluster_id, ranked.c.rank)
    )
    by_cluster: dict[int, list[Outlet]] = {}
    for cluster_id, slug, name, homepage_url in result.all():
        by_cluster.setdefault(cluster_id, []).append(
            Outlet(slug=slug, name=name, homepage_url=homepage_url)
        )
    return [
        replace(
            row,
            coverage=replace(
                row.coverage,
                outlets=tuple(by_cluster.get(row.story_cluster_id, ())),
                language_codes=tuple(
                    entry.language for entry in languages.get(row.story_cluster_id, [])
                ),
            ),
        )
        if row.coverage is not None and row.story_cluster_id is not None
        else row
        for row in rows
    ]
