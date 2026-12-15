import { NextResponse } from "next/server";
import { handleRouteError, jsonError, readJson, requireAdmin } from "@/lib/route-helpers";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

interface ChannelPatch {
  active?: unknown;
}

export async function PATCH(request: Request, context: { params: Promise<{ id: string }> }) {
  const { sb, error } = requireAdmin();
  if (error) return error;

  const { id } = await context.params;
  const rowId = Number(id);
  if (!Number.isInteger(rowId)) return jsonError("Invalid channel id");

  let body: ChannelPatch;
  try {
    body = await readJson<ChannelPatch>(request);
  } catch (err) {
    return handleRouteError(err, 400);
  }

  if (typeof body.active !== "boolean") return jsonError("active must be a boolean");

  try {
    const { data, error: updateError } = await sb
      .from("channels_to_watch")
      .update({ active: body.active })
      .eq("id", rowId)
      .select("*")
      .maybeSingle();
    if (updateError) return jsonError(updateError.message, 500);
    if (!data) return jsonError("Channel not found", 404);
    return NextResponse.json({ channel: data });
  } catch (err) {
    return handleRouteError(err);
  }
}

export async function DELETE(_request: Request, context: { params: Promise<{ id: string }> }) {
  const { sb, error } = requireAdmin();
  if (error) return error;

  const { id } = await context.params;
  const rowId = Number(id);
  if (!Number.isInteger(rowId)) return jsonError("Invalid channel id");

  try {
    const { error: deleteError } = await sb.from("channels_to_watch").delete().eq("id", rowId);
    if (deleteError) return jsonError(deleteError.message, 500);
    return NextResponse.json({ ok: true });
  } catch (err) {
    return handleRouteError(err);
  }
}
