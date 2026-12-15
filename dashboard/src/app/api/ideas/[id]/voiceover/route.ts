import { NextResponse } from "next/server";
import { handleRouteError, jsonError, requireAdmin } from "@/lib/route-helpers";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const BUCKET = "voiceovers";
const MAX_BYTES = 20 * 1024 * 1024; // 20 MB — matches the storage bucket limit.

// Extension → canonical MIME type. Browsers sometimes send an empty or generic
// type for audio uploads, so the extension is the source of truth.
const AUDIO_TYPES: Record<string, string> = {
  ".mp3": "audio/mpeg",
  ".wav": "audio/wav",
  ".m4a": "audio/mp4",
  ".ogg": "audio/ogg",
  ".flac": "audio/flac",
};

const MIGRATION_HINT =
  "Voiceover uploads need supabase/migration_v5.sql (adds the voiceovers bucket and viral_ideas.voiceover_url). Run it in the Supabase SQL Editor, then retry.";

function suffixOf(name: string): string {
  const match = /\.[a-z0-9]+$/i.exec(name || "");
  return match ? match[0].toLowerCase() : "";
}

/** Extract the object path from a Supabase public storage URL. */
function storagePath(url: string): string | null {
  const marker = `/storage/v1/object/public/${BUCKET}/`;
  const index = url.indexOf(marker);
  if (index === -1) return null;
  const path = url.slice(index + marker.length).split("?")[0];
  try {
    return decodeURIComponent(path) || null;
  } catch {
    return path || null;
  }
}

export async function POST(request: Request, context: { params: Promise<{ id: string }> }) {
  const { sb, error } = requireAdmin();
  if (error) return error;

  const { id } = await context.params;
  const ideaId = Number(id);
  if (!Number.isInteger(ideaId)) return jsonError("Invalid idea id");

  let form: FormData;
  try {
    form = await request.formData();
  } catch {
    return jsonError("Expected a multipart form with a 'voiceover' file");
  }

  // Avoid `instanceof File`: some Node 18 runtimes expose a different File
  // class than the one undici's FormData returns. A Blob-like object is enough.
  const entry = form.get("voiceover");
  if (!entry || typeof entry === "string" || typeof entry.arrayBuffer !== "function") {
    return jsonError("No voiceover file was uploaded");
  }
  const file = entry as File;
  if (file.size === 0) return jsonError("The uploaded voiceover is empty");
  if (file.size > MAX_BYTES) return jsonError("Voiceover must be 20 MB or smaller");

  const suffix = suffixOf(file.name);
  const contentType = AUDIO_TYPES[suffix];
  if (!contentType) {
    return jsonError("Upload an .mp3, .wav, .m4a, .ogg or .flac voiceover");
  }

  try {
    const { data: idea, error: fetchError } = await sb
      .from("viral_ideas")
      .select("id, status, video_mode, voiceover_url")
      .eq("id", ideaId)
      .maybeSingle();
    if (fetchError) {
      if (/voiceover_url/i.test(fetchError.message)) return jsonError(MIGRATION_HINT, 409);
      return jsonError(fetchError.message, 500);
    }
    if (!idea) return jsonError("Idea not found", 404);
    if (idea.status === "processing") return jsonError("This idea is already being produced", 409);
    if (idea.status === "completed") return jsonError("This idea already has a draft", 409);

    const path = `${ideaId}/voiceover-${Date.now()}${suffix}`;
    const bytes = new Uint8Array(await file.arrayBuffer());
    const { error: uploadError } = await sb.storage
      .from(BUCKET)
      .upload(path, bytes, { contentType, upsert: false });
    if (uploadError) {
      if (/bucket/i.test(uploadError.message)) return jsonError(MIGRATION_HINT, 409);
      return jsonError(`Voiceover upload failed: ${uploadError.message}`, 500);
    }

    const { data: publicUrl } = sb.storage.from(BUCKET).getPublicUrl(path);

    const { data: updated, error: updateError } = await sb
      .from("viral_ideas")
      .update({ voiceover_url: publicUrl.publicUrl })
      .eq("id", ideaId)
      .select("*")
      .maybeSingle();
    if (updateError) {
      if (/voiceover_url/i.test(updateError.message)) return jsonError(MIGRATION_HINT, 409);
      // Roll back the orphaned upload so storage does not leak files.
      await sb.storage.from(BUCKET).remove([path]);
      return jsonError(updateError.message, 500);
    }

    // Best-effort cleanup of the previous voiceover for this idea.
    const previous = storagePath(String(idea.voiceover_url ?? ""));
    if (previous && previous !== path) {
      await sb.storage.from(BUCKET).remove([previous]);
    }

    return NextResponse.json({ idea: updated, voiceover_url: publicUrl.publicUrl });
  } catch (err) {
    return handleRouteError(err);
  }
}

export async function DELETE(_request: Request, context: { params: Promise<{ id: string }> }) {
  const { sb, error } = requireAdmin();
  if (error) return error;

  const { id } = await context.params;
  const ideaId = Number(id);
  if (!Number.isInteger(ideaId)) return jsonError("Invalid idea id");

  try {
    const { data: idea, error: fetchError } = await sb
      .from("viral_ideas")
      .select("id, voiceover_url")
      .eq("id", ideaId)
      .maybeSingle();
    if (fetchError) {
      if (/voiceover_url/i.test(fetchError.message)) return jsonError(MIGRATION_HINT, 409);
      return jsonError(fetchError.message, 500);
    }
    if (!idea) return jsonError("Idea not found", 404);

    const path = storagePath(String(idea.voiceover_url ?? ""));
    if (path) {
      await sb.storage.from(BUCKET).remove([path]);
    }

    const { data: updated, error: updateError } = await sb
      .from("viral_ideas")
      .update({ voiceover_url: null })
      .eq("id", ideaId)
      .select("*")
      .maybeSingle();
    if (updateError) {
      if (/voiceover_url/i.test(updateError.message)) return jsonError(MIGRATION_HINT, 409);
      return jsonError(updateError.message, 500);
    }

    return NextResponse.json({ idea: updated });
  } catch (err) {
    return handleRouteError(err);
  }
}
