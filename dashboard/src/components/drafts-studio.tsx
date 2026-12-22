"use client";

import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  ArrowUpRight,
  Check,
  Clapperboard,
  Copy,
  Eye,
  Film,
  Heart,
  LayoutGrid,
  ListVideo,
  MessageCircle,
  Pause,
  Pencil,
  Play,
  RefreshCw,
  Send,
  Table2,
  Trash2,
  X,
} from "lucide-react";
import {
  BlurText,
  BorderBeam,
  CountUp,
  GlassButton,
  GlassDrawer,
  GlareHover,
  PrimaryGlassButton,
  ProgressRing,
  SpotlightCard,
} from "@/components/cinema";
import { Button, DraftStatusChip, EmptyState } from "@/components/ui";
import { cn, formatNumber, truncate, youtubeWatchUrl } from "@/lib/utils";
import {
  draftDurationSeconds,
  draftEnglishBadge,
  draftFileMb,
  draftQaScore,
  isReviewOnly,
  publicTags,
  storyCategory,
} from "@/lib/cinema-data";
import type { Draft, DraftStatus, ViralIdea } from "@/lib/types";

type ViewMode = "stage" | "grid" | "table";
type Filter = "all" | "review" | "posted" | "rejected";

interface DraftActionOptions {
  confirmReviewPublish?: boolean;
}

interface DraftsStudioProps {
  drafts: Draft[];
  ideasById: Record<number, ViralIdea>;
  busyKeys: Set<string>;
  youtubeConnected: boolean;
  nowISO: string;
  onSave: (id: number, patch: { title?: string; tags?: string[] }) => Promise<void>;
  onAction: (
    id: number,
    action: "approve" | "post_now" | "reject" | "restore",
    options?: DraftActionOptions,
  ) => Promise<void>;
  onRefreshViews: () => void;
  onOpenConnections: () => void;
  telemetryById: Record<number, { writer?: string; reviewer?: string; qa?: number | string; reason?: string | null }>;
  onFeaturedChange?: (draft: Draft | null) => void;
  focusDraftId?: number | null;
}

function resolveVideoUrl(videoUrl: string | null): string | null {
  if (!videoUrl) return null;
  if (/^https?:\/\//i.test(videoUrl)) return videoUrl;
  const path = videoUrl.startsWith("/") ? videoUrl : `/${videoUrl}`;
  return `${process.env.NEXT_PUBLIC_ENGINE_URL ?? "http://127.0.0.1:8000"}${path}`;
}

function metaString(draft: Draft, key: string): string | undefined {
  const meta = (draft.metadata ?? {}) as Record<string, unknown>;
  const value = meta[key];
  if (typeof value === "string" && value.trim()) return value.trim();
  if (typeof value === "number" && Number.isFinite(value)) return String(value);
  return undefined;
}

function modelLine(draft: Draft): string {
  const image = metaString(draft, "image_engine") ?? "";
  const tts = metaString(draft, "tts_model") ?? "";
  const writer = metaString(draft, "writer_model") ?? "";
  const parts: string[] = [];
  if (/flux/i.test(image)) parts.push("FLUX.2");
  if (tts) parts.push(tts.includes("3.8") ? "Gemini 3.8" : tts.split("/").pop() ?? tts);
  if (writer) parts.push("Groq QA");
  return parts.length ? parts.join(" · ") : "Cinematic V2";
}

function metaLine(draft: Draft, qa: string | undefined): string {
  const parts: string[] = [];
  if (qa && qa !== "-") parts.push(`QA ${qa}`);
  const secs = draftDurationSeconds(draft);
  if (secs) parts.push(`${Math.round(secs)}s`);
  const mb = draftFileMb(draft);
  if (mb) parts.push(`${mb.toFixed(1)} MB`);
  if (!parts.length) return metaString(draft, "writer_model") ? "V2 draft" : "Legacy draft";
  return parts.join(" · ");
}

/* ---------------- 9:16 Poster Tile ---------------- */
function PosterTile({
  draft,
  idea,
  selected,
  compact = false,
  onSelect,
}: {
  draft: Draft;
  idea?: ViralIdea;
  selected: boolean;
  compact?: boolean;
  onSelect: () => void;
}) {
  const videoUrl = resolveVideoUrl(draft.video_url);
  const cat = storyCategory(idea);
  const qa = draftQaScore(draft);
  const isPosted = draft.status === "posted";
  return (
    <button
      type="button"
      onClick={onSelect}
      className={cn(
        "group relative block overflow-hidden rounded-[20px] border text-left transition-all duration-300",
        compact ? "w-[142px] shrink-0 snap-start" : "w-full",
        selected
          ? "border-solar/60 shadow-[0_0_0_1px_rgba(245,158,11,0.35),0_0_36px_-10px_rgba(245,158,11,0.55)]"
          : "border-white/[0.1] hover:border-white/25 hover:-translate-y-1",
      )}
    >
      <GlareHover className="w-full bg-[#0c0c10]">
        <div className="relative aspect-[9/16] w-full overflow-hidden">
          {videoUrl ? (
            <video
              src={`${videoUrl}#t=0.1`}
              preload="metadata"
              muted
              playsInline
              className="h-full w-full object-cover transition-transform duration-500 group-hover:scale-[1.04]"
            />
          ) : (
            <div className="flex h-full w-full flex-col items-center justify-center gap-2 bg-[radial-gradient(circle_at_30%_20%,rgba(245,158,11,0.12),transparent_65%)]">
              <Film className="h-6 w-6 text-white/20" />
              <span className="font-mono text-[9px] uppercase tracking-[0.16em] text-white/25">No plate</span>
            </div>
          )}
          <div className="pointer-events-none absolute inset-x-0 bottom-0 h-2/5 bg-gradient-to-t from-black/85 via-black/25 to-transparent" />
          <div className="absolute inset-x-0 top-0 flex items-start justify-between gap-1 p-2.5">
            <span className={cn("inline-flex items-center gap-1.5 rounded-full border px-2 py-0.5 text-[9px] font-semibold backdrop-blur-md", isPosted ? "border-kodak/30 bg-kodak/20 text-teal-100" : "border-solar/35 bg-solar/20 text-amber-100")}>
              <span className={cn("h-1.5 w-1.5 rounded-full", isPosted ? "bg-kodak" : "bg-solar animate-pulseSoft")} />
              {isPosted ? "Posted" : draft.status === "rejected" ? "Archive" : "Review"}
            </span>
            {isPosted ? (
              <span className="inline-flex items-center gap-1 rounded-full border border-white/15 bg-black/55 px-1.5 py-0.5 font-mono text-[9px] text-white/85 tabular-nums backdrop-blur-md">
                <Eye className="h-2.5 w-2.5" /> {formatNumber(Number(draft.views ?? 0))}
              </span>
            ) : qa !== null ? (
              <span className="rounded-full border border-white/12 bg-black/55 px-1.5 py-0.5 font-mono text-[9px] text-white/75 tabular-nums backdrop-blur-md">QA {qa}</span>
            ) : null}
          </div>
          <div className="absolute inset-x-0 bottom-0 p-2.5">
            <p className="font-devanagari line-clamp-2 text-[10px] font-semibold leading-snug text-white/95">{draft.title}</p>
            <p className="mt-1 flex items-center gap-1.5 truncate text-[9px] text-white/55">
              <span className={cn("h-1.5 w-1.5 shrink-0 rounded-full", cat.dot)} />
              {cat.label}
            </p>
          </div>
          {selected ? (
            <span className="pointer-events-none absolute inset-0 rounded-[19px] ring-1 ring-inset ring-solar/40" />
          ) : null}
        </div>
      </GlareHover>
    </button>
  );
}

/* ---------------- Featured Cinema Stage ---------------- */
function CinemaStage({
  draft,
  idea,
  busyKeys,
  youtubeConnected,
  telemetry,
  onSave,
  onAction,
  onRefreshViews,
  onOpenConnections,
}: {
  draft: Draft;
  idea?: ViralIdea;
  busyKeys: Set<string>;
  youtubeConnected: boolean;
  telemetry?: DraftsStudioProps["telemetryById"][number];
  onSave: DraftsStudioProps["onSave"];
  onAction: DraftsStudioProps["onAction"];
  onRefreshViews: () => void;
  onOpenConnections: () => void;
}) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const [playing, setPlaying] = useState(false);
  const [details, setDetails] = useState(false);
  const [scriptOpen, setScriptOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(draft.title);
  const [saving, setSaving] = useState(false);
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    setTitle(draft.title);
    setEditing(false);
    setPlaying(false);
    setScriptOpen(false);
  }, [draft.id, draft.title]);

  const videoUrl = resolveVideoUrl(draft.video_url);
  const cat = storyCategory(idea);
  const qa = telemetry?.qa != null ? Number(telemetry.qa) : draftQaScore(draft);
  const isPosted = draft.status === "posted";
  const isRejected = draft.status === "rejected";
  const reviewOnly = isReviewOnly(draft);
  const yt = youtubeWatchUrl(draft.youtube_video_id);
  const tags = publicTags(draft.tags);
  const dur = draftDurationSeconds(draft);
  const mb = draftFileMb(draft);
  const script = (draft.script ?? metaString(draft, "spoken_script") ?? "").trim();
  const sources = Array.isArray((draft.metadata as any)?.source_urls) ? ((draft.metadata as any).source_urls as string[]) : [];
  const postBusy = busyKeys.has(`draft-${draft.id}-post_now`);
  const rejectBusy = busyKeys.has(`draft-${draft.id}-reject`);
  const restoreBusy = busyKeys.has(`draft-${draft.id}-restore`);
  const halo = isPosted ? "rgba(20,184,166,0.24)" : "rgba(245,158,11,0.26)";

  function togglePlay() {
    const el = videoRef.current;
    if (!el) return;
    if (el.paused) {
      void el.play().then(() => setPlaying(true)).catch(() => setPlaying(false));
    } else {
      el.pause();
      setPlaying(false);
    }
  }

  async function saveTitle() {
    if (title.trim() && title !== draft.title) {
      setSaving(true);
      try {
        await onSave(draft.id, { title: title.trim() });
      } finally {
        setSaving(false);
      }
    }
    setEditing(false);
  }

  async function copyScript() {
    try {
      await navigator.clipboard.writeText(script);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1400);
    } catch {
      /* ignore */
    }
  }

  return (
    <>
      <motion.div
        key={draft.id}
        initial={{ opacity: 0, y: 12 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.45, ease: [0.22, 1, 0.36, 1] }}
        className="grid items-stretch gap-6 lg:grid-cols-[minmax(260px,350px)_minmax(0,1fr)] xl:gap-8"
      >
        {/* Floating 9:16 Cinema Reel */}
        <div className="relative flex items-center justify-center">
          <div
            aria-hidden
            className="pointer-events-none absolute inset-8 rounded-full blur-[80px] transition-colors duration-700"
            style={{ background: halo }}
          />
          <GlareHover className="relative w-full max-w-[330px] rounded-[28px] border border-white/[0.12] bg-[#0b0b0e] p-2 shadow-[0_36px_90px_-36px_rgba(0,0,0,0.95),inset_0_1px_0_rgba(255,255,255,0.12)]">
            <div className="relative aspect-[9/16] max-h-[560px] w-full overflow-hidden rounded-[22px] bg-black">
              {videoUrl ? (
                <video
                  ref={videoRef}
                  src={`${videoUrl}#t=0.1`}
                  preload="metadata"
                  muted
                  loop
                  playsInline
                  onEnded={() => setPlaying(false)}
                  className="h-full w-full object-cover"
                />
              ) : (
                <div className="flex h-full w-full flex-col items-center justify-center gap-3 bg-[radial-gradient(circle_at_35%_25%,rgba(245,158,11,0.12),transparent_65%)]">
                  <Clapperboard className="h-10 w-10 text-white/15" />
                  <p className="font-mono text-[10px] uppercase tracking-[0.18em] text-white/30">No reel plate</p>
                </div>
              )}
              <div className="pointer-events-none absolute inset-x-0 top-0 flex items-center justify-between p-3">
                <span className="rounded-full border border-white/15 bg-black/55 px-2.5 py-1 font-mono text-[10px] uppercase tracking-[0.16em] text-white/75 backdrop-blur-md">
                  Reel #{draft.id}
                </span>
                <span className="inline-flex items-center gap-1.5 rounded-full border border-white/15 bg-black/55 px-2.5 py-1 text-[10px] text-white/75 backdrop-blur-md">
                  <span className={cn("h-1.5 w-1.5 rounded-full", cat.dot)} />
                  {cat.label}
                </span>
              </div>
              {videoUrl ? (
                <button
                  type="button"
                  onClick={togglePlay}
                  aria-label={playing ? "Pause reel" : "Play reel"}
                  className="absolute bottom-4 left-1/2 inline-flex h-12 w-12 -translate-x-1/2 items-center justify-center rounded-full border border-white/20 bg-black/50 text-white shadow-lg backdrop-blur-xl transition hover:scale-105 hover:bg-black/65"
                >
                  {playing ? <Pause className="h-4 w-4 fill-white" /> : <Play className="ml-0.5 h-4 w-4 fill-white" />}
                </button>
              ) : null}
            </div>
          </GlareHover>
        </div>

        {/* Director's Slate */}
        <BorderBeam className="rounded-[26px]">
          <div className="spotlight-card glass relative flex h-full flex-col rounded-[26px] p-5 sm:p-7">
            <div className="flex flex-wrap items-center gap-2">
              <DraftStatusChip status={draft.status} />
              <span className={cn("inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[10px] font-medium", cat.chip)}>
                <span className={cn("h-1.5 w-1.5 rounded-full", cat.dot)} />
                {cat.label}
              </span>
              <span className="rounded-full border border-white/[0.09] bg-white/[0.035] px-2.5 py-1 font-mono text-[10px] text-white/55">
                {modelLine(draft)}
              </span>
              {!youtubeConnected && !isRejected ? (
                <button onClick={onOpenConnections} className="text-[10px] text-amber-200/75 underline decoration-amber-200/25 underline-offset-4">Connect YouTube</button>
              ) : null}
            </div>

            <div className="mt-5">
              <p className="font-mono text-[10px] uppercase tracking-[0.2em] text-white/35">
                {isPosted ? "Now screening" : reviewOnly ? "Awaiting director's call" : "Archive print"}
              </p>
              {editing ? (
                <div className="mt-2 flex items-center gap-2">
                  <input
                    value={title}
                    onChange={(e) => setTitle(e.target.value)}
                    onKeyDown={(e) => { if (e.key === "Enter") void saveTitle(); if (e.key === "Escape") setEditing(false); }}
                    autoFocus
                    className="input font-devanagari text-[20px] font-bold"
                  />
                  <GlassButton onClick={() => void saveTitle()} disabled={saving} className="h-9 w-9 shrink-0 px-0" aria-label="Save title">
                    <Check className="h-4 w-4 text-kodak" />
                  </GlassButton>
                  <GlassButton onClick={() => setEditing(false)} className="h-9 w-9 shrink-0 px-0" aria-label="Cancel edit">
                    <X className="h-4 w-4" />
                  </GlassButton>
                </div>
              ) : (
                <div className="group/title mt-2 flex items-start gap-2">
                  <h1 className="font-devanagari min-w-0 flex-1 text-[22px] font-bold leading-[1.42] tracking-tight text-white sm:text-[27px]">
                    <BlurText text={draft.title} />
                  </h1>
                  <button
                    type="button"
                    onClick={() => setEditing(true)}
                    aria-label="Edit Hindi title"
                    title="Edit Hindi title"
                    className="mt-1 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-full border border-transparent text-white/0 transition group-hover/title:border-white/[0.1] group-hover/title:bg-white/[0.04] group-hover/title:text-white/60 hover:!text-white"
                  >
                    <Pencil className="h-3.5 w-3.5" />
                  </button>
                </div>
              )}
              <p className="mt-2 flex flex-wrap items-center gap-2 text-[12px] text-white/45">
                <span className="font-serif-edit italic text-[15px] text-white/65">{draftEnglishBadge(draft, idea)}</span>
                <span className="text-white/20">·</span>
                <span className="font-mono text-[10px] text-white/35">{metaLine(draft, qa !== null ? String(qa) : undefined)}</span>
              </p>
            </div>

            {/* QA ring + reach counters */}
            <div className="mt-6 flex flex-wrap items-center gap-5 rounded-2xl border border-white/[0.08] bg-white/[0.025] px-4 py-4">
              <div className="flex items-center gap-3 pr-4 sm:border-r sm:border-white/[0.08]">
                <ProgressRing
                  value={qa ?? 0}
                  max={100}
                  size={70}
                  stroke={5}
                  color={isPosted ? "#14B8A6" : "#F59E0B"}
                  label={qa !== null ? <CountUp value={qa} /> : "LG"}
                  sublabel={qa !== null ? "QA" : "Legacy"}
                />
                <div>
                  <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-white/35">Quality gate</p>
                  <p className="mt-1 text-[12px] font-medium text-white/80">
                    {qa !== null ? (qa >= 80 ? "Cleared" : "In review") : "Pre-V2 print"}
                  </p>
                </div>
              </div>
              <div className="grid min-w-0 flex-1 grid-cols-2 gap-x-5 gap-y-3 sm:grid-cols-5">
                {[
                  { label: "Views", value: <CountUp value={Number(draft.views ?? 0)} />, icon: Eye },
                  { label: "Likes", value: <CountUp value={Number(draft.likes ?? 0)} />, icon: Heart },
                  { label: "Comments", value: <CountUp value={Number(draft.comments ?? 0)} />, icon: MessageCircle },
                  { label: "Duration", value: dur ? `${Math.round(dur)}s` : "—", icon: Film },
                  { label: "File MB", value: mb ? mb.toFixed(1) : "—", icon: Clapperboard },
                ].map(({ label, value, icon: Icon }) => (
                  <div key={label} className="min-w-0">
                    <p className="flex items-center gap-1 font-mono text-[9px] uppercase tracking-[0.14em] text-white/32">
                      <Icon className="h-2.5 w-2.5" /> {label}
                    </p>
                    <p className="mt-1 truncate text-[16px] font-semibold tracking-tight text-white tabular-nums">{value}</p>
                  </div>
                ))}
              </div>
            </div>

            {/* Kinetic script preview */}
            <div className="mt-5">
              <div className="flex items-center justify-between gap-3">
                <p className="font-mono text-[10px] uppercase tracking-[0.18em] text-white/35">Spoken Hindi script</p>
                <div className="flex items-center gap-1.5">
                  {script ? <CopyButtonInline text={script} copied={copied} onCopy={() => void copyScript()} /> : null}
                  {script ? (
                    <GlassButton onClick={() => setScriptOpen(true)} className="h-7 px-2.5 text-[10px]">
                      {scriptOpen ? "Close" : "Read full"}
                    </GlassButton>
                  ) : null}
                </div>
              </div>
              <p className={cn("font-devanagari mt-2.5 text-[13px] leading-[1.9] text-white/62", !scriptOpen && "line-clamp-3")}>
                {script || "No script stored for this print."}
              </p>
            </div>

            {tags.length ? (
              <div className="mt-4 flex flex-wrap gap-1.5">
                {tags.slice(0, 10).map((tag) => (
                  <span key={tag} className="rounded-full border border-white/[0.08] bg-white/[0.03] px-2.5 py-1 text-[10px] text-white/52">
                    #{tag}
                  </span>
                ))}
              </div>
            ) : null}

            <div className="mt-auto flex flex-wrap items-center gap-2 border-t border-white/[0.08] pt-5">
              {isPosted && yt ? (
                <a href={yt} target="_blank" rel="noreferrer" className="primary-glass">
                  <ArrowUpRight className="h-3.5 w-3.5" />
                  <span>Open on YouTube</span>
                </a>
              ) : !isPosted && !isRejected ? (
                <PrimaryGlassButton
                  disabled={postBusy}
                  onClick={() => {
                    const message = reviewOnly
                      ? "Publish this review-only Short to YouTube now?"
                      : "Publish this Short to YouTube right now?";
                    if (!window.confirm(message)) return;
                    void onAction(draft.id, "post_now", reviewOnly ? { confirmReviewPublish: true } : undefined);
                  }}
                >
                  <Send className="h-3.5 w-3.5" />
                  <span>{postBusy ? "Posting..." : "Post Now"}</span>
                </PrimaryGlassButton>
              ) : null}

              {isPosted ? (
                <GlassButton onClick={onRefreshViews} className="h-9">
                  <RefreshCw className="h-3.5 w-3.5" /> Refresh Views
                </GlassButton>
              ) : null}
              <GlassButton onClick={() => setDetails(true)} className="h-9">
                Details
              </GlassButton>
              {isRejected ? (
                <GlassButton disabled={restoreBusy} onClick={() => void onAction(draft.id, "restore")} className="h-9">
                  Restore
                </GlassButton>
              ) : !isPosted ? (
                <GlassButton
                  disabled={rejectBusy}
                  onClick={() => {
                    if (window.confirm("Reject this draft? It will be moved out of the active queue.")) {
                      void onAction(draft.id, "reject");
                    }
                  }}
                  className="h-9 text-red-200/80 hover:!border-red-300/25 hover:!text-red-100"
                >
                  <Trash2 className="h-3.5 w-3.5" /> Reject
                </GlassButton>
              ) : null}
            </div>
          </div>
        </BorderBeam>
      </motion.div>

      <GlassDrawer open={details} title={`Draft #${draft.id} · ${draftEnglishBadge(draft, idea)}`} onClose={() => setDetails(false)}>
        <div className="space-y-5">
          <div className="grid grid-cols-2 gap-3">
            <div className="glass-soft rounded-xl p-3.5">
              <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-white/35">Status</p>
              <div className="mt-2"><DraftStatusChip status={draft.status} /></div>
            </div>
            <div className="glass-soft rounded-xl p-3.5">
              <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-white/35">Telemetry</p>
              <p className="mt-2 text-[13px] text-white/80 tabular-nums">{metaLine(draft, qa !== null ? String(qa) : undefined)}</p>
            </div>
          </div>

          <div>
            <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-white/35">Production models</p>
            <div className="mt-2 flex flex-wrap gap-2">
              {[
                ["Writer", telemetry?.writer ?? metaString(draft, "writer_model") ?? "—"],
                ["Reviewer", telemetry?.reviewer ?? metaString(draft, "reviewer_model") ?? "—"],
                ["TTS", metaString(draft, "tts_model") ?? "—"],
                ["Alignment", metaString(draft, "alignment_mode") ?? "—"],
              ].map(([k, v]) => (
                <span key={k} className="glass-soft rounded-xl px-3 py-2 text-[11px] text-white/65">
                  <span className="text-white/35">{k}</span>
                  <span className="mt-0.5 block max-w-[280px] truncate font-mono text-[10px] text-white/80" title={v}>{v}</span>
                </span>
              ))}
            </div>
          </div>

          {sources.length ? (
            <div>
              <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-white/35">Verified sources</p>
              <div className="mt-2 space-y-1.5">
                {sources.map((url) => (
                  <a key={url} href={url} target="_blank" rel="noreferrer" className="flex items-center gap-2 rounded-xl border border-white/[0.08] bg-white/[0.025] px-3 py-2 font-mono text-[11px] text-teal-200/80 hover:bg-white/[0.05]">
                    <ArrowUpRight className="h-3 w-3 shrink-0" /> <span className="truncate">{url}</span>
                  </a>
                ))}
              </div>
            </div>
          ) : null}

          <div>
            <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-white/35">Full spoken script</p>
            <div className="glass-soft mt-2 rounded-xl p-4">
              <p className="font-devanagari whitespace-pre-wrap text-[13px] leading-8 text-white/75">
                {script || "No script stored."}
              </p>
            </div>
          </div>

          {telemetry?.reason ? (
            <div className="rounded-xl border border-amber-300/15 bg-amber-400/[0.05] p-4">
              <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-amber-200/55">Review note</p>
              <p className="mt-2 text-[12px] leading-relaxed text-amber-100/75">{telemetry.reason}</p>
            </div>
          ) : null}
        </div>
      </GlassDrawer>
    </>
  );
}

function CopyButtonInline({ text, copied, onCopy }: { text: string; copied: boolean; onCopy: () => void }) {
  return (
    <GlassButton onClick={onCopy} className="h-7 px-2.5 text-[10px]">
      {copied ? <Check className="h-3 w-3 text-kodak" /> : <Copy className="h-3 w-3" />}
      {copied ? "Copied" : "Copy"}
    </GlassButton>
  );
}

/* ---------------- Main Screening view ---------------- */
export function DraftsStudio({
  drafts,
  ideasById,
  busyKeys,
  youtubeConnected,
  nowISO: _nowISO,
  onSave,
  onAction,
  onRefreshViews,
  onOpenConnections,
  telemetryById,
  onFeaturedChange,
  focusDraftId,
}: DraftsStudioProps) {
  const [view, setView] = useState<ViewMode>("stage");
  const [filter, setFilter] = useState<Filter>("all");
  const [featuredId, setFeaturedId] = useState<number | null>(null);

  const counts = useMemo(() => {
    const by = (status: DraftStatus) => drafts.filter((d) => d.status === status).length;
    const posted = by("posted");
    const review = drafts.filter((d) => ["review", "waiting_ok", "approved", "scheduled"].includes(d.status)).length;
    const rejected = by("rejected");
    return { all: drafts.length - rejected, review, posted, rejected };
  }, [drafts]);

  const visible = useMemo(() => {
    return drafts.filter((d) => {
      if (filter === "rejected") return d.status === "rejected";
      if (d.status === "rejected") return false;
      if (filter === "posted") return d.status === "posted";
      if (filter === "review") return ["review", "waiting_ok", "approved", "scheduled"].includes(d.status);
      return true;
    });
  }, [drafts, filter]);

  useEffect(() => {
    if (visible.length === 0) {
      setFeaturedId(null);
      return;
    }
    if (featuredId === null || !visible.some((d) => d.id === featuredId)) {
      setFeaturedId(visible[0].id);
    }
  }, [visible, featuredId]);

  const featured = useMemo(
    () => visible.find((d) => d.id === featuredId) ?? visible[0] ?? null,
    [visible, featuredId],
  );

  useEffect(() => {
    if (focusDraftId != null && visible.some((d) => d.id === focusDraftId)) {
      setFeaturedId(focusDraftId);
    }
  }, [focusDraftId, visible]);

  useEffect(() => {
    onFeaturedChange?.(featured);
  }, [featured, onFeaturedChange]);

  const filterPills: Array<{ id: Filter; label: string; count?: number }> = [
    { id: "all", label: "All", count: counts.all },
    { id: "review", label: "Review", count: counts.review },
    { id: "posted", label: "Posted", count: counts.posted },
    { id: "rejected", label: `Archive · ${counts.rejected}` },
  ];

  return (
    <div className="space-y-8">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="font-mono text-[10px] uppercase tracking-[0.24em] text-solar/80">01 · Screening Room</p>
          <h1 className="mt-2 text-[28px] font-semibold tracking-tight text-white sm:text-[34px]">
            Tonight&apos;s <span className="font-serif-edit font-normal italic text-amber-100/90">Shorts</span>
          </h1>
        </div>
        <p className="font-mono text-[11px] text-white/35 tabular-nums">
          {counts.all} active · {counts.rejected} archived
        </p>
      </div>

      {featured ? (
        <CinemaStage
          draft={featured}
          idea={featured.idea_id ? ideasById[featured.idea_id] : undefined}
          busyKeys={busyKeys}
          youtubeConnected={youtubeConnected}
          telemetry={telemetryById[featured.id]}
          onSave={onSave}
          onAction={onAction}
          onRefreshViews={onRefreshViews}
          onOpenConnections={onOpenConnections}
        />
      ) : (
        <EmptyState icon={<Clapperboard className="h-6 w-6" />} title="No prints in this reel" description="Switch filters to see active Shorts or archived drafts." />
      )}

      {/* Poster filmstrip */}
      <section className="space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-wrap items-center gap-1.5">
            {filterPills.map((p) => {
              const active = filter === p.id;
              return (
                <button
                  key={p.id}
                  type="button"
                  onClick={() => { setFilter(p.id); setFeaturedId(null); }}
                  className={cn(
                    "inline-flex items-center gap-2 rounded-full border px-3.5 py-1.5 text-[11px] font-medium transition",
                    active
                      ? "border-white/[0.18] bg-white/[0.09] text-white"
                      : "border-white/[0.08] bg-white/[0.025] text-white/45 hover:text-white/80",
                  )}
                >
                  {p.label}
                  {p.count !== undefined ? <span className={cn("font-mono text-[10px] tabular-nums", active ? "text-white/55" : "text-white/25")}>{p.count}</span> : null}
                </button>
              );
            })}
          </div>
          <div className="inline-flex items-center gap-0.5 rounded-full border border-white/[0.09] bg-white/[0.03] p-1">
            {([
              ["stage", "Stage", ListVideo],
              ["grid", "Grid", LayoutGrid],
              ["table", "Table", Table2],
            ] as const).map(([id, label, Icon]) => (
              <button
                key={id}
                type="button"
                onClick={() => setView(id)}
                className={cn(
                  "inline-flex items-center gap-1.5 rounded-full px-3 py-1.5 text-[11px] font-medium transition",
                  view === id ? "bg-white/[0.11] text-white" : "text-white/40 hover:text-white/75",
                )}
              >
                <Icon className="h-3.5 w-3.5" /> {label}
              </button>
            ))}
          </div>
        </div>

        {visible.length === 0 ? (
          <EmptyState icon={<Film className="h-6 w-6" />} title="Empty shelf" description="No Shorts match this filter." />
        ) : view === "stage" ? (
          <div className="-mx-1 flex snap-x snap-mandatory gap-4 overflow-x-auto px-1 pb-4 thin-scrollbar">
            {visible.map((draft) => (
              <PosterTile
                key={draft.id}
                draft={draft}
                idea={draft.idea_id ? ideasById[draft.idea_id] : undefined}
                selected={featured?.id === draft.id}
                compact
                onSelect={() => setFeaturedId(draft.id)}
              />
            ))}
          </div>
        ) : view === "grid" ? (
          <div className="grid grid-cols-[repeat(auto-fill,minmax(165px,1fr))] gap-4">
            {visible.map((draft) => (
              <PosterTile
                key={draft.id}
                draft={draft}
                idea={draft.idea_id ? ideasById[draft.idea_id] : undefined}
                selected={featured?.id === draft.id}
                onSelect={() => { setFeaturedId(draft.id); window.scrollTo({ top: 0, behavior: "smooth" }); }}
              />
            ))}
          </div>
        ) : (
          <div className="glass overflow-hidden rounded-2xl">
            <div className="overflow-x-auto">
              <table className="min-w-full text-left text-[12px]">
                <thead className="border-b border-white/[0.08] bg-white/[0.025] font-mono text-[10px] uppercase tracking-[0.14em] text-white/38">
                  <tr>
                    <th className="px-4 py-3 font-medium">Print</th>
                    <th className="px-4 py-3 font-medium">Status</th>
                    <th className="px-4 py-3 font-medium">QA / Meta</th>
                    <th className="px-4 py-3 font-medium">Views</th>
                    <th className="px-4 py-3 font-medium">Action</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-white/[0.06]">
                  {visible.map((draft) => {
                    const qa = telemetryById[draft.id]?.qa ?? draftQaScore(draft);
                    const yt = youtubeWatchUrl(draft.youtube_video_id);
                    const reviewOnly = isReviewOnly(draft);
                    return (
                      <tr key={draft.id} className={cn("transition hover:bg-white/[0.03]", featured?.id === draft.id && "bg-solar/[0.04]")}>
                        <td className="px-4 py-3">
                          <button type="button" onClick={() => { setFeaturedId(draft.id); window.scrollTo({ top: 0, behavior: "smooth" }); }} className="text-left">
                            <p className="font-devanagari max-w-[420px] truncate font-medium text-white/88">{draft.title}</p>
                            <p className="mt-0.5 font-mono text-[10px] text-white/30">#{draft.id}</p>
                          </button>
                        </td>
                        <td className="px-4 py-3"><DraftStatusChip status={draft.status} /></td>
                        <td className="px-4 py-3 font-mono text-[11px] text-white/50 tabular-nums">{metaLine(draft, qa != null ? String(qa) : undefined)}</td>
                        <td className="px-4 py-3 font-mono text-[11px] text-white/60 tabular-nums">{draft.status === "posted" ? formatNumber(Number(draft.views ?? 0)) : "—"}</td>
                        <td className="px-4 py-3">
                          <div className="flex flex-wrap gap-2">
                            {draft.status === "rejected" ? (
                              <Button variant="ghost" className="!px-3 !py-1.5 !text-[11px]" loading={busyKeys.has(`draft-${draft.id}-restore`)} onClick={() => void onAction(draft.id, "restore")}>Restore</Button>
                            ) : draft.status !== "posted" ? (
                              <Button variant="ghost" className="!px-3 !py-1.5 !text-[11px]" loading={busyKeys.has(`draft-${draft.id}-post_now`)} onClick={() => {
                                const ok = window.confirm(reviewOnly ? "Publish this review-only Short to YouTube now?" : "Post this Short to YouTube now?");
                                if (!ok) return;
                                void onAction(draft.id, "post_now", reviewOnly ? { confirmReviewPublish: true } : undefined);
                              }}>Post Now</Button>
                            ) : yt ? (
                              <a href={yt} target="_blank" rel="noreferrer" className="btn-glass !px-3 !py-1.5 !text-[11px]">Open <ArrowUpRight className="h-3 w-3" /></a>
                            ) : null}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          </div>
        )}
        <p className="font-mono text-[10px] text-white/25">
          Click any poster to load it into the Screening Stage · {visible.length} prints in this view
        </p>
      </section>
    </div>
  );
}
