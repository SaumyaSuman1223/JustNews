"use client";

import Link from "next/link";
import { useRef, useState } from "react";

import { CommentForm } from "@/components/comments/CommentForm";
import {
  callComments,
  REPORT_REASONS,
  type CommentPage,
  type CommentView,
  type OwnComment,
  type Outcome,
  type ReportReason,
} from "@/lib/comments";
import {
  formatRelativeTime,
  languageName,
  t,
  tPlural,
  type LocaleCode,
  type MessageKey,
} from "@/lib/i18n";

/** What every comment on the page shares. */
export interface CommentContext {
  locale: LocaleCode;
  /** The reader's languages, as the API takes them. */
  languages: string;
  /** Where to sign in, or null when they already have. */
  loginHref: string | null;
  canWrite: boolean;
  needsName: boolean;
  own: ReadonlyMap<number, OwnComment>;
  liked: ReadonlySet<number>;
  /** One that everyone could see is gone. */
  onDeleted: () => void;
  /** Posts a comment, choosing a name first if one is given. */
  post: (
    articleId: number,
    body: string,
    name: string | null,
    replyToId: number | null,
  ) => Promise<Outcome<OwnComment> & { failure?: MessageKey }>;
}

type Mode = "view" | "reply" | "edit" | "report" | "delete";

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

/** Adds what is not there yet; the API can repeat one that moved pages. */
export function merge(current: CommentView[], added: CommentView[]): CommentView[] {
  const seen = new Set(current.map((comment) => comment.id));
  return [...current, ...added.filter((comment) => !seen.has(comment.id))];
}

export function CommentItem({
  comment: initial,
  context,
  onReplied,
}: {
  comment: CommentView;
  context: CommentContext;
  /** Set on a reply: its thread adds the answer to it. */
  onReplied?: (reply: OwnComment) => void;
}) {
  const { locale } = context;
  const [comment, setComment] = useState(initial);
  const [own, setOwn] = useState(context.own.get(initial.id));
  const [liked, setLiked] = useState(context.liked.has(initial.id));
  // As of when it was shown; the API has the last word when it is used.
  const [editable] = useState(() => {
    const mine = context.own.get(initial.id);
    return mine !== undefined && Date.parse(mine.editable_until) > Date.now();
  });
  const [mode, setMode] = useState<Mode>("view");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<MessageKey | null>(null);
  const [failure, setFailure] = useState<MessageKey | null>(null);

  // A reader's own replies that nobody else can see are not in the thread's
  // count or its list, so they are added to both here.
  const hiddenReplies = [...context.own.values()]
    .filter((mine) => mine.thread_id === initial.id && mine.status !== "visible")
    .sort((a, b) => a.id - b.id);
  const [replies, setReplies] = useState<CommentView[] | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [nextReplies, setNextReplies] = useState<string | null>(null);
  const [others, setOthers] = useState<OtherLanguage[]>([]);
  const [open, setOpen] = useState(false);
  const [addedReplies, setAddedReplies] = useState(0);
  const replyCount = initial.reply_count + hiddenReplies.length + addedReplies;

  const trigger = useRef<HTMLButtonElement | null>(null);
  const line = useRef<HTMLParagraphElement>(null);
  const noticeLine = useRef<HTMLParagraphElement>(null);

  function start(next: Mode, button: HTMLButtonElement) {
    trigger.current = button;
    setFailure(null);
    setNotice(null);
    setMode(next);
  }

  function close() {
    setMode("view");
    // The button can take focus again only after this render.
    requestAnimationFrame(() => trigger.current?.focus());
  }

  async function toggleLike() {
    const next = !liked;
    const step = next ? 1 : -1;
    setLiked(next);
    setComment((current) => ({ ...current, like_count: current.like_count + step }));
    setFailure(null);
    const outcome = await callComments(`/${comment.id}/like`, next ? "PUT" : "DELETE");
    if (outcome.ok) return;
    setLiked(!next);
    setComment((current) => ({ ...current, like_count: current.like_count - step }));
    setFailure(failureKey(outcome));
  }

  async function saveEdit(body: string): Promise<MessageKey | null> {
    const outcome = await callComments<OwnComment>(`/${comment.id}`, "PATCH", { body });
    if (!outcome.ok) {
      return outcome.status === 409 ? "comments.error.tooLate" : failureKey(outcome);
    }
    setComment((current) => ({ ...current, body: outcome.data.body, edited: outcome.data.edited }));
    setOwn(outcome.data);
    close();
    return null;
  }

  async function remove() {
    setBusy(true);
    const outcome = await callComments(`/${comment.id}`, "DELETE");
    setBusy(false);
    if (!outcome.ok) {
      setFailure(failureKey(outcome));
      return;
    }
    setComment((current) => ({ ...current, deleted: true, body: "", author_name: null }));
    if (!own || own.status === "visible") context.onDeleted();
    setMode("view");
    requestAnimationFrame(() => line.current?.focus());
  }

  async function report(reason: ReportReason) {
    setBusy(true);
    const outcome = await callComments(`/${comment.id}/report`, "POST", { reason });
    setBusy(false);
    if (!outcome.ok) {
      setFailure(failureKey(outcome));
      return;
    }
    setNotice("comments.reported");
    setMode("view");
    // The report button is gone now, so focus goes to what took its place.
    requestAnimationFrame(() => noticeLine.current?.focus());
  }

  async function loadReplies(cursor?: string | null) {
    setBusy(true);
    setFailure(null);
    const outcome = await fetchReplies(context.languages, cursor);
    setBusy(false);
    if (!outcome.ok) {
      setFailure(failureKey(outcome));
      return;
    }
    setReplies((current) => merge(current ?? [], outcome.data.items));
    setNextReplies(outcome.data.next_cursor);
    if (!cursor) setOthers(outcome.data.other_languages);
    setLoaded(true);
  }

  async function showLanguage(entry: OtherLanguage) {
    setBusy(true);
    setFailure(null);
    const outcome = await fetchReplies(entry.language, entry.cursor);
    setBusy(false);
    if (!outcome.ok) {
      setFailure(failureKey(outcome));
      return;
    }
    setReplies((current) => merge(current ?? [], outcome.data.items));
    setOthers((current) => afterShowing(current, entry, outcome.data));
  }

  function fetchReplies(languages: string, cursor?: string | null) {
    const query = new URLSearchParams({ languages, ...(cursor ? { cursor } : {}) });
    return callComments<CommentPage>(`/${initial.id}/replies?${query}`);
  }

  function toggleReplies() {
    setOpen(!open);
    if (!open && !loaded) void loadReplies();
  }

  function addReply(reply: OwnComment) {
    // One waiting for review is already counted, with the reader's own.
    if (reply.status === "visible") setAddedReplies((count) => count + 1);
    setReplies((current) => merge(current ?? [], [reply]));
    setOpen(true);
    if (!loaded && initial.reply_count > 0) void loadReplies();
  }

  async function sendReply(body: string, name: string | null): Promise<MessageKey | null> {
    const outcome = await context.post(comment.article_id, body, name, comment.id);
    if (!outcome.ok) return outcome.failure ?? failureKey(outcome);
    (onReplied ?? addReply)(outcome.data);
    close();
    return null;
  }

  const likeLabel =
    comment.like_count > 0
      ? `${t(locale, "comments.like")} ${comment.like_count}`
      : t(locale, "comments.like");
  const isPublic = !own || own.status === "visible";
  const author = comment.author_name ?? t(locale, "comments.deletedAccount");
  const shownReplies = merge(replies ?? [], hiddenReplies).sort((a, b) => a.id - b.id);

  return (
    <li className="comment">
      {comment.deleted ? (
        <p className="comment__gone" ref={line} tabIndex={-1}>
          {t(locale, "comments.deleted")}
        </p>
      ) : (
        <>
          <p className="comment__meta">
            <bdi className="comment__author">{author}</bdi>
            <time dateTime={comment.created_at} suppressHydrationWarning>
              {formatRelativeTime(comment.created_at, locale)}
            </time>
            {comment.edited && <span>{t(locale, "comments.edited")}</span>}
            {comment.language !== locale && (
              <span className="badge">
                {languageName(comment.language, locale, { capitalize: true })}
              </span>
            )}
          </p>
          {own && own.status !== "visible" && (
            <p className="comment__status">
              {t(locale, own.status === "held" ? "comments.held" : "comments.removed")}
            </p>
          )}
          {comment.reply_to_name && (
            <p className="comment__answering">
              {t(locale, "comments.replyTo", { name: comment.reply_to_name })}
            </p>
          )}

          {mode === "edit" ? (
            <CommentForm
              locale={locale}
              label={t(locale, "comments.edit")}
              submitLabel={t(locale, "comments.save")}
              initialBody={comment.body}
              autoFocus
              onSubmit={saveEdit}
              onCancel={close}
            />
          ) : (
            <p className="comment__body" lang={comment.language} dir="auto">
              {comment.body}
            </p>
          )}

          {/* Hidden, not removed: focus comes back to these buttons. */}
          <div className="comment__actions" hidden={mode !== "view"}>
            {isPublic &&
              (context.loginHref ? (
                <>
                  <Link className="comment__action" href={context.loginHref}>
                    {likeLabel}
                  </Link>
                  <Link className="comment__action" href={context.loginHref}>
                    {t(locale, "comments.reply")}
                  </Link>
                </>
              ) : (
                <>
                  <button
                    type="button"
                    className="comment__action"
                    aria-pressed={liked}
                    onClick={() => void toggleLike()}
                  >
                    {likeLabel}
                  </button>
                  {context.canWrite && (
                    <button
                      type="button"
                      className="comment__action"
                      onClick={(event) => start("reply", event.currentTarget)}
                    >
                      {t(locale, "comments.reply")}
                    </button>
                  )}
                </>
              ))}
            {own && own.status !== "removed" && context.canWrite && editable && (
              <button
                type="button"
                className="comment__action"
                onClick={(event) => start("edit", event.currentTarget)}
              >
                {t(locale, "comments.edit")}
              </button>
            )}
            {own && (
              <button
                type="button"
                className="comment__action"
                onClick={(event) => start("delete", event.currentTarget)}
              >
                {t(locale, "comments.delete")}
              </button>
            )}
            {!own && !context.loginHref && notice !== "comments.reported" && (
              <button
                type="button"
                className="comment__action"
                onClick={(event) => start("report", event.currentTarget)}
              >
                {t(locale, "comments.report")}
              </button>
            )}
          </div>

          {mode === "delete" && (
            <div className="comment__ask" role="group" aria-label={t(locale, "comments.delete")}>
              <p>{t(locale, "comments.deleteConfirm")}</p>
              <div className="comment-form__buttons">
                <button
                  type="button"
                  className="button button--primary"
                  disabled={busy}
                  autoFocus
                  onClick={() => void remove()}
                >
                  {t(locale, "comments.delete")}
                </button>
                <button type="button" className="button button--secondary" onClick={close}>
                  {t(locale, "comments.cancel")}
                </button>
              </div>
            </div>
          )}
          {mode === "report" && (
            <ReportForm locale={locale} busy={busy} onSend={report} onCancel={close} />
          )}
          {mode === "reply" && (
            <CommentForm
              locale={locale}
              label={t(locale, "comments.replyTo", { name: author })}
              submitLabel={t(locale, "comments.reply")}
              askName={context.needsName}
              autoFocus
              onSubmit={sendReply}
              onCancel={close}
            />
          )}
        </>
      )}

      <p className="comment__notice" role="status" ref={noticeLine} tabIndex={-1}>
        {notice && t(locale, notice)}
      </p>
      {failure && (
        <p className="form-error" role="alert">
          {t(locale, failure)}
        </p>
      )}

      {!onReplied && replyCount > 0 && (
        <button
          type="button"
          className="link-button comment__toggle"
          aria-expanded={open}
          onClick={toggleReplies}
        >
          {open
            ? t(locale, "comments.hideReplies")
            : tPlural(locale, "comments.replies", replyCount)}
        </button>
      )}
      {open && !onReplied && (
        <>
          <ul className="comment__replies">
            {shownReplies.map((reply) => (
              <CommentItem key={reply.id} comment={reply} context={context} onReplied={addReply} />
            ))}
          </ul>
          {nextReplies && (
            <button
              type="button"
              className="link-button comment__toggle"
              disabled={busy}
              onClick={() => void loadReplies(nextReplies)}
            >
              {t(locale, "comments.moreReplies")}
            </button>
          )}
          <div className="comment__more">
            {" "}
            <OtherLanguages
              locale={locale}
              others={others}
              disabled={busy}
              onShow={(entry) => void showLanguage(entry)}
            />
          </div>
        </>
      )}
    </li>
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
          className="link-button"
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

function ReportForm({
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
        <button type="submit" className="button button--primary" disabled={busy}>
          {t(locale, "comments.reportSend")}
        </button>
        <button type="button" className="button button--secondary" onClick={onCancel}>
          {t(locale, "comments.cancel")}
        </button>
      </div>
    </form>
  );
}
