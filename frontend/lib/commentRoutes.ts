import "server-only";

import { NextResponse } from "next/server";

import type { AuthContext } from "@/lib/api";
import { getBrowsingSessionId } from "@/lib/browsingSession";
import type { Outcome } from "@/lib/comments";
import { isSameOrigin } from "@/lib/sameOrigin";
import { getSession } from "@/lib/session";

/** An API call's result, with a timeout or refused connection as a 504. */
export async function settle<T>(
  call: Promise<{ data?: T; error?: unknown; response: Response }>,
): Promise<Outcome<T>> {
  try {
    const { data, error, response } = await call;
    if (response.ok) return { ok: true, data: data as T };
    const envelope = error as { error?: { details?: { limit?: string } } } | undefined;
    return { ok: false, status: response.status, limit: envelope?.error?.details?.limit };
  } catch {
    return { ok: false, status: 504 };
  }
}

export function reply(outcome: Outcome<unknown>): Response {
  return outcome.ok
    ? NextResponse.json(outcome.data ?? { ok: true })
    : NextResponse.json({ limit: outcome.limit }, { status: outcome.status });
}

export async function currentAuth(): Promise<AuthContext | null> {
  const session = await getSession();
  if (!session) return null;
  return { accessToken: session.accessToken, sessionId: await getBrowsingSessionId() };
}

/** Runs a signed-in reader's request to change something. */
export async function asReader(
  request: Request,
  run: (auth: AuthContext, body: Record<string, unknown>) => Promise<Outcome<unknown>>,
): Promise<Response> {
  if (!isSameOrigin(request)) return NextResponse.json({}, { status: 403 });
  const auth = await currentAuth();
  if (!auth) return NextResponse.json({}, { status: 401 });
  const parsed: unknown = await request.json().catch(() => null);
  const body = parsed && typeof parsed === "object" ? (parsed as Record<string, unknown>) : {};
  return reply(await run(auth, body));
}

/** A positive whole number, or null. */
export function idFrom(value: unknown): number | null {
  const id = Number(value);
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}

export const INVALID: Outcome<never> = { ok: false, status: 422 };
