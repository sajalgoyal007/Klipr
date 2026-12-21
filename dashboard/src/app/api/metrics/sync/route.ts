import { NextResponse } from "next/server";
import { handleRouteError, jsonError } from "@/lib/route-helpers";
import { syncYouTubeStats } from "@/lib/youtube";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 60;

/** Refresh live YouTube stats via OAuth. Never publishes or modifies drafts beyond metrics. */
export async function POST(request: Request) {
  try {
    let force = false;
    try {
      const body = (await request.json()) as { force?: unknown };
      force = body?.force === true;
    } catch {
      // Empty body is valid; default to the 15-minute safe refresh.
    }
    const result = await syncYouTubeStats(force);
    return NextResponse.json({ ok: true, ...result, at: new Date().toISOString() });
  } catch (err) {
    return handleRouteError(err);
  }
}

export async function GET() {
  return jsonError("Use POST to sync YouTube stats", 405);
}
