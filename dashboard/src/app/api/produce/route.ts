import { NextResponse } from "next/server";
import { engineApiUrl, hasRemoteEngine } from "@/lib/engine";
import { handleRouteError, jsonError } from "@/lib/route-helpers";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 60;

/** Trigger a remote engine production cycle from the dashboard UI. */
export async function POST(request: Request) {
  if (!hasRemoteEngine()) {
    return jsonError(
      "Set NEXT_PUBLIC_ENGINE_URL to trigger the remote engine. Local production is handled by worker.py.",
      503,
    );
  }

  let ideaId: number | undefined;
  try {
    const body = (await request.json()) as { idea_id?: unknown };
    if (body?.idea_id !== undefined) {
      const value = Number(body.idea_id);
      if (!Number.isInteger(value) || value <= 0) {
        return jsonError("idea_id must be a positive integer");
      }
      ideaId = value;
    }
  } catch {
    // Empty body means "produce the top queued idea".
  }

  try {
    const response = await fetch(engineApiUrl("/produce"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ idea_id: ideaId, background: true }),
      cache: "no-store",
      signal: AbortSignal.timeout(15000),
    });
    const payload = (await response.json().catch(() => ({}))) as Record<string, unknown>;
    if (!response.ok) {
      return NextResponse.json(
        { error: String(payload.error ?? `Engine returned ${response.status}`) },
        { status: response.status },
      );
    }
    return NextResponse.json({ ok: true, ...payload });
  } catch (error) {
    return handleRouteError(error);
  }
}

export async function GET() {
  return jsonError("Use POST to run a production cycle", 405);
}
