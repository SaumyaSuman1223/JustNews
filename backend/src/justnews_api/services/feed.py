"""The personalised feed surface.

Every reader is deterministically bucketed into one of two serving policies -
"heuristic_v1" (Stage 5's ranker) or "chronological" (the Stage 2 fallback,
now doubling as the Stage 5 A/B control) - and stays in that bucket for as
long as their user id is stable, which is what makes the comparison a valid
experiment rather than noise. `/v1/admin/analytics/overview` reports CTR by
policy; that is the "experiment console" result Stage 5's done-when
criterion asks for - and it is only a real result because every item on the
feed carries its own impression id back to the client, so a later click can
be attributed to the exact impression (and therefore policy) that served it,
rather than guessed at from a surface and a timestamp.

A deterministic policy still has a propensity: every item shown had
probability 1 of being shown given the request - which policy a reader is
in is bucketed once per user, not re-rolled per request, and the ranking
itself has no randomness in it. Logging propensity now is what makes Stage
6's offline evaluation unbiased later; the column cannot be back-filled onto
impressions this system already served.
"""

from __future__ import annotations

import hashlib
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from justnews_api.repositories import content as content_repo
from justnews_api.repositories import flags as flags_repo
from justnews_api.repositories import follows as follows_repo
from justnews_api.repositories import interactions as interactions_repo
from justnews_api.repositories import ranking as ranking_repo
from justnews_api.repositories import recommend as recommend_repo
from justnews_api.repositories import users as users_repo
from justnews_api.repositories.interactions import ImpressionToLog
from justnews_api.services import exploration_deck, ranking, recommend
from justnews_api.services.content import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, parse_languages
from justnews_api.services.cursor import (
    decode_cursor,
    decode_cursor_served,
    decode_rank_cursor,
    encode_cursor,
    encode_rank_cursor,
)
from justnews_api.services.scoring import RankReason
from justnews_core.errors import ValidationError

PROPENSITY = 1.0

# The admin-toggleable kill switch (migration 0011_feature_flags) for the
# heuristic ranker specifically - see get_feed_page for where it is checked.
HEURISTIC_RANKER_FLAG = "heuristic_ranker"

# How much of the recent corpus the ranker considers per feed load. Large
# enough for MMR to have real material to diversify over and for several
# pages of pagination; small enough to score and diversify well inside a
# request (see services.ranking - both passes are near-linear in this size).
CANDIDATE_POOL_SIZE = 200
SEEN_WINDOW = timedelta(days=14)

HEURISTIC_POLICY = "heuristic_v1"
# Ranker v2 (ADR 0015): services/recommend.py. v1 stays registered, so a
# rollback is one line in EXPERIMENT_SPLIT, not a revert.
HEURISTIC_V2_POLICY = recommend.POLICY
# FINDING's user tower as the reader's profile (ADR 0016). Registered, not in
# the split: it serves nobody until it beats v2 on the offline replay.
FINDING_POLICY = "finding_v1"
CHRONOLOGICAL_POLICY = "chronological"

# The permanent exploration slice mixed into the heuristic policy's own
# pages (Stage 7) - a distinct policy name, not folded into HEURISTIC_POLICY,
# because an exploratory slot's propensity is not the deterministic PROPENSITY
# constant, and Stage 6's offline replay needs the policy label to describe
# what was actually served. Never applied to CHRONOLOGICAL_POLICY: that arm
# has to stay an unmixed baseline, or the heuristic-vs-chronological result
# gets confounded with an unrelated exploration-vs-not experiment. Shares
# exploration_deck's own kill switch (EXPLORATION_DECK_FLAG) - one flag, one
# operational question ("is exploration misbehaving?") for both the deck and
# this mix.
HEURISTIC_EXPLORE_MIX_POLICY = "heuristic_v1_explore_mix"
EXPLORATION_DECK_FLAG = "exploration_deck"
FEED_EXPLORE_RATIO = 0.10


@dataclass(frozen=True, slots=True)
class PolicyRequest:
    """Everything any ranking policy is allowed to ask for.

    One shape for every policy so the serving path never branches on which one
    is in play. A policy that does not need `user_id` simply ignores it - which
    is what makes adding a new ranker a matter of writing a function and
    registering it, rather than editing get_feed_page.
    """

    user_id: UUID
    languages: list[str] | None
    excluded: set[int]
    cursor: str | None
    page_size: int
    #: The browsing session, when the reader consented to analytics.
    session_id: str | None = None
    #: Whether this page is logged - a policy that samples its order only
    #: needs to when the propensities it draws will be written down.
    logged: bool = False
    #: The interface language, the default reading language.
    locale: str = "en"


RankingPolicy = Callable[[AsyncSession, PolicyRequest], Awaitable["_UnloggedPage"]]


def assign_policy(user_id: UUID) -> str:
    """Stable per reader: the same user id always lands in the same bucket,
    which is what makes this an A/B test rather than a coin flip on every
    request. Not stored anywhere - recomputed identically each time from the
    one thing that never changes, the user's own id.

    Buckets over EXPERIMENT_POLICIES, not POLICIES. Registering a ranker and
    putting it in front of readers are deliberately separate decisions: a new
    model gets implemented and tested first, and only joins the split when
    someone decides it should. Adding one to EXPERIMENT_POLICIES does
    re-bucket every reader, which ends the running experiment - that is
    inherent to changing the split, not something to paper over.

    Weighted by EXPERIMENT_SPLIT: a reader's bucket is a stable number in
    0-99, and each policy owns a run of those numbers.
    """
    digest = hashlib.sha256(str(user_id).encode("ascii")).digest()
    bucket = int.from_bytes(digest[:2], "big") % 100
    for policy, share in EXPERIMENT_SPLIT:
        if bucket < share:
            return policy
        bucket -= share
    return EXPERIMENT_SPLIT[-1][0]


#: Recent clicks an article needs before "Trending now" is a true thing to say
#: about it - one or two clicks is noise, not a trend.
TRENDING_MIN_CLICKS = 3


@dataclass(frozen=True, slots=True)
class FeedItem:
    article: content_repo.ArticleRow
    # None when the request came with no analytics consent - see
    # get_feed_page's log_impressions parameter. Not a data gap to fill in
    # later: no impression row was written, so there is nothing an id could
    # ever point at.
    impression_id: int | None
    reason: RankReason | None = None
    #: The item's place in the whole feed, as its impression logs it.
    position: int = 0


@dataclass(frozen=True, slots=True)
class FeedPage:
    items: list[FeedItem]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class _UnloggedPage:
    articles: list[content_repo.ArticleRow]
    next_cursor: str | None
    # Parallel to `articles`. None means every item uses the flat PROPENSITY
    # constant - true of every page both policies produced before Stage 7,
    # and still true of _get_chronological_page's output and of an
    # unmixed _get_heuristic_page page. Only set when the heuristic policy's
    # exploration mix actually drew a real (non-1.0) propensity for at least
    # one slot.
    propensities: list[float] | None = None
    ranking_policy_override: str | None = None
    # Parallel to `articles` when set - see RankReason. The chronological
    # control has nothing to explain and leaves it None.
    reasons: list[RankReason | None] | None = None
    # The feed position of `articles[0]`: how many items earlier pages of
    # this feed served. Impressions log `first_position + index`, so a
    # position means the same thing on page 3 as on page 1 and matches the
    # position a click reports (ADR 0015).
    first_position: int = 0
    # Parallel to `articles` when set: each item's feed position, for a
    # policy whose page can skip one (ranker v2 drops an article marked not
    # interesting since the feed was ranked, keeping everyone else's place).
    positions: list[int] | None = None


async def get_feed_page(
    session: AsyncSession,
    *,
    user_id: UUID,
    session_id: str,
    locale: str,
    languages: str | None,
    cursor: str | None,
    page_size: int = DEFAULT_PAGE_SIZE,
    log_impressions: bool = True,
) -> FeedPage:
    if not 1 <= page_size <= MAX_PAGE_SIZE:
        raise ValidationError(f"page_size must be between 1 and {MAX_PAGE_SIZE}.")

    requested_languages = parse_languages(languages)
    if requested_languages is None:
        profile = await users_repo.get_profile(session, user_id)
        if profile is not None and profile.preferred_languages:
            requested_languages = list(profile.preferred_languages)

    excluded = await interactions_repo.excluded_article_ids(session, user_id)
    policy = assign_policy(user_id)
    if policy in (
        HEURISTIC_POLICY,
        HEURISTIC_V2_POLICY,
        FINDING_POLICY,
    ) and not await flags_repo.is_enabled(session, HEURISTIC_RANKER_FLAG):
        # The bucketing itself is untouched - a reader stays counted in their
        # assigned experiment arm - but what actually gets served, and what
        # gets logged as having served it, falls back to the control. That is
        # correct for Stage 6's offline evaluation: the propensity row must
        # describe what really happened, not what assign_policy would have
        # chosen with the switch left on.
        policy = CHRONOLOGICAL_POLICY

    unlogged = await POLICIES[policy](
        session,
        PolicyRequest(
            user_id=user_id,
            languages=requested_languages,
            excluded=excluded,
            cursor=cursor,
            page_size=page_size,
            session_id=session_id if log_impressions else None,
            logged=log_impressions,
            locale=locale,
        ),
    )

    if not unlogged.articles:
        return FeedPage(items=[], next_cursor=unlogged.next_cursor)

    articles = await content_repo.attach_card_details(session, unlogged.articles, reader_id=user_id)

    reasons: list[RankReason | None] = unlogged.reasons or [None] * len(unlogged.articles)
    positions = unlogged.positions or [
        unlogged.first_position + index for index in range(len(unlogged.articles))
    ]
    if not log_impressions:
        items = [
            FeedItem(article=article, impression_id=None, reason=reason, position=position)
            for article, reason, position in zip(articles, reasons, positions, strict=True)
        ]
        return FeedPage(items=items, next_cursor=unlogged.next_cursor)

    impression_ids = await interactions_repo.log_impressions(
        session,
        user_id=user_id,
        session_id=session_id,
        # After the ranking's own "as of" on the same clock - see
        # log_impressions.
        served_at=datetime.now(UTC),
        surface="feed",
        locale=locale,
        ranking_policy=unlogged.ranking_policy_override or policy,
        items=[
            ImpressionToLog(
                article_id=row.id,
                position=positions[index],
                propensity=(unlogged.propensities[index] if unlogged.propensities else PROPENSITY),
            )
            for index, row in enumerate(articles)
        ],
    )
    items = [
        FeedItem(article=article, impression_id=impression_id, reason=reason, position=position)
        for article, impression_id, reason, position in zip(
            articles, impression_ids, reasons, positions, strict=True
        )
    ]
    return FeedPage(items=items, next_cursor=unlogged.next_cursor)


async def _get_chronological_page(session: AsyncSession, request: PolicyRequest) -> _UnloggedPage:
    before_published_at, before_id = (None, None)
    served = 0
    if request.cursor:
        before_published_at, before_id = decode_cursor(request.cursor)
        served = decode_cursor_served(request.cursor)

    rows = await content_repo.list_articles(
        session,
        languages=request.languages,
        limit=request.page_size + 1,
        before_published_at=before_published_at,
        before_id=before_id,
        exclude_article_ids=request.excluded,
    )
    has_more = len(rows) > request.page_size
    articles = rows[: request.page_size]
    next_cursor = (
        encode_cursor(articles[-1].published_at, articles[-1].id, served=served + len(articles))
        if has_more and articles
        else None
    )
    return _UnloggedPage(articles=articles, next_cursor=next_cursor, first_position=served)


async def _get_heuristic_page(session: AsyncSession, request: PolicyRequest) -> _UnloggedPage:
    languages, page_size = request.languages, request.page_size
    now = datetime.now(UTC)
    if request.cursor:
        window_upper_bound, offset = decode_rank_cursor(request.cursor)
    else:
        window_upper_bound, offset = now, 0

    candidates = await content_repo.list_articles_window(
        session,
        languages=languages,
        upper_bound=window_upper_bound,
        exclude_article_ids=request.excluded,
        limit=CANDIDATE_POOL_SIZE,
    )
    candidate_ids = [row.id for row in candidates]

    # Sequential, not gathered: these all share one AsyncSession, which
    # SQLAlchemy does not support issuing concurrent queries on.
    topic_ids_by_article = await ranking_repo.topic_ids_by_article(session, candidate_ids)
    click_counts = await ranking_repo.recent_click_counts(
        session, candidate_ids, since=now - ranking.POPULARITY_WINDOW
    )
    followed_topic_ids = await follows_repo.list_followed_topic_ids(session, request.user_id)
    seen_ids = await ranking_repo.seen_article_ids(
        session, request.user_id, since=now - SEEN_WINDOW
    )

    scored = ranking.score_candidates(
        candidates,
        topic_ids_by_article=topic_ids_by_article,
        click_counts=click_counts,
        followed_topic_ids=followed_topic_ids,
        seen_article_ids=seen_ids,
        preferred_languages=languages or [],
        now=now,
    )
    ranked = ranking.diversify(ranking.dedupe_story_clusters(scored))

    articles = ranked[offset : offset + page_size]
    has_more = len(ranked) > offset + page_size
    next_cursor = encode_rank_cursor(window_upper_bound, offset + page_size) if has_more else None

    def reason_for(article: content_repo.ArticleRow) -> RankReason | None:
        # The same two terms score_candidates applied, checked the same way:
        # a followed topic on the article (the FOLLOWED_TOPIC_BOOST), then a
        # popularity count large enough to be a trend.
        followed = sorted(set(topic_ids_by_article.get(article.id, ())) & followed_topic_ids)
        if followed:
            return RankReason(kind="followed_topic", topic_id=followed[0])
        if click_counts.get(article.id, 0) >= TRENDING_MIN_CLICKS:
            return RankReason(kind="trending")
        return None

    if not await flags_repo.is_enabled(session, EXPLORATION_DECK_FLAG):
        return _UnloggedPage(
            articles=articles,
            next_cursor=next_cursor,
            reasons=[reason_for(article) for article in articles],
            first_position=offset,
        )

    ranked_ids = {article.id for article in articles}
    articles, propensities, mixed = await _mix_in_exploration(
        session,
        articles=articles,
        languages=languages,
        excluded=request.excluded,
    )
    reasons = [
        reason_for(article) if article.id in ranked_ids else RankReason(kind="exploration")
        for article in articles
    ]
    if not mixed:
        return _UnloggedPage(
            articles=articles, next_cursor=next_cursor, reasons=reasons, first_position=offset
        )
    return _UnloggedPage(
        articles=articles,
        next_cursor=next_cursor,
        propensities=propensities,
        ranking_policy_override=HEURISTIC_EXPLORE_MIX_POLICY,
        reasons=reasons,
        first_position=offset,
    )


async def _mix_in_exploration(
    session: AsyncSession,
    *,
    articles: list[content_repo.ArticleRow],
    languages: list[str] | None,
    excluded: set[int],
) -> tuple[list[content_repo.ArticleRow], list[float], bool]:
    """Reserves the trailing ~10% of one already-ranked page for a
    stratified-topic exploration draw, sharing exploration_deck's own
    sampling core. Trailing, not interleaved: a reader's first impression
    of their feed stays the ranker's actual best guess, and a fixed
    position band makes "CTR of the exploratory tail vs. the ranked head" a
    one-line query on `position` later. Backfills from the ranked page's
    own next items if the stratified draw comes back short (thin corpus
    for this reader's languages) - a page silently short of `page_size` is
    a worse failure mode than a slightly smaller exploratory slice.

    Known v1 simplification: this runs per page fetched, not only the
    first - a reader who pages deep enough could see the same exploratory
    article twice across two pages, since each page's draw only excludes
    articles already on *that* page plus the caller's `excluded` set, not
    every exploration slot shown earlier in the session. Low-probability,
    low-cost, and not worth the extra state a full cross-page dedup would
    need at this scale.
    """
    if not articles:
        return articles, [], False

    n_explore = max(1, round(len(articles) * FEED_EXPLORE_RATIO))
    exclude_from_draw = excluded | {row.id for row in articles}
    drawn = await exploration_deck.sample_stratified(
        session,
        requested_languages=languages,
        excluded=exclude_from_draw,
        deck_size=n_explore,
        per_topic_cap=n_explore,
        candidate_pool_per_topic=exploration_deck.CANDIDATE_POOL_PER_TOPIC,
        rng=random.Random(),
    )
    if not drawn:
        return articles, [], False

    keep_count = max(len(articles) - len(drawn), 0)
    mixed_articles = articles[:keep_count] + [article for article, _topic_id, _p in drawn]
    propensities = [PROPENSITY] * keep_count + [p for _a, _t, p in drawn]
    return mixed_articles, propensities, True


async def _get_v2_page(session: AsyncSession, request: PolicyRequest) -> _UnloggedPage:
    """Ranker v2 (ADR 0015) behind the same seam as every other policy: the
    reader's own reading, follows and fatigue, sampled when the page is
    logged so each position carries its real probability."""
    page = await recommend.rank(
        session,
        recommend.RankRequest(
            view="for_you",
            languages=request.languages or [request.locale],
            user_id=request.user_id,
            session_id=request.session_id,
            cursor=request.cursor,
            page_size=request.page_size,
            stochastic=request.logged,
        ),
    )
    return _UnloggedPage(
        articles=[item.article for item in page.items],
        next_cursor=page.next_cursor,
        propensities=[item.propensity for item in page.items],
        reasons=[item.reason for item in page.items],
        positions=[item.position for item in page.items],
    )


async def _get_finding_page(session: AsyncSession, request: PolicyRequest) -> _UnloggedPage:
    """Ranker v2 with the reader's profile from the FINDING user tower -
    the vector `justnews-ingest user-vectors` wrote offline, ranked by a dot
    product (ADR 0004). A reader with no vector yet (too few reads, or not
    computed since they joined) is ranked by v2's own profile - logged
    under this policy all the same, since this is the policy that served."""
    stored = await recommend_repo.user_vector(session, request.user_id)
    page = await recommend.rank(
        session,
        recommend.RankRequest(
            view="for_you",
            languages=request.languages or [request.locale],
            user_id=request.user_id,
            session_id=request.session_id,
            cursor=request.cursor,
            page_size=request.page_size,
            stochastic=request.logged,
            profile_override=stored[0] if stored is not None else None,
        ),
    )
    return _UnloggedPage(
        articles=[item.article for item in page.items],
        next_cursor=page.next_cursor,
        propensities=[item.propensity for item in page.items],
        reasons=[item.reason for item in page.items],
        positions=[item.position for item in page.items],
    )


# --- the ranking registry -------------------------------------------------
#
# The seam this whole module is shaped around. Adding a ranker - Stage 6's
# FINDING model, or anything after it - means writing one function with the
# RankingPolicy signature and adding one entry here. get_feed_page does not
# change, impression logging does not change, and the A/B attribution built in
# Stage 5 keeps working because `ranking_policy` is just this key.
#
# Defined at the bottom because the values are the functions above; the names
# are resolved when a request is served, not at import.
POLICIES: dict[str, RankingPolicy] = {
    HEURISTIC_POLICY: _get_heuristic_page,
    HEURISTIC_V2_POLICY: _get_v2_page,
    FINDING_POLICY: _get_finding_page,
    CHRONOLOGICAL_POLICY: _get_chronological_page,
}

# Which of them are currently in front of readers, and what share of readers
# each gets (percentages summing to 100). Deliberately separate from
# POLICIES: a new ranker should be registered, exercised and measured
# offline before it is added here, and changing the split re-buckets readers.
#
# The chronological control is a 10% holdout, not half the beta (ADR 0015):
# with a few dozen readers a 50/50 split has almost no power and keeps half
# of them on the weaker feed, while the ranked arm's real propensities let a
# new ranker be compared offline instead.
EXPERIMENT_SPLIT: tuple[tuple[str, int], ...] = (
    (HEURISTIC_V2_POLICY, 90),
    (CHRONOLOGICAL_POLICY, 10),
)
EXPERIMENT_POLICIES: tuple[str, ...] = tuple(policy for policy, _share in EXPERIMENT_SPLIT)
