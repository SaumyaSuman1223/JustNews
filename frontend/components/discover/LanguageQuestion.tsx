"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";

import { languageName, locales, t, type LocaleCode } from "@/lib/i18n";

/**
 * Asked once, on a first visit: which languages the reader reads. The
 * product sets one event's headlines side by side across languages, and a
 * reader left on one language never sees it. Answered by the browser's own
 * languages until they say otherwise, and changed later from "Read in".
 */
export function LanguageQuestion({
  locale,
  suggested,
}: {
  locale: LocaleCode;
  suggested: LocaleCode[];
}) {
  const router = useRouter();
  const [choice, setChoice] = useState<LocaleCode[]>(suggested);
  const [state, setState] = useState<"idle" | "saving" | "failed" | "done">("idle");

  async function save(languages: LocaleCode[]) {
    setState("saving");
    const response = await fetch("/api/reading-languages", {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ languages }),
    }).catch(() => null);
    if (!response?.ok) {
      setState("failed");
      return;
    }
    setState("done");
    // Where the answer can be changed, and somewhere for focus to go now
    // that the question is leaving the page.
    document.querySelector<HTMLElement>(".read-in__trigger")?.focus({ preventScroll: true });
    router.refresh();
  }

  function toggle(code: LocaleCode) {
    setChoice((current) =>
      current.includes(code) ? current.filter((item) => item !== code) : [...current, code],
    );
  }

  if (state === "done") return null;
  return (
    <section className="ask" aria-labelledby="ask-title">
      <div className="ask__text">
        <h2 id="ask-title" className="ask__title">
          {t(locale, "ask.title")}
        </h2>
        <p className="ask__body">{t(locale, "ask.body")}</p>
      </div>
      <div className="ask__choices" role="group" aria-labelledby="ask-title">
        {locales.map((option) => (
          <button
            key={option.code}
            type="button"
            className="ask__choice"
            lang={option.htmlLang}
            aria-pressed={choice.includes(option.code)}
            onClick={() => toggle(option.code)}
          >
            {option.label}
          </button>
        ))}
      </div>
      <div className="ask__actions">
        <button
          type="button"
          className="button button--primary"
          disabled={choice.length === 0 || state === "saving"}
          onClick={() => save(choice)}
        >
          {t(locale, state === "saving" ? "readIn.saving" : "ask.save")}
        </button>
        <button
          type="button"
          className="rail-link-button"
          disabled={state === "saving"}
          onClick={() => save([locale])}
        >
          {t(locale, "ask.skip", { language: languageName(locale, locale) })}
        </button>
      </div>
      {state === "failed" && (
        <p className="form-error" role="alert">
          {t(locale, "readIn.failed")}
        </p>
      )}
    </section>
  );
}
