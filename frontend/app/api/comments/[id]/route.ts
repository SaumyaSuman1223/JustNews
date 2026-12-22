import { authedClient, TIMEOUT_MS } from "@/lib/api";
import { asReader, idFrom, INVALID, settle } from "@/lib/commentRoutes";

type Context = { params: Promise<{ id: string }> };

export function PATCH(request: Request, { params }: Context): Promise<Response> {
  return asReader(request, async (auth, body) => {
    const id = idFrom((await params).id);
    if (id === null || typeof body.body !== "string") return INVALID;
    return settle(
      authedClient(auth).PATCH("/v1/comments/{comment_id}", {
        params: { path: { comment_id: id } },
        body: { body: body.body },
        signal: AbortSignal.timeout(TIMEOUT_MS),
      }),
    );
  });
}

export function DELETE(request: Request, { params }: Context): Promise<Response> {
  return asReader(request, async (auth) => {
    const id = idFrom((await params).id);
    if (id === null) return INVALID;
    return settle(
      authedClient(auth).DELETE("/v1/comments/{comment_id}", {
        params: { path: { comment_id: id } },
        signal: AbortSignal.timeout(TIMEOUT_MS),
      }),
    );
  });
}
