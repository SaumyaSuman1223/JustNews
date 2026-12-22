import { authedClient, TIMEOUT_MS } from "@/lib/api";
import { asReader, idFrom, INVALID, settle } from "@/lib/commentRoutes";

type Context = { params: Promise<{ id: string }> };

async function handle(request: Request, { params }: Context, like: boolean): Promise<Response> {
  return asReader(request, async (auth) => {
    const id = idFrom((await params).id);
    if (id === null) return INVALID;
    const init = {
      params: { path: { comment_id: id } },
      signal: AbortSignal.timeout(TIMEOUT_MS),
    };
    const client = authedClient(auth);
    return settle(
      like
        ? client.PUT("/v1/comments/{comment_id}/like", init)
        : client.DELETE("/v1/comments/{comment_id}/like", init),
    );
  });
}

export function PUT(request: Request, context: Context): Promise<Response> {
  return handle(request, context, true);
}

export function DELETE(request: Request, context: Context): Promise<Response> {
  return handle(request, context, false);
}
