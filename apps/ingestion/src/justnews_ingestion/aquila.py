"""Composing an issue of The Aquila Tribune.

Run three times a day from `.github/workflows/aquila.yml`, once per locale
per edition slot. The output is an immutable `issues` row with its pages and
slots (ADR 0012); nothing here is ever consulted on a reader's request.

**Why the composer lives in ingestion rather than reusing the API's ranker.**
`justnews_api.services.ranking` is a *serving* concern: it scores candidates
for one reader using followed topics, click history and a seen-penalty, then
diversifies with MMR. Aquila has no reader - every subscriber to a locale
gets the same paper - so none of those inputs exist. What it needs instead is
an editorial selection: the strongest recent story per section, one article
per story cluster, no single source dominating a page. That is a genuinely
different algorithm, and `apps/` importing from `backend/` to reach a ranker
whose signals are all empty would buy a layering violation for nothing.

**Why each edition looks different.** The window is "since the previous
edition", so the Midday Edition is what changed since morning rather than a
reshuffle of the same corpus. That is what makes three editions three
moments instead of three views of one pile. On a thin corpus the window
widens (see `_window_start`) rather than publishing an empty paper.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from justnews_core.logging import get_logger
from justnews_core.models import (
    Article,
    ArticleTopic,
    Issue,
    IssuePage,
    IssueSlot,
    Source,
    StoryCluster,
)

log = get_logger(__name__)

# The three moments (direction doc §9). Hours are UTC: the composer runs on a
# GitHub Actions cron, which is UTC, and a locale-local publish time is a
# refinement for when there is more than one region to serve.
EDITION_SLOTS: dict[str, int] = {"morning": 6, "midday": 14, "evening": 22}


def edition_published_at(published_on: date, edition_slot: str) -> datetime:
    """The moment an edition is *dated*, not the moment the composer ran.

    A cron fires when the runner is free - 14:47, 15:02, whenever the queue
    clears - and stamping that on the issue made the masthead read "Midday
    Edition, 4:47 PM", which is the one thing a newspaper cannot do. The
    edition's hour is a property of the slot, so it is derived from the slot
    and never observed from the clock.
    """
    if edition_slot not in EDITION_SLOTS:
        raise ValueError(f"Unknown edition slot: {edition_slot!r}")
    return datetime(
        published_on.year,
        published_on.month,
        published_on.day,
        EDITION_SLOTS[edition_slot],
        tzinfo=UTC,
    )


def edition_date(now: datetime, edition_slot: str) -> date:
    """The day an edition belongs to: the last day its hour came round.

    GitHub starts scheduled jobs hours late, so the 22:00 run often lands after
    midnight. Dated by the clock, last night's paper was filed under the next
    evening, and being the latest-dated it hid that day's morning and midday
    editions.
    """
    if edition_slot not in EDITION_SLOTS:
        raise ValueError(f"Unknown edition slot: {edition_slot!r}")
    return (now - timedelta(hours=EDITION_SLOTS[edition_slot])).date()


# The running order, as IPTC top-level concept IDs (ADR 0006 - the ID is the
# canonical key; the page's displayed name is this topic's label in the
# reader's locale, looked up at render time). Ordered the way a paper orders
# its sections, and truncated to whatever the corpus can actually fill: a
# section with too little to say is dropped, not padded.
SECTION_ORDER: tuple[str, ...] = (
    "medtop:11000000",  # Politics
    "medtop:16000000",  # Conflict, war and peace
    "medtop:04000000",  # Economy, business and finance
    "medtop:13000000",  # Science and technology
    "medtop:07000000",  # Health
    "medtop:06000000",  # Environment
    "medtop:14000000",  # Society
    "medtop:01000000",  # Arts, culture, entertainment and media
    "medtop:15000000",  # Sport
)

FRONT_PAGE_LEADS = 1
# These four counts are not editorial preferences, they are what fits. The
# sheet is a landscape page of a fixed size (audit §35: 1.45-1.55:1, 738px
# tall at 1440x900), and a page that overflows is a scroll, which is the one
# thing a newspaper page must never be. Measured against the rendered page:
# a front page of 1 + 1 + 6 + 3 fills it and stops.
#
# Nothing is lost by keeping these small. Articles the front page does not
# take stay in the candidate pool and print in their own section pages, which
# is where a newspaper would run them anyway - so trimming the front adds
# pages rather than dropping stories.
#
# Six, not three: the third-pass audit (§8) asks for an editorial right rail
# *and* a lower row of major stories, which the front page did not have a
# second row for before. Both draw from this same count - the frontend splits
# the six by position, first three into the right rail (picture-led, since
# `prefer_image` fills those first) and the rest into the lower row - rather
# than the composer knowing about two different front-page rows. That split
# is presentation, not selection, and keeping it out of the composer is what
# lets the frontend change the cut point without a redeploy of the CLI.
FRONT_PAGE_SECONDARIES = 6
# One piece in the left rail under a standing IN FOCUS label. One, because a
# rail of several is just another column of secondaries with a label on it.
FRONT_PAGE_FOCUS = 1
FRONT_PAGE_BRIEFS = 3
SECTION_LEADS = 1
SECTION_SECONDARIES = 5
MAX_SECTION_PAGES = 8

# A section page needs at least this many articles to be worth printing.
MIN_SECTION_ARTICLES = 3
# No page may run more than this many pieces from one outlet. A section where
# one publisher supplies everything is a press release, not a page.
MAX_PER_SOURCE_PER_PAGE = 2
# How much a story's breadth counts in choosing what leads: per doubling of
# the outlets carrying it, and per extra language. The API's importance order
# uses the same two terms (backend services/ranking.py).
BREADTH_WEIGHT = 0.5
LANGUAGE_WEIGHT = 0.35
# How far back to look when the slot's own window is too thin to fill a paper.
FALLBACK_WINDOW_HOURS = 48
# Below this, the corpus cannot support an issue and the composer publishes
# nothing rather than a paper with two stories in it.
MIN_ARTICLES_FOR_ISSUE = 8
# What every page printed full would take. A window holding less than this is
# widened: judged by the minimum above instead, 20 English stories were "enough"
# and made a one-page paper, while Spanish, with 3, looked back and made seven.
FULL_PAPER_ARTICLES = (
    FRONT_PAGE_LEADS
    + FRONT_PAGE_SECONDARIES
    + FRONT_PAGE_FOCUS
    + FRONT_PAGE_BRIEFS
    + MAX_SECTION_PAGES * (SECTION_LEADS + SECTION_SECONDARIES)
)


@dataclass(frozen=True, slots=True)
class ComposeResult:
    issue_id: int | None
    locale: str
    edition_slot: str
    published_on: date
    volume: int
    number: int
    pages: int
    articles: int
    skipped_reason: str | None = None


def _window_start(now: datetime, edition_slot: str) -> datetime:
    """The start of this edition's coverage window.

    Each edition covers what happened since the previous one, which on the
    current schedule is eight hours for all three (06:00 → 14:00 → 22:00 →
    06:00). Computed from `EDITION_SLOTS` rather than hard-coded, so moving a
    publish time moves its window with it.
    """
    hours = sorted(EDITION_SLOTS.values())
    current = EDITION_SLOTS[edition_slot]
    index = hours.index(current)
    previous = hours[index - 1]
    # index 0 wraps to the last slot, which was yesterday.
    delta = (current - previous) % 24
    return now - timedelta(hours=delta or 24)


async def _candidates(
    session: AsyncSession,
    *,
    language: str,
    since: datetime,
    topic_id: str | None,
    limit: int,
) -> list[tuple[int, int, int | None, bool]]:
    """`(article_id, source_id, story_cluster_id, has_image)`, best first.

    Ordering is recency weighted by source trust rather than recency alone:
    on a corpus built from hundreds of feeds, "newest" is dominated by
    whichever aggregator posts most often, which is not the same as
    "most worth the front page". It is also weighted by how widely the story
    is carried - by how many outlets, and in how many languages - the same
    terms as the API's importance order (services/ranking.py), so a story
    three languages are reporting can lead the paper over a newer brief.

    `has_image` rides along rather than being fetched later because the slot
    that will print an image has to be *chosen* with that in mind - see
    `_select_for_page`. Whether an image exists is all the composer needs; the
    URL itself is the renderer's business.
    """
    outlets = func.greatest(func.coalesce(StoryCluster.source_count, 1), 1)
    languages = func.greatest(func.coalesce(StoryCluster.language_count, 1), 1)
    breadth = 1 + BREADTH_WEIGHT * func.ln(outlets) / math.log(2)
    reach = 1 + LANGUAGE_WEIGHT * (languages - 1)
    stmt = (
        select(Article.id, Article.source_id, Article.story_cluster_id, Article.image_url)
        .join(Source, Source.id == Article.source_id)
        .outerjoin(StoryCluster, StoryCluster.id == Article.story_cluster_id)
        .where(
            Article.language == language,
            Article.published_at >= since,
            Article.removed_at.is_(None),
        )
        # Age, discounted by trust and by breadth: a trusted source's two-
        # hour-old piece outranks an untrusted source's one-hour-old piece,
        # and a story many outlets and languages carry outranks both.
        .order_by(
            (
                func.extract("epoch", func.now() - Article.published_at)
                / ((0.5 + Source.trust_score) * breadth * reach)
            ).asc()
        )
        .limit(limit)
    )
    if topic_id is not None:
        stmt = stmt.where(
            Article.id.in_(select(ArticleTopic.article_id).where(ArticleTopic.topic_id == topic_id))
        )
    rows = await session.execute(stmt)
    return [(r[0], r[1], r[2], r[3] is not None) for r in rows.all()]


def _select_for_page(
    candidates: list[tuple[int, int, int | None, bool]],
    *,
    wanted: int,
    used_articles: set[int],
    used_clusters: set[int],
    per_source: dict[int, int],
    prefer_image: bool = False,
) -> list[int]:
    """Take up to `wanted` articles, one per story cluster, capped per source.

    The cluster rule is what stops a page running the same wire story three
    times under three mastheads; the source cap is what stops one outlet
    owning a section. Both are applied here rather than in SQL because they
    are stateful across the whole issue - a story that led the front page
    must not lead a section page as well.

    `per_source` is owned by the caller and shared across a page's roles.
    Held locally it would reset between the lead, secondary and brief runs,
    and one outlet could take the cap in each of them - three times the
    intended limit on a single page.

    `prefer_image` is what stops a picture-led slot landing on an article that
    has no picture. It reorders rather than filters: image-bearing candidates
    are considered first, then the rest, each group keeping its trust-weighted
    order. So the page prints a picture whenever the corpus has one to print,
    and a thin corpus still fills the slot instead of leaving a hole.
    """
    if prefer_image:
        candidates = [c for c in candidates if c[3]] + [c for c in candidates if not c[3]]
    chosen: list[int] = []
    for article_id, source_id, cluster_id, _ in candidates:
        if len(chosen) >= wanted:
            break
        if article_id in used_articles:
            continue
        if cluster_id is not None and cluster_id in used_clusters:
            continue
        if per_source.get(source_id, 0) >= MAX_PER_SOURCE_PER_PAGE:
            continue
        chosen.append(article_id)
        per_source[source_id] = per_source.get(source_id, 0) + 1
        used_articles.add(article_id)
        if cluster_id is not None:
            used_clusters.add(cluster_id)
    return chosen


async def _next_number(session: AsyncSession, *, locale: str, volume: int) -> int:
    """This issue's ordinal within its volume. Derived, not stored state."""
    count = await session.scalar(
        select(func.count())
        .select_from(Issue)
        .where(Issue.locale == locale, Issue.volume == volume)
    )
    return int(count or 0) + 1


async def compose_issue(
    session: AsyncSession,
    *,
    locale: str,
    edition_slot: str,
    now: datetime | None = None,
) -> ComposeResult:
    """Compose and persist one issue. Idempotent per (locale, day, slot).

    Returns a result with `skipped_reason` set rather than raising when there
    is nothing to publish - a thin corpus is an ordinary Tuesday for a
    free-tier aggregator, not an error, and the workflow should not go red
    for it. The Aquila route renders its "no issue yet" state instead.
    """
    if edition_slot not in EDITION_SLOTS:
        raise ValueError(f"Unknown edition slot: {edition_slot!r}")

    now = now or datetime.now(UTC)
    published_on = edition_date(now, edition_slot)

    existing = await session.scalar(
        select(Issue.id).where(
            Issue.locale == locale,
            Issue.published_on == published_on,
            Issue.edition_slot == edition_slot,
        )
    )
    if existing is not None:
        log.info("aquila_issue_exists", issue_id=existing, locale=locale, slot=edition_slot)
        return ComposeResult(
            issue_id=existing,
            locale=locale,
            edition_slot=edition_slot,
            published_on=published_on,
            volume=0,
            number=0,
            pages=0,
            articles=0,
            skipped_reason="already_published",
        )

    since = _window_start(now, edition_slot)
    front = await _candidates(session, language=locale, since=since, topic_id=None, limit=120)
    if len(front) < FULL_PAPER_ARTICLES:
        # Eight quiet hours do not fill a paper. The order is newest first, so
        # what is new still leads and older stories only fill the later pages.
        since = now - timedelta(hours=FALLBACK_WINDOW_HOURS)
        front = await _candidates(session, language=locale, since=since, topic_id=None, limit=120)

    if len(front) < MIN_ARTICLES_FOR_ISSUE:
        log.warning(
            "aquila_corpus_too_thin",
            locale=locale,
            slot=edition_slot,
            available=len(front),
            needed=MIN_ARTICLES_FOR_ISSUE,
        )
        return ComposeResult(
            issue_id=None,
            locale=locale,
            edition_slot=edition_slot,
            published_on=published_on,
            volume=0,
            number=0,
            pages=0,
            articles=0,
            skipped_reason="corpus_too_thin",
        )

    # Volume is the year offset, so masthead numbering needs no stored
    # counter that could drift: 2026 is Volume 1.
    # From the issue's own date, not the run clock: a composer that starts at
    # 23:58 and commits at 00:01 must not file the 31st's paper under the 1st.
    volume = published_on.year - 2025
    number = await _next_number(session, locale=locale, volume=volume)

    issue = Issue(
        locale=locale,
        edition_slot=edition_slot,
        published_on=published_on,
        published_at=edition_published_at(published_on, edition_slot),
        volume=volume,
        number=number,
    )
    session.add(issue)
    await session.flush()

    used_articles: set[int] = set()
    used_clusters: set[int] = set()
    total_articles = 0

    # Page 1: the front, drawn from the whole corpus.
    front_page = IssuePage(issue_id=issue.id, page_no=1, topic_id=None)
    session.add(front_page)
    await session.flush()

    position = 0
    front_per_source: dict[int, int] = {}
    # Order matters twice over: the lead gets first refusal on the corpus, and
    # the picture-led roles are filled before the text-only ones so they get
    # first refusal on the articles that have pictures.
    for role, wanted, prefer_image in (
        ("lead", FRONT_PAGE_LEADS, True),
        ("secondary", FRONT_PAGE_SECONDARIES, True),
        ("focus", FRONT_PAGE_FOCUS, False),
        ("brief", FRONT_PAGE_BRIEFS, False),
    ):
        for article_id in _select_for_page(
            front,
            wanted=wanted,
            used_articles=used_articles,
            used_clusters=used_clusters,
            per_source=front_per_source,
            prefer_image=prefer_image,
        ):
            session.add(
                IssueSlot(
                    page_id=front_page.id,
                    position=position,
                    article_id=article_id,
                    role=role,
                )
            )
            position += 1
            total_articles += 1

    # Section pages, in the running order, skipping any the corpus cannot fill.
    page_no = 2
    for topic_id in SECTION_ORDER:
        if page_no > MAX_SECTION_PAGES + 1:
            break
        section = await _candidates(
            session, language=locale, since=since, topic_id=topic_id, limit=60
        )
        # Chosen before the page exists, and on copies: whether a section can
        # fill a page is only known once the story and source rules have had
        # their say, and a section that cannot must give back what it took.
        # Counting unused articles instead printed pages with nothing on them.
        articles_after = set(used_articles)
        clusters_after = set(used_clusters)
        page_per_source: dict[int, int] = {}
        chosen: list[tuple[str, int]] = []
        for role, wanted in (("lead", SECTION_LEADS), ("secondary", SECTION_SECONDARIES)):
            for article_id in _select_for_page(
                section,
                wanted=wanted,
                used_articles=articles_after,
                used_clusters=clusters_after,
                per_source=page_per_source,
                prefer_image=role == "lead",
            ):
                chosen.append((role, article_id))
        if len(chosen) < MIN_SECTION_ARTICLES:
            continue
        used_articles = articles_after
        used_clusters = clusters_after

        page = IssuePage(issue_id=issue.id, page_no=page_no, topic_id=topic_id)
        session.add(page)
        await session.flush()
        for position, (role, article_id) in enumerate(chosen):
            session.add(
                IssueSlot(page_id=page.id, position=position, article_id=article_id, role=role)
            )
        total_articles += len(chosen)
        page_no += 1

    pages = page_no - 1
    log.info(
        "aquila_issue_composed",
        issue_id=issue.id,
        locale=locale,
        slot=edition_slot,
        volume=volume,
        number=number,
        pages=pages,
        articles=total_articles,
        window_start=since.isoformat(),
    )
    return ComposeResult(
        issue_id=issue.id,
        locale=locale,
        edition_slot=edition_slot,
        published_on=published_on,
        volume=volume,
        number=number,
        pages=pages,
        articles=total_articles,
    )


async def repair_edition_times(session: AsyncSession, *, dry_run: bool = False) -> dict[str, int]:
    """Re-date issues stamped with the composer's run clock.

    Data repair, not schema, so it is a command rather than a migration: it is
    re-runnable, it reports before it writes, and a migration that rewrote
    rows would be unreviewable in a downgrade. `published_on` and
    `edition_slot` were always correct, so every corrected value is derivable
    - nothing is guessed and no row is lost.
    """
    issues = (await session.scalars(select(Issue))).all()
    wrong = [
        (issue, edition_published_at(issue.published_on, issue.edition_slot))
        for issue in issues
        if issue.published_at != edition_published_at(issue.published_on, issue.edition_slot)
    ]
    if not dry_run:
        for issue, corrected in wrong:
            issue.published_at = corrected
    log.info(
        "aquila_edition_times_repaired",
        examined=len(issues),
        corrected=len(wrong),
        dry_run=dry_run,
    )
    return {"examined": len(issues), "corrected": len(wrong)}


def current_slot(now: datetime | None = None) -> str:
    """The edition slot whose publish time has most recently passed."""
    now = now or datetime.now(UTC)
    passed = [(hour, name) for name, hour in EDITION_SLOTS.items() if hour <= now.hour]
    if not passed:
        # Before 06:00 UTC the most recent edition is last night's evening.
        return "evening"
    return max(passed)[1]
