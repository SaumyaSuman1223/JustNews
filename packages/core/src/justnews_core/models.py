"""Database schema for the content pipeline (Stage 1).

Design notes that are not obvious from the column list:

* Topics are keyed by IPTC Media Topics **concept ID**, never by label. Labels
  live in ``topic_labels``, one row per language, so the same topic can be
  displayed in thirteen official languages plus any we supply ourselves
  (ADR 0006).
* ``articles.embedding`` is a 384-dimension ``halfvec``: 768 bytes rather than
  1536, which matters against a 500 MB free-tier budget (ADR 0003/0005).
* Near-duplicate articles are grouped into a ``story_cluster``. Because the
  embedding is multilingual, that clustering is cross-lingual by construction:
  the same event in English, Spanish and Arabic lands in one cluster.
* We store title, snippet, image URL, source, author and canonical link. There
  is deliberately no column for full article text and there must never be one.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, ClassVar

from pgvector.sqlalchemy import HALFVEC, VECTOR
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from justnews_core.settings import get_settings

EMBEDDING_DIM = 384

# Which pgvector column type embeddings use. See Settings.vector_type for why
# this is configurable at all; it is a deployment-target compatibility flag,
# not a tuning knob, and the migration reads the same value so schema and model
# can never disagree.
EmbeddingVector = VECTOR if get_settings().vector_type == "vector" else HALFVEC

# The pgvector operator class must match the column type, or index creation
# fails at migration time with a message that does not mention either.
EMBEDDING_COSINE_OPS = "vector_cosine_ops" if EmbeddingVector is VECTOR else "halfvec_cosine_ops"


class Base(DeclarativeBase):
    type_annotation_map: ClassVar[dict[Any, Any]] = {dict[str, Any]: JSONB}


def _utcnow() -> Any:
    return func.now()


# --------------------------------------------------------------------------
# Taxonomy
# --------------------------------------------------------------------------


class Topic(Base):
    """One IPTC Media Topics concept.

    ``id`` is the IPTC concept ID (``medtop:20000170``). ``path`` holds the
    full ancestry root-first, so a level-4 concept is reachable from its
    level-1 ancestor with a single array containment query.
    """

    __tablename__ = "topics"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    parent_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("topics.id", ondelete="RESTRICT"), index=True
    )
    level: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    path: Mapped[list[str]] = mapped_column(ARRAY(String(32)), nullable=False)
    slug: Mapped[str] = mapped_column(String(160), nullable=False, unique=True)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    labels: Mapped[list[TopicLabel]] = relationship(
        back_populates="topic", cascade="all, delete-orphan", lazy="selectin"
    )

    __table_args__ = (
        CheckConstraint("level between 1 and 5", name="ck_topics_level_range"),
        Index("ix_topics_path", "path", postgresql_using="gin"),
    )


class TopicLabel(Base):
    """Display name for a topic in one language.

    IPTC ships 13 languages. For anything it does not cover - Hindi, for
    instance - we add rows here rather than forking the taxonomy.
    """

    __tablename__ = "topic_labels"

    topic_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("topics.id", ondelete="CASCADE"), primary_key=True
    )
    language: Mapped[str] = mapped_column(String(12), primary_key=True)
    label: Mapped[str] = mapped_column(String(200), nullable=False)
    is_official: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    topic: Mapped[Topic] = relationship(back_populates="labels")


# --------------------------------------------------------------------------
# Sources and feeds
# --------------------------------------------------------------------------


class Source(Base):
    __tablename__ = "sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    slug: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    homepage_url: Mapped[str] = mapped_column(Text, nullable=False)
    country: Mapped[str | None] = mapped_column(String(2))
    language: Mapped[str] = mapped_column(String(12), nullable=False)
    trust_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Perspectives (ADR 0013): a fact about who published, editorially
    # assigned and nullable - an unroled source is silence, not an invented
    # role. "wire" is deliberately not a perspective; My Desk's grouping
    # excludes it and anything unroled.
    source_role: Mapped[str | None] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )

    feeds: Mapped[list[Feed]] = relationship(back_populates="source", cascade="all, delete-orphan")

    __table_args__ = (
        CheckConstraint("trust_score between 0 and 1", name="ck_sources_trust_range"),
        CheckConstraint(
            "source_role is null or source_role in "
            "('wire', 'industry', 'government', 'academic', 'investor', 'consumer', 'public')",
            name="ck_sources_role",
        ),
    )


class Feed(Base):
    """One RSS/Atom endpoint.

    ``etag`` and ``last_modified`` drive conditional GETs, which is how a
    15-minute poll over 400 feeds stays polite and cheap.
    ``consecutive_failures`` drives exponential backoff so one dead feed cannot
    slow the whole run.
    """

    __tablename__ = "feeds"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("sources.id", ondelete="CASCADE"), nullable=False, index=True
    )
    url: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    language: Mapped[str] = mapped_column(String(12), nullable=False)
    topic_hint_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("topics.id", ondelete="SET NULL")
    )
    etag: Mapped[str | None] = mapped_column(String(400))
    last_modified: Mapped[str | None] = mapped_column(String(120))
    last_fetched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    source: Mapped[Source] = relationship(back_populates="feeds")

    __table_args__ = (Index("ix_feeds_active_last_fetched", "active", "last_fetched_at"),)


class SourceCategoryMap(Base):
    """Map a source's own category string onto an IPTC concept.

    Mapping is far cheaper and more accurate than classifying from scratch, so
    the pipeline maps first and only classifies what is left over (ADR 0006).
    Editable from the admin console in Stage 4.
    """

    __tablename__ = "source_category_map"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("sources.id", ondelete="CASCADE"), index=True
    )
    raw_category: Mapped[str] = mapped_column(String(200), nullable=False)
    topic_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("topics.id", ondelete="CASCADE"), nullable=False
    )

    __table_args__ = (UniqueConstraint("source_id", "raw_category", name="uq_source_category_map"),)


class Author(Base):
    __tablename__ = "authors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    source_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("sources.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(220), nullable=False)

    __table_args__ = (UniqueConstraint("source_id", "slug", name="uq_authors_source_slug"),)


class Edition(Base):
    """A named regional/language view of the corpus, e.g. ``en-GB``."""

    __tablename__ = "editions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(12), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    language: Mapped[str] = mapped_column(String(12), nullable=False)
    country: Mapped[str | None] = mapped_column(String(2))
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


# --------------------------------------------------------------------------
# Content
# --------------------------------------------------------------------------


class StoryCluster(Base):
    """A group of near-duplicate articles covering one event.

    Cross-lingual by construction: the dedup layer compares multilingual
    embeddings, so the same story reported in three languages collapses here.
    """

    __tablename__ = "story_clusters"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    centroid: Mapped[Any | None] = mapped_column(EmbeddingVector(EMBEDDING_DIM))
    first_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    article_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    language_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Audit §21's "4 countries". Not derivable from anything on `Article`
    # itself - country is a property of the publisher, so this is a distinct
    # count of `Source.country` across the cluster's articles, not a fourth
    # copy of the same join the other three counts already share.
    country_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    __table_args__ = (Index("ix_story_clusters_last_seen", "last_seen_at"),)


class Article(Base):
    """Headline metadata only.

    There is no ``body`` column and there must never be one: we store title,
    snippet, image URL, source, author and canonical link, and always link out
    to the publisher.
    """

    __tablename__ = "articles"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    url_canonical: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    snippet: Mapped[str | None] = mapped_column(Text)
    image_url: Mapped[str | None] = mapped_column(Text)

    source_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("sources.id", ondelete="CASCADE"), nullable=False, index=True
    )
    feed_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("feeds.id", ondelete="SET NULL")
    )
    author_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("authors.id", ondelete="SET NULL")
    )
    story_cluster_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("story_clusters.id", ondelete="SET NULL"), index=True
    )

    language: Mapped[str] = mapped_column(String(12), nullable=False, index=True)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fetched_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )

    simhash: Mapped[int] = mapped_column(BigInteger, nullable=False)
    embedding: Mapped[Any | None] = mapped_column(EmbeddingVector(EMBEDDING_DIM))
    search_vector: Mapped[Any | None] = mapped_column(TSVECTOR)
    quality_score: Mapped[float] = mapped_column(Float, nullable=False, default=0.5)

    # A takedown hides an article from every read path (repositories.content's
    # _base_query is the one choke point that filters it) without deleting the
    # row - moderation history and the audit log both depend on it still
    # existing.
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_reason: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_articles_published_at_desc", published_at.desc()),
        Index("ix_articles_lang_published", "language", published_at.desc()),
        Index("ix_articles_search_vector", "search_vector", postgresql_using="gin"),
        Index("ix_articles_simhash", "simhash"),
        # Approximate-nearest-neighbour index over article embeddings.
        #
        # HNSW rather than IVFFlat: IVFFlat needs a populated table to pick sane
        # lists, and degrades under the heavy recency filtering this feed does,
        # where a query touches only the last few days of a much larger table.
        # HNSW builds incrementally, which suits a corpus that grows every
        # fifteen minutes and is pruned at ninety days.
        #
        # Declared here rather than as raw SQL in the migration so that
        # `alembic check` can see it - an index that exists only in a migration
        # reads as drift on every run, and real drift then hides in the noise.
        Index(
            "ix_articles_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_with={"m": 16, "ef_construction": 64},
            postgresql_ops={"embedding": EMBEDDING_COSINE_OPS},
        ),
    )


class ArticleTopic(Base):
    __tablename__ = "article_topics"

    article_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("articles.id", ondelete="CASCADE"), primary_key=True
    )
    topic_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("topics.id", ondelete="CASCADE"), primary_key=True
    )
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=1.0)
    is_primary: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    assigned_by: Mapped[str] = mapped_column(String(20), nullable=False, default="mapping")

    __table_args__ = (
        CheckConstraint("confidence between 0 and 1", name="ck_article_topics_confidence"),
        CheckConstraint(
            "assigned_by in ('mapping', 'classifier', 'feed_hint', 'gnews_category', 'manual')",
            name="ck_article_topics_assigned_by",
        ),
        Index("ix_article_topics_topic", "topic_id"),
    )


# --------------------------------------------------------------------------
# Operations
# --------------------------------------------------------------------------


class IngestRun(Base):
    """One pass of the ingestion job. The admin console reads this table."""

    __tablename__ = "ingest_runs"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    trigger: Mapped[str] = mapped_column(String(20), nullable=False, default="cron")

    feeds_total: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    feeds_ok: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    feeds_not_modified: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    feeds_failed: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    entries_seen: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    articles_new: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    articles_duplicate: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    articles_clustered: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    articles_enriched: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    gnews_calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # A run that stopped at its own deadline is healthy; one that was killed is
    # not, and only a column can tell them apart after the fact.
    deadline_reached: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (Index("ix_ingest_runs_started", started_at.desc()),)


class ApiQuotaUsage(Base):
    """Daily spend against a rate-limited upstream, so we never blow the budget.

    GNews gives us 100 calls a day. Exceeding it is not a soft failure - the
    remaining calls simply return errors - so the budget is enforced here
    before a call is made, not discovered afterwards.
    """

    __tablename__ = "api_quota_usage"

    provider: Mapped[str] = mapped_column(String(40), primary_key=True)
    usage_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    calls: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


# --------------------------------------------------------------------------
# Users and interactions (Stage 2)
# --------------------------------------------------------------------------
#
# RLS on these tables checks a plain session-local setting, ``app.user_id``,
# rather than Supabase's ``auth.uid()``. Browsers in this system never talk to
# Postgres directly - every request goes through the API, which verifies the
# JWT itself - so RLS here is defence in depth against a repository query that
# forgets a ``WHERE user_id = ...`` filter, not the primary authorization
# boundary. A plain session variable does that job identically in local dev,
# CI and Supabase, with no dependency on Supabase's auth schema (ADR 0007).
# ``core/db.py``'s ``session_scope_for_user`` is what sets it, once, at the
# start of an authenticated request's transaction.

CURRENT_USER_ID_EXPR = "NULLIF(current_setting('app.user_id', true), '')::uuid"


class UserProfile(Base):
    """The row Supabase's ``auth.users`` does not give us room to extend.

    Created lazily on a user's first authenticated request rather than via a
    trigger on ``auth.users`` - simpler, and this schema has no FK into an
    ``auth`` schema it does not own, so it works identically against Supabase
    and a local Postgres with no Supabase extension installed at all.
    """

    __tablename__ = "user_profiles"

    id: Mapped[Any] = mapped_column(UUID(as_uuid=True), primary_key=True)
    preferred_languages: Mapped[list[str]] = mapped_column(
        ARRAY(String(12)), nullable=False, default=list
    )
    # 'admin' bypasses the beta invite gate and can reach /v1/admin/*. There is
    # no third role yet - reviewer/moderator tiers are a real future need, not
    # a speculative one, but nothing in this system distinguishes them from
    # 'admin' today, so adding them now would be an unused abstraction.
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="reader")
    # NULL until redeemed - the private beta gate. Checked by
    # core/auth.require_beta_access, not by RLS: this is a product rule
    # ("you need an invite to use the personalised parts of the site"), not a
    # data-ownership boundary, so it belongs in application logic.
    invite_redeemed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    redeemed_invite_code: Mapped[str | None] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow(), onupdate=_utcnow()
    )

    __table_args__ = (CheckConstraint("role in ('reader', 'admin')", name="ck_user_profiles_role"),)


class UserSave(Base):
    """A bookmark. Declarative, idempotent state - not an event log."""

    __tablename__ = "user_saves"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[Any] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_profiles.id", ondelete="CASCADE"), nullable=False
    )
    article_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )

    __table_args__ = (
        UniqueConstraint("user_id", "article_id", name="uq_user_saves_user_article"),
        Index("ix_user_saves_user_created", "user_id", created_at.desc()),
    )


class UserFollow(Base):
    """A followed topic. Declarative state, same reasoning as ``UserSave``."""

    __tablename__ = "user_follows"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[Any] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_profiles.id", ondelete="CASCADE"), nullable=False
    )
    topic_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("topics.id", ondelete="CASCADE"), nullable=False
    )
    # My Desk's reader-chosen tile order. Assigned at follow-time (next after
    # the reader's current max) and rewritten wholesale by a reorder - see
    # repositories.follows.
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )

    __table_args__ = (
        UniqueConstraint("user_id", "topic_id", name="uq_user_follows_user_topic"),
        Index("ix_user_follows_user", "user_id"),
    )


class UserSourceFollow(Base):
    """A followed publisher. Same declarative shape as ``UserFollow``.

    Separate table rather than a nullable topic_id/source_id pair on one:
    the foreign keys point at different tables and both must stay NOT NULL,
    which a single table cannot express without giving up referential
    integrity on one of them.
    """

    __tablename__ = "user_source_follows"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[Any] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_profiles.id", ondelete="CASCADE"), nullable=False
    )
    source_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("sources.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )

    __table_args__ = (
        UniqueConstraint("user_id", "source_id", name="uq_user_source_follows_user_source"),
        Index("ix_user_source_follows_user", "user_id"),
    )


class UserStoryFollow(Base):
    """A followed story (fifth pass F2) - one developing event, rather than a
    whole topic or publisher. ``last_seen_at`` is when the reader last opened
    the story page, which is what "N new reports since you looked" counts
    from."""

    __tablename__ = "user_story_follows"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[Any] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_profiles.id", ondelete="CASCADE"), nullable=False
    )
    story_cluster_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("story_clusters.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )

    __table_args__ = (
        UniqueConstraint("user_id", "story_cluster_id", name="uq_user_story_follows_user_story"),
        Index("ix_user_story_follows_user", "user_id"),
    )


class Impression(Base):
    """One item shown to one reader. The propensity column is the whole point:
    the probability the serving policy had of showing this item, written at
    serve time by the policy that made the decision. It cannot be
    reconstructed later, so nothing here is optional.

    ``user_id`` is nullable - an exploring, logged-out reader still generates
    impressions, keyed by ``session_id`` alone.
    """

    __tablename__ = "impressions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[Any | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_profiles.id", ondelete="SET NULL")
    )
    session_id: Mapped[str] = mapped_column(String(64), nullable=False)
    article_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    surface: Mapped[str] = mapped_column(String(16), nullable=False)
    locale: Mapped[str] = mapped_column(String(12), nullable=False)
    propensity: Mapped[float] = mapped_column(Float, nullable=False)
    # Which serving policy produced this impression - "chronological" (the
    # Stage 2 fallback and the Stage 5 A/B control) or "heuristic_v1" (the
    # Stage 5 ranker). This is the experiment variant a reader was bucketed
    # into, logged once per impression rather than recomputed later, for the
    # same reason propensity is: it cannot be reconstructed after the fact.
    # No CHECK constraint, deliberately, and wider than the other short
    # vocabularies here. `surface` is a genuinely closed set; `ranking_policy`
    # is an open one that grows with every experiment - constraining it would
    # mean a migration to ship a ranker, which is exactly the coupling
    # services.feed's policy registry exists to remove. The values are code
    # constants guarded by the registry's own tests, not user input.
    ranking_policy: Mapped[str] = mapped_column(String(40), nullable=False)
    served_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )

    __table_args__ = (
        CheckConstraint("propensity between 0 and 1", name="ck_impressions_propensity_range"),
        CheckConstraint(
            "surface in ('feed', 'explore', 'search', 'topic', 'onboarding', 'aquila', 'top')",
            name="ck_impressions_surface",
        ),
        Index("ix_impressions_user_served", "user_id", served_at.desc()),
        Index("ix_impressions_session_served", "session_id", served_at.desc()),
        Index("ix_impressions_policy_served", "ranking_policy", served_at.desc()),
    )


class UserVector(Base):
    """A reader's vector from the FINDING user tower (migration 0021, ADR
    0016): written offline by `justnews-ingest user-vectors`, read by the
    `finding_v1` policy as the reader's profile - ranked by a dot product
    with stored article vectors, never computed in a request."""

    __tablename__ = "user_vectors"

    user_id: Mapped[Any] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_profiles.id", ondelete="CASCADE"), primary_key=True
    )
    model_version: Mapped[str] = mapped_column(String(40), nullable=False)
    group_id: Mapped[int | None] = mapped_column(SmallInteger)
    vector: Mapped[Any] = mapped_column(EmbeddingVector(EMBEDDING_DIM), nullable=False)
    history_count: Mapped[int] = mapped_column(Integer, nullable=False)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )


class ImpressionView(Base):
    """A served impression that was actually on screen: at least half the card
    visible for a second (migration 0020). Reported by the client, later, the
    way an interaction event is - the impression row itself stays exactly
    what the serving policy wrote.

    ``rendered_position`` is where the card was drawn, which the layout may
    move a few slots from the served ``Impression.position``; ``slot`` is its
    shape (a lead card and a list row do not have the same position bias).
    """

    __tablename__ = "impression_views"

    impression_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("impressions.id", ondelete="CASCADE"), primary_key=True
    )
    viewed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )
    rendered_position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    slot: Mapped[str] = mapped_column(String(8), nullable=False)

    __table_args__ = (
        CheckConstraint("rendered_position >= 0", name="ck_impression_views_position"),
        CheckConstraint(
            "slot in ('lead', 'wide', 'card', 'row', 'page')", name="ck_impression_views_slot"
        ),
    )


class InteractionEvent(Base):
    """Something a reader did about an item they were shown: clicked it,
    saved it, marked it not interesting, or lingered without clicking.

    ``impression_id`` links the action back to the exact impression - same
    position, same propensity - that produced it, which is what makes the
    Stage 6 offline evaluators (IPS, doubly robust) exact rather than
    approximately joined after the fact.
    """

    __tablename__ = "interaction_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[Any | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_profiles.id", ondelete="SET NULL")
    )
    session_id: Mapped[str] = mapped_column(String(64), nullable=False)
    article_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False
    )
    impression_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("impressions.id", ondelete="SET NULL")
    )
    event_type: Mapped[str] = mapped_column(String(20), nullable=False)
    position: Mapped[int | None] = mapped_column(SmallInteger)
    surface: Mapped[str] = mapped_column(String(16), nullable=False)
    locale: Mapped[str] = mapped_column(String(12), nullable=False)
    dwell_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )

    __table_args__ = (
        CheckConstraint(
            "event_type in ('click', 'save', 'unsave', 'share', 'not_interested', "
            "'not_interested_undo', 'dwell')",
            name="ck_interaction_events_type",
        ),
        CheckConstraint(
            "surface in ('feed', 'explore', 'search', 'topic', 'onboarding', 'aquila', 'top')",
            name="ck_interaction_events_surface",
        ),
        Index(
            "ix_interaction_events_user_type_created", "user_id", "event_type", created_at.desc()
        ),
        Index("ix_interaction_events_article", "article_id"),
    )


# --------------------------------------------------------------------------
# Admin and beta gate (Stage 4)
# --------------------------------------------------------------------------


class InviteCode(Base):
    """A private-beta invite. Redemption is atomic (``uses < max_uses`` in the
    same UPDATE that increments it) so two readers racing on one code cannot
    both squeeze through - see ``repositories.invites.redeem``."""

    __tablename__ = "invite_codes"

    code: Mapped[str] = mapped_column(String(40), primary_key=True)
    note: Mapped[str | None] = mapped_column(Text)
    max_uses: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    uses: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[Any | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_profiles.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )

    __table_args__ = (CheckConstraint("uses <= max_uses", name="ck_invite_codes_uses_bound"),)


class AdminAuditLog(Base):
    """Every admin action, append-only. "Admin access is audit-logged" is a
    rule from CLAUDE.md's data & privacy section, not a nice-to-have - this
    table is the only place that promise is kept."""

    __tablename__ = "admin_audit_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    admin_user_id: Mapped[Any] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_profiles.id", ondelete="RESTRICT"), nullable=False
    )
    action: Mapped[str] = mapped_column(String(60), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(40))
    target_id: Mapped[str | None] = mapped_column(String(80))
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )

    __table_args__ = (Index("ix_admin_audit_log_created", created_at.desc()),)


class Feedback(Base):
    """Free text a reader sent in, from the footer link or account menu. No
    email column - ``user_id`` is the identifier, matching CLAUDE.md's "log
    user IDs, never emails," and it anonymizes the same way an interaction
    row does on account deletion (``ondelete="SET NULL"``)."""

    __tablename__ = "feedback"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[Any | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_profiles.id", ondelete="SET NULL")
    )
    session_id: Mapped[str | None] = mapped_column(String(64))
    locale: Mapped[str] = mapped_column(String(12), nullable=False)
    path: Mapped[str | None] = mapped_column(Text)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )

    __table_args__ = (Index("ix_feedback_created", created_at.desc()),)


class CommentAuthor(Base):
    """The public name a reader comments under, and whether they still may.

    Not columns on ``UserProfile``: a profile is readable by its owner alone
    and a name by everyone (migration 0023). ``name_key`` is the name folded
    for comparison, so two readers cannot look like one."""

    __tablename__ = "comment_authors"

    user_id: Mapped[Any] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_profiles.id", ondelete="CASCADE"), primary_key=True
    )
    display_name: Mapped[str] = mapped_column(String(30), nullable=False)
    name_key: Mapped[str] = mapped_column(String(60), nullable=False)
    blocked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )

    __table_args__ = (UniqueConstraint("name_key", name="uq_comment_authors_name_key"),)


class Comment(Base):
    """A reader's comment on an article, or a reply (ADR 0022).

    Two levels: a reply's ``thread_id`` is the comment that started the
    thread, and ``reply_to_id`` the one it answers. A deleted comment keeps
    its row, without its text, so the replies under it still make sense."""

    __tablename__ = "comments"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    article_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False
    )
    author_id: Mapped[Any | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("comment_authors.user_id", ondelete="SET NULL")
    )
    thread_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("comments.id", ondelete="CASCADE")
    )
    reply_to_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("comments.id", ondelete="SET NULL")
    )
    body: Mapped[str] = mapped_column(Text, nullable=False)
    language: Mapped[str] = mapped_column(String(12), nullable=False)
    status: Mapped[str] = mapped_column(String(10), nullable=False)
    #: Why it waits for review, when ``status`` is ``held``.
    held_for: Mapped[str | None] = mapped_column(String(20))
    #: The rule it broke, when ``status`` is ``removed``. Told to its writer.
    removed_for: Mapped[str | None] = mapped_column(String(10))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "status in ('visible', 'held', 'removed', 'deleted')", name="ck_comments_status"
        ),
        CheckConstraint("char_length(body) <= 2000", name="ck_comments_body_length"),
        CheckConstraint("(status = 'deleted') = (body = '')", name="ck_comments_deleted_empty"),
        CheckConstraint(
            "removed_for IS NULL OR (status = 'removed' AND removed_for IN "
            "('spam', 'abuse', 'hate', 'false', 'private', 'illegal'))",
            name="ck_comments_removed_for",
        ),
        Index("ix_comments_article", "article_id", id.desc()),
        Index("ix_comments_thread", "thread_id", "id"),
        Index("ix_comments_author", "author_id", created_at.desc()),
        Index("ix_comments_held", "id", postgresql_where=text("status = 'held'")),
    )


class CommentLike(Base):
    __tablename__ = "comment_likes"

    comment_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("comments.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[Any] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_profiles.id", ondelete="CASCADE"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )

    __table_args__ = (Index("ix_comment_likes_user", "user_id"),)


class CommentReport(Base):
    __tablename__ = "comment_reports"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    comment_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("comments.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[Any] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_profiles.id", ondelete="CASCADE"), nullable=False
    )
    reason: Mapped[str] = mapped_column(String(10), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )
    #: Set when an admin has decided on the comment.
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        CheckConstraint(
            "reason in ('spam', 'abuse', 'hate', 'false', 'private', 'illegal', 'other')",
            name="ck_comment_reports_reason",
        ),
        UniqueConstraint("comment_id", "user_id", name="uq_comment_reports_comment_user"),
        Index("ix_comment_reports_user", "user_id"),
    )


class FeatureFlag(Base):
    """A toggle an admin can flip without a deploy. See migration
    0011_feature_flags for why read is open to any session rather than
    admin-only: services.feed checks a flag on an ordinary reader's own
    request, not an admin's."""

    __tablename__ = "feature_flags"

    key: Mapped[str] = mapped_column(String(60), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by: Mapped[Any | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("user_profiles.id", ondelete="SET NULL")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=_utcnow()
    )


# --------------------------------------------------------------------------
# The Aquila Tribune (ADR 0012)
# --------------------------------------------------------------------------


class Issue(Base):
    """One published edition of The Aquila Tribune.

    Composed once, offline, at its publish time, and never changed afterwards
    (ADR 0012). Everything a reader sees in Aquila is a keyed read of frozen
    rows, which is what makes the surface cheap enough to serve on a free tier
    and what makes an archive possible at all.

    Deliberately **not** ``editions``: that table already exists and means a
    *regional* edition - a language/country pairing. Aquila's morning, midday
    and evening are an ``edition_slot`` on an issue. Two concepts sharing one
    name in a schema is a bug waiting to be written.
    """

    __tablename__ = "issues"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    # The locale the issue was composed for. Every reader of that locale sees
    # the same paper - personalisation stops at Aquila's door, by design.
    locale: Mapped[str] = mapped_column(String(12), nullable=False)
    edition_slot: Mapped[str] = mapped_column(String(8), nullable=False)
    # The calendar day the issue belongs to, and the instant it was composed.
    # Both, because the day is what a masthead prints and what the unique
    # constraint keys on, while the instant is what ordering needs.
    published_on: Mapped[date] = mapped_column(Date, nullable=False)
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Masthead numbering. Volume is the year offset and number is the issue's
    # ordinal within it, so "Vol. 1 No. 42" is derivable rather than stored
    # state that could drift.
    volume: Mapped[int] = mapped_column(Integer, nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)

    pages: Mapped[list[IssuePage]] = relationship(
        back_populates="issue", cascade="all, delete-orphan", order_by="IssuePage.page_no"
    )

    __table_args__ = (
        UniqueConstraint("locale", "published_on", "edition_slot", name="uq_issues_slot"),
        CheckConstraint(
            "edition_slot in ('morning', 'midday', 'evening')", name="ck_issues_edition_slot"
        ),
        Index("ix_issues_locale_published", "locale", published_at.desc()),
    )


class IssuePage(Base):
    """One page of an issue.

    ``topic_id`` is null on the front page, which draws from the whole corpus
    rather than one section. Section pages carry the IPTC concept they were
    composed from; their displayed name is that topic's label in the reader's
    locale, looked up at render time (ADR 0006) rather than stored here as a
    string that would need translating.
    """

    __tablename__ = "issue_pages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    issue_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("issues.id", ondelete="CASCADE"), nullable=False, index=True
    )
    page_no: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    topic_id: Mapped[str | None] = mapped_column(
        String(32), ForeignKey("topics.id", ondelete="SET NULL")
    )

    issue: Mapped[Issue] = relationship(back_populates="pages")
    slots: Mapped[list[IssueSlot]] = relationship(
        back_populates="page", cascade="all, delete-orphan", order_by="IssueSlot.position"
    )

    __table_args__ = (UniqueConstraint("issue_id", "page_no", name="uq_issue_pages_page_no"),)


class IssueSlot(Base):
    """One article, in one position, on one page.

    ``role`` is the composition weight the page gives it - a lead runs large
    with its image, a focus runs in the left rail under a standing IN FOCUS
    label, a secondary runs as a column, a brief is one line in a numbered
    list.

    There is no 'quote' role. The mockups show a pull quote, and we have
    nothing truthful to put in one: the product stores no article body, so any
    quote would either be invented or lifted without attribution. The
    publication's own standing lines carry that job instead - they are the
    masthead speaking, not journalism attributed to someone who did not say it.

    ``ondelete=CASCADE`` on the article: retention prunes articles at ninety
    days, and a slot without its article has nothing to render. The archive is
    therefore bounded by the retention window, which is a free-tier fact
    rather than a design choice - ``retention.prune`` drops the emptied issues
    so an archive never offers a page that would render blank.
    """

    __tablename__ = "issue_slots"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    page_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("issue_pages.id", ondelete="CASCADE"), nullable=False, index=True
    )
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    article_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("articles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(12), nullable=False)

    page: Mapped[IssuePage] = relationship(back_populates="slots")

    __table_args__ = (
        UniqueConstraint("page_id", "position", name="uq_issue_slots_position"),
        CheckConstraint(
            "role in ('lead', 'focus', 'secondary', 'brief')", name="ck_issue_slots_role"
        ),
    )


class MarketSnapshot(Base):
    """One quote for one instrument, as the markets job saw it.

    A row per snapshot, not one row per symbol updated in place: the Market
    Outlook's sparkline is the day's snapshots in order, so history is the
    point. Written only by `justnews-ingest markets`; pruned after a few days.
    """

    __tablename__ = "market_snapshots"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    symbol: Mapped[str] = mapped_column(String(16), nullable=False)
    label: Mapped[str] = mapped_column(String(60), nullable=False)
    price: Mapped[float] = mapped_column(Float, nullable=False)
    change: Mapped[float] = mapped_column(Float, nullable=False)
    change_pct: Mapped[float] = mapped_column(Float, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    provider: Mapped[str] = mapped_column(String(20), nullable=False)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("ix_market_snapshots_symbol_as_of", "symbol", "as_of"),)


class CompanyMention(Base):
    """Trending Companies: the companies most named in the last day's
    headlines, as of one run of the markets job - a count of real articles,
    with the company's quote at that moment. Each run replaces the last."""

    __tablename__ = "company_mentions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    ticker: Mapped[str] = mapped_column(String(16), nullable=False)
    exchange: Mapped[str] = mapped_column(String(16), nullable=False)
    domain: Mapped[str] = mapped_column(String(80), nullable=False)
    mentions: Mapped[int] = mapped_column(Integer, nullable=False)
    price: Mapped[float | None] = mapped_column(Float)
    change_pct: Mapped[float | None] = mapped_column(Float)
    as_of: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
