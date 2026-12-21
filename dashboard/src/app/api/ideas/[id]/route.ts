import { NextResponse } from "next/server";
import { handleRouteError, jsonError, readJson, requireAdmin } from "@/lib/route-helpers";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

interface IdeaPatch {
  action?: unknown;
  video_mode?: unknown;
}

export async function PATCH(request: Request, context: { params: Promise<{ id: string }> }) {
  const { sb, error } = requireAdmin();
  if (error) return error;

  const { id } = await context.params;
  const ideaId = Number(id);
  if (!Number.isInteger(ideaId)) return jsonError("Invalid idea id");

  let body: IdeaPatch;
  try {
    body = await readJson<IdeaPatch>(request);
  } catch (err) {
    return handleRouteError(err, 400);
  }

  if (body.action !== "generate" && body.action !== "requeue" && body.action !== "skip") {
    return jsonError("Unknown action. Use 'generate', 'requeue' or 'skip'.");
  }

  let videoMode: string | undefined;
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
    videoMode = body.video_mode;
  }

  try {
    const { data: idea, error: fetchError } = await sb
      .from("viral_ideas")
      .select("*")
      .eq("id", ideaId)
      .maybeSingle();
    if (fetchError) return jsonError(fetchError.message, 500);
    if (!idea) return jsonError("Idea not found", 404);
    if (idea.status === "processing") return jsonError("This idea is already being produced", 409);
    if (idea.status === "completed") return jsonError("This idea already has a draft", 409);

    const patch: Record<string, unknown> =
      body.action === "skip"
        ? { status: "skipped", skip_reason: "Skipped from the Queue & Diagnostics deck" }
        : {
            status: "queued",
            skip_reason: null,
            video_mode:
              videoMode ??
              (idea.video_mode === "animated_2d" || idea.video_mode === "motion_graphics"
                ? idea.video_mode
                : "cinematic"),
          };

    let { data, error: updateError } = await sb
      .from("viral_ideas")
      .update(patch)
      .eq("id", ideaId)
      .select("*")
      .maybeSingle();

    // Older databases without migration_v4: keep queueing, just without a mode.
    if (updateError && /video_mode/i.test(updateError.message)) {
      delete patch.video_mode;
      ({ data, error: updateError } = await sb
        .from("viral_ideas")
        .update(patch)
        .eq("id", ideaId)
        .select("*")
        .maybeSingle());
    }
    if (updateError) return jsonError(updateError.message, 500);

    return NextResponse.json({ idea: data });
  } catch (err) {
    return handleRouteError(err);
  }
}
