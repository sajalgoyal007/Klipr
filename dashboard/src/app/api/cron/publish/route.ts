import { NextResponse } from "next/server";
import { cronAuthorized, handleRouteError, jsonError } from "@/lib/route-helpers";
import { hasSupabaseEnv } from "@/lib/supabase";
import { publishDueDrafts } from "@/lib/youtube";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 60;

async function publish(request: Request) {
  if (!cronAuthorized(request)) return jsonError("Unauthorized cron request", 401);
  if (!hasSupabaseEnv()) return jsonError("Supabase is not configured", 503);

  try {
    const url = new URL(request.url);
    const requested = Number(url.searchParams.get("limit") ?? 5);
    const limit = Number.isFinite(requested) ? Math.max(1, Math.min(requested, 10)) : 5;
    const result = await publishDueDrafts(limit);
    return NextResponse.json({ ok: true, ...result, at: new Date().toISOString() });
  } catch (err) {
    return handleRouteError(err);
  }
}

export const GET = publish;
export const POST = publish;
