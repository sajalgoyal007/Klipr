"use client";

import { useMemo, useState } from "react";
import { Loader2, MoreHorizontal, Play, RefreshCw, Search, SkipForward, RotateCcw } from "lucide-react";
import { EmptyState } from "@/components/ui";
import { cn, truncate } from "@/lib/utils";
import { IDEA_STATUS_LABEL, SOURCE_TYPE_LABEL, type Channel, type IdeaStatus, type SourceType, type VideoMode, type ViralIdea } from "@/lib/types";

interface RadarProps {
  channels: Channel[];
  ideas: ViralIdea[];
  busyKeys: Set<string>;
  storyMode: boolean;
  videoMode: VideoMode;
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
}

type StatusFilter = "all" | "queued" | "completed" | "skipped";

function scorePill(score: number | undefined) {
  const s = typeof score === "number" && Number.isFinite(score) ? score : null;
  if (s === null) return <span className="text-white/25">—</span>;
  const tone = s >= 80 ? "text-emerald-300 border-emerald-400/20 bg-emerald-400/[0.06]" : s >= 70 ? "text-[#FFB38A] border-[#FF6B2C]/20 bg-[#FF6B2C]/[0.06]" : "text-white/55 border-white/[0.08] bg-white/[0.03]";
  return <span className={cn("inline-flex rounded-md border px-2 py-0.5 text-[11px] font-medium tabular-nums", tone)}>{s}</span>;
}

function statusPill(status: IdeaStatus) {
  const tone: Record<IdeaStatus, string> = {
    queued: "text-sky-200/85 border-sky-300/15 bg-sky-400/[0.06]",
    processing: "text-amber-200/85 border-amber-300/15 bg-amber-400/[0.06]",
    completed: "text-emerald-200/85 border-emerald-300/15 bg-emerald-400/[0.06]",
    skipped: "text-white/45 border-white/[0.08] bg-white/[0.03]",
  };
  return <span className={cn("inline-flex rounded-md border px-2 py-0.5 text-[11px] font-medium", tone[status])}>{IDEA_STATUS_LABEL[status]}</span>;
}

function sourceLabel(source: SourceType) {
  return SOURCE_TYPE_LABEL[source] ?? source;
}

export function ViralRadar({
  ideas,
  busyKeys,
  onScoutNow,
  onProduceIdea,
  onRequeueIdea,
  onSkipIdea,
}: RadarProps) {
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<StatusFilter>("queued");
  const [visibleCount, setVisibleCount] = useState(15);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    // Deduplicate by title+source_video_id keeping the most recent record.
    const seen = new Set<string>();
    const deduped: ViralIdea[] = [];
    for (const idea of ideas) {
      const key = `${(idea.source_video_id || "").trim().toLowerCase()}|${idea.title.trim().toLowerCase()}`;
      if (seen.has(key)) continue;
      seen.add(key);
      deduped.push(idea);
    }
    return deduped.filter((idea) => {
      if (status !== "all" && idea.status !== status) {
        // "queued" filter also shows processing as actionable.
        if (!(status === "queued" && idea.status === "processing")) return false;
      }
      if (!q) return true;
      const hay = `${idea.title} ${idea.source_type} ${idea.skip_reason ?? ""}`.toLowerCase();
      return hay.includes(q);
    });
  }, [ideas, query, status]);

  const visible = filtered.slice(0, visibleCount);
  const scoutBusy = busyKeys.has("scout-now");

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h1 className="text-[22px] font-semibold tracking-tight text-white">Queue</h1>
          <p className="mt-1 text-[13px] text-white/42">Actionable story-bank ideas ready for production.</p>
        </div>
        <button
          type="button"
          onClick={() => void onScoutNow()}
          disabled={scoutBusy}
          className="inline-flex h-9 items-center gap-2 self-start rounded-lg border border-white/[0.07] bg-white/[0.03] px-3 text-[12px] font-medium text-white/80 hover:bg-white/[0.06] disabled:opacity-50"
        >
          {scoutBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
          Run Scout
        </button>
      </div>

      <div className="flex flex-col gap-3 rounded-2xl border border-white/[0.07] bg-[#111114] p-3 sm:flex-row sm:items-center">
        <label className="relative block min-w-0 flex-1">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-white/25" />
          <input
            value={query}
            onChange={(e) => { setQuery(e.target.value); setVisibleCount(15); }}
            placeholder="Search ideas..."
            className="h-10 w-full rounded-lg border border-white/[0.07] bg-[#0A0A0B] pl-9 pr-3 text-[13px] text-white placeholder:text-white/25 outline-none focus:border-white/[0.16]"
          />
        </label>
        <div className="flex items-center gap-1 rounded-lg border border-white/[0.07] bg-[#0A0A0B] p-1">
          {([
            ["all", "All"],
            ["queued", "Queued"],
            ["completed", "Completed"],
            ["skipped", "Skipped"],
          ] as const).map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => { setStatus(id); setVisibleCount(15); }}
              className={cn("rounded-md px-3 py-1.5 text-[12px] font-medium transition", status === id ? "bg-white/[0.08] text-white" : "text-white/42 hover:text-white/72")}
            >
              {label}
            </button>
          ))}
        </div>
      </div>

      <div className="overflow-hidden rounded-2xl border border-white/[0.07] bg-[#111114]">
        {visible.length === 0 ? (
          <div className="p-8">
            <EmptyState icon={<MoreHorizontal className="h-6 w-6" />} title="No ideas in this view" description="Run Scout to fetch fresh candidates, or switch the status filter." />
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="min-w-full text-left text-[12px]">
              <thead className="border-b border-white/[0.07] bg-white/[0.02] text-[11px] text-white/40">
                <tr>
                  <th className="px-4 py-3 font-medium">Title</th>
                  <th className="px-4 py-3 font-medium">Category</th>
                  <th className="px-4 py-3 font-medium">Score</th>
                  <th className="px-4 py-3 font-medium">Status</th>
                  <th className="px-4 py-3 font-medium text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-white/[0.05]">
                {visible.map((idea) => {
                  const produceBusy = busyKeys.has(`idea-${idea.id}-produce`) || busyKeys.has(`idea-${idea.id}`);
                  const skipBusy = busyKeys.has(`idea-${idea.id}-skip`);
                  const requeueBusy = busyKeys.has(`idea-${idea.id}-requeue`);
                  return (
                    <tr key={idea.id} className="hover:bg-white/[0.02]">
                      <td className="px-4 py-3">
                        <p className="max-w-[560px] font-medium text-white/85" title={idea.title}>{truncate(idea.title, 78)}</p>
                        <p className="mt-0.5 text-[10px] text-white/28 tabular-nums">#{idea.id}{idea.skip_reason ? ` · ${truncate(idea.skip_reason, 60)}` : ""}</p>
                      </td>
                      <td className="px-4 py-3">
                        <span className="inline-flex rounded-md border border-white/[0.07] bg-white/[0.03] px-2 py-0.5 text-[11px] text-white/55">{sourceLabel(idea.source_type)}</span>
                      </td>
                      <td className="px-4 py-3">{scorePill(idea.story_score)}</td>
                      <td className="px-4 py-3">{statusPill(idea.status)}</td>
                      <td className="px-4 py-3">
                        <div className="flex items-center justify-end gap-2">
                          {idea.status === "queued" || idea.status === "processing" ? (
                            <>
                              <button type="button" disabled={produceBusy} onClick={() => onProduceIdea(idea.id)} className="inline-flex h-8 items-center gap-1.5 rounded-lg bg-[#FF6B2C] px-2.5 text-[11px] font-semibold text-[#0A0A0B] hover:bg-[#ff7d47] disabled:opacity-50">
                                {produceBusy ? <Loader2 className="h-3 w-3 animate-spin" /> : <Play className="h-3 w-3" />} Produce
                              </button>
                              <button type="button" disabled={skipBusy} onClick={() => onSkipIdea(idea.id)} className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-white/[0.07] bg-white/[0.02] px-2.5 text-[11px] font-medium text-white/60 hover:text-white disabled:opacity-50">
                                <SkipForward className="h-3 w-3" /> Skip
                              </button>
                            </>
                          ) : idea.status === "skipped" || idea.status === "completed" ? (
                            <button type="button" disabled={requeueBusy} onClick={() => onRequeueIdea(idea.id)} className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-white/[0.07] bg-white/[0.02] px-2.5 text-[11px] font-medium text-white/60 hover:text-white disabled:opacity-50">
                              <RotateCcw className="h-3 w-3" /> Re-queue
                            </button>
                          ) : null}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {filtered.length > visibleCount ? (
        <div className="flex justify-center">
          <button type="button" onClick={() => setVisibleCount((c) => c + 15)} className="inline-flex h-9 items-center rounded-lg border border-white/[0.07] bg-white/[0.02] px-4 text-[12px] font-medium text-white/70 hover:bg-white/[0.05]">
            Load more
          </button>
        </div>
      ) : null}
    </div>
  );
}
