/** What the comment section and its route handlers agree on. */
import type { components } from "@justnews/api-client";

export type CommentView = components["schemas"]["CommentOut"];
export type OwnComment = components["schemas"]["OwnCommentOut"];
export type CommentPage = components["schemas"]["CommentPageOut"];
export type ReportReason = components["schemas"]["CommentReportIn"]["reason"];
export type CommentSort = "top" | "newest";

/** What the rules page says is removed. A removal always names one. */
export const REMOVAL_REASONS = ["spam", "abuse", "hate", "false", "private", "illegal"] as const;
export type RemovalReason = (typeof REMOVAL_REASONS)[number];
export const REPORT_REASONS: ReportReason[] = [...REMOVAL_REASONS, "other"];
export const MAX_COMMENT_LENGTH = 2000;

export interface CommentTarget {
  kind: "article" | "story";
  id: number;
}

/** What a list request names, or null when it names nothing. */
export function targetFrom(params: URLSearchParams): CommentTarget | null {
  const kind = params.get("kind");
  const id = Number(params.get("id"));
  if ((kind !== "article" && kind !== "story") || !Number.isSafeInteger(id) || id < 1) return null;
  return { kind, id };
}

/** The signed-in reader, as the section needs them. */
export interface CommentViewer {
  name: string | null;
  blocked: boolean;
  comments: OwnComment[];
  likedIds: number[];
}

export type Outcome<T> = { ok: true; data: T } | { ok: false; status: number; limit?: string };

/** One request from the browser to our own route handlers. Status 0 is a
 * request that never got an answer. */
export async function callComments<T>(
  path: string,
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE" = "GET",
  body?: unknown,
): Promise<Outcome<T>> {
  try {
    const response = await fetch(`/api/comments${path}`, {
      method,
      headers: body === undefined ? undefined : { "content-type": "application/json" },
      body: body === undefined ? undefined : JSON.stringify(body),
      // What is shown as done must reach us even if the tab closes now.
      keepalive: method !== "GET",
    });
    const payload = await response.json().catch(() => null);
    if (response.ok) return { ok: true, data: payload as T };
    return { ok: false, status: response.status, limit: payload?.limit };
  } catch {
    return { ok: false, status: 0 };
  }
}

export function fetchComments(
  target: CommentTarget,
  query: { languages: string; sort: CommentSort; cursor?: string | null },
): Promise<Outcome<CommentPage>> {
  const params = new URLSearchParams({
    kind: target.kind,
    id: String(target.id),
    sort: query.sort,
    languages: query.languages,
    ...(query.cursor ? { cursor: query.cursor } : {}),
  });
  return callComments<CommentPage>(`?${params}`);
}

export function fetchViewer(target: CommentTarget): Promise<Outcome<CommentViewer>> {
  const params = new URLSearchParams({ kind: target.kind, id: String(target.id) });
  return callComments<CommentViewer>(`/mine?${params}`);
}

/** The language a comment is filed under: Hindi when it is written in
 * Devanagari, whatever the page is in, and otherwise the page's. */
export function commentLanguage(body: string, locale: string): string {
  const devanagari = body.match(/[\u0900-\u097f]/g)?.length ?? 0;
  const latin = body.match(/\p{Script=Latin}/gu)?.length ?? 0;
  return devanagari > latin ? "hi" : locale;
}
