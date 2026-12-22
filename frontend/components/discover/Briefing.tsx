import Link from "next/link";

import { PublisherImage } from "@/components/PublisherImage";
import type { BriefingStory } from "@/lib/api";
import {
  languageList,
  languageName,
  languageTag,
  regionName,
  t,
  type LocaleCode,
} from "@/lib/i18n";

/** Beside the first story, and beside each of the others. */
const LEAD_VOICES = 4;
const VOICES = 2;

/**
 * The briefing: the few stories the most newsrooms are reporting, each set
 * beside how other outlets - in every language the reader reads - put the
 * same event (ADR 0018). It ends, and says so.
 *
 * The story's own headline leads to its page on JustNews; every other
 * headline goes straight to the outlet that wrote it.
 */
export function Briefing({ locale, stories }: { locale: LocaleCode; stories: BriefingStory[] }) {
  return (
    <section className="briefing" aria-labelledby="briefing-title">
      <header className="briefing__head">
        <h2 id="briefing-title" className="briefing__title">
          {t(locale, "briefing.title")}
        </h2>
        <p className="briefing__note">{t(locale, "briefing.note", { count: stories.length })}</p>
      </header>
      <ol className="briefing__stories">
        {stories.map((story, index) => (
          <Story key={story.article.id} locale={locale} story={story} lead={index === 0} />
        ))}
      </ol>
      <p className="briefing__done">
        <strong>{t(locale, "briefing.done")}</strong> {t(locale, "briefing.more")}
      </p>
    </section>
  );
}

function Story({
  locale,
  story,
  lead,
}: {
  locale: LocaleCode;
  story: BriefingStory;
  lead: boolean;
}) {
  const { article } = story;
  const voices = story.headlines.slice(0, lead ? LEAD_VOICES : VOICES);
  // Told once in the reader's languages: say where else it is being told.
  const elsewhere = story.coverage
    .map((entry) => entry.language)
    .filter((code) => code !== article.language);
  const illustrated = lead && article.image_url;
  return (
    <li className={lead ? "brief brief--lead" : "brief"}>
      <article className="brief__told">
        <div className="brief__text">
          <h3 className="brief__title" lang={languageTag(article.language)}>
            <Link href={`/${locale}/story/${article.story_cluster_id}`}>{article.title}</Link>
          </h3>
          {lead && article.snippet && (
            <p className="brief__snippet" lang={languageTag(article.language)}>
              {article.snippet}
            </p>
          )}
          <p className="brief__source">
            {article.source_name}
            {article.language !== locale && <Language code={article.language} locale={locale} />}
          </p>
          <p className="brief__reach">
            <span className="visually-hidden">{t(locale, "across.outlets")} </span>
            {story.coverage.map((entry, index) => (
              <span key={entry.language}>
                {index > 0 && <span aria-hidden="true"> · </span>}
                {languageName(entry.language, locale, { capitalize: true })}{" "}
                <b>{entry.source_count.toLocaleString(locale)}</b>
              </span>
            ))}
          </p>
        </div>
        {illustrated && (
          <div className="brief__media">
            <PublisherImage
              src={illustrated}
              alt=""
              fill
              priority
              sizes="(max-width: 48rem) 100vw, 30rem"
            />
          </div>
        )}
      </article>
      {voices.length === 0 && elsewhere.length > 0 && (
        <p className="brief__elsewhere">
          {t(locale, "briefing.elsewhere", { languages: languageList(elsewhere, locale) })}
        </p>
      )}
      {voices.length > 0 && (
        <div className="brief__voices">
          <h4 className={lead ? "brief__voices-title" : "visually-hidden"}>
            {t(locale, "briefing.others")}
          </h4>
          <ul>
            {voices.map((voice) => (
              <li key={voice.article_id} className="voice">
                <a className="voice__title" href={voice.url} lang={languageTag(voice.language)}>
                  {voice.title}
                </a>
                <span className="voice__source">
                  {voice.source_name}
                  {voice.country && `, ${regionName(voice.country, locale)}`}
                  {voice.language !== locale && <Language code={voice.language} locale={locale} />}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </li>
  );
}

/** Named wherever a headline is not in the language of the page. */
function Language({ code, locale }: { code: string; locale: LocaleCode }) {
  return (
    <>
      <span aria-hidden="true"> · </span>
      <span className="voice__language">{languageName(code, locale, { capitalize: true })}</span>
    </>
  );
}
