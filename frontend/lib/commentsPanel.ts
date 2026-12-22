"use client";

import {
  fetchComments,
  fetchViewer,
  type CommentPage,
  type CommentTarget,
  type CommentViewer,
  type Outcome,
} from "@/lib/comments";

/** What a card hands the panel to open its conversation in place. */
export interface PanelRequest {
  target: CommentTarget;
  /** The article a new comment belongs to. */
  postTo: number;
  title: string;
  /** The page whose comments these are, for "open the full page". */
  href: string;
  onTotal: (total: number) => void;
}

export interface Conversation {
  page: Promise<Outcome<CommentPage>>;
  /** Null when signed out. */
  viewer: Promise<Outcome<CommentViewer>> | null;
}

interface Host {
  languages: string;
  signedIn: boolean;
  /** Fetches the code that shows a conversation. */
  prepare: () => void;
  open: (request: PanelRequest) => void;
}

/** How long a conversation fetched on hover may be shown. */
const WARM_MS = 15_000;

let host: Host | null = null;
let warm: { key: string; at: number; conversation: Conversation } | null = null;

/** The panel, once it is on the page. Returns how to take it away. */
export function hostPanel(next: Host): () => void {
  host = next;
  return () => {
    if (host === next) host = null;
  };
}

/** False when there is no panel to open; the link then goes to the page. */
export function openPanel(request: PanelRequest): boolean {
  host?.open(request);
  return host !== null;
}

/** Fetches a conversation before it is asked for, or returns the one that a
 * pointer over the button has already started. */
export function conversationFor(target: CommentTarget): Conversation | null {
  if (!host) return null;
  const key = `${target.kind}:${target.id}`;
  if (warm?.key !== key || Date.now() - warm.at > WARM_MS) {
    host.prepare();
    warm = {
      key,
      at: Date.now(),
      conversation: {
        page: fetchComments(target, { languages: host.languages, sort: "top" }),
        viewer: host.signedIn ? fetchViewer(target) : null,
      },
    };
  }
  return warm.conversation;
}

/** So that opening it again shows what the reader has just changed. */
export function forgetConversation(): void {
  warm = null;
}
