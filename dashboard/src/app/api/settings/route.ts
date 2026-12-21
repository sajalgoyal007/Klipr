import { NextResponse } from "next/server";
import { normalizeSlots } from "@/lib/schedule";
import { handleRouteError, jsonError, readJson, requireAdmin } from "@/lib/route-helpers";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

interface SettingsBody {
  mode?: unknown;
  daily_limit?: unknown;
  auto_publish?: unknown;
  v2_auto_publish?: unknown;
  posting_slots?: unknown;
  video_mode?: unknown;
  disconnect_youtube?: unknown;
}

export async function PATCH(request: Request) {
  const { sb, error } = requireAdmin();
  if (error) return error;

  let body: SettingsBody;
  try {
    body = await readJson<SettingsBody>(request);
  } catch (err) {
    return handleRouteError(err, 400);
  }

  const patch: Record<string, unknown> = {};
  if (body.auto_publish !== undefined) {
    if (typeof body.auto_publish !== "boolean") return jsonError("auto_publish must be a boolean");
    patch.auto_publish = body.auto_publish;
  }
  if (body.v2_auto_publish !== undefined) {
    if (typeof body.v2_auto_publish !== "boolean") return jsonError("v2_auto_publish must be a boolean");
    patch.v2_auto_publish = body.v2_auto_publish;
  }

  if (body.mode !== undefined) {
    if (body.mode !== "ask_first" && body.mode !== "autopilot") {
      return jsonError("mode must be 'ask_first' or 'autopilot'");
    }
    patch.mode = body.mode;
  }

  if (body.daily_limit !== undefined) {
    const limit = Number(body.daily_limit);
    if (!Number.isInteger(limit) || limit < 1 || limit > 8) {
      return jsonError("daily_limit must be an integer between 1 and 8");
    }
    patch.daily_limit = limit;
  }

  if (body.posting_slots !== undefined) {
    const slots = normalizeSlots(body.posting_slots);
    if (slots.length === 0) return jsonError("posting_slots must contain at least one HH:MM slot");
    if (slots.length > 8) return jsonError("At most 8 posting slots are allowed");
    patch.posting_slots = slots;
  }

  if (body.video_mode !== undefined) {
    if (
      body.video_mode !== "cinematic" &&
      body.video_mode !== "animated_2d" &&
      body.video_mode !== "motion_graphics"
    ) {
      return jsonError(
        "video_mode must be 'cinematic', 'animated_2d' or 'motion_graphics'",
      );
    }
    patch.video_mode = body.video_mode;
  }

  if (body.disconnect_youtube === true) {
    patch.youtube_connected = false;
    patch.youtube_tokens = {};
    patch.youtube_oauth_json = {};
  }

  if (Object.keys(patch).length === 0) {
    return jsonError("No supported settings were provided");
  }

  try {
    const { data, error: updateError } = await sb
      .from("settings")
      .update(patch)
      .eq("id", 1)
      .select("id,mode,daily_limit,auto_publish,v2_auto_publish,posting_slots,video_mode,youtube_connected,updated_at")
      .maybeSingle();
    if (updateError) {
      if (/video_mode/i.test(updateError.message)) {
        return jsonError(
          "The settings table has no video_mode column. Run supabase/migration_v4.sql, then retry.",
          500,
        );
      }
      return jsonError(updateError.message, 500);
    }
    if (!data) return jsonError("Settings row not found. Run supabase/schema.sql first.", 500);

    const { youtube_tokens: _tokens, youtube_oauth_json: _oauth, ...safe } = data as Record<string, unknown>;
    return NextResponse.json({ settings: safe });
  } catch (err) {
    return handleRouteError(err);
  }
}
