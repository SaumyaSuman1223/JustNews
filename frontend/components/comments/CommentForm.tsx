"use client";

import Link from "next/link";
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
} from "react";

import { Avatar } from "@/components/comments/parts";
import { MAX_COMMENT_LENGTH } from "@/lib/comments";
import { t, type LocaleCode, type MessageKey } from "@/lib/i18n";

/** From here the counter shows; before it, it would only be noise. */
const COUNT_FROM = MAX_COMMENT_LENGTH - 200;

/**
 * One line until it is used, then as tall as what is written in it, with its
 * buttons. Handing the text over closes it at once: whoever uses it shows the
 * comment while it is being sent.
 */
export function CommentForm({
  locale,
  label,
  submitLabel,
  initialBody = "",
  name,
  askName = false,
  avatar = true,
  startOpen = false,
  onSubmit,
  onClose,
}: {
  locale: LocaleCode;
  label: string;
  submitLabel: string;
  initialBody?: string;
  /** What the reader is called now. */
  name: string | null;
  /** They have no name yet, so ask for one with the comment. */
  askName?: boolean;
  avatar?: boolean;
  /** Opened by a button, so ready to type in. */
  startOpen?: boolean;
  /** Null when it was taken; otherwise what to say. */
  onSubmit: (body: string, name: string | null) => Promise<MessageKey | null>;
  onClose?: () => void;
}) {
  const id = useId();
  const field = useRef<HTMLTextAreaElement>(null);
  const [open, setOpen] = useState(startOpen);
  const [body, setBody] = useState(initialBody);
  const [renaming, setRenaming] = useState(false);
  const [chosenName, setChosenName] = useState(name ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<MessageKey | null>(null);
  const naming = askName || renaming;

  useEffect(() => {
    if (!startOpen || !field.current) return;
    field.current.focus();
    field.current.setSelectionRange(field.current.value.length, field.current.value.length);
  }, [startOpen]);

  useLayoutEffect(() => {
    const box = field.current;
    if (!box) return;
    box.style.blockSize = "auto";
    // The text's height leaves out the border; without it the box is a pixel
    // short and shows a scrollbar.
    const border = box.offsetHeight - box.clientHeight;
    box.style.blockSize = `${box.scrollHeight + border}px`;
  }, [body, open]);

  function close() {
    setOpen(false);
    setRenaming(false);
    setError(null);
    onClose?.();
  }

  async function submit(event?: FormEvent) {
    event?.preventDefault();
    if (busy || !body.trim()) return;
    setBusy(true);
    setError(null);
    const failure = await onSubmit(body.trim(), naming ? chosenName : null);
    setBusy(false);
    if (failure) {
      setError(failure);
      return;
    }
    setBody(initialBody);
    close();
  }

  function onKeyDown(event: KeyboardEvent) {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) void submit();
  }

  return (
    <form className="comment-form" onSubmit={submit} noValidate data-open={open || undefined}>
      {avatar && <Avatar name={name} />}
      <div className="comment-form__main">
        {open && naming && (
          <div className="comment-form__name">
            <label htmlFor={`${id}-name`}>{t(locale, "comments.name")}</label>
            <input
              id={`${id}-name`}
              type="text"
              value={chosenName}
              maxLength={30}
              autoComplete="nickname"
              aria-describedby={`${id}-hint`}
              onChange={(event) => setChosenName(event.target.value)}
            />
            <p id={`${id}-hint`} className="comment-form__hint">
              {t(locale, "comments.nameHint")}
            </p>
          </div>
        )}
        <textarea
          ref={field}
          className="comment-form__field"
          value={body}
          dir="auto"
          rows={1}
          maxLength={MAX_COMMENT_LENGTH}
          aria-label={label}
          placeholder={label}
          aria-describedby={error ? `${id}-error` : undefined}
          onFocus={() => setOpen(true)}
          onKeyDown={onKeyDown}
          onChange={(event) => setBody(event.target.value)}
        />
        {error && (
          <p id={`${id}-error`} className="form-error" role="alert">
            {t(locale, error)}
          </p>
        )}
        {open && (
          <div className="comment-form__foot">
            <p className="comment-form__hint">
              {body.length >= COUNT_FROM ? (
                t(locale, "comments.left", { count: MAX_COMMENT_LENGTH - body.length })
              ) : (
                <>
                  {avatar && name && !naming && (
                    <button type="button" onClick={() => setRenaming(true)}>
                      {t(locale, "comments.changeName")}
                    </button>
                  )}
                  <Link href={`/${locale}/comment-rules`} target="_blank">
                    {t(locale, "rules.heading")}
                  </Link>
                </>
              )}
            </p>
            <div className="comment-form__buttons">
              <button type="button" className="comment-form__cancel" onClick={close}>
                {t(locale, "comments.cancel")}
              </button>
              <button
                type="submit"
                className="button button--primary"
                disabled={busy || !body.trim()}
              >
                {submitLabel}
              </button>
            </div>
          </div>
        )}
      </div>
    </form>
  );
}
