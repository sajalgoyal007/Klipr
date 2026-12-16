import { NextResponse } from "next/server";
import { engineApiUrl, hasRemoteEngine } from "@/lib/engine";
import { jsonError } from "@/lib/route-helpers";

export const dynamic = "force-dynamic";
export async function POST() {
  if (!hasRemoteEngine()) return jsonError("Configure NEXT_PUBLIC_ENGINE_URL to run autopilot.", 503);
  try {
    const response = await fetch(engineApiUrl("/autopilot"), {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ background: true }), cache: "no-store", signal: AbortSignal.timeout(15000),
    });
    return NextResponse.json(await response.json(), { status: response.status });
  } catch {
    return jsonError("Engine unreachable. Check its heartbeat and retry.", 503);
  }
}
