import { authedClient, TIMEOUT_MS } from "@/lib/api";
import { asReader, idFrom, INVALID, settle } from "@/lib/commentRoutes";
import { REPORT_REASONS } from "@/lib/comments";

type Context = { params: Promise<{ id: string }> };

export function POST(request: Request, { params }: Context): Promise<Response> {
  return asReader(request, async (auth, body) => {
    const id = idFrom((await params).id);
    const reason = REPORT_REASONS.find((known) => known === body.reason);
    if (id === null || reason === undefined) return INVALID;
    return settle(
      authedClient(auth).POST("/v1/comments/{comment_id}/report", {
        params: { path: { comment_id: id } },
        body: { reason },
        signal: AbortSignal.timeout(TIMEOUT_MS),
      }),
    );
  });
}
