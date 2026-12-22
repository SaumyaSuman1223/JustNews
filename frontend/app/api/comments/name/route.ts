import { authedClient, TIMEOUT_MS } from "@/lib/api";
import { asReader, INVALID, settle } from "@/lib/commentRoutes";

/** Choose or change the name shown beside the reader's comments. */
export function PUT(request: Request): Promise<Response> {
  return asReader(request, async (auth, body) => {
    if (typeof body.name !== "string") return INVALID;
    return settle(
      authedClient(auth).PUT("/v1/me/comment-author", {
        body: { display_name: body.name },
        signal: AbortSignal.timeout(TIMEOUT_MS),
      }),
    );
  });
}
