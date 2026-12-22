import { NextResponse } from "next/server";

import { authedClient, publicClient, TIMEOUT_MS } from "@/lib/api";
import { asReader, currentAuth, idFrom, INVALID, reply, settle } from "@/lib/commentRoutes";
import type { CommentsResponse } from "@/lib/comments";

/**
 * A page of threads on an article or a story, and on the first page who is
 * reading: their name, their own comments, their likes. A 404 also means
 * comments are switched off, and the section then shows nothing at all.
 */
export async function GET(request: Request): Promise<Response> {
  const params = new URL(request.url).searchParams;
  const kind = params.get("kind");
  const id = idFrom(params.get("id"));
  if (id === null || (kind !== "article" && kind !== "story")) return reply(INVALID);
  const auth = await currentAuth();
  const client = auth ? authedClient(auth) : publicClient();
  const cursor = params.get("cursor") ?? undefined;
  const query = {
    languages: params.get("languages") ?? "",
    sort: params.get("sort") === "newest" ? ("newest" as const) : ("top" as const),
    cursor,
  };
  const signal = AbortSignal.timeout(TIMEOUT_MS);
  const wantsViewer = auth !== null && cursor === undefined;

  const [page, mine, author] = await Promise.all([
    settle(
      kind === "article"
        ? client.GET("/v1/articles/{article_id}/comments", {
            params: { path: { article_id: id }, query },
            signal,
          })
        : client.GET("/v1/stories/{story_id}/comments", {
            params: { path: { story_id: id }, query },
            signal,
          }),
    ),
    wantsViewer
      ? settle(
          kind === "article"
            ? client.GET("/v1/articles/{article_id}/comments/mine", {
                params: { path: { article_id: id } },
                signal,
              })
            : client.GET("/v1/stories/{story_id}/comments/mine", {
                params: { path: { story_id: id } },
                signal,
              }),
        )
      : null,
    wantsViewer ? settle(client.GET("/v1/me/comment-author", { signal })) : null,
  ]);
  if (!page.ok) return reply(page);
  // Without these the section would ask a named writer for a new name.
  if (mine && !mine.ok) return reply(mine);
  if (author && !author.ok) return reply(author);

  const body: CommentsResponse = {
    page: page.data,
    viewer:
      mine && author
        ? {
            name: author.data.display_name,
            blocked: author.data.blocked,
            comments: mine.data.comments,
            likedIds: mine.data.liked_ids,
          }
        : null,
  };
  return NextResponse.json(body, { headers: { "cache-control": "private, no-store" } });
}

export function POST(request: Request): Promise<Response> {
  return asReader(request, async (auth, body) => {
    const articleId = idFrom(body.articleId);
    const replyToId = body.replyToId == null ? null : idFrom(body.replyToId);
    if (articleId === null || typeof body.body !== "string" || typeof body.language !== "string") {
      return INVALID;
    }
    return settle(
      authedClient(auth).POST("/v1/articles/{article_id}/comments", {
        params: { path: { article_id: articleId } },
        body: { body: body.body, language: body.language, reply_to_id: replyToId },
        signal: AbortSignal.timeout(TIMEOUT_MS),
      }),
    );
  });
}
