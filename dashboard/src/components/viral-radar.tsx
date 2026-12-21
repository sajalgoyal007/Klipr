"use client";

import { FormEvent, useMemo, useState } from "react";
import {
  ArrowUpRight,
  BarChart3,
  CheckCircle2,
  Clapperboard,
  Clock3,
  Eye,
  ExternalLink,
  Film,
  Gauge,
  Loader2,
  MessageCircle,
  Music,
  Newspaper,
  Plus,
  Radar,
  Radio,
  Sparkles,
  Trash2,
  TrendingUp,
  Upload,
  Waypoints,
  X,
  XCircle,
  Youtube,
  Zap,
} from "lucide-react";
import {
  Button,
  EmptyState,
  PageHeading,
  Toggle,
  VelocityBadge,
} from "@/components/ui";
import { cn, formatNumber, timeAgo, truncate } from "@/lib/utils";
import {
  IDEA_STATUS_LABEL,
  SOURCE_TYPE_LABEL,
  VIDEO_MODE_LABEL,
  type Channel,
  type IdeaStatus,
  type SourceType,
  type VideoMode,
  type ViralIdea,
} from "@/lib/types";

interface RadarProps {
  channels: Channel[];
  ideas: ViralIdea[];
  busyKeys: Set<string>;
  storyMode: boolean;
  videoMode: VideoMode;
  onLoadStoryPreset: () => Promise<void>;
  onAddChannel: (payload: {
    channel_id: string;
    channel_name?: string;
    niche?: string;
    avg_views?: number;
  }) => Promise<boolean>;
  onToggleChannel: (id: number, active: boolean) => Promise<void>;
  onDeleteChannel: (id: number) => Promise<void>;
  onGenerateIdea: (id: number, videoMode: VideoMode, voiceover?: File) => Promise<void>;
  onRemoveVoiceover: (id: number) => Promise<void>;
  onScoutNow: (niche?: string) => Promise<void>;
  onOpenDrafts: () => void;
  onProduceIdea: (id: number) => Promise<void>;
  onRequeueIdea: (id: number) => Promise<void>;
  onSkipIdea: (id: number) => Promise<void>;
}

const STORY_SUBREDDITS = [
  "Glitch_in_the_Matrix",
  "nosleep",
  "UnresolvedMysteries",
  "shortscarystories",
  "Damnthatsinteresting",
];

const STORY_NICHES = ["unexplained mysteries", "strange history", "psychology facts"];

const statusStyle: Record<IdeaStatus, string> = {
  queued: "border-sky/25 bg-sky/10 text-sky",
  processing: "border-acid/25 bg-acid/10 text-acid",
  completed: "border-emerald-300/20 bg-emerald-400/10 text-emerald-300",
  skipped: "border-white/10 bg-white/[0.04] text-white/35",
};

const SOURCE_META: Record<
  SourceType,
  { label: string; icon: typeof Youtube; tone: string; accent: string }
> = {
  youtube: {
    label: SOURCE_TYPE_LABEL.youtube,
    icon: Youtube,
    tone: "border-red-400/15 bg-red-500/[0.07] text-red-400/80",
    accent: "text-red-300",
  },
  news: {
    label: SOURCE_TYPE_LABEL.news,
    icon: Newspaper,
    tone: "border-sky/20 bg-sky/[0.07] text-sky",
    accent: "text-sky",
  },
  reddit: {
    label: SOURCE_TYPE_LABEL.reddit,
    icon: MessageCircle,
    tone: "border-orange-400/15 bg-orange-500/[0.07] text-orange-300",
    accent: "text-orange-300",
  },
};

function sourceHref(idea: ViralIdea): string | null {
  if (idea.source_type === "youtube") {
    return `https://www.youtube.com/watch?v=${idea.source_video_id}`;
  }
  if (idea.source_type === "news") {
    return `https://news.google.com/search?q=${encodeURIComponent(idea.title)}`;
  }
  if (idea.source_type === "reddit") {
    return `https://www.reddit.com/search/?q=${encodeURIComponent(idea.title)}`;
  }
  return null;
}

export function ViralRadar({
  channels,
  ideas,
  busyKeys,
  storyMode,
  videoMode,
  onLoadStoryPreset,
  onAddChannel,
  onToggleChannel,
  onDeleteChannel,
  onGenerateIdea,
  onRemoveVoiceover,
  onScoutNow,
  onOpenDrafts,
  onProduceIdea,
  onRequeueIdea,
  onSkipIdea,
}: RadarProps) {
  const [channelId, setChannelId] = useState("");
  const [name, setName] = useState("");
  const [niche, setNiche] = useState("");
  const [scoutNiche, setScoutNiche] = useState("");
  const [avgViews, setAvgViews] = useState("1000");
  const [adding, setAdding] = useState(false);
  const [presetBusy, setPresetBusy] = useState(false);
  const [voiceovers, setVoiceovers] = useState<Record<number, File | null>>({});
  const [visibleCount, setVisibleCount] = useState(12);
  const rankedIdeas = useMemo(() => [...ideas].sort((a, b) =>
    (Number(b.story_score) || 0) - (Number(a.story_score) || 0) ||
    b.created_at.localeCompare(a.created_at) || b.id - a.id), [ideas]);

  const stats = useMemo(() => {
    const active = channels.filter((channel) => channel.active).length;
    const best = ideas.reduce(
      (max, idea) => Math.max(max, Number(idea.velocity_multiplier) || 0),
      0,
    );
    const queued = ideas.filter((idea) => idea.status === "queued" || idea.status === "processing")
      .length;
    const sources = (["youtube", "news", "reddit"] as SourceType[]).map((source) => {
      const rows = ideas.filter((idea) => (idea.source_type ?? "youtube") === source);
      return {
        source,
        scanned: rows.length,
        picked: rows.filter((idea) => idea.status !== "skipped").length,
        skipped: rows.filter((idea) => idea.status === "skipped").length,
      };
    });
    return { active, best, queued, sources };
  }, [channels, ideas]);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (!channelId.trim() || adding) return;
    setAdding(true);
    const ok = await onAddChannel({
      channel_id: channelId.trim(),
      channel_name: name.trim() || undefined,
      niche: niche.trim() || undefined,
      avg_views: Number(avgViews) || 1000,
    });
    setAdding(false);
    if (ok) {
      setChannelId("");
      setName("");
      setNiche("");
      setAvgViews("1000");
    }
  }

  async function handleStoryPreset() {
    if (presetBusy) return;
    setPresetBusy(true);
    setNiche("unexplained mysteries");
    try {
      await onLoadStoryPreset();
    } finally {
      setPresetBusy(false);
    }
  }

  async function handleScoutNow(event: FormEvent) {
    event.preventDefault();
    if (busyKeys.has("scout-now")) return;
    await onScoutNow(scoutNiche.trim() || undefined);
  }

  return (
    <div className="animate-rise">
      <PageHeading
        eyebrow="Live Viral Radar"
        title={
          <>
            Find the <span className="text-acid">outliers.</span>
          </>
        }
        description="The scout scans free YouTube RSS feeds, Google News and Reddit every 20 minutes, hashes every topic against the Central Brain, and queues only fresh outliers."
        actions={
          <div className="flex items-center gap-2">
            {storyMode ? (
              <span className="flex items-center gap-1.5 rounded-full border border-acid/25 bg-acid/[0.08] px-3 py-2 text-[10px] font-semibold text-acid">
                <Sparkles className="h-3 w-3" />
                Story mode
              </span>
            ) : null}
            <span className="flex items-center gap-2 rounded-full border border-white/[0.07] bg-white/[0.02] px-3 py-2 text-[10px] text-white/40">
              <span className="h-1.5 w-1.5 animate-pulseSoft rounded-full bg-acid" />
              24/7 scout
            </span>
            <span className="hidden items-center gap-2 rounded-full border border-white/[0.07] bg-white/[0.02] px-3 py-2 text-[10px] text-white/40 sm:flex">
              threshold <span className="font-semibold text-white/70">3.0×</span>
            </span>
          </div>
        }
      />

      <section className="panel mb-4 flex flex-col gap-3 px-4 py-3.5 lg:flex-row lg:items-center lg:justify-between">
        <div className="flex min-w-0 items-center gap-3">
          <div className="grid h-10 w-10 shrink-0 place-items-center rounded-xl border border-acid/20 bg-acid/[0.07] text-acid">
            <Radar className="h-4 w-4" />
          </div>
          <div className="min-w-0">
            <p className="text-sm font-semibold text-white/85">Run the spider now</p>
            <p className="mt-0.5 text-[10px] leading-relaxed text-white/35">
              yt-dlp newest-first outlier search, YouTube trending, Google News and Reddit —
              plus Panchatantra, Akbar-Birbal, Mythology and AI-Tech feeds. Breakout velocity is{" "}
              <span className="font-mono text-white/50">views ÷ age</span> versus the niche baseline.
            </p>
          </div>
        </div>
        <form onSubmit={handleScoutNow} className="flex shrink-0 items-center gap-2">
          <input
            value={scoutNiche}
            onChange={(event) => setScoutNiche(event.target.value)}
            placeholder="Niche filter (optional)"
            className="input h-9 w-44 text-[11px]"
            aria-label="Scout niche filter"
          />
          <Button
            type="submit"
            variant="primary"
            loading={busyKeys.has("scout-now")}
            className="whitespace-nowrap"
          >
            <Radar className="h-3.5 w-3.5" />
            Scout Now
          </Button>
        </form>
      </section>

      <section
        className={cn(
          "panel mb-4 overflow-hidden transition",
          storyMode ? "border-acid/20" : "border-white/[0.07]",
        )}
      >
        <div className="flex flex-col gap-4 p-4 lg:flex-row lg:items-center lg:justify-between">
          <div className="flex min-w-0 items-start gap-3">
            <div
              className={cn(
                "grid h-10 w-10 shrink-0 place-items-center rounded-xl border",
                storyMode
                  ? "border-acid/25 bg-acid/10 text-acid"
                  : "border-white/[0.07] bg-white/[0.025] text-white/40",
              )}
            >
              <Sparkles className="h-4 w-4" />
            </div>
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="text-sm font-semibold text-white/85">
                  Viral Storytelling Mode
                </h2>
                {storyMode ? (
                  <span className="flex items-center gap-1 rounded-full border border-acid/25 bg-acid/[0.08] px-2 py-0.5 text-[9px] font-semibold text-acid">
                    <CheckCircle2 className="h-2.5 w-2.5" />
                    ON
                  </span>
                ) : null}
              </div>
              <p className="mt-0.5 max-w-xl text-[10px] leading-relaxed text-white/35">
                Load the mystery, true-story and psychology feeds the scout turns into
                30–38 second cliffhanger micro-stories.
              </p>
              <div className="mt-2 flex flex-wrap gap-1.5">
                {STORY_SUBREDDITS.map((subreddit) => (
                  <span
                    key={subreddit}
                    className="chip border-orange-400/15 bg-orange-500/[0.06] text-orange-200/70"
                  >
                    r/{subreddit}
                  </span>
                ))}
                {STORY_NICHES.map((storyNiche) => (
                  <span
                    key={storyNiche}
                    className="chip border-sky/15 bg-sky/[0.06] text-sky/80"
                  >
                    {storyNiche}
                  </span>
                ))}
              </div>
            </div>
          </div>
          <Button
            variant={storyMode ? "ghost" : "primary"}
            loading={presetBusy}
            onClick={() => void handleStoryPreset()}
            className="shrink-0"
          >
            <Sparkles className="h-3.5 w-3.5" />
            {storyMode ? "Reload Story Sources" : "Load Viral Story Sources"}
          </Button>
        </div>
      </section>

      <div className="mb-3 grid gap-3 sm:grid-cols-3">
        {stats.sources.map((entry) => {
          const meta = SOURCE_META[entry.source];
          const Icon = meta.icon;
          return (
            <div key={entry.source} className="panel flex items-center justify-between gap-4 px-4 py-3.5">
              <div className="min-w-0">
                <div className="mb-1 flex items-center gap-1.5">
                  <span className={cn("grid h-5 w-5 place-items-center rounded-md border", meta.tone)}>
                    <Icon className="h-3 w-3" />
                  </span>
                  <p className="text-[10px] font-semibold text-white/60">{meta.label}</p>
                </div>
                <p className="text-xl font-bold tracking-tight text-white/90">
                  {entry.scanned}
                  <span className="ml-1 text-[10px] font-medium text-white/25">scanned</span>
                </p>
                <div className="mt-1.5 flex flex-wrap items-center gap-1.5 text-[9px]">
                  <span className="flex items-center gap-1 rounded-full border border-emerald-300/20 bg-emerald-400/[0.07] px-1.5 py-0.5 font-semibold text-emerald-300">
                    <CheckCircle2 className="h-2.5 w-2.5" />
                    {entry.picked} picked
                  </span>
                  <span className="flex items-center gap-1 rounded-full border border-white/10 bg-white/[0.03] px-1.5 py-0.5 font-semibold text-white/35">
                    <XCircle className="h-2.5 w-2.5" />
                    {entry.skipped} skipped
                  </span>
                </div>
              </div>
              <div className={cn("grid h-9 w-9 shrink-0 place-items-center rounded-xl border", meta.tone)}>
                <Icon className="h-4 w-4" />
              </div>
            </div>
          );
        })}
      </div>

      <div className="mb-6 grid gap-3 sm:grid-cols-3">
        {[
          {
            label: "Tracked channels",
            value: `${stats.active}`,
            suffix: `of ${channels.length} active`,
            icon: <Radio className="h-3.5 w-3.5" />,
            tone: "text-sky",
          },
          {
            label: "Outliers caught",
            value: `${ideas.length}`,
            suffix: "lifetime",
            icon: <TrendingUp className="h-3.5 w-3.5" />,
            tone: "text-acid",
          },
          {
            label: "Best velocity",
            value: stats.best ? `${stats.best.toFixed(1)}×` : "—",
            suffix: stats.queued ? `${stats.queued} in pipeline` : "waiting for signal",
            icon: <Zap className="h-3.5 w-3.5" />,
            tone: "text-amber-300",
          },
        ].map((stat) => (
          <div
            key={stat.label}
            className="panel flex items-center justify-between gap-4 px-4 py-3.5"
          >
            <div>
              <p className="label mb-1">{stat.label}</p>
              <p className="text-xl font-bold tracking-tight text-white/90">{stat.value}</p>
              <p className="mt-0.5 text-[10px] text-white/30">{stat.suffix}</p>
            </div>
            <div className={cn("grid h-9 w-9 place-items-center rounded-xl border border-white/[0.07] bg-white/[0.025]", stat.tone)}>
              {stat.icon}
            </div>
          </div>
        ))}
      </div>

      <div className="grid gap-6 xl:grid-cols-[1.05fr_1.35fr]">
        <div className="space-y-4">
          <section className="panel overflow-hidden">
            <div className="flex items-center justify-between border-b border-white/[0.06] px-4 py-3.5">
              <div>
                <h2 className="text-sm font-semibold text-white/85">Tracked channels</h2>
                <p className="mt-0.5 text-[10px] text-white/30">
                  Competitors worth reverse-engineering
                </p>
              </div>
              <span className="chip border-white/[0.07] bg-white/[0.03] text-white/40">
                <Waypoints className="h-3 w-3" />
                {channels.length}
              </span>
            </div>

            <form onSubmit={handleSubmit} className="border-b border-white/[0.06] bg-black/15 p-4">
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="sm:col-span-2">
                  <span className="label mb-1.5 block">Channel ID</span>
                  <input
                    value={channelId}
                    onChange={(event) => setChannelId(event.target.value)}
                    placeholder="UCxxxxxxxxxxxxxxxxxxxxxx"
                    required
                    spellCheck={false}
                    className="input font-mono text-[12px]"
                  />
                </label>
                <label>
                  <span className="label mb-1.5 block">Name</span>
                  <input
                    value={name}
                    onChange={(event) => setName(event.target.value)}
                    placeholder="Optional"
                    className="input"
                  />
                </label>
                <label>
                  <span className="label mb-1.5 block">Niche</span>
                  <input
                    value={niche}
                    onChange={(event) => setNiche(event.target.value)}
                    placeholder="Finance, AI, fitness…"
                    className="input"
                  />
                </label>
                <label>
                  <span className="label mb-1.5 block">Avg views / Short</span>
                  <input
                    value={avgViews}
                    onChange={(event) => setAvgViews(event.target.value)}
                    inputMode="numeric"
                    className="input"
                  />
                </label>
                <div className="flex items-end">
                  <Button
                    type="submit"
                    variant="primary"
                    loading={adding}
                    className="w-full py-2.5"
                  >
                    <Plus className="h-3.5 w-3.5" />
                    Track Channel
                  </Button>
                </div>
              </div>
              <p className="mt-3 flex items-center gap-1.5 text-[10px] leading-relaxed text-white/25">
                <ExternalLink className="h-2.5 w-2.5" />
                YouTube → Settings → Advanced settings → Channel ID (starts with UC).
              </p>
            </form>

            <div className="divide-y divide-white/[0.05]">
              {channels.length === 0 ? (
                <div className="px-4 py-8 text-center">
                  <p className="text-xs text-white/35">No channels tracked yet.</p>
                  <p className="mt-1 text-[10px] text-white/20">
                    Add 3–5 fast-growing channels in your niche.
                  </p>
                </div>
              ) : (
                channels.map((channel) => {
                  const toggleBusy = busyKeys.has(`channel-${channel.id}-toggle`);
                  const deleteBusy = busyKeys.has(`channel-${channel.id}-delete`);
                  return (
                    <div
                      key={channel.id}
                      className={cn(
                        "flex items-center gap-3 px-4 py-3 transition hover:bg-white/[0.018]",
                        !channel.active && "opacity-55",
                      )}
                    >
                      <div className="grid h-9 w-9 shrink-0 place-items-center rounded-xl border border-red-400/15 bg-red-500/[0.07] text-red-400/80">
                        <Youtube className="h-4 w-4" />
                      </div>
                      <div className="min-w-0 flex-1">
                        <p className="truncate text-xs font-semibold text-white/80">
                          {channel.channel_name || "Unnamed channel"}
                        </p>
                        <div className="mt-0.5 flex flex-wrap items-center gap-2 text-[9px] text-white/30">
                          <span className="font-mono">{truncate(channel.channel_id, 22)}</span>
                          {channel.niche ? (
                            <span className="rounded border border-white/[0.07] bg-white/[0.03] px-1.5 py-0.5 text-white/35">
                              {channel.niche}
                            </span>
                          ) : null}
                          <span className="flex items-center gap-1">
                            <Eye className="h-2.5 w-2.5" />
                            {formatNumber(channel.avg_views)} avg
                          </span>
                        </div>
                      </div>
                      <Toggle
                        checked={channel.active}
                        label={`${channel.active ? "Pause" : "Resume"} ${channel.channel_name ?? channel.channel_id}`}
                        onChange={(next) => {
                          if (!toggleBusy) void onToggleChannel(channel.id, next);
                        }}
                      />
                      <button
                        type="button"
                        aria-label={`Remove ${channel.channel_name ?? channel.channel_id}`}
                        disabled={deleteBusy}
                        onClick={() => {
                          if (window.confirm("Stop tracking this channel?")) {
                            void onDeleteChannel(channel.id);
                          }
                        }}
                        className="grid h-7 w-7 place-items-center rounded-lg text-white/20 transition hover:bg-red-500/10 hover:text-red-300 disabled:opacity-30"
                      >
                        {deleteBusy ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Trash2 className="h-3.5 w-3.5" />
                        )}
                      </button>
                    </div>
                  );
                })
              )}
            </div>
          </section>

          <div className="panel flex items-start gap-3 border-dashed px-4 py-3.5">
            <div className="grid h-8 w-8 shrink-0 place-items-center rounded-lg border border-white/[0.07] bg-white/[0.025] text-acid">
              <Zap className="h-3.5 w-3.5" />
            </div>
            <p className="text-[10px] leading-relaxed text-white/30">
              Velocity = video views ÷ channel&apos;s average Short views. The scout uses the
              YouTube Data API when a key exists, and falls back to RSS statistics +{" "}
              <span className="font-mono text-white/45">yt-dlp</span> for $0 operation.
            </p>
          </div>
        </div>

        <section className="panel overflow-hidden">
          <div className="flex items-center justify-between border-b border-white/[0.06] px-4 py-3.5">
            <div>
              <h2 className="text-sm font-semibold text-white/85">Outlier feed</h2>
              <p className="mt-0.5 text-[10px] text-white/30">
                Real-time ideas detected by <span className="font-mono">scout.py</span>
              </p>
            </div>
            <span className="flex items-center gap-1.5 rounded-full border border-acid/20 bg-acid/[0.06] px-2.5 py-1 text-[9px] font-semibold text-acid">
              <span className="h-1 w-1 animate-pulseSoft rounded-full bg-acid" />
              LIVE
            </span>
          </div>

          {ideas.length === 0 ? (
            <div className="p-5">
              <EmptyState
                icon={<Radar className="h-6 w-6" />}
                title="Scanning for anomalies"
                description="No outliers above 3× yet. The scout checks every 20 minutes once the Python worker is running. You can also queue any idea manually from a direct trigger."
              />
            </div>
          ) : (
            <div className="max-h-[680px] overflow-y-auto overscroll-contain divide-y divide-white/[0.05]" tabIndex={0} role="region" aria-label="Ranked stories">
              {rankedIdeas.slice(0, visibleCount).map((idea) => {
                const generateBusy = busyKeys.has(`idea-${idea.id}`);
                const meta = SOURCE_META[idea.source_type ?? "youtube"];
                const SourceIcon = meta.icon;
                const href = sourceHref(idea);
                const ideaMode: VideoMode = idea.video_mode ?? "cinematic";
                return (
                  <div
                    key={idea.id}
                    className="group flex flex-col gap-2 px-4 py-3 transition hover:bg-white/[0.018] sm:flex-row sm:items-start"
                  >
                    <div className={cn("hidden h-9 w-9 shrink-0 place-items-center rounded-xl border sm:grid", meta.tone)}>
                      <SourceIcon className="h-4 w-4" />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="mb-1.5 flex flex-wrap items-center gap-2">
                        <VelocityBadge value={Number(idea.velocity_multiplier)} />
                        {typeof idea.story_score === "number" && idea.story_score > 0 ? (
                          <span
                            className={cn(
                              "chip border font-semibold",
                              idea.story_score >= 70
                                ? "border-emerald-300/20 bg-emerald-400/[0.07] text-emerald-300"
                                : idea.story_score >= 50
                                  ? "border-amber-300/20 bg-amber-400/[0.07] text-amber-300"
                                  : "border-white/10 bg-white/[0.03] text-white/40",
                            )}
                          >
                            <Gauge className="h-3 w-3" />
                            {idea.story_score}/100
                          </span>
                        ) : null}
                        <span className={cn("chip border font-semibold", meta.tone)}>
                          <SourceIcon className="h-3 w-3" />
                          {meta.label}
                        </span>
                        <span
                          className={cn(
                            "chip border font-semibold",
                            ideaMode === "animated_2d"
                              ? "border-fuchsia-300/20 bg-fuchsia-400/[0.07] text-fuchsia-200"
                              : ideaMode === "motion_graphics"
                                ? "border-cyan-300/20 bg-cyan-400/[0.07] text-cyan-200"
                                : "border-white/10 bg-white/[0.03] text-white/40",
                          )}
                        >
                          {ideaMode === "animated_2d" ? (
                            <Sparkles className="h-3 w-3" />
                          ) : ideaMode === "motion_graphics" ? (
                            <BarChart3 className="h-3 w-3" />
                          ) : (
                            <Clapperboard className="h-3 w-3" />
                          )}
                          cinematic_story_v2
                        </span>
                        <span className={cn("chip", statusStyle[idea.status])}>
                          {idea.status === "processing" ? (
                            <Loader2 className="h-3 w-3 animate-spin" />
                          ) : idea.status === "queued" ? (
                            <Clock3 className="h-3 w-3" />
                          ) : idea.status === "completed" ? (
                            <Film className="h-3 w-3" />
                          ) : null}
                          {IDEA_STATUS_LABEL[idea.status]}
                        </span>
                        <span className="text-[9px] text-white/25" suppressHydrationWarning>
                          {timeAgo(idea.created_at)}
                        </span>
                      </div>

                      <h3 className="text-[13px] font-semibold leading-snug text-white/80">
                        {idea.title}
                      </h3>

                      {idea.status === "skipped" && idea.skip_reason ? (
                        <p className="mt-1.5 inline-flex items-center gap-1.5 rounded-lg border border-white/[0.06] bg-white/[0.02] px-2 py-1 text-[9px] text-white/35">
                          <XCircle className="h-2.5 w-2.5" />
                          {idea.skip_reason}
                        </p>
                      ) : null}

                      <div className="mt-2 flex flex-wrap items-center gap-3 text-[10px] text-white/30">
                        <span className="flex items-center gap-1">
                          <Eye className="h-3 w-3" />
                          {idea.source_type === "reddit"
                            ? Number(idea.views) > 0
                              ? `${formatNumber(idea.views)} upvotes`
                              : "Hot thread"
                            : `${formatNumber(idea.views)} views`}
                        </span>
                        {href ? (
                          <a
                            href={href}
                            target="_blank"
                            rel="noreferrer"
                            className="flex items-center gap-1 transition hover:text-white/65"
                          >
                            <ExternalLink className="h-3 w-3" />
                            Source
                          </a>
                        ) : null}
                        <span className="text-white/15">·</span>
                        <span>{idea.velocity_multiplier}x baseline</span>
                      </div>

                      {idea.transcript ? (
                        <details className="mt-2">
                          <summary className="cursor-pointer list-none text-[9px] font-semibold uppercase tracking-[0.14em] text-white/20 transition hover:text-white/45">
                            Transcript
                          </summary>
                          <p className="mt-1.5 max-h-24 overflow-auto rounded-lg border border-white/[0.05] bg-black/20 p-2.5 text-[10px] leading-relaxed text-white/35">
                            {idea.transcript}
                          </p>
                        </details>
                      ) : null}
                    </div>

                    <div className="shrink-0 self-start pt-0.5">
                      {idea.status === "queued" ? (
                        <div className="flex min-w-[132px] flex-col items-stretch gap-2">
                          <span className="flex items-center justify-center gap-1.5 rounded-lg border border-sky-300/15 bg-sky-400/[0.05] px-2 py-1.5 text-[10px] font-semibold text-sky-100/75">
                            <Clock3 className="h-3.5 w-3.5" /> Queued · priority {idea.story_score ?? "—"}
                          </span>
                          <Button variant="primary" loading={generateBusy} onClick={() => void onProduceIdea(idea.id)} className="min-w-[132px]">
                            <Zap className="h-3.5 w-3.5" /> Produce
                          </Button>
                          <Button variant="ghost" onClick={() => void onSkipIdea(idea.id)} className="min-w-[132px]">
                            <XCircle className="h-3.5 w-3.5" /> Skip
                          </Button>
                        </div>
                      ) : idea.status === "processing" ? (
                        <Button variant="ghost" disabled className="min-w-[132px]">
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                          Rendering
                        </Button>
                      ) : idea.status === "completed" ? (
                        <Button variant="ghost" onClick={onOpenDrafts} className="min-w-[132px]">
                          <Film className="h-3.5 w-3.5" />
                          Open draft
                        </Button>
                      ) : (
                        <div className="flex flex-col items-stretch gap-2">
                          <Button variant="ghost" onClick={() => void onRequeueIdea(idea.id)} className="min-w-[132px]">
                            <Clock3 className="h-3.5 w-3.5" /> Re-queue
                          </Button>
                          <Button
                            variant="primary"
                            loading={generateBusy}
                            onClick={() =>
                              void onGenerateIdea(idea.id, videoMode, voiceovers[idea.id] ?? undefined)
                            }
                            className="min-w-[120px]"
                          >
                            {videoMode === "animated_2d" ? (
                              <Sparkles className="h-3.5 w-3.5" />
                            ) : videoMode === "motion_graphics" ? (
                              <BarChart3 className="h-3.5 w-3.5" />
                            ) : (
                              <Zap className="h-3.5 w-3.5" />
                            )}
                            {videoMode === "animated_2d"
                              ? "Animate 2D Story"
                              : videoMode === "motion_graphics"
                                ? "Generate Motion"
                                : "Generate Reel"}
                          </Button>

                          {videoMode === "animated_2d" ? (
                            <div className="rounded-lg border border-white/[0.06] bg-black/20 p-1.5">
                              <div className="flex items-center justify-between gap-1.5">
                                <span className="flex items-center gap-1 text-[8px] font-semibold uppercase tracking-[0.12em] text-white/30">
                                  <Music className="h-2.5 w-2.5" />
                                  Voiceover
                                </span>
                                {voiceovers[idea.id] ? (
                                  <button
                                    type="button"
                                    aria-label="Clear selected voiceover"
                                    onClick={() =>
                                      setVoiceovers((current) => ({ ...current, [idea.id]: null }))
                                    }
                                    className="text-white/30 transition hover:text-white/70"
                                  >
                                    <X className="h-2.5 w-2.5" />
                                  </button>
                                ) : null}
                              </div>

                              {voiceovers[idea.id] ? (
                                <p className="mt-0.5 max-w-[150px] truncate text-[9px] text-acid">
                                  {voiceovers[idea.id]?.name}
                                  <span className="ml-1 text-white/30">
                                    {(Number(voiceovers[idea.id]?.size ?? 0) / (1024 * 1024)).toFixed(1)} MB
                                  </span>
                                </p>
                              ) : (
                                <label className="mt-0.5 flex cursor-pointer items-center gap-1 text-[9px] text-white/45 transition hover:text-white/75">
                                  <Upload className="h-2.5 w-2.5" />
                                  Upload .mp3 / .wav
                                  <input
                                    type="file"
                                    accept="audio/mpeg,audio/mp3,audio/wav,audio/x-wav,audio/mp4,audio/x-m4a,audio/ogg,audio/flac"
                                    className="hidden"
                                    onChange={(event) => {
                                      const file = event.target.files?.[0] ?? null;
                                      setVoiceovers((current) => ({ ...current, [idea.id]: file }));
                                      event.target.value = "";
                                    }}
                                  />
                                </label>
                              )}

                              {idea.voiceover_url && !voiceovers[idea.id] ? (
                                <button
                                  type="button"
                                  onClick={() => void onRemoveVoiceover(idea.id)}
                                  className="mt-1 flex items-center gap-1 text-[8px] text-white/30 transition hover:text-rose-300"
                                >
                                  <Trash2 className="h-2.5 w-2.5" />
                                  Remove saved voiceover
                                </button>
                              ) : null}
                            </div>
                          ) : null}
                        </div>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          <div className="flex items-center justify-between gap-2 border-t border-white/[0.06] px-4 py-3">
            <span className="text-[10px] text-white/40">Showing {Math.min(visibleCount, ideas.length)} of {ideas.length} stories · highest score first</span>
            {visibleCount < ideas.length ? <Button variant="ghost" onClick={() => setVisibleCount(count => count + 12)}>Show more</Button> : null}
          </div>
          <div className="flex items-center justify-between border-t border-white/[0.06] bg-black/15 px-4 py-2.5 text-[9px] text-white/25">
            <span className="flex items-center gap-1.5">
              <Radio className="h-2.5 w-2.5" />
              YouTube + News + Reddit · $0
            </span>
            <span className="flex items-center gap-1.5">
              <ArrowUpRight className="h-2.5 w-2.5" />
              {ideas.length} detected
            </span>
          </div>
        </section>
      </div>
    </div>
  );
}
