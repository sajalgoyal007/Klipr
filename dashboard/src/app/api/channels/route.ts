import { NextResponse } from "next/server";
import { handleRouteError, jsonError, readJson, requireAdmin } from "@/lib/route-helpers";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

interface ChannelBody {
  channel_id?: unknown;
  channel_name?: unknown;
  niche?: unknown;
  avg_views?: unknown;
}

/** Accept a raw UC… id, a /channel/UC… URL, or a channel_id query string. */
function extractChannelId(input: string): string | null {
  const value = input.trim();
  if (/^UC[A-Za-z0-9_-]{20,}$/.test(value)) return value;
  const match = value.match(/(?:channel\/|channel_id=)(UC[A-Za-z0-9_-]{20,})/);
  return match?.[1] ?? null;
}

export async function GET() {
  const { sb, error } = requireAdmin();
  if (error) return error;
  const { data, error: queryError } = await sb
    .from("channels_to_watch")
    .select("*")
    .order("created_at", { ascending: false });
  if (queryError) return jsonError(queryError.message, 500);
  return NextResponse.json({ channels: data ?? [] });
}

export async function POST(request: Request) {
  const { sb, error } = requireAdmin();
  if (error) return error;

  let body: ChannelBody;
  try {
    body = await readJson<ChannelBody>(request);
  } catch (err) {
    return handleRouteError(err, 400);
  }

  const rawId = typeof body.channel_id === "string" ? body.channel_id : "";
  const channelId = extractChannelId(rawId);
  if (!channelId) {
    return jsonError(
      "Enter a YouTube channel ID starting with UC (YouTube → Settings → Advanced settings), not a @handle.",
    );
  }

  const avgViews = Number(body.avg_views ?? 1000);
  if (!Number.isFinite(avgViews) || avgViews < 1 || avgViews > 1_000_000_000) {
    return jsonError("avg_views must be a positive number");
  }

  const payload = {
    channel_id: channelId,
    channel_name:
      typeof body.channel_name === "string" && body.channel_name.trim()
        ? body.channel_name.trim().slice(0, 120)
        : null,
    niche:
      typeof body.niche === "string" && body.niche.trim() ? body.niche.trim().slice(0, 80) : null,
    avg_views: Math.round(avgViews),
    active: true,
  };

  try {
    const { data, error: upsertError } = await sb
      .from("channels_to_watch")
      .upsert(payload, { onConflict: "channel_id" })
      .select("*")
      .maybeSingle();
    if (upsertError) return jsonError(upsertError.message, 500);
    return NextResponse.json({ channel: data }, { status: 201 });
  } catch (err) {
    return handleRouteError(err);
  }
}
