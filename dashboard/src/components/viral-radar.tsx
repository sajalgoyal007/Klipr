"use client";

import { useEffect, useMemo, useState } from "react";
import { motion } from "framer-motion";
import {
  ArrowUpRight,
  BookOpen,
  ChevronRight,
  Compass,
  ExternalLink,
  Layers3,
  Loader2,
  Play,
  RotateCcw,
  Search,
  ShieldCheck,
  SkipForward,
} from "lucide-react";
import { GlassButton, GlassDrawer, PrimaryGlassButton, ProgressRing, SpotlightCard } from "@/components/cinema";
import { EmptyState } from "@/components/ui";
import { cn, truncate } from "@/lib/utils";
import { factCount, sourceLinks, storyCategory } from "@/lib/cinema-data";
import { IDEA_STATUS_LABEL, type Channel, type IdeaStatus, type VideoMode, type ViralIdea } from "@/lib/types";

interface RadarProps {
  channels: Channel[];
  ideas: ViralIdea[];
  busyKeys: Set<string>;
  storyMode: boolean;
  videoMode: VideoMode;
  dailyLimit?: number;
  quotaUsed?: number;
  onLoadStoryPreset: () => Promise<void>;
  onAddChannel: (payload: { channel_id: string; channel_name?: string; niche?: string; avg_views?: number }) => Promise<boolean>;
  onToggleChannel: (id: number, active: boolean) => Promise<void>;
  onDeleteChannel: (id: number) => Promise<void>;
  onGenerateIdea: (id: number, videoMode: VideoMode, voiceover?: File) => Promise<void>;
  onRemoveVoiceover: (id: number) => Promise<void>;
  onScoutNow: (niche?: string) => Promise<void>;
  onOpenDrafts: () => void;
  onProduceIdea: (id: number) => void;
  onRequeueIdea: (id: number) => void;
  onSkipIdea: (id: number) => void;
  focusIdeaId?: number | null;
}

type StatusFilter = "all" | "queued" | "completed" | "skipped";

function scoreMeter(score?: number) {
  const s = typeof score === "number" && Number.isFinite(score) ? score : null;
  if (s === null) return <span className="font-mono text-[10px] text-white/25">—</span>;
  const tone = s >= 80 ? "#14B8A6" : s >= 70 ? "#F59E0B" : "rgba(255,255,255,0.4)";
  return (
    <span className="inline-flex items-center gap-2 rounded-full border border-white/[0.08] bg-white/[0.03] px-2.5 py-1 font-mono text-[10px] tabular-nums text-white/75">
      <span className="relative h-1 w-10 overflow-hidden rounded-full bg-white/10">
        <span className="absolute inset-y-0 left-0 rounded-full" style={{ width: `${Math.min(100, s)}%`, background: tone }} />
      </span>
      {s}
    </span>
  );
}

function statusPill(status: IdeaStatus) {
  const tone: Record<IdeaStatus, string> = {
    queued: "border-kodak/25 bg-kodak/[0.09] text-teal-200/85",
    processing: "border-solar/25 bg-solar/[0.1] text-amber-200/90",
    completed: "border-emerald-300/25 bg-emerald-400/[0.08] text-emerald-200/85",
    skipped: "border-white/[0.09] bg-white/[0.03] text-white/45",
  };
  return <span className={cn("rounded-full border px-2 py-0.5 text-[10px] font-medium", tone[status])}>{IDEA_STATUS_LABEL[status]}</span>;
}

function firstFact(idea: ViralIdea): string | null {
  const meta = (idea.metadata ?? {}) as Record<string, unknown>;
  const packet = (meta.fact_packet ?? {}) as Record<string, unknown>;
  const facts = Array.isArray(packet.facts) ? packet.facts : Array.isArray(meta.facts) ? meta.facts : [];
  const first = facts[0];
  if (first && typeof first === "object" && typeof (first as Record<string, unknown>).statement === "string") {
    return String((first as Record<string, unknown>).statement);
  }
  return null;
}

function Dossier({
  idea,
  busyKeys,
  onProduceIdea,
  onSkipIdea,
  onRequeueIdea,
}: {
  idea: ViralIdea | null;
  busyKeys: Set<string>;
  onProduceIdea: (id: number) => void;
  onSkipIdea: (id: number) => void;
  onRequeueIdea: (id: number) => void;
}) {
  if (!idea) {
    return (
      <div className="glass flex min-h-[420px] flex-col items-center justify-center rounded-[24px] p-8 text-center">
        <BookOpen className="h-7 w-7 text-white/20" />
        <p className="mt-3 text-[13px] font-medium text-white/60">Select a story</p>
        <p className="mt-1 text-[11px] text-white/30">The editorial dossier appears here.</p>
      </div>
    );
  }

  const cat = storyCategory(idea);
  const meta = (idea.metadata ?? {}) as Record<string, unknown>;
  const kind = typeof meta.kind === "string" ? meta.kind : "documented";
  const facts = factCount(idea);
  const sources = sourceLinks(idea);
  const hook = firstFact(idea);
  const produceBusy = busyKeys.has(`idea-${idea.id}-produce`) || busyKeys.has(`idea-${idea.id}`);
  const skipBusy = busyKeys.has(`idea-${idea.id}-skip`);
  const requeueBusy = busyKeys.has(`idea-${idea.id}-requeue`);
  const actionable = idea.status === "queued" || idea.status === "processing";

  return (
    <motion.div
      key={idea.id}
      initial={{ opacity: 0, y: 10 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.35 }}
      className="spotlight-card glass rounded-[24px] p-5"
    >
      <div className="flex items-center justify-between gap-2">
        <p className="font-mono text-[10px] uppercase tracking-[0.2em] text-white/35">Editorial dossier</p>
        <span className="font-mono text-[10px] text-white/30 tabular-nums">#{idea.id}</span>
      </div>

      <div className="mt-4 flex items-start gap-4">
        <ProgressRing
          value={idea.story_score ?? 0}
          max={100}
          size={64}
          stroke={4}
          color={(idea.story_score ?? 0) >= 80 ? "#14B8A6" : "#F59E0B"}
          label={idea.story_score ?? "—"}
          sublabel="Score"
        />
        <div className="min-w-0 flex-1">
          <span className={cn("inline-flex items-center gap-1.5 rounded-full border px-2.5 py-1 text-[10px] font-medium", cat.chip)}>
            <span className={cn("h-1.5 w-1.5 rounded-full", cat.dot)} />
            {cat.label}
          </span>
          <h2 className="mt-2 text-[17px] font-semibold leading-snug tracking-tight text-white">{idea.title}</h2>
        </div>
      </div>

      <div className="mt-5 grid grid-cols-2 gap-2.5">
        <div className="glass-soft rounded-xl p-3">
          <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-white/35">Evidence</p>
          <p className="mt-1.5 flex items-center gap-1.5 text-[12px] font-medium text-white/85">
            <ShieldCheck className="h-3.5 w-3.5 text-kodak" />
            <span className="capitalize">{kind}</span>
          </p>
        </div>
        <div className="glass-soft rounded-xl p-3">
          <p className="font-mono text-[9px] uppercase tracking-[0.14em] text-white/35">Fact packet</p>
          <p className="mt-1.5 text-[12px] font-medium text-white/85 tabular-nums">{facts} verified {facts === 1 ? "fact" : "facts"}</p>
        </div>
      </div>

      {hook ? (
        <div className="mt-5">
          <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-white/35">Verified hook angle</p>
          <p className="font-serif-edit mt-2 border-l-2 border-solar/45 pl-3 text-[15px] italic leading-relaxed text-white/78">
            “{truncate(hook, 180)}”
          </p>
        </div>
      ) : null}

      {sources.length ? (
        <div className="mt-5">
          <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-white/35">Source references</p>
          <div className="mt-2 space-y-1.5">
            {sources.slice(0, 3).map((url) => (
              <a key={url} href={url} target="_blank" rel="noreferrer" className="flex items-center gap-2 rounded-xl border border-white/[0.08] bg-white/[0.025] px-3 py-2 font-mono text-[10px] text-teal-200/80 hover:bg-white/[0.05]">
                <ExternalLink className="h-3 w-3 shrink-0" /> <span className="truncate">{url}</span>
              </a>
            ))}
          </div>
        </div>
      ) : null}

      <div className="mt-5 flex flex-wrap items-center gap-2 border-t border-white/[0.08] pt-4">
        {actionable ? (
          <PrimaryGlassButton disabled={produceBusy} onClick={() => onProduceIdea(idea.id)} className="flex-1">
            {produceBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5 fill-current" />}
            Produce This Story
          </PrimaryGlassButton>
        ) : (
          <GlassButton disabled={requeueBusy} onClick={() => onRequeueIdea(idea.id)} className="flex-1">
            <RotateCcw className="h-3.5 w-3.5" /> Re-queue Story
          </GlassButton>
        )}
        {actionable ? (
          <GlassButton disabled={skipBusy} onClick={() => onSkipIdea(idea.id)} className="h-9 px-3 text-[11px]">
            <SkipForward className="h-3.5 w-3.5" /> Skip
          </GlassButton>
        ) : null}
      </div>
    </motion.div>
  );
}

export function ViralRadar({
  ideas,
  busyKeys,
  dailyLimit = 3,
  quotaUsed = 0,
  onScoutNow,
  onProduceIdea,
  onRequeueIdea,
  onSkipIdea,
  focusIdeaId,
}: RadarProps) {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<StatusFilter>("queued");
  const [selectedId, setSelectedId] = useState<number | null>(null);
  const [mobileOpen, setMobileOpen] = useState(false);

  const deduped = useMemo(() => {
    const seen = new Set<string>();
    const out: ViralIdea[] = [];
    for (const idea of ideas) {
      const key = `${(idea.source_video_id || "").trim().toLowerCase()}|${idea.title.trim().toLowerCase()}`;
      if (seen.has(key)) continue;
      seen.add(key);
      out.push(idea);
    }
    return out;
  }, [ideas]);

  const counts = useMemo(() => ({
    unused: deduped.filter((i) => i.status === "skipped").length,
    queued: deduped.filter((i) => i.status === "queued" || i.status === "processing").length,
    completed: deduped.filter((i) => i.status === "completed").length,
  }), [deduped]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return deduped.filter((idea) => {
      if (status !== "all" && idea.status !== status) {
        if (!(status === "queued" && idea.status === "processing")) return false;
      }
      if (!q) return true;
      const cat = storyCategory(idea).label;
      const hay = `${idea.title} ${cat} ${idea.skip_reason ?? ""} ${JSON.stringify(idea.metadata ?? {})}`.toLowerCase();
      return hay.includes(q);
    });
  }, [deduped, query, status]);

  useEffect(() => {
    if (focusIdeaId != null) {
      setSelectedId(focusIdeaId);
      setStatus("all");
    }
  }, [focusIdeaId]);

  useEffect(() => {
    if (filtered.length === 0) { setSelectedId(null); return; }
    if (selectedId === null || !filtered.some((i) => i.id === selectedId)) setSelectedId(filtered[0].id);
  }, [filtered, selectedId]);

  const selected = filtered.find((i) => i.id === selectedId) ?? null;
  const scoutBusy = busyKeys.has("scout-now");

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="font-mono text-[10px] uppercase tracking-[0.24em] text-solar/80">02 · Story Deck</p>
          <h1 className="mt-2 text-[28px] font-semibold tracking-tight text-white sm:text-[34px]">
            The <span className="font-serif-edit font-normal italic text-amber-100/90">Story Bank</span>
          </h1>
        </div>
        <p className="font-mono text-[11px] text-white/35 tabular-nums">{deduped.length} curated dossiers</p>
      </div>

      {/* 4-tile Bento Strip */}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <SpotlightCard className="rounded-[20px] p-4">
          <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-white/38">Unused Stories</p>
          <p className="mt-2 text-[26px] font-semibold tracking-tight text-white tabular-nums">{counts.unused}</p>
          <p className="mt-1 text-[11px] text-white/38">Set aside by the gate</p>
        </SpotlightCard>
        <SpotlightCard className="rounded-[20px] p-4">
          <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-white/38">Queued</p>
          <p className="mt-2 text-[26px] font-semibold tracking-tight text-white tabular-nums">{counts.queued}</p>
          <p className="mt-1 text-[11px] text-white/38">Ready for production</p>
        </SpotlightCard>
        <SpotlightCard className="rounded-[20px] p-4">
          <div className="flex items-center justify-between gap-3">
            <div>
              <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-white/38">Daily Quota</p>
              <p className="mt-2 text-[26px] font-semibold tracking-tight text-white tabular-nums">{dailyLimit}<span className="text-[13px] font-normal text-white/35">/day</span></p>
              <p className="mt-1 text-[11px] text-white/38">{quotaUsed} produced today</p>
            </div>
            <ProgressRing value={quotaUsed} max={Math.max(1, dailyLimit)} size={56} stroke={4} color="#F59E0B" label={`${quotaUsed}/${dailyLimit}`} />
          </div>
        </SpotlightCard>
        <SpotlightCard className="flex flex-col justify-between rounded-[20px] p-4">
          <div>
            <p className="font-mono text-[10px] uppercase tracking-[0.16em] text-white/38">Fresh intelligence</p>
            <p className="mt-1 text-[11px] text-white/45">Scout new verified topics</p>
          </div>
          <GlassButton
            disabled={scoutBusy}
            onClick={() => void onScoutNow()}
            className="frost-shimmer mt-3 h-9 w-full border-solar/25 text-amber-100/90 hover:!border-solar/45 hover:!text-white"
          >
            {scoutBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Compass className="h-3.5 w-3.5" />}
            Run Scout
          </GlassButton>
        </SpotlightCard>
      </div>

      {/* Split-pane editorial layout */}
      <div className="grid items-start gap-5 lg:grid-cols-[minmax(0,1fr)_380px]">
        <section className="glass overflow-hidden rounded-[24px]">
          <div className="flex flex-col gap-3 border-b border-white/[0.08] p-4 sm:flex-row sm:items-center">
            <label className="relative block min-w-0 flex-1">
              <Search className="pointer-events-none absolute left-3.5 top-1/2 h-4 w-4 -translate-y-1/2 text-white/25" />
              <input
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Search stories, topics, facts..."
                className="input !rounded-full !pl-10 !py-2.5 text-[12px]"
              />
            </label>
            <div className="flex items-center gap-1 rounded-full border border-white/[0.08] bg-white/[0.025] p-1">
              {([
                ["all", "All"],
                ["queued", "Queued"],
                ["completed", "Completed"],
                ["skipped", "Skipped"],
              ] as const).map(([id, label]) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => setStatus(id)}
                  className={cn("rounded-full px-3 py-1.5 text-[11px] font-medium transition", status === id ? "bg-white/[0.1] text-white" : "text-white/42 hover:text-white/80")}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>

          <div className="max-h-[720px] divide-y divide-white/[0.06] overflow-y-auto thin-scrollbar">
            {filtered.length === 0 ? (
              <div className="p-6">
                <EmptyState icon={<Layers3 className="h-6 w-6" />} title="No stories in this view" description="Run Scout or switch the status filter." />
              </div>
            ) : (
              filtered.map((idea) => {
                const cat = storyCategory(idea);
                const active = selected?.id === idea.id;
                const facts = factCount(idea);
                return (
                  <button
                    key={idea.id}
                    type="button"
                    onClick={() => setSelectedId(idea.id)}
                    className={cn(
                      "group flex w-full items-center gap-3 px-4 py-3.5 text-left transition",
                      active ? "bg-gradient-to-r from-solar/[0.08] to-transparent" : "hover:bg-white/[0.03]",
                    )}
                  >
                    <span className={cn("h-2 w-2 shrink-0 rounded-full", cat.dot)} />
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className={cn("inline-flex items-center rounded-full border px-2 py-0.5 text-[9px] font-medium", cat.chip)}>{cat.label}</span>
                        {statusPill(idea.status)}
                        <span className="font-mono text-[9px] text-white/25 tabular-nums">#{idea.id}</span>
                      </div>
                      <p className="mt-1.5 truncate text-[13px] font-medium text-white/88 group-hover:text-white">{idea.title}</p>
                      <p className="mt-0.5 font-mono text-[10px] text-white/32">{facts} facts · {typeof (idea.metadata as any)?.kind === "string" ? (idea.metadata as any).kind : "story"}</p>
                    </div>
                    <div className="flex shrink-0 items-center gap-2">
                      {scoreMeter(idea.story_score)}
                      <ChevronRight className={cn("h-4 w-4 transition", active ? "text-solar" : "text-white/20 group-hover:text-white/50")} />
                      <span
                        role="button"
                        tabIndex={0}
                        aria-label={`Open dossier for ${idea.title}`}
                        onClick={(e) => { e.stopPropagation(); setSelectedId(idea.id); setMobileOpen(true); }}
                        onKeyDown={(e) => { if (e.key === "Enter") { e.stopPropagation(); setSelectedId(idea.id); setMobileOpen(true); } }}
                        className="lg:hidden inline-flex h-7 w-7 items-center justify-center rounded-full border border-white/[0.1] bg-white/[0.04] text-white/60"
                      >
                        <ArrowUpRight className="h-3.5 w-3.5" />
                      </span>
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </section>

        <div className="hidden lg:sticky lg:top-24 lg:block">
          <Dossier
            idea={selected}
            busyKeys={busyKeys}
            onProduceIdea={onProduceIdea}
            onSkipIdea={onSkipIdea}
            onRequeueIdea={onRequeueIdea}
          />
        </div>
      </div>

      <GlassDrawer open={mobileOpen} title={selected?.title ?? "Story dossier"} eyebrow="02 · Story Deck" onClose={() => setMobileOpen(false)}>
        <Dossier
          idea={selected}
          busyKeys={busyKeys}
          onProduceIdea={(id) => { onProduceIdea(id); setMobileOpen(false); }}
          onSkipIdea={(id) => { onSkipIdea(id); setMobileOpen(false); }}
          onRequeueIdea={(id) => { onRequeueIdea(id); setMobileOpen(false); }}
        />
      </GlassDrawer>
    </div>
  );
}
