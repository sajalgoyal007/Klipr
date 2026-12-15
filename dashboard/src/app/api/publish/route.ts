import { NextResponse } from "next/server";
import { handleRouteError, jsonError } from "@/lib/route-helpers";
import { publishDueDrafts } from "@/lib/youtube";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 60;

/** Dashboard-triggered publish cycle ("Post due drafts now"). */
export async function POST() {
  try {
    const result = await publishDueDrafts(5);
    return NextResponse.json({ ok: true, ...result, at: new Date().toISOString() });
  } catch (err) {
    return handleRouteError(err);
  }
}

export async function GET() {
  return jsonError("Use POST to run a publish cycle", 405);
}
