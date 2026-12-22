import { NextResponse } from "next/server";
import { publishDraft } from "@/lib/youtube";
import { nextFreeSlot } from "@/lib/schedule";
import { handleRouteError, jsonError, readJson, requireAdmin } from "@/lib/route-helpers";
import type { Draft } from "@/lib/types";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";
export const maxDuration = 60;

interface DraftPatch {
  title?: unknown;
  description?: unknown;
  tags?: unknown;
  script?: unknown;
  action?: unknown;
  confirmReviewPublish?: unknown;
}

function cleanTags(value: unknown): string[] | null {
  const list = Array.isArray(value)
    ? value
    : typeof value === "string"
      ? value.split(",")
      : null;
  if (!list) return null;
  return Array.from(
    new Set(
      list
        .map((tag) => String(tag).trim().replace(/^#/, ""))
        .filter(Boolean)
        .map((tag) => tag.slice(0, 40)),
    ),
  ).slice(0, 15);
}

export async function PATCH(request: Request, context: { params: Promise<{ id: string }> }) {
  const { sb, error } = requireAdmin();
  if (error) return error;

  const { id } = await context.params;
  const draftId = Number(id);
  if (!Number.isInteger(draftId)) return jsonError("Invalid draft id");

  let body: DraftPatch;
  try {
    body = await readJson<DraftPatch>(request);
  } catch (err) {
    return handleRouteError(err, 400);
  }

  try {
    const { data: existing, error: fetchError } = await sb
      .from("drafts")
      .select("*")
      .eq("id", draftId)
      .maybeSingle();
    if (fetchError) return jsonError(fetchError.message, 500);
    if (!existing) return jsonError("Draft not found", 404);

    const patch: Record<string, unknown> = {};

    if (body.title !== undefined) {
      const title = String(body.title).trim();
      if (!title) return jsonError("Title cannot be empty");
      patch.title = title.slice(0, 100);
    }
    if (body.description !== undefined) {
      patch.description = String(body.description).slice(0, 5000);
    }
    if (body.tags !== undefined) {
      const tags = cleanTags(body.tags);
      if (!tags) return jsonError("tags must be an array or comma-separated string");
      patch.tags = tags;
    }
    if (body.script !== undefined) {
      patch.script = String(body.script).slice(0, 20_000);
    }

    // Persist editable fields first so an immediate publish picks them up.
    let draft = existing as Draft;
    if (Object.keys(patch).length > 0) {
      const { data: updated, error: updateError } = await sb
        .from("drafts")
        .update(patch)
        .eq("id", draftId)
        .select("*")
        .maybeSingle();
      if (updateError) return jsonError(updateError.message, 500);
      draft = (updated ?? draft) as Draft;
    }

    const action = typeof body.action === "string" ? body.action : null;
    if (!action) {
      if (Object.keys(patch).length === 0) return jsonError("No changes provided");
      return NextResponse.json({ draft });
    }

    if (draft.status === "posted" && action !== "restore") {
      return jsonError("This draft is already posted to YouTube", 409);
    }

    if (action === "approve") {
      const { data: settings, error: settingsError } = await sb
        .from("settings")
        .select("posting_slots")
        .eq("id", 1)
        .maybeSingle();
      if (settingsError) return jsonError(settingsError.message, 500);

      const { data: occupiedRows, error: occupiedError } = await sb
        .from("drafts")
        .select("id, scheduled_for")
        .in("status", ["scheduled", "approved", "posted"])
        .not("scheduled_for", "is", null)
        .gte("scheduled_for", new Date().toISOString())
        .neq("id", draftId);
      if (occupiedError) return jsonError(occupiedError.message, 500);

      const slot = nextFreeSlot(
        (settings?.posting_slots as string[] | undefined) ?? ["10:00", "13:00", "16:30", "19:30", "22:00"],
        (occupiedRows ?? []).map((row) => row.scheduled_for as string | null),
      );

      const { data: updated, error: updateError } = await sb
        .from("drafts")
        .update({ status: "scheduled", scheduled_for: slot.toISOString() })
        .eq("id", draftId)
        .select("*")
        .maybeSingle();
      if (updateError) return jsonError(updateError.message, 500);
      return NextResponse.json({ draft: updated, scheduled_for: slot.toISOString() });
    }

    if (action === "post_now") {
      const meta = ((draft as Draft & { metadata?: Record<string, unknown> }).metadata ?? {}) as Record<string, unknown>;
      const reviewOnly = draft.status === "review" || meta.review_required === true || String(meta.review_required).toLowerCase() === "true";
      if (reviewOnly && body.confirmReviewPublish !== true) {
        return jsonError("Review-only draft requires confirmReviewPublish=true before manual publish", 409);
      }
      const { draft: posted, videoId, watchUrl } = await publishDraft(sb, {
        ...draft,
        scheduled_for: draft.scheduled_for ?? new Date().toISOString(),
      }, { manualOverride: reviewOnly && body.confirmReviewPublish === true, caller: "dashboard_post_now" });
      return NextResponse.json({ draft: posted, published: { videoId, watchUrl } });
    }

    if (action === "reject") {
      const { data: updated, error: updateError } = await sb
        .from("drafts")
        .update({ status: "rejected", scheduled_for: null })
        .eq("id", draftId)
        .select("*")
        .maybeSingle();
      if (updateError) return jsonError(updateError.message, 500);
      return NextResponse.json({ draft: updated });
    }

    if (action === "restore") {
      const { data: updated, error: updateError } = await sb
        .from("drafts")
        .update({ status: "waiting_ok", scheduled_for: null })
        .eq("id", draftId)
        .select("*")
        .maybeSingle();
      if (updateError) return jsonError(updateError.message, 500);
      return NextResponse.json({ draft: updated });
    }

    return jsonError(`Unknown action '${action}'`);
  } catch (err) {
    return handleRouteError(err);
  }
}
