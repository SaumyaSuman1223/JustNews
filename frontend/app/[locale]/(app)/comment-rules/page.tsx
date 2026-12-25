import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { REMOVAL_REASONS } from "@/lib/comments";
import { CONTACT_EMAIL, CONTACT_NAME } from "@/lib/contact";
import { getLocale, isLocaleCode, t } from "@/lib/i18n";

export async function generateMetadata({
  params,
}: {
  params: Promise<{ locale: string }>;
}): Promise<Metadata> {
  const { locale } = await params;
  return { title: t(isLocaleCode(locale) ? locale : "en", "rules.heading") };
}

/**
 * What comments may say and what happens to one that breaks the rules (ADR
 * 0022). It describes `services/comments.py` as it works today, so a change
 * to what is held, or to the edit window, changes this page too. Linked from
 * the comment section only, so nobody is sent here while comments are off.
 */
export default async function CommentRulesPage({
  params,
}: {
  params: Promise<{ locale: string }>;
}) {
  const { locale } = await params;
  if (!isLocaleCode(locale)) notFound();
  const { code } = getLocale(locale);

  return (
    <article className="narrow how">
      <div className="page-header">
        <h1>{t(code, "rules.heading")}</h1>
        <p>{t(code, "rules.intro")}</p>
      </div>
      <section className="how__section">
        <h2>{t(code, "rules.welcome.title")}</h2>
        <p>{t(code, "rules.welcome.body")}</p>
      </section>
      <section className="how__section">
        <h2>{t(code, "rules.removed.title")}</h2>
        <ul>
          {REMOVAL_REASONS.map((reason) => (
            <li key={reason}>{t(code, `rules.removed.${reason}`)}</li>
          ))}
        </ul>
      </section>
      {(["review", "appeal", "yours"] as const).map((section) => (
        <section key={section} id={section} className="how__section">
          <h2>{t(code, `rules.${section}.title`)}</h2>
          <p>{t(code, `rules.${section}.body`)}</p>
        </section>
      ))}
      <section id="complaints" className="how__section">
        <h2>{t(code, "rules.complaints.title")}</h2>
        <p>{t(code, "rules.complaints.body")}</p>
        <p>
          {t(code, "rules.complaints.officer", { name: CONTACT_NAME })}
          <br />
          <a href={`mailto:${CONTACT_EMAIL}`}>{CONTACT_EMAIL}</a>
        </p>
      </section>
      <p className="how__more">
        <Link href={`/${code}/privacy`}>{t(code, "nav.privacy")}</Link>
        {" · "}
        <Link href={`/${code}/feedback`}>{t(code, "nav.feedback")}</Link>
      </p>
    </article>
  );
}
