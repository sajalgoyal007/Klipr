import { NextResponse } from "next/server";
import type { SupabaseClient } from "@supabase/supabase-js";
import { errorMessage, hasSupabaseEnv, supabaseAdmin } from "./supabase";

export function jsonError(message: string, status = 400): NextResponse {
  return NextResponse.json({ error: message }, { status });
}

export function handleRouteError(error: unknown, status = 500): NextResponse {
  console.error("[klipr:api]", error);
  const message = errorMessage(error);
  const offline =
    /fetch failed|network|timeout|timed out|aborted|econn|socket|enotfound/i.test(message);
  if (offline) {
    return jsonError(
      "Supabase is temporarily unreachable. The dashboard will retry automatically — please try again in a few seconds.",
      503,
    );
  }
  return jsonError(message, status);
}

export function requireAdmin():
  | { sb: SupabaseClient; error: null }
  | { sb: null; error: NextResponse } {
  if (!hasSupabaseEnv()) {
    return {
      sb: null,
      error: jsonError(
        "Supabase is not configured. Add SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY to dashboard/.env.local.",
        503,
      ),
    };
  }
  try {
    return { sb: supabaseAdmin(), error: null };
  } catch (error) {
    return { sb: null, error: handleRouteError(error) };
  }
}

/**
 * Cron auth: `Authorization: Bearer $CRON_SECRET`, `?secret=...`, or the
 * `x-cron-secret` header. If CRON_SECRET is unset, calls are allowed so local
 * development and self-hosted setups work out of the box.
 */
export function cronAuthorized(request: Request): boolean {
  const secret = process.env.CRON_SECRET;
  if (!secret) return true;
  const header = request.headers.get("authorization") ?? "";
  if (header === `Bearer ${secret}`) return true;
  if (request.headers.get("x-cron-secret") === secret) return true;
  try {
    return new URL(request.url).searchParams.get("secret") === secret;
  } catch {
    return false;
  }
}

export async function readJson<T = Record<string, unknown>>(request: Request): Promise<T> {
  try {
    return (await request.json()) as T;
  } catch {
    throw new Error("Invalid JSON body");
  }
}
