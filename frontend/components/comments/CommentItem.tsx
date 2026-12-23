"use client";

import Link from "next/link";
import { useRef, useState } from "react";

import { CommentForm } from "@/components/comments/CommentForm";
import {
  afterShowing,
  Avatar,
  CommentSkeleton,
  failureKey,
  Menu,
  merge,
  OtherLanguages,
  OutgoingComment,
  ReportForm,
  useOutgoing,
  type MenuItem,
  type OtherLanguage,
  type Outgoing,
} from "@/components/comments/parts";
import { ChevronDownIcon, LikeIcon, MoreIcon } from "@/components/icons";
import {
  callComments,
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
import { useHydrated } from "@/lib/useHydrated";

/** What every comment in a conversation shares. */
export interface CommentContext {
  locale: LocaleCode;
  /** The reader's languages, as the API takes them. */
  languages: string;
  /** Where to sign in, or null when they already have. */
  loginHref: string | null;
  canWrite: boolean;
  name: string | null;
  own: ReadonlyMap<number, OwnComment>;
  liked: ReadonlySet<number>;
  /** One that everyone could see is gone, or back after that failed. */
  onCount: (change: 1 | -1) => void;
  /** Null when the name is theirs; otherwise what to say. */
  setName: (name: string) => Promise<MessageKey | null>;
  post: (entry: Outgoing) => Promise<Outcome<OwnComment>>;
}

type Mode = "view" | "reply" | "edit" | "report" | "delete";

/** Longer than this starts folded, so one comment cannot fill the screen. */
const FOLD_LENGTH = 420;
const FOLD_LINES = 6;

export function CommentItem({
  comment: initial,
  context,
  onReply,
}: {
  comment: CommentView;
  context: CommentContext;
  /** Set on a reply: its thread sends the answer to it. */
  onReply?: (body: string, to: CommentView) => void;
}) {
  const { locale } = context;
  useHydrated();
  // What the reader has changed since the list was read.
  const [edited, setEdited] = useState<OwnComment | null>(null);
  const [deleted, setDeleted] = useState(false);
  const [likedNow, setLikedNow] = useState<boolean | null>(null);
  const [mode, setMode] = useState<Mode>("view");
  const [draft, setDraft] = useState<string | null>(null);
  const [folded, setFolded] = useState(true);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<MessageKey | null>(null);
  const [failure, setFailure] = useState<MessageKey | null>(null);

  const own = edited ?? context.own.get(initial.id);
  const comment: CommentView = edited ?? initial;
  const gone = deleted || initial.deleted;
  const likedBefore = context.liked.has(initial.id);
  const liked = likedNow ?? likedBefore;
  const likeCount = Math.max(0, initial.like_count + Number(liked) - Number(likedBefore));

  const trigger = useRef<HTMLButtonElement | null>(null);
  const line = useRef<HTMLParagraphElement>(null);
  const noticeLine = useRef<HTMLParagraphElement>(null);

  function start(next: Mode) {
    setFailure(null);
    setNotice(null);
    setMode(next);
  }

  function close() {
    setMode("view");
    setDraft(null);
    // The button can take focus again only after this render.
    requestAnimationFrame(() => trigger.current?.focus());
  }

  // One request at a time, always ending on the reader's last choice.
  const likeWanted = useRef(false);
  const likeSending = useRef(false);
  async function toggleLike() {
    likeWanted.current = !liked;
    setLikedNow(!liked);
    setFailure(null);
    if (likeSending.current) return;
    likeSending.current = true;
    let sent = liked;
    while (sent !== likeWanted.current) {
      const next = likeWanted.current;
      const outcome = await callComments(`/${initial.id}/like`, next ? "PUT" : "DELETE");
      if (!outcome.ok) {
        setLikedNow(sent);
        setFailure(failureKey(outcome));
        break;
      }
      sent = next;
    }
    likeSending.current = false;
  }

  async function saveEdit(body: string): Promise<MessageKey | null> {
    if (!own || body === comment.body) return null;
    const before = edited;
    setEdited({ ...own, ...comment, body, edited: true, status: own.status });
    void callComments<OwnComment>(`/${initial.id}`, "PATCH", { body }).then((outcome) => {
      if (outcome.ok) {
        setEdited(outcome.data);
        return;
      }
      // Back to what readers see, with what was written still in the box.
      setEdited(before);
      setDraft(body);
      setMode("edit");
      setFailure(outcome.status === 409 ? "comments.error.tooLate" : failureKey(outcome));
    });
    return null;
  }

  async function remove() {
    const counted = !own || own.status === "visible";
    setMode("view");
    setDeleted(true);
    if (counted) context.onCount(-1);
    requestAnimationFrame(() => line.current?.focus());
    const outcome = await callComments(`/${initial.id}`, "DELETE");
    if (outcome.ok || outcome.status === 404) return;
    setDeleted(false);
    if (counted) context.onCount(1);
    setFailure(failureKey(outcome));
  }

  async function report(reason: ReportReason) {
    setBusy(true);
    const outcome = await callComments(`/${initial.id}/report`, "POST", { reason });
    setBusy(false);
    if (!outcome.ok) {
      setFailure(failureKey(outcome));
      return;
    }
    setNotice("comments.reported");
    setMode("view");
    requestAnimationFrame(() => noticeLine.current?.focus());
  }

  const thread = useThread(initial, context);

  async function sendReply(body: string, name: string | null): Promise<MessageKey | null> {
    if (name !== null) {
      const refused = await context.setName(name);
      if (refused) return refused;
    }
    (onReply ?? thread.send)(body, comment);
    return null;
  }

  function menuItems(): MenuItem[] {
    const items: MenuItem[] = [];
    const editable = own !== undefined && Date.parse(own.editable_until) > Date.now();
    if (own && own.status !== "removed" && context.canWrite && editable) {
      items.push({
        key: "edit",
        label: t(locale, "comments.edit"),
        onSelect: () => start("edit"),
      });
    }
    items.push(
      own
        ? {
            key: "delete",
            label: t(locale, "comments.delete"),
            onSelect: () => start("delete"),
          }
        : {
            key: "report",
            label: t(locale, "comments.report"),
            onSelect: () => start("report"),
          },
    );
    return items;
  }

  const isPublic = !own || own.status === "visible";
  const author = comment.author_name ?? t(locale, "comments.deletedAccount");
  const long = comment.body.length > FOLD_LENGTH || comment.body.split("\n").length > FOLD_LINES;
  const like = (
    <>
      <LikeIcon filled={liked} />
      {likeCount > 0 && <span>{new Intl.NumberFormat(locale).format(likeCount)}</span>}
    </>
  );
  const likeLabel =
    likeCount > 0 ? `${t(locale, "comments.like")} ${likeCount}` : t(locale, "comments.like");

  return (
    <li className="comment">
      {gone ? (
        <span className="avatar" aria-hidden="true" />
      ) : (
        <Avatar name={comment.author_name} />
      )}
      <div className="comment__main">
        {gone ? (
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
              {comment.edited && <span>({t(locale, "comments.edited")})</span>}
              {comment.language !== locale && (
                <span>{languageName(comment.language, locale, { capitalize: true })}</span>
              )}
            </p>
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
                initialBody={draft ?? comment.body}
                name={context.name}
                avatar={false}
                startOpen
                onSubmit={saveEdit}
                onClose={close}
              />
            ) : (
              <>
                <p
                  className="comment__body"
                  lang={comment.language}
                  dir="auto"
                  data-folded={(long && folded) || undefined}
                >
                  {comment.body}
                </p>
                {long && (
                  <button
                    type="button"
                    className="comment__fold"
                    aria-expanded={!folded}
                    onClick={() => setFolded(!folded)}
                  >
                    {t(locale, folded ? "comments.readMore" : "comments.readLess")}
                  </button>
                )}
              </>
            )}
            {own && own.status !== "visible" && (
              <p className="comment__status">
                {own.status === "held"
                  ? t(locale, "comments.held")
                  : own.removed_for
                    ? t(locale, "comments.removedFor", {
                        reason: t(locale, `comments.reason.${own.removed_for}`),
                      })
                    : t(locale, "comments.removed")}
                {own.status === "removed" && (
                  <>
                    {" "}
                    <Link href={`/${locale}/comment-rules#appeal`} target="_blank">
                      {t(locale, "comments.removedObject")}
                    </Link>
                  </>
                )}
              </p>
            )}

            {/* Hidden, not removed: focus comes back to these buttons. */}
            <div className="comment__actions" hidden={mode === "edit" || mode === "delete"}>
              {isPublic &&
                (context.loginHref ? (
                  <>
                    <Link
                      className="comment__action comment__like"
                      href={context.loginHref}
                      aria-label={likeLabel}
                    >
                      {like}
                    </Link>
                    <Link className="comment__action" href={context.loginHref}>
                      {t(locale, "comments.reply")}
                    </Link>
                  </>
                ) : (
                  <>
                    <button
                      type="button"
                      className="comment__action comment__like"
                      aria-pressed={liked}
                      aria-label={likeLabel}
                      onClick={() => void toggleLike()}
                    >
                      {like}
                    </button>
                    {context.canWrite && (
                      <button
                        type="button"
                        className="comment__action"
                        ref={trigger}
                        aria-expanded={mode === "reply"}
                        onClick={() => start("reply")}
                      >
                        {t(locale, "comments.reply")}
                      </button>
                    )}
                  </>
                ))}
            </div>

            {mode === "delete" && (
              <div className="comment__ask" role="group" aria-label={t(locale, "comments.delete")}>
                <p>{t(locale, "comments.deleteConfirm")}</p>
                <div className="comment-form__buttons">
                  <button type="button" className="comment-form__cancel" onClick={close}>
                    {t(locale, "comments.cancel")}
                  </button>
                  <button
                    type="button"
                    className="button button--primary"
                    autoFocus
                    onClick={() => void remove()}
                  >
                    {t(locale, "comments.delete")}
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
                label={t(locale, "comments.addReply")}
                submitLabel={t(locale, "comments.reply")}
                name={context.name}
                askName={context.name === null}
                startOpen
                onSubmit={sendReply}
                onClose={close}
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
        {!onReply && thread.view}
      </div>
      {!gone && !context.loginHref && notice !== "comments.reported" && (
        <Menu
          className="comment__menu"
          label={t(locale, "discover.more")}
          trigger={<MoreIcon />}
          items={menuItems}
        />
      )}
    </li>
  );
}

/** The replies under a comment: fetched as the pointer reaches them, or when
 * they are opened. */
function useThread(parent: CommentView, context: CommentContext) {
  const { locale, languages } = context;
  const [open, setOpen] = useState(false);
  const [replies, setReplies] = useState<CommentView[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [next, setNext] = useState<string | null>(null);
  const [others, setOthers] = useState<OtherLanguage[]>([]);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<MessageKey | null>(null);
  const [added, setAdded] = useState<OwnComment[]>([]);
  const first = useRef<Promise<Outcome<CommentPage>> | null>(null);

  const { outgoing, send, retry, discard } = useOutgoing(context.post, (reply) =>
    setAdded((current) => [...current, reply]),
  );

  // A reader's own replies that nobody else can see are not in the thread's
  // count or its list, so they are added to both here.
  const addedIds = new Set(added.map((reply) => reply.id));
  const hidden = [...context.own.values()].filter(
    (mine) => mine.thread_id === parent.id && mine.status !== "visible" && !addedIds.has(mine.id),
  );
  const shown = merge<CommentView>([...added, ...hidden], replies).sort((a, b) => a.id - b.id);
  const count =
    loaded && !next && others.length === 0
      ? shown.length
      : parent.reply_count + hidden.length + added.length;

  function read(language: string, cursor?: string | null) {
    const query = new URLSearchParams({ languages: language, ...(cursor ? { cursor } : {}) });
    return callComments<CommentPage>(`/${parent.id}/replies?${query}`);
  }

  function prefetch() {
    if (!loaded && parent.reply_count > 0) first.current ??= read(languages);
    return first.current;
  }

  async function show(request: Promise<Outcome<CommentPage>> | null, entry?: OtherLanguage) {
    if (!request) return;
    setBusy(true);
    setFailure(null);
    const outcome = await request;
    setBusy(false);
    if (!outcome.ok) {
      first.current = null;
      setFailure(failureKey(outcome));
      return;
    }
    setReplies((current) => merge(current, outcome.data.items));
    if (entry) {
      setOthers((current) => afterShowing(current, entry, outcome.data));
      return;
    }
    setNext(outcome.data.next_cursor);
    if (!loaded) setOthers(outcome.data.other_languages);
    setLoaded(true);
  }

  function openThread() {
    setOpen(true);
    if (!loaded && !busy) void show(prefetch());
  }

  return {
    send: (body: string, to: CommentView) => {
      openThread();
      send({
        body,
        articleId: parent.article_id,
        replyToId: to.id,
        replyToName: to.id === parent.id ? null : to.author_name,
      });
    },
    view: (count > 0 || outgoing.length > 0) && (
      <div className="comment__thread">
        {count > 0 && (
          <button
            type="button"
            className="comment__toggle"
            aria-expanded={open}
            onPointerEnter={() => void prefetch()}
            onClick={() => (open ? setOpen(false) : openThread())}
          >
            <ChevronDownIcon />
            {tPlural(locale, "comments.replies", count)}
          </button>
        )}
        {open && (
          <>
            <ul className="comment__replies">
              {shown.map((reply) => (
                <CommentItem
                  key={reply.id}
                  comment={reply}
                  context={context}
                  onReply={(body, to) =>
                    send({
                      body,
                      articleId: parent.article_id,
                      replyToId: to.id,
                      replyToName: to.author_name,
                    })
                  }
                />
              ))}
              {[...outgoing].reverse().map((entry) => (
                <OutgoingComment
                  key={`sending-${entry.key}`}
                  locale={locale}
                  name={context.name}
                  entry={entry}
                  onRetry={() => retry(entry)}
                  onDiscard={() => discard(entry.key)}
                />
              ))}
            </ul>
            {busy && (
              <CommentSkeleton
                locale={locale}
                rows={loaded ? 1 : Math.min(parent.reply_count, 3)}
              />
            )}
            {failure && (
              <p className="form-error" role="alert">
                {t(locale, failure)}{" "}
                {!loaded && (
                  <button
                    type="button"
                    className="link-button"
                    onClick={() => void show(prefetch())}
                  >
                    {t(locale, "discover.retry")}
                  </button>
                )}
              </p>
            )}
            {next && (
              <button
                type="button"
                className="comment__toggle"
                disabled={busy}
                onClick={() => void show(read(languages, next))}
              >
                {t(locale, "comments.moreReplies")}
              </button>
            )}
            <OtherLanguages
              locale={locale}
              others={others}
              disabled={busy}
              onShow={(entry) => void show(read(entry.language, entry.cursor), entry)}
            />
          </>
        )}
      </div>
    ),
  };
}
