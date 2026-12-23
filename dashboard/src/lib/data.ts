import type { PostgrestError } from "@supabase/supabase-js";
import {
  DEFAULT_SETTINGS,
  type BrainMemory,
  type Channel,
  type ControllerLog,
  type Draft,
  type EngineHealth,
  type InfraStatus,
  type PublicSettings,
  type Snapshot,
  type SourceType,
  type VideoMode,
  type ViralIdea,
  type YouTubeChannelInfo,
} from "./types";
import { engineApiUrl, hasRemoteEngine } from "./engine";
import { hasSupabaseEnv, supabaseAdmin } from "./supabase";

const TABLE_MISSING_HINT =
  "The Klipr tables were not found. Run supabase/schema.sql (fresh install) or supabase/migration_v2.sql + migration_v3.sql + migration_v4.sql + migration_v5.sql + migration_v6.sql (upgrade) in the Supabase SQL Editor, then reload.";

const DRAFT_COLUMNS =
  "id,idea_id,title,description,tags,script,video_url,status,scheduled_for,youtube_video_id,video_mode,views,likes,comments,youtube_privacy_status,stats_synced_at,published_at,metadata,created_at";
const IDEA_COLUMNS =
  "id,source_video_id,title,status,views,velocity_multiplier,source_type,skip_reason,story_score,video_mode,voiceover_url,metadata,created_at";
const CHANNEL_COLUMNS = "id,channel_id,channel_name,niche,avg_views,active,created_at";
const BRAIN_COLUMNS =
  "id,niche,topic_hash,topic_summary,winning_hook,source_type,performance_score,created_at";
const LOG_COLUMNS = "id,draft_id,passed,quality_score,checks,reason,created_at";
const HEALTH_ABORT_MS = 2500;
const HEALTH_BUDGET_MS = 1400;

function normalizeSourceType(value: unknown): SourceType {
  return value === "news" || value === "reddit" ? value : "youtube";
}

function normalizeVideoMode(value: unknown): VideoMode {
  return value === "animated_2d" || value === "motion_graphics" ? value : "cinematic";
}

export function getInfra(): InfraStatus {
  return {
    supabase: hasSupabaseEnv(),
    googleOAuth: Boolean(process.env.GOOGLE_CLIENT_ID && process.env.GOOGLE_CLIENT_SECRET),
    youtubeApi: process.env.ENGINE_YOUTUBE_API_CONFIGURED === "true",
    pexels: process.env.ENGINE_PEXELS_CONFIGURED === "true",
    llm: process.env.ENGINE_LLM_CONFIGURED === "true",
    cronSecret: Boolean(process.env.CRON_SECRET),
    dashboardAuth: Boolean(process.env.DASHBOARD_USER && process.env.DASHBOARD_PASSWORD),
  };
}

export function youtubeInfoFromTokens(tokens: unknown): YouTubeChannelInfo | null {
  if (!tokens || typeof tokens !== "object") return null;
  const value = tokens as Record<string, unknown>;
  if (!value.channel_title && !value.channel_id) return null;
  return {
    title: typeof value.channel_title === "string" ? value.channel_title : null,
    thumbnail: typeof value.channel_thumbnail === "string" ? value.channel_thumbnail : null,
    channel_id: typeof value.channel_id === "string" ? value.channel_id : null,
  };
}

function emptySnapshot(error?: string): Snapshot {
  return {
    configured: hasSupabaseEnv(),
    error,
    settings: { ...DEFAULT_SETTINGS },
    drafts: [],
    ideas: [],
    channels: [],
    brainMemory: [],
    controllerLogs: [],
    youtubeChannel: null,
    infra: getInfra(),
    engineHealth: null,
    serverTime: new Date().toISOString(),
  };
}

/** Serialize a server snapshot for the client without leaking OAuth tokens. */
export function publicSnapshot(input: Omit<Snapshot, "serverTime">): Snapshot {
  return { ...input, serverTime: new Date().toISOString() };
}

function settled<T>(result: PromiseSettledResult<T>, label: string): T | null {
  if (result.status === "fulfilled") return result.value;
  console.warn(`[klipr:data] ${label} failed:`, result.reason);
  return null;
}

function missingTable(error: { code?: string; message?: string } | null | undefined): boolean {
  if (!error) return false;
  return error.code === "42P01" || /does not exist/i.test(error.message || "");
}

/** Best-effort Render /health probe; returns null instead of blocking the dashboard. */
async function fetchEngineHealth(): Promise<EngineHealth | null> {
  const url = hasRemoteEngine()
    ? engineApiUrl("/health")
    : "https://klipr-engine.onrender.com/health";
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    const probe = fetch(url, {
      cache: "no-store",
      signal: AbortSignal.timeout(HEALTH_ABORT_MS),
    })
      .then(async (response) => {
        if (!response.ok) return null;
        const data = (await response.json()) as Record<string, unknown>;
        const job = (data.job && typeof data.job === "object" ? data.job : {}) as Record<
          string,
          unknown
        >;
        return {
          revision: typeof data.revision === "string" ? data.revision.slice(0, 40) : null,
          busy: typeof data.busy === "boolean" ? data.busy : undefined,
          autopilot: typeof data.autopilot === "boolean" ? data.autopilot : undefined,
          v2_auto_publish:
            typeof data.v2_auto_publish === "boolean" ? data.v2_auto_publish : undefined,
          stage: typeof job.stage === "string" ? job.stage : null,
        } satisfies EngineHealth;
      })
      .catch(() => null);
    return await Promise.race([
      probe,
      new Promise<null>((resolve) => {
        timer = setTimeout(() => resolve(null), HEALTH_BUDGET_MS);
      }),
    ]);
  } catch {
    return null;
  } finally {
    if (timer) clearTimeout(timer);
  }
}

export async function getSnapshot(): Promise<Snapshot> {
  if (!hasSupabaseEnv()) {
    return emptySnapshot(
      "Supabase is not connected yet. Copy dashboard/.env.example to .env.local, add your keys, and run supabase/schema.sql.",
    );
  }

  try {
    const sb = supabaseAdmin();
    const [
      settingsSettled,
      draftsSettled,
      ideasSettled,
      channelsSettled,
      brainSettled,
      controllerSettled,
      healthSettled,
    ] = await Promise.allSettled([
      sb
        .from("settings")
        .select("id,mode,daily_limit,auto_publish,v2_auto_publish,posting_slots,youtube_connected,video_mode,updated_at,youtube_tokens")
        .eq("id", 1)
        .limit(1)
        .maybeSingle(),
      sb.from("drafts").select(DRAFT_COLUMNS).order("created_at", { ascending: false }).limit(60),
      sb.from("viral_ideas").select(IDEA_COLUMNS).order("created_at", { ascending: false }).limit(80),
      sb
        .from("channels_to_watch")
        .select(CHANNEL_COLUMNS)
        .order("created_at", { ascending: false })
        .limit(100),
      // v2 tables. Missing until supabase/migration_v2.sql runs — degrade softly.
      sb
        .from("brain_memory")
        .select(BRAIN_COLUMNS)
        .order("created_at", { ascending: false })
        .limit(100),
      sb
        .from("controller_logs")
        .select(LOG_COLUMNS)
        .order("created_at", { ascending: false })
        .limit(60),
      fetchEngineHealth(),
    ]);

    const settingsResult = settled(settingsSettled, "settings");
    const draftsResult = settled(draftsSettled, "drafts");
    const ideasResult = settled(ideasSettled, "ideas");
    const channelsResult = settled(channelsSettled, "channels");
    const brainResult = settled(brainSettled, "brain_memory");
    const controllerResult = settled(controllerSettled, "controller_logs");
    const engineHealth = settled(healthSettled, "engine_health");

    const coreErrors = [settingsResult, draftsResult, ideasResult, channelsResult]
      .map((r) => r?.error)
      .filter((e): e is PostgrestError => Boolean(e));
    const tableMissing = coreErrors.find(missingTable);
    if (tableMissing) {
      return emptySnapshot(TABLE_MISSING_HINT);
    }

    const warnings: string[] = [];
    if (coreErrors.length) {
      warnings.push(`Some dashboard data is temporarily unavailable: ${coreErrors[0]?.message || "request failed"}. Showing cached/partial data.`);
    }

    const rawSettings = (settingsResult?.data ?? DEFAULT_SETTINGS) as Record<string, unknown>;
    const tokens = rawSettings.youtube_tokens;
    const settings: PublicSettings = {
      id: 1,
      mode: rawSettings.mode === "autopilot" ? "autopilot" : "ask_first",
      daily_limit: Number(rawSettings.daily_limit ?? 8),
      auto_publish: rawSettings.auto_publish === true,
      v2_auto_publish: rawSettings.v2_auto_publish === true,
      posting_slots: Array.isArray(rawSettings.posting_slots)
        ? (rawSettings.posting_slots as string[])
        : DEFAULT_SETTINGS.posting_slots,
      youtube_connected: Boolean(rawSettings.youtube_connected),
      video_mode: normalizeVideoMode(rawSettings.video_mode),
      updated_at: typeof rawSettings.updated_at === "string" ? rawSettings.updated_at : undefined,
    };

    const drafts = (draftsResult?.data ?? []).map((row) => ({
      ...(row as Draft),
      description: row.description ?? "",
      tags: Array.isArray(row.tags) ? row.tags : [],
      scheduled_for: row.scheduled_for ?? null,
      video_mode: normalizeVideoMode(row.video_mode),
    }));

    const ideas = (ideasResult?.data ?? []).map((row) => ({
      ...(row as ViralIdea),
      // Transcripts are intentionally excluded from the dashboard feed to keep
      // the snapshot small; no dashboard view renders full transcripts.
      transcript: null,
      source_type: normalizeSourceType(row.source_type),
      skip_reason: row.skip_reason ?? null,
      video_mode: normalizeVideoMode(row.video_mode),
      // Present only after supabase/migration_v5.sql; undefined hides the
      // "custom voiceover" affordance on older installs.
      voiceover_url:
        typeof row.voiceover_url === "string" && row.voiceover_url
          ? row.voiceover_url
          : undefined,
      // Keep undefined (not 0) when the column is absent, so the UI hides the
      // chip entirely until supabase/migration_v3.sql is applied.
      story_score:
        row.story_score === null || row.story_score === undefined
          ? undefined
          : Number(row.story_score),
    })) as ViralIdea[];
    const channels = (channelsResult?.data ?? []) as Channel[];

    const brainMemory = (
      brainResult?.error ? [] : (brainResult?.data ?? [])
    ).map((row) => ({
      ...(row as BrainMemory),
      winning_hook: row.winning_hook ?? null,
      source_type: normalizeSourceType(row.source_type),
      performance_score: Number(row.performance_score ?? 0),
    })) as BrainMemory[];

    const controllerLogs = (
      controllerResult?.error ? [] : (controllerResult?.data ?? [])
    ).map((row) => ({
      ...(row as ControllerLog),
      passed: Boolean(row.passed),
      quality_score: Number(row.quality_score ?? 0),
      checks:
        row.checks && typeof row.checks === "object"
          ? (row.checks as ControllerLog["checks"])
          : {},
      reason: row.reason ?? null,
    })) as ControllerLog[];

    const v2Missing = brainResult?.error || controllerResult?.error;

    return {
      configured: true,
      error: warnings.length ? warnings[0] : v2Missing
        ? "Run supabase/migration_v2.sql to enable the Central Brain memory and QA Controller feed."
        : undefined,
      settings,
      drafts,
      ideas,
      channels,
      brainMemory,
      controllerLogs,
      youtubeChannel: settings.youtube_connected ? youtubeInfoFromTokens(tokens) : null,
      infra: getInfra(),
      engineHealth,
      serverTime: new Date().toISOString(),
    };
  } catch (error) {
    return emptySnapshot(
      error instanceof Error
        ? `Could not reach Supabase: ${error.message}`
        : "Could not reach Supabase.",
    );
  }
}
