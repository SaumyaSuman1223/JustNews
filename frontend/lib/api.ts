/**
 * Server-side API access.
 *
 * Two calling styles, deliberately:
 *
 * Anonymous, cacheable reads (articles, stats, topics, a story, search) use
 * plain `fetch` with an explicit `revalidate` - Next's fetch cache is how
 * these pages avoid a round trip to the API on every request (ADR 0003).
 * Their *types* still come from the generated schema, so a route that
 * changes shape fails `tsc` here too.
 *
 * Personalised, authenticated calls (the feed, saves, follows, history) go
 * through `@justnews/api-client`'s generated runtime client instead. There is
 * no caching wrinkle to route around - a signed-in reader's data is always
 * request-scoped and never cached - so the generated client's own types and
 * error handling apply directly with nothing to reconcile.
 *
 * Both rules hold regardless of which style is calling: every request has an
 * explicit timeout, and every failure degrades - empty content plus a flag,
 * so the page renders with a banner rather than a 500.
 */
import { cache } from "react";

import { createApiClient } from "@justnews/api-client";
import type { components } from "@justnews/api-client";

import type { RemovalReason } from "@/lib/comments";
import { hasAnalyticsConsent } from "@/lib/consent";

const API_URL = process.env.API_URL ?? "http://127.0.0.1:8000";
/** Server-only (no NEXT_PUBLIC_ prefix): identifies this server to the API's
 * rate limiter. Readers are limited here instead - lib/rateLimit.ts. */
const PROXY_KEY = process.env.API_PROXY_SECRET;
const PROXY_HEADERS: Record<string, string> = PROXY_KEY ? { "x-web-proxy-key": PROXY_KEY } : {};
// Render's free tier spins the API down after 15 minutes idle and cold-starts
// on the next request - measured around 22s. Nothing pings it to stay warm
// (ingestion talks to Supabase directly, never through the API - ADR 0010),
// so the first visitor after any quiet period is a cold start. A shorter
// timeout here doesn't fail faster, it fails *wrongly*: every such request
// would silently degrade to an empty page instead of waiting the extra
// seconds for real data.
export const TIMEOUT_MS = 30000;

export type Article = components["schemas"]["ArticleOut"];
export type ArticlePage = components["schemas"]["ArticlePageOut"];
/** Search's page carries a `total` the ordinary article page has no way to
 * know - see the search router. */
export type SearchPage = components["schemas"]["SearchPageOut"];
export type CorpusStats = components["schemas"]["StatsOut"];
export type Topic = components["schemas"]["TopicOut"];
export type MarketTile = components["schemas"]["MarketTileOut"];
export type TrendingCompany = components["schemas"]["CompanyOut"];
export type Story = components["schemas"]["StoryOut"];
export type StoryDetail = components["schemas"]["StoryDetailOut"];
export type LanguageCoverage = components["schemas"]["LanguageCoverageOut"];
export type Blindspot = components["schemas"]["BlindspotOut"];
export type BriefingStory = components["schemas"]["BriefingStoryOut"];
export type AcrossLanguages = components["schemas"]["AcrossLanguagesOut"];
export type Edition = components["schemas"]["EditionOut"];
export type Issue = components["schemas"]["IssueOut"];
export type IssuePageContent = components["schemas"]["PageOut"];
export type IssueEdition = components["schemas"]["IssueEditionOut"];
export type SourceFollow = components["schemas"]["SourceFollowOut"];
export type FeedPage = components["schemas"]["FeedPageOut"];
export type DiscoverApiPage = components["schemas"]["DiscoverPageOut"];
export type MeProfile = components["schemas"]["MeOut"];
export type SaveOut = components["schemas"]["SaveOut"];
export type SavePage = components["schemas"]["SavePageOut"];
export type FollowOut = components["schemas"]["FollowOut"];
export type HistoryPage = components["schemas"]["HistoryPageOut"];
export type SourceHealth = components["schemas"]["SourceHealthOut"];
export type IngestRunSummary = components["schemas"]["IngestRunOut"];
export type AdminUser = components["schemas"]["UserOut"];
export type AnalyticsOverview = components["schemas"]["AnalyticsOverviewOut"];
export type AuditLogEntry = components["schemas"]["AuditLogEntryOut"];
export type Invite = components["schemas"]["InviteOut"];
export type MeExport = components["schemas"]["MeExportOut"];
export type AdminTopic = components["schemas"]["AdminTopicOut"];
export type ArticleTopic = components["schemas"]["ArticleTopicOut"];
export type ActiveUsersBucket = components["schemas"]["ActiveUsersBucketOut"];
export type FeedbackEntry = components["schemas"]["FeedbackEntryOut"];
export type FeatureFlag = components["schemas"]["FeatureFlagOut"];
export type WaitingCommentPage = components["schemas"]["WaitingCommentPageOut"];
export type CommentDecision = components["schemas"]["CommentDecisionIn"]["decision"];
export type BlockedAuthor = components["schemas"]["BlockedAuthorOut"];
export type RetentionCohort = components["schemas"]["RetentionCohortOut"];
export type ActivityEntry = components["schemas"]["ActivityEntryOut"];
export type DeckCard = components["schemas"]["DeckCardOut"];
export type TopicOverview = components["schemas"]["TopicOverviewOut"];
export type RelatedTopic = components["schemas"]["RelatedTopicOut"];
export type PerspectiveGroup = components["schemas"]["PerspectiveGroupOut"];
export type SourceDetail = components["schemas"]["SourceDetailOut"];
export type StoryFollow = components["schemas"]["StoryFollowOut"];
export type ArticleTopicLink = components["schemas"]["ArticleTopicLinkOut"];

export interface Degradable<T> {
  data: T;
  degraded: boolean;
}

// --- anonymous, cacheable reads -----------------------------------------

async function get<T>(path: string, fallback: T, revalidate: number): Promise<Degradable<T>> {
  try {
    const response = await fetch(`${API_URL}${path}`, {
      headers: PROXY_HEADERS,
      signal: AbortSignal.timeout(TIMEOUT_MS),
      next: { revalidate },
    });
    // 503 means the API is up but its database is not, and it has told us so
    // deliberately (Retry-After). Everything else non-2xx is equally unusable
    // to the reader; both render the degraded banner rather than an error page.
    if (!response.ok) return { data: fallback, degraded: true };
    return { data: (await response.json()) as T, degraded: false };
  } catch {
    // Timeout, DNS failure, connection refused - all the same to the reader.
    return { data: fallback, degraded: true };
  }
}

export function getArticles(params: {
  languages?: string;
  topic?: string;
  /** Any of these topic ids - Discover's For You for a signed-out reader. */
  topics?: string[];
  country?: string;
  source?: number;
  cursor?: string;
  pageSize?: number;
}): Promise<Degradable<ArticlePage>> {
  const query = new URLSearchParams();
  if (params.languages) query.set("languages", params.languages);
  if (params.topic) query.set("topic", params.topic);
  if (params.topics?.length) query.set("topics", params.topics.join(","));
  if (params.country) query.set("country", params.country);
  if (params.source !== undefined) query.set("source", String(params.source));
  if (params.cursor) query.set("cursor", params.cursor);
  query.set("page_size", String(params.pageSize ?? 20));
  // 60s: a news feed may be a minute stale; it may not be a minute slow.
  return get<ArticlePage>(`/v1/articles?${query}`, { items: [], next_cursor: null }, 60);
}

export function getArticle(id: number): Promise<Degradable<Article | null>> {
  return get<Article | null>(`/v1/articles/${id}`, null, 60);
}

export function getTopics(language: string): Promise<Degradable<Topic[]>> {
  // Topics change on a deploy cadence, not a content one.
  return get<Topic[]>(`/v1/topics?language=${encodeURIComponent(language)}`, [], 3600);
}

export type SourceOption = components["schemas"]["SourceOut"];

/** A discovery list for onboarding - the dozen sources most likely to be
 * recognisable in one language. Not a directory; see the endpoint's own
 * docstring for why there is no pagination here. */
export function getSources(language: string): Promise<Degradable<SourceOption[]>> {
  return get<SourceOption[]>(`/v1/sources?language=${encodeURIComponent(language)}`, [], 3600);
}

/** The complete, alphabetical source catalogue - search's source filter
 * (audit §27), as opposed to `getSources`' bounded onboarding sample. */
export function getAllSources(): Promise<Degradable<SourceOption[]>> {
  return get<SourceOption[]>("/v1/sources", [], 3600);
}

/** One publisher's page (fifth pass F3). */
export function getSource(slug: string): Promise<Degradable<SourceDetail | null>> {
  return get<SourceDetail | null>(`/v1/sources/${encodeURIComponent(slug)}`, null, 120);
}

/** What an article is filed under, primary first, labelled in `language`. */
export function getArticleTopicLinks(
  id: number,
  language: string,
): Promise<Degradable<ArticleTopicLink[]>> {
  const query = new URLSearchParams({ language });
  return get<ArticleTopicLink[]>(`/v1/articles/${id}/topics?${query}`, [], 120);
}

export function getStory(id: number, language: string): Promise<Degradable<StoryDetail | null>> {
  const query = new URLSearchParams({ language });
  return get<StoryDetail | null>(`/v1/stories/${id}?${query}`, null, 60);
}

/** My Desk's Timeline and Key Developments tabs both read this same list -
 * the timeline plots it by date, key developments re-sorts it by breadth of
 * coverage. One fetch, two views. */
export function getTopicStories(topicId: string, limit = 20): Promise<Degradable<Story[]>> {
  const query = new URLSearchParams({ limit: String(limit) });
  return get<Story[]>(`/v1/topics/${encodeURIComponent(topicId)}/stories?${query}`, [], 120);
}

/** My Desk's Perspectives tab (ADR 0013) - real groups only, so an empty
 * array here is a real "not enough roled coverage yet", not a loading gap. */
export function getTopicPerspectives(topicId: string): Promise<Degradable<PerspectiveGroup[]>> {
  return get<PerspectiveGroup[]>(`/v1/topics/${encodeURIComponent(topicId)}/perspectives`, [], 120);
}

/**
 * Stories reported in the reader's languages and in others: the same event,
 * and how many outlets in each language have it. Headlines come only in the
 * languages asked for; others are counted, not quoted.
 */
export function getAcrossLanguages(
  languages: string,
  limit = 4,
): Promise<Degradable<AcrossLanguages[]>> {
  const query = new URLSearchParams({ languages, limit: String(limit) });
  return get<AcrossLanguages[]>(`/v1/across-languages?${query}`, [], 120);
}

/** The few stories the most newsrooms are reporting, with how each put it.
 * `languages` is in the reader's order: the first one a story is reported in
 * is the one it is told in. */
export function getBriefing(languages: string, limit = 5): Promise<Degradable<BriefingStory[]>> {
  const query = new URLSearchParams({ languages, limit: String(limit) });
  return get<BriefingStory[]>(`/v1/briefing?${query}`, [], 120);
}

/** Who a Discover page is for, as far as the API needs to know: the account
 * when signed in, the browsing session and consent otherwise. */
export interface DiscoverContext {
  auth: AuthContext | null;
  sessionId: string | null;
  consented: boolean;
}

const EMPTY_DISCOVER: DiscoverApiPage = { items: [], next_cursor: null };

/**
 * One page of a Discover view, ranked by the API's ranker v2 (ADR 0015) -
 * For You, Top or a topic, for any reader.
 *
 * The one page every such reader shares - signed out, no consent, no device
 * history or picks, first page - goes through Next's fetch cache, as the
 * article list it replaces did; the API caches it too (ADR 0014). Anything
 * personal or logged is fetched fresh, with the headers that say who is
 * reading and whether they consented.
 */
export async function getDiscover(
  context: DiscoverContext,
  params: {
    view: "for_you" | "top" | "topic";
    topic?: string;
    interests?: string[];
    history?: number[];
    languages?: string;
    locale: string;
    cursor?: string;
    pageSize?: number;
  },
): Promise<Degradable<DiscoverApiPage>> {
  const query = new URLSearchParams({ view: params.view, locale: params.locale });
  if (params.topic) query.set("topic", params.topic);
  if (params.interests?.length) query.set("interests", params.interests.join(","));
  if (params.history?.length) query.set("history", params.history.join(","));
  if (params.languages) query.set("languages", params.languages);
  if (params.cursor) query.set("cursor", params.cursor);
  query.set("page_size", String(params.pageSize ?? 20));

  const shared =
    !context.auth &&
    !context.consented &&
    !params.history?.length &&
    !params.interests?.length &&
    !params.cursor;
  if (shared) return get<DiscoverApiPage>(`/v1/discover?${query}`, EMPTY_DISCOVER, 60);

  const headers: Record<string, string> = { ...PROXY_HEADERS };
  if (context.auth) headers.authorization = `Bearer ${context.auth.accessToken}`;
  const sessionId = context.auth?.sessionId ?? context.sessionId;
  if (context.consented && sessionId) {
    headers["x-session-id"] = sessionId;
    headers["x-analytics-consent"] = "granted";
  }
  try {
    const response = await fetch(`${API_URL}/v1/discover?${query}`, {
      headers,
      cache: "no-store",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (!response.ok) return { data: EMPTY_DISCOVER, degraded: true };
    return { data: (await response.json()) as DiscoverApiPage, degraded: false };
  } catch {
    return { data: EMPTY_DISCOVER, degraded: true };
  }
}

/** Where a click or a view report comes from. Signed-out reports carry the
 * browsing session alone; both are only ever sent with consent. */
export interface ReportContext {
  accessToken: string | null;
  sessionId: string;
}

function reportHeaders(context: ReportContext): Record<string, string> {
  const headers: Record<string, string> = {
    ...PROXY_HEADERS,
    "content-type": "application/json",
    "x-session-id": context.sessionId,
    "x-analytics-consent": "granted",
  };
  if (context.accessToken) headers.authorization = `Bearer ${context.accessToken}`;
  return headers;
}

/** Served cards that were on screen (the API's impression views). */
export async function reportViews(
  context: ReportContext,
  views: { impressionId: number; renderedPosition: number; slot: string }[],
): Promise<void> {
  await fetch(`${API_URL}/v1/impressions/views`, {
    method: "POST",
    headers: reportHeaders(context),
    body: JSON.stringify({
      views: views.map((view) => ({
        impression_id: view.impressionId,
        rendered_position: view.renderedPosition,
        slot: view.slot,
      })),
    }),
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
}

/** Signed-out "What matters": recency x breadth of coverage x source trust,
 * one article per story (see the API's `/v1/articles/top`). */
export function getTopArticles(
  languages: string,
  limit = 14,
  topics?: string[],
): Promise<Degradable<Article[]>> {
  const query = new URLSearchParams({ languages, limit: String(limit) });
  if (topics?.length) query.set("topics", topics.join(","));
  return get<Article[]>(`/v1/articles/top?${query}`, [], 60);
}

/** Discover's Market Outlook. The job behind it runs every 15 minutes. */
export function getMarketTiles(): Promise<Degradable<MarketTile[]>> {
  return get<MarketTile[]>("/v1/widgets/markets", [], 120);
}

/** Discover's Trending Companies: the most named in the last day's news. */
export function getTrendingCompanies(): Promise<Degradable<TrendingCompany[]>> {
  return get<TrendingCompany[]>("/v1/widgets/companies", [], 300);
}

/** What readers are actually clicking. Behaviour, not recency. */
export function getTrending(languages: string, limit = 5): Promise<Degradable<Article[]>> {
  const query = new URLSearchParams({ languages, limit: String(limit) });
  // Short cache: a trending rail may lag a minute, it may not lag an hour.
  return get<Article[]>(`/v1/trending?${query}`, [], 120);
}

export function getEditions(languages?: string): Promise<Degradable<Edition[]>> {
  const query = languages ? `?languages=${encodeURIComponent(languages)}` : "";
  return get<Edition[]>(`/v1/editions${query}`, [], 3600);
}

export function searchArticles(params: {
  query: string;
  languages?: string;
  topic?: string;
  source?: string;
  date?: string;
  interfaceLanguage?: string;
  cursor?: string;
}): Promise<Degradable<SearchPage>> {
  const query = new URLSearchParams({ q: params.query });
  if (params.languages) query.set("languages", params.languages);
  if (params.topic) query.set("topic", params.topic);
  if (params.source) query.set("source", params.source);
  if (params.date) query.set("date", params.date);
  if (params.interfaceLanguage) query.set("language", params.interfaceLanguage);
  if (params.cursor) query.set("cursor", params.cursor);
  // Search results are per-query already; a short cache just absorbs repeats
  // (back button, double submit) rather than serving stale results.
  return get<SearchPage>(
    `/v1/search?${query}`,
    { items: [], next_cursor: null, total: null, matched_topics: null, matched_sources: null },
    30,
  );
}

// --- personalised, authenticated calls ----------------------------------

export interface AuthContext {
  accessToken: string;
  /** `null` pre-consent - see lib/consent.ts. createApiClient already omits
   * the x-session-id header on a falsy value, so `null` here needs no
   * special casing beyond satisfying its own narrower `sessionId?: string`
   * parameter type. */
  sessionId: string | null;
}

export function authedClient({ accessToken, sessionId }: AuthContext) {
  return createApiClient(API_URL, {
    accessToken,
    sessionId: sessionId ?? undefined,
    proxyKey: PROXY_KEY,
  });
}

/** For a read anyone may make, that must not go through Next's cache. */
export function publicClient() {
  return createApiClient(API_URL, { proxyKey: PROXY_KEY });
}

const EMPTY_FEED: FeedPage = { items: [], next_cursor: null };

export async function getFeed(
  auth: AuthContext,
  params: { languages?: string; locale: string; cursor?: string; pageSize?: number },
): Promise<Degradable<FeedPage>> {
  try {
    // Fails closed server-side too (see routers/feed.py), but the header is
    // only ever sent as the literal string "granted" - never "denied" or
    // omitted-as-false - so there is no ambiguity for the backend to resolve
    // either way.
    const { data, error } = await authedClient(auth).GET("/v1/feed", {
      params: {
        query: {
          languages: params.languages,
          locale: params.locale,
          cursor: params.cursor,
          page_size: params.pageSize ?? 20,
        },
        header: { "x-analytics-consent": (await hasAnalyticsConsent()) ? "granted" : undefined },
      },
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (error || !data) return { data: EMPTY_FEED, degraded: true };
    return { data, degraded: false };
  } catch {
    // openapi-fetch only returns {data,error} for HTTP-level failures - a
    // network-level one (DNS, connection refused, timeout) throws instead.
    // The API being unreachable is exactly the case this must degrade for.
    return { data: EMPTY_FEED, degraded: true };
  }
}

/** The Stage 7 exploration deck - onboarding's replacement for the old
 * topic-picker checkboxes. Authenticated, like getFeed: the deck is only
 * ever reached from the already beta-gated /onboarding page. */
export async function getExplorationDeck(
  auth: AuthContext,
  params: { locale: string; languages?: string },
): Promise<Degradable<DeckCard[]>> {
  try {
    const { data, error } = await authedClient(auth).GET("/v1/exploration-deck", {
      params: {
        query: { locale: params.locale, languages: params.languages },
        header: { "x-analytics-consent": (await hasAnalyticsConsent()) ? "granted" : undefined },
      },
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (error || !data) return { data: [], degraded: true };
    return { data: data.cards, degraded: false };
  } catch {
    return { data: [], degraded: true };
  }
}

/**
 * The Aquila Tribune (ADR 0012).
 *
 * `null` is an ordinary answer, not a failure: before a locale's first
 * edition, after a thin-corpus skip, or with the flag off. The route renders
 * its "no issue yet" state, which is a real state a publication has - so
 * these deliberately do not use the Degradable wrapper, which would conflate
 * "nothing published" with "the API is down".
 */
export async function getLatestIssue(
  auth: AuthContext | null,
  params: { locale: string },
): Promise<Issue | null> {
  const client = createApiClient(API_URL, {
    proxyKey: PROXY_KEY,
    accessToken: auth?.accessToken,
    sessionId: auth?.sessionId ?? undefined,
  });
  try {
    const { data, error } = await client.GET("/v1/issues/latest", {
      params: { query: { locale: params.locale } },
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (error || !data) return null;
    return data;
  } catch {
    return null;
  }
}

export async function getIssue(
  auth: AuthContext | null,
  params: { issueId: number; locale: string },
): Promise<Issue | null> {
  const client = createApiClient(API_URL, {
    proxyKey: PROXY_KEY,
    accessToken: auth?.accessToken,
    sessionId: auth?.sessionId ?? undefined,
  });
  try {
    const { data, error } = await client.GET("/v1/issues/{issue_id}", {
      params: { path: { issue_id: params.issueId }, query: { locale: params.locale } },
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (error || !data) return null;
    return data;
  } catch {
    return null;
  }
}

/**
 * The latest edition for Discover's "Today's Aquila", shared by every reader
 * in a locale. `getLatestIssue` goes through the typed client with no cache
 * setting, which Next 15 treats as "never cache": used for the teaser, it
 * put one API round trip in front of every Discover page, however warm the
 * rest was. Same 60s the API itself keeps this answer for (ADR 0014).
 */
export async function getTodaysIssue(locale: string): Promise<Issue | null> {
  const query = new URLSearchParams({ locale });
  return (await get<Issue | null>(`/v1/issues/latest?${query}`, null, 60)).data;
}

/**
 * An edition's front page for Discover's "Today's Aquila" - read without the
 * consent header, so it logs no impressions (it is not the reader opening
 * Aquila) and is the cacheable, unconsented read (ADR 0014).
 */
export async function getIssueFrontPage(
  issueId: number,
  locale: string,
): Promise<IssuePageContent | null> {
  const query = new URLSearchParams({ locale });
  const page = await get<IssuePageContent | null>(
    `/v1/issues/${issueId}/pages/1?${query}`,
    null,
    300,
  );
  return page.data;
}

/** One page, with its articles. Logs impressions, so it is never cached. */
export async function getIssuePage(
  auth: AuthContext | null,
  params: { issueId: number; pageNo: number; locale: string },
): Promise<IssuePageContent | null> {
  const client = createApiClient(API_URL, {
    proxyKey: PROXY_KEY,
    accessToken: auth?.accessToken,
    sessionId: auth?.sessionId ?? undefined,
  });
  try {
    const { data, error } = await client.GET("/v1/issues/{issue_id}/pages/{page_no}", {
      params: {
        path: { issue_id: params.issueId, page_no: params.pageNo },
        query: { locale: params.locale },
        header: { "x-analytics-consent": (await hasAnalyticsConsent()) ? "granted" : undefined },
      },
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (error || !data) return null;
    return data;
  } catch {
    return null;
  }
}

export async function getIssueEditions(
  auth: AuthContext | null,
  params: { locale: string },
): Promise<IssueEdition[]> {
  const client = createApiClient(API_URL, {
    proxyKey: PROXY_KEY,
    accessToken: auth?.accessToken,
    sessionId: auth?.sessionId ?? undefined,
  });
  try {
    const { data, error } = await client.GET("/v1/issues", {
      params: { query: { locale: params.locale } },
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    if (error || !data) return [];
    return data;
  } catch {
    return [];
  }
}

export async function getFollowedSources(auth: AuthContext): Promise<SourceFollow[]> {
  const { data } = await authedClient(auth).GET("/v1/follows/sources", {
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? [];
}

export async function followSource(auth: AuthContext, sourceId: number): Promise<void> {
  await authedClient(auth).POST("/v1/follows/sources", {
    body: { source_id: sourceId },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
}

// --- followed stories (fifth pass F2) -----------------------------------

export async function followStory(auth: AuthContext, storyId: number): Promise<boolean> {
  const { response } = await authedClient(auth).POST("/v1/follows/stories", {
    body: { story_id: storyId },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return response.ok;
}

export async function unfollowStory(auth: AuthContext, storyId: number): Promise<boolean> {
  const { response } = await authedClient(auth).DELETE("/v1/follows/stories/{story_id}", {
    params: { path: { story_id: storyId } },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return response.ok;
}

/** Null when it cannot be known (no beta access, API down): the page then
 * shows no follow control rather than a wrong one. */
export async function getStoryFollowState(
  auth: AuthContext,
  storyId: number,
): Promise<boolean | null> {
  try {
    const { data } = await authedClient(auth).GET("/v1/follows/stories/{story_id}", {
      params: { path: { story_id: storyId } },
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    return data ? data.following : null;
  } catch {
    return null;
  }
}

/** Fire-and-forget from the story page; a failure only means the "new
 * reports" count stays a little high until the next visit. */
export async function markStorySeen(auth: AuthContext, storyId: number): Promise<void> {
  try {
    await authedClient(auth).POST("/v1/follows/stories/{story_id}/seen", {
      params: { path: { story_id: storyId } },
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch {
    /* see above */
  }
}

export async function getFollowedStories(auth: AuthContext): Promise<StoryFollow[]> {
  try {
    const { data } = await authedClient(auth).GET("/v1/follows/stories", {
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    return data ?? [];
  } catch {
    return [];
  }
}

export async function unfollowSource(auth: AuthContext, sourceId: number): Promise<void> {
  await authedClient(auth).DELETE("/v1/follows/sources/{source_id}", {
    params: { path: { source_id: sourceId } },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
}

/** Once per request (see getSession): the shell and the page both read the
 * profile. Keyed on the token's primitives because `cache()` compares
 * arguments by identity, and every caller builds its own AuthContext. */
const getMeOnce = cache(async function getMeOnce(
  accessToken: string,
  sessionId: string | null,
): Promise<MeProfile | null> {
  try {
    const { data } = await authedClient({ accessToken, sessionId }).GET("/v1/me", {
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    return data ?? null;
  } catch {
    // The app shell reads this on every signed-in page, so a slow API must
    // not take the page down with it.
    return null;
  }
});

export function getMe(auth: AuthContext): Promise<MeProfile | null> {
  return getMeOnce(auth.accessToken, auth.sessionId ?? null);
}

export type ReadingProfile = components["schemas"]["ReadingProfileOut"];

/**
 * The reader's own reading, by language and by top-level topic - computed
 * server-side over their real click history (`/v1/me/reading-profile`), not
 * a client-side loop over `/v1/history` pages. `null` on any failure: a real
 * absence, rendered as nothing, not an empty chart standing in for one.
 */
export async function getReadingProfile(
  auth: AuthContext,
  language: string,
): Promise<ReadingProfile | null> {
  try {
    const { data } = await authedClient(auth).GET("/v1/me/reading-profile", {
      params: { query: { language } },
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    return data ?? null;
  } catch {
    // Unreachable or too slow: Settings leaves this part out.
    return null;
  }
}

export async function updateMe(
  auth: AuthContext,
  preferredLanguages: string[],
): Promise<MeProfile | null> {
  const { data } = await authedClient(auth).PATCH("/v1/me", {
    body: { preferred_languages: preferredLanguages },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? null;
}

export async function exportMe(auth: AuthContext): Promise<MeExport | null> {
  const { data } = await authedClient(auth).GET("/v1/me/export", {
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? null;
}

export async function deleteMe(auth: AuthContext): Promise<boolean> {
  try {
    const { error } = await authedClient(auth).DELETE("/v1/me", {
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    return !error;
  } catch {
    return false;
  }
}

export async function getSaves(auth: AuthContext, cursor?: string): Promise<Degradable<SavePage>> {
  const { data, error } = await authedClient(auth).GET("/v1/saves", {
    params: { query: { cursor } },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  if (error || !data) return { data: { items: [], next_cursor: null }, degraded: true };
  return { data, degraded: false };
}

export async function saveArticle(auth: AuthContext, articleId: number): Promise<boolean> {
  const { error } = await authedClient(auth).POST("/v1/saves", {
    body: { article_id: articleId },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}

export async function unsaveArticle(auth: AuthContext, articleId: number): Promise<boolean> {
  const { error } = await authedClient(auth).DELETE("/v1/saves/{article_id}", {
    params: { path: { article_id: articleId } },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}

export async function getFollows(auth: AuthContext): Promise<FollowOut[]> {
  const { data } = await authedClient(auth).GET("/v1/follows", {
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? [];
}

export async function followTopic(auth: AuthContext, topicId: string): Promise<boolean> {
  const { error } = await authedClient(auth).POST("/v1/follows", {
    body: { topic_id: topicId },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}

export async function unfollowTopic(auth: AuthContext, topicId: string): Promise<boolean> {
  const { error } = await authedClient(auth).DELETE("/v1/follows/{topic_id}", {
    params: { path: { topic_id: topicId } },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}

export async function reorderFollows(
  auth: AuthContext,
  topicIds: string[],
): Promise<FollowOut[] | null> {
  const { data, error } = await authedClient(auth).PUT("/v1/follows/order", {
    body: { topic_ids: topicIds },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  if (error) return null;
  return data ?? [];
}

export async function getHistory(
  auth: AuthContext,
  cursor?: string,
  pageSize?: number,
): Promise<Degradable<HistoryPage>> {
  const { data, error } = await authedClient(auth).GET("/v1/history", {
    params: { query: { cursor, page_size: pageSize } },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  if (error || !data) return { data: { items: [], next_cursor: null }, degraded: true };
  return { data, degraded: false };
}

export async function reportClick(
  context: ReportContext,
  params: {
    articleId: number;
    surface: string;
    position?: number;
    impressionId?: number;
    topicId?: string;
    locale?: string;
  },
): Promise<void> {
  // /v1/clicks, not /v1/history: any reader's click, signed in or not (ADR
  // 0015). The API drops a signed-out click that names no impression of its
  // own session.
  await fetch(`${API_URL}/v1/clicks`, {
    method: "POST",
    headers: reportHeaders(context),
    body: JSON.stringify({
      article_id: params.articleId,
      surface: params.surface,
      position: params.position,
      impression_id: params.impressionId,
      topic_id: params.topicId,
      locale: params.locale,
    }),
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
}

export async function reportShare(
  auth: AuthContext,
  params: { articleId: number; surface: string; topicId?: string },
): Promise<boolean> {
  const { error } = await authedClient(auth).POST("/v1/share", {
    body: { article_id: params.articleId, surface: params.surface, topic_id: params.topicId },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}

export async function reportNotInterested(
  auth: AuthContext,
  params: { articleId: number; surface: string },
): Promise<boolean> {
  const { error } = await authedClient(auth).POST("/v1/not-interested", {
    body: { article_id: params.articleId, surface: params.surface },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}

/** Records a new event rather than deleting the not-interested one it
 * reverses - see the endpoint's own docstring. Real undo, not a client-side
 * illusion: the signal this sends is what excluded_article_ids actually
 * reads on the reader's next feed request. */
export async function undoNotInterested(
  auth: AuthContext,
  params: { articleId: number; surface: string },
): Promise<boolean> {
  const { error } = await authedClient(auth).DELETE("/v1/not-interested/{article_id}", {
    params: {
      path: { article_id: params.articleId },
      query: { surface: params.surface },
    },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}

export interface RedeemResult {
  ok: boolean;
  message?: string;
}

export async function redeemInvite(auth: AuthContext, code: string): Promise<RedeemResult> {
  const { error } = await authedClient(auth).POST("/v1/invites/redeem", {
    body: { code },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  if (!error) return { ok: true };
  // The standard error envelope ({error: {code, message}}) is not part of
  // FastAPI's declared OpenAPI response shape - it comes from exception
  // handlers, which aren't schema-visible - so this reads it defensively.
  const body = error as { error?: { message?: string } };
  return { ok: false, message: body.error?.message ?? "That code did not work." };
}

// --- admin console --------------------------------------------------------

export async function getSourceHealth(auth: AuthContext): Promise<SourceHealth[]> {
  const { data } = await authedClient(auth).GET("/v1/admin/sources", {
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? [];
}

export async function setSourceRole(
  auth: AuthContext,
  sourceId: number,
  role: string | null,
): Promise<boolean> {
  const { error } = await authedClient(auth).PUT("/v1/admin/sources/{source_id}/role", {
    params: { path: { source_id: sourceId } },
    body: { role },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}

export async function getIngestRuns(auth: AuthContext): Promise<IngestRunSummary[]> {
  const { data } = await authedClient(auth).GET("/v1/admin/ingest-runs", {
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? [];
}

export async function getRemovedArticles(auth: AuthContext): Promise<Article[]> {
  const { data } = await authedClient(auth).GET("/v1/admin/articles/removed", {
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? [];
}

export async function takedownArticle(
  auth: AuthContext,
  articleId: number,
  reason: string,
): Promise<boolean> {
  const { error } = await authedClient(auth).POST("/v1/admin/articles/{article_id}/takedown", {
    params: { path: { article_id: articleId } },
    body: { reason },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}

export async function restoreArticle(auth: AuthContext, articleId: number): Promise<boolean> {
  const { error } = await authedClient(auth).POST("/v1/admin/articles/{article_id}/restore", {
    params: { path: { article_id: articleId } },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}

export async function getAdminUsers(auth: AuthContext): Promise<AdminUser[]> {
  const { data } = await authedClient(auth).GET("/v1/admin/users", {
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? [];
}

export async function setUserRole(
  auth: AuthContext,
  userId: string,
  role: string,
): Promise<boolean> {
  const { error } = await authedClient(auth).POST("/v1/admin/users/{user_id}/role", {
    params: { path: { user_id: userId } },
    body: { role },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}

export async function getAnalyticsOverview(auth: AuthContext): Promise<AnalyticsOverview | null> {
  const { data } = await authedClient(auth).GET("/v1/admin/analytics/overview", {
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? null;
}

export async function getAuditLog(auth: AuthContext): Promise<AuditLogEntry[]> {
  const { data } = await authedClient(auth).GET("/v1/admin/audit-log", {
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? [];
}

export async function getInvites(auth: AuthContext): Promise<Invite[]> {
  const { data } = await authedClient(auth).GET("/v1/admin/invites", {
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? [];
}

export async function createInvite(
  auth: AuthContext,
  params: { note?: string; maxUses: number },
): Promise<Invite | null> {
  const { data } = await authedClient(auth).POST("/v1/admin/invites", {
    body: { note: params.note || null, max_uses: params.maxUses },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? null;
}

export async function submitFeedback(
  auth: AuthContext,
  params: { message: string; locale: string; path?: string },
): Promise<boolean> {
  const { error } = await authedClient(auth).POST("/v1/feedback", {
    body: { message: params.message, locale: params.locale, path: params.path || null },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}

export async function getAdminFeedback(auth: AuthContext): Promise<FeedbackEntry[]> {
  const { data } = await authedClient(auth).GET("/v1/admin/feedback", {
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? [];
}

export async function getDailyActiveUsers(auth: AuthContext): Promise<ActiveUsersBucket[]> {
  const { data } = await authedClient(auth).GET("/v1/admin/analytics/dau", {
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? [];
}

export async function getWeeklyActiveUsers(auth: AuthContext): Promise<ActiveUsersBucket[]> {
  const { data } = await authedClient(auth).GET("/v1/admin/analytics/wau", {
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? [];
}

export async function getRetentionCohorts(auth: AuthContext): Promise<RetentionCohort[]> {
  const { data } = await authedClient(auth).GET("/v1/admin/analytics/retention", {
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? [];
}

export async function getUserActivity(auth: AuthContext, userId: string): Promise<ActivityEntry[]> {
  const { data } = await authedClient(auth).GET("/v1/admin/users/{user_id}/activity", {
    params: { path: { user_id: userId } },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? [];
}

/** `null` when it could not be read: "nothing to review" must never be shown
 * for a queue nobody has seen. */
export async function getWaitingComments(
  auth: AuthContext,
  cursor?: string,
): Promise<WaitingCommentPage | null> {
  try {
    const { data } = await authedClient(auth).GET("/v1/admin/comments", {
      params: { query: { cursor } },
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    return data ?? null;
  } catch {
    return null;
  }
}

export async function decideComment(
  auth: AuthContext,
  commentId: number,
  decision: CommentDecision,
  reason: RemovalReason | null,
): Promise<boolean> {
  const { error } = await authedClient(auth).POST("/v1/admin/comments/{comment_id}/decision", {
    params: { path: { comment_id: commentId } },
    body: { decision, reason },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}

export async function getBlockedAuthors(auth: AuthContext): Promise<BlockedAuthor[] | null> {
  try {
    const { data } = await authedClient(auth).GET("/v1/admin/comment-authors/blocked", {
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
    return data ?? null;
  } catch {
    return null;
  }
}

export async function unblockAuthor(auth: AuthContext, authorId: string): Promise<boolean> {
  const { error } = await authedClient(auth).DELETE("/v1/admin/comment-authors/{author_id}/block", {
    params: { path: { author_id: authorId } },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}

export async function getFeatureFlags(auth: AuthContext): Promise<FeatureFlag[]> {
  const { data } = await authedClient(auth).GET("/v1/admin/feature-flags", {
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? [];
}

export async function createFeatureFlag(
  auth: AuthContext,
  params: { key: string; description: string; enabled: boolean },
): Promise<boolean> {
  const { error } = await authedClient(auth).POST("/v1/admin/feature-flags", {
    body: { key: params.key, description: params.description, enabled: params.enabled },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}

export async function setFeatureFlag(
  auth: AuthContext,
  key: string,
  enabled: boolean,
): Promise<boolean> {
  const { error } = await authedClient(auth).PUT("/v1/admin/feature-flags/{key}", {
    params: { path: { key } },
    body: { enabled },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}

export async function getAdminTopics(
  auth: AuthContext,
  params: { language: string; query?: string },
): Promise<AdminTopic[]> {
  const { data } = await authedClient(auth).GET("/v1/admin/topics", {
    params: { query: { language: params.language, q: params.query || undefined } },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? [];
}

export async function getArticleTopics(
  auth: AuthContext,
  articleId: number,
  language: string,
): Promise<ArticleTopic[]> {
  const { data } = await authedClient(auth).GET("/v1/admin/articles/{article_id}/topics", {
    params: { path: { article_id: articleId }, query: { language } },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return data ?? [];
}

export async function setArticleTopics(
  auth: AuthContext,
  articleId: number,
  params: { topicIds: string[]; primaryTopicId: string },
): Promise<boolean> {
  const { error } = await authedClient(auth).PUT("/v1/admin/articles/{article_id}/topics", {
    params: { path: { article_id: articleId } },
    body: { topic_ids: params.topicIds, primary_topic_id: params.primaryTopicId },
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  return !error;
}
