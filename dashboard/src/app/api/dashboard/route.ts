import { NextResponse } from "next/server";
import { getInfra, getSnapshot } from "@/lib/data";
import { DEFAULT_SETTINGS, type Snapshot } from "@/lib/types";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const CACHE_TTL_MS = Number(process.env.DASHBOARD_CACHE_MS || 10_000);

let cachedSnapshot: { value: Snapshot; at: number } | null = null;
let inflight: Promise<Snapshot> | null = null;

async function loadSnapshot(): Promise<Snapshot> {
  if (!inflight) {
    inflight = getSnapshot()
      .then((snapshot) => {
        // Never cache a hard setup/config error as "fresh" data.
        if (snapshot.configured && !snapshot.error) {
          cachedSnapshot = { value: snapshot, at: Date.now() };
        }
        return snapshot;
      })
      .finally(() => {
        inflight = null;
      });
  }
  return inflight;
}

export async function GET(request: Request) {
  const fresh = new URL(request.url).searchParams.get("fresh") === "1";
  const age = cachedSnapshot ? Date.now() - cachedSnapshot.at : Infinity;

  // Serve a recent snapshot immediately to keep the UI snappy.
  if (!fresh && cachedSnapshot && age < CACHE_TTL_MS) {
    return NextResponse.json(cachedSnapshot.value, {
      headers: {
        "Cache-Control": "private, max-age=5",
        "x-klipr-cache": "hit",
      },
    });
  }

  try {
    const snapshot = await loadSnapshot();
    return NextResponse.json(snapshot, {
      headers: {
        "Cache-Control": "private, max-age=5",
        "x-klipr-cache": fresh ? "fresh" : "miss",
      },
    });
  } catch (error) {
    console.error("[klipr:dashboard] snapshot failed", error);
    if (cachedSnapshot) {
      return NextResponse.json(cachedSnapshot.value, {
        status: 200,
        headers: {
          "Cache-Control": "private, max-age=3",
          "x-klipr-cache": "stale",
        },
      });
    }
    return NextResponse.json(
      {
        configured: false,
        error:
          error instanceof Error
            ? `Could not reach Supabase: ${error.message}`
            : "Could not reach Supabase.",
        settings: { ...DEFAULT_SETTINGS },
        drafts: [],
        ideas: [],
        channels: [],
        brainMemory: [],
        controllerLogs: [],
        youtubeChannel: null,
        infra: getInfra(),
        serverTime: new Date().toISOString(),
      } satisfies Snapshot,
      { status: 200, headers: { "Cache-Control": "no-store" } },
    );
  }
}
