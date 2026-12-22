"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { CommentForm } from "@/components/comments/CommentForm";
import {
  afterShowing,
  CommentItem,
  failureKey,
  merge,
  OtherLanguages,
  type CommentContext,
  type OtherLanguage,
} from "@/components/comments/CommentItem";
import {
  callComments,
  commentLanguage,
  type CommentSort,
  type CommentsResponse,
  type CommentTarget,
  type CommentView,
  type CommentViewer,
  type OwnComment,
} from "@/lib/comments";
import { t, type LocaleCode, type MessageKey } from "@/lib/i18n";

/** Longer than the shared list may be out of date (30 s), so a reader who
 * comments and reloads still sees what they wrote. */
const JUST_POSTED_MS = 60_000;

type State = "waiting" | "off" | "ready" | "failed";

/**
 * The conversation under an article or a story (ADR 0022). Asked for only
 * when the reader comes near it, so it costs the page nothing above. While
 * comments are switched off the API says 404 and this renders nothing.
 */
export function CommentSection({
  locale,
  target,
  postTo,
  languages,
  path,
}: {
  locale: LocaleCode;
  target: CommentTarget;
  /** The article a new comment belongs to: on a story page, its lead. */
  postTo: number;
  languages: string;
  /** This page, to come back to after signing in. */
  path: string;
}) {
  const root = useRef<HTMLElement>(null);
  const [state, setState] = useState<State>("waiting");
  const [sort, setSort] = useState<CommentSort>("top");
  const [items, setItems] = useState<CommentView[]>([]);
  const [next, setNext] = useState<string | null>(null);
  const [others, setOthers] = useState<OtherLanguage[]>([]);
  const [total, setTotal] = useState(0);
  const [viewer, setViewer] = useState<CommentViewer | null>(null);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<MessageKey | null>(null);
  const [posted, setPosted] = useState<MessageKey | null>(null);
  const [renaming, setRenaming] = useState(false);
  // Goes up with every fresh list, so each comment starts from its new data.
  const [generation, setGeneration] = useState(0);
  const { kind, id } = target;

  const fetchPage = useCallback(
    (options: { sort: CommentSort; languages: string; cursor?: string | null }) => {
      const query = new URLSearchParams({
        kind,
        id: String(id),
        sort: options.sort,
        languages: options.languages,
        ...(options.cursor ? { cursor: options.cursor } : {}),
      });
      return callComments<CommentsResponse>(`?${query}`);
    },
    [kind, id],
  );

  const load = useCallback(
    async (nextSort: CommentSort) => {
      setBusy(true);
      setFailure(null);
      const outcome = await fetchPage({ sort: nextSort, languages });
      setBusy(false);
      if (!outcome.ok) {
        setState(outcome.status === 404 ? "off" : "failed");
        return;
      }
      const { page: first, viewer: reader } = outcome.data;
      // Their own that the shared list lacks: held, removed, or seconds old.
      const listed = new Set(first.items.map((item) => item.id));
      const mine = (reader?.comments ?? []).filter(
        (comment) =>
          comment.thread_id === null &&
          !listed.has(comment.id) &&
          (comment.status !== "visible" ||
            Date.now() - Date.parse(comment.created_at) < JUST_POSTED_MS),
      );
      setItems([...mine, ...first.items]);
      setNext(first.next_cursor);
      setOthers(first.other_languages);
      setTotal(first.total ?? 0);
      setViewer(reader);
      setSort(nextSort);
      setGeneration((current) => current + 1);
      setState("ready");
    },
    [fetchPage, languages],
  );

  useEffect(() => {
    const element = root.current;
    if (!element) return;
    const observer = new IntersectionObserver(
      (entries) => {
        if (!entries.some((entry) => entry.isIntersecting)) return;
        observer.disconnect();
        void load("top");
      },
      { rootMargin: "800px 0px" },
    );
    observer.observe(element);
    return () => observer.disconnect();
  }, [load]);

  async function loadMore() {
    setBusy(true);
    setFailure(null);
    const outcome = await fetchPage({ sort, languages, cursor: next });
    setBusy(false);
    if (!outcome.ok) {
      setFailure(failureKey(outcome));
      return;
    }
    setItems((current) => merge(current, outcome.data.page.items));
    setNext(outcome.data.page.next_cursor);
  }

  async function showLanguage(entry: OtherLanguage) {
    setBusy(true);
    setFailure(null);
    const outcome = await fetchPage({ sort, languages: entry.language, cursor: entry.cursor });
    setBusy(false);
    if (!outcome.ok) {
      setFailure(failureKey(outcome));
      return;
    }
    setItems((current) => merge(current, outcome.data.page.items));
    setOthers((current) => afterShowing(current, entry, outcome.data.page));
  }

  const post = useCallback<CommentContext["post"]>(
    async (articleId, body, name, replyToId) => {
      if (name !== null) {
        const named = await callComments<{ display_name: string }>("/name", "PUT", { name });
        if (!named.ok) {
          const taken: Partial<Record<number, MessageKey>> = {
            409: "comments.error.nameTaken",
            422: "comments.error.name",
          };
          return { ...named, failure: taken[named.status] ?? failureKey(named) };
        }
        setViewer((current) => current && { ...current, name: named.data.display_name });
        setRenaming(false);
      }
      const outcome = await callComments<OwnComment>("", "POST", {
        articleId,
        body,
        language: commentLanguage(body, locale),
        replyToId,
      });
      if (outcome.ok) {
        if (outcome.data.status === "visible") setTotal((current) => current + 1);
        setViewer(
          (current) => current && { ...current, comments: [outcome.data, ...current.comments] },
        );
      }
      return outcome;
    },
    [locale],
  );

  async function postTop(body: string, name: string | null): Promise<MessageKey | null> {
    setPosted(null);
    const outcome = await post(postTo, body, name, null);
    if (!outcome.ok) return outcome.failure ?? failureKey(outcome);
    setItems((current) => [outcome.data, ...current]);
    setPosted(outcome.data.status === "held" ? "comments.held" : "comments.posted");
    return null;
  }

  const context = useMemo<CommentContext>(
    () => ({
      locale,
      languages,
      loginHref: viewer ? null : `/${locale}/login?next=${encodeURIComponent(`${path}#comments`)}`,
      canWrite: viewer !== null && !viewer.blocked,
      needsName: viewer !== null && viewer.name === null,
      own: new Map(viewer?.comments.map((comment) => [comment.id, comment])),
      liked: new Set(viewer?.likedIds),
      post,
      onDeleted: () => setTotal((current) => Math.max(0, current - 1)),
    }),
    [locale, languages, viewer, path, post],
  );

  return (
    <section
      ref={root}
      id="comments"
      className={state === "ready" || state === "failed" ? "comments" : undefined}
      aria-labelledby={state === "ready" || state === "failed" ? "comments-heading" : undefined}
    >
      {(state === "ready" || state === "failed") && (
        <div className="comments__head">
          <h2 id="comments-heading">
            {t(locale, "comments.heading")}
            {total > 0 && (
              <span className="comments__total">
                {" "}
                {new Intl.NumberFormat(locale).format(total)}
              </span>
            )}
          </h2>
          {items.length > 1 && (
            <div className="comments__sort" role="group" aria-label={t(locale, "comments.sort")}>
              {(["top", "newest"] as const).map((option) => (
                <button
                  key={option}
                  type="button"
                  className="comment__action"
                  aria-pressed={sort === option}
                  disabled={busy}
                  onClick={() => void load(option)}
                >
                  {t(locale, `comments.${option}`)}
                </button>
              ))}
            </div>
          )}
        </div>
      )}

      {state === "failed" && (
        <p className="comments__quiet" role="alert">
          {t(locale, "comments.loadFailed")}{" "}
          <button
            type="button"
            className="link-button"
            disabled={busy}
            onClick={() => void load(sort)}
          >
            {t(locale, "discover.retry")}
          </button>
        </p>
      )}

      {state === "ready" && (
        <>
          {context.loginHref ? (
            <p className="comments__quiet">
              {t(locale, "comments.signInBody")}{" "}
              <Link href={context.loginHref}>{t(locale, "comments.signIn")}</Link>
            </p>
          ) : viewer?.blocked ? (
            <p className="comments__quiet">{t(locale, "comments.blocked")}</p>
          ) : (
            <>
              <CommentForm
                locale={locale}
                label={t(locale, "comments.write")}
                submitLabel={t(locale, "comments.post")}
                name={viewer?.name}
                askName={context.needsName || renaming}
                onSubmit={postTop}
              />
              {viewer?.name && !renaming && (
                <p className="comments__quiet comments__as">
                  <bdi>{t(locale, "comments.as", { name: viewer.name })}</bdi>{" "}
                  <button type="button" className="link-button" onClick={() => setRenaming(true)}>
                    {t(locale, "comments.changeName")}
                  </button>
                </p>
              )}
            </>
          )}
          <p className="comments__quiet comments__as">
            <Link href={`/${locale}/comment-rules`}>{t(locale, "rules.heading")}</Link>
          </p>
          <p className="comment__notice" role="status">
            {posted && t(locale, posted)}
          </p>

          {items.length === 0 && others.length === 0 && (
            <p className="comments__quiet">{t(locale, "comments.empty")}</p>
          )}
          <ul className="comments__list">
            {items.map((comment) => (
              <CommentItem
                key={`${generation}-${comment.id}`}
                comment={comment}
                context={context}
              />
            ))}
          </ul>
          {failure && (
            <p className="form-error" role="alert">
              {t(locale, failure)}
            </p>
          )}
          {next && (
            <button
              type="button"
              className="button button--secondary"
              disabled={busy}
              onClick={() => void loadMore()}
            >
              {t(locale, "comments.more")}
            </button>
          )}
          <OtherLanguages
            locale={locale}
            others={others}
            disabled={busy}
            onShow={(entry) => void showLanguage(entry)}
          />
        </>
      )}
    </section>
  );
}
