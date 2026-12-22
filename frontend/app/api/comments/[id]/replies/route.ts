import { authedClient, publicClient, TIMEOUT_MS } from "@/lib/api";
import { currentAuth, idFrom, INVALID, reply, settle } from "@/lib/commentRoutes";

type Context = { params: Promise<{ id: string }> };

export async function GET(request: Request, { params }: Context): Promise<Response> {
  const id = idFrom((await params).id);
  if (id === null) return reply(INVALID);
  const query = new URL(request.url).searchParams;
  const auth = await currentAuth();
  return reply(
    await settle(
      (auth ? authedClient(auth) : publicClient()).GET("/v1/comments/{comment_id}/replies", {
        params: {
          path: { comment_id: id },
          query: {
            languages: query.get("languages") ?? "",
            cursor: query.get("cursor") ?? undefined,
          },
        },
        signal: AbortSignal.timeout(TIMEOUT_MS),
      }),
    ),
  );
}
