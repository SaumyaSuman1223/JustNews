"use client";

import Link from "next/link";
import dynamic from "next/dynamic";
import { useEffect, useRef, useState, type PointerEvent } from "react";

import { CloseIcon } from "@/components/icons";
import type { CommentPage, Outcome } from "@/lib/comments";
import {
  conversationFor,
  hostPanel,
  type Conversation,
  type PanelRequest,
} from "@/lib/commentsPanel";
import { t, type LocaleCode } from "@/lib/i18n";

// Not in every page's first download: fetched with the first conversation.
const section = () =>
  import("@/components/comments/CommentSection").then((module) => module.CommentSection);
const CommentSection = dynamic(section);

/** A pull this far down puts the sheet away. */
const DISMISS_PX = 110;

type Shown = PanelRequest & { key: number; conversation: Conversation };

/**
 * A headline's comments, opened over the page the reader is on: beside it on
 * a wide screen, a sheet from the bottom on a phone. A native `<dialog>`, so
 * Esc and Back close it and focus returns to the card it came from.
 */
export function CommentsPanel({
  locale,
  languages,
  signedIn,
}: {
  locale: LocaleCode;
  languages: string;
  signedIn: boolean;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [shown, setShown] = useState<Shown | null>(null);
  const [first, setFirst] = useState<Outcome<CommentPage> | null>(null);
  const [total, setTotal] = useState<number | null>(null);
  const openings = useRef(0);

  useEffect(
    () =>
      hostPanel({
        languages,
        signedIn,
        prepare: () => void section(),
        open(request) {
          const conversation = conversationFor(request.target);
          if (!conversation) return;
          const key = ++openings.current;
          setShown({ ...request, key, conversation });
          setFirst(null);
          setTotal(null);
          void conversation.page.then((outcome) => {
            if (openings.current === key) setFirst(outcome);
          });
          dialog.current?.showModal();
        },
      }),
    [languages, signedIn],
  );

  const pull = useRef<number | null>(null);
  function onPull(event: PointerEvent<HTMLElement>) {
    const sheet = event.currentTarget.parentElement;
    if (!sheet) return;
    if (event.type === "pointerdown") {
      if (event.pointerType === "mouse" || (event.target as Element).closest("a, button")) return;
      pull.current = event.clientY;
      event.currentTarget.setPointerCapture(event.pointerId);
      return;
    }
    if (pull.current === null) return;
    const distance = Math.max(0, event.clientY - pull.current);
    if (event.type === "pointermove") {
      sheet.style.transition = "none";
      sheet.style.translate = `0 ${distance}px`;
      return;
    }
    pull.current = null;
    if (event.type === "pointerup" && distance > DISMISS_PX) dialog.current?.close();
    sheet.style.transition = "";
    sheet.style.translate = "";
  }

  return (
    // The dark area around the panel is the dialog itself, so a click that
    // lands on it, and not on anything inside, is a click outside.
    <dialog
      ref={dialog}
      className="comments-panel"
      aria-labelledby="comments-panel-title"
      onClick={(event) => {
        if (event.target === event.currentTarget) event.currentTarget.close();
      }}
    >
      {shown && (
        <div className="comments-panel__sheet">
          <header
            className="comments-panel__head"
            onPointerDown={onPull}
            onPointerMove={onPull}
            onPointerUp={onPull}
            onPointerCancel={onPull}
          >
            <div>
              <h2 id="comments-panel-title">
                {t(locale, "comments.heading")}
                {total !== null && total > 0 && (
                  <span> {new Intl.NumberFormat(locale).format(total)}</span>
                )}
              </h2>
              <p>
                <Link
                  href={shown.href}
                  title={t(locale, "comments.openPage")}
                  onClick={() => dialog.current?.close()}
                >
                  {shown.title}
                </Link>
              </p>
            </div>
            <button
              type="button"
              className="story__action"
              aria-label={t(locale, "shortcuts.close")}
              onClick={() => dialog.current?.close()}
            >
              <CloseIcon />
            </button>
          </header>
          <div className="comments-panel__body">
            {first ? (
              <CommentSection
                key={shown.key}
                locale={locale}
                target={shown.target}
                postTo={shown.postTo}
                languages={languages}
                path={shown.href}
                signedIn={signedIn}
                first={first}
                viewer={shown.conversation.viewer}
                inPanel
                onTotal={(count) => {
                  setTotal(count);
                  shown.onTotal(count);
                }}
              />
            ) : (
              <p className="comments__quiet" role="status">
                {t(locale, "comments.loading")}
              </p>
            )}
          </div>
        </div>
      )}
    </dialog>
  );
}
