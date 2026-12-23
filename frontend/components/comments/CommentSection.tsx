"use client";

import Link from "next/link";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { CommentForm } from "@/components/comments/CommentForm";
import { CommentItem, type CommentContext } from "@/components/comments/CommentItem";
import {
  afterShowing,
  Avatar,
  CommentSkeleton,
  failureKey,
  Menu,
  merge,
  OtherLanguages,
  OutgoingComment,
  useOutgoing,
  type OtherLanguage,
} from "@/components/comments/parts";
import { SortIcon } from "@/components/icons";
import {
  callComments,
  commentLanguage,
  fetchComments,
  fetchViewer,
  type CommentPage,
  type CommentSort,
  type CommentTarget,
  type CommentView,
  type CommentViewer,
  type OwnComment,
  type Outcome,
} from "@/lib/comments";
import { forgetConversation } from "@/lib/commentsPanel";
import { t, tPlural, type LocaleCode, type MessageKey } from "@/lib/i18n";

/** Longer than a list may be out of date - the API's cache and the router's -
 * so a reader who comments and comes back still sees what they wrote. */
const JUST_POSTED_MS = 90_000;
const justPosted = new Map<string, OwnComment[]>();

/**
 * A conversation (ADR 0022), on a page or in the panel. The list is there
 * from the start; who is reading arrives after it, so nobody waits for that
 * to read. What the reader does shows at once and is undone if it fails.
 */
export function CommentSection({
  locale,
  target,
  postTo,
  languages,
  path,
  signedIn,
  first,
  viewer: viewerPromise,
  inPanel = false,
  onTotal,
}: {
  locale: LocaleCode;
  target: CommentTarget;
  /** The article a new comment belongs to: on a story page, its lead. */
  postTo: number;
  languages: string;
  /** The page these are on, to come back to after signing in. */
  path: string;
  signedIn: boolean;
  first: Outcome<CommentPage>;
  /** Null when signed out. */
  viewer: Promise<Outcome<CommentViewer>> | null;
  /** The panel has its own heading. */
  inPanel?: boolean;
  onTotal?: (total: number) => void;
}) {
  const page = first.ok ? first.data : null;
  const key = `${target.kind}:${target.id}`;
  const [ready, setReady] = useState(first.ok);
  const [sort, setSort] = useState<CommentSort>("top");
  const [items, setItems] = useState<CommentView[]>(page?.items ?? []);
  // Their own that the shared list may lack: held, removed, or seconds old.
  const [mine, setMine] = useState<OwnComment[]>([]);
  const [next, setNext] = useState(page?.next_cursor ?? null);
  const [others, setOthers] = useState<OtherLanguage[]>(page?.other_languages ?? []);
  const [total, setTotal] = useState(page?.total ?? 0);
  const [viewer, setViewer] = useState<CommentViewer | null>(null);
  const [viewerFailed, setViewerFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<MessageKey | null>(null);
  const [said, setSaid] = useState<MessageKey | null>(null);
  const list = useRef<HTMLUListElement>(null);
  const { kind, id } = target;

  const receiveViewer = useCallback(
    (outcome: Outcome<CommentViewer>) => {
      setViewerFailed(!outcome.ok);
      if (!outcome.ok) return;
      const recent = (justPosted.get(key) ?? []).filter(isRecent);
      setViewer({ ...outcome.data, comments: merge(outcome.data.comments, recent) });
      setMine((current) =>
        merge(
          current,
          merge(recent, outcome.data.comments).filter(
            (comment) =>
              comment.thread_id === null && (comment.status !== "visible" || isRecent(comment)),
          ),
        ),
      );
    },
    [key],
  );

  useEffect(() => {
    let current = true;
    void viewerPromise?.then((outcome) => {
      if (current) receiveViewer(outcome);
    });
    return () => {
      current = false;
    };
  }, [viewerPromise, receiveViewer]);

  useEffect(() => {
    if (ready) onTotal?.(total);
  }, [ready, total, onTotal]);

  async function load(nextSort: CommentSort) {
    setBusy(true);
    setFailure(null);
    if (viewer === null && signedIn) void fetchViewer({ kind, id }).then(receiveViewer);
    const outcome = await fetchComments({ kind, id }, { sort: nextSort, languages });
    setBusy(false);
    if (!outcome.ok) {
      setFailure(failureKey(outcome));
      return;
    }
    setItems(outcome.data.items);
    setNext(outcome.data.next_cursor);
    setOthers(outcome.data.other_languages);
    setTotal(outcome.data.total ?? 0);
    setSort(nextSort);
    setReady(true);
  }

  async function add(language: string, cursor?: string | null, entry?: OtherLanguage) {
    setBusy(true);
    setFailure(null);
    const outcome = await fetchComments({ kind, id }, { sort, languages: language, cursor });
    setBusy(false);
    if (!outcome.ok) {
      setFailure(failureKey(outcome));
      return;
    }
    setItems((current) => merge(current, outcome.data.items));
    if (entry) setOthers((current) => afterShowing(current, entry, outcome.data));
    else setNext(outcome.data.next_cursor);
  }

  const post = useCallback<CommentContext["post"]>(
    async (entry) => {
      const outcome = await callComments<OwnComment>("", "POST", {
        articleId: entry.articleId,
        body: entry.body,
        language: commentLanguage(entry.body, locale),
        replyToId: entry.replyToId,
      });
      if (!outcome.ok) return outcome;
      forgetConversation();
      justPosted.set(key, [outcome.data, ...(justPosted.get(key) ?? []).filter(isRecent)]);
      if (outcome.data.status === "visible") setTotal((current) => current + 1);
      setSaid(outcome.data.status === "held" ? "comments.held" : "comments.posted");
      setViewer(
        (current) => current && { ...current, comments: [outcome.data, ...current.comments] },
      );
      return outcome;
    },
    [key, locale],
  );

  const setName = useCallback<CommentContext["setName"]>(async (name) => {
    const outcome = await callComments<{ display_name: string }>("/name", "PUT", { name });
    if (!outcome.ok) {
      const refusals: Partial<Record<number, MessageKey>> = {
        409: "comments.error.nameTaken",
        422: "comments.error.name",
      };
      return refusals[outcome.status] ?? failureKey(outcome);
    }
    setViewer((current) => current && { ...current, name: outcome.data.display_name });
    return null;
  }, []);

  const { outgoing, send, retry, discard } = useOutgoing(post, (comment) =>
    setMine((current) => [comment, ...current]),
  );

  async function postTop(body: string, name: string | null): Promise<MessageKey | null> {
    if (name !== null) {
      const refused = await setName(name);
      if (refused) return refused;
    }
    setSaid(null);
    send({ body, articleId: postTo, replyToId: null, replyToName: null });
    // The box closes; focus goes to where the comment has just appeared.
    requestAnimationFrame(() => list.current?.focus({ preventScroll: true }));
    return null;
  }

  const context = useMemo<CommentContext>(
    () => ({
      locale,
      languages,
      loginHref: signedIn
        ? null
        : `/${locale}/login?next=${encodeURIComponent(`${path}#comments`)}`,
      canWrite: viewer !== null && !viewer.blocked,
      name: viewer?.name ?? null,
      own: new Map(viewer?.comments.map((comment) => [comment.id, comment])),
      liked: new Set(viewer?.likedIds),
      onCount: (change) => {
        forgetConversation();
        setTotal((current) => Math.max(0, current + change));
      },
      setName,
      post,
    }),
    [locale, languages, viewer, signedIn, path, setName, post],
  );

  if (!first.ok && first.status === 404) return null;
  const shown = merge<CommentView>(mine, items);

  return (
    <section
      id={inPanel ? undefined : "comments"}
      className="comments"
      aria-label={inPanel ? t(locale, "comments.heading") : undefined}
      aria-labelledby={inPanel ? undefined : "comments-heading"}
    >
      <div className="comments__head">
        {!inPanel && (
          <h2 id="comments-heading">
            {total > 0 ? tPlural(locale, "comments.count", total) : t(locale, "comments.heading")}
          </h2>
        )}
        {items.length > 1 && (
          <Menu
            className="comments__sort"
            label={t(locale, "comments.sort")}
            trigger={
              <>
                <SortIcon />
                <span>{t(locale, `comments.${sort}`)}</span>
              </>
            }
            items={() =>
              (["top", "newest"] as const).map((option) => ({
                key: option,
                label: t(locale, `comments.${option}`),
                current: sort === option,
                onSelect: () => {
                  if (option !== sort) void load(option);
                },
              }))
            }
          />
        )}
      </div>

      {!ready ? (
        <Failed locale={locale} busy={busy} onRetry={() => void load(sort)} />
      ) : (
        <>
          {context.loginHref ? (
            <Link className="comment-form comment-form--signed-out" href={context.loginHref}>
              <Avatar name={null} />
              <span className="comment-form__field">{t(locale, "comments.signIn")}</span>
            </Link>
          ) : viewer?.blocked ? (
            <p className="comments__quiet">{t(locale, "comments.blocked")}</p>
          ) : viewerFailed && !viewer ? (
            <Failed locale={locale} busy={busy} onRetry={() => void load(sort)} />
          ) : viewer ? (
            <CommentForm
              locale={locale}
              label={t(locale, "comments.add")}
              submitLabel={t(locale, "comments.submit")}
              name={viewer.name}
              askName={viewer.name === null}
              onSubmit={postTop}
            />
          ) : (
            <div className="comment-form" aria-hidden="true">
              <Avatar name={null} />
              <span className="comment-form__field">{t(locale, "comments.add")}</span>
            </div>
          )}
          <p className="visually-hidden" role="status">
            {said && t(locale, said)}
          </p>

          {shown.length === 0 && outgoing.length === 0 && others.length === 0 && (
            <p className="comments__empty">{t(locale, "comments.empty")}</p>
          )}
          <ul className="comments__list" ref={list} tabIndex={-1} aria-busy={busy}>
            {outgoing.map((entry) => (
              <OutgoingComment
                key={`sending-${entry.key}`}
                locale={locale}
                name={context.name}
                entry={entry}
                onRetry={() => retry(entry)}
                onDiscard={() => discard(entry.key)}
              />
            ))}
            {shown.map((comment) => (
              <CommentItem key={comment.id} comment={comment} context={context} />
            ))}
          </ul>
          {busy && <CommentSkeleton locale={locale} rows={2} />}
          {failure && (
            <p className="form-error" role="alert">
              {t(locale, failure)}
            </p>
          )}
          {next && !busy && (
            <button
              type="button"
              className="button button--secondary comments__more"
              onClick={() => void add(languages, next)}
            >
              {t(locale, "comments.more")}
            </button>
          )}
          <OtherLanguages
            locale={locale}
            others={others}
            disabled={busy}
            onShow={(entry) => void add(entry.language, entry.cursor, entry)}
          />
        </>
      )}
    </section>
  );
}

function isRecent(comment: OwnComment): boolean {
  return Date.now() - Date.parse(comment.created_at) < JUST_POSTED_MS;
}

function Failed({
  locale,
  busy,
  onRetry,
}: {
  locale: LocaleCode;
  busy: boolean;
  onRetry: () => void;
}) {
  return (
    <p className="comments__quiet" role="alert">
      {t(locale, "comments.loadFailed")}{" "}
      <button type="button" className="link-button" disabled={busy} onClick={onRetry}>
        {t(locale, "discover.retry")}
      </button>
    </p>
  );
}
