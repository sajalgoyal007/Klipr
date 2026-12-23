export type Mode = "ask_first" | "autopilot";
export type VideoMode = "cinematic" | "animated_2d" | "motion_graphics";
export type IdeaStatus = "queued" | "processing" | "completed" | "skipped";
export type DraftStatus = "waiting_ok" | "approved" | "scheduled" | "posted" | "rejected" | "review";
export type SourceType = "youtube" | "news" | "reddit";

export interface Channel {
  id: number;
  channel_id: string;
  channel_name: string | null;
  niche: string | null;
  avg_views: number;
  active: boolean;
  created_at?: string;
}

export interface ViralIdea {
  id: number;
  source_video_id: string;
  title: string;
  transcript: string | null;
  views: number;
  velocity_multiplier: number;
  status: IdeaStatus;
  source_type: SourceType;
  skip_reason: string | null;
  story_score?: number;
  video_mode?: VideoMode;
  /** Optional uploaded katha voiceover, used only by the 2D animated renderer. */
  voiceover_url?: string | null;
  metadata?: Record<string, unknown> | null;
  created_at: string;
}

export interface Draft {
  id: number;
  idea_id: number | null;
  title: string;
  description: string;
  tags: string[];
  script: string | null;
  video_url: string | null;
  status: DraftStatus;
  scheduled_for: string | null;
  youtube_video_id: string | null;
  video_mode?: VideoMode;
  views?: number | null;
  likes?: number | null;
  comments?: number | null;
  youtube_privacy_status?: string | null;
  stats_synced_at?: string | null;
  published_at?: string | null;
  metadata?: Record<string, unknown> | null;
  created_at: string;
}

export interface PublicSettings {
  id: number;
  mode: Mode;
  daily_limit: number;
  auto_publish: boolean;
  /** Single source of truth for V2: false = review-only, true = live auto-publish. */
  v2_auto_publish: boolean;
  posting_slots: string[];
  youtube_connected: boolean;
  video_mode: VideoMode;
  updated_at?: string;
}

export interface BrainMemory {
  id: number;
  niche: string;
  topic_hash: string;
  topic_summary: string;
  winning_hook: string | null;
  source_type: SourceType;
  performance_score: number;
  created_at: string;
}

export interface ControllerChecks {
  audio_ok?: boolean;
  captions_ok?: boolean;
  visuals_ok?: boolean;
  hook_strength?: number;
  duration_ok?: boolean;
  size_ok?: boolean;
  [key: string]: unknown;
}

export interface ControllerLog {
  id: number;
  draft_id: number | null;
  passed: boolean;
  quality_score: number;
  checks: ControllerChecks;
  reason: string | null;
  created_at: string;
}

export interface YouTubeChannelInfo {
  title: string | null;
  thumbnail: string | null;
  channel_id: string | null;
}

export interface InfraStatus {
  supabase: boolean;
  googleOAuth: boolean;
  youtubeApi: boolean;
  pexels: boolean;
  llm: boolean;
  cronSecret: boolean;
  dashboardAuth: boolean;
}

/** Best-effort Render engine status; null when waking up or unreachable. */
export interface EngineHealth {
  revision?: string | null;
  busy?: boolean;
  autopilot?: boolean;
  v2_auto_publish?: boolean;
  stage?: string | null;
}

export interface Snapshot {
  /** Supabase env vars are present. */
  configured: boolean;
  /** Set when the database is reachable but the schema is missing / query failed. */
  error?: string;
  settings: PublicSettings;
  drafts: Draft[];
  ideas: ViralIdea[];
  channels: Channel[];
  brainMemory: BrainMemory[];
  controllerLogs: ControllerLog[];
  youtubeChannel: YouTubeChannelInfo | null;
  infra: InfraStatus;
  /** Optional live Render /health snapshot; never blocks the dashboard. */
  engineHealth?: EngineHealth | null;
  serverTime: string;
}

export const DEFAULT_SETTINGS: PublicSettings = {
  id: 1,
  mode: "autopilot",
  daily_limit: 8,
  auto_publish: true,
  v2_auto_publish: false,
  posting_slots: ["10:00", "13:00", "16:30", "19:30", "22:00"],
  youtube_connected: false,
  video_mode: "cinematic",
};

export const VIDEO_MODE_LABEL: Record<VideoMode, string> = {
  cinematic: "Cinematic Story V2",
  animated_2d: "Cinematic Story V2",
  motion_graphics: "Cinematic Story V2",
};

export const DRAFT_STATUS_LABEL: Record<DraftStatus, string> = {
  waiting_ok: "Waiting OK",
  approved: "Approved",
  scheduled: "Scheduled",
  posted: "Posted",
  rejected: "Rejected",
  review: "Review",
};

export const IDEA_STATUS_LABEL: Record<IdeaStatus, string> = {
  queued: "Queued",
  processing: "Processing",
  completed: "Produced",
  skipped: "Skipped",
};

export const SOURCE_TYPE_LABEL: Record<SourceType, string> = {
  youtube: "YouTube",
  news: "Google News",
  reddit: "Reddit",
};
