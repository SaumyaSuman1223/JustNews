import "server-only";

import { authedClient, publicClient, TIMEOUT_MS, type AuthContext } from "@/lib/api";
import { settle } from "@/lib/commentRoutes";
import type {
  CommentPage,
  CommentSort,
  CommentTarget,
  CommentViewer,
  Outcome,
} from "@/lib/comments";

/** A page of threads. A 404 also means comments are switched off. */
export function readComments(
  auth: AuthContext | null,
  target: CommentTarget,
  query: { languages: string; sort: CommentSort; cursor?: string },
): Promise<Outcome<CommentPage>> {
  const client = auth ? authedClient(auth) : publicClient();
  const signal = AbortSignal.timeout(TIMEOUT_MS);
  return settle(
    target.kind === "article"
      ? client.GET("/v1/articles/{article_id}/comments", {
          params: { path: { article_id: target.id }, query },
          signal,
        })
      : client.GET("/v1/stories/{story_id}/comments", {
          params: { path: { story_id: target.id }, query },
          signal,
        }),
  );
}

/** Who a signed-in reader is in a conversation: their name, their own
 * comments, their likes. */
export async function readViewer(
  auth: AuthContext,
  target: CommentTarget,
): Promise<Outcome<CommentViewer>> {
  const client = authedClient(auth);
  const signal = AbortSignal.timeout(TIMEOUT_MS);
  const mine = await settle(
    target.kind === "article"
      ? client.GET("/v1/articles/{article_id}/comments/mine", {
          params: { path: { article_id: target.id } },
          signal,
        })
      : client.GET("/v1/stories/{story_id}/comments/mine", {
          params: { path: { story_id: target.id } },
          signal,
        }),
  );
  if (!mine.ok) return mine;
  return {
    ok: true,
    data: {
      name: mine.data.author.display_name,
      blocked: mine.data.author.blocked,
      comments: mine.data.comments,
      likedIds: mine.data.liked_ids,
    },
  };
}
