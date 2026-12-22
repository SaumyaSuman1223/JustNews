import "server-only";

import { cache } from "react";

import { isSupabaseConfigured } from "@/lib/supabase/config";
import { createServerSupabaseClient } from "@/lib/supabase/server";

export interface Session {
  userId: string;
  email: string | null;
  /** Forwarded as the API's bearer token - the API verifies it itself. */
  accessToken: string;
}

/**
 * The signed-in reader, or `null` for anonymous - never throws. Every route
 * that needs auth checks this and degrades to a sign-in prompt rather than
 * assuming a session exists.
 *
 * The token's signature is checked here against Supabase's published keys,
 * which `getClaims` keeps in memory, so a request makes no trip to the auth
 * server (ADR 0014). `getSession` alone would trust whatever a client sent.
 *
 * Once per request, however many layouts and pages ask.
 */
export const getSession = cache(async function getSession(): Promise<Session | null> {
  if (!isSupabaseConfigured) return null;
  try {
    const supabase = await createServerSupabaseClient();
    const { data: sessionData } = await supabase.auth.getSession();
    const accessToken = sessionData.session?.access_token;
    if (!accessToken) return null;
    const { data, error } = await supabase.auth.getClaims(accessToken);
    if (error || !data) return null;
    return { userId: data.claims.sub, email: data.claims.email ?? null, accessToken };
  } catch {
    return null;
  }
});
