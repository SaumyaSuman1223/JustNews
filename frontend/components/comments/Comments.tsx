import { Suspense } from "react";

import { CommentSection } from "@/components/comments/CommentSection";
import type { AuthContext } from "@/lib/api";
import { readComments, readViewer } from "@/lib/commentReads";
import type { CommentPage, CommentTarget, Outcome } from "@/lib/comments";
import type { LocaleCode } from "@/lib/i18n";

interface Props {
  locale: LocaleCode;
  target: CommentTarget;
  /** The article a new comment belongs to: on a story page, its lead. */
  postTo: number;
  languages: string;
  /** This page, to come back to after signing in. */
  path: string;
  auth: AuthContext | null;
}

/**
 * The conversation under an article or a story, sent with the page rather
 * than fetched by it. The page never waits for it: it streams in below, and
 * the reader's own part of it after that. While comments are switched off the
 * API says 404 and nothing is shown.
 */
export function Comments(props: Props) {
  const { target, languages, auth } = props;
  const first = readComments(auth, target, { languages, sort: "top" });
  return (
    // The anchor a card's comment link points at, before there is anything.
    <Suspense fallback={<div id="comments" />}>
      <Loaded {...props} first={first} />
    </Suspense>
  );
}

async function Loaded({ auth, first, ...props }: Props & { first: Promise<Outcome<CommentPage>> }) {
  const viewer = auth && readViewer(auth, props.target);
  return <CommentSection {...props} signedIn={auth !== null} first={await first} viewer={viewer} />;
}
