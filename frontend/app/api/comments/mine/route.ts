import { NextResponse } from "next/server";

import { readViewer } from "@/lib/commentReads";
import { currentAuth, INVALID, reply } from "@/lib/commentRoutes";
import { targetFrom } from "@/lib/comments";

/** The signed-in reader's own part of a conversation, apart from the list so
 * that the list, which is shared and cached, never waits for it. */
export async function GET(request: Request): Promise<Response> {
  const target = targetFrom(new URL(request.url).searchParams);
  if (target === null) return reply(INVALID);
  const auth = await currentAuth();
  if (!auth) return reply({ ok: false, status: 401 });
  const viewer = await readViewer(auth, target);
  return viewer.ok
    ? NextResponse.json(viewer.data, { headers: { "cache-control": "private, no-store" } })
    : reply(viewer);
}
