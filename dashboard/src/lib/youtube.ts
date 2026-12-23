import { Buffer } from "node:buffer";
import type { SupabaseClient } from "@supabase/supabase-js";
import type { Draft } from "./types";
import { errorMessage } from "./supabase";

const TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token";
const UPLOAD_ENDPOINT =
  "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status";

export interface YouTubeTokens {
  access_token?: string;
  refresh_token?: string;
  expires_at?: number;
  scope?: string;
  token_type?: string;
  channel_title?: string;
  channel_thumbnail?: string;
  channel_id?: string;
  connected_at?: string;
  [key: string]: unknown;
}

export interface PublishResult {
  draftId: number;
  ok: boolean;
  videoId?: string;
  watchUrl?: string;
  error?: string;
}

/** Pull the object key out of a public or signed Supabase Storage URL. */
export function storagePathFromUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  const markers = [
    "/storage/v1/object/public/drafts/",
    "/storage/v1/object/sign/drafts/",
    "/storage/v1/object/authenticated/drafts/",
  ];
  for (const marker of markers) {
    const index = url.indexOf(marker);
    if (index !== -1) {
      return decodeURIComponent(url.slice(index + marker.length).split("?")[0]);
    }
  }
  // A bare object path ("idea-12/abc.mp4") is also accepted.
  if (!/^https?:\/\//i.test(url) && url.includes("/")) return url.replace(/^\/+/, "");
  return null;
}

async function googleError(response: Response): Promise<string> {
  const text = await response.text().catch(() => "");
  try {
    const parsed = JSON.parse(text) as {
      error?: { message?: string; errors?: Array<{ reason?: string }> };
      error_description?: string;
    };
    return (
      parsed.error?.message ??
      parsed.error_description ??
      parsed.error?.errors?.[0]?.reason ??
      text ??
      `Google request failed (${response.status})`
    );
  } catch {
    return text || `Google request failed (${response.status})`;
  }
}

/** Refresh the OAuth access token when expired and persist the new pair. */
export async function getValidAccessToken(
  sb: SupabaseClient,
  tokens: YouTubeTokens,
): Promise<string> {
  if (
    tokens.access_token &&
    typeof tokens.expires_at === "number" &&
    tokens.expires_at - 90_000 > Date.now()
  ) {
    return tokens.access_token;
  }

  if (!tokens.refresh_token) {
    throw new Error("YouTube token expired and no refresh token is stored. Reconnect the channel.");
  }
  if (!process.env.GOOGLE_CLIENT_ID || !process.env.GOOGLE_CLIENT_SECRET) {
    throw new Error("GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET are not configured.");
  }

  const response = await fetch(TOKEN_ENDPOINT, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({
      client_id: process.env.GOOGLE_CLIENT_ID,
      client_secret: process.env.GOOGLE_CLIENT_SECRET,
      refresh_token: tokens.refresh_token,
      grant_type: "refresh_token",
    }),
  });

  if (!response.ok) {
    throw new Error(`Google token refresh failed: ${await googleError(response)}`);
  }

  const refreshed = (await response.json()) as {
    access_token: string;
    expires_in: number;
    scope?: string;
    token_type?: string;
  };

  const merged: YouTubeTokens = {
    ...tokens,
    ...refreshed,
    expires_at: Date.now() + refreshed.expires_in * 1000,
  };
  const { error } = await sb.from("settings").update({ youtube_tokens: merged }).eq("id", 1);
  if (error) throw new Error(`Could not persist refreshed YouTube token: ${error.message}`);
  return refreshed.access_token;
}

async function loadVideoBytes(sb: SupabaseClient, draft: Draft): Promise<Buffer> {
  if (!draft.video_url) throw new Error("Draft has no rendered video URL.");
  const path = storagePathFromUrl(draft.video_url);

  if (path) {
    const { data, error } = await sb.storage.from("drafts").download(path);
    if (!error && data) {
      return Buffer.from(await data.arrayBuffer());
    }
  }

  const response = await fetch(draft.video_url);
  if (!response.ok) throw new Error(`Could not download draft video (${response.status}).`);
  return Buffer.from(await response.arrayBuffer());
}

function buildMetadata(draft: Draft) {
  const description = /#shorts\b/i.test(draft.description ?? "")
    ? draft.description
    : `${draft.description ?? ""}\n\n#Shorts`.trim();

  const tags = (draft.tags ?? [])
    .map((tag) => tag.trim().replace(/^#/, ""))
    .filter(Boolean)
    .slice(0, 12);

  return {
    snippet: {
      title: (draft.title || "Klipr Short").slice(0, 100),
      description: description.slice(0, 5000),
      tags,
      categoryId: "22",
    },
    status: {
      privacyStatus: "public",
      selfDeclaredMadeForKids: false,
      madeForKids: false,
      // Matches engine/uploader.py disclosure for synthetic/cinematic/V2 renders.
      containsSyntheticMedia: true,
    },
  };
}

/** Upload one local/remote MP4 to the connected YouTube channel as a Short. */
export async function uploadToYouTube(
  accessToken: string,
  draft: Draft,
  bytes: Buffer,
): Promise<string> {
  if (bytes.length < 10_000) throw new Error("Video file is empty or truncated.");
  if (bytes.length > 250 * 1024 * 1024) throw new Error("Video exceeds YouTube's 256 MB simple upload limit.");

  const metadata = buildMetadata(draft);
  const session = await fetch(UPLOAD_ENDPOINT, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${accessToken}`,
      "Content-Type": "application/json; charset=UTF-8",
      "X-Upload-Content-Type": "video/mp4",
      "X-Upload-Content-Length": String(bytes.length),
    },
    body: JSON.stringify(metadata),
  });

  if (!session.ok) throw new Error(`YouTube upload init failed: ${await googleError(session)}`);
  const uploadUrl = session.headers.get("location");
  if (!uploadUrl) throw new Error("YouTube did not return a resumable upload URL.");

  const uploaded = await fetch(uploadUrl, {
    method: "PUT",
    headers: {
      "Content-Type": "video/mp4",
      "Content-Length": String(bytes.length),
    },
    body: new Uint8Array(bytes),
  });

  if (!uploaded.ok) throw new Error(`YouTube upload failed: ${await googleError(uploaded)}`);
  const result = (await uploaded.json()) as { id?: string };
  if (!result.id) throw new Error("YouTube accepted the upload but returned no video id.");
  return result.id;
}

/** Publish one draft immediately, marking it posted on success. */
export interface PublishDraftOptions {
  manualOverride?: boolean;
  caller?: string;
}

function isReviewDraft(draft: Draft): boolean {
  const meta = (draft.metadata ?? {}) as Record<string, unknown>;
  const reviewRequired = meta.review_required === true || String(meta.review_required).toLowerCase() === "true";
  const metaStatus = String(meta.status || "").toLowerCase();
  return draft.status === "review" || reviewRequired || metaStatus === "review";
}

/** Publish one draft immediately, marking it posted on success. */
export async function publishDraft(
  sb: SupabaseClient,
  draft: Draft,
  options: PublishDraftOptions = {},
): Promise<{ draft: Draft; videoId: string; watchUrl: string }> {
  if (isReviewDraft(draft) && !options.manualOverride) {
    throw new Error("Review-only draft cannot be published without an explicit manual override.");
  }

  const { data: settings, error } = await sb
    .from("settings")
    .select("*")
    .eq("id", 1)
    .maybeSingle();

  if (error) throw new Error(`Could not load settings: ${error.message}`);
  if (!settings?.youtube_connected) {
    throw new Error("No YouTube channel connected. Open Connections and link your channel first.");
  }

  const tokens = (settings.youtube_tokens ?? {}) as YouTubeTokens;
  const accessToken = await getValidAccessToken(sb, tokens);
  const bytes = await loadVideoBytes(sb, draft);
  const { data: claimed, error: claimError } = await sb.from("drafts")
    .update({ publication_claim: crypto.randomUUID() }).eq("id", draft.id)
    .is("publication_claim", null).is("youtube_video_id", null).neq("status", "rejected")
    .select("id").maybeSingle();
  if (claimError || !claimed) throw new Error("Draft already published, rejected, or publication is in progress. Check its upload before retrying.");
  const videoId = await uploadToYouTube(accessToken, draft, bytes);

  const publishedAt = new Date().toISOString();
  const { data: updated, error: updateError } = await sb
    .from("drafts")
    .update({
      status: "posted",
      youtube_video_id: videoId,
      scheduled_for: draft.scheduled_for ?? publishedAt,
      published_at: publishedAt,
    })
    .eq("id", draft.id)
    .select("*")
    .maybeSingle();

  if (updateError) {
    throw new Error(`Uploaded to YouTube (${videoId}) but could not update the draft: ${updateError.message}`);
  }

  try {
    await sb.from("controller_logs").insert({
      draft_id: draft.id,
      passed: true,
      quality_score: 0,
      checks: { publish: { caller: options.caller ?? "unknown", manual_override: Boolean(options.manualOverride) } },
      reason: `Published via ${options.caller ?? "unknown"}`,
    });
  } catch {
    // Audit logging must never leak secrets; publish already succeeded.
  }

  return {
    draft: (updated ?? draft) as Draft,
    videoId,
    watchUrl: `https://www.youtube.com/watch?v=${videoId}`,
  };
}

/** Publish every scheduled/approved draft whose slot has arrived. */
export async function publishDueDrafts(limit = 5): Promise<{
  processed: number;
  posted: number;
  results: PublishResult[];
}> {
  const { supabaseAdmin } = await import("./supabase");
  const sb = supabaseAdmin();
  const { data: settings } = await sb.from("settings").select("v2_auto_publish").eq("id", 1).maybeSingle();
  if (settings?.v2_auto_publish !== true) return { processed: 0, posted: 0, results: [] };
  const now = new Date().toISOString();

  const { data: drafts, error } = await sb
    .from("drafts")
    .select("*")
    .eq("status", "scheduled")
    .lte("scheduled_for", now)
    .order("scheduled_for", { ascending: true })
    .limit(Math.max(1, Math.min(limit, 10)));

  if (error) throw new Error(`Could not load due drafts: ${error.message}`);

  const results: PublishResult[] = [];
  for (const row of (drafts ?? []) as Draft[]) {
    const meta = (row.metadata ?? {}) as Record<string, unknown>;
    if (isReviewDraft(row) || meta.review_required === true || String(meta.review_required).toLowerCase() === "true") {
      results.push({ draftId: row.id, ok: false, error: "Skipped: review-only draft requires explicit manual publish." });
      continue;
    }
    try {
      const published = await publishDraft(sb, row, { caller: "dashboard_cron_publish" });
      results.push({ draftId: row.id, ok: true, videoId: published.videoId, watchUrl: published.watchUrl });
    } catch (err) {
      results.push({ draftId: row.id, ok: false, error: errorMessage(err) });
    }
  }

  return {
    processed: results.length,
    posted: results.filter((result) => result.ok).length,
    results,
  };
}


export interface StatsSyncResult {
  synced: number;
  skipped: number;
  errors: string[];
}

function parseStoredTokens(value: unknown): YouTubeTokens {
  if (!value) return {};
  if (typeof value === "string") {
    try { return JSON.parse(value) as YouTubeTokens; } catch { return {}; }
  }
  return value as YouTubeTokens;
}

/** Refresh real YouTube statistics using the stored OAuth tokens (no API key). */
export async function syncYouTubeStats(force = false): Promise<StatsSyncResult> {
  const { supabaseAdmin } = await import("./supabase");
  const sb = supabaseAdmin();
  const { data: settings, error: settingsError } = await sb
    .from("settings")
    .select("youtube_tokens,youtube_oauth_json")
    .eq("id", 1)
    .maybeSingle();
  if (settingsError) throw new Error(settingsError.message);
  const tokens = {
    ...parseStoredTokens(settings?.youtube_oauth_json),
    ...parseStoredTokens(settings?.youtube_tokens),
  };
  if (!tokens.refresh_token && !tokens.access_token) throw new Error("YouTube is not connected.");
  const accessToken = await getValidAccessToken(sb, tokens);

  const { data: drafts, error: draftsError } = await sb
    .from("drafts")
    .select("id,youtube_video_id,stats_synced_at")
    .not("youtube_video_id", "is", null)
    .order("id", { ascending: true });
  if (draftsError) throw new Error(draftsError.message);
  const now = Date.now();
  const fresh = (drafts ?? []).filter((row) => {
    const id = String(row.youtube_video_id || "").trim();
    if (!id) return false;
    if (force || !row.stats_synced_at) return true;
    return now - new Date(row.stats_synced_at).getTime() >= 15 * 60 * 1000;
  });
  if (!fresh.length) return { synced: 0, skipped: (drafts ?? []).length, errors: [] };

  const byId = new Map<string, number>();
  for (const row of fresh) byId.set(String(row.youtube_video_id), row.id);
  const ids = [...byId.keys()];
  const errors: string[] = [];
  let synced = 0;
  for (let i = 0; i < ids.length; i += 50) {
    const response = await fetch(
      `https://www.googleapis.com/youtube/v3/videos?part=statistics,status&id=${encodeURIComponent(ids.slice(i, i + 50).join(","))}`,
      { headers: { Authorization: `Bearer ${accessToken}` } },
    );
    if (!response.ok) { errors.push(`YouTube stats HTTP ${response.status}`); continue; }
    const body = await response.json() as { items?: Array<{ id: string; statistics?: Record<string, string>; status?: { privacyStatus?: string } }> };
    for (const item of body.items ?? []) {
      const draftId = byId.get(String(item.id));
      if (!draftId) continue;
      const stats = item.statistics ?? {};
      const patch: Record<string, unknown> = {
        views: Number(stats.viewCount ?? 0),
        likes: Number(stats.likeCount ?? 0),
        comments: Number(stats.commentCount ?? 0),
        stats_synced_at: new Date().toISOString(),
      };
      if (item.status?.privacyStatus) patch.youtube_privacy_status = item.status.privacyStatus;
      const { error } = await sb.from("drafts").update(patch).eq("id", draftId);
      if (error) errors.push(error.message);
      else synced += 1;
    }
  }
  return { synced, skipped: (drafts ?? []).length - fresh.length, errors: errors.slice(0, 5) };
}
