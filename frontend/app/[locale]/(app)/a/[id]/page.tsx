import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import { Suspense } from "react";

import { ArticleActions } from "@/components/ArticleActions";
import { Comments } from "@/components/comments/Comments";
import { CoverageChips } from "@/components/CoverageChips";
import { FollowSourceButton } from "@/components/FollowSourceButton";
import { PublisherImage } from "@/components/PublisherImage";
import { StoryCoverage, type CoverageColumn } from "@/components/discover/StoryCoverage";
import { StoryGrid } from "@/components/discover/StoryGrid";
import {
  getArticle,
  getArticleTopicLinks,
  getArticles,
  getFollowedSources,
  getSaves,
  getStory,
  type Article,
} from "@/lib/api";
import { curatedTopicLabel } from "@/lib/curatedTopics";
import { discoverReader } from "@/lib/discover";
import { viewHref } from "@/lib/discoverView";
import {
  formatRelativeTime,
  getLocale,
  isLocaleCode,
  locales,
  t,
  tPlural,
  languageName,
  type LocaleCode,
} from "@/lib/i18n";
import { getSession } from "@/lib/session";

interface RouteParams {
  locale: string;
  id: string;
}

async function loadArticle(id: string) {
  const articleId = Number(id);
  if (!Number.isInteger(articleId)) return null;
  const result = await getArticle(articleId);
  return result.data;
}

export async function generateMetadata({
  params,
}: {
  params: Promise<RouteParams>;
}): Promise<Metadata> {
  const { id, locale } = await params;
  const article = await loadArticle(id);
  if (!article) {
    return { title: t(isLocaleCode(locale) ? locale : "en", "article.notFound") };
  }
  return {
    title: article.title,
    description: article.snippet ?? undefined,
    alternates: { canonical: `/${(await params).locale}/a/${article.id}` },
    // The publisher's own photo, used as-is - it isn't ours to alter. Falls
    // through to the generated default (opengraph-image.tsx) when an
    // article has none.
    ...(article.image_url && { openGraph: { images: [{ url: article.image_url }] } }),
  };
}

export default async function ArticleDetailPage({ params }: { params: Promise<RouteParams> }) {
  const { locale, id } = await params;
  if (!isLocaleCode(locale)) notFound();
  const active = getLocale(locale);

  // Together: none of these waits for another. The rest of the page streams
  // in below the article, so the reader is reading while it is fetched.
  const [article, session, topics] = await Promise.all([
    loadArticle(id),
    getSession(),
    Number.isInteger(Number(id)) ? getArticleTopicLinks(Number(id), active.code) : null,
  ]);
  if (!article) notFound();
  const filedUnder = (topics?.data ?? []).map((topic) => ({
    ...topic,
    label: curatedTopicLabel(topic.id, topic.label, active.code),
  }));
  const primaryTopic = filedUnder.find((topic) => topic.is_primary) ?? filedUnder[0] ?? null;

  // Same rule as the card: name the language, do not print its code.
  const foreign =
    article.language === active.code
      ? null
      : (locales.find((option) => option.code === article.language) ?? {
          label: article.language,
          htmlLang: article.language,
        });

  const jsonLd = {
    "@context": "https://schema.org",
    "@type": "NewsArticle",
    headline: article.title,
    description: article.snippet ?? undefined,
    image: article.image_url ?? undefined,
    datePublished: article.published_at,
    inLanguage: article.language,
    publisher: { "@type": "Organization", name: article.source_name },
    mainEntityOfPage: article.url,
  };

  return (
    <>
      <script
        type="application/ld+json"
        dangerouslySetInnerHTML={{ __html: JSON.stringify(jsonLd) }}
      />

      <article className="article-header">
        <p className="card__meta">
          <Link
            className="card__source"
            href={`/${active.code}/source/${encodeURIComponent(article.source_slug)}`}
          >
            {article.source_name}
          </Link>
          <time dateTime={article.published_at}>
            {formatRelativeTime(article.published_at, active.code)}
          </time>
          {foreign && (
            <span className="badge" lang={foreign.htmlLang}>
              {foreign.label}
            </span>
          )}
        </p>
        <h1>{article.title}</h1>

        {article.image_url && (
          <PublisherImage
            className="article-media"
            src={article.image_url}
            alt=""
            width={1200}
            sizes="(max-width: 48rem) 100vw, 44rem"
            height={675}
            priority
          />
        )}

        {article.snippet && <p className="article-snippet">{article.snippet}</p>}

        {filedUnder.length > 0 && (
          <p className="article-topics">
            <span className="article-topics__label">{t(active.code, "article.filedUnder")}</span>
            {filedUnder.map((topic) => (
              <Link
                key={topic.id}
                className="topic-chip"
                href={viewHref(active.code, { kind: "topic", topicId: topic.id })}
              >
                {topic.label}
              </Link>
            ))}
          </p>
        )}

        <div className="outbound-cta">
          <a
            className="button button--primary"
            href={article.url}
            target="_blank"
            rel="noopener noreferrer nofollow"
          >
            {t(active.code, "article.readFull", { source: article.source_name })}
          </a>
        </div>

        {/* Its room is kept, so nothing moves when it arrives. */}
        {session && (
          <div className="card__actions article-actions">
            <Suspense fallback={null}>
              <Actions article={article} locale={active.code} />
            </Suspense>
          </div>
        )}
      </article>

      {/* One boundary around both: comments that arrived first would be pushed
          down by the coverage above them. */}
      <Suspense fallback={<Waiting />}>
        <Coverage article={article} locale={active.code} />
        <ArticleComments article={article} locale={active.code} />
      </Suspense>

      <Suspense fallback={null}>
        <ReadNext article={article} topic={primaryTopic} locale={active.code} />
      </Suspense>

      <p className="form-note">
        <Link href={`/${active.code}`}>{t(active.code, "article.backToFront")}</Link>
      </p>
    </>
  );
}

function Waiting() {
  return (
    <div className="article-waiting" id="comments" aria-hidden="true">
      <span className="skeleton" />
      <span className="skeleton" />
      <span className="skeleton" />
    </div>
  );
}

/** Save, share and follow, with what the reader has already done. */
async function Actions({ article, locale }: { article: Article; locale: LocaleCode }) {
  const { auth } = await discoverReader(locale);
  if (!auth) return null;
  // Checked against the most recent saves only - good enough for the common
  // case, and consistent with how every other page in this app checks it.
  // Not knowing is not a reason to lose the page.
  const [saved, following] = await Promise.all([
    getSaves(auth)
      .then((page) => page.data.items.some((item) => item.article.id === article.id))
      .catch(() => false),
    getFollowedSources(auth)
      .then((rows) => rows.some((row) => row.source_id === article.source_id))
      .catch(() => false),
  ]);
  return (
    <>
      <ArticleActions
        articleId={article.id}
        locale={locale}
        surface="feed"
        saved={saved}
        revalidatePath={`/${locale}/a/${article.id}`}
      />
      <FollowSourceButton
        sourceId={article.source_id}
        sourceName={article.source_name}
        locale={locale}
        following={following}
        revalidatePath={`/${locale}/a/${article.id}`}
      />
    </>
  );
}

/** The story's other reports, when there are any. */
async function loadRelated(article: Article, locale: LocaleCode) {
  if (article.story_cluster_id === null) return { story: null, related: [] };
  const story = (await getStory(article.story_cluster_id, locale)).data;
  return { story, related: story?.articles.filter((item) => item.id !== article.id) ?? [] };
}

/** The reader's languages, plus the one this article is in - they are
 * already reading it, so it is a language they asked for. */
async function languagesFor(article: Article, locale: LocaleCode): Promise<string> {
  const { languages } = await discoverReader(locale);
  return [...new Set([...languages.split(","), article.language])].join(",");
}

async function ArticleComments({ article, locale }: { article: Article; locale: LocaleCode }) {
  const [languages, { auth }] = await Promise.all([
    languagesFor(article, locale),
    discoverReader(locale),
  ]);
  return (
    <Comments
      locale={locale}
      target={{ kind: "article", id: article.id }}
      postTo={article.id}
      languages={languages}
      path={`/${locale}/a/${article.id}`}
      auth={auth}
    />
  );
}

async function Coverage({ article, locale }: { article: Article; locale: LocaleCode }) {
  const { story, related } = await loadRelated(article, locale);
  const relatedLanguages = [
    ...new Set([
      ...related.filter((item) => item.language === locale).map((item) => item.language),
      ...related.map((item) => item.language),
    ]),
  ];
  const relatedColumns: CoverageColumn[] = relatedLanguages.map((language) => {
    const known = locales.find((option) => option.code === language);
    return {
      language,
      label: languageName(language, locale, { capitalize: true }),
      htmlLang: known?.htmlLang ?? language,
      articles: related.filter((item) => item.language === language),
    };
  });
  // Only languages other than the one being read: telling someone the article
  // in front of them is available in the language it is written in is noise.
  const otherLanguages =
    story?.coverage.filter((entry) => entry.language !== article.language) ?? [];

  return (
    <>
      {otherLanguages.length > 0 && (
        <section className="callout" aria-labelledby="other-languages-heading">
          {/* The moment a reader notices this product does something unusual:
              the same event, being reported right now in a language they may
              not have thought to look in. */}
          <h2 id="other-languages-heading" className="coverage-group__heading">
            {tPlural(locale, "article.otherLanguages", otherLanguages.length)}
          </h2>
          <CoverageChips
            coverage={otherLanguages}
            locale={locale}
            linkTo={(language) =>
              `/${locale}/story/${article.story_cluster_id}#coverage-${language}`
            }
          />
        </section>
      )}

      {related.length > 0 && (
        <section className="read-next" aria-labelledby="related-heading">
          <h2 id="related-heading" className="home-tier">
            {tPlural(locale, "article.otherSources", related.length)} ·{" "}
            <Link href={`/${locale}/story/${article.story_cluster_id}`}>
              {t(locale, "article.seeFullCoverage")}
            </Link>
          </h2>
          {/* The other reports on this story, by language, each naming its
              outlet and opening at the publisher - not cards that each said
              "7 sources" and led back to the story. */}
          <StoryCoverage locale={locale} columns={relatedColumns} headingLevel={3} />
        </section>
      )}
    </>
  );
}

/**
 * This page is where search and shared links land, and it used to end at the
 * outbound button (fifth pass F4). What to read next comes from facts about
 * this article - its own topic, its own publisher - in the reader's
 * languages, never repeating the article itself or the story's other reports
 * already listed above.
 */
async function ReadNext({
  article,
  topic,
  locale,
}: {
  article: Article;
  topic: { id: string; label: string } | null;
  locale: LocaleCode;
}) {
  const languages = await languagesFor(article, locale);
  const [reader, { related }, inTopic, fromSource] = await Promise.all([
    discoverReader(locale),
    loadRelated(article, locale),
    topic ? getArticles({ languages, topic: topic.id, pageSize: 12 }) : null,
    getArticles({ languages, source: article.source_id, pageSize: 8 }),
  ]);
  const shown = new Set([article.id, ...related.map((item) => item.id)]);
  const moreInTopic = (inTopic?.data.items ?? [])
    .filter(
      (item) =>
        !shown.has(item.id) &&
        (article.story_cluster_id === null || item.story_cluster_id !== article.story_cluster_id),
    )
    .slice(0, 3);
  moreInTopic.forEach((item) => shown.add(item.id));
  const moreFromSource = fromSource.data.items.filter((item) => !shown.has(item.id)).slice(0, 3);
  const signedIn = reader.auth !== null;
  // Saving from these cards needs beta access, as on Discover.
  const canPersonalise = signedIn && reader.hasBetaAccess;

  return (
    <>
      {topic && moreInTopic.length > 0 && (
        <section className="read-next" aria-labelledby="more-in-topic">
          <h2 id="more-in-topic" className="home-tier">
            <Link href={viewHref(locale, { kind: "topic", topicId: topic.id })}>
              {t(locale, "article.moreIn", { topic: topic.label })}
            </Link>
          </h2>
          <StoryGrid
            articles={moreInTopic}
            locale={locale}
            surface="topic"
            signedIn={signedIn}
            canPersonalise={canPersonalise}
            lead={false}
            features={false}
          />
        </section>
      )}

      {moreFromSource.length > 0 && (
        <section className="read-next" aria-labelledby="more-from-source">
          <h2 id="more-from-source" className="home-tier">
            <Link href={`/${locale}/source/${encodeURIComponent(article.source_slug)}`}>
              {t(locale, "article.moreFrom", { source: article.source_name })}
            </Link>
          </h2>
          <StoryGrid
            articles={moreFromSource}
            locale={locale}
            surface="topic"
            signedIn={signedIn}
            canPersonalise={canPersonalise}
            lead={false}
            features={false}
          />
        </section>
      )}
    </>
  );
}
