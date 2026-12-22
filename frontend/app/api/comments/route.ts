import { NextResponse } from "next/server";

import { authedClient, TIMEOUT_MS } from "@/lib/api";
import { readComments } from "@/lib/commentReads";
import { asReader, currentAuth, idFrom, INVALID, reply, settle } from "@/lib/commentRoutes";
import { targetFrom } from "@/lib/comments";

/** A page of threads on an article or a story. */
export async function GET(request: Request): Promise<Response> {
  const params = new URL(request.url).searchParams;
  const target = targetFrom(params);
  if (target === null) return reply(INVALID);
  const page = await readComments(await currentAuth(), target, {
    languages: params.get("languages") ?? "",
    sort: params.get("sort") === "newest" ? "newest" : "top",
    cursor: params.get("cursor") ?? undefined,
  });
  return page.ok
    ? NextResponse.json(page.data, { headers: { "cache-control": "private, no-store" } })
    : reply(page);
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
