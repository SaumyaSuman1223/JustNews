"use client";

import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from "react";

import {
  REPORT_REASONS,
  type CommentPage,
  type CommentView,
  type OwnComment,
  type Outcome,
  type ReportReason,
} from "@/lib/comments";
import { languageName, t, tPlural, type LocaleCode, type MessageKey } from "@/lib/i18n";

export function failureKey(outcome: { status: number; limit?: string }): MessageKey {
  if (outcome.status === 401) return "comments.error.signedOut";
  if (outcome.status === 403) return "comments.error.notAllowed";
  if (outcome.status === 404) return "comments.error.gone";
  if (outcome.status === 422) return "comments.error.body";
  if (outcome.status === 429) {
    if (outcome.limit === "day") return "comments.error.day";
    return outcome.limit === "interval" ? "comments.error.interval" : "error.rateLimited";
  }
  return "comments.error.generic";
}

/** Adds what is not there yet; the API can repeat one that moved pages. */
export function merge<T extends CommentView>(current: T[], added: T[]): T[] {
  const seen = new Set(current.map((comment) => comment.id));
  return [...current, ...added.filter((comment) => !seen.has(comment.id))];
}

const TONES = 7;

/** A coloured initial: readers choose a name here, never a picture. */
export function Avatar({ name }: { name: string | null }) {
  if (!name) return <span className="avatar" aria-hidden="true" />;
  let hash = 0;
  for (const letter of name) hash = (hash * 31 + (letter.codePointAt(0) ?? 0)) % 9973;
  return (
    <span className={`avatar avatar--${hash % TONES}`} aria-hidden="true">
      {Array.from(name)[0]?.toLocaleUpperCase()}
    </span>
  );
}

export interface MenuItem {
  key: string;
  label: string;
  /** Set on a choice, such as the order of the list. */
  current?: boolean;
  onSelect: () => void;
}

/** A button that opens a short list of buttons. A disclosure, like a card's
 * "More options": Tab moves through it, and so do the arrow keys. */
export function Menu({
  className,
  label,
  trigger,
  items,
}: {
  className: string;
  label: string;
  trigger: ReactNode;
  items: () => MenuItem[];
}) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    list.current?.querySelector("button")?.focus();
    function onPointer(event: PointerEvent) {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    }
    document.addEventListener("pointerdown", onPointer);
    return () => document.removeEventListener("pointerdown", onPointer);
  }, [open]);

  function onKeyDown(event: KeyboardEvent) {
    if (!open) return;
    if (event.key === "Escape") {
      // Prevented, or the panel around it would close as well.
      event.preventDefault();
      setOpen(false);
      button.current?.focus();
    }
    if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
    event.preventDefault();
    const buttons = Array.from(list.current?.querySelectorAll("button") ?? []);
    const at = buttons.indexOf(document.activeElement as HTMLButtonElement);
    const step = event.key === "ArrowDown" ? 1 : -1;
    buttons[(at + step + buttons.length) % buttons.length]?.focus();
  }

  return (
    <div className={`comment-menu ${className}`} ref={root} onKeyDown={onKeyDown}>
      <button
        type="button"
        ref={button}
        className="comment-menu__button"
        aria-label={label}
        title={label}
        aria-expanded={open}
        aria-controls={id}
        onClick={() => setOpen(!open)}
      >
        {trigger}
      </button>
      {open && (
        <div className="comment-menu__list" id={id} ref={list}>
          {items().map((item) => (
            <button
              key={item.key}
              type="button"
              aria-pressed={item.current}
              onClick={() => {
                setOpen(false);
                button.current?.focus();
                item.onSelect();
              }}
            >
              {item.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

/** The shape of comments that are on their way. */
export function CommentSkeleton({ locale, rows }: { locale: LocaleCode; rows: number }) {
  return (
    <div className="comment-skeleton" role="status">
      <span className="visually-hidden">{t(locale, "comments.loading")}</span>
      {Array.from({ length: rows }, (_, row) => (
        <div className="comment-skeleton__row" key={row} aria-hidden="true">
          <span className="avatar" />
          <span />
          <span />
        </div>
      ))}
    </div>
  );
}

/** Comments left out by language, and where the next of them starts. */
export interface OtherLanguage {
  language: string;
  count: number;
  cursor?: string | null;
}

/** What is still left out once a page in one of the languages is shown. */
export function afterShowing(
  others: OtherLanguage[],
  shown: OtherLanguage,
  page: CommentPage,
): OtherLanguage[] {
  if (!page.next_cursor) return others.filter((entry) => entry.language !== shown.language);
  return others.map((entry) =>
    entry.language === shown.language
      ? {
          ...entry,
          count: Math.max(1, entry.count - page.items.length),
          cursor: page.next_cursor,
        }
      : entry,
  );
}

/** Comments in languages the reader did not ask for: said, not shown. */
export function OtherLanguages({
  locale,
  others,
  disabled,
  onShow,
}: {
  locale: LocaleCode;
  others: OtherLanguage[];
  disabled: boolean;
  onShow: (entry: OtherLanguage) => void;
}) {
  if (others.length === 0) return null;
  return (
    <p className="comments__others">
      {others.map((entry) => (
        <button
          key={entry.language}
          type="button"
          className="comment__toggle"
          disabled={disabled}
          onClick={() => onShow(entry)}
        >
          {tPlural(locale, "comments.inLanguage", entry.count, {
            language: languageName(entry.language, locale),
          })}
        </button>
      ))}
    </p>
  );
}

export function ReportForm({
  locale,
  busy,
  onSend,
  onCancel,
}: {
  locale: LocaleCode;
  busy: boolean;
  onSend: (reason: ReportReason) => Promise<void>;
  onCancel: () => void;
}) {
  const [reason, setReason] = useState<ReportReason>("spam");
  return (
    <form
      className="comment__ask"
      onSubmit={(event) => {
        event.preventDefault();
        void onSend(reason);
      }}
    >
      <fieldset>
        <legend>{t(locale, "comments.reportWhy")}</legend>
        {REPORT_REASONS.map((option, index) => (
          <label key={option}>
            <input
              type="radio"
              name="reason"
              value={option}
              checked={reason === option}
              autoFocus={index === 0}
              onChange={() => setReason(option)}
            />
            {t(locale, `comments.reason.${option}`)}
          </label>
        ))}
      </fieldset>
      <div className="comment-form__buttons">
        <button type="button" className="comment-form__cancel" onClick={onCancel}>
          {t(locale, "comments.cancel")}
        </button>
        <button type="submit" className="button button--primary" disabled={busy}>
          {t(locale, "comments.reportSend")}
        </button>
      </div>
    </form>
  );
}

/** A comment on its way to the server, already shown to its writer. */
export interface Outgoing {
  key: number;
  body: string;
  articleId: number;
  replyToId: number | null;
  replyToName: string | null;
  /** Null while it is being sent. */
  failure: MessageKey | null;
}

const RETRY_AFTER_MS = 5_000;
const RETRIES = 3;
let nextKey = 0;

/**
 * Comments that show before the server has them. One that fails stays, with
 * its text and the reason, until its writer sends it again or lets it go.
 */
export function useOutgoing(
  post: (entry: Outgoing) => Promise<Outcome<OwnComment>>,
  onPosted: (comment: OwnComment) => void,
) {
  const [outgoing, setOutgoing] = useState<Outgoing[]>([]);

  async function attempt(entry: Outgoing) {
    setOutgoing((current) => [
      { ...entry, failure: null },
      ...current.filter((other) => other.key !== entry.key),
    ]);
    let outcome = await post(entry);
    // Two in quick succession: the second waits its turn, not its writer.
    for (let tries = 0; tries < RETRIES && !outcome.ok && outcome.limit === "interval"; tries++) {
      await new Promise((resolve) => setTimeout(resolve, RETRY_AFTER_MS));
      outcome = await post(entry);
    }
    if (outcome.ok) {
      onPosted(outcome.data);
      discard(entry.key);
      return;
    }
    const failure = failureKey(outcome);
    setOutgoing((current) =>
      current.map((other) => (other.key === entry.key ? { ...other, failure } : other)),
    );
  }

  function discard(key: number) {
    setOutgoing((current) => current.filter((entry) => entry.key !== key));
  }

  return {
    outgoing,
    send: (entry: Omit<Outgoing, "key" | "failure">) =>
      void attempt({ ...entry, key: nextKey++, failure: null }),
    retry: (entry: Outgoing) => void attempt(entry),
    discard,
  };
}

export function OutgoingComment({
  locale,
  name,
  entry,
  onRetry,
  onDiscard,
}: {
  locale: LocaleCode;
  name: string | null;
  entry: Outgoing;
  onRetry: () => void;
  onDiscard: () => void;
}) {
  return (
    <li className="comment comment--new" data-sending={entry.failure ? undefined : ""}>
      <Avatar name={name} />
      <div className="comment__main">
        <p className="comment__meta">
          <bdi className="comment__author">{name}</bdi>
          {!entry.failure && <span>{t(locale, "comments.posting")}</span>}
        </p>
        {entry.replyToName && (
          <p className="comment__answering">
            {t(locale, "comments.replyTo", { name: entry.replyToName })}
          </p>
        )}
        <p className="comment__body" dir="auto">
          {entry.body}
        </p>
        {entry.failure && (
          <div className="comment__failed" role="alert">
            <p className="form-error">{t(locale, entry.failure)}</p>
            <button type="button" className="comment__toggle" onClick={onRetry}>
              {t(locale, "discover.retry")}
            </button>
            <button type="button" className="comment-form__cancel" onClick={onDiscard}>
              {t(locale, "comments.discard")}
            </button>
          </div>
        )}
      </div>
    </li>
  );
}
