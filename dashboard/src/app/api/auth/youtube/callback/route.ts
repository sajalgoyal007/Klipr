import { NextResponse } from "next/server";
import type { NextRequest } from "next/server";
import { requireAdmin } from "@/lib/route-helpers";
import type { YouTubeTokens } from "@/lib/youtube";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

interface GoogleTokenResponse {
  access_token?: string;
  refresh_token?: string;
  expires_in?: number;
  scope?: string;
  token_type?: string;
  error?: string;
  error_description?: string;
}

function fail(request: NextRequest, reason: string) {
  const url = new URL("/", (process.env.NEXT_PUBLIC_APP_URL ?? request.nextUrl.origin));
  url.searchParams.set("youtube", "error");
  url.searchParams.set("reason", reason.slice(0, 160));
  return NextResponse.redirect(url);
}

export async function GET(request: NextRequest) {
  const appUrl = (process.env.NEXT_PUBLIC_APP_URL ?? request.nextUrl.origin).replace(/\/$/, "");
  const params = request.nextUrl.searchParams;

  if (params.get("error")) {
    return NextResponse.redirect(new URL("/?youtube=denied", appUrl));
  }

  const code = params.get("code");
  const state = params.get("state");
  const cookieState = request.cookies.get("klipr_oauth_state")?.value;

  if (!code) return fail(request, "Missing authorization code");
  if (!state || !cookieState || state !== cookieState) {
    return fail(request, "OAuth state mismatch. Start the connection again.");
  }

  const clientId = process.env.GOOGLE_CLIENT_ID;
  const clientSecret = process.env.GOOGLE_CLIENT_SECRET;
  if (!clientId || !clientSecret) return fail(request, "Google OAuth env vars are missing");

  try {
    const tokenResponse = await fetch("https://oauth2.googleapis.com/token", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({
        code,
        client_id: clientId,
        client_secret: clientSecret,
        redirect_uri: `${appUrl}/api/auth/youtube/callback`,
        grant_type: "authorization_code",
      }),
    });

    const tokens = (await tokenResponse.json()) as GoogleTokenResponse;
    if (!tokenResponse.ok || !tokens.access_token) {
      return fail(
        request,
        tokens.error_description ?? tokens.error ?? "Could not exchange the authorization code",
      );
    }

    const { sb, error } = requireAdmin();
    if (error) return fail(request, "Supabase is not configured");

    // Keep the previous refresh token if Google did not issue a new one.
    const { data: settings } = await sb
      .from("settings")
      .select("youtube_tokens")
      .eq("id", 1)
      .maybeSingle();
    const previous = (settings?.youtube_tokens ?? {}) as YouTubeTokens;

    // Fetch the connected channel's public identity (best effort).
    let channelTitle: string | undefined;
    let channelThumbnail: string | undefined;
    let channelId: string | undefined;
    try {
      const channelResponse = await fetch(
        "https://www.googleapis.com/youtube/v3/channels?part=snippet&mine=true",
        { headers: { Authorization: `Bearer ${tokens.access_token}` } },
      );
      if (channelResponse.ok) {
        const payload = (await channelResponse.json()) as {
          items?: Array<{
            id?: string;
            snippet?: { title?: string; thumbnails?: { default?: { url?: string } } };
          }>;
        };
        const item = payload.items?.[0];
        channelTitle = item?.snippet?.title;
        channelThumbnail = item?.snippet?.thumbnails?.default?.url;
        channelId = item?.id;
      }
    } catch {
      // Non-fatal: the channel name is cosmetic.
    }

    const stored: YouTubeTokens = {
      ...previous,
      access_token: tokens.access_token,
      refresh_token: tokens.refresh_token ?? previous.refresh_token,
      expires_in: tokens.expires_in,
      expires_at: Date.now() + (tokens.expires_in ?? 3600) * 1000,
      scope: tokens.scope ?? previous.scope,
      token_type: tokens.token_type ?? previous.token_type,
      channel_title: channelTitle ?? previous.channel_title,
      channel_thumbnail: channelThumbnail ?? previous.channel_thumbnail,
      channel_id: channelId ?? previous.channel_id,
      connected_at: new Date().toISOString(),
    };

    const oauthJson = {
      client_id: clientId,
      client_secret: clientSecret,
      refresh_token: stored.refresh_token,
      token_uri: "https://oauth2.googleapis.com/token",
    };

    const { error: updateError } = await sb
      .from("settings")
      .update({ youtube_connected: true, youtube_tokens: stored, youtube_oauth_json: oauthJson })
      .eq("id", 1);
    if (updateError) return fail(request, updateError.message);

    const response = NextResponse.redirect(new URL("/?youtube=connected", appUrl));
    response.cookies.set("klipr_oauth_state", "", { maxAge: 0, path: "/" });
    return response;
  } catch (err) {
    return fail(request, err instanceof Error ? err.message : "OAuth callback failed");
  }
}
