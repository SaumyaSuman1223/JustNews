import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";

import { CONTACT_EMAIL, CONTACT_NAME } from "@/lib/contact";
import { getLocale, isLocaleCode, t } from "@/lib/i18n";

export async function generateMetadata({
  params,
}: {
  params: Promise<{ locale: string }>;
}): Promise<Metadata> {
  const { locale } = await params;
  return { title: t(isLocaleCode(locale) ? locale : "en", "nav.privacy") };
}

/**
 * The policy text below is deliberately English-only, everywhere. Every
 * other string in this app goes through the i18n catalogue - this is the
 * one place that rule is knowingly not applied, because it is legal text,
 * not UI copy, and a wrong machine translation of "your rights" is a worse
 * failure than an honest English page with a translated notice saying so
 * (`privacy.englishOnly`, above the fold, in the visitor's own language).
 * Translating this for real is a legal-review task, not a `t()` call.
 */
export default async function PrivacyPage({ params }: { params: Promise<{ locale: string }> }) {
  const { locale } = await params;
  if (!isLocaleCode(locale)) notFound();
  const active = getLocale(locale);

  return (
    // .narrow is sized for forms (26rem) - a reading-width legal document
    // needs the measure body copy uses elsewhere, not a form's width.
    <article className="prose">
      {active.code !== "en" && (
        <p className="notice" role="note">
          {t(active.code, "privacy.englishOnly")}
        </p>
      )}

      <p className="notice" role="note">
        <strong>Draft, not legal advice.</strong> This describes what the system actually does
        today, written by the people who built it - it has not been reviewed by counsel and must be
        before this site is used by anyone outside a private beta.
      </p>

      <h1 style={{ fontFamily: "var(--font-display)" }}>Privacy Policy</h1>
      <p style={{ color: "var(--text-muted)" }}>Last updated: this is a working draft.</p>

      <h2>What we store about an article</h2>
      <p>
        Title, a summary of up to 300 characters, an image URL, the source name, the author if the
        publisher provides one, and a canonical link back to the original. Never the full article
        text - we always send you to the publisher to read it.
      </p>

      <h2>What we store about you</h2>
      <p>
        An account is identified by an id issued by our authentication provider (Supabase). We
        additionally store: the languages you choose for your feed, your role, whether and when you
        redeemed an invite during the private beta, articles you save, topics you follow, and a log
        of articles you open and headlines shown to you (which article, where on the page, whether
        it actually came on screen, when, and in which surface - For You, Top, a topic, Aquila,
        search). With each headline we record the chance the ranking had of putting it there, which
        is what lets us test a new way of ranking against the current one fairly. This log is what
        lets us measure whether the product works and what ranks Discover for you.
      </p>
      <p>
        Without an account, and only if you accept the choice below, the same log is kept against a
        browsing-session id instead of an account.
      </p>
      <p>
        If you comment, we store the public name you chose, the text and language of each comment,
        when you wrote and edited it, whether it is visible, waiting for review or removed, which
        comments you liked, and which you reported and why. Anyone can read your visible comments
        and the name beside them. Your email address and the name on your sign-in account are never
        shown.
      </p>
      <p>
        We do not store your email address outside our authentication provider, and we never put it
        in application logs - only an internal id.
      </p>

      <h2>Cookies and similar technology</h2>
      <p>
        A session cookie from our authentication provider keeps you signed in. It exists whether or
        not you accept the choice below - it is necessary for the service to work at all, not the
        kind of tracking that choice covers.
      </p>
      <p>
        A second cookie groups activity from one visit together, signed in or not, so we can tell a
        returning visitor from a brand new one without knowing who they are - this is what the
        banner on your first visit, or the toggle in Settings, actually controls. Until you accept
        it, this cookie is not set, and no page you view is logged against a session. Declining or
        withdrawing does not affect anything you do deliberately - saving an article, marking one
        not interesting, or anything else you choose to do - since that is your own instruction to
        us, not passive observation of you. Neither this nor the authentication cookie is used for
        advertising or shared with a third party for that purpose - we do not run advertising on
        this site.
      </p>
      <p>
        If you accept, and are not signed in, a third cookie keeps the ids of up to 30 articles you
        opened on this device, newest first, so Discover can put stories like them first without an
        account. It holds nothing else. The server reads it to rank the page you asked for and
        stores nothing from it, and declining or withdrawing deletes it.
      </p>

      <h2>How long we keep it</h2>
      <p>
        Article metadata is kept for 90 days after publication, then removed, unless a reader has
        saved the article or commented on it. Your comments stay until you delete them or your
        account; one we removed goes with its article. Your saves and follows persist until you
        remove them or delete your account. Interaction logs (impressions, clicks) persist for
        measurement and, in later stages, for improving what the feed shows you - deleting your
        account anonymises these rather than deleting them outright, described below.
      </p>

      <h2>Who can see it</h2>
      <p>
        Postgres row-level security restricts your saves, follows and history to your own account at
        the database layer, not only in application code. A small number of administrators can see
        aggregate, cross-account statistics (how many people read a story, click-through rates by
        surface) and can moderate individual articles; every administrative action is logged with
        who did it and when.
      </p>
      <p>
        Administrators can also read comments that are waiting for review or were removed, together
        with the reasons readers gave for reporting them, and decide what happens to them. We never
        tell the writer who reported a comment. The log of those decisions holds ids and never the
        text.
      </p>

      <h2>Your rights</h2>
      <p>
        Wherever you are, we treat the strictest applicable rule as the target - GDPR, UK GDPR, CCPA
        and India&rsquo;s DPDP all inform this. Concretely, from{" "}
        <Link href={`/${active.code}/settings`}>Settings</Link>, signed in, you can:
      </p>
      <ul>
        <li>
          <strong>Export</strong> everything described above, as a single file.
        </li>
        <li>
          <strong>Delete your account</strong>, which removes your saves, follows, likes, public
          name and profile permanently, and the text of every comment you wrote. Where other people
          replied, an empty &ldquo;Comment deleted&rdquo; stays in its place. It also anonymises
          your interaction history - it stops being linked to you, but is not deleted outright,
          since it also represents aggregate product measurement that does not belong to any one
          person once identity is removed.
        </li>
      </ul>
      <p>
        Deleting your account here does not delete your underlying sign-in account with our
        authentication provider - that is a separate step, currently manual, until this system
        integrates account deletion end to end.
      </p>

      <h2>Contact</h2>
      <p>
        Write to {CONTACT_NAME} at <a href={`mailto:${CONTACT_EMAIL}`}>{CONTACT_EMAIL}</a>, with or
        without an account. Google runs that mailbox, and we keep your message and our answer there.
        Signed in, you can also use Send feedback in the menu.
      </p>
    </article>
  );
}
