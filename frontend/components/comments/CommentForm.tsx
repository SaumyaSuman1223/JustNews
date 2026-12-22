"use client";

import { useEffect, useId, useRef, useState, type FormEvent } from "react";

import { MAX_COMMENT_LENGTH } from "@/lib/comments";
import { t, type LocaleCode, type MessageKey } from "@/lib/i18n";

/** From here the counter shows; before it, it would only be noise. */
const COUNT_FROM = MAX_COMMENT_LENGTH - 200;

export function CommentForm({
  locale,
  label,
  submitLabel,
  initialBody = "",
  name = null,
  askName = false,
  autoFocus = false,
  onSubmit,
  onCancel,
}: {
  locale: LocaleCode;
  label: string;
  submitLabel: string;
  initialBody?: string;
  /** What the reader is called now, to start the name field from. */
  name?: string | null;
  /** Ask for a public name with the comment: the first time, or to change it. */
  askName?: boolean;
  autoFocus?: boolean;
  /** Null when it worked; otherwise what to say. */
  onSubmit: (body: string, name: string | null) => Promise<MessageKey | null>;
  onCancel?: () => void;
}) {
  const id = useId();
  const field = useRef<HTMLTextAreaElement>(null);
  const [body, setBody] = useState(initialBody);
  const [chosenName, setChosenName] = useState(name ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<MessageKey | null>(null);
  const left = MAX_COMMENT_LENGTH - body.length;

  useEffect(() => {
    if (!autoFocus || !field.current) return;
    field.current.focus();
    field.current.setSelectionRange(field.current.value.length, field.current.value.length);
  }, [autoFocus]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    if (!body.trim()) {
      setError("comments.error.body");
      field.current?.focus();
      return;
    }
    setBusy(true);
    setError(null);
    const failure = await onSubmit(body, askName ? chosenName : null);
    setBusy(false);
    if (failure) setError(failure);
    else setBody(initialBody);
  }

  return (
    <form className="comment-form" onSubmit={submit} noValidate>
      {askName && (
        <div className="field">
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
      <div className="field">
        <label htmlFor={`${id}-body`}>{label}</label>
        <textarea
          id={`${id}-body`}
          ref={field}
          value={body}
          dir="auto"
          rows={3}
          maxLength={MAX_COMMENT_LENGTH}
          placeholder={onCancel ? undefined : t(locale, "comments.placeholder")}
          aria-invalid={error === "comments.error.body" || undefined}
          aria-describedby={error ? `${id}-error` : undefined}
          onChange={(event) => setBody(event.target.value)}
        />
        {body.length >= COUNT_FROM && (
          <p className="comment-form__hint">{t(locale, "comments.left", { count: left })}</p>
        )}
      </div>
      {error && (
        <p id={`${id}-error`} className="form-error" role="alert">
          {t(locale, error)}
        </p>
      )}
      <div className="comment-form__buttons">
        <button type="submit" className="button button--primary" disabled={busy}>
          {busy ? t(locale, "comments.posting") : submitLabel}
        </button>
        {onCancel && (
          <button type="button" className="button button--secondary" onClick={onCancel}>
            {t(locale, "comments.cancel")}
          </button>
        )}
      </div>
    </form>
  );
}
